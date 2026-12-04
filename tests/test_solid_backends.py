"""Scratch Stage B checks; optional adapters are explicitly mocked."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import sys
import os
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
from unittest.mock import patch

import numpy as np
from scipy.sparse import csc_matrix, diags

ROOT = Path(__file__).resolve().parents[1]
from core.solver.solid_elements import linear_backends as backend


def matrix():
    return csc_matrix(np.array([[12.,2.,0.,1.], [2.,8.,1.,0.],
                              [0.,1.,10.,3.], [1.,0.,3.,11.]]))


class SuperLUTests(unittest.TestCase):
    def test_multi_rhs_matches_dense(self):
        selected = backend.SuperLUBackend()
        selected.numeric_factorization(matrix())
        rhs = np.arange(8., dtype=float).reshape(4,2)
        np.testing.assert_allclose(selected.solve(rhs), np.linalg.solve(matrix().toarray(), rhs), rtol=1e-12, atol=1e-14)
        self.assertEqual(selected.counters['factorizations'], 1)
        self.assertFalse(selected.capabilities.symbolic_analysis_reuse)

    def test_ordering_only_is_cached_and_numerical_values_refresh(self):
        selected = backend.SuperLUBackend(cached_ordering=True)
        n = 20
        a = diags([np.ones(n-5), np.ones(n-1), np.arange(n)+10., np.ones(n-1), np.ones(n-5)],
                  [-5,-1,0,1,5], shape=(n,n)).tocsc()
        rhs = np.arange(n, dtype=float)
        selected.numeric_factorization(a)
        np.testing.assert_allclose(selected.solve(rhs), np.linalg.solve(a.toarray(), rhs), rtol=1e-12, atol=1e-14)
        a.data *= 1.5
        selected.numeric_factorization(a)
        np.testing.assert_allclose(selected.solve(rhs), np.linalg.solve(a.toarray(), rhs), rtol=1e-12, atol=1e-14)
        self.assertEqual(selected.counters['pattern_changes'], 1)
        self.assertEqual(selected.counters['symbolic_analyses'], 2)
        self.assertEqual(selected.counters['factorizations'], 2)
        self.assertFalse(selected.capabilities.symbolic_analysis_reuse)

    def test_structure_boundary_changes_invalidate_caches(self):
        selected = backend.SuperLUBackend(cached_ordering=True)
        a = matrix()
        selected.numeric_factorization(a, ('free-mask', 'boundary-a'))
        selected.numeric_factorization(a*1.2, ('free-mask', 'boundary-a'))
        self.assertEqual(selected.counters['cache_invalidations'], 0)
        changed = a.toarray(); changed[0,2] = changed[2,0] = .1
        selected.numeric_factorization(csc_matrix(changed), ('free-mask', 'boundary-a'))
        selected.numeric_factorization(csc_matrix(changed), ('new-free-mask', 'boundary-b'))
        self.assertEqual(selected.counters['cache_invalidations'], 2)

    def test_invalid_matrix_and_rhs_are_rejected(self):
        selected = backend.SuperLUBackend()
        with self.assertRaises(ValueError): selected.numeric_factorization(csc_matrix(np.ones((2,3))))
        selected.numeric_factorization(matrix())
        for rhs in (np.ones(3), np.ones((4,1,1)), [0.,np.nan,1.,2.]):
            with self.subTest(rhs=rhs), self.assertRaises(ValueError): selected.solve(rhs)


class OptionalAdapterTests(unittest.TestCase):
    def cholmod(self):
        counts = {'analysis': 0, 'numeric': 0, 'solve': 0}
        class Factor:
            def cholesky_inplace(self, a):
                np.linalg.cholesky(a.toarray())
                counts['numeric'] += 1
                self.a = a.toarray()
            def solve_A(self, rhs):
                counts['solve'] += 1
                return np.linalg.solve(self.a, rhs)
        def analyze(a):
            counts['analysis'] += 1
            return Factor()
        return SimpleNamespace(analyze=analyze), counts

    def test_cholmod_reuses_actual_symbolic_factor_for_same_pattern(self):
        module, counts = self.cholmod()
        selected = backend.CholmodBackend(importer=lambda name: module)
        selected.numeric_factorization(matrix(), 'bc')
        selected.numeric_factorization(matrix()*1.1, 'bc')
        rhs = np.arange(8.).reshape(4,2)
        np.testing.assert_allclose(selected.solve(rhs), np.linalg.solve((matrix()*1.1).toarray(), rhs), rtol=1e-12)
        self.assertEqual(counts, {'analysis': 1, 'numeric': 2, 'solve': 1})
        selected.numeric_factorization(matrix(), 'changed-bc')
        self.assertEqual(counts['analysis'], 2)
        self.assertTrue(selected.capabilities.symbolic_analysis_reuse)

    def test_cholmod_indefinite_and_asymmetric_fallback(self):
        for a in (csc_matrix(np.diag([1.,-1.])), csc_matrix([[2.,1.],[0.,2.]])):
            module, counts = self.cholmod()
            messages = []
            selected = backend.FallbackBackend(backend.CholmodBackend(messages.append, lambda name: module))
            selected.numeric_factorization(a)
            np.testing.assert_allclose(selected.solve([1.,2.]), np.linalg.solve(a.toarray(), [1.,2.]), rtol=1e-12)
            self.assertEqual(selected.counters['direct_fallbacks'], 1)
            self.assertTrue(any('fallback' in message for message in messages))

    def test_pypardiso_uses_public_combined_factorization_and_cleanup(self):
        calls = []
        class Adapter:
            def factorize(self, a): calls.append('factorize')
            def solve(self, a, rhs):
                calls.append('solve')
                return np.linalg.solve(a.toarray(), rhs)
            def free_memory(self, everything=True): calls.append(('cleanup', everything))
        selected = backend.PardisoBackend(importer=lambda name: SimpleNamespace(PyPardisoSolver=Adapter))
        selected.numeric_factorization(matrix())
        rhs = np.arange(8.).reshape(4,2)
        np.testing.assert_allclose(selected.solve(rhs), np.linalg.solve(matrix().toarray(), rhs), rtol=1e-12)
        selected.cleanup()
        self.assertIn('factorize', calls)
        self.assertEqual(calls[-1], ('cleanup', True))
        self.assertFalse(selected.capabilities.symbolic_analysis_reuse)

    def test_adapter_solve_failure_or_false_answer_uses_same_matrix_directly(self):
        class FalseAnswer(backend.LinearBackend):
            name = 'mock-pardiso'
            def numeric_factorization(self, a, boundary_key=None): self.matrix = a
            def solve(self, rhs): return np.zeros_like(rhs)
        selected = backend.FallbackBackend(FalseAnswer())
        selected.numeric_factorization(matrix())
        rhs = np.arange(4.)+1.
        np.testing.assert_allclose(selected.solve(rhs), np.linalg.solve(matrix().toarray(), rhs), rtol=1e-12)
        self.assertEqual(selected.counters['direct_fallbacks'], 1)


class KrylovTests(unittest.TestCase):
    def test_all_methods_multi_rhs_agree_and_check_residual(self):
        rhs = np.arange(8.).reshape(4,2)+1.
        for method in ('cg','minres','gmres'):
            selected = backend.KrylovBackend(method)
            selected.numeric_factorization(matrix())
            answer = selected.solve(rhs)
            np.testing.assert_allclose(answer, np.linalg.solve(matrix().toarray(), rhs), rtol=1e-10, atol=1e-12)
            self.assertLess(np.linalg.norm(matrix() @ answer-rhs)/np.linalg.norm(rhs), 1e-11)

    def test_cg_does_not_use_indefinite_tangent(self):
        a = csc_matrix([[1.,0.],[0.,-2.]])
        messages = []
        selected = backend.KrylovBackend('cg', log=messages.append)
        selected.numeric_factorization(a)
        np.testing.assert_allclose(selected.solve([1.,1.]), [1.,-.5])
        self.assertEqual(selected.counters['direct_fallbacks'], 1)
        self.assertTrue(any('not verified SPD' in message for message in messages))
        self.assertEqual(selected.metadata()['effective_backend'],'scipy')
        self.assertEqual(selected.metadata()['counters']['iterative_solves'],0)

    def test_minres_solves_symmetric_indefinite_tangent_with_spd_jacobi(self):
        a = csc_matrix([[1.,.3],[.3,-2.]])
        selected = backend.KrylovBackend('minres')
        selected.numeric_factorization(a)
        rhs=np.array([1.,2.])
        answer=selected.solve(rhs)
        np.testing.assert_allclose(answer,np.linalg.solve(a.toarray(),rhs),rtol=1e-11,atol=1e-13)
        self.assertLessEqual(np.linalg.norm(a @ answer-rhs)/np.linalg.norm(rhs),1e-11)
        self.assertEqual(selected.counters['direct_fallbacks'],0)
        self.assertEqual(selected.counters['successful_iterative_solves'],1)
        self.assertEqual(selected.metadata()['effective_backend'],'minres')

    def test_minres_rejects_nonsymmetric_tangent_and_uses_direct_fallback(self):
        a=csc_matrix([[1.,.3],[.1,-2.]])
        selected=backend.KrylovBackend('minres')
        selected.numeric_factorization(a)
        rhs=np.array([1.,2.])
        np.testing.assert_allclose(selected.solve(rhs),np.linalg.solve(a.toarray(),rhs),rtol=1e-12)
        self.assertEqual(selected.counters['iterative_solves'],0)
        self.assertEqual(selected.counters['direct_fallbacks'],1)

    def test_default_iteration_limits_are_bounded_and_reported(self):
        for method,limit in (('cg',500),('minres',500),('gmres',20)):
            selected=backend.KrylovBackend(method)
            self.assertEqual(selected.metadata()['iteration_limit'],limit)
        self.assertEqual(backend.KrylovBackend('gmres').metadata()['restart'],30)
        for value in (0,1.0,True):
            with self.assertRaises(ValueError): backend.KrylovBackend('gmres',max_iterations=value)

    def test_true_residual_rejects_falsely_successful_iteration(self):
        selected = backend.KrylovBackend('gmres')
        selected.numeric_factorization(matrix())
        with patch.object(backend, 'gmres', return_value=(np.zeros(4), 0)):
            rhs = np.arange(4.)+1.
            np.testing.assert_allclose(selected.solve(rhs), np.linalg.solve(matrix().toarray(), rhs), rtol=1e-12)
        self.assertEqual(selected.counters['direct_fallbacks'], 1)
        self.assertEqual(selected.metadata()['effective_backend'],'scipy')

    def test_optional_pyamg_import_failure_uses_ilu(self):
        messages = []
        def missing(name): raise ImportError('mock optional pyamg absent')
        selected = backend.KrylovBackend('gmres', log=messages.append, use_pyamg=True, importer=missing)
        selected.numeric_factorization(matrix())
        self.assertIsNotNone(selected._preconditioner)
        self.assertEqual(selected.counters['direct_fallbacks'], 0)
        self.assertTrue(any('using ILU' in message for message in messages))


class SelectionTests(unittest.TestCase):
    def test_auto_never_confuses_import_with_real_beam_validation(self):
        messages = []
        def forbidden_import(name): raise AssertionError('unvalidated optional adapter must not be imported')
        selected = backend.select_backend('auto', log=messages.append, importer=forbidden_import)
        self.assertEqual(selected.name, 'scipy')
        self.assertEqual(sum('no passing complete real-beam' in message for message in messages), 2)
        self.assertEqual(selected.metadata()['selection_events'], messages)

    def test_missing_optional_dependencies_fall_back_in_explicit_validation_mode(self):
        def missing(name): raise ImportError(f'mock absent {name}')
        for method in ('pardiso','cholmod'):
            messages = []
            selected = backend.select_backend(method, log=messages.append, validation_mode=True, importer=missing)
            self.assertEqual(selected.name, 'scipy')
            self.assertTrue(any('unavailable' in message for message in messages))

    def test_registry_rejects_incomplete_mismatching_and_failed_gate(self):
        registry = backend.BackendValidationRegistry()
        args = dict(source_sha256='source', mesh_sha256='mesh', real_beam=True, complete=True, effective_backend='gmres')
        for actual, expected, options in (([1.],[1.], args | {'complete': False}),
                    ([1.],[1.], args | {'real_beam': False}), ([1.0001],[1.],args), ([1.,2.],[1.],args)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                registry.record('gmres', actual, expected, **options)
        registry.record('gmres', [1.],[1.], **args)
        self.assertTrue(registry.validated('gmres','source','mesh'))
        self.assertFalse(registry.validated('gmres','source','different mesh'))
        with self.assertRaises(ValueError):
            registry.record('gmres',[1.],[1.],**(args | {'effective_backend':'scipy'}))

    def test_registry_invalidates_adapter_version_and_auto_prefers_valid_pardiso(self):
        class Adapter:
            def free_memory(self, everything=True): pass
        module = SimpleNamespace(__version__='mock-one', PyPardisoSolver=Adapter)
        registry = backend.BackendValidationRegistry(importer=lambda name: module)
        registry.record('pardiso',[1.],[1.],source_sha256='s',mesh_sha256='m',real_beam=True,complete=True,effective_backend='pardiso')
        selected = backend.select_backend('auto', registry=registry, source_sha256='s', mesh_sha256='m',
                                          importer=lambda name: module)
        self.assertEqual(selected.name,'pardiso')
        module.__version__ = 'mock-two'
        self.assertFalse(registry.validated('pardiso','s','m'))


class BackendFinalizerTests(unittest.TestCase):
    def test_cleanup_failure_exports_accepted_states_and_incomplete_profile(self):
        from core.solver.solid_elements.solid_main_engine import run_solid_analysis
        from core.solver.solid_elements.solid_run_settings import SolidRunSettings
        from core.solver.solid_elements.solid_result_io import load_result
        from test_solid_displacement_control import condensed_dm
        from test_solid_nonlinear import strict_options
        dm,_=condensed_dm()
        load=np.zeros(dm.total_dofs); load[3]=.1
        dm.build_load_vector=lambda:load.copy()
        class CleanupFailure(backend.SuperLUBackend):
            def cleanup(self):
                if self.counters['solves']:
                    raise RuntimeError('deliberate backend cleanup failure')
                return super().cleanup()
        selected=CleanupFailure()
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder, patch.object(backend,'select_backend',return_value=selected):
            destination=Path(folder)/'incomplete.json'
            success,returned,records,displacement=run_solid_analysis('untouched.mf',existing_dm=dm,
                nonlinear=True,nonlinear_options=strict_options(store_history=False),load_factors=[.5,1.],
                use_case_controls=False,settings=SolidRunSettings(backend='scipy',profile=True),
                result_path=destination,progress_callback=lambda *args:None)
            self.assertFalse(success); self.assertIs(returned,dm)
            self.assertEqual(records,[]); self.assertIsNone(displacement)
            self.assertFalse(dm.solid_result.converged)
            self.assertEqual(dm.solid_result.completion,'incomplete')
            self.assertEqual(len(dm.solid_result.steps),2)
            self.assertTrue(all('element_results' in step for step in dm.solid_result.steps))
            self.assertEqual(dm.solid_result.path_factor,1.)
            self.assertIn('deliberate backend cleanup failure',dm.solid_error)
            self.assertTrue(destination.with_suffix('.prof').stat().st_size)
            self.assertTrue(destination.with_suffix('.profile.txt').stat().st_size)
            saved=load_result(destination)
            self.assertEqual(saved['schema']['version'],1)
            self.assertEqual(saved['status'],'FAILED')
            self.assertEqual(saved['completion'],'incomplete')
            metadata=saved['convergence']['metadata']
            self.assertEqual(metadata['termination_reason'],'backend_error')
            self.assertGreater(metadata['linear_backend']['counters']['solves'],0)
            self.assertEqual(metadata['backend'],'scipy')


class ThreadTests(unittest.TestCase):
    def test_thread_choices_require_integer_counts(self):
        from core.solver.solid_elements.solid_run_settings import SolidRunSettings
        for choice in (1.0,True,'1',None):
            with self.subTest(choice=choice):
                with self.assertRaises(ValueError): SolidRunSettings(cpu_threads=choice)
                with self.assertRaises(ValueError):
                    with backend.solid_thread_limits(choice): pass

    def test_auto_does_not_import_or_change_limits(self):
        def forbidden(name): raise AssertionError('Auto must not change current pools')
        with backend.solid_thread_limits('auto', importer=forbidden) as state:
            self.assertEqual({key:state[key] for key in ('requested','limit','applied')}, {'requested':'auto','limit':None,'applied':False})
            self.assertIsInstance(state['pools'],list)

    def test_scoped_explicit_limits_restore_even_after_error(self):
        state = {'limit': 8}
        @contextmanager
        def limits(limits):
            previous = state['limit']; state['limit'] = limits
            try: yield
            finally: state['limit'] = previous
        module = SimpleNamespace(threadpool_limits=limits,
                                 threadpool_info=lambda: [{'num_threads': state['limit']}])
        for choice in (1,2,4,'all'):
            with self.subTest(choice=choice), self.assertRaises(RuntimeError):
                with backend.solid_thread_limits(choice, importer=lambda name: module) as result:
                    self.assertTrue(result['applied'])
                    self.assertEqual(result['limit'], state['limit'])
                    raise RuntimeError('mock run failed')
            self.assertEqual(state['limit'],8)

    def test_missing_optional_threadpoolctl_fallback(self):
        def missing(name): raise ImportError('mock threadpoolctl absent')
        messages = []
        with backend.solid_thread_limits(2, log=messages.append, importer=missing, native_finder=lambda:[]) as state:
            self.assertFalse(state['applied'])
        self.assertTrue(any('unavailable' in message for message in messages))

    def test_native_fallback_restores_both_mock_pools_after_run_error(self):
        state=[8,6]
        providers=[]
        for index in range(2):
            providers.append(backend.OpenBLASProvider(f'mock-{index}','mock symbols',object(),
                lambda index=index:state[index], lambda count,index=index:state.__setitem__(index,count)))
        def missing(name): raise ImportError('mock threadpoolctl absent')
        messages=[]
        with self.assertRaises(RuntimeError):
            with backend.solid_thread_limits(2,log=messages.append,importer=missing,
                    native_finder=lambda:providers) as details:
                self.assertEqual(state,[2,2])
                self.assertEqual(details['controller'],'native_openblas')
                self.assertEqual([pool['previous_threads'] for pool in details['pools']],[8,6])
                raise RuntimeError('mock run failed')
        self.assertEqual(state,[8,6])
        self.assertTrue(any('other thread pools unchanged' in message for message in messages))

    def test_native_partial_initialization_failure_restores_every_mutated_pool(self):
        state=[8,6]
        def second(count):
            state[1]=count
            if count==2: raise RuntimeError('setter failed after partial mutation')
        providers=[backend.OpenBLASProvider('first','mock',object(),lambda:state[0],
                    lambda count:state.__setitem__(0,count)),
                   backend.OpenBLASProvider('second','mock',object(),lambda:state[1],second)]
        with self.assertRaises(RuntimeError):
            backend.NativeOpenBLASLimits(2,lambda:providers).__enter__()
        self.assertEqual(state,[8,6])

    def test_native_restoration_failure_is_reported_and_not_described_as_unchanged(self):
        state=[8]
        def setter(count):
            if count==8: raise RuntimeError('mock restoration refused')
            state[0]=count
        provider=backend.OpenBLASProvider('mock','symbols',object(),lambda:state[0],setter)
        def missing(name): raise ImportError('mock absent')
        messages=[]
        with self.assertRaises(backend.OpenBLASRestorationError):
            with backend.solid_thread_limits(2,log=messages.append,importer=missing,
                    native_finder=lambda:[provider]):
                pass
        self.assertFalse(any('existing limits unchanged' in message for message in messages))

    def test_real_native_counts_numerical_invariance_and_exact_exception_restore(self):
        providers=backend.native_openblas_providers()
        if not providers:
            self.skipTest('Native Windows OpenBLAS providers unavailable')
        self.assertGreaterEqual(len(providers),2)
        previous=[provider.get_threads() for provider in providers]
        rng=np.random.default_rng(674)
        left=rng.normal(size=(128,128)); right=rng.normal(size=(128,128))
        expected=left @ right
        def missing(name): raise ImportError('test forced native controller')
        for choice in (1,2,4,'all'):
            with self.subTest(choice=choice), self.assertRaises(RuntimeError):
                with backend.solid_thread_limits(choice,importer=missing,native_finder=lambda:providers) as details:
                    self.assertTrue(details['applied'])
                    self.assertEqual(details['controller'],'native_openblas')
                    if choice!='all':
                        self.assertEqual([provider.get_threads() for provider in providers],[choice]*len(providers))
                    else:
                        self.assertTrue(all(1<=provider.get_threads()<=max(os.cpu_count() or 1,1) for provider in providers))
                    np.testing.assert_allclose(left @ right,expected,rtol=1e-10,atol=1e-12)
                    raise RuntimeError('test exact restoration after incomplete run')
            self.assertEqual([provider.get_threads() for provider in providers],previous)

    def test_real_native_threads_preserve_tet10_full_run_and_iteration_history(self):
        providers=backend.native_openblas_providers()
        if not providers:
            self.skipTest('Native Windows OpenBLAS providers unavailable')
        sys.path.insert(0,str(ROOT/'tests'))
        from solid_performance_support import short_run
        baseline_solver,baseline=short_run(False)
        previous=[provider.get_threads() for provider in providers]
        def missing(name): raise ImportError('test forced native controller')
        for choice in (1,2,4,'all'):
            with self.subTest(choice=choice):
                with backend.solid_thread_limits(choice,importer=missing,native_finder=lambda:providers):
                    solver,result=short_run(False)
                np.testing.assert_allclose(result.displacements,baseline.displacements,rtol=1e-9,atol=0.)
                np.testing.assert_allclose(result.reactions,baseline.reactions,rtol=1e-9,atol=0.)
                self.assertAlmostEqual(result.load_factor/baseline.load_factor,1.,places=9)
                self.assertEqual([step['iterations'] for step in result.steps],[step['iterations'] for step in baseline.steps])
                self.assertEqual([step['path_factor'] for step in result.steps],[step['path_factor'] for step in baseline.steps])
                self.assertEqual([step['residual_history'] for step in result.steps],[step['residual_history'] for step in baseline.steps])
                self.assertEqual(solver.failed_attempts,baseline_solver.failed_attempts)
                self.assertEqual([provider.get_threads() for provider in providers],previous)


if __name__ == '__main__':
    unittest.main(verbosity=2)
