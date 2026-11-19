"""Offscreen desktop stage editing, history, and snapshot inspection."""
import contextlib
import copy
import io
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QWidget

from app.dialogs.load_case_dialog import LoadCaseDetailDialog
from app.dialogs.staged_analysis_dialog import (StageActionDialog, StageEditorDialog,
    StageTargetDialog, StagedAnalysisDialog, commit_staged_case, model_raw,
    validate_staged_batch_preparation)
from app.dialogs.staged_results_dialog import StageCanvasDialog, StagedResultsDialog
from core.model import LoadCase, StructuralModel


class StagedDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = StructuralModel("Stages")
        self.model.add_load_pattern("LIVE", "LIVE", 0)
        self.model.add_node(0, 0, 0)
        self.model.nodes[1].restraints = [False, True, True, True, True, True]
        self.model.nodes[1].spring_matrix = np.diag([1000., 0, 0, 0, 0, 0])
        self.case = LoadCase("Staged", "Staged Analysis")
        self.case.staged_initial_active = []
        self.case.loads = [("LIVE", 1.)]
        self.case.stages = [dict(id="one", name="Stage 1", method="Linear Static", settings={}, actions=[])]
        self.model.load_cases[self.case.name] = self.case
        self.dialogs = []

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.close()
            dialog.deleteLater()
        self.application.processEvents()

    def dialog(self, obj):
        self.dialogs.append(obj)
        return obj

    def raw(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return model_raw(self.model)

    def test_stage_copy_reorder_delete_do_not_mutate_case(self):
        dialog = self.dialog(StagedAnalysisDialog(self.model, self.case, raw=self.raw()))
        dialog.copy_stage()
        self.assertEqual(len(dialog.stages), 2)
        self.assertNotEqual(dialog.stages[0]["id"], dialog.stages[1]["id"])
        self.assertEqual(len(self.case.stages), 1)
        original_id = dialog.stages[1]["id"]
        dialog.move_stage(-1)
        self.assertEqual(dialog.stages[0]["id"], original_id)
        dialog.delete_stage()
        self.assertEqual(len(dialog.stages), 1)
        result = dialog.get_data()
        result.stages[0]["name"] = "Edited"
        self.assertEqual(self.case.stages[0]["name"], "Stage 1")

    def test_action_copy_edit_order_and_typed_nodal_load(self):
        editor = self.dialog(StageEditorDialog(self.model, self.raw(), self.case.stages[0]))
        editor.stage["actions"] = [{"op": "pattern", "name": "LIVE", "factor": 1.}]
        editor.refresh_actions()
        editor.copy_action()
        editor.stage["actions"][1]["factor"] = 2.
        self.assertEqual(editor.stage["actions"][0]["factor"], 1.)
        editor.move_action(-1)
        self.assertEqual(editor.stage["actions"][0]["factor"], 2.)
        action = self.dialog(StageActionDialog(self.raw(), {"op": "load", "id": "P",
            "value": {"type": "nodal", "node_id": 1, "pattern": "LIVE", "fx": 100.}}))
        data = action.get_data()
        self.assertEqual(data["value"]["fx"], 100.)
        self.assertEqual(data["value"]["node_id"], 1)
        action.load_values.item(0, 1).setText("nan")
        with self.assertRaisesRegex(ValueError, "finite"):
            action.get_data()

    def test_support_imposed_movement_and_properties_are_explicit(self):
        action = self.dialog(StageActionDialog(self.raw(), {"op": "support", "node_ids": [1],
            "restraints": [True] * 6, "imposed": [0.01, 0, 0, 0, 0, 0]}))
        data = action.get_data()
        self.assertEqual(data["imposed"][0], .01)
        self.assertNotIn("spring_matrix", data)
        self.assertEqual(data["restraints"], [True] * 6)
        prop = self.dialog(StageActionDialog(self.raw(), {"op": "property", "targets": ["links:1"],
                                                                  "link": {"weight": 25.}}))
        data = prop.get_data()
        self.assertEqual(data, {"op": "property", "targets": ["links:1"], "link": {"weight": 25.}})

    def test_target_filter_selection_persists(self):
        raw = self.raw()
        raw["links"] = [{"id": 12, "prop_name": "Spring A", "nodes": [1]}]
        dialog = self.dialog(StageTargetDialog(raw, ["links:12"]))
        self.assertEqual(dialog.selected(), ["links:12"])
        dialog.filter("absent")
        self.assertTrue(dialog.leaves[0].isHidden())
        self.assertEqual(dialog.selected(), ["links:12"])
        dialog.filter("Spring A")
        self.assertFalse(dialog.leaves[0].isHidden())

    def test_staged_edit_is_atomic_undo_and_redo_preserve_case_identity(self):
        owner = self.dialog(QWidget())
        owner.model = self.model
        owner.undo_stack = QUndoStack(owner)
        edited = copy.deepcopy(self.case)
        edited.stages[0]["name"] = "Changed"
        self.model.results = {"old": True}
        self.model.has_results = True
        commit_staged_case(self.model, edited, self.case.name, owner)
        self.assertIs(self.model.load_cases[self.case.name], self.case)
        self.assertEqual(self.case.stages[0]["name"], "Changed")
        self.assertFalse(self.model.has_results)
        self.assertEqual(owner.undo_stack.count(), 1)
        owner.undo_stack.undo()
        self.assertEqual(self.case.stages[0]["name"], "Stage 1")
        owner.undo_stack.redo()
        self.assertEqual(self.case.stages[0]["name"], "Changed")
        commit_staged_case(self.model, None, self.case.name, owner)
        self.assertNotIn(self.case.name, self.model.load_cases)
        owner.undo_stack.undo()
        self.assertIs(self.model.load_cases[self.case.name], self.case)

    def test_load_case_dialog_has_staged_workflow_and_rejects_without_changes(self):
        dialog = self.dialog(LoadCaseDetailDialog(self.model, self.case))
        self.assertIn("Staged Analysis", [dialog.combo_type.itemText(i) for i in range(dialog.combo_type.count())])
        self.assertFalse(dialog.group_staged.isHidden())
        self.assertTrue(dialog.grp_stiffness.isHidden())
        dialog.case.stages[0]["name"] = "Cancelled edit"
        dialog.reject()
        self.assertEqual(self.case.stages[0]["name"], "Stage 1")
        result = dialog.get_data()
        self.assertEqual(result.staged_initial_active, [])

    def test_invalid_case_validation_keeps_dialog_open(self):
        dialog = self.dialog(StagedAnalysisDialog(self.model, self.case, raw=self.raw()))
        dialog.stages = []
        with patch("app.dialogs.staged_analysis_dialog.QMessageBox.warning") as warning:
            dialog.accept()
        warning.assert_called_once()
        self.assertEqual(dialog.result(), 0)

    def results(self):
        raw1, raw2 = self.raw(), self.raw()
        raw2["nodes"][0]["spring_matrix"][0][0] = 2000.
        def record(identity, name, raw, total, change):
            return {"id": identity, "name": name, "method": "Linear Static", "model_snapshot": raw,
                    "results": {"status": "SUCCESS", "info": {"type": "Linear Static", "case_name": "Staged"},
                                "displacements": {"1": [total, 0, 0, 0, 0, 0]},
                                "reactions": {"1": [-100., 0, 0, 0, 0, 0]}, "base_reaction": {}},
                    "increment": {"displacements": {"1": [change, 0, 0, 0, 0, 0]}},
                    "state": {"references": {"spring:1": [0.] * 6}}, "matrices": {}}
        return {"status": "CANCELLED", "info": {"type": "Staged Analysis", "case_name": "Staged"},
                "error": {"message": "cancelled"}, "stages": [record("one", "First", raw1, .1, .1),
                                                                     record("two", "Second", raw2, .15, .05)]}

    def test_reopen_select_total_change_immutable_snapshot_and_export(self):
        data = self.results()
        untouched = copy.deepcopy(data)
        with contextlib.redirect_stdout(io.StringIO()):
            viewer = self.dialog(StagedResultsDialog(self.model, data))
            self.assertEqual(viewer.stage_combo.currentIndex(), 1)
            viewer.value_combo.setCurrentIndex(1)
            self.assertAlmostEqual(viewer.tables.results["displacements"]["1"][0], .05)
            viewer.stage_combo.setCurrentIndex(0)
        self.assertEqual(viewer.selected_model.nodes[1].spring_matrix[0][0], 1000.)
        self.assertIn("CANCELLED", viewer.status.text())
        self.assertIs(viewer.viewer.canvas.current_model, viewer.selected_model)
        self.assertTrue(viewer.viewer.canvas.view_deflected)
        self.assertEqual(data, untouched)
        self.assertEqual(self.model.nodes[1].spring_matrix[0][0], 1000.)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "first.json"
            with patch("app.dialogs.staged_results_dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")):
                viewer.export_snapshot()
            self.assertIn('"First"', path.read_text(encoding="utf-8"))
        names = [viewer.tables.tabs.tabText(i) for i in range(viewer.tables.tabs.count())]
        self.assertIn("Model / property snapshot", names)
        self.assertIn("Committed state / references", names)

    def test_existing_3d_canvas_receives_stage_snapshot_and_stored_forces(self):
        class Canvas(QWidget):
            def __init__(self, parent=None):
                super().__init__(parent)
                self.reaction_diagram_active = False
                self._force_calc_token = 0
                self.drawn = None
                self.forces = None
            def clear_force_diagrams(self):
                pass
            def invalidate_deflection_cache(self):
                pass
            def draw_model(self, model):
                self.drawn = model
            def set_standard_view(self, name):
                pass
            def show_force_diagram(self, model, component, **kwargs):
                self.forces = (model, component, kwargs)
            def show_reaction_diagram(self, model, reactions):
                self.reactions = reactions
        data = self.results()
        with patch("app.canvas.MCanvas3D", Canvas), contextlib.redirect_stdout(io.StringIO()):
            dialog = self.dialog(StageCanvasDialog(data["stages"][0]))
            self.assertIsNot(dialog.model, self.model)
            self.assertTrue(dialog.canvas.view_deflected)
            self.assertEqual(dialog.canvas.drawn.results["displacements"]["1"][0], .1)
            dialog.mode.setCurrentIndex(8)
            model, component, settings = dialog.canvas.forces
            self.assertEqual(component, "M3")
            self.assertTrue(Path(settings["matrices_path"]).is_file())
            self.assertIs(model, dialog.model)
            dialog.accept()

    def test_failed_staged_run_opens_accepted_snapshots_without_claiming_success(self):
        from tests.test_analysis_result_loading import (AnalysisResultLoadingTests, Harness)
        AnalysisResultLoadingTests.setUpClass()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stages_results.json"
            import json
            path.write_text(json.dumps(self.results()), encoding="utf-8")
            harness = Harness(Path(directory) / "stages.mf", path, mode="Staged Analysis")
            opened = []
            harness.on_show_staged_results = opened.append
            harness.finish_analysis_sequence(False, "Stage failed")
            self.assertEqual(len(opened), 1)
            self.assertEqual(len(opened[0]["stages"]), 2)
            self.assertTrue(harness.interface_editable)
            self.assertEqual(harness._progress_dialog.finished[0][0], False)

    def test_project_switch_disposes_stage_viewer(self):
        from app.project_session import clear_project_session
        from tests.test_model_open_safety import Window
        window = self.dialog(Window())
        # The production viewer is a QDialog; use it without solver state here.
        from PyQt6.QtWidgets import QDialog
        stage_viewer = self.dialog(QDialog(window))
        window._staged_results_dlg = stage_viewer
        stage_viewer.show()
        clear_project_session(window)
        self.assertFalse(stage_viewer.isVisible())
        self.assertFalse(hasattr(window, "_staged_results_dlg"))

    def test_minimal_solver_snapshot_reopens_active_models_and_selected_stage(self):
        from tests.test_staged_analysis import staged_raw
        from core.solver.staged_analysis import run_staged_analysis
        import json
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            source = Path(directory) / "model.mf"
            target = Path(directory) / "model_results.json"
            raw, case = staged_raw()
            source.write_text(json.dumps(raw), encoding="utf-8")
            self.assertTrue(run_staged_analysis(str(source), str(target), case["name"]))
            data = json.loads(target.read_text(encoding="utf-8"))
            data["selected_stage_id"] = data["stages"][0]["id"]
            viewer = self.dialog(StagedResultsDialog(self.model, data))
            self.assertEqual(viewer.stage_combo.currentIndex(), 0)
            self.assertEqual(len(viewer.selected_model.links), 1)
            viewer.stage_combo.setCurrentIndex(2)
            self.assertEqual(len(viewer.selected_model.links), 2)
            forces = viewer.tables.results["link_forces"]
            self.assertAlmostEqual(forces["1"][0], 125.)
            self.assertAlmostEqual(forces["2"][0], 25.)

    def test_real_backend_stage_forces_use_existing_diagram_builder(self):
        from tests.test_staged_opensees import frame_model, load
        from core.staged_analysis import new_stage
        from core.solver.staged_analysis import run_staged_analysis
        from app.dialogs.staged_results_dialog import snapshot_model
        from core.force_diagram import ForceDiagramBuilder
        import json
        for backend in ("native", "opensees"):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as directory, \
                    contextlib.redirect_stdout(io.StringIO()):
                raw = frame_model()
                raw["info"]["analysis_engine"] = backend
                for element in raw["elements"]:
                    element.update(beta=0., rel_i=[False] * 6, rel_j=[False] * 6,
                                   off_i=[0.] * 3, off_j=[0.] * 3)
                stage = new_stage("Loaded")
                stage["actions"] = [load(100, node=51)]
                raw["load_cases"] = [{"name": "Assembly", "type": "Staged Analysis", "loads": [["P", 1]],
                    "staged_initial_active": ["elements:11"], "stages": [stage]}]
                source = Path(directory) / "model.mf"
                target = Path(directory) / "model_results.json"
                source.write_text(json.dumps(raw), encoding="utf-8")
                self.assertTrue(run_staged_analysis(str(source), str(target), "Assembly"))
                record = json.loads(target.read_text(encoding="utf-8"))["stages"][0]
                model = snapshot_model(record["model_snapshot"])
                model.results, model.has_results = record["results"], True
                matrices = Path(directory) / "stage_matrices.json"
                matrices.write_text(json.dumps(record["matrices"]), encoding="utf-8")
                builder = ForceDiagramBuilder(model, component="P", displacements=model.results["displacements"],
                                              matrices_path=str(matrices), is_envelope=False)
                self.assertTrue(builder.build())
                self.assertTrue(builder.fill_verts.size)
                self.assertIsNone(builder.force_recovery_error)

    def test_explicit_section_snapshot_properties_survive_display_loader(self):
        from tests.test_staged_analysis import project_model
        from app.dialogs.staged_results_dialog import snapshot_model
        from core.properties import RectangularSection
        model = project_model()
        material = next(iter(model.materials.values()))
        original = RectangularSection("Original", material, 1., 1.)
        model.add_section(original)
        element = next(iter(model.elements.values()))
        element.section = original
        with contextlib.redirect_stdout(io.StringIO()):
            raw = model_raw(model)
            section = next(s for s in raw["sections"] if s["name"] == "Original")
            section["name"] = "__staged_sections_elements_1"
            section["properties"]["A"] = 2.
            raw["elements"][0]["sec_name"] = section["name"]
            loaded = snapshot_model(raw)
        self.assertEqual(loaded.elements[element.id].section.A, 2.)
        self.assertEqual(original.A, 1.)

    def test_area_load_editor_uses_solver_direction_names(self):
        raw = self.raw()
        raw["area_elements"] = [{"id": 4, "node_ids": [1, 2, 3, 4], "sec_name": "Shell"}]
        action = self.dialog(StageActionDialog(raw, {"op": "load", "id": "pressure",
            "value": {"type": "area_uniform", "area_id": 4, "pattern": "LIVE", "load": 25.,
                      "direction": "X"}}))
        self.assertEqual(action.get_data()["value"]["direction"], "Global X")
        action.load_direction.setCurrentText("Local 3")
        self.assertEqual(action.get_data()["value"]["direction"], "Local 3")

    def test_failure_without_accepted_stages_reopens_without_index_error(self):
        data = {"status": "FAILED", "info": {"type": "Staged Analysis", "case_name": "Assembly"},
                "stages": [], "error": {"message": "Stage 1 mechanism", "stage": 1}}
        viewer = self.dialog(StagedResultsDialog(self.model, data))
        self.assertEqual(viewer.stage_combo.count(), 0)
        self.assertIn("No stage was accepted", viewer.status.text())
        self.assertIsNone(viewer.selected_record())
        viewer.open_canvas()
        viewer.export_snapshot()

    def test_mixed_batch_preparation_guard_preserves_ordinary_case_inputs(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        staged = SimpleNamespace(case_type="Staged Analysis")
        ordinary = SimpleNamespace(case_type="Linear Static")
        model = SimpleNamespace(load_cases={"S": staged, "L": ordinary}, nodes={}, tendons={},
            has_solver_mesh=Mock(return_value=False), _frame_span_hits=Mock(return_value={}))
        validate_staged_batch_preparation(model)
        for reason in ("mesh", "split", "tendon"):
            with self.subTest(reason=reason):
                model.has_solver_mesh.return_value = reason == "mesh"
                model._frame_span_hits.return_value = {1: [(0.5, object())]} if reason == "split" else {}
                model.tendons = {1: object()} if reason == "tendon" else {}
                with self.assertRaisesRegex(ValueError, "Run staged and ordinary cases separately"):
                    validate_staged_batch_preparation(model)
        model.load_cases = {"S": staged}
        validate_staged_batch_preparation(model)
        model.load_cases = {"L": ordinary}
        validate_staged_batch_preparation(model)

    def test_load_combinations_exclude_staged_and_reject_saved_direct_or_nested_reference(self):
        from app.dialogs.load_combo_dialog import LoadComboDetailDialog
        from core.model import LoadCombination
        combo = LoadCombination("Combo")
        normal = self.dialog(LoadComboDetailDialog(self.model, combo))
        normal.add_row()
        selector = normal.table.cellWidget(0, 0)
        self.assertNotIn(self.case.name, [selector.itemText(i) for i in range(selector.count())])
        combo.cases = [(self.case.name, 1.)]
        saved = self.dialog(LoadComboDetailDialog(self.model, combo))
        self.assertEqual(saved.get_data().cases[0][0], self.case.name)
        with patch("app.dialogs.load_combo_dialog.QMessageBox.warning") as warning:
            saved.on_ok()
        self.assertEqual(saved.result(), 0)
        self.assertIn("cannot contain", warning.call_args.args[2])
        self.model.load_combos["Nested"] = combo
        outer = LoadCombination("Outer")
        outer.cases = [("Nested", 1.)]
        nested = self.dialog(LoadComboDetailDialog(self.model, outer))
        with patch("app.dialogs.load_combo_dialog.QMessageBox.warning") as warning:
            nested.on_ok()
        self.assertEqual(nested.result(), 0)
        self.assertIn("directly or through", warning.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
