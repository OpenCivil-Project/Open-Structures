"""Offscreen step navigation/playback checks without an OpenGL context."""

from contextlib import ExitStack
from copy import deepcopy
import importlib
import os
import unittest
from unittest.mock import patch

import numpy as np
from numpy.testing import assert_allclose

from test_solid_results import fixture, phase_fixture


class FakeMeshItem:
    instances = []

    def __init__(self, **values):
        self.opts = dict(values)
        self.updates = 0
        self.visible = True
        type(self).instances.append(self)

    def setMeshData(self, **values):
        self.opts.update(values)
        self.updates += 1

    def setGLOptions(self, value):
        self.gl_options = value

    def setVisible(self, visible):
        self.visible = visible


class FakeLineItem:
    def __init__(self, **values):
        self.updates = 0
        self.setData(**values)

    def setData(self, **values):
        self.updates += 1
        for name, value in values.items():
            setattr(self, name, value)


def history(count=4, phase=False):
    dm, result = phase_fixture() if phase else fixture()
    steps = []
    for index in range(count):
        fraction = (index+1)/count
        records = deepcopy(result.element_results)
        bars = deepcopy(result.reinforcement_results)
        for q, point in enumerate(records[0]["integration_points"]):
            point["stress"][0] = (index+1)*(q+1)*10.
            point["strain"][0] = fraction*.004
            point["tensile_damage"] = fraction
        for q, point in enumerate(bars[0]["integration_points"]):
            point["stress"] = (index+1)*(q+1)*100.
            point["strain"] = fraction*(q+1)*.002
        steps.append(dict(case_name="LOAD" if index < count//2 else "REVERSE",
            load_factor=fraction, path_factor=fraction,
            control_displacement=-fraction*.001, iterations=index+1,
            displacements=(result.displacements*fraction).tolist(),
            element_results=records, reinforcement_results=bars))
    return dm, result, steps


class OffscreenViewerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PyQt6.QtCore import Qt
            from PyQt6.QtTest import QTest
            from PyQt6.QtWidgets import QApplication, QWidget
            import pyqtgraph as pg
            cls.module = importlib.import_module("core.solver.solid_elements.solid_results_viewer")
        except ImportError as exc:
            raise unittest.SkipTest(f"Qt viewer dependencies unavailable: {exc}")
        cls.application = QApplication.instance() or QApplication([])
        cls.Qt, cls.QTest = Qt, QTest

        class FakeView(QWidget):
            def __init__(self):
                super().__init__()
                self.items = []
                self.added = 0
                self.removed = 0
                self.opts = dict(center=pg.Vector(0., 0., 0.), distance=3.,
                                 elevation=25., azimuth=-120., fov=60.)

            def setBackgroundColor(self, value):
                self.background = value

            def addItem(self, item):
                if item not in self.items:
                    self.items.append(item)
                self.added += 1

            def removeItem(self, item):
                self.items.remove(item)
                self.removed += 1

        cls.fake_view = FakeView

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(self.module.gl, "GLViewWidget", self.fake_view))
        self.stack.enter_context(patch.object(self.module, "GLMeshItem", FakeMeshItem))
        self.stack.enter_context(patch.object(self.module.gl, "GLLinePlotItem", FakeLineItem))
        FakeMeshItem.instances = []

    def viewer(self, count=4, phase=False, steps=None):
        dm, result, snapshots = history(count, phase)
        if steps is not None:
            snapshots = steps
        final = snapshots[-1] if snapshots and "element_results" in snapshots[-1] else None
        viewer = self.module.SolidResultsViewer(dm,
            final["element_results"] if final else result.element_results,
            U_full=final["displacements"] if final else result.displacements,
            reinforcement_results=final.get("reinforcement_results", []) if final else result.reinforcement_results,
            steps=snapshots)
        self.addCleanup(viewer.close)
        return viewer


