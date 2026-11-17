"""General material workflows keep defaults simple and preserve advanced inputs."""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from app.dialogs.material_dialog import ManderDataDialog, NonlinearMaterialDialog, OsConcretePreviewDialog
from app.dialogs.os_model_panel import OsModelPanel
from app.ui.details_panel import DetailsPanel
from app.ui import theme
from core.properties import ManderConfinementData, NonlinearMaterialData


class GeneralMaterialUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def own(self, widget):
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        return widget

    def model(self):
        return SimpleNamespace(analysis_engine="opensees", materials={}, sections={},
                               rebar_sizes=[{"id": "T", "area": 1e-4, "diameter": .011283791670955126}])

    def material(self, kind="Concrete", fu=500e6, data=None):
        return self.own(NonlinearMaterialDialog(self.model(), "Material", kind, 30e6, 30e9, fu,
                                               data, "MPa", 1e-6, "mm", 1000.))

    def show(self, widget):
        widget.show()
        self.app.processEvents()

    def test_missing_strength_notice_depends_on_actual_material(self):
        for kind in ("Steel", "Rebar"):
            for fu in (0., 500e6):
                with self.subTest(kind=kind, fu=fu):
                    dialog = self.material(kind, fu)
                    panel = dialog.os_steel_panel if kind == "Steel" else dialog.os_rebar_panel
                    self.assertEqual(panel.lbl_missing_fu.isHidden(), fu != 0)
                    self.assertEqual(panel.missing_fu_details.isHidden(), fu != 0)
                    self.assertIn("ElasticPP", panel.lbl_missing_fu.text())
                    self.assertIn("0.08L", panel.missing_fu_details.text())
                    self.assertTrue(panel.missing_fu_details.label.isHidden())

    def test_details_follow_live_theme_without_changing_disclosure_state(self):
        panel = self.own(DetailsPanel("Details", "Stored explanation"))
        panel.button.setChecked(True)
        before = theme.current_theme()
        try:
            theme.set_theme("Dark", self.app)
            dark_style = panel.button.styleSheet()
            self.assertIn(theme.COLORS["text_secondary"], dark_style)
            theme.set_theme("Light", self.app)
            self.assertIn(theme.COLORS["text_secondary"], panel.button.styleSheet())
            self.assertNotEqual(panel.button.styleSheet(), dark_style)
            self.assertTrue(panel.button.isChecked())
            self.assertEqual(panel.text(), "Stored explanation")
        finally:
            theme.set_theme(before, self.app)

    def test_default_options_remain_collapsed_after_save_and_reopen(self):
        panel = self.own(OsModelPanel("steel"))
        self.assertFalse(panel.override_toggle.isChecked())
        self.assertTrue(panel.form_host.isHidden())
        name, params, rupture = panel.get_state()
        panel.set_state(name, params, rupture)
        self.assertFalse(panel.override_toggle.isChecked())
        self.assertTrue(panel.form_host.isHidden())
        self.assertTrue(panel.model_details.label.isHidden())
        panel.model_details.button.setChecked(True)
        self.assertFalse(panel.model_details.label.isHidden())

    def test_optional_coefficients_follow_active_method_and_preserve_values(self):
        panel = self.own(OsModelPanel("steel"))
        params = {"buckle": "None", "beta": 1.123456789012345,
                  "alpha": .4567890123456789, "fatigue": False, "Cf": .2890123456789123,
                  "iso": False, "a1": 4.789012345678912}
        panel.set_state("ReinforcingSteel", params)
        self.show(panel)
        for key in ("lsr", "beta", "alpha", "Cf", "a1"):
            self.assertFalse(panel._fields[key].isVisible())
        panel._fields["buckle"].setCurrentText("GA")
        self.assertTrue(panel._fields["beta"].isVisible())
        self.assertFalse(panel._fields["alpha"].isVisible())
        panel._fields["buckle"].setCurrentText("DM")
        self.assertFalse(panel._fields["beta"].isVisible())
        self.assertTrue(panel._fields["alpha"].isVisible())
        panel._fields["fatigue"].setChecked(True)
        panel._fields["iso"].setChecked(True)
        self.assertTrue(panel._fields["Cf"].isVisible())
        self.assertTrue(panel._fields["a1"].isVisible())
        panel._fields["buckle"].setCurrentText("None")
        panel._fields["fatigue"].setChecked(False)
        panel._fields["iso"].setChecked(False)
        panel.override_toggle.setChecked(False)
        result = panel.get_state()[1]
        for key, value in params.items():
            self.assertEqual(result[key], value)
        panel.combo.setCurrentIndex(panel.combo.findData("Steel01"))
        panel.combo.setCurrentIndex(panel.combo.findData("ReinforcingSteel"))
        result = panel.get_state()[1]
        for key, value in params.items():
            self.assertEqual(result[key], value)

    def test_custom_strain_row_and_live_override_precedence(self):
        data = NonlinearMaterialData(os_concrete_model="Concrete01", core_eps_cu_user=-.031)
        dialog = self.material(data=data)
        self.assertTrue(dialog.edit_core_epscu.isHidden())
        dialog.combo_core_epscu.setCurrentIndex(1)
        self.assertFalse(dialog.edit_core_epscu.isHidden())
        self.assertIn("user strain", dialog.core_endpoint_note.text())
        dialog.os_conc_panel._fields["epsU"].setText("-.025")
        self.assertIn("epsU = -0.025", dialog.core_endpoint_note.text())
        self.assertIn("override", dialog.core_endpoint_note.text())
        dialog.os_conc_panel._fields["epsU"].clear()
        self.assertIn("user strain", dialog.core_endpoint_note.text())
        dialog.combo_core_epscu.setCurrentIndex(0)
        self.assertTrue(dialog.edit_core_epscu.isHidden())
        dialog._on_ok()
        self.assertEqual(dialog.get_data().core_eps_cu_user, -.031)

    def test_inactive_endpoint_preserves_saved_custom_value_in_details(self):
        data = NonlinearMaterialData(os_concrete_model="ConcreteCM", core_eps_cu_mode="User",
                                     core_eps_cu_user=-.031)
        dialog = self.material(data=data)
        self.assertTrue(dialog.edit_core_epscu.isHidden())
        self.assertFalse(dialog.combo_core_epscu.isEnabled())
        self.assertTrue(dialog.confinement_details.label.isHidden())
        self.assertIn("do not control", dialog.confinement_details.text())
        dialog._on_ok()
        self.assertEqual(dialog.get_data().core_eps_cu_user, -.031)
        self.assertEqual(dialog.get_data().core_eps_cu_mode, "User")

    def test_geometry_explanation_is_disclosed_and_missing_input_stays_visible(self):
        geometry = self.own(ManderDataDialog(self.model(), ManderConfinementData(), 30e6,
                                             "MPa", 1e-6, "mm", 1000.,
                                             confinement_model="SaatciogluRazvi"))
        self.assertTrue(geometry.tie_geometry_note.isHidden())
        self.assertTrue(geometry.tie_geometry_details.label.isHidden())
        self.assertIn("3.4", geometry.tie_geometry_details.text())
        geometry.combo_tie_layout.setCurrentIndex(geometry.combo_tie_layout.findData("rect_interlocking"))
        self.assertFalse(geometry.tie_geometry_note.isHidden())
        self.assertIn("Define interlocking hoops", geometry.tie_geometry_note.text())
        self.assertIn("supported bars", geometry.tie_geometry_note.text())

    def test_preview_discloses_summary_and_keeps_actual_failure_visible(self):
        dialog = self.material()

        def stopped_run(preview, catalog, ctx, user, name):
            return {"cyc": [], "env": [], "ok": False}

        with patch.object(OsConcretePreviewDialog, "_run", stopped_run):
            preview = self.own(OsConcretePreviewDialog(dialog))
        self.assertTrue(preview.lbl.isHidden())
        self.assertIn("f'c", preview.preview_details.text())
        self.assertIn("stopped early", preview.preview_status.text())
        self.assertIn("Preview only", preview.preview_status.text())


if __name__ == "__main__":
    unittest.main()
