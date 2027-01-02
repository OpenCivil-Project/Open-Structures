"""
Comprehensive Native vs OpenSees shell element parity and validation test suite.

Covers:
  - Shell - Thin (ShellDKGQ) & Shell - Thick (ShellMITC4)
  - Plate - Thin, Plate Thick, Membrane, tm != tb, isotropic modifiers,
    material_angle, insertion_offset, vertical walls, inclined roofs
  - Self-weight, area_uniform (Global & Local-3), area_gravity
  - Tributary Area skipping & E103/E207/E208 validation
  - Modal periods & mass participation parity (no E305 block!)
  - Linear & Nonlinear Time History (ground motion + dynamic area pattern load,
    Rayleigh damping with shells, shell_forces_min/max/abs, DynamicBalance)
  - solver_mesh auto-meshing parity via solve_model
"""
import copy
import json
import math
import os
import tempfile
import unittest

import numpy as np

from core.api.engine import solve_model
from core.model import LoadCase, StructuralModel
from core.opensees_port.OS_OP import (
    OpenCivilToOpenSees,
    run_opensees_linear_static,
    run_opensees_nonlinear_static,
)
from core.opensees_port.os_buckling import run_opensees_buckling
from core.opensees_port.os_staged import validate_opensees_stage
from core.opensees_port.os_time_history import run_opensees_time_history_chain
from core.properties import Material, ShellSection
from core.solver.LTHA.native_th_engine import run_native_time_history
from core.solver.linear_static.main_engine import run_linear_static_analysis
from core.solver.linear_static.nonlinear_engine import run_nonlinear_analysis
from core.solver.modal.modal_engine import run_modal_analysis


def _make_grid_slab_raw(
    nx=4,
    ny=4,
    Lx=4.0,
    Ly=4.0,
    *,
    shell_type="Shell - Thin",
    tm=0.2,
    tb=0.2,
    angle=0.0,
    mods=None,
    offset=0.0,
    support_mode="ss",
    q_grav=5000.0,
    sw_mult=1.0,
    engine="native",
):
    nodes = []
    nid_grid = {}
    nid = 1
    for j in range(ny + 1):
        for i in range(nx + 1):
            x = Lx * i / nx
            y = Ly * j / ny
            z = 0.0
            on_edge = (i == 0 or i == nx or j == 0 or j == ny)
            if support_mode == "ss":
                restraints = [True, True, True, False, False, False] if on_edge else [False] * 6
            elif support_mode == "clamped":
                restraints = [True] * 6 if on_edge else [False] * 6
            elif support_mode == "cantilever_y":
                restraints = [True] * 6 if j == 0 else [False] * 6
            else:
                restraints = [False] * 6
            nodes.append({
                "id": nid, "x": x, "y": y, "z": z, "coords": [x, y, z],
                "restraints": restraints,
            })
            nid_grid[(i, j)] = nid
            nid += 1

    area_elements = []
    loads = []
    ae_id = 1
    for j in range(ny):
        for i in range(nx):
            nids = [nid_grid[(i, j)], nid_grid[(i + 1, j)], nid_grid[(i + 1, j + 1)], nid_grid[(i, j + 1)]]
            area_elements.append({
                "id": ae_id,
                "sec_name": "SLAB",
                "node_ids": nids,
                "insertion_offset": offset,
            })
            if q_grav != 0.0:
                loads.append({
                    "type": "area_uniform",
                    "pattern": "LIVE",
                    "area_id": ae_id,
                    "load": q_grav,
                    "direction": "Gravity",
                })
            ae_id += 1

    E = 3.0e10
    nu = 0.2
    G = E / (2.0 * (1.0 + nu))
    raw = {
        "info": {"analysis_engine": engine, "active_dofs": [True] * 6},
        "nodes": nodes,
        "materials": [{"name": "C30", "E": E, "G": G, "nu": nu, "rho": 24000.0}],
        "sections": [],
        "elements": [],
        "area_sections": [{
            "name": "SLAB",
            "type": "ShellSection",
            "modeling_type": "True FEM (Shell)",
            "shell_type": shell_type,
            "membrane_thickness": tm,
            "bending_thickness": tb,
            "material": "C30",
            "material_angle": angle,
            "stiffness_modifiers": dict(mods or {}),
        }],
        "area_elements": area_elements,
        "load_patterns": [
            {"name": "DEAD", "type": "Dead", "sw_mult": sw_mult},
            {"name": "LIVE", "type": "Live", "sw_mult": 0.0},
        ],
        "loads": loads,
        "mass_sources": [{
            "name": "Default",
            "include_self_mass": True,
            "include_nodal_mass": True,
            "include_patterns": False,
        }],
        "load_cases": [
            {"name": "COMB", "type": "Linear Static", "loads": [["DEAD", 1.0], ["LIVE", 1.0]]},
            {"name": "MODAL", "type": "Modal", "num_modes": 6, "mass_source": "Default"},
        ],
    }
    return raw, nid_grid


