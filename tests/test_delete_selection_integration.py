"""Exercise the real Delete entry points without starting the desktop or solver."""

import ast
import copy
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QUndoStack
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog

from app.delete_selection import DeleteSelectionReview
from app.dialogs.delete_selection_dialog import DeleteSelectionDialog
from core.mesh import CableObject
from core.model_tree import ModelTreeDock
from core.model import MemberLoad
from core.properties import CableSection, ShellSection
from tests.test_delete_selection_review import fixture, frame, selection, state


class Harness:
    def __init__(self, model, selected):
        self.model = model
        self.selected_node_ids = list(selected["nodes"])
        self.selected_ids = list(selected["elements"])
        self.selected_area_ids = list(selected["area_elements"])
        self.selected_link_ids = list(selected["links"])
        self.selected_tendon_ids = list(selected["tendons"])
        self.selected_cable_ids = list(selected["cables"])
        self.is_locked = False
        self.messages = []
        self.status = SimpleNamespace(showMessage=self.messages.append)
        self.undo_stack = QUndoStack()
        self.refreshes = 0

    def add_command(self, command):
        if not self.is_locked:
            self.undo_stack.push(command)

    def draw_both_canvases(self):
        self.refreshes += 1


class DeleteSelectionIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        path = Path(__file__).resolve().parents[1] / "app/main.py"
        source = ast.parse(path.read_text(encoding="utf-8"))
        owner = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
        names = {"delete_current_selection", "_delete_tree_selection"}
        methods = [n for n in owner.body if isinstance(n, ast.FunctionDef) and n.name in names]
        namespace = {"QDialog": QDialog}
        exec(compile(ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])),
                     str(path), "exec"), namespace)
        for name in names:
            setattr(Harness, name, namespace[name])

    def test_cancel_keeps_model_selection_and_undo_stack_unchanged(self):
        model, section = fixture()
        members = [frame(model, section, x) for x in (0, 5)]
        win = Harness(model, selection(elements=[m.id for m in members]))
        before = copy.deepcopy(state(model))
        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog") as modal:
            modal.return_value.exec.return_value = QDialog.DialogCode.Rejected
            win.delete_current_selection()
        self.assertEqual(state(model), before)
        self.assertEqual(win.selected_ids, [m.id for m in members])
        self.assertEqual(win.undo_stack.count(), 0)
        self.assertEqual(win.refreshes, 0)

    def test_modal_loads_only_accept_uses_one_undo_action(self):
        model, section = fixture()
        member = frame(model, section)
        load = MemberLoad(member.id, "DEAD", wz=-25)
        model.loads = [load]
        win = Harness(model, selection(elements=[member.id]))
        before = state(model)

        class Modal:
            def __init__(self, review, parent):
                self.review = review
                self.parent = parent

            def exec(self):
                self.review.set_checked([("geometry", "elements", member.id)], False)
                return QDialog.DialogCode.Accepted

        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog", Modal):
            win.delete_current_selection()
        self.assertIn(member.id, model.elements)
        self.assertEqual(model.loads, [])
        self.assertEqual(win.undo_stack.count(), 1)
        self.assertEqual(win.selected_ids, [])
        win.undo_stack.undo()
        self.assertEqual(state(model), before)
        win.undo_stack.redo()
        self.assertEqual(model.loads, [])

    def test_one_bare_member_keeps_immediate_delete_path(self):
        model, section = fixture()
        member = frame(model, section)
        win = Harness(model, selection(elements=[member.id]))
        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog") as modal:
            win.delete_current_selection()
            modal.assert_not_called()
        self.assertNotIn(member.id, model.elements)
        self.assertEqual(win.undo_stack.count(), 1)

    def test_locked_model_does_not_open_review_or_delete(self):
        model, section = fixture()
        member = frame(model, section)
        model.loads = [MemberLoad(member.id, "DEAD", wz=-25)]
        win = Harness(model, selection(elements=[member.id]))
        win.is_locked = True
        before = state(model)
        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog") as modal:
            win.delete_current_selection()
            modal.assert_not_called()
        self.assertEqual(state(model), before)
        self.assertEqual(win.undo_stack.count(), 0)
        self.assertIn("Unlock", win.messages[-1])

    def test_model_replacement_or_lock_during_review_cannot_apply_stale_command(self):
        for operation in ("replace", "lock"):
            with self.subTest(operation=operation):
                model, section = fixture()
                member = frame(model, section)
                model.loads = [MemberLoad(member.id, "DEAD", wz=-25)]
                win = Harness(model, selection(elements=[member.id]))
                before = state(model)

                class Modal:
                    def __init__(self, review, parent):
                        self.parent = parent

                    def exec(self):
                        if operation == "replace":
                            self.parent.model, _section = fixture()
                        else:
                            self.parent.is_locked = True
                        return QDialog.DialogCode.Accepted

                with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog", Modal):
                    win.delete_current_selection()
                self.assertEqual(state(model), before)
                self.assertEqual(win.undo_stack.count(), 0)
                self.assertIn("Review the selection again", win.messages[-1])

    def browser(self, win):
        # Existing Windows blur is unrelated to model-tree selection routing.
        with patch("core.model_tree.apply_dock_style", lambda dock: None):
            dock = ModelTreeDock(win)
        self.addCleanup(dock.deleteLater)
        self.addCleanup(dock.close)
        dock.refresh()
        dock.resize(340, 650)
        dock.show()
        self.app.processEvents()
        return dock

    def test_ctrl_tree_selection_emits_full_mixed_payload(self):
        model, section = fixture()
        member = frame(model, section)
        shell = ShellSection("Shell", section.material)
        model.add_area_section(shell)
        area = model.add_area_element([model.add_node(x, y, 3)
                                       for x, y in ((0, 0), (2, 0), (2, 2))], shell)
        win = Harness(model, selection())
        dock = self.browser(win)
        payloads = []
        dock.selection_requested.connect(payloads.append)
        first = dock._id_to_item[("elements", member.id)]
        second = dock._id_to_item[("area_elements", area.id)]
        first.parent().setExpanded(True)
        second.parent().setExpanded(True)
        self.app.processEvents()
        for item, modifiers in ((first, Qt.KeyboardModifier.NoModifier),
                                (second, Qt.KeyboardModifier.ControlModifier)):
            dock.tree.scrollToItem(item)
            self.app.processEvents()
            QTest.mouseClick(dock.tree.viewport(), Qt.MouseButton.LeftButton, modifiers,
                             dock.tree.visualItemRect(item).center())
        self.assertEqual(payloads[-1]["elements"], [member.id])
        self.assertEqual(payloads[-1]["areas"], [area.id])
        self.assertEqual(dock.selected_entity_ids()["elements"], [member.id])
        self.assertEqual(dock.selected_entity_ids()["area_elements"], [area.id])

    def test_tree_delete_maps_area_and_cable_ids_to_real_deletion(self):
        model, section = fixture()
        shell = ShellSection("Shell", section.material)
        model.add_area_section(shell)
        area = model.add_area_element([model.add_node(x, y, 3)
                                       for x, y in ((0, 0), (2, 0), (2, 2))], shell)
        cable_section = CableSection("Cable", section.material, area=.002)
        model.cable_sections[cable_section.name] = cable_section
        cable = CableObject(1, model.add_node(5, 0, 0), model.add_node(7, 0, 0), cable_section)
        model.cables[cable.id] = cable
        win = Harness(model, selection())
        dock = self.browser(win)
        win.model_tree = dock
        dock.delete_requested.connect(win._delete_tree_selection)
        dock._id_to_item[("area_elements", area.id)].setSelected(True)
        dock._id_to_item[("cables", cable.id)].setSelected(True)
        before = state(model)
        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog") as modal:
            modal.return_value.exec.return_value = QDialog.DialogCode.Accepted
            QTest.keyClick(dock.tree, Qt.Key.Key_Delete)
        self.assertNotIn(area.id, model.area_elements)
        self.assertNotIn(cable.id, model.cables)
        self.assertEqual(win.undo_stack.count(), 1)
        win.undo_stack.undo()
        self.assertEqual(state(model), before)

    def test_real_dialog_group_choice_deletes_loads_and_keeps_frames(self):
        model, section = fixture()
        members = [frame(model, section, x) for x in (0, 5)]
        model.loads = [MemberLoad(m.id, "DEAD", wz=-25) for m in members]
        members[0].node_i.restraints[2] = True
        members[0].node_i.spring_matrix = np.eye(6) * 100
        review = DeleteSelectionReview(model, selection(elements=[m.id for m in members]))
        dlg = DeleteSelectionDialog(review)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()
        dlg._group_items["Frame Elements"].setCheckState(0, Qt.CheckState.Unchecked)
        dlg._group_items["Joint restraints"].setCheckState(0, Qt.CheckState.Unchecked)
        dlg._group_items["Joint springs"].setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(review.geometry_selection["elements"], [])
        self.assertTrue(all(e.checked for e in review.entries if e.key[0] == "load"))
        self.assertTrue(dlg.btn_delete.isEnabled())
        dlg.btn_delete.click()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)
        win = Harness(model, selection())
        win.add_command(review.build_command(win))
        self.assertEqual(set(model.elements), {m.id for m in members})
        self.assertEqual(model.loads, [])
        self.assertTrue(members[0].node_i.restraints[2])
        np.testing.assert_array_equal(members[0].node_i.spring_matrix, np.eye(6) * 100)


if __name__ == "__main__":
    unittest.main()
