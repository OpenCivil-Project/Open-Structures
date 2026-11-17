"""General material-range diagnostics; no solver invocation or calibration."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from core.fiber_validity import (FiberValidityTracker, fiber_strains,
                                loaded_validity, material_strain_limit,
                                section_strain_limits,
                                validity_text)


def section(law="Concrete04", limit=-.01):
    return {"fibers": [{"y": -.1, "z": 0., "area": 1., "material_tag": 7},
                       {"y": .1, "z": 0., "area": 1., "material_tag": 7}],
            "strain_limits": {"materials": {"7": material_strain_limit(
                {"params": {"os_model": law, "epscu": limit, "fct": 0.}}, "core")}}}


class FiberValidityTests(unittest.TestCase):
    def tracker(self, sections):
        tracker = FiberValidityTracker(sections)
        for key, value in sections.items():
            tracker.check_geometry(key, [0., 0., 0.], np.zeros(len(value["fibers"])))
            tracker.observe(key, 0, [0., 0., 0.])
        return tracker

    def test_equality_valid_then_strict_crossing_then_unloading(self):
        tracker = self.tracker({"bottom": section()})
        for step, axial in enumerate((-.01, -.0100000001, 0.), 1):
            tracker.observe("bottom", step, [axial, 0., 0.])
        value = tracker.result()
        self.assertTrue(value["available"])
        self.assertEqual(value["first_exceedance"]["step"], 2)
        self.assertEqual(value["valid_up_to_step"], 1)
        self.assertEqual(validity_text(value), "Valid up to step 1")

    def test_middle_section_crosses_before_ends(self):
        tracker = self.tracker({key: section() for key in ("bottom", "middle", "top")})
        for key in ("bottom", "middle", "top"):
            tracker.observe(key, 1, [0., .2 if key == "middle" else .01, 0.])
        self.assertEqual(tracker.result()["first_exceedance"]["section"], "middle")

    def test_compression_steel_ultimate_even_without_rupture(self):
        item = section()
        item["strain_limits"]["materials"]["7"] = material_strain_limit(
            {"params": {"os_model": "Steel02", "eu": .09, "rupture": False}}, "steel")
        tracker = self.tracker({"bar": item})
        tracker.observe("bar", 1, [-.09, 0., 0.])
        self.assertIsNone(tracker.first)
        tracker.observe("bar", 2, [-.1, 0., 0.])
        self.assertEqual(tracker.first["law"], "Steel02")
        self.assertEqual(tracker.first["step"], 2)

    def test_crushing_epsU_override_and_independent_residual(self):
        for law in ("Concrete01", "Concrete02"):
            p = dict(os_model=law, epscu=-.04, eps20=-.02, fpc=-30e6, epsc0=-.002,
                     fct=2e6, Ec=30e9, et=.001, user={"epsU": -.03})
            self.assertEqual(material_strain_limit({"params": p}, "cover")["limit"], -.03)
            p["user"] = {}
            self.assertEqual(material_strain_limit({"params": p}, "cover")["limit"], -.02)

    def test_laws_without_ultimate_never_borrow_epscu(self):
        for law in ("ConcreteCM", "Concrete06", "Concrete07", "ConcreteD", "ConfinementEnvelope"):
            tracker = self.tracker({"section": section(law)})
            tracker.observe("section", 1, [-1., 0., 0.])
            self.assertFalse(tracker.result()["available"])
            self.assertIsNone(tracker.first)
            self.assertIn(law, tracker.result()["reason"])

    def test_weighted_centroid_and_signs_match_openSees(self):
        fibers = [{"y": 0., "z": -.2, "area": 1.}, {"y": .3, "z": .4, "area": 2.}]
        d = [.001, .02, -.03]
        expected = [.001 - .02 * (0. - .2) - .03 * (-.2 - .2),
                    .001 - .02 * (.3 - .2) - .03 * (.4 - .2)]
        np.testing.assert_allclose(fiber_strains(fibers, d), expected)
        item = section()
        tracker = FiberValidityTracker({"s": item})
        tracker.check_geometry("s", [0., .1, 0.], [.02, .02])
        tracker.observe("s", 0, [0., .1, 0.])
        self.assertFalse(tracker.result()["available"])

    def test_gap_disables_full_range(self):
        tracker = self.tracker({"s": section()})
        tracker.observe("s", 2, [-.1, 0., 0.])
        self.assertFalse(tracker.result()["available"])
        self.assertIn("gaps", tracker.result()["reason"])

    def test_initial_preload_violation_has_no_valid_range(self):
        item = section()
        tracker = FiberValidityTracker({"s": item})
        tracker.check_geometry("s", [-.02, 0., 0.], [-.02, -.02])
        tracker.observe("s", 0, [-.02, 0., 0.])
        self.assertIsNone(tracker.result()["valid_up_to_step"])
        self.assertIn("step 0", validity_text(tracker.result()))

    def test_actual_final_wrapper_tag_and_frozen_limit(self):
        spec = {"key": ("conc-conf", "Column"), "params": {"epscu": -.01, "os_model": "Concrete04", "fct": 0.}}
        plan = SimpleNamespace(concrete={"core": spec}, rebar=None)
        builder = SimpleNamespace(_built={"Column": {"plan": plan}}, _mat_cache={spec["key"]: 42})
        metadata = section_strain_limits(builder, "Column")
        spec["params"]["epscu"] = -.5
        self.assertEqual(metadata["materials"]["42"]["limit"], -.01)

    def test_old_result_metadata_unavailable_and_loaded_value_not_mutated(self):
        self.assertFalse(loaded_validity(None)["available"])
        tracker = self.tracker({"s": section()})
        tracker.observe("s", 1, [0., 0., 0.])
        result = tracker.result()
        before = copy.deepcopy(result)
        loaded = loaded_validity(result)
        loaded["available"] = False
        self.assertEqual(result, before)

    def test_empty_and_malformed_geometry_disables_without_raising(self):
        for fibers in ([], [None], [{"y": 0., "z": 0., "area": 0.}]):
            tracker = FiberValidityTracker({"s": {"fibers": fibers}})
            tracker.check_geometry("s", [0., 0., 0.], [])
            tracker.observe("s", 0, [0., 0., 0.])
            self.assertFalse(tracker.result()["available"])

    def test_known_steel_crossing_retained_when_concrete_law_has_no_limit(self):
        item = section("ConcreteCM")
        item["fibers"].append({"y": 0., "z": 0., "area": .1, "material_tag": 9})
        item["strain_limits"]["materials"]["9"] = material_strain_limit(
            {"params": {"os_model": "Steel02", "eu": .09}}, "steel")
        tracker = self.tracker({"s": item})
        tracker.observe("s", 1, [-.1, 0., 0.])
        value = tracker.result()
        self.assertFalse(value["available"])
        self.assertEqual(value["first_exceedance"]["law"], "Steel02")
        self.assertIsNone(value["valid_up_to_step"])

    def test_malformed_claimed_valid_result_is_disabled(self):
        self.assertFalse(loaded_validity({"schema": 1, "available": True})["available"])
        self.assertFalse(loaded_validity({"schema": 1, "available": True,
                                         "last_step": 2, "valid_up_to_step": 3})["available"])

    def test_loaded_steps_are_finite_integral_nonbool_and_normalized(self):
        tracker = self.tracker({"s": section()})
        tracker.observe("s", 1, [-.02, 0., 0.])
        value = tracker.result()
        for field in ("last_step", "valid_up_to_step"):
            for invalid in (True, "1", 1.5, float("inf"), float("nan")):
                changed = copy.deepcopy(value)
                changed[field] = invalid
                with self.subTest(field=field, invalid=invalid):
                    self.assertFalse(loaded_validity(changed)["available"])
        for invalid in (True, "1", 1.5, float("inf"), float("nan")):
            changed = copy.deepcopy(value)
            changed["first_exceedance"]["step"] = invalid
            with self.subTest(first_step=invalid):
                self.assertFalse(loaded_validity(changed)["available"])
        value["last_step"] = 1.
        value["valid_up_to_step"] = 0.
        value["first_exceedance"]["step"] = 1.
        value["first_exceedance"]["valid_up_to_step"] = 0.
        normalized = loaded_validity(value)
        self.assertTrue(normalized["available"])
        self.assertIs(type(normalized["last_step"]), int)
        self.assertIs(type(normalized["first_exceedance"]["step"]), int)
        self.assertIs(type(value["last_step"]), float)

    def test_concrete_tension_never_triggers_validity(self):
        for law in ("Concrete01", "Concrete02", "Concrete04"):
            item = section()
            params = dict(os_model=law, epscu=-.01, fpc=-30e6, epsc0=-.003,
                          fct=2e6, Ec=100e9, et=.001, user={"ft": 2e6, "Ets": 2e9})
            item["strain_limits"]["materials"]["7"] = material_strain_limit({"params": params}, "core")
            tracker = self.tracker({"s": item})
            tracker.observe("s", 1, [.5, 0., 0.])
            self.assertTrue(tracker.result()["available"])
            self.assertIsNone(tracker.first)

    def test_cover_damage_ignored_when_core_exists_sole_concrete_checked(self):
        core = {"key": ("conc-conf", "Column"), "params": {"epscu": -.04, "os_model": "Concrete04"}}
        cover = {"key": ("conc-unconf", "Concrete"), "params": {"epscu": -.005, "os_model": "Concrete04"}}
        plan = SimpleNamespace(concrete={"core": core, "cover": cover}, rebar=None)
        builder = SimpleNamespace(_built={"Column": {"plan": plan}},
                                  _mat_cache={core["key"]: 7, cover["key"]: 9})
        item = section()
        item["fibers"].append({"y": 0., "z": 0., "area": .1, "material_tag": 9})
        item["strain_limits"] = section_strain_limits(builder, "Column")
        tracker = self.tracker({"s": item})
        tracker.observe("s", 1, [-.01, 0., 0.])
        self.assertTrue(tracker.result()["available"])
        self.assertIsNone(tracker.first)
        tracker.observe("s", 2, [-.05, 0., 0.])
        self.assertEqual(tracker.first["role"], "core")
        plan.concrete["core"] = None
        item["fibers"] = [item["fibers"][-1]]
        item["strain_limits"] = section_strain_limits(builder, "Column")
        tracker = self.tracker({"s": item})
        tracker.observe("s", 1, [-.01, 0., 0.])
        self.assertEqual(tracker.first["role"], "cover")

    def test_saved_b7_core_or_steel_validity_first_crossing_is_1244(self):
        from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
        root = Path(__file__).resolve().parents[1]
        folder = root / "validation/peer/Sakai et al. 1990, B7 (Rectangular)/model"
        model = json.loads((folder / "MODEL_best_v2.mf").read_text(encoding="utf-8"))
        result = json.loads((folder / "MODEL_best_v2_Cyclic_results.json").read_text(encoding="utf-8"))
        builder = NonlinearSectionBuilder(model)
        plan = builder.plan_section("PEER_section")
        # This saved fixture's emitted tags are part of the fixture contract.
        builder._built["PEER_section"] = {"plan": plan}
        builder._mat_cache = {plan.concrete["cover"]["key"]: 7,
                              plan.concrete["core"]["key"]: 8, plan.rebar["key"]: 9}
        sections = copy.deepcopy(result["info"]["opensees_hinge_sections"])
        tracker = FiberValidityTracker(sections)
        for key, item in sections.items():
            item["strain_limits"] = section_strain_limits(builder, "PEER_section")
            state = result["saved_states"][0]["hinge_states"][key]
            tracker.check_geometry(key, state["section_deformation"], state["fiber_strain"])
            tracker.observe(key, 0, state["section_deformation"], state["section_force"])
        history = result["info"]["opensees_hinge_history"]
        for index in range(len(next(iter(history.values()))["steps"])):
            for key, values in history.items():
                tracker.observe(key, values["steps"][index], values["d"][index], values["f"][index])
        value = tracker.result()
        self.assertTrue(value["available"], value["reason"])
        self.assertEqual(value["first_exceedance"]["step"], 1244)
        self.assertEqual(value["valid_up_to_step"], 1243)
        self.assertIn(value["first_exceedance"]["role"], ("core", "steel"))


if __name__ == "__main__":
    unittest.main()
