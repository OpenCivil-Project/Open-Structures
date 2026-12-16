"""
Concrete Reinforcement dialog for Rectangular, Circular, and Trapezoidal
frame sections. Data-only: stores/loads a ReinforcementData object on the
parent section. No fiber generation, no rebar visualization — see
core/properties.py:ReinforcementData for the schema and the
architecture notes in that module's docstring.

Opened from AddSectionDialog via the "Concrete Reinforcement..." button
on the Rectangular / Circular / Trapezoidal pages. `config` ("rectangular"
or "circular") is passed in by the caller and matches the section shape —
it is NOT user-editable here, since a rectangular/trapezoidal section
always gets a rectangular perimeter bar pattern and a circular section
always gets a circular one.
"""
import json
import math
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit,
    QComboBox, QGroupBox, QRadioButton, QButtonGroup, QPushButton,
    QStackedWidget, QMessageBox, QScrollArea, QFrame, QPlainTextEdit,
    QTableWidget, QTableWidgetItem, QHeaderView, QCheckBox, QWidget, QInputDialog
)
from PyQt6.QtCore import Qt, QPointF
from PyQt6.QtGui import QGuiApplication, QPainter, QPen, QColor
from core.properties import ReinforcementData
from core.units import LENGTH_SCALES
from core.reinforcement_geometry import (RJ_LAYOUT, RJ_NOTE, OPEN_TIE_LAYOUT, OPEN_TIE_NOTE,
                                         STALE_HOOPS_NOTE, hoop_paths_span_core,
                                         j_hook_stations, longitudinal_bar_gaps)
from core.mander_model import effective_leg_count, EFFECTIVE_LEGS_HELP
from app.ui.theme import apply_dialog_style
from app.ui.details_panel import DetailsPanel


def parse_tie_paths(text, length_scale=1.0):
    """Read optional closed hoop polygons, converting displayed lengths to SI."""
    if not text.strip():
        return []
    try:
        raw = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValueError("Tie hoop paths must be valid JSON: a list of polygon point lists") from exc
    if not isinstance(raw, list):
        raise ValueError("Tie hoop paths must be a list of polygons")
    paths = []
    for index, polygon in enumerate(raw, 1):
        if not isinstance(polygon, list) or len(polygon) < 3:
            raise ValueError(f"Tie hoop path {index} needs at least three corners")
        points = []
        for point in polygon:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError(f"Tie hoop path {index} needs [x, y] coordinate pairs")
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   or not math.isfinite(value) for value in point):
                raise ValueError(f"Tie hoop path {index} coordinates must be finite numbers")
            points.append([float(point[0]) / length_scale, float(point[1]) / length_scale])
        if len({tuple(point) for point in points}) < 3:
            raise ValueError(f"Tie hoop path {index} needs at least three distinct corners")
        paths.append(points)
    return paths


def format_tie_paths(paths, length_scale=1.0):
    if not paths:
        return ""
    display = [[[float(x) * length_scale, float(y) * length_scale] for x, y in path]
               for path in paths]
    return json.dumps(display, separators=(", ", ": "))


def parse_tie_supported(text, count=0):
    """Displayed bar numbers are one-based; stored station indices are zero-based."""
    if not text.strip():
        return []
    try:
        numbers = [int(token.strip()) for token in text.split(",")]
    except ValueError as exc:
        raise ValueError("Supported bar numbers must be comma-separated whole numbers") from exc
    if any(number < 1 or (count > 0 and number > count) for number in numbers):
        raise ValueError("Supported bar numbers must be between 1 and the face bar count")
    if len(set(numbers)) != len(numbers):
        raise ValueError("Supported bar numbers must not repeat")
    if count > 0 and (1 not in numbers or count not in numbers):
        raise ValueError("Supported bar numbers must include both corner bars (1 and the face bar count)")
    return sorted(number - 1 for number in numbers)


def format_tie_supported(indices):
    return ", ".join(str(int(index) + 1) for index in indices)


class TieHoopPlot(QWidget):
    """Small coordinate preview of the hoop centerline polygons being edited."""
    COLORS = ("#2979ff", "#f57c00", "#00897b", "#8e24aa")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.paths = []
        self.core_dims = None
        self.setMinimumHeight(180)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#ffffff"))
        dims = self.core_dims or (0, 0)
        max_x = max([dims[0], 1e-9] + [x for path in self.paths for x, _ in path])
        max_y = max([dims[1], 1e-9] + [y for path in self.paths for _, y in path])
        scale = min((self.width() - 70) / max_x, (self.height() - 40) / max_y)
        origin_x, origin_y = 35, self.height() - 22

        def point(x, y):
            return QPointF(origin_x + x * scale, origin_y - y * scale)

        if self.core_dims:
            painter.setPen(QPen(QColor("#b0b0b0"), 1, Qt.PenStyle.DashLine))
            corners = [(0,0),(dims[0],0),(dims[0],dims[1]),(0,dims[1]),(0,0)]
            for left, right in zip(corners, corners[1:]):
                painter.drawLine(point(*left), point(*right))
        for number, path in enumerate(self.paths):
            if len(path) < 2:
                continue
            painter.setPen(QPen(QColor(self.COLORS[number % len(self.COLORS)]), 2))
            for left, right in zip(path, path[1:] + path[:1]):
                painter.drawLine(point(*left), point(*right))
            painter.drawText(point(*path[0]) + QPointF(4, -4), str(number + 1))
        painter.setPen(QColor("#333333"))
        painter.drawText(4, self.height() - 5, "0")
        painter.drawText(self.width() - 20, self.height() - 5, "X")
        painter.drawText(4, 15, "Y")


