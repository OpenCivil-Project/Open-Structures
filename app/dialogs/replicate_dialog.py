import math

from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                             QLineEdit, QPushButton, QCheckBox, QGroupBox, 
                             QTabWidget, QWidget, QDialogButtonBox, QMessageBox,
                             QComboBox)
from PyQt6.QtCore import pyqtSignal

from app.ui.theme import apply_dialog_style
from core.move_nodes import format_length_input
from core.units import LENGTH_SCALES, unit_registry

class ReplicateDialog(QDialog):
                                                        
    signal_pick_points = pyqtSignal()
    signal_apply = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Replicate")
        self.resize(350, 400)
        self.setModal(False)
        apply_dialog_style(self)
        
        self.dx = 0.0
        self.dy = 0.0
        self.dz = 0.0
        self.num = 1
        self.delete_original = False
        
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        
        tabs = QTabWidget()
        self.tab_linear = QWidget()
        tabs.addTab(self.tab_linear, "Linear")
        layout.addWidget(tabs)
        
        lin_layout = QVBoxLayout(self.tab_linear)
        
        grp_inc = QGroupBox("Increments (Global)")
        inc_layout = QVBoxLayout()

        row_u = QHBoxLayout()
        row_u.addWidget(QLabel("Unit:"))
        self.combo_unit = QComboBox()
        self.combo_unit.addItems(list(LENGTH_SCALES.keys()))
        row_u.addWidget(self.combo_unit)
        inc_layout.addLayout(row_u)
        self.sync_default_unit()
        
        row_x = QHBoxLayout()
        row_x.addWidget(QLabel("dx:"))
        self.input_dx = QLineEdit("0.0")
        row_x.addWidget(self.input_dx)
        inc_layout.addLayout(row_x)

        row_y = QHBoxLayout()
        row_y.addWidget(QLabel("dy:"))
        self.input_dy = QLineEdit("0.0")
        row_y.addWidget(self.input_dy)
        inc_layout.addLayout(row_y)

        row_z = QHBoxLayout()
        row_z.addWidget(QLabel("dz:"))
        self.input_dz = QLineEdit("0.0")
        row_z.addWidget(self.input_dz)
        inc_layout.addLayout(row_z)

        btn_pick = QPushButton("Pick Two Points on Model")
        btn_pick.clicked.connect(self.on_pick_clicked)
        inc_layout.addWidget(btn_pick)
        
        grp_inc.setLayout(inc_layout)
        lin_layout.addWidget(grp_inc)

        grp_data = QGroupBox("Increment Data")
        data_layout = QHBoxLayout()
        data_layout.addWidget(QLabel("Number:"))
        self.input_num = QLineEdit("1")
        data_layout.addWidget(self.input_num)
        grp_data.setLayout(data_layout)
        lin_layout.addWidget(grp_data)

        grp_opt = QGroupBox("Options")
        opt_layout = QVBoxLayout()
        self.chk_delete = QCheckBox("Delete Original Objects")
        opt_layout.addWidget(self.chk_delete)
        grp_opt.setLayout(opt_layout)
        lin_layout.addWidget(grp_opt)

        lin_layout.addStretch()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Apply |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.on_ok_clicked)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.on_apply_clicked)
        layout.addWidget(buttons)

    def on_pick_clicked(self):
        """Hides dialog and emits signal to Main Window"""
        self.hide()
        self.signal_pick_points.emit()

    def selected_unit(self) -> str:
        unit = self.combo_unit.currentText()
        return unit if unit in LENGTH_SCALES else "m"

    def sync_default_unit(self):
        """Defaults the unit box to the active model display length unit."""
        active = unit_registry.length_unit_name
        idx = self.combo_unit.findText(active if active in LENGTH_SCALES else "m")
        if idx >= 0:
            self.combo_unit.setCurrentIndex(idx)

    def set_increments(self, dx, dy, dz):
        """Called by Main Window after picking points (values arrive in SI meters)."""
        scale = LENGTH_SCALES[self.selected_unit()]
        self.input_dx.setText(format_length_input(dx * scale))
        self.input_dy.setText(format_length_input(dy * scale))
        self.input_dz.setText(format_length_input(dz * scale))
        self.show()                 
        self.raise_()

    def _parse_inputs(self):
        """Reads and validates the input fields. Returns True on success.
        Converts entered values from the selected length unit into SI meters."""
        try:
            dx_disp = float(self.input_dx.text())
            dy_disp = float(self.input_dy.text())
            dz_disp = float(self.input_dz.text())
            num = int(self.input_num.text())
        except ValueError:
            QMessageBox.warning(self, "Invalid Input",
                                "dx, dy, and dz must be numbers, and Number must be a whole number.")
            return False

        if not all(math.isfinite(v) for v in (dx_disp, dy_disp, dz_disp)):
            QMessageBox.warning(self, "Invalid Input", "dx, dy, and dz must be finite numbers.")
            return False

        if num < 1:
            QMessageBox.warning(self, "Invalid Input", "Number must be at least 1.")
            return False

        if dx_disp == 0 and dy_disp == 0 and dz_disp == 0 and not self.chk_delete.isChecked():
            QMessageBox.warning(self, "Invalid Input",
                                "dx, dy and dz are all zero, so the copies would land "
                                "on the originals.")
            return False

        scale = LENGTH_SCALES[self.selected_unit()]
        self.dx = dx_disp / scale
        self.dy = dy_disp / scale
        self.dz = dz_disp / scale
        self.num = num
        self.delete_original = self.chk_delete.isChecked()
        return True

    def on_ok_clicked(self):
        if self._parse_inputs():
            self.signal_apply.emit()
            self.accept()

    def on_apply_clicked(self):
        if self._parse_inputs():
            self.signal_apply.emit()
