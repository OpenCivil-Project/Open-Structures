"""Reduced engine check on the unchanged user's existing12m editable RC beam.

Four explicit increments per case verify elastic continuum/control integration.
This does not run the saved1000increments or validate concrete crack physics.
"""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
from tests.scratch_paths import workspace_scratch
import time
import unittest

import numpy as np
from numpy.testing import assert_allclose

from core.solver.solid_elements.frame_case import plan_solid_case
from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.solid_mesher import SolidMesher
from core.solver.solid_elements.solid_main_engine import run_solid_analysis
from core.solver.solid_elements.solid_result_io import load_result
from validation.solid_nonlinear.editable_beam_reference import relative_force_error


class ActualUserBeamIntegrationTests(unittest.TestCase):
    def test_reduced_four_case_elastic_cycle_has_real_control_force_and_history(self):
        root=Path(__file__).resolve().parents[1]
        actual=root/'validation'/'solid_nonlinear'/'nonlinearstatic.mf'
        source=actual if actual.exists() else root/'tests'/'fixtures'/'solid_existing_beam.mf'
        initial_hash=hashlib.sha256(source.read_bytes()).hexdigest()
        started=time.monotonic()
        dm=SolidDataManager(str(source))
        print(f'Meshing existing beam source {source.relative_to(root)} with0.6m target size',flush=True)
        with contextlib.redirect_stdout(io.StringIO()):
            dm.process_all('GRAV'); SolidMesher(dm,mesh_size=.6).mesh_all()
        print(f'Generated {len(dm.elements)} Tet10 elements/{len(dm.nodes)} nodes',flush=True)
        # Generic Concrete/uniaxial OpenSees labels do not activate a fabricated
        # 3D concrete law: this diagnostic deliberately uses the elastic factory.
        plan=plan_solid_case(dm,'GRAV')
        self.assertEqual(plan.options.max_iterations,40)
        self.assertEqual(plan.options.relative_force_tolerance,1e-4)
        messages=[]; live=workspace_scratch()/'acceptance_elastic_live.txt'
        live.write_text('Reduced4increment/case actual-user elastic integration started\n',encoding='utf-8')
        def progress(message,percent):
            messages.append(message)
            with live.open('a',encoding='utf-8') as stream:
                stream.write(f'{time.monotonic()-started:.3f}s {message}\n')
            print(message,flush=True)
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as directory:
            result_path=Path(directory)/'actual_beam_reduced.json'
            success,dm,records,u=run_solid_analysis(str(source),'GRAV-3',existing_dm=dm,
                nonlinear=True,nonlinear_options=plan.options,load_factors=[.25,.5,.75,1.],
                progress_callback=progress,result_path=result_path)
            self.assertTrue(success,dm.solid_error)
            self.assertTrue(np.all(np.isfinite(u)))
            self.assertGreater(np.linalg.norm(u),0.)
            self.assertEqual([item['name'] for item in dm.solid_case_results],['GRAV','GRAV-1','GRAV-2','GRAV-3'])
            self.assertTrue(dm.solid_solver.geometric_nonlinearity)
            self.assertTrue(dm.solid_solver.bars)
            summaries=[]; baseline=np.zeros(dm.total_dofs)
            free=np.ones(dm.total_dofs,dtype=bool)
            free[list(dm.solid_solver._boundary_values(None))]=False
            for item,target in zip(dm.solid_case_results,[-.03,.03,-.03,.03]):
                result=item['result']; case_plan=plan_solid_case(dm,item['name'])
                case_steps=[step for step in result.steps if step['case_name']==item['name']]
                self.assertGreaterEqual(len(case_steps),4)
                self.assertEqual(case_steps[-1]['path_factor'],1.)
                self.assertLessEqual(abs(case_plan.control_vector @ result.displacements-target),case_plan.control_tolerance)
                assert_allclose(result.external_loads,baseline+result.load_factor*case_plan.reference_load,atol=1e-7)
                self.assertGreater(np.linalg.norm(result.external_loads),0.)
                resultant_Fz=float(result.external_loads[:len(dm.nodes)*3].reshape(-1,3).sum(axis=0)[2])
                reference_error=relative_force_error(result.control_displacement,resultant_Fz)
                self.assertLess(abs(reference_error),.03)
                for step in case_steps:
                    self.assertLessEqual(step['residual_norm'],step['force_tolerance'])
                    self.assertLessEqual(abs(step['control_residual']),step['control_tolerance'])
                # Snapshot tensors must have actual stresses, not false zero-load
                # convergence. The histories are reference-strain elastic here.
                self.assertTrue(any(np.linalg.norm(point['stress'])>0. for record in result.element_results
                                    for point in record['integration_points']))
                self.assertTrue(result.reinforcement_results)
                summaries.append(dict(case=item['name'],target=target,actual_control=result.control_displacement,
                    actual_lambda=result.load_factor,external_force_norm=float(np.linalg.norm(result.external_loads)),
                    accepted_steps=len(case_steps),residual=case_steps[-1]['residual_norm'],
                    force_tolerance=case_steps[-1]['force_tolerance'],actual_resultant_Fz_N=resultant_Fz,
                    independent_relative_force_error=reference_error))
                baseline=result.external_loads.copy()
            force=dm.solid_solver.assemble(u)[1]
            self.assertLessEqual(np.linalg.norm((force-dm.solid_result.external_loads)[free]),
                                 dm.solid_result.steps[-1]['force_tolerance'])
            assert_allclose(dm.solid_result.reactions,force-dm.solid_result.external_loads,atol=1e-7)
            loaded=load_result(result_path)
            self.assertEqual(loaded['schema'],{'name':'opencivil.solid_result','version':1})
            self.assertTrue(np.all(np.isfinite(loaded['U_full'])))
            self.assertEqual(len(loaded['steps']),sum(s['accepted_steps'] for s in summaries))
            report={'study':'unchanged_existing_frame_12m_beam_reduced_elastic_cycle',
                    'source':str(source.relative_to(root)),'sha256':initial_hash,
                    'engineering_scope':'elastic continuum and control integration only; no concrete cracking validation',
                    'saved_increments_per_case':1000,'executed_requested_increments_per_case':4,
                    'nodes':len(dm.nodes),'tet10_elements':len(dm.elements),
                    'mesh_target_size':.6,'support_mapping':'exact_adjusted_end_caps_fragmented_joint_interfaces',
                    'embedded_segments':len(dm.solid_solver.bars),'elapsed_seconds':time.monotonic()-started,
                    'cases':summaries}
            (workspace_scratch()/'acceptance_elastic_reduced.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),initial_hash)
        self.assertTrue(any('accepted' in message for message in messages))


if __name__=='__main__': unittest.main()
