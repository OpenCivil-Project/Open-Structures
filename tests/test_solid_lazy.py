"""Scalar-oracle checks for deferred solid integration-point records."""

import copy
import unittest
from unittest.mock import patch

import numpy as np

from core.solver.solid_elements.embedded_reinforcement import EmbeddedBarSegment
from core.solver.solid_elements.materials import (
    ConcreteDamage3D, J2Steel3D, LinearElastic3D, MaterialResponse,
    UniaxialElastic, UniaxialSteel,
)
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.tet10 import NATURAL_NODES
from core.solver.solid_elements.total_lagrangian import (
    InvalidDeformationError, TotalLagrangianTet10,
)


def assert_tree_equal(test, actual, expected):
    """Compare all record keys, strings, scalar values and array contents."""
    if isinstance(expected, dict):
        test.assertEqual(set(actual), set(expected))
        for key in expected:
            assert_tree_equal(test, actual[key], expected[key])
    elif isinstance(expected, np.ndarray):
        np.testing.assert_array_equal(actual, expected)
    elif isinstance(expected, (list, tuple)):
        test.assertEqual(len(actual), len(expected))
        for a, e in zip(actual, expected):
            assert_tree_equal(test, a, e)
    else:
        test.assertEqual(actual, expected)


def coordinates(curved=False):
    result = NATURAL_NODES @ np.array([[.2, .01, .02], [0, .18, .01], [.01, 0, .22]])
    if curved:
        result = result.copy()
        result[4:] += np.random.default_rng(790).normal(0, .001, (6, 3))
    return result


def materials():
    return [LinearElastic3D(30e9, .2),
            ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100., 15000.),
            J2Steel3D(200e9, .27, 400e6, 2e9)]


