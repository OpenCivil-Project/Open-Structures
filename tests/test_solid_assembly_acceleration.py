from pathlib import Path
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import patch
import os
import pstats
import sys
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
import numpy as np

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'tests'))
from core.solver.solid_elements import assembly_acceleration as candidate
from core.solver.solid_elements.solid_run_control import SolidRunControl as ParallelSolidRunControl
from solid_performance_support import assembly_case, short_run_solver
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.linear_backends import solid_thread_limits
from core.solver.solid_elements.batch_assembler import BatchedSolidEvaluator
from core.solver.solid_elements.solid_run_control import _active_control

class SolidAssemblyAccelerationTests(unittest.TestCase):
    def assert_assembly_equal(self, expected, actual):
        for field in ('element_stiffness', 'element_force', 'bar_stiffness', 'bar_force'):
            np.testing.assert_array_equal(getattr(expected, field), getattr(actual, field))
        for first, second in zip(expected.responses+expected.bar_responses,
                                 actual.responses+actual.bar_responses):
            self.assertEqual(first.trial_states, second.trial_states)

    def test_ordered_threads_all_formulations_quadratures_and_histories(self):
        with solid_thread_limits(1):
            for quadrature in ('four', 'keast14'):
                for curved in (False, True):
                    for geometric in (False, True):
                        for damaged in (False, True):
                            solver, u = assembly_case(curved, geometric, damaged, quadrature)
                            expected = BatchedSolidEvaluator(solver, chunk_size=3).evaluate(u)
                            for workers in (2, 4):
                                actual = candidate.ThreadedBatchedSolidEvaluator(solver, chunk_size=3, workers=workers).evaluate(u)
                                self.assert_assembly_equal(expected, actual)

    def test_optional_jit_all_formulations_quadratures_and_histories(self):
        try:
            from core.solver.solid_elements import assembly_kernels
        except ImportError:
            self.skipTest('Optional numba is unavailable; mocked fallback is tested separately')
        with solid_thread_limits(1):
            for quadrature in ('four', 'keast14'):
                for curved in (False, True):
                    for geometric in (False, True):
                        for damaged in (False, True):
                            solver, u = assembly_case(curved, geometric, damaged, quadrature)
                            expected = BatchedSolidEvaluator(solver, chunk_size=3).evaluate(u)
                            for evaluator in (candidate.JITBatchedSolidEvaluator(solver, assembly_kernels, chunk_size=3),
                                    candidate.JITThreadedBatchedSolidEvaluator(solver, assembly_kernels, chunk_size=3, workers=2)):
                                actual = evaluator.evaluate(u)
                                self.assert_assembly_equal(expected, actual)
                                self.assertIsNone(evaluator._numba_failure,
                                                  'Installed optional JIT kernels must execute for this gate')

    def test_complete_short_runs_keep_iteration_rejection_and_history_traces(self):
        with solid_thread_limits(1):
            baseline, reference, vector = short_run_solver(False)
            expected = baseline.solve_displacement_control(reference, vector, 2e-5, load_factors=[.2, .6, 1.])
            for workers, use_numba in ((2, False), (4, False), (1, True), (2, True)):
                solver, reference, vector = short_run_solver(False)
                candidate.configure_assembly(solver, SolidRunSettings(assembly_workers=workers, use_numba=use_numba))
                actual = solver.solve_displacement_control(reference, vector, 2e-5, load_factors=[.2, .6, 1.])
                for field in ('displacements', 'reactions', 'load_factor'):
                    np.testing.assert_array_equal(getattr(expected, field), getattr(actual, field))
                self.assertEqual(expected.steps, actual.steps)
                self.assertEqual(baseline.failed_attempts, solver.failed_attempts)

    @unittest.skipUnless(os.environ.get('OPENCIVIL_SOLID_REAL_PERFORMANCE_ORACLE') == '1',
                         'Enable frozen real-beam full-run agreement gate explicitly')
    def test_real_beam_full_runs_keep_complete_results_and_traces(self):
        from solid_performance_real_support import load_real_mesh, make_real_solver
        dm, setup, arrays = load_real_mesh()
        with solid_thread_limits(1):
            baseline = make_real_solver(dm, setup)
            expected = baseline.solve_displacement_control(arrays['reference_load'], arrays['control_vector'],
                setup['target_displacement'], load_factors=setup['load_factors'], control_tolerance=setup['control_tolerance'])
            self.assertTrue(expected.converged)
            for workers, use_numba in ((2, False), (4, False), (1, True), (2, True)):
                solver = make_real_solver(dm, setup)
                candidate.configure_assembly(solver, SolidRunSettings(assembly_workers=workers, use_numba=use_numba))
                actual = solver.solve_displacement_control(arrays['reference_load'], arrays['control_vector'],
                    setup['target_displacement'], load_factors=setup['load_factors'], control_tolerance=setup['control_tolerance'])
                self.assertTrue(actual.converged)
                for field in ('displacements', 'reactions', 'load_factor'):
                    np.testing.assert_array_equal(getattr(expected, field), getattr(actual, field))
                self.assertEqual(expected.steps, actual.steps)
                self.assertEqual(baseline.failed_attempts, solver.failed_attempts)

    def test_settings_reject_invalid_worker_and_jit_choices(self):
        for arguments in ({'assembly_workers': 0}, {'assembly_workers': True},
                          {'assembly_workers': 2.0}, {'use_numba': 1}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                SolidRunSettings(**arguments)

    @unittest.skipUnless(os.environ.get('OPENCIVIL_SOLID_REAL_PERFORMANCE_ORACLE') == '1',
                         'Enable frozen real-beam CPU-thread agreement gate explicitly')
    def test_real_beam_cpu_threads_preserve_results_and_complete_traces(self):
        from solid_performance_real_support import load_real_mesh, make_real_solver
        dm, setup, arrays = load_real_mesh()
        with solid_thread_limits(1):
            baseline = make_real_solver(dm, setup)
            expected = baseline.solve_displacement_control(arrays['reference_load'], arrays['control_vector'],
                setup['target_displacement'], load_factors=setup['load_factors'], control_tolerance=setup['control_tolerance'])
        for threads in (2, 4, 'all'):
            with self.subTest(threads=threads), solid_thread_limits(threads):
                solver = make_real_solver(dm, setup)
                actual = solver.solve_displacement_control(arrays['reference_load'], arrays['control_vector'],
                    setup['target_displacement'], load_factors=setup['load_factors'], control_tolerance=setup['control_tolerance'])
                self.assertTrue(actual.converged)
                for field in ('displacements', 'reactions', 'load_factor'):
                    np.testing.assert_array_equal(getattr(expected, field), getattr(actual, field))
                self.assertEqual(expected.steps, actual.steps)
                self.assertEqual(baseline.failed_attempts, solver.failed_attempts)
    def test_legacy_selects_original_serial_evaluator(self):
        solver, u = assembly_case(True, True, True)
        candidate.configure_assembly(solver, SimpleNamespace(assembly_workers=1, use_numba=False))
        self.assertIs(type(solver._batch_evaluator), BatchedSolidEvaluator)
        expected = solver.assemble(u)
        candidate.configure_assembly(solver, SimpleNamespace(assembly_workers=2, use_numba=False))
        actual = solver.assemble(u)
        np.testing.assert_array_equal(actual[0].data, expected[0].data)
        np.testing.assert_array_equal(actual[1], expected[1])

    def test_immutable_jobs_context_and_local_observation(self):
        solver, u = assembly_case(True, True, True)
        marker = ContextVar('private_c_attempt_marker', default=None)
        token = marker.set('fixed attempt increment')
        main = ParallelSolidRunControl(callback=lambda *args: None)
        class Checked(candidate.ThreadedBatchedSolidEvaluator):
            def _execute(self, job):
                self.assertions(job)
                return super()._execute(job)
            def assertions(self, job):
                if marker.get() != 'fixed attempt increment':
                    raise AssertionError('Attempt context did not propagate')
                if any(value.flags.writeable for value in tuple(job.data.values())+tuple(job.old.values())):
                    raise AssertionError('Job arrays are mutable')
                if job.u.flags.writeable:
                    raise AssertionError('Job displacement is mutable')
        solver._batch_evaluator = Checked(solver, chunk_size=2, workers=2)
        try:
            with main.activate():
                solver.assemble(u)
        finally:
            marker.reset(token)
        self.assertEqual(solver._batch_evaluator.scalar_fallbacks, 0)
        self.assertGreater(main.timings['material_integration'], 0)
        self.assertLessEqual(sum(main.timings.values()), main.elapsed)

    def test_worker_failure_replays_original_scalar_order(self):
        solver, u = assembly_case(False, True, False)
        expected = solver.assemble(u)
        class Broken(candidate.ThreadedBatchedSolidEvaluator):
            @staticmethod
            def _elements(*args):
                raise ValueError('private worker failure')
        observer = ParallelSolidRunControl(callback=lambda *args: None)
        solver._batch_evaluator = Broken(solver, chunk_size=2, workers=2)
        with observer.activate():
            actual = solver.assemble(u)
        self.assertEqual(solver._batch_evaluator.scalar_fallbacks, 1)
        self.assertEqual(observer.counters['accelerated_scalar_replays'], 1)
        self.assertLess(np.linalg.norm(actual[0].data-expected[0].data)/np.linalg.norm(expected[0].data), 1e-10)

    def test_optional_numba_fallback_is_effective_metadata_and_logged(self):
        logs = []
        observer = ParallelSolidRunControl(callback=lambda text, percent: logs.append(text))
        solver, u = assembly_case(False, False, False)
        with patch.object(candidate, 'import_module', side_effect=ImportError('mock unavailable')):
            metadata = candidate.configure_assembly(solver, SimpleNamespace(assembly_workers=2, use_numba=True), observer)
        self.assertTrue(metadata['requested_numba'])
        self.assertFalse(metadata['effective_numba'])
        self.assertTrue(any('Numba assembly unavailable' in text for text in logs))
        self.assertIs(type(solver._batch_evaluator), candidate.ThreadedBatchedSolidEvaluator)

    def test_numba_arithmetic_failure_uses_numpy_not_scalar_replay(self):
        for workers, geometric in ((1, True), (2, True), (1, False), (2, False)):
            with self.subTest(workers=workers, geometric=geometric):
                solver, u = assembly_case(curved=True, geometric=geometric, damaged=True)
                expected = solver.assemble(u)
                def broken(*args):
                    raise RuntimeError('mock JIT compilation failure')
                kernels = SimpleNamespace(green_matrices=broken, bar_accumulation=broken)
                logs = []
                observer = ParallelSolidRunControl(callback=lambda text, percent: logs.append(text))
                with patch.object(candidate, 'import_module', return_value=kernels):
                    candidate.configure_assembly(solver, SimpleNamespace(assembly_workers=workers, use_numba=True), observer)
                with observer.activate():
                    actual = solver.assemble(u)
                np.testing.assert_array_equal(actual[0].data, expected[0].data)
                np.testing.assert_array_equal(actual[1], expected[1])
                self.assertEqual(solver._batch_evaluator.scalar_fallbacks, 0)
                self.assertFalse(solver.solid_assembly_metadata['effective_numba'])
                self.assertEqual(sum('Numba arithmetic failed' in line for line in logs), 1)

    def test_worker_profiles_are_merged_without_retaining_every_task(self):
        solver, u = assembly_case(True, True, False)
        observer = ParallelSolidRunControl(callback=lambda *args: None)
        solver._batch_evaluator = candidate.ThreadedBatchedSolidEvaluator(solver, chunk_size=2, workers=2)
        observer.start_profile()
        with observer.activate():
            solver.assemble(u)
            if solver._batch_evaluator.scalar_fallbacks:
                solver._batch_evaluator._evaluate(u)
            initial = len(observer._parallel_profile_stats.stats) if observer._parallel_profile_stats is not None else 0
            solver.assemble(u)
        if observer.worker_profile_required:
            self.assertLessEqual(len(observer._parallel_profile_stats.stats), initial+10)
        else:
            self.assertIsNone(observer._parallel_profile_stats)
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as directory:
            paths = observer.finish_profile(Path(directory) / 'partial_results.json')
            self.assertTrue(all(Path(path).is_file() for path in paths))
            stats = pstats.Stats(paths[0])
            self.assertTrue(any(name == '_elements' for _, _, name in stats.stats))
            self.assertTrue('Worker profiles are aggregated' in Path(paths[1]).read_text()
                            or 'all Python threads' in Path(paths[1]).read_text())
        self.assertIsNone(observer._parallel_profile_stats)
        self.assertFalse(observer.profiling)

    def test_interval_union_counts_overlap_once(self):
        observer = ParallelSolidRunControl(callback=lambda *args: None)
        observer.record_parallel_material_intervals([(1., 3.), (2., 5.), (8., 9.)])
        self.assertEqual(observer.timings['material_integration'], 5.)
        self.assertEqual(observer.metadata()['parallel_material_task_seconds'], 6.)

if __name__ == '__main__':
    unittest.main(verbosity=2)
