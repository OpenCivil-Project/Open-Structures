import numpy as np
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                             QPushButton, QLineEdit, QComboBox, QGroupBox, 
                             QRadioButton, QGridLayout, QMessageBox, QTabWidget, QWidget)
from PyQt6.QtCore import Qt

from core.units import unit_registry
from app.commands import CmdAssignJointSpring
from app.ui.theme import apply_dialog_style

class AdvancedSpringDialog(QDialog):
    """Sub-dialog to handle the 6x6 coupled stiffness or damping matrix."""
    def __init__(self, parent, current_matrix=None, is_damping=False):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Coupled 6x6 Joint Damping" if is_damping else "Coupled 6x6 Joint Spring")
        self.setModal(True)
        
        u_f = unit_registry.force_unit_name
        u_l = unit_registry.length_unit_name
        
        layout = QVBoxLayout(self)
        
        matrix_group = QGroupBox(
            "Upper Damping Matrix - Global Coordinate System"
            if is_damping else "Upper Stiffness Matrix - Local Coordinate System"
        )
        grid = QGridLayout()
        
        self.inputs = {}
        headers = ['u1', 'u2', 'u3', 'r1', 'r2', 'r3']
        
        for j, h in enumerate(headers):
            lbl = QLabel(h)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(lbl, 0, j * 2 + 1)
            
        for i in range(6):
                        
            grid.addWidget(QLabel(headers[i]), i + 1, 0)
            for j in range(6):
                if j >= i:
                    le = QLineEdit("0")
                    le.setFixedWidth(60)
                    
                    if i < 3 and j < 3:
                        unit_str = f"{u_f}·s/{u_l}" if is_damping else f"{u_f}/{u_l}"
                    elif (i < 3 and j >= 3) or (i >= 3 and j < 3):
                        unit_str = f"{u_f}·s/rad" if is_damping else f"{u_f}/rad"
                    else:
                        unit_str = f"{u_f}-{u_l}·s/rad" if is_damping else f"{u_f}-{u_l}/rad"

                    unit_lbl = QLabel(unit_str)
                    
                    self.inputs[(i, j)] = le
                    
                    cell_layout = QHBoxLayout()
                    cell_layout.addWidget(le)
                    cell_layout.addWidget(unit_lbl)
                    cell_layout.setContentsMargins(0, 0, 0, 0)
                    
                    grid.addLayout(cell_layout, i + 1, j * 2 + 1)

        matrix_group.setLayout(grid)
        layout.addWidget(matrix_group)
        
        btn_layout = QVBoxLayout()
        
        self.btn_clear_off = QPushButton("Clear Off-Diagonal Terms")
        self.btn_clear_off.setFixedWidth(200)
        self.btn_clear_off.clicked.connect(self.clear_off_diagonals)
        
        bottom_btns = QHBoxLayout()
        self.btn_ok = QPushButton("OK")
        self.btn_cancel = QPushButton("Cancel")
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)
        
        bottom_btns.addStretch()
        bottom_btns.addWidget(self.btn_ok)
        bottom_btns.addWidget(self.btn_cancel)
        bottom_btns.addStretch()
        
        btn_layout.addWidget(self.btn_clear_off, alignment=Qt.AlignmentFlag.AlignCenter)
        btn_layout.addLayout(bottom_btns)
        
        layout.addLayout(btn_layout)

        if current_matrix is not None:
            self.populate_matrix(current_matrix)

    def clear_off_diagonals(self):
        """Zeroes out all terms where i != j"""
        for (i, j), le in self.inputs.items():
            if i != j:
                le.setText("0")

    def populate_matrix(self, matrix):
        """Fills the UI from an existing 6x6 array."""
        for (i, j), le in self.inputs.items():
            le.setText(str(matrix[i, j]))

    def get_matrix(self):
        """Returns a full, symmetric 6x6 numpy array from UI inputs."""
        mat = np.zeros((6, 6))
        for (i, j), le in self.inputs.items():
            try:
                val = float(le.text() or 0)
            except ValueError:
                val = 0.0
            mat[i, j] = val
            mat[j, i] = val                             
        return mat

