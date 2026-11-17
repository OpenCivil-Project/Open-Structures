"""Controlled edits, reference integrity and parity across public script/CLI access."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import opencivil as oc
from core.api import engine
from core.api.adapter import ModelAdapter
from core.cli import CLIDispatcher
from core.model import StructuralModel
from core.properties import Material, NonlinearMaterialData, RectangularSection, ReinforcementData


def model_fixture():
    model = StructuralModel("Adapter test")
    material = Material("C30", 30e9, 0.2, 24000, "Concrete", fy=30e6,
                        nonlinear=NonlinearMaterialData())
    model.add_material(material)
    section = RectangularSection("COL", material, 0.3, 0.5)
    model.add_section(section)
    n1, n2 = model.add_node(0, 0, 0), model.add_node(4, 0, 0)
    model.add_element(n1, n2, section)
    return model


class DynamicAdapterTests(unittest.TestCase):
    def setUp(self):
        self.model = model_fixture()
        self.adapter = ModelAdapter(self.model)

    def test_inspection_and_detached_reads(self):
        schema = self.adapter.inspect()
        self.assertIn("materials", schema["families"])
        self.assertNotIn("solid", str(schema["families"]))
        self.assertIn("num_frames", schema["operations"]["divide_frame_by_number"])
        self.assertFalse(self.adapter.inspect("sections.COL")["fields"]["A"]["writable"])
        self.assertTrue(self.adapter.inspect("sections.COL")["fields"]["b"]["writable"])
        data = self.adapter.get("materials.C30")
        data["nonlinear"]["eps_c0"] = 99
        self.assertEqual(self.adapter.get("materials.C30.nonlinear.eps_c0"), 0.002)
        self.assertEqual(self.adapter.get("elements.1.section"), self.adapter.get("sections.COL"))

    def test_atomic_nested_material_and_section_updates_preserve_identities(self):
        original = self.model.materials["C30"]
        section = self.model.sections["COL"]
        frame = self.model.elements[1]
        self.adapter.set("materials.C30.nonlinear.os_confinement_model", "SaatciogluRazvi")
        self.adapter.update("sections.COL", b=0.4, h=0.6)
        self.assertIs(self.model.materials["C30"], original)
        self.assertIs(self.model.sections["COL"], section)
        self.assertIs(frame.section, section)
        self.assertAlmostEqual(section.A, 0.24)
        self.assertTrue(self.adapter.undo())
        self.assertAlmostEqual(section.A, 0.15)
        self.assertTrue(self.adapter.redo())
        self.assertAlmostEqual(section.A, 0.24)

    def test_late_invalid_input_preserves_model_results_and_history(self):
        material = self.model.materials["C30"]
        results = {"kept": [1, 2]}
        self.model.results, self.model.has_results = results, True
        before = self.adapter.get("materials.C30")
        with self.assertRaises(ValueError):
            self.adapter.update("materials.C30", {"E": 40e9, "nonlinear.eps_cu": "bad"})
        self.assertIs(self.model.materials["C30"], material)
        self.assertEqual(self.adapter.get("materials.C30"), before)
        self.assertIs(self.model.results, results)
        self.assertTrue(self.model.has_results)
        self.assertFalse(self.adapter.undo())

    def test_private_derived_unknown_and_reference_traversal_writes_rejected(self):
        for path, value in (("sections.COL.A", 1), ("materials.C30.G", 1),
                            ("materials.C30._runtime", 1), ("sections.COL.material.E", 1),
                            ("materials.C30.nonlinear.os_params", {"x": 1}),
                            ("nodes.1.id", 20)):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.adapter.set(path, value)
        for operation in ("save_to_file", "remove_element", "__class__"):
            with self.assertRaises(ValueError):
                self.adapter.call(operation)

    def test_core_split_preserves_loads_and_undo_references(self):
        old_frame, old_nodes = self.model.elements[1], self.model.nodes
        self.adapter.call("assign_member_point_load", element_id=1, pattern_name="DEAD",
                          force=-20, dist=0.6, is_relative=True, coord_system="Global", direction="z")
        result = self.adapter.call("divide_frame_by_number", element_id=1, num_frames=4)
        self.assertEqual(len(result["created_elem_ids"]), 4)
        self.assertEqual([frame.length() for frame in self.model.elements.values()], [1.0] * 4)
        self.assertEqual(sum(load.force for load in self.model.loads), -20)
        self.assertTrue(self.adapter.undo())
        self.assertIs(self.model.elements[1], old_frame)
        self.assertIs(self.model.nodes, old_nodes)
        self.assertEqual(self.model.loads[0].element_id, 1)
        self.assertTrue(self.adapter.redo())
        self.assertEqual(len(self.model.elements), 4)

    def test_operation_signature_types_and_references_reject_before_commit(self):
        for kwargs in ({"element_id": 1, "num_frames": 2.5},
                       {"element_id": 1, "num_frames": True},
                       {"element_id": 1, "num_frames": 2, "last_first_ratio": float("nan")},
                       {"element_id": 100, "num_frames": 2},
                       {"element_id": 1, "num_frames": 2, "unknown": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises((ValueError, TypeError, KeyError)):
                self.adapter.call("divide_frame_by_number", **kwargs)
        with self.assertRaises(KeyError):
            self.adapter.call("assign_joint_load", node_id=1, pattern_name="Missing", fz=-10)
        self.assertEqual(len(self.model.elements), 1)
        self.assertEqual(self.model.loads, [])

    def test_frame_division_dependency_and_flexible_span_guards(self):
        from core.model import FrameHingeAssignment
        self.model.frame_hinges[1] = FrameHingeAssignment(1, 1, "HP", 0.5)
        with self.assertRaises(ValueError):
            self.adapter.call("divide_frame_by_number", element_id=1, num_frames=4)
        self.model.frame_hinges.clear()
        self.model.elements[1].end_offset_i = 2.5
        with self.assertRaises(ValueError):
            self.adapter.call("divide_frame_by_number", element_id=1, num_frames=4)
        self.assertEqual(len(self.model.elements), 1)
        self.assertEqual(len(self.model.nodes), 2)

    def test_each_registered_division_operation_reuses_core(self):
        for operation, kwargs in (
                ("divide_frame_at_params", {"t_values": [0.25, 0.75]}),
                ("divide_frame_at_coordinate_plane", {"plane": "YZ", "coordinate": 2.0}),
                ("divide_frame_at_grid_planes", {})):
            with self.subTest(operation=operation):
                model = model_fixture()
                model.grid.x_lines = [{"id": "A", "ord": 2, "visible": True}]
                adapter = ModelAdapter(model)
                result = adapter.call(operation, element_id=1, **kwargs)
                self.assertGreater(len(result["created_elem_ids"]), 1)
                self.assertAlmostEqual(sum(frame.length() for frame in model.elements.values()), 4)
                adapter.undo()
                self.assertEqual(list(model.elements), [1])

    def test_registered_load_assignments_defaults_and_undo(self):
        from core.loads import GroundDisplacement
        self.adapter.call("assign_joint_load", node_id=2, pattern_name="DEAD", fz=-10)
        self.assertEqual(self.model.loads[0].fz, -10)
        self.adapter.call("assign_ground_displacement", node_id=1, pattern_name="DEAD", ux=0.001)
        self.assertTrue(any(isinstance(load, GroundDisplacement) for load in self.model.loads))
        self.adapter.call("assign_member_load", element_id=1, pattern_name="DEAD", wz=-20)
        distributed = next(load for load in self.model.loads if hasattr(load, "wx"))
        self.assertEqual(distributed.wz, -20)
        self.assertEqual(distributed.distances, [0, 0.25, 0.75, 1])
        self.adapter.call("assign_member_load", element_id=1, pattern_name="DEAD",
                          distances=[0, 0.2, 0.8, 1], magnitudes=[0, -10, -10, 0], load_direction="Global Z")
        self.assertEqual(next(load for load in self.model.loads if hasattr(load, "wx")).magnitudes, [0, -10, -10, 0])
        self.adapter.call("assign_member_load", element_id=1, pattern_name="DEAD", mode="delete")
        self.assertFalse(any(hasattr(load, "wx") for load in self.model.loads))
        self.adapter.undo()
        self.assertTrue(any(hasattr(load, "wx") for load in self.model.loads))

    def test_non_json_result_fails_before_commit(self):
        original = self.model.sections["COL"].b
        def edit(candidate):
            candidate.sections["COL"].b = 0.8
            return {"invalid": float("nan")}
        with self.assertRaises(ValueError):
            self.adapter._mutate(edit, "Invalid result")
        self.assertEqual(self.model.sections["COL"].b, original)
        self.assertFalse(self.adapter.undo())

    def test_clone_preserves_default_mass_and_engine_semantics(self):
        from core.model import MassSource, LoadCase
        source = model_fixture()
        source.mass_sources["Actual Default"] = MassSource("Actual Default")
        source.load_cases["PUSH"] = LoadCase("PUSH", "Nonlinear Static")
        source.analysis_engine = "opensees"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.mf"
            with contextlib.redirect_stdout(io.StringIO()):
                source.save_to_file(path)
            with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                self.adapter.clone("load_cases.MODAL", "Modal imported", source_file=path)
            with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                self.adapter.clone("load_cases.PUSH", "Push imported", source_file=path)
            self.assertNotIn("Modal imported", self.model.load_cases)
            self.assertNotIn("Push imported", self.model.load_cases)

    def test_constructor_defaults_references_and_duplicate_safety(self):
        self.adapter.create("materials", "Material", name="Steel", E=200e9, nu=0.3,
                            density=78500, mat_type="Steel")
        self.adapter.create("sections", "pipe", name="PIPE", material="Steel", d=0.2, t=0.01)
        self.adapter.create("nodes", x=8, y=0, z=0)
        self.adapter.create("elements", node_i=2, node_j=3, section="PIPE")
        self.assertIs(self.model.elements[2].section, self.model.sections["PIPE"])
        self.assertEqual(self.model.elements[2].beta_angle, 0)
        self.assertEqual(self.model.materials["Steel"].fy, 0)
        with self.assertRaises(ValueError):
            self.adapter.create("nodes", id=7, x=1, y=2, z=3)
        with self.assertRaises(ValueError):
            self.adapter.create("sections", "rect", name="COL", material="Steel", b=1, h=1)

    def test_names_with_dots_spaces_and_brackets(self):
        self.adapter.clone("materials.C30", "C30. trial [2]")
        path = 'materials["C30. trial [2]"].E'
        self.adapter.set(path, 35e9)
        self.assertEqual(self.adapter.get(path), 35e9)

    def test_saved_definition_dependencies_and_conflict_rollback(self):
        self.model.add_material(Material("R", 200e9, 0.3, 78500, "Rebar"))
        self.model.rebar_sizes = [{"id": "20", "diameter": 0.02, "area": 0.000314}]
        self.model.sections["COL"].reinforcement = ReinforcementData(
            long_bar_material="R", tie_bar_material="R", long_bar_size="20", tie_bar_size="20")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.mf"
            with contextlib.redirect_stdout(io.StringIO()):
                self.model.save_to_file(path)
            target = StructuralModel("Target")
            adapter = ModelAdapter(target)
            with contextlib.redirect_stdout(io.StringIO()):
                adapter.clone("sections.COL", "Imported", source_file=path, updates={"b": 0.4})
            self.assertIs(target.sections["Imported"].material, target.materials["C30"])
            self.assertIn("R", target.materials)
            self.assertEqual(target.rebar_sizes, self.model.rebar_sizes)
            target.materials["C30"].E = 10e9
            with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                adapter.clone("sections.COL", "Conflict", source_file=path)
            self.assertNotIn("Conflict", target.sections)

    def test_script_provider_and_cli_model_are_isolated(self):
        other = model_fixture()
        with patch.object(engine, "_active_model", other):
            oc.set("sections.COL.b", 0.6)
            cli = CLIDispatcher(self.model)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.dispatch("set sections.COL.b 0.4"), "modified")
            self.assertAlmostEqual(other.sections["COL"].b, 0.6)
            self.assertAlmostEqual(self.model.sections["COL"].b, 0.4)

    def test_session_switch_discards_old_undo(self):
        current = [self.model]
        adapter = ModelAdapter(lambda: current[0])
        adapter.set("sections.COL.b", 0.6)
        current[0] = model_fixture()
        self.assertFalse(adapter.undo())
        self.assertEqual(current[0].sections["COL"].b, 0.3)


class CLIAdapterTests(unittest.TestCase):
    def setUp(self):
        self.model = model_fixture()
        self.cli = CLIDispatcher(self.model)

    def dispatch(self, raw):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = self.cli.dispatch(raw)
        return result, output.getvalue()

    def test_generic_json_and_short_commands_share_undo(self):
        self.assertEqual(self.dispatch('update sections.COL {"b":0.4,"h":0.6}')[0], "modified")
        self.assertEqual(self.dispatch("mod_frame 1 beta 15")[0], "modified")
        self.assertEqual(self.dispatch("undo")[0], "modified")
        self.assertEqual(self.model.elements[1].beta_angle, 0)
        self.assertEqual(self.dispatch("undo")[0], "modified")
        self.assertAlmostEqual(self.model.sections["COL"].A, 0.15)
        self.assertEqual(self.dispatch("redo")[0], "modified")
        self.assertAlmostEqual(self.model.sections["COL"].A, 0.24)

    def test_cli_constructor_and_nested_strings_and_bools(self):
        self.assertEqual(self.dispatch('create materials Material name="Steel A" E=200000000000 nu=0.3 density=78500 mat_type=Steel')[0], "modified")
        self.assertIn("Steel A", self.model.materials)
        self.assertEqual(self.dispatch("set materials.C30.nonlinear.os_rupture true")[0], "modified")
        self.assertTrue(self.model.materials["C30"].nonlinear.os_rupture)
        _, text = self.dispatch("get materials.C30.nonlinear.os_rupture")
        self.assertEqual(json.loads(text), True)

    def test_legacy_partial_error_and_invalid_release_are_atomic(self):
        frame = self.model.elements[1]
        for command in ("mod_mat C30 E=40e9 unknown=5", "release 1 j 1 0", "mod_frame 1 cardinal 100"):
            result, output = self.dispatch(command)
            self.assertIsNone(result, output)
            self.assertEqual(self.model.materials["C30"].E, 30e9)
            self.assertEqual(frame.releases_j, [False] * 6)
            self.assertEqual(frame.cardinal_point, 10)
        self.assertIsNone(self.dispatch("undo")[0])

    def test_preflight_blocks_legacy_and_generic_but_reads_can_pass(self):
        def guard(action):
            if action not in ("get", "inspect"):
                raise RuntimeError("active analysis")
        self.cli = CLIDispatcher(self.model, preflight=guard)
        for command in ("mat New 30e9 0.2 24000 Concrete", "set sections.COL.b 0.8", "undo"):
            self.assertIsNone(self.dispatch(command)[0])
        self.assertNotIn("New", self.model.materials)
        self.assertEqual(self.model.sections["COL"].b, 0.3)
        self.assertEqual(json.loads(self.dispatch("get sections.COL.b")[1]), 0.3)

    def test_legacy_load_guards_preserve_prior_state(self):
        for command in ("dist_load 1 MISSING 0 0 -10", "dist_load 1 DEAD 0 0 nan",
                        "point_load 1 DEAD -10 2 z", "release 1 q 0 0 0 0 0 0"):
            result, text = self.dispatch(command)
            self.assertIsNone(result, text)
            self.assertEqual(self.model.loads, [])
        self.assertIsNone(self.dispatch("undo")[0])

    def test_short_material_type_command_keeps_safe_transitions(self):
        self.assertEqual(self.dispatch("mat Spare 200e9 0.3 78500 Steel")[0], "modified")
        self.assertEqual(self.dispatch("mod_mat Spare type=Other")[0], "modified")
        self.assertEqual(self.model.materials["Spare"].mat_type, "Other")
        self.assertEqual(self.dispatch("mod_mat Spare type=Other E=190e9")[0], "modified")
        self.assertEqual(self.model.materials["Spare"].E, 190e9)
        self.assertIsNone(self.dispatch("mod_mat C30 type=Steel")[0])
        self.assertEqual(self.model.materials["C30"].mat_type, "Concrete")

    def test_failed_project_and_save_preserve_session_and_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "existing.mf"
            path.write_text("previous contents", encoding="utf-8")
            self.model.active_model_path = str(path)
            self.model.file_path = str(path)
            with patch.object(StructuralModel, "save_to_file", side_effect=RuntimeError("save failed")):
                self.assertIsNone(self.dispatch("save")[0])
                self.assertEqual(path.read_text(encoding="utf-8"), "previous contents")
                self.assertIsNone(self.dispatch(f'project New "{directory}"')[0])
            self.assertIs(self.cli.model, self.model)
            self.assertEqual(self.model.name, "Adapter test")
            self.assertEqual(self.model.active_model_path, str(path))

    def test_project_adoption_resets_adapter_undo_session(self):
        self.dispatch("set sections.COL.b 0.4")
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.dispatch(f'project New "{directory}"')[0], "opened")
            self.assertIsNot(self.cli.model, self.model)
            self.assertEqual(self.cli.model.sections["COL"].b, 0.4)
            self.assertIsNone(self.dispatch("undo")[0])


if __name__ == "__main__":
    unittest.main()
