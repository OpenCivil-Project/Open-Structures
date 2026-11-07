"""Focused opt-in correction/globalization and Legacy dispatch gates."""
from pathlib import Path
from types import SimpleNamespace
from dataclasses import asdict
import sys
import unittest
from unittest.mock import patch

import numpy as np
from scipy.sparse import csc_matrix

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))

from core.solver.solid_elements import solid_newton_corrections as corrections
from core.solver.solid_elements import solid_newton_globalization as globalization
from core.solver.solid_elements import solid_opt_in_newton as driver
from core.solver.solid_elements.nonlinear_solver import NewtonOptions,_IncrementFailure


class Spring:
    def __init__(self,force=None,tangent=None,**choices):
        default=asdict(NewtonOptions(max_iterations=50,relative_force_tolerance=1e-10,
                                   absolute_force_tolerance=1e-12))
        default.update(choices)
        self.options=SimpleNamespace(**default)
        self.total_dofs=1
        self.force_function=force or (lambda u:u+10*u**3)
        self.tangent_function=tangent or (lambda u:1+30*u**2)
        self.assemblies=[]
        self.committed=['accepted marker']
        self.messages=[]
        self.run_control=SimpleNamespace(log=self.messages.append)
    def _free_mask(self,boundary): return np.ones(1,dtype=bool)
    def _free_tangent(self,k,free): return k
    def _load_vector(self,source,target): return float(target)*np.asarray(source)
    def assemble(self,u):
        self.assemblies.append(u.copy())
        value=float(u[0])
        return csc_matrix([[self.tangent_function(value)]]),np.array([self.force_function(value)]),[u.copy()],[]


class CorrectionTests(unittest.TestCase):
    def test_inverse_broyden_latest_secant_and_bounded_memory(self):
        model=corrections.InverseBroyden(lambda rhs:rhs.copy(),memory=2)
        for index in range(5):
            y=np.array([1.+index,.7])
            s=np.array([.3,.5+index])
            model.update(s,y)
            np.testing.assert_allclose(model.solve(y),s,rtol=1e-12,atol=1e-12)
            self.assertLessEqual(len(model.updates),2)

    def test_degenerate_inverse_update_is_rejected(self):
        model=corrections.InverseBroyden(lambda rhs:rhs)
        with self.assertRaises(corrections.InvalidBroydenUpdate): model.update(np.ones(2),np.zeros(2))

    def test_modified_refresh_interval_reuses_factor_and_refreshes_values(self):
        model=corrections.NewtonCorrectionModel('modified',refresh_interval=3)
        self.assertTrue(model.needs_refresh(0))
        model.refresh(csc_matrix([[2.]]),0)
        self.assertFalse(model.needs_refresh(1)); self.assertFalse(model.needs_refresh(2))
        self.assertTrue(model.needs_refresh(3))
        self.assertAlmostEqual(model.correction([4.])[0][0],2.)
        model.refresh(csc_matrix([[4.]]),3)
        self.assertAlmostEqual(model.correction([4.])[0][0],1.)

    def test_invalid_broyden_update_restarts_full_newton(self):
        messages=[]
        model=corrections.NewtonCorrectionModel('broyden',log=messages.append)
        model.refresh(csc_matrix([[1.]]),0)
        model.accepted_trial(np.array([1.]),0.,np.array([0.]))
        self.assertEqual(model.method,'full'); self.assertEqual(model.restarts,1)
        self.assertTrue(model.needs_refresh(1))
        self.assertTrue(any('Degenerate' in message for message in messages))

    def test_singular_tangent_uses_nonsingular_bordered_system(self):
        model=corrections.NewtonCorrectionModel('modified')
        model.refresh(csc_matrix([[0.]]),0,np.array([2.]),np.array([3.]))
        du,dl=model.correction(np.array([4.]),6.)
        np.testing.assert_allclose(du,[2.],rtol=1e-13)
        self.assertAlmostEqual(dl,-2.)


