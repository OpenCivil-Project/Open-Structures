"""Correct native load_cases schema check; pure tests, no solver/model writes."""
from __future__ import annotations

import copy
import sys
import unittest

sys.dont_write_bytecode = True
from test_peer_tuner_v5 import MeshTests as PreviousMeshTests, UserStopTests
import build_peer_models_v4 as builder


class MeshTests(PreviousMeshTests):
    def test_fresh_default12_preserves_source_model_physics(self):
        self.assertEqual(self.coarse["peer_validation"]["trial_parameters"]["fiber_size_ratio"], 12)
        left, right = copy.deepcopy(self.old), copy.deepcopy(self.coarse)
        left.pop("peer_validation")
        right.pop("peer_validation")
        self.assertEqual(len(left["load_cases"]), len(right["load_cases"]))
        for old_case, new_case in zip(left["load_cases"], right["load_cases"]):
            self.assertEqual(old_case["opensees"]["fiber_size_ratio"], 16)
            self.assertEqual(new_case["opensees"]["fiber_size_ratio"], 12)
            new_case["opensees"]["fiber_size_ratio"] = 16
        self.assertEqual(left, right)
        self.assertEqual(builder.planned_fiber_count(self.old, 16)["total_fibers_per_section"], 297)
        self.assertEqual(builder.planned_fiber_count(self.coarse, 12)["total_fibers_per_section"], 200)
        for field in ("metadata_source", "force_displacement_source", "measured_signed_axial_P_N"):
            self.assertEqual(self.coarse["peer_validation"][field], self.old["peer_validation"][field])


def suite():
    loader = unittest.TestLoader()
    output = unittest.TestSuite()
    output.addTests(loader.loadTestsFromTestCase(UserStopTests))
    output.addTests(loader.loadTestsFromTestCase(MeshTests))
    return output


if __name__ == "__main__":
    result = unittest.TextTestRunner().run(suite())
    raise SystemExit(not result.wasSuccessful())
