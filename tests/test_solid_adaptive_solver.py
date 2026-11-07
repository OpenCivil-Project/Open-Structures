"""D2 explicit adaptive memory, exact targets, safe stop, and continuation."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
import numpy as np
from core.solver.solid_elements.adaptive_path import AdaptivePathController
from core.solver.solid_elements.nonlinear_solver import (
    NonlinearSolidSolver, NonlinearConvergenceError, _IncrementFailure)
from core.solver.solid_elements.solid_run_control import SolidRunControl, SolidRunStopped
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_result_io import save_result,load_result
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


def settings(**overrides):
    values=dict(stepping_method='adaptive',initial_fraction=.04,maximum_fraction=.05,
                minimum_step=.005,target_iterations=6)
    values.update(overrides); return SolidRunSettings(**values)


class AdaptiveIntegrationTests(unittest.TestCase):
    def test_load_control_rejection_remembers_actual_increment_and_hits_exact_target(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1
        class Limited(NonlinearSolidSolver):
            def _increment(self,initial,target,*args):
                previous=0. if self.result is None else self.result.path_factor
                if abs(target-previous)>.02000000001: raise _IncrementFailure('forced adaptive rejection')
                return super()._increment(initial,target,*args)
        solver=Limited(dm,options=strict_options(minimum_step=.005),run_settings=settings())
        result=solver.solve(p,load_factors=[.2,.5,1.])
        self.assertEqual(result.path_factor,1.); self.assertTrue(result.converged)
        self.assertGreater(len(solver.failed_attempts),1)
        history=result.adaptive_history
        self.assertAlmostEqual(history['rejected_increments'][0],.04)
        self.assertAlmostEqual(history['accepted_increments'][0],.02)
        self.assertAlmostEqual(sum(history['accepted_increments']),1.)
        for step in result.steps:
            self.assertLessEqual(step['next_increment'],step['accepted_increment']*1.5+1e-14)
            self.assertLessEqual(step['residual_norm'],step['force_tolerance'])

    def test_displacement_control_adaptive_matches_exact_linear_terminal_solution(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1; c=np.zeros(30); c[3]=1.
        baseline=NonlinearSolidSolver(dm,options=strict_options()).solve_displacement_control(p,c,-.001,[1.])
        solver=NonlinearSolidSolver(dm,options=strict_options(minimum_step=.005),run_settings=settings())
        result=solver.solve_displacement_control(p,c,-.001,[.2,.5,1.])
        self.assertEqual(result.path_factor,1.); self.assertEqual(result.control_displacement,-.001)
        np.testing.assert_allclose(result.displacements,baseline.displacements,rtol=1e-9,atol=1e-12)
        self.assertAlmostEqual(result.load_factor,baseline.load_factor,places=12)
        for step in result.steps:
            self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
            self.assertLessEqual(abs(step['control_residual']),step['control_tolerance'])

    def test_minimum_failure_preserves_accepted_state_and_rejection_history(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1
        class FailsAfterFirst(NonlinearSolidSolver):
            def _increment(self,initial,target,*args):
                if self.result is not None: raise _IncrementFailure('forced minimum failure')
                return super()._increment(initial,target,*args)
        control=SolidRunControl(lambda *args:None)
        solver=FailsAfterFirst(dm,options=strict_options(minimum_step=.005),run_settings=settings(),run_control=control)
        with control.activate(),self.assertRaisesRegex(NonlinearConvergenceError,'minimum adaptive') as raised:
            solver.solve(p,load_factors=[.2,.5,1.])
        self.assertIs(raised.exception.partial_result,solver.result)
        self.assertEqual(solver.result.path_factor,.04); self.assertFalse(solver.result.converged)
        self.assertGreater(len(solver.result.adaptive_history['rejected_increments']),0)
        self.assertEqual(control.counters['accepted_steps'],1)
        self.assertEqual(control.counters['rejected_attempts'],len(solver.failed_attempts))

    def test_stop_after_rejection_records_memory_before_checkpoint(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1
        control=SolidRunControl()
        class OneThenFail(NonlinearSolidSolver):
            def _increment(self,initial,target,*args):
                if self.result is not None:
                    control.request_stop(); raise _IncrementFailure('forced stop after rejection')
                return super()._increment(initial,target,*args)
        solver=OneThenFail(dm,options=strict_options(minimum_step=.005),run_settings=settings(),run_control=control)
        with control.activate(),self.assertRaises(SolidRunStopped): solver.solve(p,load_factors=[.2,.5,1.])
        self.assertEqual(solver.result.path_factor,.04)
        self.assertEqual(len(solver.result.adaptive_history['rejected_increments']),1)
        self.assertEqual(control.counters['rejected_attempts'],1)

    def test_onset_caps_exactly_next_five_accepted_increments(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1
        class SyntheticOnset(NonlinearSolidSolver):
            def _maximum_inviscid_damage(self):
                return 0. if self.result is None else min(1.,self.result.path_factor)
        solver=SyntheticOnset(dm,options=strict_options(minimum_step=.0001),run_settings=settings(
            minimum_step=.0001,onset_limiting=True,onset_fraction=.001,onset_steps=5))
        result=solver.solve(p,load_factors=[1.])
        self.assertEqual(result.steps[0]['onset_remaining'],5)
        for index in range(1,6):
            self.assertLessEqual(result.steps[index]['accepted_increment'],.001+1e-14)
            self.assertEqual(result.steps[index]['onset_remaining'],5-index)
        self.assertGreater(result.steps[6]['accepted_increment'],.001)
        self.assertEqual(result.path_factor,1.)

    def test_onset_memory_continues_from_result_and_checkpoint(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1; c=p*10
        control=SolidRunControl()
        class SyntheticOnset(NonlinearSolidSolver):
            def _maximum_inviscid_damage(self):
                return 0. if self.result is None else min(1.,abs(self.result.displacements[3])/.001)
        chosen=settings(minimum_step=.0001,onset_limiting=True,onset_fraction=.001)
        control.callback=lambda message,percent:control.request_stop() if control.counters['accepted_steps']==3 else None
        first=SyntheticOnset(dm,options=strict_options(minimum_step=.0001),run_settings=chosen,run_control=control)
        with control.activate(),self.assertRaises(SolidRunStopped): first.solve_displacement_control(p,c,.001,[1.])
        checkpoint=first.capture_state(); prior=deepcopy(first.result)
        self.assertEqual(prior.adaptive_history['onset_remaining'],3)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'accepted_partial.json'; save_result(path,dm,prior)
            loaded=load_result(path)
        self.assertEqual(loaded['adaptive_history'],prior.adaptive_history)
        for initial in ({'initial_result':prior},{'initial_state':checkpoint},{'initial_result':loaded}):
            resumed=SyntheticOnset(dm,options=strict_options(minimum_step=.0001),run_settings=chosen)
            result=resumed.solve_displacement_control(p,c,.002,[1.],**initial)
            for index,remaining in enumerate((2,1,0)):
                self.assertLessEqual(result.steps[index]['accepted_increment'],.001+1e-14)
                self.assertEqual(result.steps[index]['onset_remaining'],remaining)
            self.assertTrue(result.adaptive_history['damage_onset_detected'])

    def test_arc_initializer_bypasses_displacement_adaptive_controller(self):
        dm,_=condensed_dm(); solver=NonlinearSolidSolver(dm,options=strict_options())
        solver.run_settings=SimpleNamespace(stepping_method='adaptive',control_method='spherical')
        self.assertIsNone(solver._adaptive_controller(np.array([0.])))

    def test_nonmonotonic_path_and_incompatible_settings_reject_explicitly(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1
        solver=NonlinearSolidSolver(dm,options=strict_options(minimum_step=.005),run_settings=settings())
        with self.assertRaisesRegex(ValueError,'strictly monotonic'): solver.solve(p,load_factors=[.5,.2,1.])
        for values in ({'step_growth':2.},{'initial_fraction':0.},{'onset_limiting':True,'stepping_method':'legacy'},
                       {'minimum_step':.1},{'onset_steps':False}):
            with self.assertRaises(ValueError): settings(**values)

    def test_legacy_settings_keep_exact_iteration_and_rejection_trace(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1
        first=NonlinearSolidSolver(dm,options=strict_options()).solve(p,load_factors=[.3,.7,1.])
        solver=NonlinearSolidSolver(dm,options=strict_options(),run_settings=SolidRunSettings())
        second=solver.solve(p,load_factors=[.3,.7,1.])
        np.testing.assert_array_equal(first.displacements,second.displacements)
        np.testing.assert_array_equal(first.reactions,second.reactions)
        self.assertEqual(first.steps,second.steps); self.assertIsNone(solver.adaptive_history)
