"""Offscreen UI tests for Assign Joint Restraints dialog toggle synchronization."""

import os
import time
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from app.dialogs.restraint_dialog import RestraintDialog
from app.ui.interactions import _ToggleSquashOverlay, set_animations_enabled
from app.ui.theme import set_theme


class _DummyMainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.selected_node_ids = set()
        self.model = SimpleNamespace(nodes={})


class RestraintDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        set_theme("Light", cls.app)
        set_animations_enabled(True)

    def tearDown(self):
        set_animations_enabled(True)
        set_theme("Light", self.app)

    def _make_dialog(self) -> RestraintDialog:
        win = _DummyMainWindow()
        dlg = RestraintDialog(win)
        self.addCleanup(win.deleteLater)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()
        return dlg

    def _wait_overlays_settled(
        self,
        dlg: RestraintDialog,
        expected: tuple[bool, bool, bool, bool, bool, bool],
        timeout_ms: int = 600,
    ) -> list[_ToggleSquashOverlay]:
        overlays = []
        for cb in dlg._boxes:
            found = cb.findChildren(_ToggleSquashOverlay)
            self.assertEqual(len(found), 1)
            overlays.append(found[0])

        targets = [1.0 if flag else 0.0 for flag in expected]
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            self.app.processEvents()
            if all(
                ov._prog_anim.state() == ov._prog_anim.State.Stopped
                and abs(ov._progress - target) < 0.01
                for ov, target in zip(overlays, targets)
            ):
                break
            time.sleep(0.01)
        self.app.processEvents()
        return overlays

    def test_fast_assign_cards_move_toggles_and_highlight_selection(self):
        dlg = self._make_dialog()

        expected_presets = [
            ("fixed",  (True,  True,  True,  True,  True,  True)),
            ("pinned", (True,  True,  True,  False, False, False)),
            ("roller", (False, False, True,  False, False, False)),
            ("free",   (False, False, False, False, False, False)),
        ]

        for key, expected in expected_presets:
            QTest.mouseClick(dlg._cards[key], Qt.MouseButton.LeftButton)
            overlays = self._wait_overlays_settled(dlg, expected)

            for card_key, card in dlg._cards.items():
                self.assertEqual(card.selected, card_key == key, f"card {card_key} after clicking {key}")

            actual_checked = tuple(cb.isChecked() for cb in dlg._boxes)
            self.assertEqual(actual_checked, expected, f"checkboxes after clicking {key}")

            for cb, ov, flag in zip(dlg._boxes, overlays, expected):
                target = 1.0 if flag else 0.0
                self.assertAlmostEqual(
                    ov._progress,
                    target,
                    places=2,
                    msg=f"{cb.text()} toggle visual progress after clicking {key}",
                )

    def test_manual_toggle_updates_matching_preset_card(self):
        dlg = self._make_dialog()

        QTest.mouseClick(dlg._cards["fixed"], Qt.MouseButton.LeftButton)
        self._wait_overlays_settled(dlg, (True, True, True, True, True, True))
        self.assertTrue(dlg._cards["fixed"].selected)

        # Turning off R3 breaks the "fixed" preset -> no card selected
        dlg.cb_rz.setChecked(False)
        self._wait_overlays_settled(dlg, (True, True, True, True, True, False))
        self.assertTrue(all(not card.selected for card in dlg._cards.values()))

        # Turning off R1 and R2 too matches the "pinned" preset
        dlg.cb_rx.setChecked(False)
        dlg.cb_ry.setChecked(False)
        self._wait_overlays_settled(dlg, (True, True, True, False, False, False))
        for card_key, card in dlg._cards.items():
            self.assertEqual(card.selected, card_key == "pinned")


if __name__ == "__main__":
    unittest.main()
