"""Actual meshed support caps: offsets, joint partition and cleanup."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import gmsh
import numpy as np

from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.solid_mesher import SolidMesher
from core.solver.linear_static.element_library import get_rotation_matrix


class SolidSupportMappingTests(unittest.TestCase):
    def model(self, internal=False):
        return {'nodes':[
            {'id':1,'x':0.,'y':0.,'z':0.,'restraints':[True]*6},
            {'id':2,'x':1.,'y':0.,'z':0.,'restraints':[True]*3+[False]*3 if internal else [False]*6},
            {'id':3,'x':2.,'y':0.,'z':0.,'restraints':[False]*6}],
            'elements':[{'id':1,'n1_id':1,'n2_id':2,'sec_name':'R'},
                        {'id':2,'n1_id':2,'n2_id':3,'sec_name':'R'}],
            'sections':[{'name':'R','type':'rectangular','b':.2,'h':.3,'mat_name':'C'}],
            'materials':[{'name':'C','E':3e10,'nu':.2}],
            'loads':[], 'load_patterns':[{'name':'P','sw_mult':0}],
            'load_cases':[{'name':'P','type':'LinearStatic','loads':[['P',1.]]}]}

    def mesh(self, raw, size=.22):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'ordinary.mf'
            path.write_text(json.dumps(raw),encoding='utf-8')
            dm=SolidDataManager(str(path))
            with contextlib.redirect_stdout(io.StringIO()):
                dm.process_all('P')
                SolidMesher(dm,mesh_size=size).mesh_all()
            return dm

    def test_support_cap_has_no_artificial_mesh_dependent_rigid_length(self):
        dm=self.mesh(self.model(),size=.3)
        self.assertEqual(len(dm.rigid_links),1)
        cap=dm.rigid_links[0]
        x=np.array([dm.nodes[n]['coords'][0] for n in cap['slave_indices']])
        np.testing.assert_allclose(x,0.,atol=1e-9)
        self.assertTrue(any(0<n['coords'][0]<.18 for n in dm.nodes))

    def test_support_uses_actual_adjusted_and_rotated_section_plane(self):
        raw=self.model()
        raw['elements']=raw['elements'][:1]
        element=raw['elements'][0]
        element.update(off_i=[.15,.03,.02],off_j=[.07,-.02,.03],beta=27.,cardinal=3)
        dm=self.mesh(raw)
        p1=np.array(element['off_i']); p2=np.array([1.,0.,0.])+element['off_j']
        rotation=get_rotation_matrix(p1,p2,27.)
        local=np.array([dm.nodes[n]['coords']-p1 for n in dm.rigid_links[0]['slave_indices']])@rotation.T
        np.testing.assert_allclose(local[:,0],0.,atol=1e-9)
        self.assertLessEqual(np.max(np.abs(local[:,1]+.1)),.1+1e-9)
        self.assertLessEqual(np.max(np.abs(local[:,2]-.15)),.15+1e-9)
        np.testing.assert_array_equal(dm.rigid_links[0]['master_coords'],[0,0,0])

    def test_internal_joint_partition_uses_one_support_master(self):
        dm=self.mesh(self.model(internal=True))
        self.assertEqual(len(dm.rigid_links),2)
        middle=next(link for link in dm.rigid_links if np.isclose(link['master_coords'][0],1.))
        np.testing.assert_allclose([dm.nodes[n]['coords'][0] for n in middle['slave_indices']],1.,atol=1e-9)
        # Interfaces are conforming shared nodes, with no duplicated volume.
        from core.solver.solid_elements.tet10 import Tet10Kinematics
        volume=sum(Tet10Kinematics(e['coords']).volume for e in dm.elements)
        self.assertAlmostEqual(volume,.2*.3*2,places=10)
        incident=[e for e in dm.elements if set(e['node_indices'])&set(middle['slave_indices'])]
        self.assertTrue(any(e['coords'][:,0].mean()<1 for e in incident))
        self.assertTrue(any(e['coords'][:,0].mean()>1 for e in incident))

    def test_failed_mixed_material_mesh_finalizes_gmsh(self):
        raw=self.model()
        raw['materials'].append({'name':'S','E':2e11,'nu':.3})
        raw['sections'].append(dict(raw['sections'][0],name='S',mat_name='S'))
        raw['elements'][1]['sec_name']='S'
        with self.assertRaisesRegex(ValueError,'one host material'):
            self.mesh(raw)
        self.assertFalse(gmsh.isInitialized())
        self.assertGreater(len(self.mesh(self.model()).elements),0)


if __name__=='__main__':
    unittest.main()
