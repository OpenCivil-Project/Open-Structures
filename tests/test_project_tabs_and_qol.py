"""End-to-end tests for multi-document tabs and the 5 QoL features."""

from pathlib import Path
import unittest

from tests import test_startup_window as _startup_mod


class ProjectTabsAndQoLTests(unittest.TestCase):
    def _run_window(self, script: str):
        _startup_mod.StartupWindowTests.run_window_script(self, script)

    def test_no_leak_and_round_trip_and_undo_isolation(self):
        self._run_window("""
            import json
            import tempfile
            from pathlib import Path
            from PyQt6.QtGui import QUndoCommand, QVector3D
            from PyQt6.QtWidgets import QDialog
            from app.dialogs.draw_dialog import DrawFrameDialog
            from app.dialogs.display_forces_dialog import DisplayForcesDialog
            from app.dialogs.display_reactions_dialog import DisplayReactionsDialog
            from app.project_session import project_canvases
            from core.model import StructuralModel, LoadCase
            from core.properties import Material, RectangularSection
            from core.units import unit_registry

            class MoveNodeX(QUndoCommand):
                def __init__(self, node, dx):
                    super().__init__("Move Node X")
                    self.node = node
                    self.dx = dx
                def redo(self):
                    self.node.x += self.dx
                def undo(self):
                    self.node.x -= self.dx

            def _make_model(name, x0, unit_label):
                m = StructuralModel(name)
                mat = Material("C30", 3.2e10, 0.2, 24000.0, "Concrete", 0.0, 0.0)
                m.add_material(mat)
                sec = RectangularSection("B30x50", mat, 0.3, 0.5)
                m.add_section(sec)
                n1 = m.add_node(x0, 0.0, 0.0)
                n2 = m.add_node(x0 + 5.0, 0.0, 3.0)
                m.add_element(n1, n2, sec)
                m.load_cases[f"CASE_{name}"] = LoadCase(f"CASE_{name}", "Linear Static")
                m.saved_unit_system = unit_label
                return m

            with tempfile.TemporaryDirectory() as directory:
                path_a = Path(directory) / "ModelA.mf"
                path_b = Path(directory) / "ModelB.mf"
                ma = _make_model("Alpha", 0.0, "kN, m, C")
                ma.save_to_file(path_a)
                mb = _make_model("Beta", 100.0, "kN, m, C")
                mb.save_to_file(path_b)

                # Open A
                window.on_open_model(str(path_a))
                assert len(window._tab_manager.documents) == 1
                model_a = window.model
                node_a = model_a.nodes[1]
                elem_a = model_a.elements[1]

                # Mutate A: units, camera, 2D plane, selection, dirty edit, dialogs, tree search
                window.canvas.camera.anim.stop()
                window.combo_units.setCurrentText("kip, ft, F")
                window.canvas.opts["center"] = QVector3D(1.5, 2.5, 3.5)
                window.canvas.opts["distance"] = 42.0
                window.canvas.opts["azimuth"] = -60.0
                window.canvas.opts["elevation"] = 25.0
                window.canvas.opts["fov"] = 0.0
                window.canvas.camera.t_center = QVector3D(1.5, 2.5, 3.5)
                window.canvas.camera.t_dist = 42.0
                window.canvas.camera.t_az = -60.0
                window.canvas.camera.t_el = 25.0
                window.canvas.camera.last_c_az = -60.0
                window.canvas.camera.last_c_el = 25.0
                window.canvas.camera.last_c_d = 42.0
                window.canvas._view_mode = "XY"
                window.canvas._plane_state = 2
                window.canvas._grid_index = 1
                window.canvas.active_view_plane = {"axis": "z", "value": 3.0}
                window.selected_node_ids = [1]
                window.selected_ids = [1]
                window.add_command(MoveNodeX(node_a, 7.0))
                assert node_a.x == 7.0
                assert window._tab_manager.tab_strip.tab_bar.tabText(0) == "ModelA.mf*"
                fp_a_before = window._history_controller._live_fingerprint()

                window.draw_dialog = DrawFrameDialog(model_a, window)
                window.draw_dialog.show()
                inspector = QDialog(window)
                inspector.model = model_a
                inspector.show()
                window.model_tree.search_box.setText("CASE_Alpha")
                DisplayForcesDialog.last_settings = {"load_case": "CASE_Alpha"}
                DisplayReactionsDialog.last_settings = {"load_case": "CASE_Alpha"}

                # Open B (parks A, adopts B)
                window.on_open_model(str(path_b))
                assert len(window._tab_manager.documents) == 2
                model_b = window.model
                assert model_b is not model_a
                assert unit_registry.current_unit_label == "kN, m, C"
                assert window.selected_node_ids == []
                assert window.selected_ids == []
                assert window.model_tree.search_box.text() == ""
                assert DisplayForcesDialog.last_settings == {}
                assert DisplayReactionsDialog.last_settings == {}
                assert not inspector.isVisible()

                # NO-LEAK CHECK: walk active MainWindow, canvases, and visible QDialogs
                forbidden = {id(model_a), id(node_a), id(elem_a)}
                skip_attrs = {"_tab_manager", "undo_group", "_empty_undo_stack", "_autosave_manager"}
                leaks = []

                def _walk(obj, path, depth, seen):
                    oid = id(obj)
                    if oid in forbidden:
                        leaks.append(path)
                        return
                    if depth <= 0 or oid in seen:
                        return
                    seen.add(oid)
                    if isinstance(obj, dict):
                        for k, v in list(obj.items()):
                            _walk(v, f"{path}[{k!r}]", depth - 1, seen)
                    elif isinstance(obj, (list, tuple, set)):
                        for i, v in enumerate(list(obj)[:50]):
                            _walk(v, f"{path}[{i}]", depth - 1, seen)
                    elif hasattr(obj, "__dict__"):
                        for k, v in list(vars(obj).items()):
                            if path == "window" and k in skip_attrs:
                                continue
                            _walk(v, f"{path}.{k}", depth - 1, seen)

                _walk(window, "window", 3, set())
                for ci, cvs in enumerate(project_canvases(window)):
                    _walk(cvs, f"canvas[{ci}]", 3, set())
                for dlg in window.findChildren(QDialog):
                    if dlg.isVisible():
                        _walk(dlg, f"dialog({type(dlg).__name__})", 2, set())
                assert not leaks, f"Leaked ModelA references after switching to B: {leaks}"

                # UNDO ISOLATION: edit B, undo B -> only affects B
                node_b = model_b.nodes[1]
                orig_bx = node_b.x
                window.add_command(MoveNodeX(node_b, 3.0))
                assert node_b.x == orig_bx + 3.0
                assert window.undo_stack.count() == 1
                window._perform_undo()
                assert node_b.x == orig_bx
                assert node_a.x == 7.0  # A untouched!

                # ROUND-TRIP A -> B -> A
                assert window._tab_manager.switch_to_index(0)
                assert window.model is model_a
                assert unit_registry.current_unit_label == "kip, ft, F"
                assert window.selected_node_ids == [1]
                assert window.selected_ids == [1]
                assert window.undo_stack.count() == 1
                assert window.undo_stack.index() == 1
                assert not window.undo_stack.isClean()
                assert window.canvas._view_mode == "XY"
                assert window.canvas._plane_state == 2
                assert window.canvas.active_view_plane == {"axis": "z", "value": 3.0}
                assert abs(window.canvas.opts["distance"] - 42.0) < 1e-6
                assert abs(window.canvas.opts["azimuth"] - (-60.0)) < 1e-6
                assert abs(window.canvas.camera.t_dist - 42.0) < 1e-6
                assert abs(window.canvas.camera.t_center.x() - 1.5) < 1e-6
                assert window._history_controller._live_fingerprint() == fp_a_before

                # Undo / Redo on A still works on live objects
                window._perform_undo()
                assert node_a.x == 0.0
                assert window.undo_stack.isClean()
                assert window._tab_manager.tab_strip.tab_bar.tabText(0) == "ModelA.mf"
                window._perform_redo()
                assert node_a.x == 7.0
                assert window._tab_manager.tab_strip.tab_bar.tabText(0) == "ModelA.mf*"

                # Discard all on shutdown cleanly
                window._tab_manager.documents[0].undo_stack.setClean()
                window._tab_manager.documents[1].undo_stack.setClean()
                window.close()
                context.app.processEvents()
        """)

    def test_tab_lifecycle_start_duplicate_untitled_analysis_lock_and_close_prompts(self):
        self._run_window("""
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch
            from PyQt6.QtGui import QUndoCommand
            from PyQt6.QtWidgets import QMessageBox
            from core.model import StructuralModel

            with tempfile.TemporaryDirectory() as directory:
                p1 = Path(directory) / "One.mf"
                p2 = Path(directory) / "Two.mf"
                m1 = StructuralModel("One"); m1.add_node(0, 0, 0); m1.save_to_file(p1)
                m2 = StructuralModel("Two"); m2.add_node(1, 0, 0); m2.save_to_file(p2)

                # Untouched untitled tab gets replaced when opening a file
                blank = StructuralModel("Untitled")
                window._tab_manager.create_new_document(blank, "kN, m, C", mark_dirty=False)
                assert len(window._tab_manager.documents) == 1
                assert window._tab_manager.active_doc.is_untouched_untitled()

                window.on_open_model(str(p1))
                assert len(window._tab_manager.documents) == 1
                assert window.model.name == "One"

                # Make dirty edit on One, then open Two -> adds second tab
                window.add_command(QUndoCommand("Edit One"))
                window.on_open_model(str(p2))
                assert len(window._tab_manager.documents) == 2
                assert window.model.name == "Two"

                # Re-opening One focuses Tab 0 without losing unsaved edits
                window.on_open_model(str(p1))
                assert len(window._tab_manager.documents) == 2
                assert window._tab_manager.active_index() == 0
                assert window.undo_stack.count() == 1
                assert not window.undo_stack.isClean()

                # Start tab switches to welcome overlay without closing tabs
                window.show()
                context.app.processEvents()
                assert window._tab_manager.switch_to_start()
                assert window.model is None
                assert window.welcome_overlay.isVisible()
                assert len(window._tab_manager.documents) == 2
                assert window._tab_manager.tab_strip.btn_start.isChecked()

                # Clicking back to Tab 1 restores Two
                assert window._tab_manager.switch_to_index(1)
                assert window.model.name == "Two"
                assert not window.welcome_overlay.isVisible()

                # Cycle tabs Ctrl+Tab / Ctrl+Shift+Tab
                assert window._tab_manager.cycle_tabs(1)
                assert window._tab_manager.active_index() == 0
                assert window._tab_manager.cycle_tabs(-1)
                assert window._tab_manager.active_index() == 1

                # Reorder tabs via drag
                window._tab_manager._on_tab_moved(0, 1)
                assert window._tab_manager.documents[0].base_title() == "Two.mf"
                assert window._tab_manager.documents[1].base_title() == "One.mf"
                assert window._tab_manager.active_index() == 0

                # Running analysis blocks switching & closing
                window.worker = SimpleNamespace(isRunning=lambda: True)
                with patch("app.project_session.QMessageBox.information") as info_box:
                    assert not window._tab_manager.switch_to_index(1)
                    assert not window._tab_manager.switch_to_start()
                    assert not window._tab_manager.close_tab(1)
                    assert info_box.call_count == 3
                assert window.model.name == "Two"
                window.worker = None

                # Make Two dirty too -> closeEvent prompts consolidated SaveAll/Discard/Cancel
                window.add_command(QUndoCommand("Edit Two"))
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as qbox:
                    assert not window._tab_manager.prompt_unsaved_for_app_close()
                    qbox.assert_called_once()
                    args = qbox.call_args[0]
                    assert "2 open projects" in args[2]
                    assert "Two.mf" in args[2] and "One.mf" in args[2]

                # Close inactive dirty tab (index 1: One.mf) with Discard
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard) as qbox:
                    assert window._tab_manager.close_tab(1)
                    qbox.assert_called_once()
                assert len(window._tab_manager.documents) == 1
                assert window.model.name == "Two"

                # Clean up
                window._tab_manager.documents[0].undo_stack.setClean()
                window.close()
                context.app.processEvents()
        """)

    def test_qol_drag_drop_prev_selection_stale_banner_and_repeat_last(self):
        self._run_window("""
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PyQt6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
            from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QKeyEvent, QUndoCommand
            from PyQt6.QtWidgets import QLineEdit, QMenu
            from app.commands import CmdAssignRestraints
            from core.model import StructuralModel
            from core.properties import Material, RectangularSection

            with tempfile.TemporaryDirectory() as directory:
                p1 = Path(directory) / "Drop1.mf"
                p2 = Path(directory) / "Drop2.mf"
                txt = Path(directory) / "notes.txt"
                txt.write_text("not a model")

                for p, nm in ((p1, "Drop1"), (p2, "Drop2")):
                    m = StructuralModel(nm)
                    mat = Material("C30", 3.2e10, 0.2, 24000.0, "Concrete", 0.0, 0.0)
                    m.add_material(mat)
                    sec = RectangularSection("B30x50", mat, 0.3, 0.5)
                    m.add_section(sec)
                    n1 = m.add_node(0, 0, 0)
                    n2 = m.add_node(4, 0, 0)
                    n3 = m.add_node(8, 0, 0)
                    m.add_element(n1, n2, sec)
                    m.add_element(n2, n3, sec)
                    m.save_to_file(p)

                # --- 1. DRAG AND DROP ---
                mime_bad = QMimeData()
                mime_bad.setUrls([QUrl.fromLocalFile(str(txt))])
                ev_bad = QDragEnterEvent(QPointF(10, 10).toPoint(), Qt.DropAction.CopyAction, mime_bad, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                window.dragEnterEvent(ev_bad)
                assert not ev_bad.isAccepted()

                mime_ok = QMimeData()
                mime_ok.setUrls([QUrl.fromLocalFile(str(p1)), QUrl.fromLocalFile(str(p2))])
                ev_ok = QDragEnterEvent(QPointF(10, 10).toPoint(), Qt.DropAction.CopyAction, mime_ok, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                window.dragEnterEvent(ev_ok)
                assert ev_ok.isAccepted()

                drop_ev = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime_ok, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                window.dropEvent(drop_ev)
                assert drop_ev.isAccepted()
                context.app.processEvents()
                assert len(window._tab_manager.documents) == 2
                assert window.model.name == "Drop2"

                # --- 2. GET PREVIOUS SELECTION ---
                window.selected_node_ids = [1, 2]
                window.selected_ids = [1]
                window.on_select_none()
                assert window.selected_node_ids == [] and window.selected_ids == []
                window.on_select_previous()
                assert window.selected_node_ids == [1, 2]
                assert window.selected_ids == [1]

                # After a command that clears selection in redo() (like assign/delete commands)
                class _AssignAndClear(QUndoCommand):
                    def __init__(self, win):
                        super().__init__("Assign and Clear")
                        self.win = win
                    def redo(self):
                        self.win.selected_node_ids = []
                        self.win.selected_ids = []
                    def undo(self):
                        pass

                window.selected_node_ids = [1, 3]
                window.selected_ids = []
                window.add_command(_AssignAndClear(window))
                assert window.selected_node_ids == []
                window.on_select_previous()
                assert set(window.selected_node_ids) == {1, 3}

                # Also after CmdAssignRestraints + Escape/None
                cmd_r = CmdAssignRestraints(window.model, window, [1, 3], [True, True, True, True, True, True])
                window.add_command(cmd_r)
                window.on_select_none()
                del window.model.nodes[3]
                window.on_select_previous()
                assert window.selected_node_ids == [1]

                # Isolated per tab: Tab 0 has no previous selection
                assert window._tab_manager.switch_to_index(0)
                assert window._get_prev_selection_store() is None
                assert window._tab_manager.switch_to_index(1)

                # --- 3. SOFT OUTDATED-RESULTS BANNER ---
                window.show()
                context.app.processEvents()
                assert not window.stale_results_banner.isVisible()
                window._tab_manager.on_analysis_completed()
                assert not window.stale_results_banner.isVisible()

                # Edit after analysis -> banner appears
                window.add_command(QUndoCommand("Post-run edit"))
                assert window.stale_results_banner.isVisible()

                # Dismiss hides banner at current undo index
                window.stale_results_banner.btn_dismiss.click()
                assert not window.stale_results_banner.isVisible()

                # Another edit -> banner reappears
                window.add_command(QUndoCommand("Second edit"))
                assert window.stale_results_banner.isVisible()

                # Switching to Tab 0 (never analyzed) hides banner; back to Tab 1 restores it
                window._tab_manager.switch_to_index(0)
                assert not window.stale_results_banner.isVisible()
                window._tab_manager.switch_to_index(1)
                assert window.stale_results_banner.isVisible()

                # Undoing back to analysis_undo_index automatically clears banner!
                window._perform_undo()
                window._perform_undo()
                assert not window.stale_results_banner.isVisible()

                # --- 4. REPEAT LAST COMMAND ---
                # Non-repeatable action (e.g. action_save) is NOT recorded
                window._last_repeatable_action = None
                window.action_save.setEnabled(False)  # sanity
                # Simulate triggering a repeatable action
                triggered_count = []
                dummy_slot = lambda: triggered_count.append(1)
                # Hook a repeatable action (Move...)
                move_act = next(a for a in window._edit_repeatable_actions if "Move" in a.text())
                with patch.object(window, "on_edit_move", side_effect=dummy_slot):
                    move_act.triggered.disconnect()
                    move_act.triggered.connect(lambda: (window._record_repeatable_action(move_act), dummy_slot()))
                    move_act.trigger()
                    assert window._last_repeatable_action is move_act
                    assert "Move" in window.action_repeat_last.text()
                    assert window.action_repeat_last.isEnabled()

                    # Space key on idle canvas repeats it
                    window.setFocus()
                    ev_space = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " ")
                    window.keyPressEvent(ev_space)
                    assert len(triggered_count) == 2

                    # Does NOT fire while a QLineEdit has focus
                    le = QLineEdit(window)
                    le.show()
                    le.setFocus()
                    context.app.processEvents()
                    with patch("app.main.QApplication.focusWidget", return_value=le):
                        window.keyPressEvent(ev_space)
                    assert len(triggered_count) == 2

                    # Does NOT fire while draw mode is active
                    window.draw_mode_active = True
                    window.keyPressEvent(ev_space)
                    assert len(triggered_count) == 2
                    window.draw_mode_active = False

                    # Right-click context menu contains "Repeat: Move"
                    captured_actions = []
                    def _fake_exec(self_menu, pos):
                        captured_actions.extend(a.text() for a in self_menu.actions())
                        return None
                    with patch.object(QMenu, "exec", _fake_exec):
                        window.handle_right_click()
                    assert any("Repeat: Move" in t for t in captured_actions), captured_actions

                for d in window._tab_manager.documents:
                    d.undo_stack.setClean()
                window.close()
                context.app.processEvents()
        """)

    def test_qol_autosave_and_crash_recovery(self):
        self._run_window("""
            import json
            import os
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from PyQt6.QtGui import QUndoCommand
            from app.autosave import AutosaveManager
            from core.model import StructuralModel

            with tempfile.TemporaryDirectory() as directory:
                auto_dir = Path(directory) / "autosave"
                p1 = Path(directory) / "Proj1.mf"
                p2 = Path(directory) / "Proj2.mf"
                m1 = StructuralModel("Proj1"); m1.add_node(0, 0, 0); m1.save_to_file(p1)
                m2 = StructuralModel("Proj2"); m2.add_node(5, 0, 0); m2.save_to_file(p2)
                orig_p1_bytes = p1.read_bytes()

                # Point window's autosave manager to isolated directory & simulated crashed PID
                window._autosave_manager.shutdown_clean()
                window._autosave_manager = AutosaveManager(window, autosave_dir=auto_dir, interval_ms=600000, pid=999999)

                window.on_open_model(str(p1))
                window.on_open_model(str(p2))

                # Clean tabs produce no autosaves
                assert window._autosave_manager.autosave_dirty_documents() == []
                assert not window._autosave_manager.manifest_path.exists()

                # Dirty Tab 0 (parked!) AND Tab 1 (active!)
                doc0 = window._tab_manager.documents[0]
                doc1 = window._tab_manager.documents[1]
                doc0.model.nodes[1].x = 42.0
                doc0.undo_stack.push(QUndoCommand("Parked edit"))
                doc1.model.nodes[1].x = 77.0
                doc1.undo_stack.push(QUndoCommand("Active edit"))

                # Skips when solver is busy
                window.worker = SimpleNamespace(isRunning=lambda: True)
                assert window._autosave_manager.autosave_dirty_documents() == []
                window.worker = None

                # Autosaves BOTH active and parked dirty tabs without touching original .mf
                saved = window._autosave_manager.autosave_dirty_documents()
                assert set(saved) == {doc0.doc_id, doc1.doc_id}
                assert p1.read_bytes() == orig_p1_bytes  # original file untouched!
                assert window._autosave_manager.manifest_path.is_file()

                # Second tick with no further changes skips redundant write
                assert window._autosave_manager.autosave_dirty_documents() == []

                # Simulate clean shutdown NOT running (crash!) -> start new AutosaveManager with current PID
                window._autosave_manager.timer.stop()
                # Close current tabs cleanly without deleting the dead PID's autosave files
                for d in window._tab_manager.documents:
                    d.undo_stack.setClean()
                window._autosave_manager = AutosaveManager(window, autosave_dir=auto_dir, interval_ms=600000)
                window._tab_manager.close_all_tabs()
                assert len(window._tab_manager.documents) == 0

                # New session detects the dead-PID manifest (999999)
                found = window._autosave_manager.find_recoverable_sessions()
                assert len(found) == 2
                recovered = window._autosave_manager.recover_entries(found)
                assert len(recovered) == 2

                by_path = {d.file_path: d for d in recovered}
                assert str(p1) in by_path and str(p2) in by_path
                assert by_path[str(p1)].model.nodes[1].x == 42.0
                assert by_path[str(p2)].model.nodes[1].x == 77.0
                assert by_path[str(p1)].is_dirty()
                assert by_path[str(p2)].is_dirty()
                assert "*" in window._tab_manager.tab_strip.tab_bar.tabText(0)
                assert not (auto_dir / "session_999999.json").exists()

                # Clean save clears force_dirty and autosave entry
                window._tab_manager.switch_to_index(0)
                assert window.on_save_model()
                assert not window._tab_manager.active_doc.is_dirty()

                for d in window._tab_manager.documents:
                    d.force_dirty = False
                    d.undo_stack.setClean()
                window.close()
                context.app.processEvents()
        """)

    def test_dual_viewport_xz_plane_tab_switch_and_soft_tab_style(self):
        self._run_window("""
            from pathlib import Path
            from PyQt6.QtTest import QTest
            from app.ui.theme import set_theme

            masses = Path.cwd() / "Example_Project" / "Masses.mf"
            example = Path.cwd() / "Example_Project" / "Example_File.mf"
            assert masses.is_file() and example.is_file()

            # Soft tab styling: opt out of bright-blue _TabPillOverlay
            bar = window.tab_strip.tab_bar
            assert bar.property("tab_pill_glide") is False
            overlays = [c for c in bar.children() if type(c).__name__ == "_TabPillOverlay"]
            assert not overlays, overlays
            assert "#D6E4F0" in window.tab_strip.styleSheet()

            # Theme listener accepts theme name argument cleanly
            set_theme("Dark", context.app)
            assert "#263849" in window.tab_strip.styleSheet()
            set_theme("Light", context.app)
            assert "#D6E4F0" in window.tab_strip.styleSheet()

            # Dual viewport + XZ plane round-trip without oversized support glyph artifact
            window.resize(1200, 800)
            window.show()
            context.app.processEvents()
            window.on_open_model(str(masses))
            window.on_open_model(str(example))
            window._tab_manager.switch_to_index(0)
            window.btn_dual_view.setChecked(True)
            window._toggle_dual_view(True)
            QTest.qWait(250)
            window.set_view_2d("XZ")
            window.set_view_2d("XZ")
            window.set_view_2d("XZ")
            QTest.qWait(100)
            scale_before = window.canvas2._screen_scale()
            assert window.canvas._view_mode == "XZ"
            assert window.canvas2.linked_plane_outline is not None

            # Switch to Example_File.mf (single viewport) and back to Masses.mf (dual + XZ)
            window._tab_manager.switch_to_index(1)
            QTest.qWait(100)
            assert not window.canvas2_visible
            assert window.canvas2.linked_plane_item is None
            assert window.canvas2.linked_plane_outline is None

            window._tab_manager.switch_to_index(0)
            QTest.qWait(120)
            assert window.canvas2_visible
            assert window.canvas._view_mode == "XZ"
            assert window.canvas._plane_state == 3
            assert window.canvas2.linked_plane_outline is not None
            scale_after = window.canvas2._screen_scale()
            assert abs(scale_after - scale_before) / max(scale_before, 1e-9) < 0.15, (scale_before, scale_after)

            fb = window.canvas2.grabFramebuffer()
            if not fb.isNull() and fb.width() > 50 and fb.height() > 50:
                samples = [fb.pixelColor(fb.width() // 2, y).name() for y in (20, 100, fb.height() - 80, fb.height() - 20)]
                assert all(c != "#667380" for c in samples), samples

            for d in window._tab_manager.documents:
                d.undo_stack.setClean()
            window.close()
            context.app.processEvents()
        """)


if __name__ == "__main__":
    unittest.main()
