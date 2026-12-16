"""Editors for ordered static model changes; no solver state lives in the editor."""
from __future__ import annotations

import copy
import math
from uuid import uuid4

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QUndoCommand
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
    QWidget)

from app.ui.details_panel import DetailsPanel
from app.ui.theme import apply_dialog_style, ExpandableSearchBar
from core.model import LoadCase


FAMILIES = {"elements": "Frames", "area_elements": "Areas / shells",
            "links": "Links / springs", "cables": "Cables", "tendons": "Tendons"}
METHODS = ("Linear Static", "Nonlinear Static")
DOFS = ("U1", "U2", "U3", "R1", "R2", "R3")
LOAD_TYPES = (("nodal", "Joint force / moment"), ("ground_displacement", "Support movement"),
              ("member_dist", "Distributed frame load"), ("member_point", "Point frame load"),
              ("area_uniform", "Uniform area load"), ("area_gravity", "Area gravity load"),
              ("cable_dist", "Distributed cable load"))


class ScrollComboBox(QComboBox):
    """Scrolling the form must not change a model input."""
    def wheelEvent(self, event):
        event.ignore()


def model_raw(model):
    """Use the authoritative .mf serializer without changing the project path."""
    from core.staged_analysis import model_to_raw
    return model_to_raw(model)


def validate_staged_batch_preparation(model):
    """Protect ordinary case preparation when a batch also carries staged IDs."""
    kinds = {getattr(case, "case_type", "Linear Static") for case in model.load_cases.values()}
    if "Staged Analysis" not in kinds or len(kinds) == 1:
        return
    preparation = []
    if model.has_solver_mesh():
        preparation.append("analysis-time area meshing")
    if model._frame_span_hits(model.nodes.values()):
        preparation.append("automatic frame splitting")
    if model.tendons:
        preparation.append("tendon-load preparation")
    if preparation:
        raise ValueError("This mixed staged/ordinary batch requires " + ", ".join(preparation) +
            ". Run staged and ordinary cases separately so ordinary case preparation and staged object identities are preserved.")


def _fit(dialog, width=760, height=630):
    bounds = dialog.screen().availableGeometry()
    dialog.resize(min(width, int(bounds.width() * .92)),
                  min(height, int(bounds.height() * .88)))
    apply_dialog_style(dialog)


def _buttons(dialog, layout):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setObjectName("secondary")
    layout.addWidget(buttons)
    return buttons


def _number(text, label):
    try:
        number = float(text)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label} requires a number.") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite.")
    return number


def describe_action(action):
    op = action.get("op", "?")
    if op in ("activate", "remove"):
        targets = action.get("targets", [])
        families = []
        for family, title in FAMILIES.items():
            count = sum(str(target).startswith(family + ":") for target in targets)
            if count:
                families.append(f"{count} {title.lower()}")
        return f"{op.title()} " + (", ".join(families) or f"{len(targets)} objects")
    if op == "support":
        return f"Supports: {len(action.get('node_ids', []))} joint(s)"
    if op == "constraint":
        return f"{'Remove' if action.get('remove') else 'Set'} constraint {action.get('name', '')}"
    if op == "property":
        return f"Properties: {len(action.get('targets', []))} object(s)"
    if op == "load":
        value = action.get("value", {})
        if action.get("remove"):
            return f"Remove load {action.get('id', '')}"
        kind = dict(LOAD_TYPES).get(value.get("type"), "Load").lower()
        return f"Set {kind} · {value.get('pattern', '')} · {action.get('id', '')}"
    if op == "pattern":
        return f"Pattern {action.get('name', '')}: factor {action.get('factor', 0):g}"
    return str(action)


class StageTargetDialog(QDialog):
    """Select existing objects by family, assigned definition, or identity."""
    def __init__(self, raw, selected=(), parent=None, *, nodes=False):
        super().__init__(parent)
        self.setWindowTitle("Select joints" if nodes else "Select stage objects")
        _fit(self, 600, 560)
        self.nodes = nodes
        layout = QVBoxLayout(self)
        self.search = ExpandableSearchBar(
            placeholder="Find label, identity, or assigned definition",
            header_text="Filter objects",
            parent=self,
        )
        layout.addWidget(self.search)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.tree = QTreeWidget()
        self.tree.setAlternatingRowColors(True)
        self.tree.setHeaderLabels(["Object / group", "Identity"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.tree, 1)
        self.leaves = []
        chosen = set(selected)
        families = {"nodes": "Joints"} if nodes else FAMILIES
        for family, title in families.items():
            records = raw.get(family, [])
            if not records:
                continue
            root = QTreeWidgetItem(self.tree, [title, ""])
            root.setFlags(root.flags() | Qt.ItemFlag.ItemIsAutoTristate |
                          Qt.ItemFlag.ItemIsUserCheckable)
            root.setCheckState(0, Qt.CheckState.Unchecked)
            groups = {}
            for obj in records:
                definition = str(obj.get("sec_name", obj.get("section_name", obj.get("section", obj.get("prop_name", "")))))
                group = root
                if definition:
                    if definition not in groups:
                        entry = QTreeWidgetItem(root, [definition, ""])
                        entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsAutoTristate |
                                       Qt.ItemFlag.ItemIsUserCheckable)
                        entry.setCheckState(0, Qt.CheckState.Unchecked)
                        groups[definition] = entry
                    group = groups[definition]
                identity = obj["id"] if nodes else f"{family}:{obj['id']}"
                label = str(obj.get("label", obj.get("name", ""))) or str(obj["id"])
                leaf = QTreeWidgetItem(group, [label, str(identity)])
                leaf.setFlags(leaf.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                leaf.setCheckState(0, Qt.CheckState.Checked if identity in chosen
                                   else Qt.CheckState.Unchecked)
                leaf.setData(0, Qt.ItemDataRole.UserRole, identity)
                self.leaves.append(leaf)
            root.setExpanded(True)
        row = QHBoxLayout()
        for text, checked in (("Select visible", True), ("Clear visible", False)):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, value=checked: self.select_all(value))
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        _buttons(self, layout)
        self.search.textChanged.connect(self.filter)
        self.tree.itemChanged.connect(self.update_summary)
        self.update_summary()

    def update_summary(self, *_):
        selected = len(self.selected())
        visible = sum(not leaf.isHidden() for leaf in self.leaves)
        self.summary.setText(f"{selected} selected · {visible} of {len(self.leaves)} shown")

    def select_all(self, checked):
        for leaf in self.leaves:
            if not leaf.isHidden():
                leaf.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def filter(self, text):
        text = text.strip().casefold()
        for leaf in self.leaves:
            group = leaf.parent()
            ancestors = []
            while group is not None:
                ancestors.append(group.text(0))
                group = group.parent()
            words = f"{leaf.text(0)} {leaf.text(1)} {' '.join(ancestors)}".casefold()
            leaf.setHidden(bool(text and text not in words))
        def filter_branch(item):
            if item.childCount():
                for index in range(item.childCount()):
                    filter_branch(item.child(index))
                item.setHidden(all(item.child(index).isHidden() for index in range(item.childCount())))
                if text and not item.isHidden():
                    item.setExpanded(True)
        for index in range(self.tree.topLevelItemCount()):
            filter_branch(self.tree.topLevelItem(index))
        self.update_summary()

    def selected(self):
        return [leaf.data(0, Qt.ItemDataRole.UserRole) for leaf in self.leaves
                if leaf.checkState(0) == Qt.CheckState.Checked]


