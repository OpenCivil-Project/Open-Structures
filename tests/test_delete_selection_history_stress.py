"""Long histories and faults after earlier deletion snapshots have been restored."""

import copy
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtGui import QUndoCommand, QUndoStack
from PyQt6.QtWidgets import QApplication

from app.commands import (CmdAssignFrameLoad, CmdAssignJointDisplacement, CmdAssignJointLoad,
                          CmdAssignJointSpring, CmdAssignReleases,
                          CmdAssignRestraints, CmdAssignTendonLoad, CmdDrawFrame)
from app.delete_selection import DeleteSelectionReview
from core.model import MemberLoad, NodalLoad, UserSeismicData
from core.loads import GroundDisplacement, MemberPointLoad
from core.properties import TendonSection
from tests.test_delete_selection_adversarial import full_state
from tests.test_delete_selection_review import fixture, frame, selection, window


def history_state(model):
    result = copy.deepcopy(full_state(model))
    # Existing Add-load undo restores records by appending copies. Test logical
    # values here; exact reviewed-delete ordering has its own focused coverage.
    result["loads"] = sorted(result["loads"], key=repr)
    return result


class DeleteSelectionHistoryStressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def assert_canonical(self, model):
        for kind in ("elements", "area_elements", "cables", "tendons", "slabs"):
            for obj in getattr(model, kind).values():
                nodes = obj.nodes if hasattr(obj, "nodes") else (obj.node_i, obj.node_j)
                for node in nodes:
                    self.assertIn(node.id, model.nodes)
                    self.assertIs(node, model.nodes[node.id])
        for link in model.links.values():
            self.assertTrue(set(link["nodes"]).issubset(model.nodes))
        for tendon in model.tendons.values():
            self.assertTrue(set(tendon.host_element_ids).issubset(model.elements))

    def assignment_review(self, model, member, keys):
        review = DeleteSelectionReview(model, selection(elements=[member.id],
                                                         nodes=[member.node_i.id]))
        review.set_checked([e.key for e in review.entries if e.enabled], False)
        review.set_checked(keys, True)
        command = review.build_command(window(model))
        self.assertIsNotNone(command)
        return command

    def spring_then_geometry_history(self, field="spring"):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        if field == "spring":
            node.spring_matrix = np.eye(6) * 100
        elif field == "restraint":
            node.restraints = [True, False, True, False, False, False]
        elif field == "release":
            member.releases_i = [True, False, True, False, False, False]
        stack = QUndoStack()
        target = member.id if field == "release" else node.id
        first = self.assignment_review(model, member, [(field, target)])
        stack.push(first)
        second = DeleteSelectionReview(model, selection(elements=[member.id])).build_command(window(model))
        self.assertIsNotNone(second)
        stack.push(second)
        stack.undo()
        stack.undo()
        self.assert_canonical(model)
        return model, member.id, node.id, stack, first

    def test_long_mixed_history_restores_every_logical_checkpoint(self):
        model, section = fixture()
        retained = frame(model, section)
        node = retained.node_i
        node.restraints = [True] * 6
        node.spring_matrix = np.eye(6) * 100
        model.loads = [NodalLoad(node.id, "DEAD", fx=10), GroundDisplacement(node.id, "MOVE", ux=.001)]
        stack = QUndoStack()
        main = window(model)
        checkpoints = [history_state(model)]

        def push(command):
            stack.push(command)
            self.assert_canonical(model)
            checkpoints.append(history_state(model))

        for cycle in range(4):
            push(CmdAssignJointLoad(model, main, [node.id], "DEAD", 5, 0, 0, 0, 0, 0, "add"))
            push(CmdAssignJointDisplacement(model, main, [node.id], "MOVE", .002, 0, 0, 0, 0, 0, "add"))
            push(CmdAssignJointSpring(model, main, [node.id], np.eye(6) * 10, "add"))
            push(CmdAssignReleases(model, main, [retained.id],
                                   [cycle % 2 == 0, False, False, False, False, False], [False] * 6))
            drawing = CmdDrawFrame(model, main, (10 + cycle * 4, 0, 0),
                                   (12 + cycle * 4, 0, 0), section)
            push(drawing)
            push(DeleteSelectionReview(model, selection(elements=[drawing.created_elem_id])).build_command(main))
        for _ in range(3):
            for index in range(len(checkpoints) - 2, -1, -1):
                stack.undo()
                self.assertEqual(history_state(model), checkpoints[index], f"Undo checkpoint {index}")
                self.assert_canonical(model)
            for index in range(1, len(checkpoints)):
                stack.redo()
                self.assertEqual(history_state(model), checkpoints[index], f"Redo checkpoint {index}")
                self.assert_canonical(model)

    def test_branch_discards_future_deletes_and_replays_new_action(self):
        model, section = fixture()
        members = [frame(model, section, x) for x in (0, 5, 10)]
        model.loads = [MemberLoad(m.id, "DEAD", wz=-10 - i) for i, m in enumerate(members)]
        before = full_state(model)
        stack = QUndoStack()
        for member in members:
            command = self.assignment_review(model, member, [("load", id(next(
                ld for ld in model.loads if getattr(ld, "element_id", None) == member.id)))])
            stack.push(command)
        stack.undo()
        stack.undo()
        branch_point = full_state(model)
        third = members[2]
        stack.push(DeleteSelectionReview(model, selection(elements=[third.id])).build_command(window(model)))
        after_branch = full_state(model)
        self.assertEqual(stack.count(), 2)
        self.assertFalse(stack.canRedo())
        for _ in range(4):
            stack.undo()
            self.assertEqual(full_state(model), branch_point)
            stack.undo()
            self.assertEqual(full_state(model), before)
            stack.redo()
            self.assertEqual(full_state(model), branch_point)
            stack.redo()
            self.assertEqual(full_state(model), after_branch)
            self.assert_canonical(model)

    def test_repeated_spring_delete_then_geometry_delete_stays_canonical(self):
        model, eid, nid, stack, _ = self.spring_then_geometry_history()
        before = full_state(model)
        for _ in range(5):
            stack.redo()
            self.assertIsNone(model.nodes[nid].spring_matrix)
            stack.redo()
            self.assertNotIn(eid, model.elements)
            stack.undo()
            self.assertIsNone(model.nodes[nid].spring_matrix)
            stack.undo()
            self.assertEqual(full_state(model), before)
            self.assert_canonical(model)

    def assert_restored_assignment_rollback(self, field, command_type):
        model, eid, nid, stack, command = self.spring_then_geometry_history(field)
        before = full_state(model)
        original = command_type.redo

        def fail_after_mutation(cmd):
            original(cmd)
            raise RuntimeError(f"injected restored {field} failure")

        with patch.object(command_type, "redo", fail_after_mutation):
            stack.redo()
        self.assertEqual(full_state(model), before)
        self.assertTrue(command.error)
        self.assertEqual(stack.index(), 0)
        self.assert_canonical(model)

    def test_failure_redo_spring_after_geometry_undo_restores_live_copy(self):
        self.assert_restored_assignment_rollback("spring", CmdAssignJointSpring)

    def test_failure_redo_restraint_after_geometry_undo_restores_live_copy(self):
        self.assert_restored_assignment_rollback("restraint", CmdAssignRestraints)

    def test_failure_redo_release_after_geometry_undo_restores_live_copy(self):
        self.assert_restored_assignment_rollback("release", CmdAssignReleases)

    def fault_fixture(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.restraints = [True, False, True, False, False, False]
        node.spring_matrix = np.arange(36, dtype=float).reshape(6, 6) + np.eye(6) * 200
        node.diaphragm_name = "D1"
        member.releases_i = [True, True, False, False, False, False]
        model.loads = [MemberLoad(member.id, "DEAD", wz=-10), NodalLoad(node.id, "DEAD", fx=5)]
        model.add_load_pattern("EQ", "QUAKE", 0)
        model.load_patterns["EQ"].seismic_data = UserSeismicData()
        model.load_patterns["EQ"].seismic_data.diaphragm_loads = {
            "D1": {"Fx": 10, "Fy": 20, "Mz": 30}, "D2": {"Fx": 40, "Fy": 50, "Mz": 60}}
        return model, member

    def test_failure_at_last_assignment_restores_earlier_assignments_and_selection(self):
        model, member = self.fault_fixture()
        keys = [("load", id(ld)) for ld in model.loads]
        keys += [("spring", member.node_i.id), ("restraint", member.node_i.id),
                 ("release", member.id), ("diaphragm", member.node_i.id), ("seismic_load", "EQ", "D1")]
        command = self.assignment_review(model, member, keys)
        main = command.main_window
        main.selected_ids = [member.id]
        main.selected_node_ids = [member.node_i.id]
        before = full_state(model)
        last = command._assignment_commands[-1]
        original = last.redo

        def fail():
            original()
            raise RuntimeError("injected last assignment")

        stack = QUndoStack()
        with patch.object(last, "redo", fail):
            stack.push(command)
        self.assertEqual(full_state(model), before)
        self.assertEqual(main.selected_ids, [member.id])
        self.assertEqual(main.selected_node_ids, [member.node_i.id])
        self.assertEqual(stack.count(), 0)
        self.assertTrue(stack.isClean())
        self.assert_canonical(model)

    def test_failure_after_geometry_and_source_tendon_removal_restores_sources(self):
        model, section = fixture()
        first = frame(model, section)
        second = frame(model, section, 5)
        second.node_i.spring_matrix = np.eye(6) * 20
        ts = TendonSection("T", section.material, area=.001)
        model.add_tendon_section(ts)
        tendon = model.add_tendon(second.node_i, second.node_j, ts)
        tendon.loads = [dict(pattern="DEAD", load_type="Force", load_value=100,
                             curvature_coeff=0, wobble_coeff=0, anchorage_slip=0)]
        model.generate_tendon_loads()
        review = DeleteSelectionReview(model, selection(elements=[first.id, second.id], tendons=[tendon.id]))
        review.set_checked([("geometry", "elements", second.id), ("geometry", "tendons", tendon.id)], False)
        review.set_checked([("spring", second.node_i.id)], True)
        command = review.build_command(window(model))
        self.assertIsNotNone(command)
        before = full_state(model)
        original = CmdAssignJointSpring.redo

        def fail(cmd):
            original(cmd)
            raise RuntimeError("injected after source deletion")

        stack = QUndoStack()
        with patch.object(CmdAssignJointSpring, "redo", fail):
            stack.push(command)
        self.assertEqual(full_state(model), before)
        self.assertEqual(stack.count(), 0)
        self.assert_canonical(model)

    def test_failed_redo_keeps_prior_successful_history_and_clean_marker(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.spring_matrix = np.eye(6) * 10
        stack = QUndoStack()
        stack.push(CmdAssignReleases(model, window(model), [member.id], [True] + [False] * 5, [False] * 6))
        stack.setClean()
        command = self.assignment_review(model, member, [("spring", node.id)])
        stack.push(command)
        stack.undo()
        before = full_state(model)
        original = CmdAssignJointSpring.redo

        def fail(cmd):
            original(cmd)
            raise RuntimeError("injected redo")

        with patch.object(CmdAssignJointSpring, "redo", fail):
            stack.redo()
        self.assertEqual(full_state(model), before)
        self.assertEqual(stack.count(), 1)
        self.assertEqual(stack.index(), 1)
        self.assertTrue(stack.isClean())
        self.assertFalse(stack.canRedo())
        stack.undo()
        self.assertEqual(model.elements[member.id].releases_i, [False] * 6)
        stack.redo()
        self.assertEqual(full_state(model), before)

    def test_non_diagonal_spring_add_delete_history_preserves_matrix_values(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        base = np.arange(36, dtype=float).reshape(6, 6)
        base = base + base.T + np.eye(6) * 500
        node.spring_matrix = base.copy()
        stack = QUndoStack()
        stack.push(CmdAssignJointSpring(model, window(model), [node.id], np.ones((6, 6)) * 5, "add"))
        after_add = node.spring_matrix.copy()
        stack.push(self.assignment_review(model, member, [("spring", node.id)]))
        for _ in range(8):
            stack.undo()
            np.testing.assert_array_equal(model.nodes[node.id].spring_matrix, after_add)
            stack.undo()
            np.testing.assert_array_equal(model.nodes[node.id].spring_matrix, base)
            stack.redo()
            np.testing.assert_array_equal(model.nodes[node.id].spring_matrix, after_add)
            stack.redo()
            self.assertIsNone(model.nodes[node.id].spring_matrix)

    def test_failed_redo_preserves_live_seismic_value_after_undo_replacement(self):
        model, member = self.fault_fixture()
        node = member.node_i
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        review.set_checked([("seismic_load", "EQ", "D1"), ("spring", node.id)], True)
        command = review.build_command(window(model))
        stack = QUndoStack()
        stack.push(command)
        stack.undo()
        # The seismic editor edits current records after Undo restored a copy.
        model.load_patterns["EQ"].seismic_data.diaphragm_loads["D1"]["Fx"] = 999
        before = full_state(model)
        original = CmdAssignJointSpring.redo

        def fail(cmd):
            original(cmd)
            raise RuntimeError("injected restored seismic rollback")

        with patch.object(CmdAssignJointSpring, "redo", fail):
            stack.redo()
        self.assertEqual(full_state(model), before)
        self.assertTrue(command.error)
        self.assertEqual(stack.count(), 0)
        self.assert_canonical(model)

    def test_draw_on_shared_node_then_delete_and_branch_preserves_retained_node(self):
        model, section = fixture()
        retained = frame(model, section)
        shared = retained.node_j
        node_count = len(model.nodes)
        main = window(model)
        stack = QUndoStack()
        drawing = CmdDrawFrame(model, main, tuple(shared.get_coords()), (4, 1, 0), section)
        stack.push(drawing)
        self.assertIs(model.elements[drawing.created_elem_id].node_i, shared)
        self.assertEqual(len(model.nodes), node_count + 1)
        after_draw = history_state(model)
        stack.push(DeleteSelectionReview(model, selection(elements=[drawing.created_elem_id])).build_command(main))
        self.assertIs(model.nodes[shared.id], shared)
        self.assertIn(retained.id, model.elements)
        stack.undo()
        self.assertEqual(history_state(model), after_draw)
        self.assert_canonical(model)
        # Fork the old delete away with an assignment on the drawn member.
        drawn_id = drawing.created_elem_id
        stack.push(CmdAssignReleases(model, main, [drawn_id], [True] + [False] * 5, [False] * 6))
        branched = history_state(model)
        self.assertEqual(stack.count(), 2)
        for _ in range(4):
            stack.undo()
            self.assertEqual(history_state(model), after_draw)
            stack.undo()
            self.assertEqual(len(model.nodes), node_count)
            self.assertIn(retained.id, model.elements)
            self.assertIs(model.nodes[shared.id], shared)
            stack.redo()
            self.assertEqual(history_state(model), after_draw)
            stack.redo()
            self.assertEqual(history_state(model), branched)
            self.assert_canonical(model)

    def test_real_tendon_assignment_edits_between_deletes_replay_source_records(self):
        model, section = fixture()
        removed = frame(model, section)
        retained = frame(model, section, 5)
        ts = TendonSection("T", section.material, area=.001)
        model.add_tendon_section(ts)
        tendon = model.add_tendon(retained.node_i, retained.node_j, ts)
        source = dict(pattern="DEAD", load_type="Force", load_value=100,
                      curvature_coeff=0, wobble_coeff=0, anchorage_slip=0)
        tendon.loads = [source]
        model.loads = [MemberLoad(removed.id, "DEAD", wz=-10)]
        checkpoints = [full_state(model)]
        stack = QUndoStack()
        main = window(model)
        for action in (
            self.assignment_review(model, removed, [("load", id(model.loads[0]))]),
            CmdAssignTendonLoad(model, main, [tendon.id],
                               {**source, "load_value": 200, "action": "Replace"}),
        ):
            stack.push(action)
            checkpoints.append(full_state(model))
        review = DeleteSelectionReview(model, selection(tendons=[tendon.id]))
        review.set_checked([("geometry", "tendons", tendon.id)], False)
        stack.push(review.build_command(main))
        checkpoints.append(full_state(model))
        for _ in range(5):
            for index in range(2, -1, -1):
                stack.undo()
                self.assertEqual(full_state(model), checkpoints[index])
                self.assert_canonical(model)
            for index in range(1, 4):
                stack.redo()
                self.assertEqual(full_state(model), checkpoints[index])
                self.assert_canonical(model)

    def test_real_frame_replace_then_reviewed_load_delete_replays_new_record(self):
        model, section = fixture()
        member = frame(model, section)
        model.loads = [MemberLoad(member.id, "DEAD", wz=-10)]
        before = full_state(model)
        stack = QUndoStack()
        main = window(model)
        stack.push(CmdAssignFrameLoad(model, main, [member.id], "DEAD", 0, 0, -99,
                                     False, "Global", mode="replace"))
        after_replace = full_state(model)
        self.assertEqual(model.loads[0].wz, -99)
        stack.push(self.assignment_review(model, member, [("load", id(model.loads[0]))]))
        self.assertEqual(model.loads, [])
        for _ in range(6):
            stack.undo()
            self.assertEqual(full_state(model), after_replace)
            stack.undo()
            self.assertEqual(full_state(model), before)
            stack.redo()
            self.assertEqual(full_state(model), after_replace)
            stack.redo()
            self.assertEqual(model.loads, [])
            self.assertIn(member.id, model.elements)
            self.assert_canonical(model)

    def test_recreated_identical_records_remove_one_occurrence_each_replay(self):
        model, section = fixture()
        member = frame(model, section)
        stack = QUndoStack()
        main = window(model)

        class RecreateThreeLoads(QUndoCommand):
            def redo(self):
                model.loads = [MemberPointLoad(member.id, "DEAD", -100, .25, True,
                                               "Global", "Global Z", "Force") for _ in range(3)]

            def undo(self):
                model.loads = []

        stack.push(RecreateThreeLoads())
        originals = list(model.loads)
        command = self.assignment_review(model, member, [("load", id(originals[1]))])
        stack.push(command)
        self.assertEqual(model.loads, [originals[0], originals[2]])
        for _ in range(8):
            stack.undo()
            self.assertEqual(len(model.loads), 3)
            stack.undo()
            self.assertEqual(model.loads, [])
            stack.redo()
            recreated = list(model.loads)
            self.assertEqual(len(recreated), 3)
            stack.redo()
            self.assertEqual(len(model.loads), 2)
            self.assertIs(model.loads[0], recreated[0])
            self.assertIs(model.loads[1], recreated[2])
            self.assert_canonical(model)

    def test_three_real_replacement_commands_then_partial_load_delete_repeat(self):
        model, section = fixture()
        members = [frame(model, section, x) for x in (0, 5, 10)]
        model.loads = [MemberLoad(m.id, "DEAD", wz=-10 * (i + 1)) for i, m in enumerate(members)]
        stack = QUndoStack()
        main = window(model)
        before = history_state(model)
        for i, member in enumerate(members):
            stack.push(CmdAssignFrameLoad(model, main, [member.id], "DEAD", 0, 0, -100 - i,
                                         False, "Global", mode="replace"))
        replaced = history_state(model)
        review = DeleteSelectionReview(model, selection(elements=[m.id for m in members]))
        review.set_checked([e.key for e in review.entries if e.enabled], False)
        remove = [ld for ld in model.loads if ld.element_id in {members[0].id, members[2].id}]
        review.set_checked([("load", id(ld)) for ld in remove], True)
        stack.push(review.build_command(main))
        self.assertEqual([ld.element_id for ld in model.loads], [members[1].id])
        after_delete = history_state(model)
        for _ in range(6):
            stack.undo()
            self.assertEqual(history_state(model), replaced)
            for _ in range(3):
                stack.undo()
            self.assertEqual(history_state(model), before)
            for _ in range(3):
                stack.redo()
            self.assertEqual(history_state(model), replaced)
            stack.redo()
            self.assertEqual(history_state(model), after_delete)
            self.assertEqual([ld.element_id for ld in model.loads], [members[1].id])
            self.assert_canonical(model)


if __name__ == "__main__":
    unittest.main()
