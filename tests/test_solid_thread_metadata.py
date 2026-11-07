"""Observe effective Auto thread pools without changing existing limits."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

ROOT=Path(__file__).resolve().parents[1]
from core.solver.solid_elements import linear_backends as backend


class AutoMetadataTests(unittest.TestCase):
    def provider(self,name,count):
        setter=Mock(side_effect=AssertionError('Auto called a thread setter'))
        return backend.OpenBLASProvider(name,'mock',object(),lambda:count,setter)

    def test_native_auto_reads_both_pools_without_importing_or_setting(self):
        providers=[self.provider('numpy',8),self.provider('scipy',6)]
        importer=Mock(side_effect=AssertionError('Auto imported a controller'))
        with patch.dict(sys.modules,{'threadpoolctl':None}):
            with backend.solid_thread_limits('auto',importer=importer,native_finder=lambda:providers) as state:
                self.assertEqual([x['num_threads'] for x in state['pools']],[8,6])
                self.assertFalse(state['applied']); self.assertIsNone(state['limit'])
                self.assertEqual(state['observation_source'],'loaded_native_openblas')
        importer.assert_not_called()
        for provider in providers: provider.set_threads.assert_not_called()

    def test_loaded_threadpoolctl_is_observed_without_limit_controller(self):
        controller=Mock(side_effect=AssertionError('Auto set threadpool limits'))
        module=SimpleNamespace(threadpool_info=lambda:[{'num_threads':4,'internal_api':'openblas'}],threadpool_limits=controller)
        finder=Mock(side_effect=AssertionError('Should prefer loaded pool observer'))
        with patch.dict(sys.modules,{'threadpoolctl':module}):
            with backend.solid_thread_limits('auto',native_finder=finder) as state:
                self.assertEqual(state['pools'][0]['num_threads'],4)
                self.assertEqual(state['observation_source'],'loaded_threadpoolctl')
        controller.assert_not_called(); finder.assert_not_called()

    def test_loaded_observer_failure_falls_back_without_changing_limits(self):
        module=SimpleNamespace(threadpool_info=Mock(side_effect=RuntimeError('observer failed')))
        provider=self.provider('numpy',4)
        with patch.dict(sys.modules,{'threadpoolctl':module}):
            with backend.solid_thread_limits('auto',native_finder=lambda:[provider]) as state:
                self.assertEqual(state['pools'][0]['num_threads'],4)
                self.assertTrue(state['observation_errors'])
                self.assertFalse(state['applied'])
        provider.set_threads.assert_not_called()

    def test_bad_getter_reports_limitation_and_keeps_other_pool(self):
        bad=self.provider('bad',1)
        bad.get_threads=Mock(side_effect=RuntimeError('bad getter'))
        good=self.provider('scipy',4)
        with patch.dict(sys.modules,{'threadpoolctl':None}):
            with backend.solid_thread_limits('auto',native_finder=lambda:[bad,good]) as state:
                self.assertEqual([x['num_threads'] for x in state['pools']],[4])
                self.assertIn('bad getter',state['observation_errors'][0])
        bad.set_threads.assert_not_called(); good.set_threads.assert_not_called()

    def test_actual_loaded_native_pool_counts_are_unchanged_by_auto(self):
        providers=backend.native_openblas_providers()
        if not providers:
            self.skipTest('Native OpenBLAS providers unavailable')
        before=[int(provider.get_threads()) for provider in providers]
        with patch.dict(sys.modules,{'threadpoolctl':None}):
            with backend.solid_thread_limits('auto',native_finder=lambda:providers) as state:
                self.assertEqual([x['num_threads'] for x in state['pools']],before)
        self.assertEqual([int(provider.get_threads()) for provider in providers],before)


if __name__=='__main__':
    unittest.main(verbosity=2)
