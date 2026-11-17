"""Notes remain readable without changing the plot geometry or saved inputs."""
import copy
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication

from app.dialogs.pushover_curve_dialog import PushoverCurveDialog
from core.model import StructuralModel


class PushoverNotesDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, notes="Short note", *, failed=False, expand_notes=True):
        model = StructuralModel("Notes display")
        model.pushover_param_sets = [model.make_pushover_param_set("PO1")]
        model.pushover_param_sets[0]["notes"] = notes
        case = dict(case_name="Cyclic", node_id=1, dof_name="U1",
                    steps=[dict(step=i, disp=u, Fx=-v, Fy=0., Fz=0., V_resultant=v)
                           for i, (u, v) in enumerate(zip(
                               [.001, -.001, .002], [1000., -1000., 2000.]), 1)],
                    history=None, validity=None, os_failed=failed)
        with patch("app.dialogs.pushover_curve_dialog._load_pushover_case", return_value=case):
            dlg = PushoverCurveDialog(None, "", {"Cyclic": "unused.json"}, model)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.resize(1050, 850)
        dlg.show()
        self.app.processEvents()
        dlg.btn_notes.setChecked(bool(notes) and expand_notes)
        self.app.processEvents()
        return dlg

    def change_notes(self, dlg, text):
        dlg.model.pushover_param_sets[0]["notes"] = text
        dlg._redraw()
        self.app.processEvents()

    def test_long_notes_and_unbroken_json_never_grow_or_squeeze_plot(self):
        dlg = self.dialog()
        for width, height in ((1050, 850), (640, 480)):
            dlg.resize(width, height)
            self.change_notes(dlg, "Short note")
            expected_plot = dlg.canvas.size()
            expected_notes = dlg.edit_notes.size()
            expected_page_max = dlg.scroll_area.verticalScrollBar().maximum()
            for text in ("Configuration caveat with wrapped words. " * 1000,
                         "\n".join(f'"parameter_{i}": {i},' for i in range(1000)),
                         '{"configuration":"' + "x" * 10000 + '"}'):
                with self.subTest(window=(width, height), text_length=len(text)):
                    self.change_notes(dlg, text)
                    self.assertEqual(dlg.edit_notes.toPlainText(), text.strip())
                    self.assertEqual(dlg.edit_notes.size(), expected_notes)
                    self.assertEqual(dlg.canvas.size(), expected_plot)
                    self.assertEqual(dlg.scroll_area.verticalScrollBar().maximum(), expected_page_max)
                    self.assertGreater(dlg.edit_notes.verticalScrollBar().maximum(), 0)
                    self.assertEqual(dlg.edit_notes.horizontalScrollBar().maximum(), 0)
                    self.assertGreaterEqual(dlg.canvas.height(), 300)

    def test_notes_wheel_scrolls_its_own_box_and_keeps_read_only_inputs(self):
        dlg = self.dialog("\n".join(f"Note line {i}" for i in range(500)))
        dlg.resize(640, 480)
        self.app.processEvents()
        notes = dlg.edit_notes
        expected = copy.deepcopy(dlg.model.pushover_param_sets)
        page = dlg.scroll_area.verticalScrollBar()
        before_page = page.value()
        point = notes.viewport().rect().center()
        wheel = QWheelEvent(QPointF(point), QPointF(notes.viewport().mapToGlobal(point)),
                            QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        self.app.sendEvent(notes.viewport(), wheel)
        self.app.processEvents()
        self.assertGreater(notes.verticalScrollBar().value(), 0)
        self.assertEqual(page.value(), before_page)
        self.assertTrue(notes.isReadOnly())
        self.assertEqual(dlg.model.pushover_param_sets, expected)

    def test_units_redraw_keeps_notes_scroll_and_plot_uses_selected_units(self):
        dlg = self.dialog("\n".join(f"Note line {i}" for i in range(500)))
        expected = copy.deepcopy(dlg.model.pushover_param_sets)
        bar = dlg.edit_notes.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        scroll = bar.value()
        for index in (0, dlg.combo_units.count() - 1):
            dlg.combo_units.setCurrentIndex(index)
            self.app.processEvents()
            conv = dlg._conv()
            line = dlg._art["an_lines"][0]
            np.testing.assert_array_equal(line.get_xdata(),
                                          [conv.to_display_length(u) for u in [.001, -.001, .002]])
            np.testing.assert_array_equal(line.get_ydata(),
                                          [conv.to_display_force(v) for v in [1000., -1000., 2000.]])
            self.assertEqual(bar.value(), scroll)
            self.assertEqual(dlg.model.pushover_param_sets, expected)

    def test_empty_notes_hide_box_and_stopped_case_retains_reason(self):
        dlg = self.dialog("")
        self.assertTrue(dlg.edit_notes.isHidden())
        self.change_notes(dlg, "<configuration> is plain text")
        self.assertFalse(dlg.btn_notes.isHidden())
        dlg.btn_notes.setChecked(True)
        self.assertFalse(dlg.edit_notes.isHidden())
        self.assertEqual(dlg.edit_notes.toPlainText(), "<configuration> is plain text")
        self.change_notes(dlg, "  \n  ")
        self.assertTrue(dlg.edit_notes.isHidden())
        stopped = self.dialog("", failed=True)
        self.assertTrue(stopped.edit_notes.isHidden())
        self.assertTrue(stopped.btn_notes.isHidden())
        self.assertFalse(stopped.lbl_status.isHidden())
        self.assertIn("OpenSees did not converge", stopped.lbl_status.text())
        self.assertIn(stopped._conv().length_unit_name, stopped.lbl_status.text())

    def test_notes_start_collapsed_and_failure_stays_visible_outside_notes(self):
        original = "Model assumption. " * 1000
        dlg = self.dialog(original, failed=True, expand_notes=False)
        saved = copy.deepcopy(dlg.model.pushover_param_sets)
        self.assertTrue(dlg.edit_notes.isHidden())
        self.assertFalse(dlg.btn_notes.isHidden())
        self.assertFalse(dlg.lbl_status.isHidden())
        self.assertEqual(dlg.edit_notes.toPlainText(), original.strip())
        self.assertNotIn("did not converge", dlg.edit_notes.toPlainText())
        dlg.btn_notes.setChecked(True)
        self.assertFalse(dlg.edit_notes.isHidden())
        dlg.btn_notes.setChecked(False)
        self.assertFalse(dlg.lbl_status.isHidden())
        self.assertEqual(dlg.model.pushover_param_sets, saved)


if __name__ == "__main__":
    unittest.main()
