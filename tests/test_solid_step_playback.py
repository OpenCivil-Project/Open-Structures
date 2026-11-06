"""Offscreen step navigation/playback checks without an OpenGL context."""

from contextlib import ExitStack
from copy import deepcopy
import importlib
import importlib.util
import os
from pathlib import Path
import sys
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


def native_history(identifier=1, display_identifier=1):
    from core.solver.solid_elements.materials import LinearElastic3D
    from core.solver.solid_elements.nonlinear_element import NonlinearTet10
    from core.solver.solid_elements.result_snapshots import DeferredList, SnapshotStep, element_snapshots
    dm, _ = fixture()
    dm.elements[0]["id"] = display_identifier
    element = NonlinearTet10(dm.elements[0]["coords"], LinearElastic3D(30e9, .2), "four")
    snapshots, deferred, displacement_arrays = [], [], []
    for index in range(4):
        displacement = (dm.elements[0]["coords"]*.0001*(index+1)).ravel()
        element.commit(element.evaluate_trial(displacement))
        records = element_snapshots([element], [identifier])
        vector = DeferredList(displacement)
        deferred.append(records)
        displacement_arrays.append(vector)
        snapshots.append(SnapshotStep(load_factor=(index+1)/4,
            displacements=vector, element_results=records))
    return dm, snapshots, deferred, displacement_arrays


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


