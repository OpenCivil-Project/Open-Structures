"""Desktop completion must reuse data and keep Done gated until display is ready."""
import ast
import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class Action:
    def __init__(self):
        self.enabled = False

    def setEnabled(self, value):
        self.enabled = value

    def isEnabled(self):
        return self.enabled

    def setChecked(self, value):
        pass


class Canvas:
    view_deflected = False
    animation_manager = SimpleNamespace(invalidate_prerender=lambda: None)

    def invalidate_deflection_cache(self):
        pass


class Progress:
    def __init__(self, events):
        self.events = events
        self.finished = []

    def update_stage(self, message, percent):
        self.events.append(("stage", message))

    def finish(self, success, **kwargs):
        self.events.append(("finish", success))
        self.finished.append((success, kwargs))


class Harness:
    def __init__(self, model_path, output_path, mode="Linear Static", engine="native"):
        self.events = []
        self.model = SimpleNamespace(file_path=str(model_path), results={}, has_results=False,
                                     valid_result_paths=[str(output_path)], frame_hinges=[],
                                     analysis_engine=engine)
        self.solver_input_path = str(model_path)
        self.solver_output_path = str(output_path)
        self.last_run_mode = mode
        self._solver_mesh_ctx = None
        self.worker = SimpleNamespace(batch_failed_steps=[], batch_case_failures=[])
        self.canvas = Canvas()
        self.canvas2 = Canvas()
        self._progress_dialog = Progress(self.events)
        self.status = SimpleNamespace(showMessage=lambda message: self.events.append(("status", message)))
        for name in ("btn_deform", "action_display_forces", "action_display_reactions",
                     "action_plot_functions", "action_pushover_curve", "action_hinge_results", "action_os_diag"):
            setattr(self, name, Action())

    def _finalize_solver_mesh_results(self):
        self.events.append(("finalize", None))

    def _discard_solver_mesh_dir(self):
        self.events.append(("discard", None))

    def set_interface_state(self, value):
        self.interface_editable = value

    def _teardown_ltha_playback(self):
        pass

    def lock_model(self):
        pass

    def unlock_model(self):
        self.events.append(("unlock", None))

    def switch_modal_view(self, key):
        self.events.append(("display", key))

    def draw_both_canvases(self):
        self.events.append(("display", "draw"))

    def _populate_statusbar_result_cases(self):
        self.events.append(("metadata", None))
        self.metadata = [self._get_result_case_meta(path) for path in self.model.valid_result_paths]


class AnalysisResultLoadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / "app/main.py"
        source = ast.parse(path.read_text(encoding="utf-8"))
        owner = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
        names = {"_analysis_result_cache", "_get_result_case_meta", "finish_analysis_sequence",
                 "load_analysis_results", "_finish_buckling"}
        methods = [n for n in owner.body if isinstance(n, ast.FunctionDef) and n.name in names]
        namespace = {"os": os, "has_ltha_results": lambda model: False,
                     "QApplication": SimpleNamespace(restoreOverrideCursor=lambda: None),
                     "QMessageBox": SimpleNamespace(warning=lambda *a: None, critical=lambda *a: None)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])), str(path), "exec"), namespace)
        for name in names:
            setattr(Harness, name, namespace[name])
        cls.namespace = namespace

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.input = self.root / "model.mf"
        self.input.write_text("{}", encoding="utf-8")
        self.output = self.root / "model_DEAD_results.json"
        self.data = {"status": "SUCCESS", "info": {"type": "Linear Static", "case_name": "DEAD"},
                     "displacements": {"1": [-0.0, 1.0, 0.0, 0.0, 0.0, 0.0]}, "reactions": {}}
        self.write(self.output, self.data)
        self.window = Harness(self.input, self.output)

    def write(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def reads_during(self, action):
        calls = []
        original = json.load

        def read(stream, *a, **kwargs):
            calls.append(os.path.normcase(Path(stream.name).name))
            return original(stream, *a, **kwargs)

        with patch("json.load", side_effect=read):
            action()
        return calls

    def test_standalone_reads_result_once_and_finishes_after_display(self):
        reads = self.reads_during(lambda: self.window.finish_analysis_sequence(True, "Success"))
        self.assertEqual(reads, [os.path.normcase(self.output.name)])
        self.assertEqual(self.window._progress_dialog.finished, [(True, {"failed_steps": [], "case_failures": []})])
        names = [kind for kind, value in self.window.events]
        self.assertLess(names.index("display"), names.index("finish"))
        self.assertLess(names.index("metadata"), names.index("finish"))
        statuses = [value for kind, value in self.window.events if kind == "status"]
        self.assertEqual(statuses[-1], "Analysis Complete.")
        self.assertEqual(self.window.model.results["_base_displacements"], self.data["displacements"])
        self.assertEqual(json.loads(self.output.read_text()), self.data)

    def test_batch_reads_each_result_only_once_for_all_capabilities_and_metadata(self):
        nonlinear_path = self.root / "model_Cyclic_results.json"
        nonlinear = {"status": "SUCCESS", "info": {"type": "Nonlinear Static", "engine": "opensees",
                     "results_saved_multiple": True}, "saved_states": [{}, {}], "displacements": {}, "reactions": {}}
        self.write(nonlinear_path, nonlinear)
        self.window.last_run_mode = "Batch Run"
        self.window.model.analysis_engine = "opensees"
        self.window.model.frame_hinges = [object()]
        reads = self.reads_during(lambda: self.window.finish_analysis_sequence(True, "Success"))
        self.assertCountEqual(reads, [os.path.normcase(self.output.name), os.path.normcase(nonlinear_path.name)])
        self.assertTrue(self.window.action_pushover_curve.enabled)
        self.assertTrue(self.window.action_os_diag.enabled)
        self.assertTrue(self.window.action_hinge_results.enabled)

    def test_failed_other_result_does_not_enable_nonlinear_actions(self):
        other = self.root / "model_BAD_results.json"
        self.write(other, {"status": "FAILED", "info": {"type": "Nonlinear Static", "engine": "opensees",
                   "results_saved_multiple": True}, "saved_states": [{}, {}]})
        self.window.model.valid_result_paths.append(str(other))
        self.window.model.analysis_engine = "opensees"
        self.window.load_analysis_results()
        self.assertFalse(self.window.action_pushover_curve.enabled)
        self.assertFalse(self.window.action_os_diag.enabled)

    def test_warning_steps_reused_without_second_read(self):
        warning = [{"step": 2, "error": 0.003}]
        self.data["info"]["failed_steps"] = warning
        self.write(self.output, self.data)
        reads = self.reads_during(lambda: self.window.finish_analysis_sequence(True, "Success"))
        self.assertEqual(reads, [os.path.normcase(self.output.name)])
        self.assertEqual(self.window._progress_dialog.finished[0][1]["failed_steps"], warning)

    def test_batch_keeps_worker_failures_and_case_failures(self):
        self.window.last_run_mode = "Batch Run"
        self.window.worker.batch_failed_steps = [{"case": "Cyclic", "step": 3}]
        self.window.worker.batch_case_failures = [{"case": "Other", "message": "Not converged"}]
        self.window.finish_analysis_sequence(True, "Success")
        self.assertEqual(self.window._progress_dialog.finished[0][1], {
            "failed_steps": self.window.worker.batch_failed_steps,
            "case_failures": self.window.worker.batch_case_failures})

    def test_mesh_results_loaded_after_finalization_and_warnings_from_remapped_output(self):
        self.window._solver_mesh_ctx = {"work_dir": "unused"}
        changed = copy.deepcopy(self.data)
        changed["displacements"]["1"][1] = 3.0
        changed["info"]["failed_steps"] = [{"step": 4}]

        def finalize():
            self.write(self.output, changed)
            self.window._solver_mesh_ctx = None

        self.window._finalize_solver_mesh_results = finalize
        reads = self.reads_during(lambda: self.window.finish_analysis_sequence(True, "Success"))
        self.assertEqual(reads, [os.path.normcase(self.output.name)])
        self.assertEqual(self.window.model.results["displacements"], changed["displacements"])
        self.assertEqual(self.window._progress_dialog.finished[0][1]["failed_steps"], [{"step": 4}])

    def test_corrupt_success_output_finishes_as_failed(self):
        self.output.write_text("{broken", encoding="utf-8")
        self.window.finish_analysis_sequence(True, "Success")
        self.assertFalse(self.window._progress_dialog.finished[0][0])
        self.assertFalse(self.window.model.has_results)
        self.assertTrue(self.window.interface_editable)

    def test_missing_success_output_releases_interface_and_dialog(self):
        self.output.unlink()
        self.window.finish_analysis_sequence(True, "Success")
        self.assertFalse(self.window._progress_dialog.finished[0][0])
        self.assertTrue(self.window.interface_editable)
        statuses = [value for kind, value in self.window.events if kind == "status"]
        self.assertEqual(statuses[-1], "Analysis results could not be loaded.")

    def test_failed_solver_does_not_parse_old_results_or_claim_success(self):
        reads = self.reads_during(lambda: self.window.finish_analysis_sequence(False, "Failed"))
        self.assertEqual(reads, [])
        self.assertFalse(self.window._progress_dialog.finished[0][0])
        self.assertIn(("discard", None), self.window.events)

    def test_replacing_model_resets_session_metadata(self):
        cache = self.window._analysis_result_cache()
        cache.seed(self.output, self.data)
        self.window.model = SimpleNamespace()
        self.assertIsNot(self.window._analysis_result_cache(), cache)

    def test_alternate_buckling_completion_loads_once_and_displays_once_before_done(self):
        self.data["info"]["type"] = "Buckling Analysis"
        self.data["mode_shapes"] = {"Mode 1": {"1": [0.0] * 6}}
        self.write(self.output, self.data)
        reads = self.reads_during(lambda: self.window._finish_buckling(True, "Success", str(self.output), "DEAD"))
        self.assertEqual(reads, [os.path.normcase(self.output.name)])
        self.assertEqual([event for event in self.window.events if event[0] == "display"], [("display", "Mode 1")])
        kinds = [kind for kind, value in self.window.events]
        self.assertLess(kinds.index("display"), kinds.index("finish"))

    def test_alternate_buckling_failure_releases_dialog(self):
        self.window._finish_buckling(False, "Not converged", str(self.output), "DEAD")
        self.assertEqual(self.window._progress_dialog.finished, [(False, {})])


if __name__ == "__main__":
    unittest.main()
