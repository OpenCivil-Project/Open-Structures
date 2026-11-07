import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0, str(root/"tests"))
from core.solver.solid_elements import solid_arc_length as arc
import numpy as np
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, _IncrementFailure
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


class ArcLengthTests(unittest.TestCase):
    def create(self):
        dm, _ = condensed_dm()
        reference = np.zeros(dm.total_dofs)
        reference[3] = .1
        control = np.zeros(dm.total_dofs)
        control[3] = 1.
        return dm, reference, control

    def test_both_controllers_terminal_exact_with_negative_and_positive_targets(self):
        for kind in ("spherical", "cylindrical"):
            for target in (-.001, .001):
                with self.subTest(kind=kind, target=target):
                    dm, reference, control = self.create()
                    baseline = NonlinearSolidSolver(dm, options=strict_options()).solve_displacement_control(
                        reference, control, target, load_factors=[.5, 1.])
                    solver = NonlinearSolidSolver(dm, options=strict_options())
                    result = arc.solve_arc_length(solver, reference, control, target,
                        settings=arc.ArcLengthOptions(kind=kind, initial_fraction=.17, maximum_fraction=.23))
                    np.testing.assert_allclose(result.displacements, baseline.displacements, rtol=1e-9, atol=0)
                    np.testing.assert_allclose(result.reactions, baseline.reactions, rtol=1e-9, atol=0)
                    self.assertAlmostEqual(result.load_factor, baseline.load_factor, places=10)
                    self.assertEqual(result.control_displacement, target)
                    self.assertEqual(result.path_factor, 1.)
                    self.assertTrue(result.steps[-1]["arc_terminal_displacement_control"])
                    self.assertTrue(all(step["residual_norm"] <= step["force_tolerance"] for step in result.steps))

    def test_continuation_keeps_actual_initial_external_loads_and_reversal(self):
        dm, reference, control = self.create()
        first = NonlinearSolidSolver(dm, options=strict_options())
        initial = arc.solve_arc_length(first, reference, control, .001)
        second = NonlinearSolidSolver(dm, options=strict_options())
        continued = arc.solve_arc_length(second, reference, control, -.001, initial_result=initial)
        reference_result = NonlinearSolidSolver(dm, options=strict_options()).solve_displacement_control(
            reference, control, -.001, initial_result=initial, load_factors=[.5, 1.])
        np.testing.assert_allclose(continued.external_loads, reference_result.external_loads, rtol=1e-9, atol=0)
        np.testing.assert_allclose(continued.displacements, reference_result.displacements, rtol=1e-9, atol=0)

    def test_rejected_attempt_rolls_back_and_smaller_radius_reaches_target(self):
        dm, reference, control = self.create()
        original = arc._attempt
        calls = []
        def reject_once(*args, **kwargs):
            calls.append(args[8])
            if len(calls) == 1:
                raise _IncrementFailure("deliberate trial rejection")
            return original(*args, **kwargs)
        solver = NonlinearSolidSolver(dm, options=strict_options())
        with patch.object(arc, "_attempt", side_effect=reject_once):
            result = arc.solve_arc_length(solver, reference, control, -.001)
        self.assertTrue(result.converged)
        self.assertEqual(len(solver.failed_attempts), 1)
        self.assertEqual(calls[1], calls[0]*.5)
        self.assertEqual(result.control_displacement, -.001)

    def test_actual_inverted_tl_predictor_rolls_back_and_reduces_radius(self):
        from copy import deepcopy
        from core.solver.solid_elements.total_lagrangian import InvalidDeformationError
        dm, reference, control = self.create()
        solver = NonlinearSolidSolver(dm, options=strict_options(), geometric_nonlinearity=True)
        original = arc._attempt
        radii, rejected_states = [], []
        def excessive_first_radius(*args, **kwargs):
            radii.append(args[8])
            if len(radii) != 1:
                return original(*args, **kwargs)
            before = deepcopy(solver.elements[0].committed_states)
            trial = list(args)
            # Exercise actual TL Tet10 Jacobian rejection; do not mock a
            # deformation exception or modify the element/material law.
            trial[8] *= 1e6
            try:
                return original(*trial, **kwargs)
            except _IncrementFailure as failure:
                self.assertIsInstance(failure.__cause__, InvalidDeformationError)
                rejected_states.append(deepcopy(solver.elements[0].committed_states))
                self.assertEqual(before, rejected_states[-1])
                np.testing.assert_array_equal(solver.result.displacements, np.zeros(solver.total_dofs))
                raise
        with patch.object(arc, '_attempt', side_effect=excessive_first_radius):
            result = arc.solve_arc_length(solver, reference, control, -.001,
                settings=arc.ArcLengthOptions(initial_fraction=.17, maximum_fraction=.23))
        self.assertEqual(len(rejected_states), 1)
        self.assertEqual(radii[1], radii[0]*.5)
        self.assertIn('Invalid arc-length deformation trial', solver.failed_attempts[0]['reason'])
        self.assertTrue(result.converged)
        self.assertEqual(result.control_displacement, -.001)
        self.assertTrue(result.steps[-1]['arc_terminal_displacement_control'])

    def test_invalid_target_does_not_change_material_histories(self):
        dm, reference, control = self.create()
        solver = NonlinearSolidSolver(dm, options=strict_options())
        before = [list(element.committed_states) for element in solver.elements]
        with self.assertRaises(ValueError):
            arc.solve_arc_length(solver, reference, control, float("nan"))
        self.assertEqual([element.committed_states for element in solver.elements], before)

    def test_engine_dispatches_both_controllers_and_records_actual_control(self):
        from core.solver.solid_elements import solid_main_engine as engine
        from core.solver.solid_elements.frame_case import SolidCasePlan
        from core.solver.solid_elements.solid_run_control import SolidRunControl
        from core.solver.solid_elements.solid_run_settings import SolidRunSettings
        for kind in ('spherical', 'cylindrical'):
            with self.subTest(kind=kind):
                dm, reference, control = self.create()
                dm.raw = {'elements': [{'id': 7}], 'load_cases': [{'name': 'ARC', 'type': 'Nonlinear Static'}]}
                plan = SolidCasePlan('ARC', 'Nonlinear Static', {}, strict_options(),
                    np.array([.5, 1.]), reference, load_application='Displacement Control',
                    control_vector=control, target_displacement=.001)
                observer = SolidRunControl(callback=lambda *args: None)
                with patch.object(engine, '_saved_case_plans', return_value=[plan]):
                    success, returned, _, _ = engine.run_solid_analysis('unused.mf', 'ARC',
                        existing_dm=dm, nonlinear=True, reinforcement=[], run_control=observer,
                        settings=SolidRunSettings(control_method=kind, initial_fraction=.17, maximum_fraction=.23))
                self.assertTrue(success, dm.solid_error)
                self.assertIs(returned, dm)
                self.assertEqual(dm.solid_result.control_displacement, .001)
                self.assertEqual(dm.solid_run_metadata['effective_settings'][0]['control_method'], kind)
                self.assertTrue(observer.accepted_snapshots[-1]['arc_terminal_displacement_control'])

    def test_engine_rejects_arc_for_saved_full_load_without_committing(self):
        from core.solver.solid_elements import solid_main_engine as engine
        from core.solver.solid_elements.frame_case import SolidCasePlan
        from core.solver.solid_elements.solid_run_control import SolidRunControl
        from core.solver.solid_elements.solid_run_settings import SolidRunSettings
        dm, reference, control = self.create()
        dm.raw = {'elements': [{'id': 7}], 'load_cases': [{'name': 'ARC', 'type': 'Nonlinear Static'}]}
        plan = SolidCasePlan('ARC', 'Nonlinear Static', {}, strict_options(), np.array([.5, 1.]), reference)
        observer = SolidRunControl(callback=lambda *args: None)
        with patch.object(engine, '_saved_case_plans', return_value=[plan]):
            success, returned, _, _ = engine.run_solid_analysis('unused.mf', 'ARC', existing_dm=dm,
                nonlinear=True, reinforcement=[], run_control=observer,
                settings=SolidRunSettings(control_method='spherical'))
        self.assertFalse(success)
        self.assertIn('requires an existing displacement-control case', returned.solid_error)
        self.assertEqual(observer.accepted_snapshots, [])

    def test_limit_point_predictor_continues_down_analytic_softening_branch(self):
        from types import SimpleNamespace
        from scipy.sparse import csc_matrix
        from copy import deepcopy
        class Element:
            material = SimpleNamespace(damage_viscosity=0.)
            committed_states = [None]
            committed_response = None
            def commit(self, response):
                self.committed_response = dict(response)
                self.committed_states = [dict(response)]
            def result_record(self, identifier):
                return {"id": identifier, "integration_points": [{"state": deepcopy(self.committed_states[0])}]}
        class Spring(NonlinearSolidSolver):
            def __init__(self):
                self.total_dofs = 1
                self.dm = SimpleNamespace(rigid_links=[])
                self.options = strict_options(max_iterations=50, line_search_steps=20)
                self.elements, self.element_ids, self.bars = [Element()], [1], []
                self.run_control = None
                self.run_settings = None
                self.linear_backend = None
                self.result = None
            def assemble(self, u):
                value = float(u[0])
                force = value-value**3
                return csc_matrix([[1-3*value**2]]), np.array([force]), [{"u": value, "force": force}], []
            def _free_tangent(self, matrix, free):
                return matrix
            def _boundary_values(self, prescribed):
                return {}
            def _free_mask(self, boundary):
                return np.ones(1, dtype=bool)
            def _state_signature(self):
                return {"analytical_spring": "u-u^3"}
        for kind in ("spherical", "cylindrical"):
            with self.subTest(kind=kind):
                solver = Spring()
                result = arc.solve_arc_length(solver, np.ones(1), np.ones(1), .9,
                    settings=arc.ArcLengthOptions(kind=kind, initial_fraction=.04, maximum_fraction=.05))
                values = [step["lambda"] for step in result.steps]
                self.assertTrue(any(np.diff(values) < 0), values)
                self.assertAlmostEqual(result.load_factor, .9-.9**3, places=10)
                self.assertEqual(result.control_displacement, .9)
                self.assertTrue(all(step["residual_norm"] <= step["force_tolerance"] for step in result.steps))



    def test_unsupported_quasi_newton_arc_combination_is_rejected_before_history_changes(self):
        from core.solver.solid_elements.solid_run_settings import SolidRunSettings
        with self.assertRaisesRegex(ValueError, 'full Newton'):
            SolidRunSettings(control_method='spherical', newton_method='modified')
        with self.assertRaisesRegex(ValueError, 'unsupported'):
            SolidRunSettings(control_method='cylindrical', line_search_scheme='cubic')
        dm, reference, control = self.create()
        solver = NonlinearSolidSolver(dm, options=strict_options())
        solver.options.newton_method = 'modified'
        before = [list(element.committed_states) for element in solver.elements]
        with self.assertRaisesRegex(ValueError, 'full Newton'):
            arc.solve_arc_length(solver, reference, control, .001)
        self.assertEqual(before, [element.committed_states for element in solver.elements])

    def test_viscous_arc_fixed_attempt_time_and_failed_trials_roll_back(self):
        from copy import deepcopy
        from core.solver.solid_elements.viscous_concrete import ViscoConcreteDamage3D, _attempt_increment
        dm, _ = condensed_dm(ViscoConcreteDamage3D(10000., .23, 1., 30., 1., 150., .001))
        reference, control = np.zeros(dm.total_dofs), np.zeros(dm.total_dofs)
        reference[3], control[3] = .1, 1.
        solver = NonlinearSolidSolver(dm, options=strict_options(max_iterations=40))
        original = arc._attempt
        times = []
        def reject_first(*args, **kwargs):
            before = deepcopy(solver.elements[0].committed_states)
            time = _attempt_increment.get()
            outcome = original(*args, **kwargs)
            times.append(time)
            self.assertEqual(before, solver.elements[0].committed_states)
            self.assertEqual(time, _attempt_increment.get())
            if len(times) == 1:
                raise _IncrementFailure('viscous crossing candidate deliberately rejected')
            return outcome
        with patch.object(arc, '_attempt', side_effect=reject_first):
            result = arc.solve_arc_length(solver, reference, control, .0001,
                settings=arc.ArcLengthOptions(initial_fraction=.1, maximum_fraction=.2))
        self.assertTrue(result.converged)
        self.assertEqual(times[1], times[0]/2)
        self.assertIsNone(_attempt_increment.get())
        states = solver.elements[0].committed_states
        self.assertGreater(max(state['inviscid_tensile_damage'] for state in states), 0.)
        self.assertTrue(all(0 <= state['regularized_tensile_damage'] <= state['inviscid_tensile_damage'] <= 1
                            for state in states))
        self.assertEqual(result.control_displacement, .0001)

if __name__ == "__main__":
    unittest.main(verbosity=2)
