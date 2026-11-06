"""Frozen original-code fixtures for accuracy-preserving solid optimizations."""

import json
import unittest

import numpy as np

from solid_performance_support import (
    FIXTURE_DIR, ORIGINAL_REVISION, assembly_case, assembly_payload,
    result_payload, scalar_assemble, scalar_method_digests, short_run,
)


def assert_norm_close(test, actual, expected, relative=1e-10):
    a, b = np.asarray(actual, dtype=float), np.asarray(expected, dtype=float)
    test.assertEqual(a.shape, b.shape)
    difference = float(np.linalg.norm(a-b))
    scale = float(np.linalg.norm(b))
    test.assertLessEqual(difference, relative*scale,
                         f"relative norm difference {difference/scale if scale else difference:.3g}")


def assert_record_close(test, actual, expected, relative=1e-10, path="record"):
    """Compare schema exactly, and each numeric field by its complete norm."""
    if isinstance(expected, dict):
        test.assertEqual(set(actual), set(expected), path)
        for name, value in expected.items():
            assert_record_close(test, actual[name], value, relative, path+"."+name)
    elif isinstance(expected, list):
        test.assertEqual(len(actual), len(expected), path)
        try:
            values = np.asarray(expected, dtype=float)
        except (TypeError, ValueError):
            values = None
        if values is not None and values.dtype.kind == "f":
            assert_norm_close(test, actual, expected, relative)
        else:
            for i, value in enumerate(expected):
                assert_record_close(test, actual[i], value, relative, path+f"[{i}]")
    elif isinstance(expected, (float, int)) and not isinstance(expected, bool):
        assert_norm_close(test, actual, expected, relative)
    else:
        test.assertEqual(actual, expected, path)


class OriginalSolidOracleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = json.loads((FIXTURE_DIR/"original_records.json").read_text(encoding="utf-8"))
        cls.arrays = np.load(FIXTURE_DIR/"original_arrays.npz", allow_pickle=False)

    @classmethod
    def tearDownClass(cls):
        cls.arrays.close()

    def test_fixture_provenance_records_original_revision_and_source_hashes(self):
        provenance = self.records["provenance"]
        self.assertEqual(provenance["original_revision"], ORIGINAL_REVISION)
        self.assertEqual(len(provenance["sources_sha256"]), 6)
        self.assertTrue(all(len(value) == 64 for value in provenance["sources_sha256"].values()))
        self.assertEqual(provenance["scalar_method_ast_sha256"], scalar_method_digests())

    def test_scalar_and_selected_assembly_match_original_curved_and_history_fixtures(self):
        for curved in (False, True):
            for geometric in (False, True):
                for damaged in (False, True):
                    name = f"{'curved' if curved else 'straight'}_{'tl' if geometric else 'small'}_{'damaged' if damaged else 'virgin'}"
                    for selected in (False, True):
                        with self.subTest(case=name, selected_assembly=selected):
                            solver, u = assembly_case(curved, geometric, damaged)
                            np.testing.assert_array_equal(u, self.arrays[name+"_displacement"])
                            assembled = solver.assemble(u) if selected else scalar_assemble(solver, u)
                            data = assembly_payload(solver, assembled)
                            assert_norm_close(self, data.pop("stiffness"), self.arrays[name+"_stiffness"])
                            assert_norm_close(self, data.pop("force"), self.arrays[name+"_force"])
                            assert_record_close(self, data, self.records["assemblies"][name])

    def test_short_total_lagrangian_damage_rebar_control_runs_match_original_steps(self):
        for line_search in (False,):
            for scalar in (False, True):
                with self.subTest(line_search=line_search, scalar=scalar):
                    solver, result = short_run(line_search, scalar=scalar)
                    actual = result_payload(solver, result)
                    expected = self.records["runs"][f"line_search_{line_search}"]
                    self.assertEqual([step["iterations"] for step in actual["steps"]],
                                     [step["iterations"] for step in expected["steps"]])
                    self.assertEqual(actual["failed_attempts"], expected["failed_attempts"])
                    self.assertEqual(len(actual["steps"]), len(expected["steps"]))
                    for field in ("displacements", "reactions", "external_loads", "load_factor"):
                        assert_norm_close(self, actual[field], expected[field], relative=1e-9)
                    assert_record_close(self, actual["element_results"], expected["element_results"], relative=1e-9)
                    assert_record_close(self, actual["reinforcement_results"], expected["reinforcement_results"], relative=1e-9)


if __name__ == "__main__":
    unittest.main()
