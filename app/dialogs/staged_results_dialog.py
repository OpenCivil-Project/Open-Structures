"""Inspection of immutable accepted stage snapshots, including partial runs."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QPen, QPolygonF
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QGraphicsScene,
    QGraphicsView, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTabWidget, QVBoxLayout, QWidget)

from app.dialogs.analysis_results_dialog import AnalysisResultsDialog
from app.dialogs.staged_analysis_dialog import ScrollComboBox, _fit
from app.ui.details_panel import DetailsPanel
from core.model import StructuralModel


def snapshot_model(raw):
    """Load the stored stage definitions through the standard project loader."""
    raw = copy.deepcopy(raw)
    raw.setdefault("info", {}).setdefault("name", "Stage snapshot")
    raw.setdefault("grid", {"x": [0.], "y": [0.], "z": [0.]})
    for key in ("materials", "sections", "elements", "nodes", "loads", "load_patterns"):
        raw.setdefault(key, [])
    for material in raw["materials"]:
        material.setdefault("type", "Other")
    for pattern in raw["load_patterns"]:
        pattern.setdefault("type", "Other")
    for section in raw["sections"]:
        section.setdefault("type", "general")
        if section["name"].startswith("__staged_sections_"):
            # Explicit stage properties override the original parametric shape.
            # Preserve those values when the ordinary loader would recalculate
            # a rectangle/circle from its unchanged dimensions.
            section["type"] = "general"
    with tempfile.TemporaryDirectory(prefix="opencivil-stage-view-") as directory:
        path = Path(directory) / "snapshot.mf"
        path.write_text(json.dumps(raw), encoding="utf-8")
        model = StructuralModel("Stage snapshot")
        model.load_from_file(str(path))
        model.file_path = None
        return model


def flattened(value, prefix=""):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from flattened(child, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from flattened(child, f"{prefix}[{index}]")
    else:
        yield prefix, value


class StageModelView(QGraphicsView):
    """Pan/zoom orthographic inspection independent of live editable canvases."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self.scale(factor, factor)
        event.accept()

    def show_snapshot(self, raw, displacement, plane="3D", scale=1., deformed=True):
        scene = self.scene()
        scene.clear()
        points = {}
        def project(x, y, z):
            if plane == "XY":
                return QPointF(x, -y)
            if plane == "XZ":
                return QPointF(x, -z)
            if plane == "YZ":
                return QPointF(y, -z)
            return QPointF(.8660254 * (x-y), -(z + .5 * (x+y)))
        for node in raw.get("nodes", []):
            u = displacement.get(str(node["id"]), [0.] * 6) if deformed else [0.] * 6
            points[node["id"]] = project(*(node[axis] + scale * u[i]
                                         for i, axis in enumerate(("x", "y", "z"))))
        coords = list(points.values())
        span = max([abs(p.x() - q.x()) + abs(p.y() - q.y()) for p, q in
                    zip(coords, coords[1:])] or [1.])
        radius = max(span * .007, 1e-6)
        def pen(color):
            p = QPen(QColor(color))
            p.setCosmetic(True)
            p.setWidthF(1.5)
            return p
        for area in raw.get("area_elements", []):
            polygon = QPolygonF([points[n] for n in area["node_ids"] if n in points])
            item = scene.addPolygon(polygon, pen("#5071a5"), QColor(80, 113, 165, 50))
            item.setToolTip(f"Area {area['id']} • {area.get('sec_name', '')}")
        for family, color in (("elements", "#304d6a"), ("links", "#a57725"),
                              ("cables", "#407b45"), ("tendons", "#a14a66")):
            for obj in raw.get(family, []):
                ids = obj.get("nodes", [obj.get("n1_id"), obj.get("n2_id")])
                if not ids or ids[0] not in points:
                    continue
                start = points[ids[0]]
                end = points[ids[1]] if len(ids) > 1 and ids[1] in points else start + QPointF(radius * 6, 0)
                item = scene.addLine(start.x(), start.y(), end.x(), end.y(), pen(color))
                item.setToolTip(f"{family}:{obj['id']} • {obj.get('sec_name', obj.get('prop_name', ''))}")
        for node in raw.get("nodes", []):
            p = points[node["id"]]
            fixed = any(node.get("restraints", []))
            item = scene.addEllipse(p.x()-radius, p.y()-radius, 2*radius, 2*radius,
                                    pen("#9a3838" if fixed else "#465867"),
                                    QColor("#9a3838" if fixed else "#465867"))
            item.setToolTip(f"Joint {node['id']}\nRestraints: {node.get('restraints', [])}\n"
                            f"Total displacement / rotation: {displacement.get(str(node['id']), [0.]*6)}")
        self.fitInView(scene.itemsBoundingRect().adjusted(-radius*6, -radius*6, radius*6, radius*6),
                       Qt.AspectRatioMode.KeepAspectRatio)


