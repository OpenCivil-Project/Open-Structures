"""Compact disclosure for optional explanations and calculated values."""

import weakref

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QToolButton, QVBoxLayout, QWidget
from app.ui.theme import COLORS, on_theme_changed, off_theme_changed


class DetailsPanel(QWidget):
    def __init__(self, title="Details", text="", parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.button = QToolButton()
        self.button.setText(title)
        self.button.setCheckable(True)
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setArrowType(Qt.ArrowType.RightArrow)
        self.label = QLabel(text)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.hide()
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.label)
        self.button.toggled.connect(self._set_expanded)
        panel_ref = weakref.ref(self)

        def refresh_theme(_name):
            panel = panel_ref()
            if panel is not None and not sip.isdeleted(panel):
                panel._apply_theme()

        self._theme_callback = refresh_theme
        on_theme_changed(refresh_theme)
        # QObject.destroyed can run while SIP is collecting a parent dialog;
        # converting its dying QObject* to a Python argument can crash Qt.
        # The theme callback holds only a weak reference to this widget.
        weakref.finalize(self, off_theme_changed, refresh_theme)
        self._apply_theme()

    def _apply_theme(self):
        self.button.setStyleSheet(
            f"QToolButton {{ color: {COLORS['text_secondary']}; background: transparent; border: none; padding: 2px; }}"
            f"QToolButton:hover {{ color: {COLORS['text_primary']}; }}")

    def _set_expanded(self, expanded):
        self.button.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.label.setVisible(expanded)

    def setText(self, text):
        self.label.setText(text)

    def text(self):
        return self.label.text()
