import importlib.util
from pathlib import Path
import sys
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('acceptance_helpers', ROOT/'validation/solid_nonlinear/run_solid_acceptance.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
import numpy as np
from core.solver.solid_elements.result_snapshots import SnapshotStep, DeferredList
from core.solver.solid_elements.material_batch import MaterialPointData


class AcceptanceHistoryTests(unittest.TestCase):
    def test_neutral_uses_measured_cpu_default_and_preserves_legacy_choices(self):
        from core.solver.solid_elements.solid_run_presets import preset_settings
        expected = preset_settings('Legacy (exact)', target_displacement=-.01).metadata()
        actual = runner.neutral_settings().metadata()
        expected['cpu_threads'] = 1
        self.assertEqual(actual, expected)
        self.assertFalse(actual['use_numba'])
        self.assertIsNone(actual['geometric_nonlinearity'])

    def test_neutral_custom_cpu_does_not_adopt_other_recommendation_options(self):
        actual = runner.neutral_settings({'cpu_threads': 2, 'use_numba': True,
                                         'assembly_workers': 4, 'backend': 'scipy'})
        self.assertEqual(actual.cpu_threads, 2)
        self.assertFalse(actual.use_numba)
        self.assertEqual(actual.assembly_workers, 1)
        self.assertEqual(actual.backend, 'legacy')

    def test_native_payload_does_not_format_snapshots(self):
        u = DeferredList(np.arange(3.))
        step = SnapshotStep(displacements=u, load_factor=.5,
                            state=MaterialPointData({'damage': np.array([.1])}, {'energy': np.array([2.])}))
        arrays = dict(runner.numeric_payload(step))
        self.assertIsNone(u.value)
        np.testing.assert_array_equal(arrays['/displacements'], u.array)
        self.assertEqual(float(arrays['/state/state/damage'][0]), .1)

    def test_equivalence_is_per_leaf_and_finds_load_factor_difference(self):
        baseline = [SnapshotStep(displacements=DeferredList([1e9]), load_factor=1.)]
        changed = [SnapshotStep(displacements=DeferredList([1e9]), load_factor=1.+1e-5)]
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as name:
            directory = Path(name)
            keys = runner.write_history(directory, baseline)
            self.assertTrue(runner.compare_history(directory, keys, baseline)['gate'])
            checked = runner.compare_history(directory, keys, changed)
            self.assertFalse(checked['gate'])
            self.assertEqual(checked['worst_state_field'], [0, '/load_factor'])

    def test_history_fields_shapes_and_state_counts_are_required(self):
        baseline = [SnapshotStep(displacements=DeferredList([0., 0.]))]
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as name:
            directory = Path(name)
            keys = runner.write_history(directory, baseline)
            for changed in ([], [SnapshotStep(other=1.)], [SnapshotStep(displacements=DeferredList([0.]))]):
                self.assertFalse(runner.compare_history(directory, keys, changed)['gate'])

    def test_zero_reference_requires_absolute_bound(self):
        baseline = [SnapshotStep(value=0.)]
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as name:
            directory = Path(name)
            keys = runner.write_history(directory, baseline)
            self.assertTrue(runner.compare_history(directory, keys, [SnapshotStep(value=1e-10)])['gate'])
            self.assertFalse(runner.compare_history(directory, keys, [SnapshotStep(value=1e-8)])['gate'])

    def test_nonfinite_reference_cannot_pass(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as name:
            directory = Path(name)
            keys = runner.write_history(directory, [SnapshotStep(value=float('nan'))])
            self.assertFalse(runner.compare_history(directory, keys, [SnapshotStep(value=0.)])['gate'])

    def test_scalar_replay_material_histories_are_compared(self):
        from types import SimpleNamespace
        from core.solver.solid_elements.material_batch import BatchMaterialResponse
        def response(damage):
            record = SimpleNamespace(state={'damage': damage}, outputs={'energy': damage*30})
            return BatchMaterialResponse({}, {}, np.zeros((1, 6)), np.zeros((1, 6, 6)), [record])
        first = [SnapshotStep(material=response(.1))]
        changed = [SnapshotStep(material=response(.9))]
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as name:
            directory = Path(name)
            keys = runner.write_history(directory, first)
            self.assertEqual(len(keys[0]), 2)
            self.assertFalse(runner.compare_history(directory, keys, changed)['gate'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
