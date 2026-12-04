"""Standalone CLI reporting must preserve partial and failed analysis records."""
from __future__ import annotations

import builtins
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def load_runner():
    source = ROOT / "core/opensees_port/python_export_runner.py"
    spec = importlib.util.spec_from_file_location("export_runner_under_test", source)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    return runner


class ExportRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="opencivil-export-cli-")
        self.addCleanup(self.temporary.cleanup)
        self.package = Path(self.temporary.name)
        self.output = self.package / "results"
        self.runner = load_runner()
        self.runner.__file__ = str(self.package / "run_opensees.py")

    def write_package(self, cases, *, include_model=True):
        manifest = {"schema_version": 1, "model_file": "model.json", "cases": cases}
        (self.package / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        if include_model:
            model = {"info": {"analysis_engine": "opensees", "units": "kN, mm, C"},
                     "load_cases": [{"name": case["name"], "type": case["type"]} for case in cases]}
            (self.package / "model.json").write_text(json.dumps(model), encoding="utf-8")

    def run_without_solver(self, arguments):
        original_import = builtins.__import__

        def block_solver(name, *args, **kwargs):
            if name == "openseespy" or name.startswith("openseespy."):
                raise AssertionError("This CLI action must not import the solver")
            return original_import(name, *args, **kwargs)

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("builtins.__import__", side_effect=block_solver), \
                patch.object(sys, "stdout", stdout), patch.object(sys, "stderr", stderr):
            status = self.runner.main(arguments)
        return status, stdout.getvalue(), stderr.getvalue()

    def run_with_solver(self, linear=None, nonlinear=None, buckling=None):
        openseespy = ModuleType("openseespy")
        openseespy.__path__ = []
        ops = ModuleType("openseespy.opensees")
        ops.version = lambda: "test-version"
        openseespy.opensees = ops
        core = ModuleType("core")
        core.__path__ = []
        port = ModuleType("core.opensees_port")
        port.__path__ = []
        engine = ModuleType("core.opensees_port.OS_OP")
        engine.run_opensees_linear_static = linear or Mock()
        engine.run_opensees_nonlinear_static = nonlinear or Mock()
        buckling_engine = ModuleType("core.opensees_port.os_buckling")
        buckling_engine.run_opensees_buckling = buckling or Mock()
        units = ModuleType("core.units")
        units.unit_registry = SimpleNamespace(set_unit_system=Mock())
        modules = {"openseespy": openseespy, "openseespy.opensees": ops,
                   "core": core, "core.opensees_port": port,
                   "core.opensees_port.OS_OP": engine,
                   "core.opensees_port.os_buckling": buckling_engine, "core.units": units}
        stdout, stderr = io.StringIO(), io.StringIO()
        # main() is a process entrypoint and prepends its runtime import paths.
        with patch.dict(sys.modules, modules), patch.object(sys, "path", list(sys.path)), \
                patch.object(sys, "stdout", stdout), patch.object(sys, "stderr", stderr):
            status = self.runner.main([])
        return status, stdout.getvalue(), stderr.getvalue()

    def summary(self):
        return json.loads((self.output / "run_summary.json").read_text(encoding="utf-8"))

    def test_list_cases_needs_neither_model_nor_numerical_dependencies(self):
        self.write_package([
            {"name": "Gravity", "type": "Linear Static", "result_file": "gravity_results.json"},
            {"name": "Cyclic", "type": "Nonlinear Static", "result_file": "cyclic_results.json"},
        ], include_model=False)
        status, stdout, stderr = self.run_without_solver(["--list-cases", "--case", "Cyclic"])
        self.assertEqual(status, 0)
        self.assertEqual(stdout.strip(), "Cyclic (Nonlinear Static)")
        self.assertEqual(stderr, "")
        self.assertFalse(self.output.exists())

    def test_unknown_case_is_rejected_before_loading_or_running_solver(self):
        self.write_package([
            {"name": "Gravity", "type": "Linear Static", "result_file": "gravity_results.json"},
        ], include_model=False)
        status, stdout, stderr = self.run_without_solver(["--case", "Absent"])
        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        self.assertIn("Case was not selected for this export: Absent", stderr)
        self.assertFalse(self.output.exists())

    def test_buckling_dispatch_preserves_result_and_reports_complete(self):
        self.write_package([
            {"name": "Stability", "type": "Buckling", "result_file": "buckling_results.json"},
        ])
        result = {"status": "SUCCESS", "info": {"engine": "opensees"},
                  "tables": {"buckling_factors": [{"mode": 1, "lambda": 42.0}]},
                  "mode_shapes": {"Mode 1": {"2": [0.1, 0, 0, 0, 0, 0]}}}
        encoded = json.dumps(result, indent=2) + "\n"
        original = (self.package / "model.json").read_bytes()

        def solve(model, destination, name, progress):
            self.assertEqual(name, "Stability")
            self.assertEqual(model["info"]["analysis_engine"], "opensees")
            model["info"]["name"] = "solver-local mutation"
            Path(destination).write_text(encoded, encoding="utf-8")

        status, _, stderr = self.run_with_solver(buckling=solve)
        self.assertEqual(status, 0)
        self.assertEqual(stderr, "")
        self.assertEqual((self.package / "model.json").read_bytes(), original)
        self.assertEqual((self.output / "buckling_results.json").read_text(encoding="utf-8"), encoded)
        self.assertEqual(self.summary()["cases"], [
            {"name": "Stability", "status": "complete", "result_file": "buckling_results.json"},
        ])

    def test_batch_exports_verified_preload_only_for_the_case_that_ran_it(self):
        self.write_package([
            {"name": "AXIAL", "type": "Nonlinear Static", "result_file": "axial_results.json"},
            {"name": "Cyclic", "type": "Nonlinear Static", "result_file": "cyclic_results.json"},
        ])
        verified = {"case": "AXIAL", "role": "internal preload", "status": "balanced", "checked_increments": 10}
        def solve(model, filename, name, progress):
            ok = name == "Cyclic"
            info = {"analysis_outcome": "complete" if ok else "invalid_equilibrium",
                    "verified_cases": [verified, {"case": name, "role": "target", "status": "balanced",
                                                   "checked_increments": 4}] if ok else []}
            Path(filename).write_text(json.dumps({"status": "SUCCESS" if ok else "INVALID", "info": info}),
                                      encoding="utf8")
        code, _, _ = self.run_with_solver(nonlinear=solve)
        self.assertEqual(code, 1)
        report = self.summary()
        self.assertEqual((report["status"], report["completed"], report["failed"]), ("partial success", 1, 1))
        self.assertNotIn("verified_preloads", report["cases"][0])
        self.assertEqual(report["cases"][1]["verified_preloads"], [verified])

    def test_incomplete_nonlinear_retains_last_converged_results_and_history(self):
        self.write_package([
            {"name": "Cyclic", "type": "Nonlinear Static", "result_file": "cyclic_results.json"},
        ])
        result = {"status": "SUCCESS", "info": {"failed_steps": [{"step": 3}]},
                  "displacements": {"2": [0.002, 0, 0, 0, 0, 0]},
                  "saved_states": [{"step": 1}, {"step": 2}]}
        encoded = json.dumps(result, indent=2) + "\n"
        history = "step,u_m,V_N\n1,0.001,100\n2,0.002,180\n"

        def solve(model, destination, name, progress):
            Path(destination).write_text(encoded, encoding="utf-8")
            (Path(destination).parent / "cyclic_history.csv").write_text(history, encoding="utf-8")

        status, _, _ = self.run_with_solver(nonlinear=solve)
        self.assertEqual(status, 1)
        self.assertEqual((self.output / "cyclic_results.json").read_text(encoding="utf-8"), encoded)
        self.assertEqual((self.output / "cyclic_history.csv").read_text(encoding="utf-8"), history)
        self.assertEqual(self.summary()["cases"], [
            {"name": "Cyclic", "status": "incomplete", "result_file": "cyclic_results.json"},
        ])

    def test_failed_case_reports_solver_details_and_runs_subsequent_case(self):
        self.write_package([
            {"name": "Unstable", "type": "Linear Static", "result_file": "unstable_results.json"},
            {"name": "Stable", "type": "Linear Static", "result_file": "stable_results.json"},
        ])
        details = {"code": "E301", "message": "Convergence failed"}

        class SolverFailure(Exception):
            def get_details(self):
                return details

        calls = []

        def solve(model, destination, name, progress):
            calls.append(name)
            if name == "Unstable":
                raise SolverFailure("Convergence failed")
            Path(destination).write_text(json.dumps({"status": "SUCCESS", "info": {}}), encoding="utf-8")

        status, _, stderr = self.run_with_solver(linear=solve)
        self.assertEqual(status, 1)
        self.assertEqual(calls, ["Unstable", "Stable"])
        failure = json.loads((self.output / "unstable_results.json").read_text(encoding="utf-8"))
        self.assertEqual(failure, {"status": "FAILED", "error": details})
        self.assertIn("Failed: Convergence failed", stderr)
        outcomes = self.summary()["cases"]
        self.assertEqual([case["status"] for case in outcomes], ["failed", "complete"])
        self.assertEqual(outcomes[0]["error"], "Convergence failed")

    def test_solver_written_failure_record_is_preserved(self):
        self.write_package([
            {"name": "Gravity", "type": "Linear Static", "result_file": "gravity_results.json"},
        ])
        result = {"status": "FAILED", "error": {"code": "E104", "message": "Invalid model"}}
        encoded = json.dumps(result, indent=4) + "\n"

        def solve(model, destination, name, progress):
            Path(destination).write_text(encoded, encoding="utf-8")

        status, _, _ = self.run_with_solver(linear=solve)
        self.assertEqual(status, 1)
        self.assertEqual((self.output / "gravity_results.json").read_text(encoding="utf-8"), encoded)
        self.assertEqual(self.summary()["cases"][0]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
