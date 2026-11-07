"""Focused cooperative-control additions to the existing solid dialog."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import test_solid_dialog as dialog_fixture


class SolidRunDialogTests(unittest.TestCase):
    setUpClass = classmethod(dialog_fixture.ExistingSolidDialogTests.setUpClass.__func__)
    setUp = dialog_fixture.ExistingSolidDialogTests.setUp

    def test_profile_is_opt_in_and_keeps_legacy_config(self):
        self.dialog.cmb_analysis.setCurrentIndex(1)
        before = self.dialog._analysis_config()
        self.assertNotIn("settings", before)
        self.dialog.chk_profile.setChecked(True)
        after = self.dialog._analysis_config()
        self.assertTrue(after.pop("settings").profile)
        self.assertEqual(after, before)

    def test_pause_resume_and_stop_reach_worker_control(self):
        from types import SimpleNamespace
        from core.solver.solid_elements.solid_run_control import SolidRunControl
        control = SolidRunControl(callback=lambda *args: None)
        self.dialog.worker = SimpleNamespace(run_control=control, isRunning=lambda: False)
        self.dialog._on_pause_clicked()
        self.assertEqual(self.dialog.btn_pause.text(), "Resume")
        self.dialog._on_pause_clicked()
        self.assertEqual(self.dialog.btn_pause.text(), "Pause")
        self.dialog._on_stop_clicked()
        self.assertTrue(control.stop_requested)
        self.assertFalse(self.dialog.btn_stop.isEnabled())

    def test_estimate_completion_does_not_open_viewer(self):
        from types import SimpleNamespace
        self.dialog.worker = SimpleNamespace(mode="estimate", isRunning=lambda: False)
        with patch.object(self.dialog, "_launch_viewer") as launch:
            self.dialog._on_estimate_ready({"seconds_per_iteration": .25, "estimated_seconds": 150.})
            self.dialog._on_worker_finished(True, None, [], None)
        launch.assert_not_called()
        self.assertIn("0.25 s/iteration", self.dialog.log_output.toPlainText())
        self.assertTrue(self.dialog.btn_run.isEnabled())


if __name__ == "__main__":
    unittest.main()
