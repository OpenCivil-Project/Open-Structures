"""Tests for Edit > Move... (Ctrl+M), node merging, safeguards, Undo/Redo, and unit boxes."""

import math
import os
from types import SimpleNamespace
import unittest

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication

from app.commands import CmdMoveNodes
from app.dialogs.move_dialog import MoveDialog
from app.dialogs.replicate_dialog import ReplicateDialog
from core.api.transactions import ModelState, clone_model
from core.loads import MemberPointLoad
from core.mesh import CableObject, TendonObject
from core.model import LoadCase, StructuralModel
from core.move_nodes import (
    DEFAULT_MERGE_TOLERANCE,
    apply_move_nodes,
    collect_move_node_ids,
    plan_move_nodes,
)
from core.properties import (
    CableSection,
    Material,
    RectangularSection,
    ShellSection,
    TendonSection,
)
from core.units import LENGTH_SCALES, unit_registry


def _base_model():
    model = StructuralModel("Move Test")
    mat = Material("Concrete", 30e9, 0.2, 2400.0, "Concrete")
    sec = RectangularSection("Beam", mat, 0.3, 0.5)
    area_sec = ShellSection("Slab", mat, 0.2)
    model.add_material(mat)
    model.add_section(sec)
    model.add_area_section(area_sec)
    return model, mat, sec, area_sec


def _run_move(model, node_ids, dx, dy, dz, merge=True, diaphragm_policy="keep"):
    plan = plan_move_nodes(model, node_ids, dx, dy, dz, merge_duplicates=merge)
    assert not plan.blockers, f"Unexpected blockers: {plan.blockers}"
    return apply_move_nodes(model, plan, diaphragm_policy=diaphragm_policy), plan


