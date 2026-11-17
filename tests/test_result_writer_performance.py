"""Large histories use compact JSON without changing saved result content."""
import copy
import importlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SOLVER_DIR = Path(__file__).resolve().parents[1] / "core/solver/linear_static"
sys.path.insert(0, str(SOLVER_DIR))
writer_module = importlib.import_module("core.solver.linear_static.result_writer")
sys.path.remove(str(SOLVER_DIR))
ResultWriter = writer_module.ResultWriter


class ResultWriterPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "result.json"
        self.results = {
            "displacements": {1: [-0.0, 1.25, 0.0, 0.0, 0.0, 0.0]},
            "reactions": {1: [2.0, 0.0, 0.0, 0.0, 0.0, 0.0]},
            "restrained_nodes": [1],
            "base_reaction": {"Fx": 2.0},
        }

    def _expected(self, info=None, **extra):
        return {
            "status": "SUCCESS", "info": info or {},
            "restrained_nodes": self.results["restrained_nodes"],
            "displacements": self.results["displacements"],
            "reactions": self.results["reactions"],
            "base_reaction": self.results["base_reaction"], **extra,
        }

    def _write(self, info=None, **options):
        self.assertTrue(ResultWriter(str(self.path)).write_results(self.results, info, **options))
        return self.path.read_text()

    def test_small_file_keeps_exact_pretty_bytes_and_optional_fields(self):
        self.results["shell_forces"] = {1: [3.0, -0.0]}
        self.results["opensees_forces"] = {1: {"end": [-0.0, 4.0]}}
        states = [{"step": 1, "displacements": {1: [0.0, -0.0]}}]
        hinges = {"1": {"d": [0.0, -0.0, 2.5], "Lh": 0.1}}
        mass = {1: [10.0, 10.0]}
        info = {"type": "Nonlinear Static", "notes": "Çevrim İstanbul"}
        expected = self._expected(info, assembled_mass=mass,
                                  shell_forces=self.results["shell_forces"],
                                  opensees_forces=self.results["opensees_forces"],
                                  saved_states=states, hinge_states=hinges)
        text = self._write(info, assembled_mass=mass, saved_states=states, hinge_states=hinges)
        self.assertEqual(self.path.read_bytes(), json.dumps(expected, indent=4).replace("\n", os.linesep).encode())
        self.assertEqual(text, json.dumps(expected, indent=4))

    def test_few_nodes_large_final_fiber_payload_selects_compact(self):
        hinges = {"1:1:1": {"fiber_stress": [1.125] * 20001, "fiber_strain": [-0.0] * 100}}
        text = self._write(hinge_states=hinges)
        self.assertNotIn("\n", text)
        self.assertEqual(json.loads(text), json.loads(json.dumps(self._expected(hinge_states=hinges))))

    def test_every_section_history_counts_without_saved_node_states(self):
        info = {"opensees_hinge_history": {"1:1:1": {"steps": list(range(10001)),
                                                    "d": [[-0.0, 0.5, 1.5]] * 10001}}}
        before = copy.deepcopy(info)
        text = self._write(info)
        self.assertNotIn("\n", text)
        self.assertEqual(json.loads(text), json.loads(json.dumps(self._expected(info))))
        self.assertEqual(info, before)

    def test_compact_preserves_scalar_types_key_conversion_and_signed_zero(self):
        values = {"integer": 1, "float": 1.0, "bool": True, "null": None,
                  "positive_zero": 0.0, "negative_zero": -0.0,
                  "nan": float("nan"), "infinity": float("inf"),
                  "negative_infinity": float("-inf"), "unicode": "İstanbul Ç α 中文",
                  "keys": {False: "bool", None: "none", 4: "int", 2.5: "float", "4": "str"},
                  "many_keys": {**{i: i for i in range(70)}, "4": "later duplicate JSON key"},
                  "large": [0.0] * 20001}
        text = self._write(values)
        actual = json.loads(text)
        expected = json.loads(json.dumps(self._expected(values), indent=4))
        # Re-encoding preserves ordering, scalar types, NaN/Infinity and -0.0.
        self.assertEqual(json.dumps(actual, separators=(",", ":")),
                         json.dumps(expected, separators=(",", ":")))
        self.assertIs(type(actual["info"]["integer"]), int)
        self.assertIs(type(actual["info"]["float"]), float)
        self.assertIs(type(actual["info"]["bool"]), bool)
        self.assertEqual(math.copysign(1, actual["info"]["negative_zero"]), -1.0)

    def test_count_stops_at_limit_and_does_not_copy_sequence(self):
        class LimitedList(list):
            inspected = 0

            def __iter__(self):
                for value in super().__iter__():
                    self.inspected += 1
                    if self.inspected > 20:
                        raise AssertionError("scanned beyond the count limit")
                    yield value

        values = LimitedList(range(1000))
        self.assertEqual(writer_module._bounded_result_items(values, limit=20), 21)
        self.assertEqual(values.inspected, 20)

    def test_shared_values_are_counted_for_each_written_occurrence(self):
        values = [1.0, 2.0]
        self.assertEqual(writer_module._bounded_result_items([values, values]), 7)

    def test_legacy_large_node_estimate_does_not_scan_histories(self):
        self.results["displacements"] = {i: [0.0] * 6 for i in range(20001)}
        with patch.object(writer_module, "_bounded_result_items", side_effect=AssertionError("unneeded scan")):
            text = self._write()
        self.assertNotIn("\n", text)

    def test_circular_and_nonserializable_payloads_keep_E401_errors(self):
        cycle = []
        cycle.append(cycle)
        self.assertEqual(writer_module._bounded_result_items(cycle), 0)
        for info in ({"cycle": cycle}, {"value": object()}, {"large": [0.0] * 20001, "value": object()}):
            with self.subTest(info=list(info)):
                with self.assertRaises(writer_module.SolverException) as caught:
                    self._write(info)
                self.assertEqual(caught.exception.error_code, "E401")
        with self.assertRaises(writer_module.SolverException) as caught:
            ResultWriter(str(self.path / "missing.json")).write_results(self.results)
        self.assertEqual(caught.exception.error_code, "E401")


if __name__ == "__main__":
    unittest.main()
