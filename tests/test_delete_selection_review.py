"""Delete review must preserve legacy geometry rules and reversible assignments."""

import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication

from app.commands import CmdDeleteSelection
from app.delete_selection import DeleteSelectionReview
from core.loads import (AreaGravityLoad, AreaUniformLoad, CableDistributedLoad,
                        GroundDisplacement, MemberPointLoad)
from core.mesh import CableObject
from core.model import (FrameHingeAssignment, MemberLoad, NodalLoad,
                        StructuralModel, UserSeismicData)
from core.properties import (CableSection, Material, RectangularSection,
                             ShellSection, TendonSection)


GEOMETRY = ("nodes", "elements", "area_elements", "links", "tendons", "cables")


def selection(**values):
    return {category: list(values.get(category, [])) for category in GEOMETRY}


def window(model):
    return SimpleNamespace(model=model, selected_ids=[], selected_node_ids=[],
                           selected_area_ids=[], selected_link_ids=[],
                           selected_tendon_ids=[], selected_cable_ids=[],
                           draw_both_canvases=lambda: None,
                           request_load_refresh=lambda: None)


def fixture():
    model = StructuralModel("Delete fixture")
    material = Material("Steel", 200e9, .3, 7850, "Steel", fy=355e6)
    section = RectangularSection("Frame", material, .3, .4)
    model.add_material(material)
    model.add_section(section)
    return model, section


def frame(model, section, origin=0):
    start = model.add_node(origin, 0, 0)
    end = model.add_node(origin + 2, 0, 0)
    return model.add_element(start, end, section)


def normalize(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, dict):
        return {str(key): normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(item) for item in value]
    return value


def assignment_state(load):
    return normalize(load if isinstance(load, dict) else vars(load))


def state(model):
    """Observe geometry connectivity and assignments, including retained supports."""
    return {
        "nodes": {nid: (node.get_coords().tolist(), list(node.restraints),
                        normalize(getattr(node, "spring_matrix", None)))
                  for nid, node in model.nodes.items()},
        "elements": {eid: (element.node_i.id, element.node_j.id, element.section.name)
                     for eid, element in model.elements.items()},
        "areas": {aid: ([node.id for node in area.nodes], area.section.name)
                  for aid, area in model.area_elements.items()},
        "links": normalize(model.links),
        "tendons": {tid: (tendon.node_i.id, tendon.node_j.id,
                           list(tendon.host_element_ids),
                           [assignment_state(load) for load in getattr(tendon, "loads", [])])
                    for tid, tendon in model.tendons.items()},
        "cables": {cid: (cable.node_i.id, cable.node_j.id)
                   for cid, cable in model.cables.items()},
        "loads": [assignment_state(load) for load in model.loads],
    }


class DeleteSelectionReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def entry(self, review, key):
        matches = [entry for entry in review.entries if entry.key == key]
        self.assertEqual(len(matches), 1, f"Expected one review entry for {key!r}")
        return matches[0]

    def execute(self, review, model):
        command = review.build_command(window(model))
        self.assertIsNotNone(command)
        stack = QUndoStack()
        stack.push(command)
        return stack

    def assert_legacy_parity(self, model, requested):
        baseline = copy.deepcopy(model)
        before = state(model)
        old = CmdDeleteSelection(
            baseline, window(baseline), requested["nodes"], requested["elements"],
            area_elem_ids=requested["area_elements"], link_ids=requested["links"],
            tendon_ids=requested["tendons"], cable_ids=requested["cables"])
        old.redo()
        review = DeleteSelectionReview(model, requested)
        self.assertEqual(state(model), before, "Opening review mutated the model")
        stack = self.execute(review, model)
        self.assertEqual(state(model), state(baseline))
        stack.undo()
        self.assertEqual(state(model), before)
        stack.redo()
        self.assertEqual(state(model), state(baseline))

    def test_all_checked_frame_deletion_matches_existing_command(self):
        model, section = fixture()
        first = frame(model, section)
        second = frame(model, section, 5)
        model.loads = [MemberLoad(first.id, "DEAD", wz=-100),
                       NodalLoad(first.node_j.id, "DEAD", fz=-30)]
        self.assert_legacy_parity(model, selection(elements=[first.id, second.id]))

    def test_multiple_geometry_selection_requires_review(self):
        model, section = fixture()
        first = frame(model, section)
        second = frame(model, section, 5)
        review = DeleteSelectionReview(model, selection(elements=[first.id, second.id]))
        self.assertTrue(review.requires_dialog)
        self.assertTrue(review.has_changes)

    def test_empty_selection_produces_no_deletion(self):
        model, _ = fixture()
        review = DeleteSelectionReview(model, selection())
        self.assertFalse(review.has_changes)
        self.assertEqual(review.delete_count, 0)
        self.assertIsNone(review.build_command(window(model)))

    def test_shared_joint_all_checked_preserves_legacy_no_delete_behavior(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.spring_matrix = np.eye(6)
        model.loads = [NodalLoad(node.id, "DEAD", fz=-10)]
        before = state(model)
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        self.assertFalse(review.has_changes)
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(state(model), before)

    def test_all_checked_area_deletion_matches_existing_command(self):
        model, _ = fixture()
        shell_section = ShellSection("Shell", next(iter(model.materials.values())))
        model.add_area_section(shell_section)
        area = model.add_area_element([model.add_node(x, y, 0)
                                       for x, y in ((0, 0), (2, 0), (2, 2), (0, 2))],
                                      shell_section)
        model.loads = [AreaGravityLoad(area.id, "DEAD", gz=-1),
                       AreaUniformLoad(area.id, "DEAD", uniform_load=-20)]
        self.assert_legacy_parity(model, selection(area_elements=[area.id]))

    def test_all_checked_link_deletion_matches_existing_command(self):
        model, _ = fixture()
        node = model.add_node(0, 0, 0)
        model.links[1] = {"id": 1, "nodes": [node.id], "prop_name": "Spring",
                          "beta": 0., "type": "link_1j"}
        self.assert_legacy_parity(model, selection(links=[1]))

    def test_all_checked_cable_deletion_matches_existing_command(self):
        model, _ = fixture()
        material = next(iter(model.materials.values()))
        cable_section = CableSection("Cable", material, area=.002)
        model.cable_sections[cable_section.name] = cable_section
        cable = CableObject(1, model.add_node(0, 0, 0), model.add_node(3, 0, 0),
                            cable_section)
        model.cables[cable.id] = cable
        model.loads = [CableDistributedLoad(cable.id, "DEAD", -10, "Gravity",
                                            "Global", "Force")]
        self.assert_legacy_parity(model, selection(cables=[cable.id]))

    def test_retained_cable_prevents_runtime_orphan_joint_loss(self):
        model, section = fixture()
        member = frame(model, section)
        shared = member.node_i
        cable_section = CableSection("Cable", section.material, area=.002)
        model.cable_sections[cable_section.name] = cable_section
        cable = CableObject(1, shared, model.add_node(0, 3, 0), cable_section)
        model.cables[cable.id] = cable
        before = state(model)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        # Legacy remove_element could clean this endpoint despite a retained
        # cable. Review keeps the triggering frame rather than permitting a
        # dangling cable endpoint or weakening the existing Delete guards.
        self.assertFalse(review.has_changes)
        self.assertFalse(review.geometry_selection["elements"])
        self.assertIn("still required", review.message)
        self.assertEqual(state(model), before)
        self.assertIsNone(review.build_command(window(model)))
        self.assertIs(cable.node_i, model.nodes[shared.id])

        both = DeleteSelectionReview(model, selection(elements=[member.id], cables=[cable.id]))
        stack = self.execute(both, model)
        self.assertNotIn(member.id, model.elements)
        self.assertNotIn(cable.id, model.cables)
        stack.undo()
        self.assertEqual(state(model), before)
        self.assertIs(model.cables[cable.id].node_i, model.nodes[shared.id])
        self.assertIs(model.elements[member.id].node_i, model.nodes[shared.id])
        stack.redo()
        self.assertNotIn(shared.id, model.nodes)
        stack.undo()
        self.assertIs(model.cables[cable.id].node_i, model.nodes[shared.id])

    def test_kept_loaded_tendon_endpoint_prevents_unsafe_joint_deletion(self):
        model, section = fixture()
        host = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(host.node_i, host.node_j, tendon_section)
        tendon.loads = [{"pattern": "DEAD", "load_type": "Force", "load_value": 100.,
                         "curvature_coeff": 0., "wobble_coeff": 0., "anchorage_slip": 0.}]
        model.generate_tendon_loads()
        before = state(model)
        # The selected joint initially becomes removable with its host. Keeping
        # the host also keeps the loaded tendon and must keep its endpoint.
        review = DeleteSelectionReview(model, selection(elements=[host.id],
                                                       nodes=[host.node_i.id]))
        review.set_checked([("geometry", "elements", host.id)], False)
        review.set_checked([("tendon_load", tendon.id, id(tendon.loads[0]))], False)
        self.assertNotIn(host.node_i.id, review.affected["nodes"])
        self.assertFalse(review.has_changes)
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(state(model), before)
        self.assertIs(tendon.node_i, model.nodes[host.node_i.id])

    def test_all_checked_host_tendon_cascade_matches_existing_command(self):
        model, section = fixture()
        host = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(host.node_i, host.node_j, tendon_section)
        tendon.loads = [{"pattern": "DEAD", "load_type": "Force", "load_value": 100}]
        self.assert_legacy_parity(model, selection(elements=[host.id]))

    def test_mixed_geometry_all_checked_matches_existing_command(self):
        model, section = fixture()
        member = frame(model, section)
        shell_section = ShellSection("Shell", section.material)
        model.add_area_section(shell_section)
        area = model.add_area_element([model.add_node(x, y, 4)
                                       for x, y in ((0, 0), (2, 0), (2, 2))],
                                      shell_section)
        link_node = model.add_node(8, 0, 0)
        model.links[1] = {"id": 1, "nodes": [link_node.id], "prop_name": "Link",
                          "beta": 0., "type": "link_1j"}
        cable_section = CableSection("Cable", section.material, area=.002)
        model.cable_sections[cable_section.name] = cable_section
        cable = CableObject(1, model.add_node(12, 0, 0), model.add_node(14, 0, 0),
                            cable_section)
        model.cables[cable.id] = cable
        model.loads = [MemberLoad(member.id, "DEAD", wz=-100),
                       AreaUniformLoad(area.id, "DEAD", uniform_load=-20),
                       CableDistributedLoad(cable.id, "DEAD", -10, "Gravity",
                                            "Global", "Force")]
        self.assert_legacy_parity(model, selection(elements=[member.id],
                                                  area_elements=[area.id],
                                                  links=[1], cables=[cable.id]))

    def test_keeping_auto_removed_link_keeps_triggering_frame(self):
        model, section = fixture()
        member = frame(model, section)
        model.links[1] = {"id": 1, "nodes": [member.node_i.id], "prop_name": "Link",
                          "beta": 0., "type": "link_1j"}
        model.loads = [MemberLoad(member.id, "DEAD", wz=-100)]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        link_key = ("geometry", "links", 1)
        self.assertTrue(self.entry(review, link_key).checked)
        review.set_checked([link_key], False)
        self.assertNotIn(member.id, review.geometry_selection["elements"])
        self.execute(review, model)
        self.assertIn(member.id, model.elements)
        self.assertIn(1, model.links)
        self.assertIn(member.node_i.id, model.nodes)

    def test_protected_joint_delete_still_removes_its_one_joint_link(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        model.links[1] = {"id": 1, "nodes": [node.id], "prop_name": "Link",
                          "beta": 0., "type": "link_1j"}
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        self.assertFalse(self.entry(review, ("geometry", "nodes", node.id)).enabled)
        self.assertTrue(self.entry(review, ("geometry", "links", 1)).checked)
        stack = self.execute(review, model)
        self.assertIn(node.id, model.nodes)
        self.assertIn(member.id, model.elements)
        self.assertNotIn(1, model.links)
        stack.undo()
        self.assertIn(1, model.links)

    def test_protected_joint_and_cable_preserve_original_aggregate_early_return(self):
        model, section = fixture()
        member = frame(model, section)
        cable_section = CableSection("Cable", section.material, area=.002)
        model.cable_sections[cable_section.name] = cable_section
        cable = CableObject(1, model.add_node(5, 0, 0), model.add_node(7, 0, 0),
                            cable_section)
        model.cables[cable.id] = cable
        before = state(model)
        review = DeleteSelectionReview(model, selection(nodes=[member.node_i.id],
                                                       cables=[cable.id]))
        self.assertFalse(review.has_changes)
        self.assertFalse(any(review.prepared_selection.values()))
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(state(model), before)

    def test_protected_joint_and_tendon_preserve_original_aggregate_early_return(self):
        model, section = fixture()
        member = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(member.node_i, member.node_j, tendon_section)
        before = state(model)
        review = DeleteSelectionReview(model, selection(nodes=[member.node_i.id],
                                                       tendons=[tendon.id]))
        self.assertFalse(review.has_changes)
        self.assertFalse(any(review.prepared_selection.values()))
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(state(model), before)

    def test_single_member_with_attached_link_requires_review(self):
        model, section = fixture()
        member = frame(model, section)
        model.links[1] = {"id": 1, "nodes": [member.node_i.id], "prop_name": "Link",
                          "beta": 0., "type": "link_1j"}
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        self.assertTrue(review.requires_dialog)

    def test_single_member_with_attached_tendon_requires_review(self):
        model, section = fixture()
        member = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        model.add_tendon(member.node_i, member.node_j, tendon_section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        self.assertTrue(review.requires_dialog)

    def test_release_only_delete_preserves_member_and_is_reversible(self):
        model, section = fixture()
        member = frame(model, section)
        old_i = [False, False, False, False, False, True]
        old_j = [False, False, False, False, True, False]
        member.releases_i = old_i[:]
        member.releases_j = old_j[:]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        release = self.entry(review, ("release", member.id))
        self.assertTrue(release.checked)
        review.set_checked([("geometry", "elements", member.id)], False)
        self.assertTrue(self.entry(review, release.key).checked)
        stack = self.execute(review, model)
        self.assertIn(member.id, model.elements)
        self.assertEqual(member.releases_i, [False] * 6)
        self.assertEqual(member.releases_j, [False] * 6)
        stack.undo()
        self.assertEqual(member.releases_i, old_i)
        self.assertEqual(member.releases_j, old_j)
        stack.redo()
        self.assertEqual(member.releases_i, [False] * 6)

    def test_individual_hinge_assignment_delete_preserves_other_same_property_hinges(self):
        model, section = fixture()
        member = frame(model, section)
        remove = FrameHingeAssignment(1, member.id, "H1", .25)
        keep = FrameHingeAssignment(2, member.id, "H1", .75)
        model.frame_hinges = {remove.id: remove, keep.id: keep}
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        review.set_checked([("hinge_assignment", keep.id)], False)
        stack = self.execute(review, model)
        self.assertIn(member.id, model.elements)
        self.assertEqual(model.frame_hinges, {keep.id: keep})
        stack.undo()
        self.assertEqual(model.frame_hinges, {remove.id: remove, keep.id: keep})
        self.assertIs(model.frame_hinges[remove.id], remove)
        stack.redo()
        self.assertEqual(model.frame_hinges, {keep.id: keep})

    def test_host_delete_removes_orphan_hinge_assignment_and_undo_restores_it(self):
        model, section = fixture()
        member = frame(model, section)
        retained = frame(model, section, 5)
        remove = FrameHingeAssignment(1, member.id, "H1", .5)
        keep = FrameHingeAssignment(2, retained.id, "H1", .5)
        model.frame_hinges = {remove.id: remove, keep.id: keep}
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        stack = self.execute(review, model)
        self.assertNotIn(member.id, model.elements)
        self.assertEqual(model.frame_hinges, {keep.id: keep})
        self.assertTrue(all(hinge.element_id in model.elements
                            for hinge in model.frame_hinges.values()))
        stack.undo()
        self.assertIn(member.id, model.elements)
        self.assertEqual(model.frame_hinges, {remove.id: remove, keep.id: keep})
        stack.redo()
        self.assertEqual(model.frame_hinges, {keep.id: keep})

    def test_unchecking_members_deletes_only_their_loads(self):
        model, section = fixture()
        members = [frame(model, section, origin) for origin in (0, 5)]
        model.loads = [MemberLoad(member.id, "DEAD", wz=-100) for member in members]
        geometry_before = state(model)
        review = DeleteSelectionReview(model, selection(elements=[m.id for m in members]))
        review.set_checked([("geometry", "elements", m.id) for m in members], False)
        self.assertTrue(review.has_changes)
        self.assertFalse(review.geometry_selection["elements"])
        stack = self.execute(review, model)
        self.assertEqual(model.loads, [])
        after = state(model)
        self.assertEqual({k: v for k, v in after.items() if k != "loads"},
                         {k: v for k, v in geometry_before.items() if k != "loads"})
        stack.undo()
        self.assertEqual(state(model), geometry_before)
        stack.redo()
        self.assertEqual(model.loads, [])

    def test_individual_loads_with_same_type_and_pattern_are_distinct(self):
        model, section = fixture()
        member = frame(model, section)
        remove = MemberPointLoad(member.id, "DEAD", -100, .25, True,
                                 "Global", "Global Z", "Force")
        keep = MemberPointLoad(member.id, "DEAD", -200, .75, True,
                               "Global", "Global Z", "Force")
        model.loads = [remove, keep]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        review.set_checked([("load", id(keep))], False)
        stack = self.execute(review, model)
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(keep)])
        stack.undo()
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(remove), assignment_state(keep)])

    def test_keeping_a_load_keeps_its_host(self):
        model, section = fixture()
        member = frame(model, section)
        keep = MemberLoad(member.id, "DEAD", wz=-100)
        remove = MemberLoad(member.id, "LIVE", wz=-200)
        model.loads = [keep, remove]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("load", id(keep))], False)
        self.assertNotIn(member.id, review.geometry_selection["elements"])
        stack = self.execute(review, model)
        self.assertIn(member.id, model.elements)
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(keep)])
        stack.undo()
        self.assertEqual(len(model.loads), 2)

    def test_keeping_auto_orphan_joint_keeps_triggering_member(self):
        model, section = fixture()
        member = frame(model, section)
        model.loads = [MemberLoad(member.id, "DEAD", wz=-1)]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        orphan_key = ("geometry", "nodes", member.node_j.id)
        self.entry(review, orphan_key)
        review.set_checked([orphan_key], False)
        self.assertNotIn(member.id, review.geometry_selection["elements"])
        self.execute(review, model)
        self.assertIn(member.id, model.elements)
        self.assertIn(member.node_j.id, model.nodes)

    def test_shared_joint_stays_while_its_load_and_spring_can_be_removed(self):
        model, section = fixture()
        member = frame(model, section)
        shared = member.node_i
        shared.spring_matrix = np.diag([100., 200., 300., 10., 20., 30.])
        load = NodalLoad(shared.id, "DEAD", fz=-50)
        model.loads = [load]
        before = state(model)
        review = DeleteSelectionReview(model, selection(nodes=[shared.id]))
        protected = self.entry(review, ("geometry", "nodes", shared.id))
        self.assertFalse(protected.enabled)
        self.assertTrue(protected.reason)
        self.assertNotIn(shared.id, review.prepared_selection["nodes"])
        review.set_checked([("load", id(load)), ("spring", shared.id)], True)
        stack = self.execute(review, model)
        self.assertIn(shared.id, model.nodes)
        self.assertIn(member.id, model.elements)
        self.assertIsNone(shared.spring_matrix)
        self.assertEqual(model.loads, [])
        stack.undo()
        self.assertEqual(state(model), before)
        stack.redo()
        self.assertIsNone(model.nodes[shared.id].spring_matrix)

    def test_spring_only_delete_is_reversible_without_changing_node_or_restraints(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.restraints[0] = True
        original = np.diag([1., 2., 3., 4., 5., 6.])
        original[0, 1] = original[1, 0] = .5
        node.spring_matrix = original.copy()
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        spring = self.entry(review, ("spring", node.id))
        self.assertTrue(spring.enabled)
        self.assertFalse(spring.checked, "Legacy Delete retains this shared joint spring")
        review.set_checked([spring.key], True)
        stack = self.execute(review, model)
        self.assertIn(node.id, model.nodes)
        self.assertEqual(node.restraints, [True, False, False, False, False, False])
        self.assertIsNone(node.spring_matrix)
        stack.undo()
        np.testing.assert_array_equal(node.spring_matrix, original)
        stack.redo()
        self.assertIsNone(node.spring_matrix)

    def test_review_and_checkbox_changes_are_read_only_until_execution(self):
        model, section = fixture()
        member = frame(model, section)
        model.loads = [MemberLoad(member.id, "DEAD", wz=-100)]
        before = state(model)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([entry.key for entry in review.entries], False)
        review.refresh()
        self.assertEqual(state(model), before)
        self.assertFalse(review.has_changes)
        self.assertEqual(review.delete_count, 0)
        self.assertIsNone(review.build_command(window(model)))

    def test_matching_numeric_ids_do_not_mix_frame_node_and_area_loads(self):
        model, section = fixture()
        member = frame(model, section)
        # A frame, a joint and an area all legitimately have ID 1.
        shell_section = ShellSection("Shell", section.material)
        model.add_area_section(shell_section)
        area = model.add_area_element([model.add_node(x, y, 3)
                                       for x, y in ((0, 0), (2, 0), (2, 2))],
                                      shell_section)
        member_load = MemberLoad(member.id, "DEAD", wz=-100)
        node_load = NodalLoad(member.node_i.id, "DEAD", fz=-200)
        area_load = AreaUniformLoad(area.id, "DEAD", uniform_load=-300)
        model.loads = [member_load, node_load, area_load]
        review = DeleteSelectionReview(model, selection(area_elements=[area.id]))
        review.set_checked([("geometry", "area_elements", area.id)], False)
        keys = {entry.key for entry in review.entries}
        self.assertIn(("load", id(area_load)), keys)
        self.assertNotIn(("load", id(member_load)), keys)
        self.assertNotIn(("load", id(node_load)), keys)
        self.execute(review, model)
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(member_load), assignment_state(node_load)])

    def test_unknown_collections_and_seismic_definitions_are_preserved(self):
        model, section = fixture()
        member = frame(model, section)
        model.new_feature = {1: {"nodes": [member.node_i.id], "setting": "keep"}}
        model.add_load_pattern("EQX", "QUAKE", 0.)
        seismic = UserSeismicData()
        seismic.diaphragm_loads = {"D1": {"fx": 100}}
        model.load_patterns["EQX"].seismic_data = seismic
        model.loads = [MemberLoad(member.id, "EQX", wx=100)]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        self.execute(review, model)
        self.assertEqual(model.new_feature, {1: {"nodes": [member.node_i.id], "setting": "keep"}})
        self.assertIs(model.load_patterns["EQX"].seismic_data, seismic)
        self.assertEqual(seismic.diaphragm_loads, {"D1": {"fx": 100}})
        self.assertEqual(model.loads, [])

    def test_ground_displacement_delete_does_not_remove_retained_support(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.restraints = [True] * 6
        displacement = GroundDisplacement(node.id, "DEAD", ux=.002)
        model.loads = [displacement]
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        review.set_checked([("load", id(displacement))], True)
        self.execute(review, model)
        self.assertIn(node.id, model.nodes)
        self.assertEqual(node.restraints, [True] * 6)
        self.assertEqual(model.loads, [])

    def test_restraint_and_diaphragm_assignment_delete_keeps_shared_joint(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.restraints = [True, True, False, False, False, True]
        node.diaphragm_name = "D1"
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        review.set_checked([("restraint", node.id), ("diaphragm", node.id)], True)
        stack = self.execute(review, model)
        self.assertIn(node.id, model.nodes)
        self.assertIn(member.id, model.elements)
        self.assertEqual(node.restraints, [False] * 6)
        self.assertIsNone(node.diaphragm_name)
        stack.undo()
        self.assertEqual(node.restraints, [True, True, False, False, False, True])
        self.assertEqual(node.diaphragm_name, "D1")
        stack.redo()
        self.assertEqual(node.restraints, [False] * 6)

    def test_user_seismic_assignment_delete_preserves_pattern_and_other_diaphragm(self):
        model, section = fixture()
        member = frame(model, section)
        node = member.node_i
        node.diaphragm_name = "D1"
        model.add_load_pattern("EQX", "QUAKE", 0.)
        seismic = UserSeismicData()
        seismic.diaphragm_loads = {"D1": {"fx": 100, "fy": 20, "mz": 3},
                                  "D2": {"fx": 200, "fy": 40, "mz": 6}}
        model.load_patterns["EQX"].seismic_data = seismic
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        key = ("seismic_load", "EQX", "D1")
        self.assertFalse(self.entry(review, key).checked)
        review.set_checked([key], True)
        stack = self.execute(review, model)
        self.assertIn(node.id, model.nodes)
        self.assertIn("EQX", model.load_patterns)
        self.assertEqual(node.diaphragm_name, "D1")
        self.assertEqual(seismic.diaphragm_loads, {"D2": {"fx": 200, "fy": 40, "mz": 6}})
        stack.undo()
        self.assertEqual(seismic.diaphragm_loads["D1"], {"fx": 100, "fy": 20, "mz": 3})
        stack.redo()
        self.assertNotIn("D1", seismic.diaphragm_loads)

    def test_locked_model_cannot_build_delete_command(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        main_window = window(model)
        main_window.is_locked = True
        before = state(model)
        self.assertIsNone(review.build_command(main_window))
        self.assertEqual(state(model), before)

    def test_refresh_discovers_new_loads_on_retained_selection(self):
        model, section = fixture()
        member = frame(model, section)
        first = MemberLoad(member.id, "DEAD", wz=-100)
        model.loads = [first]
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        review.set_checked([("load", id(first))], False)
        second = MemberLoad(member.id, "LIVE", wz=-200)
        model.loads.append(second)
        review.refresh()
        self.assertFalse(self.entry(review, ("load", id(first))).checked)
        self.assertFalse(self.entry(review, ("load", id(second))).checked)
        review.set_checked([("load", id(second))], True)
        self.execute(review, model)
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(first)])

    def test_refresh_drops_removed_objects_without_mutating_model(self):
        model, section = fixture()
        member = frame(model, section)
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        model.remove_element(member.id)
        before = state(model)
        review.refresh()
        self.assertNotIn(("geometry", "elements", member.id),
                         {entry.key for entry in review.entries})
        self.assertFalse(review.has_changes)
        self.assertEqual(state(model), before)

    def test_refresh_discovers_changes_to_live_selection(self):
        model, section = fixture()
        first = frame(model, section)
        second = frame(model, section, 5)
        current = selection(elements=[first.id])
        review = DeleteSelectionReview(model, lambda: current)
        current["elements"].append(second.id)
        review.refresh()
        second_entry = self.entry(review, ("geometry", "elements", second.id))
        self.assertTrue(second_entry.enabled)
        self.assertTrue(second_entry.checked)
        self.execute(review, model)
        self.assertEqual(model.elements, {})

    def test_live_selection_moving_to_other_member_drops_old_assignment_scope(self):
        model, section = fixture()
        first = frame(model, section)
        second = frame(model, section, 5)
        first_load = MemberLoad(first.id, "DEAD", wz=-100)
        second_load = MemberLoad(second.id, "DEAD", wz=-200)
        model.loads = [first_load, second_load]
        current = selection(elements=[first.id])
        review = DeleteSelectionReview(model, lambda: current)
        review.set_checked([("geometry", "elements", first.id)], False)
        current["elements"] = [second.id]
        review.refresh()
        keys = {entry.key for entry in review.entries}
        self.assertNotIn(("geometry", "elements", first.id), keys)
        self.assertNotIn(("load", id(first_load)), keys)
        self.assertIn(("load", id(second_load)), keys)
        review.set_checked([("geometry", "elements", second.id)], False)
        self.execute(review, model)
        self.assertEqual(set(model.elements), {first.id, second.id})
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(first_load)])

    def test_tendon_load_deletion_removes_source_and_regenerates_derived_records(self):
        model, section = fixture()
        host = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(host.node_i, host.node_j, tendon_section)
        source = {"pattern": "DEAD", "load_type": "Force", "load_value": 100.,
                  "curvature_coeff": 0., "wobble_coeff": 0., "anchorage_slip": 0.}
        tendon.loads = [source]
        model.generate_tendon_loads()
        before = state(model)
        self.assertTrue(model.loads)
        review = DeleteSelectionReview(model, selection(tendons=[tendon.id]))
        source_key = ("tendon_load", tendon.id, id(source))
        self.entry(review, source_key)
        self.assertFalse(any(entry.key == ("load", id(load))
                             for load in model.loads for entry in review.entries),
                         "Derived prestress records must be deleted through source assignments")
        review.set_checked([("geometry", "tendons", tendon.id)], False)
        review.set_checked([source_key], True)
        stack = self.execute(review, model)
        self.assertIn(host.id, model.elements)
        self.assertIn(tendon.id, model.tendons)
        self.assertEqual(tendon.loads, [])
        self.assertEqual(model.loads, [])
        model.generate_tendon_loads()
        self.assertEqual(model.loads, [], "Deleted source load reappeared during regeneration")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tendon_review.mf"
            model.save_to_file(str(path))
            restored = StructuralModel()
            restored.load_from_file(str(path))
        self.assertEqual(restored.tendons[tendon.id].loads, [])
        self.assertEqual(restored.loads, [])
        stack.undo()
        self.assertEqual(state(model), before)
        stack.redo()
        self.assertEqual(tendon.loads, [])
        self.assertEqual(model.loads, [])

    def test_selected_host_frame_can_delete_tendon_source_loads_only(self):
        model, section = fixture()
        host = frame(model, section)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(host.node_i, host.node_j, tendon_section)
        source = {"pattern": "DEAD", "load_type": "Force", "load_value": 100.,
                  "curvature_coeff": 0., "wobble_coeff": 0., "anchorage_slip": 0.}
        tendon.loads = [source]
        model.generate_tendon_loads()
        before = state(model)
        review = DeleteSelectionReview(model, selection(elements=[host.id]))
        source_key = ("tendon_load", tendon.id, id(source))
        self.assertTrue(self.entry(review, source_key).checked)
        review.set_checked([("geometry", "elements", host.id)], False)
        self.assertTrue(self.entry(review, source_key).checked,
                        "Unchecked member must retain chosen source-load deletion")
        self.assertFalse(self.entry(review, ("geometry", "tendons", tendon.id)).checked)
        stack = self.execute(review, model)
        self.assertIn(host.id, model.elements)
        self.assertIn(tendon.id, model.tendons)
        self.assertEqual(set(model.nodes), set(before["nodes"]))
        self.assertEqual(tendon.loads, [])
        self.assertEqual(model.loads, [])
        stack.undo()
        self.assertEqual(state(model), before)
        stack.redo()
        self.assertIn(host.id, model.elements)
        self.assertIn(tendon.id, model.tendons)
        self.assertEqual(tendon.loads, [])
        self.assertEqual(model.loads, [])

    def test_host_tendon_delete_cleans_generated_outputs_and_keeps_other_loads(self):
        model, section = fixture()
        host = frame(model, section)
        retained = frame(model, section, 5)
        tendon_section = TendonSection("Tendon", section.material, area=.001)
        model.add_tendon_section(tendon_section)
        tendon = model.add_tendon(host.node_i, host.node_j, tendon_section)
        tendon.loads = [{"pattern": "DEAD", "load_type": "Force", "load_value": 100.,
                         "curvature_coeff": 0., "wobble_coeff": 0., "anchorage_slip": 0.}]
        ordinary = MemberLoad(retained.id, "DEAD", wz=-50)
        model.loads = [ordinary]
        model.generate_tendon_loads()
        self.assertTrue(any(isinstance(load, dict) and load.get("_is_tendon_auto")
                            for load in model.loads))
        before = state(model)
        review = DeleteSelectionReview(model, selection(elements=[host.id]))
        stack = self.execute(review, model)
        self.assertNotIn(host.id, model.elements)
        self.assertNotIn(tendon.id, model.tendons)
        self.assertIn(retained.id, model.elements)
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(ordinary)])
        stack.undo()
        self.assertEqual(state(model), before)
        stack.redo()
        self.assertEqual([assignment_state(load) for load in model.loads],
                         [assignment_state(ordinary)])

    def test_loads_only_delete_survives_real_model_save_and_reload(self):
        model, section = fixture()
        member = frame(model, section)
        keep = MemberPointLoad(member.id, "DEAD", -250, .75, True,
                               "Global", "Global Z", "Force")
        remove = MemberPointLoad(member.id, "DEAD", -100, .25, True,
                                 "Global", "Global Z", "Force")
        model.loads = [remove, keep]
        node = member.node_i
        node.restraints[2] = True
        node.spring_matrix = np.eye(6) * 100
        review = DeleteSelectionReview(model, selection(elements=[member.id]))
        review.set_checked([("geometry", "elements", member.id)], False)
        review.set_checked([("load", id(keep))], False)
        self.execute(review, model)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "review.mf"
            model.save_to_file(str(path))
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(raw["elements"]), 1)
            self.assertEqual(len(raw["loads"]), 1)
            restored = StructuralModel()
            restored.load_from_file(str(path))
        self.assertEqual(state(restored), state(model))


if __name__ == "__main__":
    unittest.main()