class StageCanvasDialog(QDialog):
    """Existing 3D deformation/force renderer against an isolated stage model."""
    def __init__(self, record, parent=None):
        super().__init__(parent)
        from app.canvas import MCanvas3D
        self.record = copy.deepcopy(record)
        self.model = snapshot_model(record["model_snapshot"])
        self.model.results = copy.deepcopy(record["results"])
        self.model.has_results = True
        self.directory = tempfile.TemporaryDirectory(prefix="opencivil-stage-canvas-")
        self.matrices_path = str(Path(self.directory.name) / "stage_matrices.json")
        Path(self.matrices_path).write_text(json.dumps(record.get("matrices", {})), encoding="utf-8")
        self.setWindowTitle(record["name"] + " • stage model")
        _fit(self, 1000, 720)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.mode = ScrollComboBox()
        self.mode.addItems(["Accumulated deformation", "Active undeformed model", "Reactions",
                           "Frame axial force", "Frame shear 2", "Frame shear 3", "Frame torsion",
                           "Frame moment 2", "Frame moment 3"])
        controls.addWidget(self.mode, 1)
        controls.addWidget(QLabel("Deformation scale"))
        self.scale = QLineEdit("1")
        self.scale.setMaximumWidth(100)
        controls.addWidget(self.scale)
        layout.addLayout(controls)
        self.canvas = MCanvas3D(self)
        self.canvas.show_loads = False
        self.canvas.view_extruded = False
        self.canvas.view_shadow = True
        layout.addWidget(self.canvas, 1)
        layout.addWidget(QLabel("Total results at this accepted stage. Pan / rotate / zoom using the existing canvas controls."))
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.scale.editingFinished.connect(self.refresh)
        self.refresh()
        self.canvas.set_standard_view("3D")
        self.finished.connect(self.cleanup)

    def refresh(self, *_):
        try:
            scale = float(self.scale.text())
            if not __import__("math").isfinite(scale):
                return
        except ValueError:
            return
        self.canvas.clear_force_diagrams()
        if self.canvas.reaction_diagram_active:
            self.canvas.clear_reaction_diagram(self.model)
        mode = self.mode.currentIndex()
        self.canvas.view_deflected = mode == 0
        self.canvas.deflection_scale = scale
        self.canvas.anim_factor = 1.
        self.canvas.invalidate_deflection_cache()
        self.canvas.draw_model(self.model)
        if mode == 2:
            self.canvas.show_reaction_diagram(self.model, self.record["results"].get("reactions", {}))
        elif mode >= 3:
            component = ("P", "V2", "V3", "T", "M2", "M3")[mode-3]
            self.canvas.show_force_diagram(self.model, component,
                displacements=self.record["results"].get("displacements", {}),
                matrices_path=self.matrices_path, show_labels=True, is_envelope=False)

    def cleanup(self, *_):
        self.canvas._force_calc_token += 1
        worker = getattr(self.canvas, "_force_worker", None)
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            if not worker.wait(3000):
                # Keep the snapshot alive until its outstanding read completes.
                worker.finished.connect(lambda snapshot=self: snapshot.directory.cleanup())
                return
        self.directory.cleanup()


