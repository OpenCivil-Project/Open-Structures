"""Focused Hex8 formulation, mesh, bar and section-transfer gates."""
from pathlib import Path
from copy import deepcopy
import contextlib
import io
import json
import sys
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
import numpy as np
from numpy.testing import assert_allclose

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / 'tests'))
from core.solver.solid_elements.hex8 import (NATURAL_CORNERS, Hex8Kinematics, NonlinearHex8Bbar,
                       EmbeddedHex8Bar, shape_functions, build_embedded_hex_bars)
from core.solver.solid_elements.hex8_mesher import StructuredHex8Mesher
from core.solver.solid_elements.hex8_solver import NonlinearHex8Solver
from core.solver.solid_elements.hex8_batch import BatchedHex8Evaluator
from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.materials import LinearElastic3D, ConcreteDamage3D, UniaxialElastic, UniaxialSteel
from core.solver.solid_elements.nonlinear_solver import NewtonOptions
from test_solid_frame_loads import frame_model

def box(dimensions=(.3, .2, .15), center=(.2, -.1, .3)):
    return np.array(center)+NATURAL_CORNERS*np.array(dimensions)/2

class Hex8FormulationTests(unittest.TestCase):
    def test_shape_partition_linear_precision_and_nodal_interpolation(self):
        for index, natural in enumerate(NATURAL_CORNERS):
            assert_allclose(shape_functions(natural), np.eye(8)[index], rtol=0, atol=0)
        kin = Hex8Kinematics(box())
        for natural in ([.17, -.29, .41], [-.2, .6, -.8]):
            shape, b, determinant = kin.evaluate(natural)
            self.assertAlmostEqual(shape.sum(), 1., places=15)
            point = shape @ kin.coords
            assert_allclose(kin.natural_coordinates(point), natural, rtol=0, atol=8e-16)
            self.assertGreater(determinant, 0.)

    def test_affine_patch_force_tangent_and_energy(self):
        material = LinearElastic3D(32e9, .2)
        element = NonlinearHex8Bbar(box(), material)
        gradient = np.array([[2e-4, 3e-5, -2e-5], [1e-5, -7e-5, 4e-5], [2e-5, 1e-5, 9e-5]])
        strain = np.r_[np.diag(gradient), gradient[0, 1]+gradient[1, 0],
                       gradient[1, 2]+gradient[2, 1], gradient[0, 2]+gradient[2, 0]]
        u = (element.kinematics.coords @ gradient.T).ravel()
        response = element.evaluate(u)
        for point in response.integration_points:
            assert_allclose(point['strain'], strain, rtol=1e-12, atol=2e-18)
        assert_allclose(response.internal_force, response.stiffness @ u, rtol=1e-12, atol=1e-8)
        expected_energy = element.kinematics.volume*float(strain @ material.C @ strain)/2
        self.assertAlmostEqual(float(u @ response.internal_force)/2, expected_energy, places=10)

    def test_six_rigid_modes_without_hourglass_modes(self):
        element = NonlinearHex8Bbar(box(), LinearElastic3D(32e9, .2))
        tangent = element.evaluate(np.zeros(24)).stiffness
        eigenvalues = np.linalg.eigvalsh(tangent)
        scale = eigenvalues[-1]
        self.assertEqual(np.count_nonzero(abs(eigenvalues) < scale*1e-10), 6)
        self.assertGreater(eigenvalues[6], scale*1e-5)
        for axis in np.eye(3):
            for u in (np.tile(axis, 8), np.cross(axis, element.kinematics.coords).ravel()):
                assert_allclose(tangent @ u, 0., rtol=0, atol=scale*2e-14)

    def test_mean_dilation_does_not_lock_pure_bending(self):
        coordinates = box((1., .2, .3), center=(0., 0., 0.))
        x, y, z = coordinates.T
        u = np.column_stack((-x*z, np.zeros(8), x*x/2)).ravel()*1e-4
        energies, ordinary = [], []
        for nu in (.499, .499999):
            material = LinearElastic3D(32e9, nu)
            element = NonlinearHex8Bbar(coordinates, material)
            response = element.evaluate(u)
            energies.append(float(u @ response.stiffness @ u)/2)
            raw = sum(b.T @ material.C @ b*w for b, w in
                      zip(element.kinematics.B_matrices, element.kinematics.weights))
            ordinary.append(float(u @ raw @ u)/2)
        self.assertLess(energies[1]/energies[0], 1.001)
        self.assertGreater(ordinary[1]/ordinary[0], 100.)

    def test_nonlinear_damage_fd_tangent_and_trial_rollback(self):
        material = ConcreteDamage3D(32e9, .2, 3e6, 30e6, 100., 15000.)
        element = NonlinearHex8Bbar(box(), material)
        gradient = np.array([[2.6e-4, 8e-6, 1e-6], [8e-6, 4e-5, 2e-6], [1e-6, 2e-6, -6e-5]])
        u = (element.kinematics.coords @ gradient.T).ravel()
        old = deepcopy(element.committed_states)
        response = element.evaluate(u)
        tangent = np.empty((24, 24))
        epsilon = 1e-10
        for column in range(24):
            step = np.eye(24)[column]*epsilon
            tangent[:, column] = (element.evaluate(u+step).internal_force-element.evaluate(u-step).internal_force)/(2*epsilon)
        relative = np.linalg.norm(response.stiffness-tangent)/np.linalg.norm(tangent)
        print('Hex24 inviscid FD relative error',float(relative),flush=True)
        self.assertLess(relative, 2e-7)
        self.assertEqual(element.committed_states, old)
        element.commit(response)
        accepted = deepcopy(element.committed_states)
        element.evaluate(u*1.3)
        self.assertEqual(element.committed_states, accepted)

    def test_bar_strain_uses_physical_host_interpolation(self):
        host = NonlinearHex8Bbar(box(), LinearElastic3D(32e9, .2))
        start, end = host.kinematics.center+np.array([-.1, 0., 0.]), host.kinematics.center+np.array([.1, .05, 0.])
        bar = EmbeddedHex8Bar(host, start, end, 2e-4, UniaxialElastic(200e9))
        gradient = np.array([[3e-4, 5e-5, 0.], [1e-5, -2e-4, 0.], [0., 0., 7e-5]])
        u = (host.kinematics.coords @ gradient.T).ravel()
        expected = float(bar.direction @ gradient @ bar.direction)
        response = bar.evaluate(u)
        assert_allclose([point['strain'] for point in response.integration_points], expected, rtol=1e-12, atol=1e-18)
        assert_allclose(response.internal_force, response.stiffness @ u, rtol=1e-12, atol=1e-7)

    def test_nonlinear_hex_host_bar_fd_and_rollback(self):
        host = NonlinearHex8Bbar(box(),LinearElastic3D(32e9,.2))
        start,end = host.kinematics.center+np.array([-.1,-.03,0.]),host.kinematics.center+np.array([.1,.03,.02])
        bar = EmbeddedHex8Bar(host,start,end,2e-4,UniaxialSteel(200e9,500e6,3e9))
        u = (host.kinematics.coords @ np.diag([.004,.004,.004])).ravel()
        old = deepcopy(bar.committed_states)
        response = bar.evaluate(u)
        errors=[]
        for epsilon in (1e-7,1e-8,1e-9,1e-10):
            tangent = np.empty((24,24))
            for column in range(24):
                delta=np.eye(24)[column]*epsilon
                tangent[:,column]=(bar.evaluate(u+delta).internal_force-bar.evaluate(u-delta).internal_force)/(2*epsilon)
            errors.append(float(np.linalg.norm(response.stiffness-tangent)/np.linalg.norm(tangent)))
        print('Hex24 nonlinear bar FD steps/errors',list(zip((1e-7,1e-8,1e-9,1e-10),errors)),flush=True)
        # The active hardening branch is affine. Larger steps remain far from
        # yield and remove cancellation of the large constant plastic stress.
        self.assertLess(errors[0],2e-7)
        self.assertLess(errors[1],2e-7)
        self.assertEqual(bar.committed_states,old)
        bar.commit(response)
        accepted=deepcopy(bar.committed_states)
        bar.evaluate(u*1.2)
        self.assertEqual(bar.committed_states,accepted)

