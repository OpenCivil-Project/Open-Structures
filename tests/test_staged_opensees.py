"""Real OpenSees domain probes and analytical staged equilibrium checks."""
import copy
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import openseespy.opensees as ops

from core.staged_analysis import StageModel, new_stage
from core.opensees_port.os_staged import OpenSeesStagedBackend, validate_opensees_stage


def spring_model(two_nodes=False):
    nodes = [{"id": 7, "x": 0., "y": 0., "z": 0., "restraints": [False] * 6}]
    if two_nodes:
        nodes.append({"id": 51, "x": 1., "y": 0., "z": 0., "restraints": [False] * 6})
    return {"info": {"active_dofs": [True, False, False, False, False, False]},
            "nodes": nodes, "materials": [], "sections": [], "elements": [],
            "load_patterns": [{"name": "P", "sw_mult": 0.}], "loads": [],
            "load_cases": [], "constraints": [],
            "links": [{"id": 11, "nodes": [7], "prop_name": "K"},
                      {"id": 93, "nodes": [51 if two_nodes else 7], "prop_name": "K"}],
            "link_properties": [{"name": "K", "stiffness": np.diag([1000., 0, 0, 0, 0, 0]).tolist()}]}


def load(value, node=7, identity="L"):
    return {"op": "load", "id": identity,
            "value": {"type": "nodal", "node_id": node, "pattern": "P", "fx": value}}


def frame_model():
    raw = spring_model()
    raw["links"] = []
    raw["nodes"] = [{"id": 7, "x": 0., "y": 0., "z": 0., "restraints": [True] * 6},
                    {"id": 51, "x": 1., "y": 0., "z": 0., "restraints": [False] + [True] * 5}]
    raw["materials"] = [{"name": "E", "E": 1000., "G": 400., "nu": .25, "rho": 0.}]
    raw["sections"] = [{"name": "S", "mat_name": "E", "properties": {
        "A": 1., "J": 1., "I22": 1., "I33": 1., "As2": 1., "As3": 1.}}]
    raw["elements"] = [{"id": 11, "n1_id": 7, "n2_id": 51, "sec_name": "S"},
                       {"id": 93, "n1_id": 7, "n2_id": 51, "sec_name": "S"}]
    return raw