class StageActionDialog(QDialog):
    OPS = (("Activate objects", "activate"), ("Remove objects", "remove"),
           ("Supports / joint springs", "support"), ("Constraint", "constraint"),
           ("Explicit properties", "property"), ("Load assignment", "load"),
           ("Load pattern factor", "pattern"))
    LOAD_FIELDS = {
        "nodal": (("fx", "FX (N)"), ("fy", "FY (N)"), ("fz", "FZ (N)"),
                  ("mx", "MX (N m)"), ("my", "MY (N m)"), ("mz", "MZ (N m)")),
        "ground_displacement": (("ux", "U1 (m)"), ("uy", "U2 (m)"), ("uz", "U3 (m)"),
                                ("rx", "R1 (rad)"), ("ry", "R2 (rad)"), ("rz", "R3 (rad)")),
        "member_dist": (("wx", "X (N/m)"), ("wy", "Y (N/m)"), ("wz", "Z (N/m)")),
        "member_point": (("force", "Force (N) or moment (N m)"), ("dist", "Distance (fraction or m)")),
        "area_uniform": (("load", "Surface load (N/m²)"),),
        "area_gravity": (("gx", "X multiplier"), ("gy", "Y multiplier"), ("gz", "Z multiplier")),
        "cable_dist": (("val", "Distributed load (N/m)"),),
    }
    PROPERTY_FIELDS = (("material", "E", "Elastic modulus (Pa)"),
        ("material", "G", "Shear modulus (Pa)"), ("material", "nu", "Poisson ratio"),
        ("material", "rho", "Unit weight (N/m³)"), ("section", "A", "Area (m²)"),
        ("section", "J", "Torsion constant (m⁴)"), ("section", "I22", "I22 (m⁴)"),
        ("section", "I33", "I33 (m⁴)"), ("section", "As2", "Shear area 2 (m²)"),
        ("section", "As3", "Shear area 3 (m²)"),
        ("area", "membrane_thickness", "Membrane thickness (m)"),
        ("area", "bending_thickness", "Bending thickness (m)"),
        ("link", "weight", "Link weight (N)"))

    def __init__(self, raw, action=None, parent=None, *, known_loads=None):
        super().__init__(parent)
        self.raw = raw
        self.action = copy.deepcopy(action or {"op": "activate", "targets": []})
        self.targets = list(self.action.get("targets", []))
        self.node_ids = list(self.action.get("node_ids", []))
        self.result_action = None
        self.setWindowTitle("Stage action")
        _fit(self, 650, 590)
        layout = QVBoxLayout(self)
        self.kind = ScrollComboBox()
        for text, op in self.OPS:
            self.kind.addItem(text, op)
        self.kind.setCurrentIndex(max(0, self.kind.findData(self.action.get("op"))))
        layout.addWidget(self.kind)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        self.target_button = QPushButton()
        self.target_button.clicked.connect(self.choose_targets)
        body_layout.addWidget(self.target_button)
        self.panels = QStackedWidget()
        body_layout.addWidget(self.panels)
        self.empty = QWidget()
        self.panels.addWidget(self.empty)
        self._build_support()
        self._build_constraint()
        self._build_properties()
        self._build_load(known_loads)
        self._build_pattern()
        body_layout.addWidget(DetailsPanel(text=
            "Changes persist into later stages. Installed elements start stress-free at the current "
            "configuration; reactivation means reinstallation. Newly added restraints lock the current "
            "position; imposed movement is a separate increment. Changing properties reevaluates elastic "
            "stress using retained references. Entries use SI units. Backend capability checks run before analysis."))
        body_layout.addStretch()
        _buttons(self, layout)
        self.kind.currentIndexChanged.connect(self.update_kind)
        self.update_kind()

    def _panel(self):
        widget = QWidget()
        form = QFormLayout(widget)
        self.panels.addWidget(widget)
        return widget, form

    def _build_support(self):
        self.support_panel, form = self._panel()
        row = QHBoxLayout()
        self.restraints = []
        for i, dof in enumerate(DOFS):
            check = QCheckBox(dof)
            check.setChecked(self.action.get("restraints", [False] * 6)[i])
            self.restraints.append(check)
            row.addWidget(check)
        form.addRow("Restrained", row)
        form.addRow(QLabel("Unchecked directions are released. Existing joint springs persist unless edited."))
        self.change_springs = QCheckBox("Set joint spring matrix")
        self.change_springs.setChecked("spring_matrix" in self.action)
        form.addRow(self.change_springs)
        self.spring_table = QTableWidget(6, 6)
        self.spring_table.setHorizontalHeaderLabels(DOFS)
        self.spring_table.setVerticalHeaderLabels(DOFS)
        self.spring_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.spring_table.setMaximumHeight(220)
        matrix = self.action.get("spring_matrix") or [[0.] * 6 for _ in range(6)]
        for r in range(6):
            for c in range(6):
                self.spring_table.setItem(r, c, QTableWidgetItem(str(matrix[r][c])))
        self.spring_table.setEnabled(self.change_springs.isChecked())
        self.change_springs.toggled.connect(self.spring_table.setEnabled)
        self.spring_table.setVisible(self.change_springs.isChecked())
        self.change_springs.toggled.connect(self.spring_table.setVisible)
        form.addRow(self.spring_table)
        self.change_imposed = QCheckBox("Impose additional movement")
        self.change_imposed.setChecked("imposed" in self.action)
        form.addRow(self.change_imposed)
        self.imposed = []
        for i, dof in enumerate(DOFS):
            field = QLineEdit(str(self.action.get("imposed", [0.] * 6)[i]))
            field.setEnabled(self.change_imposed.isChecked())
            self.change_imposed.toggled.connect(field.setEnabled)
            self.imposed.append(field)
            form.addRow(f"{dof} ({'m' if i < 3 else 'rad'})", field)
            label = form.labelForField(field)
            field.setVisible(self.change_imposed.isChecked())
            label.setVisible(self.change_imposed.isChecked())
            self.change_imposed.toggled.connect(field.setVisible)
            self.change_imposed.toggled.connect(label.setVisible)

    def _build_constraint(self):
        self.constraint_panel, form = self._panel()
        self.constraint_name = ScrollComboBox()
        self.constraint_name.setEditable(True)
        self.constraint_name.addItems([c["name"] for c in self.raw.get("constraints", [])])
        self.constraint_name.setCurrentText(self.action.get("name", "Constraint 1"))
        form.addRow("Constraint name", self.constraint_name)
        self.constraint_axis = ScrollComboBox()
        self.constraint_axis.addItems(["X", "Y", "Z"])
        self.constraint_axis.setCurrentText(self.action.get("axis", "Z"))
        form.addRow("Normal axis", self.constraint_axis)
        self.constraint_remove = QCheckBox("Remove constraint")
        self.constraint_remove.setChecked(self.action.get("remove", False))
        form.addRow(self.constraint_remove)
        form.addRow(DetailsPanel(text="Set the participating joints explicitly. A new or changed rigid "
                   "constraint locks their current relative configuration. Existing members retain their installation references."))

    def _build_properties(self):
        self.property_panel, form = self._panel()
        self.property_form = form
        form.addRow(QLabel("Fill only properties to change. Blank entries preserve the stage value."))
        self.property_fields = {}
        for group, key, text in self.PROPERTY_FIELDS:
            field = QLineEdit(str(self.action.get(group, {}).get(key, "")))
            field.setPlaceholderText("Unchanged")
            form.addRow(text, field)
            self.property_fields[group, key] = field
        self.link_stiffness = []
        stiffness = self.action.get("link", {}).get("stiffness", [""] * 6)
        for i, dof in enumerate(DOFS):
            field = QLineEdit(str(stiffness[i]))
            field.setPlaceholderText("Unchanged (fill all six to set)")
            self.link_stiffness.append(field)
            form.addRow(f"Link {dof} stiffness ({'N/m' if i < 3 else 'N m/rad'})", field)

    def _build_load(self, known_loads):
        self.load_panel, form = self._panel()
        self.load_form = form
        self.known_loads = {f"load:{i}": load for i, load in enumerate(self.raw.get("loads", []))}
        self.known_loads.update(known_loads or {})
        self.load_id = ScrollComboBox()
        self.load_id.setEditable(True)
        for identity, load in self.known_loads.items():
            self.load_id.addItem(identity)
            self.load_id.setItemData(self.load_id.count() - 1,
                f"{load.get('type', '?')} • {load.get('pattern', '')}", Qt.ItemDataRole.ToolTipRole)
        self.load_id.setCurrentText(self.action.get("id", f"stage-load:{uuid4().hex[:12]}"))
        form.addRow("Load identity", self.load_id)
        self.load_remove = QCheckBox("Remove load assignment")
        self.load_remove.setChecked(self.action.get("remove", False))
        form.addRow(self.load_remove)
        self.load_type = ScrollComboBox()
        for key, label in LOAD_TYPES:
            self.load_type.addItem(label, key)
        form.addRow("Load type", self.load_type)
        self.load_pattern = ScrollComboBox()
        self.load_pattern.addItems([p["name"] for p in self.raw.get("load_patterns", [])])
        form.addRow("Pattern", self.load_pattern)
        self.load_host = ScrollComboBox()
        form.addRow("Assigned object / joint", self.load_host)
        self.load_coord = ScrollComboBox()
        self.load_coord.addItems(["Global", "Local"])
        form.addRow("Coordinates", self.load_coord)
        self.load_direction = ScrollComboBox()
        self.load_direction.addItems(["X", "Y", "Z", "Gravity", "1", "2", "3"])
        form.addRow("Direction", self.load_direction)
        self.load_point_moment = QCheckBox("Point moment")
        form.addRow(self.load_point_moment)
        self.load_relative = QCheckBox("Point distance is relative to member length")
        self.load_relative.setChecked(True)
        form.addRow(self.load_relative)
        self.load_projected = QCheckBox("Distributed load uses projected length")
        form.addRow(self.load_projected)
        self.load_values = QTableWidget(0, 2)
        self.load_values.setHorizontalHeaderLabels(["Component", "Value"])
        self.load_values.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.load_values.setMaximumHeight(245)
        form.addRow(self.load_values)
        self.load_type.currentTextChanged.connect(self.update_load_type)
        self.load_id.currentTextChanged.connect(self.select_existing_load)
        self.load_remove.toggled.connect(self.update_load_visibility)
        self.update_load_type()
        self.populate_load(self.action.get("value", self.known_loads.get(self.action.get("id"), {})))
        self.update_load_visibility()

    def update_load_visibility(self, *_):
        removing = self.load_remove.isChecked()
        for widget in (self.load_type, self.load_pattern, self.load_host, self.load_coord,
                       self.load_direction, self.load_values, self.load_point_moment,
                       self.load_relative, self.load_projected):
            widget.setVisible(not removing)
            label = self.load_form.labelForField(widget)
            if label is not None:
                label.setVisible(not removing)
        if not removing:
            self.update_load_type(reset_values=False)

    def _build_pattern(self):
        self.pattern_panel, form = self._panel()
        self.pattern_name = ScrollComboBox()
        self.pattern_name.addItems([p["name"] for p in self.raw.get("load_patterns", [])])
        self.pattern_name.setCurrentText(self.action.get("name", ""))
        form.addRow("Pattern", self.pattern_name)
        self.pattern_factor = QLineEdit(str(self.action.get("factor", 1.)))
        form.addRow("Cumulative factor", self.pattern_factor)
        form.addRow(QLabel("Replaces this pattern's factor; it does not add it repeatedly at later stages."))

    def update_load_type(self, _=None, *, reset_values=True):
        kind = self.load_type.currentData()
        if reset_values:
            self.load_direction.clear()
            self.load_direction.addItems(["Gravity", "Global X", "Global Y", "Global Z", "Local 1", "Local 2", "Local 3"]
                                        if kind == "area_uniform" else ["X", "Y", "Z", "Gravity", "1", "2", "3"])
            self.load_values.setRowCount(len(self.LOAD_FIELDS[kind]))
            for row, (key, text) in enumerate(self.LOAD_FIELDS[kind]):
                label = QTableWidgetItem(text)
                label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
                label.setData(Qt.ItemDataRole.UserRole, key)
                self.load_values.setItem(row, 0, label)
                self.load_values.setItem(row, 1, QTableWidgetItem("0"))
            family = ("nodes" if kind in ("nodal", "ground_displacement") else
                      "elements" if kind.startswith("member_") else
                      "area_elements" if kind.startswith("area_") else "cables")
            self.load_host.clear()
            for host in self.raw.get(family, []):
                self.load_host.addItem(str(host.get("label", host["id"])), host["id"])
        for field, visible in ((self.load_coord, kind not in ("nodal", "ground_displacement", "area_gravity")),
                               (self.load_direction, kind in ("member_point", "area_uniform", "cable_dist"))):
            field.setVisible(visible)
            self.load_form.labelForField(field).setVisible(visible)
        self.load_relative.setVisible(kind == "member_point")
        self.load_point_moment.setVisible(kind == "member_point")
        self.load_projected.setVisible(kind == "member_dist")

    def populate_load(self, value):
        if not value:
            return
        kind = value.get("type", "nodal")
        if kind not in self.LOAD_FIELDS:
            return
        self.load_type.setCurrentIndex(self.load_type.findData(kind))
        self.load_pattern.setCurrentText(value.get("pattern", ""))
        host = value.get("node_id", value.get("element_id", value.get("area_id", value.get("cable_id"))))
        self.load_host.setCurrentIndex(self.load_host.findData(host))
        self.load_coord.setCurrentText(value.get("coord", value.get("coord_system", "Global")))
        direction = value.get("dir", value.get("direction", "Z"))
        if kind == "area_uniform":
            direction = {"X": "Global X", "Y": "Global Y", "Z": "Global Z",
                         "1": "Local 1", "2": "Local 2", "3": "Local 3"}.get(direction, direction)
        self.load_direction.setCurrentText(direction)
        self.load_relative.setChecked(value.get("is_rel", True))
        self.load_point_moment.setChecked(value.get("l_type") == "Moment")
        self.load_projected.setChecked(value.get("projected", False))
        for row in range(self.load_values.rowCount()):
            key = self.load_values.item(row, 0).data(Qt.ItemDataRole.UserRole)
            self.load_values.item(row, 1).setText(str(value.get(key, 0.)))

    def select_existing_load(self, identity):
        self.populate_load(self.known_loads.get(identity, {}))

    def update_kind(self, _=None):
        op = self.kind.currentData()
        index = {"activate": 0, "remove": 0, "support": 1, "constraint": 2,
                 "property": 3, "load": 4, "pattern": 5}[op]
        self.panels.setCurrentIndex(index)
        self.target_button.setVisible(op in ("activate", "remove", "support", "constraint", "property"))
        count = len(self.node_ids if op in ("support", "constraint") else self.targets)
        self.target_button.setText(f"Select {'joints' if op in ('support', 'constraint') else 'objects'}… ({count})")
        if op == "property":
            families = {str(target).split(":", 1)[0] for target in self.targets}
            relevant = {"material": bool(families & {"elements", "area_elements", "cables", "tendons"}),
                        "section": "elements" in families, "area": "area_elements" in families,
                        "link": "links" in families}
            for (group, _key), field in self.property_fields.items():
                visible = not families or relevant[group] or bool(field.text().strip())
                field.setVisible(visible)
                self.property_form.labelForField(field).setVisible(visible)
            for field in self.link_stiffness:
                visible = not families or relevant["link"] or bool(field.text().strip())
                field.setVisible(visible)
                self.property_form.labelForField(field).setVisible(visible)

    def choose_targets(self):
        nodes = self.kind.currentData() in ("support", "constraint")
        dialog = StageTargetDialog(self.raw, self.node_ids if nodes else self.targets, self, nodes=nodes)
        if dialog.exec():
            if nodes:
                self.node_ids = dialog.selected()
            else:
                self.targets = dialog.selected()
            self.update_kind()

    def get_data(self):
        op = self.kind.currentData()
        result = {"op": op}
        if op in ("activate", "remove", "property"):
            if not self.targets:
                raise ValueError("Select at least one object.")
            result["targets"] = list(self.targets)
        if op in ("support", "constraint"):
            if not self.node_ids and not (op == "constraint" and self.constraint_remove.isChecked()):
                raise ValueError("Select at least one joint.")
            result["node_ids"] = list(self.node_ids)
        if op == "support":
            result["restraints"] = [check.isChecked() for check in self.restraints]
            if self.change_springs.isChecked():
                result["spring_matrix"] = [[_number(self.spring_table.item(r, c).text(),
                    f"Spring {DOFS[r]}/{DOFS[c]}") for c in range(6)] for r in range(6)]
            if self.change_imposed.isChecked():
                result["imposed"] = [_number(field.text(), dof) for field, dof in zip(self.imposed, DOFS)]
        elif op == "constraint":
            result.update(name=self.constraint_name.currentText().strip(),
                          axis=self.constraint_axis.currentText(), remove=self.constraint_remove.isChecked())
            if not result["name"]:
                raise ValueError("Enter a constraint name.")
        elif op == "property":
            for (group, key), field in self.property_fields.items():
                if field.text().strip():
                    result.setdefault(group, {})[key] = _number(field.text(), key)
            if any(field.text().strip() for field in self.link_stiffness):
                result.setdefault("link", {})["stiffness"] = [_number(field.text(), dof)
                    for field, dof in zip(self.link_stiffness, DOFS)]
            if len(result) == 2:
                raise ValueError("Enter at least one explicit property change.")
        elif op == "pattern":
            result.update(name=self.pattern_name.currentText(),
                          factor=_number(self.pattern_factor.text(), "Pattern factor"))
        elif op == "load":
            identity = self.load_id.currentText().strip()
            if not identity:
                raise ValueError("Enter a load identity.")
            result["id"] = identity
            if self.load_remove.isChecked():
                result["remove"] = True
                return result
            kind = self.load_type.currentData()
            value = {"type": kind, "pattern": self.load_pattern.currentText()}
            host = self.load_host.currentData()
            if host is None:
                raise ValueError("Select an existing load host.")
            field = ("node_id" if kind in ("nodal", "ground_displacement") else
                     "element_id" if kind.startswith("member_") else
                     "area_id" if kind.startswith("area_") else "cable_id")
            value[field] = host
            for row in range(self.load_values.rowCount()):
                key = self.load_values.item(row, 0).data(Qt.ItemDataRole.UserRole)
                value[key] = _number(self.load_values.item(row, 1).text(), key)
            if kind not in ("nodal", "ground_displacement"):
                value["coord_system" if kind == "cable_dist" else "coord"] = self.load_coord.currentText()
            if kind == "member_dist":
                value["projected"] = self.load_projected.isChecked()
            if kind == "member_point":
                value.update(dir=self.load_direction.currentText(), is_rel=self.load_relative.isChecked(),
                             l_type="Moment" if self.load_point_moment.isChecked() else "Force")
            if kind in ("area_uniform", "cable_dist"):
                value["direction"] = self.load_direction.currentText()
            if kind == "cable_dist":
                value["load_type"] = "Force"
            result["value"] = value
        return result

    def accept(self):
        try:
            self.result_action = self.get_data()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid stage action", str(exc))
            return
        super().accept()