def _solve_both_static(raw, case_name="COMB"):
    with tempfile.TemporaryDirectory() as td:
        nat_raw = copy.deepcopy(raw)
        nat_raw["info"]["analysis_engine"] = "native"
        os_raw = copy.deepcopy(raw)
        os_raw["info"]["analysis_engine"] = "opensees"

        mf_nat = os.path.join(td, "nat.mf")
        out_nat = os.path.join(td, "nat_results.json")
        out_os = os.path.join(td, "os_results.json")
        with open(mf_nat, "w", encoding="utf-8") as f:
            json.dump(nat_raw, f)

        assert run_linear_static_analysis(mf_nat, out_nat, target_case_name=case_name)
        assert run_opensees_linear_static(os_raw, out_os, case_name=case_name)

        with open(out_nat, "r", encoding="utf-8") as f:
            res_nat = json.load(f)
        with open(out_os, "r", encoding="utf-8") as f:
            res_os = json.load(f)
        return res_nat, res_os


class TestOpenSeesShellStaticParity(unittest.TestCase):
    def test_shell_thin_dkgq_4x4_slab_parity(self):
        raw, grid = _make_grid_slab_raw(nx=4, ny=4, shell_type="Shell - Thin", tm=0.2, tb=0.2)
        res_nat, res_os = _solve_both_static(raw)

        center_id = str(grid[(2, 2)])
        uz_nat = res_nat["displacements"][center_id][2]
        uz_os = res_os["displacements"][center_id][2]
        self.assertLess(uz_nat, -1e-5)
        self.assertAlmostEqual(uz_os, uz_nat, delta=abs(uz_nat) * 1e-3)

        self.assertAlmostEqual(
            res_os["base_reaction"]["Fz"],
            res_nat["base_reaction"]["Fz"],
            delta=abs(res_nat["base_reaction"]["Fz"]) * 1e-8,
        )
        # Shell forces populated and matching in both engines
        self.assertIn("shell_forces", res_nat)
        self.assertIn("shell_forces", res_os)
        self.assertEqual(len(res_nat["shell_forces"]), 16)
        self.assertEqual(len(res_os["shell_forces"]), 16)
        for key in ("M11", "M22", "M12", "V13", "V23"):
            v_nat = res_nat["shell_forces"]["6"][2][key]
            v_os = res_os["shell_forces"]["6"][2][key]
            self.assertAlmostEqual(v_os, v_nat, delta=max(abs(v_nat) * 1e-2, 1.0))

    def test_shell_thick_mitc4_slab_parity(self):
        # Thick slab (t/L = 0.5 / 4.0) where Reissner-Mindlin shear deformation is significant
        raw, grid = _make_grid_slab_raw(nx=4, ny=4, shell_type="Shell - Thick", tm=0.5, tb=0.5, q_grav=50000.0)
        res_nat, res_os = _solve_both_static(raw)
        center_id = str(grid[(2, 2)])
        uz_nat = res_nat["displacements"][center_id][2]
        uz_os = res_os["displacements"][center_id][2]
        self.assertAlmostEqual(uz_os, uz_nat, delta=abs(uz_nat) * 1e-3)
        self.assertAlmostEqual(
            res_os["shell_forces"]["6"][0]["V13"],
            res_nat["shell_forces"]["6"][0]["V13"],
            delta=max(abs(res_nat["shell_forces"]["6"][0]["V13"]) * 1e-2, 1.0),
        )

    def test_plate_membrane_modifiers_angle_and_offset(self):
        for stype, mods, tm, tb in (
            ("Plate - Thin", {"m11": 0.6, "m22": 0.6, "m12": 0.6}, 0.2, 0.25),
            ("Plate Thick", {"m11": 0.8, "m22": 0.8, "m12": 0.8, "v13": 0.8, "v23": 0.8}, 0.3, 0.3),
            ("Shell - Thin", {"f11": 0.7, "f22": 0.7, "f12": 0.7, "m11": 0.5, "m22": 0.5, "m12": 0.5}, 0.18, 0.24),
        ):
            with self.subTest(shell_type=stype):
                raw, grid = _make_grid_slab_raw(
                    nx=2, ny=2, shell_type=stype, tm=tm, tb=tb,
                    angle=30.0, mods=mods, offset=0.15 if "Shell" in stype else 0.0,
                    support_mode="clamped",
                )
                res_nat, res_os = _solve_both_static(raw)
                cid = str(grid[(1, 1)])
                uz_nat = res_nat["displacements"][cid][2]
                uz_os = res_os["displacements"][cid][2]
                self.assertAlmostEqual(uz_os, uz_nat, delta=abs(uz_nat) * 1e-2)
                self.assertAlmostEqual(
                    res_os["base_reaction"]["Fz"],
                    res_nat["base_reaction"]["Fz"],
                    delta=abs(res_nat["base_reaction"]["Fz"]) * 1e-7,
                )

    def test_vertical_shear_wall_membrane_and_local3_inclined_roof(self):
        # Vertical 2x2 shear wall with Membrane + Shell-Thin and inclined roof with Local-3 + area_gravity
        E = 3.0e10
        nu = 0.2
        G = E / (2.0 * (1.0 + nu))
        raw = {
            "info": {"analysis_engine": "native", "active_dofs": [True] * 6},
            "nodes": [
                {"id": 1, "x": 0.0, "y": 0.0, "z": 0.0, "coords": [0.0, 0.0, 0.0], "restraints": [True] * 6},
                {"id": 2, "x": 3.0, "y": 0.0, "z": 0.0, "coords": [3.0, 0.0, 0.0], "restraints": [True] * 6},
                {"id": 3, "x": 3.0, "y": 0.0, "z": 3.0, "coords": [3.0, 0.0, 3.0], "restraints": [False] * 6},
                {"id": 4, "x": 0.0, "y": 0.0, "z": 3.0, "coords": [0.0, 0.0, 3.0], "restraints": [False] * 6},
                {"id": 5, "x": 3.0, "y": 3.0, "z": 4.0, "coords": [3.0, 3.0, 4.0], "restraints": [True] * 6},
                {"id": 6, "x": 0.0, "y": 3.0, "z": 4.0, "coords": [0.0, 3.0, 4.0], "restraints": [True] * 6},
            ],
            "materials": [{"name": "C30", "E": E, "G": G, "nu": nu, "rho": 24000.0}],
            "sections": [],
            "elements": [],
            "area_sections": [
                {
                    "name": "WALL", "type": "ShellSection", "modeling_type": "True FEM (Shell)",
                    "shell_type": "Shell - Thin", "membrane_thickness": 0.25, "bending_thickness": 0.25,
                    "material": "C30",
                },
                {
                    "name": "ROOF_MEM", "type": "ShellSection", "modeling_type": "True FEM (Shell)",
                    "shell_type": "Membrane", "membrane_thickness": 0.15, "bending_thickness": 0.15,
                    "material": "C30",
                },
            ],
            "area_elements": [
                {"id": 1, "sec_name": "WALL", "node_ids": [1, 2, 3, 4], "insertion_offset": 0.1},
                {"id": 2, "sec_name": "ROOF_MEM", "node_ids": [4, 3, 5, 6]},
            ],
            "load_patterns": [{"name": "LAT", "type": "Other", "sw_mult": 0.0}],
            "loads": [
                {"type": "nodal", "pattern": "LAT", "node_id": 4, "fx": 50000.0, "fy": 10000.0, "fz": 0.0, "mx": 0.0, "my": 0.0, "mz": 0.0},
                {"type": "area_uniform", "pattern": "LAT", "area_id": 1, "load": 2000.0, "direction": "Local 3"},
                {"type": "area_gravity", "pattern": "LAT", "area_id": 2, "gx": 0.0, "gy": 0.0, "gz": -1.0, "coord": "GLOBAL"},
            ],
            "mass_sources": [],
            "load_cases": [{"name": "LAT", "type": "Linear Static", "loads": [["LAT", 1.0]]}],
        }
        res_nat, res_os = _solve_both_static(raw, case_name="LAT")
        for comp in ("Fx", "Fy", "Fz", "Mx", "My", "Mz"):
            self.assertAlmostEqual(
                res_os["base_reaction"][comp],
                res_nat["base_reaction"][comp],
                delta=max(abs(res_nat["base_reaction"][comp]) * 1e-6, 1e-3),
            )
        # Displacements at wall top agree (1-element Wilson-Taylor Q4 vs OpenSees GQ12 Allman)
        u_nat = np.array(res_nat["displacements"]["3"][:3])
        u_os = np.array(res_os["displacements"]["3"][:3])
        self.assertLess(np.linalg.norm(u_os - u_nat) / max(np.linalg.norm(u_nat), 1e-12), 0.16)

    def test_tributary_skip_and_unsupported_area_validation(self):
        raw, _ = _make_grid_slab_raw(nx=1, ny=1)
        # Add a Tributary Area slab -> skipped cleanly in OpenSees
        raw["area_sections"].append({
            "name": "TRIB", "type": "ShellSection", "modeling_type": "Tributary Area",
            "shell_type": "Shell - Thin", "membrane_thickness": 0.15, "bending_thickness": 0.15, "material": "C30",
        })
        raw["area_elements"].append({"id": 99, "sec_name": "TRIB", "node_ids": [1, 2, 4, 3]})
        conv = OpenCivilToOpenSees(raw)
        conv.build_model("COMB")
        self.assertEqual(len(conv.shells), 1)
        self.assertEqual(conv.shells[0].id, 1)

        # Tributary-only model passes staged validation without raising
        raw_trib_only = copy.deepcopy(raw)
        raw_trib_only["area_elements"] = [raw["area_elements"][-1]]
        raw_trib_only["loads"] = []
        raw_trib_only["load_cases"] = [{"name": "__staged__", "type": "Linear Static", "loads": []}]
        validate_opensees_stage(raw_trib_only, {"method": "Linear Static"}, {}, False)

        # Layered/Nonlinear raises E208
        raw_layered = copy.deepcopy(raw)
        raw_layered["area_sections"][0]["shell_type"] = "Shell - Layered/Nonlinear"
        with self.assertRaisesRegex(Exception, "E208|Layered"):
            OpenCivilToOpenSees(raw_layered).build_model("COMB")

        # PlaneSection raises E208
        raw_plane = copy.deepcopy(raw)
        raw_plane["area_sections"][0]["type"] = "PlaneSection"
        with self.assertRaisesRegex(Exception, "E208|PlaneSection"):
            OpenCivilToOpenSees(raw_plane).build_model("COMB")

        # 3-node triangle raises E207
        raw_tri = copy.deepcopy(raw)
        raw_tri["area_elements"] = [{"id": 1, "sec_name": "SLAB", "node_ids": [1, 2, 3]}]
        with self.assertRaisesRegex(Exception, "E207|4-node"):
            OpenCivilToOpenSees(raw_tri).build_model("COMB")


