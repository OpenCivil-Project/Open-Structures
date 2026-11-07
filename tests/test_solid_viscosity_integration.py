"""D1 opt-in law/registry/path plumbing beside unchanged scalar oracles."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from core.solver.solid_elements.materials import ConcreteDamage3D, material_from_dict
from core.solver.solid_elements.viscous_concrete import (
    ViscoConcreteDamage3D, concrete_with_viscosity, material_with_viscosity, attempt_path_increment)
from core.solver.solid_elements.material_batch import builtin_batch_material, integrate_batch, pack_states
from core.solver.solid_elements.trial_response import builtin_material, plain_histories
from core.solver.solid_elements.batch_assembler import BatchedSolidEvaluator
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, _IncrementFailure
from core.solver.solid_elements.solid_run_control import SolidRunControl, SolidRunStopped
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_main_engine import run_solid_analysis
from core.solver.solid_elements.solid_result_io import _json_value, load_result
from test_solid_displacement_control import condensed_dm
from test_solid_nonlinear import strict_options


def concrete(): return ConcreteDamage3D(30e9,.2,3e6,30e6,100.,15000.)


class ViscousIntegrationTests(unittest.TestCase):
    def test_zero_settings_keep_original_object_type_and_exact_full_trace(self):
        # A representative load scale avoids the unchanged legacy merit's
        # documented one-newton reference limitation near SI cracking.
        original=concrete(); dm,_=condensed_dm(original); p=np.zeros(30); p[3]=1e5; c=np.zeros(30); c[3]=1.
        baseline=NonlinearSolidSolver(dm,options=strict_options()).solve_displacement_control(p,c,2e-5,[.3,.7,1.])
        solver=NonlinearSolidSolver(dm,options=strict_options(),run_settings=SolidRunSettings(damage_viscosity=0.))
        self.assertIs(solver.elements[0].material,original)
        result=solver.solve_displacement_control(p,c,2e-5,[.3,.7,1.])
        np.testing.assert_array_equal(result.displacements,baseline.displacements)
        np.testing.assert_array_equal(result.reactions,baseline.reactions)
        self.assertEqual(result.load_factor,baseline.load_factor); self.assertEqual(result.steps,baseline.steps)
        self.assertEqual(solver.failed_attempts,[])

    def test_explicit_zero_overrides_existing_object_and_positive_config(self):
        viscous=concrete_with_viscosity(30e9,.2,3e6,30e6,100.,15000.,.001)
        for material in (viscous,_json_value(viscous)):
            with self.subTest(material=type(material).__name__):
                dm,_=condensed_dm(material)
                omitted=NonlinearSolidSolver(dm,options=strict_options())
                self.assertIs(type(omitted.elements[0].material),ViscoConcreteDamage3D)
                explicit=NonlinearSolidSolver(dm,options=strict_options(),run_settings=SolidRunSettings(damage_viscosity=0.))
                self.assertIs(type(explicit.elements[0].material),ConcreteDamage3D)
                self.assertFalse(hasattr(explicit.elements[0].material,'damage_viscosity'))
                self.assertEqual(explicit.material_viscosity_overrides[0]['saved_damage_viscosity'],.001)
                self.assertEqual(explicit.material_viscosity_overrides[0]['effective_damage_viscosity'],0.)
                p=np.zeros(30); p[3]=.1; dm.build_load_vector=lambda:p
                for choice in (None,SolidRunSettings(damage_viscosity=0.)):
                    success,_,_,_=run_solid_analysis('unchanged.mf',existing_dm=dm,nonlinear=True,
                        nonlinear_options=strict_options(),load_factors=[1.],use_case_controls=False,
                        settings=choice,progress_callback=lambda *args:None)
                    self.assertTrue(success)
                    self.assertIs(type(dm.solid_solver.elements[0].material),ConcreteDamage3D)
                    self.assertEqual(dm.solid_run_metadata['requested_settings']['damage_viscosity'],0.)
                    self.assertEqual(dm.solid_run_metadata['effective_settings'][0]['damage_viscosity'],0.)
                    self.assertEqual(dm.solid_run_metadata['material_parameters'][0]['model'],'ConcreteDamage3D')
        self.assertEqual(viscous.damage_viscosity,.001)  # Caller object/config is unchanged.
        viscous.damage_viscosity=0.  # A mutated built-in must still dispatch zero to the current law.
        self.assertIs(type(material_with_viscosity(viscous,0.)),ConcreteDamage3D)

    def test_matching_custom_viscosity_preserved_and_mismatched_zero_rejects(self):
        class CustomVisco(ViscoConcreteDamage3D): pass
        custom=CustomVisco(30e9,.2,3e6,30e6,100.,15000.,.001)
        self.assertIs(material_with_viscosity(custom,.001),custom)
        with self.assertRaisesRegex(ValueError,'custom'): material_with_viscosity(custom,0.)

    def test_exact_viscous_type_registries_pack_separate_histories(self):
        m=concrete_with_viscosity(30e9,.2,3e6,30e6,100.,15000.,.001)
        self.assertTrue(builtin_batch_material(m)); self.assertTrue(builtin_material(m))
        with attempt_path_increment(.002): state=m.integrate([.0004,0,0,0,0,0],characteristic_length=.03).state
        self.assertTrue(plain_histories(m,[state]))
        packed=pack_states(m,[state],1)
        for name in ('inviscid_tensile_damage','regularized_damage_dissipation','tensile_damage'):
            self.assertEqual(packed[name][0],state[name])
        self.assertGreater(state['inviscid_tensile_damage'],state['tensile_damage'])

    def test_overridden_private_hook_preserves_scalar_fallback(self):
        m=concrete_with_viscosity(30e9,.2,3e6,30e6,100.,15000.,.001)
        original=ConcreteDamage3D._damage
        called=[]
        def tracked(material,*args): called.append(args); return original(material,*args)
        with patch.object(ConcreteDamage3D,'_damage',tracked),attempt_path_increment(.002):
            self.assertFalse(builtin_batch_material(m))
            batch=integrate_batch(m,np.array([[.0004,0,0,0,0,0],[.0006,0,0,0,0,0]]),characteristic_length=.03)
            self.assertEqual(len(called),4)
            self.assertIsNotNone(batch._scalar_records)
        with patch.object(ConcreteDamage3D,'integrate',lambda *args:None):
            with self.assertRaisesRegex(ValueError,'overridden'): material_with_viscosity(concrete(),.001)

    def test_registry_batched_assembly_agrees_with_unchanged_scalar_loop(self):
        dm,_=condensed_dm(concrete()); settings=SolidRunSettings(damage_viscosity=.001)
        solver=NonlinearSolidSolver(dm,options=strict_options(),run_settings=settings)
        u=np.zeros(30); u[3]=4e-5; u[4]=-1e-5
        with attempt_path_increment(.02):
            fast=solver.assemble(u)
            self.assertIsNotNone(solver._batch_evaluator.evaluate(u))
            with patch.object(BatchedSolidEvaluator,'evaluate',return_value=None): scalar=solver.assemble(u)
        np.testing.assert_allclose(fast[0].toarray(),scalar[0].toarray(),rtol=1e-10,atol=1e-6)
        np.testing.assert_allclose(fast[1],scalar[1],rtol=1e-10,atol=1e-9)
        for first,second in zip(fast[2][0].trial_states,scalar[2][0].trial_states):
            for key in first: self.assertAlmostEqual(first[key],second[key],places=12)

    def test_regularized_dissipation_matches_hold_energy_loss(self):
        m=concrete_with_viscosity(30e9,.2,3e6,30e6,100.,15000.,.001)
        e=np.array([.0004,-.0001,0,0,0,0])
        first=m.integrate(e,characteristic_length=.03,pseudo_time_increment=.001)
        second=m.integrate(e,first.state,.03,.001)
        self.assertGreater(second.outputs['damage_dissipation_increment'],0.)
        self.assertAlmostEqual(first.outputs['stored_energy']-second.outputs['stored_energy'],second.outputs['damage_dissipation_increment'],places=10)
        self.assertEqual(first.outputs['inviscid_damage_dissipation'],second.outputs['inviscid_damage_dissipation'])
        self.assertGreater(second.outputs['damage_dissipation'],first.outputs['damage_dissipation'])

    def test_fixed_attempt_dt_and_cutback_recompute_without_history_commit(self):
        dm,_=condensed_dm(concrete()); p=np.zeros(30); p[3]=1e5; c=np.zeros(30); c[3]=1.
        class Limited(NonlinearSolidSolver):
            def _displacement_increment(self,initial,factor,reference,baseline,control,target,*args):
                previous=float(control @ initial); relative=abs(target-previous)/2e-5
                trial=self.assemble(initial)[2][0].integration_points
                self.times.append((relative,{point['pseudo_time_increment'] for point in trial},deepcopy(self.elements[0].committed_states)))
                if relative > .25000000001: raise _IncrementFailure('forced cutback')
                return super()._displacement_increment(initial,factor,reference,baseline,control,target,*args)
        solver=Limited(dm,options=strict_options(),run_settings=SolidRunSettings(damage_viscosity=.001)); solver.times=[]
        result=solver.solve_displacement_control(p,c,2e-5,[.5,1.])
        self.assertTrue(result.converged); self.assertEqual(result.path_factor,1.)
        self.assertGreater(len(solver.failed_attempts),0)
        for relative,times,states in solver.times:
            self.assertTrue(all(abs(value-relative)<1e-14 for value in times))
        self.assertEqual(solver.times[0][2],solver.times[1][2])
        for step in result.steps: self.assertAlmostEqual(step['pseudo_time_increment'],.25,places=14)

    def test_material_round_trip_positive_and_zero_dispatch_and_signature(self):
        m=concrete_with_viscosity(30e9,.2,3e6,30e6,100.,15000.,.001)
        data=_json_value(m); restored=material_from_dict(data)
        self.assertIs(type(restored),ViscoConcreteDamage3D); self.assertEqual(restored.damage_viscosity,.001)
        data['solid_material']['damage_viscosity']=0.
        self.assertIs(type(material_from_dict(data)),ConcreteDamage3D)
        dm,_=condensed_dm(concrete())
        first=NonlinearSolidSolver(dm,run_settings=SolidRunSettings(damage_viscosity=.001))
        second=NonlinearSolidSolver(dm,run_settings=SolidRunSettings(damage_viscosity=.002))
        self.assertNotEqual(first._state_signature(),second._state_signature())

    def test_threaded_jobs_keep_fixed_attempt_context_and_do_not_scalar_replay(self):
        from solid_test_support import block_mesh
        from core.solver.solid_elements.assembly_acceleration import configure_assembly
        definition={'E':30e9,'nu':.2,'solid_material':{'model':'concrete_damage',
            'ft':3e6,'fc':30e6,'Gf':100.,'Gc':15000.}}
        dm=block_mesh((2,1,1),(.06,.03,.03),material=definition)
        chosen=SolidRunSettings(damage_viscosity=.001,assembly_workers=2,use_numba=False)
        serial=NonlinearSolidSolver(dm,run_settings=chosen)
        threaded=NonlinearSolidSolver(dm,run_settings=chosen)
        configure_assembly(threaded,chosen)
        threaded._batch_evaluator.chunk_size=2
        u=np.array([[node['coords'][0]*.0004,0.,0.] for node in dm.nodes]).ravel()
        with attempt_path_increment(.007):
            first=serial.assemble(u); second=threaded.assemble(u)
        self.assertEqual(threaded._batch_evaluator.scalar_fallbacks,0)
        np.testing.assert_allclose(first[0].toarray(),second[0].toarray(),rtol=1e-10,atol=1e-6)
        np.testing.assert_allclose(first[1],second[1],rtol=1e-10,atol=1e-9)
        for response in second[2]:
            self.assertEqual({point['pseudo_time_increment'] for point in response.integration_points},{.007})

    def test_engine_partial_stop_metadata_and_both_damage_histories(self):
        dm,_=condensed_dm(concrete()); p=np.zeros(30); p[3]=1.; dm.build_load_vector=lambda:p
        control=SolidRunControl()
        control.callback=lambda message,percent:control.request_stop() if 'Accepted step:' in message else None
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'partial.json'
            success,_,_,_=run_solid_analysis('unchanged.mf',existing_dm=dm,nonlinear=True,
                nonlinear_options=strict_options(),load_factors=[.1,.2],use_case_controls=False,
                settings=SolidRunSettings(damage_viscosity=.001),run_control=control,result_path=path)
            self.assertFalse(success); payload=load_result(path)
            self.assertEqual(payload['schema']['version'],1); self.assertEqual(payload['completion'],'incomplete')
            metadata=payload['convergence']['metadata']
            self.assertEqual(metadata['requested_settings']['damage_viscosity'],.001)
            self.assertEqual(metadata['material_parameters'][0]['model'],'ViscoConcreteDamage3D')
            point=payload['element_results'][0]['integration_points'][0] if 'element_results' in payload else payload['stress_results'][0]['integration_points'][0]
            self.assertIn('inviscid_tensile_damage',point); self.assertIn('regularized_tensile_damage',point)

    def test_original_scalar_material_bodies_have_identical_ast(self):
        from solid_performance_support import FIXTURE_DIR, scalar_method_digests
        records=json.loads((FIXTURE_DIR/'original_records.json').read_text(encoding='utf-8'))
        self.assertEqual(records['provenance']['scalar_method_ast_sha256'],scalar_method_digests())
