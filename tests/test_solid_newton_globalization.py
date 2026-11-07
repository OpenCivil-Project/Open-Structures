"""Typed opt-in searches/criteria, candidate budgets, metadata and AT1 rejection."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from core.solver.solid_elements.nonlinear_solver import NewtonOptions
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.materials import ConcreteDamage3D
from core.solver.solid_elements.solid_run_control import SolidRunControl
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_main_engine import run_solid_analysis
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


class SearchBudgetSettingsTests(unittest.TestCase):
    def resolve_both(self, settings, enabled, candidates):
        saved=NewtonOptions(line_search=enabled,line_search_steps=candidates)
        plan=SimpleNamespace(name='GRAV',options=saved,geometric_nonlinearity=True,
            kinematics='total_lagrangian',load_factors=np.array([.5,1.]),
            results_saved='Multiple States',min_saved_states=2,max_saved_states=2,
            control_vector=np.ones(1),target_displacement=-.03)
        resolved=(settings.resolve_options(saved),settings.resolve_plan(plan,'GRAV').options)
        self.assertEqual((saved.line_search,saved.line_search_steps),(enabled,candidates))
        return resolved

    def test_explicit_enable_supplies_twelve_candidates(self):
        for result in self.resolve_both(SolidRunSettings(line_search=True),False,1):
            self.assertTrue(result.line_search)
            self.assertEqual(result.line_search_steps,12)

    def test_legacy_retains_saved_disabled_single_candidate(self):
        for result in self.resolve_both(SolidRunSettings(),False,1):
            self.assertFalse(result.line_search)
            self.assertEqual(result.line_search_steps,1)

    def test_explicit_candidates_and_custom_saved_budgets_are_preserved(self):
        for candidates in (1,3,20):
            for result in self.resolve_both(SolidRunSettings(line_search=True,line_search_steps=candidates),False,1):
                self.assertTrue(result.line_search)
                self.assertEqual(result.line_search_steps,candidates)
        for result in self.resolve_both(SolidRunSettings(line_search=True),False,7):
            self.assertEqual(result.line_search_steps,7)
        for result in self.resolve_both(SolidRunSettings(line_search=True),True,1):
            self.assertEqual(result.line_search_steps,1)

    def test_candidate_override_requires_a_strict_positive_integer(self):
        for bad in (True,1.0,0,-1,'12'):
            with self.assertRaises(ValueError):
                SolidRunSettings(line_search_steps=bad)


class GlobalizationSettingsTests(unittest.TestCase):
    def test_invalid_enums_booleans_and_energy_limits_reject(self):
        for kind in (NewtonOptions,SolidRunSettings):
            for fields in ({'line_search_scheme':'bad'},{'residual_merit':'bad'},
                           {'convergence_criterion':'bad'},{'secant_fallback':1},
                           {'relative_energy_tolerance':True},{'relative_energy_tolerance':0.},
                           {'absolute_energy_tolerance':float('nan')},{'absolute_energy_tolerance':-1.}):
                with self.assertRaises(ValueError):
                    kind(**fields)
        with self.assertRaises(ValueError):
            SolidRunSettings(line_search='True')

    def test_every_globalization_choice_resolves_and_records_metadata(self):
        chosen=SolidRunSettings(line_search=True,line_search_steps=9,line_search_scheme='cubic',
            residual_merit='energy',convergence_criterion='energy',secant_fallback=True,
            relative_energy_tolerance=2e-9,absolute_energy_tolerance=3e-13)
        result=chosen.resolve_options(NewtonOptions(line_search=False,line_search_steps=1))
        for name in ('line_search','line_search_steps','line_search_scheme','residual_merit',
                     'convergence_criterion','secant_fallback','relative_energy_tolerance','absolute_energy_tolerance'):
            self.assertEqual(getattr(result,name),chosen.metadata()[name])

    def test_defaults_keep_legacy_search_merit_and_convergence(self):
        for value in (SolidRunSettings(),NewtonOptions()):
            self.assertEqual(value.line_search_scheme,'legacy')
            self.assertEqual(value.residual_merit,'legacy')
            self.assertEqual(value.convergence_criterion,'legacy')
            self.assertFalse(value.secant_fallback)


class GlobalizationEngineTests(unittest.TestCase):
    def test_viscosity_cubic_energy_and_reused_corrections_keep_fixed_attempt_time(self):
        dm,_=condensed_dm(ConcreteDamage3D(30e9,.2,3e6,30e6,100.,15000.))
        p=np.zeros(30); p[3]=1e5; c=np.zeros(30); c[3]=1.
        chosen=SolidRunSettings(newton_method='modified',damage_viscosity=.001,
            line_search=True,line_search_scheme='cubic',residual_merit='energy',
            convergence_criterion='energy',secant_fallback=True)
        solver=NonlinearSolidSolver(dm,options=chosen.resolve_options(strict_options()),run_settings=chosen)
        actual=solver.solve_displacement_control(p,c,2e-5,[.3,.7,1.])
        self.assertTrue(actual.converged)
        for step,increment in zip(actual.steps,(.3,.4,.3)):
            self.assertAlmostEqual(step['pseudo_time_increment'],increment,places=14)
            self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
            self.assertLessEqual(abs(step['control_residual']),step['control_tolerance'])
            self.assertLessEqual(step['energy_error'],step['energy_tolerance'])

    def test_actual_engine_effective_metadata_and_physical_force_are_mandatory(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1; dm.build_load_vector=lambda:p
        chosen=SolidRunSettings(line_search=True,line_search_scheme='cubic',residual_merit='energy',
            convergence_criterion='energy',secant_fallback=True)
        control=SolidRunControl(lambda *args:None)
        success,dm,_,_=run_solid_analysis('unchanged.mf',existing_dm=dm,nonlinear=True,
            nonlinear_options=strict_options(line_search=False,line_search_steps=1),load_factors=[.5,1.],
            settings=chosen,use_case_controls=False,run_control=control)
        self.assertTrue(success)
        self.assertEqual(dm.solid_run_metadata['requested_settings']['line_search_scheme'],'cubic')
        effective=dm.solid_run_metadata['effective_settings'][0]['options']
        self.assertEqual(effective['line_search_steps'],12)
        self.assertEqual(effective['convergence_criterion'],'energy')
        self.assertEqual(effective['residual_merit'],'energy')
        for step in control.accepted_snapshots:
            self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
            self.assertLessEqual(step['energy_error'],step['energy_tolerance'])

    def test_at1_rejects_opt_in_newton_options_before_any_solve(self):
        dm,_=condensed_dm(); p=np.zeros(30); p[3]=.1; dm.build_load_vector=lambda:p
        chosen=SolidRunSettings(line_search_scheme='cubic')
        unused=SimpleNamespace()
        with patch('core.solver.solid_elements.phase_field_solver.PhaseFieldSolidSolver',return_value=unused):
            success,dm,_,_=run_solid_analysis('unchanged.mf',existing_dm=dm,nonlinear=True,
                nonlinear_options=strict_options(),load_factors=[1.],use_case_controls=False,
                settings=chosen,phase_field_material=object(),run_control=SolidRunControl(lambda *args:None))
        self.assertFalse(success)
        self.assertIn('not supported with AT1',dm.solid_error)
        self.assertIsNone(getattr(dm,'solid_solver',None))


if __name__ == '__main__':
    unittest.main(verbosity=2)
