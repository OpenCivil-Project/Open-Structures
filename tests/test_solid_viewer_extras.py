from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
import pyqtgraph as pg

from test_solid_step_playback import OffscreenViewerTestCase, FakeMeshItem, history


class ViewerExtrasTests(OffscreenViewerTestCase):
    def test_loop_defaults_off_and_wraps_overdue_playback_only_when_selected(self):
        viewer = self.viewer()
        self.assertFalse(viewer.loop_checkbox.isChecked())
        viewer.loop_checkbox.setChecked(True)
        with patch.object(self.module.time, 'monotonic', return_value=10.):
            viewer._toggle_playback()
        self.assertEqual(viewer._active_step_index, 0)
        with patch.object(self.module.time, 'monotonic', return_value=12.5):
            viewer._advance_playback()
        self.assertEqual(viewer._active_step_index, 1)
        self.assertTrue(viewer._playback_timer.isActive())

    def test_separate_labels_case_marks_and_curve_marker_follow_saved_slider(self):
        viewer = self.viewer()
        viewer.step_slider.setValue(1)
        self.assertIn('Path progress: 0.5', viewer.path_label.text())
        self.assertIn('λ: 0.5', viewer.lambda_label.text())
        self.assertIn('-0.0005 m', viewer.control_label.text())
        self.assertEqual(viewer.step_slider.case_boundary_positions, (2,))
        x, y = viewer._plot_marker.getData()
        np.testing.assert_allclose(x, [-.0005]); np.testing.assert_allclose(y, [.5])

    def test_single_state_default_has_no_visible_new_controls_or_plot(self):
        viewer = self.viewer(count=1)
        self.assertIsNone(viewer.loop_checkbox)
        self.assertIsNone(viewer.history_plot)
        self.assertIsNone(viewer.step_controls)

    def test_damage_filter_updates_original_face_owner_and_clears_removed_selection(self):
        viewer = self.viewer()
        viewer._selected_elem_idx = 0
        viewer.damage_filter_level.setValue(1.)
        viewer.chk_damage_filter.setChecked(True)
        self.assertEqual(len(viewer.faces), 16)
        viewer.step_slider.setValue(0)
        self.assertEqual(len(viewer.faces), 0)
        self.assertIsNone(viewer._selected_elem_idx)

    def test_plot_has_complete_diagnostics_even_with_sparse_saved_states(self):
        dm, result, steps = history(6)
        dm.solid_run_metadata = {'case_diagnostics': [{'name': 'LOAD', 'steps': steps[:3]},
                                                     {'name': 'REVERSE', 'steps': steps[3:]}]}
        viewer = self.module.SolidResultsViewer(dm, result.element_results, U_full=result.displacements,
                                               steps=[steps[0], steps[-1]])
        self.addCleanup(viewer.close)
        self.assertEqual(len(viewer._plot_sources), 6)
        self.assertEqual(viewer._snapshot_diagnostics, [0, 5])
        viewer.show(); self.application.processEvents()
        viewer.step_slider.setValue(0)
        scene = viewer.history_plot.plotItem.vb.mapViewToScene(pg.Point(viewer._plot_x[4], viewer._plot_y[4]))
        event = SimpleNamespace(button=lambda: self.Qt.MouseButton.LeftButton, scenePos=lambda: scene)
        viewer._on_history_plot_click(event)
        self.assertEqual(viewer._active_step_index, 1)
        self.assertEqual(viewer.step_combo.currentIndex(), 1)

    def test_partial_plot_retains_current_observer_points_after_completed_predecessor(self):
        dm, result, steps = history(6)
        dm.solid_case_results = [{'name': 'LOAD', 'step_diagnostics': steps[:3]}]
        dm.solid_solver = SimpleNamespace(run_control=SimpleNamespace(accepted_snapshots=steps))
        dm.solid_result = SimpleNamespace(steps=[steps[0], steps[-1]])
        viewer = self.module.SolidResultsViewer(dm, result.element_results, U_full=result.displacements,
            steps=[steps[0], steps[-1]], converged=False)
        self.addCleanup(viewer.close)
        self.assertEqual(len(viewer._plot_sources), 6)
        self.assertEqual(viewer._snapshot_diagnostics, [0, 5])
        viewer.step_slider.setValue(0)
        np.testing.assert_allclose(viewer._plot_marker.getData()[0], [steps[0]['control_displacement']])

    def test_damage_surface_and_direction_glyphs_render_and_scale_without_rebuild(self):
        from core.solver.solid_elements import solid_viewer_extras as extras
        from test_solid_viewer_geometry import mesh_pair, records_for
        coords, elements = mesh_pair(); elements = elements[:1]
        records = records_for(elements, lambda q: q[0])
        dm = SimpleNamespace(nodes=[{'idx': index, 'coords': point} for index, point in enumerate(coords)],
                             elements=elements, total_dofs=len(coords)*3)
        displacement = (coords*.01).ravel()
        with patch.object(extras, 'GLMeshItem', FakeMeshItem):
            viewer = self.module.SolidResultsViewer(dm, records, U_full=displacement)
            self.addCleanup(viewer.close)
            viewer.chk_damage_surface.setChecked(True)
            self.assertEqual(len(viewer._visible_damage_geometry[0]), 3)
            self.assertIn(viewer._damage_item, viewer.gl_view.items)
            viewer.chk_strain_glyphs.setChecked(True)
            self.assertEqual(len(viewer._glyph_geometry[0]), 2)
            self.assertIn(viewer._glyph_item, viewer.gl_view.items)
            with patch.object(extras, 'damage_isosurface', side_effect=AssertionError('surface rebuilt on scale change')):
                viewer.slider.setValue(2)
            base, delta = viewer._visible_damage_geometry
            np.testing.assert_allclose(viewer._damage_item.opts['vertexes'], base+2*delta)
            self.assertEqual(viewer.mesh_item.gl_options, 'translucent')

    def test_width_units_and_strain_basis_labels_are_explicit(self):
        from core.solver.solid_elements.solid_damage_visualization import WIDTH_COMPONENT
        viewer=self.viewer()
        self.assertEqual(viewer._component_unit(WIDTH_COMPONENT),'m')
        self.assertIn('reference basis',viewer.chk_strain_glyphs.text())
        self.assertIn('axes do not rotate',viewer.chk_strain_glyphs.toolTip())

    def test_original_surface_geometry_cache_rejects_oversized_entries(self):
        from core.solver.solid_elements.solid_damage_visualization import DerivedGeometryCache
        viewer=self.viewer()
        viewer._surface_geometry_cache.clear()
        coords=np.asarray([node['coords'] for node in viewer.dm.nodes])
        with patch.object(DerivedGeometryCache,'_bytes',return_value=33*1024*1024):
            geometry=viewer._surface_geometry(coords,False)
        self.assertTrue(len(geometry[0])); self.assertEqual(viewer._surface_geometry_cache,{})
