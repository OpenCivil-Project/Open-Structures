"""Relevant tie inputs stay concise without losing saved geometry or conventions."""
import copy
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from app.dialogs.reinforcement_dialog import AdvancedTieGeometryDialog, ReinforcementDialog
from core.properties import ReinforcementData


class GeneralSectionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def owned(self, dialog):
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        return dialog

    def reinforcement(self, **updates):
        values = dict(long_bar_material="Steel", tie_bar_material="Steel", long_bar_size="L",
                      tie_bar_size="T", num_bars_3dir=3, num_bars_2dir=3,
                      num_ties_3dir=3, num_ties_2dir=3)
        values.update(updates)
        return ReinforcementData(**values)

    def editor(self, reinforcement=None, calculator="Mander"):
        model = SimpleNamespace(analysis_engine="opensees", sections={},
                                materials={"Steel": SimpleNamespace(mat_type="rebar")},
                                rebar_sizes=[{"id": "L", "diameter": .02, "area": .0003},
                                             {"id": "T", "diameter": .01, "area": .0001}])
        return self.owned(ReinforcementDialog(model, "rectangular", reinforcement or self.reinforcement(),
                                             core_dims=(.3, .4), confinement_model=calculator))

    def test_ordinary_ties_hide_conventions_but_details_remain_accessible(self):
        editor = self.editor()
        self.assertFalse(editor.col_geometry_note.isVisible())
        self.assertFalse(editor.col_geometry_details.label.isVisible())
        editor.col_geometry_details.button.setChecked(True)
        self.assertTrue(editor.col_geometry_details.label.isVisible())
        self.assertIn("nearest integer", editor.col_geometry_details.text())

    def test_fractional_context_is_conditional_and_saved_values_roundtrip(self):
        original = self.reinforcement()
        before = copy.deepcopy(original.to_dict())
        editor = self.editor(original)
        editor.col_ties3.setText("3.4")
        editor.col_ties2.setText("2.7")
        self.assertTrue(editor.col_geometry_note.isVisible())
        self.assertIn("Fractional", editor.col_geometry_note.text())
        self.assertNotIn("sqrt", editor.col_geometry_note.text())
        editor._save()
        self.assertEqual((editor.result_data.num_ties_3dir, editor.result_data.num_ties_2dir), (3.4, 2.7))
        self.assertEqual(original.to_dict(), before)

    def test_interlocking_missing_inputs_stay_visible_then_clear_when_supplied(self):
        editor = self.editor(self.reinforcement(tie_layout="rect_interlocking"), "SaatciogluRazvi")
        self.assertIn("need coordinates", editor.col_geometry_note.text())
        self.assertIn("both faces", editor.col_geometry_note.text())
        editor.col_tie_paths.setPlainText("[[[0,0],[.3,0],[.3,.4],[0,.4]]]")
        editor.col_supported_x.setText("1, 2, 3")
        editor.col_supported_y.setText("1, 2, 3")
        self.assertEqual(editor.col_geometry_note.text(), "Custom hoop geometry.")

    def test_advanced_mander_hides_unused_controls_and_preserves_inactive_data(self):
        paths = [[[0, 0], [.3, 0], [.3, .4], [0, .4]]]
        modal = self.owned(AdvancedTieGeometryDialog(paths, [0, 2], [0, 2], 0., (.3, .4), (3, 3), "Mander"))
        for widget in (modal.geometry_button, modal.raw_toggle, modal.paths_edit,
                       modal.supported_x, modal.supported_y):
            self.assertFalse(widget.isVisible())
        self.assertTrue(modal.scale_edit.isVisible())
        modal._apply()
        self.assertEqual(modal.result_data, (paths, [0, 2], [0, 2], 0.))

    def test_advanced_sr_reveals_supports_and_coordinate_editor(self):
        modal = self.owned(AdvancedTieGeometryDialog([], [], [], 1., (.3, .4), (3, 3), "SaatciogluRazvi"))
        self.assertTrue(modal.geometry_button.isVisible())
        self.assertTrue(modal.supported_x.isVisible())
        self.assertFalse(modal.paths_edit.isVisible())
        modal.raw_toggle.setChecked(True)
        self.assertTrue(modal.paths_edit.isVisible())

    def test_beam_and_circular_saved_inputs_survive_new_layout(self):
        for config, design_type in (("rectangular", "beam"), ("circular", "column")):
            with self.subTest(config=config, design_type=design_type):
                original = self.reinforcement(config=config, design_type=design_type,
                    confinement_type="spiral" if config == "circular" else "ties",
                    num_bars_circ=11, clear_cover=.04, tie_spacing=.125,
                    top_bar_size="L", bottom_bar_size="L", top_bar_count=4, bottom_bar_count=3,
                    cover_top=.06, cover_bottom=.07, cover_side=.035)
                before = copy.deepcopy(original.to_dict())
                model = SimpleNamespace(analysis_engine="opensees", sections={},
                    materials={"Steel": SimpleNamespace(mat_type="rebar")},
                    rebar_sizes=[{"id": "L", "diameter": .02}, {"id": "T", "diameter": .01}])
                editor = self.owned(ReinforcementDialog(model, config, original))
                self.assertEqual(editor.stack.currentIndex(), 1 if design_type == "beam" else 0)
                editor._save()
                self.assertEqual(original.to_dict(), before)
                fields = ("config", "design_type", "confinement_type", "tie_spacing", "tie_bar_size")
                fields += (("num_bars_circ", "clear_cover") if config == "circular" else
                           ("top_bar_count", "bottom_bar_count", "cover_top", "cover_bottom", "cover_side"))
                for field in fields:
                    self.assertEqual(getattr(editor.result_data, field), getattr(original, field))


if __name__ == "__main__":
    unittest.main()
