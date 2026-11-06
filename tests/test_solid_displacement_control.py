"""Independent bordered-equilibrium and actual Tet10 displacement-control checks."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np
from numpy.testing import assert_allclose
from scipy.sparse import csc_matrix

from core.solver.solid_elements.materials import LinearElastic3D, J2Steel3D, UniaxialSteel
from core.solver.solid_elements.nonlinear_solver import (
    NonlinearSolidSolver,NonlinearConvergenceError,NewtonOptions,_IncrementFailure)
from test_solid_nonlinear import make_dm,straight_tet,independent_elastic_stiffness,strict_options
from solid_test_support import block_mesh,surface_load
from core.solver.solid_elements.solid_result_io import save_result,load_result,_json_value


def condensed_dm(material=None):
    corners=np.array([[.01,.02,.03],[.24,.01,-.01],[-.02,.23,.02],[.01,-.02,.21]])
    dm=make_dm(material or LinearElastic3D(10000.,.23),straight_tet(corners),restrained=False)
    for node in dm.nodes: node['restraints']=[True]*3
    dm.nodes[1]['restraints']=[False,False,True]
    return dm,np.array([3,4])


def check_equilibrium(test,solver,result,control,target):
    free=np.ones(solver.total_dofs,dtype=bool); free[list(solver._boundary_values(None))]=False
    force=solver.assemble(result.displacements)[1]
    step=result.steps[-1]
    test.assertLessEqual(np.linalg.norm((force-result.external_loads)[free]),step['force_tolerance'])
    test.assertLessEqual(abs(control @ result.displacements-target),step['control_tolerance'])
    assert_allclose(result.reactions,force-result.external_loads,rtol=1e-10,atol=1e-8)
    for state in result.steps:
        test.assertLessEqual(state['residual_norm'],state['force_tolerance'])
        test.assertLessEqual(abs(state['control_residual']),state['control_tolerance'])
        if state['iterations']:
            test.assertLessEqual(state['correction_norm'],state['displacement_tolerance'])


class BorderedCorrectionTests(unittest.TestCase):
    def setUp(self): self.solver=NonlinearSolidSolver.__new__(NonlinearSolidSolver)

    def test_two_rhs_matches_independent_dense_augmented_solution(self):
        K=np.array([[11.,-3.],[-3.,7.]]); p=np.array([4.,-2.]); c=np.array([.7,.3]); r=np.array([2.,5.])
        du,dl=self.solver._control_correction(csc_matrix(K),r,p,c,-.12)
        exact=np.linalg.solve(np.block([[K,-p[:,None]],[c[None,:],np.zeros((1,1))]]),np.r_[r,-.12])
        assert_allclose(np.r_[du,dl],exact,rtol=2e-14,atol=1e-15)

    def test_singular_K_limit_point_has_nonsingular_bordered_system(self):
        du,dl=self.solver._control_correction(csc_matrix([[0.]]),np.array([4.]),np.array([2.]),np.array([3.]),6.)
        assert_allclose(du,[2.],rtol=1e-14); self.assertAlmostEqual(dl,-2.,places=14)

    def test_zero_control_response_denominator_fails(self):
        with self.assertRaisesRegex(_IncrementFailure,'denominator'):
            self.solver._control_correction(csc_matrix(np.diag([2.,3.])),np.zeros(2),np.array([1.,0.]),np.array([0.,1.]),.1)

    def test_disabled_line_search_allows_full_Newton_residual_increase(self):
        # Conservative one-DOF spring f=u+100u³ has exact tangent1+300u².
        # Full displacement-control Newton reaches u1 and lambda101 despite
        # an initial force-residual increase; Armijo with one trial rejects it.
        self.solver.total_dofs=1
        self.solver.assemble=lambda u:(csc_matrix([[1+300*u[0]**2]]),np.array([u[0]+100*u[0]**3]),[],[])
        self.solver.options=NewtonOptions(max_iterations=5,line_search=False,line_search_steps=1)
        outcome=self.solver._displacement_increment(np.zeros(1),0.,np.ones(1),np.zeros(1),np.ones(1),1.,{},1e-12)
        self.assertAlmostEqual(outcome[0][0],1.); self.assertAlmostEqual(outcome[1],101.)
        self.assertGreater(outcome[-1]['residual_history'][1],outcome[-1]['residual_history'][0])
        self.solver.options.line_search=True
        with self.assertRaisesRegex(_IncrementFailure,'backtracking'):
            self.solver._displacement_increment(np.zeros(1),0.,np.ones(1),np.zeros(1),np.ones(1),1.,{},1e-12)


class DisplacementControlTests(unittest.TestCase):
    def test_elastic_Tet10_condensed_two_DOF_exact_reference_and_negative_target(self):
        dm,free=condensed_dm(); solver=NonlinearSolidSolver(dm,options=strict_options())
        p=np.zeros(30); p[free]=[7.,-3.]
        c=np.zeros(30); c[free]=[.8,-.2]
        K=independent_elastic_stiffness(dm.elements[0]['coords'],10000.,.23)
        response=np.linalg.solve(K[np.ix_(free,free)],p[free])
        target=-.0023; expected_lambda=target/(c[free] @ response)
        result=solver.solve_displacement_control(p,c,target,load_factors=[.2,.7,1.])
        expected_u=np.zeros(30); expected_u[free]=response*expected_lambda
        assert_allclose(result.displacements,expected_u,rtol=2e-13,atol=2e-16)
        self.assertAlmostEqual(result.load_factor,expected_lambda,places=12)
        self.assertEqual(result.path_factor,1.)
        self.assertNotAlmostEqual(result.load_factor,result.path_factor)
        assert_allclose(result.external_loads,expected_lambda*p,atol=1e-12)
        assert_allclose(result.reactions,K @ expected_u-result.external_loads,atol=1e-12)
        check_equilibrium(self,solver,result,c,target)

    def test_elastic_beam_section_average_control_analytical_Timoshenko_reference(self):
        E,L,b,h=30e9,1.,.1,.1
        dm=block_mesh((6,1,2),(L,b,h),material={'E':E,'nu':0.})
        for node in dm.nodes:
            if node['coords'][0]==0.: node['restraints']=[True]*3
        p=surface_load(dm,lambda x:np.isclose(x[0],L),lambda x:np.array([0.,0.,-1/(b*h)]))
        c=p.copy()  # Negative-Z unit force defines positive downward tip average.
        solver=NonlinearSolidSolver(dm,options=strict_options())
        target=.001
        result=solver.solve_displacement_control(p,c,target,load_factors=[.5,1.])
        I=b*h**3/12; G=E/2
        compliance=L**3/(3*E*I)+L/((5/6)*G*b*h)
        expected_force=target/compliance
        self.assertLess(abs(result.load_factor/expected_force-1.),.03)
        check_equilibrium(self,solver,result,c,target)
        force=result.external_loads.reshape(-1,3).sum(axis=0)
        reaction=result.reactions.reshape(-1,3).sum(axis=0)
        assert_allclose(reaction+force,0.,atol=2e-7)

    def test_continuation_absolute_reversal_keeps_previous_actual_load(self):
        dm,free=condensed_dm(); solver=NonlinearSolidSolver(dm,options=strict_options())
        p=np.zeros(30); p[free]=[9.,2.]; c=np.zeros(30); c[3]=1.
        first=solver.solve_displacement_control(p,c,-.002,[.5,1.])
        saved=deepcopy(first); checkpoint=solver.capture_state()
        resumed=NonlinearSolidSolver(dm,options=strict_options())
        reverse=resumed.solve_displacement_control(-p,c,.003,[.25,.5,1.],initial_result=saved)
        check_equilibrium(self,resumed,reverse,c,.003)
        assert_allclose(reverse.external_loads,saved.external_loads-reverse.load_factor*p,atol=1e-12)
        self.assertAlmostEqual(reverse.steps[0]['target_control_displacement'],-.002+.25*.005)
        # Explicit checkpoint restores the same branch, independent of the
        # current solver's latest states and case's progress parameter.
        branched=solver.solve_displacement_control(-p,c,.003,[1.],initial_state=checkpoint)
        assert_allclose(branched.displacements,reverse.displacements,atol=1e-15)
        assert_allclose(branched.external_loads,reverse.external_loads,atol=1e-12)

    def test_J2_and_embedded_steel_history_survives_fresh_solver_continuation(self):
        dm,_=condensed_dm(J2Steel3D(200000.,.3,100.,2000.))
        # Interior segment uses the same exact host field, never a hinge model.
        corners=dm.elements[0]['coords'][:4]
        start=.45*corners[0]+.2*corners[1]+.2*corners[2]+.15*corners[3]
        end=.2*corners[0]+.45*corners[1]+.2*corners[2]+.15*corners[3]
        bars=[dict(id='steel',host_element_id=7,start=start,end=end,area=.0002,
                   material=UniaxialSteel(200000.,80.,2000.))]
        p=np.zeros(30); p[3]=1.; c=p.copy()
        solver=NonlinearSolidSolver(dm,options=strict_options(),reinforcement=bars)
        first=solver.solve_displacement_control(p,c,.0012,[.1,.3,.6,1.])
        old=deepcopy(solver.elements[0].committed_states)
        old_bars=deepcopy(solver.bars[0][1].committed_states)
        self.assertGreater(max(state['equivalent_plastic_strain'] for state in old),0.)
        self.assertTrue(any(abs(state['plastic_strain'])>0 for state in old_bars))
        resumed=NonlinearSolidSolver(dm,options=strict_options(),reinforcement=bars)
        result=resumed.solve_displacement_control(p,c,.0011,[1.],initial_result=first)
        check_equilibrium(self,resumed,result,c,.0011)
        for previous,current in zip(old,resumed.elements[0].committed_states):
            self.assertGreaterEqual(current['equivalent_plastic_strain'],previous['equivalent_plastic_strain'])
        for previous,current in zip(old_bars,resumed.bars[0][1].committed_states):
            self.assertGreaterEqual(current['equivalent_plastic_strain'],previous['equivalent_plastic_strain'])
        virgin=NonlinearSolidSolver(dm,options=strict_options(),reinforcement=bars).solve_displacement_control(p,c,.0011,[1.])
        self.assertGreater(abs(virgin.external_loads[3]-result.external_loads[3]),1e-4)

    def test_cutback_progress_is_independent_of_actual_load_multiplier(self):
        class LimitedStep(NonlinearSolidSolver):
            def _displacement_increment(self,initial,initial_factor,reference,baseline,control,target,*rest):
                if abs(target-control @ initial)>.000250000001:
                    raise _IncrementFailure('deterministic control-increment limit')
                return super()._displacement_increment(initial,initial_factor,reference,baseline,control,target,*rest)
        dm,_=condensed_dm(); solver=LimitedStep(dm,options=strict_options())
        p=np.zeros(30); p[3]=1.; c=p.copy(); messages=[]
        result=solver.solve_displacement_control(p,c,.001,[1.],progress_callback=lambda m,n:messages.append(m))
        assert_allclose([step['path_factor'] for step in result.steps],[.25,.5,.75,1.],atol=1e-15)
        self.assertTrue(solver.failed_attempts)
        self.assertTrue(any('rejected' in m for m in messages))
        check_equilibrium(self,solver,result,c,.001)

    def test_failed_target_rolls_back_material_and_reinforcement_histories(self):
        class FailedTarget(NonlinearSolidSolver):
            def _displacement_increment(self,initial,initial_factor,reference,baseline,control,target,*rest):
                if target>.0003:
                    # Evaluation of a far trial remains pure before rejection.
                    trial=initial.copy(); trial[3]=.01; self.assemble(trial)
                    raise _IncrementFailure('deterministic rejected trial')
                return super()._displacement_increment(initial,initial_factor,reference,baseline,control,target,*rest)
        dm,_=condensed_dm(J2Steel3D(200000.,.3,100.,2000.))
        corners=dm.elements[0]['coords'][:4]
        bars=[dict(id='steel',host_element_id=7,
                   start=np.array([.45,.2,.2,.15]) @ corners,
                   end=np.array([.2,.45,.2,.15]) @ corners,area=.0002,
                   material=UniaxialSteel(200000.,80.,2000.))]
        solver=FailedTarget(dm,options=strict_options(max_cutbacks=0),reinforcement=bars)
        p=np.zeros(30); p[3]=1.; c=p.copy()
        with self.assertRaises(NonlinearConvergenceError) as caught:
            solver.solve_displacement_control(p,c,.001,[.2,1.])
        partial=caught.exception.partial_result
        self.assertFalse(partial.converged); self.assertEqual(partial.path_factor,.2)
        self.assertAlmostEqual(c @ partial.displacements,.0002)
        for stored,current in zip(partial.element_results[0]['integration_points'],solver.elements[0].committed_states):
            assert_allclose(stored['state']['plastic_strain'],current['plastic_strain'],atol=0.)
            self.assertEqual(stored['state']['equivalent_plastic_strain'],current['equivalent_plastic_strain'])
        self.assertEqual([point['state'] for point in partial.reinforcement_results[0]['integration_points']],
                         solver.bars[0][1].committed_states)
        check_equilibrium(self,solver,partial,c,.0002)

    def test_augmented_initial_check_rejects_orphan_DOF(self):
        dm,_=condensed_dm()
        dm.nodes.append(dict(id=11,idx=10,coords=np.array([1.,1.,1.]),restraints=[False]*3))
        dm.total_dofs=33
        solver=NonlinearSolidSolver(dm,options=strict_options())
        p=np.zeros(33); p[3]=1.; c=p.copy()
        with self.assertRaisesRegex(NonlinearConvergenceError,'initial displacement-control tangent'):
            solver.solve_displacement_control(p,c,.001,[1.])
        self.assertTrue(all(state is None for state in solver.elements[0].committed_states))

    def test_bad_control_and_initial_state_are_rejected_without_resetting_history(self):
        dm,_=condensed_dm(); solver=NonlinearSolidSolver(dm,options=strict_options())
        p=np.zeros(30); p[3]=1.; c=p.copy()
        first=solver.solve_displacement_control(p,c,.001,[1.]); snapshot=solver.capture_state()
        with self.assertRaisesRegex(ValueError,'initial state is not in equilibrium'):
            solver.solve_displacement_control(p,c,.002,[1.],initial_result=first,initial_load_vector=np.zeros(30))
        self.assertEqual(solver.capture_state()['element_states'],snapshot['element_states'])
        with self.assertRaises(ValueError): solver.solve_displacement_control(np.zeros(30),c,.001)
        wrong=deepcopy(snapshot); wrong['signature']['total_dofs']=31
        with self.assertRaisesRegex(ValueError,'signature differs'):
            solver.solve_displacement_control(p,c,.002,initial_state=wrong)

    def test_saved_JSON_resumes_and_rejects_missing_or_different_signatures(self):
        dm,_=condensed_dm(); solver=NonlinearSolidSolver(dm,options=strict_options())
        p=np.zeros(30); p[3]=1.; c=p.copy()
        first=solver.solve_displacement_control(p,c,.001,[1.])
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'continuation.json'; save_result(path,dm,first)
            saved=load_result(path)
        self.assertIn('state_signature',saved)
        resumed=NonlinearSolidSolver(dm,options=strict_options())
        result=resumed.solve_displacement_control(p,c,.002,[1.],initial_result=saved)
        reference=solver.solve_displacement_control(p,c,.002,[1.],initial_result=first)
        assert_allclose(result.displacements,reference.displacements,atol=1e-15)
        assert_allclose(result.external_loads,reference.external_loads,atol=1e-12)
        changed_dm,_=condensed_dm(LinearElastic3D(11000.,.23))
        changed=NonlinearSolidSolver(changed_dm,options=strict_options())
        with self.assertRaisesRegex(ValueError,'signature differs'):
            changed.solve_displacement_control(p,c,.002,[1.],initial_result=saved)
        bad=deepcopy(saved); bad['state_signature']['elements'][0][3][0]+=.01
        with self.assertRaisesRegex(ValueError,'signature differs'):
            resumed.solve_displacement_control(p,c,.002,[1.],initial_result=bad)
        bad=deepcopy(saved); bad.pop('state_signature')
        with self.assertRaisesRegex(ValueError,'requires.*state_signature'):
            resumed.solve_displacement_control(p,c,.002,[1.],initial_result=bad)
        checkpoint=json.loads(json.dumps(_json_value(solver.capture_state())))
        resumed.solve_displacement_control(p,c,.003,[1.],initial_state=checkpoint)

    def test_phase_material_parameter_changes_reject_continuation_signature(self):
        from core.solver.solid_elements.phase_field_material import PhaseFieldMaterial3D
        from core.solver.solid_elements.phase_field_solver import PhaseFieldSolidSolver
        dm,_=condensed_dm()
        first=PhaseFieldSolidSolver(dm,PhaseFieldMaterial3D(10000.,.23,100.,.5,1e-8))
        previous=SimpleNamespace(state_signature=first._state_signature())
        for Gc,length,k in ((101.,.5,1e-8),(100.,.6,1e-8),(100.,.5,1e-7)):
            changed=PhaseFieldSolidSolver(dm,PhaseFieldMaterial3D(10000.,.23,Gc,length,k))
            with self.subTest(Gc=Gc,length=length,k=k):
                with self.assertRaisesRegex(ValueError,'signature differs'):
                    changed._restore_continuation(previous,None)


if __name__=='__main__': unittest.main()
