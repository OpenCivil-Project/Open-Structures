"""Hoop topology, saved geometry, and the linked recorded-fiber overlay."""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from matplotlib.collections import PolyCollection
from PyQt6.QtWidgets import QApplication

from app.dialogs.opensees_hinge_results_dialog import OpenSeesHingeResultsDialog, _build_geometry
from app.ui.theme import current_theme, set_theme
from core.properties import RectangularSection, ReinforcementData
from core.reinforcement_geometry import section_tie_geometry


def _rectangle(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


class RecordedTieGeometryTests(unittest.TestCase):
    def setUp(self):
        self.section = RectangularSection("RC", None, .4, .6)
        self.section.reinforcement = ReinforcementData(
            clear_cover=.025, long_bar_size="L", tie_bar_size="T",
            num_bars_2dir=5, num_bars_3dir=4, num_ties_2dir=2, num_ties_3dir=2)
        self.model = SimpleNamespace(sections={"RC": self.section}, elements={},
                                     rebar_sizes=[{"id": "T", "diameter": .01},
                                                  {"id": "L", "diameter": .02}])
        self.record = {"section_name": "RC", "element_id": 1,
                       "fibers": [{"y": 0., "z": 0., "area": .01,
                                   "material_tag": 1, "kind": "Core concrete"}]}

    def test_ro_octagon_uses_actual_opensees_face_counts(self):
        self.section.reinforcement.tie_layout = "rect_octagonal"
        before = copy.deepcopy(self.section.reinforcement.to_dict())
        geometry = _build_geometry(self.model, self.record)
        self.assertEqual(len(geometry["ties"]), 2)
        self.assertEqual(len(geometry["ties"][1]), 9)
        np.testing.assert_allclose(geometry["ties"][0][0], [-.27, -.17])
        # Four horizontal intervals along local2, three vertical intervals along local3.
        np.testing.assert_allclose(geometry["ties"][1][0], [-.27, -.085])
        np.testing.assert_allclose(geometry["ties"][1][2], [-.09, .17])
        self.assertEqual(geometry["segments"], [])
        self.assertIn("Current model geometry (older results)", geometry["geometry_note"])
        self.assertIn("RO:", geometry["geometry_note"])
        self.assertEqual(self.section.reinforcement.to_dict(), before)

    def test_ri_draws_only_the_explicit_overlapping_hoops(self):
        reinforcement = self.section.reinforcement
        reinforcement.tie_layout = "rect_interlocking"
        reinforcement.tie_paths = [_rectangle(0, 0, .255, .54), _rectangle(.085, 0, .34, .54)]
        before = copy.deepcopy(reinforcement.tie_paths)
        geometry = _build_geometry(self.model, self.record)
        self.assertEqual(len(geometry["ties"]), 2)
        np.testing.assert_allclose(np.min(geometry["ties"][0], axis=0), [-.27, -.17])
        np.testing.assert_allclose(np.max(geometry["ties"][0], axis=0), [.27, .085])
        np.testing.assert_allclose(np.min(geometry["ties"][1], axis=0), [-.27, -.085])
        np.testing.assert_allclose(np.max(geometry["ties"][1], axis=0), [.27, .17])
        self.assertEqual(geometry["segments"], [])
        self.assertIn("RI:", geometry["geometry_note"])
        self.assertEqual(reinforcement.tie_paths, before)

    def test_rectangular_cross_ties_follow_supported_bar_stations(self):
        reinforcement = self.section.reinforcement
        reinforcement.num_bars_3dir = 5
        reinforcement.num_ties_3dir = reinforcement.num_ties_2dir = 3
        reinforcement.tie_supported_x = [0, 1, 4]
        geometry = _build_geometry(self.model, self.record)
        self.assertEqual(len(geometry["ties"]), 1)
        self.assertEqual(len(geometry["segments"]), 2)
        # x support1 of five lies at -0.25 of the 0.51m longitudinal-bar span.
        np.testing.assert_allclose(geometry["segments"][0], [[-.1275, -.17], [-.1275, .17]])
        np.testing.assert_allclose(geometry["segments"][1], [[-.27, 0], [.27, 0]])
        self.assertIn("schematic", geometry["geometry_note"])

    def test_run_snapshot_survives_section_edits_and_missing_model_section(self):
        self.section.reinforcement.tie_layout = "rect_octagonal"
        self.record["reinforcement_geometry"] = {
            "outline": self.section.get_shape_coords(),
            "rebars": [[.05, -.1, .02]],
            "ties": section_tie_geometry({"type": "rectangular", "b": .4, "h": .6},
                                         self.section.reinforcement, {"T": .01, "L": .02}),
            "confinement_model": "SaatciogluRazvi", "concrete_model": "Concrete04"}
        before = copy.deepcopy(self.record)
        self.section.b, self.section.h = 1., 1.5
        self.section.reinforcement.clear_cover = .1
        geometry = _build_geometry(self.model, self.record)
        absent = _build_geometry(SimpleNamespace(sections={}, elements={}), self.record)
        self.assertTrue(geometry["saved_geometry"])
        self.assertIn("Saved analysis geometry", geometry["geometry_note"])
        self.assertIn("Saatcioglu", geometry["geometry_note"])
        np.testing.assert_allclose(np.max(geometry["outline"], axis=0), [.3, .2])
        np.testing.assert_allclose(geometry["rebars"], [[-.1, .05, .02]])
        for key in ("outline", "rebars", "ties", "segments"):
            self.assertEqual(geometry[key], absent[key])
        self.assertEqual(self.record, before)

    def test_missing_ri_paths_are_identified_without_fabricating_inner_hoops(self):
        self.section.reinforcement.tie_layout = "rect_interlocking"
        geometry = _build_geometry(self.model, self.record)
        self.assertEqual(len(geometry["ties"]), 1)
        self.assertIn("undefined", geometry["geometry_note"])

    def test_corrupt_saved_overlay_keeps_recorded_fibers_without_using_current_model(self):
        for malformed in ({"paths": None, "segments": None},
                          {"paths": 123, "segments": {}},
                          {"paths": [[None]], "segments": [[[0, 0], [1, 1], [2, 2]]]},
                          None):
            with self.subTest(ties=malformed):
                self.record["reinforcement_geometry"] = {
                    "outline": None, "rebars": [[0, 0, -.02]], "ties": malformed}
                geometry = _build_geometry(self.model, self.record)
                self.assertEqual(geometry["outline"], [])
                self.assertEqual(geometry["rebars"], [])
                self.assertEqual(geometry["ties"], [])
                self.assertEqual(geometry["segments"], [])
                self.assertEqual(geometry["kind"], ["Core concrete"])
                np.testing.assert_allclose(geometry["xy"], [[0, 0]])
                self.assertIn("Saved reinforcement geometry is incomplete", geometry["geometry_note"])
        geometry = _build_geometry(SimpleNamespace(sections=[], elements=[]), self.record)
        self.assertEqual(len(geometry["xy"]), 1)


class RecordedTieOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.fibers = [{"y": -x, "z": y, "area": .04, "material_tag": 1,
                        "material_name": "Concrete04", "kind": "Core concrete"}
                       for y in (-.1, .1) for x in (-.1, .1)]
        self.fibers.append({"y": -.06, "z": .06, "area": math.pi * .02 ** 2 / 4,
                            "material_tag": 2, "material_name": "Steel", "kind": "Rebar"})
        self.paths = [_rectangle(-.16, -.16, .12, .16), _rectangle(-.12, -.16, .16, .16)]
        self.segments = [[[-.16, 0], [.16, 0]], [[0, -.16], [0, .16]]]
        section = {"section_name": "Saved RC", "element_id": 1, "element_tag": 1,
                   "section_index": 1, "integration": "Lobatto", "fibers": self.fibers,
                   "reinforcement_geometry": {
                       "outline": _rectangle(-.2, -.2, .2, .2), "rebars": [[.06, .06, .02]],
                       "ties": {"paths": self.paths, "segments": self.segments,
                                "layout": "rect_interlocking", "note": "Schematic cross-ties."},
                       "confinement_model": "Mander", "concrete_model": "Concrete04"}}
        self.strains = np.array([[-.001, -.002, -.003, -.004, .001],
                                 [-.002, -.004, -.006, -.008, .002]])
        self.stresses = self.strains * 1e10
        data = {"status": "SUCCESS",
                "info": {"engine": "opensees", "type": "Nonlinear Static",
                         "opensees_hinge_sections": {"1:1": section}},
                "saved_states": [{"step": index + 1, "load_factor": (index + 1) / 2,
                                  "hinge_states": {"1:1": {
                                      "section_force": [100., 200., 300.],
                                      "section_deformation": [0., .01, .02],
                                      "fiber_strain": self.strains[index].tolist(),
                                      "fiber_stress": self.stresses[index].tolist()}}}
                                 for index in range(2)]}
        path = Path(self.temporary.name) / "saved_results.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.dialog = OpenSeesHingeResultsDialog(None, SimpleNamespace(sections={}, elements={}),
                                                str(path.with_suffix("")), {"Cyclic": str(path)})
        self.addCleanup(self._close)
        self.dialog.show()
        self.dialog.tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.dialog.s_canvas.draw()
        self.dialog._relayout_timer.stop()

    def _close(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.app.processEvents()

    def _assert_coordinates(self, scale):
        self.assertEqual(len(self.dialog._tie_artists), 4)
        for artist, path in zip(self.dialog._tie_artists[:2], self.paths):
            expected = np.array(path)[:, ::-1] * scale
            np.testing.assert_allclose(artist.get_xy(), np.vstack((expected, expected[0])), atol=1e-10)
        for artist, segment in zip(self.dialog._tie_artists[2:], self.segments):
            np.testing.assert_allclose(np.asarray(artist.get_data()).T,
                                       np.array(segment)[:, ::-1] * scale, atol=1e-10)

    def test_every_closed_hoop_and_cross_tie_is_visible_over_concrete(self):
        self.assertTrue(self.dialog.chk_show_ties.isChecked())
        self.assertTrue(self.dialog.chk_show_ties.isEnabled())
        self._assert_coordinates(1.)
        self.assertTrue(all(artist.get_visible() for artist in self.dialog._tie_artists))
        concrete = next(a for a in self.dialog.s_ax.collections if isinstance(a, PolyCollection))
        self.assertTrue(all(a.get_zorder() > concrete.get_zorder() for a in self.dialog._tie_artists))
        self.assertIn("Saved analysis geometry", self.dialog.lbl_geometry.text())
        self.assertIn("Mander uses tie layout and counts", self.dialog.lbl_geometry.text())
        self.assertIn("RI:", self.dialog.lbl_geometry.text())
        self.assertEqual(self.dialog.s_ax.get_legend().get_texts()[-1].get_text(), "Ties")

    def test_hide_toggle_preserves_selection_history_zoom_and_mesh(self):
        dialog = self.dialog
        dialog.f_table.selectRow(3)
        dialog.s_ax.set_xlim(-.1, .1)
        dialog.s_ax.set_ylim(-.1, .1)
        dialog.s_canvas.draw()
        dialog.s_nav.user_zoomed = True
        limits = (dialog.s_ax.get_xlim(), dialog.s_ax.get_ylim())
        artists = list(dialog._tie_artists)
        collections = list(dialog.s_ax.collections)
        legend = dialog.s_ax.get_legend()
        history = (dialog._f_x.copy(), dialog._f_y.copy())
        key = dialog._map_key
        dialog.chk_show_ties.click()
        dialog.s_canvas.draw()
        self.assertFalse(any(a.get_visible() for a in artists))
        self.assertEqual(legend.get_texts()[-1].get_text(), "Ties (hidden)")
        self.assertEqual(dialog._map_key, key)
        self.assertEqual(dialog._tie_artists, artists)
        self.assertEqual(list(dialog.s_ax.collections), collections)
        self.assertIs(dialog.s_ax.get_legend(), legend)
        self.assertEqual(dialog._fiber_index, 3)
        self.assertEqual(dialog.f_table.selectionModel().selectedRows()[0].row(), 3)
        self.assertTrue(dialog.s_nav.user_zoomed)
        np.testing.assert_allclose(dialog.s_ax.get_xlim(), limits[0])
        np.testing.assert_allclose(dialog.s_ax.get_ylim(), limits[1])
        np.testing.assert_array_equal(dialog._f_x, history[0])
        np.testing.assert_array_equal(dialog._f_y, history[1])
        dialog.chk_show_ties.click()
        self.assertTrue(all(a.get_visible() for a in artists))

    def test_hide_setting_and_topology_survive_units_and_both_themes(self):
        original = current_theme()
        self.addCleanup(set_theme, original)
        self.dialog.chk_show_ties.setChecked(False)
        self.dialog.combo_units.setCurrentText("N, mm, C")
        for theme in ("Light", "Dark"):
            set_theme(theme)
            self.app.processEvents()
            self.dialog.s_canvas.draw()
            self._assert_coordinates(1000.)
            self.assertFalse(self.dialog.chk_show_ties.isChecked())
            self.assertFalse(any(a.get_visible() for a in self.dialog._tie_artists))
            self.dialog.chk_show_ties.setChecked(True)
            self.assertTrue(all(a.get_visible() for a in self.dialog._tie_artists))
            self.dialog.chk_show_ties.setChecked(False)


if __name__ == "__main__":
    unittest.main()
