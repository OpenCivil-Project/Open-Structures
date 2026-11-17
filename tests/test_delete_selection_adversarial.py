"""Attempts to break review preservation, mixed topology and reversible deletion."""

import copy
import os
import random
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtGui import QUndoCommand, QUndoStack
from PyQt6.QtWidgets import QApplication

from app.commands import CmdAssignJointLoad
from app.delete_selection import DeleteSelectionReview
from core.loads import AreaUniformLoad, CableDistributedLoad, MemberPointLoad
from core.mesh import CableObject
from core.model import FrameHingeAssignment, MemberLoad, NodalLoad
from core.properties import CableSection, ShellSection, TendonSection
from tests.test_delete_selection_review import (
    assignment_state, fixture, frame, normalize, selection, state, window,
)


def full_state(model):
    result = state(model)
    result["diaphragms"] = {nid: node.diaphragm_name for nid, node in model.nodes.items()}
    result["releases"] = {eid: (list(obj.releases_i), list(obj.releases_j))
                          for eid, obj in model.elements.items()}
    result["hinge_assignments"] = {hid: assignment_state(hinge)
                                  for hid, hinge in model.frame_hinges.items()}
    result["seismic"] = {name: normalize(getattr(getattr(pattern, "seismic_data", None),
                                                "diaphragm_loads", {}))
                         for name, pattern in model.load_patterns.items()}
    return result


class DeleteSelectionAdversarialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def assert_references(self, model):
        for kind in ("elements", "area_elements", "cables", "tendons", "slabs"):
            for obj in getattr(model, kind).values():
                nodes = (obj.nodes if hasattr(obj, "nodes")
                         else (obj.node_i, obj.node_j))
                for node in nodes:
                    self.assertIn(node.id, model.nodes, (kind, obj.id, node.id))
                    self.assertIs(node, model.nodes[node.id], (kind, obj.id, node.id))
        for link in model.links.values():
            self.assertTrue(set(link["nodes"]).issubset(model.nodes))
        for tendon in model.tendons.values():
            self.assertTrue(set(tendon.host_element_ids).issubset(model.elements))
        for hinge in model.frame_hinges.values():
            self.assertIn(hinge.element_id, model.elements)
        for load in model.loads:
            if isinstance(load, dict):
                continue
            for field, kind in (("node_id", "nodes"), ("element_id", "elements"),
                                ("area_id", "area_elements"), ("cable_id", "cables")):
                if hasattr(load, field):
                    self.assertIn(getattr(load, field), getattr(model, kind))

    def assert_unchecked_survives(self, model, entries):
        for entry in entries:
            kind = entry.key[0]
            if entry.checked:
                continue
            if kind == "geometry":
                self.assertIn(entry.key[2], getattr(model, entry.key[1]), entry.key)
            elif kind == "load":
                self.assertTrue(any(assignment_state(load) == assignment_state(entry.source)
                                    for load in model.loads), entry.key)
            elif kind == "spring":
                self.assertIn(entry.key[1], model.nodes)
                self.assertIsNotNone(getattr(model.nodes[entry.key[1]], "spring_matrix", None))
            elif kind == "restraint":
                self.assertTrue(any(model.nodes[entry.key[1]].restraints))
            elif kind == "diaphragm":
                self.assertTrue(model.nodes[entry.key[1]].diaphragm_name)
            elif kind == "tendon_load":
                self.assertIn(entry.key[1], model.tendons)
                self.assertTrue(any(load == entry.source
                                    for load in model.tendons[entry.key[1]].loads))
            elif kind == "release":
                element = model.elements[entry.key[1]]
                self.assertTrue(any(element.releases_i) or any(element.releases_j))
            elif kind == "hinge_assignment":
                self.assertIn(entry.key[1], model.frame_hinges)

    def test_later_load_add_then_undo_does_not_corrupt_delete_snapshot(self):
        model, section = fixture()
        removed_host = frame(model, section)
        retained_host = frame(model, section, 5)
        model.loads = [MemberLoad(removed_host.id, "DEAD", wz=-10),
                       NodalLoad(retained_host.node_i.id, "DEAD", fz=-20)]
        before = state(model)
        review = DeleteSelectionReview(model, selection(elements=[removed_host.id]))
        review.set_checked([("geometry", "elements", removed_host.id)], False)
        stack = QUndoStack()
        stack.push(review.build_command(window(model)))
        after_delete = state(model)
        stack.push(CmdAssignJointLoad(model, window(model), [retained_host.node_i.id],
                                     "DEAD", 0, 0, -5, 0, 0, 0, mode="add"))
        after_add = state(model)
        for _ in range(3):
            stack.undo()
            self.assertEqual(state(model), after_delete)
            stack.undo()
            self.assertEqual(state(model), before)
            stack.redo()
            self.assertEqual(state(model), after_delete)
            stack.redo()
            self.assertEqual(state(model), after_add)

    def test_tendon_generation_failure_rolls_back_assignments(self):
        model, section = fixture()
        host = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(host.node_i, host.node_j, tendon_section)
        tendon.loads = [{"pattern": "DEAD", "load_type": "Force", "load_value": 100}]
        review = DeleteSelectionReview(model, selection(tendons=[tendon.id]))
        review.set_checked([("geometry", "tendons", tendon.id)], False)
        command = review.build_command(window(model))
        before = state(model)
        with patch.object(model, "generate_tendon_loads", side_effect=RuntimeError("injected generation failure")):
            try:
                command.redo()
            except RuntimeError:
                pass
        self.assertEqual(state(model), before)
        self.assert_references(model)

    def test_tendon_generation_failure_rolls_back_geometry(self):
        model, section = fixture()
        host = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(host.node_i, host.node_j, tendon_section)
        tendon.loads = [{"pattern": "DEAD", "load_type": "Force", "load_value": 100}]
        model.loads = [MemberLoad(host.id, "DEAD", wz=-10)]
        review = DeleteSelectionReview(model, selection(elements=[host.id]))
        command = review.build_command(window(model))
        before = state(model)
        with patch.object(model, "generate_tendon_loads", side_effect=RuntimeError("injected generation failure")):
            try:
                command.redo()
            except RuntimeError:
                pass
        self.assertEqual(state(model), before)
        self.assert_references(model)

    def test_failure_after_first_member_removal_restores_whole_selection(self):
        model, section = fixture()
        first = frame(model, section)
        second = frame(model, section, 5)
        model.loads = [MemberLoad(first.id, "DEAD", wz=-10),
                       MemberLoad(second.id, "DEAD", wz=-20)]
        review = DeleteSelectionReview(model, selection(elements=[first.id, second.id]))
        command = review.build_command(window(model))
        before = full_state(model)
        remove = model.remove_element
        calls = []

        def fail_after_one(eid):
            calls.append(eid)
            if len(calls) == 2:
                raise RuntimeError("injected second removal failure")
            remove(eid)

        with patch.object(model, "remove_element", side_effect=fail_after_one):
            try:
                command.redo()
            except RuntimeError:
                pass
        self.assertEqual(len(calls), 2)
        self.assertEqual(full_state(model), before)
        self.assert_references(model)

    def test_replaced_load_record_is_not_an_old_explicit_choice(self):
        model, section = fixture()
        host = frame(model, section)
        original = MemberLoad(host.id, "DEAD", wz=-10)
        model.loads = [original]
        review = DeleteSelectionReview(model, selection(elements=[host.id]))
        review.set_checked([("geometry", "elements", host.id)], False)
        replacement = MemberLoad(host.id, "DEAD", wz=-999)
        model.loads = [replacement]
        review.refresh()
        entries = {entry.key: entry for entry in review.entries}
        self.assertNotIn(("load", id(original)), entries)
        self.assertFalse(entries[("load", id(replacement))].checked)
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(assignment_state(model.loads[0]), assignment_state(replacement))

    def test_two_reviewed_deletes_repeat_undo_redo_without_identity_drift(self):
        model, section = fixture()
        first = frame(model, section)
        second = frame(model, section, 5)
        model.loads = [MemberLoad(first.id, "DEAD", wz=-10),
                       MemberLoad(second.id, "DEAD", wz=-20)]
        before = full_state(model)
        stack = QUndoStack()
        for host in (first, second):
            review = DeleteSelectionReview(model, selection(elements=[host.id]))
            review.set_checked([("geometry", "elements", host.id)], False)
            stack.push(review.build_command(window(model)))
        after = full_state(model)
        self.assertEqual(model.loads, [])
        for _ in range(4):
            stack.undo()
            self.assertEqual(len(model.loads), 1)
            stack.undo()
            self.assertEqual(full_state(model), before)
            stack.redo()
            self.assertEqual(len(model.loads), 1)
            stack.redo()
            self.assertEqual(full_state(model), after)

    def test_unrelated_mutable_tendon_and_hinge_snapshots_survive_later_edit(self):
        model, section = fixture()
        removed_host = frame(model, section)
        retained_host = frame(model, section, 5)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(retained_host.node_i, retained_host.node_j, tendon_section)
        source = {"pattern": "DEAD", "load_type": "Force", "load_value": 100}
        tendon.loads = [source]
        hinge = FrameHingeAssignment(1, retained_host.id, "Hinge", .25)
        model.frame_hinges[hinge.id] = hinge
        before = full_state(model)
        stack = QUndoStack()
        review = DeleteSelectionReview(model, selection(elements=[removed_host.id]))
        stack.push(review.build_command(window(model)))
        after_delete = full_state(model)

        class EditAssignments(QUndoCommand):
            def redo(self):
                tendon.loads[0]["load_value"] += 50
                model.frame_hinges[1].rel_dist += .25

            def undo(self):
                # Editors commonly restore copied values rather than mutate the
                # old references back; deleted-command snapshots must survive.
                tendon.loads = [copy.deepcopy(source_before)]
                model.frame_hinges[1] = copy.deepcopy(hinge_before)

        source_before = copy.deepcopy(source)
        hinge_before = copy.deepcopy(hinge)
        stack.push(EditAssignments())
        after_edit = full_state(model)
        for _ in range(3):
            stack.undo()
            self.assertEqual(full_state(model), after_delete)
            stack.undo()
            self.assertEqual(full_state(model), before)
            stack.redo()
            self.assertEqual(full_state(model), after_delete)
            stack.redo()
            self.assertEqual(full_state(model), after_edit)

    def mixed_fixture(self, seed):
        rng = random.Random(seed)
        model, section = fixture()
        nodes = [model.add_node(i * 2, 0, 0) for i in range(5)]
        frames = [model.add_element(nodes[i], nodes[i + 1], section) for i in range(4)]
        frames[1].releases_i[0] = True
        nodes[0].restraints = [True, True, False, False, False, False]
        nodes[2].spring_matrix = np.eye(6) * 1200
        nodes[4].diaphragm_name = "D1"
        model.links[1] = {"id": 1, "nodes": [nodes[1].id], "prop_name": "Spring", "beta": 0.}
        model.links[2] = {"id": 2, "nodes": [nodes[3].id, nodes[4].id], "prop_name": "Link", "beta": 0.}
        cable_section = CableSection("Cable", section.material, area=.002)
        model.cable_sections[cable_section.name] = cable_section
        cable = CableObject(1, nodes[1], nodes[3], cable_section)
        model.cables[cable.id] = cable
        shell_section = ShellSection("Shell", section.material)
        model.add_area_section(shell_section)
        area = model.add_area_element([nodes[2], nodes[3], model.add_node(6, 2, 0), model.add_node(4, 2, 0)], shell_section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(frames[0].node_i, frames[0].node_j, tendon_section)
        tendon.loads = []
        model.loads = [MemberLoad(member.id, "DEAD", wz=-10 - rng.random()) for member in frames]
        model.loads += [NodalLoad(node.id, "DEAD", fz=-20 - rng.random()) for node in nodes]
        model.loads += [MemberPointLoad(frames[1].id, "LIVE", -50, .25, True, "Global", "Global Z", "Force"),
                        MemberPointLoad(frames[1].id, "LIVE", -70, .75, True, "Global", "Global Z", "Force"),
                        CableDistributedLoad(cable.id, "DEAD", -10, "Gravity", "Global", "Force"),
                        AreaUniformLoad(area.id, "DEAD", uniform_load=-20)]
        selected = selection(nodes=[node.id for node in nodes], elements=[member.id for member in frames],
                             links=[1, 2], area_elements=[area.id], cables=[cable.id], tendons=[tendon.id])
        return model, selected

    def test_randomized_mixed_checkbox_sequences_preserve_refs_and_undo(self):
        executed = 0
        for seed in range(32):
            with self.subTest(seed=seed):
                model, selected = self.mixed_fixture(seed)
                before = copy.deepcopy(full_state(model))
                rng = random.Random(seed + 901)
                review = DeleteSelectionReview(model, selected)
                for _ in range(20):
                    enabled = [entry for entry in review.entries if entry.enabled]
                    if not enabled:
                        break
                    if rng.random() < .3:
                        group = rng.choice(enabled).group
                        keys = [entry.key for entry in enabled if entry.group == group]
                    else:
                        keys = [rng.choice(enabled).key]
                    review.set_checked(keys, rng.choice((True, False)))
                    review.refresh()
                    self.assertEqual(full_state(model), before, "Review itself changed model")
                entries = list(review.entries)
                command = review.build_command(window(model))
                if command is None:
                    self.assertEqual(full_state(model), before)
                    continue
                executed += 1
                stack = QUndoStack()
                stack.push(command)
                after = copy.deepcopy(full_state(model))
                self.assert_references(model)
                self.assert_unchecked_survives(model, entries)
                for _ in range(3):
                    stack.undo()
                    self.assertEqual(full_state(model), before)
                    self.assert_references(model)
                    stack.redo()
                    self.assertEqual(full_state(model), after)
                    self.assert_references(model)
                    self.assert_unchecked_survives(model, entries)
        self.assertGreaterEqual(executed, 16, "Randomized suite must exercise actual deletes")


if __name__ == "__main__":
    unittest.main()
