"""Exact terminal displacement gates for optional path controllers."""
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
import numpy as np
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.solid_arc_length import solve_arc_length,ArcLengthOptions
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_terminal_control import terminal_control_tolerance
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


class TerminalControlTests(unittest.TestCase):
    def initial_state(self):
        dm,_=condensed_dm()
        reference=np.zeros(dm.total_dofs); reference[3]=.1
        control=np.zeros(dm.total_dofs); control[3]=1.
        initial=NonlinearSolidSolver(dm,options=strict_options()).solve_displacement_control(reference,control,.001,[.5,1.])
        return dm,reference,control,initial

    def test_terminal_tolerance_is_scale_aware_and_never_loosens_user_value(self):
        self.assertLessEqual(terminal_control_tolerance(1e-6,.0010005,.001),1.0001e-12)
        self.assertEqual(terminal_control_tolerance(1e-14,.0010005,.001),1e-14)
        self.assertGreater(terminal_control_tolerance(1e-6,1e6+1e-7,1e6),1e-12)

    def test_legacy_saved_tolerance_contract_remains_unchanged(self):
        dm,p,c,initial=self.initial_state()
        solver=NonlinearSolidSolver(dm,options=strict_options())
        actual=solver.solve_displacement_control(p,c,.0010005,[1.],initial_result=initial,control_tolerance=1e-6)
        np.testing.assert_array_equal(actual.displacements,initial.displacements)
        self.assertEqual(actual.steps[-1]['iterations'],0)

    def test_adaptive_final_submicron_continuation_reaches_actual_target(self):
        for change in (-5e-7,5e-7):
            dm,p,c,initial=self.initial_state()
            chosen=SolidRunSettings(stepping_method='adaptive',initial_fraction=1.,maximum_fraction=1.)
            solver=NonlinearSolidSolver(dm,options=strict_options(),run_settings=chosen)
            target=initial.control_displacement+change
            actual=solver.solve_displacement_control(p,c,target,[1.],initial_result=initial,control_tolerance=1e-6)
            self.assertEqual(actual.path_factor,1.)
            self.assertAlmostEqual(actual.control_displacement,target,places=14)
            self.assertGreater(actual.steps[-1]['iterations'],0)
            self.assertLess(actual.steps[-1]['terminal_control_tolerance'],1.1e-12)
            self.assertLessEqual(actual.steps[-1]['residual_norm'],actual.steps[-1]['force_tolerance'])

    def test_arc_terminal_submicron_continuation_reaches_actual_target(self):
        for kind in ('spherical','cylindrical'):
            for change in (-5e-7,5e-7):
                dm,p,c,initial=self.initial_state()
                solver=NonlinearSolidSolver(dm,options=strict_options())
                target=initial.control_displacement+change
                actual=solve_arc_length(solver,p,c,target,initial_result=initial,control_tolerance=1e-6,
                    settings=ArcLengthOptions(kind=kind))
                self.assertAlmostEqual(actual.control_displacement,target,places=14)
                self.assertAlmostEqual(actual.path_factor,1.,places=12)
                self.assertTrue(actual.steps[-1]['arc_terminal_displacement_control'])
                self.assertGreater(actual.steps[-1]['iterations'],0)
                self.assertLess(actual.steps[-1]['terminal_control_tolerance'],1.1e-12)
                self.assertLessEqual(actual.steps[-1]['residual_norm'],actual.steps[-1]['force_tolerance'])


if __name__=='__main__':
    unittest.main(verbosity=2)
