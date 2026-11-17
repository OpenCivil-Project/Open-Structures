"""Complex live-popup changes must never reuse approval of different contents."""

import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QDialog

from app.delete_selection import DeleteSelectionReview
from app.dialogs.delete_selection_dialog import DeleteSelectionDialog
from core.mesh import CableObject
from core.model import MemberLoad, NodalLoad
from core.properties import CableSection, TendonSection
from tests.test_delete_selection_review import fixture, frame, selection, state, window


class DeleteSelectionRefreshStressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, review):
        dlg = DeleteSelectionDialog(review)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()
        return dlg

    def entries(self, review):
        return {entry.key: entry for entry in review.entries}

    def approve(self, dlg):
        dlg.btn_delete.click()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)

    def test_same_record_changes_to_unselected_owner_invalidates_approval(self):
        model, section = fixture()
        first, second = frame(model, section), frame(model, section, 5)
        load = MemberLoad(first.id, "DEAD", wz=-10)
        model.loads = [load]
        review = DeleteSelectionReview(model, selection(elements=[first.id]))
        review.set_checked([("geometry", "elements", first.id)], False)
        dlg = self.dialog(review)
        self.approve(dlg)
        load.element_id = second.id
        self.assertIsNone(review.build_command(window(model)))
        self.assertNotIn(("load", id(load)), self.entries(review))
        self.assertIn(first.id, model.elements)
        self.assertEqual(load.element_id, second.id)

    def test_same_id_frame_endpoint_change_requires_visible_review(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dlg = self.dialog(review)
        added = model.add_node(7, 3, 1)
        member.node_j = added
        before = state(model)
        dlg.btn_delete.click()
        self.assertTrue(dlg.isVisible())
        self.assertIn(("geometry", "nodes", added.id), dlg._entry_items)
        self.assertEqual(state(model), before)
        self.approve(dlg)

    def test_section_property_change_invalidates_approved_geometry(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dlg = self.dialog(review)
        self.approve(dlg)
        member.section.h *= 2
        self.assertIsNone(review.build_command(window(model)))
        self.assertIn(member.id, model.elements)

    def test_same_id_replacement_with_identical_values_requires_new_accept(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dlg = self.dialog(review)
        model.elements[member.id] = copy.copy(member)
        dlg.btn_delete.click()
        self.assertTrue(dlg.isVisible())
        self.approve(dlg)
        self.assertIsNotNone(review.build_command(window(model)))

    def test_retained_cable_added_during_popup_preserves_required_frame_nodes(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dlg = self.dialog(review)
        cable_section = CableSection("Cable", section.material, area=.002)
        model.cable_sections[cable_section.name] = cable_section
        cable = CableObject(1, member.node_i, model.add_node(8, 0, 0), cable_section)
        model.cables[cable.id] = cable
        before = state(model)
        dlg.btn_delete.click()
        self.assertTrue(dlg.isVisible())
        self.assertFalse(review.has_changes)
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(state(model), before)
        self.assertIs(cable.node_i, model.nodes[member.node_i.id])

    def test_retained_slab_added_during_popup_keeps_shared_corner(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dlg = self.dialog(review)
        slab = model.add_slab([member.node_i, model.add_node(0, 2, 0),
                               model.add_node(2, 2, 0)], .15, section.material)
        before = state(model)
        dlg.btn_delete.click()
        self.assertTrue(dlg.isVisible())
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(state(model), before)
        self.assertIs(slab.nodes[0], model.nodes[member.node_i.id])

    def test_attached_link_added_at_accept_is_displayed_before_removal(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dlg = self.dialog(review)
        model.links[77] = {"id": 77, "nodes": [member.node_j.id], "prop_name": "Support", "beta": 0.}
        dlg.btn_delete.click()
        self.assertTrue(dlg.isVisible())
        self.assertIn(("geometry", "links", 77), dlg._entry_items)
        self.assertIn(77, model.links)
        self.approve(dlg)
        command = review.build_command(window(model))
        command.redo()
        self.assertNotIn(77, model.links)
        command.undo()
        self.assertIn(77, model.links)

    def test_many_refreshes_reconcile_mutations_without_resetting_choices(self):
        model, section = fixture()
        member = frame(model, section)
        loads = [MemberLoad(member.id, "DEAD", wz=-i - 1) for i in range(20)]
        model.loads = list(loads)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        review.set_checked([("load", id(loads[0]))], False)
        dlg = self.dialog(review)
        group = dlg._group_items["Distributed frame loads"]
        group.setExpanded(True)
        for i in range(30):
            loads[-1].wz -= .5
            new = MemberLoad(member.id, "LIVE", wz=-100 - i)
            model.loads.append(new)
            if i % 3 == 0:
                model.loads.remove(new)
            before = state(model)
            dlg._refresh()
            self.app.processEvents()
            self.assertEqual(state(model), before)
            self.assertFalse(self.entries(review)[("load", id(loads[0]))].checked)
            self.assertTrue(dlg._group_items["Distributed frame loads"].isExpanded())
            self.assertEqual(len([entry for entry in review.entries if entry.key[0] == "load"]),
                             len(model.loads))
        dlg.reject()
        self.assertFalse(dlg._refresh_timer.isActive())

    def test_selection_moves_and_returns_preserving_explicit_kept_choices(self):
        model, section = fixture()
        first, second = frame(model, section), frame(model, section, 5)
        a, b = MemberLoad(first.id, "DEAD", wz=-10), MemberLoad(second.id, "LIVE", wz=-20)
        model.loads = [a, b]
        current = selection(elements=[first.id])
        review = DeleteSelectionReview(model, lambda: current)
        review.set_checked([("geometry", "elements", first.id), ("load", id(a))], False)
        dlg = self.dialog(review)
        for _ in range(6):
            current["elements"] = [second.id]
            dlg._refresh()
            self.assertNotIn(("load", id(a)), self.entries(review))
            current["elements"] = [first.id]
            dlg._refresh()
            self.assertNotIn(("load", id(b)), self.entries(review))
            self.assertFalse(self.entries(review)[("load", id(a))].checked)
            self.assertFalse(self.entries(review)[("geometry", "elements", first.id)].checked)
        self.assertIsNone(review.build_command(window(model)))

    def test_aliased_load_occurrences_have_consistent_unique_popup_rows(self):
        model, section = fixture()
        member = frame(model, section)
        shared = MemberLoad(member.id, "DEAD", wz=-10)
        model.loads = [shared, shared]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        dlg = self.dialog(review)
        keys = [entry.key for entry in review.entries]
        self.assertEqual(len(keys), len(set(keys)), "Aliased records produced contradictory duplicate checkboxes")
        review.set_checked([("load", id(shared))], False)
        dlg._render()
        self.assertTrue(all(dlg._entry_items[e.key].checkState(0) == Qt.CheckState.Unchecked
                            for e in review.entries if e.key[0] == "load"))
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(model.loads, [shared, shared])
        review.set_checked([("load", id(shared))], True)
        stack = QUndoStack()
        stack.push(review.build_command(window(model)))
        self.assertEqual(model.loads, [])
        stack.undo()
        self.assertEqual(model.loads, [shared, shared])

    def test_equal_value_distinct_records_still_have_individual_rows(self):
        model, section = fixture()
        member = frame(model, section)
        a, b = MemberLoad(member.id, "DEAD", wz=-10), MemberLoad(member.id, "DEAD", wz=-10)
        model.loads = [a, b]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id), ("load", id(a))], False)
        dlg = self.dialog(review)
        self.assertEqual(len([e for e in review.entries if e.key[0] == "load"]), 2)
        stack = QUndoStack()
        stack.push(review.build_command(window(model)))
        self.assertEqual(model.loads, [a])
        stack.undo()
        self.assertEqual(model.loads, [a, b])

    def test_aliased_tendon_sources_have_unique_rows_and_undo_keeps_occurrences(self):
        model, section = fixture()
        member = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(member.node_i, member.node_j, tendon_section)
        source = {"pattern": "DEAD", "load_type": "Force", "load_value": 100,
                  "curvature_coeff": 0, "wobble_coeff": 0, "anchorage_slip": 0}
        tendon.loads = [source, source]
        review = DeleteSelectionReview(model, selection(tendons=[tendon.id]))
        review.set_checked([("geometry", "tendons", tendon.id)], False)
        dlg = self.dialog(review)
        keys = [entry.key for entry in review.entries]
        self.assertEqual(len(keys), len(set(keys)), "Aliased tendon records produced duplicate checkboxes")
        key = ("tendon_load", tendon.id, id(source))
        review.set_checked([key], False)
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(tendon.loads, [source, source])
        review.set_checked([key], True)
        stack = QUndoStack()
        stack.push(review.build_command(window(model)))
        self.assertEqual(tendon.loads, [])
        stack.undo()
        self.assertEqual(tendon.loads, [source, source])

    def test_equal_value_tendon_sources_remain_individually_removable(self):
        model, section = fixture()
        member = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(member.node_i, member.node_j, tendon_section)
        first = {"pattern": "DEAD", "load_type": "Force", "load_value": 100,
                 "curvature_coeff": 0, "wobble_coeff": 0, "anchorage_slip": 0}
        second = copy.deepcopy(first)
        tendon.loads = [first, second]
        review = DeleteSelectionReview(model, selection(tendons=[tendon.id]))
        review.set_checked([("geometry", "tendons", tendon.id),
                            ("tendon_load", tendon.id, id(first))], False)
        self.assertEqual(len([entry for entry in review.entries if entry.key[0] == "tendon_load"]), 2)
        stack = QUndoStack()
        stack.push(review.build_command(window(model)))
        self.assertEqual(tendon.loads, [first])
        self.assertIs(tendon.loads[0], first)
        stack.undo()
        self.assertEqual(tendon.loads, [first, second])
        stack.redo()
        self.assertEqual(tendon.loads, [first])

    def test_load_reordering_after_approval_requires_review_and_undo_keeps_order(self):
        model, section = fixture()
        member = frame(model, section)
        loads = [MemberLoad(member.id, pattern, wz=-i - 1) for i, pattern in enumerate(("DEAD", "LIVE", "EQX"))]
        model.loads = list(loads)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        dlg = self.dialog(review)
        self.approve(dlg)
        model.loads.reverse()
        self.assertIsNone(review.build_command(window(model)))
        dlg.show()
        self.app.processEvents()
        self.approve(dlg)
        stack = QUndoStack()
        stack.push(review.build_command(window(model)))
        self.assertEqual(model.loads, [])
        stack.undo()
        self.assertEqual(model.loads, list(reversed(loads)))

    def test_disabled_shared_joint_does_not_make_enabled_group_state_wrong(self):
        model, section = fixture()
        member = frame(model, section)
        isolated = model.add_node(10, 3, 1)
        review = DeleteSelectionReview(model, selection(nodes=[member.node_i.id, isolated.id]))
        dlg = self.dialog(review)
        protected = dlg._entry_items[("geometry", "nodes", member.node_i.id)]
        self.assertFalse(protected.flags() & Qt.ItemFlag.ItemIsEnabled)
        group = dlg._group_items["Joints"]
        self.assertEqual(group.checkState(0), Qt.CheckState.Checked)
        group.setCheckState(0, Qt.CheckState.Unchecked)
        self.assertFalse(review.has_changes)
        self.assertEqual(group.checkState(0), Qt.CheckState.Unchecked)
        group.setCheckState(0, Qt.CheckState.Checked)
        command = review.build_command(window(model))
        command.redo()
        self.assertIn(member.node_i.id, model.nodes)
        self.assertNotIn(isolated.id, model.nodes)

    def test_reopened_popup_requires_new_approval_after_changed_contents(self):
        model, section = fixture()
        member = frame(model, section)
        load = MemberLoad(member.id, "DEAD", wz=-10)
        model.loads = [load]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        dlg = self.dialog(review)
        for i in range(5):
            self.approve(dlg)
            load.wz -= i + 1
            self.assertIsNone(review.build_command(window(model)))
            dlg.show()
            self.app.processEvents()
            dlg.reject()
            self.assertFalse(dlg._refresh_timer.isActive())
            dlg.show()
            self.app.processEvents()
        self.approve(dlg)
        self.assertIsNotNone(review.build_command(window(model)))

    def test_unknown_cyclic_data_and_array_content_changes_refresh_safely(self):
        model, section = fixture()
        member = frame(model, section)
        load = MemberLoad(member.id, "DEAD", wz=-10)
        load.metadata = {"owner": load, "values": np.arange(36).reshape((6, 6))}
        model.loads = [load]
        model.unknown_extension = {"cycle": model}
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        before = review.signature
        for _ in range(10):
            review.refresh()
            self.assertEqual(review.signature, before)
        load.metadata["values"][0, 5] = 800
        review.refresh()
        self.assertNotEqual(review.signature, before)
        self.assertFalse(any(entry.group == "Unknown Extension" for entry in review.entries))
        self.assertIs(model.unknown_extension["cycle"], model)

    def test_direct_command_build_refuses_replacement_main_model(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        other, _ = fixture()
        main = window(other)
        self.assertIsNone(review.build_command(main))
        self.assertIn(member.id, model.elements)


if __name__ == "__main__":
    unittest.main()
