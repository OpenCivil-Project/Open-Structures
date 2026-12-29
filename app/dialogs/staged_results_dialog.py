"""Inspection of immutable accepted stage snapshots, including partial runs."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import tempfile
import weakref

from PyQt6.QtCore import QLocale, QTimer, Qt
from PyQt6.QtGui import QDoubleValidator, QFont, QMatrix4x4, QVector3D
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QSplitter, QTabWidget, QVBoxLayout, QWidget)

from app.dialogs.analysis_results_dialog import AnalysisResultsDialog
from app.dialogs.staged_analysis_dialog import ScrollComboBox, _fit
from app.ui.details_panel import DetailsPanel
from app.ui.theme import (COLORS, apply_dialog_style, current_theme,
                          off_theme_changed, on_theme_changed)
from core.model import StructuralModel
from post.deformation_scale import compute_deformation_scale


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


def _inspection_canvas(parent):
    """Keep the normal renderer, with left drag reserved for orbiting results."""
    from app.canvas import MCanvas3D

    class InspectionCanvas(MCanvas3D):
        def initializeGL(self):
            super().initializeGL()
            # The shared deformation path updates a VAO normally seeded by
            # the editable canvas's first undeformed draw. This viewer opens
            # directly on deformation, so initialize that layout explicitly.
            import numpy as np
            self.vbo_manager.upload_line_geometry(np.zeros((2, 3), dtype=np.float32),
                                                   np.zeros((2, 4), dtype=np.float32))
            # Model geometry uploaded before show() has no GL buffers yet.
            QTimer.singleShot(0, parent.canvas_ready)

        def set_standard_view(self, name):
            super().set_standard_view(name)
            if (not getattr(self, "current_model", None) or not self.current_model.nodes
                    or getattr(self, "camera", None) is None):
                return
            # Fit the projected bounds to both dimensions of this viewport.
            # pyqtgraph's FOV is horizontal; the main canvas's sphere fit
            # crops tall structures when embedded in a wide results pane.
            points = []
            displacement = self.current_model.results.get("displacements", {}) if self.view_deflected else {}
            for node in self.current_model.nodes.values():
                xyz = (node.x, node.y, node.z)
                points.append(xyz)
                if displacement:
                    values = displacement.get(str(node.id), [0.] * 6)
                    points.append(tuple(value + self.deflection_scale * values[i] for i, value in enumerate(xyz)))
            lo = [min(point[i] for point in points) for i in range(3)]
            hi = [max(point[i] for point in points) for i in range(3)]
            center = self.camera.t_center
            rotation = QMatrix4x4()
            rotation.rotate(self.camera.t_el - 90, 1, 0, 0)
            rotation.rotate(self.camera.t_az + 90, 0, 0, -1)
            rotation.translate(-center.x(), -center.y(), -center.z())
            parallel = self.is_orthographic
            horizontal = 1.0 if parallel else math.tan(math.radians(self.opts["fov"]) / 2)
            vertical = horizontal * max(1, self.height()) / max(1, self.width())
            if parallel:
                # Include amplified displacements in the orthographic depth range.
                self.camera.set_model_scale(math.dist(lo, hi))
            distance = .1
            for x in (lo[0], hi[0]):
                for y in (lo[1], hi[1]):
                    for z in (lo[2], hi[2]):
                        point = rotation.map(QVector3D(x, y, z))
                        depth = 0.0 if parallel else point.z()
                        distance = max(distance, depth + 1.15 * abs(point.x()) / horizontal,
                                       depth + 1.15 * abs(point.y()) / vertical)
            self.camera.animate_to(center, distance, self.camera.t_az, self.camera.t_el)

        def mousePressEvent(self, event):
            super().mousePressEvent(event)
            if event.button() == Qt.MouseButton.LeftButton:
                self.is_selecting = False
                self.drag_start = None
                self.drag_current = None

        def mouseMoveEvent(self, event):
            if event.buttons() == Qt.MouseButton.LeftButton:
                self._is_navigating = True
                self.current_hover_data = None
                self.camera.rotate(event.pos().x() - self._prev_mouse_pos.x(),
                                   event.pos().y() - self._prev_mouse_pos.y())
                self._prev_mouse_pos = event.pos()
                self.update()
                event.accept()
                return
            super().mouseMoveEvent(event)

    return InspectionCanvas(parent)


class StageCanvasWidget(QWidget):
    """One interactive, read-only canvas for accepted total stage results."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = None
        self.record = None
        self._closed = False
        self._last_scale = 1.
        self._matrix_paths = {}
        self.directory = tempfile.TemporaryDirectory(prefix="opencivil-stage-canvas-")
        self.matrices_path = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        controls = QHBoxLayout()
        self.mode = ScrollComboBox()
        self.mode.addItems(["Deformed shape", "Active model", "Support reactions",
                           "Frame axial force", "Frame shear 2", "Frame shear 3", "Frame torsion",
                           "Frame moment 2", "Frame moment 3"])
        self.mode.setMinimumWidth(180)
        controls.addWidget(self.mode, 1)
        self.plane = ScrollComboBox()
        self.plane.addItems(["3D", "XY", "XZ", "YZ"])
        self.plane.setToolTip("Camera view")
        controls.addWidget(self.plane)
        self.fit_button = QPushButton("Fit view")
        self.fit_button.clicked.connect(self.fit_view)
        controls.addWidget(self.fit_button)
        layout.addLayout(controls)
        shape_controls = QHBoxLayout()
        self.auto_scale = QCheckBox("Auto scale")
        self.auto_scale.setChecked(True)
        shape_controls.addWidget(self.auto_scale)
        shape_controls.addWidget(QLabel("Magnification"))
        self.scale = QLineEdit("1")
        scale_validator = QDoubleValidator(1e-12, 1e12, 8, self.scale)
        scale_validator.setLocale(QLocale.c())
        self.scale.setValidator(scale_validator)
        self.scale.setMaximumWidth(110)
        self.scale.setToolTip("Deformation magnification; 1 shows the actual displacement")
        self.scale.setReadOnly(True)
        shape_controls.addWidget(self.scale)
        self.shadow = QCheckBox("Undeformed outline")
        self.shadow.setChecked(True)
        shape_controls.addWidget(self.shadow)
        self.labels = QCheckBox("Force labels")
        self.labels.setChecked(False)
        self.labels.setToolTip("Show values on frame force diagrams")
        shape_controls.addWidget(self.labels)
        shape_controls.addStretch()
        total = QLabel("Total stage results")
        total.setObjectName("hint")
        shape_controls.addWidget(total)
        layout.addLayout(shape_controls)
        self.canvas = _inspection_canvas(self)
        self.canvas.show_loads = False
        self.canvas.show_grid = False
        self.canvas.show_releases = False
        self.canvas.show_hinges = False
        self.canvas.view_extruded = False
        self.canvas.view_shadow = True
        self.canvas.setMinimumSize(320, 280)
        layout.addWidget(self.canvas, 1)
        self.hint = QLabel("Drag to rotate · Middle drag to pan · Scroll to zoom")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.scale.editingFinished.connect(self.refresh)
        self.auto_scale.toggled.connect(self.refresh)
        self.shadow.toggled.connect(self.refresh)
        self.labels.toggled.connect(self.refresh)
        self.plane.currentTextChanged.connect(self.fit_view)
        self.set_available(False)
        canvas_ref = weakref.ref(self)

        def refresh_theme(_name):
            widget = canvas_ref()
            if widget is not None and not widget._closed:
                widget.apply_theme()

        self._theme_callback = refresh_theme
        on_theme_changed(refresh_theme)
        self.destroyed.connect(lambda _obj=None: off_theme_changed(refresh_theme))
        self.apply_theme()

    def apply_theme(self):
        config = getattr(self.canvas, "display_config", None)
        if config is not None:
            config["ui_theme"] = current_theme()
            ink = COLORS["text_primary"]
            from PyQt6.QtGui import QColor
            color = QColor(ink)
            config["edge_color"] = color.getRgbF()
            config["shell_edge_color"] = color.getRgbF()
        if hasattr(self.canvas, "setBackgroundColor"):
            self.canvas.setBackgroundColor(COLORS["bg_input"])
        if self.record is not None:
            self.refresh()

    def set_available(self, available):
        for control in (self.mode, self.plane, self.fit_button, self.auto_scale,
                        self.scale, self.shadow, self.labels):
            control.setEnabled(available)
        self.canvas.setVisible(available)

    def set_record(self, record, model):
        first = self.record is None
        self.record = record
        self.model = model
        # Tables own a different result mapping. The canvas always uses totals.
        self.model.results = copy.deepcopy(record["results"])
        if "__staged__" in self.model.load_cases:
            # The private snapshot case owns the cumulative pattern factors
            # used when recovering distributed member loads between its ends.
            self.model.results.setdefault("info", {})["case_name"] = "__staged__"
        self.model.has_results = True
        self.set_available(True)
        self.refresh()
        if first:
            self.fit_view()

    def _matrices_file(self):
        identity = self.record["id"]
        if identity not in self._matrix_paths:
            path = Path(self.directory.name) / f"stage_{len(self._matrix_paths)}_matrices.json"
            path.write_text(json.dumps(self.record.get("matrices", {})), encoding="utf-8")
            self._matrix_paths[identity] = str(path)
        self.matrices_path = self._matrix_paths[identity]
        return self.matrices_path

    def refresh(self, *_):
        if self.record is None or self._closed:
            return
        auto = self.auto_scale.isChecked()
        self.scale.setReadOnly(auto)
        if auto:
            scale = compute_deformation_scale(self.model, self.record["results"].get("displacements", {}))
        else:
            try:
                scale = float(self.scale.text())
                if not math.isfinite(scale) or scale <= 0:
                    raise ValueError()
            except ValueError:
                scale = self._last_scale
        self._last_scale = scale
        self.scale.setText(f"{scale:.8g}")
        self.canvas.clear_force_diagrams()
        if self.canvas.reaction_diagram_active:
            self.canvas.clear_reaction_diagram()
        mode = self.mode.currentIndex()
        is_shape = mode == 0
        self.auto_scale.setEnabled(is_shape)
        self.scale.setEnabled(is_shape)
        self.shadow.setEnabled(is_shape)
        self.labels.setEnabled(mode >= 3)
        self.canvas.view_deflected = is_shape
        self.canvas.view_shadow = self.shadow.isChecked()
        self.canvas.deflection_scale = scale
        self.canvas.anim_factor = 1.
        manager = getattr(self.canvas, "vbo_manager", None)
        if manager is not None:
            manager.set_anim_factor(1.)
        self.canvas.invalidate_deflection_cache()
        self.canvas.draw_model(self.model)
        if mode == 2:
            self.canvas.show_reaction_diagram(self.model, self.record["results"].get("reactions", {}))
        elif mode >= 3:
            component = ("P", "V2", "V3", "T", "M2", "M3")[mode-3]
            self.canvas.show_force_diagram(self.model, component,
                displacements=self.record["results"].get("displacements", {}),
                matrices_path=self._matrices_file(), show_labels=self.labels.isChecked(), is_envelope=False)

    def fit_view(self, *_):
        if self.record is not None and not self._closed:
            self.canvas.set_standard_view(self.plane.currentText())

    def canvas_ready(self):
        self.refresh()
        self.fit_view()

    def cleanup(self, *_):
        if self._closed:
            return
        self._closed = True
        off_theme_changed(self._theme_callback)
        self.canvas._force_calc_token += 1
        self.canvas._pending_force_request = None
        # Camera and renderer timers are not all parented to the Qt widget.
        for owner in (self.canvas, getattr(self.canvas, "camera", None),
                      getattr(self.canvas, "animation_manager", None)):
            if owner is not None:
                for value in vars(owner).values():
                    if isinstance(value, QTimer):
                        value.stop()
        camera = getattr(self.canvas, "camera", None)
        if camera is not None and hasattr(camera, "anim"):
            camera.anim.stop()
        worker = getattr(self.canvas, "_force_worker", None)
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            if not worker.wait(3000):
                # The worker's builder holds the model; keep its input files alive.
                worker.finished.connect(lambda directory=self.directory: directory.cleanup())
                if not worker.isRunning():
                    self.directory.cleanup()
                return
        self.directory.cleanup()


