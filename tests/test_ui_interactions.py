"""Offscreen tests for OpenCivil's 7 cohesive UI micro-interactions."""

import os
import time
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QLocale, QPoint, QPointF, QPropertyAnimation, QRect, Qt, QTimer
from PyQt6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui.interactions import (
    ExpandableSearchBar,
    ProgressButton,
    SkeletonOverlay,
    SquashToggle,
    _HoldToConfirmOverlay,
    _TabPillOverlay,
    _ToggleSquashOverlay,
    animations_enabled,
    attach_hold_to_confirm,
    attach_progress_button,
    compute_menu_origin_rect,
    set_animations_enabled,
)
from app.ui.theme import apply_dialog_style, set_theme


def _pump(ms: int) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


class UiInteractionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        set_theme("Light", cls.app)
        set_animations_enabled(True)

    def tearDown(self):
        set_animations_enabled(True)
        set_theme("Light", self.app)

    def _dialog(self) -> QDialog:
        dlg = QDialog()
        apply_dialog_style(dlg)
        dlg.resize(360, 260)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg

    # 1. Toggle Squash
    def test_toggle_squash_auto_installs_and_opts_out(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        cb_auto = QCheckBox("Auto toggle")
        cb_custom = SquashToggle("Explicit toggle")
        cb_optout = QCheckBox("Legacy box")
        cb_optout.setProperty("toggle_squash", False)
        lay.addWidget(cb_auto)
        lay.addWidget(cb_custom)
        lay.addWidget(cb_optout)

        dlg.show()
        self.app.processEvents()

        self.assertTrue(cb_auto.property("toggleSquash"))
        self.assertTrue(cb_custom.property("toggleSquash"))
        self.assertIsNone(cb_optout.property("toggleSquash"))

        overlays = cb_auto.findChildren(_ToggleSquashOverlay)
        self.assertEqual(len(overlays), 1)
        ov = overlays[0]
        self.assertAlmostEqual(ov._progress, 0.0, places=2)

        cb_auto.setChecked(True)
        _pump(320)
        self.assertAlmostEqual(ov._progress, 1.0, places=2)

        # Press squash triggers and releases cleanly
        QTest.mousePress(cb_auto, Qt.MouseButton.LeftButton, pos=QPoint(10, cb_auto.height() // 2))
        _pump(50)
        self.assertGreater(ov._squash, 0.1)
        QTest.mouseRelease(cb_auto, Qt.MouseButton.LeftButton, pos=QPoint(10, cb_auto.height() // 2))
        _pump(300)
        self.assertAlmostEqual(ov._squash, 0.0, places=2)

        for mode in ("Light", "Dark"):
            set_theme(mode, self.app)
            apply_dialog_style(dlg)
            self.app.processEvents()
            self.assertFalse(dlg.grab().isNull())

    def test_toggle_squash_syncs_when_signals_blocked(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        cb = QCheckBox("Blocked toggle")
        lay.addWidget(cb)

        dlg.show()
        self.app.processEvents()

        overlays = cb.findChildren(_ToggleSquashOverlay)
        self.assertEqual(len(overlays), 1)
        ov = overlays[0]
        self.assertAlmostEqual(ov._progress, 0.0, places=2)

        def _wait_settled(target: float, timeout_ms: int = 600) -> None:
            deadline = time.monotonic() + timeout_ms / 1000.0
            while time.monotonic() < deadline:
                self.app.processEvents()
                if (
                    ov._prog_anim.state() == ov._prog_anim.State.Stopped
                    and abs(ov._progress - target) < 0.01
                ):
                    return
                time.sleep(0.01)
            self.app.processEvents()

        cb.blockSignals(True)
        cb.setChecked(True)
        cb.blockSignals(False)
        _wait_settled(1.0)
        self.assertAlmostEqual(ov._progress, 1.0, places=2)

        cb.blockSignals(True)
        cb.setChecked(False)
        cb.blockSignals(False)
        _wait_settled(0.0)
        self.assertAlmostEqual(ov._progress, 0.0, places=2)

    # 2. Hold to Confirm
    def test_hold_to_confirm_requires_hold_and_preserves_programmatic_click(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        btn_danger = QPushButton("Delete")
        btn_danger.setObjectName("danger")
        btn_optout = QPushButton("Instant Danger")
        btn_optout.setObjectName("danger")
        btn_optout.setProperty("hold_to_confirm", False)
        btn_custom = QPushButton("Stop")
        btn_custom.setProperty("hold_to_confirm", True)
        lay.addWidget(btn_danger)
        lay.addWidget(btn_optout)
        lay.addWidget(btn_custom)

        dlg.show()
        self.app.processEvents()

        attach_hold_to_confirm(btn_danger, duration_ms=160)
        attach_hold_to_confirm(btn_custom, duration_ms=160)

        danger_clicks = []
        optout_clicks = []
        custom_clicks = []
        btn_danger.clicked.connect(lambda: danger_clicks.append(1))
        btn_optout.clicked.connect(lambda: optout_clicks.append(1))
        btn_custom.clicked.connect(lambda: custom_clicks.append(1))

        # Programmatic click still fires immediately (critical for existing dialog tests)
        btn_danger.click()
        self.assertEqual(len(danger_clicks), 1)
        danger_clicks.clear()

        # Quick tap does NOT trigger danger button
        center = btn_danger.rect().center()
        QTest.mousePress(btn_danger, Qt.MouseButton.LeftButton, pos=center)
        _pump(35)
        QTest.mouseRelease(btn_danger, Qt.MouseButton.LeftButton, pos=center)
        _pump(200)
        self.assertEqual(len(danger_clicks), 0)

        # Dragging outside mid-hold cancels cleanly
        QTest.mousePress(btn_danger, Qt.MouseButton.LeftButton, pos=center)
        _pump(45)
        outside = QPoint(btn_danger.width() + 20, btn_danger.height() + 20)
        move_ev = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(outside),
            QPointF(btn_danger.mapToGlobal(outside)),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(btn_danger, move_ev)
        _pump(200)
        QTest.mouseRelease(btn_danger, Qt.MouseButton.LeftButton, pos=outside)
        self.assertEqual(len(danger_clicks), 0)

        # Full hold triggers once and release doesn't double-trigger
        QTest.mousePress(btn_danger, Qt.MouseButton.LeftButton, pos=center)
        _pump(220)
        QTest.mouseRelease(btn_danger, Qt.MouseButton.LeftButton, pos=center)
        _pump(40)
        self.assertEqual(len(danger_clicks), 1)

        # Opt-in custom button also requires hold
        QTest.mousePress(btn_custom, Qt.MouseButton.LeftButton, pos=btn_custom.rect().center())
        _pump(220)
        QTest.mouseRelease(btn_custom, Qt.MouseButton.LeftButton, pos=btn_custom.rect().center())
        self.assertEqual(len(custom_clicks), 1)

        # Opt-out danger button fires on quick tap
        QTest.mouseClick(btn_optout, Qt.MouseButton.LeftButton)
        self.assertEqual(len(optout_clicks), 1)
        self.assertTrue(btn_danger.findChildren(_HoldToConfirmOverlay))

    def test_hold_to_confirm_modal_dialog_animations_still_tick(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        btn = QPushButton("Delete")
        btn.setObjectName("danger")
        lay.addWidget(btn)

        dlg.show()
        self.app.processEvents()
        attach_hold_to_confirm(btn, duration_ms=140)

        recorded = []

        def _open_modal():
            child = QDialog(dlg)
            child.setWindowOpacity(0.0)
            anim = QPropertyAnimation(child, b"windowOpacity", child)
            anim.setDuration(60)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            child._anim = anim

            def _done():
                recorded.append(child.windowOpacity())
                child.accept()

            QTimer.singleShot(0, anim.start)
            QTimer.singleShot(140, _done)
            child.exec()

        btn.clicked.connect(_open_modal)
        center = btn.rect().center()
        QTest.mousePress(btn, Qt.MouseButton.LeftButton, pos=center)
        _pump(380)
        QTest.mouseRelease(btn, Qt.MouseButton.LeftButton, pos=center)

        self.assertEqual(len(recorded), 1)
        self.assertGreaterEqual(recorded[0], 0.9)

    # 3. Tab Pill Glide
    def test_tab_pill_glide_tracks_variable_tab_widths(self):
        dlg = self._dialog()
        dlg.resize(460, 260)
        lay = QVBoxLayout(dlg)
        tabs = QTabWidget()
        tabs.addTab(QWidget(), "A")
        tabs.addTab(QWidget(), "Medium Tab")
        tabs.addTab(QWidget(), "Very Long Tab Title")
        lay.addWidget(tabs)

        dlg.show()
        self.app.processEvents()

        bar = tabs.tabBar()
        self.assertTrue(bar.property("tabPillGlide"))
        overlays = bar.findChildren(_TabPillOverlay)
        self.assertEqual(len(overlays), 1)
        ov = overlays[0]

        tabs.setCurrentIndex(2)
        _pump(300)
        target_r = bar.tabRect(2)
        self.assertAlmostEqual(ov._pill_rect.center().x(), target_r.center().x(), delta=3.0)
        self.assertAlmostEqual(ov._pill_rect.width(), target_r.width() - 4.0, delta=3.0)

        for mode in ("Light", "Dark"):
            set_theme(mode, self.app)
            apply_dialog_style(dlg)
            self.app.processEvents()
            self.assertFalse(dlg.grab().isNull())

            img = bar.grab().toImage()
            pill = ov._pill_rect.toAlignedRect().intersected(img.rect())
            white_pixels = 0
            for x in range(pill.left() + 4, pill.right() - 4):
                for y in range(pill.top() + 3, pill.bottom() - 3):
                    px = img.pixelColor(x, y)
                    if px.red() > 220 and px.green() > 220 and px.blue() > 220:
                        white_pixels += 1
            self.assertGreater(white_pixels, 15, f"Expected crisp white label pixels on active pill in {mode}")

    # 4. Skeleton Handoff
    def test_skeleton_handoff_variants_resize_and_fade_out(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        target = QLabel("Loaded content")
        target.setMinimumSize(220, 140)
        lay.addWidget(target)
        dlg.show()
        self.app.processEvents()

        for variant in ("plot", "table", "list", "card", "text", "form"):
            sk = SkeletonOverlay(target, variant=variant)
            sk.start()
            self.app.processEvents()
            self.assertTrue(sk.is_active())
            self.assertTrue(sk.isVisible())
            self.assertEqual(sk.size(), target.size())
            self.assertFalse(dlg.grab().isNull())

            sk.handoff(duration_ms=70)
            _pump(140)
            self.assertFalse(sk.is_active())
            self.assertFalse(sk.isVisible())
            sk.deleteLater()

    # 5. Button to Progress
    def test_button_to_progress_lifecycle(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        pbtn = ProgressButton("Export")
        pbtn.setObjectName("primary")
        plain = QPushButton("Run")
        ctrl = attach_progress_button(plain)
        lay.addWidget(pbtn)
        lay.addWidget(plain)

        dlg.show()
        self.app.processEvents()

        pbtn.start_progress(indeterminate=True, text="Working...")
        self.assertFalse(pbtn.isEnabled())
        self.assertTrue(pbtn.property("progressMorph"))
        _pump(260)
        self.assertFalse(dlg.grab().isNull())

        pbtn.set_progress(65, "65%")
        _pump(160)
        self.assertFalse(pbtn._progress_ctrl._overlay.indeterminate)
        self.assertAlmostEqual(pbtn._progress_ctrl._overlay.progress, 0.65, delta=0.05)

        pbtn.finish_progress(success=True, done_text="Done", hold_ms=60)
        _pump(380)
        self.assertTrue(pbtn.isEnabled())
        self.assertFalse(pbtn.property("progressMorph"))
        self.assertFalse(pbtn._progress_ctrl._overlay.isVisible())

        # Hidden/offscreen synchronous fallback leaves button usable immediately
        plain.hide()
        ctrl.start_progress(indeterminate=False, text="0%")
        self.assertFalse(plain.isEnabled())
        ctrl.finish_progress(success=True)
        self.assertTrue(plain.isEnabled())
        self.assertFalse(plain.property("progressMorph"))

    # 6. Origin-Aware Menu
    def test_origin_aware_menu_geometry_and_cleanup(self):
        final = QRect(100, 100, 160, 200)
        o_tl, r_tl = compute_menu_origin_rect(final, QPoint(105, 92))
        self.assertEqual(o_tl, "top-left")
        self.assertEqual(r_tl.topLeft(), final.topLeft())

        o_br, r_br = compute_menu_origin_rect(final, QPoint(255, 310))
        self.assertEqual(o_br, "bottom-right")
        self.assertEqual(r_br.bottomRight(), final.bottomRight())

        o_sub_l, r_sub_l = compute_menu_origin_rect(
            QRect(220, 100, 140, 120), None, is_submenu=True, parent_rect=QRect(100, 80, 120, 180)
        )
        self.assertEqual(o_sub_l, "left")
        self.assertEqual(r_sub_l.left(), 220)

        o_sub_r, r_sub_r = compute_menu_origin_rect(
            QRect(20, 100, 140, 120), None, is_submenu=True, parent_rect=QRect(160, 80, 120, 180)
        )
        self.assertEqual(o_sub_r, "right")
        self.assertEqual(r_sub_r.right(), 159)

        menu = QMenu()
        menu.addAction("Action 1")
        menu.addAction("Action 2")
        self.addCleanup(menu.deleteLater)
        menu.popup(QPoint(40, 40))
        _pump(220)
        menu.hide()
        self.app.processEvents()
        self.assertAlmostEqual(menu.windowOpacity(), 1.0, places=2)

    # 7. Search Expand & Model Explorer Integration
    def test_expandable_search_bar_and_model_tree(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        bar = ExpandableSearchBar(placeholder="Filter...", header_text="Explorer")
        lay.addWidget(bar)
        seen = []
        bar.textChanged.connect(seen.append)

        dlg.show()
        self.app.processEvents()

        self.assertFalse(bar.isExpanded())
        self.assertFalse(bar.line_edit.isVisible())

        bar.expand()
        _pump(260)
        self.assertTrue(bar.isExpanded())
        self.assertTrue(bar.line_edit.isVisible())

        bar.setText("Column")
        self.assertEqual(seen[-1], "Column")
        # Stays open while text is non-empty
        bar.collapse()
        self.assertTrue(bar.isExpanded())

        # Escape clears and collapses
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(bar.line_edit, esc)
        _pump(240)
        self.assertEqual(bar.text(), "")
        self.assertFalse(bar.isExpanded())

        # ModelTreeDock integration
        from core.model_tree import ModelTreeDock

        fake_mw = SimpleNamespace(
            model=SimpleNamespace(
                nodes={1: SimpleNamespace(name="J1"), 2: SimpleNamespace(name="J2")},
                elements={10: SimpleNamespace(label="B1")},
            )
        )
        dock = ModelTreeDock(fake_mw)
        self.addCleanup(dock.deleteLater)
        self.addCleanup(dock.close)
        dock.refresh()
        dock.show()
        self.app.processEvents()
        self.assertIsInstance(dock.search_box, ExpandableSearchBar)
        dock.search_box.setText("B1")
        self.app.processEvents()
        self.assertTrue(dock.search_box.isExpanded())
        # Joints category hidden, Frame Elements category visible
        top_states = {dock.tree.topLevelItem(i).text(0): dock.tree.topLevelItem(i).isHidden()
                      for i in range(dock.tree.topLevelItemCount())}
        self.assertTrue(top_states["Joints (2)"])
        self.assertFalse(top_states["Frame Elements (1)"])

    def test_animations_toggle_preference_helper(self):
        self.assertTrue(animations_enabled())
        set_animations_enabled(False)
        self.assertFalse(animations_enabled())
        set_animations_enabled(True)
        self.assertTrue(animations_enabled())

    def test_wheel_guard_scrolls_parent_without_mutating_controls(self):
        dlg = self._dialog()
        dlg.resize(320, 180)
        outer = QVBoxLayout(dlg)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body_lay = QVBoxLayout(body)

        combo = QComboBox()
        combo.addItems([f"Item {i}" for i in range(40)])
        combo.setMaxVisibleItems(5)
        spin = QSpinBox()
        spin.setRange(0, 100)
        spin.setValue(10)
        dspin = QDoubleSpinBox()
        dspin.setRange(0.0, 100.0)
        dspin.setDecimals(4)
        dspin.setValue(2.5)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(50)
        tabs = QTabWidget()
        tabs.addTab(QWidget(), "Tab 1")
        tabs.addTab(QWidget(), "Tab 2")
        opt_in_spin = QSpinBox()
        opt_in_spin.setRange(0, 100)
        opt_in_spin.setValue(10)
        opt_in_spin.setProperty("allow_wheel", True)

        for w in (combo, spin, dspin, slider, tabs, opt_in_spin):
            body_lay.addWidget(w)
        for _ in range(10):
            spacer = QWidget()
            spacer.setMinimumHeight(40)
            body_lay.addWidget(spacer)
        scroll.setWidget(body)
        outer.addWidget(scroll)

        dlg.show()
        self.app.processEvents()

        def _send_wheel(target, *, angle=-120, pixels=0):
            pt = target.rect().center()
            ev = QWheelEvent(
                QPointF(pt),
                QPointF(target.mapToGlobal(pt)),
                QPoint(0, pixels),
                QPoint(0, angle),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            self.app.sendEvent(target, ev)
            self.app.processEvents()

        bar = scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)

        for target in (combo, spin, spin.lineEdit(), dspin, dspin.lineEdit(), slider, tabs.tabBar()):
            bar.setValue(0)
            _send_wheel(target, angle=-120)
            self.assertGreater(bar.value(), 0, f"Expected wheel over {target} to scroll parent")

        bar.setValue(0)
        _send_wheel(combo, angle=0, pixels=-30)
        self.assertGreater(bar.value(), 0)

        self.assertEqual(combo.currentIndex(), 0)
        self.assertEqual(spin.value(), 10)
        self.assertAlmostEqual(dspin.value(), 2.5)
        self.assertEqual(slider.value(), 50)
        self.assertEqual(tabs.currentIndex(), 0)

        # Opt-in allow_wheel still changes the widget
        _send_wheel(opt_in_spin, angle=120)
        self.assertGreater(opt_in_spin.value(), 10)

        # Open combo popup keeps its own wheel scrolling
        combo.view().setFixedHeight(120)
        combo.showPopup()
        self.addCleanup(combo.hidePopup)
        self.app.processEvents()
        popup_bar = combo.view().verticalScrollBar()
        popup_bar.setValue(0)
        page_before = bar.value()
        self.assertGreater(popup_bar.maximum(), 0)
        _send_wheel(combo.view().viewport(), angle=-120)
        self.assertGreater(popup_bar.value(), 0)
        self.assertEqual(combo.currentIndex(), 0)
        self.assertEqual(bar.value(), page_before)
        combo.hidePopup()

        # Controls outside any QScrollArea still ignore wheel
        plain = self._dialog()
        p_lay = QVBoxLayout(plain)
        p_combo = QComboBox()
        p_combo.addItems(["A", "B", "C"])
        p_spin = QDoubleSpinBox()
        p_spin.setRange(0.0, 10.0)
        p_spin.setValue(3.0)
        p_lay.addWidget(p_combo)
        p_lay.addWidget(p_spin)
        plain.show()
        self.app.processEvents()
        _send_wheel(p_combo, angle=-120)
        _send_wheel(p_spin, angle=-120)
        _send_wheel(p_spin.lineEdit(), angle=-120)
        self.assertEqual(p_combo.currentIndex(), 0)
        self.assertAlmostEqual(p_spin.value(), 3.0)

    def test_double_spinbox_strips_trailing_zeros_and_preserves_size_hint(self):
        sb8 = QDoubleSpinBox()
        sb8.setDecimals(8)
        sb8.setRange(-1e9, 1e9)
        for val, expected in ((0.0, "0"), (-0.0, "0"), (1.0, "1"), (0.005, "0.005"), (12.3400, "12.34")):
            sb8.setValue(val)
            self.assertEqual(sb8.text(), expected)

        sb_deg = QDoubleSpinBox()
        sb_deg.setDecimals(6)
        sb_deg.setRange(-360.0, 360.0)
        sb_deg.setSuffix(" deg")
        sb_deg.setValue(0.0)
        self.assertEqual(sb_deg.text(), "0 deg")

        sb_auto = QDoubleSpinBox()
        sb_auto.setDecimals(8)
        sb_auto.setRange(0.0, 1e7)
        sb_auto.setSpecialValueText("Auto")
        sb_auto.setValue(0.0)
        self.assertEqual(sb_auto.text(), "Auto")

        sb_keep = QDoubleSpinBox()
        sb_keep.setDecimals(4)
        sb_keep.setProperty("keep_trailing_zeros", True)
        sb_keep.setValue(0.0)
        self.assertEqual(sb_keep.text(), "0.0000")

        sb_hint = QDoubleSpinBox()
        sb_hint.setRange(0.0, 1.0)
        sb_hint.setDecimals(6)
        sb_hint.setValue(0.0)
        self.assertGreaterEqual(sb_hint.sizeHint().width(), 100)
        self.assertGreaterEqual(sb_hint.minimumSizeHint().width(), 100)

    def test_click_selects_all_on_first_focus_and_allows_direct_typing(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        le_other = QLineEdit("other")
        le_num = QLineEdit("0.0")
        le_optout = QLineEdit("keep")
        le_optout.setProperty("select_on_focus", False)
        sb_deg = QDoubleSpinBox()
        sb_deg.setDecimals(6)
        sb_deg.setRange(-360.0, 360.0)
        sb_deg.setSuffix(" deg")
        sb_deg.setValue(0.0)
        sb_auto = QDoubleSpinBox()
        sb_auto.setDecimals(8)
        sb_auto.setRange(0.0, 1e7)
        sb_auto.setSpecialValueText("Auto")
        sb_auto.setValue(0.0)
        for w in (le_other, le_num, le_optout, sb_deg, sb_auto):
            lay.addWidget(w)

        dlg.show()
        dlg.activateWindow()
        le_other.setFocus()
        self.app.processEvents()

        # First click on unfocused QLineEdit selects all and typing replaces
        QTest.mouseClick(le_num, Qt.MouseButton.LeftButton, pos=QPoint(le_num.width() - 5, le_num.height() // 2))
        self.app.processEvents()
        self.assertEqual(le_num.selectedText(), "0.0")
        QTest.keyClicks(le_num, "125")
        self.assertEqual(le_num.text(), "125")

        # Second click on already-focused QLineEdit places caret without selecting all
        QTest.mouseClick(le_num, Qt.MouseButton.LeftButton, pos=QPoint(2, le_num.height() // 2))
        self.app.processEvents()
        self.assertEqual(le_num.selectedText(), "")

        # Opt-out select_on_focus=False does not select all on first click
        QTest.mouseClick(le_optout, Qt.MouseButton.LeftButton, pos=QPoint(le_optout.width() - 5, le_optout.height() // 2))
        self.app.processEvents()
        self.assertEqual(le_optout.selectedText(), "")

        # First click on QDoubleSpinBox with suffix selects only the numeric text
        QTest.mouseClick(sb_deg.lineEdit(), Qt.MouseButton.LeftButton, pos=QPoint(10, sb_deg.lineEdit().height() // 2))
        self.app.processEvents()
        self.assertEqual(sb_deg.lineEdit().selectedText(), "0")
        QTest.keyClicks(sb_deg.lineEdit(), "45.5")
        self.assertAlmostEqual(sb_deg.value(), 45.5)
        self.assertEqual(sb_deg.text(), "45.5 deg")

        # First click on QDoubleSpinBox with specialValueText='Auto' selects 'Auto' and lets user type directly
        QTest.mouseClick(sb_auto.lineEdit(), Qt.MouseButton.LeftButton, pos=QPoint(10, sb_auto.lineEdit().height() // 2))
        self.app.processEvents()
        self.assertEqual(sb_auto.lineEdit().selectedText(), "Auto")
        QTest.keyClicks(sb_auto.lineEdit(), "0.005")
        self.assertAlmostEqual(sb_auto.value(), 0.005, places=6)
        self.assertEqual(sb_auto.text(), "0.005")

    def test_adaptive_decimal_step_respects_explicit_single_step(self):
        dlg = self._dialog()
        lay = QVBoxLayout(dlg)
        sb_auto_step = QDoubleSpinBox()
        sb_auto_step.setRange(0.0, 2.0)
        sb_auto_step.setDecimals(8)
        sb_auto_step.setValue(0.05)

        sb_explicit_before = QDoubleSpinBox()
        sb_explicit_before.setRange(-360.0, 360.0)
        sb_explicit_before.setSingleStep(90.0)
        sb_explicit_before.setValue(0.0)

        sb_explicit_after = QDoubleSpinBox()
        sb_explicit_after.setRange(-360.0, 360.0)
        sb_explicit_after.setValue(0.0)

        for w in (sb_auto_step, sb_explicit_before, sb_explicit_after):
            lay.addWidget(w)
        dlg.show()
        self.app.processEvents()

        sb_auto_step.stepUp()
        self.assertAlmostEqual(sb_auto_step.value(), 0.051, places=6)

        sb_explicit_before.stepUp()
        self.assertAlmostEqual(sb_explicit_before.value(), 90.0, places=6)

        sb_explicit_after.setSingleStep(90.0)
        sb_explicit_after.stepUp()
        self.assertAlmostEqual(sb_explicit_after.value(), 90.0, places=6)

    def test_c_locale_enforced(self):
        self.assertEqual(QLocale().decimalPoint(), ".")


if __name__ == "__main__":
    unittest.main()
