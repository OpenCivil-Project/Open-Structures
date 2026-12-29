"""Assign Joint Local Axes dialog (styled strictly via app/ui/theme.py)."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from app.commands import CmdAssignJointLocalAxes
from app.ui.theme import apply_dialog_style
from core.joint_axes import joint_rotation_matrix


class AssignJointLocalAxisDialog(QDialog):
    """Assign intrinsic Z-Y'-X'' joint local axis rotations (a, b, c)."""

    def __init__(
        self,
        main_window=None,
        *,
        initial_angles=(0.0, 0.0, 0.0),
        parent=None,
    ):
        super().__init__(parent if parent is not None else main_window)
        self.main_window = main_window
        self.model = getattr(main_window, "model", None) if main_window is not None else None

        apply_dialog_style(self)
        self.setWindowTitle("Assign Joint Local Axes")
        self.resize(390, 310)

        if main_window is not None:
            self.setModal(False)
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)

        layout = QVBoxLayout(self)

        grp_ang = QGroupBox("Angles About Global Axes (Z - Y' - X'' Sequence)")
        form = QFormLayout(grp_ang)

        self.spin_a = self._make_angle_spin(initial_angles[0] if len(initial_angles) > 0 else 0.0)
        self.spin_b = self._make_angle_spin(initial_angles[1] if len(initial_angles) > 1 else 0.0)
        self.spin_c = self._make_angle_spin(initial_angles[2] if len(initial_angles) > 2 else 0.0)

        form.addRow("Rotation about Global Z (a):", self.spin_a)
        form.addRow("Rotation about Intermediate Y' (b):", self.spin_b)
        form.addRow("Rotation about Local X'' (c):", self.spin_c)

        reset_row = QHBoxLayout()
        self.btn_reset = QPushButton("Reset to Global (0, 0, 0)")
        self.btn_reset.setObjectName("secondary")
        self.btn_reset.clicked.connect(self.reset_to_global)
        reset_row.addWidget(self.btn_reset)
        reset_row.addStretch()
        form.addRow("", reset_row)

        layout.addWidget(grp_ang)

        grp_prev = QGroupBox("Resulting Joint Local Unit Vectors (Global X, Y, Z)")
        prev_form = QFormLayout(grp_prev)
        self.lbl_axis1 = QLabel()
        self.lbl_axis2 = QLabel()
        self.lbl_axis3 = QLabel()
        prev_form.addRow("Local 1 (Red):", self.lbl_axis1)
        prev_form.addRow("Local 2 (Green):", self.lbl_axis2)
        prev_form.addRow("Local 3 (Blue):", self.lbl_axis3)
        layout.addWidget(grp_prev)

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

        for spin in (self.spin_a, self.spin_b, self.spin_c):
            spin.valueChanged.connect(self._update_preview)

        if self.main_window is not None:
            self.get_from_selected()
        self._update_preview()

    @staticmethod
    def _make_angle_spin(initial_value: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(-360.0, 360.0)
        spin.setDecimals(2)
        spin.setSingleStep(15.0)
        spin.setSuffix(" deg")
        spin.setValue(float(initial_value))
        return spin

    def _selected_node_ids(self) -> list[int]:
        if self.main_window is None:
            return []
        ids = list(getattr(self.main_window, "selected_node_ids", []) or [])
        if not ids:
            canvas = getattr(self.main_window, "canvas", None)
            ids = list(getattr(canvas, "selected_node_ids", []) or [])
        return ids

    def get_angles(self) -> tuple[float, float, float]:
        """Return (a, b, c) in degrees."""
        return (
            float(self.spin_a.value()),
            float(self.spin_b.value()),
            float(self.spin_c.value()),
        )

    def reset_to_global(self):
        self.spin_a.setValue(0.0)
        self.spin_b.setValue(0.0)
        self.spin_c.setValue(0.0)

    def _update_preview(self):
        R = joint_rotation_matrix(self.get_angles())
        self.lbl_axis1.setText(f"({R[0, 0]:+.4f}, {R[0, 1]:+.4f}, {R[0, 2]:+.4f})")
        self.lbl_axis2.setText(f"({R[1, 0]:+.4f}, {R[1, 1]:+.4f}, {R[1, 2]:+.4f})")
        self.lbl_axis3.setText(f"({R[2, 0]:+.4f}, {R[2, 1]:+.4f}, {R[2, 2]:+.4f})")

    def get_from_selected(self):
        if self.model is None:
            return
        ids = self._selected_node_ids()
        if not ids:
            return
        node = getattr(self.model, "nodes", {}).get(ids[0])
        if node is None:
            return
        a, b, c = getattr(node, "local_axes_angles", (0.0, 0.0, 0.0))
        self.spin_a.setValue(float(a))
        self.spin_b.setValue(float(b))
        self.spin_c.setValue(float(c))

    def apply_changes(self):
        if self.main_window is None or self.model is None:
            self.accept()
            return
        ids = self._selected_node_ids()
        if not ids:
            QMessageBox.information(
                self,
                "Selection Required",
                "Please select at least one Joint.",
            )
            return

        angles = self.get_angles()
        cmd = CmdAssignJointLocalAxes(
            self.model,
            ids,
            angles,
            main_window=self.main_window,
        )
        self.main_window.add_command(cmd)
        if hasattr(self.main_window, "status"):
            self.main_window.status.showMessage(
                f"Assigned Joint Local Axes ({angles[0]:.2f}\u00b0, {angles[1]:.2f}\u00b0, {angles[2]:.2f}\u00b0) "
                f"to {len(ids)} Joint(s).",
                4000,
            )
