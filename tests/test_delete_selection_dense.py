"""Dense 3-D deletion reviews with shared topology and exact assignment checks."""

import copy
import json
import os
from pathlib import Path
import random
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication

from app.delete_selection import DeleteSelectionReview, GEOMETRY
from core.loads import (AreaGravityLoad, AreaUniformLoad, CableDistributedLoad,
                        GroundDisplacement, MemberPointLoad)
from core.mesh import CableObject
from core.model import (FrameHingeAssignment, MemberLoad, NodalLoad,
                        StructuralModel, UserSeismicData)
from core.properties import CableSection, ShellSection, TendonSection
from tests.test_delete_selection_adversarial import full_state
from tests.test_delete_selection_review import assignment_state, fixture, normalize, selection, window


def dense_fixture(seed=0):
    rng = random.Random(seed)
    model, section = fixture()
    model.name = "Dense delete fixture"
    for name in ("LIVE", "EQX", "EQY"):
        model.add_load_pattern(name, "QUAKE" if name.startswith("EQ") else "LIVE", 0.)
    nodes = {(x, y, z): model.add_node(x * 3., y * 4., z * 3.2)
             for z in range(3) for y in range(3) for x in range(4)}
    frame_map = {}
    for xyz, node in nodes.items():
        for axis, extent in ((0, 4), (1, 3), (2, 3)):
            if xyz[axis] + 1 >= extent:
                continue
            other = list(xyz)
            other[axis] += 1
            frame_map[(xyz, tuple(other))] = model.add_element(node, nodes[tuple(other)], section)
    # Irregular braces share multiple column/shell/cable endpoints.
    for z in (0, 1):
        for y in (0, 2):
            model.add_element(nodes[(0, y, z)], nodes[(1, y, z + 1)], section)
    shell = ShellSection("Floor shell", section.material,
                         membrane_thickness=.18, bending_thickness=.18)
    model.add_area_section(shell)
    for z in (1, 2):
        for y in (0, 1):
            for x in (0, 1, 2):
                model.add_area_element([nodes[(x, y, z)], nodes[(x + 1, y, z)],
                                        nodes[(x + 1, y + 1, z)], nodes[(x, y + 1, z)]], shell)
    slab = model.add_slab([nodes[(0, 0, 1)], nodes[(1, 0, 1)],
                           nodes[(1, 1, 1)], nodes[(0, 1, 1)]], .2, section.material)
    stiffness = np.arange(1., 37.).reshape(6, 6)
    coupled = stiffness.T @ stiffness + np.eye(6) * 1000.
    model.link_properties["Coupled"] = dict(name="Coupled", mass=0., weight=0.,
        is_fixed=[False] * 6, stiffness=coupled, damping=np.eye(6))
    for lid, linked in enumerate(([nodes[(1, 1, 0)].id],
                                  [nodes[(2, 0, 0)].id, nodes[(2, 0, 1)].id],
                                  [nodes[(2, 0, 1)].id, nodes[(2, 0, 2)].id],
                                  [nodes[(3, 2, 2)].id]), 1):
        model.links[lid] = dict(id=lid, nodes=linked, prop_name="Coupled", beta=17. * lid)
    cable_section = CableSection("Cable", section.material, area=.002)
    model.cable_sections[cable_section.name] = cable_section
    for cid, (start, end) in enumerate((((0, 0, 0), (3, 0, 2)),
                                       ((0, 2, 0), (3, 2, 2)),
                                       ((1, 0, 1), (2, 2, 2))), 1):
        model.cables[cid] = CableObject(cid, nodes[start], nodes[end], cable_section)
    tendon_section = TendonSection("Prestress", section.material, area=.001)
    model.add_tendon_section(tendon_section)
    for y in range(3):
        tendon = model.add_tendon(nodes[(0, y, 2)], nodes[(3, y, 2)], tendon_section)
        tendon.loads = [dict(pattern=pattern, load_type="Force", load_value=1000. + y * 100 + i,
                             curvature_coeff=0., wobble_coeff=0., anchorage_slip=0.)
                        for i, pattern in enumerate(("DEAD", "LIVE"))]
    for xyz, node in nodes.items():
        if xyz[2] == 0:
            node.restraints = [True, True, True, False, xyz[0] % 2 == 0, False]
        if xyz[0] in (1, 2) and xyz[1] == 1:
            node.spring_matrix = coupled.copy() * (xyz[2] + 1)
        if xyz[2]:
            node.diaphragm_name = f"D{xyz[2]}"
    for eid, member in model.elements.items():
        if eid % 5 == 0:
            member.releases_i = [False, False, False, True, False, False]
            member.releases_j = [False, False, False, False, eid % 2 == 0, True]
        model.loads.append(MemberLoad(eid, "DEAD", wz=-10. - rng.random()))
        if eid % 7 == 0:
            for station, magnitude in ((.25, -50.), (.75, -80.)):
                model.loads.append(MemberPointLoad(eid, "LIVE", magnitude, station, True,
                                                   "Local", "Local 2", "Force"))
        if eid % 11 == 0:
            for station in (.2, .8):
                hid = len(model.frame_hinges) + 1
                model.frame_hinges[hid] = FrameHingeAssignment(hid, eid, "Hinge", station)
    for node in nodes.values():
        model.loads.append(NodalLoad(node.id, "EQX", fx=20. + node.id))
        if node.id % 6 == 0:
            model.loads.append(GroundDisplacement(node.id, "DEAD", ux=.002, rz=.0003))
    for aid in model.area_elements:
        model.loads.extend((AreaGravityLoad(aid, "DEAD", gz=-1),
                            AreaUniformLoad(aid, "LIVE", uniform_load=-20),
                            AreaUniformLoad(aid, "LIVE", uniform_load=-30)))
    for cid in model.cables:
        model.loads.append(CableDistributedLoad(cid, "DEAD", -10., "Gravity", "Global", "Force"))
    for pattern in ("EQX", "EQY"):
        data = UserSeismicData()
        data.diaphragm_loads = {"D1": dict(Fx=100., Fy=200., Mz=30.),
                                "D2": dict(Fx=300., Fy=400., Mz=50.)}
        model.load_patterns[pattern].seismic_data = data
    model.add_constraint("D1")
    model.add_constraint("D2")
    model.generate_tendon_loads()
    return model, nodes, frame_map, slab


