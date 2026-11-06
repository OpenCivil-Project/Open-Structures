"""Newton assembly reuse and sparse value maps against the original driver."""

import unittest
from types import SimpleNamespace

import numpy as np

from core.solver.solid_elements.materials import ConcreteDamage3D, UniaxialSteel
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, NewtonOptions
from core.solver.solid_elements.total_lagrangian import InvalidDeformationError
from core.solver.solid_elements.solid_result_io import _json_value
from scipy.sparse import csc_matrix
from solid_performance_support import assembly_case, scalar_assemble, short_run_solver
from solid_performance_real_support import original_solver_module
from test_solid_performance_oracle import assert_norm_close


def scaled_solver(original=False, line_search=False):
    # A well-conditioned workload for checking the original Armijo decisions;
    # no production tolerance/default or saved model setting is modified.
    source, reference, control = short_run_solver(False)
    dm = source.dm
    dm.elements[0]['material'] = ConcreteDamage3D(32000., .2, 3., 30., .0001, .015)
    corners = dm.elements[0]['coords'][:4]
    bars = [dict(id='newton', host_element_id=dm.elements[0]['id'],
                 start=np.array([.45,.2,.2,.15]) @ corners,
                 end=np.array([.2,.45,.2,.15]) @ corners, area=2e-4,
                 material=UniaxialSteel(200000., 400., 2000.))]
    module = original_solver_module() if original else None
    solver_type = module.NonlinearSolidSolver if module else NonlinearSolidSolver
    options_type = module.NewtonOptions if module else NewtonOptions
    solver = solver_type(dm, quadrature='keast14', reinforcement=bars,
                         geometric_nonlinearity=True, options=options_type(line_search=line_search))
    counter = [0]
    assemble = solver.assemble

    def counted(u):
        counter[0] += 1
        return assemble(u)

    solver.assemble = counted
    return solver, reference, control, counter


