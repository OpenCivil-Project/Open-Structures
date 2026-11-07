import sys
from pathlib import Path
"""Separate Hex8 B-bar viscous finite-difference and batch/rollback gates."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
import numpy as np
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from core.solver.solid_elements.hex8 import NonlinearHex8Bbar, NATURAL_CORNERS
from core.solver.solid_elements.viscous_concrete import ViscoConcreteDamage3D, attempt_path_increment
from core.solver.solid_elements.hex8_solver import NonlinearHex8Solver
from core.solver.solid_elements.hex8_batch import BatchedHex8Evaluator

class HexViscosityTests(unittest.TestCase):
    def test_viscous_hex_batch_matches_scalar_and_commits_only_accepted_trials(self):
        coordinates = NATURAL_CORNERS*np.array([.3,.2,.15])/2
        material = ViscoConcreteDamage3D(32e9,.2,3e6,28e6,100.,15000.,1e-3)
        dm = SimpleNamespace(nodes=[{'idx':i,'coords':point,'restraints':[False]*3}
                                    for i,point in enumerate(coordinates)],
            elements=[{'id':1,'coords':coordinates,'node_indices':list(range(8)),
                       'element_type':'Hex8 B-bar','material':material}],
            total_dofs=24, rigid_links=[], raw={})
        solver = NonlinearHex8Solver(dm)
        displacement = (coordinates @ np.diag([2.6e-4,4e-5,-6e-5])).ravel()
        with attempt_path_increment(.002):
            evaluator = BatchedHex8Evaluator(solver)
            direct = evaluator.evaluate(displacement)
            self.assertIsNotNone(direct)
            self.assertIsNone(direct.responses[0]._integration_points)
            scalar = solver.elements[0].evaluate(displacement)
            relative = np.linalg.norm(direct.element_stiffness[0]-scalar.stiffness)/np.linalg.norm(scalar.stiffness)
            self.assertLessEqual(relative,1e-10)
            self.assertLessEqual(np.linalg.norm(direct.element_force[0]-scalar.internal_force)/np.linalg.norm(scalar.internal_force),1e-10)
            for expected, actual in zip(scalar.trial_states,direct.responses[0].trial_states):
                for key in expected:
                    np.testing.assert_allclose(actual[key],expected[key],rtol=1e-10,atol=1e-14)
            self.assertEqual(solver.elements[0].committed_states,[None]*8)
            solver.elements[0].commit(direct.responses[0])
            accepted = deepcopy(solver.elements[0].committed_states)
            evaluator.evaluate(displacement*1.3)
            self.assertEqual(solver.elements[0].committed_states,accepted)

    def test_full_24dof_viscous_tangent_has_fixed_pseudotime_and_rollback(self):
        coordinates = NATURAL_CORNERS*np.array([.3,.2,.15])/2
        material = ViscoConcreteDamage3D(32e9,.2,3e6,28e6,100.,15000.,1e-3)
        element = NonlinearHex8Bbar(coordinates, material)
        gradient = np.array([[2.6e-4,8e-6,1e-6],[8e-6,4e-5,2e-6],[1e-6,2e-6,-6e-5]])
        displacement = (coordinates @ gradient.T).ravel()
        with attempt_path_increment(.002):
            response = element.evaluate(displacement)
            errors = []
            for epsilon in (1e-8,1e-9,1e-10,1e-11):
                finite_difference = np.empty((24,24))
                for column in range(24):
                    step = np.eye(24)[column]*epsilon
                    finite_difference[:,column] = (element.evaluate(displacement+step).internal_force
                        -element.evaluate(displacement-step).internal_force)/(2*epsilon)
                errors.append(float(np.linalg.norm(response.stiffness-finite_difference)/np.linalg.norm(finite_difference)))
            print('Hex24 viscous FD steps/errors', list(zip((1e-8,1e-9,1e-10,1e-11),errors)),flush=True)
            self.assertLess(errors[1],errors[0])
            self.assertLess(errors[2],2e-7)
            self.assertLess(errors[3],2e-7)
            self.assertEqual(element.committed_states,[None]*8)
            for point in response.integration_points:
                self.assertGreater(point['inviscid_tensile_damage'],point['regularized_tensile_damage'])
                self.assertAlmostEqual(point['regularized_tensile_damage']/point['inviscid_tensile_damage'],2/3,places=13)
            element.commit(response)
            accepted = deepcopy(element.committed_states)
        with attempt_path_increment(.001):
            trial = element.evaluate(displacement*1.3)
            self.assertEqual(element.committed_states,accepted)
            for old,new in zip(accepted,trial.trial_states):
                self.assertGreaterEqual(new['inviscid_tensile_damage'],old['inviscid_tensile_damage'])
                self.assertGreaterEqual(new['regularized_tensile_damage'],old['regularized_tensile_damage'])

if __name__ == '__main__':
    unittest.main(verbosity=2)
