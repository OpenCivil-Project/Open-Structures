from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout,
                             QCheckBox, QPushButton, QGroupBox, QGridLayout,
                             QMessageBox, QLabel, QFrame, QSizePolicy)
from PyQt6.QtCore import Qt, QRect, QPoint, QSize
from PyQt6.QtGui import QLinearGradient, QPainter, QColor, QPen, QBrush, QFont, QPainterPath, QPolygon
from app.commands import CmdAssignRestraints
from app.ui.theme import apply_dialog_style, COLORS

class SupportCard(QFrame):
    """
    Clickable card that draws a structural support diagram via QPainter.
    support_type: "fixed" | "pinned" | "roller" | "free"
    """

    def __init__(self, support_type: str, label: str, parent=None):
        super().__init__(parent)
        self.support_type = support_type
        self.label        = label
        self.selected     = False
        self._hovered     = False

        self.setFixedSize(90, 100)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"Fast assign: {label}")

    def set_selected(self, val: bool):
        self.selected = val
        self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()

    def leaveEvent(self, e):
        self._hovered = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.parent().parent()._card_clicked(self.support_type)              

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()

        if self.selected:
            bg = QColor(COLORS["selection_bg"])
            border = QColor(COLORS["accent_border"])
            bw = 2
        elif self._hovered:
            bg = QColor(COLORS["bg_btn_hover_solid"])
            border = QColor(COLORS["accent_border"])
            bw = 1
        else:
            bg = QColor(COLORS["bg_panel"])
            border = QColor(COLORS["border"])
            bw = 1

        p.setBrush(QBrush(bg))
        p.setPen(QPen(border, bw))
        p.drawRoundedRect(2, 2, w - 4, h - 4, 6, 6)

        self._member_color = QColor(COLORS["text_primary"])
        self._hatch_color = QColor(COLORS["text_primary"])
        self._ground_color = QColor(COLORS["text_secondary"])
        self._wheel_color = QColor(COLORS["text_primary"])
        self._draw_support(p, w, 70)

        lbl_y = 72
        if self.selected:
            p.setPen(QPen(QColor(COLORS["text_on_accent"])))
            font = QFont()
            font.setBold(True)
            font.setPointSize(8)
        else:
            p.setPen(QPen(QColor(COLORS["text_primary"])))
            font = QFont()
            font.setPointSize(8)
        p.setFont(font)
        p.drawText(QRect(0, lbl_y, w, h - lbl_y - 2),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                   self.label)

        p.end()

    def _draw_support(self, p: QPainter, card_w: int, diagram_h: int):
        """Route to the correct diagram drawing method."""
        cx = card_w // 2                                     
        node_y = 18                                           

        support_y = diagram_h - 22                                               

        p.setPen(QPen(self._member_color, 3, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        p.drawLine(cx, node_y, cx, support_y)

        if self.support_type != "fixed":
            p.setBrush(QBrush(self._member_color))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(cx - 4, node_y - 4, 8, 8)

        if self.support_type == "fixed":
            self._draw_fixed(p, cx, support_y, diagram_h)
        elif self.support_type == "pinned":
            self._draw_pinned(p, cx, support_y, diagram_h)
        elif self.support_type == "roller":
            self._draw_roller(p, cx, support_y, diagram_h)
        elif self.support_type == "free":
            self._draw_free(p, cx, node_y)

    def _draw_fixed(self, p, cx, tip_y, diagram_h):
        """Aligned with other support bases."""
        half = 14
                                                                
        ground_y = tip_y + 24 
        
        p.setPen(QPen(self._member_color, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(cx, tip_y, cx, ground_y)

        p.setPen(QPen(self._hatch_color, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(cx - half, ground_y, cx + half, ground_y)

        p.setPen(QPen(self._ground_color, 1))
        for i in range(5):
            x = cx - half + 2 + i * 7
            p.drawLine(x, ground_y, x - 5, ground_y + 7)

    def _draw_pinned(self, p, cx, tip_y, diagram_h):
        """Triangle + ground line + hatching."""
        half = 12
        tri = QPolygon([
            QPoint(cx,          tip_y),
            QPoint(cx - half,   tip_y + half * 2),
            QPoint(cx + half,   tip_y + half * 2),
        ])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._hatch_color, 2))
        p.drawPolygon(tri)

        ground_y = tip_y + half * 2
        p.drawLine(cx - half - 4, ground_y, cx + half + 4, ground_y)

        p.setPen(QPen(self._ground_color, 1))
        for i in range(5):
            x = cx - half - 2 + i * 7
            p.drawLine(x, ground_y, x - 5, ground_y + 6)

    def _draw_roller(self, p, cx, tip_y, diagram_h):
        """Triangle + two circles (wheels) + ground line."""
        half = 12
        tri = QPolygon([
            QPoint(cx,          tip_y),
            QPoint(cx - half,   tip_y + half * 2),
            QPoint(cx + half,   tip_y + half * 2),
        ])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._hatch_color, 2))
        p.drawPolygon(tri)

        wheel_y  = tip_y + half * 2 + 1
        r        = 4
        p.setBrush(QBrush(self._wheel_color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(cx - half + 2,     wheel_y, r * 2, r * 2)
        p.drawEllipse(cx + half - r * 2 - 2, wheel_y, r * 2, r * 2)

        ground_y = wheel_y + r * 2 + 1
        p.setPen(QPen(self._ground_color, 1))
        p.drawLine(cx - half - 4, ground_y, cx + half + 4, ground_y)

    def _draw_free(self, p, cx, node_y):
        """Represents an unconstrained node (Free End)."""
                                                                
        r = 5
        p.setPen(QPen(self._member_color, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(cx - r, node_y - r, r * 2, r * 2)
        
        grad = QLinearGradient(cx, node_y + r, cx, node_y + 30)
        grad.setColorAt(0, self._member_color)
        grad.setColorAt(1, QColor(0, 0, 0, 0))                       
        
        p.setPen(QPen(QBrush(grad), 3))
        p.drawLine(cx, node_y + r, cx, node_y + 25)

class RestraintDialog(QDialog):
    PRESETS: dict[str, tuple[bool, bool, bool, bool, bool, bool]] = {
        "fixed":  (True,  True,  True,  True,  True,  True),
        "pinned": (True,  True,  True,  False, False, False),
        "roller": (False, False, True,  False, False, False),
        "free":   (False, False, False, False, False, False),
    }

    def __init__(self, main_window):
        super().__init__(main_window)
        apply_dialog_style(self)
        self.main_window = main_window
        self._updating_checks = False

        self.setWindowTitle("Assign Joint Restraints")
        self.setFixedSize(400, 340)
        self.setModal(False)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)

        root = QVBoxLayout(self)
        root.setSpacing(10)
        root.setContentsMargins(12, 12, 12, 12)

        fast_group = QGroupBox("Fast Assign")
        fast_layout = QHBoxLayout(fast_group)
        fast_layout.setSpacing(8)
        fast_layout.setContentsMargins(8, 12, 8, 8)

        self._cards: dict[str, SupportCard] = {}
        for key, lbl in [("fixed", "Fixed"), ("pinned", "Pinned"),
                          ("roller", "Roller"), ("free", "Free")]:
            card = SupportCard(key, lbl, parent=fast_group)
            self._cards[key] = card
            fast_layout.addWidget(card)

        root.addWidget(fast_group)

        dof_group = QGroupBox("Restraints in Global Directions")
        dof_layout = QGridLayout(dof_group)
        dof_layout.setVerticalSpacing(6)
        dof_layout.setHorizontalSpacing(20)

        self.cb_tx = QCheckBox("Translation X (U1)")
        self.cb_ty = QCheckBox("Translation Y (U2)")
        self.cb_tz = QCheckBox("Translation Z (U3)")
        self.cb_rx = QCheckBox("Rotation X (R1)")
        self.cb_ry = QCheckBox("Rotation Y (R2)")
        self.cb_rz = QCheckBox("Rotation Z (R3)")

        dof_layout.addWidget(self.cb_tx, 0, 0)
        dof_layout.addWidget(self.cb_ty, 1, 0)
        dof_layout.addWidget(self.cb_tz, 2, 0)
        dof_layout.addWidget(self.cb_rx, 0, 1)
        dof_layout.addWidget(self.cb_ry, 1, 1)
        dof_layout.addWidget(self.cb_rz, 2, 1)

        self._boxes = (self.cb_tx, self.cb_ty, self.cb_tz,
                       self.cb_rx, self.cb_ry, self.cb_rz)
        for cb in self._boxes:
            cb.stateChanged.connect(self._on_checkbox_changed)

        root.addWidget(dof_group)

        action_layout = QHBoxLayout()
        action_layout.setSpacing(8)

        self.btn_apply = QPushButton("Apply")
        self.btn_apply.setObjectName("primary")
        self.btn_apply.setFixedHeight(30)
        self.btn_apply.clicked.connect(self.apply_changes)

        self.btn_close = QPushButton("Close")
        self.btn_close.setObjectName("secondary")
        self.btn_close.setFixedHeight(30)
        self.btn_close.clicked.connect(self.close)

        action_layout.addWidget(self.btn_apply)
        action_layout.addWidget(self.btn_close)
        root.addLayout(action_layout)

    def _card_clicked(self, support_type: str):
        """Called by a SupportCard when clicked."""
        for key, card in self._cards.items():
            card.set_selected(key == support_type)
        self._apply_fast(support_type)

    def _deselect_cards(self):
        for card in self._cards.values():
            card.set_selected(False)

    def _on_checkbox_changed(self):
        if self._updating_checks:
            return
        current = tuple(cb.isChecked() for cb in self._boxes)
        for key, card in self._cards.items():
            card.set_selected(current == self.PRESETS[key])

    def _apply_fast(self, r_type: str):
        """Set checkboxes according to support type without blocking toggle animations."""
        target = self.PRESETS.get(r_type)
        if target is None:
            return
        self._updating_checks = True
        try:
            for cb, checked in zip(self._boxes, target):
                cb.setChecked(checked)
        finally:
            self._updating_checks = False

    def apply_changes(self):
        selected_nodes = self.main_window.selected_node_ids

        if not selected_nodes:
            QMessageBox.warning(self, "Selection Error",
                                "Please select at least one Joint to assign restraints.")
            return

        restraints = [
            self.cb_tx.isChecked(), self.cb_ty.isChecked(), self.cb_tz.isChecked(),
            self.cb_rx.isChecked(), self.cb_ry.isChecked(), self.cb_rz.isChecked(),
        ]

        cmd = CmdAssignRestraints(
            self.main_window.model,
            self.main_window,
            list(selected_nodes),
            restraints,
        )
        self.main_window.add_command(cmd)
        self.main_window.status.showMessage(
            f"Assigned Restraints to {len(selected_nodes)} Joints."
        )
