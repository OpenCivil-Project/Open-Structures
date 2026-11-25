"""Early frame mesh plots reuse the recorded OpenSees section map renderer."""

import copy
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication
from matplotlib.collections import PolyCollection

from app.dialogs.opensees_planned_mesh_dialog import OpenSeesPlannedMeshDialog
from app.dialogs.opensees_hinge_results_dialog import draw_fiber_map
from app.ui.theme import current_theme, set_theme
from tests.test_opensees_uniaxial import gill_no3_model, XZ


def multi_frame_model():
    raw = gill_no3_model(XZ)
    other = copy.deepcopy(raw["sections"][0])
    other.update(name="Other", b=.35, h=.65)
    raw["sections"].append(other)
    second = copy.deepcopy(raw["elements"][0])
    second.update(id=2, sec_name="Other", beta=90.)
    raw["elements"].append(second)
    third = copy.deepcopy(second)
    third.update(id=3, sec_name="Missing")
    raw["elements"].append(third)
    return raw


class PlannedMeshDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, raw=None, mode="uniaxial"):
        dialog = OpenSeesPlannedMeshDialog(raw or multi_frame_model(),
            {"fiber_mesh_mode": mode, "fiber_size_ratio": 16, "strip_bending_depth": "local3"})
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog

    def test_frame_dropdown_switches_sections_and_actual_axis_policy(self):
        dialog = self.dialog()
        self.assertEqual(dialog.combo_frame.count(), 3)
        self.assertEqual(dialog.section["section_name"], "Gill")
        self.assertEqual(dialog.section["fiber_mesh"]["fiber_count"], 55)
        self.assertEqual(dialog.section["fiber_mesh"]["policy"]["bending_depth"], "local3")
        self.assertEqual(len(dialog.section["fibers"]), len(dialog.geometry["cells"]))
        self.assertTrue(all(cell is not None for cell in dialog.geometry["cells"]))
        self.assertTrue(any(isinstance(artist, PolyCollection) for artist in dialog.axes.collections))
        dialog.combo_frame.setCurrentIndex(1)
        self.assertEqual(dialog.section["section_name"], "Other")
        self.assertEqual(dialog.section["fiber_mesh"]["policy"]["bending_depth"], "local2")
        self.assertIn("Other", dialog.lbl_summary.text())

    def test_unsupported_frame_does_not_hide_other_frames_or_crash(self):
        dialog = self.dialog()
        dialog.combo_frame.setCurrentIndex(2)
        self.assertIsNone(dialog.geometry)
        self.assertIn("Frame 3 / Missing", dialog.lbl_summary.text())
        self.assertFalse(dialog.btn_centroids.isEnabled())
        dialog.combo_frame.setCurrentIndex(0)
        self.assertEqual(dialog.section["fiber_mesh"]["fiber_count"], 55)
        self.assertTrue(dialog.btn_centroids.isEnabled())

    def test_same_section_frames_resolve_beta_and_joint_offsets_independently(self):
        raw = multi_frame_model()
        raw["elements"][1].update(sec_name="Gill")
        raw["elements"][2].update(sec_name="Gill", off_j=[0., .2, 0.])
        dialog = self.dialog(raw)
        self.assertEqual(dialog.section["fiber_mesh"]["policy"]["transverse_axis"], "local2")
        dialog.combo_frame.setCurrentIndex(1)
        self.assertEqual(dialog.section["fiber_mesh"]["policy"]["transverse_axis"], "local3")
        dialog.combo_frame.setCurrentIndex(2)
        self.assertEqual(dialog.section["fiber_mesh"]["policy"]["mode"], "grid")
        self.assertEqual(dialog.section["fiber_mesh"]["fiber_count"], 297)

    def test_preview_uses_shared_renderer_and_leaves_input_unchanged(self):
        raw = multi_frame_model()
        before = copy.deepcopy(raw)
        with patch("app.dialogs.opensees_planned_mesh_dialog.draw_fiber_map", wraps=draw_fiber_map) as renderer:
            dialog = self.dialog(raw)
        self.assertEqual(renderer.call_count, 1)
        self.assertEqual(raw, before)
        self.assertEqual(dialog.builder._built, {})
        self.assertEqual(dialog.builder._mat_cache, {})
        self.assertIsNone(dialog.builder.ops)

    def test_grid_and_circular_meshes_draw_all_cells(self):
        grid = self.dialog(mode="grid")
        self.assertEqual(grid.section["fiber_mesh"]["fiber_count"], 297)
        self.assertTrue(all(cell is not None for cell in grid.geometry["cells"]))
        raw = gill_no3_model(XZ)
        raw["sections"][0].update(type="circular", d=.55)
        raw["sections"][0]["reinforcement"].update(config="circular", confinement_type="spiral",
                                                    num_bars_circ=12, tie_layout="rect")
        circular = self.dialog(raw)
        self.assertEqual(circular.section["fiber_mesh"]["policy"]["mode"], "grid")
        self.assertTrue(all(cell is not None for cell in circular.geometry["cells"]))
        self.assertIn("rectangular", circular.lbl_policy.text())

    def test_units_centroids_ties_and_theme_preserve_geometry(self):
        dialog = self.dialog()
        dialog.combo_units.setCurrentText("N, m, C")
        first = dialog._rendered["points"].copy()
        dialog.combo_units.setCurrentText("kN, mm, C")
        np.testing.assert_allclose(dialog._rendered["points"], first * 1000.)
        dialog.btn_centroids.setChecked(True)
        self.assertTrue(dialog._centroids.get_visible())
        self.assertTrue(dialog._rendered["tie_artists"])
        dialog.chk_ties.setChecked(False)
        self.assertTrue(all(not artist.get_visible() for artist in dialog._rendered["tie_artists"]))
        original_theme = current_theme()
        self.addCleanup(set_theme, original_theme, self.app)
        geometry = dialog.geometry
        set_theme("Dark" if original_theme == "Light" else "Light", self.app)
        self.assertIs(dialog.geometry, geometry)
        self.assertEqual(dialog.section["fiber_mesh"]["fiber_count"], 55)
        self.assertTrue(dialog._centroids.get_visible())
        self.assertTrue(all(not artist.get_visible() for artist in dialog._rendered["tie_artists"]))
        dialog.close()
        self.assertFalse(dialog._theme_connected)

    def test_empty_model_has_clear_empty_state(self):
        raw = gill_no3_model(XZ)
        raw["elements"] = []
        dialog = self.dialog(raw)
        self.assertEqual(dialog.combo_frame.count(), 0)
        self.assertFalse(dialog.combo_frame.isEnabled())
        self.assertIn("No frames", dialog.lbl_summary.text())
        self.assertIsNone(dialog.geometry)


if __name__ == "__main__":
    unittest.main()
