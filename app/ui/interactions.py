"""
OpenCivil UI Micro-Interactions
===============================
Cohesive, theme-aware micro-interactions across dialogs, docks, menus, and buttons:

1. Toggle Squash      - automatic on QCheckBox (plus SquashToggle)
2. Hold to Confirm    - automatic on QPushButton#danger (plus attach_hold_to_confirm)
3. Tab Pill Glide     - automatic on QTabBar / QTabWidget
4. Skeleton Handoff   - SkeletonOverlay / skeleton_handoff
5. Button to Progress - ProgressButton / attach_progress_button
6. Origin-Aware Menu  - automatic on QMenu
7. Search Expand      - ExpandableSearchBar
"""

from __future__ import annotations

import json
import os
import time
import weakref

from PyQt6 import sip
from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QLocale,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QRegion,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractScrollArea,
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QMenuBar,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStyleOptionTab,
    QTabBar,
    QToolButton,
    QWidget,
)


_PREFS_PATH = os.path.join(os.path.expanduser("~"), ".OpenStructures_prefs.json")

_DEFAULT_COLORS = {
    "accent": "#4A7FB0",
    "accent_hover": "#3B6B96",
    "accent_pressed": "#2E567A",
    "accent_bg": "#D6E4F0",
    "accent_bg_hover": "#C4D8EA",
    "accent_bg_pressed": "#B3CCE6",
    "accent_border": "#9BBCD8",
    "danger": "#555555",
    "danger_fill": "#D93025",
    "success_fill": "#16A34A",
    "bg_dialog": "#F9F9F9",
    "bg_panel": "#FFFFFF",
    "bg_input": "#FFFFFF",
    "bg_input_solid": "#FFFFFF",
    "bg_btn": "#F3F3F3",
    "bg_btn_hover": "#F0F0F0",
    "bg_disabled": "#F5F5F5",
    "border": "#D0D0D0",
    "border_focus": "#7EA8CE",
    "border_input": "#A8A8A8",
    "border_light": "#E8E8E8",
    "text_primary": "#1A1A1A",
    "text_secondary": "#555555",
    "text_disabled": "#AAAAAA",
    "text_on_accent": "#1A1A1A",
    "selection_bg": "#D6E4F0",
    "selection_text": "#1A1A1A",
    "skeleton_base": "#E4E6EA",
    "skeleton_highlight": "#F4F6F9",
    "toggle_track_off": "#C8CCD2",
    "toggle_track_on": "#7FAAD4",
}


def _colors() -> dict:
    try:
        from app.ui import theme
        return getattr(theme, "COLORS", _DEFAULT_COLORS) or _DEFAULT_COLORS
    except Exception:
        return _DEFAULT_COLORS


def _sizes() -> dict:
    try:
        from app.ui import theme
        return getattr(theme, "SIZES", {"border_radius": 3}) or {"border_radius": 3}
    except Exception:
        return {"border_radius": 3}


def _read_animations_pref() -> bool:
    try:
        if os.path.exists(_PREFS_PATH):
            with open(_PREFS_PATH, "r") as f:
                return bool(json.load(f).get("ui_animations", True))
    except Exception:
        pass
    return True


_ANIMATIONS_ENABLED = _read_animations_pref()
_manager: _InteractionManager | None = None
_live_overlays: weakref.WeakSet[QWidget] = weakref.WeakSet()


def animations_enabled() -> bool:
    """True when UI micro-animations are enabled."""
    return _ANIMATIONS_ENABLED


def set_animations_enabled(flag: bool) -> bool:
    """Enable or disable UI micro-animations live."""
    global _ANIMATIONS_ENABLED
    _ANIMATIONS_ENABLED = bool(flag)
    refresh()
    return _ANIMATIONS_ENABLED


def _register_overlay(widget: QWidget) -> None:
    _live_overlays.add(widget)


def refresh() -> None:
    """Repaint all live interaction overlays (called on theme/preference change)."""
    for w in list(_live_overlays):
        try:
            if w is not None and not sip.isdeleted(w):
                w.update()
        except Exception:
            pass


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, float(t)))
    return QColor(
        round(c1.red() + (c2.red() - c1.red()) * t),
        round(c1.green() + (c2.green() - c1.green()) * t),
        round(c1.blue() + (c2.blue() - c1.blue()) * t),
        round(c1.alpha() + (c2.alpha() - c1.alpha()) * t),
    )


def _lerp_rect(r1: QRectF, r2: QRectF, t: float) -> QRectF:
    return QRectF(
        r1.x() + (r2.x() - r1.x()) * t,
        r1.y() + (r2.y() - r1.y()) * t,
        r1.width() + (r2.width() - r1.width()) * t,
        r1.height() + (r2.height() - r1.height()) * t,
    )


def _repolish(widget: QWidget) -> None:
    try:
        st = widget.style()
        if st is not None:
            st.unpolish(widget)
            st.polish(widget)
        widget.updateGeometry()
        widget.update()
    except Exception:
        pass


def _live_parent(obj: QObject, expected_type=QWidget):
    if obj is None or sip.isdeleted(obj):
        return None
    p = obj.parent()
    if p is None or sip.isdeleted(p):
        return None
    return p if isinstance(p, expected_type) else None


def _is_item_view_editor(widget: QWidget) -> bool:
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QAbstractItemView):
            return True
        if parent.isWindow():
            break
        parent = parent.parentWidget()
    return False


# ---------------------------------------------------------------------------
# 1. Toggle Squash (automatic on QCheckBox + SquashToggle convenience class)
# ---------------------------------------------------------------------------

class _ToggleSquashOverlay(QWidget):
    TRACK_W = 28
    TRACK_H = 16
    THUMB_D = 12

    def __init__(self, checkbox: QCheckBox):
        super().__init__(checkbox)
        self._progress = self._target_progress(checkbox.checkState())
        self._squash = 0.0
        self._hovered = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        _register_overlay(self)

        self._prog_anim = QVariantAnimation(self)
        self._prog_anim.setDuration(185)
        self._prog_anim.setEasingCurve(QEasingCurve.Type.OutBack)
        self._prog_anim.valueChanged.connect(self._on_prog_value)

        self._squash_anim = QVariantAnimation(self)
        self._squash_anim.valueChanged.connect(self._on_squash_value)

        self.sync_geometry()
        self.show()
        self.raise_()

    @staticmethod
    def _target_progress(state: Qt.CheckState) -> float:
        if state == Qt.CheckState.Checked:
            return 1.0
        if state == Qt.CheckState.PartiallyChecked:
            return 0.5
        return 0.0

    def _on_prog_value(self, value) -> None:
        self._progress = float(value)
        self.update()

    def _on_squash_value(self, value) -> None:
        self._squash = float(value)
        self.update()

    def sync_geometry(self) -> None:
        cb = _live_parent(self, QCheckBox)
        if cb is None:
            return
        opt = QStyleOptionButton()
        cb.initStyleOption(opt)
        ind = cb.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, cb)
        if ind.isValid() and ind.width() >= self.TRACK_W - 2 and ind.height() >= self.TRACK_H - 2:
            x = ind.x() + (ind.width() - self.TRACK_W) // 2
            y = ind.y() + (ind.height() - self.TRACK_H) // 2
        else:
            x = 0
            y = max(0, (cb.height() - self.TRACK_H) // 2)
        self.setGeometry(x, y, self.TRACK_W, self.TRACK_H)

    def set_hovered(self, hovered: bool) -> None:
        if self._hovered != hovered:
            self._hovered = hovered
            self.update()

    def sync_to_state(self, state: Qt.CheckState) -> None:
        self._prog_anim.stop()
        self._progress = self._target_progress(state)
        self.update()

    def animate_to_state(self, state: Qt.CheckState) -> None:
        target = self._target_progress(state)
        cb = _live_parent(self, QCheckBox)
        if (
            not _ANIMATIONS_ENABLED
            or cb is None
            or not cb.isVisible()
        ):
            self._prog_anim.stop()
            self._progress = target
            self.update()
            return
        self._prog_anim.stop()
        self._prog_anim.setStartValue(self._progress)
        self._prog_anim.setEndValue(target)
        self._prog_anim.start()

    def set_pressed_squash(self, pressed: bool) -> None:
        cb = _live_parent(self, QCheckBox)
        target = 1.0 if pressed else 0.0
        if (
            not _ANIMATIONS_ENABLED
            or cb is None
            or not cb.isVisible()
        ):
            self._squash_anim.stop()
            self._squash = target
            self.update()
            return
        self._squash_anim.stop()
        self._squash_anim.setDuration(85 if pressed else 150)
        self._squash_anim.setEasingCurve(
            QEasingCurve.Type.OutQuad if pressed else QEasingCurve.Type.OutBack
        )
        self._squash_anim.setStartValue(self._squash)
        self._squash_anim.setEndValue(target)
        self._squash_anim.start()

    def stop_animations(self) -> None:
        self._prog_anim.stop()
        self._squash_anim.stop()

    def paintEvent(self, _event) -> None:
        cb = _live_parent(self, QCheckBox)
        if cb is None:
            return
        c = _colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w, h = float(self.width()), float(self.height())
        radius = h / 2.0
        enabled = cb.isEnabled()
        t = max(0.0, min(1.0, self._progress))
        sq = max(0.0, min(1.25, self._squash))

        if enabled:
            track_off = QColor(c.get("toggle_track_off", c["border"]))
            track_on = QColor(c.get("toggle_track_on", c["accent"]))
            track_color = _lerp_color(track_off, track_on, t)
            border_color = QColor(c.get("accent_border", c["accent"]) if (self._hovered or t > 0.5) else c["border"])
        else:
            track_color = QColor(c["bg_disabled"])
            border_color = QColor(c["border_light"])

        # Track
        p.setPen(QPen(border_color, 1.0))
        p.setBrush(track_color)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), radius - 0.5, radius - 0.5)

        # Subtle hover halo inside track
        if enabled and self._hovered:
            halo = QColor(c.get("accent_border", c["accent"]))
            halo.setAlpha(60)
            p.setPen(QPen(halo, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), radius - 1.0, radius - 1.0)

        # Thumb / partial dash
        margin = 2.0
        thumb_on = QColor("#FFFFFF")
        if cb.checkState() == Qt.CheckState.PartiallyChecked and abs(t - 0.5) < 0.08:
            dash_w = 10.0 + sq * 2.5
            dash_h = 4.0 - sq * 0.5
            dash_rect = QRectF((w - dash_w) / 2.0, (h - dash_h) / 2.0, dash_w, dash_h)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(thumb_on if enabled else QColor(c["text_disabled"]))
            p.drawRoundedRect(dash_rect, dash_h / 2.0, dash_h / 2.0)
        else:
            thumb_w = self.THUMB_D + sq * 5.0
            thumb_h = self.THUMB_D - sq * 1.5
            travel = max(0.0, w - 2.0 * margin - thumb_w)
            thumb_x = margin + t * travel
            thumb_y = (h - thumb_h) / 2.0
            thumb_rect = QRectF(thumb_x, thumb_y, thumb_w, thumb_h)

            if enabled:
                thumb_fill = _lerp_color(QColor(c["bg_panel"]), thumb_on, t)
                p.setPen(QPen(QColor(0, 0, 0, 35) if t < 0.5 else Qt.GlobalColor.transparent, 0.8))
            else:
                thumb_fill = QColor(c["text_disabled"])
                p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(thumb_fill)
            p.drawRoundedRect(thumb_rect, thumb_h / 2.0, thumb_h / 2.0)
        p.end()


