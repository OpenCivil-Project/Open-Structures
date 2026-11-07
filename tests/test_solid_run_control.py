"""Dependency-free observer/control/profile checks for solid runs."""

import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core.solver.solid_elements.solid_run_control import SolidRunControl, SolidRunStopped, measure
from core.solver.solid_elements.solid_run_settings import SolidRunSettings


class SolidRunControlTests(unittest.TestCase):
    def test_every_line_has_timestamp_elapsed_and_percent(self):
        emitted = []
        control = SolidRunControl(lambda message, percent: emitted.append((message, percent)))
        control.log('first\nsecond', 27)
        self.assertEqual(len(emitted), 2)
        for line, percent in emitted:
            self.assertRegex(line, r'^\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\] \[\+\d+\.\d{3}s\] ')
            self.assertEqual(percent, 27)

    def test_receiver_error_does_not_raise(self):
        control = SolidRunControl(lambda *args: (_ for _ in ()).throw(RuntimeError('closed')))
        control.log('test')

    def test_stop_wakes_pause_at_boundary(self):
        paused = threading.Event()
        stopped = threading.Event()
        control = SolidRunControl(lambda message, percent: paused.set() if 'paused' in message else None)
        control.request_pause()
        def worker():
            try:
                control.checkpoint()
            except SolidRunStopped:
                stopped.set()
        thread = threading.Thread(target=worker)
        thread.start()
        self.assertTrue(paused.wait(2))
        self.assertTrue(control.paused)
        control.request_stop()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(stopped.is_set())
        self.assertEqual(control.termination_reason, 'stopped')

    def test_resume_releases_pause_without_stop(self):
        paused = threading.Event()
        completed = threading.Event()
        control = SolidRunControl(lambda message, percent: paused.set() if 'paused' in message else None)
        control.request_pause()
        thread = threading.Thread(target=lambda: (control.checkpoint(), completed.set()))
        thread.start()
        self.assertTrue(paused.wait(2))
        control.resume()
        thread.join(2)
        self.assertTrue(completed.is_set())
        self.assertFalse(control.stop_requested)

    def test_nested_buckets_are_exclusive(self):
        control = SolidRunControl()
        with patch('core.solver.solid_elements.solid_run_control.time.perf_counter', side_effect=[1., 2., 4., 7.]):
            with control.activate(), measure('element_bar_mechanics'):
                with measure('material_integration'):
                    pass
        self.assertEqual(control.timings['material_integration'], 2.)
        self.assertEqual(control.timings['element_bar_mechanics'], 4.)
        self.assertEqual(sum(control.timings.values()), 6.)

    def test_profile_exports_on_incomplete_run(self):
        control = SolidRunControl()
        control.start_profile()
        sum(range(100))
        control.termination_reason = 'stopped'
        with tempfile.TemporaryDirectory() as folder:
            paths = control.finish_profile(Path(folder)/'partial.json')
            self.assertEqual(len(paths), 2)
            self.assertTrue(all(Path(path).stat().st_size > 0 for path in paths))
            self.assertIn('Sorted by cumulative', Path(paths[1]).read_text(encoding='utf-8'))

    def test_settings_validate_before_solver_setup(self):
        for options in ({'steps': 0}, {'max_iterations': True}, {'minimum_step': 2},
                        {'target_displacement': float('nan')}, {'quadrature': 'one'},
                        {'target_iterations': 0}, {'profile': 1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                SolidRunSettings(**options)
        self.assertIsNone(SolidRunSettings().steps)


if __name__ == '__main__':
    unittest.main()
