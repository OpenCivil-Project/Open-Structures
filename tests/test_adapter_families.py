"""Focused behavior checks for controlled dynamic adapter model families."""
import copy
import tempfile
from pathlib import Path
import unittest

from core.api.adapter_families import REGISTRY
from core.model import StructuralModel
from core.properties import (
    MaterialDamping, NonlinearMaterialData, ManderConfinementData,
    ReinforcementData, build_unconfined_twin, OctagonalSection,
)


class AdapterFamilyTests(unittest.TestCase):
    def setUp(self):
        self.model = StructuralModel("adapter")
        self.mat = REGISTRY.create("materials", self.model, "Material", {
            "name": "C30", "E": 3e10, "nu": .2, "density": 25000,
            "mat_type": "Concrete", "fy": 3e7,
        })
        self.sec = REGISTRY.create("sections", self.model, "rect", {
            "name": "R", "material": "C30", "b": .3, "h": .5,
        })
        self.n1 = REGISTRY.create("nodes", self.model, "Node", {"x": 0, "y": 0, "z": 0})
        self.n2 = REGISTRY.create("nodes", self.model, "Node", {"x": 4, "y": 0, "z": 0})
        self.frame = REGISTRY.create("elements", self.model, "FrameElement", {
            "node_i": self.n1.id, "node_j": self.n2.id, "section": "R",
        })

    def test_introspection_limits_derived_and_identity_fields(self):
        self.assertIn("G", REGISTRY.readable_fields(self.mat))
        self.assertNotIn("G", REGISTRY.writable_fields("materials", self.mat))
        self.assertNotIn("name", REGISTRY.writable_fields("materials", self.mat))
        self.assertNotIn("A", REGISTRY.writable_fields("sections", self.sec))
        self.assertNotIn("id", REGISTRY.writable_fields("nodes", self.n1))
        self.assertIn("b", REGISTRY.writable_fields("sections", self.sec))

    def test_nested_material_creation_and_types(self):
        self.model.analysis_engine = "opensees"
        mat = REGISTRY.create("materials", self.model, "material", {
            "name": "C40", "E": 3.2e10, "nu": .2, "density": 25000,
            "mat_type": "Concrete", "damping": {"modal_ratio": .05},
            "nonlinear": {"os_confinement_model": "ModifiedKentPark", "mander": {"num_x_legs": 2.5}},
        })
        self.assertIsInstance(mat.nonlinear, NonlinearMaterialData)
        self.assertIsInstance(mat.nonlinear.mander, ManderConfinementData)
        self.assertIsInstance(mat.damping, MaterialDamping)
        self.assertEqual(mat.nonlinear.mander.num_x_legs, 2.5)
        self.assertEqual(mat.damping.modal_ratio, .05)
        self.assertNotIn("os_params", REGISTRY.writable_fields("materials", mat.nonlinear))

    def test_effective_leg_rules_reuse_native_and_opensees_conventions(self):
        mander = ManderConfinementData(mander_type="Confined_Rect")
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(mander, "num_x_legs", 2.5, self.model, "materials")
        self.model.analysis_engine = "opensees"
        self.assertEqual(REGISTRY.coerce_value(mander, "num_x_legs", 2.5,
                                              self.model, "materials"), 2.5)
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(mander, "num_x_legs", 1.5, self.model, "materials")

    def test_missing_fu_catalog_effects_are_preserved_by_existing_guard(self):
        self.model.analysis_engine = "opensees"
        steel = REGISTRY.create("materials", self.model, "Material", {
            "name": "Rbar", "E": 2e11, "nu": .3, "density": 78000,
            "mat_type": "Rebar", "fy": 4e8, "fu": 0,
            "nonlinear": {"os_steel_model": "ReinforcingSteel"},
        })
        steel.nonlinear.os_params = {"fatigue": True}
        with self.assertRaisesRegex(ValueError, "fu is missing"):
            REGISTRY.finalize("materials", self.model, steel.name, {"fy"})

    def test_forbidden_nested_fields_rejected_on_creation(self):
        for nonlinear in ({"os_params": {"b": .01}}, {"user_points": [[0, 0]]},
                          {"native_hysteresis_backup": "Pivot"}, {"unknown": 3}):
            with self.subTest(nonlinear=nonlinear), self.assertRaises(ValueError):
                REGISTRY.create("materials", self.model, "Material", {
                    "name": "bad", "E": 3e10, "nu": .2, "density": 25000,
                    "mat_type": "Concrete", "nonlinear": nonlinear,
                })
            self.assertNotIn("bad", self.model.materials)

    def test_rectangular_recalculation_matches_core_constructor(self):
        sec_identity = self.sec
        self.sec.b = REGISTRY.coerce_value(self.sec, "b", .4, self.model, "sections")
        REGISTRY.finalize("sections", self.model, "R", {"b"})
        self.assertIs(self.model.sections["R"], sec_identity)
        self.assertIs(self.frame.section, sec_identity)
        self.assertAlmostEqual(self.sec.A, .2)
        self.assertAlmostEqual(self.sec.I33, .5 * .4**3 / 12)

    def test_shape_creations_reuse_core_calculations(self):
        definitions = {
            "circ": {"d": .3}, "pipe": {"d": .4, "t": .02},
            "tube": {"d": .5, "b": .3, "tf": .02, "tw": .015},
            "trap": {"d": .5, "w_top": .3, "w_bot": .5},
            "i_sec": {"h": .5, "w_top": .25, "t_top": .02,
                      "w_bot": .2, "t_bot": .015, "t_web": .012},
        }
        for alias, dimensions in definitions.items():
            with self.subTest(alias=alias):
                sec = REGISTRY.create("sections", self.model, alias,
                                      {"name": alias, "material": "C30", **dimensions})
                self.assertGreater(sec.A, 0)
                field = next(iter(dimensions))
                setattr(sec, field, getattr(sec, field) * 1.2)
                REGISTRY.finalize("sections", self.model, sec.name, {field})
                expected = type(sec)(sec.name, self.mat,
                                     **{key: getattr(sec, key) for key in dimensions})
                for prop in ("A", "I22", "I33", "J", "Asy", "Asz"):
                    self.assertEqual(getattr(sec, prop), getattr(expected, prop))

    def test_invalid_creation_does_not_insert_definitions(self):
        for alias, dimensions in (("pipe", {"d": .3, "t": .2}),
                                  ("tube", {"d": .5, "b": .3, "tf": .3, "tw": .02}),
                                  ("rect", {"b": 0, "h": .5})):
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                REGISTRY.create("sections", self.model, alias,
                                {"name": "bad", "material": "C30", **dimensions})
            self.assertNotIn("bad", self.model.sections)

    def test_strict_constructor_parameters_and_ids(self):
        for parameters in ({"x": True, "y": 0, "z": 0},
                           {"x": float("nan"), "y": 0, "z": 0},
                           {"id": 99, "x": 0, "y": 0, "z": 0},
                           {"x": 0, "y": 0, "z": 0, "secret": 1}):
            with self.subTest(parameters=parameters), self.assertRaises((ValueError, TypeError)):
                REGISTRY.create("nodes", self.model, "Node", parameters)
        self.assertEqual(len(self.model.nodes), 2)

    def test_references_resolve_only_against_canonical_collections(self):
        self.assertIs(REGISTRY.coerce_value(self.frame, "node_i", self.n2.id,
                                           self.model, "elements"), self.n2)
        self.assertIs(REGISTRY.coerce_value(self.sec, "material", "C30",
                                           self.model, "sections"), self.mat)
        for value in (self.mat, "unknown", True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                REGISTRY.coerce_value(self.sec, "material", value, self.model, "sections")

    def test_material_twins_refresh_without_reference_replacement(self):
        self.mat.nonlinear = NonlinearMaterialData(mander=ManderConfinementData(mander_type="Confined_Rect"))
        twin = self.model.add_material(build_unconfined_twin(self.mat))
        cover = REGISTRY.create("sections", self.model, "rect", {
            "name": "cover", "material": twin.name, "b": .2, "h": .2,
        })
        self.mat.E = 3.5e10
        REGISTRY.finalize("materials", self.model, "C30", {"E"})
        self.assertIs(self.model.materials[twin.name], twin)
        self.assertIs(cover.material, twin)
        self.assertEqual(twin.E, 3.5e10)
        self.assertEqual(twin.nonlinear.mander.mander_type, "Unconfined")
        self.assertFalse(REGISTRY.writable_fields("materials", twin))

    def test_material_dependency_guard_covers_nonframe_and_named_references(self):
        from core.properties import Material, ShellSection, HingeProperty
        free = Material("free", 2e11, .3, 78000, "Steel")
        self.model.add_material(free)
        self.assertFalse(REGISTRY.has_material_dependencies(self.model, "free"))
        self.model.area_sections["shell"] = ShellSection("shell", free)
        self.assertTrue(REGISTRY.has_material_dependencies(self.model, "free"))
        self.model.area_sections.clear()
        self.model.hinge_properties["hinge"] = HingeProperty("hinge", cover_material="free")
        self.assertTrue(REGISTRY.has_material_dependencies(self.model, "free"))
        self.model.hinge_properties.clear()
        self.sec.reinforcement = ReinforcementData(long_bar_material="free")
        self.assertTrue(REGISTRY.has_material_dependencies(self.model, "free"))

    def test_invalid_material_properties_rejected(self):
        for name, value in (("E", 0), ("nu", .5), ("density", -1)):
            candidate = copy.deepcopy(self.model)
            setattr(candidate.materials["C30"], name, value)
            with self.subTest(name=name), self.assertRaises(ValueError):
                REGISTRY.finalize("materials", candidate, "C30", {name})

    def test_damping_range_and_strain_order_rejected(self):
        self.mat.damping = MaterialDamping(modal_ratio=1.1)
        with self.assertRaises(ValueError):
            REGISTRY.finalize("materials", self.model, "C30", {"damping.modal_ratio"})
        self.mat.damping = None
        self.mat.nonlinear = NonlinearMaterialData(eps_cu=.001)
        with self.assertRaises(ValueError):
            REGISTRY.finalize("materials", self.model, "C30", {"nonlinear.eps_cu"})

    def test_enums_and_opensees_guard(self):
        nl = NonlinearMaterialData()
        for name, value in (("os_confinement_model", "made-up"),
                            ("os_concrete_model", "made-up"),
                            ("curve_mode", "User Defined"), ("os_rupture", "false")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                REGISTRY.coerce_value(nl, name, value, self.model, "materials")
        self.model.analysis_engine = "opensees"
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(nl, "hysteresis_type", "Pivot", self.model, "materials")

    def test_frame_source_and_explicit_topology_are_protected(self):
        data = ManderConfinementData(source_mode="frame", frame_section_name="R")
        self.assertFalse(REGISTRY.writable_fields("materials", data))
        self.mat.nonlinear = NonlinearMaterialData(mander=data)
        with self.assertRaises(ValueError):
            REGISTRY.finalize("sections", self.model, "R", {"b"})
        self.mat.nonlinear = None
        self.sec.reinforcement = ReinforcementData(tie_paths=[[[0, 0], [1, 0], [0, 0]]])
        with self.assertRaises(ValueError):
            REGISTRY.finalize("sections", self.model, "R", {"b"})
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(self.sec, "reinforcement", None, self.model, "sections")

    def test_replacing_material_confinement_cannot_bypass_source_guards(self):
        self.mat.nonlinear = NonlinearMaterialData(mander=ManderConfinementData(
            source_mode="frame", frame_section_name="R"))
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(self.mat, "nonlinear", {"eps_c0": .003}, self.model, "materials")
        self.mat.nonlinear.mander.source_mode = "user"
        self.mat.nonlinear.mander.tie_bar_material = "ties"
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(self.mat, "nonlinear", None, self.model, "materials")
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(self.mat.nonlinear.mander, "tie_bar_material", "unknown",
                                 self.model, "materials")

    def test_section_color_creation_rejects_invalid_values(self):
        for color in ((1, 1), (1, 1, 1, 2), (1, 1, 1, float("nan"))):
            with self.subTest(color=color), self.assertRaises(ValueError):
                REGISTRY.create("sections", self.model, "GeneralSection", {
                    "name": "badcolor", "material": "C30", "props_dict": {"A": 1}, "color": color,
                })
        self.assertNotIn("badcolor", self.model.sections)

    def test_general_properties_are_explicit_inputs(self):
        sec = REGISTRY.create("sections", self.model, "general", {
            "name": "G", "material": "C30", "props_dict": {"A": .1, "I33": .001},
        })
        self.assertIn("A", REGISTRY.writable_fields("sections", sec))
        sec.A = REGISTRY.coerce_value(sec, "A", .2, self.model, "sections")
        REGISTRY.finalize("sections", self.model, "G", {"A"})
        self.assertEqual(sec.A, .2)

    def test_octagonal_saved_properties_avoid_new_fem(self):
        sec = REGISTRY.create("sections", self.model, "octagonal", {
            "name": "O", "material": "C30", "d": .5,
            "props": {"J": .001, "As2": .1, "As3": .1},
        })
        self.assertIsInstance(sec, OctagonalSection)
        self.assertNotIn("d", REGISTRY.writable_fields("sections", sec))
        self.assertNotIn("material", REGISTRY.writable_fields("sections", sec))
        with self.assertRaises(ValueError):
            REGISTRY.create("sections", self.model, "octagonal", {
                "name": "O2", "material": "C30", "d": .5,
            })
        with self.assertRaises(ValueError):
            REGISTRY.finalize("materials", self.model, "C30", {"nu"})

    def test_zero_length_frame_and_node_edits_rejected(self):
        with self.assertRaises(ValueError):
            REGISTRY.create("elements", self.model, "frame", {
                "node_i": self.n1.id, "node_j": self.n1.id, "section": "R",
            })
        self.n2.x = 0
        with self.assertRaises(ValueError):
            REGISTRY.finalize("nodes", self.model, self.n2.id, {"x"})

    def test_coordinate_edits_cannot_collapse_existing_end_offsets(self):
        self.frame.end_offset_i = 1.5
        self.frame.end_offset_j = 1.5
        self.n2.x = 2
        with self.assertRaises(ValueError):
            REGISTRY.finalize("nodes", self.model, self.n2.id, {"x"})

    def test_area_and_constraint_dependencies_block_coordinate_edits(self):
        self.model.add_slab([self.n1, self.n2], .1, self.mat)
        with self.assertRaises(ValueError):
            REGISTRY.finalize("nodes", self.model, self.n2.id, {"x"})
        REGISTRY.finalize("nodes", self.model, self.n2.id, {"restraints"})
        self.model.slabs.clear()
        self.n2.diaphragm_name = "D1"
        with self.assertRaises(ValueError):
            REGISTRY.finalize("nodes", self.model, self.n2.id, {"x"})

    def test_loaded_connectivity_edits_are_rejected(self):
        self.model.assign_member_load(self.frame.id, "DEAD", wz=-1)
        with self.assertRaises(ValueError):
            REGISTRY.finalize("elements", self.model, self.frame.id, {"node_i"})

    def test_boolean_vectors_and_offsets(self):
        self.assertEqual(REGISTRY.coerce_value(self.n1, "restraints", [True] * 6,
                                              self.model, "nodes"), [True] * 6)
        with self.assertRaises(ValueError):
            REGISTRY.coerce_value(self.n1, "restraints", [1] * 6, self.model, "nodes")
        value = REGISTRY.coerce_value(self.frame, "joint_offset_i", [1, 2, 3], self.model, "elements")
        self.assertEqual(value.tolist(), [1., 2., 3.])

    def test_pattern_defaults_and_saved_roundtrip(self):
        pattern = REGISTRY.create("load_patterns", self.model, "pattern", {
            "name": "LIVE", "pattern_type": "LIVE", "self_weight_multiplier": 0,
        })
        self.assertIn("LIVE", self.model.load_cases)
        self.assertEqual(self.model.load_cases["LIVE"].loads, [("LIVE", 1.)])
        pattern.self_weight_multiplier = .5
        REGISTRY.finalize("load_patterns", self.model, "LIVE", {"self_weight_multiplier"})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "roundtrip.mf"
            self.model.save_to_file(path)
            loaded = StructuralModel("loaded")
            loaded.load_from_file(path)
        self.assertEqual(loaded.load_patterns["LIVE"].self_weight_multiplier, .5)
        self.assertIs(loaded.elements[self.frame.id].section, loaded.sections["R"])
        self.assertIs(loaded.sections["R"].material, loaded.materials["C30"])
        self.assertAlmostEqual(loaded.sections["R"].A, self.sec.A)


if __name__ == "__main__":
    unittest.main()