class _ToggleSquashController(QObject):
    def __init__(self, checkbox: QCheckBox):
        super().__init__(checkbox)
        self._last_state = checkbox.checkState()
        self._sync_pending = False
        self._overlay = _ToggleSquashOverlay(checkbox)
        checkbox.installEventFilter(self)
        checkbox.stateChanged.connect(self._on_state_changed)

    def _on_state_changed(self, state: int) -> None:
        if sip.isdeleted(self._overlay):
            return
        cur = Qt.CheckState(state)
        self._last_state = cur
        self._overlay.animate_to_state(cur)

    def _flush_blocked_state(self) -> None:
        self._sync_pending = False
        if sip.isdeleted(self) or sip.isdeleted(self._overlay):
            return
        cb = _live_parent(self, QCheckBox)
        if cb is None:
            return
        cur = cb.checkState()
        if cur != self._last_state:
            self._last_state = cur
            self._overlay.animate_to_state(cur)

    def eventFilter(self, obj, event):
        cb = _live_parent(self, QCheckBox)
        if cb is None or sip.isdeleted(self._overlay):
            return False
        t = event.type()
        if t in (
            QEvent.Type.Resize,
            QEvent.Type.Move,
            QEvent.Type.Show,
            QEvent.Type.StyleChange,
            QEvent.Type.FontChange,
            QEvent.Type.LayoutRequest,
        ):
            self._overlay.sync_geometry()
            self._overlay.raise_()
            if t == QEvent.Type.Show:
                cur = cb.checkState()
                if cur != self._last_state:
                    self._last_state = cur
                    self._overlay.sync_to_state(cur)
        elif t == QEvent.Type.Paint:
            if cb.checkState() != self._last_state and not self._sync_pending:
                self._sync_pending = True
                QTimer.singleShot(0, self._flush_blocked_state)
        elif t == QEvent.Type.Hide:
            self._overlay.stop_animations()
        elif t == QEvent.Type.Enter:
            self._overlay.set_hovered(True)
        elif t == QEvent.Type.Leave:
            self._overlay.set_hovered(False)
            self._overlay.set_pressed_squash(False)
        elif t == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            if cb.isEnabled():
                self._overlay.set_pressed_squash(True)
        elif t == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            self._overlay.set_pressed_squash(False)
        elif t == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            if cb.isEnabled():
                self._overlay.set_pressed_squash(True)
        elif t == QEvent.Type.KeyRelease and event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._overlay.set_pressed_squash(False)
        elif t == QEvent.Type.EnabledChange:
            self._overlay.update()
        return False


def _should_attach_toggle_squash(cb: QCheckBox) -> bool:
    if cb.property("_toggle_squash_ready"):
        return False
    if cb.property("toggle_squash") is False:
        return False
    if "::indicator" in (cb.styleSheet() or ""):
        return False
    win = cb.window()
    if win is not None and win.__class__.__name__ == "LoginDialog":
        return False
    if _is_item_view_editor(cb):
        return False
    return True


def _retain_controller(widget: QWidget, ctrl: QObject) -> None:
    """Keep a strong Python reference for C++-owned widgets (e.g. QTabWidget.tabBar())."""
    mgr = _manager
    if mgr is not None and not sip.isdeleted(mgr):
        mgr._retain(widget, ctrl)


def _ensure_toggle_squash(cb: QCheckBox) -> None:
    if not _should_attach_toggle_squash(cb):
        return
    cb.setProperty("_toggle_squash_ready", True)
    cb.setProperty("toggleSquash", True)
    _repolish(cb)
    ctrl = _ToggleSquashController(cb)
    cb._toggle_squash_ctrl = ctrl
    _retain_controller(cb, ctrl)


