"""Regression gates for primary-I/O profiling and final compact sidecar metadata."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import importlib.util
import json
import pstats
import sys
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest

root = Path(__file__).resolve().parents[1]
from core.solver.solid_elements.solid_run_control import SolidRunControl as ParallelSolidRunControl
from core.solver.solid_elements.solid_run_metadata import save_run_metadata
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements import solid_run_metadata, solid_result_io

from core.solver.solid_elements import solid_main_engine as engine

class FinalizerTests(unittest.TestCase):
    def test_profile_includes_primary_write_and_sidecar_has_actual_timings(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            source, destination = Path(folder)/'source.mf', Path(folder)/'result.json'
            source.write_text('{}')
            control = ParallelSolidRunControl(callback=lambda *args: None)
            result = SimpleNamespace(converged=True, completion='complete')
            dm = SimpleNamespace(nodes=[], elements=[], solid_result=result, solid_error=None,
                                 solid_solver=None, solid_run_metadata={})
            def primary_write(path, dm, result, metadata):
                sum(index*index for index in range(10000))
                Path(path).write_text(json.dumps({'metadata': metadata}))
            with patch.object(engine, '_run_solid_analysis', return_value=(True, dm, [], None)), \
                    patch.object(solid_result_io, 'save_result', side_effect=primary_write), \
                    patch.object(solid_run_metadata, 'save_run_metadata', save_run_metadata, create=True):
                outcome = engine.run_solid_analysis(source, nonlinear=True, result_path=destination,
                    settings=SolidRunSettings(profile=True), run_control=control)
            self.assertTrue(outcome[0])
            final = json.loads(destination.with_suffix('.run.json').read_text())
            metadata = final['metadata']
            self.assertEqual(final['schema'], {'name': 'opencivil.solid_run', 'version': 1})
            self.assertTrue(metadata['primary_result_export']['written'])
            self.assertTrue(metadata['profile_export']['written'])
            self.assertEqual(metadata['exclusive_timings_seconds'], control.timings)
            self.assertGreater(metadata['exclusive_timings_seconds']['io'], 0.)
            self.assertGreater(metadata['exclusive_timings_seconds']['io'],
                               json.loads(destination.read_text())['metadata']['exclusive_timings_seconds']['io'])
            stats = pstats.Stats(str(destination.with_suffix('.prof')))
            self.assertTrue(any(function == 'primary_write' for _, _, function in stats.stats))
            self.assertEqual(source.read_text(), '{}')

    def test_primary_export_error_still_finishes_profile_and_sidecar(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder)/'partial.json'
            control = ParallelSolidRunControl(callback=lambda *args: None)
            result = SimpleNamespace(converged=True, completion='complete')
            dm = SimpleNamespace(nodes=[], elements=[], solid_result=result, solid_error=None,
                                 solid_solver=None, solid_run_metadata={})
            with patch.object(engine, '_run_solid_analysis', return_value=(True, dm, [], None)), \
                    patch.object(solid_result_io, 'save_result', side_effect=OSError('mock disk error')), \
                    patch.object(solid_run_metadata, 'save_run_metadata', save_run_metadata, create=True):
                outcome = engine.run_solid_analysis(Path(folder)/'missing.mf', nonlinear=True,
                    result_path=destination, settings=SolidRunSettings(profile=True), run_control=control)
            self.assertFalse(outcome[0])
            metadata = json.loads(destination.with_suffix('.run.json').read_text())['metadata']
            self.assertEqual(metadata['termination_reason'], 'io_error')
            self.assertEqual(metadata['completion'], 'incomplete')
            self.assertEqual(metadata['primary_result_export']['error'], 'mock disk error')
            self.assertTrue(metadata['profile_export']['written'])
            self.assertFalse(result.converged)

    def test_sidecar_atomic_failure_preserves_old_file(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder)/'result.run.json'
            destination.write_text('previous')
            with patch('core.solver.solid_elements.solid_run_metadata.os.replace', side_effect=OSError('mock replacement failed')):
                with self.assertRaises(OSError):
                    save_run_metadata(destination, {'elapsed_seconds': 1.}, 'result.json')
            self.assertEqual(destination.read_text(), 'previous')
            self.assertEqual(list(Path(folder).glob('*.tmp')), [])

    def test_profile_export_error_releases_profiler_and_keeps_primary_result(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder)/'result.json'
            control = ParallelSolidRunControl(callback=lambda *args: None)
            result = SimpleNamespace(converged=True, completion='complete')
            dm = SimpleNamespace(nodes=[], elements=[], solid_result=result, solid_error=None,
                                 solid_solver=None, solid_run_metadata={})
            def write_primary(path, *args, **kwargs):
                Path(path).write_text('{}')
            with patch.object(engine, '_run_solid_analysis', return_value=(True, dm, [], None)), \
                    patch.object(solid_result_io, 'save_result', side_effect=write_primary), \
                    patch('pstats.Stats.dump_stats', side_effect=OSError('mock profile write failed')):
                outcome = engine.run_solid_analysis(Path(folder)/'source.mf', nonlinear=True,
                    result_path=destination, settings=SolidRunSettings(profile=True), run_control=control)
            self.assertTrue(outcome[0])
            metadata = json.loads(destination.with_suffix('.run.json').read_text())['metadata']
            self.assertTrue(metadata['primary_result_export']['written'])
            self.assertFalse(metadata['profile_export']['written'])
            self.assertEqual(metadata['profile_export']['error'], 'mock profile write failed')
            self.assertFalse(control.profiling)
            self.assertIsNone(control._parallel_profile_stats)
            self.assertTrue(destination.is_file())

if __name__ == '__main__':
    unittest.main(verbosity=2)