class _StageTables(AnalysisResultsDialog):
    def populate_case_combo(self):
        self.case_combo.clear()

    def export_current_table_csv(self):
        super().export_current_table_csv()

    def _current_table_and_name(self):
        table, name = super()._current_table_and_name()
        label = f"{self.stage_label}_{self.value_label}_{name}".replace(" ", "_")
        label = "".join(char if char.isalnum() or char in "._-" else "_" for char in label)
        return table, label

    def _extra_table(self, title, value):
        rows = [{"path": path, "value": str(item)} for path, item in flattened(value)]
        table = self.create_table(["Identity / component", "Value (SI)"], rows, ["path", "value"])
        self.tabs.addTab(table, title)

    def _force_table(self, title, value):
        force_scale = self.local_units.force_scale
        moment_scale = force_scale * self.local_units.length_scale
        force_unit = self.local_units.force_unit_name
        length_unit = self.local_units.length_unit_name
        headers = ["Object", "End", f"FX ({force_unit})", f"FY ({force_unit})", f"FZ ({force_unit})",
                   f"MX ({force_unit} {length_unit})", f"MY ({force_unit} {length_unit})", f"MZ ({force_unit} {length_unit})"]
        keys = ["object", "end", "fx", "fy", "fz", "mx", "my", "mz"]
        rows = []
        for identity, record in value.items():
            forces = record.get("end_forces", []) if isinstance(record, dict) else record
            if not isinstance(forces, list) or len(forces) not in (6, 12):
                continue
            for start in range(0, len(forces), 6):
                row = {"object": identity, "end": "i" if start == 0 else "j"}
                row.update({key: forces[start+i] * (force_scale if i < 3 else moment_scale)
                            for i, key in enumerate(keys[2:])})
                rows.append(row)
        if rows:
            self.tabs.addTab(self.create_table(headers, rows, keys), title)
        else:
            self._extra_table(title, value)

    def rebuild_tabs(self):
        if "base_reaction" in self.results:
            for key in ("Fx", "Fy", "Fz", "Mx", "My", "Mz"):
                self.results["base_reaction"].setdefault(key, 0.)
        super().rebuild_tabs()
        for key, title in (("element_forces", "Frame end forces"), ("link_forces", "Link / spring forces"),
                           ("shell_forces", "Area resultants"), ("shell_stresses", "Elastic area stresses (Pa)"),
                           ("opensees_forces", "OpenSees forces")):
            if self.results.get(key):
                if key in ("shell_forces", "shell_stresses"):
                    self._extra_table(title, self.results[key])
                else:
                    self._force_table(title, self.results[key])
        if getattr(self, "stage_record", None):
            self._extra_table("Committed state / references", self.stage_record.get("state", {}))
            raw = self.stage_record["model_snapshot"]
            self._extra_table("Model / property snapshot", {key: raw.get(key, []) for key in
                ("materials", "sections", "area_sections", "link_properties", "cable_sections", "tendon_sections",
                 "elements", "links", "area_elements", "cables", "tendons", "nodes", "constraints", "loads")})