class LazyElementTests(unittest.TestCase):
    def test_scalar_records_and_numerics_are_exact_for_builtins(self):
        rng = np.random.default_rng(791)
        for element_type in (NonlinearTet10, TotalLagrangianTet10):
            for curved in (False, True):
                for quadrature in ('four', 'keast14'):
                    for material in materials():
                        with self.subTest(element=element_type.__name__, curved=curved,
                                          quadrature=quadrature, material=type(material).__name__):
                            element = element_type(coordinates(curved), material, quadrature)
                            for history in (False, True):
                                if history:
                                    element.commit(element.evaluate(rng.normal(0, .0003, 30)))
                                u = rng.normal(0, .00008, 30)
                                eager = element.evaluate(u)
                                trial = element.evaluate_trial(u)
                                np.testing.assert_array_equal(trial.stiffness, eager.stiffness)
                                np.testing.assert_array_equal(trial.internal_force, eager.internal_force)
                                assert_tree_equal(self, trial.trial_states, eager.trial_states)
                                assert_tree_equal(self, element.result_record(17, trial),
                                                  element.result_record(17, eager))

    def test_diagnostics_are_deferred_and_built_once(self):
        for element_type in (NonlinearTet10, TotalLagrangianTet10):
            element = element_type(coordinates(), materials()[1], 'keast14')
            u = np.random.default_rng(792).normal(0, .0001, 30)
            with patch('numpy.linalg.eigvalsh', wraps=np.linalg.eigvalsh) as eigenvalues:
                trial = element.evaluate_trial(u)
                self.assertEqual(eigenvalues.call_count, 0)
                cloned = copy.deepcopy(trial)
                self.assertEqual(eigenvalues.call_count, 0)
                self.assertEqual(len(trial.integration_points), 14)
                self.assertEqual(eigenvalues.call_count, 28)
                self.assertIs(trial.integration_points, trial.integration_points)
                self.assertEqual(eigenvalues.call_count, 28)
                self.assertEqual(len(cloned.integration_points), 14)
                self.assertEqual(eigenvalues.call_count, 56)

    def test_builtin_trial_does_not_deepcopy_each_point(self):
        for element_type in (NonlinearTet10, TotalLagrangianTet10):
            for material in materials():
                element = element_type(coordinates(), material, 'keast14')
                u = np.random.default_rng(793).normal(0, .0002, 30)
                element.commit(element.evaluate(u))
                with patch('core.solver.solid_elements.nonlinear_element.deepcopy',
                           side_effect=AssertionError('hot-path deepcopy')):
                    with patch('core.solver.solid_elements.total_lagrangian.deepcopy',
                               side_effect=AssertionError('hot-path deepcopy')):
                        trial = element.evaluate_trial(u * .6)
                self.assertEqual(len(trial.trial_states), 14)

    def test_record_snapshot_is_independent_and_excludes_newton_arrays(self):
        element = TotalLagrangianTet10(coordinates(), materials()[2], 'keast14')
        u = np.random.default_rng(798).normal(0, .0003, 30)
        expected = element.result_record(17, element.evaluate(u))
        trial = element.evaluate_trial(u)
        with patch('numpy.linalg.eigvalsh', wraps=np.linalg.eigvalsh) as eigenvalues:
            snapshot = trial.record_snapshot()
            self.assertEqual(eigenvalues.call_count, 0)
        self.assertIsNone(snapshot.stiffness)
        self.assertIsNone(snapshot.internal_force)
        trial.trial_states[0]['plastic_strain'][0] += 1.
        trial.integration_points[0]['stress'][0] += 1.
        element.kinematics.coords += 1.
        element.kinematics.quadrature_points += 1.
        assert_tree_equal(self, element.result_record(17, snapshot), expected)

    def test_trial_point_commit_and_result_states_are_independent(self):
        element = TotalLagrangianTet10(coordinates(), materials()[2], 'keast14')
        u = np.random.default_rng(794).normal(0, .0003, 30)
        expected = element.evaluate(u)
        trial = element.evaluate_trial(u)
        trial.trial_states[0]['plastic_strain'][0] += .25
        trial.trial_states[0]['plastic_strain'][1] -= .25
        assert_tree_equal(self, trial.integration_points, expected.integration_points)
        element.commit(trial)
        committed = copy.deepcopy(element.committed_states)
        trial.trial_states[0]['plastic_strain'][0] += .5
        trial.integration_points[0]['stress'][0] += 1.
        assert_tree_equal(self, element.committed_states, committed)
        assert_tree_equal(self, element.committed_response.integration_points,
                          expected.integration_points)
        record = element.result_record(18)
        record['integration_points'][0]['state']['plastic_strain'][0] += 1.
        record['integration_points'][0]['stress'][0] += 1.
        assert_tree_equal(self, element.committed_response.integration_points,
                          expected.integration_points)
        element.evaluate_trial(-u)
        element.revert()
        assert_tree_equal(self, element.committed_states, committed)

    def test_custom_material_and_material_response_hooks_use_scalar_contract(self):
        class MutatingMaterial(LinearElastic3D):
            def integrate(self, strain, committed_state=None, characteristic_length=None):
                old = committed_state if committed_state is not None else {}
                old['visits'] = old.get('visits', 0) + 1
                return MaterialResponse(self.C @ strain, self.C.copy(), old,
                                        {'custom_output': [old['visits']], 'weight': -3.})

        class HookElement(NonlinearTet10):
            def material_response(self, strain, q):
                response = super().material_response(strain, q)
                response.outputs['custom_hook'] = q
                return response

        for element_type, material in (
                (NonlinearTet10, MutatingMaterial(30e9, .2)),
                (TotalLagrangianTet10, MutatingMaterial(30e9, .2)),
                (HookElement, LinearElastic3D(30e9, .2))):
            element = element_type(coordinates(), material, 'four')
            element.committed_states = [{'visits': 7} for _ in range(4)]
            old = copy.deepcopy(element.committed_states)
            u = np.random.default_rng(795).normal(0, .0001, 30)
            eager = element.evaluate(u)
            trial = element.evaluate_trial(u)
            assert_tree_equal(self, trial.integration_points, eager.integration_points)
            assert_tree_equal(self, element.committed_states, old)

    def test_invalid_displacements_and_histories_match_scalar_errors(self):
        for element_type in (NonlinearTet10, TotalLagrangianTet10):
            element = element_type(coordinates(), materials()[1], 'keast14')
            for u in (np.zeros(29), np.full(30, np.nan), np.full(30, np.inf)):
                with self.assertRaises(ValueError) as expected:
                    element.evaluate(u)
                with self.assertRaises(type(expected.exception)) as actual:
                    element.evaluate_trial(u)
                self.assertEqual(str(actual.exception), str(expected.exception))
            for state in ({'kappa_t': -1.}, {'kappa_c': np.nan},
                          {'characteristic_length': element.kinematics.characteristic_length * 2}):
                element.committed_states[0] = state
                with self.assertRaises(ValueError) as expected:
                    element.evaluate(np.zeros(30))
                with self.assertRaises(type(expected.exception)) as actual:
                    element.evaluate_trial(np.zeros(30))
                self.assertEqual(str(actual.exception), str(expected.exception))

    def test_replaced_class_material_hook_keeps_scalar_behavior(self):
        original_hook = NonlinearTet10.material_response

        def hooked(element, strain, q):
            response = original_hook(element, strain, q)
            response.outputs['class_hook'] = q
            return response

        for element_type in (NonlinearTet10, TotalLagrangianTet10):
            element = element_type(coordinates(), materials()[1], 'four')
            u = np.random.default_rng(799).normal(0, .0001, 30)
            with patch.object(NonlinearTet10, 'material_response', hooked):
                eager = element.evaluate(u)
                trial = element.evaluate_trial(u)
            assert_tree_equal(self, trial.integration_points, eager.integration_points)

    def test_inverted_and_extreme_finite_deformations_match_scalar(self):
        element = TotalLagrangianTet10(coordinates(), LinearElastic3D(30e9, .2), 'keast14')
        u = np.zeros((10, 3))
        u[:, 0] = -2 * element.kinematics.coords[:, 0]
        with self.assertRaises(InvalidDeformationError) as expected:
            element.evaluate(u.ravel())
        with self.assertRaises(InvalidDeformationError) as actual:
            element.evaluate_trial(u.ravel())
        self.assertEqual(str(actual.exception), str(expected.exception))
        # A representable input can overflow intermediate diagnostics; replay
        # the scalar path rather than change when those exceptions are raised.
        huge = np.zeros((10, 3))
        huge[:, 0] = 1e150 * element.kinematics.coords[:, 1]
        with np.errstate(over='ignore', invalid='ignore'):
            try:
                eager = element.evaluate(huge.ravel())
            except Exception as failure:
                with self.assertRaises(type(failure)) as actual:
                    element.evaluate_trial(huge.ravel())
                self.assertEqual(str(actual.exception), str(failure))
            else:
                trial = element.evaluate_trial(huge.ravel())
                np.testing.assert_array_equal(trial.stiffness, eager.stiffness)
                np.testing.assert_array_equal(trial.internal_force, eager.internal_force)
                assert_tree_equal(self, trial.integration_points, eager.integration_points)


