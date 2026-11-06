"""Deferred accepted histories retain the existing saved-state selection."""

from copy import deepcopy
import contextlib
import io
import unittest
from unittest.mock import patch

import numpy as np

from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.result_snapshots import DeferredList, SnapshotStep
from core.solver.solid_elements.solid_main_engine import run_solid_analysis
from core.solver.solid_elements.solid_result_io import _json_value
import test_solid_frame_engine as frame_engine_tests


class DeferredHistoryTests(unittest.TestCase):
    def test_step_mapping_access_copy_deepcopy_and_json_return_normal_values(self):
        for convert in (lambda value: value['external_loads'],
                        lambda value: value.get('external_loads'),
                        lambda value: dict(value)['external_loads'],
                        lambda value: value.copy()['external_loads'],
                        lambda value: deepcopy(value)['external_loads'],
                        lambda value: _json_value(value)['external_loads']):
            original = np.arange(7.)
            step = SnapshotStep(external_loads=DeferredList(original))
            original[:] = -1
            self.assertEqual(convert(step), list(np.arange(7.)))

    def run_engine(self, storage, maximum=2):
        dm = frame_engine_tests.FrameSolidEngineTests().model(storage)
        dm.raw['load_cases'][0]['nl_params'].update(max_total_steps=5, max_saved_states=maximum)
        calls = []
        original = NonlinearTet10.result_record

        def count(element, *args, **kwargs):
            calls.append(args[0])
            return original(element, *args, **kwargs)

        with patch.object(NonlinearTet10, 'result_record', count), contextlib.redirect_stdout(io.StringIO()):
            success, dm, records, u = run_solid_analysis('unused.mf', 'N', existing_dm=dm, nonlinear=True)
            self.assertTrue(success, dm.solid_error)
            payload = _json_value(dm.solid_result)
        return dm, payload, calls

    def test_final_only_builds_only_final_records_and_retains_all_diagnostics(self):
        dm, result, calls = self.run_engine('Final State Only')
        self.assertEqual(len(calls), len(dm.elements))
        self.assertEqual(len(result['steps']), 1)
        self.assertEqual(result['steps'][0]['path_factor'], 1.)
        self.assertEqual(len(dm.solid_case_results[0]['step_diagnostics']), 5)
        self.assertEqual(result['steps'][0]['element_results'], result['element_results'])
        self.assertEqual(result['steps'][0]['external_loads'], result['external_loads'])

    def test_maximum_selection_builds_only_selected_and_final_records(self):
        dm, result, calls = self.run_engine('Multiple States', 2)
        self.assertLessEqual(len(calls), 3 * len(dm.elements))
        self.assertEqual([step['path_factor'] for step in result['steps']], [.2, 1.])
        self.assertEqual(len(dm.solid_case_results[0]['step_diagnostics']), 5)
        self.assertEqual(result['steps'][-1]['element_results'], result['element_results'])
        saved = deepcopy(result['steps'][0]['element_results'])
        result['element_results'][0]['integration_points'][0]['stress'][0] = 123.
        self.assertEqual(result['steps'][0]['element_results'], saved)


if __name__ == '__main__':
    unittest.main()
