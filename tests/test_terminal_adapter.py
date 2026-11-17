"""Terminal transactions share desktop Undo and preserve existing references."""

import ast
import contextlib
import io
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QUndoCommand, QUndoStack
from PyQt6.QtWidgets import QApplication

from app.terminal_adapter import TerminalAdapterController
from core.api.adapter import ModelAdapter
from core.api.transactions import ModelState, clone_model, commit_edit
from core.model import StructuralModel
from core.properties import (Material, RectangularSection, NonlinearMaterialData,
                             ManderConfinementData, MaterialDamping,
                             build_unconfined_twin)
from core.terminal_panel import TerminalPanel


class _MoveNode(QUndoCommand):
    def __init__(self, node):
        super().__init__("Manual move")
        self.node = node

    def redo(self):
        self.node.x += 2

    def undo(self):
        self.node.x -= 2


class TerminalAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = StructuralModel("live")
        self.material = Material("C30", 3e7, 0.2, 2400, "Concrete")
        self.section = RectangularSection("B", self.material, 0.3, 0.5)
        self.model.materials["C30"] = self.material
        self.model.sections["B"] = self.section
        self.node = self.model.add_node(0, 0, 0)
        self.node2 = self.model.add_node(4, 0, 0)
        self.element = self.model.add_element(self.node, self.node2, self.section)
        self.model.results = {"unmodified": [1, 2]}
        self.model.has_results = True
        self.model.active_results_path = "old-results.json"
        self.model.active_modal_results_path = "old-modal.json"
        self.model.valid_result_paths = ["old-results.json"]
        self.model.file_path = "keep.mf"
        self.model.saved_unit_system = "N, mm, C"
        self.refresh = Mock()
        self.window = SimpleNamespace(
            model=self.model, is_locked=False, undo_stack=QUndoStack(),
            _on_cli_inputs_changed=Mock(), _perform_undo=Mock(), _perform_redo=Mock(),
        )
        self.window.undo_stack.indexChanged.connect(self.refresh)
        self.controller = TerminalAdapterController(self.window)

    def tearDown(self):
        # Stack destruction emits indexChanged. Dispose it while the test's
        # connected Python callbacks still exist, instead of during later GC.
        self.window.undo_stack.blockSignals(True)
        self.window.undo_stack.clear()
        self.window.undo_stack.deleteLater()
        self.application.processEvents()

    def test_edit_undo_redo_interleaved_with_manual_command_preserves_identity(self):
        nodes = self.model.nodes
        restraints = self.node.restraints
        self.window.undo_stack.push(_MoveNode(self.node))
        self.controller.run(lambda m: setattr(m.nodes[1], "x", 7), "API move")
        self.assertIs(self.model.nodes, nodes)
        self.assertIs(self.model.nodes[1], self.node)
        self.assertIs(self.node.restraints, restraints)
        self.assertIs(self.element.node_i, self.node)
        self.assertIs(self.element.section, self.section)
        self.assertIs(self.section.material, self.material)
        self.assertEqual(self.node.x, 7)
        self.window.undo_stack.undo()
        self.assertEqual(self.node.x, 2)
        self.window.undo_stack.undo()
        self.assertEqual(self.node.x, 0)
        self.window.undo_stack.redo()
        self.window.undo_stack.redo()
        self.assertEqual(self.node.x, 7)
        self.assertEqual(self.model.file_path, "keep.mf")
        self.assertEqual(self.model.saved_unit_system, "N, mm, C")
        self.assertEqual(self.refresh.call_count, 6)

    def test_creation_undo_redo_reuses_created_object_and_counters(self):
        created_ids = self.controller.run(lambda m: [m.add_node(8, 0, 0).id], "Create node")
        self.assertEqual(created_ids, [3])
        new_node = self.model.nodes[3]
        self.window.undo_stack.undo()
        self.assertNotIn(3, self.model.nodes)
        self.assertEqual(self.model._node_counter, 3)
        self.window.undo_stack.redo()
        self.assertIs(self.model.nodes[3], new_node)
        self.assertEqual(self.model._node_counter, 4)

    def test_failed_edit_keeps_full_live_state_results_and_history(self):
        original_results = self.model.results

        def broken(candidate):
            candidate.nodes[1].x = 100
            candidate.loads.append("invalid")
            candidate.add_node(99, 0, 0)
            raise ValueError("invalid input")

        with self.assertRaisesRegex(ValueError, "invalid input"):
            self.controller.run(broken)
        self.assertEqual(self.node.x, 0)
        self.assertEqual(len(self.model.nodes), 2)
        self.assertEqual(self.model.loads, [])
        self.assertIs(self.model.results, original_results)
        self.assertTrue(self.model.has_results)
        self.assertEqual(self.window.undo_stack.count(), 0)
        self.refresh.assert_not_called()
        self.window._on_cli_inputs_changed.assert_not_called()

    def test_input_edit_invalidates_results_without_restoring_them_on_undo(self):
        self.controller.run(lambda m: setattr(m.nodes[1], "x", 1))
        for replay in (None, self.window.undo_stack.undo, self.window.undo_stack.redo):
            if replay is not None:
                replay()
            self.assertEqual(self.model.results, {})
            self.assertFalse(self.model.has_results)
            self.assertIsNone(self.model.active_results_path)
            self.assertIsNone(self.model.active_modal_results_path)
            self.assertEqual(self.model.valid_result_paths, [])
        self.assertEqual(self.window._on_cli_inputs_changed.call_count, 3)

    def test_locks_and_active_jobs_guard_edits_but_allow_read_commands(self):
        self.window.is_locked = True
        with self.assertRaisesRegex(RuntimeError, "locked"):
            self.controller.run(lambda m: setattr(m.nodes[1], "x", 1))
        self.controller.preflight("get")
        self.window.is_locked = False
        for name, job in (
            ("worker", SimpleNamespace(isRunning=lambda: True)),
            ("_buckling_thread", SimpleNamespace(isRunning=lambda: True)),
            ("_solid_analysis_dialog", SimpleNamespace(
                worker=SimpleNamespace(isRunning=lambda: True))),
            ("_tributary_generator", SimpleNamespace(is_busy=lambda: True)),
            ("_pending_analysis_args", ("DEAD", False)),
        ):
            setattr(self.window, name, job)
            for action in ("set", "mat", "undo", "redo", "open", "solve", "unlock"):
                with self.subTest(source=name, action=action):
                    with self.assertRaisesRegex(RuntimeError, "Finish or stop"):
                        self.controller.preflight(action)
            self.controller.preflight("inspect")
            setattr(self.window, name, None)
        self.assertEqual(self.node.x, 0)
        self.assertEqual(self.window.undo_stack.count(), 0)

    def test_cli_undo_redo_use_existing_desktop_callbacks(self):
        self.controller.undo()
        self.controller.redo()
        self.window._perform_undo.assert_called_once()
        self.window._perform_redo.assert_called_once()

    def test_changed_session_during_validation_rejects_candidate(self):
        def switch(candidate):
            candidate.nodes[1].x = 12
            self.window.model = StructuralModel("new")

        with self.assertRaisesRegex(RuntimeError, "active model changed"):
            self.controller.run(switch)
        self.assertEqual(self.node.x, 0)
        self.assertEqual(self.window.undo_stack.count(), 0)

    def test_command_replay_cannot_write_previous_session(self):
        self.controller.run(lambda m: setattr(m.nodes[1], "x", 2))
        self.window.model = StructuralModel("new")
        self.window.undo_stack.undo()
        self.assertEqual(self.node.x, 2)
        self.assertEqual(self.window.model.nodes, {})

    def test_snapshot_handles_canonical_references_lists_arrays_and_shared_data(self):
        self.model.extra = {"shared": self.node.restraints}
        candidate, origins = clone_model(self.model)
        candidate.elements[1].joint_offset_i[:] = [1, 2, 3]
        candidate.nodes[1].restraints[0] = True
        ModelState.capture(candidate, origins).apply(self.model)
        self.assertIs(self.model.extra["shared"], self.node.restraints)
        self.assertTrue(self.node.restraints[0])
        self.assertEqual(self.element.joint_offset_i.tolist(), [1, 2, 3])

    def test_standalone_commit_uses_same_identity_preserving_transaction(self):
        result, before, after = commit_edit(
            self.model, lambda m: (setattr(m.nodes[1], "x", 6), "result")[1])
        self.assertEqual(result, "result")
        self.assertIs(self.model.nodes[1], self.node)
        self.assertEqual(self.node.x, 6)
        before.apply(self.model)
        self.assertEqual(self.node.x, 0)
        after.apply(self.model)
        self.assertEqual(self.node.x, 6)

    def test_core_operation_replacing_root_collections_preserves_live_containers(self):
        loads = self.model.loads
        sections = self.model.sections

        def replace(candidate):
            candidate.loads = [{"assigned": 1}]
            candidate.sections = dict(candidate.sections)

        self.controller.run(replace)
        self.assertIs(self.model.loads, loads)
        self.assertIs(self.model.sections, sections)
        self.assertIs(self.model.sections["B"], self.section)
        self.assertEqual(loads, [{"assigned": 1}])
        self.window.undo_stack.undo()
        self.assertIs(self.model.loads, loads)
        self.assertEqual(loads, [])
        self.window.undo_stack.redo()
        self.assertIs(self.model.loads, loads)
        self.assertEqual(loads, [{"assigned": 1}])

    def test_geometry_edit_invalidates_solver_and_canvas_mesh_snapshots(self):
        self.model._mesh_map = {"frame_split": {1: [2]}}
        self.model._canvas_mesh_map = {"obsolete": [1]}
        self.model._last_new_mesh_nodes = {9}
        self.model._is_solver_mesh_copy = True
        self.controller.run(lambda m: setattr(m.nodes[1], "x", 0.1))
        for name in ("_mesh_map", "_canvas_mesh_map", "_last_new_mesh_nodes"):
            self.assertIsNone(getattr(self.model, name))
        self.assertFalse(self.model._is_solver_mesh_copy)

    def test_real_adapter_twin_refresh_preserves_owned_nested_dataclass_references(self):
        self.material.nonlinear = NonlinearMaterialData(
            mander=ManderConfinementData(mander_type="Confined_Rect"))
        self.material.damping = MaterialDamping(modal_ratio=.05)
        twin = self.model.add_material(build_unconfined_twin(self.material))
        nonlinear, mander, damping = twin.nonlinear, twin.nonlinear.mander, twin.damping
        adapter = ModelAdapter(lambda: self.window.model,
                               mutation_runner=self.controller.run)
        adapter.set("materials.C30.nonlinear.eps_c0", .0025)
        for step, expected in ((None, .0025), (self.window.undo_stack.undo, .002),
                               (self.window.undo_stack.redo, .0025)):
            if step is not None:
                step()
            self.assertIs(self.model.materials[twin.name], twin)
            self.assertIs(twin.nonlinear, nonlinear)
            self.assertIs(twin.nonlinear.mander, mander)
            self.assertIs(twin.damping, damping)
            self.assertEqual(nonlinear.eps_c0, expected)
            self.assertEqual(mander.mander_type, "Unconfined")

    def test_full_nonlinear_replacement_preserves_owned_data_and_reference_changes(self):
        self.material.nonlinear = NonlinearMaterialData()
        nonlinear, mander = self.material.nonlinear, self.material.nonlinear.mander
        second = Material("C40", 3.5e7, .2, 2400, "Concrete")
        self.model.add_material(second)
        adapter = ModelAdapter(lambda: self.window.model,
                               mutation_runner=self.controller.run)
        adapter.set("materials.C30.nonlinear", {"eps_c0": .0025})
        self.assertIs(self.material.nonlinear, nonlinear)
        self.assertIs(self.material.nonlinear.mander, mander)
        self.assertEqual(nonlinear.eps_c0, .0025)
        self.window.undo_stack.undo()
        self.assertIs(self.material.nonlinear.mander, mander)
        self.assertEqual(nonlinear.eps_c0, .002)
        self.window.undo_stack.redo()
        adapter.set("sections.B.material", "C40")
        self.assertIs(self.section.material, second)
        self.assertIs(self.model.materials["C40"], second)
        self.window.undo_stack.undo()
        self.assertIs(self.section.material, self.material)

    def test_desktop_wiring_is_confined_to_terminal(self):
        source = ast.parse((Path(__file__).resolve().parents[1] / "app/main.py")
                           .read_text(encoding="utf-8-sig"))
        cls = next(node for node in source.body if isinstance(node, ast.ClassDef)
                   and node.name == "MainWindow")
        calls = [node for node in ast.walk(cls) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "TerminalPanel"]
        self.assertEqual(len(calls), 1)
        keywords = {item.arg for item in calls[0].keywords}
        self.assertTrue({"mutation_runner", "preflight", "undo_callback", "redo_callback"}
                        .issubset(keywords))

    def test_actual_terminal_panel_generic_and_short_commands_share_gui_undo(self):
        import sys
        stdout, stderr = sys.stdout, sys.stderr
        old_refresh = Mock()
        self.window._perform_undo.side_effect = self.window.undo_stack.undo
        self.window._perform_redo.side_effect = self.window.undo_stack.redo
        panel = TerminalPanel(
            self.model, on_model_modified=old_refresh,
            mutation_runner=self.controller.run,
            preflight=self.controller.preflight,
            undo_callback=self.controller.undo, redo_callback=self.controller.redo,
        )

        def enter(command):
            panel._input.setText(command)
            panel._on_enter()

        try:
            enter("set nodes.1.x 1.5")
            self.assertEqual(self.node.x, 1.5)
            self.assertIs(panel._dispatcher.model, self.model)
            enter("mod_mat C30 E=4e7")
            self.assertEqual(self.material.E, 4e7)
            self.assertEqual(self.window.undo_stack.count(), 2)
            self.assertEqual(panel._dispatcher.undo_stack, [])
            enter("undo")
            self.assertEqual(self.material.E, 3e7)
            self.assertEqual(self.node.x, 1.5)
            enter("undo")
            self.assertEqual(self.node.x, 0)
            enter("redo")
            self.assertEqual(self.node.x, 1.5)
            old_refresh.assert_not_called()
            self.assertEqual(self.refresh.call_count, 5)
            self.window.is_locked = True
            enter("set nodes.1.x 99")
            self.assertEqual(self.node.x, 1.5)
            self.assertIn("locked", panel._output.toPlainText())
            self.window.is_locked = False
            new_model = StructuralModel("next session")
            new_node = new_model.add_node(3, 0, 0)
            self.window.model = new_model
            self.window.undo_stack.clear()
            panel.set_model(new_model)
            enter("set nodes.1.x 8")
            self.assertEqual(new_node.x, 8)
            self.assertEqual(self.node.x, 1.5)
            self.assertIs(panel._dispatcher.model, new_model)
            self.assertEqual(self.window.undo_stack.count(), 1)
        finally:
            panel.hide()
            panel.deleteLater()
            sys.stdout, sys.stderr = stdout, stderr

    def test_actual_desktop_result_cleanup_preserves_active_modeling_mode(self):
        from app.project_session import project_canvases
        source = ast.parse((Path(__file__).resolve().parents[1] / "app/main.py")
                           .read_text(encoding="utf-8-sig"))
        cls = next(node for node in source.body if isinstance(node, ast.ClassDef)
                   and node.name == "MainWindow")
        method = next(node for node in cls.body if isinstance(node, ast.FunctionDef)
                      and node.name == "_on_cli_inputs_changed")
        namespace = {"project_canvases": project_canvases}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])),
                     "desktop terminal result cleanup", "exec"), namespace)
        mode = object()
        window = self.window
        window.quick_area_mode_active = True
        window.draw_dialog = mode
        window._hide_statusbar_results_widgets = Mock()
        window._analysis_result_metadata_cache = {"old": "result"}
        for name in ("btn_deform", "btn_play_anim", "action_deform_opts",
                     "action_display_forces", "action_display_reactions",
                     "action_plot_functions", "action_pushover_curve",
                     "action_hinge_results", "action_os_diag"):
            setattr(window, name, Mock())
        window.canvas = SimpleNamespace(
            clear_force_diagrams=Mock(), clear_reaction_diagram=Mock(),
            set_view_overrides=Mock(), invalidate_animation_cache=Mock(),
            animation_manager=SimpleNamespace(stop_animation=Mock()),
            clear_ltha_history=Mock(), snapping_enabled=True,
        )
        window.canvas2 = SimpleNamespace(
            clear_force_diagrams=Mock(), clear_reaction_diagram=Mock(),
            set_view_overrides=Mock(), invalidate_animation_cache=Mock(),
            clear_ltha_history=Mock(), snapping_enabled=True,
        )
        namespace["_on_cli_inputs_changed"](window)
        self.assertTrue(window.quick_area_mode_active)
        self.assertIs(window.draw_dialog, mode)
        self.assertEqual(window._analysis_result_metadata_cache, {})
        for canvas in (window.canvas, window.canvas2):
            self.assertTrue(canvas.snapping_enabled)
            canvas.clear_force_diagrams.assert_called_once()
            canvas.clear_reaction_diagram.assert_called_once_with(self.model)
            self.assertFalse(canvas.view_deflected)


if __name__ == "__main__":
    unittest.main()
