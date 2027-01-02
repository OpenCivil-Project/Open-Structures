"""Pure checks of future mesh/stop orchestration; no analysis or model writes."""
from __future__ import annotations

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
import build_peer_models_v3 as previous
import build_peer_models_v4 as builder
import tune_peer_models_v5 as tuner


def record(curve=.1, energy=.01, complete=True, coverage=1.0, name="trial.mf"):
    return {"path": Path(name), "params": {}, "metrics": {
        "complete": complete, "coverage": coverage, "curve_error": curve,
        "energy_error": energy, "objective": max(curve, energy) if curve is not None else None}}


class UserStopTests(unittest.TestCase):
    def test_only_strict_complete_fully_covered_target(self):
        for curve, complete, coverage, expected in [
            (.049, True, 1.0, True), (.05, True, 1.0, False),
            (.01, False, 1.0, False), (.01, True, .99, False),
            (None, True, 1.0, False), (float("nan"), True, 1.0, False),
            (False, True, 1.0, False), (-.01, True, 1.0, False),
        ]:
            with self.subTest(curve=curve, complete=complete, coverage=coverage):
                self.assertEqual(tuner.full_curve_target_reached(record(curve, complete=complete, coverage=coverage)["metrics"]), expected)

    def test_target_is_kept_even_with_larger_energy_error(self):
        reached, lower_energy = record(.04, .5), record(.1, .001)
        self.assertIs(tuner.select_record([lower_energy, reached]), reached)

    def test_aliases_and_exact_skip_label_ignore_preparatory_files(self):
        reached = record(.04, .12)
        reached.update(params={"concrete_model": "Concrete04", "steel_model": "ReinforcingSteel"}, analysis_attempted=True)
        prepared = record(.2, .1, name="prepared.mf")
        prepared["params"] = {"concrete_model": "Concrete02", "steel_model": "Steel02"}
        status, captured = {}, []
        with patch.object(tuner, "new_json", side_effect=lambda path, data: captured.append(data)):
            tuner.write_user_threshold_skips([prepared, reached], status, PEER / "nonexistent_test_trial_folder")
        self.assertTrue(status["early_success"])
        self.assertEqual(status["user_threshold_skip_status"], "user_requested_early_success_skip")
        self.assertIn("Concrete02", status["unattempted_materials"]["concrete"])
        self.assertIn("Steel02", status["unattempted_materials"]["steel"])
        self.assertNotIn("Concrete04", status["unattempted_materials"]["concrete"])
        self.assertEqual(captured[0]["material_entries"]["steel"]["Steel02"]["status"], tuner.USER_SKIP_STATUS)
        self.assertFalse(captured[0]["analysis_attempted_for_skipped_laws"])

    def test_cloned_functions_have_new_controls(self):
        self.assertIs(tuner.tune.__globals__, vars(tuner))
        self.assertIs(tuner.worker.__globals__, vars(tuner))
        self.assertEqual(tuner.tune.__defaults__, (25, 1800, 120))
        self.assertEqual(tuner.WORKER.name, "run_peer_trial_compact_v3.py")
        self.assertEqual(tuner.MODEL_BUILDER_MODULE, "build_peer_models_v4")
        self.assertIn("RUNTIME_POLICY_v2.txt", tuner.read_feature_requirements())

    def test_higher_analysis_limit_rejected_before_work(self):
        with self.assertRaises(ValueError):
            tuner.tune(PEER / "Gill et al. 1979, No. 1 (Rectangular)", trial_timeout=121)


class MeshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = PEER / "Gill et al. 1979, No. 1 (Rectangular)"
        cls.specimen = builder.load_specimen(cls.folder)
        cls.old = previous.build_model(cls.folder)
        cls.coarse = builder.build_model(cls.folder)

    def test_fresh_default12_preserves_source_model_physics(self):
        self.assertEqual(self.coarse["peer_validation"]["trial_parameters"]["fiber_size_ratio"], 12)
        # The only emitted analysis-setting change is mesh resolution.
        left, right = copy.deepcopy(self.old), copy.deepcopy(self.coarse)
        left.pop("peer_validation")
        right.pop("peer_validation")
        self.assertEqual(tuner.differences(left, right), ["loadcases.Cyclic.opensees.fiber_size_ratio"])
        self.assertEqual(builder.planned_fiber_count(self.old, 16)["total_fibers_per_section"], 297)
        self.assertEqual(builder.planned_fiber_count(self.coarse, 12)["total_fibers_per_section"], 200)
        self.assertEqual(self.coarse["peer_validation"]["source_hashes"], self.old["peer_validation"]["source_hashes"])

    def test_dense_resume_pilot_changes_only_resolution(self):
        params = builder.parameter_defaults(self.specimen)
        params["fiber_size_ratio"] = 16
        data = builder.build_model(self.folder, params)
        old = record(.1, .01)
        old.update(params=params, data=data)
        pilot = tuner.mesh_performance_pilot(old, builder)
        self.assertEqual(pilot["changed_value"], 12)
        changed = tuner.one_change(params, "fiber_size_ratio", pilot["changed_value"])
        self.assertEqual(tuner.differences(params, changed), ["fiber_size_ratio"])
        self.assertEqual(builder.build_model(self.folder, params)["peer_validation"]["trial_parameters"], params)

    def test_no_pilot_for_success_or_already_coarse(self):
        data = self.coarse
        coarse = record(.1)
        coarse.update(params=data["peer_validation"]["trial_parameters"], data=data)
        self.assertIsNone(tuner.mesh_performance_pilot(coarse, builder))
        successful = record(.01)
        successful.update(params=self.old["peer_validation"]["trial_parameters"], data=self.old)
        self.assertIsNone(tuner.mesh_performance_pilot(successful, builder))


if __name__ == "__main__":
    unittest.main()
