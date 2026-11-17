"""Standalone terminal solving shares API routing without changing its session."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.api import engine
from core.cli import start_terminal
from core.model import StructuralModel


class CliSolveDispatchTests(unittest.TestCase):
    def test_loaded_cli_model_reaches_existing_static_solver(self):
        with tempfile.TemporaryDirectory(prefix="cli-solve-") as directory:
            path = Path(directory) / "model.mf"
            model = StructuralModel("CLI model")
            model.add_load_pattern("DEAD", "DEAD", 0.0)
            with contextlib.redirect_stdout(io.StringIO()):
                model.save_to_file(path)
            script_model = StructuralModel("Separate script session")
            with patch("sys.argv", ["opencivil", str(path)]), \
                 patch("builtins.input", side_effect=["solve dead", "exit"]), \
                 patch.object(engine, "_active_model", script_model), \
                 patch.object(engine, "run_linear_static_analysis", return_value=True) as run, \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                start_terminal()
                self.assertIs(engine.get_active_model(), script_model)
            run.assert_called_once_with(
                str(path), str(Path(directory) / "CLI model_DEAD_results.json"),
                target_case_name="DEAD")
            self.assertIn("SUCCESS!", output.getvalue())

    def test_cli_solver_exception_is_reported_and_terminal_continues(self):
        with patch("sys.argv", ["opencivil"]), \
             patch("builtins.input", side_effect=["solve DEAD", "exit"]), \
             patch.object(engine, "solve_model", side_effect=RuntimeError("backend unavailable")) as run, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            start_terminal()
        run.assert_called_once()
        self.assertIn("Analysis failed: backend unavailable", output.getvalue())
        self.assertIn("Closing terminal", output.getvalue())

    def test_unsaved_model_has_clear_failure_before_backend(self):
        model = StructuralModel("Unsaved")
        with patch.object(engine, "run_linear_static_analysis") as run, \
             patch.object(engine, "_save_project_model") as save:
            with self.assertRaisesRegex(RuntimeError, "Save the model"):
                engine.solve_model(model, "DEAD")
        run.assert_not_called()
        save.assert_not_called()

    def test_unsupported_case_does_not_save_or_select_results(self):
        for case_type in ("Nonlinear Static", "LTHA", "Buckling"):
            with self.subTest(case_type=case_type):
                model = SimpleNamespace(
                    load_cases={"Case": SimpleNamespace(case_type=case_type)},
                    analysis_engine="native", active_results_path="previous.json")
                with patch.object(engine, "_save_project_model") as save:
                    with self.assertRaisesRegex(NotImplementedError, "not supported"):
                        engine.solve_model(model, "Case")
                save.assert_not_called()
                self.assertEqual(model.active_results_path, "previous.json")

    def test_solver_names_cannot_escape_the_project_or_contain_controls(self):
        for model_name, case_name in (("../outside", "DEAD"), ("..\\outside", "DEAD"),
                                      ("Safe", "../outside"), ("Safe", "..\\outside"),
                                      ("Safe", "Bad\ncase"), ("Bad\x00model", "DEAD")):
            with self.subTest(model_name=model_name, case_name=case_name):
                model = SimpleNamespace(
                    name=model_name,
                    load_cases={case_name: SimpleNamespace(case_type="Linear Static")},
                    active_results_path="old-results.json")
                with patch.object(engine, "_save_project_model") as save, \
                     patch.object(engine, "run_linear_static_analysis") as run:
                    with self.assertRaisesRegex(ValueError, "path separators or control"):
                        engine.solve_model(model, case_name)
                save.assert_not_called()
                run.assert_not_called()
                self.assertEqual(model.active_results_path, "old-results.json")

    def test_failed_modal_run_clears_previous_result_selections(self):
        with tempfile.TemporaryDirectory(prefix="cli-modal-") as directory:
            model = SimpleNamespace(
                name="Modal", active_project_dir=directory,
                active_model_path=str(Path(directory) / "model.mf"),
                load_cases={"Custom modal": SimpleNamespace(case_type="Modal")},
                active_results_path="old.json", active_modal_results_path="old-modal.json")
            with patch.object(engine, "_save_project_model"), \
                 patch.object(engine, "run_modal_analysis", return_value=False) as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(engine.solve_model(model, "Custom modal"))
            run.assert_called_once_with(model.active_model_path,
                                        str(Path(directory) / "Modal_Custom modal_results.json"),
                                        target_case_name="Custom modal")
            self.assertIsNone(model.active_results_path)
            self.assertIsNone(model.active_modal_results_path)

    def test_successful_modal_selects_results_after_backend(self):
        with tempfile.TemporaryDirectory(prefix="cli-modal-ok-") as directory:
            model = SimpleNamespace(
                name="Modal", active_project_dir=directory,
                active_model_path=str(Path(directory) / "model.mf"),
                load_cases={"MODAL": SimpleNamespace(case_type="Modal")})
            with patch.object(engine, "_save_project_model"), \
                 patch.object(engine, "run_modal_analysis", return_value=True), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(engine.solve_model(model, "MODAL"))
            self.assertEqual(model.active_results_path, model.active_modal_results_path)

    def test_failed_opensees_buckling_does_not_select_old_results(self):
        with tempfile.TemporaryDirectory(prefix="cli-buckling-") as directory:
            path = Path(directory) / "model.mf"
            path.write_text(json.dumps({"info": {"name": "Buckling"}}), encoding="utf-8")
            model = SimpleNamespace(
                name="Buckling", analysis_engine="opensees", active_project_dir=directory,
                active_model_path=str(path), active_results_path="old-results.json",
                load_cases={"BUCKLING": SimpleNamespace(case_type="Buckling")})
            with patch.object(engine, "_save_project_model"), \
                 patch("core.opensees_port.os_buckling.run_opensees_buckling", return_value=False) as run, \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(engine.solve_model(model, "BUCKLING"))
            run.assert_called_once()
            self.assertIsNone(model.active_results_path)
            self.assertNotIn("results saved", output.getvalue())


if __name__ == "__main__":
    unittest.main()
