import math

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from app.ui.theme import apply_dialog_style
from core.move_nodes import DEFAULT_MERGE_TOLERANCE, format_length_input
from core.units import LENGTH_SCALES, unit_registry


class MoveDialog(QDialog):
    """Non-modal ETABS-style Move dialog for translating selected joints/objects."""

    signal_pick_points = pyqtSignal()
    signal_apply = pyqtSignal()

    def __init__(self, parent=None, summary_provider=None):
        super().__init__(parent)
        self.setWindowTitle("Move")
        self.resize(340, 290)
        self.setModal(False)
        apply_dialog_style(self)

        self._summary_provider = summary_provider
        self.dx = 0.0
        self.dy = 0.0
        self.dz = 0.0
        self.merge_duplicates = True
        self.last_apply_succeeded = False

        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)

        self.lbl_selection = QLabel("No objects selected.")
        self.lbl_selection.setWordWrap(True)
        self.lbl_selection.setStyleSheet("color: #8a94a6; font-size: 11px;")
        layout.addWidget(self.lbl_selection)

        grp_trans = QGroupBox("Translation (Global)")
        trans_layout = QVBoxLayout()

        row_u = QHBoxLayout()
        row_u.addWidget(QLabel("Unit:"))
        self.combo_unit = QComboBox()
        self.combo_unit.addItems(list(LENGTH_SCALES.keys()))
        self.combo_unit.currentIndexChanged.connect(self._update_merge_label)
        row_u.addWidget(self.combo_unit)
        trans_layout.addLayout(row_u)

        for label_text, attr_name in (("dx:", "input_dx"), ("dy:", "input_dy"), ("dz:", "input_dz")):
            row = QHBoxLayout()
            row.addWidget(QLabel(label_text))
            edit = QLineEdit("0")
            setattr(self, attr_name, edit)
            row.addWidget(edit)
            trans_layout.addLayout(row)

        btn_pick = QPushButton("Pick Two Points on Model")
        btn_pick.clicked.connect(self.on_pick_clicked)
        trans_layout.addWidget(btn_pick)

        grp_trans.setLayout(trans_layout)
        layout.addWidget(grp_trans)

        grp_opt = QGroupBox("Options")
        opt_layout = QVBoxLayout()
        self.chk_merge = QCheckBox()
        self.chk_merge.setChecked(True)
        opt_layout.addWidget(self.chk_merge)
        grp_opt.setLayout(opt_layout)
        layout.addWidget(grp_opt)

        self.sync_default_unit()
        self.refresh_selection_summary()

        layout.addStretch()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.on_ok_clicked)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.on_apply_clicked)
        layout.addWidget(buttons)

    def selected_unit(self) -> str:
        unit = self.combo_unit.currentText()
        return unit if unit in LENGTH_SCALES else "m"

    def _update_merge_label(self):
        unit = self.selected_unit()
        tol_disp = format_length_input(DEFAULT_MERGE_TOLERANCE * LENGTH_SCALES[unit])
        self.chk_merge.setText(f"Merge duplicate joints (within {tol_disp} {unit})")

    def sync_default_unit(self):
        """Default the unit box to the active model display length unit."""
        active = unit_registry.length_unit_name
        idx = self.combo_unit.findText(active if active in LENGTH_SCALES else "m")
        if idx >= 0:
            self.combo_unit.setCurrentIndex(idx)
        self._update_merge_label()

    def refresh_selection_summary(self):
        if callable(self._summary_provider):
            self.lbl_selection.setText(self._summary_provider())

    def on_pick_clicked(self):
        self.hide()
        self.signal_pick_points.emit()

    def set_increments(self, dx: float, dy: float, dz: float):
        """Populate dx/dy/dz from SI meters into the currently selected unit."""
        scale = LENGTH_SCALES[self.selected_unit()]
        self.input_dx.setText(format_length_input(dx * scale))
        self.input_dy.setText(format_length_input(dy * scale))
        self.input_dz.setText(format_length_input(dz * scale))
        self.show()
        self.raise_()

    def _parse_inputs(self) -> bool:
        try:
            dx_disp = float(self.input_dx.text())
            dy_disp = float(self.input_dy.text())
            dz_disp = float(self.input_dz.text())
        except ValueError:
            QMessageBox.warning(self, "Invalid Input", "dx, dy, and dz must be numbers.")
            return False

        if not all(math.isfinite(v) for v in (dx_disp, dy_disp, dz_disp)):
            QMessageBox.warning(self, "Invalid Input", "dx, dy, and dz must be finite numbers.")
            return False

        if abs(dx_disp) <= 1e-12 and abs(dy_disp) <= 1e-12 and abs(dz_disp) <= 1e-12:
            QMessageBox.warning(self, "Invalid Input", "dx, dy, and dz are all zero.")
            return False

        scale = LENGTH_SCALES[self.selected_unit()]
        self.dx = dx_disp / scale
        self.dy = dy_disp / scale
        self.dz = dz_disp / scale
        self.merge_duplicates = self.chk_merge.isChecked()
        return True

    def on_ok_clicked(self):
        if self._parse_inputs():
            self.last_apply_succeeded = False
            self.signal_apply.emit()
            if self.last_apply_succeeded:
                self.accept()

    def on_apply_clicked(self):
        if self._parse_inputs():
            self.last_apply_succeeded = False
            self.signal_apply.emit()