class LazyBarTests(unittest.TestCase):
    def make_bar(self, geometric, material):
        host_type = TotalLagrangianTet10 if geometric else NonlinearTet10
        host = host_type(coordinates(), LinearElastic3D(30e9, .2), 'keast14')
        start = np.array([.12, .12, .12]) @ np.array([[.2, .01, .02], [0, .18, .01], [.01, 0, .22]])
        end = np.array([.6, .12, .12]) @ np.array([[.2, .01, .02], [0, .18, .01], [.01, 0, .22]])
        return EmbeddedBarSegment(host, start, end, .0001, material, bar_id=19, order=4)

    def test_scalar_bar_numerics_and_records_are_exact(self):
        for geometric in (False, True):
            for material in (UniaxialElastic(200e9), UniaxialSteel(200e9, 400e6, 2e9)):
                bar = self.make_bar(geometric, material)
                u = np.random.default_rng(796).normal(0, .0003, 30)
                for history in (False, True):
                    if history:
                        bar.commit(bar.evaluate(u * 2))
                    eager = bar.evaluate(u)
                    with patch('core.solver.solid_elements.embedded_reinforcement.deepcopy',
                               side_effect=AssertionError('hot-path deepcopy')):
                        trial = bar.evaluate_trial(u)
                    np.testing.assert_array_equal(trial.stiffness, eager.stiffness)
                    np.testing.assert_array_equal(trial.internal_force, eager.internal_force)
                    assert_tree_equal(self, trial.trial_states, eager.trial_states)
                    assert_tree_equal(self, bar.result_record(17, trial), bar.result_record(17, eager))
                    bar.commit(trial)
                    saved = copy.deepcopy(bar.committed_response.integration_points)
                    trial.integration_points[0]['stress'] += 1.
                    assert_tree_equal(self, bar.committed_response.integration_points, saved)

    def test_collapsed_bar_and_invalid_displacements_match_scalar(self):
        bar = self.make_bar(True, UniaxialElastic(200e9))
        collapsed = -bar.host.kinematics.coords.ravel()
        for u in (collapsed, np.zeros(29), np.full(30, np.nan)):
            with self.assertRaises(ValueError) as expected:
                bar.evaluate(u)
            with self.assertRaises(type(expected.exception)) as actual:
                bar.evaluate_trial(u)
            self.assertEqual(str(actual.exception), str(expected.exception))


if __name__ == '__main__':
    unittest.main()
