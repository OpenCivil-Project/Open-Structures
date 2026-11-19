"""Stage editing and snapshot navigation must remain coherent across UI changes."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from app.dialogs.load_case_dialog import LoadCaseDetailDialog
from app.dialogs.staged_analysis_dialog import (StageActionDialog, StagedAnalysisDialog,
    StageTargetDialog, model_raw)
from app.dialogs.staged_results_dialog import StagedResultsDialog
from core.model import LoadCase, StructuralModel


class CanvasSpy(QWidget):
    """Observe real viewer dispatch without needing an offscreen OpenGL context."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.reaction_diagram_active = False
        self._force_calc_token = 0
        self._force_worker = None
        self._pending_force_request = None
        self.current_model = None
        self.drawn = []
        self.views = []
        self.forces = None
        self.reactions = None
        self.opts = {}

    def clear_force_diagrams(self):
        self._force_calc_token += 1
        self._pending_force_request = None

    def invalidate_deflection_cache(self):
        pass

    def draw_model(self, model, **kwargs):
        self.current_model = model
        self.drawn.append(model)

    def set_standard_view(self, name):
        self.views.append(name)

    def show_force_diagram(self, model, component, **kwargs):
        self.forces = (model, component, kwargs)

    def show_reaction_diagram(self, model, reactions):
        self.reaction_diagram_active = True
        self.reactions = (model, reactions)

    def clear_reaction_diagram(self, model=None):
        self.reaction_diagram_active = False


class RunningWorkerSpy(QObject):
    finished = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.running = True
        self.interrupted = False

    def isRunning(self):
        return self.running

    def requestInterruption(self):
        self.interrupted = True

    def wait(self, milliseconds):
        return False

    def finish(self):
        self.running = False
        self.finished.emit()


class ResultsDialogSpy(QDialog):
    def __init__(self, model, data, parent=None):
        super().__init__(parent)
        self.source_results = data
        self._disposed = False
        self.closed = False
        self.deleted = False
        self.raised = 0
        self.activated = 0

    def close(self):
        self.closed = True
        self._disposed = True
        return super().close()

    def deleteLater(self):
        self.deleted = True
        super().deleteLater()

    def raise_(self):
        self.raised += 1

    def activateWindow(self):
        self.activated += 1


class StagedWorkflowUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = StructuralModel("Stage workflow")
        self.model.add_load_pattern("LIVE", "LIVE", 0.)
        self.model.add_node(0., 0., 0.)
        self.model.add_node(5., 0., 0.)
        for node in self.model.nodes.values():
            node.restraints = [False, True, True, True, True, True]
            node.spring_matrix = np.diag([1000., 0., 0., 0., 0., 0.])
        self.case = LoadCase("Assembly", "Staged Analysis")
        self.case.loads = [("LIVE", 1.)]
        self.case.staged_initial_active = []
        self.case.stages = [dict(id="one", name="Foundation", method="Linear Static",
            settings={}, actions=[]), dict(id="two", name="Upper floor", method="Linear Static",
            settings={}, actions=[{"op": "pattern", "name": "LIVE", "factor": 2.}])]
        self.model.load_cases[self.case.name] = self.case
        self.widgets = []

    def tearDown(self):
        for widget in reversed(self.widgets):
            widget.close()
            widget.deleteLater()
        self.application.processEvents()

    def widget(self, value):
        self.widgets.append(value)
        return value

    def raw(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return model_raw(self.model)

    def results(self):
        records = []
        for index, stage in enumerate(self.case.stages):
            raw = self.raw()
            raw["nodes"][0]["spring_matrix"][0][0] *= index + 1
            records.append({"id": stage["id"], "name": stage["name"], "method": stage["method"],
                "model_snapshot": raw, "results": {"status": "SUCCESS", "info": {
                    "type": "Linear Static", "case_name": self.case.name},
                    "displacements": {"1": [0.01 * (index + 1), 0., 0., 0., 0., 0.]},
                    "reactions": {"1": [-100. * (index + 1), 0., 0., 0., 0., 0.]},
                    "base_reaction": {}}, "increment": {
                    "displacements": {"1": [0.01, 0., 0., 0., 0., 0.]},
                    "reactions": {"1": [-100., 0., 0., 0., 0., 0.]}},
                "state": {}, "matrices": {}})
        return {"status": "CANCELLED", "info": {"type": "Staged Analysis", "case_name": self.case.name},
            "error": {"message": "Stopped before the next stage"}, "stages": records}

    def results_viewer(self, data=None):
        with patch("app.canvas.MCanvas3D", CanvasSpy), contextlib.redirect_stdout(io.StringIO()):
            return self.widget(StagedResultsDialog(self.model, data or self.results()))

    def test_switching_stage_keeps_inline_name_method_and_action_edits(self):
        original = copy.deepcopy(self.case.stages)
        dialog = self.widget(StagedAnalysisDialog(self.model, self.case, raw=self.raw()))
        editor = dialog.stage_editor
        editor.name.setText("Foundation with live load")
        editor.method.setCurrentText("Nonlinear Static")
        action = {"op": "pattern", "name": "LIVE", "factor": 1.5}
        editor.stage["actions"].append(action)
        editor.refresh_actions()
        dialog.list.setCurrentRow(1)
        dialog.list.setCurrentRow(0)
        self.assertEqual(dialog.stage_editor.name.text(), "Foundation with live load")
        self.assertEqual(dialog.stage_editor.method.currentText(), "Nonlinear Static")
        self.assertEqual(dialog.stage_editor.stage["actions"], [action])
        self.assertEqual(self.case.stages, original)
        self.assertIn("Foundation with live load", dialog.list.item(0).text())

    def test_inspecting_unchanged_inline_stages_does_not_inject_solver_settings(self):
        original = copy.deepcopy(self.case.stages)
        dialog = self.widget(StagedAnalysisDialog(self.model, self.case, raw=self.raw()))
        self.assertEqual(dialog.get_data().stages, original)
        dialog.list.setCurrentRow(1)
        dialog.list.setCurrentRow(0)
        self.assertEqual(dialog.get_data().stages, original)
        self.assertEqual(dialog.stages[0]["settings"], {})
        self.assertEqual(self.case.stages, original)

    def test_copy_and_move_flush_draft_without_losing_stage_identity(self):
        dialog = self.widget(StagedAnalysisDialog(self.model, self.case, raw=self.raw()))
        dialog.stage_editor.name.setText("Revised foundation")
        dialog.stage_editor.stage["actions"] = [{"op": "pattern", "name": "LIVE", "factor": 3.}]
        dialog.copy_stage()
        copied = dialog.stages[1]
        self.assertEqual(dialog.stages[0]["name"], "Revised foundation")
        self.assertEqual(copied["name"], "Revised foundation (Copy)")
        self.assertNotEqual(copied["id"], dialog.stages[0]["id"])
        dialog.stage_editor.name.setText("Moved copy")
        dialog.move_stage(1)
        self.assertEqual(dialog.list.currentRow(), 2)
        self.assertEqual(dialog.get_data().stages[2]["name"], "Moved copy")
        self.assertEqual(dialog.stages[2]["id"], copied["id"])
        self.assertEqual(dialog.stages[2]["actions"], dialog.stages[0]["actions"])
        self.assertFalse(dialog.stage_buttons[4].isEnabled())
        self.assertTrue(dialog.stage_buttons[3].isEnabled())

    def test_blank_stage_name_survives_navigation_and_validation_reports_it(self):
        dialog = self.widget(StagedAnalysisDialog(self.model, self.case, raw=self.raw()))
        dialog.stage_editor.name.clear()
        dialog.list.setCurrentRow(1)
        dialog.list.setCurrentRow(0)
        self.assertEqual(dialog.stage_editor.name.text(), "")
        self.assertIn("Untitled stage", dialog.list.item(0).text())
        with patch("app.dialogs.staged_analysis_dialog.QMessageBox.warning") as warning:
            dialog.accept()
        warning.assert_called_once()
        self.assertEqual(dialog.result(), 0)
        self.assertEqual(self.case.stages[0]["name"], "Foundation")

    def test_load_case_reads_inline_edits_and_cancel_preserves_original(self):
        with contextlib.redirect_stdout(io.StringIO()):
            dialog = self.widget(LoadCaseDetailDialog(self.model, self.case))
        self.assertIsNotNone(dialog.staged_editor)
        dialog.staged_editor.stage_editor.name.setText("Edited inside load case")
        dialog.staged_editor.stage_editor.stage["actions"].append({
            "op": "pattern", "name": "LIVE", "factor": 4.})
        edited = dialog.get_data()
        self.assertEqual(edited.stages[0]["name"], "Edited inside load case")
        self.assertEqual(edited.stages[0]["actions"][0]["factor"], 4.)
        dialog.reject()
        self.assertEqual(self.case.stages[0]["name"], "Foundation")
        self.assertEqual(self.case.stages[0]["actions"], [])

    def test_filtered_selection_hides_empty_groups_and_keeps_hidden_choices(self):
        raw = self.raw()
        raw["links"] = [{"id": 12, "prop_name": "Foundation springs", "nodes": [1]},
            {"id": 13, "prop_name": "Roof springs", "nodes": [2]}]
        dialog = self.widget(StageTargetDialog(raw, ["links:12"]))
        dialog.filter("Roof")
        by_id = {leaf.data(0, Qt.ItemDataRole.UserRole): leaf
            for leaf in dialog.leaves}
        self.assertTrue(by_id["links:12"].parent().isHidden())
        self.assertFalse(by_id["links:13"].parent().isHidden())
        dialog.select_all(True)
        self.assertEqual(set(dialog.selected()), {"links:12", "links:13"})
        dialog.filter("absent")
        self.assertTrue(dialog.tree.topLevelItem(0).isHidden())
        dialog.select_all(False)
        self.assertEqual(set(dialog.selected()), {"links:12", "links:13"})
        dialog.filter("")
        self.assertFalse(dialog.tree.topLevelItem(0).isHidden())

    def test_remove_load_hides_fields_and_restoring_assignment_preserves_edited_values(self):
        action = self.widget(StageActionDialog(self.raw(), {"op": "load", "id": "stage-live",
            "value": {"type": "nodal", "node_id": 1, "pattern": "LIVE", "fx": 100.}}))
        action.load_values.item(0, 1).setText("125")
        action.load_host.setCurrentIndex(action.load_host.findData(2))
        action.load_remove.setChecked(True)
        self.assertTrue(action.load_values.isHidden())
        self.assertTrue(action.load_host.isHidden())
        self.assertEqual(action.get_data(), {"op": "load", "id": "stage-live", "remove": True})
        action.load_remove.setChecked(False)
        self.assertFalse(action.load_values.isHidden())
        restored = action.get_data()["value"]
        self.assertEqual(restored["fx"], 125.)
        self.assertEqual(restored["node_id"], 2)
        self.assertEqual(restored["pattern"], "LIVE")

    def test_case_type_switch_preserves_load_values_and_inline_stage_draft(self):
        with contextlib.redirect_stdout(io.StringIO()):
            dialog = self.widget(LoadCaseDetailDialog(self.model, self.case))
        dialog.table.item(0, 1).setText("2.5")
        dialog.staged_editor.stage_editor.name.setText("Preserved draft")
        self.assertGreaterEqual(dialog.staged_tabs.indexOf(dialog.group_loads), 0)
        dialog.combo_type.setCurrentText("Linear Static")
        self.assertEqual(dialog.staged_tabs.indexOf(dialog.group_loads), -1)
        self.assertFalse(dialog.group_loads.isHidden())
        self.assertTrue(dialog.group_staged.isHidden())
        self.assertEqual(dialog.get_data().loads, [("LIVE", 2.5)])
        dialog.combo_type.setCurrentText("Staged Analysis")
        self.assertGreaterEqual(dialog.staged_tabs.indexOf(dialog.group_loads), 0)
        self.assertFalse(dialog.group_staged.isHidden())
        self.assertEqual(dialog.staged_editor.stage_editor.name.text(), "Preserved draft")
        self.assertEqual(dialog.get_data().loads, [("LIVE", 2.5)])
        self.assertEqual(dialog.get_data().stages[0]["name"], "Preserved draft")

    def test_stage_navigation_keeps_list_tables_and_embedded_canvas_in_sync(self):
        data = self.results()
        original = copy.deepcopy(data)
        dialog = self.results_viewer(data)
        self.assertEqual(dialog.stage_list.currentRow(), 1)
        self.assertEqual(dialog.stage_combo.currentIndex(), 1)
        self.assertTrue(dialog.previous_button.isEnabled())
        self.assertFalse(dialog.next_button.isEnabled())
        self.assertIs(dialog.view, dialog.viewer.canvas)
        self.assertIs(dialog.viewer.canvas.current_model, dialog.selected_model)
        self.assertEqual(dialog.viewer.canvas.current_model.nodes[1].spring_matrix[0][0], 2000.)
        dialog.previous_button.click()
        self.assertEqual(dialog.stage_list.currentRow(), 0)
        self.assertEqual(dialog.stage_combo.currentIndex(), 0)
        self.assertFalse(dialog.previous_button.isEnabled())
        self.assertTrue(dialog.next_button.isEnabled())
        self.assertEqual(dialog.tables.results["displacements"]["1"][0], .01)
        self.assertEqual(dialog.viewer.canvas.current_model.nodes[1].spring_matrix[0][0], 1000.)
        dialog.stage_combo.setCurrentIndex(1)
        self.assertEqual(dialog.stage_list.currentRow(), 1)
        self.assertIs(dialog.viewer.canvas.current_model, dialog.selected_model)
        dialog.stage_list.setCurrentRow(0)
        self.assertEqual(dialog.stage_combo.currentIndex(), 0)
        dialog.next_button.click()
        self.assertEqual(dialog.stage_list.currentRow(), 1)
        self.assertEqual(data, original)
        self.assertEqual(self.model.nodes[1].spring_matrix[0][0], 1000.)

    def test_restored_stage_selection_opens_directly_in_interactive_view(self):
        data = self.results()
        data["selected_stage_id"] = "one"
        dialog = self.results_viewer(data)
        self.assertEqual(dialog.stage_list.currentRow(), 0)
        self.assertIsInstance(dialog.viewer.canvas, CanvasSpy)
        self.assertTrue(dialog.viewer.canvas.view_deflected)
        self.assertGreater(dialog.viewer.canvas.deflection_scale, 1.)
        self.assertIs(dialog.viewer.canvas.current_model, dialog.selected_model)
        self.assertIs(dialog.tabs.widget(0), dialog.viewer)
        self.assertFalse(any("3D deformation / forces" in button.text()
            for button in dialog.findChildren(QPushButton)))
        with patch("app.dialogs.staged_results_dialog.StageCanvasDialog") as popup:
            dialog.open_canvas()
        popup.assert_not_called()
        self.assertEqual(dialog.tabs.currentIndex(), 0)

    def test_change_tables_do_not_replace_accumulated_shape_or_reactions(self):
        data = self.results()
        original = copy.deepcopy(data)
        dialog = self.results_viewer(data)
        dialog.viewer.mode.setCurrentIndex(2)
        self.assertEqual(dialog.viewer.canvas.reactions[1]["1"][0], -200.)
        accumulated_model = dialog.viewer.canvas.current_model
        dialog.value_combo.setCurrentIndex(1)
        self.assertEqual(dialog.tables.results["displacements"]["1"][0], .01)
        self.assertEqual(dialog.tables.results["reactions"]["1"][0], -100.)
        self.assertIs(dialog.viewer.canvas.current_model, accumulated_model)
        self.assertEqual(accumulated_model.results["displacements"]["1"][0], .02)
        self.assertEqual(dialog.viewer.canvas.reactions[1]["1"][0], -200.)
        dialog.viewer.mode.setCurrentIndex(0)
        self.assertEqual(dialog.viewer.canvas.current_model.results["displacements"]["1"][0], .02)
        self.assertEqual(data, original)

    def test_orbit_preserved_when_stage_or_display_mode_changes_and_fit_is_explicit(self):
        dialog = self.results_viewer()
        canvas = dialog.viewer.canvas
        initial_fits = list(canvas.views)
        canvas.opts["azimuth"] = 42.
        dialog.previous_button.click()
        dialog.viewer.mode.setCurrentIndex(1)
        dialog.viewer.mode.setCurrentIndex(0)
        self.assertEqual(canvas.views, initial_fits)
        self.assertEqual(canvas.opts["azimuth"], 42.)
        dialog.viewer.fit_button.click()
        self.assertGreater(len(canvas.views), len(initial_fits))
        dialog.viewer.plane.setCurrentText("XY")
        self.assertEqual(canvas.views[-1], "XY")

    def test_manual_scale_persists_and_invalid_scale_restores_last_valid_value(self):
        dialog = self.results_viewer()
        viewer = dialog.viewer
        self.assertTrue(viewer.auto_scale.isChecked())
        self.assertGreater(viewer.canvas.deflection_scale, 1.)
        viewer.auto_scale.setChecked(False)
        viewer.scale.setText("25")
        viewer.scale.editingFinished.emit()
        self.assertEqual(viewer.canvas.deflection_scale, 25.)
        dialog.previous_button.click()
        self.assertEqual(viewer.canvas.deflection_scale, 25.)
        for invalid in ("nan", "inf", "-1", "0", "abc"):
            viewer.scale.setText(invalid)
            viewer.scale.editingFinished.emit()
            self.assertEqual(viewer.canvas.deflection_scale, 25.)
            self.assertEqual(float(viewer.scale.text()), 25.)

    def test_failure_without_accepted_stage_disables_snapshot_navigation_and_display(self):
        data = self.results()
        data.update(status="FAILED", stages=[])
        dialog = self.results_viewer(data)
        self.assertEqual(dialog.stage_list.count(), 0)
        self.assertFalse(dialog.previous_button.isEnabled())
        self.assertFalse(dialog.next_button.isEnabled())
        self.assertFalse(dialog.viewer.mode.isEnabled())
        self.assertFalse(dialog.viewer.fit_button.isEnabled())
        self.assertIsNone(dialog.selected_record())
        self.assertIn("No stage was accepted", dialog.status.text())
        self.assertIn("Stopped before the next stage", dialog.status.text())
        with patch("app.dialogs.staged_results_dialog.QFileDialog.getSaveFileName") as picker:
            dialog.export_snapshot()
        picker.assert_not_called()

    def test_force_mode_uses_distinct_lazy_matrix_files_for_each_stage(self):
        data = self.results()
        data["stages"][0]["matrices"] = {"stage": "foundation"}
        data["stages"][1]["matrices"] = {"stage": "upper floor"}
        dialog = self.results_viewer(data)
        directory = Path(dialog.viewer.directory.name)
        self.assertEqual(list(directory.glob("*.json")), [])
        dialog.value_combo.setCurrentIndex(1)
        dialog.viewer.mode.setCurrentIndex(8)
        model, component, settings = dialog.viewer.canvas.forces
        second_path = Path(settings["matrices_path"])
        self.assertEqual(component, "M3")
        self.assertEqual(json.loads(second_path.read_text(encoding="utf-8")), {"stage": "upper floor"})
        self.assertEqual(model.results["displacements"]["1"][0], .02)
        self.assertFalse(settings["is_envelope"])
        dialog.previous_button.click()
        model, component, settings = dialog.viewer.canvas.forces
        first_path = Path(settings["matrices_path"])
        self.assertNotEqual(first_path, second_path)
        self.assertEqual(json.loads(first_path.read_text(encoding="utf-8")), {"stage": "foundation"})
        self.assertTrue(second_path.exists())
        self.assertEqual(model.results["displacements"]["1"][0], .01)

    def test_viewport_case_recovers_cumulative_weight_and_member_loads_between_ends(self):
        from tests.test_staged_analysis import project_model
        from core.force_diagram import ForceDiagramBuilder
        model = project_model()
        element = model.elements[1]
        element.node_j.x = 5.
        element.section.material.density = 10.
        model.load_patterns["P"].self_weight_multiplier = 1.
        with contextlib.redirect_stdout(io.StringIO()):
            raw = model_raw(model)
        raw["loads"] = [{"type": "member_dist", "element_id": 1, "pattern": "P",
            "wx": 0., "wy": 0., "wz": -5., "coord": "Global"}]
        raw["load_cases"] = [{"name": "__staged__", "type": "Linear Static", "loads": [["P", 2.]]}]
        # Two downward contributions total 30 N/m on a 5 m simply supported beam.
        # Use recorded equilibrium end forces; no new analysis is run by inspection.
        end_forces = [0., 0., 75., 0., 0., 0., 0., 0., 75., 0., 0., 0.]
        record = {"id": "weight", "name": "Factored weight", "method": "Linear Static",
            "model_snapshot": raw, "results": {"status": "SUCCESS", "info": {
                "type": "Linear Static", "case_name": "Assembly"},
                "displacements": {"1": [0.] * 6, "2": [0.] * 6},
                "base_reaction": {}, "reactions": {}}, "increment": {}, "state": {},
            "matrices": {"1": {"k": np.eye(12).tolist(), "t": np.eye(12).tolist(),
                "fef": [0.] * 12, "f_final": end_forces}}}
        data = {"status": "SUCCESS", "info": {"type": "Staged Analysis", "case_name": "Assembly"},
            "stages": [record]}
        original = copy.deepcopy(data)
        dialog = self.results_viewer(data)
        dialog.viewer.mode.setCurrentIndex(7)
        canvas_model, _component, settings = dialog.viewer.canvas.forces
        self.assertEqual(canvas_model.results["info"]["case_name"], "__staged__")
        builder = ForceDiagramBuilder(canvas_model, component="M2", n_stations=5,
            displacements=canvas_model.results["displacements"],
            matrices_path=settings["matrices_path"], is_envelope=False)
        recovered = builder._batch_compute_nvm()[1]
        np.testing.assert_allclose(recovered["V3"][[0, 2, 4]], [-75., 0., 75.], atol=1e-10)
        np.testing.assert_allclose(recovered["M2"][[0, 2, 4]], [0., 93.75, 0.], atol=1e-10)
        self.assertTrue(builder.build())
        self.assertTrue(builder.fill_verts.size)
        self.assertEqual(data, original)

    def test_cleanup_keeps_snapshot_files_until_outstanding_force_read_finishes(self):
        dialog = self.results_viewer()
        viewer = dialog.viewer
        viewer.mode.setCurrentIndex(8)
        matrix_file = Path(viewer.canvas.forces[2]["matrices_path"])
        directory = Path(viewer.directory.name)
        worker = RunningWorkerSpy()
        viewer.canvas._force_worker = worker
        previous_token = viewer.canvas._force_calc_token
        viewer.cleanup()
        self.assertTrue(worker.interrupted)
        self.assertGreater(viewer.canvas._force_calc_token, previous_token)
        self.assertTrue(matrix_file.is_file())
        worker.finish()
        self.application.processEvents()
        self.assertFalse(directory.exists())

    def test_show_results_reuses_current_dialog_and_replaces_different_results(self):
        from app.main import MainWindow
        owner = self.widget(QWidget())
        owner.model = self.model
        data = self.results()
        with patch("app.dialogs.staged_results_dialog.StagedResultsDialog", ResultsDialogSpy):
            MainWindow.on_show_staged_results(owner, data)
            first = owner._staged_results_dlg
            self.widgets.append(first)
            MainWindow.on_show_staged_results(owner, data)
            self.assertIs(owner._staged_results_dlg, first)
            self.assertFalse(first.closed)
            self.assertGreater(first.raised, 0)
            self.assertGreater(first.activated, 0)
            newer = copy.deepcopy(data)
            MainWindow.on_show_staged_results(owner, newer)
            second = owner._staged_results_dlg
            self.widgets.append(second)
            self.assertIsNot(second, first)
            self.assertTrue(first.closed)
            self.assertTrue(first.deleted)


if __name__ == "__main__":
    unittest.main()
