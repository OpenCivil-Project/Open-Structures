"""Existing-case engine boundary checks with real continuum equilibrium."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from solid_test_support import block_mesh
from core.solver.solid_elements.solid_load_transfer import SolidFrameLoadTransfer
from core.solver.solid_elements.solid_main_engine import run_solid_analysis
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, _IncrementFailure
from core.solver.solid_elements.solid_result_io import load_result


class FrameSolidEngineTests(unittest.TestCase):
    def model(self, storage='Final State Only'):
        dm=block_mesh(material={'E':30000.,'nu':.2})
        for node in dm.nodes:
            if node['coords'][0]==0.:
                node['restraints']=[True,True,True]
        dm.raw={'nodes':[{'id':101,'x':0.,'y':.5,'z':.5,'restraints':[True]*6},
                         {'id':102,'x':1.,'y':.5,'z':.5,'restraints':[False]*6}],
                'elements':[{'id':1,'n1_id':101,'n2_id':102,'sec_name':'R'}],
                'sections':[{'name':'R','type':'rectangular','b':1.,'h':1.,'mat_name':'C'}],
                'load_patterns':[{'name':'P','sw_mult':0.}],
                'loads':[{'type':'nodal','node_id':102,'pattern':'P','fx':100.}],
                'load_cases':[{'name':'N','type':'Nonlinear Static','geom_nonlin':'None',
                               'loads':[['P',1.]],'nl_params':{'load_application':'Full Load',
                               'max_total_steps':2,'results_saved':storage,'max_saved_states':2}}]}
        dm.solid_load_transfer=SolidFrameLoadTransfer(
            dm,dm.raw['elements'],lambda section:(section['b'],section['h']),
            lambda cardinal,b,h:(0.,0.))
        return dm

    def test_linear_engine_rejects_existing_nonlinear_case_without_ignoring_controls(self):
        dm=self.model()
        dm.raw['load_cases'][0]['nl_params'].update(load_application='Displacement Control',
            disp_control_node_id=102,disp_control_dof='U1',disp_control_magnitude=.002)
        with contextlib.redirect_stdout(io.StringIO()):
            success,returned,records,u=run_solid_analysis('unused.mf','N',existing_dm=dm,nonlinear=False)
        self.assertFalse(success)
        self.assertIs(returned,dm)
        self.assertIsNone(u)
        self.assertEqual(records,[])
        self.assertIn('nonlinear solid equilibrium engine',dm.solid_error)

    def test_default_final_only_is_a_real_final_state_with_all_acceptance_diagnostics(self):
        dm=self.model()
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/'ordinary_N_solid_results.json'
            with contextlib.redirect_stdout(io.StringIO()):
                success,dm,records,u=run_solid_analysis('unused.mf','N',existing_dm=dm,
                    nonlinear=True,result_path=output)
            self.assertTrue(success,dm.solid_error)
            self.assertEqual(dm.solid_result.accepted_step_count,2)
            self.assertEqual(len(dm.solid_result.steps),1)
            final=dm.solid_result.steps[0]
            self.assertEqual(final['path_factor'],1.)
            np.testing.assert_array_equal(final['displacements'],u)
            self.assertEqual(len(final['element_results']),len(dm.elements))
            self.assertGreater(np.linalg.norm(u),0.)
            payload=load_result(output)
            self.assertEqual(payload['status'],'SUCCESS')
            self.assertEqual(payload['convergence']['accepted_steps'],2)
            self.assertEqual(payload['convergence']['saved_steps'],1)
            self.assertEqual(len(payload['convergence']['metadata']['case_diagnostics'][0]['steps']),2)

    def test_nonstatic_case_never_falls_through_to_solid_static_assembly(self):
        dm=self.model()
        dm.raw['load_cases'][0]['type']='Modal'
        with contextlib.redirect_stdout(io.StringIO()):
            success,returned,records,u=run_solid_analysis('unused.mf','N',existing_dm=dm)
        self.assertFalse(success)
        self.assertIs(returned,dm)
        self.assertIsNone(u)
        self.assertEqual(records,[])
        self.assertIn('Linear Static or Nonlinear Static',dm.solid_error)

    def test_failed_target_replaces_solid_output_with_only_real_accepted_partial_state(self):
        dm=self.model('Multiple States')
        original=NonlinearSolidSolver._increment
        def fail_second(solver,initial,target,source,values):
            if target>.5:
                raise _IncrementFailure('independent injected target failure')
            return original(solver,initial,target,source,values)
        dm.raw['load_cases'][0]['nl_params']['auto_cutback']=False
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/'ordinary_N_solid_results.json'
            output.write_text('old solid output',encoding='utf-8')
            with patch.object(NonlinearSolidSolver,'_increment',fail_second),contextlib.redirect_stdout(io.StringIO()):
                success,dm,records,u=run_solid_analysis('unused.mf','N',existing_dm=dm,
                    nonlinear=True,result_path=output)
            self.assertFalse(success)
            self.assertIsNone(u)
            self.assertFalse(dm.solid_result.converged)
            self.assertEqual(dm.solid_result.load_factor,.5)
            payload=load_result(output)
            self.assertEqual(payload['status'],'FAILED')
            self.assertFalse(payload['analysis']['converged'])
            self.assertEqual(len(payload['steps']),1)
            self.assertEqual(payload['steps'][0]['case_name'],'N')
            self.assertGreater(np.linalg.norm(payload['U_full']),0.)
            self.assertIn('independent injected',payload['convergence']['metadata']['error'])


if __name__=='__main__':
    unittest.main()
