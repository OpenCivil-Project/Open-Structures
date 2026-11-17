"""Invalid or stopped material previews stay recoverable before Qt paints."""
import copy
import math
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from app.dialogs.material_dialog import (
    NonlinearMaterialDialog, OsConcretePreviewDialog, StressStrainPlotWidget,
)
from app.material_preview_runner import MaterialPreviewError
from core.properties import NonlinearMaterialData


class MaterialPreviewDialogSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def owned(self, widget):
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        return widget

    def dialog(self, law="ConcreteD", user=None):
        model = SimpleNamespace(analysis_engine="opensees", materials={}, sections={}, rebar_sizes=[])
        return self.owned(NonlinearMaterialDialog(model, "Preview", "Concrete", 30e6, 30e9, 0.,
            NonlinearMaterialData(os_concrete_model=law, os_params=user or {}), "MPa", 1e-6, "mm", 1000.))

    def test_nonfinite_samples_never_enter_paint_state(self):
        plot = self.owned(StressStrainPlotWidget())
        plot.set_layers([dict(pts=[(0., 0.), (.002, -30.)], color="#123456")])
        before = copy.deepcopy(plot._layers), plot._bounds()
        for value in (math.inf, -math.inf, math.nan):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "non-finite"):
                plot.set_layers([dict(pts=[(0., 0.), (.002, value)], color="#123456")])
            self.assertEqual((plot._layers, plot._bounds()), before)
        plot.show()
        self.app.processEvents()
        self.assertFalse(plot.grab().isNull())

    def test_finite_values_with_overflowing_bounds_are_rejected(self):
        plot = self.owned(StressStrainPlotWidget())
        with self.assertRaisesRegex(ValueError, "numeric range"):
            plot.set_layers([dict(pts=[(0., -1e308), (.002, 1e308)], color="#123456")])
        self.assertEqual(plot._layers, [])

    def test_native_preview_failure_is_visible_and_parent_stays_usable(self):
        dialog = self.dialog()
        with patch("app.dialogs.material_dialog.run_material_preview",
                   side_effect=MaterialPreviewError("OpenSees stopped unexpectedly.", "Exit code: 0xC0000005")):
            preview = self.owned(OsConcretePreviewDialog(dialog))
        self.assertEqual(preview._res, {})
        self.assertIn("stopped unexpectedly", preview.preview_status.text())
        self.assertIn("0xC0000005", preview.preview_details.text())
        preview.show()
        self.app.processEvents()
        preview.combo_show.setCurrentIndex(0)
        preview.chk_env.setChecked(False)
        self.assertFalse(preview.grab().isNull())
        self.assertEqual(dialog.os_conc_panel.current_model(), "ConcreteD")

    def test_plot_rejects_invalid_scaled_response_with_readable_status(self):
        dialog = self.dialog()
        def invalid_run(*args, **kwargs):
            return {"env": [(0., 0.), (.002, math.inf)], "cyc": [], "ok": True}
        with patch.object(OsConcretePreviewDialog, "_run", side_effect=invalid_run):
            preview = self.owned(OsConcretePreviewDialog(dialog))
        self.assertIn("non-finite", preview.preview_status.text())
        self.assertEqual(preview._res, {})
        self.assertEqual(preview.plot._layers, [])

    def test_actual_problem_laws_preview_and_invalid_concreted_recovers(self):
        for law in ("ConcreteD", "ConfinementEnvelope"):
            with self.subTest(law=law):
                dialog = self.dialog(law)
                before = dialog.nl_data.to_dict()
                preview = self.owned(OsConcretePreviewDialog(dialog))
                self.assertTrue(preview._res["u"]["ok"], preview.preview_details.text())
                self.assertEqual(len(preview._res["u"]["env"]), 401)
                self.assertEqual(dialog.nl_data.to_dict(), before)
                if law == "ConfinementEnvelope":
                    self.assertIn("Calculated reference response", preview.preview_status.text())
        dialog = self.dialog("ConcreteD", {"ft": 1e6, "et": 0.})
        before = dialog.nl_data.to_dict()
        preview = self.owned(OsConcretePreviewDialog(dialog))
        self.assertIn("Preview failed", preview.preview_status.text())
        self.assertIn("non-finite", preview.preview_details.text())
        self.assertEqual(preview._res, {})
        self.assertEqual(dialog.nl_data.to_dict(), before)


if __name__ == "__main__":
    unittest.main()
