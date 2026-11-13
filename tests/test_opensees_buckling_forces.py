"""Buckling force views must use physical reference loads, never mode amplitudes."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from core.opensees_port import os_buckling
from core.opensees_port.os_force_recovery import recover_member_forces, select_opensees_force_state
from core.solver.linear_static.error_definitions import SolverException
from test_opensees_buckling import column_model, E, WIDTH, DEPTH, LENGTH


class OpenSeesBucklingReferenceForceTests(unittest.TestCase):
    def solve(self, data):
        before = copy.deepcopy(data)
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-forces-") as folder:
            output = Path(folder) / "results.json"
            self.assertTrue(os_buckling.run_opensees_buckling(data, str(output), "BUCKLING"))
            result = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(data, before)
        self.assertEqual(result["status"], "SUCCESS")
        self.assertEqual(result["info"]["buckling_force_state"], "reference")
        self.assertEqual(result["info"]["force_state_label"], "Buckling reference loads (factor 1.0)")
        self.assertIn("arbitrary", result["info"]["force_semantics"])
        self.assertEqual(set(result["displacements"]), {str(node["id"]) for node in data["nodes"]})
        self.assertEqual(result["displacements"], result["buckling_reference_displacements"])
        self.assertTrue(result["mode_shapes"])
        self.assertTrue(result["buckling_mesh"]["mode_shapes"])
        return result

    def test_axial_reference_forces_reactions_and_displacements_are_physical(self):
        data = column_model(segments=8, load=3.0)
        data["load_cases"][0]["loads"] = [["Compression", 2.0]]
        result = self.solve(data)
        self.assertAlmostEqual(result["reactions"]["17"][2], 6.0, places=10)
        self.assertAlmostEqual(result["base_reaction"]["Fz"], 6.0, places=10)
        self.assertIn("17", result["restrained_nodes"])
        self.assertAlmostEqual(result["displacements"]["61"][2], -6 * LENGTH / (E * WIDTH * DEPTH), places=14)
        record = result["opensees_forces"]["53"]
        self.assertEqual(record["schema_version"], 1)
        self.assertEqual(len(record["segments"]), 8)
        forces = recover_member_forces(record, num_stations=31)
        np.testing.assert_allclose(forces["P"], -6.0, atol=1e-10)
        for component in ("V2", "V3", "T", "M2", "M3"):
            np.testing.assert_allclose(forces[component], 0.0, atol=1e-10)
        self.assertEqual(len(record["end_forces"]), 12)

    def test_transverse_reference_force_diagrams_and_end_fbd_satisfy_equilibrium(self):
        data = column_model(segments=12, load=2.0)
        data["loads"][0]["fx"], data["loads"][0]["fy"] = 0.03, -0.04
        result = self.solve(data)
        reaction = result["base_reaction"]
        expected = {"Fx": -0.03, "Fy": 0.04, "Fz": 2.0, "Mx": -0.12, "My": -0.09, "Mz": 0.0}
        for component, value in expected.items():
            self.assertAlmostEqual(reaction[component], value, delta=1e-9)
        record = result["opensees_forces"]["53"]
        values = recover_member_forces(record, num_stations=41)
        np.testing.assert_allclose(values["P"], -2.0, atol=1e-9)
        np.testing.assert_allclose(np.hypot(values["V2"], values["V3"]), 0.05, atol=1e-9)
        self.assertAlmostEqual(np.hypot(values["M2"][0], values["M3"][0]), 0.15, delta=1e-9)
        self.assertAlmostEqual(np.hypot(values["M2"][-1], values["M3"][-1]), 0.0, delta=1e-9)
        end = np.asarray(record["end_forces"])
        np.testing.assert_allclose(end[:3] + end[6:9], 0.0, atol=1e-9)
        np.testing.assert_allclose(end[3:6] + end[9:12] + np.cross([LENGTH, 0.0, 0.0], end[6:9]),
                                   0.0, atol=1e-9)

    def test_reference_force_records_do_not_depend_on_number_of_normalized_modes(self):
        data = column_model(segments=8, load=2.0)
        data["loads"][0]["fx"] = 0.01
        data["load_cases"][0]["num_modes"] = 1
        one = self.solve(data)
        data["load_cases"][0]["num_modes"] = 3
        three = self.solve(data)
        self.assertEqual(one["opensees_forces"], three["opensees_forces"])
        self.assertEqual(one["reactions"], three["reactions"])
        self.assertEqual(one["buckling_reference_displacements"], three["buckling_reference_displacements"])

    def test_replacing_displayed_modes_cannot_replace_reference_forces(self):
        result = self.solve(column_model(segments=8, load=2.0))
        reference = copy.deepcopy(result["buckling_reference_displacements"])
        records = copy.deepcopy(result["opensees_forces"])
        result["displacements"]["61"][2] = 100.0
        self.assertEqual(result["buckling_reference_displacements"], reference)
        result["displacements"] = copy.deepcopy(result["mode_shapes"]["Mode 1"])
        state = select_opensees_force_state(result)
        self.assertEqual(state["opensees_forces"], records)
        np.testing.assert_allclose(recover_member_forces(state["opensees_forces"]["53"])["P"], -2.0, atol=1e-9)
        self.assertEqual(result["buckling_reference_displacements"], reference)

    def test_live_force_capture_and_assembly_preserve_released_offset_reference_state(self):
        data = column_model("pinned_pinned", segments=8, load=2.0)
        data["nodes"][0]["restraints"] = [True] * 6
        data["nodes"][1]["restraints"] = [True, True, False, True, True, True]
        data["elements"][0]["rel_i"][4:6] = [True, True]
        data["elements"][0]["rel_j"][4:6] = [True, True]
        data["elements"][0]["off_i"] = data["elements"][0]["off_j"] = [0.05, 0.0, 0.0]
        data["elements"][0]["beta"] = 37.0
        data["loads"][0]["fx"] = 0.01
        original_capture = os_buckling._BucklingConverter.get_results_dict
        original_assembly = os_buckling._stiffness_pair
        captures = []

        def unchanged(operation, *args, **kwargs):
            ops = os_buckling.ops
            nodes = {tag: list(ops.nodeDisp(tag)) for tag in ops.getNodeTags()}
            forces = {(tag, response): list(ops.eleResponse(tag, response))
                      for tag in ops.getEleTags() for response in ("localForce", "force")}
            clock = ops.getTime()
            result = operation(*args, **kwargs)
            self.assertEqual(ops.getTime(), clock)
            for tag, values in nodes.items():
                np.testing.assert_array_equal(ops.nodeDisp(tag), values)
            for (tag, response), values in forces.items():
                np.testing.assert_array_equal(ops.eleResponse(tag, response), values)
            captures.append(True)
            return result

        def capture(converter):
            return unchanged(original_capture, converter)

        def assemble(*args, **kwargs):
            # Even querying an arm's orientation after preload can corrupt its
            # cached global force. Assembly must use the pre-analysis axes.
            live_response = os_buckling.ops.eleResponse

            def response(tag, name, *values):
                self.assertNotIn(name, ("xaxis", "yaxis", "zaxis"))
                return live_response(tag, name, *values)

            with patch.object(os_buckling.ops, "eleResponse", side_effect=response):
                return unchanged(original_assembly, *args, **kwargs)

        with patch.object(os_buckling._BucklingConverter, "get_results_dict", new=capture), \
                patch.object(os_buckling, "_stiffness_pair", new=assemble):
            result = self.solve(data)
        self.assertEqual(len(captures), 2)
        self.assertTrue(result["opensees_forces"]["53"]["segments"])

    def test_failed_reference_force_capture_cannot_publish_success(self):
        data = column_model(segments=8)
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-forces-invalid-") as folder:
            output = Path(folder) / "results.json"
            with patch("core.opensees_port.os_force_recovery.capture_member_forces",
                       side_effect=ValueError("non-finite reference force response")):
                with self.assertRaises(SolverException) as caught:
                    os_buckling.run_opensees_buckling(data, str(output), "BUCKLING")
            self.assertIn("reference force", str(caught.exception))
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
