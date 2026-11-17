"""Adversarial deletion review checks for history edits and acceptance races."""

import copy
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QDialog

from app.commands import CmdAssignJointDisplacement, CmdAssignJointLoad
from app.delete_selection import DeleteSelectionReview
from app.dialogs.delete_selection_dialog import DeleteSelectionDialog
from core.loads import GroundDisplacement
from core.model import MemberLoad, NodalLoad, UserSeismicData
from core.properties import TendonSection
from tests import test_delete_selection_integration as integration
from tests.test_delete_selection_review import fixture, frame, selection, state, window


class DeleteSelectionInterleavedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        integration.DeleteSelectionIntegrationTests.setUpClass()

    def dialog(self, review):
        dialog = DeleteSelectionDialog(review)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        return dialog

    def test_unrelated_joint_load_add_cannot_contaminate_delete_undo_snapshot(self):
        model, section = fixture()
        removed = frame(model, section)
        retained = frame(model, section, 5)
        model.loads = [NodalLoad(retained.node_i.id, "DEAD", fx=10)]
        before = state(model)
        main = window(model)
        review = DeleteSelectionReview(model, selection(elements=[removed.id]))
        stack = QUndoStack()
        stack.push(review.build_command(main))
        stack.push(CmdAssignJointLoad(model, main, [retained.node_i.id], "DEAD",
                                     20, 0, 0, 0, 0, 0, mode="add"))
        self.assertEqual(model.loads[0].fx, 30)
        stack.undo()
        self.assertEqual(model.loads[0].fx, 10)
        stack.undo()
        self.assertEqual(state(model), before,
                         "Undoing Delete resurrected an already-undone load addition")
        stack.redo()
        self.assertEqual(model.loads[0].fx, 10)
        stack.redo()
        self.assertEqual(model.loads[0].fx, 30)
        stack.undo()
        stack.undo()
        self.assertEqual(state(model), before)

    def test_unrelated_ground_displacement_add_cannot_contaminate_delete_undo_snapshot(self):
        model, section = fixture()
        removed = frame(model, section)
        retained = frame(model, section, 5)
        model.loads = [GroundDisplacement(retained.node_i.id, "DEAD", ux=.01)]
        before = state(model)
        main = window(model)
        stack = QUndoStack()
        stack.push(DeleteSelectionReview(model, selection(elements=[removed.id])).build_command(main))
        stack.push(CmdAssignJointDisplacement(model, main, [retained.node_i.id], "DEAD",
                                             .02, 0, 0, 0, 0, 0, mode="add"))
        self.assertAlmostEqual(model.loads[0].ux, .03)
        stack.undo()
        stack.undo()
        self.assertEqual(state(model), before)
        stack.redo()
        self.assertAlmostEqual(model.loads[0].ux, .01)

    def test_new_load_at_accept_is_shown_before_confirmation(self):
        model, section = fixture()
        member = frame(model, section)
        first = MemberLoad(member.id, "DEAD", wz=-10)
        model.loads = [first]
        before = state(model)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dialog = self.dialog(review)
        added = MemberLoad(member.id, "LIVE", wz=-20)
        model.loads.append(added)
        dialog.btn_delete.click()
        self.assertTrue(dialog.isVisible(), "New removal was accepted before it could be reviewed")
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertIn(("load", id(added)), dialog._entry_items)
        self.assertEqual(set(model.elements), set(before["elements"]))
        self.assertEqual(model.loads, [first, added])
        dialog.btn_delete.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_in_place_load_value_change_invalidates_review_signature(self):
        model, section = fixture()
        member = frame(model, section)
        load = MemberLoad(member.id, "DEAD", wz=-10)
        model.loads = [load]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        old_signature = review.signature
        load.wz = -999
        review.refresh()
        self.assertNotEqual(review.signature, old_signature,
                            "The review ignored an in-place assignment change")

    def test_same_id_replaced_geometry_invalidates_review_signature(self):
        model, section = fixture()
        member = frame(model, section)
        model.loads = [MemberLoad(member.id, "DEAD", wz=-10)]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        old_signature = review.signature
        model.elements[member.id] = copy.copy(member)
        review.refresh()
        self.assertNotEqual(review.signature, old_signature,
                            "A replacement object inherited a previous object's approval")

    def test_changed_spring_values_at_accept_require_updated_review(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.spring_matrix = np.eye(6) * 100
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        review.set_checked([("spring", node.id)], True)
        dialog = self.dialog(review)
        node.spring_matrix = np.eye(6) * 900
        dialog.btn_delete.click()
        self.assertTrue(dialog.isVisible())
        np.testing.assert_array_equal(node.spring_matrix, np.eye(6) * 900)
        dialog.btn_delete.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_replaced_seismic_assignment_at_accept_requires_updated_review(self):
        model, section = fixture()
        member = frame(model, section)
        member.node_i.diaphragm_name = "D1"
        model.add_load_pattern("EQX", "QUAKE", 0)
        seismic = UserSeismicData()
        seismic.diaphragm_loads = {"D1": {"Fx": 10, "Fy": 0, "Mz": 0}}
        model.load_patterns["EQX"].seismic_data = seismic
        review = DeleteSelectionReview(model, selection(nodes=[member.node_i.id]))
        review.set_checked([("seismic_load", "EQX", "D1")], True)
        dialog = self.dialog(review)
        seismic.diaphragm_loads["D1"] = {"Fx": 999, "Fy": 0, "Mz": 0}
        dialog.btn_delete.click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(seismic.diaphragm_loads["D1"]["Fx"], 999)
        dialog.btn_delete.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_unchecked_seismic_assignment_remains_kept_after_same_key_replacement(self):
        model, section = fixture()
        member = frame(model, section)
        member.node_i.diaphragm_name = "D1"
        model.add_load_pattern("EQX", "QUAKE", 0)
        data = UserSeismicData()
        data.diaphragm_loads = {"D1": {"Fx": 10, "Fy": 0, "Mz": 0}}
        model.load_patterns["EQX"].seismic_data = data
        review = DeleteSelectionReview(model, selection(nodes=[member.node_i.id]))
        key = ("seismic_load", "EQX", "D1")
        review.set_checked([key], False)
        data.diaphragm_loads["D1"] = {"Fx": 999, "Fy": 0, "Mz": 0}
        review.refresh()
        self.assertFalse(next(e.checked for e in review.entries if e.key == key))
        review.set_checked([("diaphragm", member.node_i.id)], True)
        command = review.build_command(window(model))
        command.redo()
        self.assertEqual(data.diaphragm_loads["D1"]["Fx"], 999)
        command.undo()
        self.assertEqual(member.node_i.diaphragm_name, "D1")

    def test_rapid_group_toggles_and_added_rows_do_not_mutate_model(self):
        model, section = fixture()
        members = [frame(model, section, x) for x in (0, 5)]
        model.loads = [MemberLoad(m.id, "DEAD", wz=-10) for m in members]
        review = DeleteSelectionReview(model, selection(elements=[m.id for m in members]))
        dialog = self.dialog(review)
        for _ in range(12):
            dialog._group_items["Frame Elements"].setCheckState(0, Qt.CheckState.Unchecked)
            dialog._group_items["Distributed frame loads"].setCheckState(0, Qt.CheckState.Unchecked)
            dialog._group_items["Distributed frame loads"].setCheckState(0, Qt.CheckState.Checked)
            self.app.processEvents()
        added = MemberLoad(members[0].id, "LIVE", wz=-99)
        model.loads.append(added)
        before = state(model)
        dialog._refresh()
        self.assertIn(("load", id(added)), dialog._entry_items)
        dialog.btn_cancel.click()
        self.assertEqual(state(model), before)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)

    def test_assignment_change_after_accept_cannot_build_stale_command(self):
        model, section = fixture()
        member = frame(model, section)
        load = MemberLoad(member.id, "DEAD", wz=-10)
        model.loads = [load]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dialog = self.dialog(review)
        dialog.btn_delete.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        load.wz = -999
        self.assertIsNone(review.build_command(window(model)))
        self.assertIn("Selection changed", review.message)
        self.assertIn(member.id, model.elements)

    def test_mainwindow_rechecks_data_changed_after_modal_acceptance(self):
        model, section = fixture()
        member = frame(model, section)
        load = MemberLoad(member.id, "DEAD", wz=-10)
        model.loads = [load]
        main = integration.Harness(model, selection(elements=[member.id]))

        class ChangedAfterAcceptance:
            def __init__(self, review, parent):
                self.review = review

            def exec(self):
                self.review.approved_signature = self.review.signature
                load.wz = -999
                return QDialog.DialogCode.Accepted

        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog", ChangedAfterAcceptance):
            main.delete_current_selection()
        self.assertIn(member.id, model.elements)
        self.assertEqual(load.wz, -999)
        self.assertEqual(main.undo_stack.count(), 0)
        self.assertIn("Selection changed", main.messages[-1])
        self.assertFalse(any(message.startswith("Deleted ") for message in main.messages))

    def test_mainwindow_partial_geometry_failure_restores_model_and_stack(self):
        model, section = fixture()
        members = [frame(model, section, x) for x in (0, 5)]
        model.loads = [MemberLoad(m.id, "DEAD", wz=-10) for m in members]
        before = state(model)
        selected = selection(elements=[m.id for m in members])
        main = integration.Harness(model, selected)
        original = model.remove_element
        calls = []

        def fail_after_one(eid):
            calls.append(eid)
            original(eid)
            if len(calls) == 1:
                raise RuntimeError("Injected partial geometry failure")

        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog") as dialog, \
                patch.object(model, "remove_element", side_effect=fail_after_one):
            dialog.return_value.exec.return_value = QDialog.DialogCode.Accepted
            main.delete_current_selection()
        self.assertEqual(state(model), before)
        self.assertEqual(main.selected_ids, selected["elements"])
        self.assertEqual(main.undo_stack.count(), 0)
        self.assertIn("Nothing deleted", main.messages[-1])
        self.assertFalse(any(message.startswith("Deleted ") for message in main.messages))

    def test_mainwindow_tendon_generator_failure_cannot_delete_anything(self):
        model, section = fixture()
        member = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(member.node_i, member.node_j, tendon_section)
        tendon.loads = [{"pattern": "DEAD", "load_type": "Force", "load_value": 100.,
                         "curvature_coeff": 0., "wobble_coeff": 0., "anchorage_slip": 0.}]
        model.generate_tendon_loads()
        before = state(model)
        main = integration.Harness(model, selection(elements=[member.id]))
        with patch("app.dialogs.delete_selection_dialog.DeleteSelectionDialog") as dialog, \
                patch.object(type(model), "generate_tendon_loads", side_effect=RuntimeError("Injected generator failure")):
            dialog.return_value.exec.return_value = QDialog.DialogCode.Accepted
            main.delete_current_selection()
        self.assertEqual(state(model), before)
        self.assertEqual(main.undo_stack.count(), 0)
        self.assertIn("Nothing deleted", main.messages[-1])
        self.assertFalse(any(message.startswith("Deleted ") for message in main.messages))

    def test_undo_render_failure_does_not_interrupt_restoration(self):
        model, section = fixture()
        members = [frame(model, section, x) for x in (0, 5)]
        model.loads = [MemberLoad(m.id, "DEAD", wz=-10) for m in members]
        before = state(model)
        main = window(model)
        stack = QUndoStack()
        stack.push(DeleteSelectionReview(model, selection(elements=[m.id for m in members])).build_command(main))
        with patch.object(main, "draw_both_canvases", side_effect=RuntimeError("Injected render failure")):
            stack.undo()
        self.assertEqual(state(model), before)
        self.assertEqual(stack.index(), 0)
        stack.redo()
        self.assertFalse(model.elements)
        stack.undo()
        self.assertEqual(state(model), before)


if __name__ == "__main__":
    unittest.main()