class AssignJointSpringDialog(QDialog):
    def __init__(self, main_window):
        super().__init__(main_window)
        self.main_window = main_window
        self.model = main_window.model

        apply_dialog_style(self)
        self.setWindowTitle("Assign Joint Springs")
        self.resize(350, 500)
        
        self.setModal(False)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        
        self.advanced_matrix = np.zeros((6, 6))
        self.advanced_damping_matrix = np.zeros((6, 6))
        
        layout = QVBoxLayout(self)

        type_group = QGroupBox("Spring Type")
        type_layout = QVBoxLayout()
        
        self.rb_simple = QRadioButton("Simple")
        self.rb_advanced = QRadioButton("Advanced - Coupled 6x6 Spring")
        self.rb_simple.setChecked(True)
        
        self.btn_advanced_stiffness = QPushButton("Modify/Show Advanced Spring Stiffness...")
        self.btn_advanced_stiffness.setEnabled(False)
        self.btn_advanced_stiffness.clicked.connect(self.open_advanced_dialog)
        self.btn_advanced_damping = QPushButton("Modify/Show Advanced Spring Damping...")
        self.btn_advanced_damping.setEnabled(False)
        self.btn_advanced_damping.clicked.connect(self.open_advanced_damping_dialog)
        
        self.rb_simple.toggled.connect(self.toggle_mode)
        
        type_layout.addWidget(self.rb_simple)
        type_layout.addWidget(self.rb_advanced)
        type_layout.addWidget(self.btn_advanced_stiffness)
        type_layout.addWidget(self.btn_advanced_damping)
        type_group.setLayout(type_layout)
        layout.addWidget(type_group)

        coord_group = QGroupBox("Spring Coordinate System")
        coord_layout = QGridLayout()
        coord_layout.addWidget(QLabel("Coordinate System:"), 0, 0)
        self.coord_combo = QComboBox()
        self.coord_combo.addItems(["LOCAL", "GLOBAL"])
        self.coord_combo.currentTextChanged.connect(self._update_axis_labels)
        coord_layout.addWidget(self.coord_combo, 0, 1)
        coord_group.setLayout(coord_layout)
        layout.addWidget(coord_group)

        u_f = unit_registry.force_unit_name
        u_l = unit_registry.length_unit_name

        self.prop_tabs = QTabWidget()
        tab_k = QWidget()
        tab_k_lay = QVBoxLayout(tab_k)
        tab_k_lay.setContentsMargins(4, 4, 4, 4)

        self.simple_group = QGroupBox("Simple Spring Stiffness")
        grid = QGridLayout()
        
        self.in_ux = QLineEdit("0"); self.in_uy = QLineEdit("0"); self.in_uz = QLineEdit("0")
        self.in_rx = QLineEdit("0"); self.in_ry = QLineEdit("0"); self.in_rz = QLineEdit("0")

        self.lbl_k = [QLabel() for _ in range(6)]
        grid.addWidget(self.lbl_k[0], 0, 0); grid.addWidget(self.in_ux, 0, 1); grid.addWidget(QLabel(f"{u_f}/{u_l}"), 0, 2)
        grid.addWidget(self.lbl_k[1], 1, 0); grid.addWidget(self.in_uy, 1, 1); grid.addWidget(QLabel(f"{u_f}/{u_l}"), 1, 2)
        grid.addWidget(self.lbl_k[2], 2, 0); grid.addWidget(self.in_uz, 2, 1); grid.addWidget(QLabel(f"{u_f}/{u_l}"), 2, 2)
        
        grid.addWidget(self.lbl_k[3], 3, 0); grid.addWidget(self.in_rx, 3, 1); grid.addWidget(QLabel(f"{u_f}-{u_l}/rad"), 3, 2)
        grid.addWidget(self.lbl_k[4], 4, 0); grid.addWidget(self.in_ry, 4, 1); grid.addWidget(QLabel(f"{u_f}-{u_l}/rad"), 4, 2)
        grid.addWidget(self.lbl_k[5], 5, 0); grid.addWidget(self.in_rz, 5, 1); grid.addWidget(QLabel(f"{u_f}-{u_l}/rad"), 5, 2)
        
        self.simple_group.setLayout(grid)
        tab_k_lay.addWidget(self.simple_group)

        tab_c = QWidget()
        tab_c_lay = QVBoxLayout(tab_c)
        tab_c_lay.setContentsMargins(4, 4, 4, 4)
        self.simple_damping_group = QGroupBox("Simple Viscous Damping")
        c_grid = QGridLayout()
        self.in_cx = QLineEdit("0"); self.in_cy = QLineEdit("0"); self.in_cz = QLineEdit("0")
        self.in_crx = QLineEdit("0"); self.in_cry = QLineEdit("0"); self.in_crz = QLineEdit("0")
        self.lbl_c = [QLabel() for _ in range(6)]
        c_grid.addWidget(self.lbl_c[0], 0, 0); c_grid.addWidget(self.in_cx, 0, 1); c_grid.addWidget(QLabel(f"{u_f}·s/{u_l}"), 0, 2)
        c_grid.addWidget(self.lbl_c[1], 1, 0); c_grid.addWidget(self.in_cy, 1, 1); c_grid.addWidget(QLabel(f"{u_f}·s/{u_l}"), 1, 2)
        c_grid.addWidget(self.lbl_c[2], 2, 0); c_grid.addWidget(self.in_cz, 2, 1); c_grid.addWidget(QLabel(f"{u_f}·s/{u_l}"), 2, 2)
        c_grid.addWidget(self.lbl_c[3], 3, 0); c_grid.addWidget(self.in_crx, 3, 1); c_grid.addWidget(QLabel(f"{u_f}-{u_l}·s/rad"), 3, 2)
        c_grid.addWidget(self.lbl_c[4], 4, 0); c_grid.addWidget(self.in_cry, 4, 1); c_grid.addWidget(QLabel(f"{u_f}-{u_l}·s/rad"), 4, 2)
        c_grid.addWidget(self.lbl_c[5], 5, 0); c_grid.addWidget(self.in_crz, 5, 1); c_grid.addWidget(QLabel(f"{u_f}-{u_l}·s/rad"), 5, 2)
        self.simple_damping_group.setLayout(c_grid)
        tab_c_lay.addWidget(self.simple_damping_group)

        self._update_axis_labels(self.coord_combo.currentText())

        self.prop_tabs.addTab(tab_k, "Linear Stiffness")
        self.prop_tabs.addTab(tab_c, "Linear Damping")
        layout.addWidget(self.prop_tabs)

        opt_group = QGroupBox("Options")
        opt_layout = QVBoxLayout()
        self.rb_add = QRadioButton("Add to Existing Springs")
        self.rb_replace = QRadioButton("Replace Existing Springs")
        self.rb_delete = QRadioButton("Delete Existing Springs")
        self.rb_replace.setChecked(True) 
        
        opt_layout.addWidget(self.rb_add)
        opt_layout.addWidget(self.rb_replace)
        opt_layout.addWidget(self.rb_delete)
        opt_group.setLayout(opt_layout)
        layout.addWidget(opt_group)

        self.btn_reset = QPushButton("Reset Form to Default Values")
        self.btn_reset.clicked.connect(self.reset_form)
        layout.addWidget(self.btn_reset)
        
        action_btn_layout = QHBoxLayout()
        self.btn_ok = QPushButton("OK")
        self.btn_close = QPushButton("Close")
        self.btn_apply = QPushButton("Apply")
        
        self.btn_ok.clicked.connect(self.accept_springs)
        self.btn_close.clicked.connect(self.close)
        self.btn_apply.clicked.connect(self.apply_springs)
        
        action_btn_layout.addWidget(self.btn_ok)
        action_btn_layout.addWidget(self.btn_close)
        action_btn_layout.addWidget(self.btn_apply)
        layout.addLayout(action_btn_layout)

    def _update_axis_labels(self, coord_text: str):
        is_local = str(coord_text).strip().upper() == "LOCAL"
        texts = (
            [
                "Translation Local 1 (U1)",
                "Translation Local 2 (U2)",
                "Translation Local 3 (U3)",
                "Rotation about Local 1 (R1)",
                "Rotation about Local 2 (R2)",
                "Rotation about Local 3 (R3)",
            ]
            if is_local
            else [
                "Translation Global X",
                "Translation Global Y",
                "Translation Global Z",
                "Rotation about Global X",
                "Rotation about Global Y",
                "Rotation about Global Z",
            ]
        )
        for lbl, txt in zip(self.lbl_k, texts):
            lbl.setText(txt)
        for lbl, txt in zip(self.lbl_c, texts):
            lbl.setText(txt)

    def toggle_mode(self):
        """Switches UI states between Simple and Advanced"""
        is_simple = self.rb_simple.isChecked()
        self.simple_group.setEnabled(is_simple)
        self.simple_damping_group.setEnabled(is_simple)
        self.btn_advanced_stiffness.setEnabled(not is_simple)
        self.btn_advanced_damping.setEnabled(not is_simple)

    def open_advanced_dialog(self):
        dlg = AdvancedSpringDialog(self, self.advanced_matrix, is_damping=False)
        if dlg.exec():
            self.advanced_matrix = dlg.get_matrix()

    def open_advanced_damping_dialog(self):
        dlg = AdvancedSpringDialog(self, self.advanced_damping_matrix, is_damping=True)
        if dlg.exec():
            self.advanced_damping_matrix = dlg.get_matrix()

    def reset_form(self):
        self.in_ux.setText("0"); self.in_uy.setText("0"); self.in_uz.setText("0")
        self.in_rx.setText("0"); self.in_ry.setText("0"); self.in_rz.setText("0")
        self.in_cx.setText("0"); self.in_cy.setText("0"); self.in_cz.setText("0")
        self.in_crx.setText("0"); self.in_cry.setText("0"); self.in_crz.setText("0")
        self.advanced_matrix = np.zeros((6, 6))
        self.advanced_damping_matrix = np.zeros((6, 6))
        self.rb_replace.setChecked(True)
        self.rb_simple.setChecked(True)

    @staticmethod
    def _to_si_matrix(raw_matrix):
        si_matrix = np.zeros((6, 6))
        f_scale = unit_registry.force_scale
        l_scale = unit_registry.length_scale
        for i in range(6):
            for j in range(6):
                val = raw_matrix[i, j]
                if val == 0:
                    continue
                if i < 3 and j < 3:
                    si_matrix[i, j] = val * (l_scale / f_scale)
                elif (i < 3 and j >= 3) or (i >= 3 and j < 3):
                    si_matrix[i, j] = val / f_scale
                else:
                    si_matrix[i, j] = val / (f_scale * l_scale)
        return si_matrix

    def accept_springs(self):
        self.apply_springs()
        self.close()

    def apply_springs(self):
        selected_nodes = self.main_window.selected_node_ids
        if not selected_nodes:
            QMessageBox.warning(self, "Selection Error", "Please select at least one Joint.")
            return

        try:
            raw_matrix = np.zeros((6, 6))
            raw_damping = np.zeros((6, 6))
            if self.rb_simple.isChecked():
                raw_matrix[0, 0] = float(self.in_ux.text() or 0)
                raw_matrix[1, 1] = float(self.in_uy.text() or 0)
                raw_matrix[2, 2] = float(self.in_uz.text() or 0)
                raw_matrix[3, 3] = float(self.in_rx.text() or 0)
                raw_matrix[4, 4] = float(self.in_ry.text() or 0)
                raw_matrix[5, 5] = float(self.in_rz.text() or 0)
                raw_damping[0, 0] = float(self.in_cx.text() or 0)
                raw_damping[1, 1] = float(self.in_cy.text() or 0)
                raw_damping[2, 2] = float(self.in_cz.text() or 0)
                raw_damping[3, 3] = float(self.in_crx.text() or 0)
                raw_damping[4, 4] = float(self.in_cry.text() or 0)
                raw_damping[5, 5] = float(self.in_crz.text() or 0)
            else:
                raw_matrix = self.advanced_matrix.copy()
                raw_damping = self.advanced_damping_matrix.copy()

            si_matrix = self._to_si_matrix(raw_matrix)
            si_damping = self._to_si_matrix(raw_damping)

            mode = "replace"
            if self.rb_add.isChecked(): mode = "add"
            elif self.rb_delete.isChecked(): mode = "delete"

            node_list = list(selected_nodes)
            coord_sys = self.coord_combo.currentText()
            cmd = CmdAssignJointSpring(
                self.model, self.main_window, node_list, si_matrix, mode,
                damping_matrix_si=si_damping,
                spring_coord_system=coord_sys,
            )
            self.main_window.selected_node_ids = []
            self.main_window.selected_ids = []
            self.main_window.add_command(cmd)

            self.main_window.status.showMessage(f"Assigned Springs ({coord_sys}) to {len(node_list)} Joints.")

        except ValueError:
            QMessageBox.warning(self, "Input Error", "Please enter valid numeric values.")
