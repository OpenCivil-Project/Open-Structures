import numpy as np
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                             QPushButton, QLineEdit, QGroupBox, QGridLayout, 
                             QCheckBox, QMessageBox, QListWidget, QListWidgetItem, QComboBox,
                             QTabWidget, QWidget, QRadioButton, QButtonGroup, QColorDialog)
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QColor, QIcon, QPixmap, QPainter

from app.ui.theme import apply_dialog_style, COLORS
from core.units import UnitConverter, unit_registry
from core.properties import normalize_link_color
from core.integrity_checks import check_link_property_in_use, is_duplicate_name, next_unique_name


def _make_color_swatch_icon(rgba, width=20, height=14):
    rgb = normalize_link_color(rgba)
    col = QColor(int(round(rgb[0] * 255)), int(round(rgb[1] * 255)), int(round(rgb[2] * 255)))
    pm = QPixmap(width, height)
    pm.fill(col)
    p = QPainter(pm)
    p.setPen(QColor(COLORS["border"]))
    p.drawRect(0, 0, width - 1, height - 1)
    p.end()
    return QIcon(pm)

class LinkPropertyDataDialog(QDialog):
    def __init__(self, parent=None, prop_name="LINK1", prop_data=None, existing_names=None, original_name=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Link/Support Property Data")
        self.setModal(True)
        self.setMinimumWidth(650)
        
        self.prop_data = prop_data if prop_data else {}
        self.selected_color = normalize_link_color(self.prop_data.get("color"))
        self._existing_names = existing_names
        self._original_name = original_name
        
        self.local_units = UnitConverter()
        self.local_units.set_unit_system(unit_registry.current_unit_label)
        self.current_unit_str = self.local_units.current_unit_label
        
        main_layout = QVBoxLayout(self)
        
        unit_layout = QHBoxLayout()
        unit_layout.addWidget(QLabel("<b>Input Units:</b>"))
        self.combo_units = QComboBox()
        self.combo_units.addItems([
            "kN, m, C", "N, m, C", "kgf, m, C", 
            "kip, ft, F", "kip, in, F", "N, mm, C"
        ])
                                                       
        idx = self.combo_units.findText(self.current_unit_str)
        if idx >= 0: self.combo_units.setCurrentIndex(idx)
        self.combo_units.currentTextChanged.connect(self.on_unit_changed)
        
        unit_layout.addWidget(self.combo_units)
        unit_layout.addStretch()
        main_layout.addLayout(unit_layout)

        gen_group = QGroupBox("General")
        gen_layout = QGridLayout()
        
        self.in_name = QLineEdit(prop_name)
        self.in_mass = QLineEdit()
        self.in_weight = QLineEdit()
        self.in_r1 = QLineEdit()
        self.in_r2 = QLineEdit()
        self.in_r3 = QLineEdit()
        
        gen_layout.addWidget(QLabel("Property Name:"), 0, 0)
        gen_layout.addWidget(self.in_name, 0, 1)
        gen_layout.addWidget(QLabel("Mass:"), 1, 0)
        gen_layout.addWidget(self.in_mass, 1, 1)
        gen_layout.addWidget(QLabel("Weight:"), 2, 0)
        gen_layout.addWidget(self.in_weight, 2, 1)
        
        gen_layout.addWidget(QLabel("Rot. Inertia 1:"), 0, 2)
        gen_layout.addWidget(self.in_r1, 0, 3)
        gen_layout.addWidget(QLabel("Rot. Inertia 2:"), 1, 2)
        gen_layout.addWidget(self.in_r2, 1, 3)
        gen_layout.addWidget(QLabel("Rot. Inertia 3:"), 2, 2)
        gen_layout.addWidget(self.in_r3, 2, 3)

        color_row = QHBoxLayout()
        color_row.setContentsMargins(0, 0, 0, 0)
        color_row.setSpacing(6)
        self.btn_color = QPushButton()
        self.btn_color.setObjectName("secondary")
        self.btn_color.setIconSize(QSize(28, 14))
        self.btn_color.setToolTip("Click to choose the display color for links using this property")
        self.btn_color.clicked.connect(self._pick_color)
        self._update_color_button()
        color_row.addWidget(self.btn_color)
        color_row.addStretch()
        gen_layout.addWidget(QLabel("Display Color:"), 3, 0)
        gen_layout.addLayout(color_row, 3, 1, 1, 3)
        
        gen_group.setLayout(gen_layout)
        main_layout.addWidget(gen_group)
        
        fix_group = QGroupBox("Directional Fixity (Fixed = Infinite Stiffness)")
        fix_layout = QHBoxLayout()
        self.dof_names = ["U1", "U2", "U3", "R1", "R2", "R3"]
        self.fix_checks = []
        
        saved_fixed = self.prop_data.get('is_fixed', [False]*6)
        for i, dof in enumerate(self.dof_names):
            chk = QCheckBox(f"{dof} Fixed")
            chk.setChecked(saved_fixed[i])
            self.fix_checks.append(chk)
            fix_layout.addWidget(chk)
            
        fix_group.setLayout(fix_layout)
        main_layout.addWidget(fix_group)
        
        self.tabs = QTabWidget()
        
        self.tab_stiffness, self.k_inputs, self.k_is_coupled, self.lbl_k_units = self._build_matrix_tab(is_damping=False)
        self.tab_damping, self.c_inputs, self.c_is_coupled, self.lbl_c_units = self._build_matrix_tab(is_damping=True)
        
        self.tabs.addTab(self.tab_stiffness, "Linear Stiffness")
        self.tabs.addTab(self.tab_damping, "Linear Damping")
        self.tabs.setTabEnabled(1, True)
        
        main_layout.addWidget(self.tabs)
        
        self._populate_ui_from_si(self.prop_data)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("secondary")
        self.btn_ok.clicked.connect(self.accept_data)
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_ok)
        btn_layout.addWidget(self.btn_cancel)
        main_layout.addLayout(btn_layout)

    def _update_color_button(self):
        rgb = normalize_link_color(self.selected_color)
        qcol = QColor(int(round(rgb[0] * 255)), int(round(rgb[1] * 255)), int(round(rgb[2] * 255)))
        self.btn_color.setIcon(_make_color_swatch_icon(rgb, width=28, height=14))
        self.btn_color.setText(f" {qcol.name().upper()}")

    def _pick_color(self):
        rgb = normalize_link_color(self.selected_color)
        initial = QColor(int(round(rgb[0] * 255)), int(round(rgb[1] * 255)), int(round(rgb[2] * 255)))
        chosen = QColorDialog.getColor(initial, self, "Select Link Color")
        if chosen.isValid():
            self.selected_color = [chosen.redF(), chosen.greenF(), chosen.blueF(), 1.0]
            self._update_color_button()

    def _build_matrix_tab(self, is_damping=False):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        
        radio_layout = QHBoxLayout()
        rb_uncoupled = QRadioButton("Uncoupled (Diagonal Only)")
        rb_coupled = QRadioButton("Coupled (Full 6x6 Symmetric)")
        rb_uncoupled.setChecked(True)
        
        btn_group = QButtonGroup(tab)
        btn_group.addButton(rb_uncoupled)
        btn_group.addButton(rb_coupled)
        
        radio_layout.addWidget(rb_uncoupled)
        radio_layout.addWidget(rb_coupled)
        radio_layout.addStretch()
        layout.addLayout(radio_layout)

        lbl_units = QLabel("")
        lbl_units.setObjectName("hint")
        layout.addWidget(lbl_units)
        
        grid_layout = QGridLayout()
        inputs = []
        
        for col, dof in enumerate(self.dof_names):
            lbl = QLabel(f"<b>{dof}</b>")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid_layout.addWidget(lbl, 0, col + 1)
            
        for r in range(6):
            grid_layout.addWidget(QLabel(f"<b>{self.dof_names[r]}</b>"), r + 1, 0)
            row_inputs = []
            for c in range(6):
                le = QLineEdit("0.0")
                le.setAlignment(Qt.AlignmentFlag.AlignRight)
                grid_layout.addWidget(le, r + 1, c + 1)
                row_inputs.append(le)
            inputs.append(row_inputs)
            
        layout.addLayout(grid_layout)
        layout.addStretch()

        for r in range(6):
            for c in range(6):
                if r < c:
                    def make_sync(row, col):
                        def sync_text(text):
                            if rb_coupled.isChecked():
                                inputs[col][row].setText(text)
                        return sync_text
                    inputs[r][c].textEdited.connect(make_sync(r, c))

        def toggle_grid():
            is_coupled = rb_coupled.isChecked()
            for r in range(6):
                for c in range(6):
                    if r == c:
                        inputs[r][c].setEnabled(True)
                    elif r < c:
                        inputs[r][c].setEnabled(is_coupled)
                        if not is_coupled:
                            inputs[r][c].setText("0.0")
                            inputs[c][r].setText("0.0")
                    else:                                            
                        inputs[r][c].setEnabled(False)
                        if not is_coupled:
                            inputs[r][c].setText("0.0")

        rb_uncoupled.toggled.connect(toggle_grid)
        rb_coupled.toggled.connect(toggle_grid)
        
        toggle_grid()
        return tab, inputs, rb_coupled, lbl_units

    def _scale_mass(self, val, to_display=True):
                                        
        factor = self.local_units.force_scale / self.local_units.length_scale
        return val * factor if to_display else val / factor

    def _scale_rot_inertia(self, val, to_display=True):
                                           
        factor = self.local_units.force_scale * self.local_units.length_scale
        return val * factor if to_display else val / factor
        
    def _scale_stiffness(self, val, r, c, to_display=True):
        f = self.local_units.force_scale
        l = self.local_units.length_scale
        if r < 3 and c < 3: factor = f / l                          
        elif r >= 3 and c >= 3: factor = f * l                       
        else: factor = f                                                       
        return val * factor if to_display else val / factor

    def _scale_damping(self, val, r, c, to_display=True):
        """Viscous damping has units (Force * s / Length) for translations and (Force * Length * s / rad) for rotations."""
        return self._scale_stiffness(val, r, c, to_display=to_display)

    def _refresh_unit_labels(self):
        f_u = self.local_units.force_unit_name
        l_u = self.local_units.length_unit_name
        self.lbl_k_units.setText(f"Units — Translational: {f_u}/{l_u}   |   Rotational: {f_u}·{l_u}/rad")
        self.lbl_c_units.setText(f"Units — Translational: {f_u}·s/{l_u}   |   Rotational: {f_u}·{l_u}·s/rad")

    def _populate_ui_from_si(self, si_data):
        """Injects raw SI data into the UI, converting it to the active display unit."""
        self._refresh_unit_labels()
        self.in_mass.setText(f"{self._scale_mass(si_data.get('mass', 0.0)):.4f}")
        self.in_weight.setText(f"{self.local_units.to_display_force(si_data.get('weight', 0.0)):.4f}")
        
        self.in_r1.setText(f"{self._scale_rot_inertia(si_data.get('r1', 0.0)):.4f}")
        self.in_r2.setText(f"{self._scale_rot_inertia(si_data.get('r2', 0.0)):.4f}")
        self.in_r3.setText(f"{self._scale_rot_inertia(si_data.get('r3', 0.0)):.4f}")
        
        k_si = np.asarray(si_data.get('stiffness', np.zeros((6, 6))), dtype=float)
        if np.any(k_si - np.diag(np.diagonal(k_si))):
            self.k_is_coupled.setChecked(True)
            
        for r in range(6):
            for c in range(6):
                val_disp = self._scale_stiffness(k_si[r, c], r, c)
                self.k_inputs[r][c].setText(f"{val_disp:.4g}")
                
        c_si = np.asarray(si_data.get('damping', np.zeros((6, 6))), dtype=float)
        if np.any(c_si - np.diag(np.diagonal(c_si))):
            self.c_is_coupled.setChecked(True)
        for r in range(6):
            for c in range(6):
                val_disp = self._scale_damping(c_si[r, c], r, c)
                self.c_inputs[r][c].setText(f"{val_disp:.4g}")

    def _extract_si_from_ui(self):
        """Reads the UI, converts from active display unit back to raw SI."""
        try:
            mass_disp = float(self.in_mass.text() or 0.0)
            weight_disp = float(self.in_weight.text() or 0.0)
            r1_disp = float(self.in_r1.text() or 0.0)
            r2_disp = float(self.in_r2.text() or 0.0)
            r3_disp = float(self.in_r3.text() or 0.0)
            
            si_data = {
                'mass': self._scale_mass(mass_disp, False),
                'weight': self.local_units.from_display_force(weight_disp),
                'r1': self._scale_rot_inertia(r1_disp, False),
                'r2': self._scale_rot_inertia(r2_disp, False),
                'r3': self._scale_rot_inertia(r3_disp, False),
                'is_fixed': [chk.isChecked() for chk in self.fix_checks],
                'stiffness': np.zeros((6, 6)),
                'damping': np.zeros((6, 6)),
                'color': list(normalize_link_color(self.selected_color)),
            }
            
            is_coupled_k = self.k_is_coupled.isChecked()
            for r in range(6):
                for c in range(6):
                    if is_coupled_k or r == c:
                        disp_k = float(self.k_inputs[r][c].text() or 0.0)
                        si_data['stiffness'][r, c] = self._scale_stiffness(disp_k, r, c, False)
            if is_coupled_k:
                si_data['stiffness'] = (si_data['stiffness'] + si_data['stiffness'].T) / 2.0

            is_coupled_c = self.c_is_coupled.isChecked()
            for r in range(6):
                for c in range(6):
                    if is_coupled_c or r == c:
                        disp_c = float(self.c_inputs[r][c].text() or 0.0)
                        si_data['damping'][r, c] = self._scale_damping(disp_c, r, c, False)
            if is_coupled_c:
                si_data['damping'] = (si_data['damping'] + si_data['damping'].T) / 2.0

            return si_data
        except ValueError:
            return None

    def on_unit_changed(self, new_unit_str):
        """Extracts current screen values as SI, switches the converter, and repopulates."""
        current_si = self._extract_si_from_ui()
        if current_si is None:
                                                                              
            idx = self.combo_units.findText(self.current_unit_str)
            self.combo_units.blockSignals(True)
            self.combo_units.setCurrentIndex(idx)
            self.combo_units.blockSignals(False)
            QMessageBox.warning(self, "Input Error", "Fix invalid numbers before changing units.")
            return

        self.local_units.set_unit_system(new_unit_str)
        self.current_unit_str = new_unit_str
        self._populate_ui_from_si(current_si)

    def accept_data(self):
        self.final_name = self.in_name.text().strip()
        if not self.final_name:
            QMessageBox.warning(self, "Error", "Property name cannot be empty.")
            return
        if is_duplicate_name(self.final_name, self._existing_names, self._original_name):
            QMessageBox.warning(
                self,
                "Duplicate Name",
                f"A link property named '{self.final_name}' already exists.\nPlease choose a different name.",
            )
            return
            
        self.final_data = self._extract_si_from_ui()
        if self.final_data is None:
            QMessageBox.warning(self, "Input Error", "Please ensure all matrix and mass inputs are valid numbers.")
            return
            
        self.accept()