class SquashToggle(QCheckBox):
    """Explicit toggle-switch QCheckBox with squash & glide physics."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        _ensure_toggle_squash(self)


# ---------------------------------------------------------------------------
# 2. Hold to Confirm (automatic on QPushButton#danger + attach_hold_to_confirm)
# ---------------------------------------------------------------------------

class _HoldToConfirmOverlay(QWidget):
    def __init__(self, button: QPushButton):
        super().__init__(button)
        self._progress = 0.0
        self._flash = 0.0
        self._hint_active = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        _register_overlay(self)
        self.setGeometry(button.rect())
        self.show()
        self.raise_()

    def set_progress(self, val: float) -> None:
        self._progress = max(0.0, min(1.0, float(val)))
        self.update()

    def set_flash(self, val: float) -> None:
        self._flash = max(0.0, min(1.0, float(val)))
        self.update()

    def set_hint_active(self, active: bool) -> None:
        if self._hint_active != bool(active):
            self._hint_active = bool(active)
            self.update()

    def paintEvent(self, _event) -> None:
        btn = _live_parent(self, QPushButton)
        if btn is None:
            return
        if self._progress <= 0.001 and self._flash <= 0.001 and not self._hint_active:
            return
        c = _colors()
        radius = float(_sizes().get("border_radius", 3))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())

        clip = QPainterPath()
        clip.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        p.setClipPath(clip)

        danger_fill = QColor(c.get("danger_fill", "#D93025"))

        if self._progress > 0.001:
            fill_w = rect.width() * self._progress
            fill_col = QColor(danger_fill)
            fill_col.setAlpha(95)
            p.fillRect(QRectF(0.0, 0.0, fill_w, rect.height()), fill_col)

            # Bottom progress bar
            bar_h = 2.5
            p.fillRect(
                QRectF(0.0, rect.height() - bar_h, fill_w, bar_h),
                danger_fill,
            )

            # Leading edge highlight
            if 0.02 < self._progress < 0.99:
                edge = QColor(255, 255, 255, 160)
                p.fillRect(QRectF(max(0.0, fill_w - 1.5), 1.0, 1.5, rect.height() - 2.0), edge)

        if self._flash > 0.001:
            flash_col = QColor(danger_fill)
            flash_col.setAlpha(round(135 * self._flash))
            p.fillRect(rect, flash_col)

        if self._hint_active and self._progress < 0.15:
            badge_h = min(14.0, rect.height() - 4.0)
            badge_w = min(44.0, rect.width() - 6.0)
            badge_rect = QRectF(
                rect.width() - badge_w - 4.0,
                (rect.height() - badge_h) / 2.0,
                badge_w,
                badge_h,
            )
            badge_bg = QColor(danger_fill)
            badge_bg.setAlpha(215)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(badge_bg)
            p.drawRoundedRect(badge_rect, badge_h / 2.0, badge_h / 2.0)
            p.setPen(QColor("#FFFFFF"))
            font = QFont(self.font())
            font.setPointSize(max(6, font.pointSize() - 2))
            font.setBold(True)
            p.setFont(font)
            p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "Hold")

        p.end()


class _HoldToConfirmController(QObject):
    def __init__(self, button: QPushButton, duration_ms: int = 550):
        super().__init__(button)
        self._duration_ms = max(120, int(duration_ms))
        self._holding = False
        self._completed_wait_release = False
        self._press_time = 0.0
        self._overlay = _HoldToConfirmOverlay(button)

        self._hold_anim = QVariantAnimation(self)
        self._hold_anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._hold_anim.valueChanged.connect(self._on_hold_progress)
        self._hold_anim.finished.connect(self._on_hold_finished)

        self._revert_anim = QVariantAnimation(self)
        self._revert_anim.setDuration(180)
        self._revert_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._revert_anim.valueChanged.connect(self._overlay.set_progress)

        self._flash_anim = QVariantAnimation(self)
        self._flash_anim.setDuration(140)
        self._flash_anim.setStartValue(1.0)
        self._flash_anim.setEndValue(0.0)
        self._flash_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._flash_anim.valueChanged.connect(self._overlay.set_flash)

        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.timeout.connect(lambda: self._overlay.set_hint_active(False))

        self._release_guard_timer = QTimer(self)
        self._release_guard_timer.setSingleShot(True)
        self._release_guard_timer.timeout.connect(self._clear_release_guard)

        tip = button.toolTip() or ""
        if not tip:
            button.setToolTip("Hold to confirm")
        elif "hold to confirm" not in tip.lower():
            button.setToolTip(f"{tip} (Hold to confirm)")

        button.installEventFilter(self)

    def _clear_release_guard(self) -> None:
        self._completed_wait_release = False

    def _on_hold_progress(self, value) -> None:
        if not sip.isdeleted(self._overlay):
            self._overlay.set_progress(float(value))

    def _on_hold_finished(self) -> None:
        if not self._holding:
            return
        self._holding = False
        self._completed_wait_release = True
        self._release_guard_timer.start(400)
        if not sip.isdeleted(self._overlay):
            self._overlay.set_progress(0.0)
            if _ANIMATIONS_ENABLED:
                self._flash_anim.stop()
                self._flash_anim.start()
        # Defer click out of QUnifiedTimer::updateAnimationTimers() so nested modal
        # dialogs (e.g. QMessageBox.question) do not stall Qt's animation timer.
        QTimer.singleShot(0, self._fire_confirmed_click)

    def _fire_confirmed_click(self) -> None:
        if sip.isdeleted(self):
            return
        btn = _live_parent(self, QPushButton)
        if btn is None or not btn.isEnabled() or not btn.isVisible():
            return
        btn.setDown(False)
        if QWidget.mouseGrabber() is btn:
            btn.releaseMouse()
        btn.click()

    def _start_hold(self, btn: QPushButton) -> None:
        self._revert_anim.stop()
        self._hint_timer.stop()
        if not sip.isdeleted(self._overlay):
            self._overlay.set_hint_active(False)
        self._holding = True
        self._completed_wait_release = False
        self._press_time = time.monotonic()
        self._hold_anim.stop()
        self._hold_anim.setDuration(self._duration_ms)
        self._hold_anim.setStartValue(0.0)
        self._hold_anim.setEndValue(1.0)
        self._hold_anim.start()
        if btn.focusPolicy() != Qt.FocusPolicy.NoFocus:
            btn.setFocus(Qt.FocusReason.MouseFocusReason)

    def _cancel_hold(self, show_hint: bool = False) -> None:
        was_holding = self._holding
        self._holding = False
        self._hold_anim.stop()
        if not sip.isdeleted(self._overlay):
            cur = self._overlay._progress
            if _ANIMATIONS_ENABLED and cur > 0.01:
                self._revert_anim.stop()
                self._revert_anim.setStartValue(cur)
                self._revert_anim.setEndValue(0.0)
                self._revert_anim.start()
            else:
                self._overlay.set_progress(0.0)
            if was_holding and show_hint and (time.monotonic() - self._press_time) < 0.24:
                self._overlay.set_hint_active(True)
                self._hint_timer.start(650)

    def set_duration_ms(self, duration_ms: int) -> None:
        self._duration_ms = max(120, int(duration_ms))

    def eventFilter(self, obj, event):
        btn = _live_parent(self, QPushButton)
        if btn is None or sip.isdeleted(self._overlay):
            return False
        t = event.type()
        if t in (QEvent.Type.Resize, QEvent.Type.Show):
            self._overlay.setGeometry(btn.rect())
            self._overlay.raise_()
        elif t == QEvent.Type.Hide:
            self._cancel_hold(show_hint=False)
            self._completed_wait_release = False
        elif t == QEvent.Type.EnabledChange:
            if not btn.isEnabled():
                self._cancel_hold(show_hint=False)
        elif t == QEvent.Type.Leave:
            if self._holding:
                self._cancel_hold(show_hint=False)
        elif t == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            if btn.isEnabled():
                self._start_hold(btn)
                return True
        elif t == QEvent.Type.MouseMove:
            if self._holding and not btn.rect().contains(event.position().toPoint()):
                self._cancel_hold(show_hint=False)
        elif t == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self._holding:
                self._cancel_hold(show_hint=True)
                return True
            if self._completed_wait_release:
                self._completed_wait_release = False
                self._release_guard_timer.stop()
                return True
        return False


def attach_hold_to_confirm(button: QPushButton, duration_ms: int = 550):
    """Attach Hold-to-Confirm behavior to any QPushButton (idempotent)."""
    if button is None or sip.isdeleted(button):
        return None
    ctrl = getattr(button, "_hold_confirm_ctrl", None)
    if ctrl is not None and not sip.isdeleted(ctrl):
        ctrl.set_duration_ms(duration_ms)
        return ctrl
    button.setProperty("_hold_confirm_ready", True)
    ctrl = _HoldToConfirmController(button, duration_ms=duration_ms)
    button._hold_confirm_ctrl = ctrl
    _retain_controller(button, ctrl)
    return ctrl


def _should_attach_hold_confirm(btn: QPushButton) -> bool:
    if btn.property("_hold_confirm_ready"):
        return False
    prop = btn.property("hold_to_confirm")
    if prop is False:
        return False
    return prop is True or btn.objectName() == "danger"


def _ensure_hold_confirm(btn: QPushButton) -> None:
    if _should_attach_hold_confirm(btn):
        attach_hold_to_confirm(btn)


# ---------------------------------------------------------------------------
# 3. Tab Pill Glide (automatic on QTabBar / QTabWidget)
# ---------------------------------------------------------------------------

class _TabPillOverlay(QWidget):
    def __init__(self, tab_bar: QTabBar):
        super().__init__(tab_bar)
        self._pill_rect = QRectF()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        _register_overlay(self)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_rect_anim)

        self.sync_geometry(animate=False)
        self.show()
        self.raise_()

    def _on_rect_anim(self, rect) -> None:
        self._pill_rect = QRectF(rect)
        self.update()

    def _target_rect(self, index: int) -> QRectF:
        bar = _live_parent(self, QTabBar)
        if bar is None or index < 0 or index >= bar.count():
            return QRectF()
        r = bar.tabRect(index)
        if not r.isValid() or r.isEmpty():
            return QRectF()
        return QRectF(r).adjusted(2.0, 3.0, -2.0, -3.0)

    def sync_geometry(self, animate: bool = False) -> None:
        bar = _live_parent(self, QTabBar)
        if bar is None:
            return
        self.setGeometry(bar.rect())
        target = self._target_rect(bar.currentIndex())
        if target.isEmpty():
            self._anim.stop()
            self._pill_rect = QRectF()
            self.update()
            return
        if (
            not animate
            or not _ANIMATIONS_ENABLED
            or not bar.isVisible()
            or self._pill_rect.isEmpty()
        ):
            self._anim.stop()
            self._pill_rect = target
            self.update()
            return
        if self._pill_rect == target:
            return
        self._anim.stop()
        self._anim.setStartValue(self._pill_rect)
        self._anim.setEndValue(target)
        self._anim.start()

    def stop_animations(self) -> None:
        self._anim.stop()

    def paintEvent(self, _event) -> None:
        bar = _live_parent(self, QTabBar)
        if bar is None:
            return
        # Keep in sync when tabs resize lazily
        if self._anim.state() != QVariantAnimation.State.Running:
            target = self._target_rect(bar.currentIndex())
            if not target.isEmpty():
                self._pill_rect = target
        if self._pill_rect.isEmpty():
            return

        c = _colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Exclude scroll arrows so the gliding pill never covers them
        clip_region = QRegion(self.rect())
        for tb in bar.findChildren(QToolButton):
            if tb.isVisible():
                clip_region = clip_region.subtracted(QRegion(tb.geometry()))
        p.setClipRegion(clip_region)

        pill_path = QPainterPath()
        pill_path.addRoundedRect(self._pill_rect.adjusted(0.5, 0.5, -0.5, -0.5), 5.0, 5.0)
        p.setPen(QPen(QColor(c.get("accent_border", c["accent"])), 1.0))
        p.setBrush(QColor(c.get("accent_bg", c["accent"])))
        p.drawPath(pill_path)

        # Draw active tab text/icon directly with QPainter (bypasses QStyleSheetStyle
        # overriding opt.palette with QTabBar::tab:selected color).
        p.setClipPath(pill_path, Qt.ClipOperation.IntersectClip)
        s = _sizes()
        f = QFont(s.get("font_family", bar.font().family()), int(s.get("font_size_heading", 10)))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(c["text_on_accent"]))
        fm = p.fontMetrics()

        for i in range(bar.count()):
            tr = bar.tabRect(i)
            if not tr.isValid() or not QRectF(tr).intersects(self._pill_rect):
                continue
            trf = QRectF(tr)
            raw_text = bar.tabText(i)
            icon = bar.tabIcon(i)
            if not icon.isNull():
                clean_text = raw_text.replace("&&", "\x00").replace("&", "").replace("\x00", "&")
                icon_sz = bar.iconSize()
                iw = icon_sz.width() if icon_sz.width() > 0 else 16
                ih = icon_sz.height() if icon_sz.height() > 0 else 16
                gap = 6.0 if clean_text else 0.0
                tw = float(fm.horizontalAdvance(clean_text)) if clean_text else 0.0
                total_w = iw + gap + tw
                start_x = trf.left() + max(4.0, (trf.width() - total_w) / 2.0)
                pm = icon.pixmap(QSize(iw, ih))
                p.drawPixmap(round(start_x), round(trf.center().y() - ih / 2.0), pm)
                if clean_text:
                    text_rect = QRectF(start_x + iw + gap, trf.top(), max(0.0, trf.right() - (start_x + iw + gap)), trf.height())
                    p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, clean_text)
            else:
                p.drawText(trf, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextHideMnemonic, raw_text)

        p.end()


class _TabPillGlideController(QObject):
    def __init__(self, tab_bar: QTabBar):
        super().__init__(tab_bar)
        self._overlay = _TabPillOverlay(tab_bar)
        tab_bar.installEventFilter(self)
        tab_bar.currentChanged.connect(self._on_current_changed)
        tab_bar.tabMoved.connect(self._on_tab_moved)

    def _on_current_changed(self, _index: int) -> None:
        if not sip.isdeleted(self._overlay):
            self._overlay.sync_geometry(animate=True)

    def _on_tab_moved(self, _from: int, _to: int) -> None:
        if not sip.isdeleted(self._overlay):
            self._overlay.sync_geometry(animate=False)

    def eventFilter(self, obj, event):
        bar = _live_parent(self, QTabBar)
        if bar is None or sip.isdeleted(self._overlay):
            return False
        t = event.type()
        if t == QEvent.Type.LayoutRequest and self._overlay._anim.state() == QVariantAnimation.State.Running:
            self._overlay.setGeometry(bar.rect())
            self._overlay.raise_()
        elif t in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.LayoutRequest,
            QEvent.Type.StyleChange,
            QEvent.Type.FontChange,
        ):
            self._overlay.sync_geometry(animate=False)
            self._overlay.raise_()
        elif t == QEvent.Type.Hide:
            self._overlay.stop_animations()
        return False


def _should_attach_tab_glide(bar: QTabBar) -> bool:
    if bar.property("_tab_glide_ready"):
        return False
    if bar.property("tab_pill_glide") is False:
        return False
    return True


def _ensure_tab_glide(bar: QTabBar) -> None:
    if not _should_attach_tab_glide(bar):
        return
    bar.setProperty("_tab_glide_ready", True)
    bar.setProperty("tabPillGlide", True)
    _repolish(bar)
    ctrl = _TabPillGlideController(bar)
    bar._tab_glide_ctrl = ctrl
    _retain_controller(bar, ctrl)


# ---------------------------------------------------------------------------
# 4. Skeleton Handoff (SkeletonOverlay + skeleton_handoff)
# ---------------------------------------------------------------------------

class SkeletonOverlay(QWidget):
    """Animated themed shimmer placeholder overlay that cross-fades out on handoff."""

    def __init__(self, target: QWidget, variant: str = "card"):
        super().__init__(target)
        self.variant = variant
        self._shimmer = 0.0
        self._fade_opacity = 1.0
        self._active = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        _register_overlay(self)

        self._shimmer_anim = QVariantAnimation(self)
        self._shimmer_anim.setDuration(1200)
        self._shimmer_anim.setStartValue(-0.35)
        self._shimmer_anim.setEndValue(1.35)
        self._shimmer_anim.setLoopCount(-1)
        self._shimmer_anim.valueChanged.connect(self._on_shimmer)

        self._fade_anim = QVariantAnimation(self)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.valueChanged.connect(self._on_fade)
        self._fade_anim.finished.connect(self._on_fade_finished)

        target.installEventFilter(self)
        self.setGeometry(target.rect())
        self.hide()

    def _on_shimmer(self, value) -> None:
        self._shimmer = float(value)
        self.update()

    def _on_fade(self, value) -> None:
        self._fade_opacity = float(value)
        self.update()

    def _on_fade_finished(self) -> None:
        if not self._active:
            self._shimmer_anim.stop()
            self.hide()

    def is_active(self) -> bool:
        return self._active

    def start(self) -> None:
        self.show_skeleton()

    def show_skeleton(self) -> None:
        target = _live_parent(self, QWidget)
        if target is not None:
            self.setGeometry(target.rect())
        self._active = True
        self._fade_anim.stop()
        self._fade_opacity = 1.0
        self.show()
        self.raise_()
        if _ANIMATIONS_ENABLED and self.isVisible():
            if self._shimmer_anim.state() != QVariantAnimation.State.Running:
                self._shimmer_anim.start()
        else:
            self._shimmer_anim.stop()
            self._shimmer = 0.5
        self.update()

    def handoff(self, duration_ms: int = 220) -> None:
        self._active = False
        self._shimmer_anim.stop()
        if not _ANIMATIONS_ENABLED or not self.isVisible() or duration_ms <= 0:
            self._fade_anim.stop()
            self._fade_opacity = 0.0
            self.hide()
            return
        self._fade_anim.stop()
        self._fade_anim.setDuration(max(50, int(duration_ms)))
        self._fade_anim.setStartValue(self._fade_opacity)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()

    def eventFilter(self, obj, event):
        target = _live_parent(self, QWidget)
        if target is None or obj is not target:
            return False
        t = event.type()
        if t in (QEvent.Type.Resize, QEvent.Type.Show):
            self.setGeometry(target.rect())
            if self._active:
                self.raise_()
        elif t == QEvent.Type.Hide:
            self._shimmer_anim.stop()
        return False

    def _shimmer_brush(self, w: float, h: float, base: QColor, hi: QColor):
        if not _ANIMATIONS_ENABLED:
            return base
        grad = QLinearGradient(w * (self._shimmer - 0.35), 0.0, w * (self._shimmer + 0.35), h * 0.25)
        grad.setColorAt(0.0, base)
        grad.setColorAt(0.5, hi)
        grad.setColorAt(1.0, base)
        return grad

    def paintEvent(self, _event) -> None:
        if self._fade_opacity <= 0.005:
            return
        c = _colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setOpacity(max(0.0, min(1.0, self._fade_opacity)))

        w, h = float(self.width()), float(self.height())
        if w <= 2 or h <= 2:
            p.end()
            return

        bg = QColor(c["bg_input"] if self.variant == "plot" else c["bg_panel"])
        p.fillRect(self.rect(), bg)

        base = QColor(c.get("skeleton_base", c["border_light"]))
        hi = QColor(c.get("skeleton_highlight", c["bg_panel"]))
        brush = self._shimmer_brush(w, h, base, hi)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(brush)

        pad = 12.0 if min(w, h) > 80 else 6.0
        iw = max(16.0, w - 2.0 * pad)
        ih = max(16.0, h - 2.0 * pad)

        if self.variant == "plot":
            # Axes frame + grid bars + placeholder bars + legend chip
            p.setPen(QPen(QColor(c["border_light"]), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            plot_rect = QRectF(pad + 18.0, pad + 8.0, max(10.0, iw - 26.0), max(10.0, ih - 24.0))
            p.drawRoundedRect(plot_rect, 4.0, 4.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(brush)
            # Legend chip
            p.drawRoundedRect(QRectF(plot_rect.right() - min(96.0, plot_rect.width() * 0.35),
                                     plot_rect.top() + 8.0,
                                     min(86.0, plot_rect.width() * 0.3), 12.0), 4.0, 4.0)
            # Shimmering bars along plot baseline
            n_bars = 7
            gap = 6.0
            bw = max(6.0, (plot_rect.width() - 24.0 - gap * (n_bars - 1)) / n_bars)
            heights = (0.28, 0.45, 0.68, 0.82, 0.62, 0.74, 0.50)
            for idx, frac in enumerate(heights):
                bh = max(8.0, (plot_rect.height() - 26.0) * frac)
                bx = plot_rect.left() + 12.0 + idx * (bw + gap)
                by = plot_rect.bottom() - 8.0 - bh
                p.drawRoundedRect(QRectF(bx, by, bw, bh), 3.0, 3.0)
        elif self.variant == "table":
            header_h = min(22.0, ih * 0.16)
            p.drawRoundedRect(QRectF(pad, pad, iw, header_h), 4.0, 4.0)
            y = pad + header_h + 8.0
            row_h = 14.0
            cols = (0.32, 0.24, 0.20, 0.16)
            row_idx = 0
            while y + row_h <= h - pad and row_idx < 8:
                x = pad
                for frac in cols:
                    cw = max(14.0, iw * frac - 6.0)
                    if x + cw <= w - pad:
                        p.drawRoundedRect(QRectF(x, y, cw, row_h), 4.0, 4.0)
                    x += cw + 8.0
                y += row_h + 8.0
                row_idx += 1
        elif self.variant == "list":
            y = pad
            row_h = 16.0
            widths = (0.72, 0.55, 0.80, 0.64, 0.48, 0.75)
            idx = 0
            while y + row_h <= h - pad and idx < 8:
                p.drawEllipse(QRectF(pad, y + 1.0, 14.0, 14.0))
                bar_w = max(20.0, (iw - 22.0) * widths[idx % len(widths)])
                p.drawRoundedRect(QRectF(pad + 22.0, y + 2.0, bar_w, 12.0), 4.0, 4.0)
                y += row_h + 8.0
                idx += 1
        elif self.variant == "form":
            y = pad
            row_h = 24.0
            idx = 0
            while y + row_h <= h - pad and idx < 5:
                lbl_w = min(110.0, iw * 0.30)
                p.drawRoundedRect(QRectF(pad, y + 5.0, lbl_w, 12.0), 4.0, 4.0)
                p.drawRoundedRect(QRectF(pad + lbl_w + 12.0, y, max(24.0, iw - lbl_w - 12.0), row_h), 4.0, 4.0)
                y += row_h + 10.0
                idx += 1
        else:
            # "card" or "text"
            if h < 64:
                line_h = max(8.0, min(14.0, h * 0.28))
                y = (h - (line_h * 2 + 6.0)) / 2.0 if h >= 34 else (h - line_h) / 2.0
                p.drawRoundedRect(QRectF(pad, max(4.0, y), iw * 0.78, line_h), 4.0, 4.0)
                if h >= 34:
                    p.drawRoundedRect(QRectF(pad, y + line_h + 6.0, iw * 0.52, line_h), 4.0, 4.0)
            else:
                p.drawRoundedRect(QRectF(pad, pad, iw * 0.45, 16.0), 4.0, 4.0)
                y = pad + 26.0
                widths = (0.94, 0.86, 0.90, 0.68, 0.80)
                idx = 0
                while y + 12.0 <= h - pad and idx < 6:
                    p.drawRoundedRect(QRectF(pad, y, iw * widths[idx % len(widths)], 12.0), 4.0, 4.0)
                    y += 20.0
                    idx += 1

        p.end()


def skeleton_handoff(target: QWidget, variant: str = "card", auto_start: bool = False) -> SkeletonOverlay:
    """Create (or reuse) a SkeletonOverlay attached to `target`."""
    existing = getattr(target, "_skeleton_overlay", None)
    if existing is not None and not sip.isdeleted(existing):
        existing.variant = variant
        if auto_start:
            existing.start()
        return existing
    overlay = SkeletonOverlay(target, variant=variant)
    target._skeleton_overlay = overlay
    if auto_start:
        overlay.start()
    return overlay


# ---------------------------------------------------------------------------
# 5. Button to Progress (ProgressButton + attach_progress_button)
# ---------------------------------------------------------------------------

class _ProgressButtonOverlay(QWidget):
    def __init__(self, button: QPushButton):
        super().__init__(button)
        self.morph = 0.0
        self.progress = 0.0
        self.indeterminate = True
        self.sweep = 0.0
        self.status_text = ""
        self.finished_state: str | None = None  # None | "success" | "error"
        self.active = False

        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        _register_overlay(self)
        self.setGeometry(button.rect())
        self.hide()

    def paintEvent(self, _event) -> None:
        btn = _live_parent(self, QPushButton)
        if btn is None or (not self.active and self.morph <= 0.001):
            return
        c = _colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w, h = float(self.width()), float(self.height())
        if w <= 4 or h <= 4:
            p.end()
            return

        m = max(0.0, min(1.0, self.morph))
        base_r = float(_sizes().get("border_radius", 3))
        target_h = min(h, max(16.0, h * 0.72))
        cur_h = h + (target_h - h) * m
        y = (h - cur_h) / 2.0
        x_inset = 2.0 * m
        track_rect = QRectF(x_inset, y, max(8.0, w - 2.0 * x_inset), cur_h)
        radius = base_r + ((cur_h / 2.0) - base_r) * m

        clip = QPainterPath()
        clip.addRoundedRect(track_rect, radius, radius)

        track_bg = _lerp_color(QColor(c.get("accent_bg", c["accent"])), QColor(c["bg_input"]), m)
        border_col = QColor(c.get("accent_border", c["border"]))
        p.setPen(QPen(border_col, 1.0))
        p.setBrush(track_bg)
        p.drawPath(clip)

        p.save()
        p.setClipPath(clip)

        if self.finished_state == "success":
            fill_col = QColor(c.get("success_fill", "#16A34A"))
        elif self.finished_state == "error":
            fill_col = QColor(c.get("danger_fill", "#D93025"))
        else:
            fill_col = QColor(c.get("toggle_track_on", c["accent"]))

        if self.indeterminate and self.finished_state is None:
            bar_w = max(24.0, track_rect.width() * 0.34)
            span = track_rect.width() + bar_w
            bx = track_rect.left() - bar_w + self.sweep * span
            comet = QRectF(bx, track_rect.top(), bar_w, track_rect.height())
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill_col)
            p.drawRoundedRect(comet, radius, radius)
        else:
            frac = 1.0 if self.finished_state is not None else max(0.0, min(1.0, self.progress))
            fill_rect = QRectF(track_rect.left(), track_rect.top(), track_rect.width() * frac, track_rect.height())
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill_col)
            p.drawRect(fill_rect)

        label = self.status_text
        if self.finished_state == "success" and not label:
            label = "Done"
        elif self.finished_state == "error" and not label:
            label = "Failed"

        if label and m > 0.25:
            font = QFont(btn.font())
            font.setBold(True)
            font.setPointSize(max(7, font.pointSize() - 1))
            p.setFont(font)
            p.setOpacity(min(1.0, (m - 0.25) / 0.5))

            # Draw text in primary over track, and white over filled chunk
            p.setPen(QColor(c["text_primary"]))
            p.drawText(track_rect, Qt.AlignmentFlag.AlignCenter, label)

            if self.finished_state is not None or not self.indeterminate:
                frac = 1.0 if self.finished_state is not None else max(0.0, min(1.0, self.progress))
                filled_clip = QRectF(track_rect.left(), track_rect.top(), track_rect.width() * frac, track_rect.height())
                p.setClipRect(filled_clip, Qt.ClipOperation.IntersectClip)
                fill_txt = QColor("#FFFFFF") if self.finished_state is not None else QColor(c["text_on_accent"])
                p.setPen(fill_txt)
                p.drawText(track_rect, Qt.AlignmentFlag.AlignCenter, label)

        p.restore()
        p.end()


class ProgressButtonController(QObject):
    """Controls button -> progress capsule -> finished -> button morphing."""

    def __init__(self, button: QPushButton):
        super().__init__(button)
        self._overlay = _ProgressButtonOverlay(button)
        self._was_enabled = button.isEnabled()
        self._active = False
        self._restore_enabled = True

        self._morph_anim = QVariantAnimation(self)
        self._morph_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._morph_anim.valueChanged.connect(self._on_morph)
        self._morph_anim.finished.connect(self._on_morph_finished)

        self._prog_anim = QVariantAnimation(self)
        self._prog_anim.setDuration(120)
        self._prog_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._prog_anim.valueChanged.connect(self._on_prog)

        self._sweep_anim = QVariantAnimation(self)
        self._sweep_anim.setDuration(1100)
        self._sweep_anim.setStartValue(0.0)
        self._sweep_anim.setEndValue(1.0)
        self._sweep_anim.setLoopCount(-1)
        self._sweep_anim.valueChanged.connect(self._on_sweep)

        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._begin_morph_back)

        button.installEventFilter(self)

    def _on_morph(self, val) -> None:
        if not sip.isdeleted(self._overlay):
            self._overlay.morph = float(val)
            self._overlay.update()

    def _on_prog(self, val) -> None:
        if not sip.isdeleted(self._overlay):
            self._overlay.progress = float(val)
            self._overlay.update()

    def _on_sweep(self, val) -> None:
        if not sip.isdeleted(self._overlay):
            self._overlay.sweep = float(val)
            self._overlay.update()

    def _on_morph_finished(self) -> None:
        if not self._active and not sip.isdeleted(self._overlay) and self._overlay.morph <= 0.01:
            self._finish_cleanup()

    def _finish_cleanup(self) -> None:
        self._sweep_anim.stop()
        self._prog_anim.stop()
        self._morph_anim.stop()
        self._hold_timer.stop()
        if not sip.isdeleted(self._overlay):
            self._overlay.active = False
            self._overlay.morph = 0.0
            self._overlay.finished_state = None
            self._overlay.hide()
        btn = _live_parent(self, QPushButton)
        if btn is not None:
            btn.setProperty("progressMorph", False)
            _repolish(btn)
            btn.setEnabled(self._restore_enabled)

    def _begin_morph_back(self) -> None:
        btn = _live_parent(self, QPushButton)
        if (
            not _ANIMATIONS_ENABLED
            or btn is None
            or not btn.isVisible()
        ):
            self._finish_cleanup()
            return
        self._morph_anim.stop()
        self._morph_anim.setDuration(240)
        self._morph_anim.setStartValue(self._overlay.morph)
        self._morph_anim.setEndValue(0.0)
        self._morph_anim.start()

    def is_active(self) -> bool:
        return self._active

    def start_progress(self, indeterminate: bool = True, text: str = "") -> None:
        btn = _live_parent(self, QPushButton)
        if btn is None or sip.isdeleted(self._overlay):
            return
        self._hold_timer.stop()
        if not self._active:
            self._was_enabled = btn.isEnabled()
        self._restore_enabled = True
        self._active = True

        btn.setProperty("progressMorph", True)
        _repolish(btn)
        btn.setEnabled(False)

        self._overlay.setGeometry(btn.rect())
        self._overlay.active = True
        self._overlay.indeterminate = bool(indeterminate)
        self._overlay.progress = 0.0
        self._overlay.finished_state = None
        self._overlay.status_text = str(text)
        self._overlay.show()
        self._overlay.raise_()

        if _ANIMATIONS_ENABLED and btn.isVisible():
            self._morph_anim.stop()
            self._morph_anim.setDuration(220)
            self._morph_anim.setStartValue(self._overlay.morph)
            self._morph_anim.setEndValue(1.0)
            self._morph_anim.start()
            if indeterminate:
                if self._sweep_anim.state() != QVariantAnimation.State.Running:
                    self._sweep_anim.start()
            else:
                self._sweep_anim.stop()
        else:
            self._morph_anim.stop()
            self._overlay.morph = 1.0
            self._overlay.sweep = 0.35
            self._sweep_anim.stop()
            self._overlay.update()

    def set_progress(self, percent: float, text: str | None = None) -> None:
        if sip.isdeleted(self._overlay):
            return
        if not self._active:
            self.start_progress(indeterminate=False, text=text or "")
        self._overlay.indeterminate = False
        self._sweep_anim.stop()
        frac = max(0.0, min(1.0, float(percent) / 100.0))
        if text is not None:
            self._overlay.status_text = str(text)
        btn = _live_parent(self, QPushButton)
        if _ANIMATIONS_ENABLED and btn is not None and btn.isVisible():
            self._prog_anim.stop()
            self._prog_anim.setStartValue(self._overlay.progress)
            self._prog_anim.setEndValue(frac)
            self._prog_anim.start()
        else:
            self._prog_anim.stop()
            self._overlay.progress = frac
            self._overlay.update()

    def finish_progress(self, success: bool = True, done_text: str = "", hold_ms: int = 380) -> None:
        btn = _live_parent(self, QPushButton)
        self._active = False
        self._sweep_anim.stop()
        if btn is None or sip.isdeleted(self._overlay):
            return
        self._restore_enabled = True
        self._overlay.indeterminate = False
        self._overlay.progress = 1.0
        self._overlay.finished_state = "success" if success else "error"
        if done_text:
            self._overlay.status_text = str(done_text)
        self._overlay.update()

        if not _ANIMATIONS_ENABLED or not btn.isVisible() or hold_ms <= 0:
            self._finish_cleanup()
            return
        self._hold_timer.start(max(40, int(hold_ms)))

    def reset_progress(self) -> None:
        self._active = False
        self._restore_enabled = self._was_enabled if hasattr(self, "_was_enabled") else True
        self._finish_cleanup()

    def eventFilter(self, obj, event):
        btn = _live_parent(self, QPushButton)
        if btn is None or sip.isdeleted(self._overlay):
            return False
        t = event.type()
        if t in (QEvent.Type.Resize, QEvent.Type.Show):
            self._overlay.setGeometry(btn.rect())
            if self._overlay.isVisible():
                self._overlay.raise_()
        elif t == QEvent.Type.Hide:
            self._sweep_anim.stop()
        return False


def attach_progress_button(button: QPushButton) -> ProgressButtonController | None:
    """Attach a ProgressButtonController to an existing QPushButton (idempotent)."""
    if button is None or sip.isdeleted(button):
        return None
    ctrl = getattr(button, "_progress_ctrl", None)
    if ctrl is not None and not sip.isdeleted(ctrl):
        return ctrl
    ctrl = ProgressButtonController(button)
    button._progress_ctrl = ctrl
    return ctrl


class ProgressButton(QPushButton):
    """QPushButton that can morph into an inline progress bar and back."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._progress_ctrl = attach_progress_button(self)

    def start_progress(self, indeterminate: bool = True, text: str = "") -> None:
        self._progress_ctrl.start_progress(indeterminate=indeterminate, text=text)

    def set_progress(self, percent: float, text: str | None = None) -> None:
        self._progress_ctrl.set_progress(percent, text=text)

    def finish_progress(self, success: bool = True, done_text: str = "", hold_ms: int = 380) -> None:
        self._progress_ctrl.finish_progress(success=success, done_text=done_text, hold_ms=hold_ms)

    def reset_progress(self) -> None:
        self._progress_ctrl.reset_progress()


