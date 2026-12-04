"""Conservative Hex8 frame loads and representable affine virtual work."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
import numpy as np

root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root),str(root/'tests')]
import test_solid_frame_loads as tet_load_tests
from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.hex8_mesher import StructuredHex8Mesher


class Hex8FrameLoadTransferTests(unittest.TestCase):
    resultant=tet_load_tests.FrameToTet10LoadsTests.resultant
    check=tet_load_tests.FrameToTet10LoadsTests.check
    test_exact_point_force_and_moment_between_mesh_stations=tet_load_tests.FrameToTet10LoadsTests.test_exact_point_force_and_moment_between_mesh_stations
    test_nodal_resultants_preserve_original_joint_with_offset_and_cardinal=tet_load_tests.FrameToTet10LoadsTests.test_nodal_resultants_preserve_original_joint_with_offset_and_cardinal
    test_inclined_local_loads_and_projected_global_load=tet_load_tests.FrameToTet10LoadsTests.test_inclined_local_loads_and_projected_global_load
    test_relative_varying_distributed_moment=tet_load_tests.FrameToTet10LoadsTests.test_relative_varying_distributed_moment
    test_consistent_self_weight_combined_with_beam_loads=tet_load_tests.FrameToTet10LoadsTests.test_consistent_self_weight_combined_with_beam_loads
    test_invalid_loads_fail_instead_of_snap_or_silent_drop=tet_load_tests.FrameToTet10LoadsTests.test_invalid_loads_fail_instead_of_snap_or_silent_drop

    def mesh(self,data):
        directory=tempfile.TemporaryDirectory(dir=workspace_scratch())
        self.addCleanup(directory.cleanup)
        source=Path(directory.name)/'editable.mf'
        source.write_text(json.dumps(data),encoding='utf-8')
        before=hashlib.sha256(source.read_bytes()).hexdigest()
        dm=SolidDataManager(str(source))
        with contextlib.redirect_stdout(io.StringIO()):
            dm.process_all('C1')
            StructuredHex8Mesher(dm,mesh_size=.22).mesh_all()
        self.assertTrue(dm.elements)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),before)
        return dm

    def test_uniform_all_components_and_affine_virtual_work(self):
        data=tet_load_tests.frame_model()
        data['loads']=[dict(type='member_dist',element_id=17,pattern='D',coord='Global',wx=13.,wy=-29.,wz=71.)]
        dm=self.mesh(data)
        vector=self.check(dm,[26.,-58.,142.],[0.,-71.,-29.])
        xyz=np.array([node['coords'] for node in dm.nodes])
        displacement=np.zeros(dm.total_dofs)
        # Hex8 represents affine x exactly. A sampled x^2 field is piecewise
        # linear and cannot satisfy the quadratic Tet10 interpolation test.
        displacement[2:3*len(dm.nodes):3]=xyz[:,0]
        self.assertAlmostEqual(float(vector@displacement),71.,places=10)
        np.testing.assert_array_equal(dm.build_load_vector(),vector)
        self.assertEqual(dm.raw['loads'],data['loads'])

    def test_varying_partial_span_discontinuities_and_affine_work(self):
        data=tet_load_tests.frame_model(p2=(2.,0.,0.))
        knots=[.25,.6,.9,.9,1.2,1.6]
        magnitudes=[0.,-20.,-5.,-12.,-7.,0.]
        data['loads']=[dict(type='member_dist',element_id=17,pattern='D',coord='Global',wx=999.,wz=-20.,
            distances=knots,magnitudes=magnitudes,is_relative=False,load_direction='Gravity',load_type='Force')]
        dm=self.mesh(data)
        total,first=0.,0.
        xi,wi=np.polynomial.legendre.leggauss(3)
        for a,b,ma,mb in zip(knots[:-1],knots[1:],magnitudes[:-1],magnitudes[1:]):
            if b==a:
                continue
            for q,w in zip(xi,wi):
                station=(a+b)/2+(b-a)*q/2
                value=2*(ma+(mb-ma)*(station-a)/(b-a))
                total+=value*w*(b-a)/2
                first+=station*value*w*(b-a)/2
        vector=self.check(dm,[0.,0.,total],[0.,-first,0.])
        displacement=np.zeros(dm.total_dofs)
        displacement[2:3*len(dm.nodes):3]=np.array([node['coords'][0] for node in dm.nodes])
        self.assertAlmostEqual(float(vector@displacement),first,places=9)


if __name__ == '__main__':
    unittest.main()
