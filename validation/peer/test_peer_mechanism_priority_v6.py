"""Source/model/pilot tests only: no solver, disk model or source mutations."""
from __future__ import annotations
import copy
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
import build_peer_models_v4 as prior
import build_peer_models_v6 as builder
import tune_peer_models_v6 as tuner
from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS


class ReportedMechanismTests(unittest.TestCase):
    def test_failure_label_only_and_no_inferred_mechanisms(self):
        # Parser fixtures are not saved as specimen measurements.
        for label, shape, expected in [("Flexure", "rectangular", []),
            ("Shear", "rectangular", ["shear_spring"]),
            ("Flexure-Shear", "rectangular", ["shear_spring"]),
            ("Flexure-Bond", "rectangular", ["bar_slip"]),
            ("Slip", "rectangular", ["bar_slip"]),
            ("No Shear", "rectangular", []), ("Shear", "circular", [])]:
            spec = {"shape": shape, "metadata_sections": {"Test Results": "Failure Type:\t" + label},
                    "p_delta_source": "Shear provided", "comments": "shear/slip mentioned in reference"}
            self.assertEqual(builder.reported_failure_mechanisms(spec)["priority_controls"], expected)

    def test_35_40_fresh_shear_model_and_all_materials_remain_buildable(self):
        for folder_name, label in [("Zhou et al. 1985, No. 806 (Rectangular)", "Flexure-Shear"),
                                   ("Zhou et al. 1987, No. 114-08 (Rectangular)", "Shear")]:
            folder = PEER / folder_name
            spec = builder.load_specimen(folder)
            params = builder.parameter_defaults(spec)
            self.assertEqual(spec["reported_failure_mechanisms"]["failure_type_source"], label)
            self.assertTrue(params["shear_spring"])
            self.assertFalse(params["bar_slip"])
            self.assertEqual(params["concrete_os_params"], {})
            self.assertEqual(params["steel_os_params"], {})
            baseline = builder.build_model(folder)
            # Apart from validation provenance, only the active shear option differs.
            old = prior.build_model(folder)
            new = copy.deepcopy(baseline)
            old.pop("peer_validation")
            new.pop("peer_validation")
            for case in new["load_cases"]:
                self.assertIsNotNone(case["opensees"]["shear_spring"])
                case["opensees"]["shear_spring"] = None
            self.assertEqual(old, new)
            numerical = baseline["peer_validation"]["resolved_model_parameters"]["shear_spring"]
            for name in ("Vy", "Vc", "Vs", "k0", "k_cr"):
                self.assertTrue(math.isfinite(numerical["_auto"][name]))
                self.assertGreater(numerical["_auto"][name], 0)
            for field, laws in (("concrete_model", CONCRETE_MODELS), ("steel_model", STEEL_MODELS)):
                for law in laws:
                    chosen = copy.deepcopy(params)
                    chosen[field] = law
                    model = builder.build_model(folder, chosen)
                    self.assertEqual(model["peer_validation"]["trial_parameters"], chosen)

    def test_explicit_requested_false_is_preserved(self):
        folder = PEER / "Zhou et al. 1985, No. 806 (Rectangular)"
        params = builder.parameter_defaults(builder.load_specimen(folder))
        params["shear_spring"] = False
        model = builder.build_model(folder, params)
        self.assertFalse(model["peer_validation"]["trial_parameters"]["shear_spring"])
        self.assertTrue(all(case["opensees"]["shear_spring"] is None for case in model["load_cases"]))

    def test_pilot_is_one_parameter_and_target_prevents_another_trial(self):
        folder = PEER / "Zhou et al. 1985, No. 806 (Rectangular)"
        spec = builder.load_specimen(folder)
        params = builder.parameter_defaults(spec)
        params["shear_spring"] = False
        parent = {"path": Path("old.mf"), "params": params,
                  "metrics": {"complete": True, "coverage": 1.0, "curve_error": .3, "energy_error": .2}}
        records, calls, artifacts = [parent], [], []
        def variant(name, value, selected):
            child_params = tuner.one_change(selected["params"], name, value)
            self.assertEqual(tuner.differences(selected["params"], child_params), ["shear_spring"])
            calls.append((name, value))
            child = {"path": Path("child.mf"), "params": child_params,
                     "metrics": {"complete": True, "coverage": 1.0, "curve_error": .04, "energy_error": .3}}
            records.append(child)
            return child
        with patch.object(tuner, "new_json", side_effect=lambda path, payload: artifacts.append(payload)):
            tuner.run_reported_mechanism_pilots(spec, builder, records, lambda: parent, variant, PEER)
            tuner.run_reported_mechanism_pilots(spec, builder, records, lambda: parent, variant, PEER)
        self.assertEqual(calls, [("shear_spring", True)])
        self.assertEqual(artifacts[1]["decisions"][0]["status"], "user_requested_early_success_skip")
        self.assertEqual(tuner.select_record(records)["path"], Path("child.mf"))
        self.assertEqual(tuner.tune.__defaults__, (25, 1800, 120))
        self.assertIs(tuner.tune.__globals__, vars(tuner))


if __name__ == "__main__":
    unittest.main()