class StepControlsTests(OffscreenViewerTestCase):
    def test_controls_exist_only_for_multiple_usable_snapshots(self):
        multiple = self.viewer()
        self.assertIsNot(multiple.slider, multiple.step_slider)
        self.assertEqual((multiple.step_slider.minimum(), multiple.step_slider.maximum()), (0, 3))
        self.assertEqual(multiple.step_slider.value(), 3)
        self.assertFalse(multiple.step_controls.isHidden())
        for steps in ([], [{"load_factor": .5}], history(1)[2]):
            with self.subTest(steps=len(steps)):
                single = self.viewer(steps=steps)
                self.assertIsNone(single.step_slider)
                self.assertIsNone(single.step_controls)
                self.assertIsNone(single.play_button)
                self.assertEqual(single.slider.maximum(), 500)
                self.assertEqual(single.slider.value(), 0)
                if len(single._history_steps) == 1:
                    self.assertEqual(single.step_combo.count(), 1)
                else:
                    self.assertIsNone(single.step_combo)

    def test_slider_combo_two_way_sync_renders_each_new_snapshot_once(self):
        viewer = self.viewer()
        with patch.object(viewer, "_render", wraps=viewer._render) as render:
            viewer.step_slider.setValue(1)
            self.assertEqual(viewer.step_combo.currentIndex(), 1)
            self.assertEqual(viewer._active_step_index, 1)
            self.assertEqual(render.call_count, 1)
            viewer.step_combo.setCurrentIndex(2)
            self.assertEqual(viewer.step_slider.value(), 2)
            self.assertEqual(viewer._active_step_index, 2)
            self.assertEqual(render.call_count, 2)
            viewer._on_step_changed(2)
            self.assertEqual(render.call_count, 2)
            viewer._on_step_changed(-1)
            viewer._on_step_changed(4)
            self.assertEqual(viewer._active_step_index, 2)
        assert_allclose(viewer.U_full, viewer._history_steps[2][1]["displacements"])

    def test_labels_include_original_saved_number_case_multiplier_path_and_control(self):
        viewer = self.viewer()
        viewer.step_slider.setValue(1)
        text = viewer.step_label.text()
        self.assertIn("LOAD", text)
        self.assertIn("Saved state 2", text)
        self.assertIn("0.5", text)
        self.assertIn("path", text.lower())
        self.assertIn("-0.0005", text)
        viewer.next_step_button.click()
        self.assertEqual(viewer._active_step_index, 2)
        self.assertIn("REVERSE", viewer.step_label.text())
        self.assertIn(viewer._step_label(*viewer._history_steps[2]), viewer.stats_label.text())

    def test_single_state_rich_metadata_keeps_original_combo_and_stats_label(self):
        snapshots = history(1)[2]
        snapshots[0].update(case_name="ONLY", load_factor=.25, path_factor=.7,
            load_multiplier=.8, **{"lambda": .6}, control_displacement=-.002, iterations=3)
        viewer = self.viewer(steps=snapshots)
        expected = "ONLY / Saved state 1: factor 0.25; iterations 3; control -0.002 m"
        self.assertEqual(viewer._step_label(0, snapshots[0]), expected)
        self.assertEqual(viewer.step_combo.currentText(), expected)
        self.assertTrue(viewer.stats_label.text().startswith(expected))
        self.assertIsNone(viewer.step_controls)

    def test_previous_next_and_keyboard_stop_at_bounds(self):
        viewer = self.viewer()
        self.assertFalse(viewer.next_step_button.isEnabled())
        viewer.previous_step_button.click()
        self.assertEqual(viewer.step_slider.value(), 2)
        viewer.step_slider.setValue(0)
        self.assertFalse(viewer.previous_step_button.isEnabled())
        viewer._step_by(-1)
        self.assertEqual(viewer.step_slider.value(), 0)
        viewer.show()
        viewer.activateWindow()
        viewer.setFocus()
        self.application.processEvents()
        self.QTest.keyClick(viewer, self.Qt.Key.Key_Right)
        self.assertEqual(viewer.step_slider.value(), 1)
        self.QTest.keyClick(viewer, self.Qt.Key.Key_Left)
        self.assertEqual(viewer.step_slider.value(), 0)
        self.QTest.keyClick(viewer, self.Qt.Key.Key_Space)
        self.assertTrue(viewer._playback_timer.isActive())
        self.QTest.keyClick(viewer, self.Qt.Key.Key_Space)
        self.assertFalse(viewer._playback_timer.isActive())

    def test_scrubbing_preserves_component_scale_camera_cut_and_element_selection(self):
        viewer = self.viewer()
        viewer.combo.setCurrentText("sxx")
        viewer.slider.setValue(7)
        viewer.cut_enabled, viewer.cut_axis, viewer.cut_value = True, 1, .75
        viewer._selected_elem_idx = 0
        viewer._update_highlight()
        center = viewer.gl_view.opts["center"]
        viewer.gl_view.opts.update(distance=8.5, elevation=12., azimuth=17.)
        viewer.step_slider.setValue(0)
        self.assertEqual(viewer.combo.currentText(), "sxx")
        self.assertEqual(viewer.slider.value(), 7)
        self.assertEqual(viewer.scale_factor, 7.)
        self.assertEqual((viewer.cut_enabled, viewer.cut_axis, viewer.cut_value), (True, 1, .75))
        self.assertIs(viewer.gl_view.opts["center"], center)
        self.assertEqual([viewer.gl_view.opts[key] for key in ("distance", "elevation", "azimuth")], [8.5, 12., 17.])
        self.assertEqual(viewer._selected_elem_idx, 0)
        self.assertIsNotNone(viewer._highlight_item)
        assert_allclose(viewer.current_verts, viewer.base_verts+viewer.delta_verts*7)
        self.assertIn("Saved state 1", viewer.stats_label.text())

    def test_zero_valued_cut_plane_is_not_replaced_by_the_model_maximum(self):
        viewer = self.viewer()
        viewer.cut_enabled, viewer.cut_axis, viewer.cut_value = True, 1, 0.
        viewer._render("sxx")
        self.assertEqual(viewer.cut_value, 0.)
        vertices, faces = viewer.base_verts.copy(), viewer.faces.copy()
        viewer.step_slider.setValue(0)
        self.assertEqual((viewer.cut_enabled, viewer.cut_axis, viewer.cut_value), (True, 1, 0.))
        assert_allclose(viewer.base_verts, vertices)
        np.testing.assert_array_equal(viewer.faces, faces)

    def test_selected_element_query_tracks_current_stress_and_displacement(self):
        viewer = self.viewer()
        viewer.combo.setCurrentText("sxx")
        viewer._selected_elem_idx = 0
        viewer._update_element_query()
        final_text = viewer._query_lbl.text()
        self.assertIn("6.6667e+01", final_text)
        self.assertIn("Avg Disp", final_text)
        viewer.step_slider.setValue(0)
        self.assertEqual(viewer._selected_elem_idx, 0)
        first_text = viewer._query_lbl.text()
        self.assertIn("1.6667e+01", first_text)
        self.assertIn("Avg Disp", first_text)
        self.assertNotEqual(first_text, final_text)

    def test_deflection_slider_keeps_native_arrow_keys(self):
        viewer = self.viewer()
        viewer.step_slider.setValue(0)
        viewer.slider.setValue(7)
        viewer.show()
        viewer.activateWindow()
        viewer.slider.setFocus()
        self.application.processEvents()
        self.QTest.keyClick(viewer.slider, self.Qt.Key.Key_Right)
        self.assertEqual(viewer.slider.value(), 8)
        self.assertEqual(viewer.step_slider.value(), 0)
        self.assertEqual(viewer._active_step_index, 0)
        self.QTest.keyClick(viewer.slider, self.Qt.Key.Key_Left)
        self.assertEqual(viewer.slider.value(), 7)
        self.assertEqual(viewer._active_step_index, 0)

    def test_play_pause_restart_and_timer_stop_at_final_state(self):
        viewer = self.viewer()
        with patch.object(self.module.time, "monotonic", return_value=10.) as clock:
            viewer.play_button.click()
            self.assertEqual(viewer.step_slider.value(), 0)
            self.assertTrue(viewer._playback_timer.isActive())
            self.assertIn("Pause", viewer.play_button.text())
            clock.return_value = 10.5
            viewer._playback_timer.timeout.emit()
            self.assertEqual(viewer.step_slider.value(), 1)
            viewer.play_button.click()
            self.assertFalse(viewer._playback_timer.isActive())
            self.assertIn("Play", viewer.play_button.text())
            viewer.play_button.click()
            clock.return_value = 12.
            viewer._advance_playback()
            self.assertEqual(viewer.step_slider.value(), 3)
            self.assertFalse(viewer._playback_timer.isActive())
            viewer.play_button.click()
            self.assertEqual(viewer.step_slider.value(), 0)
            self.assertTrue(viewer._playback_timer.isActive())

    def test_overdue_playback_skips_snapshots_without_queuing_renders(self):
        viewer = self.viewer(count=6)
        with patch.object(self.module.time, "monotonic", return_value=20.) as clock:
            viewer._toggle_playback()
            clock.return_value = 21.76
            with patch.object(viewer, "_apply_step_snapshot", wraps=viewer._apply_step_snapshot) as apply:
                with patch.object(viewer, "_render", wraps=viewer._render) as render:
                    viewer._advance_playback()
                    self.assertEqual(viewer._active_step_index, 3)
                    self.assertEqual(apply.call_count, 1)
                    self.assertEqual(render.call_count, 1)
                    viewer._advance_playback()
                    self.assertEqual(apply.call_count, 1)
            clock.return_value = 24.
            viewer._advance_playback()
            self.assertEqual(viewer._active_step_index, 5)
            self.assertFalse(viewer._playback_timer.isActive())

    def test_nested_timer_delivery_during_render_does_not_start_another_render(self):
        viewer = self.viewer(count=6)
        with patch.object(self.module.time, "monotonic", return_value=40.) as clock:
            viewer._toggle_playback()
            clock.return_value = 40.5
            original_render = viewer._render

            def slow_render(component):
                clock.return_value = 41.
                viewer._advance_playback()
                return original_render(component)

            with patch.object(viewer, "_render", side_effect=slow_render) as render:
                viewer._advance_playback()
                self.assertEqual(viewer._active_step_index, 1)
                self.assertEqual(render.call_count, 1)

    def test_speed_selector_changes_saved_step_rate_and_manual_seek_rebases_time(self):
        viewer = self.viewer(count=6)
        with patch.object(self.module.time, "monotonic", return_value=30.) as clock:
            self.assertAlmostEqual(viewer._playback_interval_seconds(), .5)
            viewer.playback_speed_combo.setCurrentText("2x")
            self.assertAlmostEqual(viewer._playback_interval_seconds(), .25)
            viewer.playback_speed_combo.setCurrentText("4x")
            self.assertAlmostEqual(viewer._playback_interval_seconds(), .125)
            viewer._toggle_playback()
            clock.return_value = 30.8
            viewer.step_slider.setValue(1)
            viewer._advance_playback()
            self.assertEqual(viewer._active_step_index, 1)
            clock.return_value = 30.925
            viewer._advance_playback()
            self.assertEqual(viewer._active_step_index, 2)

    def test_closing_viewer_stops_playback_timer(self):
        viewer = self.viewer()
        viewer._toggle_playback()
        self.assertTrue(viewer._playback_timer.isActive())
        viewer.close()
        self.assertFalse(viewer._playback_timer.isActive())


if __name__ == "__main__":
    unittest.main()