class GlobalizationTests(unittest.TestCase):
    def test_cubic_proposals_are_safeguarded_and_finite(self):
        search=globalization.CubicBacktracking(1.,-2.)
        alpha=1.
        for value in (4.,.8,float('inf'),.7):
            proposed=search.next(alpha,value)
            self.assertGreaterEqual(proposed,.1*alpha)
            self.assertLessEqual(proposed,.5*alpha)
            self.assertTrue(np.isfinite(proposed))
            alpha=proposed

    def test_energy_objective_directional_derivative(self):
        tangent=csc_matrix(np.diag([3.,7.]))
        merit=globalization.ResidualMerit('energy',tangent,np.array([2.,4.]),4.,.1)
        residual=np.array([1.,2.]); direction=np.array([3.,1.]); error=.03; cd=.02
        epsilon=1e-7
        exact=merit.slope(residual,direction,error,cd)
        fd=(.5*merit.value(residual-epsilon*direction,error-epsilon*cd)**2-
            .5*merit.value(residual+epsilon*direction,error+epsilon*cd)**2)/(2*epsilon)
        self.assertAlmostEqual(fd,exact,places=8)

    def test_energy_merit_with_zero_reference_stays_finite(self):
        merit=globalization.ResidualMerit('energy',csc_matrix([[2.]]),np.zeros(1),1.)
        self.assertTrue(np.isfinite(merit.value(np.array([100.]))))

    def test_stabilization_is_spd_and_does_not_modify_physical_tangent(self):
        tangent=csc_matrix([[-1.,.3],[.3,2.]])
        original=tangent.toarray().copy()
        stabilized,shift=globalization.stabilized_secant_tangent(tangent)
        self.assertGreater(shift,0.)
        np.linalg.cholesky(stabilized.toarray())
        np.testing.assert_array_equal(tangent.toarray(),original)

    def test_normalized_stabilization_is_invariant_to_individual_dof_units(self):
        physical=np.array([[-4.,1.,0.],[1.,3.,.2],[0.,.2,1e18]])
        units=np.diag([1e3,1e-3,1e-6])
        reference,shift=globalization.stabilized_secant_tangent(csc_matrix(physical))
        rescaled,scaled_shift=globalization.stabilized_secant_tangent(csc_matrix(units @ physical @ units))
        self.assertAlmostEqual(shift,scaled_shift,places=14)
        np.testing.assert_allclose(rescaled.toarray(),units @ reference.toarray() @ units,rtol=1e-14,atol=0.)
        load=np.array([2.,.5,1.])
        correction=np.linalg.solve(reference.toarray(),load)
        scaled_correction=np.linalg.solve(rescaled.toarray(),units @ load)
        np.testing.assert_allclose(units @ scaled_correction,correction,rtol=1e-13,atol=1e-14)

    def test_penalty_diagonal_does_not_freeze_unrelated_physical_dofs(self):
        physical=csc_matrix([[-1.,.3,0.],[.3,2.,0.],[0.,0.,1e20]])
        corrected,shift=globalization.stabilized_secant_tangent(physical)
        self.assertLess(shift,2.)
        self.assertLess(corrected[0,0],1.)
        self.assertLess(corrected[1,1],6.)
        np.linalg.cholesky(corrected.toarray())
        correction=np.linalg.solve(corrected.toarray(),np.array([1.,.5,0.]))
        self.assertGreater(np.linalg.norm(correction[:2]),.1)

    def test_zero_diagonal_has_no_unit_invariant_normalization(self):
        with self.assertRaisesRegex(ValueError,'nonzero diagonal'):
            globalization.stabilized_secant_tangent(csc_matrix([[0.,1.],[1.,2.]]))

    def test_force_control_acceptance_cannot_be_replaced_by_extra_criterion(self):
        for criterion in ('force','displacement_increment','energy'):
            solver=Spring(convergence_criterion=criterion)
            outcome=driver.displacement_increment(solver,np.zeros(1),0.,np.array([2.]),np.zeros(1),
                np.ones(1),.4,{},1e-12)
            u,factor,reactions,records,bars,step=outcome
            self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
            self.assertLessEqual(abs(step['control_residual']),step['control_tolerance'])
            self.assertGreater(step['iterations'],0)
            self.assertAlmostEqual(u[0],.4,places=12)
            self.assertAlmostEqual(factor,.52,places=10)