class StageCanvasDialog(QDialog):
    """Compatibility wrapper; the main results workflow embeds this canvas."""
    def __init__(self, record, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle(record["name"] + " · stage model")
        _fit(self, 1000, 720)
        layout = QVBoxLayout(self)
        self.viewer = StageCanvasWidget(self)
        layout.addWidget(self.viewer, 1)
        self.record = copy.deepcopy(record)
        self.model = snapshot_model(record["model_snapshot"])
        self.viewer.set_record(self.record, self.model)
        self.canvas, self.mode, self.scale = self.viewer.canvas, self.viewer.mode, self.viewer.scale
        self.directory = self.viewer.directory
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.finished.connect(self.cleanup)

    @property
    def matrices_path(self):
        return self.viewer.matrices_path

    def refresh(self, *_):
        self.viewer.refresh()

    def cleanup(self, *_):
        self.viewer.cleanup()

    def deleteLater(self):
        _delete_when_idle(self)


def _delete_when_idle(dialog):
    """Project switching may dispose a viewer with a force read still running."""
    dialog.viewer.cleanup()
    worker = getattr(dialog.viewer.canvas, "_force_worker", None)
    if worker is not None and worker.isRunning():
        if not getattr(dialog, "_delete_pending", False):
            dialog._delete_pending = True
            worker.finished.connect(lambda owner=dialog: QDialog.deleteLater(owner))
            if not worker.isRunning():
                QDialog.deleteLater(dialog)
        return
    QDialog.deleteLater(dialog)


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
        self.source_results = results
        self.data = copy.deepcopy(results)
        self.selected_model = None
        self._disposed = False
        self.setWindowTitle("Staged Analysis Results")
        apply_dialog_style(self)
        _fit(self, 1200, 800)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        title = QLabel(self.data.get("info", {}).get("case_name", "Staged analysis"))
        font = QFont(title.font())
        font.setPointSize(15)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        sidebar = QWidget()
        sidebar.setMinimumWidth(190)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(0, 4, 10, 0)
        side_layout.addWidget(QLabel("Stage sequence"))
        self.stage_list = QListWidget()
        self.stage_list.setWordWrap(True)
        self.stage_list.setSpacing(4)
        self.stage_list.setMinimumWidth(180)
        side_layout.addWidget(self.stage_list, 1)
        self.stage_position = QLabel()
        self.stage_position.setObjectName("hint")
        side_layout.addWidget(self.stage_position)
        navigation = QHBoxLayout()
        self.previous_button = QPushButton("Previous")
        self.next_button = QPushButton("Next")
        self.previous_button.clicked.connect(lambda: self.move_stage(-1))
        self.next_button.clicked.connect(lambda: self.move_stage(1))
        navigation.addWidget(self.previous_button)
        navigation.addWidget(self.next_button)
        side_layout.addLayout(navigation)
        splitter.addWidget(sidebar)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(6, 0, 0, 0)
        self.stage_title = QLabel("No accepted stage")
        stage_font = QFont(self.stage_title.font())
        stage_font.setBold(True)
        stage_font.setPointSize(11)
        self.stage_title.setFont(stage_font)
        content_layout.addWidget(self.stage_title)
        self.summary = QLabel()
        self.summary.setObjectName("hint")
        self.summary.setWordWrap(True)
        content_layout.addWidget(self.summary)
        self.tabs = QTabWidget()
        content_layout.addWidget(self.tabs, 1)
        self.viewer = StageCanvasWidget(self)
        self.view = self.viewer.canvas
        self.tabs.addTab(self.viewer, "Model && results")
        table_page = QWidget()
        table_layout = QVBoxLayout(table_page)
        table_layout.setContentsMargins(6, 6, 6, 6)
        value_row = QHBoxLayout()
        value_row.addWidget(QLabel("Table values"))
        self.value_combo = ScrollComboBox()
        self.value_combo.addItems(["Total", "Change over stage"])
        value_row.addWidget(self.value_combo)
        self.value_hint = QLabel("Equilibrium results at the selected stage")
        self.value_hint.setObjectName("hint")
        self.value_hint.setWordWrap(True)
        value_row.addWidget(self.value_hint, 1)
        table_layout.addLayout(value_row)
        self.tables = _StageTables(model, {}, self)
        self.tables.stage_label = "stage"
        self.tables.value_label = "Total"
        self.tables.setWindowFlags(Qt.WindowType.Widget)
        self.tables.lbl_case.hide()
        self.tables.case_combo.hide()
        for button in self.tables.findChildren(QPushButton):
            if button.text() == "Close":
                button.hide()
        self.tables.tabs.setUsesScrollButtons(True)
        table_layout.addWidget(self.tables, 1)
        self.tabs.addTab(table_page, "Tables")
        splitter.addWidget(content)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([240, 900])
        layout.addWidget(splitter, 1)
        self.details = DetailsPanel(title="About these results", text="The viewport shows total results "
            "for the selected accepted stage, using its active model and properties. Auto scale magnifies "
            "deformation for visibility; magnification 1 shows the actual displacement. Change over stage "
            "tables subtract the preceding accepted results. They are not a separate equilibrium solution. "
            "Forces, stresses and model/state details retain the stored backend conventions and labelled units. "
            "A failed or cancelled run contains only stages accepted before the interruption.")
        layout.addWidget(self.details)
        buttons = QHBoxLayout()
        self.export_button = QPushButton("Export stage snapshot…")
        self.export_button.clicked.connect(self.export_snapshot)
        buttons.addWidget(self.export_button)
        buttons.addStretch()
        close = QPushButton("Close")
        close.setObjectName("secondary")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        # Retained for existing callers; the visible sequence replaces the dropdown.
        self.stage_combo = ScrollComboBox(self)
        self.stage_combo.hide()
        selected_index = None
        for index, stage in enumerate(self.data.get("stages", [])):
            item = QListWidgetItem(f"{index+1:02d}   {stage['name']}\n{stage['method']}")
            item.setToolTip(stage['name'])
            self.stage_list.addItem(item)
            self.stage_combo.addItem(stage['name'], index)
            if stage['id'] == self.data.get("selected_stage_id"):
                selected_index = index
        self.stage_list.currentRowChanged.connect(self._select_row)
        self.stage_combo.currentIndexChanged.connect(self.select_stage)
        self.value_combo.currentIndexChanged.connect(self.select_values)
        self.tables.unit_combo.currentTextChanged.connect(self.refresh_summary)
        self.finished.connect(self.cleanup)
        dialog_ref = weakref.ref(self)

        def refresh_theme(_name):
            dialog = dialog_ref()
            if dialog is not None and not dialog._disposed:
                apply_dialog_style(dialog)

        self._theme_callback = refresh_theme
        on_theme_changed(refresh_theme)
        self.destroyed.connect(lambda _obj=None: off_theme_changed(refresh_theme))
        if self.stage_combo.count():
            self.stage_combo.blockSignals(True)
            self.stage_combo.setCurrentIndex(selected_index if selected_index is not None
                                            else self.stage_combo.count() - 1)
            self.stage_combo.blockSignals(False)
            self.select_stage()
        else:
            self.status.setText("No stage was accepted. " + self.error_text())
            self.previous_button.setEnabled(False)
            self.next_button.setEnabled(False)
            self.export_button.setEnabled(False)
            self.tabs.setEnabled(False)
            self.stage_position.setText("0 accepted stages")
            self.viewer.hint.setText("Run a stage successfully to inspect its model and results.")

    def error_text(self):
        error = self.data.get("error", "")
        return str(error.get("message", error) if isinstance(error, dict) else error)

    def selected_record(self):
        index = self.stage_combo.currentData()
        return self.data["stages"][index] if index is not None else None

    def _select_row(self, index):
        if index >= 0:
            self.stage_combo.setCurrentIndex(index)

    def move_stage(self, direction):
        index = self.stage_combo.currentIndex() + direction
        if 0 <= index < self.stage_combo.count():
            self.stage_combo.setCurrentIndex(index)

    def select_stage(self, *_):
        record = self.selected_record()
        if record is None:
            return
        index = self.stage_combo.currentIndex()
        if self.stage_list.currentRow() != index:
            self.stage_list.blockSignals(True)
            self.stage_list.setCurrentRow(index)
            self.stage_list.blockSignals(False)
        self.previous_button.setEnabled(index > 0)
        self.next_button.setEnabled(index < self.stage_combo.count() - 1)
        self.stage_position.setText(f"Stage {index+1} of {self.stage_combo.count()}")
        self.selected_model = snapshot_model(record["model_snapshot"])
        self.tables.model = self.selected_model
        self.tables.stage_record = record
        self.tables.stage_label = record["name"]
        state = self.data.get("status", "")
        count = self.stage_combo.count()
        status = f"{state} · {count} accepted stage{'s' if count != 1 else ''}"
        if state != "SUCCESS" and self.error_text():
            status += " · " + self.error_text()
        self.status.setText(status)
        self.stage_title.setText(record["name"])
        self.select_values()
        self.viewer.set_record(record, self.selected_model)
        self.refresh_summary()

    def refresh_summary(self, *_):
        record = self.selected_record()
        if record is None:
            return
        raw = record["model_snapshot"]
        families = (("elements", "frames"), ("area_elements", "areas"), ("links", "links / springs"),
                    ("cables", "cables"), ("tendons", "tendons"))
        counts = [f"{len(raw[key])} {label}" for key, label in families if raw.get(key)]
        counts.insert(0, f"{len(raw.get('nodes', []))} joints")
        peak = max((math.hypot(*values[:3]) for values in record["results"].get("displacements", {}).values()), default=0.)
        units = self.tables.local_units
        self.summary.setText(record["method"] + " · " + " · ".join(counts) +
            f" · Max displacement {peak * units.length_scale:.4g} {units.length_unit_name}")

    def select_values(self, *_):
        record = self.selected_record()
        if record is None:
            return
        old_title = self.tables.tabs.tabText(self.tables.tabs.currentIndex())
        result = copy.deepcopy(record["results"])
        change = self.value_combo.currentIndex() == 1
        if change:
            result.update(copy.deepcopy(record.get("increment", {})))
        self.value_hint.setText("Difference from the previous accepted stage; viewport shows totals"
                               if change else "Equilibrium results at the selected stage")
        self.tables.value_label = self.value_combo.currentText()
        result.setdefault("info", {}).update(case_name=record["name"], type=record["method"])
        result.pop("saved_states", None)
        self.tables.full_results = result
        self.tables.results = result
        self.tables.populate_step_combo()
        self.tables.rebuild_tabs()
        for index in range(self.tables.tabs.count()):
            if self.tables.tabs.tabText(index) == old_title:
                self.tables.tabs.setCurrentIndex(index)
                break
        self.tables.lbl_title.setText(self.value_combo.currentText())

    def refresh_preview(self, *_):
        self.viewer.refresh()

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
        if self.selected_record() is not None:
            self.tabs.setCurrentIndex(0)
            self.viewer.canvas.setFocus()

    def cleanup(self, *_):
        if self._disposed:
            return
        self._disposed = True
        off_theme_changed(self._theme_callback)
        off_theme_changed(self.tables._on_theme_changed)
        self.viewer.cleanup()

    def deleteLater(self):
        self.cleanup()
        _delete_when_idle(self)
