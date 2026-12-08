"""
reference_curve_import_dialog.py   (app/dialogs/)

Import OR modify a reference (experimental) force-displacement curve.

    ReferenceCurveImportDialog(parent, existing_names)               -> import from a file
    ReferenceCurveImportDialog(parent, existing_names, curve=dict)   -> modify a stored curve

Modify works from the RAW columns kept with the curve, so changing units / flip /
scale is exact. "Browse..." in modify mode replaces the data from another file.
result_curve() returns the dict stored in model.reference_curves (base units m, N).
"""

import copy
import os

import numpy as np
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QLineEdit,
    QComboBox, QPushButton, QCheckBox, QDialogButtonBox, QFileDialog, QMessageBox,
    QSizePolicy, QWidget, QScrollArea, QFrame, QApplication, QFormLayout,
)
from PyQt6.QtCore import QEvent, Qt
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

from app.ui.theme import apply_dialog_style, style_plot_axes, COLORS, CurveStyleEditor
from core.reference_curve import (
    parse_numeric_table, make_reference_curve, curve_raw, LENGTH_UNITS, FORCE_UNITS,
    read_peer_reference_metadata,
    ram_correction_unavailable, ram_force_adjustment, reference_curve_label, RAM_FIELDS, RAM_MOMENT_MODES,
)


