"""Loading another file replaces definitions and runtime state on reused models."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from core.mesh import CableObject, TendonObject
from core.model import FrameHingeAssignment, LoadCase, LoadCombination, MassSource, StructuralModel
from core.properties import (CableSection, HingeProperty, Material,
                             RectangularSection, ShellSection, TendonSection)


class ModelLoadIsolationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="model-load-isolation-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def _save(self, model, filename):
        path = self.root / filename
        with contextlib.redirect_stdout(io.StringIO()):
            model.save_to_file(str(path))
        return path

    def _load(self, model, path):
        with contextlib.redirect_stdout(io.StringIO()):
            model.load_from_file(str(path))

    def _rewrite(self, path, changes=None, missing=()):
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(changes or {})
        for name in missing:
            data.pop(name, None)
        path.write_text(json.dumps(data), encoding="utf-8")
        return data

    def _model(self, prefix, rich=False):
        model = StructuralModel(prefix)
        model.load_patterns.clear()
        model.add_load_pattern(prefix + " pattern", "LIVE", 0.0)
        case = LoadCase(prefix + " custom case")
        case.loads = [(prefix + " pattern", 2.5)]
        model.load_cases = {case.name: case}
        mass = MassSource(prefix + " mass")
        mass.include_self_mass = False
        mass.load_patterns = [(prefix + " pattern", 0.7)]
        model.mass_sources = {mass.name: mass}
        material = Material(prefix + " material", E=3.0e10, nu=0.2,
                            density=2400.0, mat_type="Concrete")
        section = RectangularSection(prefix + " section", material, b=0.3, h=0.5)
        model.add_material(material)
        model.add_section(section)
        start = model.add_node(0, 0, 0)
        end = model.add_node(4, 0, 0)
        start.restraints = [True] * 6
        member = model.add_element(start, end, section)
        model.assign_joint_load(end.id, prefix + " pattern", fz=-13.0)
        model.last_run_case = case.name
        if rich:
            corner = model.add_node(4, 3, 0)
            shell = ShellSection(prefix + " shell", material)
            model.add_area_section(shell)
            model.add_area_element([start, end, corner], shell)
            model.add_slab([start, end, corner], 0.15, material)
            model.add_constraint(prefix + " diaphragm", "Z")
            end.diaphragm_name = prefix + " diaphragm"
            hinge = HingeProperty(prefix + " hinge")
            model.hinge_properties[hinge.name] = hinge
            model.frame_hinges[7] = FrameHingeAssignment(7, member.id, hinge.name, 0.0)
            tendon_section = TendonSection(prefix + " tendon section", material, area=0.001)
            model.tendon_sections[tendon_section.name] = tendon_section
            model.tendons[73] = TendonObject(73, start, end, tendon_section,
                                            host_element_ids=[member.id])
            cable_section = CableSection(prefix + " cable section", material, area=0.001)
            model.cable_sections[cable_section.name] = cable_section
            model.cables[19] = CableObject(19, start, corner, cable_section)
            model.link_properties[prefix + " link property"] = {
                "stiffness": np.eye(6), "damping": np.zeros((6, 6))}
            model.links[11] = {"id": 11, "prop_name": prefix + " link property",
                               "nodes": [start.id, end.id], "beta": 0.0}
            combo = LoadCombination(prefix + " combo")
            combo.cases = [(case.name, 1.2)]
            model.load_combos[combo.name] = combo
            model.functions[prefix + " spectrum"] = {"name": prefix + " spectrum",
                                                      "type": "User", "points": [[0, 0]]}
            model.th_functions[prefix + " history"] = {"name": prefix + " history",
                                                        "points": [[0, 0]]}
            model.virtual_measurements[prefix + " measurement"] = {"node_id": end.id}
        return model

    def test_same_model_a_to_b_to_a_replaces_all_definitions_and_loads(self):
        path_a = self._save(self._model("A", rich=True), "a.mf")
        path_b = self._save(self._model("B"), "b.mf")
        reused = StructuralModel("reused")
        for path, prefix, rich in ((path_a, "A", True), (path_b, "B", False),
                                   (path_a, "A", True)):
            with self.subTest(prefix=prefix, rich=rich):
                self._load(reused, path)
                self.assertEqual(reused.name, prefix)
                self.assertEqual(set(reused.load_cases), {prefix + " custom case"})
                self.assertEqual(reused.load_cases[prefix + " custom case"].loads,
                                 [(prefix + " pattern", 2.5)])
                self.assertEqual(set(reused.mass_sources), {prefix + " mass"})
                self.assertEqual(reused.mass_sources[prefix + " mass"].load_patterns,
                                 [(prefix + " pattern", 0.7)])
                self.assertEqual(set(reused.load_patterns), {prefix + " pattern"})
                self.assertEqual(set(reused.materials), {prefix + " material"})
                self.assertEqual(set(reused.sections), {prefix + " section"})
                self.assertEqual(len(reused.nodes), 3 if rich else 2)
                self.assertEqual(set(reused.elements), {1})
                self.assertEqual(len(reused.loads), 1)
                self.assertEqual(reused.loads[0].pattern_name, prefix + " pattern")
                self.assertEqual(reused.loads[0].fz, -13.0)
                self.assertEqual(reused.last_run_case, prefix + " custom case")
                for collection in ("area_sections", "area_elements", "slabs", "constraints",
                                   "hinge_properties", "frame_hinges", "tendon_sections", "tendons",
                                   "cable_sections", "cables", "link_properties", "links",
                                   "load_combos", "functions", "th_functions", "virtual_measurements"):
                    self.assertEqual(len(getattr(reused, collection)), 1 if rich else 0, collection)
                element = reused.elements[1]
                self.assertIs(element.node_i, reused.nodes[1])
                self.assertIs(element.node_j, reused.nodes[2])
                self.assertIs(element.section, reused.sections[prefix + " section"])

    def test_explicit_empty_cases_remain_empty_despite_saved_patterns(self):
        path = self._save(self._model("B"), "empty-cases.mf")
        self._rewrite(path, {"load_cases": []})
        reused = self._model("A", rich=True)
        self._load(reused, path)
        self.assertEqual(reused.load_cases, {})
        self.assertEqual(set(reused.load_patterns), {"B pattern"})

    def test_explicit_custom_cases_are_authoritative_when_patterns_missing(self):
        path = self._save(self._model("B"), "missing-patterns.mf")
        self._rewrite(path, missing=("load_patterns",))
        reused = self._model("A", rich=True)
        self._load(reused, path)
        self.assertEqual(set(reused.load_cases), {"B custom case"})
        self.assertEqual(set(reused.load_patterns), {"DEAD"})

    def test_mass_sources_missing_or_empty_discard_previous_sources(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                path = self._save(self._model("B"), "mass-sources.mf")
                self._rewrite(path, {"mass_sources": []},
                              missing=("mass_sources",) if missing else ())
                reused = self._model("A", rich=True)
                self._load(reused, path)
                self.assertEqual(reused.mass_sources, {})

    def test_legacy_missing_cases_creates_only_fresh_modal_and_pattern_cases(self):
        path = self._save(self._model("B"), "legacy.mf")
        self._rewrite(path, missing=("load_cases",))
        reused = self._model("A", rich=True)
        self._load(reused, path)
        self.assertEqual(set(reused.load_cases), {"MODAL", "B pattern"})
        self.assertEqual(reused.load_cases["MODAL"].case_type, "Modal")
        self.assertEqual(reused.load_cases["B pattern"].loads, [("B pattern", 1.0)])

    def test_legacy_missing_patterns_and_cases_creates_fresh_dead_and_modal(self):
        path = self._save(self._model("B"), "legacy-no-patterns.mf")
        self._rewrite(path, missing=("load_cases", "load_patterns"))
        reused = self._model("A", rich=True)
        self._load(reused, path)
        self.assertEqual(set(reused.load_cases), {"MODAL", "DEAD"})
        self.assertEqual(set(reused.load_patterns), {"DEAD"})

    def test_tendon_counter_resets_then_tracks_only_loaded_ids(self):
        path_a = self._save(self._model("A", rich=True), "tendons.mf")
        path_b = self._save(self._model("B"), "no-tendons.mf")
        reused = self._model("old", rich=True)
        reused._tendon_counter = 901
        self._load(reused, path_a)
        self.assertEqual(set(reused.tendons), {73})
        self.assertEqual(reused._tendon_counter, 74)
        self._load(reused, path_b)
        self.assertEqual(reused.tendons, {})
        self.assertEqual(reused._tendon_counter, 1)
        self._rewrite(path_b, missing=("tendons",))
        reused._tendon_counter = 901
        self._load(reused, path_b)
        self.assertEqual(reused._tendon_counter, 1)

    def test_runtime_results_and_mesh_bookkeeping_are_invalidated_on_reuse(self):
        path = self._save(self._model("B"), "runtime.mf")
        reused = self._model("A", rich=True)
        reused.active_results_path = "old_results.json"
        reused.active_modal_results_path = "old_modal_results.json"
        reused.active_mass_source = "A mass"
        reused.valid_result_paths = {"A custom case": "old_results.json"}
        reused._is_solver_mesh_copy = True
        reused._canvas_mesh_map = {"area_parent": {1: 99}}
        reused._mesh_map = {"area_parent": {1: 99}, "frame_split": {1: {"old": True}}}
        reused._last_new_mesh_nodes = {901, 902}
        reused.results = {"status": "SUCCESS", "old": True}
        reused.has_results = True
        self._load(reused, path)
        self.assertEqual(reused.results, {})
        self.assertFalse(reused.has_results)
        for name in ("active_results_path", "active_modal_results_path", "active_mass_source",
                     "valid_result_paths", "_is_solver_mesh_copy", "_canvas_mesh_map",
                     "_mesh_map", "_last_new_mesh_nodes"):
            self.assertFalse(hasattr(reused, name), name)
        self.assertEqual(reused._get_mesh_map(), {"area_parent": {}, "frame_split": {}})
        self.assertEqual(reused.last_run_case, "B custom case")


if __name__ == "__main__":
    unittest.main()
