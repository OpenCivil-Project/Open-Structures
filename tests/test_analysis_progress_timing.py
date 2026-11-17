"""The dialog's elapsed clock must include blocked time and finish accurately."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication
from app.dialogs.analysis_progress_dialog import AnalysisProgressDialog


class AnalysisProgressTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_delayed_timer_measures_wall_clock_and_finish_includes_last_fraction(self):
        with patch("app.dialogs.analysis_progress_dialog.time.monotonic", return_value=100.0) as clock:
            dialog = AnalysisProgressDialog("Linear Static", "DEAD")
            self.addCleanup(dialog.deleteLater)
            clock.return_value = 120.9
            dialog._tick()
            self.assertEqual(dialog._elapsed, 20)
            self.assertEqual(dialog.lbl_elapsed.text(), "Elapsed: 20s")
            clock.return_value = 125.1
            dialog.finish(True)
            self.assertEqual(dialog._elapsed, 25)
            self.assertTrue(dialog.btn_done.isEnabled())
            self.assertFalse(dialog._timer.isActive())

    def test_batch_case_complete_does_not_claim_whole_batch_ready(self):
        dialog = AnalysisProgressDialog("Batch Run", "All")
        self.addCleanup(dialog.deleteLater)
        dialog.update_stages([("A N A L Y S I S   C O M P L E T E", 100)])
        self.assertIn("individual case", dialog._log_lines[-1])
        self.assertFalse(dialog.btn_done.isEnabled())
        self.assertFalse(dialog._done)
        dialog.finish(True)
        self.assertEqual(dialog._log_lines[-1], "STATUS : ANALYSIS COMPLETE")
        self.assertTrue(dialog.btn_done.isEnabled())


if __name__ == "__main__":
    unittest.main()