class StageEditorDialog(QDialog):
    def __init__(self, model, raw, stage=None, parent=None, *, known_loads=None, embedded=False,
                 allow_frozen=True):
        super().__init__(parent)
        self.model, self.raw = model, raw
        self.stage = copy.deepcopy(stage or {"id": str(uuid4()), "name": "Stage 1",
                            "method": "Linear Static", "settings": {}, "actions": []})
        self.known_loads = known_loads or {}
        self.setWindowTitle("Edit stage")
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        else:
            _fit(self)
        layout = QVBoxLayout(self)
        if embedded:
            layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.name = QLineEdit(self.stage["name"])
        form.addRow("Name", self.name)
        self.method = ScrollComboBox()
        self.method.addItems(METHODS)
        self.method.setCurrentText(self.stage["method"])
        form.addRow("Method", self.method)
        self.frozen_history = QCheckBox("Frozen-history linearization after a nonlinear stage")
        self.frozen_history.setChecked(bool(self.stage.get("settings", {}).get("frozen_history", False)))
        self.frozen_history.setVisible(allow_frozen and self.method.currentText() == "Linear Static")
        self.method.currentTextChanged.connect(lambda method: self.frozen_history.setVisible(allow_frozen and method == "Linear Static"))
        form.addRow(self.frozen_history)
        self.settings_button = QPushButton("Analysis settings…")
        self.settings_button.clicked.connect(self.edit_settings)
        form.addRow(self.settings_button)
        layout.addLayout(form)
        layout.addWidget(QLabel("Actions · applied once, from top to bottom"))
        self.empty_actions = QLabel("No actions yet. Add an action to change the model or loading.\nThis stage can also solve the current model without changes.")
        self.empty_actions.setWordWrap(True)
        layout.addWidget(self.empty_actions)
        self.actions = QListWidget()
        self.actions.setAlternatingRowColors(True)
        self.actions.itemDoubleClicked.connect(self.edit_action)
        layout.addWidget(self.actions, 1)
        row = QHBoxLayout()
        self.action_buttons = []
        for label, method in (("Add action…", self.add_action), ("Edit…", self.edit_action),
                              ("Copy", self.copy_action), ("Delete", self.delete_action),
                              ("Move up", lambda: self.move_action(-1)), ("Move down", lambda: self.move_action(1))):
            button = QPushButton(label)
            if label == "Add action…":
                button.setObjectName("primary")
            if label == "Delete":
                button.setObjectName("danger")
            if label.startswith("Move"):
                button.setMinimumWidth(0)
            button.clicked.connect(method)
            row.addWidget(button)
            self.action_buttons.append(button)
        layout.addLayout(row)
        layout.addWidget(DetailsPanel(text="Stage settings control the equilibrium sub-analysis. "
            "Stage actions, nonlinear load steps, and equilibrium iterations are separate. "
            "Only an accepted converged state starts the next stage. Linear stages retain total "
            "deformation and do not enable P–Delta. Mixed methods require a supported declared linearization."))
        if not embedded:
            _buttons(self, layout)
        self.actions.currentRowChanged.connect(self.update_action_controls)
        self.refresh_actions()

    def update_action_controls(self, *_):
        index = self.actions.currentRow()
        for button in self.action_buttons[1:4]:
            button.setEnabled(index >= 0)
        self.action_buttons[4].setEnabled(index > 0)
        self.action_buttons[5].setEnabled(0 <= index < self.actions.count() - 1)
        self.empty_actions.setVisible(self.actions.count() == 0)

    def refresh_actions(self, selected=0):
        self.actions.clear()
        for action in self.stage["actions"]:
            item = QListWidgetItem(describe_action(action))
            item.setToolTip(describe_action(action))
            item.setSizeHint(QSize(0, 32))
            self.actions.addItem(item)
        if self.actions.count():
            self.actions.setCurrentRow(min(max(selected, 0), self.actions.count() - 1))
        self.update_action_controls()
        callback = getattr(self, "on_changed", None)
        if callback:
            callback()

    def add_action(self):
        dialog = StageActionDialog(self.raw, parent=self, known_loads=self.known_loads)
        if dialog.exec():
            self.stage["actions"].append(dialog.result_action)
            self.refresh_actions(len(self.stage["actions"]) - 1)

    def edit_action(self, *_):
        index = self.actions.currentRow()
        if index < 0:
            return
        dialog = StageActionDialog(self.raw, self.stage["actions"][index], self, known_loads=self.known_loads)
        if dialog.exec():
            self.stage["actions"][index] = dialog.result_action
            self.refresh_actions(index)

    def copy_action(self):
        index = self.actions.currentRow()
        if index >= 0:
            self.stage["actions"].insert(index + 1, copy.deepcopy(self.stage["actions"][index]))
            self.refresh_actions(index + 1)

    def delete_action(self):
        index = self.actions.currentRow()
        if index >= 0:
            self.stage["actions"].pop(index)
            self.refresh_actions(index)

    def move_action(self, direction):
        index = self.actions.currentRow()
        other = index + direction
        if 0 <= other < len(self.stage["actions"]) and index >= 0:
            actions = self.stage["actions"]
            actions[index], actions[other] = actions[other], actions[index]
            self.refresh_actions(other)

    def edit_settings(self):
        from app.dialogs.load_case_dialog import LoadCaseDetailDialog
        case = LoadCase(self.name.text().strip() or "Stage", self.method.currentText())
        settings = self.stage.get("settings", {})
        for key, value in settings.items():
            if key == "nl_params":
                for field, parameter in value.items():
                    setattr(case, field, copy.deepcopy(parameter))
            elif hasattr(case, key):
                setattr(case, key, copy.deepcopy(value))
        dialog = LoadCaseDetailDialog(self.model, case, self, is_new=False)
        dialog.original_name = case.name
        dialog.input_name.setEnabled(False)
        dialog.combo_type.clear()
        dialog.combo_type.addItems(METHODS)
        dialog.combo_type.setCurrentText(case.case_type)
        dialog.group_loads.hide()
        dialog.grp_stiffness.hide()
        dialog.combo_type.currentTextChanged.connect(lambda _: (dialog.group_loads.hide(), dialog.grp_stiffness.hide()))
        if dialog.exec():
            configured = dialog.get_data()
            self.method.setCurrentText(configured.case_type)
            defaults = vars(LoadCase("Stage"))
            ignored = {"name", "case_type", "loads", "mass_source", "continue_from_case", "stages",
                       "staged_initial_active", "modal_case", "num_modes", "modal_fiber_hinges", "ltha_loads"}
            new_settings = {field: copy.deepcopy(getattr(configured, field)) for field in ("geom_nonlin", "opensees")}
            new_settings["nl_params"] = {field: copy.deepcopy(getattr(configured, field))
                for field in defaults if field not in ignored | {"geom_nonlin", "opensees"} and hasattr(configured, field)}
            new_settings["nl_params"]["continue_from_case"] = None
            self.stage["settings"] = new_settings

    def draft_data(self):
        """Keep incomplete inline edits when switching stages; validate on Save."""
        stage = copy.deepcopy(self.stage)
        stage.update(name=self.name.text().strip(), method=self.method.currentText())
        if stage["method"] == "Linear Static" and (
                self.stage["method"] != "Linear Static" or "geom_nonlin" in stage.get("settings", {})):
            stage.setdefault("settings", {})["geom_nonlin"] = "None"
        if self.frozen_history.isChecked():
            stage.setdefault("settings", {})["frozen_history"] = True
        else:
            stage.setdefault("settings", {}).pop("frozen_history", None)
        return stage

    def get_data(self):
        stage = self.draft_data()
        if not stage["name"]:
            raise ValueError("Enter a stage name.")
        return stage

    def accept(self):
        try:
            self.stage = self.get_data()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid stage", str(exc))
            return
        super().accept()