class StagedResultsDialog(QDialog):
    def __init__(self, model, results, parent=None):
        super().__init__(parent)
        self.project_model = model
        self.data = copy.deepcopy(results)
        self.selected_model = None
        self.setWindowTitle("Staged Analysis Results")
        _fit(self, 1100, 750)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Accepted stage"))
        self.stage_combo = ScrollComboBox()
        selected_stage_index = None
        for index, stage in enumerate(self.data.get("stages", [])):
            self.stage_combo.addItem(f"{index+1}. {stage['name']} • {stage['method']}", index)
            if stage["id"] == self.data.get("selected_stage_id"):
                selected_stage_index = index
        row.addWidget(self.stage_combo, 1)
        self.value_combo = ScrollComboBox()
        self.value_combo.addItems(["Total", "Change over stage"])
        row.addWidget(self.value_combo)
        layout.addLayout(row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        controls = QHBoxLayout()
        self.plane = ScrollComboBox()
        self.plane.addItems(["3D", "XY", "XZ", "YZ"])
        controls.addWidget(self.plane)
        self.deformed = QCheckBox("Accumulated deformed shape")
        self.deformed.setChecked(True)
        controls.addWidget(self.deformed)
        controls.addWidget(QLabel("Scale"))
        self.scale_field = QLineEdit("1")
        self.scale_field.setMaximumWidth(100)
        controls.addWidget(self.scale_field)
        controls.addStretch()
        preview_layout.addLayout(controls)
        self.view = StageModelView()
        preview_layout.addWidget(self.view, 1)
        self.tabs.addTab(preview, "Active model")
        first = (self.data.get("stages") or [{}])[0]
        raw = first.get("model_snapshot", {})
        if raw:
            self.selected_model = snapshot_model(raw)
        self.tables = _StageTables(self.selected_model or model, first.get("results", {}), self)
        self.tables.stage_label = "stage"
        self.tables.value_label = "Total"
        self.tables.setWindowFlags(Qt.WindowType.Widget)
        self.tables.lbl_case.hide()
        self.tables.case_combo.hide()
        for button in self.tables.findChildren(QPushButton):
            if button.text() == "Close":
                button.hide()
        self.tabs.addTab(self.tables, "Tables / export")
        layout.addWidget(DetailsPanel(text="The active model and properties come from the selected accepted "
            "stage snapshot. The preview always shows accumulated displacement, in the chosen projection; "
            "pan by dragging and zoom with the wheel. Total tables are equilibrium results. Change tables "
            "subtract the preceding accepted results and are not a separate equilibrium solution. "
            "Forces / stresses and committed-state details use the stored backend SI conventions. "
            "Failed or cancelled runs expose only stages accepted before the interruption."))
        buttons = QHBoxLayout()
        canvas = QPushButton("3D deformation / forces…")
        canvas.clicked.connect(self.open_canvas)
        buttons.addWidget(canvas)
        export = QPushButton("Export stage snapshot…")
        export.clicked.connect(self.export_snapshot)
        buttons.addWidget(export)
        buttons.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.stage_combo.currentIndexChanged.connect(self.select_stage)
        self.value_combo.currentIndexChanged.connect(self.select_values)
        self.plane.currentTextChanged.connect(self.refresh_preview)
        self.deformed.toggled.connect(self.refresh_preview)
        self.scale_field.editingFinished.connect(self.refresh_preview)
        if self.stage_combo.count():
            self.stage_combo.setCurrentIndex(selected_stage_index if selected_stage_index is not None
                                            else self.stage_combo.count() - 1)
            self.select_stage()
        else:
            self.status.setText("No stage was accepted. " + str(self.data.get("error", "")))

    def selected_record(self):
        index = self.stage_combo.currentData()
        return self.data["stages"][index] if index is not None else None

    def select_stage(self, *_):
        record = self.selected_record()
        if record is None:
            return
        self.selected_model = snapshot_model(record["model_snapshot"])
        self.tables.model = self.selected_model
        self.tables.stage_record = record
        self.tables.stage_label = record["name"]
        state = self.data.get("status", "")
        count = len(self.data.get("stages", []))
        self.status.setText(f"{state} • {count} accepted stage(s). " +
                            (str(self.data.get("error", "")) if state != "SUCCESS" else ""))
        self.select_values()
        self.refresh_preview()

    def select_values(self, *_):
        record = self.selected_record()
        if record is None:
            return
        result = copy.deepcopy(record["results"])
        if self.value_combo.currentIndex() == 1:
            result.update(copy.deepcopy(record.get("increment", {})))
        self.tables.value_label = self.value_combo.currentText()
        result.setdefault("info", {}).update(case_name=record["name"], type=record["method"])
        result.pop("saved_states", None)
        self.tables.full_results = result
        self.tables.results = result
        self.tables.populate_step_combo()
        self.tables.rebuild_tabs()
        self.tables.lbl_title.setText(f"{record['name']} • {self.value_combo.currentText()}")

    def refresh_preview(self, *_):
        record = self.selected_record()
        if record is None:
            return
        try:
            scale = float(self.scale_field.text())
            if not __import__("math").isfinite(scale):
                raise ValueError()
        except ValueError:
            return
        self.view.show_snapshot(record["model_snapshot"], record["results"].get("displacements", {}),
                                self.plane.currentText(), scale, self.deformed.isChecked())

    def export_snapshot(self):
        record = self.selected_record()
        if record is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export stage snapshot", record["name"] + ".json",
                                             "JSON Files (*.json)")
        if path:
            try:
                Path(path).write_text(json.dumps(record, indent=2), encoding="utf-8")
            except OSError as exc:
                QMessageBox.warning(self, "Export failed", str(exc))

    def open_canvas(self):
        record = self.selected_record()
        if record is not None:
            dialog = StageCanvasDialog(record, self)
            dialog.exec()
