"""Configured timing scope, honest backend identity, and immutable virgin states."""

from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_run_control import SolidRunControl, _active_control
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.solid_result_io import _json_value
from core.solver.solid_elements.solid_run_estimator import estimate_solid_run
from test_solid_displacement_control import condensed_dm


def current_control(): return _active_control.get()


class EstimatorTests(unittest.TestCase):
    def test_configured_observer_and_cpu_scope_surround_actual_assembly(self):
        dm,_=condensed_dm(); before=_json_value({'nodes':dm.nodes,'elements':dm.elements,'raw':dm.raw})
        control=SolidRunControl(lambda *args:None); scoped=[]
        @contextmanager
        def limit(choice,log=None):
            scoped.append(choice)
            try: yield {'requested':choice,'limit':choice,'applied':True}
            finally: scoped.pop()
        original=NonlinearSolidSolver.assemble
        def observed(solver,*args):
            self.assertEqual(scoped,[1]); self.assertIs(current_control(),control)
            return original(solver,*args)
        with patch('core.solver.solid_elements.solid_run_estimator.solid_thread_limits',limit), \
             patch.object(NonlinearSolidSolver,'assemble',observed), \
             patch('core.solver.solid_elements.nonlinear_element.NonlinearTet10.commit',side_effect=AssertionError('commit')):
            measured=estimate_solid_run('unchanged.mf',existing_dm=dm,use_case_controls=False,
                settings=SolidRunSettings(cpu_threads=1,steps=7,target_iterations=4),run_control=control)
        self.assertEqual(scoped,[]); self.assertIsNone(current_control())
        self.assertEqual(measured['threads']['limit'],1)
        self.assertEqual(measured['estimated_seconds'],measured['seconds_per_iteration']*28)
        self.assertEqual(measured['observer']['counters']['assemblies'],1)
        self.assertEqual(_json_value({'nodes':dm.nodes,'elements':dm.elements,'raw':dm.raw}),before)

    def test_krylov_request_is_labelled_direct_factorization_reference(self):
        dm,_=condensed_dm(); messages=[]
        measured=estimate_solid_run('unchanged.mf',existing_dm=dm,use_case_controls=False,
            settings=SolidRunSettings(backend='gmres'),run_control=SolidRunControl(lambda message,*args:messages.append(message)))
        self.assertEqual(measured['requested_backend'],'gmres'); self.assertEqual(measured['measured_backend'],'scipy')
        self.assertTrue(measured['krylov_factorization_reference'])
        self.assertIn('Back-substitution is excluded',measured['assumptions'])
        self.assertTrue(any('Krylov does not factor' in message for message in messages))

    def test_auto_without_passing_gate_reports_logged_scipy_fallback(self):
        dm,_=condensed_dm(); messages=[]
        measured=estimate_solid_run('unchanged.mf',existing_dm=dm,use_case_controls=False,
            settings=SolidRunSettings(backend='auto'),run_control=SolidRunControl(lambda message,*args:messages.append(message)))
        self.assertEqual(measured['requested_backend'],'auto'); self.assertEqual(measured['measured_backend'],'scipy')
        self.assertTrue(any('no passing complete real-beam' in message for message in messages))

    def test_estimator_failure_restores_scope_and_finishes_owned_profile(self):
        dm,_=condensed_dm(); control=SolidRunControl(lambda *args:None)
        with tempfile.TemporaryDirectory() as folder:
            destination=Path(folder)/'failed.json'
            with patch('core.solver.solid_elements.solid_run_estimator.splu',side_effect=RuntimeError('factor failed')):
                with self.assertRaisesRegex(RuntimeError,'factor failed'):
                    estimate_solid_run('unchanged.mf',existing_dm=dm,use_case_controls=False,
                        settings=SolidRunSettings(cpu_threads=1,profile=True),run_control=control,profile_path=destination)
            self.assertTrue(destination.with_suffix('.prof').exists())
            self.assertTrue(destination.with_suffix('.profile.txt').exists())
            self.assertFalse(control.profiling); self.assertIsNone(current_control())
            self.assertEqual(control.termination_reason,'estimate_error')