# ---------------------------------------------------------------------------
# 6. Origin-Aware Menu (compute_menu_origin_rect + automatic on QMenu)
# ---------------------------------------------------------------------------

def compute_menu_origin_rect(
    final_rect: QRect,
    anchor: QPoint | QRect | None,
    is_submenu: bool = False,
    parent_rect: QRect | None = None,
) -> tuple[str, QRect]:
    """Compute (origin_name, start_rect) for a QMenu opening near `anchor`."""
    w = max(1, final_rect.width())
    h = max(1, final_rect.height())
    start_w = max(28, min(w, round(w * 0.42)))
    start_h = max(22, min(h, round(h * 0.25)))

    if is_submenu and parent_rect is not None and parent_rect.isValid():
        if final_rect.left() >= parent_rect.center().x():
            origin = "left"
            sx = final_rect.left()
        else:
            origin = "right"
            sx = final_rect.right() - start_w + 1
        sy = final_rect.top()
        return origin, QRect(sx, sy, start_w, start_h)

    if isinstance(anchor, QRect) and anchor.isValid():
        pt = anchor.center()
    elif isinstance(anchor, QPoint):
        pt = anchor
    else:
        pt = final_rect.topLeft()

    horiz = "left" if abs(pt.x() - final_rect.left()) <= abs(pt.x() - final_rect.right()) else "right"
    vert = "top" if abs(pt.y() - final_rect.top()) <= abs(pt.y() - final_rect.bottom()) else "bottom"
    origin = f"{vert}-{horiz}"

    sx = final_rect.left() if horiz == "left" else (final_rect.right() - start_w + 1)
    sy = final_rect.top() if vert == "top" else (final_rect.bottom() - start_h + 1)
    return origin, QRect(sx, sy, start_w, start_h)


