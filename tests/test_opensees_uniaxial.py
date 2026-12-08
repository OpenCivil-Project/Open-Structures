"""Safeguarded rectangular strips and a fixed Gill No. 3 cyclic regression.

Gill, Park and Priestley (1979), Canterbury Report 79-1: 550 mm square,
12 D24 bars, D10 interlocking ties at 75 mm, fc=21.4 MPa and N=2719 kN.
The test uses the reported 1.2 m inflection length as an equivalent cantilever
for the double-ended specimen. It checks mesh equivalence, not calibration
against the measured double-ended experimental hysteresis. Source properties
are fixed here; no campaign models/results are read, edited or regenerated.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "core/solver/linear_static"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from core.properties import NonlinearMaterialData, ReinforcementData


XZ = [True, False, True, False, True, False]
YZ = [False, True, True, True, False, False]
SPACE = [True] * 6
VERTICAL_AXES = ((0., 0., 1.), (0., -1., 0.), (1., 0., 0.))
ROTATED_AXES = ((0., 0., 1.), (1., 0., 0.), (0., 1., 0.))


class RecordingOps:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, args))
        return record


def gill_no3_model(active_dofs=SPACE, *, ratio=16, targets=None):
    """Self-contained source-property fixture with a bounded reversal protocol."""
    concrete = NonlinearMaterialData(os_concrete_model="Concrete04").to_dict()
    steel = NonlinearMaterialData(hysteresis_type="Kinematic",
                                 os_steel_model="ReinforcingSteel").to_dict()
    b = h = .55
    # A geometry comparison needs two nonoverlapping regions. L/12 at each
    # end leaves L/3 for the interior; no experimental response is used here.
    settings = {"integration": "HingeRadau", "hinge_length": 1.2/12,
                "fiber_size_ratio": ratio, "n_int_pts": 5, "bar_slip": False,
                "load_steps": 20, "test_type": "NormDispIncr", "tolerance": 1e-10,
                "max_iter": 200, "relax_on_fail": False, "step_size": .0001,
                "safety_check": True}
    return {
        "info": {"name": "Gill No.3 isolated strip verification", "units": "N, m, C",
                 "analysis_engine": "opensees", "active_dofs": list(active_dofs)},
        "materials": [
            {"name": "Concrete", "type": "concrete", "E": 21.4e9, "G": 21.4e9 / 2.4,
             "nu": .2, "rho": 0., "fy": 21.4e6, "fu": 0., "nonlinear": concrete},
            {"name": "Longitudinal", "type": "rebar", "E": 200e9, "G": 200e9 / 2.6,
             "nu": .3, "rho": 0., "fy": 375e6, "fu": 635.6e6,
             "nonlinear": copy.deepcopy(steel)},
            {"name": "Transverse", "type": "rebar", "E": 200e9, "G": 200e9 / 2.6,
             "nu": .3, "rho": 0., "fy": 297e6, "fu": 416.8e6,
             "nonlinear": copy.deepcopy(steel)},
        ],
        "sections": [{"name": "Gill", "type": "rectangular", "mat_name": "Concrete",
                      "b": b, "h": h, "modifiers": {},
                      "properties": {"A": b*h, "J": .14083333333333334*b**4,
                                     "I22": b*h**3/12, "I33": h*b**3/12,
                                     "As2": 5*b*h/6, "As3": 5*b*h/6, "theta_p": 0.},
                      "reinforcement": ReinforcementData(
                          long_bar_material="Longitudinal", tie_bar_material="Transverse",
                          clear_cover=.04, num_bars_2dir=4, num_bars_3dir=4,
                          long_bar_size="D24", tie_bar_size="D10", tie_spacing=.075,
                          num_ties_2dir=4, num_ties_3dir=4,
                          tie_layout="rect_interlocking").to_dict()}],
        "rebar_sizes": [{"id": "D24", "diameter": .024, "area": math.pi*.024**2/4},
                        {"id": "D10", "diameter": .01, "area": math.pi*.01**2/4}],
        "nodes": [{"id": 1, "x": 0., "y": 0., "z": 0., "restraints": [True]*6},
                  {"id": 2, "x": 0., "y": 0., "z": 1.2, "restraints": [False]*6}],
        "elements": [{"id": 1, "n1_id": 1, "n2_id": 2, "sec_name": "Gill", "beta": 0.,
                      "rel_i": [False]*6, "rel_j": [False]*6,
                      "off_i": [0.]*3, "off_j": [0.]*3,
                      "end_off_i": 0., "end_off_j": 0., "rz_factor": 0.}],
        "load_patterns": [{"name": "Axial", "type": "Other", "sw_mult": 0.}],
        "loads": [{"type": "nodal", "pattern": "Axial", "node_id": 2, "fz": -2719e3}],
        "load_cases": [
            {"name": "Axial", "type": "Nonlinear Static", "loads": [["Axial", 1.]],
             "geom_nonlin": "Large Displacements", "nl_params": {"load_application": "Full Load"},
             "opensees": copy.deepcopy(settings)},
            {"name": "Cyclic", "type": "Nonlinear Static", "loads": [],
             "geom_nonlin": "Large Displacements",
             "nl_params": {"continue_from_case": "Axial", "load_application": "Displacement Control",
                           "disp_control_node_id": 2, "disp_control_dof": "U1",
                           "results_saved": "Multiple States", "max_saved_states": 0},
             "opensees": {**settings, "path_mode": "History Table",
                          "disp_history": list(targets or (.0017, -.0017, .007, -.007, .007, -.007, 0.))}},
        ],
        "constraints": [], "links": [], "link_properties": [], "area_elements": [],
    }


def emitted(data, *, mode=None, depth="local3", axes=VERTICAL_AXES, slip=False):
    recorder = RecordingOps()
    kwargs = {"fiber_size_ratio": data["load_cases"][-1]["opensees"]["fiber_size_ratio"]}
    if mode is not None:
        kwargs.update(fiber_mesh_mode=mode, strip_bending_depth=depth)
    builder = NonlinearSectionBuilder(data, ops=recorder, **kwargs)
    if mode is None:
        built = builder.build_section("Gill")
    else:
        built = builder.build_section("Gill", local_axes=axes)
    if slip:
        if mode is None:
            builder.build_slip_section("Gill")
        else:
            builder.build_slip_section("Gill", local_axes=axes)
    return builder, recorder, built


def rect_calls(recorder):
    return [args for name, args in recorder.calls if name == "patch" and args[0] == "rect"]


def fiber_count(recorder):
    return sum(args[2]*args[3] if args[0] == "rect" else args[2]*args[3]
               for name, args in recorder.calls if name == "patch") + sum(
                   name == "fiber" for name, _ in recorder.calls)


def command_digest(recorder):
    return hashlib.sha256(json.dumps(recorder.calls, separators=(",", ":")).encode()).hexdigest()


def run_gill(mode, active_dofs, *, ratio=16, targets=None, weak_force=0.):
    from core.opensees_port.OS_OP import OpenCivilToOpenSees
    data = gill_no3_model(active_dofs, ratio=ratio, targets=targets)
    if weak_force:
        data["loads"][0]["fy"] = weak_force
    for case in data["load_cases"]:
        case["opensees"].update(fiber_mesh_mode=mode, strip_bending_depth="local3")
    converter = OpenCivilToOpenSees(data)
    started = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):
        converter.configure_nonlinear("Corotational", data["load_cases"][-1]["opensees"])
        converter.build_model()
        info = converter.run_nonlinear_static_chain(["Axial", "Cyclic"],
                                                    lambda message, percent: None,
                                                    want_states=False)
    elapsed = time.perf_counter() - started
    geometry = next(iter(info["hinge_sections"].values()))["fibers"]
    history = info["history"]
    return {"u": np.array(history["u"]), "V": -np.array(history["base"])[:, 0],
            "fiber_count": len(geometry), "wall_s": elapsed,
            "analyze_s": converter._perf["analyze_s"], "info": info,
            "converter": converter}


class UniaxialMeshTests(unittest.TestCase):
    def test_default_commands_match_frozen_pre_feature_mesh_and_materials(self):
        data = gill_no3_model()
        before = copy.deepcopy(data)
        _, legacy, _ = emitted(data)
        _, explicit, _ = emitted(data, mode="grid")
        expected = [
            ("rect", 2, 13, 13, -.23, -.23, .23, .23),
            ("rect", 1, 2, 16, -.275, -.275, -.23, .275),
            ("rect", 1, 2, 16, .23, -.275, .275, .275),
            ("rect", 1, 13, 2, -.23, -.275, .23, -.23),
            ("rect", 1, 13, 2, -.23, .23, .23, .275),
        ]
        self.assertEqual(rect_calls(legacy), expected)
        self.assertEqual(legacy.calls, explicit.calls)
        self.assertEqual(command_digest(legacy),
                         "ee604f344af5e82bae394b5b4e5283a58ecfa13bd01cdd86dfadb67b4e0c25b2")
        self.assertEqual(fiber_count(legacy), 297)
        self.assertEqual(data, before)

    def test_planar_axes_preserve_bending_subdivisions_for_core_and_cover(self):
        for dofs, axes, transverse_index in ((XZ, VERTICAL_AXES, 3),
                                              (YZ, VERTICAL_AXES, 2),
                                              (XZ, ROTATED_AXES, 2)):
            with self.subTest(dofs=dofs, axes=axes):
                data = gill_no3_model(dofs)
                _, full, _ = emitted(data, mode="grid", axes=axes)
                _, strips, info = emitted(data, mode="uniaxial", axes=axes)
                bending_index = 5 - transverse_index
                for original, reduced in zip(rect_calls(full), rect_calls(strips)):
                    self.assertEqual(reduced[transverse_index], 1)
                    self.assertEqual(reduced[bending_index], original[bending_index])
                    self.assertEqual(reduced[4:], original[4:])
                self.assertEqual(info["mesh"]["fiber_count"], fiber_count(strips))
                self.assertGreater(fiber_count(full), 3*fiber_count(strips))

    def test_3d_depth_selector_preserves_two_core_fibers_and_cover_cap(self):
        for ratio in (1, 16):
            for depth, transverse_index in (("local3", 3), ("local2", 2)):
                with self.subTest(ratio=ratio, depth=depth):
                    data = gill_no3_model(SPACE, ratio=ratio)
                    _, full, _ = emitted(data, mode="grid")
                    builder, strips, _ = emitted(data, mode="uniaxial", depth=depth)
                    original_patches, reduced_patches = rect_calls(full), rect_calls(strips)
                    self.assertEqual(reduced_patches[0][transverse_index], 2)
                    for original, reduced in zip(original_patches[1:], reduced_patches[1:]):
                        self.assertEqual(reduced[transverse_index], min(original[transverse_index], 2))
                        self.assertEqual(reduced[5-transverse_index], original[5-transverse_index])
                    self.assertTrue(any("3D" in warning and "2" in warning for warning in builder.warnings))

    def test_two_midpoint_core_fibers_retain_three_quarters_transverse_inertia(self):
        _, strips, _ = emitted(gill_no3_model(SPACE), mode="uniaxial")
        core = rect_calls(strips)[0]
        ny, nz, y0, z0, y1, z1 = core[2:]
        dy, dz = (y1-y0)/ny, (z1-z0)/nz
        inertia = sum(dy*dz*(z0+(j+.5)*dz)**2 for j in range(nz) for _ in range(ny))
        exact = (y1-y0)*(z1-z0)**3/12
        self.assertAlmostEqual(inertia/exact, .75, places=14)

    def test_whole_rectangular_beam_also_keeps_two_centroids_in_3d_at_coarse_ratio(self):
        data = gill_no3_model(SPACE, ratio=1)
        data["sections"][0]["reinforcement"].update(
            design_type="beam", cover_top=.04, cover_bottom=.04, cover_side=.04,
            top_bar_count=3, bottom_bar_count=3, top_bar_size="D24", bottom_bar_size="D24")
        _, recorder, _ = emitted(data, mode="uniaxial")
        self.assertEqual(rect_calls(recorder)[0][2:4], (2, 2))

    def test_dof_unlock_after_cached_planar_mesh_build_gets_guarded_new_section(self):
        data = gill_no3_model(XZ)
        builder, recorder, planar = emitted(data, mode="uniaxial")
        data["info"]["active_dofs"] = list(SPACE)
        recorder.calls.clear()
        spatial = builder.build_section("Gill", local_axes=VERTICAL_AXES)
        self.assertNotEqual(spatial["fiber_tag"], planar["fiber_tag"])
        self.assertEqual(rect_calls(recorder)[0][3], 2)
        self.assertTrue(any("3D" in message for message in builder.warnings))

    def test_shared_section_with_different_planar_local_axes_builds_correct_variants(self):
        builder, recorder, first = emitted(gill_no3_model(XZ), mode="uniaxial")
        recorder.calls.clear()
        second = builder.build_section("Gill", local_axes=ROTATED_AXES)
        self.assertNotEqual(first["fiber_tag"], second["fiber_tag"])
        self.assertEqual(rect_calls(recorder)[0][2:4], (1, 13))
        self.assertIs(builder.build_section("Gill", local_axes=VERTICAL_AXES), first)

    def test_changing_existing_builder_to_grid_cannot_reuse_cached_strips(self):
        builder, recorder, strips = emitted(gill_no3_model(XZ), mode="uniaxial")
        builder.fiber_mesh_mode = "grid"
        recorder.calls.clear()
        grid = builder.build_section("Gill", local_axes=VERTICAL_AXES)
        self.assertNotEqual(grid["fiber_tag"], strips["fiber_tag"])
        self.assertEqual(grid["mesh"]["policy"]["mode"], "grid")
        self.assertEqual(rect_calls(recorder)[0][2:4], (13, 13))

    def test_oblique_section_and_missing_axes_do_not_emit_planar_one_fiber(self):
        angle = math.pi/4
        oblique = ((0., 0., 1.), (math.sin(angle), -math.cos(angle), 0.),
                   (math.cos(angle), math.sin(angle), 0.))
        for axes in (None, oblique):
            with self.subTest(axes=axes):
                data = gill_no3_model(XZ)
                _, full, _ = emitted(data, mode="grid")
                _, guarded, _ = emitted(data, mode="uniaxial", axes=axes)
                self.assertEqual(rect_calls(full), rect_calls(guarded))

    def test_unlocked_out_of_plane_rotation_and_missing_dofs_never_authorize_one_strip(self):
        for dofs in (None, [], [True, False, True, True, True, False], [True]*5):
            with self.subTest(dofs=dofs):
                data = gill_no3_model()
                if dofs is None:
                    data["info"].pop("active_dofs")
                else:
                    data["info"]["active_dofs"] = dofs
                _, guarded, _ = emitted(data, mode="uniaxial")
                self.assertEqual(rect_calls(guarded)[0][3], 2)

    def test_slip_section_uses_the_same_resolved_patch_counts(self):
        for dofs in (SPACE, XZ, YZ):
            with self.subTest(dofs=dofs):
                _, recorder, _ = emitted(gill_no3_model(dofs), mode="uniaxial", slip=True)
                patches = rect_calls(recorder)
                self.assertEqual(len(patches), 10)
                self.assertEqual([p[2:] for p in patches[:5]], [p[2:] for p in patches[5:]])

    def test_cached_slip_section_rechecks_dofs_after_unlock(self):
        data = gill_no3_model(XZ)
        builder, recorder, _ = emitted(data, mode="uniaxial")
        planar_tag = builder.build_slip_section("Gill", local_axes=VERTICAL_AXES)
        data["info"]["active_dofs"] = list(SPACE)
        recorder.calls.clear()
        spatial_tag = builder.build_slip_section("Gill", local_axes=VERTICAL_AXES)
        self.assertNotEqual(planar_tag, spatial_tag)
        self.assertEqual(rect_calls(recorder)[0][3], 2)

    def test_circular_patch_calls_are_identical_in_all_modes(self):
        data = gill_no3_model(XZ)
        section = data["sections"][0]
        section.update(type="circular", d=.55)
        section["reinforcement"].update(config="circular", confinement_type="spiral",
                                        num_bars_circ=12, tie_layout="rect")
        _, full, _ = emitted(data, mode="grid")
        _, strips, _ = emitted(data, mode="uniaxial")
        self.assertEqual(full.calls, strips.calls)
        self.assertTrue(all(args[0] == "circ" for name, args in strips.calls if name == "patch"))


class GillNo3UniaxialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import openseespy.opensees  # noqa: F401
        except ImportError as error:
            raise unittest.SkipTest(f"OpenSeesPy unavailable: {error}")

    def test_high_axial_3d_corotational_strips_complete_cyclic_reversals(self):
        # A tiny weak-direction load exercises the retained transverse stiffness.
        result = run_gill("uniaxial", SPACE, weak_force=1.)
        self.assertIsNone(result["info"]["failed"])
        self.assertGreater(len(result["u"]), 300)
        self.assertTrue(np.all(np.isfinite(result["V"])))
        self.assertAlmostEqual(result["u"][-1], 0., places=10)
        self.assertEqual(result["converter"]._transf_kind, "Corotational")
        self.assertTrue(any("3D" in warning for warning in result["converter"]._nl_builder.warnings))

    def test_planar_corotational_hysteresis_matches_grid_with_fewer_fibers(self):
        full = run_gill("grid", XZ)
        strips = run_gill("uniaxial", XZ)
        for result in (full, strips):
            self.assertIsNone(result["info"]["failed"])
        np.testing.assert_allclose(strips["u"], full["u"], atol=1e-10, rtol=0.)
        normalized_error = float(np.max(np.abs(strips["V"]-full["V"]))/np.max(np.abs(full["V"])))
        self.assertLessEqual(normalized_error, .001)
        self.assertGreater(full["fiber_count"], 3*strips["fiber_count"])
        for section in strips["info"]["hinge_sections"].values():
            self.assertEqual(section["fiber_mesh"]["fiber_count"], len(section["fibers"]))
            concrete = [fiber for fiber in section["fibers"] if "polygon" in fiber]
            self.assertEqual(len(concrete), section["fiber_mesh"]["concrete_count"])
            for fiber in concrete:
                polygon = np.asarray(fiber["polygon"])
                np.testing.assert_allclose(polygon.mean(axis=0), [fiber["y"], fiber["z"]], atol=1e-13)
                area = abs(float(np.dot(polygon[:, 0], np.roll(polygon[:, 1], -1))
                                 - np.dot(polygon[:, 1], np.roll(polygon[:, 0], -1))))/2
                self.assertAlmostEqual(area, fiber["area"])
        print(f"Gill No.3 planar mesh: {full['fiber_count']} -> {strips['fiber_count']} fibers; "
              f"max hysteresis error={normalized_error:.3g}; "
              f"solve wall={full['wall_s']:.3f}s -> {strips['wall_s']:.3f}s")


class SlipSectionTests(unittest.TestCase):
    """Exercise the actual six DOF joint through compression and opening."""

    @classmethod
    def setUpClass(cls):
        try:
            import openseespy.opensees as ops
        except ImportError as error:
            raise unittest.SkipTest(f"OpenSeesPy unavailable: {error}")
        cls.ops = ops

    def tearDown(self):
        self.ops.wipe()

    def make_joint(self):
        ops = self.ops
        ops.wipe()
        ops.model("basic", "-ndm", 3, "-ndf", 6)
        ops.node(1, 0., 0., 0.)
        ops.node(2, 0., 0., 0.)
        ops.fix(1, 1, 1, 1, 1, 1, 1)
        data = gill_no3_model()
        # Distinct shear areas make a Vy/Vz swap detectable.
        data["sections"][0]["properties"]["As2"] *= .8
        builder = NonlinearSectionBuilder(data, ops, fiber_size_ratio=20)
        converter = SimpleNamespace(_next_free_node_tag=3, _next_free_ele_tag=2, rigid_slaves={})
        # Horizontal joint with zeroLengthSection local axes equal to global.
        axes = ((1., 0., 0.), (0., 0., 1.), (0., -1., 0.))
        bond = builder.add_slip_spring(
            converter, 1, 1, 2, "Gill", axes,
            {"anchorage": "assumed", "source": "Synthetic joint", "fc_source": "assumed", "fc_adj_Pa": 21.4e6},
        )
        ops.constraints("Transformation")
        ops.numberer("RCM")
        ops.system("BandGeneral")
        ops.test("NormDispIncr", 1e-12, 30)
        ops.algorithm("Newton")
        ops.analysis("Static")
        return builder.plan_section("Gill"), bond

    def load(self, pattern, vector, steps=1):
        ops = self.ops
        ops.timeSeries("Linear", pattern)
        ops.pattern("Plain", pattern, pattern)
        ops.load(2, *vector)
        ops.integrator("LoadControl", 1 / steps)
        self.assertEqual(ops.analyze(steps), 0)

    def test_transverse_shear_and_torsion_use_the_thin_joint_gauge(self):
        plan, _ = self.make_joint()
        vy, vz, torque = 81e3, -52e3, 8e3
        self.load(1, (-450e3, vy, vz, torque, 0., 0.))
        for dof, load, rigidity in ((2, vy, plan.G * plan.As3),
                                    (3, vz, plan.G * plan.As2),
                                    (4, torque, plan.G * plan.J)):
            with self.subTest(dof=dof):
                self.assertAlmostEqual(self.ops.nodeDisp(2, dof) * rigidity / load, .001, delta=1e-10)

    def test_compressed_joint_bears_stiffly_and_open_joint_loads_bond_bars(self):
        ops = self.ops
        plan, bond = self.make_joint()
        n, mz = -1200e3, 40e3
        self.load(1, (n, 0., 0., 0., 0., mz), steps=10)
        ux, *_, rotation = ops.nodeDisp(2)
        depth = .55
        self.assertLess(ux + abs(rotation) * depth / 2, 0.)  # all concrete remains in contact
        E = plan.concrete["cover"]["params"]["Ec"]
        p = bond["parameters_SI"]
        lsp = .022 * plan.slip["fy"] * 1e-6 * plan.slip["db"]
        h_bearing = max(.05 * lsp, .005)

        # The first branch of the virgin bond law is linear in slip.
        Abar = sum(b["area_m2"] for b in bond["bars"])
        E_bond = p["fy"] / p["sy"]
        expected_ux = n / (E / h_bearing * depth**2 + E_bond * Abar)
        expected_rot = mz / (E / h_bearing * depth**4 / 12
                             + E_bond * sum(b["area_m2"] * b["y_m"]**2 for b in bond["bars"]))
        self.assertAlmostEqual(ux / expected_ux, 1., delta=.01)
        self.assertAlmostEqual(rotation / expected_rot, 1., delta=.02)

        # Reverse the axial load and cancel the moment. The opened concrete
        # section carries no axial force; the native bond bars carry it all.
        pull = 75e3
        ops.loadConst("-time", 0.)
        self.load(2, (pull - n, 0., 0., 0., 0., -mz), steps=30)
        ux, *_, rotation = ops.nodeDisp(2)
        self.assertGreater(ux - abs(rotation) * depth / 2, 0.)
        self.assertAlmostEqual(ops.eleForce(1)[6], 0., delta=1e-5)
        bar_forces = [ops.eleResponse(b["element"], "axialForce")[0] for b in bond["bars"]]
        self.assertTrue(all(f > 0 for f in bar_forces))
        self.assertAlmostEqual(sum(bar_forces), pull, delta=1e-5)
        self.assertGreater(ux, 10 * abs(expected_ux) * pull / abs(n))

    def test_explicit_concrete04_cutoff_preserves_tension_envelope_end(self):
        ops = self.ops
        ops.wipe()
        ops.model("basic", "-ndm", 3, "-ndf", 6)
        data = gill_no3_model()
        concrete = data["materials"][0]
        target_et, ft = .00048, 2.8e6
        concrete["nonlinear"]["os_params"].update(ft=ft, et=target_et)
        builder = NonlinearSectionBuilder(data, ops)
        plan = builder.plan_section("Gill")
        for role in ("cover", "core"):
            tag = builder._emit_material(plan.concrete[role])
            ops.testUniaxialMaterial(tag)
            ops.setStrain(ft / concrete["E"])
            self.assertAlmostEqual(ops.getStress(), ft, delta=.01)
            ops.setStrain(.99 * target_et)
            self.assertGreater(ops.getStress(), 0.)
            ops.setStrain(1.01 * target_et)
            self.assertEqual(ops.getStress(), 0.)


if __name__ == "__main__":
    unittest.main()
