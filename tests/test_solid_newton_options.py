"""Typed opt-in correction choices, metadata, viscosity time and rollback."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

import numpy as np
from core.solver.solid_elements.materials import ConcreteDamage3D
from core.solver.solid_elements.nonlinear_solver import (NewtonOptions, NonlinearSolidSolver,
    _IncrementFailure)
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


class CorrectionSettingsTests(unittest.TestCase):
    def test_defaults_are_full_newton_refresh_three_memory_five(self):
        for value in (NewtonOptions(), SolidRunSettings()):
            self.assertEqual(value.newton_method, 'full')
            self.assertEqual(value.newton_refresh_interval, 3)
            self.assertEqual(value.broyden_memory, 5)

    def test_invalid_methods_and_noninteger_limits_are_rejected(self):
        for kind in (NewtonOptions, SolidRunSettings):
            for values in ({'newton_method':'bad'}, {'newton_refresh_interval':True},
                           {'newton_refresh_interval':1.0}, {'newton_refresh_interval':0},
                           {'broyden_memory':False}, {'broyden_memory':0}, {'broyden_memory':2.0}):
                with self.assertRaises(ValueError):
                    kind(**values)

    def test_plan_and_option_resolution_copy_saved_values_and_include_metadata(self):
        saved=NewtonOptions(max_iterations=41,line_search=False,line_search_steps=1)
        plan=SimpleNamespace(name='GRAV',options=saved,geometric_nonlinearity=True,
            kinematics='total_lagrangian',load_factors=np.array([.5,1.]),
            results_saved='Multiple States',min_saved_states=2,max_saved_states=2,
            control_vector=np.ones(1),target_displacement=-.03)
        chosen=SolidRunSettings(newton_method='broyden',newton_refresh_interval=4,broyden_memory=7)
        for result in (chosen.resolve_options(saved),chosen.resolve_plan(plan,'GRAV').options):
            self.assertEqual((result.newton_method,result.newton_refresh_interval,result.broyden_memory),('broyden',4,7))
            self.assertEqual(result.max_iterations,41)
            self.assertFalse(result.line_search)
            self.assertEqual(result.line_search_steps,1)
        self.assertEqual(saved.newton_method,'full')
        self.assertEqual(chosen.metadata()['newton_method'],'broyden')
        self.assertEqual(chosen.metadata()['broyden_memory'],7)


class CorrectionViscosityTests(unittest.TestCase):
    def test_zero_viscosity_modified_and_broyden_agree_with_actual_legacy_run(self):
        material=ConcreteDamage3D(30e9,.2,3e6,30e6,100.,15000.)
        dm,_=condensed_dm(material); p=np.zeros(30); p[3]=1e5; c=np.zeros(30); c[3]=1.
        baseline=NonlinearSolidSolver(dm,options=strict_options()).solve_displacement_control(p,c,2e-5,[.3,.7,1.])
        for method in ('modified','broyden'):
            chosen=SolidRunSettings(newton_method=method,damage_viscosity=0.)
            solver=NonlinearSolidSolver(dm,options=chosen.resolve_options(strict_options()),run_settings=chosen)
            self.assertIs(solver.elements[0].material,material)
            actual=solver.solve_displacement_control(p,c,2e-5,[.3,.7,1.])
            np.testing.assert_allclose(actual.displacements,baseline.displacements,rtol=1e-9,atol=1e-14)
            self.assertAlmostEqual(actual.load_factor/baseline.load_factor,1.,places=9)
            self.assertEqual(solver.failed_attempts,[])

    def test_viscous_reused_corrections_hold_attempt_time_and_cutbacks_roll_back(self):
        dm,_=condensed_dm(ConcreteDamage3D(30e9,.2,3e6,30e6,100.,15000.))
        p=np.zeros(30); p[3]=1e5; c=np.zeros(30); c[3]=1.
        class Limited(NonlinearSolidSolver):
            def _displacement_increment(self,initial,factor,reference,baseline,control,target,*args):
                relative=abs(target-float(control @ initial))/2e-5
                trial=self.assemble(initial)[2][0].integration_points
                self.times.append((relative,{point['pseudo_time_increment'] for point in trial},
                                   deepcopy(self.elements[0].committed_states)))
                if relative>.25000000001:
                    raise _IncrementFailure('forced reused-correction cutback')
                return super()._displacement_increment(initial,factor,reference,baseline,control,target,*args)
        for method in ('modified','broyden'):
            chosen=SolidRunSettings(newton_method=method,damage_viscosity=.001)
            solver=Limited(dm,options=chosen.resolve_options(strict_options()),run_settings=chosen)
            solver.times=[]
            actual=solver.solve_displacement_control(p,c,2e-5,[.5,1.])
            self.assertTrue(actual.converged)
            self.assertGreater(len(solver.failed_attempts),0)
            self.assertEqual(solver.times[0][2],solver.times[1][2])
            for relative,times,states in solver.times:
                self.assertTrue(all(abs(value-relative)<1e-14 for value in times))
            for step in actual.steps:
                self.assertAlmostEqual(step['pseudo_time_increment'],.25,places=14)
                self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
                self.assertLessEqual(abs(step['control_residual']),step['control_tolerance'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