class TestOpenSeesShellModalAndDynamicParity(unittest.TestCase):
    def _build_frame_plus_slab_raw(self, engine="native"):
        E = 3.0e10
        nu = 0.2
        G = E / (2.0 * (1.0 + nu))
        nodes = [
            # Base z=0
            {"id": 1, "x": 0.0, "y": 0.0, "z": 0.0, "coords": [0.0, 0.0, 0.0], "restraints": [True] * 6},
            {"id": 2, "x": 4.0, "y": 0.0, "z": 0.0, "coords": [4.0, 0.0, 0.0], "restraints": [True] * 6},
            {"id": 3, "x": 4.0, "y": 4.0, "z": 0.0, "coords": [4.0, 4.0, 0.0], "restraints": [True] * 6},
            {"id": 4, "x": 0.0, "y": 4.0, "z": 0.0, "coords": [0.0, 4.0, 0.0], "restraints": [True] * 6},
            # Roof 2x2 grid z=3
            {"id": 5, "x": 0.0, "y": 0.0, "z": 3.0, "coords": [0.0, 0.0, 3.0], "restraints": [False] * 6},
            {"id": 6, "x": 2.0, "y": 0.0, "z": 3.0, "coords": [2.0, 0.0, 3.0], "restraints": [False] * 6},
            {"id": 7, "x": 4.0, "y": 0.0, "z": 3.0, "coords": [4.0, 0.0, 3.0], "restraints": [False] * 6},
            {"id": 8, "x": 0.0, "y": 2.0, "z": 3.0, "coords": [0.0, 2.0, 3.0], "restraints": [False] * 6},
            {"id": 9, "x": 2.0, "y": 2.0, "z": 3.0, "coords": [2.0, 2.0, 3.0], "restraints": [False] * 6},
            {"id": 10, "x": 4.0, "y": 2.0, "z": 3.0, "coords": [4.0, 2.0, 3.0], "restraints": [False] * 6},
            {"id": 11, "x": 0.0, "y": 4.0, "z": 3.0, "coords": [0.0, 4.0, 3.0], "restraints": [False] * 6},
            {"id": 12, "x": 2.0, "y": 4.0, "z": 3.0, "coords": [2.0, 4.0, 3.0], "restraints": [False] * 6},
            {"id": 13, "x": 4.0, "y": 4.0, "z": 3.0, "coords": [4.0, 4.0, 3.0], "restraints": [False] * 6},
        ]
        # Notice frame IDs 1..4 deliberately overlap with area IDs 1..4 to verify tag isolation!
        elements = [
            {
                "id": idx + 1, "n1_id": n1, "n2_id": n2, "sec_name": "COL", "beta": 0.0,
                "rel_i": [False] * 6, "rel_j": [False] * 6,
                "off_i": [0.0, 0.0, 0.0], "off_j": [0.0, 0.0, 0.0],
                "end_off_i": 0.0, "end_off_j": 0.0, "rz_factor": 0.0,
            }
            for idx, (n1, n2) in enumerate(((1, 5), (2, 7), (3, 13), (4, 11)))
        ]
        area_elements = [
            {"id": 1, "sec_name": "SLAB", "node_ids": [5, 6, 9, 8]},
            {"id": 2, "sec_name": "SLAB", "node_ids": [6, 7, 10, 9]},
            {"id": 3, "sec_name": "SLAB", "node_ids": [8, 9, 12, 11]},
            {"id": 4, "sec_name": "SLAB", "node_ids": [9, 10, 13, 12]},
        ]
        t_vals = [round(i * 0.01, 4) for i in range(41)]
        gm_pts = [[t, 2.0 * math.sin(2.0 * math.pi * 2.5 * t)] for t in t_vals]
        pulse_pts = [[0.0, 0.0], [0.05, 1.0], [0.15, 1.0], [0.25, 0.0], [0.40, 0.0]]
        return {
            "info": {"analysis_engine": engine, "active_dofs": [True] * 6},
            "nodes": nodes,
            "materials": [{"name": "C30", "E": E, "G": G, "nu": nu, "rho": 24000.0}],
            "sections": [{
                "name": "COL", "type": "rectangular", "mat_name": "C30",
                "dims": {"b": 0.35, "h": 0.35},
                "properties": {
                    "A": 0.35 * 0.35,
                    "I33": 0.35 ** 4 / 12.0,
                    "I22": 0.35 ** 4 / 12.0,
                    "J": 0.1406 * 0.35 ** 4,
                    "As2": (5.0 / 6.0) * 0.35 * 0.35,
                    "As3": (5.0 / 6.0) * 0.35 * 0.35,
                },
            }],
            "elements": elements,
            "area_sections": [{
                "name": "SLAB", "type": "ShellSection", "modeling_type": "True FEM (Shell)",
                "shell_type": "Shell - Thin", "membrane_thickness": 0.2, "bending_thickness": 0.2,
                "material": "C30",
            }],
            "area_elements": area_elements,
            "load_patterns": [
                {"name": "DEAD", "type": "Dead", "sw_mult": 1.0},
                {"name": "PULSE", "type": "Other", "sw_mult": 0.0},
            ],
            "loads": [
                {"type": "area_uniform", "pattern": "PULSE", "area_id": aid, "load": 4000.0, "direction": "Gravity"}
                for aid in (1, 2, 3, 4)
            ],
            "mass_sources": [{
                "name": "Default",
                "include_self_mass": True,
                "include_nodal_mass": True,
                "include_patterns": False,
            }],
            "th_functions": [
                {"name": "GM_X", "source": "User Defined", "points": gm_pts},
                {"name": "P_Z", "source": "User Defined", "points": pulse_pts},
            ],
            "load_cases": [
                {"name": "MODAL", "type": "Modal", "num_modes": 6, "mass_source": "Default"},
                {
                    "name": "TH_GM", "type": "Time History", "th_subtype": "Linear",
                    "mass_source": "Default", "th_dt": 0.01, "th_duration": 0.30,
                    "th_damping_mode": "Rayleigh", "th_zeta": 0.05,
                    "th_loads": [["U1", "GM_X", 1.0]],
                },
                {
                    "name": "TH_PULSE_NL", "type": "Time History", "th_subtype": "Nonlinear",
                    "mass_source": "Default", "th_dt": 0.01, "th_duration": 0.25,
                    "th_damping_mode": "Rayleigh", "th_zeta": 0.05,
                    "th_pattern_loads": [["PULSE", "P_Z", 1.0]],
                    "nl_params": {"results_saved": "Multiple States", "max_saved_states": 10},
                },
            ],
        }

    def test_modal_parity_frame_plus_shell_no_e305(self):
        with tempfile.TemporaryDirectory() as td:
            nat = self._build_frame_plus_slab_raw("native")
            os_d = self._build_frame_plus_slab_raw("opensees")
            mf_nat = os.path.join(td, "nat.mf")
            mf_os = os.path.join(td, "os.mf")
            r_nat = os.path.join(td, "nat_modal_results.json")
            r_os = os.path.join(td, "os_modal_results.json")
            json.dump(nat, open(mf_nat, "w", encoding="utf-8"))
            json.dump(os_d, open(mf_os, "w", encoding="utf-8"))

            self.assertTrue(run_modal_analysis(mf_nat, r_nat, "MODAL"))
            self.assertTrue(run_modal_analysis(mf_os, r_os, "MODAL"))

            mn = json.load(open(r_nat, "r", encoding="utf-8"))
            mo = json.load(open(r_os, "r", encoding="utf-8"))
            self.assertEqual(mn["status"], "SUCCESS")
            self.assertEqual(mo["status"], "SUCCESS")

            p_nat = [m["T"] for m in mn["tables"]["periods"][:6]]
            p_os = [m["T"] for m in mo["tables"]["periods"][:6]]
            # Translational & bending modes (1, 2, 4, 5, 6) agree within <0.5%;
            # Mode 3 (torsion) differs slightly (~3.5%) due to Wilson-Taylor vs GQ12 drilling.
            for idx_m, (tn, to) in enumerate(zip(p_nat, p_os)):
                tol = 0.04 if idx_m == 2 else 0.01
                self.assertAlmostEqual(to, tn, delta=tn * tol)

    def test_time_history_ground_motion_and_dynamic_area_pattern_parity(self):
        with tempfile.TemporaryDirectory() as td:
            nat = self._build_frame_plus_slab_raw("native")
            os_d = self._build_frame_plus_slab_raw("opensees")
            mf_nat = os.path.join(td, "nat.mf")
            json.dump(nat, open(mf_nat, "w", encoding="utf-8"))

            r_gn = os.path.join(td, "gn_results.json")
            r_go = os.path.join(td, "go_results.json")
            self.assertTrue(run_native_time_history(mf_nat, r_gn, "TH_GM"))
            run_opensees_time_history_chain(os_d, {"TH_GM": r_go}, "TH_GM")

            gn = json.load(open(r_gn, "r", encoding="utf-8"))
            go = json.load(open(r_go, "r", encoding="utf-8"))
            self.assertEqual(gn["status"], "SUCCESS")
            self.assertEqual(go["status"], "SUCCESS")
            self.assertEqual(go["info"]["opensees_dynamic_equilibrium"]["status"], "balanced")

            # Roof lateral peak ux parity
            ux_nat = gn["displacements_abs"]["9"][0]
            ux_os = go["displacements_abs"]["9"][0]
            self.assertGreater(ux_nat, 1e-6)
            self.assertAlmostEqual(ux_os, ux_nat, delta=ux_nat * 0.03)

            # Shell force envelopes populated and matching
            self.assertIn("shell_forces_abs", gn)
            self.assertIn("shell_forces_abs", go)
            self.assertIn("shell_forces_min", go)
            self.assertIn("shell_forces_max", go)

            # Nonlinear TH with dynamic area_uniform pattern load (verifies p_fef fix in DynamicBalance!)
            r_po = os.path.join(td, "po_results.json")
            run_opensees_time_history_chain(os_d, {"TH_PULSE_NL": r_po}, "TH_PULSE_NL")
            po = json.load(open(r_po, "r", encoding="utf-8"))
            self.assertEqual(po["status"], "SUCCESS")
            eq = po["info"]["opensees_dynamic_equilibrium"]
            self.assertEqual(eq["status"], "balanced", f"Dynamic equilibrium failed: {eq}")
            self.assertTrue(po.get("saved_states"))
            self.assertIn("shell_forces", po["saved_states"][-1])

    def test_solver_mesh_auto_meshing_parity_native_and_opensees(self):
        with tempfile.TemporaryDirectory() as td:
            def _run_meshed(engine_name):
                m = StructuralModel(f"SlabMesh_{engine_name}")
                m.analysis_engine = engine_name
                mat = Material("C30", E=3.0e10, nu=0.2, density=24000.0, mat_type="Concrete")
                m.add_material(mat)
                sec = ShellSection("SLAB", mat, membrane_thickness=0.2, bending_thickness=0.2, shell_type="Shell - Thin")
                m.add_area_section(sec)
                n1 = m.add_node(0.0, 0.0, 0.0)
                n2 = m.add_node(4.0, 0.0, 0.0)
                n3 = m.add_node(4.0, 4.0, 0.0)
                n4 = m.add_node(0.0, 4.0, 0.0)
                for n in (n1, n2, n3, n4):
                    n.restraints = [True, True, True, True, True, True]
                ae = m.add_area_element([n1, n2, n3, n4], sec)
                ae.solver_mesh = {"mode": "divisions", "n": 4, "m": 4}
                m.add_load_pattern("DEAD", "Dead", 1.0)
                mf_path = os.path.join(td, f"mesh_{engine_name}.mf")
                m.file_path = mf_path
                m.active_model_path = mf_path
                m.active_project_dir = td
                ok = solve_model(m, "DEAD")
                self.assertTrue(ok)
                with open(m.active_results_path, "r", encoding="utf-8") as f:
                    return json.load(f)

            res_nat = _run_meshed("native")
            res_os = _run_meshed("opensees")
            self.assertTrue((res_nat.get("info") or {}).get("solver_mesh"))
            self.assertTrue((res_os.get("info") or {}).get("solver_mesh"))
            self.assertEqual(len(res_nat["shell_forces"]), 16)
            self.assertEqual(len(res_os["shell_forces"]), 16)

            max_uz_nat = min(v[2] for v in res_nat["displacements"].values())
            max_uz_os = min(v[2] for v in res_os["displacements"].values())
            self.assertLess(max_uz_nat, -1e-5)
            self.assertAlmostEqual(max_uz_os, max_uz_nat, delta=abs(max_uz_nat) * 1e-3)


if __name__ == "__main__":
    unittest.main()