class OpenSeesStagedTests(unittest.TestCase):
    def tearDown(self):
        ops.wipe()

    def sequence(self, raw, initial, stages):
        model = StageModel(raw, {"name": "S", "type": "Staged Analysis", "loads": [["P", 1]],
                                 "staged_initial_active": initial, "stages": stages})
        backend = OpenSeesStagedBackend(raw)
        results = []
        state = None
        previous = None
        for stage in stages:
            snapshot, transition = model.apply(stage)
            transition["previous_snapshot"] = previous
            result, state, _ = backend.solve_stage(snapshot, stage, state, transition)
            results.append(copy.deepcopy(result))
            previous = snapshot
        return results

    def test_true_spring_stress_free_installation(self):
        stages = [new_stage("Load first"), new_stage("Install second"), new_stage("Add load")]
        stages[0]["actions"] = [load(100)]
        stages[1]["actions"] = [{"op": "activate", "targets": ["links:93"]}]
        stages[2]["actions"] = [load(150)]
        result = self.sequence(spring_model(), ["links:11"], stages)
        self.assertAlmostEqual(result[0]["link_forces"]["11"][6], 100.)
        self.assertAlmostEqual(result[1]["link_forces"]["11"][6], 100.)
        self.assertAlmostEqual(result[1]["link_forces"]["93"][6], 0.)
        self.assertAlmostEqual(result[2]["link_forces"]["11"][6], 125.)
        self.assertAlmostEqual(result[2]["link_forces"]["93"][6], 25.)
        self.assertAlmostEqual(result[2]["base_reaction"]["Fx"], -150.)
        simultaneous = self.sequence(spring_model(), ["links:11", "links:93"], [dict(new_stage(), actions=[load(150)])])
        self.assertAlmostEqual(simultaneous[0]["link_forces"]["11"][6], 75.)

    def test_loaded_removal_and_reinstallation(self):
        stages = [dict(new_stage(), actions=[load(100)]),
                  dict(new_stage(), actions=[{"op": "remove", "targets": ["links:93"]}]),
                  dict(new_stage(), actions=[{"op": "activate", "targets": ["links:93"]}])]
        results = self.sequence(spring_model(), ["links:11", "links:93"], stages)
        self.assertAlmostEqual(results[0]["displacements"]["7"][0], .05)
        self.assertAlmostEqual(results[1]["displacements"]["7"][0], .1)
        self.assertAlmostEqual(results[2]["link_forces"]["93"][6], 0.)

    def test_support_installation_movement_and_removal(self):
        stages = [dict(new_stage(), actions=[load(100)]),
                  dict(new_stage(), actions=[{"op": "support", "node_ids": [7], "restraints": [True] + [False] * 5}]),
                  dict(new_stage(), actions=[load(150)]),
                  dict(new_stage(), actions=[{"op": "support", "node_ids": [7], "restraints": [False] * 6}])]
        results = self.sequence(spring_model(), ["links:11"], stages)
        self.assertAlmostEqual(results[1]["displacements"]["7"][0], .1)
        self.assertAlmostEqual(results[2]["displacements"]["7"][0], .1)
        self.assertAlmostEqual(results[2]["base_reaction"]["Fx"], -150.)
        self.assertAlmostEqual(results[3]["displacements"]["7"][0], .15)

    def test_elastic_property_update_retains_installed_strain(self):
        stages = [dict(new_stage(), actions=[load(100)]),
                  dict(new_stage(), actions=[{"op": "activate", "targets": ["links:93"]}]),
                  dict(new_stage(), actions=[load(150)]),
                  dict(new_stage(), actions=[{"op": "property", "targets": ["links:93"],
                                             "link": {"stiffness": [2000., 0, 0, 0, 0, 0]}}])]
        results = self.sequence(spring_model(), ["links:11"], stages)
        self.assertAlmostEqual(results[-1]["displacements"]["7"][0], 350. / 3000.)
        self.assertAlmostEqual(results[-1]["link_forces"]["93"][6], 100. / 3.)
        self.assertAlmostEqual(results[2]["link_forces"]["93"][6], 25.)

    def test_affine_diaphragm_installation_and_removal(self):
        raw = spring_model(two_nodes=True)
        raw["info"]["active_dofs"] = [True] * 6
        for node in raw["nodes"]:
            node["restraints"] = [False, False, True, True, True, False]
        raw["link_properties"][0]["stiffness"] = np.diag([1000., 1000., 0, 0, 0, 1000.]).tolist()
        stages = [dict(new_stage(), actions=[load(100), load(50, 51, "M")]),
                  dict(new_stage(), actions=[{"op": "constraint", "name": "D", "axis": "Z", "node_ids": [7, 51]}]),
                  dict(new_stage(), actions=[load(150)]),
                  dict(new_stage(), actions=[{"op": "constraint", "name": "D", "remove": True}])]
        results = self.sequence(raw, ["links:11", "links:93"], stages)
        self.assertAlmostEqual(results[1]["displacements"]["7"][0], .1)
        self.assertAlmostEqual(results[1]["displacements"]["51"][0], .05)
        self.assertAlmostEqual(results[2]["displacements"]["7"][0], .125)
        self.assertAlmostEqual(results[2]["displacements"]["51"][0], .075)
        self.assertAlmostEqual(results[3]["displacements"]["7"][0], .15)
        self.assertAlmostEqual(results[3]["displacements"]["51"][0], .05)

    def test_unstable_loaded_disconnected_node_rejected(self):
        with self.assertRaisesRegex(ValueError, "Loaded disconnected"):
            self.sequence(spring_model(), [], [dict(new_stage(), actions=[load(100)])])

    def test_nonlinear_spring_continuation_uses_existing_driver(self):
        stages = [dict(new_stage(), method="Nonlinear Static", actions=[load(100)]),
                  dict(new_stage(), method="Nonlinear Static", actions=[{"op": "activate", "targets": ["links:93"]}]),
                  dict(new_stage(), method="Nonlinear Static", actions=[load(150)])]
        result = self.sequence(spring_model(), ["links:11"], stages)
        self.assertAlmostEqual(result[-1]["link_forces"]["11"][6], 125.)
        self.assertAlmostEqual(result[-1]["link_forces"]["93"][6], 25.)

    def test_unavailable_families_and_history_changes_preflight(self):
        raw = spring_model()
        stage = new_stage()
        raw["load_cases"] = [{"name": "__staged__", "type": "Linear Static", "loads": []}]
        raw["area_elements"] = [{"id": 10}]
        with self.assertRaisesRegex(ValueError, "area_elements"):
            validate_opensees_stage(raw, stage, {}, False)
        raw["area_elements"] = []
        previous = copy.deepcopy(raw)
        previous["load_cases"][0]["geom_nonlin"] = "P-Delta"
        with self.assertRaisesRegex(ValueError, "linear-after-nonlinear"):
            validate_opensees_stage(raw, stage, {"previous_snapshot": previous}, True)

    def test_timoshenko_frame_activation_retains_original_reference(self):
        stages = [dict(new_stage(), actions=[load(100, 51)]),
                  dict(new_stage(), actions=[{"op": "activate", "targets": ["elements:93"]}]),
                  dict(new_stage(), actions=[load(150, 51)])]
        results = self.sequence(frame_model(), ["elements:11"], stages)
        self.assertAlmostEqual(results[1]["displacements"]["51"][0], .1)
        self.assertAlmostEqual(results[1]["opensees_forces"]["93"]["end_forces"][6], 0.)
        self.assertAlmostEqual(results[2]["opensees_forces"]["11"]["end_forces"][6], 125.)
        self.assertAlmostEqual(results[2]["opensees_forces"]["93"]["end_forces"][6], 25.)
        self.assertAlmostEqual(results[2]["base_reaction"]["Fx"], -150.)

    def test_frame_elastic_property_jump(self):
        stages = [dict(new_stage(), actions=[load(100, 51)]),
                  dict(new_stage(), actions=[{"op": "activate", "targets": ["elements:93"]}]),
                  dict(new_stage(), actions=[load(150, 51)]),
                  dict(new_stage(), actions=[{"op": "property", "targets": ["elements:93"], "material": {"E": 2000.}}])]
        results = self.sequence(frame_model(), ["elements:11"], stages)
        self.assertAlmostEqual(results[-1]["displacements"]["51"][0], 350. / 3000.)
        self.assertAlmostEqual(results[-1]["opensees_forces"]["93"]["end_forces"][6], 100. / 3.)
        self.assertAlmostEqual(results[-1]["base_reaction"]["Fx"], -150.)

    def test_density_changes_selfweight_once(self):
        raw = frame_model()
        raw["nodes"][1]["restraints"] = [True, True, False, True, True, True]
        raw["info"]["active_dofs"] = [True] * 6
        raw["load_patterns"][0]["sw_mult"] = 1.
        raw["materials"][0]["rho"] = 100.
        stages = [new_stage(), new_stage(),
                  dict(new_stage(), actions=[{"op": "property", "targets": ["elements:11"], "material": {"rho": 200.}}])]
        results = self.sequence(raw, ["elements:11"], stages)
        self.assertAlmostEqual(results[0]["base_reaction"]["Fz"], 100.)
        self.assertAlmostEqual(results[1]["base_reaction"]["Fz"], 100.)
        self.assertAlmostEqual(results[2]["base_reaction"]["Fz"], 200.)
        self.assertAlmostEqual(results[2]["displacements"]["51"][2], 2 * results[0]["displacements"]["51"][2])

    def test_node_spring_install_and_property_change_preserve_reference(self):
        raw = spring_model()
        stages = [dict(new_stage(), actions=[load(100)]),
                  dict(new_stage(), actions=[{"op": "support", "node_ids": [7], "restraints": [False] * 6,
                                             "spring_matrix": [1000., 0, 0, 0, 0, 0]}]),
                  dict(new_stage(), actions=[load(150)]),
                  dict(new_stage(), actions=[{"op": "support", "node_ids": [7], "restraints": [False] * 6,
                                             "spring_matrix": [2000., 0, 0, 0, 0, 0]}])]
        results = self.sequence(raw, ["links:11"], stages)
        self.assertAlmostEqual(results[1]["displacements"]["7"][0], .1)
        self.assertAlmostEqual(results[2]["displacements"]["7"][0], .125)
        self.assertAlmostEqual(results[3]["displacements"]["7"][0], 350. / 3000.)
        self.assertAlmostEqual(results[3]["base_reaction"]["Fx"], -150.)

    def test_actual_fiber_history_pdelta_survives_spring_activation(self):
        from tests.test_opensees_python_export import cyclic_column_model
        raw = cyclic_column_model()
        raw["loads"] = []
        raw["elements"][0].update(off_i=[0.] * 3, off_j=[0.] * 3,
                                   end_off_i=0., end_off_j=0., rz_factor=0.)
        raw["links"] = [{"id": 93, "nodes": [2], "prop_name": "K"}]
        raw["link_properties"] = [{"name": "K", "stiffness": np.diag([1e6, 0, 0, 0, 0, 0]).tolist()}]
        stages = []
        for name, force, activate in (("Axial", 0., False), ("Crack", 18000., False),
                                      ("Install", 18000., True), ("Unload", 0., False)):
            stage = new_stage(name)
            stage.update(method="Nonlinear Static", settings={"geom_nonlin": "P-Delta", "opensees": {
                "fiber_size_ratio": 4, "n_int_pts": 3, "load_steps": 10,
                "tolerance": 1e-9, "max_iter": 80, "relax_on_fail": False}})
            stage["actions"] = [{"op": "load", "id": "L", "value": {
                "type": "nodal", "node_id": 2, "pattern": "Force", "fx": force, "fz": -50000.}}]
            if activate:
                stage["actions"].append({"op": "activate", "targets": ["links:93"]})
            stages.append(stage)
        with contextlib.redirect_stdout(io.StringIO()):
            model = StageModel(raw, {"name": "S", "type": "Staged Analysis", "loads": [["Force", 1.]],
                                     "staged_initial_active": ["elements:1"], "stages": stages})
            backend = OpenSeesStagedBackend(raw)
            results = []
            for stage in stages:
                snapshot, transition = model.apply(stage)
                result, _, _ = backend.solve_stage(snapshot, stage, None, transition)
                results.append(copy.deepcopy(result))
        self.assertGreater(results[1]["displacements"]["2"][0], .004)
        self.assertAlmostEqual(results[2]["displacements"]["2"][0], results[1]["displacements"]["2"][0], places=9)
        self.assertAlmostEqual(results[2]["link_forces"]["93"][6], 0., places=5)
        for key in results[1]["hinge_states"]:
            np.testing.assert_allclose(results[1]["hinge_states"][key]["fiber_stress"],
                                       results[2]["hinge_states"][key]["fiber_stress"], rtol=1e-6, atol=1.)
        self.assertGreater(abs(results[3]["displacements"]["2"][0]), 1e-5)
        self.assertAlmostEqual(results[3]["base_reaction"]["Fz"], 50000., places=5)

    def test_imposed_support_movement_applies_once(self):
        stages = [dict(new_stage(), actions=[load(100)]),
                  dict(new_stage(), actions=[{"op": "support", "node_ids": [7],
                                             "restraints": [True] + [False] * 5,
                                             "imposed": [.02, 0, 0, 0, 0, 0]}]), new_stage()]
        results = self.sequence(spring_model(), ["links:11"], stages)
        self.assertAlmostEqual(results[1]["displacements"]["7"][0], .12)
        self.assertAlmostEqual(results[2]["displacements"]["7"][0], .12)
        self.assertAlmostEqual(results[2]["base_reaction"]["Fx"], -100.)

    def test_nonlinear_elastic_frame_property_reference_update(self):
        stages = [dict(new_stage(), method="Nonlinear Static", actions=[load(100, 51)]),
                  dict(new_stage(), method="Nonlinear Static", actions=[{"op": "activate", "targets": ["elements:93"]}]),
                  dict(new_stage(), method="Nonlinear Static", actions=[load(150, 51)]),
                  dict(new_stage(), method="Nonlinear Static", actions=[{"op": "property", "targets": ["elements:93"], "material": {"E": 2000.}}])]
        results = self.sequence(frame_model(), ["elements:11"], stages)
        self.assertAlmostEqual(results[-1]["displacements"]["51"][0], 350. / 3000.)
        self.assertAlmostEqual(results[-1]["opensees_forces"]["93"]["end_forces"][6], 100. / 3.)

    def test_supported_mixed_elastic_methods_preserve_deformation(self):
        stages = [dict(new_stage(), actions=[load(100, 51)]),
                  dict(new_stage(), method="Nonlinear Static", actions=[load(150, 51)]),
                  dict(new_stage(), settings={"frozen_history": True}, actions=[load(200, 51)])]
        results = self.sequence(frame_model(), ["elements:11"], stages)
        self.assertAlmostEqual(results[0]["displacements"]["51"][0], .1)
        self.assertAlmostEqual(results[1]["displacements"]["51"][0], .15)
        self.assertAlmostEqual(results[2]["displacements"]["51"][0], .2)

    def test_actual_fiber_frame_installation_retains_translation_and_rotation(self):
        from tests.test_opensees_python_export import cyclic_column_model
        raw = cyclic_column_model()
        raw["loads"] = []
        raw["elements"][0].update(off_i=[0.] * 3, off_j=[0.] * 3,
                                   end_off_i=0., end_off_j=0., rz_factor=0.)
        new = copy.deepcopy(raw["elements"][0])
        new["id"] = 93
        raw["elements"].append(new)
        settings = {"geom_nonlin": "P-Delta", "opensees": {"fiber_size_ratio": 4,
                    "n_int_pts": 3, "load_steps": 10, "tolerance": 1e-9,
                    "max_iter": 80, "relax_on_fail": False}}
        stage1 = dict(new_stage(), method="Nonlinear Static", settings=settings,
                      actions=[{"op": "load", "id": "L", "value": {
                          "type": "nodal", "node_id": 2, "pattern": "Force", "fx": 18000., "fz": -50000.}}])
        stage2 = dict(new_stage(), method="Nonlinear Static", settings=settings,
                      actions=[{"op": "activate", "targets": ["elements:93"]}])
        with contextlib.redirect_stdout(io.StringIO()):
            model = StageModel(raw, {"name": "S", "type": "Staged Analysis", "loads": [["Force", 1.]],
                                     "staged_initial_active": ["elements:1"], "stages": [stage1, stage2]})
            backend = OpenSeesStagedBackend(raw)
            before_raw, transition = model.apply(stage1)
            before, _, _ = backend.solve_stage(before_raw, stage1, None, transition)
            after_raw, transition = model.apply(stage2)
            after, _, _ = backend.solve_stage(after_raw, stage2, None, transition)
        self.assertGreater(abs(before["displacements"]["2"][4]), .001)
        np.testing.assert_allclose(after["displacements"]["2"], before["displacements"]["2"], atol=1e-10)
        np.testing.assert_allclose(after["opensees_forces"]["93"]["end_forces"], np.zeros(12), atol=1e-5)
        np.testing.assert_allclose(after["opensees_forces"]["1"]["end_forces"],
                                   before["opensees_forces"]["1"]["end_forces"], atol=1e-5)

    def test_ordinary_linear_nonlinear_and_chain_routes_unchanged(self):
        from core.opensees_port.OS_OP import run_opensees_linear_static, run_opensees_nonlinear_static
        raw = frame_model()
        raw["elements"] = raw["elements"][:1]
        raw["loads"] = [{"type": "nodal", "node_id": 51, "pattern": "P", "fx": 100.}]
        raw["load_cases"] = [{"name": "Linear", "type": "Linear Static", "loads": [["P", 1.]]},
                              {"name": "First", "type": "Nonlinear Static", "loads": [["P", 1.]],
                               "opensees": {"load_steps": 2}},
                              {"name": "Next", "type": "Nonlinear Static", "loads": [["P", .5]],
                               "opensees": {"load_steps": 2}, "nl_params": {"continue_from_case": "First"}}]
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            for name, runner, force in (("Linear", run_opensees_linear_static, 100.),
                                        ("First", run_opensees_nonlinear_static, 100.),
                                        ("Next", run_opensees_nonlinear_static, 150.)):
                path = Path(directory) / f"{name}_results.json"
                self.assertTrue(runner(raw, str(path), name))
                result = json.loads(path.read_text())
                self.assertAlmostEqual(result["displacements"]["51"][0], force / 1000.)
                self.assertAlmostEqual(result["base_reaction"]["Fx"], -force)
                self.assertEqual(result["info"]["case_name"], name)
                if name == "Next":
                    self.assertEqual(result["info"]["chain"], ["First", "Next"])

    def test_full_runner_persists_fiber_snapshots_and_failed_stage_checkpoint(self):
        from tests.test_opensees_python_export import cyclic_column_model
        from core.solver.staged_analysis import run_staged_analysis
        raw = cyclic_column_model()
        raw["info"]["analysis_engine"] = "opensees"
        raw["loads"] = []
        raw["elements"][0].update(off_i=[0.] * 3, off_j=[0.] * 3,
                                   end_off_i=0., end_off_j=0., rz_factor=0.)
        settings = {"geom_nonlin": "P-Delta", "opensees": {"fiber_size_ratio": 4,
                    "n_int_pts": 3, "load_steps": 4, "tolerance": 1e-9,
                    "max_iter": 80, "relax_on_fail": False}}
        stage1 = dict(new_stage("Accept axial"), method="Nonlinear Static", settings=settings,
                      actions=[{"op": "load", "id": "L", "value": {
                          "type": "nodal", "node_id": 2, "pattern": "Force", "fz": -50000.}}])
        stage2 = dict(new_stage("Accept lateral"), method="Nonlinear Static", settings=settings,
                      actions=[{"op": "load", "id": "L", "value": {
                          "type": "nodal", "node_id": 2, "pattern": "Force", "fx": 10000., "fz": -50000.}}])
        stage3 = dict(new_stage("Mechanism"), method="Nonlinear Static", settings=settings,
                      actions=[{"op": "remove", "targets": ["elements:1"]}])
        raw["load_cases"] = [{"name": "S", "type": "Staged Analysis", "loads": [["Force", 1.]],
                              "staged_initial_active": ["elements:1"], "stages": [stage1, stage2]}]
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path = Path(directory) / "S.mf"
            output = Path(directory) / "S_results.json"
            path.write_text(json.dumps(raw))
            self.assertTrue(run_staged_analysis(str(path), str(output), "S"))
            saved = json.loads(output.read_text())
            self.assertEqual(saved["status"], "SUCCESS")
            self.assertEqual(len(saved["stages"]), 2)
            self.assertTrue(saved["stages"][0]["results"]["hinge_states"])
            self.assertTrue(saved["stages"][0]["state"]["committed_section_observations"])
            self.assertGreater(saved["stages"][1]["results"]["displacements"]["2"][0], .001)
            raw["load_cases"][0]["stages"].append(stage3)
            path.write_text(json.dumps(raw))
            self.assertFalse(run_staged_analysis(str(path), str(output), "S"))
            failed = json.loads(output.read_text())
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(len(failed["stages"]), 2)
        self.assertEqual(failed["stages"][0]["results"]["hinge_states"], saved["stages"][0]["results"]["hinge_states"])
        self.assertIn("Loaded disconnected", failed["error"]["message"])

    def test_unloaded_floating_linear_and_nonlinear_frames_fail(self):
        raw = frame_model()
        raw["elements"] = raw["elements"][:1]
        raw["nodes"][0]["restraints"] = [False] * 6
        for method in ("Linear Static", "Nonlinear Static"):
            with self.subTest(method=method), self.assertRaisesRegex(RuntimeError, "unstable|converge"):
                self.sequence(raw, ["elements:11"], [dict(new_stage(), method=method)])

    def test_geometry_and_history_settings_reject_before_execution(self):
        raw = frame_model()
        raw["load_cases"] = [{"name": "__staged__", "type": "Nonlinear Static", "loads": []}]
        stage = dict(new_stage(), method="Nonlinear Static")
        raw["load_cases"][0]["geom_nonlin"] = "P-Delta"
        with self.assertRaisesRegex(ValueError, "no geometric stiffness"):
            validate_opensees_stage(raw, stage, {}, False)
        raw["load_cases"][0]["geom_nonlin"] = "None"
        raw["load_cases"][0]["opensees"] = {"load_path_mode": "History Table", "load_history": [1., 0.]}
        with self.assertRaisesRegex(ValueError, "load-factor History Table"):
            validate_opensees_stage(raw, stage, {}, False)
        from tests.test_opensees_python_export import cyclic_column_model
        fiber = cyclic_column_model()
        fiber["load_cases"] = [{"name": "__staged__", "type": "Nonlinear Static", "loads": [],
                                  "geom_nonlin": "P-Delta", "opensees": {"fiber_size_ratio": 4}}]
        previous = copy.deepcopy(fiber)
        fiber["load_cases"][0]["opensees"]["fiber_size_ratio"] = 8
        with self.assertRaisesRegex(ValueError, "unchanged integration"):
            validate_opensees_stage(fiber, stage, {"previous_snapshot": previous}, True)

    def test_varying_distributed_load_and_magnitude_update_are_applied(self):
        raw = frame_model()
        raw["info"]["active_dofs"] = [True] * 6
        raw["nodes"][1]["restraints"] = [False] * 6
        def assignment(magnitudes):
            return {"op": "load", "id": "V", "value": {"type": "member_dist", "element_id": 11,
                    "pattern": "P", "distances": [0., 1.], "magnitudes": magnitudes,
                    "load_direction": "Y", "coord": "Global", "is_relative": True}}
        results = self.sequence(raw, ["elements:11"],
                                [dict(new_stage(), actions=[assignment([10., 20.])]),
                                 dict(new_stage(), actions=[assignment([20., 40.])])])
        self.assertAlmostEqual(results[0]["base_reaction"]["Fy"], -15.)
        self.assertAlmostEqual(results[1]["base_reaction"]["Fy"], -30.)
        self.assertEqual(len(results[0]["opensees_forces"]["11"]["segments"]), 8)
        self.assertAlmostEqual(results[1]["displacements"]["51"][1],
                               2 * results[0]["displacements"]["51"][1])

    def test_multiple_imposed_movements_are_added_once(self):
        support = {"op": "support", "node_ids": [7], "restraints": [True] + [False] * 5,
                   "imposed": [.01, 0, 0, 0, 0, 0]}
        stages = [dict(new_stage(), actions=[load(100)]),
                  dict(new_stage(), actions=[copy.deepcopy(support), copy.deepcopy(support)]), new_stage()]
        results = self.sequence(spring_model(), ["links:11"], stages)
        self.assertAlmostEqual(results[1]["displacements"]["7"][0], .12)
        self.assertAlmostEqual(results[2]["displacements"]["7"][0], .12)

    def test_weak_and_coupled_spring_components_are_never_omitted(self):
        raw = spring_model()
        stage = new_stage()
        raw["load_cases"] = [{"name": "__staged__", "type": "Linear Static", "loads": []}]
        raw["link_properties"][0]["stiffness"][0][1] = 1e-12
        raw["link_properties"][0]["stiffness"][1][0] = 1e-12
        with self.assertRaisesRegex(ValueError, "diagonal elastic"):
            validate_opensees_stage(raw, stage, {}, False)
        raw["links"] = []
        raw["nodes"][0]["spring_matrix"] = np.diag([1000., 1e-7, 0, 0, 0, 0]).tolist()
        with self.assertRaisesRegex(ValueError, "weak stiffness component"):
            validate_opensees_stage(raw, stage, {}, False)


if __name__ == "__main__":
    unittest.main()
