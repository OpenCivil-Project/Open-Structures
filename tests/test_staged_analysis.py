"""Definition, dispatch, persistence and accepted-stage lifecycle contracts."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from core.model import LoadCase, LoadCombination, StructuralModel
from core.properties import Material, GeneralSection
from core.staged_analysis import StageModel, model_to_raw, new_stage, plan_staged_case
from core.solver.staged_analysis import run_staged_analysis, mark_staged_cancelled
from core.solver.staged_analysis import _elastic_shell_stresses
from core.api.adapter import ModelAdapter
from core.api.transactions import commit_edit
from tests.test_staged_native import spring_model, bar_model


def staged_raw(backend="native"):
    raw = spring_model(True)
    raw["info"]["analysis_engine"] = backend
    first = new_stage("Load first spring")
    second = new_stage("Install second spring")
    second["actions"] = [{"op": "activate", "targets": ["links:2"]}]
    third = new_stage("Add 50")
    third["actions"] = [{"op": "load", "id": "load:0", "value": {**raw["loads"][0], "fx": 150.}}]
    case = {"name": "Assembly", "type": "Staged Analysis", "loads": [["P", 1.]],
            "staged_initial_active": ["links:1"], "stages": [first, second, third]}
    raw["load_cases"] = [case]
    return raw, case


def project_model():
    model = StructuralModel("Stages")
    material = Material("Elastic", E=1000., nu=.25, density=0., mat_type="Steel")
    section = GeneralSection("Bar", material,
        {"A": 1., "J": .1, "I22": .1, "I33": .1, "As2": 1., "As3": 1.})
    model.add_material(material)
    model.add_section(section)
    fixed = model.add_node(0., 0., 0.)
    fixed.restraints = [True] * 6
    tip = model.add_node(1., 0., 0.)
    model.add_element(fixed, tip, section)
    model.add_load_pattern("P", "Other", 0.)
    model.assign_joint_load(tip.id, "P", fx=100.)
    return model


class StagedDefinitionTests(unittest.TestCase):
    def test_cumulative_loads_properties_and_base_isolation(self):
        raw, case = staged_raw()
        before = copy.deepcopy(raw)
        case["stages"][2]["actions"].append({"op": "property", "targets": ["links:1"],
                                            "link": {"stiffness": [2000., 0., 0., 0., 0., 0.]}})
        plan = plan_staged_case(raw, case)
        self.assertEqual(plan[0][1]["loads"][0]["fx"], 100.)
        self.assertEqual(plan[2][1]["loads"][0]["fx"], 150.)
        self.assertEqual(plan[0][1]["link_properties"][0]["stiffness"][0][0], 1000.)
        last = plan[2][1]
        link = next(link for link in last["links"] if link["id"] == 1)
        definition = next(p for p in last["link_properties"] if p["name"] == link["prop_name"])
        self.assertEqual(definition["stiffness"][0][0], 2000.)
        self.assertEqual(raw["link_properties"], before["link_properties"])
        plan[2][1]["nodes"][0]["x"] = 999.
        self.assertEqual(plan[0][1]["nodes"][0]["x"], 0.)

    def test_hosted_load_removed_independent_joint_load_retained(self):
        raw = bar_model()
        raw["loads"].append({"type": "member_dist", "pattern": "P", "element_id": 5,
                              "wx": 1., "wy": 0., "wz": 0.})
        case = {"type": "Staged Analysis", "loads": [["P", 1.]],
                "staged_initial_active": ["elements:5"]}
        model = StageModel(raw, case)
        stage = new_stage("Remove")
        stage["actions"] = [{"op": "remove", "targets": ["elements:5"]}]
        snapshot, _ = model.apply(stage)
        self.assertEqual(len(snapshot["loads"]), 1)
        self.assertEqual(snapshot["loads"][0]["type"], "nodal")

    def test_shell_stresses_use_snapshot_thickness(self):
        result = {"shell_forces": {"1": [{"F11": 125., "M11": 2., "V13": 3., "xyz": [0., 0., 0.]}]}}
        raw = {"area_elements": [{"id": 1, "sec_name": "S"}], "area_sections": [
            {"name": "S", "membrane_thickness": .1, "bending_thickness": .2}]}
        _elastic_shell_stresses(result, raw)
        point = result["shell_stresses"]["1"][0]
        self.assertAlmostEqual(point["membrane_11"], 1250.)
        self.assertAlmostEqual(point["bending_face_amplitude_11"], 300.)
        self.assertAlmostEqual(point["average_shear_13"], 15.)

    def test_invalid_edits_reject_complete_plan_before_execution(self):
        variants = [
            {"op": "activate", "targets": ["links:99"]},
            {"op": "activate", "targets": ["links:1"]},
            {"op": "support", "node_ids": [10], "restraints": [True] * 5},
            {"op": "load", "id": "missing", "remove": True},
            {"op": "property", "targets": ["links:1"], "link": {"stiffness": [-1.] * 6}},
            {"op": "property", "targets": ["links:1"], "area": {"thickness": .1}},
            {"op": "duration", "days": 7},
            {"op": "pattern", "name": "P", "factor": float("nan")},
        ]
        for action in variants:
            with self.subTest(action=action):
                raw, case = staged_raw()
                case["stages"][2]["actions"] = [action]
                with self.assertRaises(ValueError):
                    plan_staged_case(raw, case)

    def test_saved_loads_are_validated_and_coordinates_normalized(self):
        raw = bar_model()
        raw["loads"] = [{"type": "member_dist", "pattern": "P", "element_id": 5,
                         "wx": 0., "wy": 0., "wz": -10., "coord": "global"}]
        case = {"type": "Staged Analysis", "loads": [["P", 1.]],
                "staged_initial_active": ["elements:5"], "stages": [new_stage()]}
        self.assertEqual(plan_staged_case(raw, case)[0][1]["loads"][0]["coord"], "Global")
        raw["loads"][0]["load_type"] = "Moment"
        with self.assertRaisesRegex(ValueError, "Distributed member moments"):
            plan_staged_case(raw, case)
        raw["loads"][0]["load_type"] = "Force"
        raw["loads"][0].update(distances=[0., 1.], magnitudes=[-10., -20.],
                                load_direction="Invalid")
        with self.assertRaisesRegex(ValueError, "Unknown distributed load direction"):
            plan_staged_case(raw, case)

    def test_ordinary_combinations_reject_staged_result_model_ambiguity(self):
        from core.staged_analysis import validate_staged_combination_dependencies
        model = project_model()
        case = LoadCase("Assembly", "Staged Analysis")
        model.load_cases[case.name] = case
        combo = LoadCombination("Mix")
        combo.cases = [("Assembly", 1.)]
        with self.assertRaisesRegex(ValueError, "Staged Analysis"):
            validate_staged_combination_dependencies(model.load_cases, {"Mix": combo})
        with self.assertRaisesRegex(ValueError, "Staged Analysis"):
            ModelAdapter(lambda: model).create("load_combos", "LoadCombination", name="Mix", cases=combo.cases)
        self.assertNotIn("Mix", model.load_combos)

    def test_save_load_clone_and_undo_preserve_nested_stages(self):
        model = project_model()
        case = LoadCase("Assembly", "Staged Analysis")
        case.loads = [("P", 1.)]
        case.staged_initial_active = ["elements:1"]
        case.stages = [new_stage("Loaded")]
        model.add_load_case(case)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.mf"
            with contextlib.redirect_stdout(io.StringIO()):
                model.save_to_file(str(path))
                reopened = StructuralModel("reopened")
                reopened.load_from_file(str(path))
            self.assertEqual(reopened.load_cases[case.name].stages, case.stages)
        adapter = ModelAdapter(lambda: model)
        with contextlib.redirect_stdout(io.StringIO()):
            adapter.clone('load_cases["Assembly"]', "Copied")
        model.load_cases["Copied"].stages[0]["name"] = "Separate"
        self.assertEqual(case.stages[0]["name"], "Loaded")
        identity = id(case)
        _, before, after = commit_edit(model, lambda candidate:
            setattr(candidate.load_cases["Assembly"], "stages", [new_stage("Changed")]))
        before.apply(model)
        self.assertEqual(id(model.load_cases["Assembly"]), identity)
        self.assertEqual(case.stages[0]["name"], "Loaded")
        after.apply(model)
        self.assertEqual(case.stages[0]["name"], "Changed")

    def test_api_create_and_invalid_update_are_atomic(self):
        model = project_model()
        adapter = ModelAdapter(lambda: model)
        with contextlib.redirect_stdout(io.StringIO()):
            adapter.create("load_cases", "LoadCase", name="Assembly", case_type="Staged Analysis",
                           loads=[["P", 1.]], staged_initial_active=["elements:1"], stages=[new_stage()])
            before = copy.deepcopy(model.load_cases["Assembly"].stages)
            with self.assertRaises(ValueError):
                adapter.update('load_cases["Assembly"]', stages=[])
        self.assertEqual(model.load_cases["Assembly"].stages, before)

    def test_staged_api_solve_uses_existing_session_and_selected_case(self):
        from core.api import engine
        model = project_model()
        case = LoadCase("Assembly", "Staged Analysis")
        case.loads = [("P", 1.)]
        case.staged_initial_active = ["elements:1"]
        case.stages = [new_stage("Loaded")]
        model.add_load_case(case)
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            model.active_project_dir = directory
            model.active_model_path = str(Path(directory) / "Stages.mf")
            with patch.object(engine, "_active_model", model):
                self.assertTrue(engine.solve_model(model, "Assembly"))
                self.assertIs(engine.get_active_model(), model)
            result = json.loads(Path(model.active_results_path).read_text(encoding="utf-8"))
            self.assertEqual(result["info"]["case_name"], "Assembly")
            self.assertAlmostEqual(result["displacements"]["2"][0], .1)


class StagedExecutionTests(unittest.TestCase):
    def run_raw(self, raw, callback=None, cancel_check=None):
        with tempfile.TemporaryDirectory() as directory:
            path, out = Path(directory) / "model.mf", Path(directory) / "model_Assembly_results.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                ok = run_staged_analysis(str(path), str(out), "Assembly", callback, cancel_check)
            return ok, json.loads(out.read_text(encoding="utf-8"))

    def test_real_both_backend_sequence_snapshots_and_increments(self):
        for backend in ("native", "opensees"):
            with self.subTest(backend=backend):
                raw, _ = staged_raw(backend)
                original = copy.deepcopy(raw)
                ok, output = self.run_raw(raw)
                self.assertTrue(ok, output.get("error"))
                self.assertEqual(output["status"], "SUCCESS")
                stages = output["stages"]
                self.assertEqual(len(stages), 3)
                self.assertAlmostEqual(stages[0]["results"]["displacements"]["10"][0], .1)
                self.assertAlmostEqual(stages[1]["results"]["displacements"]["10"][0], .1)
                self.assertAlmostEqual(stages[2]["results"]["displacements"]["10"][0], .125)
                self.assertAlmostEqual(stages[2]["increment"]["displacements"]["10"][0], .025)
                self.assertEqual(len(stages[0]["model_snapshot"]["links"]), 1)
                self.assertEqual(len(stages[2]["model_snapshot"]["links"]), 2)
                self.assertEqual(raw, original)

    def test_mechanism_failure_preserves_accepted_earlier_stages(self):
        for backend in ("native", "opensees"):
            raw, case = staged_raw(backend)
            case["stages"][1]["actions"] = [{"op": "remove", "targets": ["links:1"]}]
            ok, result = self.run_raw(raw)
            self.assertFalse(ok)
            self.assertEqual(result["status"], "FAILED")
            self.assertEqual(len(result["stages"]), 1)
            self.assertAlmostEqual(result["stages"][0]["results"]["displacements"]["10"][0], .1)

    def test_cancellation_keeps_atomic_checkpoint_and_stops_later_stages(self):
        raw, _ = staged_raw()
        stop = False
        def callback(message, percent):
            nonlocal stop
            if "Stage 2/" in message:
                stop = True
        ok, result = self.run_raw(raw, callback, lambda: stop)
        self.assertFalse(ok)
        self.assertEqual(result["status"], "CANCELLED")
        self.assertEqual(len(result["stages"]), 1)

    def test_process_cancel_marks_last_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            checkpoint = {"status": "RUNNING", "info": {"type": "Staged Analysis"},
                          "stages": [{"id": "accepted"}], "next_stage": 2}
            path.write_text(json.dumps(checkpoint), encoding="utf-8")
            mark_staged_cancelled(str(path))
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "CANCELLED")
            self.assertEqual(data["stages"], checkpoint["stages"])

    def test_whole_sequence_preflight_preserves_no_false_accepted_states(self):
        raw, case = staged_raw()
        case["stages"][-1]["actions"] = [{"op": "activate", "targets": ["tendons:100"]}]
        ok, result = self.run_raw(raw)
        self.assertFalse(ok)
        self.assertEqual(result["stages"], [])

    def test_real_solver_subprocess_dispatch_and_progress(self):
        from examples.staged_springs import build_model
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            path, out = directory / "model.mf", directory / "model_Assembly_results.json"
            payload, channel = directory / "payload.json", directory / "channel.log"
            path.write_text(json.dumps(build_model("native")), encoding="utf-8")
            payload.write_text(json.dumps({"input_path": str(path), "output_path": str(out),
                "case_type": "Staged Analysis", "case_name": "Assembly"}), encoding="utf-8")
            process = subprocess.run([sys.executable, "-B", "app/solver_process.py", str(payload), str(channel)],
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
            messages = [json.loads(line) for line in channel.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(messages[-1]["ok"], messages[-1])
            self.assertTrue(any("Stage 2/3" in text for message in messages if message["t"] == "p"
                                for text, _ in message["items"]))
            result = json.loads(out.read_text(encoding="utf-8"))
            self.assertAlmostEqual(result["stages"][-1]["results"]["link_forces"]["2"][0], 25.)

    def test_arbitrary_output_filename_does_not_overwrite_results_with_matrices(self):
        raw, _ = staged_raw()
        with tempfile.TemporaryDirectory() as directory:
            path, out = Path(directory) / "model.mf", Path(directory) / "output.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(run_staged_analysis(str(path), str(out), "Assembly"))
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["status"], "SUCCESS")
            self.assertTrue((Path(directory) / "output_matrices.json").exists())

    def test_killed_real_solver_keeps_accepted_stage_checkpoint(self):
        raw, _ = staged_raw()
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            path, out, ready = directory / "model.mf", directory / "model_results.json", directory / "ready"
            path.write_text(json.dumps(raw), encoding="utf-8")
            script = (
                "import sys,time; from pathlib import Path; "
                "from core.solver.staged_analysis import run_staged_analysis\n"
                "def callback(message,percent):\n"
                "    if 'Stage 2/' in message:\n"
                "        Path(sys.argv[3]).write_text('ready'); time.sleep(20)\n"
                "run_staged_analysis(sys.argv[1],sys.argv[2],'Assembly',callback)\n")
            process = subprocess.Popen([sys.executable, "-B", "-c", script, str(path), str(out), str(ready)],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 10
                while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(ready.exists(), "Solver did not reach its second-stage checkpoint")
                process.terminate()
                process.communicate(timeout=5)
                mark_staged_cancelled(str(out))
                result = json.loads(out.read_text(encoding="utf-8"))
                self.assertEqual(result["status"], "CANCELLED")
                self.assertEqual(len(result["stages"]), 1)
                self.assertAlmostEqual(result["stages"][0]["results"]["displacements"]["10"][0], .1)
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)
