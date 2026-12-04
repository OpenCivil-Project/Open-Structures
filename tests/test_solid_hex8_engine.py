"""End-to-end Hex8 engine, settings, body loads and partial JSON gates."""
from pathlib import Path
from copy import deepcopy
import hashlib
import json
import sys
import subprocess
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
import numpy as np

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / 'tests'))
from test_solid_frame_loads import frame_model
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_run_control import SolidRunControl
from core.solver.solid_elements.solid_main_engine import run_solid_analysis, run_mesh_only, estimate_solid_run
from core.solver.solid_elements.solid_result_io import load_result
from core.solver.solid_elements.frame_case import plan_solid_case
from core.solver.solid_elements.hex8_solver import NonlinearHex8Solver
from core.solver.solid_elements.linear_backends import solid_thread_limits

class Hex8EngineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=workspace_scratch())
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = self.folder / 'editable.mf'
        self.data = frame_model()
        self.data['loads'] = [dict(type='nodal', node_id=2, pattern='D', fz=-100.)]
        self.source.write_text(json.dumps(self.data), encoding='utf-8')
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()

    def settings(self, **changes):
        return SolidRunSettings(element_type='Hex8 B-bar', geometric_nonlinearity=False,
            quadrature='eight', cpu_threads=1, **changes)

    def test_all_unsupported_setting_combinations_are_explicit(self):
        self.assertEqual(SolidRunSettings().element_type, 'Tet10')
        for values in (dict(geometric_nonlinearity=True), dict(geometric_nonlinearity=None),
                       dict(quadrature='four'), dict(assembly_workers=2), dict(use_numba=True),
                       dict(control_method='spherical'), dict(control_method='cylindrical')):
            default = dict(element_type='Hex8 B-bar', geometric_nonlinearity=False, quadrature='eight')
            default.update(values)
            with self.subTest(values=values), self.assertRaises(ValueError):
                SolidRunSettings(**default)
        with self.assertRaises(ValueError):
            SolidRunSettings(quadrature='eight')

    def test_standalone_legacy_tet_preview_and_assembly_imports_remain_usable(self):
        # Bare sibling modules belong to an isolated process so their names
        # cannot contaminate the protected solver tests in the parent suite.
        source='''import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
root=Path(sys.argv[2])
sys.path[:0]=[str(root),str(root/'core/solver/solid_elements')]
spec=importlib.util.spec_from_file_location('standalone_solid_engine',sys.argv[1])
engine=importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_run_control import SolidRunControl
dm=SimpleNamespace(raw={'nodes':[],'elements':[]},nodes=[],elements=[],total_dofs=12)
dm.process_all=lambda **kwargs:None
def mesh(value,size,element_type='Tet10'):
    assert element_type=='Tet10'
    value.elements=[{'element_type':'Tet10'}]
with patch.object(engine,'SolidDataManager',return_value=dm),patch.object(engine,'_mesh_frame_model',side_effect=mesh):
    success,actual=engine.run_mesh_only('unused.mf','C1',.25)
assert success and actual is dm
with patch('core.solver.solid_elements.assembly_acceleration.configure_assembly',return_value={'path':'unchanged'}) as configured:
    metadata=engine._configure_selected_assembly(object(),SolidRunSettings(),SolidRunControl())
assert metadata=={'path':'unchanged'}
configured.assert_called_once()
'''
        engine_path=Path(sys.modules[run_solid_analysis.__module__].__file__)
        outcome=subprocess.run([sys.executable,'-c',source,str(engine_path),str(root)],
            cwd=root,capture_output=True,text=True,timeout=45)
        self.assertEqual(outcome.returncode,0,outcome.stdout+outcome.stderr)

    def test_full_engine_keeps_source_and_roundtrips_24dof_eightip_snapshots(self):
        logs = []
        destination = self.folder / 'solid.json'
        success, dm, records, displacement = run_solid_analysis(self.source, 'C1', mesh_size=.25,
            settings=self.settings(steps=2, profile=True, results_saved='Multiple States'),
            result_path=destination, progress_callback=lambda text, percent: logs.append(text))
        self.assertTrue(success, getattr(dm, 'solid_error', 'unknown'))
        self.assertIsInstance(dm.solid_solver, NonlinearHex8Solver)
        self.assertEqual(dm.solid_solver.dofs.shape[1], 24)
        self.assertEqual(len(dm.solid_result.steps), 2)
        self.assertTrue(all(len(record['integration_points']) == 8 for record in records))
        restored = load_result(destination)
        self.assertEqual(restored['schema']['version'], 1)
        self.assertEqual(restored['analysis']['element_type'], 'Hex8 B-bar')
        self.assertEqual(restored['completion'], 'complete')
        np.testing.assert_array_equal(restored['U_full'], displacement)
        np.testing.assert_array_equal(restored['steps'][-1]['displacements'], displacement)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)
        self.assertTrue(any('eight' in message for message in logs))
        self.assertTrue(destination.with_suffix('.prof').is_file())
        metadata = json.loads(destination.with_suffix('.run.json').read_text())['metadata']
        self.assertEqual(metadata['element_type'], 'Hex8 B-bar')
        self.assertEqual(metadata['requested_settings']['element_type'], 'Hex8 B-bar')
        self.assertEqual(metadata['effective_settings'][0]['quadrature'], 'eight')
        self.assertEqual(metadata['assembly']['path'], 'BatchedHex8Evaluator')

    def test_stop_retains_exact_accepted_state_and_partial_export(self):
        destination = self.folder / 'partial.json'
        observer = SolidRunControl()
        def callback(message, percent):
            if 'Accepted step:' in message:
                observer.request_stop()
        observer.callback = callback
        success, dm, _, _ = run_solid_analysis(self.source, 'C1', mesh_size=.25,
            settings=self.settings(steps=3), result_path=destination, run_control=observer)
        self.assertFalse(success)
        self.assertEqual(observer.termination_reason, 'stopped')
        self.assertEqual(len(dm.solid_result.steps), 1)
        self.assertFalse(dm.solid_result.converged)
        self.assertTrue(all(element.committed_response is not None for element in dm.solid_solver.elements))
        restored = load_result(destination)
        self.assertEqual(restored['completion'], 'incomplete')
        self.assertEqual(restored['status'], 'FAILED')
        np.testing.assert_array_equal(restored['steps'][0]['displacements'], dm.solid_result.displacements)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)

    def test_case_selfweight_is_exact_force_moment_and_work(self):
        self.data['load_patterns'][0]['sw_mult'] = .7
        self.data['loads'] = []
        self.source.write_text(json.dumps(self.data), encoding='utf-8')
        success, dm = run_mesh_only(self.source, 'C1', .25, settings=self.settings())
        self.assertTrue(success)
        before = deepcopy(dm.raw)
        plan = plan_solid_case(dm, 'C1')
        coordinates = np.array([node['coords'] for node in dm.nodes])
        forces = plan.reference_load[:3*len(coordinates)].reshape(-1, 3)
        weight = 24000.*.2*.3*.7*2
        np.testing.assert_allclose(forces.sum(axis=0), [0., 0., -weight], rtol=1e-10, atol=1e-10)
        np.testing.assert_allclose(np.cross(coordinates, forces).sum(axis=0), [0., weight/2, 0.], rtol=1e-10, atol=1e-10)
        u = np.column_stack((coordinates[:, 1], -coordinates[:, 0], 2+3*coordinates[:, 0])).ravel()
        self.assertLess(abs(float(forces.ravel() @ u)+3.5*weight)/weight, 1e-10)
        self.assertEqual(dm.raw, before)

    def test_estimator_uses_hex8_mesh_without_source_writeback(self):
        estimate = estimate_solid_run(self.source, 'C1', .25, settings=self.settings(),
            run_control=SolidRunControl(callback=lambda *args: None))
        self.assertEqual(estimate['quadrature'], 'eight')
        self.assertGreater(estimate['seconds_per_iteration'], 0.)
        self.assertEqual(estimate['assembly']['path'], 'BatchedHex8Evaluator')
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)

    def test_hex24_backend_and_threads_preserve_complete_solution(self):
        baseline = None
        baseline_trace = None
        for backend, threads in (('legacy',1),('scipy',1),('scipy',2),('scipy',4),('scipy','all')):
            logs = []
            settings = SolidRunSettings(element_type='Hex8 B-bar',geometric_nonlinearity=False,
                quadrature='eight',steps=2,backend=backend,cpu_threads=threads)
            success,dm,_,_ = run_solid_analysis(self.source,'C1',mesh_size=.25,settings=settings,
                progress_callback=lambda message,percent:logs.append(message))
            self.assertTrue(success,getattr(dm,'solid_error','unknown'))
            result = dm.solid_result
            trace = [(step['iterations'],step['load_factor']) for step in dm.solid_solver.result.steps]
            values = np.r_[result.displacements,result.reactions,result.load_factor]
            if baseline is None:
                baseline,baseline_trace = values,trace
            else:
                self.assertLessEqual(np.linalg.norm(values-baseline)/np.linalg.norm(baseline),1e-9)
                self.assertEqual(trace,baseline_trace)
            self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),self.digest)

    def test_continuation_target_override_and_stop_keep_prior_hex_cases(self):
        parameters = {'load_application':'Displacement Control','max_total_steps':2,
            'max_nr_iter':40,'iter_conv_tol':1e-8,'use_line_search':True,
            'disp_control_node_id':2,'disp_control_dof':'U3','disp_control_tol':1e-10,
            'results_saved':'Multiple States','disp_control_magnitude':-1e-5}
        first = {'name':'C1','type':'Nonlinear Static','loads':[['D',1.]],
                 'geom_nonlin':'P-Delta','nl_params':parameters}
        second = deepcopy(first)
        second['name'] = 'C2'
        second['nl_params'].update(continue_from_case='C1',disp_control_magnitude=-2e-5)
        self.data['load_cases'] = [first,second]
        self.source.write_text(json.dumps(self.data),encoding='utf-8')
        original = self.source.read_bytes()
        success,dm,_,_ = run_solid_analysis(self.source,'C2',mesh_size=.25,
            settings=self.settings(target_displacement=-3e-5),
            run_control=SolidRunControl(callback=lambda *args:None))
        self.assertTrue(success,getattr(dm,'solid_error','unknown'))
        effective = dm.solid_run_metadata['effective_settings']
        self.assertEqual([plan['target_displacement'] for plan in effective],[-1e-5,-3e-5])
        self.assertTrue(all(plan['geometry'] == 'small_strain' for plan in effective))
        self.assertEqual(len(dm.solid_result.steps),4)
        self.assertAlmostEqual(dm.solid_result.control_displacement,-3e-5,places=12)
        observer = SolidRunControl()
        def callback(message,percent):
            if 'Accepted step:' in message and observer.counters['accepted_steps'] == 3:
                observer.request_stop()
        observer.callback = callback
        destination = self.folder / 'case_partial.json'
        success,dm,_,_ = run_solid_analysis(self.source,'C2',mesh_size=.25,
            settings=self.settings(target_displacement=-3e-5),run_control=observer,result_path=destination)
        self.assertFalse(success)
        self.assertEqual(observer.termination_reason,'stopped')
        self.assertEqual([step['case_name'] for step in dm.solid_result.steps],['C1','C1','C2'])
        restored = load_result(destination)
        self.assertEqual(len(restored['steps']),3)
        np.testing.assert_array_equal(restored['U_full'],dm.solid_result.displacements)
        self.assertEqual(self.source.read_bytes(),original)

if __name__ == '__main__':
    with solid_thread_limits(1):
        unittest.main(verbosity=2)