# ---------------------------------------------------------------------------
# 7. Search Expand (ExpandableSearchBar)
# ---------------------------------------------------------------------------

class _SearchIconButton(QToolButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)
        self.setToolTip("Search (Ctrl+F)")
        self._active = False

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def paintEvent(self, _event) -> None:
        c = _colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(c["accent"] if self._active else c["text_secondary"])
        if self.underMouse() and not self._active:
            col = QColor(c["text_primary"])
        p.setPen(QPen(col, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        cx, cy = self.width() * 0.44, self.height() * 0.44
        r = 4.6
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.drawLine(QPointF(cx + r * 0.72, cy + r * 0.72), QPointF(cx + 8.0, cy + 8.0))
        p.end()


class _InnerSearchLineEdit(QLineEdit):
    escapePressed = pyqtSignal()
    focusLost = pyqtSignal()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.escapePressed.emit()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.focusLost.emit()


class ExpandableSearchBar(QWidget):
    """Compact icon pill that smoothly expands into a full search input."""

    textChanged = pyqtSignal(str)
    returnPressed = pyqtSignal()
    expandedChanged = pyqtSignal(bool)

    COLLAPSED_W = 30
    PILL_H = 30

    def __init__(
        self,
        placeholder: str = "Search...",
        header_text: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._header_text = str(header_text or "")
        self._expanded = False
        self._expand_progress = 0.0

        self.setFixedHeight(self.PILL_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(self.COLLAPSED_W)
        _register_overlay(self)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 4, 2)
        lay.setSpacing(4)

        self._spacer_btn = _SearchIconButton(self)
        self._spacer_btn.clicked.connect(self._on_icon_clicked)

        self.line_edit = _InnerSearchLineEdit(self)
        self.line_edit.setPlaceholderText(placeholder)
        self.line_edit.setClearButtonEnabled(True)
        self.line_edit.setFrame(False)
        self.line_edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; padding: 1px 2px; min-height: 0px; }"
        )
        self.line_edit.hide()
        self.line_edit.textChanged.connect(self._on_text_changed)
        self.line_edit.returnPressed.connect(self.returnPressed.emit)
        self.line_edit.escapePressed.connect(self._on_escape)
        self.line_edit.focusLost.connect(self._on_focus_lost)

        lay.addStretch(1)
        lay.addWidget(self._spacer_btn)
        lay.addWidget(self.line_edit)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.valueChanged.connect(self._on_anim_value)
        self._anim.finished.connect(self._on_anim_finished)

        self._update_child_layout()

    def _on_icon_clicked(self) -> None:
        if not self._expanded:
            self.expand()
        else:
            self.line_edit.setFocus()

    def _on_text_changed(self, text: str) -> None:
        if text and not self._expanded:
            self.expand(focus=False)
        self._spacer_btn.set_active(bool(text) or self._expanded)
        self.textChanged.emit(text)
        self.update()

    def _on_escape(self) -> None:
        if self.line_edit.text():
            self.line_edit.clear()
        self.collapse()

    def _on_focus_lost(self) -> None:
        if not self.line_edit.text() and not self._spacer_btn.underMouse():
            self.collapse()

    def _on_anim_value(self, value) -> None:
        self._expand_progress = float(value)
        self._update_child_layout()
        self.update()

    def _on_anim_finished(self) -> None:
        if not self._expanded and not self.line_edit.text():
            self.line_edit.hide()
        self._update_child_layout()
        self.update()

    def _pill_rect(self) -> QRectF:
        w = max(float(self.COLLAPSED_W), float(self.width()))
        pw = self.COLLAPSED_W + (w - self.COLLAPSED_W) * max(0.0, min(1.0, self._expand_progress))
        return QRectF(w - pw + 0.5, 0.5, pw - 1.0, float(self.height()) - 1.0)

    def _update_child_layout(self) -> None:
        pr = self._pill_rect()
        btn_x = round(pr.left() + 2.0)
        btn_y = max(0, (self.height() - self._spacer_btn.height()) // 2)
        self._spacer_btn.move(btn_x, btn_y)
        edit_x = btn_x + self._spacer_btn.width() + 2
        edit_w = max(0, int(pr.right() - 4.0) - edit_x)
        if self._expanded or self._expand_progress > 0.12:
            self.line_edit.setGeometry(edit_x, 2, edit_w, max(18, self.height() - 4))
            if edit_w > 12:
                self.line_edit.show()
        else:
            self.line_edit.hide()

    def isExpanded(self) -> bool:
        return self._expanded

    def expand(self, focus: bool = True) -> None:
        was = self._expanded
        self._expanded = True
        self._spacer_btn.set_active(True)
        self.line_edit.show()
        if _ANIMATIONS_ENABLED and self.isVisible():
            self._anim.stop()
            self._anim.setDuration(220)
            self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._anim.setStartValue(self._expand_progress)
            self._anim.setEndValue(1.0)
            self._anim.start()
        else:
            self._anim.stop()
            self._expand_progress = 1.0
            self._update_child_layout()
            self.update()
        if focus:
            self.line_edit.setFocus()
        if not was:
            self.expandedChanged.emit(True)

    def collapse(self) -> None:
        if self.line_edit.text():
            return
        was = self._expanded
        self._expanded = False
        self._spacer_btn.set_active(False)
        if _ANIMATIONS_ENABLED and self.isVisible():
            self._anim.stop()
            self._anim.setDuration(200)
            self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
            self._anim.setStartValue(self._expand_progress)
            self._anim.setEndValue(0.0)
            self._anim.start()
        else:
            self._anim.stop()
            self._expand_progress = 0.0
            self.line_edit.hide()
            self._update_child_layout()
            self.update()
        if was:
            self.expandedChanged.emit(False)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._expanded:
            self.expand()
            event.accept()
            return
        super().mousePressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_child_layout()

    def paintEvent(self, _event) -> None:
        c = _colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pr = self._pill_rect()
        if self._header_text and self._expand_progress < 0.92:
            avail_w = max(0.0, pr.left() - 8.0)
            if avail_w > 16.0:
                p.save()
                p.setOpacity(max(0.0, 1.0 - self._expand_progress * 1.4))
                hdr_col = QColor(c["text_secondary"])
                p.setPen(hdr_col)
                f = QFont(self.font())
                f.setBold(True)
                p.setFont(f)
                p.drawText(
                    QRectF(2.0, 0.0, avail_w, float(self.height())),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    self._header_text,
                )
                p.restore()

        focused = self.line_edit.hasFocus() or bool(self.line_edit.text())
        bg = QColor(c.get("bg_input_solid", c["bg_input"]) if self._expand_progress > 0.1 else c["bg_btn"])
        border = QColor(c["border_focus"] if focused else c.get("border_input", c["border"]))
        radius = min(14.0, pr.height() / 2.0)

        p.setPen(QPen(border, 1.2 if focused else 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(pr, radius, radius)
        p.end()

    # --- QLineEdit-compatible facade ---
    def text(self) -> str:
        return self.line_edit.text()

    def setText(self, text: str) -> None:
        if text and not self._expanded:
            self.expand(focus=False)
        self.line_edit.setText(text)
        if not text and not self.line_edit.hasFocus():
            self.collapse()

    def clear(self) -> None:
        self.line_edit.clear()
        if not self.line_edit.hasFocus():
            self.collapse()

    def setPlaceholderText(self, text: str) -> None:
        self.line_edit.setPlaceholderText(text)

    def placeholderText(self) -> str:
        return self.line_edit.placeholderText()

    def setClearButtonEnabled(self, enabled: bool) -> None:
        self.line_edit.setClearButtonEnabled(enabled)

    def isClearButtonEnabled(self) -> bool:
        return self.line_edit.isClearButtonEnabled()

    def setHeaderText(self, text: str) -> None:
        self._header_text = str(text or "")
        self.update()

    def headerText(self) -> str:
        return self._header_text

    def setFocus(self, reason=Qt.FocusReason.OtherFocusReason) -> None:
        if not self._expanded:
            self.expand(focus=True)
        else:
            self.line_edit.setFocus(reason)

    def selectAll(self) -> None:
        self.line_edit.selectAll()


# ---------------------------------------------------------------------------
# Global SpinBox Formatting & Adaptive Step Patches
# ---------------------------------------------------------------------------

_SPINBOX_PATCHED = False
_measuring_spinbox_hint = False
_orig_double_text_from_value = None
_orig_double_size_hint = None
_orig_double_min_size_hint = None
_orig_double_set_single_step = None
_orig_double_set_step_type = None


def _widget_ptr(widget) -> int | None:
    if widget is None or sip.isdeleted(widget):
        return None
    try:
        return int(sip.unwrapinstance(widget))
    except Exception:
        return None


def install_spinbox_patches() -> None:
    """Idempotent. Strip trailing decimal zeros on QDoubleSpinBox while preserving
    exact sizeHint/minimumSizeHint and tracking explicit setSingleStep calls."""
    global _SPINBOX_PATCHED
    global _orig_double_text_from_value, _orig_double_size_hint, _orig_double_min_size_hint
    global _orig_double_set_single_step, _orig_double_set_step_type
    if _SPINBOX_PATCHED:
        return
    _SPINBOX_PATCHED = True

    _orig_double_text_from_value = QDoubleSpinBox.textFromValue
    _orig_double_size_hint = QDoubleSpinBox.sizeHint
    _orig_double_min_size_hint = QDoubleSpinBox.minimumSizeHint
    _orig_double_set_single_step = QDoubleSpinBox.setSingleStep
    _orig_double_set_step_type = QDoubleSpinBox.setStepType

    def _clean_text_from_value(self: QDoubleSpinBox, value: float) -> str:
        s = _orig_double_text_from_value(self, value)
        if (
            _measuring_spinbox_hint
            or self.property("keep_trailing_zeros") is True
            or self.decimals() <= 0
        ):
            return s
        if "e" in s or "E" in s:
            return s
        dec = self.locale().decimalPoint() or "."
        if dec and dec in s:
            s = s.rstrip("0")
            if s.endswith(dec):
                s = s[:-len(dec)]
        if s in ("", "-0", "+0"):
            return "0"
        return s

    def _patched_size_hint(self: QDoubleSpinBox):
        global _measuring_spinbox_hint
        prev = _measuring_spinbox_hint
        _measuring_spinbox_hint = True
        try:
            return _orig_double_size_hint(self)
        finally:
            _measuring_spinbox_hint = prev

    def _patched_min_size_hint(self: QDoubleSpinBox):
        global _measuring_spinbox_hint
        prev = _measuring_spinbox_hint
        _measuring_spinbox_hint = True
        try:
            return _orig_double_min_size_hint(self)
        finally:
            _measuring_spinbox_hint = prev

    def _patched_set_single_step(self: QDoubleSpinBox, val: float) -> None:
        self.setProperty("_explicit_single_step", True)
        if (
            self.stepType() == QAbstractSpinBox.StepType.AdaptiveDecimalStepType
            and not self.property("_explicit_step_type")
        ):
            _orig_double_set_step_type(self, QAbstractSpinBox.StepType.DefaultStepType)
        _orig_double_set_single_step(self, val)

    def _patched_set_step_type(
        self: QDoubleSpinBox, step_type: QAbstractSpinBox.StepType
    ) -> None:
        self.setProperty("_explicit_step_type", True)
        _orig_double_set_step_type(self, step_type)

    QDoubleSpinBox.textFromValue = _clean_text_from_value
    QDoubleSpinBox.sizeHint = _patched_size_hint
    QDoubleSpinBox.minimumSizeHint = _patched_min_size_hint
    QDoubleSpinBox.setSingleStep = _patched_set_single_step
    QDoubleSpinBox.setStepType = _patched_set_step_type


def _ensure_adaptive_spinbox_step(spin: QDoubleSpinBox) -> None:
    if (
        not spin.property("_explicit_single_step")
        and not spin.property("_explicit_step_type")
        and spin.property("adaptive_step") is not False
        and spin.stepType() == QAbstractSpinBox.StepType.DefaultStepType
    ):
        setter = _orig_double_set_step_type or QDoubleSpinBox.setStepType
        setter(spin, QAbstractSpinBox.StepType.AdaptiveDecimalStepType)


# ---------------------------------------------------------------------------
# App-wide Interaction Manager
# ---------------------------------------------------------------------------

class _InteractionManager(QObject):
    """App-wide event filter wiring Toggle Squash, Hold to Confirm,
    Tab Pill Glide, Origin-Aware Menus, Wheel Guard, and Click-to-Select-All."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_press_rect: QRect | None = None
        self._last_press_pos: QPoint | None = None
        self._last_press_time: float = 0.0
        self._controllers: dict[int, QObject] = {}
        self._forwarding_wheel: bool = False
        self._armed_select_ptr: int | None = None
        self._release_select_ptr: int | None = None

    def _retain(self, widget: QWidget, ctrl: QObject) -> None:
        try:
            key = int(sip.unwrapinstance(widget))
        except Exception:
            return
        self._controllers[key] = ctrl
        if len(self._controllers) > 128:
            dead = [k for k, v in self._controllers.items() if sip.isdeleted(v)]
            for k in dead:
                self._controllers.pop(k, None)

    def _record_press(self, obj: QObject, event) -> None:
        if not isinstance(obj, QWidget):
            return
        self._last_press_time = time.monotonic()
        try:
            gpos = event.globalPosition().toPoint()
        except Exception:
            gpos = QCursor.pos()
        self._last_press_pos = gpos
        if isinstance(obj, (QAbstractButton, QMenuBar)):
            tl = obj.mapToGlobal(QPoint(0, 0))
            self._last_press_rect = QRect(tl, obj.size())
        else:
            self._last_press_rect = None

    def _animate_menu_show(self, menu: QMenu) -> None:
        if menu.property("origin_menu") is False or not _ANIMATIONS_ENABLED:
            return
        final_rect = menu.geometry()
        if not final_rect.isValid() or final_rect.width() <= 0 or final_rect.height() <= 0:
            return

        parent = menu.parentWidget()
        is_sub = isinstance(parent, QMenu)
        parent_rect = parent.geometry() if is_sub else None

        anchor: QPoint | QRect | None = None
        if not is_sub and (time.monotonic() - self._last_press_time) < 0.6:
            anchor = self._last_press_rect or self._last_press_pos
        if anchor is None and not is_sub:
            anchor = QCursor.pos()

        _origin, start_rect = compute_menu_origin_rect(
            final_rect, anchor, is_submenu=is_sub, parent_rect=parent_rect
        )

        old = getattr(menu, "_origin_anim_group", None)
        if old is not None and not sip.isdeleted(old):
            old.stop()

        menu.setProperty("_origin_final_rect", final_rect)
        menu.setGeometry(start_rect)
        menu.setWindowOpacity(0.0)

        group = QParallelAnimationGroup(menu)
        geo = QVariantAnimation(group)
        geo.setDuration(160)
        geo.setEasingCurve(QEasingCurve.Type.OutCubic)
        geo.setStartValue(start_rect)
        geo.setEndValue(final_rect)
        geo.valueChanged.connect(lambda r, m=menu: m.setGeometry(r) if not sip.isdeleted(m) else None)

        op = QVariantAnimation(group)
        op.setDuration(125)
        op.setEasingCurve(QEasingCurve.Type.OutQuad)
        op.setStartValue(0.0)
        op.setEndValue(1.0)
        op.valueChanged.connect(lambda v, m=menu: m.setWindowOpacity(float(v)) if not sip.isdeleted(m) else None)

        group.addAnimation(geo)
        group.addAnimation(op)
        menu._origin_anim_group = group
        group.start()

    @staticmethod
    def _cleanup_menu_hide(menu: QMenu) -> None:
        grp = getattr(menu, "_origin_anim_group", None)
        if grp is not None and not sip.isdeleted(grp):
            grp.stop()
        menu.setWindowOpacity(1.0)

    @staticmethod
    def _resolve_wheel_control(obj: QWidget) -> QWidget | None:
        if isinstance(obj, QLineEdit):
            p = obj.parentWidget()
            if isinstance(p, (QAbstractSpinBox, QComboBox)):
                return p
            return None
        if isinstance(obj, QComboBox):
            return None if obj.view().isVisible() else obj
        if isinstance(obj, QAbstractSpinBox):
            return obj
        if isinstance(obj, QAbstractSlider) and not isinstance(obj, QScrollBar):
            return obj
        if isinstance(obj, QTabBar):
            return obj
        return None

    def _handle_wheel(self, obj: QObject, event) -> bool:
        if self._forwarding_wheel or not isinstance(obj, QWidget):
            return False
        popup = QApplication.activePopupWidget()
        if popup is not None and (obj is popup or popup.isAncestorOf(obj)):
            return False
        ctrl = self._resolve_wheel_control(obj)
        if ctrl is None:
            return False
        if ctrl.property("allow_wheel") is True or obj.property("allow_wheel") is True:
            return False

        areas: list[QAbstractScrollArea] = []
        p = ctrl.parentWidget()
        while p is not None:
            if isinstance(p, QAbstractScrollArea):
                areas.append(p)
            if p.isWindow():
                break
            p = p.parentWidget()

        if areas:
            px_y = event.pixelDelta().y()
            px_x = event.pixelDelta().x()
            ang_y = event.angleDelta().y()
            ang_x = event.angleDelta().x()
            horiz = px_y == 0 and ang_y == 0 and (px_x != 0 or ang_x != 0)
            chosen = None
            for area in areas:
                bar = area.horizontalScrollBar() if horiz else area.verticalScrollBar()
                if bar is not None and bar.isEnabled() and bar.maximum() > 0:
                    chosen = bar
                    break
            if chosen is None:
                chosen = areas[0].horizontalScrollBar() if horiz else areas[0].verticalScrollBar()
            if chosen is not None:
                px = px_x if horiz else px_y
                if px:
                    chosen.setValue(chosen.value() - px)
                else:
                    self._forwarding_wheel = True
                    try:
                        QApplication.sendEvent(chosen, event)
                    finally:
                        self._forwarding_wheel = False
        event.accept()
        return True

    @staticmethod
    def _deferred_select_all(le: QLineEdit) -> None:
        if le is None or sip.isdeleted(le) or le.hasSelectedText():
            return
        p = le.parentWidget()
        if isinstance(p, QAbstractSpinBox) and not sip.isdeleted(p):
            if p.hasFocus() or le.hasFocus():
                p.selectAll()
        elif le.hasFocus():
            le.selectAll()

    def eventFilter(self, obj, event):
        try:
            t = event.type()
            if t == QEvent.Type.Wheel:
                if self._handle_wheel(obj, event):
                    return True
            elif t in (QEvent.Type.Polish, QEvent.Type.Show):
                if isinstance(obj, QCheckBox):
                    _ensure_toggle_squash(obj)
                elif isinstance(obj, QPushButton):
                    _ensure_hold_confirm(obj)
                elif isinstance(obj, QTabBar):
                    _ensure_tab_glide(obj)
                elif isinstance(obj, QDoubleSpinBox):
                    _ensure_adaptive_spinbox_step(obj)
                if t == QEvent.Type.Show and isinstance(obj, QMenu):
                    self._animate_menu_show(obj)
            elif t == QEvent.Type.Hide:
                if isinstance(obj, QMenu):
                    self._cleanup_menu_hide(obj)
            elif t == QEvent.Type.DeferredDelete:
                if isinstance(obj, QWidget):
                    try:
                        self._controllers.pop(int(sip.unwrapinstance(obj)), None)
                    except Exception:
                        pass
            elif t == QEvent.Type.FocusIn:
                if isinstance(obj, QWidget) and event.reason() == Qt.FocusReason.MouseFocusReason:
                    le = None
                    if isinstance(obj, QAbstractSpinBox):
                        if not obj.isReadOnly() and obj.property("select_on_focus") is not False:
                            le = obj.lineEdit()
                    elif isinstance(obj, QLineEdit):
                        p = obj.parentWidget()
                        if isinstance(p, QAbstractSpinBox):
                            if not p.isReadOnly() and p.property("select_on_focus") is not False:
                                le = obj
                        elif (
                            not obj.isReadOnly()
                            and obj.echoMode() == QLineEdit.EchoMode.Normal
                            and obj.property("select_on_focus") is not False
                        ):
                            le = obj
                    self._armed_select_ptr = _widget_ptr(le)
                    self._release_select_ptr = None
            elif t == QEvent.Type.MouseButtonPress:
                self._record_press(obj, event)
                if isinstance(obj, QWidget) and event.button() == Qt.MouseButton.LeftButton:
                    armed = self._armed_select_ptr
                    self._armed_select_ptr = None
                    if isinstance(obj, QLineEdit) and armed is not None and _widget_ptr(obj) == armed:
                        self._release_select_ptr = armed
                    else:
                        self._release_select_ptr = None
            elif t == QEvent.Type.MouseButtonDblClick:
                if isinstance(obj, QWidget):
                    self._armed_select_ptr = None
                    self._release_select_ptr = None
            elif t == QEvent.Type.MouseButtonRelease:
                if isinstance(obj, QWidget) and event.button() == Qt.MouseButton.LeftButton:
                    rel = self._release_select_ptr
                    self._release_select_ptr = None
                    if (
                        isinstance(obj, QLineEdit)
                        and rel is not None
                        and _widget_ptr(obj) == rel
                        and not obj.hasSelectedText()
                    ):
                        QTimer.singleShot(0, lambda le=obj: self._deferred_select_all(le))
        except Exception:
            pass
        return False


def install(app: QApplication) -> None:
    """Idempotent. Installs the app-wide micro-interaction manager."""
    global _manager
    install_spinbox_patches()
    if app is None:
        return
    if _manager is not None and not sip.isdeleted(_manager):
        return
    _manager = _InteractionManager(app)
    app.installEventFilter(_manager)


install_spinbox_patches()
