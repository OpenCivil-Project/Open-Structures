"""Small UI helpers shared by the spectrum dialogs.  Put in app/ui/."""
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QFormLayout, QGroupBox


def fit_to_screen(dialog, width, height, min_width=860, min_height=500):
    """Resize `dialog` to (width, height), but never more than 92 % of the
    available screen width / 85 % of its height (taskbar excluded)."""
    screen = dialog.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        dialog.setMinimumSize(min_width, min_height)
        dialog.resize(width, height)
        return
    area = screen.availableGeometry()
    w = min(width, int(area.width() * 0.92))
    h = min(height, int(area.height() * 0.85))
    dialog.setMinimumSize(min(min_width, w), min(min_height, h))
    dialog.resize(w, h)


def polish_panel(root):
    """Make every form in a settings panel behave like the time history dialog:
    fields fill the whole column so right edges line up. Nothing else is changed."""
    for box in root.findChildren(QGroupBox):
        lay = box.layout()
        if isinstance(lay, QFormLayout):
            lay.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)