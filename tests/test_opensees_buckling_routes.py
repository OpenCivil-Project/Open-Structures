"""Buckling dispatch must not mix OpenSees preload with native matrix recovery."""
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


class BucklingWorkerRouteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="opencivil-buckling-route-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.input = self.directory / "column.mf"
        self.output = self.directory / "column_BUCK_results.json"
        self.backend = ModuleType("core.opensees_port.os_buckling")
        self.backend.run_opensees_buckling = Mock(return_value=True)
        self.progress = ModuleType("progress")
        self.progress.make_callback = lambda emit: emit

    def invoke(self, engine, batch=False, *, fail=False):
        case = {"name": "BUCK", "type": "Buckling", "loads": [["Axial", 2.5], ["Wind", .75]],
                "num_modes": 3, "eigen_tol": 1e-8, "buckling_segments": 12}
        model = {"info": {"analysis_engine": engine}, "load_cases": [case]}
        self.input.write_text(json.dumps(model), encoding="utf-8")
        original = self.input.read_bytes()

        class Model:
            load_combos = {}
            def __init__(self, name):
                self.load_cases = {"BUCK": SimpleNamespace(name="BUCK", case_type="Buckling")}
            def load_from_file(self, filename):
                pass

        def native_static(filename, result_path, name, **kwargs):
            Path(result_path).write_text('{}', encoding="utf-8")
            Path(result_path.replace('_results.json', '_matrices.json')).write_text('{}', encoding="utf-8")
            return True

        native_static_mock = Mock(side_effect=native_static)
        native_buckling = Mock(return_value=True)
        source = ROOT / "app/solver_worker.py"
        tree = ast.parse(source.read_bytes())
        worker = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SolverWorker")
        run = next(n for n in worker.body if isinstance(n, ast.FunctionDef) and n.name == "run")
        helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                   and n.name in ("_order_for_chaining", "_collect_chain_ancestors")]
        namespace = {"os": os, "json": json, "traceback": traceback, "StructuralModel": Model,
                     "purge_old_project_files": Mock(), "run_linear_static_analysis": native_static_mock,
                     "run_buckling_analysis": native_buckling}
        exec(compile(ast.Module(body=helpers + [run], type_ignores=[]), str(source), "exec"), namespace)
        host = SimpleNamespace(input_path=str(self.input), output_path=str(self.output),
                               case_type="Batch Run" if batch else "Buckling", case_name="BUCK",
                               signal_progress=Mock(), signal_finished=Mock())
        if fail:
            self.backend.run_opensees_buckling.side_effect = RuntimeError("buckling model rejected")
        with patch.dict(sys.modules, {"core.opensees_port.os_buckling": self.backend, "progress": self.progress}):
            namespace["run"](host)
        self.assertEqual(self.input.read_bytes(), original)
        self.assertFalse(list(self.directory.glob('*TEMP*')))
        return host, model, native_static_mock, native_buckling

    def test_standalone_and_batch_use_opensees_with_complete_case_data(self):
        for batch in (False, True):
            with self.subTest(batch=batch):
                self.backend.run_opensees_buckling.reset_mock()
                host, model, native_static, native_buckling = self.invoke("opensees", batch)
                args = self.backend.run_opensees_buckling.call_args.args
                self.assertEqual(args[:3], (model, str(self.output), "BUCK"))
                self.assertTrue(callable(args[3]))
                native_static.assert_not_called()
                native_buckling.assert_not_called()
                host.signal_finished.emit.assert_called_once_with(True, "Analysis Completed Successfully.")

    def test_standalone_and_batch_report_backend_rejection_as_failure(self):
        for batch in (False, True):
            with self.subTest(batch=batch):
                self.backend.run_opensees_buckling.reset_mock()
                host, _, native_static, native_buckling = self.invoke("opensees", batch, fail=True)
                self.assertFalse(host.signal_finished.emit.call_args.args[0])
                self.assertIn("buckling model rejected", host.signal_finished.emit.call_args.args[1])
                native_static.assert_not_called()
                native_buckling.assert_not_called()

    def test_native_standalone_and_batch_retain_preload_and_matrix_workflow(self):
        for batch in (False, True):
            with self.subTest(batch=batch):
                self.backend.run_opensees_buckling.reset_mock()
                self.backend.run_opensees_buckling.side_effect = None
                host, _, native_static, native_buckling = self.invoke("native", batch)
                self.backend.run_opensees_buckling.assert_not_called()
                native_static.assert_called_once()
                native_buckling.assert_called_once()
                self.assertTrue(host.signal_finished.emit.call_args.args[0])
                self.assertEqual(native_buckling.call_args.kwargs["case_name"], "BUCK")
                self.assertTrue(native_buckling.call_args.args[3].endswith('_STATIC_TEMP_matrices.json'))


if __name__ == "__main__":
    unittest.main()
