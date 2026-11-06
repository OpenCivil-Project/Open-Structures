"""Real desktop model load/save round trips for native solid definitions."""

import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from numpy.testing import assert_allclose

from core.model import StructuralModel
from core.properties import Material
from core.solver.solid_elements.solid_main_engine import run_solid_analysis
from core.solver.solid_elements.materials import material_from_dict
from core.units import unit_registry
from solid_test_support import block_mesh


def native_cube_file():
    """Independent six-Tet10 fixture with sparse IDs and real RC configuration."""
    dm = block_mesh(lengths=(.2, .2, .2))
    ids = [100+7*i for i in range(len(dm.nodes))]
    nodes = []
    for i, node in enumerate(dm.nodes):
        x, y, z = (float(v) for v in node["coords"])
        nodes.append({"id": ids[i], "x": x, "y": y, "z": z,
                      "restraints": [bool(x == 0), i == 0, i in (0, 2), False, False, False]})
    return {
        "info": {"name": "Native RC persistence", "units": "N, m, C"},
        "grid": {"x": [0, .1, .2], "y": [0, .1, .2], "z": [0, .1, .2]},
        "nodes": list(reversed(nodes)),
        "materials": [{"name": "Concrete", "type": "Concrete", "E": 30e9,
                       "nu": 0., "rho": 0., "solid_material": {
                           "model": "concrete_damage", "ft": 3e6, "fc": 30e6,
                           "Gf": 100., "Gc": 15000., "calibration_note": "nu0 analytical patch"}}],
        "sections": [], "elements": [], "loads": [],
        "load_patterns": [{"name": "PATCH", "type": "OTHER", "sw_mult": 0.}],
        "load_cases": [{"name": "RC_TENSION_PATCH", "type": "Nonlinear Static",
                        "loads": [["PATCH", 1.]]}],
        "solid_elements": [{"id": 20+3*i, "node_ids": [ids[n] for n in el["node_indices"]],
                            "mat_name": "Concrete"} for i, el in enumerate(dm.elements)],
        "solid_analysis": {"nonlinear": True, "quadrature": "four",
                           "load_factors": [.01, .025, .1, .5, 1.],
                           "options": {"relative_force_tolerance": 1e-10,
                                       "absolute_force_tolerance": 1e-9}},
        "solid_prescribed_displacements": [{"node_id": ids[i], "ux": .004*n["coords"][0]}
                                           for i, n in enumerate(dm.nodes)],
        "solid_reinforcement": [{"id": "axial", "start": [0, .065, .085],
                                 "end": [.2, .065, .085], "area": 1e-4,
                                 "material": {"model": "steel", "E": 200e9,
                                              "fy": 400e6, "H": 2e9}}],
        "solid_benchmark": {"kind": "analytical compatibility patch",
                            "limitations": ["Not an experimental RC validation"]},
    }


def frame_file():
    return {
        "info": {"name": "Ordinary frame", "units": "N, m, C"},
        "grid": {"x": [0, 1], "y": [0], "z": [0]},
        "nodes": [{"id": 11, "x": 0, "y": 0, "z": 0, "restraints": [True]*6},
                  {"id": 29, "x": 1, "y": 0, "z": 0, "restraints": [False]*6}],
        "materials": [{"name": "Steel", "E": 200e9, "nu": .3,
                       "rho": 0., "type": "Steel", "fy": 400e6}],
        "sections": [{"name": "R", "type": "rectangular", "mat_name": "Steel",
                      "b": .1, "h": .2}],
        "elements": [{"id": 7, "n1_id": 11, "n2_id": 29, "sec_name": "R",
                      "beta": 0., "rel_i": [False]*6, "rel_j": [False]*6}],
        "load_patterns": [{"name": "P", "type": "OTHER", "sw_mult": 0.}],
        "load_cases": [{"name": "STATIC", "type": "Linear Static", "loads": [["P", 1.]]}],
        "loads": [{"type": "nodal", "pattern": "P", "node_id": 29,
                   "fx": 1000., "fy": 0., "fz": 0., "mx": 0., "my": 0., "mz": 0.}],
    }


class SolidModelPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/"source.mf"
        self.saved = Path(self.directory.name)/"saved.mf"
        previous = unit_registry.current_unit_label
        unit_registry.set_unit_system("N, m, C")
        self.addCleanup(unit_registry.set_unit_system, previous)

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def load(self, path=None, model=None):
        model = model or StructuralModel()
        with contextlib.redirect_stdout(io.StringIO()):
            model.load_from_file(str(path or self.path))
        return model

    def save(self, model):
        with contextlib.redirect_stdout(io.StringIO()):
            model.save_to_file(str(self.saved))
        return json.loads(self.saved.read_text(encoding="utf-8"))

    def test_actual_native_load_save_load_preserves_six_solids_material_and_path(self):
        raw = native_cube_file()
        self.write(raw)
        first = self.load()
        self.assertEqual(len(first.solid_elements), 6)
        self.assertEqual(len(first.nodes), 27)
        self.assertEqual(set(first.load_cases), {"RC_TENSION_PATCH"})
        for key in ("solid_elements", "solid_analysis", "solid_reinforcement",
                    "solid_prescribed_displacements", "solid_benchmark"):
            self.assertEqual(getattr(first, key), raw[key])
        self.assertEqual(first.materials["Concrete"].solid_metadata["solid_material"],
                         raw["materials"][0]["solid_material"])
        saved = self.save(first)
        second = self.load(self.saved)
        self.assertEqual(set(second.load_cases), {"RC_TENSION_PATCH"})
        for key in ("solid_elements", "solid_analysis", "solid_reinforcement",
                    "solid_prescribed_displacements", "solid_benchmark"):
            self.assertEqual(saved[key], raw[key])
            self.assertEqual(getattr(second, key), raw[key])
        self.assertEqual(saved["materials"][0]["solid_material"],
                         raw["materials"][0]["solid_material"])
        self.assertEqual(set(second.nodes), {n["id"] for n in raw["nodes"]})
        # The GUI-resaved file must still drive real nonlinear solids and bars.
        with contextlib.redirect_stdout(io.StringIO()) as log:
            success, dm, records, displacement = run_solid_analysis(
                str(self.saved), case_name="RC_TENSION_PATCH")
        self.assertTrue(success, log.getvalue())
        self.assertEqual(len(records), 6)
        self.assertTrue(dm.solid_result.converged)
        self.assertEqual(len(dm.solid_result.steps), 5)
        self.assertAlmostEqual(np.max(displacement[::3]), .0008, places=13)
        self.assertAlmostEqual(sum(bar["length"] for bar in dm.solid_result.reinforcement_results),
                               .2, places=13)

    def test_loading_frame_after_solid_clears_native_data_and_preserves_frame_behavior(self):
        self.write(native_cube_file())
        model = self.load()
        self.write(frame_file())
        self.load(model=model)
        self.assertEqual(model.solid_elements, [])
        self.assertEqual(model.solid_analysis, {})
        self.assertEqual(model.solid_reinforcement, [])
        self.assertEqual(model.solid_prescribed_displacements, [])
        self.assertEqual(model.solid_benchmark, {})
        self.assertEqual(model.materials["Steel"].solid_metadata, {})
        self.assertEqual(set(model.elements), {7})
        self.assertEqual(model.elements[7].node_i.id, 11)
        self.assertEqual(model.elements[7].node_j.id, 29)
        self.assertAlmostEqual(model.sections["R"].A, .02, places=14)
        saved = self.save(model)
        self.assertFalse(any(key.startswith("solid_") for key in saved))
        again = self.load(self.saved)
        self.assertEqual(len(again.elements), 1)
        self.assertEqual(again.materials["Steel"].E, 200e9)
        self.assertEqual(again.load_cases["STATIC"].loads, [("P", 1.)])

    def test_ordinary_frame_keeps_existing_constructor_case_defaults(self):
        self.write(frame_file())
        model = self.load()
        self.assertEqual(set(model.load_cases), {"DEAD", "MODAL", "STATIC", "P"})
        saved = self.save(model)
        self.assertFalse(any(key.startswith("solid_") for key in saved))

    def test_material_edits_use_current_generic_fields_and_keep_solid_metadata(self):
        raw = native_cube_file()
        raw["materials"][0].update({"solid_model": "concrete_damage", "ft": 3e6,
                                     "fc": 30e6, "Gf": 100., "Gc": 15000.,
                                     "yield_stress": 400e6})
        self.write(raw)
        model = self.load()
        material = model.materials["Concrete"]
        material.E, material.nu, material.fy = 31e9, .1, 420e6
        saved = self.save(model)["materials"][0]
        self.assertEqual(saved["E"], 31e9)
        self.assertEqual(saved["nu"], .1)
        self.assertEqual(saved["fy"], 420e6)
        self.assertEqual(saved["solid_material"], raw["materials"][0]["solid_material"])
        for key in ("solid_model", "ft", "fc", "Gf", "Gc"):
            self.assertEqual(saved[key], raw["materials"][0][key])
        self.assertEqual(saved["yield_stress"], 420e6)

    def test_missing_solid_references_rejected_before_overwriting_saved_file(self):
        self.write(native_cube_file())
        model = self.load()
        self.save(model)
        original = self.saved.read_bytes()
        del model.nodes[model.solid_elements[0]["node_ids"][0]]
        with self.assertRaisesRegex(ValueError, "missing node"):
            self.save(model)
        self.assertEqual(self.saved.read_bytes(), original)

    def test_two_loaded_models_have_independent_nested_solid_data(self):
        self.write(native_cube_file())
        first, second = self.load(), self.load()
        saved_first = copy.deepcopy(first.solid_analysis)
        second.solid_analysis["options"]["relative_force_tolerance"] = .5
        second.materials["Concrete"].solid_metadata["solid_material"]["Gf"] = 250.
        self.assertEqual(first.solid_analysis, saved_first)
        self.assertEqual(first.materials["Concrete"].solid_metadata["solid_material"]["Gf"], 100.)

    def test_same_name_material_editor_replacement_preserves_native_parameters(self):
        self.write(native_cube_file())
        model = self.load()
        old = model.materials["Concrete"]
        replacement = Material("Concrete", 31e9, .1, 0., "Concrete")
        model.add_material(replacement)
        self.assertEqual(replacement.solid_metadata, old.solid_metadata)
        self.assertIsNot(replacement.solid_metadata["solid_material"], old.solid_metadata["solid_material"])
        saved = self.save(model)["materials"][0]
        self.assertEqual(saved["E"], 31e9)
        self.assertEqual(saved["nu"], .1)
        self.assertEqual(saved["solid_material"], old.solid_metadata["solid_material"])

    def test_nested_core_material_edits_reach_actual_3d_factory(self):
        raw = native_cube_file()
        raw["materials"][0] = {
            "name": "Concrete", "type": "Steel", "E": 200e9, "nu": .3, "rho": 0.,
            "solid_material": {"model": "j2", "E": 210e9, "nu": .29,
                               "yield_stress": 400e6, "H": 2e9},
        }
        self.write(raw)
        model = self.load()
        unchanged = self.save(model)["materials"][0]
        self.assertEqual(unchanged["solid_material"], raw["materials"][0]["solid_material"])
        self.assertEqual(material_from_dict(unchanged).fy, 400e6)
        replacement = Material("Concrete", 205e9, .31, 0., "Steel", fy=420e6)
        model.add_material(replacement)
        saved = self.save(model)["materials"][0]
        law = material_from_dict(saved)
        self.assertEqual(law.E, 205e9)
        self.assertEqual(law.nu, .31)
        self.assertEqual(law.fy, 420e6)
        # Independent hydrostatic Hooke benchmark verifies the actual law,
        # rather than checking only JSON metadata values.
        response = law.integrate([1e-5, 1e-5, 1e-5, 0, 0, 0])
        pressure = 205e9/(1-2*.31)*1e-5
        assert_allclose(response.stress, [pressure]*3+[0]*3, rtol=1e-13)

    def test_top_level_j2_strength_alias_survives_real_load_save(self):
        raw = native_cube_file()
        raw["materials"][0] = {"name": "Concrete", "type": "Steel",
                               "E": 200e9, "nu": .3, "rho": 0.,
                               "solid_model": "j2", "yield_stress": 400e6, "H": 2e9}
        self.write(raw)
        model = self.load()
        self.assertEqual(model.materials["Concrete"].fy, 400e6)
        saved = self.save(model)["materials"][0]
        self.assertEqual(material_from_dict(saved).fy, 400e6)


if __name__ == "__main__":
    unittest.main()