def dense_state(model):
    value = full_state(model)
    value["slabs"] = {sid: (tuple(n.id for n in slab.nodes), slab.thickness)
                       for sid, slab in model.slabs.items()}
    return value


class DenseDeleteSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def assert_references(self, model):
        for category in ("elements", "area_elements", "tendons", "cables", "slabs"):
            for obj in getattr(model, category).values():
                used = obj.nodes if hasattr(obj, "nodes") else (obj.node_i, obj.node_j)
                for node in used:
                    self.assertIn(node.id, model.nodes, (category, obj.id, node.id))
                    self.assertIs(node, model.nodes[node.id], (category, obj.id, node.id))
        for link in model.links.values():
            self.assertTrue(set(link["nodes"]).issubset(model.nodes))
        for tendon in model.tendons.values():
            self.assertTrue(set(tendon.host_element_ids).issubset(model.elements))
        for hinge in model.frame_hinges.values():
            self.assertIn(hinge.element_id, model.elements)
        for load in model.loads:
            source = load if isinstance(load, dict) else vars(load)
            for field, category in (("node_id", "nodes"), ("element_id", "elements"),
                                     ("area_id", "area_elements"), ("cable_id", "cables")):
                if field in source:
                    self.assertIn(source[field], getattr(model, category))

    def checked_snapshot(self, review):
        """Capture unchecked values independently of command/source object mutation."""
        result = []
        for entry in review.entries:
            if entry.checked:
                continue
            kind = entry.key[0]
            if kind == "geometry":
                expected = None
            elif kind in ("load", "tendon_load", "hinge_assignment", "seismic_load"):
                expected = copy.deepcopy(assignment_state(entry.source))
            else:
                fields = dict(spring="spring_matrix", restraint="restraints",
                              diaphragm="diaphragm_name", release="releases_i")
                expected = copy.deepcopy(normalize(getattr(entry.source, fields[kind])))
                if kind == "release":
                    expected = (expected, copy.deepcopy(entry.source.releases_j))
            result.append((entry.key, expected))
        return result

    def assert_preserved(self, model, unchecked):
        for key, expected in unchecked:
            kind = key[0]
            if kind == "geometry":
                self.assertIn(key[2], getattr(model, key[1]), key)
            elif kind == "load":
                self.assertIn(expected, [assignment_state(ld) for ld in model.loads], key)
            elif kind == "tendon_load":
                self.assertIn(expected, [assignment_state(ld) for ld in model.tendons[key[1]].loads], key)
            elif kind == "hinge_assignment":
                self.assertEqual(assignment_state(model.frame_hinges[key[1]]), expected)
            elif kind == "seismic_load":
                self.assertEqual(normalize(model.load_patterns[key[1]].seismic_data.diaphragm_loads[key[2]]), expected)
            elif kind == "release":
                self.assertEqual((model.elements[key[1]].releases_i, model.elements[key[1]].releases_j), expected)
            else:
                field = dict(spring="spring_matrix", restraint="restraints", diaphragm="diaphragm_name")[kind]
                self.assertEqual(normalize(getattr(model.nodes[key[1]], field)), expected)

    def execute(self, model, review, cycles=2):
        before = dense_state(model)
        unchecked = self.checked_snapshot(review)
        command = review.build_command(window(model))
        self.assertIsNotNone(command)
        stack = QUndoStack()
        stack.push(command)
        self.assertFalse(command.error)
        after = dense_state(model)
        self.assert_references(model)
        self.assert_preserved(model, unchecked)
        for _ in range(cycles):
            stack.undo()
            self.assertEqual(dense_state(model), before)
            self.assert_references(model)
            stack.redo()
            self.assertEqual(dense_state(model), after)
            self.assert_references(model)
            self.assert_preserved(model, unchecked)
        return stack

    def test_dense_fixture_has_real_shared_3d_topology_and_generated_loads(self):
        model, _, _, _ = dense_fixture()
        self.assertEqual(len(model.nodes), 36)
        self.assertEqual(len(model.elements), 79)
        self.assertEqual(len(model.area_elements), 12)
        self.assertGreater(len(model.loads), 150)
        self.assertTrue(any(isinstance(ld, dict) and ld.get("_is_tendon_auto") for ld in model.loads))
        self.assertTrue(all(len(t.host_element_ids) == 3 for t in model.tendons.values()))
        self.assert_references(model)

    def test_visual_slab_nodes_survive_all_adjacent_geometry_selection(self):
        model, _, _, slab = dense_fixture()
        review = DeleteSelectionReview(model, {kind: list(getattr(model, kind)) for kind in GEOMETRY})
        slab_nodes = {node.id for node in slab.nodes}
        self.assertFalse(slab_nodes.intersection(review.affected["nodes"]))
        self.execute(model, review)
        self.assertTrue(slab_nodes.issubset(model.nodes))
        self.assertIn(slab.id, model.slabs)

    def test_keeping_multispan_tendon_retains_all_three_selected_hosts(self):
        model, _, _, _ = dense_fixture()
        tendon = model.tendons[1]
        hosts = list(tendon.host_element_ids)
        review = DeleteSelectionReview(model, selection(elements=hosts))
        review.set_checked([("geometry", "tendons", tendon.id)], False)
        self.assertFalse(set(hosts).intersection(review.affected["elements"]))
        # Other checked assigned loads can still be removed without host deletion.
        self.execute(model, review)
        self.assertTrue(set(hosts).issubset(model.elements))
        self.assertIn(tendon.id, model.tendons)

    def test_keeping_one_multispan_source_load_keeps_tendon_hosts(self):
        model, _, _, _ = dense_fixture()
        tendon = model.tendons[1]
        kept = tendon.loads[0]
        review = DeleteSelectionReview(model, selection(elements=tendon.host_element_ids))
        review.set_checked([("tendon_load", tendon.id, id(kept))], False)
        self.execute(model, review)
        self.assertIn(kept, tendon.loads)
        self.assertEqual(len(tendon.loads), 1)
        self.assertTrue(set(tendon.host_element_ids).issubset(model.elements))

    def test_duplicate_tendon_sources_same_pattern_remove_only_chosen_record(self):
        model, _, _, _ = dense_fixture()
        tendon = model.tendons[2]
        original_sources = list(tendon.loads)
        first = tendon.loads[0]
        duplicate = dict(first, load_value=9876.)
        tendon.loads.append(duplicate)
        model.generate_tendon_loads()
        review = DeleteSelectionReview(model, selection(tendons=[tendon.id]))
        review.set_checked([("geometry", "tendons", tendon.id)], False)
        review.set_checked([("tendon_load", tendon.id, id(ld)) for ld in tendon.loads], False)
        review.set_checked([("tendon_load", tendon.id, id(duplicate))], True)
        self.execute(model, review, cycles=3)
        self.assertEqual(tendon.loads, original_sources)
        self.assertNotIn(duplicate, tendon.loads)

    def test_coupled_spring_delete_preserves_every_other_coupled_matrix(self):
        model, nodes, _, _ = dense_fixture()
        node = nodes[(1, 1, 1)]
        all_springs = {n.id: n.spring_matrix.copy() for n in nodes.values()
                       if getattr(n, "spring_matrix", None) is not None}
        review = DeleteSelectionReview(model, selection(nodes=[node.id]))
        review.set_checked([("spring", node.id)], True)
        self.execute(model, review)
        self.assertIsNone(node.spring_matrix)
        for nid, matrix in all_springs.items():
            if nid != node.id:
                np.testing.assert_array_equal(model.nodes[nid].spring_matrix, matrix)

    def test_two_patterns_two_diaphragms_remove_exact_whole_assignment(self):
        model, nodes, _, _ = dense_fixture()
        review = DeleteSelectionReview(model, selection(nodes=[nodes[(1, 1, 1)].id,
                                                              nodes[(1, 1, 2)].id]))
        review.set_checked([("seismic_load", "EQX", "D1"), ("seismic_load", "EQY", "D2")], True)
        self.execute(model, review)
        self.assertEqual(set(model.load_patterns["EQX"].seismic_data.diaphragm_loads), {"D2"})
        self.assertEqual(set(model.load_patterns["EQY"].seismic_data.diaphragm_loads), {"D1"})
        self.assertEqual(set(model.load_patterns), {"DEAD", "LIVE", "EQX", "EQY"})

    def test_same_pattern_area_records_are_not_coalesced_during_deletion(self):
        model, _, _, _ = dense_fixture()
        area = model.area_elements[5]
        loads = [ld for ld in model.loads if isinstance(ld, AreaUniformLoad) and ld.area_id == area.id]
        self.assertEqual(len(loads), 2)
        review = DeleteSelectionReview(model, selection(area_elements=[area.id]))
        review.set_checked([e.key for e in review.entries if e.enabled], False)
        review.set_checked([("load", id(loads[0]))], True)
        self.execute(model, review)
        self.assertNotIn(loads[0], model.loads)
        self.assertIn(loads[1], model.loads)
        self.assertIn(area.id, model.area_elements)

    def test_mixed_assignment_deletion_survives_real_json_save_reload(self):
        model, nodes, _, _ = dense_fixture()
        review = DeleteSelectionReview(model, selection(elements=[11, 14], area_elements=[2, 5],
                                                       nodes=[nodes[(1, 1, 1)].id], cables=[2], tendons=[2]))
        review.set_checked([e.key for e in review.entries if e.enabled], False)
        choices = [e.key for e in review.entries if e.key[0] in ("load", "spring", "release")]
        review.set_checked(choices[::2], True)
        self.execute(model, review)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "dense.mf"
            again = Path(temporary) / "roundtrip.mf"
            model.save_to_file(str(path))
            restored = StructuralModel()
            restored.load_from_file(str(path))
            self.assert_references(restored)
            restored.save_to_file(str(again))
            first = json.loads(path.read_text(encoding="utf-8"))
            second = json.loads(again.read_text(encoding="utf-8"))
            for category in ("nodes", "elements", "area_elements", "slabs", "links", "cables",
                             "tendons", "frame_hinges", "load_patterns"):
                self.assertEqual(first[category], second[category], category)
            # Generated output is re-evaluated on reload; compare exact records
            # without relying on incidental list position relative to user loads.
            encode = lambda records: sorted(json.dumps(r, sort_keys=True) for r in records)
            self.assertEqual(encode(first["loads"]), encode(second["loads"]))

    def test_dynamic_disjoint_subsets_do_not_keep_prior_assignment_choices(self):
        model, _, _, _ = dense_fixture()
        current = selection(elements=[14], area_elements=[1])
        review = DeleteSelectionReview(model, lambda: current)
        old_keys = {e.key for e in review.entries if e.key[0] == "load"
                    and e.owner in (("elements", 14), ("area_elements", 1))}
        current.update(selection(elements=[65], cables=[3], nodes=[36]))
        review.refresh()
        new_keys = {e.key for e in review.entries if e.key[0] == "load"}
        self.assertFalse(old_keys.intersection(new_keys))
        review.set_checked([e.key for e in review.entries if e.key[0] == "geometry" and e.enabled], False)
        self.execute(model, review)

    def test_long_two_joint_link_cascade_restores_every_endpoint(self):
        model, _, _, _ = dense_fixture()
        chain_nodes = [model.add_node(50. + i * 2., 10., 0.) for i in range(6)]
        lids = list(range(5, 10))
        for lid, first, second in zip(lids, chain_nodes, chain_nodes[1:]):
            model.links[lid] = dict(id=lid, nodes=[first.id, second.id],
                                    prop_name="Coupled", beta=12.)
        model.loads += [NodalLoad(node.id, "DEAD", fz=-100. - i)
                        for i, node in enumerate(chain_nodes)]
        review = DeleteSelectionReview(model, selection(links=[lids[0]]))
        self.assertEqual(review.affected["links"], set(lids))
        self.execute(model, review, cycles=4)
        self.assertFalse(set(lids).intersection(model.links))
        self.assertFalse({n.id for n in chain_nodes}.intersection(model.nodes))
        self.assertEqual(len(model.elements), 79)

    def test_keeping_far_end_link_stops_indirect_cascade_without_model_mutation(self):
        model, _, _, _ = dense_fixture()
        chain_nodes = [model.add_node(50. + i * 2., 10., 0.) for i in range(6)]
        lids = list(range(5, 10))
        for lid, first, second in zip(lids, chain_nodes, chain_nodes[1:]):
            model.links[lid] = dict(id=lid, nodes=[first.id, second.id],
                                    prop_name="Coupled", beta=12.)
        before = dense_state(model)
        review = DeleteSelectionReview(model, selection(links=[lids[0]]))
        review.set_checked([("geometry", "links", lids[-1])], False)
        self.assertFalse(review.affected["links"])
        self.assertIsNone(review.build_command(window(model)))
        self.assertEqual(dense_state(model), before)
        self.assert_references(model)

    def test_seeded_dense_mixed_choices_preserve_values_hosts_and_history(self):
        completed = 0
        for seed in range(6):
            with self.subTest(seed=seed):
                model, _, _, _ = dense_fixture(seed)
                rng = random.Random(1047 + seed)
                requested = {kind: rng.sample(list(getattr(model, kind)),
                                              max(1, len(getattr(model, kind)) // 2))
                             for kind in GEOMETRY}
                before = dense_state(model)
                review = DeleteSelectionReview(model, requested)
                for _ in range(24):
                    enabled = [e for e in review.entries if e.enabled]
                    entry = rng.choice(enabled)
                    keys = ([e.key for e in enabled if e.group == entry.group]
                            if rng.random() < .35 else [entry.key])
                    review.set_checked(keys, rng.choice((True, False)))
                    self.assertEqual(dense_state(model), before)
                if not review.has_changes:
                    loads = [e.key for e in review.entries if e.key[0] == "load"]
                    review.set_checked(loads[:1], True)
                self.execute(model, review, cycles=3)
                completed += 1
        self.assertEqual(completed, 6)


if __name__ == "__main__":
    unittest.main()