class LinkManagerDialog(QDialog):
    def __init__(self, model, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.model = model
        self.setWindowTitle("Define Link Properties")
        self.setMinimumSize(380, 400)
        
        layout = QHBoxLayout(self)
        
        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(16, 12))
        self.refresh_list()
        layout.addWidget(self.list_widget)
        
        btn_layout = QVBoxLayout()
        self.btn_add = QPushButton("Add New Property...")
        self.btn_add.setObjectName("secondary")
        self.btn_mod = QPushButton("Modify/Show Property...")
        self.btn_mod.setObjectName("secondary")
        self.btn_del = QPushButton("Delete Property")
        self.btn_del.setObjectName("danger")
        self.btn_del.setProperty("hold_to_confirm", False)
        
        self.btn_add.clicked.connect(self.add_prop)
        self.btn_mod.clicked.connect(self.mod_prop)
        self.btn_del.clicked.connect(self.del_prop)
        
        btn_layout.addWidget(self.btn_add)
        btn_layout.addWidget(self.btn_mod)
        btn_layout.addWidget(self.btn_del)
        btn_layout.addStretch()
        
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_ok.clicked.connect(self.accept)
        btn_layout.addWidget(self.btn_ok)
        
        layout.addLayout(btn_layout)

    def refresh_list(self):
        self.list_widget.clear()
        if hasattr(self.model, 'link_properties'):
            for name, prop in self.model.link_properties.items():
                item = QListWidgetItem(_make_color_swatch_icon(prop.get("color"), width=16, height=12), name)
                self.list_widget.addItem(item)

    def add_prop(self):
        if not hasattr(self.model, 'link_properties') or self.model.link_properties is None:
            self.model.link_properties = {}
        props = self.model.link_properties
        dlg = LinkPropertyDataDialog(
            self,
            prop_name=next_unique_name("LINK", props),
            existing_names=props,
            original_name=None,
        )
        if dlg.exec():
            props[dlg.final_name] = dlg.final_data
            self.refresh_list()

    def mod_prop(self):
        current = self.list_widget.currentItem()
        if not current: return
        name = current.text()
        
        dlg = LinkPropertyDataDialog(
            self,
            prop_name=name,
            prop_data=self.model.link_properties[name],
            existing_names=self.model.link_properties,
            original_name=name,
        )
        if dlg.exec():
            if dlg.final_name != name:
                del self.model.link_properties[name]
            self.model.link_properties[dlg.final_name] = dlg.final_data
            self.refresh_list()

    def del_prop(self):
        current = self.list_widget.currentItem()
        if not current: return
        name = current.text()

        in_use, msg = check_link_property_in_use(self.model, name)
        if in_use:
            QMessageBox.warning(self, "Property In Use", msg)
            return

        if QMessageBox.question(
            self, "Delete Property", f"Delete link property '{name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return

        del self.model.link_properties[name]
        self.refresh_list()
