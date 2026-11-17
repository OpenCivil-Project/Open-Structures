"""Scripting solves must use the selected case and reject stale results."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.api import engine, result_helper
from core.model import LoadCase, MassSource, StructuralModel
from core.properties import GeneralSection, Material


class ApiStaticSolveTests(unittest.TestCase):
    def _stub_model(self, directory, analysis_engine="native"):
        return SimpleNamespace(
            name="script", analysis_engine=analysis_engine,
            active_project_dir=directory,
            active_model_path=str(Path(directory) / "script.mf"),
            load_cases={"Live loading": SimpleNamespace(case_type="Linear Static")})

    def test_selected_case_is_forwarded_for_both_analysis_engines(self):
        for analysis_engine in ("native", "opensees"):
            with self.subTest(analysis_engine=analysis_engine), \
                 tempfile.TemporaryDirectory(prefix="api-static-") as directory:
                model = self._stub_model(directory, analysis_engine)
                expected_path = str(Path(directory) / "script_Live loading_results.json")
                with patch.object(engine, "_active_model", model), \
                     patch.object(engine, "_save_project_model") as save, \
                     patch.object(engine, "run_linear_static_analysis", return_value=True) as run, \
                     contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertIsNone(engine.solve("Live loading"))
                save.assert_called_once_with(model)
                run.assert_called_once_with(
                    model.active_model_path, expected_path, target_case_name="Live loading")
                self.assertEqual(model.active_results_path, expected_path)
                self.assertIn("SUCCESS!", output.getvalue())

    def test_failed_backend_does_not_select_a_previous_successful_file(self):
        with tempfile.TemporaryDirectory(prefix="api-static-failed-") as directory:
            model = self._stub_model(directory)
            previous = Path(directory) / "script_Live loading_results.json"
            previous.write_text('{"status": "SUCCESS", "old": true}', encoding="utf-8")
            model.active_results_path = str(previous)
            with patch.object(engine, "_active_model", model), \
                 patch.object(engine, "_save_project_model"), \
                 patch.object(engine, "run_linear_static_analysis", return_value=False), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertIsNone(engine.solve("Live loading"))
                with self.assertRaisesRegex(FileNotFoundError, "Results not found"):
                    result_helper._load_results()
            self.assertIsNone(model.active_results_path)
            self.assertIn("LINEAR STATIC FAILED", output.getvalue())
            self.assertNotIn("SUCCESS!", output.getvalue())
            self.assertEqual(json.loads(previous.read_text(encoding="utf-8")),
                             {"status": "SUCCESS", "old": True})

    def test_backend_exception_propagates_and_invalidates_result_selection(self):
        with tempfile.TemporaryDirectory(prefix="api-static-error-") as directory:
            model = self._stub_model(directory)
            model.active_results_path = "previous_results.json"
            with patch.object(engine, "_active_model", model), \
                 patch.object(engine, "_save_project_model"), \
                 patch.object(engine, "run_linear_static_analysis",
                              side_effect=RuntimeError("backend unavailable")), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(RuntimeError, "backend unavailable"):
                    engine.solve("Live loading")
            self.assertIsNone(model.active_results_path)
            self.assertNotIn("SUCCESS!", output.getvalue())

    def test_failed_save_never_runs_backend_or_selects_old_results(self):
        with tempfile.TemporaryDirectory(prefix="api-static-save-error-") as directory:
            model = self._stub_model(directory)
            model.active_results_path = "previous_results.json"
            with patch.object(engine, "_active_model", model), \
                 patch.object(engine, "_save_project_model", side_effect=OSError("disk full")), \
                 patch.object(engine, "run_linear_static_analysis") as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(OSError, "disk full"):
                    engine.solve("Live loading")
            run.assert_not_called()
            self.assertIsNone(model.active_results_path)

    def test_real_two_case_cantilever_uses_selected_load_and_metadata(self):
        # A supported elastic bar gives an independent answer u = F L / E A.
        # DEAD and LIVE intentionally differ, so a silently defaulted case fails.
        with tempfile.TemporaryDirectory(prefix="api-static-real-") as directory:
            model = StructuralModel("cantilever")
            model.active_project_dir = directory
            model.active_model_path = str(Path(directory) / "cantilever.mf")
            model.add_load_pattern("DEAD", "DEAD", 0.0)
            model.add_load_pattern("LIVE", "LIVE", 0.0)
            material = Material("Elastic", E=2.0e11, nu=0.3,
                                density=0.0, mat_type="Steel")
            section = GeneralSection("Bar", material,
                                     {"A": 0.01, "J": 1e-4, "I33": 1e-4,
                                      "I22": 1e-4, "As2": 0.01, "As3": 0.01})
            model.add_material(material)
            model.add_section(section)
            fixed = model.add_node(0, 0, 0)
            tip = model.add_node(2, 0, 0)
            fixed.restraints = [True] * 6
            model.add_element(fixed, tip, section)
            model.assign_joint_load(tip.id, "DEAD", fx=1000)
            model.assign_joint_load(tip.id, "LIVE", fx=7000)

            with patch.object(engine, "_active_model", model), \
                 contextlib.redirect_stdout(io.StringIO()):
                for case_name, force in (("LIVE", 7000.0), ("DEAD", 1000.0)):
                    engine.solve(case_name)
                    result = result_helper._load_results()
                    self.assertEqual(result["status"], "SUCCESS")
                    self.assertEqual(result["info"]["case_name"], case_name)
                    self.assertAlmostEqual(result["displacements"][str(tip.id)][0],
                                           force * 2.0 / (2.0e11 * 0.01), delta=1e-12)
                    self.assertAlmostEqual(result["reactions"][str(fixed.id)][0],
                                           -force, delta=1e-6)


class ApiOpenModelTests(unittest.TestCase):
    def test_malformed_file_preserves_current_active_model(self):
        with tempfile.TemporaryDirectory(prefix="api-open-malformed-") as directory:
            path = Path(directory) / "broken.mf"
            path.write_text('{"nodes":', encoding="utf-8")
            current = StructuralModel("current")
            current.add_node(1, 2, 3)
            with patch.object(engine, "_active_model", current):
                with self.assertRaises(json.JSONDecodeError):
                    engine.open_model(str(path))
                self.assertIs(engine.get_active_model(), current)
                self.assertEqual(current.nodes[1].get_coords().tolist(), [1, 2, 3])

    def test_failure_after_parsing_has_started_preserves_current_model(self):
        with tempfile.TemporaryDirectory(prefix="api-open-invalid-") as directory:
            path = Path(directory) / "invalid.mf"
            candidate = StructuralModel("candidate")
            candidate.add_node(0, 0, 0)
            with contextlib.redirect_stdout(io.StringIO()):
                candidate.save_to_file(str(path))
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            snapshot["nodes"][0]["x"] = "invalid"
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            current = StructuralModel("current")
            with patch.object(engine, "_active_model", current):
                with self.assertRaises(ValueError):
                    engine.open_model(str(path))
                self.assertIs(engine.get_active_model(), current)
                self.assertEqual(current.name, "current")

    def test_successful_open_adopts_loaded_model_and_paths(self):
        with tempfile.TemporaryDirectory(prefix="api-open-good-") as directory:
            path = Path(directory) / "saved.mf"
            saved = StructuralModel("saved model")
            saved.add_node(1, 2, 3)
            saved.load_cases = {"Saved custom case": LoadCase("Saved custom case")}
            saved.mass_sources = {"Saved mass": MassSource("Saved mass")}
            with contextlib.redirect_stdout(io.StringIO()):
                saved.save_to_file(str(path))
            current = StructuralModel("current")
            current.active_results_path = "old_results.json"
            current.active_modal_results_path = "old_modal_results.json"
            current.mass_sources = {"Old mass": MassSource("Old mass")}
            with patch.object(engine, "_active_model", current), \
                 contextlib.redirect_stdout(io.StringIO()):
                engine.open_model(str(path))
                loaded = engine.get_active_model()
                self.assertIsNot(loaded, current)
                self.assertEqual(loaded.name, "saved model")
                self.assertEqual(loaded.active_model_path, str(path))
                self.assertEqual(loaded.active_project_dir, directory)
                self.assertEqual(loaded.nodes[1].get_coords().tolist(), [1, 2, 3])
                self.assertEqual(set(loaded.load_cases), {"Saved custom case"})
                self.assertEqual(set(loaded.mass_sources), {"Saved mass"})
                self.assertIsNone(getattr(loaded, "active_results_path", None))
                self.assertIsNone(getattr(loaded, "active_modal_results_path", None))
                with self.assertRaisesRegex(FileNotFoundError, "Results not found"):
                    result_helper._load_results()
                with self.assertRaisesRegex(FileNotFoundError, "Modal results not found"):
                    result_helper._load_modal_results()


if __name__ == "__main__":
    unittest.main()
