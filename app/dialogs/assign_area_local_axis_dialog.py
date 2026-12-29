"""Assign Area Local Axes dialog (styled strictly via app/ui/theme.py)."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from app.commands import CmdAssignAreaLocalAxes
from app.ui.theme import apply_dialog_style


class AssignAreaLocalAxisDialog(QDialog):
    """Assign per-element in-plane local axis rotation and optional Local 3 reversal."""

    def __init__(
        self,
        main_window=None,
        *,
        initial_angle: float = 0.0,
        initial_reverse_local_3: bool = False,
        parent=None,
    ):
        super().__init__(parent if parent is not None else main_window)
        self.main_window = main_window
        self.model = getattr(main_window, "model", None) if main_window is not None else None

        apply_dialog_style(self)
        self.setWindowTitle("Assign Area Local Axes")
        self.resize(380, 265)

        if main_window is not None:
            self.setModal(False)
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)

        layout = QVBoxLayout(self)

        grp_angle = QGroupBox("In-Plane Rotation (Around Local 3)")
        angle_vbox = QVBoxLayout(grp_angle)

        row_angle = QHBoxLayout()
        row_angle.addWidget(QLabel("Angle:"))
        self.spin_angle = QDoubleSpinBox()
        self.spin_angle.setRange(-360.0, 360.0)
        self.spin_angle.setDecimals(2)
        self.spin_angle.setSingleStep(15.0)
        self.spin_angle.setSuffix(" deg")
        self.spin_angle.setValue(float(initial_angle))
        row_angle.addWidget(self.spin_angle)
        angle_vbox.addLayout(row_angle)

        preset_row = QHBoxLayout()
        for deg in (0, 30, 45, 60, 90):
            btn = QPushButton(f"{deg}\u00b0")
            btn.setObjectName("secondary")
            btn.clicked.connect(lambda checked=False, d=float(deg): self.spin_angle.setValue(d))
            preset_row.addWidget(btn)
        angle_vbox.addLayout(preset_row)

        self.mode_group = QButtonGroup(self)
        self.rb_absolute = QRadioButton("Set Absolute Angle")
        self.rb_relative = QRadioButton("Rotate Relative to Current Angle")
        self.rb_absolute.setChecked(True)
        self.mode_group.addButton(self.rb_absolute)
        self.mode_group.addButton(self.rb_relative)
        angle_vbox.addWidget(self.rb_absolute)
        angle_vbox.addWidget(self.rb_relative)

        layout.addWidget(grp_angle)

        grp_normal = QGroupBox("Normal Axis Orientation")
        normal_vbox = QVBoxLayout(grp_normal)
        self.chk_reverse_local_3 = QCheckBox("Reverse Local 3 Axis (Flip +3 Normal)")
        self.chk_reverse_local_3.setChecked(bool(initial_reverse_local_3))
        normal_vbox.addWidget(self.chk_reverse_local_3)
        layout.addWidget(grp_normal)

        btn_row = QHBoxLayout()
        self.btn_get = QPushButton("Get From Selected")
        self.btn_get.setObjectName("secondary")
        self.btn_get.clicked.connect(self.get_from_selected)
        btn_row.addWidget(self.btn_get)
        btn_row.addStretch()

        self.btn_apply = QPushButton("Apply")
        self.btn_apply.setObjectName("primary")
        self.btn_apply.clicked.connect(self.apply_changes)
        btn_row.addWidget(self.btn_apply)

        self.btn_close = QPushButton("Close")
        self.btn_close.setObjectName("secondary")
        self.btn_close.clicked.connect(self.close)
        btn_row.addWidget(self.btn_close)
        layout.addLayout(btn_row)

        if self.main_window is not None:
            self.get_from_selected()

    def _selected_area_ids(self) -> list[int]:
        if self.main_window is None:
            return []
        ids = list(getattr(self.main_window, "selected_area_ids", []) or [])
        if not ids:
            canvas = getattr(self.main_window, "canvas", None)
            ids = list(getattr(canvas, "selected_area_ids", []) or [])
        return ids

    def get_values(self) -> tuple[float, bool, bool]:
        """Return (angle_deg, reverse_local_3, is_relative)."""
        return (
            float(self.spin_angle.value()),
            bool(self.chk_reverse_local_3.isChecked()),
            bool(self.rb_relative.isChecked()),
        )

    def get_from_selected(self):
        if self.model is None:
            return
        ids = self._selected_area_ids()
        if not ids:
            return
        ae = getattr(self.model, "area_elements", {}).get(ids[0])
        if ae is None:
            return
        self.spin_angle.setValue(float(getattr(ae, "local_axis_angle", 0.0) or 0.0))
        self.chk_reverse_local_3.setChecked(bool(getattr(ae, "reverse_local_3", False)))
        self.rb_absolute.setChecked(True)

    def apply_changes(self):
        if self.main_window is None or self.model is None:
            self.accept()
            return
        ids = self._selected_area_ids()
        if not ids:
            QMessageBox.information(
                self,
                "Selection Required",
                "Please select at least one Area Element.",
            )
            return

        angle_deg, rev3, is_rel = self.get_values()
        cmd = CmdAssignAreaLocalAxes(
            self.model,
            ids,
            angle_deg,
            rev3,
            relative=is_rel,
            main_window=self.main_window,
        )
        self.main_window.add_command(cmd)
        if hasattr(self.main_window, "status"):
            mode_txt = "rotated by" if is_rel else "set to"
            rev_txt = " (Local 3 reversed)" if rev3 else ""
            self.main_window.status.showMessage(
                f"Area Local Axes {mode_txt} {angle_deg:.2f}\u00b0{rev_txt} for {len(ids)} Area(s).",
                4000,
            )