class DriverTests(unittest.TestCase):
    def test_legacy_default_uses_preserved_displacement_attempt(self):
        from solid_performance_support import short_run_solver
        solver,p,c=short_run_solver(False)
        initial=np.zeros(solver.total_dofs)
        boundary=solver._boundary_values({})
        tolerance=solver.options.absolute_displacement_tolerance+solver.options.relative_displacement_tolerance*2e-5
        self.assertFalse(globalization.requested_newton_changes(solver.options))
        with patch.object(driver,'displacement_increment',side_effect=AssertionError('Legacy used opt-in driver')):
            outcome=solver._displacement_increment(initial,0.,p,initial,c,2e-5,boundary,tolerance)
        self.assertLessEqual(outcome[-1]['residual_norm'],outcome[-1]['force_tolerance'])

    def test_opt_in_displacement_dispatch_calls_separate_driver(self):
        from solid_performance_support import short_run_solver
        solver,p,c=short_run_solver(False)
        solver.options.newton_method='modified'
        initial=np.zeros(solver.total_dofs)
        boundary=solver._boundary_values({})
        with patch.object(driver,'displacement_increment',return_value='separate attempt') as attempt:
            self.assertEqual(solver._displacement_increment(initial,0.,p,initial,c,2e-5,boundary,1e-12),'separate attempt')
        attempt.assert_called_once()

    def test_all_correction_models_solve_actual_forces_without_committing_trials(self):
        outcomes=[]
        for method in ('full','modified','broyden'):
            solver=Spring(newton_method=method)
            outcome=driver.load_increment(solver,np.zeros(1),1.,np.ones(1),{})
            u,reactions,records,bars,step=outcome
            outcomes.append(u.copy())
            self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
            self.assertEqual(solver.committed,['accepted marker'])
            np.testing.assert_array_equal(records[0],u)
            self.assertGreaterEqual(len(solver.assemblies),step['iterations']+1)
        for outcome in outcomes[1:]: np.testing.assert_allclose(outcome,outcomes[0],rtol=1e-10,atol=1e-12)

    def test_modified_newton_reuses_factor_while_evaluating_every_iteration(self):
        solver=Spring(force=lambda u:u,tangent=lambda u:1.,newton_method='modified')
        *_,step=driver.load_increment(solver,np.zeros(1),1.,np.ones(1),{})
        self.assertEqual(step['iterations'],2)
        self.assertEqual(step['newton_statistics']['factorization_refreshes'],1)
        self.assertEqual(len(solver.assemblies),3)

    def test_displacement_control_keeps_actual_load_multiplier(self):
        for method in ('modified','broyden'):
            solver=Spring(newton_method=method,line_search_scheme='cubic',residual_merit='energy')
            u,factor,reactions,records,bars,step=driver.displacement_increment(solver,np.zeros(1),0.,
                np.array([2.]),np.zeros(1),np.ones(1),.4,{},1e-12)
            self.assertAlmostEqual(u[0],.4,places=12); self.assertAlmostEqual(factor,.52,places=10)
            np.testing.assert_allclose(step['external_loads'],[2*factor])
            self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
            self.assertEqual(solver.committed,['accepted marker'])

    def test_secant_fallback_succeeds_using_physical_force_acceptance(self):
        solver=Spring(force=lambda u:u,tangent=lambda u:-1.,secant_fallback=True,convergence_criterion='force')
        u,reactions,records,bars,step=driver.load_increment(solver,np.zeros(1),1.,np.ones(1),{})
        self.assertAlmostEqual(u[0],1.,places=9)
        self.assertGreater(step['newton_statistics']['secant_attempts'],0)
        self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
        self.assertTrue(any('Secant fallback' in message for message in solver.messages))

    def test_failed_fallback_discards_trials_for_caller_cutback(self):
        solver=Spring(force=lambda u:u,tangent=lambda u:-1.,secant_fallback=False)
        initial=np.zeros(1)
        with self.assertRaises(_IncrementFailure): driver.load_increment(solver,initial,1.,np.ones(1),{})
        np.testing.assert_array_equal(initial,np.zeros(1))
        self.assertEqual(solver.committed,['accepted marker'])

    def test_cubic_safeguard_does_not_accept_stagnant_non_descent_secant(self):
        solver=Spring(force=lambda u:0.*u,tangent=lambda u:-1.,secant_fallback=True,
                      line_search_scheme='cubic',convergence_criterion='force')
        with self.assertRaisesRegex(_IncrementFailure,'backtracking'):
            driver.load_increment(solver,np.zeros(1),1.,np.ones(1),{})
        self.assertEqual(solver.committed,['accepted marker'])

    def test_zero_diagonal_stabilization_failure_requests_driver_cutback(self):
        solver=Spring(secant_fallback=True,line_search_scheme='cubic')
        solver.total_dofs=2
        solver._free_mask=lambda boundary:np.ones(2,dtype=bool)
        def assemble(u):
            solver.assemblies.append(u.copy())
            return csc_matrix([[0.,1.],[1.,2.]]),np.zeros(2),[u.copy()],[]
        solver.assemble=assemble
        initial=np.zeros(2)
        with self.assertRaisesRegex(_IncrementFailure,'backtracking'):
            driver.load_increment(solver,initial,1.,np.ones(2),{})
        np.testing.assert_array_equal(initial,np.zeros(2))
        self.assertTrue(any('nonzero diagonal' in message for message in solver.messages))
        self.assertEqual(solver.committed,['accepted marker'])

    def test_nonfinite_stabilization_failure_requests_driver_cutback(self):
        solver=Spring(force=lambda u:u,tangent=lambda u:-1.,secant_fallback=True)
        physical=globalization.stabilized_secant_tangent
        def invalid_stabilization(tangent):
            return physical(csc_matrix([[float('nan')]]))
        with patch.object(driver,'stabilized_secant_tangent',invalid_stabilization):
            with self.assertRaisesRegex(_IncrementFailure,'backtracking'):
                driver.load_increment(solver,np.zeros(1),1.,np.ones(1),{})
        self.assertTrue(any('nonfinite correction' in message for message in solver.messages))
        self.assertEqual(solver.committed,['accepted marker'])

    def test_stagnating_modified_model_restarts_current_full_newton(self):
        solver=Spring(force=lambda u:u,newton_method='modified',convergence_criterion='force')
        solver.tangent_function=lambda u:100. if len(solver.assemblies)==1 else 1.
        *_,step=driver.load_increment(solver,np.zeros(1),1.,np.ones(1),{})
        self.assertGreater(step['newton_statistics']['full_newton_restarts'],0)
        self.assertTrue(any('stagnated' in message for message in solver.messages))
        self.assertLessEqual(step['residual_norm'],step['force_tolerance'])

    def test_invalid_inverse_correction_restarts_full_newton_before_cutback(self):
        solver=Spring(newton_method='broyden',convergence_criterion='force')
        ordinary=corrections.NewtonCorrectionModel.correction
        def injected(model,*args):
            if model.method=='broyden':
                raise corrections.InvalidBroydenUpdate('injected invalid inverse')
            return ordinary(model,*args)
        with patch.object(corrections.NewtonCorrectionModel,'correction',injected):
            *_,step=driver.load_increment(solver,np.zeros(1),1.,np.ones(1),{})
        self.assertGreater(step['newton_statistics']['full_newton_restarts'],0)
        self.assertLessEqual(step['residual_norm'],step['force_tolerance'])

    def test_real_tet10_and_embedded_bar_trials_remain_uncommitted(self):
        from solid_performance_support import short_run_solver
        baseline_solver,p,c=short_run_solver(False)
        initial=np.zeros(baseline_solver.total_dofs)
        boundary=baseline_solver._boundary_values({})
        tolerance=baseline_solver.options.absolute_displacement_tolerance+baseline_solver.options.relative_displacement_tolerance*2e-5
        baseline=baseline_solver._displacement_increment(initial,0.,p,initial,c,2e-5,boundary,tolerance)
        for method in ('full','modified','broyden'):
            solver,p,c=short_run_solver(False)
            solver.options.newton_method=method
            outcome=driver.displacement_increment(solver,initial,0.,p,initial,c,2e-5,boundary,tolerance)
            np.testing.assert_allclose(outcome[0],baseline[0],rtol=1e-9,atol=1e-14)
            self.assertAlmostEqual(outcome[1]/baseline[1],1.,places=9)
            self.assertLessEqual(outcome[-1]['residual_norm'],outcome[-1]['force_tolerance'])
            self.assertTrue(all(state is None for element in solver.elements for state in element.committed_states))
            self.assertTrue(all(state is None for _,bar in solver.bars for state in bar.committed_states))

    def test_actual_tet10_cubic_energy_search_matches_physical_baseline(self):
        from test_solid_performance_newton import scaled_solver
        baseline,p,c,_=scaled_solver(False,True)
        expected=baseline.solve_displacement_control(p,c,2e-5,load_factors=[.2,.6,1.])
        for method in ('full','modified','broyden'):
            solver,p,c,_=scaled_solver(False,True)
            solver.options.newton_method=method
            solver.options.line_search_scheme='cubic'
            solver.options.residual_merit='energy'
            actual=solver.solve_displacement_control(p,c,2e-5,load_factors=[.2,.6,1.])
            np.testing.assert_allclose(actual.displacements,expected.displacements,rtol=1e-9,atol=1e-14)
            self.assertAlmostEqual(actual.load_factor/expected.load_factor,1.,places=9)
            self.assertTrue(actual.converged)
            for step in actual.steps:
                self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
                self.assertLessEqual(abs(step['control_residual']),step['control_tolerance'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
