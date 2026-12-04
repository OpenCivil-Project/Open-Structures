"""Qt viewer gates for Hex8, retaining the existing F playback flow."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
import sys
import numpy as np
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0,str(root / 'tests'))
from test_solid_step_playback import OffscreenViewerTestCase, FakeMeshItem
from core.solver.solid_elements.hex8 import NATURAL_CORNERS, NonlinearHex8Bbar
from core.solver.solid_elements.materials import LinearElastic3D
from core.solver.solid_elements.solid_result_io import save_result, load_result

def fixture():
    nodes, lookup, elements, records = [], {}, [], []
    for owner,center in enumerate(([.5,.5,.5],[1.5,.5,.5])):
        xyz = np.asarray(center)+NATURAL_CORNERS/2
        indices = []
        for point in xyz:
            key = tuple(point)
            if key not in lookup:
                lookup[key] = len(nodes)
                nodes.append({'idx':len(nodes),'id':len(nodes)+1,'coords':point,'restraints':[False]*3})
            indices.append(lookup[key])
        material = LinearElastic3D(32e9,.2)
        element = NonlinearHex8Bbar(xyz,material)
        u = (xyz @ np.diag([2e-4,0.,0.])).ravel()
        response = element.evaluate(u)
        for point in response.integration_points:
            damage = .2 if owner == 0 else .6+.3*point['coordinates'][1]
            point.update(tensile_damage=damage)
            point['state'].update(kappa_t=3e-4,characteristic_length=1.)
        elements.append({'id':owner+1,'coords':xyz,'node_indices':indices,'element_type':'Hex8 B-bar',
                         'material':{'model':'elastic','E':32e9,'nu':.2}})
        records.append(element.result_record(owner+1,response))
    coordinates = np.array([node['coords'] for node in nodes])
    displacement = (coordinates @ np.diag([2e-4,0.,0.])).ravel()
    bar = {'id':'BAR','host_element_id':1,'start':[.1,.4,.5],'end':[.9,.4,.5],
        'integration_points':[{'coordinates':[x,.4,.5],'stress':40e6,'strain':2e-4}
                              for x in (.2,.5,.8)]}
    steps = []
    for index in range(4):
        fraction = (index+1)/4
        point_records = deepcopy(records)
        for record in point_records:
            for point in record['integration_points']:
                point['tensile_damage'] *= fraction
        steps.append({'load_factor':fraction,'path_factor':fraction,
            'control_displacement':-fraction*.001,'case_name':'LOAD' if index<2 else 'REVERSE',
            'iterations':2,'residual_norm':0.,'displacements':displacement*fraction,
            'element_results':point_records,'reinforcement_results':[deepcopy(bar)]})
    dm = SimpleNamespace(nodes=nodes,elements=elements,total_dofs=3*len(nodes))
    result = SimpleNamespace(element_results=records,displacements=displacement,
        reinforcement_results=[bar],steps=steps,converged=True,load_factor=1.,path_factor=1.,
        control_displacement=-.001)
    dm.solid_result = result
    return dm,result,steps

class Hex8ViewerTests(OffscreenViewerTestCase):
    def viewer(self,count=4,**kwargs):
        from core.solver.solid_elements import solid_viewer_extras as extras
        self.stack.enter_context(patch.object(extras,'GLMeshItem',FakeMeshItem))
        dm,result,steps = fixture()
        if count == 1:
            steps = steps[-1:]
        viewer = self.module.SolidResultsViewer(dm,result.element_results,U_full=result.displacements,
            reinforcement_results=result.reinforcement_results,steps=steps)
        self.addCleanup(viewer.close)
        return viewer

    def test_single_hex_state_has_ordinary_layout_and_24_positive_surface_triangles(self):
        viewer = self.viewer(count=1)
        self.assertIsNone(viewer.step_slider)
        self.assertIsNone(viewer.loop_checkbox)
        self.assertEqual(len(viewer.faces),24)
        self.assertEqual(set(viewer.face_to_elem),{0,1})
        self.assertEqual(viewer.delta_verts.shape,viewer.base_verts.shape)
        nodes,base,faces,owners = viewer._surface_geometry(viewer._node_coords_arr,True)
        self.assertEqual(len(faces),20)
        self.assertEqual(set(owners),{0,1})

    def test_slider_combo_loop_and_hex_bar_interpolation_stay_synchronized(self):
        viewer = self.viewer()
        self.assertFalse(viewer.loop_checkbox.isChecked())
        viewer.step_slider.setValue(1)
        self.assertEqual(viewer.step_combo.currentIndex(),1)
        np.testing.assert_array_equal(viewer.U_full,viewer._history_steps[1][1]['displacements'])
        viewer._render('reinforcement_stress')
        self.assertTrue(viewer._bar_interpolation_cache)
        base,delta = viewer._reinforcement_geometry[0]
        np.testing.assert_allclose(delta[:,0],base[:,0]*1e-4,atol=1e-17)
        self.assertIn('0.5',viewer.lambda_label.text())

    def test_filter_exposes_internal_face_preserves_owner_and_picking(self):
        viewer = self.viewer()
        viewer._selected_elem_idx = 0
        viewer.damage_filter_level.setValue(.7)
        viewer.chk_damage_filter.setChecked(True)
        self.assertEqual(len(viewer.faces),12)
        self.assertEqual(set(viewer.face_to_elem),{1})
        self.assertIsNone(viewer._selected_elem_idx)
        viewer._selected_elem_idx = 1
        viewer._update_highlight()
        self.assertEqual(len(viewer._highlight_item.opts['faces']),12)

    def test_damage_glyph_and_width_geometry_are_hex8_and_cache_on_scale(self):
        from core.solver.solid_elements import solid_viewer_extras as extras
        from core.solver.solid_elements.solid_damage_visualization import WIDTH_COMPONENT
        viewer = self.viewer()
        viewer.chk_damage_surface.setChecked(True)
        self.assertGreater(len(viewer._visible_damage_geometry[0]),0)
        viewer.chk_strain_glyphs.setChecked(True)
        self.assertEqual(len(viewer._glyph_geometry[0]),4)
        with patch.object(extras,'damage_isosurface',side_effect=AssertionError('geometry rebuilt')):
            viewer.slider.setValue(2)
        viewer._render(WIDTH_COMPONENT)
        self.assertEqual(viewer._component_unit(WIDTH_COMPONENT),'m')
        self.assertEqual(set(viewer.face_to_elem),{0,1})

    def test_ordinary_schema1_json_loads_into_hex8_viewer(self):
        dm,result,steps = fixture()
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder) / 'hex.json'
            save_result(destination,dm,result)
            restored = load_result(destination)
            proxy = SimpleNamespace(nodes=restored['nodes'],elements=restored['elements'],total_dofs=restored['total_dofs'])
            viewer = self.module.SolidResultsViewer(proxy,restored['stress_results'],U_full=restored['U_full'],
                reinforcement_results=restored['reinforcement_results'],steps=restored['steps'])
            self.addCleanup(viewer.close)
            self.assertTrue(viewer._hex_mesh)
            self.assertEqual(viewer.step_slider.maximum(),3)
            self.assertEqual(len(viewer.faces),24)

if __name__ == '__main__':
    unittest.main(verbosity=2)
