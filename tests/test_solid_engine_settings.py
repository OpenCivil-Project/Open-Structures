"""Actual engine options, sampling, identity, and observation after E integration."""

from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import asdict
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from core.solver.solid_elements.frame_case import SolidCasePlan
from core.solver.solid_elements.solid_main_engine import run_solid_analysis,run_mesh_only
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_run_control import SolidRunControl
from core.solver.solid_elements.solid_run_metadata import source_hash
from core.solver.solid_elements.solid_result_io import save_result,load_result
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.materials import LinearElastic3D
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


def model_with_plan(mode='Final State Only'):
    dm,_=condensed_dm(); p=np.zeros(dm.total_dofs); p[3]=.1
    dm.raw['elements']=[{'id':'frame marker for isolated planning seam'}]
    dm.raw['load_cases']=[{'name':'CURRENT','type':'Nonlinear Static','geom_nonlin':'None'}]
    dm.build_load_vector=lambda:p
    plan=SolidCasePlan('CURRENT','Nonlinear Static',{},strict_options(max_iterations=9),np.array([.5,1.]),p,
        results_saved=mode,min_saved_states=1,max_saved_states=9)
    return dm,plan


class EngineSettingsTests(unittest.TestCase):
    def execute(self,settings=None,mode='Final State Only'):
        dm,plan=model_with_plan(mode); control=SolidRunControl(lambda *args:None)
        manual=strict_options(); factors=np.array([.2,.4,.6,.8,1.])
        with patch('core.solver.solid_elements.solid_main_engine._saved_case_plans',return_value=[plan]):
            outcome=run_solid_analysis('unchanged.mf','CURRENT',existing_dm=dm,nonlinear=True,
                nonlinear_options=manual,load_factors=factors,reinforcement=[],settings=settings,run_control=control)
        self.assertTrue(outcome[0],getattr(dm,'solid_error',None))
        return dm,plan,manual,factors,control

    def test_effective_manual_options_and_factors_do_not_claim_saved_values(self):
        dm,plan,manual,factors,_=self.execute()
        saved=dm.solid_run_metadata['saved_values'][0]; effective=dm.solid_run_metadata['effective_settings'][0]
        self.assertEqual(saved['options']['max_iterations'],9)
        self.assertEqual(saved['load_factors'],[.5,1.])
        self.assertEqual(effective['options'],asdict(manual)); self.assertEqual(effective['load_factors'],factors.tolist())
        self.assertFalse(effective['saved_state_selection_applied'])
        self.assertEqual(len(dm.solid_result.steps),5)

    def test_explicit_sampling_and_options_apply_with_manual_api_options(self):
        chosen=SolidRunSettings(results_saved='Multiple States',min_saved_states=2,max_saved_states=2,max_iterations=7)
        dm,plan,manual,factors,control=self.execute(chosen)
        effective=dm.solid_run_metadata['effective_settings'][0]
        self.assertEqual(effective['options']['max_iterations'],7)
        self.assertTrue(effective['saved_state_selection_applied'])
        self.assertEqual(effective['results_saved'],'Multiple States'); self.assertEqual(effective['max_saved_states'],2)
        self.assertEqual(len(dm.solid_result.steps),2); self.assertEqual(dm.solid_result.accepted_step_count,5)
        self.assertEqual(len(control.accepted_snapshots),5)
        self.assertEqual(len(dm.solid_run_metadata['case_diagnostics'][0]['steps']),5)
        self.assertEqual(plan.results_saved,'Final State Only'); self.assertEqual(manual.max_iterations,40)

    def test_final_only_override_retains_independent_accepted_snapshots(self):
        dm,_,_,_,control=self.execute(SolidRunSettings(results_saved='Final State Only'))
        self.assertEqual(len(dm.solid_result.steps),1); self.assertIn('element_results',dm.solid_result.steps[0])
        self.assertEqual(len(control.accepted_snapshots),5)
        self.assertEqual(dm.solid_result.steps[0]['load_factor'],1.)

    def test_native_explicit_sampling_obeys_maximum_without_saved_plan(self):
        dm,_=condensed_dm(); p=np.zeros(dm.total_dofs); p[3]=.1; dm.build_load_vector=lambda:p
        success,_,_,_=run_solid_analysis('unchanged.mf',existing_dm=dm,nonlinear=True,use_case_controls=False,
            nonlinear_options=strict_options(),load_factors=[.2,.4,.6,.8,1.],reinforcement=[],
            settings=SolidRunSettings(results_saved='Multiple States',min_saved_states=2,max_saved_states=2),
            progress_callback=lambda *args:None)
        self.assertTrue(success,getattr(dm,'solid_error',None)); self.assertEqual(len(dm.solid_result.steps),2)
        self.assertEqual(dm.solid_result.accepted_step_count,5)

    def test_optional_tolerances_resolve_on_a_copy_and_report_actual_values(self):
        _,plan=model_with_plan(); before=asdict(plan.options)
        chosen=SolidRunSettings(absolute_force_tolerance=1e-8,relative_displacement_tolerance=2e-9,
            absolute_displacement_tolerance=3e-12,control_tolerance=4e-9,max_cutbacks=0,
            material_assumptions=('Heuristic Gc was explicitly adopted.',))
        resolved=chosen.resolve_plan(plan,'CURRENT')
        self.assertEqual(resolved.options.absolute_force_tolerance,1e-8)
        self.assertEqual(resolved.options.relative_displacement_tolerance,2e-9)
        self.assertEqual(resolved.options.absolute_displacement_tolerance,3e-12)
        self.assertEqual(resolved.options.max_cutbacks,0); self.assertEqual(resolved.control_tolerance,4e-9)
        self.assertEqual(asdict(plan.options),before)
        dm,_,_,_,_=self.execute(chosen)
        self.assertEqual(dm.solid_run_metadata['material_assumptions'],list(chosen.material_assumptions))
        self.assertEqual(dm.solid_run_metadata['effective_settings'][0]['options']['absolute_force_tolerance'],1e-8)

    def test_original_and_consumed_snapshot_hashes_are_distinct(self):
        dm,_=condensed_dm(); p=np.zeros(dm.total_dofs); p[3]=.1; dm.build_load_vector=lambda:p
        with tempfile.TemporaryDirectory() as folder:
            original=Path(folder)/'original.mf'; consumed=Path(folder)/'edited.mf'; output=Path(folder)/'result.json'
            original.write_text('{"saved":true}',encoding='utf-8'); consumed.write_text('{"editable":true}',encoding='utf-8')
            before=source_hash(original)
            success,_,_,_=run_solid_analysis(consumed,existing_dm=dm,nonlinear=True,use_case_controls=False,
                nonlinear_options=strict_options(),load_factors=[1.],source_identity=original,result_path=output,
                progress_callback=lambda *args:None)
            self.assertTrue(success)
            metadata=json.loads(output.read_text(encoding='utf-8'))['convergence']['metadata']
            self.assertEqual(metadata['source_sha256'],before)
            self.assertEqual(metadata['source_snapshot_sha256'],source_hash(consumed))
            self.assertNotEqual(metadata['source_sha256'],metadata['source_snapshot_sha256'])
            self.assertEqual(source_hash(original),before)

    def test_pre_mesh_own_logs_and_errors_use_local_observer(self):
        dm,_=condensed_dm(); dm.raw['nodes']=[]; dm.process_all=lambda **kwargs:None; messages=[]
        control=SolidRunControl(lambda message,*args:messages.append(message))
        with patch('core.solver.solid_elements.solid_main_engine.SolidDataManager',return_value=dm):
            success,returned=run_mesh_only('unchanged.mf',run_control=control)
        self.assertTrue(success); self.assertIs(returned,dm)
        self.assertTrue(all(message.startswith('[') and '[+' in message for message in messages))
        messages.clear()
        with patch('core.solver.solid_elements.solid_main_engine.SolidDataManager',side_effect=ValueError('bad model')):
            self.assertFalse(run_mesh_only('unchanged.mf',run_control=control)[0])
        self.assertTrue(any('SOLID ANALYSIS FAILED: bad model' in message for message in messages))

    def test_mesh_preview_default_preserves_plain_logging(self):
        dm,_=condensed_dm(); dm.raw['nodes']=[]; dm.process_all=lambda **kwargs:None
        with patch('core.solver.solid_elements.solid_main_engine.SolidDataManager',return_value=dm),redirect_stdout(StringIO()) as stream:
            self.assertTrue(run_mesh_only('unchanged.mf')[0])
        self.assertIn('MESH PREVIEW READY',stream.getvalue()); self.assertNotIn('[+',stream.getvalue())

    def test_profile_can_start_before_engine_without_replacing_profiler(self):
        control=SolidRunControl(lambda *args:None)
        with tempfile.TemporaryDirectory() as folder:
            control.start_profile(); original=control._profiler
            try:
                control.start_profile(); self.assertIs(control._profiler,original)
            finally: control.finish_profile(Path(folder)/'profile.json')

    def test_result_material_model_supports_factory_dict_conventions(self):
        definitions=({'E':30e9,'nu':.2,'solid_model':'concrete_damage','ft':3e6,'fc':30e6,'Gf':100.,'Gc':15000.},
            {'E':30e9,'nu':.2,'solid_material':{'solid_model':'concrete_damage','ft':3e6,'fc':30e6,'Gf':100.,'Gc':15000.}},
            {'E':30e9,'nu':.2,'solid_model':'elastic','solid_material':{'model':'concrete_damage','ft':3e6,'fc':30e6,'Gf':100.,'Gc':15000.}})
        with tempfile.TemporaryDirectory() as folder:
            for definition in definitions:
                dm,_=condensed_dm(definition); p=np.zeros(dm.total_dofs); p[3]=.1
                result=NonlinearSolidSolver(dm,options=strict_options()).solve(p,load_factors=[1.])
                destination=Path(folder)/'concrete.json'; save_result(destination,dm,result)
                payload=load_result(destination)
                self.assertEqual(payload['schema']['version'],1)
                self.assertEqual(payload['analysis']['material_models'],['concrete_damage'])
                self.assertEqual(payload['analysis']['nonlinearity'],'material')
            dm,_=condensed_dm({'E':10000.,'nu':.2,'model':'frame_model_name','type':'Concrete'})
            result=NonlinearSolidSolver(dm,options=strict_options()).solve(p,load_factors=[1.])
            destination=Path(folder)/'generic.json'; save_result(destination,dm,result)
            self.assertEqual(load_result(destination)['analysis']['material_models'],['elastic'])

    def test_result_material_model_prefers_the_actual_solver_law(self):
        definition={'E':10000.,'nu':.2,'solid_model':'concrete_damage','ft':3.,'fc':30.,'Gf':1.,'Gc':15.}
        dm,_=condensed_dm(definition); actual,_=condensed_dm(LinearElastic3D(10000.,.2))
        p=np.zeros(dm.total_dofs); p[3]=.1
        dm.solid_solver=NonlinearSolidSolver(actual,options=strict_options())
        result=dm.solid_solver.solve(p,load_factors=[1.])
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'actual.json'; save_result(path,dm,result); payload=load_result(path)
        self.assertEqual(payload['analysis']['material_models'],['elastic'])
        self.assertEqual(payload['analysis']['nonlinearity'],'none')
