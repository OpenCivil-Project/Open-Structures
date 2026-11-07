"""Accepted-state, immutable settings, and full-run observation equivalence."""

from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.solid_main_engine import run_solid_analysis, estimate_solid_run, _saved_case_plans
from core.solver.solid_elements.solid_run_control import SolidRunControl
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_result_io import load_result, _json_value
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


def load_for(dm):
    load = np.zeros(dm.total_dofs)
    load[3] = .1
    return load


class SolidRunSettingsTests(unittest.TestCase):
    def test_legacy_observer_has_exact_full_load_run_equivalence(self):
        dm, _ = condensed_dm()
        first = NonlinearSolidSolver(dm, options=strict_options())
        baseline = first.solve(load_for(dm), load_factors=[.3, .6, 1.])
        control = SolidRunControl(lambda *args: None)
        control.configure_path([[.3, .6, 1.]])
        control.begin_case('test')
        observed = NonlinearSolidSolver(dm, options=strict_options(), run_control=control)
        with control.activate():
            result = observed.solve(load_for(dm), load_factors=[.3, .6, 1.])
        np.testing.assert_array_equal(result.displacements, baseline.displacements)
        np.testing.assert_array_equal(result.reactions, baseline.reactions)
        self.assertEqual(result.steps, baseline.steps)
        self.assertEqual(observed.failed_attempts, first.failed_attempts)
        self.assertEqual(control.counters['accepted_steps'], 3)
        self.assertEqual(control.counters['newton_iterations'], sum(step['iterations'] for step in result.steps))
        self.assertGreater(control.counters['assemblies'], 0)

    def test_legacy_observer_has_exact_displacement_run_equivalence(self):
        dm, _ = condensed_dm()
        control_vector = np.zeros(dm.total_dofs)
        control_vector[3] = 1.
        baseline = NonlinearSolidSolver(dm, options=strict_options()).solve_displacement_control(
            load_for(dm), control_vector, -.001, load_factors=[.25, .5, 1.])
        control = SolidRunControl(lambda *args: None)
        control.configure_path([[.25, .5, 1.]])
        observed = NonlinearSolidSolver(dm, options=strict_options(), run_control=control)
        with control.activate():
            result = observed.solve_displacement_control(load_for(dm), control_vector, -.001,
                                                          load_factors=[.25, .5, 1.])
        np.testing.assert_array_equal(result.displacements, baseline.displacements)
        np.testing.assert_array_equal(result.reactions, baseline.reactions)
        self.assertEqual(result.load_factor, baseline.load_factor)
        self.assertEqual(result.steps, baseline.steps)
        self.assertEqual(observed.failed_attempts, [])
        self.assertEqual(control.counters['newton_iterations'], sum(step['iterations'] for step in result.steps))

    def test_stop_exports_only_accepted_recoverable_state_when_history_off(self):
        dm, _ = condensed_dm()
        dm.build_load_vector = lambda: load_for(dm)
        baseline = NonlinearSolidSolver(dm, options=strict_options(store_history=False)).solve(
            load_for(dm), load_factors=[.5])
        control = SolidRunControl()
        control.callback = lambda message, percent: control.request_stop() if 'Accepted step:' in message else None
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder)/'partial.json'
            success, returned, records, displacement = run_solid_analysis(
                'unchanged.mf', existing_dm=dm, nonlinear=True,
                nonlinear_options=strict_options(store_history=False), load_factors=[.5, 1.],
                use_case_controls=False, run_control=control, result_path=destination)
            self.assertFalse(success)
            self.assertIs(returned, dm)
            self.assertEqual(records, [])
            self.assertIsNone(displacement)
            self.assertFalse(dm.solid_result.converged)
            self.assertEqual(dm.solid_result.completion, 'incomplete')
            self.assertEqual(len(dm.solid_result.steps), 1)
            self.assertIn('element_results', dm.solid_result.steps[0])
            self.assertEqual(dm.solid_result.path_factor, .5)
            np.testing.assert_array_equal(dm.solid_result.displacements, baseline.displacements)
            payload = load_result(destination)
            self.assertEqual(payload['schema']['version'], 1)
            self.assertEqual(payload['status'], 'FAILED')
            self.assertEqual(payload['completion'], 'incomplete')
            self.assertEqual(payload['convergence']['metadata']['termination_reason'], 'stopped')

    def test_material_error_preserves_prior_accepted_checkpoint_and_profile(self):
        dm, _ = condensed_dm()
        dm.build_load_vector = lambda: load_for(dm)
        original = NonlinearSolidSolver._increment
        def fail_second(solver, initial, target, *args):
            if target > .5:
                raise RuntimeError('deliberate material failure')
            return original(solver, initial, target, *args)
        with tempfile.TemporaryDirectory() as folder, patch.object(NonlinearSolidSolver, '_increment', fail_second):
            destination = Path(folder)/'failed.json'
            success, _, _, _ = run_solid_analysis('untouched.mf', existing_dm=dm, nonlinear=True,
                nonlinear_options=strict_options(store_history=False), load_factors=[.5, 1.],
                use_case_controls=False, settings=SolidRunSettings(profile=True),
                result_path=destination, progress_callback=lambda *args: None)
            self.assertFalse(success)
            self.assertEqual(dm.solid_result.path_factor, .5)
            self.assertEqual(len(dm.solid_result.steps), 1)
            self.assertIn('deliberate material failure', dm.solid_error)
            self.assertTrue(destination.with_suffix('.prof').exists())
            self.assertTrue(destination.with_suffix('.profile.txt').exists())
            self.assertEqual(load_result(destination)['completion'], 'incomplete')

    def test_unexpected_worker_error_also_finalizes_profile_and_checkpoint(self):
        dm, _ = condensed_dm()
        solver = NonlinearSolidSolver(dm, options=strict_options())
        solver.solve(load_for(dm), load_factors=[.5])
        dm.solid_solver = solver
        control = SolidRunControl(lambda *args: None)
        solver.run_control = control
        control.data_manager = dm
        control.configure_path([[.5, 1.]])
        control.accepted(solver.result, solver.result.steps[0], .01)
        with tempfile.TemporaryDirectory() as folder, patch(
                'core.solver.solid_elements.solid_main_engine._run_solid_analysis',
                side_effect=RuntimeError('worker failure')):
            destination = Path(folder)/'worker.json'
            success, _, _, _ = run_solid_analysis('test.mf', existing_dm=dm, nonlinear=True,
                settings=SolidRunSettings(profile=True), run_control=control, result_path=destination)
            self.assertFalse(success)
            self.assertEqual(dm.solid_result.path_factor, .5)
            self.assertTrue(destination.with_suffix('.prof').exists())
            self.assertEqual(load_result(destination)['completion'], 'incomplete')

    def test_geometry_override_and_selected_target_do_not_mutate_plans(self):
        options = strict_options()
        def plan(name):
            return SimpleNamespace(name=name, options=deepcopy(options), load_factors=np.array([.5, 1.]),
                geometric_nonlinearity=True, kinematics='total_lagrangian',
                target_displacement=.01, control_vector=np.array([1.]), results_saved='Final State Only',
                min_saved_states=1, max_saved_states=10)
        predecessor, selected = plan('prior'), plan('selected')
        settings = SolidRunSettings(steps=3, geometric_nonlinearity=False,
            target_displacement=-.01, relative_force_tolerance=1e-8)
        first = settings.resolve_plan(predecessor, 'selected')
        second = settings.resolve_plan(selected, 'selected')
        self.assertEqual(first.target_displacement, .01)
        self.assertEqual(second.target_displacement, -.01)
        self.assertFalse(first.geometric_nonlinearity)
        self.assertFalse(second.geometric_nonlinearity)
        self.assertTrue(predecessor.geometric_nonlinearity)
        self.assertEqual(selected.target_displacement, .01)
        self.assertEqual(len(selected.load_factors), 2)
        self.assertEqual(len(second.load_factors), 3)
        self.assertEqual(asdict(predecessor.options), asdict(options))

    def test_explicit_geometry_can_resolve_mixed_saved_chain_on_copy(self):
        raw = {'load_cases': [
            {'name': 'prior', 'type': 'Nonlinear Static', 'geom_nonlin': 'None'},
            {'name': 'selected', 'type': 'Nonlinear Static', 'geom_nonlin': 'P-Delta',
             'nl_params': {'continue_from_case': 'prior'}}]}
        initial = deepcopy(raw)
        dm = SimpleNamespace(raw=raw)
        def fake_plan(planning_dm, name):
            case = next(item for item in planning_dm.raw['load_cases'] if item['name'] == name)
            return SimpleNamespace(name=name, requested_geometry=case['geom_nonlin'])
        with patch('core.solver.solid_elements.frame_case.plan_solid_case', side_effect=fake_plan):
            plans = _saved_case_plans(dm, 'selected', SolidRunSettings(geometric_nonlinearity=False))
        self.assertEqual([plan.name for plan in plans], ['prior', 'selected'])
        self.assertEqual([plan.requested_geometry for plan in plans], ['None', 'P-Delta'])
        self.assertEqual(raw, initial)

    def test_estimator_never_commits_and_preserves_supplied_mesh(self):
        dm, _ = condensed_dm()
        before = _json_value({'nodes': dm.nodes, 'elements': dm.elements, 'raw': dm.raw})
        with patch('core.solver.solid_elements.nonlinear_element.NonlinearTet10.commit',
                   side_effect=AssertionError('estimator committed a state')):
            estimate = estimate_solid_run('test.mf', existing_dm=dm,
                use_case_controls=False, settings=SolidRunSettings(steps=7, target_iterations=4),
                run_control=SolidRunControl(lambda *args: None))
        self.assertGreater(estimate['seconds_per_iteration'], 0.)
        self.assertEqual(estimate['estimated_seconds'], estimate['seconds_per_iteration']*28)
        self.assertEqual(_json_value({'nodes': dm.nodes, 'elements': dm.elements, 'raw': dm.raw}), before)

    def test_geometry_override_applies_to_linear_static_predecessor(self):
        raw = {'load_cases': [
            {'name': 'prior', 'type': 'Linear Static', 'geom_nonlin': 'None'},
            {'name': 'selected', 'type': 'Nonlinear Static', 'geom_nonlin': 'P-Delta',
             'nl_params': {'continue_from_case': 'prior'}}]}
        original = deepcopy(raw)
        dm = SimpleNamespace(raw=raw)
        settings = SolidRunSettings(geometric_nonlinearity=True)
        def fake_plan(planning_dm, name):
            case = next(item for item in planning_dm.raw['load_cases'] if item['name'] == name)
            self.assertEqual(case['geom_nonlin'], 'None')
            return SimpleNamespace(name=name, requested_geometry=case['geom_nonlin'],
                geometric_nonlinearity=False, kinematics='small_strain', options=strict_options(),
                results_saved='Final State Only', min_saved_states=1, max_saved_states=10,
                load_factors=np.array([1.]) if name == 'prior' else np.array([.5, 1.]))
        with patch('core.solver.solid_elements.frame_case.plan_solid_case', side_effect=fake_plan):
            plans = _saved_case_plans(dm, 'selected', settings)
        effective = [settings.resolve_plan(plan, 'selected') for plan in plans]
        self.assertTrue(all(plan.geometric_nonlinearity for plan in effective))
        self.assertEqual(len(effective[0].load_factors), 1)
        self.assertEqual(len(effective[1].load_factors), 2)
        self.assertEqual(raw, original)

    def test_native_target_override_is_explicitly_rejected(self):
        dm, _ = condensed_dm()
        success, _, _, _ = run_solid_analysis('test.mf', existing_dm=dm, nonlinear=True,
            use_case_controls=False, settings=SolidRunSettings(target_displacement=-.01),
            progress_callback=lambda *args: None)
        self.assertFalse(success)
        self.assertIn('saved displacement-control case', dm.solid_error)

    def test_export_failure_marks_in_memory_result_incomplete(self):
        dm, _ = condensed_dm()
        dm.build_load_vector = lambda: load_for(dm)
        with tempfile.TemporaryDirectory() as folder, patch(
                'core.solver.solid_elements.solid_result_io.save_result', side_effect=OSError('disk unavailable')):
            success, _, _, _ = run_solid_analysis('test.mf', existing_dm=dm, nonlinear=True,
                use_case_controls=False, nonlinear_options=strict_options(), load_factors=[1.],
                result_path=Path(folder)/'failed_export.json', progress_callback=lambda *args: None)
        self.assertFalse(success)
        self.assertFalse(dm.solid_result.converged)
        self.assertEqual(dm.solid_result.completion, 'incomplete')
        self.assertEqual(dm.solid_run_metadata['termination_reason'], 'io_error')

    def test_reused_mesh_error_does_not_recover_a_previous_completed_run(self):
        dm, _ = condensed_dm()
        solver = NonlinearSolidSolver(dm, options=strict_options())
        dm.solid_solver = solver
        dm.solid_result = solver.solve(load_for(dm), load_factors=[1.])
        with tempfile.TemporaryDirectory() as folder, patch(
                'core.solver.solid_elements.solid_main_engine._run_solid_analysis',
                side_effect=RuntimeError('before new solver construction')):
            destination = Path(folder)/'new_run_failed.json'
            success, _, _, _ = run_solid_analysis('test.mf', existing_dm=dm, nonlinear=True,
                result_path=destination, progress_callback=lambda *args: None)
            self.assertFalse(success)
            self.assertIsNone(dm.solid_result)
            self.assertEqual(load_result(destination)['accepted_step_count'], 0)


if __name__ == '__main__':
    unittest.main()
