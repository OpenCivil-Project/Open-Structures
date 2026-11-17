"""Case family hooks preserve defaults and reject unsafe references atomically."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from core.api import adapter_cases as hooks
from core.api.adapter import ModelAdapter
from core.api.transactions import commit_edit
from core.cli import CLIDispatcher
from core.model import LoadCase, LoadCombination, MassSource, StructuralModel


class AdapterCaseHooksTests(unittest.TestCase):
    def setUp(self):
        self.model = StructuralModel("Cases")
        self.model.add_load_pattern("LIVE", "LIVE", 0.0)

    def create(self, family, **kwargs):
        result, _before, _after = commit_edit(
            self.model, lambda candidate: hooks.create(family, candidate, hooks.families[family][0].__name__, kwargs))
        return result

    def test_constructed_case_preserves_core_defaults(self):
        self.create("load_cases", name="Static", loads=[["LIVE", 1.5], ["DEAD", -0.25]])
        case = self.model.load_cases["Static"]
        expected = LoadCase("Static")
        expected.loads = [("LIVE", 1.5), ("DEAD", -0.25)]
        self.assertEqual(vars(case), vars(expected))

    def test_modal_uses_existing_default_sentinel_without_creating_source(self):
        self.assertFalse(self.model.mass_sources)
        self.create("load_cases", name="Modal Custom", case_type="Modal", num_modes=6)
        case = self.model.load_cases["Modal Custom"]
        self.assertEqual(case.mass_source, "Default")
        self.assertEqual(case.num_modes, 6)
        self.assertFalse(self.model.mass_sources)

    def test_mass_source_preserves_default_booleans_and_validates_patterns(self):
        self.create("mass_sources", name="Mass", load_patterns=[["LIVE", 0.3]])
        source = self.model.mass_sources["Mass"]
        self.assertTrue(source.include_self_mass)
        self.assertTrue(source.include_patterns)
        self.assertEqual(source.load_patterns, [("LIVE", 0.3)])
        self.create("load_cases", name="Modal Mass", case_type="Modal", mass_source="Mass")
        self.assertEqual(self.model.load_cases["Modal Mass"].mass_source, "Mass")

    def test_bad_constructor_inputs_leave_model_and_results_intact(self):
        self.model.active_results_path = "existing.json"
        for family, kwargs in (
            ("load_cases", {"name": "New", "loads": [["MISSING", 1.0]]}),
            ("load_cases", {"name": "New", "loads": [["DEAD", float("nan")]]}),
            ("load_cases", {"name": "New", "case_type": "Modal", "num_modes": True}),
            ("load_cases", {"name": "New", "case_type": "Modal", "num_modes": 0}),
            ("load_cases", {"name": "New", "case_type": "Modal", "mass_source": "MISSING"}),
            ("load_cases", {"name": "New", "max_total_steps": 4}),
            ("load_cases", {"name": "New", "case_type": "Nonlinear Static"}),
            ("mass_sources", {"name": "Mass", "include_self_mass": 1}),
            ("mass_sources", {"name": "Mass", "load_patterns": [["DEAD", -1.0]]}),
        ):
            with self.subTest(family=family, kwargs=kwargs):
                before = copy.deepcopy(vars(self.model))
                with self.assertRaises(ValueError):
                    self.create(family, **kwargs)
                self.assertEqual(set(getattr(self.model, family)), set(before[family]))
                self.assertEqual(self.model.active_results_path, "existing.json")

    def test_combinations_validate_types_and_dependencies(self):
        self.create("load_combos", name="Factored", cases=[["DEAD", 1.2], ["LIVE", 1.6]])
        self.create("load_combos", name="Env", combo_type="Envelope", cases=[["Factored", 1.0]])
        self.assertEqual(self.model.load_combos["Env"].cases, [("Factored", 1.0)])
        with self.assertRaises(ValueError):
            self.create("load_combos", name="Missing", cases=[["MISSING", 1.0]])
        with self.assertRaises(ValueError):
            self.create("load_combos", name="Bad", combo_type="Arbitrary")
        with self.assertRaises(ValueError):
            self.create("load_combos", name="DEAD")

    def test_combination_cycle_rolls_back_existing_definition(self):
        self.create("load_combos", name="A", cases=[["DEAD", 1.0]])
        self.create("load_combos", name="B", cases=[["A", 1.0]])
        original = self.model.load_combos["A"]

        def edit(candidate):
            combo = candidate.load_combos["A"]
            combo.cases = hooks.coerce_value(combo, "cases", [["B", 1.0]], candidate, "load_combos")
            hooks.finalize("load_combos", candidate, "A", ["cases"])

        with self.assertRaisesRegex(ValueError, "cycle"):
            commit_edit(self.model, edit)
        self.assertIs(self.model.load_combos["A"], original)
        self.assertEqual(original.cases, [("DEAD", 1.0)])

    def test_advanced_case_controls_are_readable_but_not_writable(self):
        nonlinear = LoadCase("Push", "Nonlinear Static")
        nonlinear.opensees["disp_history"] = [0.0, 0.01, -0.01]
        self.assertIn("opensees", hooks.readable_fields(nonlinear))
        self.assertFalse(hooks.writable_fields("load_cases", nonlinear))
        with self.assertRaises(ValueError):
            hooks.coerce_value(nonlinear, "max_total_steps", 5, self.model, "load_cases")

    def test_saved_advanced_case_can_validate_without_changing_controls(self):
        with tempfile.TemporaryDirectory(prefix="adapter-case-saved-") as directory:
            path = Path(directory) / "saved.mf"
            base = LoadCase("Base", "Nonlinear Static")
            base.loads = [("DEAD", 1.0)]
            pushed = LoadCase("Pushed", "Nonlinear Static")
            pushed.continue_from_case = "Base"
            pushed.loads = [("LIVE", 0.5)]
            pushed.opensees["disp_history"] = [0.0, 0.01, -0.01]
            pushed.max_total_steps = 812
            self.model.add_load_case(base)
            self.model.add_load_case(pushed)
            with contextlib.redirect_stdout(io.StringIO()):
                self.model.save_to_file(path)
                loaded = StructuralModel("Loaded")
                loaded.load_from_file(path)
            before = copy.deepcopy(vars(loaded.load_cases["Pushed"]))
            hooks.finalize("load_cases", loaded, "Pushed")
            self.assertEqual(vars(loaded.load_cases["Pushed"]), before)
            self.assertEqual(loaded.load_cases["Pushed"].max_total_steps, 812)

    def test_advanced_case_dependency_failures_are_checked(self):
        base = LoadCase("Base", "Nonlinear Static")
        pushed = LoadCase("Pushed", "Nonlinear Static")
        self.model.add_load_case(base)
        self.model.add_load_case(pushed)
        pushed.continue_from_case = "Missing"
        with self.assertRaisesRegex(ValueError, "Missing continued"):
            hooks.finalize("load_cases", self.model, "Pushed")
        pushed.continue_from_case = "Base"
        base.continue_from_case = "Pushed"
        with self.assertRaisesRegex(ValueError, "cycle"):
            hooks.finalize("load_cases", self.model, "Pushed")
        base.continue_from_case = None
        pushed.disp_control_node_id = 999
        with self.assertRaisesRegex(ValueError, "control node"):
            hooks.finalize("load_cases", self.model, "Pushed")

    def test_constructor_rejects_unknown_fields(self):
        with self.assertRaisesRegex(ValueError, "supported writable"):
            self.create("mass_sources", name="Mass", invented=1)
        with self.assertRaises(TypeError):
            self.create("load_cases", loads=[])

    def test_definition_names_reject_path_separators_and_control_characters(self):
        for name in ("Case/../../outside", "Case\\..\\outside", "Bad\nname", "Bad\x00name"):
            for family in hooks.families:
                with self.subTest(name=name, family=family):
                    with self.assertRaisesRegex(ValueError, "path separators or control"):
                        self.create(family, name=name)
                    self.assertNotIn(name, getattr(self.model, family))


class PublicAdapterCasesTests(unittest.TestCase):
    def setUp(self):
        self.model = StructuralModel("Public case adapter")
        self.model.add_load_pattern("LIVE", "LIVE", 0.0)
        self.adapter = ModelAdapter(self.model)

    def test_inspection_and_creates_return_detached_plain_data(self):
        result = self.adapter.create("load_cases", name="Custom", loads=[["LIVE", 1.75]])
        self.assertEqual(result["loads"], [["LIVE", 1.75]])
        json.dumps(result, allow_nan=False)
        result["loads"][0][1] = 999
        self.assertEqual(self.model.load_cases["Custom"].loads, [("LIVE", 1.75)])
        info = self.adapter.inspect("load_cases.Custom")
        self.assertTrue(info["fields"]["loads"]["writable"])
        self.assertFalse(info["fields"]["max_total_steps"]["writable"])
        self.adapter.set("load_cases.Custom.loads", [["DEAD", 2.0]])
        self.assertEqual(self.model.load_cases["Custom"].loads, [("DEAD", 2.0)])
        self.assertTrue(self.adapter.undo())
        self.assertEqual(self.model.load_cases["Custom"].loads, [("LIVE", 1.75)])

    def test_public_combo_cycle_rolls_back_and_preserves_undo(self):
        self.adapter.create("load_combos", name="A", cases=[["DEAD", 1.0]])
        self.adapter.create("load_combos", name="B", cases=[["A", 1.0]])
        a = self.model.load_combos["A"]
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.adapter.set("load_combos.A.cases", [["B", 1.0]])
        self.assertIs(self.model.load_combos["A"], a)
        self.assertEqual(a.cases, [("DEAD", 1.0)])
        self.adapter.undo()
        self.assertNotIn("B", self.model.load_combos)

    def test_cli_cases_use_shared_adapter_updates_and_undo(self):
        cli = CLIDispatcher(self.model)
        commands = [
            'create mass_sources name="Mass A" include_self_mass=false load_patterns=[["LIVE",0.3]]',
            'create load_cases name="Modal A" case_type=Modal mass_source="Mass A" num_modes=5',
            'set load_cases["Modal A"].num_modes 8',
            'undo',
        ]
        for command in commands:
            with self.subTest(command=command), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.dispatch(command), "modified", output.getvalue())
        self.assertEqual(self.model.load_cases["Modal A"].num_modes, 5)
        self.assertFalse(self.model.mass_sources["Mass A"].include_self_mass)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertIsNone(cli.dispatch('get load_cases["Modal A"].mass_source'))
        self.assertEqual(json.loads(output.getvalue()), "Mass A")

    def test_saved_combo_clone_imports_case_mass_pattern_dependencies_atomically(self):
        self.adapter.create("mass_sources", name="Saved Mass", load_patterns=[["LIVE", 0.25]])
        self.adapter.create("load_cases", name="Custom Modal", case_type="Modal", mass_source="Saved Mass")
        self.adapter.create("load_cases", name="Custom Static", loads=[["LIVE", 2.0]])
        self.adapter.create("load_combos", name="Inner", cases=[["Custom Static", 1.0]])
        self.adapter.create("load_combos", name="Outer", cases=[["Inner", 1.0], ["Custom Modal", 1.0]])
        with tempfile.TemporaryDirectory(prefix="saved-combo-") as directory:
            path = Path(directory) / "combo.mf"
            with contextlib.redirect_stdout(io.StringIO()):
                self.model.save_to_file(path)
            target = StructuralModel("Import target")
            adapter = ModelAdapter(target)
            with contextlib.redirect_stdout(io.StringIO()):
                result = adapter.clone("load_combos.Outer", "Imported", source_file=path)
            self.assertEqual(result["name"], "Imported")
            self.assertIn("Inner", target.load_combos)
            self.assertIn("Custom Modal", target.load_cases)
            self.assertIn("Custom Static", target.load_cases)
            self.assertIn("Saved Mass", target.mass_sources)
            self.assertIn("LIVE", target.load_patterns)
            self.assertEqual(target.mass_sources["Saved Mass"].load_patterns, [("LIVE", 0.25)])
            self.assertTrue(adapter.undo())
            self.assertNotIn("Imported", target.load_combos)
            self.assertNotIn("Inner", target.load_combos)
            self.assertNotIn("Custom Modal", target.load_cases)
            self.assertNotIn("Saved Mass", target.mass_sources)
            self.assertNotIn("LIVE", target.load_patterns)

    def test_saved_combo_cycle_import_failure_keeps_target_results_and_inputs(self):
        a = LoadCombination("A")
        b = LoadCombination("B")
        a.cases = [("B", 1.0)]
        b.cases = [("A", 1.0)]
        self.model.load_combos = {"A": a, "B": b}
        with tempfile.TemporaryDirectory(prefix="saved-combo-cycle-") as directory:
            path = Path(directory) / "cycle.mf"
            with contextlib.redirect_stdout(io.StringIO()):
                self.model.save_to_file(path)
            target = StructuralModel("Cycle target")
            target.active_results_path = "previous-results.json"
            adapter = ModelAdapter(target)
            with self.assertRaisesRegex(ValueError, "cycle"), contextlib.redirect_stdout(io.StringIO()):
                adapter.clone("load_combos.A", "Imported", source_file=path)
            self.assertFalse(target.load_combos)
            self.assertEqual(target.active_results_path, "previous-results.json")
            self.assertFalse(adapter.undo())

    def test_clone_name_validation_rolls_back_new_definition(self):
        self.adapter.create("load_cases", name="Source", loads=[["DEAD", 1.0]])
        for name in ("../outside", "..\\outside", "bad\nname"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.adapter.clone("load_cases.Source", name)
                self.assertNotIn(name, self.model.load_cases)


if __name__ == "__main__":
    unittest.main()