class TieHoopGeometryDialog(QDialog):
    """Edit all actual hoop centerline points in a table with a drawn preview."""
    def __init__(self, paths, core_dims=None, length_scale=1.0, length_unit="m", parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Tie Hoop Geometry")
        self.resize(640, 620)
        self.core_dims = core_dims
        self.length_scale = length_scale
        self.result_paths = None
        root = QVBoxLayout(self)
        note = QLabel("Enter each hoop's corners in order, measured from the core lower-left corner. "
                      "Every hoop closes automatically. Include all actual hoops; templates are editable proposals.")
        note.setWordWrap(True)
        root.addWidget(note)
        templates = QHBoxLayout()
        self.outer_button = QPushButton("Add outer hoop")
        self.overlap_button = QPushButton("Add two overlapping hoops...")
        self.outer_button.clicked.connect(self._add_outer)
        self.overlap_button.clicked.connect(self._add_overlapping)
        for button in (self.outer_button, self.overlap_button):
            button.setEnabled(bool(core_dims and min(core_dims) > 0))
            templates.addWidget(button)
        root.addLayout(templates)
        self.plot = TieHoopPlot()
        self.plot.core_dims = core_dims
        root.addWidget(self.plot)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Hoop", f"X [{length_unit}]", f"Y [{length_unit}]"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._refresh)
        root.addWidget(self.table, 1)
        edit_buttons = QHBoxLayout()
        add_vertex = QPushButton("Add corner")
        remove = QPushButton("Remove selected corners")
        add_vertex.clicked.connect(self._add_corner)
        remove.clicked.connect(self._remove_rows)
        edit_buttons.addWidget(add_vertex)
        edit_buttons.addWidget(remove)
        root.addLayout(edit_buttons)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        done = QHBoxLayout()
        save = QPushButton("Apply geometry")
        cancel = QPushButton("Cancel")
        save.clicked.connect(self._apply)
        cancel.clicked.connect(self.reject)
        done.addWidget(save)
        done.addWidget(cancel)
        root.addLayout(done)
        self._append_paths(paths)

    def _append_paths(self, paths):
        start = self._next_hoop_number()
        self.table.blockSignals(True)
        for number, path in enumerate(paths, start):
            for x, y in path:
                row = self.table.rowCount()
                self.table.insertRow(row)
                for column, value in enumerate((number, x * self.length_scale, y * self.length_scale)):
                    text = str(value) if column == 0 else format(value, ".17g")
                    self.table.setItem(row, column, QTableWidgetItem(text))
        self.table.blockSignals(False)
        self._refresh()

    def _paths(self, require_complete=True):
        groups = {}
        for row in range(self.table.rowCount()):
            values = [self.table.item(row, column).text() if self.table.item(row, column) else ""
                      for column in range(3)]
            try:
                number = int(values[0])
                x, y = float(values[1]) / self.length_scale, float(values[2]) / self.length_scale
                if number < 1 or not math.isfinite(x) or not math.isfinite(y):
                    raise ValueError
                if x < 0 or y < 0:
                    raise ValueError
                if self.core_dims and (x > self.core_dims[0] + 1e-12 or y > self.core_dims[1] + 1e-12):
                    raise ValueError
            except ValueError as exc:
                raise ValueError(f"Corner row {row + 1}: use a positive hoop number and finite coordinates inside the core") from exc
            groups.setdefault(number, []).append([x, y])
        paths = [groups[key] for key in sorted(groups)]
        if require_complete:
            return parse_tie_paths(format_tie_paths(paths))
        return paths

    def _refresh(self, *_):
        try:
            self.plot.paths = self._paths(require_complete=False)
            self.status.setText("Hoops close automatically; colored numbers identify each hoop.")
        except ValueError as exc:
            self.status.setText(str(exc))
            self.plot.paths = []
        self.plot.update()

    def _add_outer(self):
        bc, hc = self.core_dims
        self._append_paths([[[0,0],[bc,0],[bc,hc],[0,hc]]])

    def _add_overlapping(self):
        overlap, accepted = QInputDialog.getDouble(self, "Overlapping hoops", "Overlap [% of core width]", 33.333, 1, 99, 2)
        if accepted:
            self.add_overlapping_template(overlap / 100)

    def add_overlapping_template(self, fraction):
        bc, hc = self.core_dims
        half = bc * (1 + fraction) / 2
        self._append_paths([[[0,0],[half,0],[half,hc],[0,hc]],
                            [[bc-half,0],[bc,0],[bc,hc],[bc-half,hc]]])

    def _add_corner(self):
        row = self.table.currentRow()
        selected = self.table.item(row, 0) if row >= 0 else None
        hoop = selected.text() if selected else str(self._next_hoop_number())
        index = self.table.rowCount()
        self.table.insertRow(index)
        for column, value in enumerate((hoop, "0", "0")):
            self.table.setItem(index, column, QTableWidgetItem(value))

    def _next_hoop_number(self):
        numbers = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                try:
                    numbers.append(int(item.text()))
                except ValueError:
                    pass
        return max(numbers, default=0) + 1

    def _remove_rows(self):
        for row in sorted({item.row() for item in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)
        self._refresh()

    def _apply(self):
        try:
            self.result_paths = self._paths()
            if self.result_paths and self.core_dims:
                from core.opensees_port.os_confinement import _path_ratios
                _path_ratios(self.result_paths, *self.core_dims, 1.0, 1.0)
        except ValueError as exc:
            QMessageBox.warning(self, "Tie Hoop Geometry", str(exc))
            return
        self.accept()


class AdvancedTieGeometryDialog(QDialog):
    """Transactional editor shared by preview geometry and section reinforcement."""
    def __init__(self, paths, supported_x, supported_y, scale, core_dims, counts,
                 calculator, length_scale=1.0, length_unit="m", parent=None, circular=False, j_hooks=False):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Advanced Tie Geometry")
        self.resize(520, 380 if calculator == "SaatciogluRazvi" and not circular else 260)
        self.core_dims, self.counts = core_dims, counts
        self.length_scale, self.length_unit = length_scale, length_unit
        self.result_data = None
        root = QVBoxLayout(self)
        self.note = QLabel(
            "Mander uses layout and counts; ignores explicit hoop coordinates."
            if calculator == "Mander" else
            "Custom hoops describe confinement. Leave blank to use the section layout.")
        self.note.setToolTip(
            "Enter all physical closed hoops for interlocking ties. Blank paths use the rectangular "
            "leg counts or automatic octagonal geometry. These inputs do not move longitudinal bars "
            "or change the core mesh.")
        self.note.setWordWrap(True)
        if circular:
            self.note.setText("Circular geometry comes from the section's hoop diameter and spacing.")
        if j_hooks:
            self.note.setText(RJ_NOTE + " Enter the documented face-bar numbers, including corners.")
        root.addWidget(self.note)
        self.geometry_button = QPushButton("Edit hoop coordinates...")
        self.geometry_button.clicked.connect(self._edit_paths)
        root.addWidget(self.geometry_button)
        self.paths_edit = QPlainTextEdit(format_tie_paths(paths, length_scale))
        self.paths_edit.setMaximumHeight(130)
        self.raw_toggle = QCheckBox("Show coordinate JSON")
        self.raw_toggle.toggled.connect(self.paths_edit.setVisible)
        root.addWidget(self.raw_toggle)
        root.addWidget(self.paths_edit)
        self.paths_edit.hide()
        self.form = form = QFormLayout()
        self.supported_x = QLineEdit(format_tie_supported(supported_x))
        self.supported_y = QLineEdit(format_tie_supported(supported_y))
        for edit in (self.supported_x, self.supported_y):
            edit.setToolTip("One-based bar numbers separated by commas. Include both face corner bars. "
                            "SR needs these for explicit hoops or nonuniform supports.")
            edit.setEnabled((j_hooks or calculator == "SaatciogluRazvi") and not circular)
        form.addRow("Supported bars on vertical face", self.supported_x)
        form.addRow("Supported bars on horizontal face", self.supported_y)
        for edit in (self.supported_x, self.supported_y):
            form.setRowVisible(edit, (j_hooks or calculator == "SaatciogluRazvi") and not circular)
        self.scale_edit = QLineEdit(str(scale))
        form.addRow("Transverse steel ratio scale", self.scale_edit)
        self.scale_edit.setToolTip("Multiplier on the calculated transverse steel ratio. The default is 1.")
        root.addLayout(form)
        if j_hooks:
            self.paths_edit.clear()
        if calculator == "Mander" or circular or j_hooks:
            for widget in (self.geometry_button, self.raw_toggle, self.paths_edit):
                widget.setEnabled(False)
                widget.hide()
        done = QHBoxLayout()
        apply = QPushButton("Apply")
        cancel = QPushButton("Cancel")
        apply.clicked.connect(self._apply)
        cancel.clicked.connect(self.reject)
        done.addWidget(apply)
        done.addWidget(cancel)
        root.addLayout(done)

    def _edit_paths(self):
        try:
            paths = parse_tie_paths(self.paths_edit.toPlainText(), self.length_scale)
        except ValueError as exc:
            QMessageBox.warning(self, "Tie Geometry", str(exc))
            return
        editor = TieHoopGeometryDialog(paths, self.core_dims, self.length_scale,
                                       self.length_unit, self)
        if editor.exec():
            self.paths_edit.setPlainText(format_tie_paths(editor.result_paths, self.length_scale))

    def _apply(self):
        try:
            paths = parse_tie_paths(self.paths_edit.toPlainText(), self.length_scale)
            if paths and self.core_dims:
                from core.opensees_port.os_confinement import _path_ratios
                _path_ratios(paths, *self.core_dims, 1.0, 1.0)
            sx = parse_tie_supported(self.supported_x.text(), self.counts[0])
            sy = parse_tie_supported(self.supported_y.text(), self.counts[1])
            scale = float(self.scale_edit.text())
            if not math.isfinite(scale) or scale < 0:
                raise ValueError("Transverse steel ratio scale must be finite and nonnegative")
        except ValueError as exc:
            QMessageBox.warning(self, "Tie Geometry", str(exc))
            return
        self.result_data = paths, sx, sy, scale
        self.accept()

def _rebar_materials(model):
    """Material names in the model whose mat_type is 'rebar'."""
    names = [m for m, mat in model.materials.items()
             if getattr(mat, "mat_type", "").lower() == "rebar"]
    return names

class ReinforcementDialog(QDialog):
    def __init__(self, model, config: str, reinforcement: ReinforcementData | None = None, parent=None,
                 core_dims=None, confinement_model="Mander", rectangular_section=True,
                 length_unit: str = "m", length_scale: float | None = None,
                 flanged_beam: bool = False):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Reinforcement Data")
        self.setMinimumWidth(620)
        self.resize(760, 700)

        self.model = model
        self.flanged_beam = bool(flanged_beam)
        self._l_unit = length_unit if length_unit in LENGTH_SCALES else "m"
        self._l_scale = float(length_scale) if length_scale is not None else LENGTH_SCALES[self._l_unit]
        self.directional_covers = rectangular_section and config == "rectangular" and getattr(model, "analysis_engine", "native") == "opensees"
        self._saved_cover3 = getattr(reinforcement, "clear_cover_local3", None)
        self._saved_bar_gaps = {axis: getattr(reinforcement, f"long_bar_gaps_local{axis}", []) for axis in (2, 3)}
        self._saved_layout = getattr(reinforcement, "tie_layout", "rect")
        self.config = config                                                                         
        self.core_dims = core_dims
        self.confinement_model = confinement_model
        # Permit an unchanged legacy incomplete record to round-trip. New or
        # edited OpenSees counts must still provide the required steel input.
        self._original_leg_counts = {
            "3dir": getattr(reinforcement, "num_ties_3dir", None),
            "2dir": getattr(reinforcement, "num_ties_2dir", None),
        }
        self.result_data: ReinforcementData | None = None

        if not getattr(self.model, "rebar_sizes", []):
            import copy
            from app.dialogs.rebar_size_dialog import DEFAULT_REBARS
            self.model.rebar_sizes = copy.deepcopy(DEFAULT_REBARS)
            
        self.rebar_ids = [b["id"] for b in self.model.rebar_sizes]

        root = QVBoxLayout(self)
        root.setSpacing(10)
        root.setContentsMargins(14, 14, 14, 14)

        unit_group = QGroupBox("Input Units")
        unit_group.setToolTip("Dialog-only — project units are not affected")
        unit_layout = QHBoxLayout(unit_group)
        unit_layout.addWidget(QLabel("Length:"))
        self.combo_length = QComboBox()
        self.combo_length.addItems(list(LENGTH_SCALES.keys()))
        self.combo_length.setCurrentText(self._l_unit)
        self.combo_length.currentTextChanged.connect(self._on_length_unit_changed)
        unit_layout.addWidget(self.combo_length)
        unit_layout.addStretch()
        root.addWidget(unit_group)

        mat_group = QGroupBox("Materials")
        mat_form = QFormLayout(mat_group)
        rebar_names = _rebar_materials(model)

        self.combo_long_mat = QComboBox()
        self.combo_long_mat.addItems(rebar_names)
        mat_form.addRow("Longitudinal bars", self.combo_long_mat)

        self.combo_tie_mat = QComboBox()
        self.combo_tie_mat.addItems(rebar_names)
        mat_form.addRow("Ties / hoops", self.combo_tie_mat)

        if not rebar_names:
            note = QLabel("No Rebar-type materials defined yet — add one via\nDefine Materials before setting reinforcement.")
            note.setStyleSheet("color: #b00; font-size: 10px;")
            mat_form.addRow(note)

        root.addWidget(mat_group)

        type_group = QGroupBox("Reinforcement type")
        type_layout = QHBoxLayout(type_group)
        self.radio_column = QRadioButton("Column")
        self.radio_column.setToolTip("Column reinforcement for axial force and biaxial bending (P-M2-M3).")
        self.radio_beam = QRadioButton("Beam")
        self.radio_beam.setToolTip("Beam reinforcement for major-axis bending (M3).")
        self.radio_column.setChecked(True)
        self.design_type_grp = QButtonGroup(self)
        self.design_type_grp.addButton(self.radio_column)
        self.design_type_grp.addButton(self.radio_beam)
        type_layout.addWidget(self.radio_column)
        type_layout.addWidget(self.radio_beam)
        root.addWidget(type_group)

        self.radio_column.toggled.connect(self._on_design_type_changed)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_column_page())
        self.stack.addWidget(self._build_beam_page())
        self._refresh_unit_labels()
                                                                           
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("background: transparent;")
        self.stack.setStyleSheet("background: transparent;")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.stack)
        root.addWidget(scroll, 1)

        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            self.setMaximumHeight(int(screen.availableGeometry().height() * 0.9))

        btn_row = QHBoxLayout()
        btn_ok = QPushButton("OK")
        btn_ok.clicked.connect(self._save)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addStretch()
        btn_row.addWidget(btn_ok)
        btn_row.addWidget(btn_cancel)
        root.addLayout(btn_row)

        if reinforcement:
            self._load(reinforcement)
        if self.flanged_beam:
            self.radio_beam.setChecked(True)
            self.radio_column.setEnabled(False)
            self.stack.setCurrentIndex(1)
            self.slab_group.setVisible(True)

    def _build_column_page(self):
        page = QGroupBox()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        conf_group = QGroupBox("Transverse reinforcement")
        conf_layout = QHBoxLayout(conf_group)
        self.radio_ties = QRadioButton("Ties")
        self.radio_spiral = QRadioButton("Spiral")
        (self.radio_ties if self.config == "rectangular" else self.radio_spiral).setChecked(True)
        if self.config == "rectangular":
            self.radio_spiral.setEnabled(False)                                              
            self.radio_spiral.hide()
        conf_bgrp = QButtonGroup(self)
        conf_bgrp.addButton(self.radio_ties)
        conf_bgrp.addButton(self.radio_spiral)
        conf_layout.addWidget(self.radio_ties)
        conf_layout.addWidget(self.radio_spiral)
        layout.addWidget(conf_group)

        columns = QHBoxLayout()
        bars_column = QVBoxLayout()
        ties_column = QVBoxLayout()
        columns.addLayout(bars_column, 1)
        columns.addLayout(ties_column, 1)
        layout.addLayout(columns)

        long_group = QGroupBox("Longitudinal bars")
        long_form = QFormLayout(long_group)
        long_form.setVerticalSpacing(6)

        self.col_cover = QLineEdit(self._fmt_len(0.04))
        self.lbl_col_cover = QLabel()
        long_form.addRow(self.lbl_col_cover, self.col_cover)
        if self.directional_covers:
            self.shared_cover = QCheckBox("Use the same cover in both directions")
            self.shared_cover.setChecked(True)
            self.col_cover3 = QLineEdit(self.col_cover.text())
            self.col_cover3.setToolTip("Distance inward from either ±local 3 face to the outside of the tie.")
            long_form.addRow(self.shared_cover)
            self.lbl_col_cover3 = QLabel()
            long_form.addRow(self.lbl_col_cover3, self.col_cover3)
            self.col_cover3.setEnabled(False)
            self.shared_cover.toggled.connect(self.col_cover3.setDisabled)
            def sync_cover(*_):
                if self.shared_cover.isChecked():
                    self.col_cover3.setText(self.col_cover.text())
            self.shared_cover.toggled.connect(sync_cover)
            self.col_cover.textChanged.connect(sync_cover)

        if self.config == "rectangular":
            self.col_n3 = QLineEdit("3")
            long_form.addRow("Bars on 3-dir face", self.col_n3)
            self.col_n2 = QLineEdit("3")
            long_form.addRow("Bars on 2-dir face", self.col_n2)
        else:
            self.col_ncirc = QLineEdit("8")
            long_form.addRow("Number of Longitudinal Bars:", self.col_ncirc)

        self.col_bar_size = QComboBox()
        self.col_bar_size.addItems(self.rebar_ids)
        self.col_bar_size.setCurrentText("#9")
        long_form.addRow("Bar size", self.col_bar_size)
        if self.config == "rectangular":
            self.col_mid_size = QComboBox()
            self.col_mid_size.addItem("Same as corner bars", "")
            for size in self.rebar_ids:
                self.col_mid_size.addItem(size, size)
            self.col_mid_material = QComboBox()
            self.col_mid_material.addItem("Same as corner bars", "")
            for material in _rebar_materials(self.model):
                self.col_mid_material.addItem(material, material)
            long_form.addRow("Intermediate bar size", self.col_mid_size)
            long_form.addRow("Intermediate bar material", self.col_mid_material)
        if self.directional_covers:
            self.col_bar_gaps = {}
            self.lbl_col_bar_gaps = {}
            for axis in (2, 3):
                edit = self.col_bar_gaps[axis] = QLineEdit()
                edit.setPlaceholderText("Even spacing")
                lbl = self.lbl_col_bar_gaps[axis] = QLabel()
                long_form.addRow(lbl, edit)

        bars_column.addWidget(long_group)
        bars_column.addStretch()

        tie_group = QGroupBox("Ties / hoops")
        tie_form = QFormLayout(tie_group)
        tie_form.setVerticalSpacing(6)

        self.col_tie_size = QComboBox()
        self.col_tie_size.addItems(self.rebar_ids)
        self.col_tie_size.setCurrentText("#4")
        tie_form.addRow("Bar size", self.col_tie_size)

        self.col_tie_spacing = QLineEdit(self._fmt_len(0.15))
        self.lbl_col_tie_spacing = QLabel()
        tie_form.addRow(self.lbl_col_tie_spacing, self.col_tie_spacing)

        if self.config == "rectangular":
            self.col_ties3 = QLineEdit("3")
            self.lbl_col_ties3 = QLabel("Number of Confinement Bars in 3-dir:")
            tie_form.addRow(self.lbl_col_ties3, self.col_ties3)
            self.col_ties2 = QLineEdit("3")
            self.lbl_col_ties2 = QLabel("Number of Confinement Bars in 2-dir:")
            tie_form.addRow(self.lbl_col_ties2, self.col_ties2)

        ties_column.addWidget(tie_group)

        self.os_group = QGroupBox("Tie layout")
        os_form = QFormLayout(self.os_group)
        self.col_tie_layout = QComboBox()
        self.col_tie_layout.addItem("Rectangular hoop + cross-ties", "rect")
        if self.config == "rectangular":
            self.col_tie_layout.addItem("Rectangular + octagonal ties (RO)", "rect_octagonal")
            self.col_tie_layout.addItem("Interlocking hoops (RI)", "rect_interlocking")
            self.col_tie_layout.addItem("Open or unreviewed ties (steel volume)", OPEN_TIE_LAYOUT)
            if self.directional_covers:
                self.col_tie_layout.addItem("Rectangular ties with J-hooks (RJ)", RJ_LAYOUT)
        os_form.addRow("Tie Layout:", self.col_tie_layout)
        self.col_rho_scale = QLineEdit("1.0")
        self.os_group.setToolTip("These are the section reinforcement inputs used by the OpenSees analysis.")
        self.col_tie_paths = QPlainTextEdit()
        self.col_tie_paths.setMaximumHeight(75)
        self.col_tie_paths.setPlaceholderText("[[[0,0],[0.2,0],[0.2,0.3],[0,0.3]]]")
        self.col_tie_paths.setToolTip(
            "List all closed tie hoop centerline polygons as JSON [x,y] points in metres. "
            "Coordinates start at the core lower-left corner. Each polygon closes automatically. "
            "Example two overlapping hoops: [[[0,0],[0.2,0],[0.2,0.3],[0,0.3]], "
            "[[0.1,0],[0.3,0],[0.3,0.3],[0.1,0.3]]]. Required for interlocking (RI).")
        self.col_edit_geometry = QPushButton("Edit hoop geometry...")
        self.col_edit_geometry.setToolTip(
            "Explicit hoop paths and support stations apply to Modified Kent-Park and "
            "Saatcioglu-Razvi. Mander uses the section tie layout and counts.")
        self.col_edit_geometry.clicked.connect(self._edit_hoop_geometry)
        self.col_advanced_geometry = QCheckBox("Advanced coordinate text")
        path_label = QLabel("Hoop coordinates [m], JSON")
        path_label.setWordWrap(True)
        self.col_supported_x = QLineEdit()
        self.col_supported_y = QLineEdit()
        support_tip = ("One-based longitudinal bar numbers, e.g. 1, 3, 5; include both corner "
                       "bars (1 and the face bar count). Required for Saatcioglu-Razvi interlocking "
                       "ties; leave blank for automatic rectangular/octagonal support geometry.")
        for edit in (self.col_supported_x, self.col_supported_y):
            edit.setToolTip(support_tip)
        supported_x_label = QLabel("Supported bars on vertical face:")
        supported_y_label = QLabel("Supported bars on horizontal face:")
        self.col_tie_paths.setVisible(False)
        path_label.setVisible(False)
        self.col_advanced_geometry.toggled.connect(self.col_tie_paths.setVisible)
        self.col_advanced_geometry.toggled.connect(path_label.setVisible)
        # Backing fields preserve loaded inputs; the transactional modal owns editing.
        for widget in (self.col_rho_scale, self.col_tie_paths, self.col_edit_geometry,
                       self.col_advanced_geometry, self.col_supported_x, self.col_supported_y,
                       path_label, supported_x_label, supported_y_label):
            widget.setParent(self.os_group)
            widget.hide()
        self.col_advanced_button = QPushButton("Advanced tie geometry...")
        self.col_advanced_button.clicked.connect(self._open_advanced_tie_geometry)
        os_form.addRow(self.col_advanced_button)
        self.col_geometry_note = QLabel()
        self.col_geometry_note.setWordWrap(True)
        os_form.addRow(self.col_geometry_note)
        self.col_geometry_details = DetailsPanel("Calculation details")
        os_form.addRow(self.col_geometry_details)
        self.col_tie_layout.setVisible(self.config == "rectangular")
        os_form.labelForField(self.col_tie_layout).setVisible(self.config == "rectangular")
        self.col_tie_layout.currentIndexChanged.connect(self._sync_tie_count_labels)
        geometry_edits = [self.col_supported_x, self.col_supported_y]
        if self.config == "rectangular":
            geometry_edits.extend((self.col_ties3, self.col_ties2))
        for edit in geometry_edits:
            edit.textChanged.connect(self._sync_geometry_note)
        self.col_tie_paths.textChanged.connect(self._sync_geometry_note)
        self._sync_tie_count_labels()
        self._sync_geometry_note()
        self.os_group.setVisible(getattr(self.model, "analysis_engine", "native") == "opensees")
        ties_column.addWidget(self.os_group)
        ties_column.addStretch()

        layout.addStretch()
        return page

    def _sync_tie_count_labels(self, *_):
        if self.config != "rectangular":
            return
        if getattr(self.model, "analysis_engine", "native") != "opensees":
            self.lbl_col_ties3.setText("Tie legs in 3-dir")
            self.lbl_col_ties2.setText("Tie legs in 2-dir")
            return
        layout = self.col_tie_layout.currentData() or "rect"
        wording = {"rect": "Straight Tie Legs", "rect_octagonal": "Supported Bars per Face",
                   "rect_interlocking": "Tie Legs Crossing Cut", RJ_LAYOUT: "Perimeter legs + open shanks",
                   OPEN_TIE_LAYOUT: "Effective steel legs"}[layout]
        self.lbl_col_ties3.setText(f"{wording} in 3-dir")
        self.lbl_col_ties2.setText(f"{wording} in 2-dir")
        if hasattr(self, "col_geometry_note"):
            self._sync_geometry_note()

    def _sync_geometry_note(self, *_):
        if self.col_tie_layout.currentData() == OPEN_TIE_LAYOUT:
            self.col_geometry_details.setText(OPEN_TIE_NOTE)
            self.col_geometry_note.setText("Uses the reported tie quantity. No hoop paths are required." if
                self.confinement_model in ("ModifiedKentPark", "Unconfined") else
                "Select Modified Kent-Park or Unconfined on the assigned concrete material.")
            self.col_geometry_note.show()
            return
        if self.col_tie_layout.currentData() == RJ_LAYOUT:
            self.col_geometry_details.setText(RJ_NOTE)
            self.col_geometry_note.setText("Enter both sets of supported bars in Advanced tie geometry." if
                self.confinement_model == "ModifiedKentPark" else "RJ needs Modified Kent–Park on the assigned concrete material.")
            self.col_geometry_note.show()
            return
        if self.confinement_model == "Unconfined":
            note = "Core and cover use the same unconfined concrete properties."
        elif self.confinement_model == "Mander":
            note = "Mander uses tie layout and counts; explicit hoops and supported-bar numbers are ignored."
        elif self.config == "circular":
            note = ("Modified Kent-Park requires a rectangular core. Select Mander or Saatcioglu-Razvi for this section."
                    if self.confinement_model == "ModifiedKentPark" else
                    "Saatcioglu-Razvi uses uniform circular pressure (k2 = 1).")
        else:
            note = ("MKP uses actual hoop steel volume. " if self.confinement_model == "ModifiedKentPark" else
                    "SR uses actual hoop steel volume and supported-bar spacing. ")
            if self.col_tie_layout.currentData() == "rect_interlocking":
                note += "RI requires actual hoop paths in Advanced tie geometry."
                if self.confinement_model == "SaatciogluRazvi":
                    note += " Enter supported-bar numbers on both faces."
            elif self.col_tie_layout.currentData() == "rect_octagonal":
                note += "RO uses an outer hoop plus an inscribed octagon through face stations."
        if self.config == "rectangular" and getattr(self.model, "analysis_engine", "native") == "opensees":
            note += " " + EFFECTIVE_LEGS_HELP
            self.col_ties3.setToolTip(EFFECTIVE_LEGS_HELP)
            self.col_ties2.setToolTip(EFFECTIVE_LEGS_HELP)
        self.col_geometry_details.setText(note)
        messages = []
        if self.config == "circular" and self.confinement_model == "ModifiedKentPark":
            messages.append("Modified Kent-Park requires a rectangular core.")
        if self.config == "rectangular":
            if self.col_tie_paths.toPlainText().strip():
                messages.append("Custom hoop coordinates are ignored by Mander." if self.confinement_model == "Mander"
                                else "Custom hoop geometry.")
                if self.confinement_model != "Mander" and self._hoops_stale():
                    messages.append(STALE_HOOPS_NOTE)
            elif self.col_tie_layout.currentData() == "rect_interlocking" and self.confinement_model != "Mander":
                messages.append("Interlocking hoops need coordinates in Advanced tie geometry.")
            if self.confinement_model == "SaatciogluRazvi" and self.col_tie_layout.currentData() == "rect_interlocking":
                if not self.col_supported_x.text().strip() or not self.col_supported_y.text().strip():
                    messages.append("Specify supported bars on both faces.")
            if getattr(self.model, "analysis_engine", "native") == "opensees":
                try:
                    if any(float(edit.text()) % 1 for edit in (self.col_ties3, self.col_ties2)):
                        messages.append("Fractional leg counts; see calculation details.")
                except ValueError:
                    pass
        self.col_geometry_note.setText(" ".join(messages))
        self.col_geometry_note.setVisible(bool(messages))

    def _to_si(self, disp_val: float) -> float:
        return disp_val if self._l_scale == 1.0 else disp_val / self._l_scale

    def _fmt_len(self, si_val: float) -> str:
        return str(si_val) if self._l_scale == 1.0 else f"{si_val * self._l_scale:.12g}"

    def _fmt_gap(self, si_val: float) -> str:
        return repr(si_val) if self._l_scale == 1.0 else f"{si_val * self._l_scale:.12g}"

    def _refresh_unit_labels(self):
        u = self._l_unit
        self.lbl_col_cover.setText(
            f"Cover normal to local 2 faces (width b) [{u}]" if self.directional_covers
            else f"Clear cover [{u}]"
        )
        self.col_cover.setToolTip(f"Distance to the outside face of the transverse reinforcement, in {u}.")
        if self.directional_covers:
            self.lbl_col_cover3.setText(f"Cover normal to local 3 faces (depth h) [{u}]")
            for axis, lbl in self.lbl_col_bar_gaps.items():
                lbl.setText(f"Bar gaps along local {axis} [{u}]")
                self.col_bar_gaps[axis].setToolTip(
                    f"Optional centre-to-centre gaps for both opposite faces, starting at the negative "
                    f"local end. Include gaps next to the corners. Separate {u} by spaces or commas."
                )
        self.lbl_col_tie_spacing.setText(f"Spacing [{u}]")
        self.lbl_beam_cover_top.setText(f"Top [{u}]:")
        self.lbl_beam_cover_bot.setText(f"Bottom [{u}]:")
        self.lbl_beam_cover_side.setText(f"Side [{u}]:")
        self.lbl_beam_tie_spacing.setText(f"Stirrup Spacing [{u}]:")
        self.lbl_slab_cover_top.setText(f"Slab Top Cover [{u}]:")
        self.lbl_slab_cover_bot.setText(f"Slab Bottom Cover [{u}]:")

    def _on_length_unit_changed(self, new_unit: str):
        new_scale = LENGTH_SCALES.get(new_unit, 1.0)
        old_scale = self._l_scale
        if new_unit == self._l_unit and abs(new_scale - old_scale) <= 1e-15:
            return

        def _convert_edit(edit):
            txt = edit.text().strip()
            if not txt:
                return
            try:
                si_val = float(txt) / old_scale
            except ValueError:
                return
            edit.setText(str(si_val) if new_scale == 1.0 else f"{si_val * new_scale:.12g}")

        _convert_edit(self.col_cover)
        if self.directional_covers and not self.shared_cover.isChecked():
            _convert_edit(self.col_cover3)
        _convert_edit(self.col_tie_spacing)
        if self.directional_covers:
            for edit in self.col_bar_gaps.values():
                txt = edit.text().strip()
                if not txt:
                    continue
                try:
                    tokens = [float(x) / old_scale for x in txt.replace(",", " ").split()]
                    edit.setText(" ".join(repr(v) if new_scale == 1.0 else f"{v * new_scale:.12g}" for v in tokens))
                except ValueError:
                    pass
        paths_txt = self.col_tie_paths.toPlainText().strip()
        if paths_txt:
            try:
                si_paths = parse_tie_paths(paths_txt, old_scale)
                self.col_tie_paths.setPlainText(format_tie_paths(si_paths, new_scale))
            except ValueError:
                pass
        for edit in (self.beam_cover_top, self.beam_cover_bot, self.beam_cover_side,
                     self.beam_tie_spacing, self.slab_cover_top, self.slab_cover_bot):
            _convert_edit(edit)

        self._l_unit = new_unit
        self._l_scale = new_scale
        self._refresh_unit_labels()

    def _hoops_stale(self):
        """Stored hoops that no longer reach the core edges (section resized after entry)."""
        try:
            dims = self.core_dims() if callable(self.core_dims) else self.core_dims
            paths = parse_tie_paths(self.col_tie_paths.toPlainText(), self._l_scale)
            return bool(paths and dims and all(math.isfinite(v) and v > 0 for v in dims)
                        and not hoop_paths_span_core(paths, *dims))
        except Exception:
            return False

    def showEvent(self, event):
        super().showEvent(event)
        # The caller's core-size callback only works once this dialog is returned, so refresh the note here.
        if hasattr(self, "col_geometry_note"):
            self._sync_geometry_note()

    def _open_advanced_tie_geometry(self):
        try:
            dims = self.core_dims() if callable(self.core_dims) else self.core_dims
            counts = ((int(self.col_n3.text()), int(self.col_n2.text()))
                      if self.config == "rectangular" else (0, 0))
            editor = AdvancedTieGeometryDialog(
                parse_tie_paths(self.col_tie_paths.toPlainText(), self._l_scale),
                parse_tie_supported(self.col_supported_x.text(), counts[0]),
                parse_tie_supported(self.col_supported_y.text(), counts[1]),
                float(self.col_rho_scale.text()), dims, counts,
                self.confinement_model, length_scale=self._l_scale, length_unit=self._l_unit,
                parent=self, circular=self.config == "circular",
                j_hooks=self.col_tie_layout.currentData() == RJ_LAYOUT)
        except ValueError as exc:
            QMessageBox.warning(self, "Tie Geometry", str(exc))
            return
        if editor.exec():
            paths, sx, sy, scale = editor.result_data
            self.col_tie_paths.setPlainText(format_tie_paths(paths, self._l_scale))
            self.col_supported_x.setText(format_tie_supported(sx))
            self.col_supported_y.setText(format_tie_supported(sy))
            self.col_rho_scale.setText(str(scale))

    def _edit_hoop_geometry(self):
        try:
            paths = parse_tie_paths(self.col_tie_paths.toPlainText(), self._l_scale)
            dims = self.core_dims() if callable(self.core_dims) else self.core_dims
            if dims and (not all(math.isfinite(value) and value > 0 for value in dims)):
                raise ValueError("Core dimensions must be positive; check cover and tie diameter")
        except ValueError as exc:
            QMessageBox.warning(self, "Tie Hoop Geometry", str(exc))
            return
        editor = TieHoopGeometryDialog(paths, dims, length_scale=self._l_scale, length_unit=self._l_unit, parent=self)
        if editor.exec():
            self.col_tie_paths.setPlainText(format_tie_paths(editor.result_paths, self._l_scale))

    def _build_beam_page(self):
        page = QGroupBox()
        layout = QVBoxLayout(page)

        cover_group = QGroupBox("Concrete Cover to Longitudinal Rebar Center")
        cover_form = QFormLayout(cover_group)
        self.beam_cover_top = QLineEdit(self._fmt_len(0.06))
        self.lbl_beam_cover_top = QLabel()
        cover_form.addRow(self.lbl_beam_cover_top, self.beam_cover_top)
        self.beam_cover_bot = QLineEdit(self._fmt_len(0.06))
        self.lbl_beam_cover_bot = QLabel()
        cover_form.addRow(self.lbl_beam_cover_bot, self.beam_cover_bot)
        self.beam_cover_side = QLineEdit(self._fmt_len(0.04))
        self.lbl_beam_cover_side = QLabel()
        cover_form.addRow(self.lbl_beam_cover_side, self.beam_cover_side)
        layout.addWidget(cover_group)

        bar_group = QGroupBox("Longitudinal Bars (as-built)")
        bar_form = QFormLayout(bar_group)
        self.beam_top_size = QComboBox(); self.beam_top_size.addItems(self.rebar_ids); self.beam_top_size.setCurrentText("#8")
        bar_form.addRow("Top Bar Size:", self.beam_top_size)
        self.beam_top_count = QLineEdit("3")
        bar_form.addRow("Top Bar Count:", self.beam_top_count)
        self.beam_bot_size = QComboBox(); self.beam_bot_size.addItems(self.rebar_ids); self.beam_bot_size.setCurrentText("#8")
        bar_form.addRow("Bottom Bar Size:", self.beam_bot_size)
        self.beam_bot_count = QLineEdit("3")
        bar_form.addRow("Bottom Bar Count:", self.beam_bot_count)
        layout.addWidget(bar_group)

        stirrup_group = QGroupBox("Confinement (Stirrups)")
        stirrup_form = QFormLayout(stirrup_group)
        self.beam_tie_size = QComboBox(); self.beam_tie_size.addItems(self.rebar_ids); self.beam_tie_size.setCurrentText("#3")
        stirrup_form.addRow("Stirrup Size:", self.beam_tie_size)
        self.beam_tie_spacing = QLineEdit(self._fmt_len(0.10))
        self.lbl_beam_tie_spacing = QLabel()
        stirrup_form.addRow(self.lbl_beam_tie_spacing, self.beam_tie_spacing)
        layout.addWidget(stirrup_group)

        self.slab_group = QGroupBox("Slab Flange Reinforcement (T / L Beams)")
        slab_form = QFormLayout(self.slab_group)
        self.slab_bar_mat = QComboBox()
        self.slab_bar_mat.addItem("Same as beam longitudinal bars", "")
        for material in _rebar_materials(self.model):
            self.slab_bar_mat.addItem(material, material)
        slab_form.addRow("Slab Bar Material:", self.slab_bar_mat)

        default_slab_bar = "#4" if "#4" in self.rebar_ids else (self.rebar_ids[0] if self.rebar_ids else "")
        self.slab_top_size = QComboBox(); self.slab_top_size.addItems(self.rebar_ids)
        if default_slab_bar:
            self.slab_top_size.setCurrentText(default_slab_bar)
        slab_form.addRow("Slab Top Bar Size:", self.slab_top_size)
        self.slab_top_count = QLineEdit("0")
        slab_form.addRow("Slab Top Bar Count:", self.slab_top_count)

        self.slab_bot_size = QComboBox(); self.slab_bot_size.addItems(self.rebar_ids)
        if default_slab_bar:
            self.slab_bot_size.setCurrentText(default_slab_bar)
        slab_form.addRow("Slab Bottom Bar Size:", self.slab_bot_size)
        self.slab_bot_count = QLineEdit("0")
        slab_form.addRow("Slab Bottom Bar Count:", self.slab_bot_count)

        self.slab_cover_top = QLineEdit("")
        self.slab_cover_top.setPlaceholderText("Same as beam top cover")
        self.lbl_slab_cover_top = QLabel()
        slab_form.addRow(self.lbl_slab_cover_top, self.slab_cover_top)

        self.slab_cover_bot = QLineEdit("")
        self.slab_cover_bot.setPlaceholderText("Auto (half flange / top cover)")
        self.lbl_slab_cover_bot = QLabel()
        slab_form.addRow(self.lbl_slab_cover_bot, self.slab_cover_bot)

        self.slab_group.setVisible(self.flanged_beam)
        layout.addWidget(self.slab_group)

        layout.addStretch()
        return page

    def _on_design_type_changed(self, checked_column):
        self.stack.setCurrentIndex(0 if checked_column else 1)

    def _load(self, r: ReinforcementData):
        self.radio_column.setChecked(r.design_type == "column")
        self.radio_beam.setChecked(r.design_type == "beam")
        self.stack.setCurrentIndex(0 if r.design_type == "column" else 1)

        i = self.combo_long_mat.findText(r.long_bar_material)
        if i >= 0: self.combo_long_mat.setCurrentIndex(i)
        i = self.combo_tie_mat.findText(r.tie_bar_material)
        if i >= 0: self.combo_tie_mat.setCurrentIndex(i)

        if r.design_type == "column":
            self.col_cover.setText(self._fmt_len(r.clear_cover))
            if self.directional_covers and r.clear_cover_local3 is not None:
                self.shared_cover.setChecked(False)
                self.col_cover3.setText(self._fmt_len(r.clear_cover_local3))
            self.col_bar_size.setCurrentText(r.long_bar_size or "#9")
            self.col_tie_size.setCurrentText(r.tie_bar_size or "#4")
            self.col_tie_spacing.setText(self._fmt_len(r.tie_spacing))
            self.radio_ties.setChecked(r.confinement_type in ("ties", "hoops"))
            self.radio_spiral.setChecked(r.confinement_type == "spiral")
            i = self.col_tie_layout.findData(getattr(r, "tie_layout", "rect") or "rect")
            self.col_tie_layout.setCurrentIndex(i if i >= 0 else 0)
            self.col_rho_scale.setText(str(getattr(r, "rho_s_scale", 1.0)))
            self.col_tie_paths.setPlainText(format_tie_paths(getattr(r, "tie_paths", []), self._l_scale))
            self.col_supported_x.setText(format_tie_supported(getattr(r, "tie_supported_x", [])))
            self.col_supported_y.setText(format_tie_supported(getattr(r, "tie_supported_y", [])))
            if self.config == "rectangular":
                for combo, value in ((self.col_mid_size, r.intermediate_bar_size),
                                     (self.col_mid_material, r.intermediate_bar_material)):
                    if value and combo.findData(value) < 0:
                        combo.addItem(value, value)
                    combo.setCurrentIndex(max(0, combo.findData(value or "")))
                self.col_n3.setText(str(r.num_bars_3dir))
                self.col_n2.setText(str(r.num_bars_2dir))
                if self.directional_covers:
                    for axis, edit in self.col_bar_gaps.items():
                        edit.setText(" ".join(self._fmt_gap(gap) for gap in self._saved_bar_gaps[axis]))
                self.col_ties3.setText(str(r.num_ties_3dir))
                self.col_ties2.setText(str(r.num_ties_2dir))
            else:
                self.col_ncirc.setText(str(r.num_bars_circ))
        else:
            self.beam_cover_top.setText(self._fmt_len(r.cover_top))
            self.beam_cover_bot.setText(self._fmt_len(r.cover_bottom))
            self.beam_cover_side.setText(self._fmt_len(r.cover_side))
            self.beam_top_size.setCurrentText(r.top_bar_size or "#8")
            self.beam_top_count.setText(str(r.top_bar_count))
            self.beam_bot_size.setCurrentText(r.bottom_bar_size or "#8")
            self.beam_bot_count.setText(str(r.bottom_bar_count))
            self.beam_tie_size.setCurrentText(r.tie_bar_size or "#3")
            self.beam_tie_spacing.setText(self._fmt_len(r.tie_spacing))
            slab_mat = getattr(r, "slab_bar_material", "") or ""
            if slab_mat and self.slab_bar_mat.findData(slab_mat) < 0:
                self.slab_bar_mat.addItem(slab_mat, slab_mat)
            self.slab_bar_mat.setCurrentIndex(max(0, self.slab_bar_mat.findData(slab_mat)))
            if getattr(r, "slab_top_bar_size", ""):
                self.slab_top_size.setCurrentText(r.slab_top_bar_size)
            self.slab_top_count.setText(str(getattr(r, "slab_top_bar_count", 0) or 0))
            if getattr(r, "slab_bottom_bar_size", ""):
                self.slab_bot_size.setCurrentText(r.slab_bottom_bar_size)
            self.slab_bot_count.setText(str(getattr(r, "slab_bottom_bar_count", 0) or 0))
            s_top_cov = getattr(r, "slab_cover_top", None)
            self.slab_cover_top.setText("" if s_top_cov is None else self._fmt_len(s_top_cov))
            s_bot_cov = getattr(r, "slab_cover_bottom", None)
            self.slab_cover_bot.setText("" if s_bot_cov is None else self._fmt_len(s_bot_cov))
            if (self.flanged_beam or getattr(r, "slab_top_bar_count", 0) > 0
                    or getattr(r, "slab_bottom_bar_count", 0) > 0 or bool(slab_mat)):
                self.slab_group.setVisible(True)

    def column_covers(self):
        c2 = self._to_si(float(self.col_cover.text()))
        c3 = self._to_si(float(self.col_cover3.text())) if self.directional_covers and not self.shared_cover.isChecked() else c2
        if any(not math.isfinite(c) or c < 0 for c in (c2, c3)):
            raise ValueError("Clear cover must be finite and nonnegative")
        return c2, c3

    def _column_bar_gaps(self, data):
        if not self.directional_covers:
            return self._saved_bar_gaps
        gaps = {axis: [self._to_si(float(x)) for x in edit.text().replace(",", " ").split()]
                for axis, edit in self.col_bar_gaps.items()}
        if not any(gaps.values()):
            return gaps
        diameter = next(bar["diameter"] for bar in self.model.rebar_sizes if bar["id"] == data.long_bar_size)
        tie_diameter = next(bar["diameter"] for bar in self.model.rebar_sizes if bar["id"] == data.tie_bar_size)
        core = self.core_dims() if callable(self.core_dims) else self.core_dims
        for i, (axis, values) in enumerate(gaps.items()):
            span = None if core is None else core[i] - tie_diameter - diameter
            longitudinal_bar_gaps(values, getattr(data, f"num_bars_{axis}dir"), span, diameter, axis=axis)
        return gaps

    def _save(self):
        if not self.combo_long_mat.currentText() or not self.combo_tie_mat.currentText():
            QMessageBox.warning(self, "Missing Material",
                                 "Define at least one Rebar-type material first (Define Materials).")
            return

        try:
            design_type = "column" if self.radio_column.isChecked() else "beam"
            data = ReinforcementData(
                long_bar_material=self.combo_long_mat.currentText(),
                tie_bar_material=self.combo_tie_mat.currentText(),
                design_type=design_type,
                config=self.config,
                confinement_type="ties" if design_type == "beam" or self.radio_ties.isChecked() else "spiral",
            )

            if design_type == "column":
                data.clear_cover = self._to_si(float(self.col_cover.text() or 0))
                if self.directional_covers:
                    data.clear_cover, c3 = self.column_covers()
                    data.clear_cover_local3 = None if self.shared_cover.isChecked() else c3
                elif self.config == "rectangular":
                    data.clear_cover_local3 = self._saved_cover3
                data.long_bar_size = self.col_bar_size.currentText()
                data.tie_bar_size = self.col_tie_size.currentText()
                data.tie_spacing = self._to_si(float(self.col_tie_spacing.text() or 0))
                preserve_rj = (self._saved_layout in (RJ_LAYOUT, OPEN_TIE_LAYOUT) and self.config == "rectangular"
                               and getattr(self.model, "analysis_engine", "native") != "opensees")
                data.tie_layout = self._saved_layout if preserve_rj else self.col_tie_layout.currentData() or "rect"
                data.rho_s_scale = float(self.col_rho_scale.text() or 1.0)
                if not math.isfinite(data.rho_s_scale) or data.rho_s_scale < 0:
                    raise ValueError("Tie ratio scale factor must be finite and nonnegative")
                if self.config == "rectangular":
                    data.intermediate_bar_size = self.col_mid_size.currentData()
                    data.intermediate_bar_material = self.col_mid_material.currentData() or None
                    data.num_bars_3dir = int(self.col_n3.text() or 0)
                    data.num_bars_2dir = int(self.col_n2.text() or 0)
                    for axis, gaps in self._column_bar_gaps(data).items():
                        setattr(data, f"long_bar_gaps_local{axis}", list(gaps))
                    if getattr(self.model, "analysis_engine", "native") == "opensees":
                        def read_legs(edit, direction):
                            text = edit.text()
                            previous = self._original_leg_counts[direction]
                            unchanged = (text.strip() and previous is not None and
                                         float(text) == previous)
                            return effective_leg_count(text, allow_incomplete=bool(unchanged))
                        data.num_ties_3dir = read_legs(self.col_ties3, "3dir")
                        data.num_ties_2dir = read_legs(self.col_ties2, "2dir")
                    else:
                        data.num_ties_3dir = int(self.col_ties3.text() or 0)
                        data.num_ties_2dir = int(self.col_ties2.text() or 0)
                    data.tie_paths = parse_tie_paths(self.col_tie_paths.toPlainText(), self._l_scale)
                    data.tie_supported_x = parse_tie_supported(self.col_supported_x.text(), data.num_bars_3dir)
                    data.tie_supported_y = parse_tie_supported(self.col_supported_y.text(), data.num_bars_2dir)
                    if data.tie_layout == RJ_LAYOUT and not preserve_rj:
                        if self.confinement_model != "ModifiedKentPark":
                            raise ValueError("Select Modified Kent–Park on the concrete material before assigning RJ")
                        j_hook_stations(data.num_bars_3dir, data.num_bars_2dir, data.num_ties_3dir,
                                        data.num_ties_2dir, data.tie_supported_x, data.tie_supported_y, data.tie_paths)
                else:
                    data.num_bars_circ = int(self.col_ncirc.text() or 0)
            else:
                data.cover_top = self._to_si(float(self.beam_cover_top.text() or 0))
                data.cover_bottom = self._to_si(float(self.beam_cover_bot.text() or 0))
                data.cover_side = self._to_si(float(self.beam_cover_side.text() or 0))
                data.top_bar_size = self.beam_top_size.currentText()
                data.top_bar_count = int(self.beam_top_count.text() or 0)
                data.bottom_bar_size = self.beam_bot_size.currentText()
                data.bottom_bar_count = int(self.beam_bot_count.text() or 0)
                data.tie_bar_size = self.beam_tie_size.currentText()
                data.tie_spacing = self._to_si(float(self.beam_tie_spacing.text() or 0))
                data.slab_bar_material = self.slab_bar_mat.currentData() or ""
                data.slab_top_bar_count = int(self.slab_top_count.text() or 0)
                data.slab_top_bar_size = self.slab_top_size.currentText() if data.slab_top_bar_count > 0 else ""
                data.slab_bottom_bar_count = int(self.slab_bot_count.text() or 0)
                data.slab_bottom_bar_size = self.slab_bot_size.currentText() if data.slab_bottom_bar_count > 0 else ""
                top_cov_txt = self.slab_cover_top.text().strip()
                bot_cov_txt = self.slab_cover_bot.text().strip()
                data.slab_cover_top = self._to_si(float(top_cov_txt)) if top_cov_txt else None
                data.slab_cover_bottom = self._to_si(float(bot_cov_txt)) if bot_cov_txt else None
                for cov_name, cov_val in (("slab_cover_top", data.slab_cover_top), ("slab_cover_bottom", data.slab_cover_bottom)):
                    if cov_val is not None and (not math.isfinite(cov_val) or cov_val < 0):
                        raise ValueError(f"{cov_name} must be finite and nonnegative")

            self.result_data = data
            self.accept()

        except ValueError as e:
            QMessageBox.critical(self, "Error", f"Check numeric fields:\n{e}")