class ReferenceForceConversionDialog(QDialog):
    """Edit optional force conventions without changing the imported curve on Cancel."""

    CONVENTIONS = (
        ("As reported", ""),
        ("Effective force (includes P-Delta)", "Feff provided"),
        ("Ram force: upper fixed pin", "P Ram rotation increases V"),
        ("Ram force: lower rotating pin", "P Ram rotation decreases V"),
    )

    def __init__(self, parent, record, *, active=False, length_unit="mm", force_unit="kN"):
        super().__init__(parent)
        self.setWindowTitle("Force Conversion")
        apply_dialog_style(self)
        self._record = copy.deepcopy(record)
        self._result_record = None
        self._result_active = False
        outer = QVBoxLayout(self)
        form = QFormLayout()
        self.combo_convention = QComboBox()
        for caption, label in self.CONVENTIONS:
            self.combo_convention.addItem(caption, label)
        label = record.get("p_delta_label", "")
        index = self.combo_convention.findData(label)
        if index < 0:
            self.combo_convention.addItem(f"As reported ({label})", label)
            index = self.combo_convention.count() - 1
        self.combo_convention.setCurrentIndex(index)
        form.addRow("Reported force", self.combo_convention)
        self.chk_apply = QCheckBox("Convert to horizontal force")
        self.chk_apply.setChecked(active)
        form.addRow(self.chk_apply)
        outer.addLayout(form)

        self.parameters = QWidget()
        self.parameter_form = QFormLayout(self.parameters)
        self.parameter_form.setContentsMargins(0, 0, 0, 0)
        force_row = QWidget()
        force_layout = QHBoxLayout(force_row)
        force_layout.setContentsMargins(0, 0, 0, 0)
        self.edit_axial_load = QLineEdit()
        self.combo_force_unit = QComboBox()
        self.combo_force_unit.addItems(FORCE_UNITS)
        self.combo_force_unit.setCurrentText(force_unit)
        force_layout.addWidget(self.edit_axial_load, 1)
        force_layout.addWidget(self.combo_force_unit)
        self.parameter_form.addRow("Axial compression", force_row)
        self.combo_geometry_unit = QComboBox()
        self.combo_geometry_unit.addItems(LENGTH_UNITS)
        self.combo_geometry_unit.setCurrentText(record.get("arm_unit") or length_unit)
        self.parameter_form.addRow("Height unit", self.combo_geometry_unit)
        self.combo_arm_unit = QComboBox()
        self.combo_arm_unit.addItem("Choose unit...", "")
        for unit in LENGTH_UNITS:
            self.combo_arm_unit.addItem(unit, unit)
        arm_unit = record.get("arm_unit", "")
        # Unlabelled imported arm numbers require a choice; do not infer their unit.
        if not arm_unit and not any(record.get(key) is not None for key in ("L_top", "L_bottom")):
            arm_unit = length_unit
        self.combo_arm_unit.setCurrentIndex(max(0, self.combo_arm_unit.findData(arm_unit)))
        self.parameter_form.addRow("Pin geometry unit", self.combo_arm_unit)
        self.combo_ram_moment_mode = QComboBox()
        for mode, title in RAM_MOMENT_MODES.items():
            self.combo_ram_moment_mode.addItem(title, mode)
        self.combo_ram_moment_mode.setCurrentIndex(max(0, self.combo_ram_moment_mode.findData(record.get("ram_moment_mode"))))
        self.parameter_form.addRow("Type IV conversion", self.combo_ram_moment_mode)
        self.edits = {}
        for key, caption in (("Lmeas_m", "Displacement measurement height"),
                             ("L_inflection_m", "Lateral load height"),
                             ("L_top", "Upper pin separation"),
                             ("L_bottom", "Lower pin offset")):
            edit = QLineEdit()
            self.edits[key] = edit
            self.parameter_form.addRow(caption, edit)
        self.edit_axial_load.setToolTip("Positive for compression. Enter the load used in the model or test.")
        self.edits["L_top"].setToolTip("Upper fixed pin separation for Type III; axial load offset for Type IV.")
        self.edits["L_bottom"].setToolTip("Distance from the lower ram pin to the specimen base.")
        outer.addWidget(self.parameters)
        self.lbl_geometry = QLabel()
        self.lbl_geometry.setWordWrap(True)
        outer.addWidget(self.lbl_geometry)
        self.btn_details = QPushButton("Conversion details")
        self.btn_details.setCheckable(True)
        self.btn_details.setObjectName("secondary")
        outer.addWidget(self.btn_details)
        self.lbl_details = QLabel()
        self.lbl_details.setWordWrap(True)
        self.lbl_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_details.hide()
        outer.addWidget(self.lbl_details)
        self.btn_details.toggled.connect(self.lbl_details.setVisible)
        self.lbl_error = QLabel()
        self.lbl_error.setWordWrap(True)
        outer.addWidget(self.lbl_error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Apply")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        p = record.get("axial_load_N")
        if p is not None:
            self.edit_axial_load.setText(f"{p / FORCE_UNITS[force_unit]:.17g}")
        self._force_unit = self.combo_force_unit.currentText()
        self._geometry_unit = self.combo_geometry_unit.currentText()
        for key, edit in self.edits.items():
            value = record.get(key)
            if value is None:
                continue
            if key.endswith("_m"):
                value /= LENGTH_UNITS[self._geometry_unit]
            edit.setText(f"{value:.17g}")
        self._arm_unit = self.combo_arm_unit.currentData()
        self.combo_convention.currentIndexChanged.connect(self._update_parameters)
        self.combo_ram_moment_mode.currentIndexChanged.connect(self._update_parameters)
        self.combo_force_unit.currentTextChanged.connect(self._change_force_unit)
        self.combo_geometry_unit.currentTextChanged.connect(self._change_geometry_unit)
        self.combo_arm_unit.currentIndexChanged.connect(self._change_arm_unit)
        self._initial_values = self._input_values()
        self._update_parameters()

    def _update_parameters(self, *_):
        label = self.combo_convention.currentData()
        effective = label == "Feff provided"
        lower = label == "P Ram rotation decreases V"
        ram = lower or label == "P Ram rotation increases V"
        mode = self.combo_ram_moment_mode.currentData() if lower else "strict_fh"
        self.chk_apply.setEnabled(effective or ram)
        self.chk_apply.setText("Convert to PEER Eq. 3.7 equivalent force" if mode == "peer_eq37_equivalent"
                               else "Convert to horizontal force")
        if not self.chk_apply.isEnabled():
            self.chk_apply.setChecked(False)
        self.parameters.setVisible(effective or ram)
        for key in ("L_inflection_m", "L_top", "L_bottom"):
            self.parameter_form.setRowVisible(self.edits[key], ram)
        self.parameter_form.setRowVisible(self.combo_arm_unit, ram)
        self.parameter_form.setRowVisible(self.combo_ram_moment_mode, lower)
        top_caption = "Axial load offset" if label == "P Ram rotation decreases V" else "Upper pin separation"
        self.parameter_form.labelForField(self.edits["L_top"]).setText(top_caption)
        self.lbl_geometry.setText(
            "Measurement and lateral load heights must match. The upper offset contributes a base moment."
            if mode == "peer_eq37_equivalent" else
            "Use a separate displacement control node below the lateral load. Axial load offset must be zero."
            if mode == "lmeas_chord_fh" else
            "Measurement and lateral load heights must match. Axial load offset must be zero."
            if label == "P Ram rotation decreases V" else
            "Measurement and lateral load heights must match. Upper pin separation must be positive."
            if ram else "")
        self.lbl_geometry.setVisible(ram)
        self.btn_details.setVisible(effective or ram)
        self.lbl_details.setText(
            "FH = Feff − P·Δ / measurement height. Use signed displacement and compression-positive P."
            if effective else
            "FH = reported force + P·sin(atan(Δ / upper pin separation)). "
            "The upper ram pin stays fixed while the specimen displaces."
            if label == "P Ram rotation increases V" else
            "α = atan(Δ (L + a) / (Lmeas (L + a + b))). FH = reported force − P sin(α). "
            "Feq = FH + P Δ a / (L Lmeas), so Feq L + P Δ gives the PEER Eq. 3.7 base moment."
            if mode == "peer_eq37_equivalent" else
            "FH = reported force − P sin(atan(Δmeas L / (Lmeas (L + b)))). "
            "The model applies lateral and axial loads at L and drives displacement at Lmeas."
            if mode == "lmeas_chord_fh" else
            "FH = reported force − P·sin(atan(Δ / (lateral load height + lower pin offset))). "
            "The lower ram pin rotates; this conversion requires zero axial load offset."
            if ram else "")
        self.lbl_details.setVisible((effective or ram) and self.btn_details.isChecked())
        self.lbl_error.clear()

    @staticmethod
    def _convert_edit(edit, factor):
        try:
            value = float(edit.text())
        except ValueError:
            return
        edit.setText(f"{value * factor:.17g}")

    def _change_force_unit(self, unit):
        self._convert_edit(self.edit_axial_load, FORCE_UNITS[self._force_unit] / FORCE_UNITS[unit])
        self._force_unit = unit

    def _change_geometry_unit(self, unit):
        factor = LENGTH_UNITS[self._geometry_unit] / LENGTH_UNITS[unit]
        for key in ("Lmeas_m", "L_inflection_m"):
            self._convert_edit(self.edits[key], factor)
        self._geometry_unit = unit

    def _change_arm_unit(self, *_):
        unit = self.combo_arm_unit.currentData()
        if self._arm_unit and unit:
            factor = LENGTH_UNITS[self._arm_unit] / LENGTH_UNITS[unit]
            for key in ("L_top", "L_bottom"):
                self._convert_edit(self.edits[key], factor)
        self._arm_unit = unit

    def _input_values(self):
        return (self.edit_axial_load.text(), self._force_unit,
                tuple(edit.text() for edit in self.edits.values()), self._geometry_unit,
                self.combo_arm_unit.currentData())

    @staticmethod
    def _optional_number(edit, factor=1.):
        return float(edit.text()) * factor if edit.text().strip() else None

    def _on_accept(self):
        record = copy.deepcopy(self._record)
        label = self.combo_convention.currentData()
        active = self.chk_apply.isChecked()
        record["p_delta_label"] = label
        if label == "P Ram rotation decreases V":
            mode = self.combo_ram_moment_mode.currentData()
            if mode != "strict_fh" or record.get("ram_moment_mode"):
                record["ram_moment_mode"] = mode
        else:
            record.pop("ram_moment_mode", None)
        if label in {value for _, value in self.CONVENTIONS[1:]}:
            try:
                if self._input_values() != self._initial_values:
                    record["axial_load_N"] = self._optional_number(self.edit_axial_load, FORCE_UNITS[self._force_unit])
                    record["Lmeas_m"] = self._optional_number(self.edits["Lmeas_m"], LENGTH_UNITS[self._geometry_unit])
                    if label != "Feff provided":
                        record["L_inflection_m"] = self._optional_number(self.edits["L_inflection_m"], LENGTH_UNITS[self._geometry_unit])
                        for key in ("L_top", "L_bottom"):
                            record[key] = self._optional_number(self.edits[key])
                        record["arm_unit"] = self.combo_arm_unit.currentData()
                # Use the existing conversion validation, including its geometry restrictions.
                make_reference_curve("Check", [0.], [0.], "m", "N",
                                     **record, feff_to_fh=active and label == "Feff provided",
                                     ram_to_fh=active and label != "Feff provided")
            except (ValueError, TypeError, OverflowError) as exc:
                self.lbl_error.setText(str(exc) if str(exc) else "Enter the required values.")
                return
        self._result_record, self._result_active = record, active
        self.accept()

    def result_conversion(self):
        return self._result_record, self._result_active


class ReferenceCurveImportDialog(QDialog):
    def __init__(self, parent, existing_names, path=None, curve=None, reference_data_path=None):
        super().__init__(parent)
        self._editing = curve is not None
        self.setWindowTitle("Modify Reference Curve" if self._editing else "Import Reference Curve")
        self.setModal(True)
        available = self.screen().availableGeometry()
        self.resize(min(1020, int(available.width() * .92)),
                    min(700, int(available.height() * .88)))
        apply_dialog_style(self)

        own = curve["name"] if self._editing else None
        self._existing = {n for n in existing_names if n != own}
        self._table = None
        self._path = ""
        self._curve = None
        self._record = {key: curve[key] for key in (*RAM_FIELDS, "configuration") if curve and key in curve}
        if reference_data_path:
            # The parent resolves this only after matching the retained raw data.
            linked = read_peer_reference_metadata(reference_data_path)
            for key, value in linked.items():
                if self._record.get(key) is None or self._record.get(key) == "":
                    self._record[key] = value

        self._build_ui()
        if self._editing:
            self._load_stored(curve)
        elif path:
            self._load_file(path)
        self._update_record()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        content = QHBoxLayout()
        outer.addLayout(content, 1)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.viewport().setAutoFillBackground(False)
        body_widget = QWidget()
        body_widget.setObjectName("referenceScrollBody")
        body_widget.setStyleSheet("#referenceScrollBody { background: transparent; }")
        body = QVBoxLayout(body_widget)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(12)
        self.scroll_area.setWidget(body_widget)
        content.addWidget(self.scroll_area, 1)

        source_box = QGroupBox("Reference curve")
        source = QGridLayout(source_box)
        source.addWidget(QLabel("Name"), 0, 0)
        self.edit_name = QLineEdit()
        source.addWidget(self.edit_name, 0, 1)

        source.addWidget(QLabel("File"), 1, 0)
        self.edit_path = QLineEdit()
        self.edit_path.setReadOnly(True)
        source.addWidget(self.edit_path, 1, 1)
        btn = QPushButton("Replace from file..." if self._editing else "Browse...")
        btn.setObjectName("secondary")
        btn.clicked.connect(self._on_browse)
        source.addWidget(btn, 2, 1)
        source.setColumnStretch(1, 1)

        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        source.addWidget(self.lbl_info, 3, 0, 1, 2)
        body.addWidget(source_box)

        box = QGroupBox("Columns and units")
        g = QGridLayout(box)
        g.setHorizontalSpacing(4)
        g.setContentsMargins(6, 12, 6, 6)
        for column, caption in enumerate(("Column", "Unit")):
            g.addWidget(QLabel(caption), 0, column)

        g.addWidget(QLabel("Displacement"), 1, 0, 1, 2)
        self.combo_xcol = QComboBox()
        self.combo_xcol.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_xcol.setMinimumContentsLength(2)
        g.addWidget(self.combo_xcol, 2, 0)
        self.combo_xunit = QComboBox()
        self.combo_xunit.addItems(LENGTH_UNITS.keys())
        self.combo_xunit.setCurrentText("mm")
        g.addWidget(self.combo_xunit, 2, 1)
        self.edit_sx = QLineEdit("1")

        g.addWidget(QLabel("Force"), 3, 0, 1, 2)
        self.combo_ycol = QComboBox()
        self.combo_ycol.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_ycol.setMinimumContentsLength(2)
        g.addWidget(self.combo_ycol, 4, 0)
        self.combo_yunit = QComboBox()
        self.combo_yunit.addItems(FORCE_UNITS.keys())
        self.combo_yunit.setCurrentText("kN")
        g.addWidget(self.combo_yunit, 4, 1)
        self.edit_sy = QLineEdit("1")

        self.chk_flip_x = QCheckBox("Reverse displacement")
        self.chk_flip_y = QCheckBox("Reverse force")
        for column in (0, 1):
            g.setColumnStretch(column, 1)
        body.addWidget(box)

        self.btn_transforms = QPushButton("Sign and scale")
        self.btn_transforms.setCheckable(True)
        self.btn_transforms.setObjectName("secondary")
        body.addWidget(self.btn_transforms)
        self.transforms = QWidget()
        transform_layout = QFormLayout(self.transforms)
        transform_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        transform_layout.addRow("Displacement scale", self.edit_sx)
        transform_layout.addRow("Force scale", self.edit_sy)
        transform_layout.addRow(self.chk_flip_x)
        transform_layout.addRow(self.chk_flip_y)
        body.addWidget(self.transforms)
        self.transforms.hide()
        self.btn_transforms.toggled.connect(self.transforms.setVisible)

        # Preserve the established correction state and diagnostics; expose them
        # through the optional conversion editor rather than the ordinary import form.
        self.record_state = QWidget(self)
        self.record_state.hide()
        self.lbl_record = QLabel(self.record_state)
        self.lbl_record.setWordWrap(True)
        self.btn_record = QPushButton("Import PEER record...")
        self.btn_record.setObjectName("secondary")
        self.btn_record.clicked.connect(self._on_read_record)
        self.btn_conversion = QPushButton("Force conversion...")
        self.btn_conversion.setObjectName("secondary")
        self.btn_conversion.clicked.connect(self._on_force_conversion)
        body.addWidget(self.btn_conversion)
        body.addWidget(self.btn_record)
        self.lbl_conversion = QLabel()
        self.lbl_conversion.setWordWrap(True)
        body.addWidget(self.lbl_conversion)

        self.lbl_arms = QLabel(self.record_state)
        self.lbl_arms.setWordWrap(True)
        self.combo_arm_unit = QComboBox(self.record_state)
        self.combo_arm_unit.addItem("Choose arm unit…", "")
        for unit in LENGTH_UNITS:
            self.combo_arm_unit.addItem(unit, unit)
        self.combo_arm_unit.setToolTip("Unit of the recorded L-Top and L-Bottom numbers; records do not declare it.")
        self.lbl_configuration = QLabel(self.record_state)
        self.lbl_configuration.setWordWrap(True)

        self.chk_feff_to_fh = QCheckBox("Effective force to horizontal force", self.record_state)
        self.chk_feff_to_fh.setToolTip("Uses signed displacement and compression-positive specimen P.")
        self.chk_ram_to_fh = QCheckBox("Ram force to horizontal force", self.record_state)
        self.chk_ram_to_fh.setToolTip("Signed Δ, compression-positive P. III adds P sin(atan(Δ/a)); IV subtracts the ram component.")
        self.lbl_ram_reason = QLabel(self.record_state)
        self.lbl_ram_reason.setWordWrap(True)
        self.lbl_ram_difference = QLabel(self.record_state)
        self.lbl_ram_difference.setWordWrap(True)
        for label in (self.lbl_info, self.lbl_record, self.lbl_arms,
                      self.lbl_configuration, self.lbl_ram_reason, self.lbl_ram_difference):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.btn_appearance = QPushButton("Appearance and notes")
        self.btn_appearance.setCheckable(True)
        self.btn_appearance.setObjectName("secondary")
        body.addWidget(self.btn_appearance)
        self.appearance = QWidget()
        sl = QVBoxLayout(self.appearance)
        self.style = CurveStyleEditor(default_width=1.2, default_style="--")
        # Reuse the shared editor's signals and values in a narrower form layout.
        old_style_layout = self.style.layout()
        while old_style_layout.count():
            item = old_style_layout.takeAt(0)
            widget = item.widget()
            if widget is not None and isinstance(widget, QLabel):
                widget.deleteLater()
        from PyQt6 import sip
        sip.delete(old_style_layout)
        style_layout = QFormLayout(self.style)
        style_layout.setContentsMargins(0, 0, 0, 0)
        style_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        color_row = QWidget()
        colors = QHBoxLayout(color_row)
        colors.setContentsMargins(0, 0, 0, 0)
        colors.addWidget(self.style.btn_color)
        colors.addWidget(self.style.btn_auto)
        colors.addStretch()
        style_layout.addRow("Color", color_row)
        style_layout.addRow("Width", self.style.spin_width)
        style_layout.addRow("Line", self.style.combo_style)
        for button, width in ((self.style.btn_color, 64), (self.style.btn_auto, 56)):
            button.setStyleSheet("min-width: 0px;")
            button.setFixedWidth(width)
        sl.addWidget(self.style)
        notes = QHBoxLayout()
        notes.addWidget(QLabel("Notes"))
        self.edit_notes = QLineEdit()
        notes.addWidget(self.edit_notes, 1)
        sl.addLayout(notes)
        body.addWidget(self.appearance)
        self.appearance.hide()
        self.btn_appearance.toggled.connect(self.appearance.setVisible)
        body.addStretch(1)

        preview_box = QGroupBox("Preview")
        preview = QVBoxLayout(preview_box)
        self.figure = Figure(figsize=(5, 3.2))
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setMinimumSize(260, 240)
        preview_box.setMinimumWidth(270)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.ax = self.figure.add_subplot(111)
        preview.addWidget(self.canvas)
        content.addWidget(preview_box, 1)

        self.button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.button_box.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
        self.button_box.button(QDialogButtonBox.StandardButton.Ok).setText("Save" if self._editing else "Import")
        self.button_box.button(QDialogButtonBox.StandardButton.Cancel).setObjectName("secondary")
        self.button_box.accepted.connect(self._on_accept)
        self.button_box.rejected.connect(self.reject)
        outer.addWidget(self.button_box)

        # Page scrolling must not edit a unit, column, or line style under the pointer.
        for widget in body_widget.findChildren(QWidget) + self.record_state.findChildren(QWidget):
            widget.installEventFilter(self)

        for w in (self.combo_xcol, self.combo_ycol, self.combo_xunit, self.combo_yunit):
            w.currentIndexChanged.connect(self._preview)
        for w in (self.chk_flip_x, self.chk_flip_y, self.chk_feff_to_fh, self.chk_ram_to_fh):
            w.toggled.connect(self._preview)
        for w in (self.edit_sx, self.edit_sy):
            w.textChanged.connect(self._preview)
        self.style.changed.connect(self._preview)
        self.combo_arm_unit.currentIndexChanged.connect(self._preview)

    def _on_force_conversion(self):
        dialog = ReferenceForceConversionDialog(
            self, self._record,
            active=self.chk_feff_to_fh.isChecked() or self.chk_ram_to_fh.isChecked(),
            length_unit=self.combo_xunit.currentText(), force_unit=self.combo_yunit.currentText())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        record, active = dialog.result_conversion()
        self._record = record
        for check in (self.chk_feff_to_fh, self.chk_ram_to_fh):
            check.blockSignals(True)
            check.setChecked(False)
            check.blockSignals(False)
        self._load_arm_unit()
        self._update_record()
        if active:
            check = self.chk_feff_to_fh if record.get("p_delta_label") == "Feff provided" else self.chk_ram_to_fh
            check.setChecked(True)
        self._preview()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel:
            popup = QApplication.activePopupWidget()
            if popup is not None and (watched is popup or popup.isAncestorOf(watched)):
                return super().eventFilter(watched, event)
            bar = self.scroll_area.verticalScrollBar()
            if event.pixelDelta().y():
                bar.setValue(bar.value() - event.pixelDelta().y())
            else:
                QApplication.sendEvent(bar, event)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def _load_arm_unit(self):
        index = self.combo_arm_unit.findData(self._record.get("arm_unit", ""))
        self.combo_arm_unit.setCurrentIndex(max(0, index))

    def _update_record(self):
        label = self._record.get("p_delta_label", "")
        self.chk_feff_to_fh.setVisible(label == "Feff provided")
        xu, yu = self.combo_xunit.currentText(), self.combo_yunit.currentText()
        parts = [label] if label else ["No specimen P-D label linked."]
        p, length = self._record.get("axial_load_N"), self._record.get("Lmeas_m")
        if p is not None:
            parts.append(f"P = {p / FORCE_UNITS[yu]:.8g} {yu} (compression positive)")
        if length is not None:
            parts.append(f"Lmeas = {length / LENGTH_UNITS[xu]:.8g} {xu}")
        if self._record.get("L_inflection_m") is not None:
            parts.append(f"L = {self._record['L_inflection_m'] / LENGTH_UNITS[xu]:.8g} {xu}")
        self.lbl_record.setText("; ".join(parts))
        unit = self.combo_arm_unit.currentData() or "unit unspecified"
        arms = [f"{name} = {self._record[key]:.8g} {unit}"
                for name, key in (("L-Top", "L_top"), ("L-Bottom", "L_bottom"))
                if self._record.get(key) is not None]
        self.lbl_arms.setText("; ".join(arms) or "No arm values linked.")
        self.combo_arm_unit.setEnabled(bool(arms))
        self.lbl_configuration.setText("Configuration: " + (self._record.get("configuration") or "unavailable"))
        reason = ram_correction_unavailable(**self._ram_fields())
        self.chk_ram_to_fh.setEnabled(not reason)
        if reason:
            self.chk_ram_to_fh.blockSignals(True)
            self.chk_ram_to_fh.setChecked(False)
            self.chk_ram_to_fh.blockSignals(False)
        mode = self._record.get("ram_moment_mode") or "strict_fh"
        self.lbl_ram_reason.setText(reason or RAM_MOMENT_MODES[mode])
        active = self.chk_feff_to_fh.isChecked() or self.chk_ram_to_fh.isChecked()
        self.lbl_conversion.setText(RAM_MOMENT_MODES[mode] if self.chk_ram_to_fh.isChecked() and not reason
                                    else "Converted to horizontal force" if active else "")
        self.lbl_conversion.setVisible(active)

    def _ram_fields(self):
        fields = {key: self._record.get(key) for key in RAM_FIELDS}
        fields["arm_unit"] = self.combo_arm_unit.currentData() or ""
        return fields

    def _on_read_record(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import PEER Record", os.path.dirname(self._path),
            "Text files (*.txt);;All files (*)")
        if not path:
            return
        record = read_peer_reference_metadata(metadata_path=path)
        if not record.get("p_delta_label"):
            QMessageBox.warning(self, "PEER Record", "No P-D force label was found in this PEER record.")
            return
        self._record = record
        self._load_arm_unit()
        self.chk_feff_to_fh.setChecked(False)
        self.chk_ram_to_fh.setChecked(False)
        self._preview()
        self._on_force_conversion()

    def _fill_columns(self, ncols, xi=0, yi=1):
        for c in (self.combo_xcol, self.combo_ycol):
            c.blockSignals(True)
            c.clear()
            c.addItems([f"Column {i + 1}" for i in range(ncols)])
        self.combo_xcol.setCurrentIndex(xi)
        self.combo_ycol.setCurrentIndex(yi)
        for c in (self.combo_xcol, self.combo_ycol):
            c.blockSignals(False)

    def _load_stored(self, curve):
        self._load_arm_unit()
        rx, ry, xu, yu, fx, fy, sx, sy = curve_raw(curve)
        self._table = {"data": np.column_stack([rx, ry]), "header": [],
                       "declared_count": None, "skipped_rows": 0}
        self._path = curve.get("source", "")
        self.edit_path.setText(self._path or "(stored data)")
        self._fill_columns(2)
        self.combo_xunit.setCurrentText(xu)
        self.combo_yunit.setCurrentText(yu)
        self.chk_flip_x.setChecked(fx)
        self.chk_flip_y.setChecked(fy)
        self.edit_sx.setText(f"{sx:g}")
        self.edit_sy.setText(f"{sy:g}")
        self.edit_name.setText(curve["name"])
        self.edit_notes.setText(curve.get("notes", ""))
        self.style.set_values(curve.get("color", ""), curve.get("linewidth", 1.2),
                              curve.get("linestyle", "--"))
        self.chk_feff_to_fh.setChecked(bool(curve.get("feff_to_fh", False)))
        self.chk_ram_to_fh.setChecked(bool(curve.get("ram_to_fh", False)))
        self.lbl_info.setText(f"{len(rx)} stored points")
        self._preview()

    def _on_browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Reference Curve File", "",
            "Text / data files (*.txt *.dat *.csv *.tsv *.asc);;All files (*)")
        if path:
            self._load_file(path)

    def _load_file(self, path):
        try:
            t = parse_numeric_table(path)
        except Exception as e:
            QMessageBox.warning(self, "Cannot Read File", str(e))
            return
        self._table, self._path = t, path
        self._record = read_peer_reference_metadata(path)
        self._load_arm_unit()
        self.chk_feff_to_fh.setChecked(False)
        self.chk_ram_to_fh.setChecked(False)
        self.edit_path.setText(path)

        n, ncols = t["data"].shape
        self._fill_columns(ncols)

        if not self._editing or not self.edit_name.text().strip():
            title = t["header"][0].strip() if t["header"] else ""
            if len(title) >= 6 and title.startswith('"""') and title.endswith('"""'):
                title = title[3:-3].strip()
            self.edit_name.setText(title or os.path.splitext(os.path.basename(path))[0])

        msg = f"{n} points · {ncols} columns"
        details = f"{len(t['header'])} header line(s) skipped."
        if t["declared_count"] is not None:
            details += f" Header declares {t['declared_count']} points."
            if t["declared_count"] != n:
                msg += f"\nPoint count differs from header ({t['declared_count']})."
        if t["skipped_rows"]:
            msg += f"\n{t['skipped_rows']} rows with a different column count were ignored."
        self.lbl_info.setText(msg)
        self.lbl_info.setToolTip(details)
        self._preview()

    def _scales(self):
        try:
            return float(self.edit_sx.text()), float(self.edit_sy.text())
        except ValueError:
            return None

    def _build_curve(self):
        if self._table is None:
            return None
        sc = self._scales()
        if sc is None:
            return None
        xi, yi = self.combo_xcol.currentIndex(), self.combo_ycol.currentIndex()
        if xi < 0 or yi < 0 or xi == yi:
            return None
        d = self._table["data"]
        color, width, style = self.style.values()
        return make_reference_curve(
            self.edit_name.text() or "Reference", d[:, xi], d[:, yi],
            self.combo_xunit.currentText(), self.combo_yunit.currentText(),
            self.chk_flip_x.isChecked(), self.chk_flip_y.isChecked(),
            sc[0], sc[1], source=self._path, notes=self.edit_notes.text().strip(),
            color=color, linewidth=width, linestyle=style,
            p_delta_label=self._record.get("p_delta_label", ""),
            axial_load_N=self._record.get("axial_load_N"), Lmeas_m=self._record.get("Lmeas_m"),
            feff_to_fh=self.chk_feff_to_fh.isChecked(),
            L_top=self._record.get("L_top"), L_bottom=self._record.get("L_bottom"),
            arm_unit=self.combo_arm_unit.currentData() or "",
            configuration=self._record.get("configuration", ""),
            L_inflection_m=self._record.get("L_inflection_m"),
            ram_to_fh=self.chk_ram_to_fh.isChecked(), ram_moment_mode=self._record.get("ram_moment_mode", ""))

    def _preview(self, *_):
        self.ax.clear()
        style_plot_axes(self.figure, self.ax)
        self._update_record()
        self.lbl_ram_difference.clear()
        try:
            c = self._build_curve()
        except ValueError as exc:
            c = None
            self.ax.text(0.5, 0.5, str(exc), ha="center", va="center",
                         transform=self.ax.transAxes, wrap=True)
        if c is not None:
            xs = np.array(c["x"]) / LENGTH_UNITS[self.combo_xunit.currentText()]
            ys = np.array(c["y"]) / FORCE_UNITS[self.combo_yunit.currentText()]
            self.ax.plot(xs, ys, color=c["color"] or COLORS["accent"],
                         linewidth=c["linewidth"], linestyle=c["linestyle"], label=reference_curve_label(c))
            if c.get("ram_to_fh"):
                exact = ram_force_adjustment(c["x"], **self._ram_fields())
                linear = ram_force_adjustment(c["x"], **self._ram_fields(), small_angle=True)
                before = np.asarray(c["y"]) - exact
                factor = FORCE_UNITS[self.combo_yunit.currentText()]
                self.lbl_ram_difference.setText(
                    f"Peak +: {max(before)/factor:.8g} → {max(c['y'])/factor:.8g}; "
                    f"peak −: {min(before)/factor:.8g} → {min(c['y'])/factor:.8g} "
                    f"{self.combo_yunit.currentText()}. Exact vs small-angle max |ΔF| = "
                    f"{max(abs(exact-linear))/factor:.8g} {self.combo_yunit.currentText()}.")
                self.ax.legend(fontsize=8)
            self.ax.axhline(0, color=COLORS["text_secondary"], lw=0.8)
            self.ax.axvline(0, color=COLORS["text_secondary"], lw=0.8)
            self.ax.set_xlabel(f"Displacement ({self.combo_xunit.currentText()})")
            self.ax.set_ylabel(f"Force ({self.combo_yunit.currentText()})")
        self.figure.tight_layout()
        self.canvas.draw_idle()

    def _on_accept(self):
        if self._table is None:
            QMessageBox.warning(self, "No File", "Select a file first.")
            return
        name = self.edit_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Name Required", "Please enter a name for this curve.")
            return
        if name in self._existing:
            QMessageBox.warning(self, "Duplicate Name", "A reference curve with that name already exists.")
            return
        if self._scales() is None:
            QMessageBox.warning(self, "Invalid Scale", "Scale factors must be numbers.")
            return
        if self.combo_xcol.currentIndex() == self.combo_ycol.currentIndex():
            QMessageBox.warning(self, "Columns", "Horizontal and vertical columns must differ.")
            return
        try:
            self._curve = self._build_curve()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Reference Correction", str(exc))
            return
        self.accept()

    def result_curve(self):
        return self._curve
