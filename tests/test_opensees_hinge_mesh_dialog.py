"""Offscreen checks for recorded OpenSees fiber cells and their linked response UI."""

import json
import math
import os
from pathlib import Path
import tempfile
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from matplotlib.backend_bases import MouseEvent
from matplotlib.collections import PolyCollection
from matplotlib.colors import to_rgba
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QPushButton

from app.dialogs.opensees_hinge_results_dialog import OpenSeesHingeResultsDialog, _build_geometry
from app.ui.theme import current_theme, set_theme


class _OutlineSection:
    name = "Tiny RC"
    reinforcement = None

    def get_shape_coords(self):
        return [(-0.2, -0.2), (0.2, -0.2), (0.2, 0.2), (-0.2, 0.2)]


class OpenSeesHingeMeshDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.fibers = [
            {"y": -x, "z": y, "area": 0.04, "material_tag": 101,
             "material_name": "Concrete04", "kind": "Concrete"}
            for y in (-0.1, 0.1) for x in (-0.1, 0.1)
        ]
        self.fibers.append({
            "y": -0.06, "z": 0.06, "area": math.pi * 0.02 ** 2 / 4,
            "material_tag": 201, "material_name": "ReinforcingSteel", "kind": "Rebar",
        })
        self.strains = np.array([[-0.0001, -0.0002, -0.0003, -0.0004, 0.0005],
                                 [-0.0002, -0.0004, -0.0006, -0.0008, 0.001]])
        self.stresses = self.strains * 1e10
        section = {"element_id": 1, "element_tag": 1, "section_index": 1,
                   "section_name": "Tiny RC", "integration": "Lobatto",
                   "fibers": self.fibers}
        result = {
            "status": "SUCCESS",
            "info": {"engine": "opensees", "type": "Nonlinear Static",
                     "opensees_hinge_sections": {"1:1": section}},
            "saved_states": [
                {"step": step + 1, "load_factor": (step + 1) / 2,
                 "hinge_states": {"1:1": {
                     "section_deformation": [0.0, 0.01 * step, 0.02 * step],
                     "section_force": [100.0, 200.0 * step, 300.0 * step],
                     "fiber_strain": self.strains[step].tolist(),
                     "fiber_stress": self.stresses[step].tolist(),
                 }}}
                for step in range(2)
            ],
        }
        path = self.directory / "beam_Cyclic_results.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        model = types.SimpleNamespace(sections={"Tiny RC": _OutlineSection()},
                                      elements={}, rebar_sizes=[])
        self.dialog = OpenSeesHingeResultsDialog(
            None, model, str(self.directory / "beam"), {"Cyclic": str(path)})
        self.addCleanup(self._close_dialog)
        self.assertEqual(self.dialog.status, "ok")
        self.dialog.show()
        self.dialog.tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.dialog.s_canvas.draw()
        # A pending resize relayout should not be mistaken for a selection zoom change.
        self.dialog._relayout_timer.stop()

    def _close_dialog(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.app.processEvents()

    def _click_map(self, point):
        scale = self.dialog._units()["L"]
        pixel = self.dialog.s_ax.transData.transform(np.asarray(point) * scale)
        event = MouseEvent("button_press_event", self.dialog.s_canvas, *pixel, button=1)
        self.assertIs(event.inaxes, self.dialog.s_ax)
        self.dialog._map_clicked(event)

    def _assert_selected_response(self, index):
        self.assertEqual(self.dialog._fiber_index, index)
        self.assertEqual(self.dialog.f_table.selectionModel().selectedRows()[0].row(), index)
        np.testing.assert_allclose(self.dialog._f_x, self.strains[:, index])
        np.testing.assert_allclose(self.dialog._f_y,
                                   self.stresses[:, index] * self.dialog._units()["S"])
        self.assertIn(f"Fiber {index + 1}", self.dialog.lbl_fiber.text())

    def test_section_details_and_warnings_are_clickable_with_visible_integrity_status(self):
        dlg = self.dialog
        self.assertEqual(dlg.tabs.tabText(0), "Section response")
        self.assertFalse(dlg.section_details.button.isChecked())
        self.assertTrue(dlg.section_details.label.isHidden())
        self.assertIn("ABCDE", dlg.section_details.text())
        self.assertIn("unavailable", dlg.lbl_limits.text())
        case = dlg._case()
        case["warnings"] = [f"Recorded warning {i}" for i in range(5)]
        dlg._update_header(case, dlg._section(), dlg._history(), dlg._units())
        self.assertFalse(dlg.lbl_warning.isHidden())
        self.assertFalse(dlg.warning_details.button.isChecked())
        self.assertIn("Recorded warning 4", dlg.warning_details.text())
        dlg.warning_details.button.setChecked(True)
        self.assertFalse(dlg.warning_details.label.isHidden())
        dlg.warning_details.button.setChecked(False)
        self.assertFalse(dlg.lbl_warning.isHidden())

    def test_small_window_scrolls_expanded_results_without_squashing_or_resetting_plots(self):
        dlg = self.dialog
        dlg.resize(1440, 1000)
        self.app.processEvents()
        self.app.processEvents()
        self.assertEqual(dlg.scroll_area.verticalScrollBar().maximum(), 0)
        dlg.resize(640, 480)
        case = dlg._case()
        case["warnings"] = [f"Recorded warning {i}" for i in range(12)]
        dlg._update_header(case, dlg._section(), dlg._history(), dlg._units())
        dlg.section_details.button.setChecked(True)
        dlg.warning_details.button.setChecked(True)
        for tab, canvases in ((0, (dlg.h_canvas,)), (1, (dlg.f_canvas, dlg.s_canvas))):
            dlg.tabs.setCurrentIndex(tab)
            self.app.processEvents()
            self.app.processEvents()
            dlg._relayout_timer.stop()
            self.assertEqual((dlg.width(), dlg.height()), (640, 480))
            self.assertGreater(dlg.scroll_area.verticalScrollBar().maximum(), 0)
            self.assertGreater(dlg.scroll_area.horizontalScrollBar().maximum(), 0)
            for canvas in canvases:
                self.assertGreaterEqual(canvas.height(), 240 if canvas is dlg.s_canvas else 300)
            self.assertGreaterEqual(dlg.f_table.height(), 150)
        dlg.f_table.selectRow(3)
        self.app.processEvents()
        dlg.s_canvas.draw()
        dlg._relayout_timer.stop()
        dlg.s_nav.user_zoomed = True
        limits = (dlg.s_ax.get_xlim(), dlg.s_ax.get_ylim())
        state = (dlg.combo_case.currentText(), dlg.combo_section.currentData(),
                 dlg.combo_units.currentText(), dlg.spin_step.value())
        map_key = dlg._map_key
        for bar in (dlg.scroll_area.verticalScrollBar(), dlg.scroll_area.horizontalScrollBar()):
            bar.setValue(bar.maximum())
        self.app.processEvents()
        self.assertEqual(state, (dlg.combo_case.currentText(), dlg.combo_section.currentData(),
                                 dlg.combo_units.currentText(), dlg.spin_step.value()))
        self._assert_selected_response(3)
        self.assertEqual(dlg._map_key, map_key)
        self.assertTrue(dlg.s_nav.user_zoomed)
        np.testing.assert_allclose(dlg.s_ax.get_xlim(), limits[0])
        np.testing.assert_allclose(dlg.s_ax.get_ylim(), limits[1])
        close = next(button for button in dlg.findChildren(QPushButton) if button.text() == "Close")
        self.assertFalse(dlg.scroll_area.isAncestorOf(close))
        self.assertTrue(dlg.rect().contains(close.mapTo(dlg, close.rect().bottomRight())))

    def test_wheel_scrolls_over_selectors_and_still_zooms_over_plot(self):
        dlg = self.dialog
        dlg.resize(640, 480)
        dlg.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.app.processEvents()

        def wheel(widget, point=None):
            point = point or widget.rect().center()
            event = QWheelEvent(QPointF(point), QPointF(widget.mapToGlobal(point)),
                                QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            self.app.sendEvent(widget, event)

        controls = (dlg.combo_case, dlg.combo_section, dlg.combo_units, dlg.combo_dof,
                    dlg.spin_step, dlg.slider_step)
        state = tuple(control.currentIndex() if hasattr(control, "currentIndex") else control.value()
                      for control in controls)
        bar = dlg.scroll_area.verticalScrollBar()
        for control in controls:
            bar.setValue(0)
            wheel(control)
            self.assertGreater(bar.value(), 0)
            self.assertEqual(state, tuple(control.currentIndex() if hasattr(control, "currentIndex")
                                         else control.value() for control in controls))
        dlg.tabs.setCurrentIndex(1)
        self.app.processEvents()
        dlg.f_canvas.draw()
        dlg._relayout_timer.stop()
        center = dlg.f_ax.bbox.get_points().mean(axis=0)
        point = QPoint(round(center[0]), round(dlg.f_canvas.height() - center[1]))
        before = np.diff(dlg.f_ax.get_xlim())[0]
        scroll_before = bar.value()
        wheel(dlg.f_canvas, point)
        self.assertTrue(dlg.f_nav.user_zoomed)
        self.assertGreater(np.diff(dlg.f_ax.get_xlim())[0], before)
        self.assertEqual(bar.value(), scroll_before)

    def test_concrete_and_bar_are_polygons_with_recorded_locations_and_areas(self):
        collections = [artist for artist in self.dialog.s_ax.collections
                       if isinstance(artist, PolyCollection)]
        self.assertEqual(sum(len(artist.get_paths()) for artist in collections), 5)
        geometry = self.dialog._geometry()
        for index, cell in enumerate(geometry["cells"]):
            self.assertIsNotNone(cell)
            np.testing.assert_allclose((cell.min(axis=0) + cell.max(axis=0)) / 2,
                                       [-self.fibers[index]["y"], self.fibers[index]["z"]],
                                       atol=1e-12)
            area = abs(np.dot(cell[:, 0], np.roll(cell[:, 1], -1))
                       - np.dot(cell[:, 1], np.roll(cell[:, 0], -1))) / 2
            # A tessellated bar circle keeps the physical radius; its polygon area converges to A.
            tolerance = self.fibers[index]["area"] * (0.002 if index == 4 else 1e-10)
            self.assertAlmostEqual(area, self.fibers[index]["area"], delta=tolerance)

    def test_click_inside_concrete_cell_away_from_centroid_selects_its_history(self):
        point = np.array([0.18, 0.18])
        pixel = self.dialog.s_ax.transData.transform(point)
        centers = self.dialog.s_ax.transData.transform(self.dialog._geometry()["xy"])
        self.assertGreater(np.min(np.linalg.norm(centers - pixel, axis=1)), 20)
        self._click_map(point)
        self._assert_selected_response(3)
        self.assertFalse(self.dialog._ring.get_visible())
        x, y = self.dialog._cell_outline.get_data()
        self.assertTrue(len(x) > 3 and len(y) > 3)

    def test_rebar_click_has_priority_and_repeat_click_selects_concrete_under_it(self):
        self._click_map((0.06, 0.06))
        self._assert_selected_response(4)
        self._click_map((0.06, 0.06))
        self._assert_selected_response(3)

    def test_units_scale_mesh_highlight_and_table_and_selection_preserves_zoom(self):
        self.dialog.combo_units.setCurrentText("N, mm, C")
        self.dialog.s_canvas.draw()
        self.dialog._relayout_timer.stop()
        self._click_map((0.18, 0.18))
        self._assert_selected_response(3)
        self.assertEqual(self.dialog.f_table.item(3, 3).text(), "100")
        self.assertEqual(self.dialog.f_table.item(3, 4).text(), "100")
        self.assertEqual(self.dialog.f_table.item(3, 5).text(), "40000")
        x, y = self.dialog._cell_outline.get_data()
        self.assertAlmostEqual(max(x) - min(x), 200.0)
        self.assertAlmostEqual(max(y) - min(y), 200.0)
        collections = [artist for artist in self.dialog.s_ax.collections
                       if isinstance(artist, PolyCollection)]
        concrete_vertices = np.concatenate([path.vertices for path in collections[0].get_paths()])
        np.testing.assert_allclose(concrete_vertices.min(axis=0), [-200.0, -200.0])
        np.testing.assert_allclose(concrete_vertices.max(axis=0), [200.0, 200.0])
        self.dialog.s_ax.set_xlim(-125.0, 125.0)
        self.dialog.s_ax.set_ylim(-125.0, 125.0)
        self.dialog.s_canvas.draw()
        limits = (self.dialog.s_ax.get_xlim(), self.dialog.s_ax.get_ylim())
        self.dialog.s_nav.user_zoomed = True
        self.dialog.f_table.selectRow(0)
        self._assert_selected_response(0)
        self.assertTrue(self.dialog.s_nav.user_zoomed)
        np.testing.assert_allclose(self.dialog.s_ax.get_xlim(), limits[0])
        np.testing.assert_allclose(self.dialog.s_ax.get_ylim(), limits[1])

    def test_legend_swatches_match_actual_mesh_colors_in_both_themes(self):
        original_theme = current_theme()
        self.addCleanup(set_theme, original_theme)
        for theme in ("Light", "Dark"):
            set_theme(theme)
            self.app.processEvents()
            self.dialog._render()
            self.dialog.s_canvas.draw()
            collections = [artist for artist in self.dialog.s_ax.collections
                           if isinstance(artist, PolyCollection)]
            legend = self.dialog.s_ax.get_legend()
            handles = dict(zip((text.get_text() for text in legend.get_texts()),
                               legend.legend_handles))
            np.testing.assert_allclose(handles["Concrete04"].get_facecolor(),
                                       collections[0].get_facecolors()[0], atol=1e-12)
            np.testing.assert_allclose(to_rgba(handles["ReinforcingSteel (rebar)"].get_markerfacecolor()),
                                       collections[1].get_facecolors()[0], atol=1e-12)
            self.assertEqual(collections[0].get_facecolors()[0, 3], 1.0)

    def test_centroid_toggle_preserves_history_zoom_and_recorded_positions(self):
        button = self.dialog.btn_centroids
        self.assertTrue(button.isCheckable())
        self.assertFalse(button.isChecked())
        self.assertFalse(self.dialog._centroid_markers.get_visible())
        np.testing.assert_allclose(self.dialog._centroid_markers.get_offsets(),
                                   self.dialog._geometry()["xy"], atol=1e-12)
        self.dialog.s_ax.set_xlim(-0.125, 0.125)
        self.dialog.s_ax.set_ylim(-0.125, 0.125)
        self.dialog.s_canvas.draw()
        limits = (self.dialog.s_ax.get_xlim(), self.dialog.s_ax.get_ylim())
        self.dialog.s_nav.user_zoomed = True
        map_key = self.dialog._map_key
        mesh = [artist for artist in self.dialog.s_ax.collections
                if isinstance(artist, PolyCollection)]
        history = (self.dialog._f_x.copy(), self.dialog._f_y.copy())
        button.click()
        self.assertTrue(self.dialog._centroid_markers.get_visible())
        self.assertEqual(self.dialog._map_key, map_key)
        self.assertEqual([artist for artist in self.dialog.s_ax.collections
                          if isinstance(artist, PolyCollection)], mesh)
        self.assertTrue(self.dialog.s_nav.user_zoomed)
        np.testing.assert_allclose(self.dialog.s_ax.get_xlim(), limits[0])
        np.testing.assert_allclose(self.dialog.s_ax.get_ylim(), limits[1])
        np.testing.assert_array_equal(self.dialog._f_x, history[0])
        np.testing.assert_array_equal(self.dialog._f_y, history[1])
        self.dialog.combo_units.setCurrentText("N, mm, C")
        self.dialog.s_canvas.draw()
        self.assertTrue(button.isChecked())
        self.assertTrue(self.dialog._centroid_markers.get_visible())
        np.testing.assert_allclose(self.dialog._centroid_markers.get_offsets(),
                                   self.dialog._geometry()["xy"] * 1000.0, atol=1e-10)
        button.click()
        self.assertFalse(self.dialog._centroid_markers.get_visible())

    def test_available_confinement_is_visible_without_a_hide_control(self):
        self.assertFalse(hasattr(self.dialog, "chk_hide_reinf"))
        geometry = self.dialog._geometry()
        tie = np.array([[-.16, -.16], [.16, -.16], [.16, .16], [-.16, .16]])
        geometry["tie"] = tie.tolist()
        self.dialog._map_key = None
        self.dialog._rebuild_map(self.dialog._case(), self.dialog._section(),
                                 self.dialog._units(), self.dialog._fiber_index)
        confinement = [patch for patch in self.dialog.s_ax.patches
                       if patch.get_linestyle() == "--"]
        self.assertEqual(len(confinement), 1)
        self.assertTrue(confinement[0].get_visible())
        np.testing.assert_allclose(confinement[0].get_xy()[:-1], tie, atol=1e-12)
        concrete = next(artist for artist in self.dialog.s_ax.collections
                        if isinstance(artist, PolyCollection))
        self.assertGreater(confinement[0].get_zorder(), concrete.get_zorder())

    def test_circular_confinement_uses_the_tie_centerline_radius(self):
        class CircularSection:
            name = "Tiny RC"
            d = .4
            reinforcement = types.SimpleNamespace(clear_cover=.03, tie_bar_size="tie")

            def get_shape_coords(self):
                angles = np.linspace(0.0, 2.0 * math.pi, 32, endpoint=False)
                return list(zip(.2 * np.cos(angles), .2 * np.sin(angles)))

        model = types.SimpleNamespace(sections={"Tiny RC": CircularSection()}, elements={},
                                      rebar_sizes=[{"id": "tie", "diameter": .01}])
        geometry = _build_geometry(model, self.dialog._section())
        self.assertIsNotNone(geometry["tie"])
        points = np.asarray(geometry["tie"])
        self.assertGreaterEqual(len(points), 16)
        np.testing.assert_allclose(np.linalg.norm(points, axis=1), .165, atol=1e-12)


if __name__ == "__main__":
    unittest.main()