class TestMoveNodes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self._prev_unit = unit_registry.current_unit_label

    def tearDown(self):
        unit_registry.set_unit_system(self._prev_unit)

    def test_single_node_stretch_and_frame_rigid_translation(self):
        model, _, sec, _ = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(4.0, 0.0, 0.0)
        n3 = model.add_node(4.0, 0.0, 3.0)
        beam = model.add_element(n1, n2, sec)
        col = model.add_element(n2, n3, sec)
        model.assign_joint_load(n2.id, "DEAD", fz=-10000.0)
        n2.restraints = [True, True, True, False, False, False]

        _run_move(model, [n2.id], 1.0, 0.0, 0.0)
        self.assertAlmostEqual(n2.x, 5.0)
        self.assertAlmostEqual(n2.y, 0.0)
        self.assertAlmostEqual(n2.z, 0.0)
        self.assertAlmostEqual(beam.length(), 5.0)
        self.assertAlmostEqual(col.length(), math.hypot(1.0, 3.0))
        self.assertTrue(any(getattr(l, "node_id", None) == n2.id and l.fz == -10000.0 for l in model.loads))
        self.assertEqual(n2.restraints, [True, True, True, False, False, False])

        ids = collect_move_node_ids(model, elem_ids=[beam.id])
        self.assertEqual(set(ids), {n1.id, n2.id})
        _run_move(model, ids, 0.0, 2.0, 0.0)
        self.assertAlmostEqual(n1.y, 2.0)
        self.assertAlmostEqual(n2.y, 2.0)
        self.assertAlmostEqual(beam.length(), 5.0)

    def test_area_reshape_and_collection(self):
        model, mat, _, area_sec = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(4.0, 0.0, 0.0)
        n3 = model.add_node(4.0, 4.0, 0.0)
        n4 = model.add_node(0.0, 4.0, 0.0)
        ae = model.add_area_element([n1, n2, n3, n4], area_sec)
        slab = model.add_slab([n1, n2, n3, n4], 0.2, mat)

        _run_move(model, [n3.id], 1.0, 1.0, 0.0)
        self.assertAlmostEqual(n3.x, 5.0)
        self.assertAlmostEqual(n3.y, 5.0)
        self.assertIs(ae.nodes[2], n3)
        self.assertIs(slab.nodes[2], n3)

        ids = collect_move_node_ids(model, area_ids=[ae.id])
        self.assertEqual(set(ids), {n1.id, n2.id, n3.id, n4.id})
        _run_move(model, ids, 0.0, 0.0, 2.0)
        for node in ae.nodes:
            self.assertAlmostEqual(node.z, 2.0)

    def test_merge_onto_stationary_node_combines_attributes_and_remaps_all_entities(self):
        model, mat, sec, area_sec = _base_model()
        model.add_load_pattern("LIVE", "LIVE", 0.0)

        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(4.0, 0.0, 0.0)
        n3 = model.add_node(5.0, 0.0, 0.0)
        n4 = model.add_node(5.0, 4.0, 0.0)
        n5 = model.add_node(0.0, 4.0, 0.0)
        n6 = model.add_node(8.0, 0.0, 0.0)

        f1 = model.add_element(n1, n2, sec)
        ae = model.add_area_element([n3, n4, n5], area_sec)
        ae_moving = model.add_area_element([n1, n2, n5], area_sec)
        slab = model.add_slab([n1, n2, n5], 0.2, mat)

        model.links[1] = {"id": 1, "prop_name": "LP1", "nodes": [n2.id], "type": "link_1j"}
        model.links[2] = {"id": 2, "prop_name": "LP1", "nodes": [n2.id, n6.id], "beta": 0.0, "type": "link_2j"}

        csec = CableSection("C1", mat, 0.001)
        model.cable_sections["C1"] = csec
        cable = CableObject(1, n2, n6, csec)
        model.cables[1] = cable

        tsec = TendonSection("T1", mat, 0.001)
        model.tendon_sections["T1"] = tsec
        tendon = TendonObject(1, n1, n2, tsec, host_element_ids=[f1.id])
        model.tendons[1] = tendon

        n2.restraints = [True, False, False, False, False, False]
        n3.restraints = [False, True, False, False, False, False]
        n2.spring_matrix = np.diag([100.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        n3.spring_matrix = np.diag([50.0, 200.0, 0.0, 0.0, 0.0, 0.0])
        model.assign_nodal_mass(n2.id, mx=10.0, mz=5.0)
        model.assign_nodal_mass(n3.id, mx=20.0, my=30.0)
        model.assign_joint_load(n2.id, "DEAD", fx=100.0, fz=-50.0)
        model.assign_joint_load(n3.id, "DEAD", fx=25.0, fz=-10.0)
        model.assign_joint_load(n2.id, "LIVE", fy=40.0)
        model.assign_ground_displacement(n2.id, "DEAD", ux=0.01)
        model.assign_ground_displacement(n3.id, "DEAD", ux=0.01)

        model.add_constraint("D1", "Z")
        n2.diaphragm_name = "D1"
        n3.diaphragm_name = "D1"
        model.constraints["D1"].nodes = [n2, n3, n4]

        summary, plan = _run_move(model, [n2.id], 1.0 + 0.002, 0.0, 0.0)

        self.assertEqual(summary["merged"], 1)
        self.assertEqual(plan.merge_map, {n2.id: n3.id})
        self.assertNotIn(n2.id, model.nodes)
        self.assertIn(n3.id, model.nodes)
        self.assertAlmostEqual(n3.x, 5.0)

        self.assertIs(f1.node_j, n3)
        self.assertEqual(ae_moving.nodes, [n1, n3, n5])
        self.assertEqual(slab.nodes, [n1, n3, n5])
        self.assertEqual(ae.nodes, [n3, n4, n5])
        self.assertEqual(model.links[1]["nodes"], [n3.id])
        self.assertEqual(model.links[2]["nodes"], [n3.id, n6.id])
        self.assertIs(cable.node_i, n3)
        self.assertAlmostEqual(cable.chord_length, 3.0)
        self.assertIs(tendon.node_j, n3)

        self.assertEqual(n3.restraints, [True, True, False, False, False, False])
        self.assertTrue(np.allclose(np.diag(n3.spring_matrix), [150.0, 200.0, 0.0, 0.0, 0.0, 0.0]))
        self.assertEqual(n3.mass, [30.0, 30.0, 5.0, 0.0, 0.0, 0.0])

        dead_nodal = [l for l in model.loads if hasattr(l, "fx") and l.node_id == n3.id and l.pattern_name == "DEAD"]
        live_nodal = [l for l in model.loads if hasattr(l, "fx") and l.node_id == n3.id and l.pattern_name == "LIVE"]
        gds = [l for l in model.loads if hasattr(l, "ux") and l.node_id == n3.id and l.pattern_name == "DEAD"]
        self.assertEqual(len(dead_nodal), 1)
        self.assertAlmostEqual(dead_nodal[0].fx, 125.0)
        self.assertAlmostEqual(dead_nodal[0].fz, -60.0)
        self.assertEqual(len(live_nodal), 1)
        self.assertAlmostEqual(live_nodal[0].fy, 40.0)
        self.assertEqual(len(gds), 1)
        self.assertAlmostEqual(gds[0].ux, 0.01)

        self.assertEqual([n.id for n in model.constraints["D1"].nodes], [n3.id, n4.id])

    def test_conflicting_ground_displacement_blocks_merge(self):
        model, _, _, _ = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(2.0, 0.0, 0.0)
        model.assign_ground_displacement(n1.id, "DEAD", uz=-0.01)
        model.assign_ground_displacement(n2.id, "DEAD", uz=-0.02)

        plan = plan_move_nodes(model, [n1.id], 2.0, 0.0, 0.0)
        self.assertTrue(any("conflicting ground displacements" in b for b in plan.blockers))

    def test_node_id_reference_updates_and_warnings(self):
        model, _, _, _ = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(2.0, 0.0, 0.0)
        n3 = model.add_node(4.0, 0.0, 0.0)

        po = LoadCase("PO", "Nonlinear Static")
        po.disp_control_node_id = n2.id
        model.add_load_case(po)

        staged = LoadCase("STAGED", "Staged Analysis")
        staged.stages = [
            {
                "id": "s1",
                "name": "Stage 1",
                "method": "Linear Static",
                "settings": {},
                "actions": [
                    {"op": "support", "node_ids": [n2.id, n1.id], "restraints": [True] * 6},
                    {"op": "constraint", "name": "D1", "axis": "Z", "node_ids": [n1.id, n2.id, n3.id]},
                    {"op": "load", "id": "L1", "value": {"type": "nodal", "pattern": "DEAD", "node_id": n2.id, "fz": -1000.0}},
                ],
            }
        ]
        model.add_load_case(staged)

        model.virtual_measurements = {
            "vm1": {
                "name": "Drift 1",
                "type": "Translational",
                "factors": {str(n2.id): {"U1": 1.0}, str(n3.id): {"U1": 0.5}, str(n1.id): {"U1": -1.0}},
            }
        }
        model.plot_functions = [
            {"kind": "JointResponseSource", "checked": True, "name": "Tip", "joint_id": n2.id}
        ]

        summary, plan = _run_move(model, [n2.id], 2.0, 0.0, 0.0)
        self.assertGreaterEqual(len(plan.reference_updates), 6)
        self.assertEqual(po.disp_control_node_id, n3.id)
        actions = staged.stages[0]["actions"]
        self.assertEqual(actions[0]["node_ids"], [n3.id, n1.id])
        self.assertEqual(actions[1]["node_ids"], [n1.id, n3.id])
        self.assertEqual(actions[2]["value"]["node_id"], n3.id)

        factors = model.virtual_measurements["vm1"]["factors"]
        self.assertNotIn(str(n2.id), factors)
        self.assertAlmostEqual(factors[str(n3.id)]["U1"], 1.5)
        self.assertEqual(model.plot_functions[0]["joint_id"], n3.id)
        self.assertEqual(len(summary["reference_updates"]), len(plan.reference_updates))

    def test_zero_length_two_joint_link_rules(self):
        model, _, _, _ = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(0.0, 0.0, 0.0)
        n3 = model.add_node(3.0, 0.0, 0.0)
        model.links[1] = {"id": 1, "prop_name": "ISO", "nodes": [n1.id, n2.id], "type": "link_2j"}

        _run_move(model, [n1.id, n2.id], 1.0, 0.0, 0.0, merge=True)
        self.assertIn(n1.id, model.nodes)
        self.assertIn(n2.id, model.nodes)
        self.assertAlmostEqual(n1.x, 1.0)
        self.assertAlmostEqual(n2.x, 1.0)

        n4 = model.add_node(2.0, 0.0, 0.0)
        model.links[2] = {"id": 2, "prop_name": "ISO", "nodes": [n3.id, n4.id], "type": "link_2j"}
        blocked = plan_move_nodes(model, [n3.id], -1.0, 0.0, 0.0, merge_duplicates=True)
        self.assertTrue(any("2-joint Link L2" in b for b in blocked.blockers))

        ok_plan = plan_move_nodes(model, [n4.id], 1.0, 0.0, 0.0, merge_duplicates=False)
        self.assertFalse(ok_plan.blockers)
        apply_move_nodes(model, ok_plan)
        self.assertIn(n3.id, model.nodes)
        self.assertIn(n4.id, model.nodes)
        self.assertAlmostEqual(n3.x, 3.0)
        self.assertAlmostEqual(n4.x, 3.0)

    def test_geometry_and_load_blockers(self):
        model, _, sec, area_sec = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(4.0, 0.0, 0.0)
        n3 = model.add_node(4.0, 4.0, 0.0)
        n4 = model.add_node(0.0, 4.0, 0.0)
        f12 = model.add_element(n1, n2, sec)
        model.add_element(n2, n3, sec)
        model.add_area_element([n1, n2, n3, n4], area_sec)

        p_zero = plan_move_nodes(model, [n1.id], 4.0, 0.0, 0.0)
        self.assertTrue(any("zero-length" in b for b in p_zero.blockers))

        p_dup = plan_move_nodes(model, [n1.id], 4.0, 4.0, 0.0)
        self.assertTrue(any("overlapping frames" in b for b in p_dup.blockers))
        self.assertTrue(any("collapse" in b for b in p_dup.blockers))

        p_collinear = plan_move_nodes(model, [n1.id, n4.id], 4.0, 0.0, 0.0)
        self.assertTrue(any("collapse" in b for b in p_collinear.blockers))

        p_line = plan_move_nodes(model, [n1.id, n4.id], 4.0, 0.5, 0.0, merge_duplicates=False)
        self.assertTrue(any("degenerate (zero area)" in b for b in p_line.blockers))

        f12.end_offset_i = 1.2
        f12.end_offset_j = 1.2
        p_off = plan_move_nodes(model, [n1.id], 2.0, 0.0, 0.0)
        self.assertTrue(any("end offsets" in b for b in p_off.blockers))
        f12.end_offset_i = 0.0
        f12.end_offset_j = 0.0

        model.loads.append(MemberPointLoad(f12.id, "DEAD", -5000.0, 3.0, False, "Global", "Gravity", "Force"))
        p_abs = plan_move_nodes(model, [n2.id], -2.0, 0.0, 0.0)
        self.assertTrue(any("absolute point load" in b for b in p_abs.blockers))
        model.loads[-1].is_relative = True
        model.loads[-1].dist = 0.75
        p_rel = plan_move_nodes(model, [n2.id], -2.0, 0.0, 0.0)
        self.assertFalse(p_rel.blockers)

        model.assign_member_load(
            f12.id, "DEAD", distances=[0.0, 3.5], magnitudes=[1000.0, 1000.0], is_relative=False, mode="replace"
        )
        p_dist = plan_move_nodes(model, [n2.id], -2.0, 0.0, 0.0)
        self.assertTrue(any("absolute distributed load" in b for b in p_dist.blockers))

    def test_duplicate_overlapping_area_blocked(self):
        model, _, _, area_sec = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(2.0, 0.0, 0.0)
        n3 = model.add_node(2.0, 2.0, 0.0)
        n4 = model.add_node(0.0, 2.0, 0.0)
        n5 = model.add_node(4.0, 0.0, 0.0)
        n6 = model.add_node(4.0, 2.0, 0.0)
        model.add_area_element([n1, n2, n3, n4], area_sec)
        model.add_area_element([n5, n6, n3, n2], area_sec)

        plan = plan_move_nodes(model, [n5.id, n6.id], -4.0, 0.0, 0.0)
        self.assertTrue(any("overlapping area" in b for b in plan.blockers))

    def test_staged_constraint_fewer_than_two_nodes_blocked(self):
        model, _, _, _ = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(2.0, 0.0, 0.0)
        staged = LoadCase("S", "Staged Analysis")
        staged.stages = [
            {
                "id": "s1",
                "name": "Stage 1",
                "method": "Linear Static",
                "settings": {},
                "actions": [
                    {"op": "constraint", "name": "D1", "axis": "Z", "node_ids": [n1.id, n2.id]},
                ],
            }
        ]
        model.add_load_case(staged)
        plan = plan_move_nodes(model, [n1.id], 2.0, 0.0, 0.0)
        self.assertTrue(any("fewer than 2 distinct joints" in b for b in plan.blockers))

    def test_diaphragm_conflicts_keep_and_remove(self):
        model, _, _, _ = _base_model()
        n1 = model.add_node(0.0, 0.0, 3.0)
        n2 = model.add_node(4.0, 0.0, 3.0)
        n3 = model.add_node(4.0, 4.0, 6.0)
        model.add_constraint("D1", "Z")
        model.add_constraint("D2", "Z")
        n1.diaphragm_name = "D1"
        n2.diaphragm_name = "D1"
        n3.diaphragm_name = "D2"
        model.constraints["D1"].nodes = [n1, n2]
        model.constraints["D2"].nodes = [n3]

        plan_all = plan_move_nodes(model, [n1.id, n2.id], 0.0, 0.0, 1.0)
        self.assertFalse(plan_all.diaphragm_conflicts)

        plan_partial = plan_move_nodes(model, [n1.id], 0.0, 0.0, 1.0)
        self.assertEqual(len(plan_partial.diaphragm_conflicts), 1)
        self.assertEqual(plan_partial.diaphragm_conflicts[0]["kind"], "out_of_plane")

        apply_move_nodes(model, plan_partial, diaphragm_policy="keep")
        self.assertEqual(n1.diaphragm_name, "D1")

        plan_merge = plan_move_nodes(model, [n1.id], 4.0, 4.0, 2.0)
        self.assertTrue(any(c["kind"] == "merge_mismatch" for c in plan_merge.diaphragm_conflicts))
        apply_move_nodes(model, plan_merge, diaphragm_policy="remove")
        self.assertIsNone(n3.diaphragm_name)
        self.assertTrue(all((item.id if hasattr(item, "id") else item) != n3.id for item in model.constraints["D2"].nodes))

    def test_diaphragm_merge_keep_excludes_master_from_slave_constraint(self):
        model, _, _, _ = _base_model()
        n1 = model.add_node(0.0, 0.0, 3.0)
        n2 = model.add_node(4.0, 0.0, 3.0)
        n3 = model.add_node(4.0, 4.0, 6.0)
        model.add_constraint("D1", "Z")
        model.add_constraint("D2", "Z")
        n1.diaphragm_name = "D1"
        n2.diaphragm_name = "D1"
        n3.diaphragm_name = "D2"
        model.constraints["D1"].nodes = [n1, n2]
        model.constraints["D2"].nodes = [n3]

        plan = plan_move_nodes(model, [n1.id], 4.0, 4.0, 3.0)
        self.assertTrue(any(c["kind"] == "merge_mismatch" for c in plan.diaphragm_conflicts))
        apply_move_nodes(model, plan, diaphragm_policy="keep")
        self.assertEqual(n3.diaphragm_name, "D2")
        self.assertEqual([n.id for n in model.constraints["D2"].nodes], [n3.id])
        self.assertEqual([n.id for n in model.constraints["D1"].nodes], [n2.id])

    def test_atomic_undo_redo_with_cmd_move_nodes(self):
        model, _, sec, area_sec = _base_model()
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(2.0, 0.0, 0.0)
        n3 = model.add_node(4.0, 0.0, 0.0)
        n4 = model.add_node(4.0, 3.0, 0.0)
        f1 = model.add_element(n1, n2, sec)
        ae = model.add_area_element([n1, n2, n4], area_sec)
        model.has_results = True
        model.results = {"DEAD": {}}

        invalidated = {"vbo": 0, "cli": 0}
        canvas_stub = SimpleNamespace(invalidate_area_vbo=lambda: invalidated.__setitem__("vbo", invalidated["vbo"] + 1))
        win_stub = SimpleNamespace(
            model=model,
            canvas=canvas_stub,
            selected_node_ids=[n2.id],
            _loads_only_refresh=False,
            _supports_only_refresh=False,
            _on_cli_inputs_changed=lambda: invalidated.__setitem__("cli", invalidated["cli"] + 1),
        )

        plan = plan_move_nodes(model, [n2.id], 2.0, 0.0, 0.0)
        before = ModelState.capture(model)
        candidate, origins = clone_model(model)
        apply_move_nodes(candidate, plan)
        after = ModelState.capture(candidate, origins)

        stack = QUndoStack()
        cmd = CmdMoveNodes(model, win_stub, before, after, [n2.id], [n3.id])
        stack.push(cmd)

        self.assertIsNone(cmd.error)
        self.assertNotIn(n2.id, model.nodes)
        self.assertIs(f1.node_j, n3)
        self.assertIs(ae.nodes[1], n3)
        self.assertEqual(win_stub.selected_node_ids, [n3.id])
        self.assertFalse(model.has_results)
        self.assertGreaterEqual(invalidated["vbo"], 1)
        self.assertGreaterEqual(invalidated["cli"], 1)

        stack.undo()
        self.assertIn(n2.id, model.nodes)
        self.assertIs(model.nodes[n2.id], n2)
        self.assertAlmostEqual(n2.x, 2.0)
        self.assertIs(f1.node_j, n2)
        self.assertIs(ae.nodes[1], n2)
        self.assertEqual(win_stub.selected_node_ids, [n2.id])

        stack.redo()
        self.assertNotIn(n2.id, model.nodes)
        self.assertIs(f1.node_j, n3)
        self.assertIs(ae.nodes[1], n3)
        self.assertEqual(win_stub.selected_node_ids, [n3.id])

    def test_move_and_replicate_dialog_unit_boxes(self):
        for unit in LENGTH_SCALES:
            unit_registry.set_unit_system("kN, mm, C")
            move_dlg = MoveDialog()
            rep_dlg = ReplicateDialog()
            try:
                self.assertEqual(move_dlg.selected_unit(), "mm")
                self.assertEqual(rep_dlg.selected_unit(), "mm")

                move_dlg.combo_unit.setCurrentText(unit)
                rep_dlg.combo_unit.setCurrentText(unit)

                move_dlg.set_increments(1.5, -2.0, 0.0)
                rep_dlg.set_increments(1.5, -2.0, 0.0)
                self.assertAlmostEqual(float(move_dlg.input_dx.text()), 1.5 * LENGTH_SCALES[unit], places=4)
                self.assertAlmostEqual(float(rep_dlg.input_dx.text()), 1.5 * LENGTH_SCALES[unit], places=4)

                self.assertTrue(move_dlg._parse_inputs())
                self.assertTrue(rep_dlg._parse_inputs())
                self.assertAlmostEqual(move_dlg.dx, 1.5, places=4)
                self.assertAlmostEqual(move_dlg.dy, -2.0, places=4)
                self.assertAlmostEqual(move_dlg.dz, 0.0, places=6)
                self.assertAlmostEqual(rep_dlg.dx, 1.5, places=4)
                self.assertAlmostEqual(rep_dlg.dy, -2.0, places=4)
                self.assertAlmostEqual(rep_dlg.dz, 0.0, places=6)

                unit_registry.set_unit_system("kip, ft, F")
                move_dlg.sync_default_unit()
                rep_dlg.sync_default_unit()
                self.assertEqual(move_dlg.selected_unit(), "ft")
                self.assertEqual(rep_dlg.selected_unit(), "ft")
                tol_ft = f"{DEFAULT_MERGE_TOLERANCE * LENGTH_SCALES['ft']:.4f}"[:5]
                self.assertIn(tol_ft, move_dlg.chk_merge.text())
            finally:
                move_dlg.close()
                rep_dlg.close()


if __name__ == "__main__":
    unittest.main()