class StagedAnalysisDialog(QDialog):
    def __init__(self, model, case, parent=None, *, raw=None, embedded=False):
        super().__init__(parent)
        self.model, self.case = model, copy.deepcopy(case)
        self.raw = raw if raw is not None else model_raw(model)
        self.initial_active = list(getattr(case, "staged_initial_active", []))
        self.stages = copy.deepcopy(getattr(case, "stages", []))
        self.stage_editor = None
        self._editing_index = None
        self.setWindowTitle("Staged Analysis")
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        else:
            _fit(self, 1080, 720)
        layout = QVBoxLayout(self)
        if embedded:
            layout.setContentsMargins(0, 0, 0, 0)
        initial_row = QHBoxLayout()
        self.initial_summary = QLabel()
        self.initial_summary.setWordWrap(True)
        initial_row.addWidget(self.initial_summary, 1)
        self.initial_button = QPushButton()
        self.initial_button.setText("Choose objects…")
        self.initial_button.clicked.connect(self.edit_initial)
        initial_row.addWidget(self.initial_button)
        layout.addLayout(initial_row)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(self.splitter, 1)
        sequence = QWidget()
        sequence_layout = QVBoxLayout(sequence)
        sequence_layout.setContentsMargins(0, 0, 10, 0)
        self.sequence_summary = QLabel()
        sequence_layout.addWidget(self.sequence_summary)
        self.list = QListWidget()
        self.list.setMinimumWidth(200)
        self.list.setAlternatingRowColors(True)
        self.list.currentRowChanged.connect(self.select_stage)
        sequence_layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.stage_buttons = []
        for label, method in (("Add stage", self.add_stage), ("Copy", self.copy_stage), ("Delete", self.delete_stage)):
            button = QPushButton(label)
            if label == "Add stage":
                button.setObjectName("primary")
            if label == "Delete":
                button.setObjectName("danger")
            button.setMinimumWidth(0)
            button.clicked.connect(method)
            row.addWidget(button)
            self.stage_buttons.append(button)
        sequence_layout.addLayout(row)
        row = QHBoxLayout()
        for label, direction in (("Move up", -1), ("Move down", 1)):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, value=direction: self.move_stage(value))
            row.addWidget(button)
            self.stage_buttons.append(button)
        sequence_layout.addLayout(row)
        self.splitter.addWidget(sequence)
        self.editor_host = QWidget()
        self.editor_layout = QVBoxLayout(self.editor_host)
        self.editor_layout.setContentsMargins(10, 0, 0, 0)
        self.empty_stages = QLabel("Build your stage sequence\n\nAdd a stage, name it, and choose the actions to apply.\nThe stages run in the order shown on the left.")
        self.empty_stages.setWordWrap(True)
        self.empty_stages.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.editor_layout.addWidget(self.empty_stages, 1)
        self.splitter.addWidget(self.editor_host)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([280, 720])
        layout.addWidget(DetailsPanel(text="Choose the initial active objects explicitly. Base supports "
            "and the case's initial pattern factors apply at the start. Objects absent from the active set "
            "remain available for later activation. Actions and loads persist cumulatively. No durations, "
            "age laws, or time-dependent effects are included. Removal removes hosted loads and selfweight; "
            "independent joint loads remain. Earlier accepted model and result snapshots are immutable."))
        layout.addWidget(DetailsPanel("Backend capabilities", text=
            "Native: elastic frames, FEM areas/shells, physical elastic links and joint springs; "
            "cables use the existing static bridge with positive physical section stiffness, joint loads "
            "and generated selfweight; cable distributed-load assignments are guarded. Tendons "
            "are rejected because the native tendon-load generator is unavailable. Nonlinear stages "
            "use existing formulations: P–Delta/material-only frame stages keep areas/links/springs elastic; Large Displacements "
            "requires the verified frame/cable corotational formulation. Frozen-history linearization "
            "has additional transition guards.\n\nOpenSees: the existing frame and joint-spring "
            "formulations plus diagonal zero-length elastic links. Areas, cables, tendons, finite-length "
            "links and unsupported release/coupling combinations reject before execution. Nonlinear "
            "stages use load control and the existing material/geometric driver. Compatible committed "
            "history persists; incompatible property/history transitions reject.\n\nThe complete "
            "stage sequence is validated against the selected backend before execution. Driver-specific "
            "unsupported controls are rejected rather than silently omitted."))
        if not embedded:
            _buttons(self, layout)
        self.refresh()

    def _save_inline(self):
        if self.stage_editor is not None and self._editing_index is not None:
            if 0 <= self._editing_index < len(self.stages):
                self.stages[self._editing_index] = self.stage_editor.draft_data()

    def update_stage_label(self):
        if self.stage_editor is None or self._editing_index is None:
            return
        index = self._editing_index
        item = self.list.item(index)
        if item is not None:
            stage = self.stage_editor.draft_data()
            count = len(stage.get("actions", []))
            item.setText(f"{index + 1}. {stage['name'] or 'Untitled stage'}\n{stage['method']} · {count} actions")
            item.setToolTip("\n".join(describe_action(action) for action in stage.get("actions", [])) or "No model changes")

    def select_stage(self, index):
        self._save_inline()
        if self.stage_editor is not None:
            self.editor_layout.removeWidget(self.stage_editor)
            self.stage_editor.hide()
            self.stage_editor.deleteLater()
            self.stage_editor = None
        self._editing_index = index if 0 <= index < len(self.stages) else None
        self.empty_stages.setVisible(self._editing_index is None)
        if self._editing_index is not None:
            editor = StageEditorDialog(self.model, self.raw, self.stages[index], self.editor_host,
                                       known_loads=self.known_loads(), embedded=True,
                                       allow_frozen=bool(self.stages[index].get("settings", {}).get("frozen_history")) or
                                           any(stage["method"] == "Nonlinear Static" for stage in self.stages[:index]))
            self.stage_editor = editor
            self.editor_layout.addWidget(editor, 1)
            editor.on_changed = self.update_stage_label
            editor.name.textChanged.connect(self.update_stage_label)
            editor.method.currentTextChanged.connect(self.update_stage_label)
        self.update_stage_controls()

    def update_stage_controls(self):
        index = self.list.currentRow()
        self.stage_buttons[1].setEnabled(index >= 0)
        self.stage_buttons[2].setEnabled(index >= 0)
        self.stage_buttons[3].setEnabled(index > 0)
        self.stage_buttons[4].setEnabled(0 <= index < len(self.stages) - 1)

    def known_loads(self):
        loads = {}
        for stage in self.stages:
            for action in stage.get("actions", []):
                if action.get("op") == "load" and "value" in action:
                    loads[action["id"]] = action["value"]
        return loads

    def refresh(self, selected=0):
        # Callers mutate the sequence after saving the previous editor.
        self._editing_index = None
        counts = []
        for family, title in FAMILIES.items():
            count = sum(str(identity).startswith(family + ":") for identity in self.initial_active)
            if count:
                counts.append(f"{count} {title.lower()}")
        self.initial_summary.setText("Initially active · " + (", ".join(counts) or "No objects. Activate objects in a stage to add them."))
        self.sequence_summary.setText(f"Stage sequence · {len(self.stages)} stages")
        self.list.blockSignals(True)
        self.list.clear()
        for index, stage in enumerate(self.stages):
            item = QListWidgetItem(f"{index + 1}. {stage['name'] or 'Untitled stage'}\n{stage['method']} · {len(stage.get('actions', []))} actions")
            item.setSizeHint(QSize(0, 58))
            item.setToolTip("\n".join(describe_action(action) for action in stage.get("actions", [])) or "No model changes")
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(min(max(selected, 0), self.list.count() - 1))
        self.list.blockSignals(False)
        self.select_stage(self.list.currentRow())

    def edit_initial(self):
        self._save_inline()
        dialog = StageTargetDialog(self.raw, self.initial_active, self)
        if dialog.exec():
            self.initial_active = dialog.selected()
            self.refresh(self.list.currentRow())

    def add_stage(self):
        self._save_inline()
        stage = {"id": str(uuid4()), "name": f"Stage {len(self.stages) + 1}",
                 "method": "Linear Static", "settings": {}, "actions": []}
        self.stages.append(stage)
        self.refresh(len(self.stages) - 1)

    def edit_stage(self, *_):
        index = self.list.currentRow()
        if index < 0:
            return
        if self.stage_editor is not None:
            self.stage_editor.name.setFocus()
            self.stage_editor.name.selectAll()

    def copy_stage(self):
        self._save_inline()
        index = self.list.currentRow()
        if index >= 0:
            stage = copy.deepcopy(self.stages[index])
            stage.update(id=str(uuid4()), name=stage["name"] + " (Copy)")
            self.stages.insert(index + 1, stage)
            self.refresh(index + 1)

    def delete_stage(self):
        self._save_inline()
        index = self.list.currentRow()
        if index >= 0:
            self.stages.pop(index)
            self.refresh(index)

    def move_stage(self, direction):
        self._save_inline()
        index = self.list.currentRow()
        other = index + direction
        if index >= 0 and 0 <= other < len(self.stages):
            self.stages[index], self.stages[other] = self.stages[other], self.stages[index]
            self.refresh(other)

    def get_data(self):
        self._save_inline()
        case = copy.deepcopy(self.case)
        case.case_type = "Staged Analysis"
        case.staged_initial_active = list(self.initial_active)
        case.stages = copy.deepcopy(self.stages)
        return case

    def accept(self):
        case = self.get_data()
        try:
            from core.staged_analysis import validate_staged_case
            validate_staged_case(self.raw, {
                "name": case.name, "type": "Staged Analysis", "loads": case.loads,
                "staged_initial_active": case.staged_initial_active, "stages": case.stages},
                self.raw.get("info", {}).get("analysis_engine", "native"))
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Invalid staged analysis", str(exc))
            return
        self.case = case
        super().accept()


