"""Result disclosures change presentation while retaining inputs and export evidence."""

import copy
import csv
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication, QDialog

from app.dialogs.pushover_curve_dialog import PushoverCurveDialog
from app.dialogs.pushover_parameters_dialog import PushoverParamEditDialog
from app.ui.metrics_panel import MetricsPanel
from core import metrics
from core.model import StructuralModel


class GeneralResultsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def viewer(self):
        model = StructuralModel("View settings")
        case = dict(case_name="Static", node_id=1, dof_name="U1", history=None,
                    validity=None, os_failed=False,
                    steps=[dict(step=i, disp=i * .001, Fx=-i * 1000., Fy=0.,
                                Fz=0., V_resultant=i * 1000.) for i in range(1, 4)])
        with patch("app.dialogs.pushover_curve_dialog._load_pushover_case", return_value=case):
            dlg = PushoverCurveDialog(None, "", {"Static": "unused"}, model)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg

    def test_collapsing_ranges_retains_selection_and_default_options(self):
        dlg = self.viewer()
        before = copy.deepcopy(dlg.model.pushover_param_sets)
        self.assertTrue(dlg.range_controls.isHidden())
        self.assertTrue(dlg.chk_fade.isChecked())
        self.assertTrue(dlg.chk_sync.isChecked())
        dlg.btn_ranges.setChecked(True)
        row = dlg._range_rows[0]
        row.edit_lo.setText("2")
        row._on_edit()
        selected = copy.deepcopy(dlg._ranges)
        curve = tuple(np.array(v, copy=True) for v in dlg._series(
            dlg._current_case()[1], dlg._current_set()["plot_type"], dlg._conv())[:2])
        dlg.btn_ranges.setChecked(False)
        dlg.btn_ranges.setChecked(True)
        self.assertEqual(dlg._ranges, selected)
        self.assertEqual(dlg.model.pushover_param_sets, before)
        for actual, expected in zip(dlg._series(
                dlg._current_case()[1], dlg._current_set()["plot_type"], dlg._conv())[:2], curve):
            np.testing.assert_array_equal(actual, expected)

    def test_local_plot_editor_accept_cancel_and_reload_leave_saved_inputs_unchanged(self):
        dlg = self.viewer()
        before = copy.deepcopy(dlg.model.pushover_param_sets)
        local = copy.deepcopy(before[0])
        local["plot_type"] = "Monitored Displacement vs Step Number"
        with patch("app.dialogs.pushover_curve_dialog.PushoverParamEditDialog") as editor:
            editor.return_value.exec.return_value = QDialog.DialogCode.Rejected
            dlg._on_plot_settings()
            self.assertEqual(dlg._current_set(), before[0])
            editor.return_value.exec.return_value = QDialog.DialogCode.Accepted
            editor.return_value.result_values.return_value = local
            dlg._on_plot_settings()
        self.assertEqual(dlg._current_set()["plot_type"], local["plot_type"])
        self.assertEqual(dlg.model.pushover_param_sets, before)
        self.assertEqual(dlg.ax.get_xlabel(), "Step Number")
        dlg.reload_sets()
        self.assertEqual(dlg._current_set(), before[0])

    def test_preset_disclosures_roundtrip_existing_axes_notes_and_style(self):
        model = StructuralModel("Preset")
        preset = model.make_pushover_param_set("Custom")
        preset.update(notes="Preserve assumption", label_x="Custom displacement", auto_x=False,
                      x_min=-.02, x_max=.03, curve_width=3.4)
        dlg = PushoverParamEditDialog(None, model, preset, ["Custom"])
        self.addCleanup(dlg.deleteLater)
        self.assertFalse(dlg.btn_appearance.isChecked())
        self.assertFalse(dlg.btn_notes.isChecked())
        expected = dlg.result_values()
        dlg.btn_appearance.setChecked(True)
        dlg.btn_notes.setChecked(True)
        dlg.btn_appearance.setChecked(False)
        dlg.btn_notes.setChecked(False)
        self.assertEqual(dlg.result_values(), expected)
        self.assertEqual(expected["notes"], preset["notes"])
        self.assertEqual(expected["x_min"], preset["x_min"])
        self.assertEqual(expected["curve_width"], preset["curve_width"])

    def test_monotonic_hides_cyclic_tables_without_dropping_export_evidence(self):
        panel = MetricsPanel()
        self.addCleanup(panel.deleteLater)
        x, y = np.array([0., 1., 2.]), np.array([0., 2., 3.])
        panel.set_data((x, y), notes=["Saved qualification"])
        self.assertFalse(panel.tabs.isTabVisible(1))
        self.assertTrue(panel.tbl_sum.isRowHidden(6))
        self.assertTrue(panel.lbl_note.isHidden())
        panel.btn_details.setChecked(True)
        self.assertFalse(panel.lbl_note.isHidden())
        self.assertAlmostEqual(float(panel.tbl_sum.item(0, 1).text()), metrics.summarize(x, y)["y_max"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.csv"
            panel.export_csv(path)
            with path.open(newline="", encoding="utf-8") as source:
                rows = list(csv.reader(source))
        self.assertTrue(any(row and row[0].startswith("Dissipated energy") for row in rows))
        self.assertTrue(any(row and row[0] == "Saved qualification" for row in rows))
        x = np.array([0., 1., 0., -1., 0., 1., 0., -1., 0.])
        panel.set_data((x, x * 2))
        self.assertTrue(panel.tabs.isTabVisible(1))
        self.assertFalse(panel.tbl_sum.isRowHidden(6))
        panel.set_data((x, x * 2), [("Monotonic", [0., 1., 2.], [0., 2., 3.])])
        self.assertFalse(panel.tabs.isTabVisible(1))


if __name__ == "__main__":
    unittest.main()