class StructuredHexTests(unittest.TestCase):
    def norm_close(self, actual, expected):
        difference = float(np.linalg.norm(np.asarray(actual)-np.asarray(expected)))
        scale = float(np.linalg.norm(expected))
        self.assertLessEqual(difference/scale if scale else difference, 1e-10)
    def mesh(self, data, size=.25):
        directory = tempfile.TemporaryDirectory(dir=workspace_scratch())
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'hex8_gate.mf'
        path.write_text(json.dumps(data), encoding='utf-8')
        dm = SolidDataManager(str(path))
        with contextlib.redirect_stdout(io.StringIO()):
            dm.process_all('C1')
            StructuredHex8Mesher(dm, mesh_size=size).mesh_all()
        self.assertEqual(json.loads(path.read_text()), data)
        return dm

    def resultant(self, dm, vector):
        xyz = np.array([node['coords'] for node in dm.nodes])
        forces = vector[:3*len(xyz)].reshape(-1, 3)
        return forces.sum(axis=0), np.cross(xyz, forces).sum(axis=0)

    def test_shared_cap_is_conforming_and_connectivity_is_deterministic(self):
        data = frame_model()
        data['nodes'].append(dict(id=3, x=2., y=0., z=0., restraints=[False]*6))
        data['elements'].append(dict(data['elements'][0], id=18, n1_id=2, n2_id=3))
        a, b = self.mesh(data), self.mesh(data)
        self.assertEqual(len(a.nodes), 54)
        self.assertEqual(len(a.elements), 16)
        self.assertEqual([element['node_indices'] for element in a.elements],
                         [element['node_indices'] for element in b.elements])
        first = {index for element in a.elements if element['source_member_id'] == 17 for index in element['node_indices']}
        second = {index for element in a.elements if element['source_member_id'] == 18 for index in element['node_indices']}
        self.assertEqual(len(first & second), 6)

    def test_duplicate_member_ids_are_rejected_before_cap_mapping(self):
        data = frame_model()
        data['nodes'].append(dict(id=3, x=2., y=0., z=0., restraints=[False]*6))
        data['elements'].append(dict(data['elements'][0], n1_id=2, n2_id=3))
        with self.assertRaisesRegex(ValueError, 'unique source member IDs'):
            self.mesh(data)

    def test_offset_cardinal_support_caps_and_resultant_virtual_work(self):
        data = frame_model(p1=(.3, -.2, .6), p2=(1.3, .2, 1.1))
        data['elements'][0].update(beta=31., cardinal=1, off_i=[.02, .04, -.03], off_j=[-.01, .06, .04])
        data['loads'] = [dict(type='nodal', node_id=2, pattern='D', fx=50., fy=-30., fz=80., mx=7., my=-9., mz=11.)]
        dm = self.mesh(data)
        vector = dm.build_load_vector()
        expected_force = 2*np.array([50., -30., 80.])
        expected_moment = 2*np.array([7., -9., 11.])+np.cross([1.3, .2, 1.1], expected_force)
        force, moment = self.resultant(dm, vector)
        assert_allclose(force, expected_force, rtol=2e-11, atol=2e-9)
        assert_allclose(moment, expected_moment, rtol=2e-11, atol=2e-9)
        omega = np.array([.14, -.07, .03])
        xyz = np.array([node['coords'] for node in dm.nodes])
        u = np.zeros(dm.total_dofs)
        u[:len(xyz)*3] = np.cross(omega, xyz).ravel()
        self.assertAlmostEqual(float(vector @ u), float(omega @ expected_moment), places=9)
        cap = dm.rigid_links[0]['slave_indices']
        self.assertEqual(len(cap), 6)
        member = dm.solid_load_transfer.member(17)
        local = (xyz[cap]-member.p1) @ member.rotation.T
        assert_allclose(local[:, 0], 0., rtol=0, atol=1e-12)
        self.assertTrue(np.all(local[:, 1] >= -1e-12) and np.all(local[:, 2] >= -1e-12))

    def test_self_weight_force_and_moment(self):
        data = frame_model(p1=(.1, .2, -.3), p2=(.9, .8, .4))
        data['elements'][0].update(beta=23., cardinal=9)
        data['load_patterns'][0]['sw_mult'] = .73
        dm = self.mesh(data)
        force, moment = self.resultant(dm, dm.build_load_vector())
        volumes = np.array([Hex8Kinematics(element['coords']).volume for element in dm.elements])
        centers = np.array([element['coords'].mean(axis=0) for element in dm.elements])
        weight = -24000.*volumes.sum()*.73*2
        expected_force = np.array([0., 0., weight])
        centroid = np.average(centers, weights=volumes, axis=0)
        assert_allclose(force, expected_force, rtol=1e-12, atol=1e-9)
        assert_allclose(moment, np.cross(centroid, expected_force), rtol=1e-12, atol=1e-9)

    def test_bar_on_internal_face_has_complete_single_host_coverage(self):
        dm = self.mesh(frame_model())
        material = LinearElastic3D(32e9, .2)
        elements = [NonlinearHex8Bbar(element['coords'], material) for element in dm.elements]
        definitions = [dict(id='face-bar', start=[0., 0., 0.], end=[1., 0., 0.], area=2e-4,
                            material=UniaxialElastic(200e9))]
        bars = build_embedded_hex_bars(definitions, elements, [element['id'] for element in dm.elements])
        self.assertEqual(len(bars), 4)
        self.assertAlmostEqual(sum(bar.length for _, bar in bars), 1., places=12)
        for (_, a), (_, b) in zip(bars[:-1], bars[1:]):
            assert_allclose(a.end, b.start, rtol=0, atol=1e-12)

    def test_unsupported_joint_and_section_gates(self):
        data = frame_model()
        data['nodes'].append(dict(id=3, x=1., y=1., z=0., restraints=[False]*6))
        data['elements'].append(dict(data['elements'][0], id=18, n1_id=2, n2_id=3))
        with self.assertRaisesRegex(ValueError, 'compatible shared-cap'):
            self.mesh(data)
        data = frame_model()
        data['sections'][0].update(type='circular', d=.3)
        with self.assertRaisesRegex(ValueError, 'rectangular'):
            self.mesh(data)

    def test_separate_solver_load_path_and_recoverable_snapshot(self):
        data = frame_model()
        data['loads'] = [dict(type='nodal', node_id=2, pattern='D', fz=-100.)]
        dm = self.mesh(data)
        solver = NonlinearHex8Solver(dm, options=NewtonOptions(max_iterations=12, max_cutbacks=0))
        result = solver.solve(dm.build_load_vector(), load_factors=[.5, 1.])
        self.assertTrue(result.converged)
        self.assertEqual([step['iterations'] for step in result.steps], [2, 2])
        self.assertEqual(len(result.element_results), len(dm.elements))
        self.assertTrue(all(len(record['integration_points']) == 8 for record in result.element_results))
        checkpoint = solver.capture_state()
        self.assertEqual(len(checkpoint['element_states'][0]), 8)
        with self.assertRaisesRegex(ValueError, 'small strain'):
            NonlinearHex8Solver(dm, geometric_nonlinearity=True)

    def test_separate_24dof_batch_matches_scalar_forces_tangents_histories(self):
        dm = self.mesh(frame_model())
        for concrete in (False, True):
            solver = NonlinearHex8Solver(dm, reinforcement=[dict(id='steel', start=[0., 0., 0.],
                end=[1., 0., 0.], area=2e-4, material=UniaxialElastic(200e9))])
            if concrete:
                for element in solver.elements:
                    element.material = ConcreteDamage3D(32e9, .2, 3e6, 30e6, 100., 15000.)
            rng = np.random.default_rng(2138)
            u = rng.normal(0., 1e-5, solver.total_dofs)
            for committed in (False, True):
                batch = BatchedHex8Evaluator(solver, chunk_size=3)._evaluate(u)
                self.assertIsNotNone(batch)
                for index, (element, dofs) in enumerate(zip(solver.elements, solver.dofs)):
                    scalar = element.evaluate(u[dofs])
                    self.norm_close(batch.element_stiffness[index], scalar.stiffness)
                    self.norm_close(batch.element_force[index], scalar.internal_force)
                    assert_allclose(batch.element_stiffness[index], scalar.stiffness, rtol=1e-10, atol=1e-7)
                    assert_allclose(batch.element_force[index], scalar.internal_force, rtol=1e-10, atol=1e-7)
                    self.assertEqual(batch.responses[index].trial_states, scalar.trial_states)
                    if not committed:
                        element.commit(scalar)
                for index, (host, bar) in enumerate(solver.bars):
                    scalar = bar.evaluate(u[solver.dofs[host]])
                    self.norm_close(batch.bar_stiffness[index], scalar.stiffness)
                    self.norm_close(batch.bar_force[index], scalar.internal_force)
                    assert_allclose(batch.bar_stiffness[index], scalar.stiffness, rtol=1e-10, atol=1e-7)
                    assert_allclose(batch.bar_force[index], scalar.internal_force, rtol=1e-10, atol=1e-7)
                    self.assertEqual(batch.bar_responses[index].trial_states, scalar.trial_states)
                    if not committed:
                        bar.commit(scalar)
                u *= .7

if __name__ == '__main__':
    unittest.main(verbosity=2)
