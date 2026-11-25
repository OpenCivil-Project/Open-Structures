"""Independent geometry/integration/load cases for safeguarded fiber strips.

These synthetic cases reuse fixed Gill No.3 material/rebar inputs; modified
geometry, axial ratios and loading are numerical regressions, not additional
experimental calibrations. All solver output stays in memory or temp files.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import math
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np

from tests.test_opensees_uniaxial import SPACE, XZ, YZ, gill_no3_model
from core.opensees_port.os_fiber_mesh import resolve_mesh_policy
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder


PLANAR_CASES = (
    {"name": "XZ_ratio8_low_axial", "plane": "XZ", "ratio": 8, "axial_ratio": .1},
    {"name": "YZ_ratio16_high_axial", "plane": "YZ", "ratio": 16, "axial_ratio": .42},
    {"name": "XZ_rotated_nonsquare", "plane": "XZ", "beta": 90., "b": .4, "h": .6, "axial_ratio": .2},
    {"name": "YZ_nonsquare_lobatto", "plane": "YZ", "b": .4, "h": .6, "integration": "Lobatto", "axial_ratio": .2},
    {"name": "XZ_ratio32_lobatto", "plane": "XZ", "ratio": 32, "integration": "Lobatto", "axial_ratio": .2},
    {"name": "YZ_rotated_ratio32", "plane": "YZ", "beta": 90., "ratio": 32, "axial_ratio": .2},
)


def fixture(config):
    plane = config.get("plane", "XZ")
    dofs = SPACE if plane == "3D" else YZ if plane == "YZ" else XZ
    data = gill_no3_model(dofs, ratio=config.get("ratio", 16),
                         targets=config.get("targets", (.0015, -.0015, .004, -.004, .004, -.004, 0.)))
    data["info"]["name"] = config.get("name", "Extended numerical strip regression")
    section = data["sections"][0]
    b, h = config.get("b", .55), config.get("h", .55)
    section.update(b=b, h=h)
    # The mesh check concerns flexural fibers, but consistent elastic shear
    # and torsion properties avoid accidental stale fixture stiffness.
    minor, major = min(b, h), max(b, h)
    section["properties"].update(A=b*h, I22=b*h**3/12, I33=h*b**3/12,
                                  J=major*minor**3*(1/3 - .21*minor/major*(1-minor**4/(12*major**4))),
                                  As2=5*b*h/6, As3=5*b*h/6)
    axial = config.get("axial_ratio", .42) * b*h * data["materials"][0]["fy"]
    data["loads"][0]["fz"] = -axial
    data["elements"][0]["beta"] = config.get("beta", 0.)
    for case in data["load_cases"]:
        case["opensees"].update(integration=config.get("integration", "HingeRadau"),
                                bar_slip=config.get("bar_slip", False),
                                step_size=.0001, load_steps=20)
    data["load_cases"][-1]["nl_params"]["disp_control_dof"] = "U2" if plane == "YZ" else "U1"
    if plane == "3D":
        data["loads"][0]["fy"] = 1.
    if config.get("two_columns"):
        # Two columns share one section name but need orthogonal section meshes.
        data["nodes"] += [
            {"id": 3, "x": 2., "y": 0., "z": 0., "restraints": [True]*6},
            {"id": 4, "x": 2., "y": 0., "z": 1.2, "restraints": [False]*6},
        ]
        second = copy.deepcopy(data["elements"][0])
        second.update(id=2, n1_id=3, n2_id=4, beta=90.)
        data["elements"].append(second)
        data["loads"].append({"type": "nodal", "pattern": "Axial", "node_id": 4, "fz": -axial})
        data["constraints"] = [{"name": "Rigid top", "axis": "Y"}]
        data["nodes"][1]["diaphragm"] = data["nodes"][3]["diaphragm"] = "Rigid top"
    return data


def run_case(config, mode="uniaxial", *, save_states=False):
    from core.opensees_port.OS_OP import OpenCivilToOpenSees
    data = fixture(config)
    for case in data["load_cases"]:
        case["opensees"].update(fiber_mesh_mode=mode,
                               strip_bending_depth=config.get("depth", "local3"))
    before = copy.deepcopy(data)
    converter = OpenCivilToOpenSees(data)
    settings = data["load_cases"][-1]["opensees"]
    messages = []
    start = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):
        converter.enable_nonlinear(
            "Corotational", settings["fiber_size_ratio"], 5,
            hinge="lobatto" if settings["integration"] == "Lobatto" else "radau",
            hinge_lp=None if settings["integration"] == "Lobatto" else .2,
            bar_slip=settings["bar_slip"], fiber_mesh_mode=mode,
            strip_bending_depth=config.get("depth", "local3"))
        converter.build_model()
        built_at = time.perf_counter()
        info = converter.run_nonlinear_static_chain(
            ["Axial", "Cyclic"], lambda message, percent: messages.append(message),
            want_states=save_states, max_states=60 if save_states else 0)
    elapsed = time.perf_counter()-start
    if data != before:
        raise AssertionError("Solver fixture input changed")
    if info["failed"] is not None:
        raise AssertionError(f"{config['name']} failed: {info['failed']}")
    if not info.get("history"):
        raise AssertionError("Missing cyclic control history")
    dof = 1 if config.get("plane") == "YZ" else 0
    return {"u": np.asarray(info["history"]["u"]),
            "V": -np.asarray(info["history"]["base"])[:, dof],
            "info": info, "converter": converter, "messages": messages,
            "wall_s": elapsed, "build_s": built_at-start,
            "run_s": elapsed-(built_at-start),
            "analyze_s": converter._perf["analyze_s"],
            "capture_s": converter._perf["capture_s"],
            "analyze_calls": converter._perf["analyze_n"],
            "failed_analyze_calls": converter._perf["fail_n"],
            "capture_calls": converter._perf["capture_n"],
            "fiber_counts": {str(tag): info["mesh"]["fiber_count"]
                             for tag, info in converter._nl_builder._element_sections.items()}}


def curve_metrics(grid, strips):
    for result in (grid, strips):
        if not np.all(np.isfinite(result["u"])) or not np.all(np.isfinite(result["V"])):
            raise AssertionError("Nonfinite control history")
        if abs(result["u"][-1]) > 1e-10:
            raise AssertionError("Last cyclic target was not reached")
    # Path distance aligns the same prescribed reversal branches even when
    # convergence cutbacks introduce different accepted increment counts.
    paths = [np.r_[0., np.cumsum(abs(np.diff(result["u"])))] for result in (grid, strips)]
    if abs(paths[0][-1] - paths[1][-1]) > 1e-9:
        raise AssertionError("Displacement protocols do not match")
    comparable = np.interp(paths[0], paths[1], strips["V"])
    peak = max(float(np.max(abs(grid["V"]))), 1.)
    normalized_error = float(np.max(abs(comparable-grid["V"]))/peak)
    # Normalize signed loop-work disagreement by positive absolute work to
    # avoid a fragile relative comparison for almost-elastic closed loops.
    work = [float(np.trapz(result["V"], result["u"])) for result in (grid, strips)]
    absolute_work = float(np.sum(abs(np.diff(grid["u"]))*abs((grid["V"][:-1]+grid["V"][1:])/2)))
    return {"normalized_max_base_shear_error": normalized_error,
            "normalized_cycle_work_error": abs(work[1]-work[0])/max(absolute_work, 1.),
            "grid_peak_base_shear_N": peak,
            "grid_steps": len(grid["u"]), "strip_steps": len(strips["u"]),
            "grid_fiber_counts": grid["fiber_counts"], "strip_fiber_counts": strips["fiber_counts"]}


def verify_pair(config, *, save_states=False):
    grid, strips = run_case(config, "grid", save_states=save_states), run_case(config, "uniaxial", save_states=save_states)
    metrics = curve_metrics(grid, strips)
    if metrics["normalized_max_base_shear_error"] > .001:
        raise AssertionError(f"{config['name']}: base-shear error exceeds 0.1%: {metrics}")
    if metrics["normalized_cycle_work_error"] > .001:
        raise AssertionError(f"{config['name']}: cycle-work error exceeds 0.1%: {metrics}")
    for result in (grid, strips):
        if result["info"].get("relaxed_steps"):
            raise AssertionError("Relaxed convergence tolerance was used")
    for built in strips["converter"]._nl_builder._element_sections.values():
        if built["mesh"]["policy"]["transverse_count"] != 1:
            raise AssertionError("Planar fixture did not resolve to one-fiber strips")
    return metrics, grid, strips


class ExtendedUniaxialTests(unittest.TestCase):
    def test_planar_geometry_quadrature_and_axial_load_matrix(self):
        for config in PLANAR_CASES:
            with self.subTest(case=config["name"]):
                metrics, _, _ = verify_pair(config)
                self.assertLessEqual(metrics["normalized_max_base_shear_error"], .001)
                self.assertLessEqual(metrics["normalized_cycle_work_error"], .001)

    def test_shared_section_in_two_columns_uses_distinct_orientation_meshes(self):
        config = {"name": "XZ_two_columns_shared_section", "plane": "XZ", "b": .4, "h": .6,
                  "axial_ratio": .2, "two_columns": True}
        _, _, strips = verify_pair(config)
        built = strips["converter"]._nl_builder._element_sections
        self.assertEqual(len(built), 2)
        self.assertNotEqual(built[1]["fiber_tag"], built[2]["fiber_tag"])
        self.assertEqual({item["mesh"]["policy"]["bending_depth"] for item in built.values()}, {"local2", "local3"})

    def test_actual_planar_bar_slip_member_matches_grid_and_locks_auxiliary_dofs(self):
        from core.opensees_port.OS_OP import ops
        config = {"name": "XZ_bar_slip", "plane": "XZ", "axial_ratio": .1, "bar_slip": True,
                  "targets": (.0005, -.0005, .002, -.002, 0.)}
        _, _, strips = verify_pair(config)
        converter = strips["converter"]
        self.assertTrue(converter.slip_elements)
        for record in converter.spring_nodes:
            for node in (record["slip"], record["shear"]):
                if node is not None:
                    for dof in (2, 4, 6):
                        self.assertAlmostEqual(float(ops.nodeDisp(node, dof)), 0., places=14)

    def test_spatial_both_depth_choices_retain_nonzero_weak_axis_inertia(self):
        for depth in ("local2", "local3"):
            with self.subTest(depth=depth):
                result = run_case({"name": f"3D_{depth}", "plane": "3D", "depth": depth,
                                   "b": .4, "h": .6, "axial_ratio": .2})
                self.assertTrue(np.all(np.isfinite(result["V"])))
                self.assertTrue(any("3D" in message for message in result["converter"]._nl_builder.warnings))
                for built in result["converter"]._nl_builder._element_sections.values():
                    mesh = built["mesh"]
                    core = mesh["patches"][0]
                    axis = mesh["policy"]["transverse_axis"]
                    self.assertEqual(core["nz" if axis == "local2" else "ny"], 2)
                    fibers = result["converter"]._nl_builder.fiber_cells_for_built(built)[:core["ny"]*core["nz"]]
                    coordinate = "z" if axis == "local2" else "y"
                    inertia = sum(f["area"]*f[coordinate]**2 for f in fibers)
                    y0,z0,y1,z1=core["geom"]
                    exact = ((y1-y0)*(z1-z0)**3/12 if coordinate == "z" else
                             (z1-z0)*(y1-y0)**3/12)
                    self.assertAlmostEqual(inertia/exact, .75, places=12)

    def test_degenerate_nonorthogonal_and_out_of_plane_axes_cannot_authorize_one_strip(self):
        for axes in (((0.,0.,0.), (0.,-1.,0.), (1.,0.,0.)),
                     ((0.,0.,1.), (0.,-1.,0.), (0.,-1.,0.)),
                     ((0.,1.,0.), (0.,0.,1.), (1.,0.,0.)),
                     ((float("nan"),0.,1.), (0.,-1.,0.), (1.,0.,0.))):
            with self.subTest(axes=axes):
                self.assertEqual(resolve_mesh_policy(XZ, axes)["mode"], "grid")

    def test_coarse_spatial_core_and_whole_beam_retain_both_principal_inertias(self):
        for design in ("column", "beam"):
            for depth in ("local2", "local3"):
                with self.subTest(design=design, depth=depth):
                    data = fixture({"name": "Coarse slender rectangle", "plane": "3D",
                                    "b": .15, "h": .7, "ratio": 1})
                    if design == "beam":
                        data["sections"][0]["reinforcement"].update(
                            design_type="beam", cover_top=.04, cover_bottom=.04, cover_side=.02,
                            top_bar_count=3, bottom_bar_count=3, top_bar_size="D24", bottom_bar_size="D24")
                    builder = NonlinearSectionBuilder(data, fiber_size_ratio=1,
                        fiber_mesh_mode="uniaxial", strip_bending_depth=depth)
                    plan = builder.plan_section("Gill")
                    mesh = builder.mesh_summary(plan)
                    centered = mesh["patches"][0]
                    self.assertGreaterEqual(centered["ny"], 2)
                    self.assertGreaterEqual(centered["nz"], 2)
                    cells = builder.fiber_cells_for_built({"mesh": mesh})[:centered["ny"]*centered["nz"]]
                    for coordinate in ("y", "z"):
                        self.assertGreater(sum(cell["area"]*cell[coordinate]**2 for cell in cells), 0.)

    def test_public_nonlinear_runner_emits_saved_uniaxial_geometry_and_guard_log(self):
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        data = fixture({"name": "Public 3D strip runner", "plane": "3D", "axial_ratio": .1,
                        "targets": (.0005, -.0005, 0.)})
        for case in data["load_cases"]:
            case["opensees"].update(fiber_mesh_mode="uniaxial", strip_bending_depth="local2")
            case["nl_params"].update(results_saved="Final State Only")
        messages = []
        with tempfile.TemporaryDirectory() as directory:
            target = str(Path(directory) / "strip_results.json")
            with contextlib.redirect_stdout(io.StringIO()):
                success = run_opensees_nonlinear_static(data, target, "Cyclic",
                    lambda message, percent: messages.append(message))
            self.assertTrue(success)
            report = json.loads(Path(target).read_text())
        self.assertFalse(report["info"]["failed_steps"])
        self.assertTrue(any("3D DOFs are active" in message for message in messages))
        sections = report["info"]["opensees_hinge_sections"]
        self.assertTrue(sections)
        for section in sections.values():
            self.assertEqual(section["fiber_mesh"]["policy"]["bending_depth"], "local2")
            self.assertEqual(len(section["fibers"]), section["fiber_mesh"]["fiber_count"])


if __name__ == "__main__":
    unittest.main()