class ReusedAssemblyTests(unittest.TestCase):
    def test_rejected_invalid_candidates_keep_original_backtracking_and_failure_messages(self):
        for displacement_control in (False,True):
            outcomes = []
            for original in (True,False):
                module = original_solver_module() if original else None
                kind = module.NonlinearSolidSolver if module else NonlinearSolidSolver
                options_kind = module.NewtonOptions if module else NewtonOptions
                solver = kind.__new__(kind)
                solver.total_dofs = 1
                solver.options = options_kind(max_iterations=4 if displacement_control else 30)
                solver.dm = SimpleNamespace(raw={}, rigid_links=[])
                calls = []

                def assemble(u):
                    calls.append(float(u[0]))
                    if displacement_control and u[0] > .8:
                        raise ValueError('independent invalid control trial')
                    if not displacement_control and u[0] > 2.:
                        raise InvalidDeformationError('independent inverted load trial')
                    return csc_matrix([[3*u[0]**2]]), np.array([u[0]**3]), [], []

                solver.assemble = assemble
                if displacement_control:
                    with self.assertRaises(RuntimeError) as error:
                        solver._displacement_increment(np.array([.1]), .001, np.ones(1),
                            np.zeros(1), np.ones(1), 1., {}, 1e-12)
                    outcomes.append(str(error.exception))
                    self.assertTrue(any(value > .8 for value in calls))
                else:
                    result = solver._increment(np.array([.1]), 1., np.ones(1), {})
                    outcomes.append(_json_value(result[-1]))
                    self.assertTrue(any(value > 2. for value in calls))
            self.assertEqual(outcomes[0], outcomes[1])

    def test_displacement_control_on_off_matches_original_iterations_and_reuses_each_candidate(self):
        for line_search in (False, True):
            with self.subTest(line_search=line_search):
                before, p, c, before_count = scaled_solver(True, line_search)
                after, _, _, after_count = scaled_solver(False, line_search)
                expected = before.solve_displacement_control(p, c, 2e-5, load_factors=[.2,.6,1.])
                actual = after.solve_displacement_control(p, c, 2e-5, load_factors=[.2,.6,1.])
                iterations = [step['iterations'] for step in expected.steps]
                self.assertEqual([step['iterations'] for step in actual.steps], iterations)
                self.assertEqual(after.failed_attempts, before.failed_attempts)
                self.assertEqual(before_count[0]-after_count[0], sum(iterations))
                for field in ('displacements','reactions','load_factor','external_loads'):
                    assert_norm_close(self, getattr(actual, field), getattr(expected, field), 1e-9)

    def test_load_control_on_off_matches_original_iterations_and_reuses_each_candidate(self):
        for line_search in (False, True):
            with self.subTest(line_search=line_search):
                before, p, _, before_count = scaled_solver(True, line_search)
                after, _, _, after_count = scaled_solver(False, line_search)
                load = .003 * p
                expected = before.solve(load, load_factors=[.5,1.])
                actual = after.solve(load, load_factors=[.5,1.])
                iterations = [step['iterations'] for step in expected.steps]
                self.assertEqual([step['iterations'] for step in actual.steps], iterations)
                self.assertEqual(after.failed_attempts, before.failed_attempts)
                self.assertEqual(before_count[0]-after_count[0], sum(iterations))
                for field in ('displacements','reactions','load_factor'):
                    assert_norm_close(self, getattr(actual, field), getattr(expected, field), 1e-9)

    def test_cached_sparse_assembly_and_free_tangent_match_original_with_changing_zeros(self):
        for curved in (False,True):
            for geometric in (False,True):
                solver, u = assembly_case(curved, geometric, True)
                free = np.ones(solver.total_dofs, dtype=bool)
                free[::4] = False
                for displacement in (np.zeros_like(u), u, .7*u):
                    expected = scalar_assemble(solver, displacement)
                    actual = solver.assemble(displacement)
                    assert_norm_close(self, actual[0].toarray(), expected[0].toarray())
                    assert_norm_close(self, actual[1], expected[1])
                    np.testing.assert_array_equal(actual[0].toarray(), expected[0].toarray())
                    np.testing.assert_array_equal(actual[1], expected[1])
                    fresh = actual[0][free,:][:,free]
                    cached = solver._free_tangent(actual[0], free)
                    np.testing.assert_array_equal(cached.toarray(), fresh.toarray())
                    np.testing.assert_array_equal(cached.indices, fresh.indices)
                    np.testing.assert_array_equal(cached.indptr, fresh.indptr)
                    repeated = solver._free_tangent(actual[0], free)
                    np.testing.assert_array_equal(repeated.data, cached.data)

    def test_free_mask_cache_depends_only_on_restrained_indices(self):
        solver, _ = assembly_case()
        first = solver._free_mask({0:0., 3:1.})
        second = solver._free_mask({3:7., 0:5.})
        self.assertIs(first, second)
        changed = solver._free_mask({0:0.})
        self.assertFalse(first[3]); self.assertTrue(changed[3])

    def test_modified_maps_retain_original_scatter_and_sparse_behavior(self):
        for change in ('rows', 'dofs'):
            solver, u = assembly_case(curved=True, geometric=True, damaged=True)
            if change == 'rows':
                solver.rows[0] = solver.rows[1]
            else:
                solver.dofs[0,1] = solver.dofs[0,0]
                solver.dofs[0,2] = -1
            expected = scalar_assemble(solver, u)
            actual = solver.assemble(u)
            assert_norm_close(self, actual[0].toarray(), expected[0].toarray())
            assert_norm_close(self, actual[1], expected[1])

    def test_returned_free_tangent_indices_cannot_corrupt_cached_pattern(self):
        solver, u = assembly_case()
        stiffness = solver.assemble(u)[0]
        free = solver._free_mask({0:0.})
        expected = stiffness[free,:][:,free].toarray()
        first = solver._free_tangent(stiffness, free)
        first.indices[:] = 0
        np.testing.assert_array_equal(solver._free_tangent(stiffness, free).toarray(), expected)


if __name__ == '__main__':
    unittest.main()