class StepRangeGeometryTests(OffscreenViewerTestCase):
    def test_locked_ip_range_is_global_cached_and_keeps_current_step_stats(self):
        viewer = self.viewer()
        viewer.combo.setCurrentText("sxx")
        self.assertFalse(viewer.colour_range_lock.isChecked())
        self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (40., 80.))
        with patch.object(self.module, "result_component_values", wraps=self.module.result_component_values) as extract:
            viewer.colour_range_lock.setChecked(True)
            self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (10., 80.))
            calls = extract.call_count
            self.assertEqual(viewer._global_component_range("sxx"), (10., 80.))
            self.assertEqual(viewer._global_component_range("sxx"), (10., 80.))
            self.assertEqual(extract.call_count, calls)
            viewer.step_slider.setValue(0)
            self.assertLessEqual(extract.call_count, calls+1)
            self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (10., 80.))
            self.assertIn("IP Min: 1.000e+01", viewer.stats_label.text())
            self.assertIn("IP Max: 2.000e+01", viewer.stats_label.text())
            expected, _, _ = self.module.stress_to_colors([50./3], vmin=10., vmax=80.)
            assert_allclose(viewer.colors, np.tile(expected[0], (len(viewer.colors), 1)), atol=1e-7)
            viewer.colour_range_lock.setChecked(False)
            self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (10., 20.))
            viewer.combo.setCurrentText("exx")
            self.assertFalse(viewer.colour_range_lock.isChecked())
            viewer.colour_range_lock.setChecked(True)
            assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [.001, .004])
            viewer.combo.setCurrentText("sxx")
            self.assertFalse(viewer.colour_range_lock.isChecked())
            viewer.colour_range_lock.setChecked(True)
            calls = extract.call_count
            viewer._global_component_range("sxx")
            self.assertEqual(extract.call_count, calls)

    def test_absolute_fields_default_on_stress_off_and_single_state_has_no_lock(self):
        viewer = self.viewer(phase=True)
        self.assertFalse(viewer.colour_range_lock.isChecked())
        for component in ("tensile_damage", "compression_damage", "crack_indicator", "phase", "degradation"):
            with self.subTest(component=component):
                viewer.combo.setCurrentText(component)
                self.assertTrue(viewer.colour_range_lock.isChecked())
                self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (0., 1.))
        viewer.combo.setCurrentText("phase")
        viewer.colour_range_lock.setChecked(False)
        viewer.step_slider.setValue(0)
        self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (0., 1.))
        viewer.combo.setCurrentText("sxx")
        self.assertFalse(viewer.colour_range_lock.isChecked())
        viewer.combo.setCurrentText("phase")
        self.assertFalse(viewer.colour_range_lock.isChecked())
        for steps in ([], history(1)[2]):
            single = self.viewer(steps=steps)
            self.assertIsNone(single.colour_range_lock)

    def test_displacement_components_are_multistep_only_and_use_metres_and_global_range(self):
        viewer = self.viewer()
        available = [viewer.combo.itemText(index) for index in range(viewer.combo.count())]
        for component in ("ux", "uy", "uz", "displacement_magnitude"):
            self.assertIn(component, available)
            viewer.combo.setCurrentText(component)
            self.assertIn("(m)", viewer.colorbar.label)
            self.assertFalse(viewer.colour_range_lock.isChecked())
        viewer.combo.setCurrentText("ux")
        viewer.step_slider.setValue(0)
        assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [0., .0025])
        viewer.colour_range_lock.setChecked(True)
        assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [0., .01])
        viewer.slider.setValue(5)
        viewer.step_slider.setValue(3)
        assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [0., .01])
        assert_allclose(viewer.current_verts, viewer.base_verts+viewer.delta_verts*5)
        for steps in ([], history(1)[2]):
            single = self.viewer(steps=steps)
            components = [single.combo.itemText(index) for index in range(single.combo.count())]
            self.assertNotIn("ux", components)
            self.assertNotIn("displacement_magnitude", components)

    def test_scrubbing_reuses_surface_geometry_and_existing_mesh_item(self):
        viewer = self.viewer()
        viewer.combo.setCurrentText("sxx")
        viewer.slider.setValue(3)
        mesh, base, faces = viewer.mesh_item, viewer.base_verts, viewer.faces
        before_positions, before_colors = viewer.current_verts.copy(), viewer.colors.copy()
        added, removed = viewer.gl_view.added, viewer.gl_view.removed
        instances = len(FakeMeshItem.instances)
        with patch.object(self.module, "tetrahedron_surface_triangles", wraps=self.module.tetrahedron_surface_triangles) as triangles:
            viewer.step_slider.setValue(0)
            self.assertEqual(triangles.call_count, 0)
            self.assertIs(viewer.mesh_item, mesh)
            self.assertIs(viewer.base_verts, base)
            self.assertIs(viewer.faces, faces)
            self.assertEqual((viewer.gl_view.added, viewer.gl_view.removed), (added, removed))
            self.assertEqual(len(FakeMeshItem.instances), instances)
            self.assertFalse(np.allclose(viewer.current_verts, before_positions))
            self.assertGreater(mesh.updates, 0)
            viewer.combo.setCurrentText("tensile_damage")
            self.assertIs(viewer.mesh_item, mesh)
            self.assertIs(viewer.base_verts, base)
            self.assertEqual(triangles.call_count, 0)
            self.assertFalse(np.allclose(viewer.colors, before_colors))
        viewer.cut_enabled, viewer.cut_axis, viewer.cut_value = True, 1, .25
        viewer._render(viewer.combo.currentText())
        cut_base, cut_faces = viewer.base_verts, viewer.faces
        viewer.step_slider.setValue(1)
        self.assertIs(viewer.mesh_item, mesh)
        self.assertIs(viewer.base_verts, cut_base)
        self.assertIs(viewer.faces, cut_faces)

    def test_rebar_items_and_static_interpolation_are_reused_while_state_changes(self):
        viewer = self.viewer()
        viewer.slider.setValue(4)
        with patch.object(self.module, "Tet10Kinematics", wraps=self.module.Tet10Kinematics) as kinematics:
            viewer.combo.setCurrentText("reinforcement_stress")
            self.assertEqual(kinematics.call_count, 1)
            item, base, displacement, _ = viewer._reinforcement_items[0]
            original_geometry = viewer._reinforcement_geometry
            viewer.colour_range_lock.setChecked(True)
            self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (100., 800.))
            viewer.step_slider.setValue(0)
            self.assertEqual(kinematics.call_count, 1)
            self.assertIsNot(viewer._reinforcement_geometry, original_geometry)
            self.assertIs(viewer._reinforcement_items[0][0], item)
            new_item, new_base, new_displacement, colors = viewer._reinforcement_items[0]
            assert_allclose(new_base, base)
            assert_allclose(new_displacement, displacement/4, atol=1e-12)
            assert_allclose(new_item.pos, new_base+new_displacement*4, atol=1e-12)
            self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (100., 800.))
            viewer.combo.setCurrentText("reinforcement_strain")
            self.assertIs(viewer._reinforcement_items[0][0], item)
            self.assertEqual(kinematics.call_count, 1)
            assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [.0005, .001])

    def test_phase_band_item_is_reused_and_extension_compression_colours_are_unchanged(self):
        _, _, snapshots = history(2, phase=True)
        snapshots[1]["displacements"] = (-np.asarray(snapshots[0]["displacements"])).tolist()
        viewer = self.viewer(phase=True, steps=snapshots)
        viewer.combo.setCurrentText("phase")
        mesh, band = viewer.mesh_item, viewer._phase_item
        corner_phase = dict(viewer._phase_values)
        assert_allclose(viewer._phase_normal_strain, [-.01], atol=1e-14)
        assert_allclose(viewer._phase_colors, np.tile([.05, .25, 1., 1.], (3, 1)))
        viewer.step_slider.setValue(0)
        self.assertIs(viewer.mesh_item, mesh)
        self.assertIs(viewer._phase_item, band)
        self.assertEqual(viewer._phase_values, corner_phase)
        assert_allclose(viewer._phase_normal_strain, [.01], atol=1e-14)
        assert_allclose(viewer._phase_colors, np.tile([1., .15, .05, 1.], (3, 1)))
        self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (0., 1.))

    def test_band_global_range_cache_includes_iso_threshold(self):
        from core.solver.solid_elements.phase_field_visualization import corner_phase_values, phase_isosurface
        dm, _, snapshots = history(2, phase=True)
        for index, step in enumerate(snapshots):
            displacement = np.asarray(step["displacements"]).copy()
            displacement[4*3] += .01*(index+1)
            step["displacements"] = displacement.tolist()
        viewer = self.viewer(phase=True, steps=snapshots)
        viewer.combo.setCurrentText("band_normal_strain")
        viewer.colour_range_lock.setChecked(True)
        ranges = []
        for level in (.25, .75):
            viewer.phase_level.setValue(level)
            all_values = np.concatenate([phase_isosurface(dm.elements,
                corner_phase_values(dm.elements, step["element_results"]),
                step["displacements"], level)[3] for step in snapshots])
            expected = (float(all_values.min()), float(all_values.max()))
            assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], expected, atol=1e-14)
            with patch.object(self.module, "phase_isosurface", wraps=self.module.phase_isosurface) as band:
                viewer._global_component_range("band_normal_strain")
                viewer._global_component_range("band_normal_strain")
                self.assertEqual(band.call_count, 0)
            ranges.append(expected)
        self.assertFalse(np.allclose(ranges[0], ranges[1]))

    def test_native_deferred_snapshots_format_only_selected_states(self):
        from core.solver.solid_elements import trial_response
        dm, snapshots, deferred, displacement_arrays = native_history()
        self.assertTrue(all(value.value is None for value in deferred))
        with patch.object(trial_response, "_build_points", wraps=trial_response._build_points) as format_points:
            viewer = self.module.SolidResultsViewer(dm, [], steps=snapshots)
            self.addCleanup(viewer.close)
            self.assertEqual(format_points.call_count, 1)
            self.assertEqual([value.value is not None for value in deferred], [False, False, False, True])
            viewer.step_slider.setValue(0)
            self.assertEqual(format_points.call_count, 2)
            viewer.step_slider.setValue(0)
            self.assertEqual(format_points.call_count, 2)
            viewer.combo.setCurrentText("sxx")
            viewer.colour_range_lock.setChecked(True)
            assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [5e6, 20e6])
            self.assertEqual(format_points.call_count, 2)
            self.assertEqual([value.value is not None for value in deferred], [True, False, False, True])
            viewer.combo.setCurrentText("ux")
            viewer.colour_range_lock.setChecked(True)
            assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [0., .0004])
            self.assertEqual(format_points.call_count, 2)
            self.assertEqual([value.value is not None for value in deferred], [True, False, False, True])
            self.assertIsNone(displacement_arrays[1].value)
            self.assertIsNone(displacement_arrays[2].value)

    def test_native_identifier_validation_matches_original_record_ids(self):
        from core.solver.solid_elements.nonlinear_element import NonlinearTet10
        for identifier, displayed in ((1, 1), ("1", 1), (1.2, 1), ("1", "1")):
            with self.subTest(identifier=identifier, displayed=displayed):
                dm, snapshots, deferred, _ = native_history(identifier, displayed)
                _, view, source_id, response = deferred[0].entries[0]
                expected_id = NonlinearTet10.result_record(view, source_id, response)["id"]
                if expected_id == displayed:
                    viewer = self.module.SolidResultsViewer(dm, [], steps=snapshots)
                    self.addCleanup(viewer.close)
                    self.assertEqual(viewer.results[0]["id"], expected_id)
                else:
                    with self.assertRaisesRegex(ValueError, "element IDs/order"):
                        self.module.SolidResultsViewer(dm, [], steps=snapshots)

    def test_native_global_range_respects_already_cached_point_records(self):
        from core.solver.solid_elements.nonlinear_element import NonlinearTet10
        dm, snapshots, deferred, _ = native_history()
        _, view, identifier, response = deferred[1].entries[0]
        for point in response.integration_points:
            point["stress"][0] = 100e6
        canonical = NonlinearTet10.result_record(view, identifier, response)
        self.assertEqual(max(point[0] for point in canonical["stress"]), 100e6)
        viewer = self.module.SolidResultsViewer(dm, [], steps=snapshots)
        self.addCleanup(viewer.close)
        viewer.combo.setCurrentText("sxx")
        viewer.colour_range_lock.setChecked(True)
        assert_allclose([viewer.colorbar.vmin, viewer.colorbar.vmax], [5e6, 100e6])
        viewer.step_slider.setValue(1)
        self.assertIn("IP Min: 1.000e+08", viewer.stats_label.text())
        self.assertIn("IP Max: 1.000e+08", viewer.stats_label.text())

    def test_selected_component_missing_in_earlier_state_is_retained_and_marked(self):
        for component, values in (("tensile_damage", [.25, .75]), ("tensile_energy", [2., 4.])):
            with self.subTest(component=component):
                _, _, snapshots = history(2)
                for point in snapshots[0]["element_results"][0]["integration_points"]:
                    point.pop(component, None)
                for point, value in zip(snapshots[1]["element_results"][0]["integration_points"], values):
                    point[component] = value
                viewer = self.viewer(steps=snapshots)
                viewer.combo.setCurrentText(component)
                viewer._selected_elem_idx = 0
                viewer.colour_range_lock.setChecked(component == "tensile_energy")
                viewer.step_slider.setValue(0)
                self.assertEqual(viewer.combo.currentText(), component)
                self.assertEqual(viewer._active_step_index, 0)
                self.assertEqual(viewer._selected_elem_idx, 0)
                assert_allclose(viewer.U_full, snapshots[0]["displacements"])
                self.assertIn("not stored", viewer.stats_label.text())
                self.assertNotIn("IP Min: 0.000e+00", viewer.stats_label.text())
                self.assertIsNone(viewer._elem_stress_arr)
                assert_allclose(viewer.colors, np.tile([.55, .65, .72, 1.], (len(viewer.colors), 1)), atol=1e-7)
                self.assertEqual(viewer._global_component_range(component), (min(values), max(values)))
                if component == "tensile_damage":
                    self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (0., 1.))

    def test_component_stored_only_in_earlier_state_becomes_selectable_on_visit(self):
        _, _, snapshots = history(2)
        for point, value in zip(snapshots[0]["element_results"][0]["integration_points"], (3., 5.)):
            point["tensile_energy"] = value
        for point in snapshots[1]["element_results"][0]["integration_points"]:
            point.pop("tensile_energy", None)
        viewer = self.viewer(steps=snapshots)
        self.assertNotIn("tensile_energy", [viewer.combo.itemText(index) for index in range(viewer.combo.count())])
        viewer.step_slider.setValue(0)
        self.assertIn("tensile_energy", [viewer.combo.itemText(index) for index in range(viewer.combo.count())])
        viewer.combo.setCurrentText("tensile_energy")
        self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (3., 5.))
        assert_allclose(viewer._elem_stress_arr[0], [3., 5.])
        viewer.step_slider.setValue(1)
        self.assertEqual(viewer.combo.currentText(), "tensile_energy")
        self.assertIn("not stored", viewer.stats_label.text())
        viewer.step_slider.setValue(0)
        self.assertEqual(viewer.combo.currentText(), "tensile_energy")
        self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (3., 5.))

    def test_new_colour_and_speed_controls_keep_native_keys(self):
        viewer = self.viewer()
        viewer.combo.setCurrentText("sxx")
        viewer.show()
        viewer.activateWindow()
        viewer.colour_range_lock.setFocus()
        self.application.processEvents()
        self.QTest.keyClick(viewer.colour_range_lock, self.Qt.Key.Key_Space)
        self.assertTrue(viewer.colour_range_lock.isChecked())
        self.assertFalse(viewer._playback_timer.isActive())
        viewer.playback_speed_combo.setFocus()
        self.QTest.keyClick(viewer.playback_speed_combo, self.Qt.Key.Key_Down)
        self.assertEqual(viewer.playback_speed_combo.currentText(), "2x")
        self.assertEqual(viewer._active_step_index, 3)

    def test_standalone_import_fallback_constructs_step_controls(self):
        original_path = list(sys.path)
        source = Path(self.module.__file__)
        spec = importlib.util.spec_from_file_location("_standalone_solid_playback_viewer", source)
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            self.assertEqual(module.__package__, "")
            dm, result, snapshots = history()
            with patch.object(module, "GLMeshItem", FakeMeshItem):
                viewer = module.SolidResultsViewer(dm, result.element_results,
                    U_full=result.displacements, steps=snapshots)
                try:
                    self.assertEqual((viewer.step_slider.minimum(), viewer.step_slider.maximum()), (0, 3))
                    viewer.step_slider.setValue(0)
                    self.assertEqual(viewer.step_combo.currentIndex(), 0)
                    viewer.combo.setCurrentText("sxx")
                    viewer.colour_range_lock.setChecked(True)
                    self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (10., 80.))
                finally:
                    viewer.close()
        finally:
            sys.path[:] = original_path


