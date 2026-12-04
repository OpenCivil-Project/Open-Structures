"""Hex8 acceptance CLI logging and editable-model path protection."""
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('opencivil_hex8_acceptance',
    root / 'validation/solid_nonlinear/run_hex8_acceptance.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class Hex8AcceptanceRunnerTests(unittest.TestCase):
    def arguments(self, folder):
        return ['--model', str(folder/'editable.mf'), '--log', str(folder/'run.log'),
                '--output', str(folder/'summary.json')]

    def test_help_and_thread_choices_import_without_solver_dependencies(self):
        text = io.StringIO()
        with contextlib.redirect_stdout(text), self.assertRaises(SystemExit) as outcome:
            runner.parser().parse_args(['--help'])
        self.assertEqual(outcome.exception.code, 0)
        self.assertIn('Hex8', text.getvalue())
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            args = runner.parser().parse_args(self.arguments(Path(folder))+['--cpu-threads', 'auto'])
            self.assertEqual(args.cpu_threads, 'auto')

    def test_optional_criterion_defaults_to_none_and_records_explicit_choices(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            arguments = self.arguments(Path(folder))
            default = runner.parser().parse_args(arguments)
            self.assertIsNone(default.convergence_criterion)
            for criterion in ('legacy', 'force'):
                args = runner.parser().parse_args(arguments + ['--convergence-criterion', criterion])
                self.assertEqual(args.convergence_criterion, criterion)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                runner.parser().parse_args(arguments + ['--convergence-criterion', 'energy'])

    def test_explicit_force_changes_only_criterion_and_old_namespaces_are_compatible(self):
        # These settings feed both result metadata and SolidRunSettings.
        original = dict(preset='Custom Hex8 small-strain', element_type='Hex8 B-bar',
                        damage_viscosity=.001, geometric_nonlinearity=False,
                        quadrature='eight', cpu_threads=1)
        for namespace in (SimpleNamespace(), SimpleNamespace(convergence_criterion=None)):
            choices = dict(original)
            runner.apply_convergence_choice(choices, namespace)
            self.assertEqual(choices, original)
        choices = dict(original)
        runner.apply_convergence_choice(choices, SimpleNamespace(convergence_criterion='force'))
        self.assertEqual(choices, dict(original, convergence_criterion='force'))
        self.assertNotIn('relative_force_tolerance', choices)
        self.assertNotIn('absolute_force_tolerance', choices)
        self.assertNotIn('control_tolerance', choices)

    def test_summary_or_log_cannot_replace_editable_model(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            folder = Path(folder)
            source = folder/'editable.mf'
            source.write_text('original')
            for option in ('--log', '--output'):
                args = self.arguments(folder)
                args[args.index(option)+1] = str(source)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    runner.main(args)
                self.assertEqual(source.read_text(), 'original')
            args = self.arguments(folder)
            temporary = folder/'summary.json.writing'
            temporary.write_text('editable model')
            args[args.index('--model')+1] = str(temporary)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                runner.main(args)
            self.assertEqual(temporary.read_text(), 'editable model')

    def test_success_and_error_are_written_to_internal_log(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            folder = Path(folder)
            args = self.arguments(folder)
            def outcome(_):
                print('configured inputs and outcome')
                return 0
            with patch.object(runner, 'run', side_effect=outcome):
                self.assertEqual(runner.main(args), 0)
            self.assertIn('configured inputs and outcome', (folder/'run.log').read_text())
            with patch.object(runner, 'run', side_effect=RuntimeError('setup failed')):
                self.assertEqual(runner.main(args), 1)
            self.assertIn('RuntimeError: setup failed', (folder/'run.log').read_text())

    def test_large_incomplete_export_is_preserved_without_loading_or_roundtrip_pass(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder) / 'partial.json'
            destination.write_bytes(b'preserved incomplete result')
            original = destination.read_bytes()
            row = dict(converged=False, snapshot_json_roundtrip=False)
            loader = Mock(side_effect=AssertionError('Whole-history reload must not happen'))
            runner.check_snapshot_roundtrip(row, None, destination, loader, incomplete_reload_limit_bytes=8)
            loader.assert_not_called()
            self.assertFalse(row['snapshot_json_roundtrip_attempted'])
            self.assertFalse(row['snapshot_json_roundtrip'])
            self.assertTrue(row['result_json_exists'])
            self.assertEqual(row['result_json_bytes'], len(original))
            self.assertIn('not attempted', row['snapshot_json_roundtrip_not_attempted_reason'])
            self.assertEqual(destination.read_bytes(), original)

    def test_missing_incomplete_export_keeps_original_reload_error_reporting(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder) / 'missing.json'
            row = dict(converged=False, snapshot_json_roundtrip=False)
            loader = Mock(side_effect=FileNotFoundError('missing incomplete result'))
            with contextlib.redirect_stderr(io.StringIO()):
                runner.check_snapshot_roundtrip(row, None, destination, loader)
            loader.assert_called_once_with(destination)
            self.assertFalse(row['result_json_exists'])
            self.assertIsNone(row['result_json_bytes'])
            self.assertTrue(row['snapshot_json_roundtrip_attempted'])
            self.assertFalse(row['snapshot_json_roundtrip'])
            self.assertIn('FileNotFoundError', row['export_or_reload_error'])

    def test_small_incomplete_export_still_roundtrips_without_full_target_pass(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder) / 'partial.json'
            destination.write_bytes(b'partial sentinel')
            restored = dict(elements=[dict(element_type='Hex8 B-bar', node_indices=list(range(8)))],
                stress_results=[dict(integration_points=[{}] * 8)],
                analysis=dict(converged=False, material_models=['concrete_damage'], nonlinearity='material'))
            row = dict(converged=False, snapshot_json_roundtrip=False, termination_reason='stopped',
                       target=-.03, control_displacement=-.01)
            loader = Mock(return_value=restored)
            runner.check_snapshot_roundtrip(row, None, destination, loader)
            loader.assert_called_once_with(destination)
            self.assertTrue(row['snapshot_json_roundtrip_attempted'])
            self.assertTrue(row['snapshot_json_roundtrip'])
            self.assertFalse(runner.completion_gate(row, {}, .3, 1e-12, 1e-6)['gate'])

    def test_stat_failure_falls_through_to_original_caught_reload_error(self):
        destination = Mock(spec=Path)
        destination.is_file.return_value = True
        destination.stat.side_effect = OSError('stat raced with file access')
        loader = Mock(side_effect=PermissionError('result cannot be opened'))
        row = dict(converged=False, snapshot_json_roundtrip=False)
        with contextlib.redirect_stderr(io.StringIO()):
            runner.check_snapshot_roundtrip(row, None, destination, loader)
        loader.assert_called_once_with(destination)
        self.assertIsNone(row['result_json_exists'])
        self.assertIsNone(row['result_json_bytes'])
        self.assertTrue(row['snapshot_json_roundtrip_attempted'])
        self.assertFalse(row['snapshot_json_roundtrip'])
        self.assertIn('PermissionError', row['export_or_reload_error'])
        self.assertNotIn('snapshot_json_roundtrip_not_attempted_reason', row)

    def test_success_keeps_strict_full_reload_and_material_classification(self):
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder:
            destination = Path(folder) / 'complete.json'
            destination.write_bytes(b'complete sentinel')
            restored = dict(elements=[dict(element_type='Hex8 B-bar', node_indices=list(range(8)))],
                stress_results=[dict(integration_points=[{}] * 8)],
                analysis=dict(converged=True, material_models=['concrete_damage'], nonlinearity='material'))
            loader = Mock(return_value=restored)
            row = dict(converged=True, snapshot_json_roundtrip=False)
            runner.check_snapshot_roundtrip(row, None, destination, loader, incomplete_reload_limit_bytes=1)
            loader.assert_called_once_with(destination)
            self.assertTrue(row['snapshot_json_roundtrip_attempted'])
            self.assertTrue(row['snapshot_json_roundtrip'])
            restored['analysis']['material_models'] = ['elastic']
            row = dict(converged=True, snapshot_json_roundtrip=False)
            with contextlib.redirect_stderr(io.StringIO()):
                runner.check_snapshot_roundtrip(row, None, destination, loader)
            self.assertTrue(row['snapshot_json_roundtrip_attempted'])
            self.assertFalse(row['snapshot_json_roundtrip'])
            self.assertIn('material classification', row['export_or_reload_error'])

    def test_completion_requires_exact_target_and_physical_equilibrium(self):
        row=dict(converged=True,termination_reason='complete',snapshot_json_roundtrip=True,
                 target=-.03,control_displacement=-.03)
        diagnostic=dict(residual_norm=.01,force_tolerance=1.,control_residual=0.)
        self.assertTrue(runner.completion_gate(row,diagnostic,1.,1e-12,1e-12)['gate'])
        # A saved 1e-6 m tolerance must not label an unchanged final control
        # value within that tolerance as exact terminal completion.
        row['control_displacement']=-.0299995
        self.assertFalse(runner.completion_gate(row,diagnostic,1.,1e-12,1e-6)['gate'])
        row['control_displacement']=-.03
        diagnostic['residual_norm']=1.1
        self.assertFalse(runner.completion_gate(row,diagnostic,1.,1e-12,1e-12)['gate'])


if __name__ == '__main__':
    unittest.main()
