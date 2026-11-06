"""Chunked solid arrays against preserved scalar element/bar evaluation."""

import copy
import unittest

import numpy as np

from core.solver.solid_elements.batch_assembler import BatchedSolidEvaluator
from core.solver.solid_elements.materials import J2Steel3D, LinearElastic3D
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.total_lagrangian import TotalLagrangianTet10
from solid_performance_support import assembly_case, scalar_assemble
from test_solid_performance_oracle import assert_norm_close


def assert_tree_close(test, actual, expected, metric=None):
    if isinstance(expected, dict):
        test.assertEqual(set(actual), set(expected))
        for key in expected:
            assert_tree_close(test, actual[key], expected[key], metric)
    elif isinstance(expected, np.ndarray):
        test.observe_norm(actual, expected, metric)
    elif isinstance(expected, (list, tuple)):
        test.assertEqual(len(actual), len(expected))
        for a, e in zip(actual, expected):
            assert_tree_close(test, a, e, metric)
    elif isinstance(expected, (float, int, np.number)):
        test.observe_norm(actual, expected, metric)
    else:
        test.assertEqual(actual, expected)


class BatchedAssemblyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.maximum_relative_differences = {}

    @classmethod
    def tearDownClass(cls):
        values = ', '.join(f'{name}={value:.17g}' for name, value in
                           sorted(cls.maximum_relative_differences.items()))
        print(f'Batched assembly maximum norm relative differences: {values}')

    def observe_norm(self, actual, expected, metric):
        assert_norm_close(self, actual, expected)
        if metric is not None:
            a, b = np.asarray(actual, dtype=float), np.asarray(expected, dtype=float)
            difference, scale = float(np.linalg.norm(a-b)), float(np.linalg.norm(b))
            relative = difference/scale if scale else (0. if difference == 0. else float('inf'))
            maxima = type(self).maximum_relative_differences
            maxima[metric] = max(maxima.get(metric, 0.), relative)

    def check_local(self, solver, displacement, evaluator=None):
        evaluator = evaluator or BatchedSolidEvaluator(solver, chunk_size=3)
        actual = evaluator.evaluate(displacement)
        if actual is None:
            # Surface an implementation exception rather than hiding it behind
            # the deliberately safe public scalar fallback during these tests.
            actual = evaluator._evaluate(displacement)
        self.assertIsNotNone(actual, 'Normal built-in workload must use batching')
        expected = scalar_assemble(solver, displacement)
        for index, (element, dofs, response) in enumerate(zip(solver.elements, solver.dofs, actual.responses)):
            reference = expected[2][index]
            self.observe_norm(actual.element_stiffness[index], reference.stiffness, 'element_stiffness')
            self.observe_norm(actual.element_force[index], reference.internal_force, 'element_force')
            assert_tree_close(self, response.trial_states, reference.trial_states, 'element_trial_states')
            assert_tree_close(self, element.result_record(solver.element_ids[index], response),
                              element.result_record(solver.element_ids[index], reference), 'element_records')
        for number, ((index, bar), response) in enumerate(zip(solver.bars, actual.bar_responses)):
            reference = expected[3][number]
            self.observe_norm(actual.bar_stiffness[number], reference.stiffness, 'bar_stiffness')
            self.observe_norm(actual.bar_force[number], reference.internal_force, 'bar_force')
            assert_tree_close(self, response.trial_states, reference.trial_states, 'bar_trial_states')
            assert_tree_close(self, bar.result_record(solver.element_ids[index], response),
                              bar.result_record(solver.element_ids[index], reference), 'bar_records')
        return actual, evaluator

    def test_affine_curved_virgin_damaged_four_keast14_and_chunk_boundaries(self):
        for quadrature in ('four', 'keast14'):
            for curved in (False, True):
                for geometric in (False, True):
                    for damaged in (False, True):
                        with self.subTest(quadrature=quadrature, curved=curved, geometric=geometric, damaged=damaged):
                            solver, u = assembly_case(curved, geometric, damaged, quadrature)
                            actual, evaluator = self.check_local(solver, u)
                            repeat = evaluator.evaluate(u)
                            np.testing.assert_array_equal(repeat.element_stiffness, actual.element_stiffness)
                            np.testing.assert_array_equal(repeat.element_force, actual.element_force)
                            np.testing.assert_array_equal(repeat.bar_stiffness, actual.bar_stiffness)

    def test_mixed_material_kinematics_quadrature_groups(self):
        solver, u = assembly_case(True, True, False)
        for index, element in enumerate(solver.elements):
            if index % 3 == 0:
                element.material = LinearElastic3D(32e9, .2)
            elif index % 3 == 1:
                element.material = J2Steel3D(200e9, .28, 400e6, 2e9)
            if index % 2:
                element_type = NonlinearTet10 if index == 1 else TotalLagrangianTet10
                solver.elements[index] = element_type(element.kinematics.coords, element.material, 'four')
        self.check_local(solver, u)

    def test_public_geometry_parameter_and_nested_history_edits_refresh_cache(self):
        for geometric in (False, True):
            solver, u = assembly_case(True, geometric, True)
            _, evaluator = self.check_local(solver, u)
            element = solver.elements[0]
            element.committed_states[0]['kappa_t'] += .0003
            self.check_local(solver, u, evaluator)
            element.committed_states = copy.deepcopy(element.committed_states)
            self.check_local(solver, u, evaluator)
            element.material.C[0, 0] *= 1.02
            element.material.mu *= .99
            self.check_local(solver, u, evaluator)
            kin = element.kinematics
            if geometric:
                kin.gradients[0, 0, 0] *= 1.001
            else:
                kin.B_matrices[0, 0, 0] *= 1.001
            kin.weights[0] *= 1.01
            kin.coords[0, 0] += .0001
            kin.quadrature_points[0, 0] += .0001
            self.check_local(solver, u, evaluator)
            bar = solver.bars[0][1]
            bar.committed_states[0]['plastic_strain'] += .0001
            bar.material.E *= .98
            bar.area *= 1.01
            bar.B[0, 0] *= 1.001
            if geometric:
                bar.directional_gradients[0, 0] *= 1.001
            self.check_local(solver, u, evaluator)

    def test_j2_plastic_array_nested_edit_refreshes_packed_histories(self):
        solver, u = assembly_case(False, False, False)
        element = solver.elements[0]
        element.material = J2Steel3D(200e9, .27, 400e6, 2e9)
        element.committed_states = [element.material.initial_state() for _ in element.committed_states]
        _, evaluator = self.check_local(solver, u)
        plastic = element.committed_states[0]['plastic_strain']
        plastic[0] += .0001
        plastic[1] -= .0001
        self.check_local(solver, u, evaluator)

    def test_zero_repeated_zero_trace_tension_compression_shear_strains(self):
        tensors = [np.zeros((3, 3)), np.diag([.0002, .0002, .0002]),
                   np.diag([-.0002, -.0002, -.0002]), np.diag([.0002, -.0002, 0.]),
                   np.array([[0., .0002, 0.], [.0002, 0., 0.], [0., 0., 0.]])]
        for geometric in (False, True):
            solver, _ = assembly_case(False, geometric, True)
            evaluator = BatchedSolidEvaluator(solver, chunk_size=3)
            xyz = np.empty((solver.total_dofs//3, 3))
            for node in solver.dm.nodes:
                xyz[node['idx']] = node['coords']
            for tensor in tensors:
                with self.subTest(geometric=geometric, tensor=tensor.tolist()):
                    if geometric:
                        values, vectors = np.linalg.eigh(np.eye(3)+2*tensor)
                        f = (vectors*np.sqrt(values)) @ vectors.T
                        u = (xyz @ (f-np.eye(3)).T).ravel()
                    else:
                        u = (xyz @ tensor.T).ravel()
                    self.check_local(solver, u, evaluator)

    def test_continuum_response_stiffness_stays_separate_from_bar_additions(self):
        solver, u = assembly_case(True, True, True)
        batch, _ = self.check_local(solver, u)
        original = batch.element_stiffness.copy()
        assembly_values = batch.element_stiffness.copy()
        for number, (index, _) in enumerate(solver.bars):
            assembly_values[index] += batch.bar_stiffness[number]
        np.testing.assert_array_equal(batch.element_stiffness, original)
        for index, response in enumerate(batch.responses):
            np.testing.assert_array_equal(response.stiffness, original[index])

    def test_original_concrete_products_and_quadrature_additions_are_bitwise(self):
        for geometric in (False, True):
            solver, u = assembly_case(True, geometric, True)
            result = BatchedSolidEvaluator(solver, chunk_size=3).evaluate(u)
            self.assertIsNotNone(result)
            expected = scalar_assemble(solver, u)
            np.testing.assert_array_equal(result.element_stiffness,
                                          np.stack([r.stiffness for r in expected[2]]))
            np.testing.assert_array_equal(result.element_force,
                                          np.stack([r.internal_force for r in expected[2]]))
            np.testing.assert_array_equal(result.bar_stiffness,
                                          np.stack([r.stiffness for r in expected[3]]))
            np.testing.assert_array_equal(result.bar_force,
                                          np.stack([r.internal_force for r in expected[3]]))

    def test_near_collapsed_bar_norm_threshold_matches_scalar(self):
        solver, _ = assembly_case(False, True, False)
        xyz = np.empty((solver.total_dofs//3, 3))
        for node in solver.dm.nodes:
            xyz[node['idx']] = node['coords']
        evaluator = BatchedSolidEvaluator(solver)
        # Isolate bars so a volume collapse does not hide their own threshold.
        bar = solver.bars[0][1]
        for stretch in (0., 1e-10, 1.00001e-10, 1e-9):
            u = ((stretch-1)*xyz).ravel()
            with self.subTest(stretch=stretch):
                try:
                    expected = bar.evaluate(u[solver.dofs[solver.bars[0][0]]])
                except ValueError:
                    continue
                data, q = evaluator._geometry(bar, True, bar=True)
                old = evaluator._history(bar, q)
                stacked, packed = evaluator._stack(('threshold', stretch), [data], [old], {})
                actual = evaluator._bars(bar.material, u[solver.dofs[[solver.bars[0][0]]]], stacked, packed, True)
                if actual is not None:
                    self.observe_norm(actual[0][0], expected.stiffness, 'bar_stiffness')
                    self.observe_norm(actual[1][0], expected.internal_force, 'bar_force')


if __name__ == '__main__':
    unittest.main()
