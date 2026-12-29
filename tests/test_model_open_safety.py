"""A failed project read preserves the active desktop session and its Undo."""
import ast
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QAction, QUndoCommand, QUndoStack
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QFileDialog, QMessageBox, QWidget

from app.project_session import (VIEW_SETTING_KEYS, apply_project_view_settings,
                                 can_change_project, clear_project_session, project_canvases)

from core.model import StructuralModel
from core.units import UNIT_SYSTEMS, unit_registry


ROOT = Path(__file__).resolve().parents[1]
source = ast.parse((ROOT / "app/main.py").read_text(encoding="utf-8-sig"))
owner = next(node for node in source.body if isinstance(node, ast.ClassDef)
             and node.name == "MainWindow")
methods = [node for node in owner.body if isinstance(node, ast.FunctionDef)
           and node.name in ("on_open_model", "_on_cli_file_opened",
                             "_continue_analysis_after_loads", "_on_tributary_update_received",
                             "_apply_canvas_view_settings", "on_define_load_cases",
                             "finish_analysis_sequence")]
namespace = dict(os=os, QApplication=QApplication, QFileDialog=QFileDialog,
                 QMessageBox=QMessageBox, StructuralModel=StructuralModel,
                 _CROSSHAIR_KEYS=("crosshair_color",), _VIEW_SETTING_KEYS=VIEW_SETTING_KEYS,
                 apply_project_view_settings=apply_project_view_settings,
                 can_change_project=can_change_project, clear_project_session=clear_project_session,
                 project_canvases=project_canvases)
exec(compile(ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])),
             "actual desktop project opening", "exec"), namespace)


class ProgressDialog:
    instances = []

    def __init__(self, title, filename, parent=None):
        self.window = parent
        self.stages = []
        self.finishes = []
        self.models_during_read = []
        self.instances.append(self)

    def show(self):
        pass

    def stage(self, message):
        self.stages.append(message)
        if message.startswith(("Reading", "Loading", "Load complete")):
            self.models_during_read.append(self.window.model)

    def keep_open(self):
        pass

    def finish(self, success):
        self.finishes.append(success)


class MoveNode(QUndoCommand):
    def __init__(self, node):
        super().__init__("Move existing node")
        self.node = node

    def redo(self):
        self.node.x += 2

    def undo(self):
        self.node.x -= 2


class Generator(QObject):
    signal_redraw_requested = pyqtSignal()
    signal_all_loads_ready = pyqtSignal()

    def __init__(self, model):
        super().__init__()
        self.model = model


class FinishedWorker(QObject):
    signal_finished = pyqtSignal(bool, str)

    def __init__(self):
        super().__init__()
        self.cancel = Mock()
        self.deleteLater = Mock()

    def isRunning(self):
        return False


class ProjectDialog(QDialog):
    def __init__(self, window, model=None):
        super().__init__(window)
        self.model = model
        self.closes = 0

    def closeEvent(self, event):
        self.closes += 1
        event.accept()


