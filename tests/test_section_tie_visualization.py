"""Section previews show actual tie centerlines in the section's local frame."""

import copy
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication

from app.dialogs.section_dialog import AddSectionDialog
from app.ui.theme import current_theme, set_theme
from core.properties import ReinforcementData


class SectionTieVisualizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, reinforcement=None, *, engine="opensees", circular=False):
        model = SimpleNamespace(
            analysis_engine=engine, materials={}, sections={},
            rebar_sizes=[{"id": "long", "diameter": .02},
                         {"id": "tie", "diameter": .01}],
        )
        dialog = AddSectionDialog(model, preselected_index=2 if circular else 0)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.combo_length.setCurrentText("m")
        dialog.b_spin.setValue(.3)
        dialog.h_spin.setValue(.6)
        dialog.circ_d_spin.setValue(.305)
        dialog.pending_reinforcement = reinforcement
        dialog.update_preview()
        return dialog

    def reinforcement(self, **overrides):
        values = dict(clear_cover=.02, num_bars_2dir=3, num_bars_3dir=5,
                      num_ties_2dir=2, num_ties_3dir=2,
                      long_bar_size="long", tie_bar_size="tie", tie_spacing=.1)
        values.update(overrides)
        return ReinforcementData(**values)

    def geometry(self, dialog):
        return dialog.preview_widget.params["tie_geometry"]

    def test_opensees_unequal_bar_faces_and_outer_tie_match_solver_local_frame(self):
        reinforcement = self.reinforcement()
        before = copy.deepcopy(reinforcement.to_dict())
        dialog = self.dialog(reinforcement)
        bars = dialog.preview_widget.params["rebars"]
        # OpenSees places three bars along width and five along depth.
        expected = [(y, z, .02) for y in (-.11, 0, .11) for z in (-.26, .26)]
        expected += [(y, z, .02) for y in (-.11, .11) for z in (-.13, 0, .13)]
        np.testing.assert_allclose(sorted(bars), sorted(expected), atol=1e-12)
        tie = np.asarray(self.geometry(dialog)["paths"][0])
        np.testing.assert_allclose(tie.min(axis=0), [-.125, -.275])
        np.testing.assert_allclose(tie.max(axis=0), [.125, .275])
        self.assertEqual(self.geometry(dialog)["segments"], [])
        self.assertIs(dialog.pending_reinforcement, reinforcement)
        self.assertEqual(reinforcement.to_dict(), before)

    def test_native_preview_keeps_existing_face_count_interpretation(self):
        dialog = self.dialog(self.reinforcement(), engine="native")
        bars = dialog.preview_widget.params["rebars"]
        expected = [(y, z, .02) for y in (-.11, -.055, 0, .055, .11)
                    for z in (-.26, .26)]
        expected += [(y, 0, .02) for y in (-.11, .11)]
        np.testing.assert_allclose(sorted(bars), sorted(expected), atol=1e-12)

    def test_ro_includes_outer_and_inner_octagon_at_correct_offsets(self):
        dialog = self.dialog(self.reinforcement(tie_layout="rect_octagonal", num_bars_2dir=4))
        paths = self.geometry(dialog)["paths"]
        self.assertEqual(len(paths), 2)
        self.assertEqual(len(paths[1]), 9)  # Eight vertices plus closed endpoint.
        expected = [(-.125 + .25 / 3, -.275), (.125 - .25 / 3, -.275),
                    (.125, -.1375), (.125, .1375),
                    (.125 - .25 / 3, .275), (-.125 + .25 / 3, .275),
                    (-.125, .1375), (-.125, -.1375)]
        np.testing.assert_allclose(sorted(paths[1][:-1]), sorted(expected), atol=1e-12)
        self.assertEqual(paths[1][0], paths[1][-1])
        self.assertFalse(dialog.preview_reinforcement_legend.isHidden())

    def test_explicit_ri_preserves_exact_overlapping_paths_without_adding_outer(self):
        paths = [[[0, 0], [.18, 0], [.18, .55], [0, .55]],
                 [[.07, 0], [.25, 0], [.25, .55], [.07, .55]]]
        reinforcement = self.reinforcement(tie_layout="rect_interlocking", tie_paths=paths)
        before = copy.deepcopy(reinforcement.to_dict())
        dialog = self.dialog(reinforcement)
        actual = self.geometry(dialog)["paths"]
        self.assertEqual(len(actual), 2)
        for source, displayed in zip(paths, actual):
            np.testing.assert_allclose(displayed[:-1], np.asarray(source) - [.125, .275])
            self.assertEqual(displayed[0], displayed[-1])
        self.assertEqual(self.geometry(dialog)["segments"], [])
        self.assertEqual(reinforcement.to_dict(), before)

    def test_missing_ri_geometry_shows_only_known_outer_with_visible_note(self):
        dialog = self.dialog(self.reinforcement(tie_layout="rect_interlocking"))
        geometry = self.geometry(dialog)
        self.assertEqual(len(geometry["paths"]), 1)
        self.assertEqual(geometry["segments"], [])
        self.assertTrue(geometry["note"])
        self.assertEqual(dialog.preview_tie_note.text(), geometry["note"])
        self.assertFalse(dialog.preview_tie_note.isHidden())
        self.assertIn(geometry["note"], dialog.preview_widget.toolTip())
        dialog.show()
        self.app.processEvents()
        self.assertGreaterEqual(dialog.preview_tie_note.height(),
                                dialog.preview_tie_note.heightForWidth(235))

    def test_standard_cross_ties_align_with_bar_stations_and_update_with_units(self):
        reinforcement = self.reinforcement(num_ties_2dir=3, num_ties_3dir=4,
                                          tie_supported_x=[0, 1, 3, 4])
        before = copy.deepcopy(reinforcement.to_dict())
        dialog = self.dialog(reinforcement)
        geometry_before = copy.deepcopy(self.geometry(dialog))
        segments = np.asarray(geometry_before["segments"])
        self.assertEqual(len(segments), 3)
        horizontal = [s for s in segments if np.isclose(s[0, 1], s[1, 1])]
        vertical = [s for s in segments if np.isclose(s[0, 0], s[1, 0])]
        self.assertEqual(len(horizontal), 2)
        self.assertEqual(len(vertical), 1)
        np.testing.assert_allclose(vertical[0], [[0, -.275], [0, .275]])
        np.testing.assert_allclose(sorted(s[0, 1] for s in horizontal), [-.13, .13])
        dialog.combo_length.setCurrentText("mm")
        self.assertAlmostEqual(dialog.b_spin.value(), 300)
        self.assertEqual(self.geometry(dialog), geometry_before)
        dialog.h_spin.setValue(800)
        dialog.update_preview()
        outer = np.asarray(self.geometry(dialog)["paths"][0])
        np.testing.assert_allclose(outer.max(axis=0), [.125, .375])
        self.assertEqual(reinforcement.to_dict(), before)

    def test_circular_hoop_and_spiral_use_tie_centerline_radius(self):
        for confinement_type in ("ties", "spiral"):
            with self.subTest(confinement_type=confinement_type):
                dialog = self.dialog(self.reinforcement(
                    config="circular", num_bars_circ=21, confinement_type=confinement_type,
                ), circular=True)
                paths = self.geometry(dialog)["paths"]
                self.assertEqual(len(paths), 1)
                self.assertGreaterEqual(len(paths[0]), 33)
                np.testing.assert_allclose(np.linalg.norm(paths[0], axis=1), .1275)
                bars = np.asarray(dialog.preview_widget.params["rebars"])
                self.assertEqual(len(bars), 21)
                np.testing.assert_allclose(np.linalg.norm(bars[:, :2], axis=1), .1125)

    def test_changing_shape_does_not_draw_incompatible_pending_reinforcement(self):
        dialog = self.dialog(self.reinforcement())
        dialog.type_combo.setCurrentIndex(2)
        dialog.update_preview()
        self.assertEqual(dialog.preview_widget.params["rebars"], [])
        self.assertEqual(self.geometry(dialog)["paths"], [])
        self.assertTrue(dialog.preview_reinforcement_legend.isHidden())

    def test_ties_render_in_both_themes_and_hide_for_nonreinforced_section(self):
        theme_before = current_theme()
        self.addCleanup(set_theme, theme_before, self.app)
        for theme in ("Light", "Dark"):
            with self.subTest(theme=theme):
                set_theme(theme, self.app)
                dialog = self.dialog(self.reinforcement(tie_layout="rect_octagonal", num_bars_2dir=4))
                dialog.show()
                self.app.processEvents()
                widget = dialog.preview_widget

                def render():
                    target = QImage(widget.size(), QImage.Format.Format_ARGB32)
                    target.fill(0)
                    painter = QPainter(target)
                    widget.render(painter)
                    painter.end()
                    return target

                with_ties = render()
                params = copy.deepcopy(widget.params)
                params["tie_geometry"]["paths"] = []
                widget.update_params(params)
                without_ties = render()
                self.assertFalse(with_ties.isNull())
                self.assertNotEqual(with_ties, without_ties)
                dialog.pending_reinforcement = None
                dialog.update_preview()
                self.assertEqual(self.geometry(dialog)["paths"], [])
                self.assertTrue(dialog.preview_reinforcement_legend.isHidden())
                self.assertTrue(dialog.preview_tie_note.isHidden())


if __name__ == "__main__":
    unittest.main()