class _StagedCaseEdit(QUndoCommand):
    def __init__(self, model, before, after, owner, text):
        super().__init__(text)
        self.model, self.before, self.after, self.owner = model, before, after, owner

    def _apply(self, state):
        from core.api.transactions import invalidate_results
        state.apply(self.model)
        invalidate_results(self.model)
        if self.owner is not None and getattr(self.owner, "model", self.model) is self.model:
            callback = getattr(self.owner, "_on_cli_inputs_changed", None)
            if callback:
                callback()

    def undo(self):
        self._apply(self.before)

    def redo(self):
        self._apply(self.after)


def commit_staged_case(model, case, old_name=None, owner=None):
    """One atomic desktop Undo boundary, retaining pre-existing case identity."""
    from core.api.transactions import commit_edit
    window = owner
    while window is not None and not hasattr(window, "undo_stack"):
        window = window.parent() if hasattr(window, "parent") else None

    def edit(candidate):
        if case is None:
            del candidate.load_cases[old_name]
            return
        if case.name != old_name and case.name in candidate.load_cases:
            raise ValueError(f"Load case {case.name!r} already exists.")
        if old_name in candidate.load_cases:
            existing = candidate.load_cases.pop(old_name)
            existing.__dict__.clear()
            existing.__dict__.update(copy.deepcopy(vars(case)))
            candidate.load_cases[case.name] = existing
        else:
            candidate.load_cases[case.name] = copy.deepcopy(case)

    _, before, after = commit_edit(model, edit)
    if window is not None:
        window.undo_stack.push(_StagedCaseEdit(model, before, after, window,
                              "Delete Staged Analysis" if case is None else "Edit Staged Analysis"))
    else:
        from core.api.transactions import invalidate_results
        invalidate_results(model)