class Window(QWidget):
    on_open_model = namespace["on_open_model"]
    _on_cli_file_opened = namespace["_on_cli_file_opened"]
    _continue_analysis_after_loads = namespace["_continue_analysis_after_loads"]
    _on_tributary_update_received = namespace["_on_tributary_update_received"]
    _apply_canvas_view_settings = namespace["_apply_canvas_view_settings"]
    on_define_load_cases = namespace["on_define_load_cases"]
    finish_analysis_sequence = namespace["finish_analysis_sequence"]

    def __init__(self):
        super().__init__()
        self.model = StructuralModel("Existing project")
        self.model.file_path = "existing.mf"
        self.model.add_node(3, 4, 5)
        self.model.results = {"case": {"displacements": [1.0, 2.0]}}
        self.model.has_results = True
        self.is_locked = True
        self.undo_stack = QUndoStack(self)
        self.undo_stack.push(MoveNode(self.model.nodes[1]))
        self.selected_ids = [9]
        self.selected_node_ids = [1]
        self.selected_area_ids = [7]
        self.selected_link_ids = [6]
        self.selected_tendon_ids = [5]
        self.selected_cable_ids = [4]
        self.graphics_settings = {
            "show_grid": True, "show_loads": True, "msaa_level": 2,
            "background_color": [1, 1, 1, 1], "ui_theme": "light",
            "edge_color": [0.1, 0.2, 0.3], "shell_edge_color": [0.2, 0.3, 0.4],
            "extrude_opacity": 0.8, "crosshair_color": "#123456",
        }
        self.combo_units = QComboBox(self)
        self.combo_units.addItems(UNIT_SYSTEMS)
        self.combo_units.setCurrentText("kN, m, C")
        self.terminal_model = self.model
        self.terminal_panel = SimpleNamespace(set_model=Mock(side_effect=self._set_terminal_model))
        self.model_tree = SimpleNamespace(refresh=Mock())
        self.status = SimpleNamespace(showMessage=Mock())
        self.history = SimpleNamespace(model=self.model, baseline="existing baseline")
        self._history_controller = SimpleNamespace(reset=Mock(), _restoring=False)
        self.canvas = QWidget(self)
        self.canvas.current_model = self.model
        self.canvas.reaction_diagram_active = True
        self.canvas.set_standard_view = Mock()
        self.canvas.setUpdatesEnabled = Mock(wraps=self.canvas.setUpdatesEnabled)
        self.canvas.update = Mock(wraps=self.canvas.update)
        self.canvas2 = QWidget(self)
        self.canvas2.setUpdatesEnabled = Mock(wraps=self.canvas2.setUpdatesEnabled)
        self.canvas2.update = Mock(wraps=self.canvas2.update)
        self.canvas_2d = QWidget(self)
        self.canvas_2d.setUpdatesEnabled = Mock(wraps=self.canvas_2d.setUpdatesEnabled)
        self.canvas_2d.update = Mock(wraps=self.canvas_2d.update)
        self._check_unsaved_changes = Mock(return_value=True)
        self._purge_results_and_visuals = Mock(side_effect=self._purge)
        self._apply_canvas_view_settings = Mock(wraps=self._apply_canvas_view_settings)
        self.update_graphics_settings = Mock()
        self.draw_both_canvases = Mock(side_effect=self._draw)
        self.update_yield_lines = Mock()
        self.set_interface_state = Mock()
        self.update_window_title = Mock()
        self._record_recent_project = Mock()
        self.on_units_changed = Mock(side_effect=self._set_units)
        self._teardown_ltha_playback = Mock()
        self._proceed_with_analysis = Mock()
        self.refresh_load_display = Mock()

    def _set_terminal_model(self, model):
        self.terminal_model = model

    def _purge(self):
        self.is_locked = False
        self.canvas.reaction_diagram_active = False

    def _draw(self, progress=None):
        self.canvas.current_model = self.model

    def _set_units(self, value, redraw=True):
        unit_registry.set_unit_system(self.combo_units.currentText())


class ModelOpenSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.previous_units = copy.copy(vars(unit_registry))
        unit_registry.set_unit_system("kN, m, C")
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "new-project.mf"
        self.window = Window()
        ProgressDialog.instances = []
        self.dialog_patch = patch("app.dialogs.model_io_dialog.ModelIODialog", ProgressDialog)
        self.dialog_patch.start()
        self.error_patch = patch.object(QMessageBox, "critical")
        self.error = self.error_patch.start()

    def tearDown(self):
        self.dialog_patch.stop()
        self.error_patch.stop()
        self.window.close()
        self.window.deleteLater()
        self.application.processEvents()
        self.temporary.cleanup()
        vars(unit_registry).clear()
        vars(unit_registry).update(self.previous_units)

    def _write_valid(self):
        candidate = StructuralModel("New project")
        candidate.add_node(10, 20, 30)
        candidate.graphics_settings = {
            "show_grid": False, "show_loads": False, "msaa_level": 8,
            "background_color": [0, 0, 0, 1], "ui_theme": "dark",
            "extrude_opacity": 0.1, "crosshair_color": "#abcdef",
        }
        with contextlib.redirect_stdout(io.StringIO()):
            candidate.save_to_file(self.path)
        data = json.loads(self.path.read_text())
        data["info"]["units"] = "kip, ft, F"
        self.path.write_text(json.dumps(data))
        return data

    def _open(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.window.on_open_model(str(self.path))

    def _assert_read_failure_preserves_session(self):
        window = self.window
        model = window.model
        node = model.nodes[1]
        results = model.results
        graphics = copy.deepcopy(window.graphics_settings)
        units = copy.copy(vars(unit_registry))
        selections = {name: list(value) for name, value in vars(window).items()
                      if name.startswith("selected_")}
        history = copy.copy(vars(window.history))
        undo_index = window.undo_stack.index()
        self._open()
        self.assertIs(window.model, model)
        self.assertIs(window.terminal_model, model)
        self.assertIs(window.canvas.current_model, model)
        self.assertIs(model.nodes[1], node)
        self.assertIs(model.results, results)
        self.assertTrue(model.has_results)
        self.assertTrue(window.is_locked)
        self.assertTrue(window.canvas.reaction_diagram_active)
        self.assertEqual(window.graphics_settings, graphics)
        self.assertEqual(vars(unit_registry), units)
        self.assertEqual(window.combo_units.currentText(), "kN, m, C")
        self.assertEqual(vars(window.history), history)
        for name, value in selections.items():
            self.assertEqual(getattr(window, name), value)
        self.assertEqual(window.undo_stack.index(), undo_index)
        self.assertEqual(window.undo_stack.count(), 1)
        self.assertFalse(window.undo_stack.isClean())
        window.undo_stack.undo()
        self.assertEqual(node.x, 3)
        window.undo_stack.redo()
        self.assertEqual(node.x, 5)
        window._purge_results_and_visuals.assert_not_called()
        window.terminal_panel.set_model.assert_not_called()
        window.draw_both_canvases.assert_not_called()
        window.model_tree.refresh.assert_not_called()
        window._record_recent_project.assert_not_called()
        window.canvas.setUpdatesEnabled.assert_not_called()
        window.canvas_2d.setUpdatesEnabled.assert_not_called()
        window.canvas2.setUpdatesEnabled.assert_not_called()
        window._history_controller.reset.assert_not_called()
        window._teardown_ltha_playback.assert_not_called()
        self.assertEqual(self.error.call_count, 1)
        self.assertEqual(ProgressDialog.instances[-1].finishes, [False])

    def test_malformed_json_preserves_session(self):
        self.path.write_text('{"info":')
        self._assert_read_failure_preserves_session()

    def test_missing_required_grid_preserves_session(self):
        self.path.write_text('{"info": {"name": "Broken", "units": "kip, ft, F"}}')
        self._assert_read_failure_preserves_session()

    def test_late_malformed_load_preserves_session_and_units(self):
        data = self._write_valid()
        data["loads"] = [{"type": "nodal", "node_id": 1, "pattern": "DEAD"}]
        self.path.write_text(json.dumps(data))
        self._assert_read_failure_preserves_session()

    def test_missing_file_preserves_session(self):
        self._assert_read_failure_preserves_session()

    def test_candidate_constructor_failure_preserves_session(self):
        self._write_valid()
        with patch.dict(namespace, StructuralModel=Mock(side_effect=RuntimeError("Cannot allocate model"))):
            self._assert_read_failure_preserves_session()

    def test_loading_progress_keeps_old_model_active(self):
        data = self._write_valid()
        data["loads"] = [{"type": "nodal", "node_id": 1, "pattern": "DEAD"}]
        self.path.write_text(json.dumps(data))
        model = self.window.model
        self._open()
        observed = ProgressDialog.instances[-1].models_during_read
        self.assertGreater(len(observed), 3)
        self.assertTrue(all(item is model for item in observed))

    def test_cancelled_file_picker_does_not_change_session(self):
        model = self.window.model
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")):
            self.window.on_open_model()
        self.assertIs(self.window.model, model)
        self.assertEqual(self.window.undo_stack.count(), 1)
        self.assertFalse(ProgressDialog.instances)
        self.window._purge_results_and_visuals.assert_not_called()
        self.error.assert_not_called()

    def test_unsaved_changes_cancel_does_not_open_file(self):
        self.window._check_unsaved_changes.return_value = False
        with patch.object(QFileDialog, "getOpenFileName") as picker:
            self.window.on_open_model()
        picker.assert_not_called()
        self.assertFalse(ProgressDialog.instances)
        self.window._purge_results_and_visuals.assert_not_called()

    def test_valid_project_adopts_after_read_and_restores_view(self):
        self._write_valid()
        old_model = self.window.model
        old_graphics = copy.deepcopy(self.window.graphics_settings)
        self._open()
        window = self.window
        self.assertIsNot(window.model, old_model)
        self.assertEqual(window.model.name, "New project")
        self.assertEqual(tuple(window.model.nodes[1].get_coords()), (10, 20, 30))
        self.assertEqual(window.model.file_path, str(self.path))
        self.assertIs(window.terminal_model, window.model)
        self.assertIs(window.canvas.current_model, window.model)
        self.assertEqual(window.undo_stack.count(), 0)
        self.assertFalse(window.is_locked)
        self.assertFalse(window.canvas.reaction_diagram_active)
        self.assertFalse(window.graphics_settings["show_grid"])
        self.assertFalse(window.graphics_settings["show_loads"])
        for key in ("msaa_level", "background_color", "edge_color", "shell_edge_color",
                    "ui_theme", "extrude_opacity", "crosshair_color"):
            self.assertEqual(window.graphics_settings[key], old_graphics[key])
        self.assertEqual(unit_registry.current_unit_label, "kip, ft, F")
        window.on_units_changed.assert_called_once_with(0, redraw=False)
        window._record_recent_project.assert_called_once_with(str(self.path))
        window.model_tree.refresh.assert_called_once()
        self.assertEqual(ProgressDialog.instances[-1].finishes, [True])
        self.assertTrue(all(model is old_model for model in ProgressDialog.instances[-1].models_during_read))
        self.assertTrue(window.canvas.updatesEnabled())
        self.assertTrue(window.canvas_2d.updatesEnabled())
        self.assertTrue(window.canvas2.updatesEnabled())
        self.error.assert_not_called()

    def test_success_preserves_already_disabled_canvas_updates(self):
        self._write_valid()
        self.window.canvas_2d.setUpdatesEnabled(False)
        self.window.canvas_2d.setUpdatesEnabled.reset_mock()
        self._open()
        self.assertFalse(self.window.canvas_2d.updatesEnabled())
        self.assertTrue(self.window.canvas.updatesEnabled())
        self.window.canvas_2d.update.assert_not_called()
        self.error.assert_not_called()

    def test_success_clears_all_selections_on_hidden_second_canvas(self):
        self._write_valid()
        self.window.canvas2_visible = False
        for canvas in project_canvases(self.window):
            for name in ('selected_element_ids', 'selected_node_ids', 'selected_area_ids',
                         'selected_link_ids', 'selected_tendon_ids', 'selected_cable_ids'):
                setattr(canvas, name, [1])
            canvas._view_mode = 'XY'
            canvas.active_view_plane = {'axis': 'z', 'value': 100}
            canvas._grid_index = 12
            canvas._live_model = self.window.model
            canvas._last_draw_model = self.window.model
            canvas.hovered_cable_id = 1
        self._open()
        for name, value in vars(self.window).items():
            if name.startswith('selected_'):
                self.assertEqual(value, [])
        for canvas in project_canvases(self.window):
            for name in ('selected_element_ids', 'selected_node_ids', 'selected_area_ids',
                         'selected_link_ids', 'selected_tendon_ids', 'selected_cable_ids'):
                self.assertEqual(getattr(canvas, name), [])
            self.assertIsNone(canvas.active_view_plane)
            self.assertIsNone(canvas.hovered_cable_id)
            self.assertEqual(canvas._grid_index, 0)
            self.assertEqual(canvas._view_mode, '3D')
        self.window.canvas2.setUpdatesEnabled.assert_any_call(False)
        self.window.canvas2.setUpdatesEnabled.assert_any_call(True)

    def test_success_disposes_cached_project_dialogs_and_preserves_app_dialogs(self):
        self._write_valid()
        window = self.window
        draw = window.draw_dialog = ProjectDialog(window, window.model)
        load = window.joint_load_dlg = ProjectDialog(window)
        results = window.reactions_dialog = ProjectDialog(window)
        custom = window.custom_model_dialog = ProjectDialog(window, window.model)
        settings = window._view_options_dialog = ProjectDialog(window)
        update = window.update_dlg = ProjectDialog(window)
        window._hidden_dialogs = [(draw, draw.geometry()), (load, load.geometry())]
        for dialog in (draw, load, results, custom, settings, update):
            dialog.show()
        self._open()
        self.assertIsNone(window.draw_dialog)
        self.assertIsNone(window.reactions_dialog)
        self.assertFalse(hasattr(window, 'joint_load_dlg'))
        self.assertFalse(hasattr(window, 'custom_model_dialog'))
        for dialog in (draw, load, results, custom, settings):
            self.assertEqual(dialog.closes, 1)
            self.assertFalse(dialog.isVisible())
        self.assertFalse(hasattr(window, '_view_options_dialog'))
        self.assertIs(window.update_dlg, update)
        self.assertTrue(update.isVisible())
        self.assertEqual(window._hidden_dialogs, [])
        window._teardown_ltha_playback.assert_called_once()
        window._history_controller.reset.assert_called_once()

    def test_failed_read_keeps_cached_dialogs_and_drawing_state(self):
        window = self.window
        window.draw_dialog = ProjectDialog(window, window.model)
        window.draw_dialog.show()
        window.draw_mode_active = True
        window._current_area_nodes = [(1, 2, 3)]
        window._hidden_dialogs = [(window.draw_dialog, window.draw_dialog.geometry())]
        self.path.write_text('{')
        self._assert_read_failure_preserves_session()
        self.assertTrue(window.draw_dialog.isVisible())
        self.assertEqual(window.draw_dialog.closes, 0)
        self.assertTrue(window.draw_mode_active)
        self.assertEqual(window._current_area_nodes, [(1, 2, 3)])
        self.assertEqual(len(window._hidden_dialogs), 1)

    def test_uncached_model_inspector_closes_on_success(self):
        self._write_valid()
        inspector = ProjectDialog(self.window, self.window.model)
        inspector.show()
        unrelated = ProjectDialog(self.window)
        unrelated.show()
        self.window.canvas.hide_inspection_dot = Mock()
        self._open()
        self.assertFalse(inspector.isVisible())
        self.assertEqual(inspector.closes, 1)
        self.assertTrue(unrelated.isVisible())
        self.window.canvas.hide_inspection_dot.assert_called_once()

    def test_empty_graphics_use_defaults_without_old_pattern_filter(self):
        data = self._write_valid()
        data['graphics'] = {}
        self.path.write_text(json.dumps(data))
        self.window.graphics_settings.update({
            'visible_load_patterns': ['OLD_CASE'], 'load_type_filter': 'member',
            'show_local_axes': True, 'tributary_heatmap': True,
        })
        self._open()
        for key in VIEW_SETTING_KEYS:
            self.assertNotIn(key, self.window.graphics_settings)
        self.assertEqual(self.window.graphics_settings['ui_theme'], 'light')
        self.window._apply_canvas_view_settings.assert_called_once()
        for canvas in project_canvases(self.window):
            self.assertTrue(canvas.show_grid)
            self.assertTrue(canvas.show_loads)
            self.assertEqual(canvas.load_type_filter, 'both')
            self.assertEqual(canvas.visible_load_patterns, [])
            self.assertFalse(canvas.show_local_axes)
            self.assertFalse(canvas.show_tributary_heatmap)

    def test_visible_second_canvas_restores_saved_view_flags(self):
        data = self._write_valid()
        data['graphics'].update({'visible_load_patterns': ['NEW_CASE'],
                                 'tributary_heatmap': True, 'load_type_filter': 'nodal'})
        self.path.write_text(json.dumps(data))
        self.window.canvas2_visible = True
        self.window.canvas2.visible_load_patterns = ['OLD_CASE']
        self.window.canvas2.show_grid = True
        self.window.canvas2.show_loads = True
        self._open()
        for canvas in project_canvases(self.window):
            self.assertFalse(canvas.show_grid)
            self.assertFalse(canvas.show_loads)
            self.assertTrue(canvas.show_tributary_heatmap)
            self.assertEqual(canvas.load_type_filter, 'nodal')
            self.assertEqual(canvas.visible_load_patterns, ['NEW_CASE'])

    def test_other_saved_graphics_options_keep_successful_open_behavior(self):
        data = self._write_valid()
        data['graphics'].update({'node_size': 11, 'load_text_scale': 2.5})
        self.path.write_text(json.dumps(data))
        self._open()
        self.assertEqual(self.window.graphics_settings['node_size'], 11)
        self.assertEqual(self.window.graphics_settings['load_text_scale'], 2.5)

    def test_opening_load_case_manager_keeps_explicit_saved_cases(self):
        from core.model import LoadCase
        self.window.model.load_cases.clear()
        self.window.model.load_cases['ONLY_SAVED'] = LoadCase('ONLY_SAVED', 'Linear Static')
        with patch('app.dialogs.load_case_dialog.LoadCaseManagerDialog') as dialog:
            self.window.on_define_load_cases()
        self.assertEqual(set(self.window.model.load_cases), {'ONLY_SAVED'})
        dialog.assert_called_once_with(self.window.model, self.window)
        dialog.return_value.exec.assert_called_once()

    def test_success_clears_paths_pending_analysis_and_drawing_previews(self):
        self._write_valid()
        window = self.window
        window.solver_input_path = 'old.mf'
        window.solver_output_path = 'old_OLD_CASE_results.json'
        window._solver_mesh_ctx = {'old': 'mesh'}
        window._pending_force_result_load = ('old', 'old.json')
        window._last_force_diagram_settings = {window.canvas: {'load_case': 'OLD_CASE'}}
        window._pending_analysis_args = ('OLD_CASE', True)
        window._analysis_result_metadata_cache = {'old': 'data'}
        window._force_result_request_token = 4
        window.draw_mode_active = True
        window.draw_area_mode_active = True
        window.picking_replicate = True
        window.draw_start_node = window.model.nodes[1]
        window._current_area_nodes = [(1, 2, 3)]
        window.act_draw_frame = QAction(window)
        window.act_draw_frame.setCheckable(True)
        window.act_draw_frame.setChecked(True)
        for canvas in project_canvases(window):
            canvas.hide_area_preview = Mock()
            canvas.hide_preview_line = Mock()
            canvas.snapping_enabled = True
        self._open()
        self.assertIsNone(window.solver_input_path)
        self.assertIsNone(window.solver_output_path)
        self.assertIsNone(window._solver_mesh_ctx)
        self.assertIsNone(window._pending_force_result_load)
        self.assertIsNone(window._pending_analysis_args)
        self.assertEqual(window._last_force_diagram_settings, {})
        self.assertEqual(window._analysis_result_metadata_cache, {})
        self.assertEqual(window._force_result_request_token, 5)
        self.assertFalse(window.draw_mode_active)
        self.assertFalse(window.draw_area_mode_active)
        self.assertFalse(window.picking_replicate)
        self.assertIsNone(window.draw_start_node)
        self.assertEqual(window._current_area_nodes, [])
        self.assertFalse(window.act_draw_frame.isChecked())
        for canvas in project_canvases(window):
            canvas.hide_area_preview.assert_called_once()
            canvas.hide_preview_line.assert_called_once()
            self.assertFalse(canvas.snapping_enabled)

    def test_running_analysis_blocks_switch_before_read(self):
        for target in ('worker', '_buckling_thread', '_solid_analysis_dialog'):
            with self.subTest(target=target):
                job = SimpleNamespace(isRunning=Mock(return_value=True))
                setattr(self.window, target, SimpleNamespace(worker=job) if target == '_solid_analysis_dialog' else job)
                model = self.window.model
                with patch('app.project_session.QMessageBox.information') as message:
                    self._open()
                self.assertIs(self.window.model, model)
                self.assertFalse(ProgressDialog.instances)
                self.window._check_unsaved_changes.assert_not_called()
                message.assert_called_once()
                delattr(self.window, target)

    def test_old_tributary_signals_cannot_trigger_new_analysis(self):
        self._write_valid()
        window = self.window
        old_generator = window._tributary_generator = Generator(window.model)
        old_generator.signal_redraw_requested.connect(window._on_tributary_update_received)
        old_generator.signal_all_loads_ready.connect(window._continue_analysis_after_loads)
        window._pending_analysis_args = ('OLD_CASE', True)
        self._open()
        self.assertFalse(hasattr(window, '_tributary_generator'))
        old_generator.signal_redraw_requested.emit()
        old_generator.signal_all_loads_ready.emit()
        window._proceed_with_analysis.assert_not_called()
        window.refresh_load_display.assert_not_called()
        # A queued delivery from the old QObject must also fail the ownership guard.
        window._tributary_generator = Generator(window.model)
        window._pending_analysis_args = ('NEW_CASE', True)
        old_generator.signal_all_loads_ready.connect(window._continue_analysis_after_loads)
        old_generator.signal_all_loads_ready.emit()
        window._proceed_with_analysis.assert_not_called()
        self.assertEqual(window._pending_analysis_args, ('NEW_CASE', True))

    def test_stopped_worker_cannot_deliver_old_result_into_new_project(self):
        self._write_valid()
        window = self.window
        worker = window.worker = FinishedWorker()
        worker.signal_finished.connect(window.finish_analysis_sequence)
        self._open()
        worker.cancel.assert_called_once()
        worker.deleteLater.assert_called_once()
        self.assertIsNone(window.worker)
        worker.signal_finished.emit(True, 'Late old result')
        # Simulate a queued delivery that survived disconnect.
        worker.signal_finished.connect(window.finish_analysis_sequence)
        worker.signal_finished.emit(True, 'Late queued result')
        self.assertEqual(window.model.name, 'New project')
        self.assertIsNone(window.solver_output_path)
        self.assertIsNone(window.solver_input_path)
        self.assertFalse(window.is_locked)

    def test_terminal_open_uses_same_session_cleanup(self):
        old_model = self.window.model
        candidate = StructuralModel('Terminal project')
        candidate.file_path = str(self.path)
        candidate.graphics_settings = {}
        self.window.graphics_settings['visible_load_patterns'] = ['OLD_CASE']
        self.window.draw_dialog = ProjectDialog(self.window, old_model)
        self.window._on_cli_file_opened(candidate)
        self.assertIs(self.window.model, candidate)
        self.assertIs(self.window.terminal_model, candidate)
        self.assertEqual(self.window.selected_node_ids, [])
        self.assertIsNone(self.window.draw_dialog)
        self.assertNotIn('visible_load_patterns', self.window.graphics_settings)
        self.assertEqual(self.window.undo_stack.count(), 0)

    def test_terminal_switch_block_restores_original_terminal_model(self):
        old_model = self.window.model
        candidate = StructuralModel('Blocked terminal project')
        self.window.terminal_model = candidate
        self.window.worker = SimpleNamespace(isRunning=lambda: True)
        with patch('app.project_session.QMessageBox.information'):
            self.window._on_cli_file_opened(candidate)
        self.assertIs(self.window.model, old_model)
        self.assertIs(self.window.terminal_model, old_model)
        self.assertEqual(self.window.undo_stack.count(), 1)

    def test_actual_window_open_switch_corrupt_open_and_close(self):
        from tests.test_startup_window import WINDOW_SETUP
        script = '''
            from unittest.mock import patch
            from PyQt6.QtWidgets import QMessageBox
            from core.model import StructuralModel, LoadCase
            from app.dialogs.draw_dialog import DrawFrameDialog
            from app.dialogs.view_options_dialog import ViewOptionsDialog
            from app.dialogs.display_forces_dialog import DisplayForcesDialog
            from app.dialogs.display_reactions_dialog import DisplayReactionsDialog
            import os
            import tempfile
            from pathlib import Path
            with tempfile.TemporaryDirectory() as directory:
                first_path = Path(directory) / 'first.mf'
                second_path = Path(directory) / 'second.mf'
                first = StructuralModel('First file')
                first.add_node(1, 2, 3)
                first.load_cases['ONLY_FIRST'] = LoadCase('ONLY_FIRST', 'Linear Static')
                first.graphics_settings = {'show_grid': False, 'visible_load_patterns': ['ONLY_FIRST']}
                first.save_to_file(first_path)
                second = StructuralModel('Second file')
                second.load_cases.clear()
                second.load_cases['ONLY_SECOND'] = LoadCase('ONLY_SECOND', 'Linear Static')
                second.add_node(4, 5, 6)
                second.save_to_file(second_path)
                with patch.object(QMessageBox, 'critical') as error:
                    window.on_open_model(str(first_path))
                    assert window.model.name == 'First file'
                    old = window.model
                    window.selected_node_ids = [1]
                    window.draw_dialog = DrawFrameDialog(old, window)
                    window._view_options_dialog = ViewOptionsDialog(window)
                    window.model_tree.search_box.setText('ONLY_FIRST')
                    DisplayForcesDialog.last_settings = {'load_case': 'ONLY_FIRST', 'base_path': str(first_path)}
                    DisplayReactionsDialog.last_settings = {'load_case': 'ONLY_FIRST'}
                    window.canvas2.visible_load_patterns = ['ONLY_FIRST']
                    window.on_open_model(str(second_path))
                    assert window.model.name == 'Second file'
                    assert set(window.model.load_cases) == {'ONLY_SECOND'}, window.model.load_cases
                    assert window.selected_node_ids == []
                    assert window.draw_dialog is None
                    assert not hasattr(window, '_view_options_dialog')
                    assert window.model_tree.search_box.text() == ''
                    assert DisplayForcesDialog.last_settings == {}
                    assert DisplayReactionsDialog.last_settings == {}
                    assert window.canvas.visible_load_patterns == []
                    assert window.canvas2.visible_load_patterns == []
                    assert window.canvas.show_grid and window.canvas2.show_grid
                    window.on_open_model(str(first_path))
                    assert 'ONLY_FIRST' in window.model.load_cases
                    assert 'ONLY_SECOND' not in window.model.load_cases
                    old = window.model
                    broken = Path(directory) / 'broken.mf'
                    broken.write_text('{')
                    window.on_open_model(str(broken))
                    assert window.model is old
                    assert error.call_count == 1
                    window.on_close_project()
                    assert window.model is not None and window.model.name == 'Second file'
                    window.on_close_project()
                    assert window.model is None
                    assert window.canvas.current_model is None
                    assert window.canvas2.current_model is None
                    assert window.terminal_panel._dispatcher.model is None
                context.app.processEvents()
        '''
        with tempfile.TemporaryDirectory() as directory:
            task_home = Path(directory)
            temporary = task_home / 'tmp'
            temporary.mkdir()
            env = os.environ.copy()
            env.update({'QT_QPA_PLATFORM': 'offscreen', 'HOME': str(task_home),
                        'USERPROFILE': str(task_home), 'LOCALAPPDATA': str(task_home / 'local'),
                        'XDG_CACHE_HOME': str(task_home / 'cache'),
                        'MPLCONFIGDIR': str(task_home / 'matplotlib'),
                        'TEMP': str(temporary), 'TMP': str(temporary)})
            result = subprocess.run([sys.executable, '-B', '-c', WINDOW_SETUP + textwrap.dedent(script)],
                                    cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