class StepLayoutTests(OffscreenViewerTestCase):
    def test_multi_step_controls_fit_the_sidebar_viewport_with_long_labels(self):
        from PyQt6.QtCore import QPoint
        for phase in (False, True):
            with self.subTest(phase=phase):
                _, _, snapshots = history(3, phase=phase)
                for index, step in enumerate(snapshots):
                    step.update(case_name="VERY_LONG_CHAINED_DISPLACEMENT_CONTROL_CASE_WITH_REVERSAL_"+str(index),
                        path_factor=(index+1)/3, load_multiplier=-1.23456789*(index+1),
                        **{"lambda": -.987654321*(index+1)}, control_displacement=-.003456789*(index+1))
                viewer = self.viewer(phase=phase, steps=snapshots)
                viewer.show()
                self.application.processEvents()
                viewport = viewer.sidebar.parentWidget()
                self.assertLessEqual(viewer.sidebar.width(), viewport.width())
                self.assertLessEqual(viewport.width(), 200)
                for control in (viewer.step_slider, viewer.step_label, viewer.previous_step_button,
                                viewer.next_step_button, viewer.play_button, viewer.playback_speed_combo,
                                viewer.colour_range_lock, viewer.step_combo, viewer.combo):
                    left = control.mapTo(viewport, QPoint(0, 0)).x()
                    self.assertGreaterEqual(left, 0)
                    self.assertLessEqual(left+control.width(), viewport.width(), type(control).__name__)

    def test_single_state_combo_sizing_and_phase_text_keep_existing_defaults(self):
        from PyQt6.QtWidgets import QComboBox
        default_combo = QComboBox()
        self.addCleanup(default_combo.close)
        snapshots = history(1, phase=True)[2]
        snapshots[0].update(case_name="A_LONG_SINGLE_STATE_CASE_NAME", path_factor=.7,
                            **{"lambda": 1.23456789}, load_multiplier=.9)
        viewer = self.viewer(phase=True, steps=snapshots)
        for combo in (viewer.step_combo, viewer.combo):
            self.assertEqual(combo.sizeAdjustPolicy(), default_combo.sizeAdjustPolicy())
            self.assertEqual(combo.minimumContentsLength(), default_combo.minimumContentsLength())
            self.assertEqual(combo.sizePolicy().horizontalPolicy(), default_combo.sizePolicy().horizontalPolicy())
        self.assertEqual(viewer.chk_phase_band.text(), "Show regularized fracture band")
        self.assertIsNone(viewer.step_controls)


if __name__ == "__main__":
    unittest.main()
