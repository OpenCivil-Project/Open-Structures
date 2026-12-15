"""Canvas planning must describe the emitted section without touching its domain."""
from __future__ import annotations

import copy
from types import SimpleNamespace
import unittest

import numpy as np

from app.graphic.opensees_section_plan import (
    build_section_overlay, integration_stations, section_model_snapshot,
)
from tests.test_opensees_uniaxial import SPACE, XZ, YZ, gill_no3_model


def display_model(dofs=XZ, *, integration="HingeRadau", beta=0.):
    raw = gill_no3_model(dofs)
    raw["elements"][0]["beta"] = beta
    for case in raw["load_cases"]:
        case["opensees"].update(fiber_mesh_mode="uniaxial", integration=integration,
                                 hinge_length=.08, bar_slip=False)
    return raw


class SectionPlanGeometryTests(unittest.TestCase):
    def test_quadrature_matches_live_opensees_points_and_weights(self):
        import openseespy.opensees as ops
        self.addCleanup(ops.wipe)
        ops.wipe()
        ops.model("basic", "-ndm", 3, "-ndf", 6)
        ops.node(1, 0., 0., 0.)
        ops.node(2, 0., 0., 4.)
        ops.geomTransf("Linear", 1, 1., 0., 0.)
        ops.section("Elastic", 1, 30e9, .09, .002, .001, 12e9, .001)
        cases = [("HingeRadau", 6, .2, .3), ("HingeRadau", 6, .7, .2)]
        cases += [("Lobatto", n, None, None) for n in range(2, 11)]
        for tag, (kind, n, li, lj) in enumerate(cases, 1):
            with self.subTest(kind=kind, n=n, li=li, lj=lj):
                if kind == "HingeRadau":
                    ops.beamIntegration(kind, tag, 1, li, 1, lj, 1)
                else:
                    ops.beamIntegration(kind, tag, 1, n)
                ops.element("forceBeamColumn", tag, 1, 2, 1, tag)
                planned = integration_stations(4., kind, n, li, lj)
                np.testing.assert_allclose(
                    [p["distance"] for p in planned],
                    ops.eleResponse(tag, "integrationPoints"), atol=5e-15, rtol=0.)
                np.testing.assert_allclose(
                    [p["weight"] for p in planned],
                    ops.eleResponse(tag, "integrationWeights"), atol=8e-15, rtol=0.)
                self.assertAlmostEqual(sum(p["weight"] for p in planned), 4.)

    def test_planar_and_spatial_axes_resolve_beta_without_changing_convention(self):
        for dofs, beta, expected_depth, expected_strip, count in (
            (XZ, 0., (1., 0., 0.), (0., -1., 0.), 1),
            (YZ, 0., (0., -1., 0.), (1., 0., 0.), 1),
            (XZ, 90., (1., 0., 0.), (0., 1., 0.), 1),
            (SPACE, 0., (1., 0., 0.), (0., -1., 0.), 2),
        ):
            with self.subTest(dofs=dofs, beta=beta):
                plan = build_section_overlay(display_model(dofs, beta=beta), "Cyclic")
                self.assertEqual(plan["messages"], [])
                frame = plan["frames"][0]
                np.testing.assert_allclose(frame["axes"][0], (0., 0., 1.), atol=1e-15)
                np.testing.assert_allclose(frame["depth_vector"], expected_depth, atol=1e-15)
                np.testing.assert_allclose(frame["strip_vector"], expected_strip, atol=1e-15)
                self.assertEqual(frame["preview"]["fiber_mesh"]["policy"]["transverse_count"], count)
                self.assertIn("Longitudinal fibers: global +Z", frame["labels"])
                self.assertIn("Control displacement U1: global +X", frame["labels"])

    def test_offsets_and_load_splits_match_the_actual_converter_geometry(self):
        import openseespy.opensees as ops
        from core.opensees_port.OS_OP import OpenCivilToOpenSees
        self.addCleanup(ops.wipe)
        raw = display_model(integration="Lobatto")
        raw["elements"][0].update(off_i=[.1, .0, .2], off_j=[.1, .0, .2],
                                   end_off_i=.1, end_off_j=.2, rz_factor=.5)
        raw["loads"].append({"type": "member_point", "pattern": "Axial", "element_id": 1,
                             "force": 100., "dist": .5, "is_rel": True,
                             "coord": "Global", "dir": "X", "l_type": "Force"})
        before = copy.deepcopy(raw)
        converter = OpenCivilToOpenSees(raw)
        converter.enable_nonlinear("Corotational", 16, 5, hinge="lobatto",
                                   bar_slip=False, fiber_mesh_mode="uniaxial")
        converter.build_model()
        frame = build_section_overlay(raw, "Cyclic")["frames"][0]
        geometry = converter._element_geometry(1)
        np.testing.assert_allclose(frame["axes"], geometry["axes"], atol=1e-15)
        np.testing.assert_allclose(frame["origin"], (.1, 0., .25), atol=1e-15)
        np.testing.assert_allclose(frame["end"], (.1, 0., 1.3), atol=1e-15)
        self.assertAlmostEqual(frame["length"], geometry["L_clear"])
        tags = converter.split_info[1]["ele_tags"]
        self.assertEqual(len(frame["segments"]), len(tags))
        for index, tag in enumerate(tags):
            live_nodes = [ops.nodeCoord(n) for n in ops.eleNodes(tag)]
            np.testing.assert_allclose(frame["segments"][index]["origin"], live_nodes[0])
            np.testing.assert_allclose(frame["segments"][index]["end"], live_nodes[1])
            planned = [s for s in frame["stations"] if s["segment_index"] == index]
            direction = np.asarray(geometry["axes"][0])
            planned_distances = [np.dot(np.asarray(s["origin"])-live_nodes[0], direction)
                                 for s in planned]
            np.testing.assert_allclose(planned_distances,
                                       ops.eleResponse(tag, "integrationPoints"), atol=1e-14)
        self.assertEqual(raw, before)

    def test_preview_does_not_change_inputs_or_existing_opensees_domain(self):
        import openseespy.opensees as ops
        self.addCleanup(ops.wipe)
        ops.wipe()
        ops.model("basic", "-ndm", 3, "-ndf", 6)
        ops.node(8765, 2., 3., 4.)
        raw = display_model()
        before = copy.deepcopy(raw)
        planned = build_section_overlay(raw, "Cyclic")
        self.assertTrue(planned["frames"][0]["detailed"])
        self.assertEqual(ops.getNodeTags(), [8765])
        np.testing.assert_array_equal(ops.nodeCoord(8765), [2., 3., 4.])
        self.assertEqual(raw, before)

    def test_radau_overlap_and_valid_stations_on_trapezoid_splits(self):
        import openseespy.opensees as ops
        from core.opensees_port.OS_OP import OpenCivilToOpenSees
        from core.opensees_port.os_integration import MechanismError
        self.addCleanup(ops.wipe)
        for relative in (True, False):
            with self.subTest(relative=relative):
                raw = display_model()
                raw["elements"][0].update(end_off_i=.1, end_off_j=.2, rz_factor=.5)
                raw["load_cases"][1]["opensees"].update(hinge_length=0., bar_slip=False)
                raw["loads"].append({"type": "member_dist", "pattern": "Axial", "element_id": 1,
                                     "distances": [0., 1. if relative else 1.2],
                                     "magnitudes": [1., 3.], "is_relative": relative,
                                     "wx": 0., "wy": 0., "wz": 0., "coord": "Global",
                                     "dir": "X", "l_type": "Force"})
                converter = OpenCivilToOpenSees(raw)
                converter.enable_nonlinear("Corotational", 16, 5, hinge="radau", hinge_lp=None,
                                           bar_slip=False, fiber_mesh_mode="uniaxial")
                with self.assertRaises(MechanismError) as rejected:
                    converter.build_model()
                invalid = build_section_overlay(raw, "Cyclic")["frames"][0]
                self.assertEqual(rejected.exception.record["reason"], invalid["integration_error"]["reason"])
                self.assertTrue(invalid["detailed"])
                self.assertFalse(invalid["stations"] or invalid["hinge_regions"])

                # Synthetic quadrature check: 8 * .003 m fits even in this
                # fixture's shortest .05 m segment. No specimen Lp is inferred.
                raw["load_cases"][1]["opensees"]["hinge_length"] = .003
                converter = OpenCivilToOpenSees(raw)
                converter.enable_nonlinear("Corotational", 16, 5, hinge="radau", hinge_lp=.003,
                                           bar_slip=False, fiber_mesh_mode="uniaxial")
                converter.build_model()
                frame = build_section_overlay(raw, "Cyclic")["frames"][0]
                tags = converter.split_info[1]["ele_tags"]
                self.assertEqual(len(tags), 8)
                self.assertEqual(len(frame["segments"]), 8)
                for index, tag in enumerate(tags):
                    start = np.asarray(ops.nodeCoord(ops.eleNodes(tag)[0]))
                    samples = [s for s in frame["stations"] if s["segment_index"] == index]
                    distances = [np.dot(np.asarray(s["origin"])-start, frame["axes"][0])
                                 for s in samples]
                    np.testing.assert_allclose(distances, ops.eleResponse(tag, "integrationPoints"),
                                               atol=1e-14)
                    np.testing.assert_allclose([s["weight"] for s in samples],
                                               ops.eleResponse(tag, "integrationWeights"), atol=1e-14)
                    self.assertAlmostEqual(frame["hinge_regions"][2*index]["length"],
                                           converter._nl_builder.hinge_lengths[tag][0])

    def test_multi_frame_selection_only_previews_the_focused_frame(self):
        raw = display_model()
        for eid, beta in ((2, 90.), (3, 45.)):
            frame = copy.deepcopy(raw["elements"][0])
            frame.update(id=eid, beta=beta)
            raw["elements"].append(frame)
        plan = build_section_overlay(raw, "Cyclic", [2])
        self.assertEqual([f["element_id"] for f in plan["frames"] if f["detailed"]], [2])
        self.assertEqual(len(plan["frames"]), 3)
        for frame in plan["frames"]:
            self.assertEqual(len(frame["stations"]), 6)
        self.assertEqual(plan["frames"][2]["depth_vector"], None)
        self.assertIn("Fiber section applies throughout each displayed member", plan["legend"])
        self.assertTrue(any("do not indicate yielded length" in text for text in plan["legend"]))

    def test_nonlinear_history_uses_its_mesh_and_gravity_chain_without_static_control(self):
        raw = display_model()
        gravity, preload = raw["load_cases"]
        preload["loads"] = [["Preload", 1.]]
        shake = dict(name="Shake", type="Time History", time_history={"subtype": "Nonlinear"},
                     nl_params={**preload["nl_params"], "continue_from_case": preload["name"]},
                     opensees={"integration": "Lobatto", "n_int_pts": 3, "fiber_mesh_mode": "grid"})
        elastic = dict(shake, name="Elastic", th_subtype="Linear")
        raw["load_cases"] += [shake, elastic]
        for pattern, distance in ((gravity["name"], .25), ("Preload", .5), ("Unrelated", .75)):
            raw["loads"].append(dict(type="member_point", pattern=pattern, element_id=1, dist=distance))

        plan = build_section_overlay(raw, "Shake")
        self.assertEqual(plan["messages"], [])
        frame, = plan["frames"]
        self.assertEqual(frame["preview"]["fiber_mesh"]["policy"]["mode"], "grid")
        np.testing.assert_allclose([s["length"] for s in frame["segments"]], [.3, .3, .6])
        self.assertEqual([s["family"] for s in frame["stations"]], ["Lobatto"] * 9)
        self.assertIsNone(frame["control_vector"])
        self.assertIsNone(frame["control_origin"])
        self.assertFalse(any("Control displacement" in s for s in frame["labels"]))
        self.assertEqual(build_section_overlay(raw, "Elastic")["frames"], [])

    def test_snapshot_preserves_live_offsets_restraints_and_case_selection(self):
        raw = display_model()
        ni = SimpleNamespace(id=1, x=0., y=0., z=0., restraints=[True]*6)
        nj = SimpleNamespace(id=2, x=0., y=0., z=1.2, restraints=[False]*6)
        frame = SimpleNamespace(id=1, node_i=ni, node_j=nj, section=SimpleNamespace(name="Gill"),
                                beta_angle=25., joint_offset_i=(.1, 0., .2), joint_offset_j=(0., 0., 0.),
                                end_offset_i=.1, end_offset_j=.2, rigid_zone_factor=.5)
        case = SimpleNamespace(name="Cyclic", case_type="Nonlinear Static",
                               opensees=raw["load_cases"][1]["opensees"],
                               load_application="Displacement Control", disp_control_dof="U2",
                               disp_control_node_id=2)
        model = SimpleNamespace(materials={m["name"]: m for m in raw["materials"]},
                                sections={"Gill": raw["sections"][0]}, nodes={1: ni, 2: nj},
                                elements={1: frame}, load_cases={"Cyclic": case}, loads=[],
                                rebar_sizes=raw["rebar_sizes"], active_dofs=SPACE)
        model.load_cases["Shake"] = SimpleNamespace(name="Shake", case_type="Time History",
                                                    th_subtype="Nonlinear", continue_from_case="Cyclic")
        model.load_cases["Elastic"] = SimpleNamespace(name="Elastic", case_type="Time History",
                                                      th_subtype="Linear")
        snapshot = section_model_snapshot(model)
        self.assertEqual(snapshot["elements"][0]["end_off_i"], .1)
        self.assertEqual(snapshot["elements"][0]["end_off_j"], .2)
        self.assertEqual(snapshot["elements"][0]["rz_factor"], .5)
        self.assertEqual(snapshot["nodes"][0]["restraints"], [True]*6)
        self.assertEqual(snapshot["load_cases"][0]["nl_params"]["disp_control_dof"], "U2")
        self.assertEqual([c["th_subtype"] for c in snapshot["load_cases"] if c["type"] == "Time History"],
                         ["Nonlinear", "Linear"])
        self.assertEqual(snapshot["load_cases"][1]["continue_from_case"], "Cyclic")
        self.assertTrue(build_section_overlay(model, "Shake")["frames"][0]["detailed"])
        self.assertEqual(build_section_overlay(model, "Elastic")["frames"], [])
        snapshot["materials"][0]["fy"] = -1
        self.assertGreater(model.materials["Concrete"]["fy"], 0)

    def test_stale_case_and_unsupported_frames_have_explicit_empty_states(self):
        raw = display_model()
        self.assertEqual(build_section_overlay(raw, "Missing")["frames"], [])
        raw["sections"][0].pop("reinforcement")
        plan = build_section_overlay(raw, "Cyclic")
        self.assertEqual(plan["frames"], [])
        self.assertTrue(any("No supported" in text for text in plan["messages"]))


if __name__ == "__main__":
    unittest.main()
