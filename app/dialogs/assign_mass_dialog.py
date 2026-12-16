import math

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from app.commands import CmdAssignJointMass
from app.ui.theme import apply_dialog_style
from core.units import unit_registry

_GRAVITY_MPS2 = 9.80665


def _parse_nonneg_float(text):
    raw = (text or "").strip().replace(",", ".")
    val = float(raw or 0.0)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError("Joint mass entries must be finite nonnegative numbers.")
    return val


class AssignJointMassDialog(QDialog):
    """Assign direct translational and rotational lumped masses to selected joints."""

    def __init__(self, main_window):
        super().__init__(main_window if isinstance(main_window, QWidget) else None)
        apply_dialog_style(self)
        self.main_window = main_window

        self.setWindowTitle("Assign Joint Masses")
        self.resize(420, 540)
        self.setModal(False)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)

        layout = QVBoxLayout(self)

        type_group = QGroupBox("Input Type")
        type_layout = QVBoxLayout(type_group)
        self.rb_mass = QRadioButton("Mass (consistent display units)")
        self.rb_mass_kg = QRadioButton("Mass in SI (kg / kg\u00b7m\u00b2)")
        self.rb_weight = QRadioButton("Weight (converted via W / g)")
        self.rb_mass.setChecked(True)
        for rb in (self.rb_mass, self.rb_mass_kg, self.rb_weight):
            rb.toggled.connect(self._update_unit_labels)
        type_layout.addWidget(self.rb_mass)
        type_layout.addWidget(self.rb_mass_kg)
        type_layout.addWidget(self.rb_weight)
        layout.addWidget(type_group)

        val_group = QGroupBox("Joint Mass (Global Axes)")
        val_vbox = QVBoxLayout(val_group)
        grid = QGridLayout()

        self.in_mx = QLineEdit("0")
        self.in_my = QLineEdit("0")
        self.in_mz = QLineEdit("0")
        self.in_rx = QLineEdit("0")
        self.in_ry = QLineEdit("0")
        self.in_rz = QLineEdit("0")

        self.lbl_trans_units = []
        self.lbl_rot_units = []
        rows = [
            ("Mass Global X (Mx)", self.in_mx, True),
            ("Mass Global Y (My)", self.in_my, True),
            ("Mass Global Z (Mz)", self.in_mz, True),
            ("Mass Moment of Inertia X (Rx)", self.in_rx, False),
            ("Mass Moment of Inertia Y (Ry)", self.in_ry, False),
            ("Mass Moment of Inertia Z (Rz)", self.in_rz, False),
        ]
        for r, (caption, edit, is_trans) in enumerate(rows):
            edit.textChanged.connect(self._update_preview)
            grid.addWidget(QLabel(caption), r, 0)
            grid.addWidget(edit, r, 1)
            ulbl = QLabel()
            grid.addWidget(ulbl, r, 2)
            if is_trans:
                self.lbl_trans_units.append(ulbl)
            else:
                self.lbl_rot_units.append(ulbl)
        val_vbox.addLayout(grid)

        self.lbl_preview = QLabel()
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet("color: #6c757d; font-size: 11px; padding-top: 4px;")
        val_vbox.addWidget(self.lbl_preview)
        layout.addWidget(val_group)

        opt_group = QGroupBox("Options")
        opt_layout = QVBoxLayout(opt_group)
        self.rb_add = QRadioButton("Add to Existing Masses")
        self.rb_replace = QRadioButton("Replace Existing Masses")
        self.rb_delete = QRadioButton("Delete Existing Masses")
        self.rb_replace.setChecked(True)
        for rb in (self.rb_add, self.rb_replace, self.rb_delete):
            rb.toggled.connect(self._update_preview)
        opt_layout.addWidget(self.rb_add)
        opt_layout.addWidget(self.rb_replace)
        opt_layout.addWidget(self.rb_delete)
        layout.addWidget(opt_group)

        self.btn_reset = QPushButton("Reset Form to Default Values")
        self.btn_reset.clicked.connect(self.reset_form)
        layout.addWidget(self.btn_reset)

        action_btn_layout = QHBoxLayout()
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_close = QPushButton("Close")
        self.btn_apply = QPushButton("Apply")
        self.btn_ok.clicked.connect(self.accept_masses)
        self.btn_close.clicked.connect(self.close)
        self.btn_apply.clicked.connect(self.apply_masses)
        action_btn_layout.addWidget(self.btn_ok)
        action_btn_layout.addWidget(self.btn_close)
        action_btn_layout.addWidget(self.btn_apply)
        layout.addLayout(action_btn_layout)

        self._update_unit_labels()

    @property
    def model(self):
        return getattr(self.main_window, "model", None)

    def showEvent(self, event):
        super().showEvent(event)
        self._update_unit_labels()

    def _update_unit_labels(self):
        is_weight = self.rb_weight.isChecked()
        is_si_kg = self.rb_mass_kg.isChecked()
        if is_weight:
            trans_label = unit_registry.force_unit_name
            rot_label = unit_registry.rot_inertia_unit
        elif is_si_kg:
            trans_label = "kg"
            rot_label = "kg\u00b7m\u00b2"
        else:
            trans_label = unit_registry.mass_unit
            rot_label = unit_registry.rot_inertia_unit
        for lbl in self.lbl_trans_units:
            lbl.setText(trans_label)
        for lbl in self.lbl_rot_units:
            lbl.setText(rot_label)
        for edit in (self.in_rx, self.in_ry, self.in_rz):
            edit.setEnabled(not is_weight)
        self._update_preview()

    def _update_preview(self):
        if getattr(self, "rb_delete", None) is not None and self.rb_delete.isChecked():
            self.lbl_preview.setText("SI Preview: Deletes assigned joint masses on selected joints.")
            return
        try:
            m6 = self._parse_si_mass_vector()
            self.lbl_preview.setText(
                f"SI: Mx={m6[0]:.6g}, My={m6[1]:.6g}, Mz={m6[2]:.6g} kg | "
                f"Rx={m6[3]:.6g}, Ry={m6[4]:.6g}, Rz={m6[5]:.6g} kg\u00b7m\u00b2"
            )
        except Exception as exc:
            self.lbl_preview.setText(f"SI Preview: invalid input ({exc})")

    def reset_form(self):
        for edit in (self.in_mx, self.in_my, self.in_mz, self.in_rx, self.in_ry, self.in_rz):
            edit.setText("0")
        self.rb_mass.setChecked(True)
        self.rb_replace.setChecked(True)
        self._update_unit_labels()

    def _parse_si_mass_vector(self):
        """Convert entered values from current input mode/units to SI [kg]*3 + [kg*m^2]*3."""
        is_weight = self.rb_weight.isChecked()
        is_si_kg = self.rb_mass_kg.isChecked()
        raw_trans = [
            _parse_nonneg_float(self.in_mx.text()),
            _parse_nonneg_float(self.in_my.text()),
            _parse_nonneg_float(self.in_mz.text()),
        ]
        raw_rot = [0.0, 0.0, 0.0] if is_weight else [
            _parse_nonneg_float(self.in_rx.text()),
            _parse_nonneg_float(self.in_ry.text()),
            _parse_nonneg_float(self.in_rz.text()),
        ]
        if is_si_kg:
            return raw_trans + raw_rot
        if is_weight:
            trans_si = [unit_registry.from_display_force(v) / _GRAVITY_MPS2 for v in raw_trans]
        else:
            trans_si = [unit_registry.from_display_mass(v) for v in raw_trans]
        rot_si = [unit_registry.from_display_rot_inertia(v) for v in raw_rot]
        return trans_si + rot_si

    def _resolve_selected_nodes(self, model):
        raw_selected = list(getattr(self.main_window, "selected_node_ids", []) or [])
        nodes = getattr(model, "nodes", {}) or {}
        resolved = []
        seen = set()
        for nid in raw_selected:
            target = None
            if nid in nodes:
                target = nid
            elif isinstance(nid, str) and nid.isdigit() and int(nid) in nodes:
                target = int(nid)
            elif str(nid) in nodes:
                target = str(nid)
            if target is not None and target not in seen:
                seen.add(target)
                resolved.append(target)
        return resolved

    def apply_masses(self):
        model = self.model
        if model is None:
            QMessageBox.warning(self, "No Active Model", "Create or open a model first.")
            return False

        selected_nodes = self._resolve_selected_nodes(model)
        if not selected_nodes:
            QMessageBox.warning(self, "Selection Error", "Please select at least one Joint.")
            return False

        try:
            mode = "replace"
            if self.rb_add.isChecked():
                mode = "add"
            elif self.rb_delete.isChecked():
                mode = "delete"
            mass_si = [0.0] * 6 if mode == "delete" else self._parse_si_mass_vector()
            if mode in ("replace", "add") and all(v == 0.0 for v in mass_si):
                QMessageBox.warning(
                    self,
                    "Zero Mass Input",
                    "Enter at least one positive mass or moment of inertia value, or choose 'Delete Existing Masses'.",
                )
                return False

            cmd = CmdAssignJointMass(model, self.main_window, selected_nodes, mass_si, mode)
            self.main_window.selected_node_ids = []
            self.main_window.selected_ids = []
            self.main_window.add_command(cmd)
            if hasattr(self.main_window, "status") and self.main_window.status is not None:
                if mode == "delete":
                    self.main_window.status.showMessage(f"Deleted Joint Masses on {len(selected_nodes)} Joint(s).")
                else:
                    self.main_window.status.showMessage(
                        f"Assigned Joint Mass ({mass_si[0]:.4g}, {mass_si[1]:.4g}, {mass_si[2]:.4g} kg) to {len(selected_nodes)} Joint(s)."
                    )
            return True
        except Exception as exc:
            QMessageBox.warning(self, "Input Error", f"Invalid mass input: {exc}")
            return False

    def accept_masses(self):
        if self.apply_masses():
            self.close()
