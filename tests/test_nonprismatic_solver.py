import json
import math
import os
import sys
import tempfile
import unittest
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
LINEAR_STATIC_DIR = os.path.join(ROOT, "core", "solver", "linear_static")
if LINEAR_STATIC_DIR not in sys.path:
    sys.path.insert(0, LINEAR_STATIC_DIR)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.model import StructuralModel, LoadPattern, LoadCase, MemberLoad, NodalLoad, MassSource
from core.loads import MemberPointLoad
from core.properties import Material, NonprismaticSection, NonprismaticSegment, RectangularSection
from core.nonprismatic import (
    G_ACCEL,
    NONPRISMATIC_LAYOUT_DOMAIN,
    compute_nonprismatic_local_stiffness,
    compute_nonprismatic_lumped_mass,
    compute_nonprismatic_point_fef,
    compute_nonprismatic_varying_fef,
    get_nonprismatic_station_properties,
)
from core.solver.linear_static.element_library import (
    get_analytical_timoshenko_fef,
    get_exact_fef_via_stiffness,
    get_local_stiffness_matrix,
    get_varying_fef_via_integration,
)


def _exact_prismatic_varying_fef(L_clear, L_total, ri, rj, distances, w_vectors_local, mat, sec):
    """Exact full-precision 5-pt Gauss-Legendre integration of get_analytical_timoshenko_fef."""
    gp, gw = np.polynomial.legendre.leggauss(5)
    fef_local = np.zeros(12)
    F_ri = np.zeros(3)
    M_ri = np.zeros(3)
    F_rj = np.zeros(3)
    M_rj = np.zeros(3)
    rj_start = L_total - rj
    for i in range(len(distances) - 1):
        x_A, x_B = distances[i], distances[i + 1]
        w_A, w_B = w_vectors_local[i], w_vectors_local[i + 1]
        if x_B - x_A <= 1e-12:
            continue
        bps = sorted({x_A, x_B} | {b for b in (0.0, ri, rj_start, L_total) if x_A + 1e-12 < b < x_B - 1e-12})
        for j in range(len(bps) - 1):
            s0, s1 = bps[j], bps[j + 1]
            Ls = s1 - s0
            if Ls <= 1e-12:
                continue
            ws = w_A + ((s0 - x_A) / (x_B - x_A)) * (w_B - w_A)
            we = w_A + ((s1 - x_A) / (x_B - x_A)) * (w_B - w_A)
            mid = 0.5 * (s0 + s1)
            for pt, wt in zip(gp, gw):
                xm = 0.5 * Ls * pt + 0.5 * (s0 + s1)
                wx = ws + ((xm - s0) / Ls) * (we - ws)
                dP = wx * (0.5 * Ls * wt)
                if mid <= ri + 1e-12:
                    F_ri += dP
                    M_ri += np.cross(np.array([xm, 0.0, 0.0]), dP)
                elif mid >= rj_start - 1e-12:
                    F_rj += dP
                    M_rj += np.cross(np.array([-(L_total - xm), 0.0, 0.0]), dP)
                else:
                    fef_local += get_analytical_timoshenko_fef(L_clear, xm - ri, dP, mat, sec)
    return fef_local, F_ri, M_ri, F_rj, M_rj
from core.solver.linear_static.main_engine import run_linear_static_analysis
from core.solver.modal.modal_engine import run_modal_analysis
from core.solver.linear_static.data_manager import DataManager


def _sec_dict(sec: RectangularSection, zero_shear: bool = False):
    return {
        "mat_name": sec.material.name,
        "A_gross": sec.A,
        "A": sec.A,
        "J": sec.J,
        "I33": sec.I33,
        "I22": sec.I22,
        "As2": 0.0 if zero_shear else sec.Asy,
        "As3": 0.0 if zero_shear else sec.Asz,
        "mass_mod": 1.0,
        "weight_mod": 1.0,
    }


def _mat_dict(mat: Material):
    return {"E": mat.E, "G": mat.G, "rho": mat.density}


def _assemble_fine_prismatic_cantilever_tip_disp(segments, secs_map, mats_map, L, P_tip, M_tip, n_sub=400):
    """Independent reference: assemble N prismatic Timoshenko elements along [0, L] and solve tip disp."""
    n_nodes = n_sub + 1
    ndof = 6 * n_nodes
    K = np.zeros((ndof, ndof), dtype=float)
    dx = L / n_sub
    for i in range(n_sub):
        x_mid = (i + 0.5) * dx
        p = get_nonprismatic_station_properties(segments, secs_map, mats_map, L, x_mid)
        ke = get_local_stiffness_matrix(
            p["E"], p["G"], p["A"], p["J"], p["I22"], p["I33"], p["As2"], p["As3"], dx, L_tor=dx
        )
        dofs = slice(6 * i, 6 * (i + 2))
        K[dofs, dofs] += ke

    F = np.zeros(ndof, dtype=float)
    F[-6:-3] = P_tip
    F[-3:] = M_tip
    U = np.zeros(ndof, dtype=float)
    U[6:] = np.linalg.solve(K[6:, 6:], F[6:])
    return U[-6:]


def _assemble_fine_prismatic_fixed_fixed_udl(segments, secs_map, mats_map, L, w_vec, n_sub=400):
    """Independent reference: fixed-fixed beam under uniform w_vec = [wx, wy, wz]."""
    n_nodes = n_sub + 1
    ndof = 6 * n_nodes
    K = np.zeros((ndof, ndof), dtype=float)
    P_eq = np.zeros(ndof, dtype=float)
    dx = L / n_sub
    wx, wy, wz = w_vec
    fef_sub = np.array([
        -wx * dx / 2, -wy * dx / 2, -wz * dx / 2, 0.0, wz * dx**2 / 12, -wy * dx**2 / 12,
        -wx * dx / 2, -wy * dx / 2, -wz * dx / 2, 0.0, -wz * dx**2 / 12, wy * dx**2 / 12,
    ])
    for i in range(n_sub):
        x_mid = (i + 0.5) * dx
        p = get_nonprismatic_station_properties(segments, secs_map, mats_map, L, x_mid)
        ke = get_local_stiffness_matrix(
            p["E"], p["G"], p["A"], p["J"], p["I22"], p["I33"], p["As2"], p["As3"], dx, L_tor=dx
        )
        sl = slice(6 * i, 6 * (i + 2))
        K[sl, sl] += ke
        P_eq[sl] -= fef_sub

    free = slice(6, ndof - 6)
    U = np.zeros(ndof, dtype=float)
    U[free] = np.linalg.solve(K[free, free], P_eq[free])
    # End reactions = K @ U - P_eq at i (0..6) and j (-6..)
    R = K @ U - P_eq
    return np.concatenate([R[:6], R[-6:]])


class TestNonprismaticNativeSolver(unittest.TestCase):
    def setUp(self):
        self.mat = Material("C30", 3.2e10, 0.2, 24000.0, "Concrete")
        self.s_big = RectangularSection("B_80x90", self.mat, 0.80, 0.90)
        self.s_mid = RectangularSection("B_80x70", self.mat, 0.80, 0.70)
        self.s_small = RectangularSection("B_80x50", self.mat, 0.80, 0.50)
        self.s_wide = RectangularSection("B_40x70", self.mat, 0.40, 0.70)
        self.mats_map = {"C30": _mat_dict(self.mat)}
        self.secs_map = {
            "B_80x90": _sec_dict(self.s_big),
            "B_80x70": _sec_dict(self.s_mid),
            "B_80x50": _sec_dict(self.s_small),
            "B_40x70": _sec_dict(self.s_wide),
        }

    def test_exact_prismatic_stiffness_and_fef_regression_1e12(self):
        L_total = 6.5
        for zero_shear in (False, True):
            secs = {"S": _sec_dict(self.s_mid, zero_shear=zero_shear)}
            sec_ref = secs["S"]
            mat_ref = self.mats_map["C30"]

            for ri, rj, flex_i, flex_j in (
                (0.0, 0.0, 0.0, 0.0),
                (0.4, 0.6, 0.0, 0.0),
                (0.2, 0.3, 0.2, 0.3),  # partial rz_factor = 0.5 with eo_i=0.4, eo_j=0.6
            ):
                L_clear = L_total - ri - rj
                for segs in (
                    [NonprismaticSegment("S", "S", 1.0, "Proportional", "Linear", "Linear")],
                    [
                        NonprismaticSegment("S", "S", 1.0, "Absolute", "Cubic", "Parabolic"),
                        NonprismaticSegment("S", "S", 2.0, "Proportional", "Parabolic", "Cubic"),
                        NonprismaticSegment("S", "S", 1.0, "Absolute", "Linear", "Cubic"),
                    ],
                ):
                    k_ref = get_local_stiffness_matrix(
                        mat_ref["E"], mat_ref["G"], sec_ref["A"], sec_ref["J"],
                        sec_ref["I22"], sec_ref["I33"], sec_ref["As2"], sec_ref["As3"],
                        L_clear, L_tor=L_total,
                    )
                    k_np = compute_nonprismatic_local_stiffness(
                        segs, secs, self.mats_map, L_clear, ri=ri, rj=rj, flex_i=flex_i, flex_j=flex_j
                    )
                    np.testing.assert_allclose(k_np, k_ref, rtol=1e-12, atol=1e-12)

                    # Point force + point moment FEF regression
                    a = 0.37 * L_clear
                    P_loc = np.array([15000.0, -22000.0, -35000.0])
                    M_loc = np.array([4500.0, -8200.0, 6100.0])
                    fef_p_ref = get_exact_fef_via_stiffness(L_clear, a, P_loc, mat_ref, sec_ref, M_vec_local=M_loc)
                    fef_p_np = compute_nonprismatic_point_fef(
                        segs, secs, self.mats_map, L_clear, a, P_loc, M_vec_local=M_loc,
                        flex_i=flex_i, flex_j=flex_j,
                    )
                    np.testing.assert_allclose(fef_p_np, fef_p_ref, rtol=1e-12, atol=1e-12)

                    # Uniform distributed load FEF regression
                    w_loc = np.array([3000.0, -5000.0, -12000.0])
                    fef_u_ref = np.array([
                        -w_loc[0] * L_clear / 2, -w_loc[1] * L_clear / 2, -w_loc[2] * L_clear / 2,
                        0.0, w_loc[2] * L_clear**2 / 12, -w_loc[1] * L_clear**2 / 12,
                        -w_loc[0] * L_clear / 2, -w_loc[1] * L_clear / 2, -w_loc[2] * L_clear / 2,
                        0.0, -w_loc[2] * L_clear**2 / 12, w_loc[1] * L_clear**2 / 12,
                    ])
                    fef_u_np, _, _, _, _ = compute_nonprismatic_varying_fef(
                        segs, secs, self.mats_map, L_clear, L_total, ri, rj,
                        [0.0, L_total], [w_loc, w_loc], flex_i=flex_i, flex_j=flex_j,
                    )
                    np.testing.assert_allclose(fef_u_np, fef_u_ref, rtol=1e-12, atol=1e-12)

                    # Trapezoidal distributed load FEF regression
                    dists = [0.0, 0.25 * L_total, 0.75 * L_total, L_total]
                    w_vecs = [
                        np.array([1000.0, -2000.0, -4000.0]),
                        np.array([2500.0, -8000.0, -14000.0]),
                        np.array([1500.0, -6000.0, -10000.0]),
                        np.array([500.0, -1000.0, -3000.0]),
                    ]
                    fef_t_exact, Fri_ex, Mri_ex, Frj_ex, Mrj_ex = _exact_prismatic_varying_fef(
                        L_clear, L_total, ri, rj, dists, w_vecs, mat_ref, sec_ref
                    )
                    fef_t_ref, Fri_ref, Mri_ref, Frj_ref, Mrj_ref = get_varying_fef_via_integration(
                        L_clear, L_total, ri, rj, dists, w_vecs, mat_ref, sec_ref
                    )
                    fef_t_np, Fri_np, Mri_np, Frj_np, Mrj_np = compute_nonprismatic_varying_fef(
                        segs, secs, self.mats_map, L_clear, L_total, ri, rj, dists, w_vecs,
                        flex_i=flex_i, flex_j=flex_j,
                    )
                    # Exact match (1e-12) against full-precision Timoshenko analytical integration
                    np.testing.assert_allclose(fef_t_np, fef_t_exact, rtol=1e-12, atol=1e-12)
                    np.testing.assert_allclose(Fri_np, Fri_ex, rtol=1e-12, atol=1e-12)
                    np.testing.assert_allclose(Mri_np, Mri_ex, rtol=1e-12, atol=1e-12)
                    np.testing.assert_allclose(Frj_np, Frj_ex, rtol=1e-12, atol=1e-12)
                    np.testing.assert_allclose(Mrj_np, Mrj_ex, rtol=1e-12, atol=1e-12)
                    # Note: element_library.get_varying_fef_via_integration hardcodes 10-digit Gauss weights
                    # summing to 1.9999999999 (~5.3e-11 truncation error), so compare at 1e-10 there.
                    np.testing.assert_allclose(fef_t_np, fef_t_ref, rtol=1e-10, atol=1e-10)
                    np.testing.assert_allclose(Fri_np, Fri_ref, rtol=1e-10, atol=1e-10)
                    np.testing.assert_allclose(Mri_np, Mri_ref, rtol=1e-10, atol=1e-10)
                    np.testing.assert_allclose(Frj_np, Frj_ref, rtol=1e-10, atol=1e-10)
                    np.testing.assert_allclose(Mrj_np, Mrj_ref, rtol=1e-10, atol=1e-10)

    def test_matrix_properties_and_fine_subdivision_convergence(self):
        L = 6.0
        segs_cant = [NonprismaticSegment("B_80x90", "B_80x50", 1.0, "Proportional", "Cubic", "Linear")]
        k_np = compute_nonprismatic_local_stiffness(segs_cant, self.secs_map, self.mats_map, L)

        # Symmetry & positive semi-definite (6 zero rigid modes, 6 positive elastic modes)
        self.assertLess(np.linalg.norm(k_np - k_np.T) / np.linalg.norm(k_np), 1e-14)
        eigs = np.sort(np.linalg.eigvalsh(k_np))
        self.assertLess(np.max(np.abs(eigs[:6])) / eigs[-1], 1e-12)
        self.assertTrue(np.all(eigs[6:] > 0.0))

        # Tapered cantilever tip load vs 400-element fine prismatic FE mesh
        P_tip = np.array([100000.0, -40000.0, -80000.0])
        M_tip = np.array([15000.0, 25000.0, -18000.0])
        u_np = np.linalg.solve(k_np[6:12, 6:12], np.concatenate([P_tip, M_tip]))
        u_ref = _assemble_fine_prismatic_cantilever_tip_disp(
            segs_cant, self.secs_map, self.mats_map, L, P_tip, M_tip, n_sub=400
        )
        np.testing.assert_allclose(u_np, u_ref, rtol=1e-5, atol=1e-12)

        # Fixed-fixed haunched beam under UDL vs 400-element fine mesh
        segs_haunch = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.5, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x90", 1.5, "Absolute", "Cubic", "Linear"),
        ]
        w_vec = np.array([2000.0, -5000.0, -25000.0])
        fef_np, _, _, _, _ = compute_nonprismatic_varying_fef(
            segs_haunch, self.secs_map, self.mats_map, L, L, 0.0, 0.0, [0.0, L], [w_vec, w_vec]
        )
        fef_ref = _assemble_fine_prismatic_fixed_fixed_udl(
            segs_haunch, self.secs_map, self.mats_map, L, w_vec, n_sub=400
        )
        np.testing.assert_allclose(fef_np, fef_ref, rtol=1e-5, atol=1e-6)

    def test_etabs_axis_mapping(self):
        L = 5.0
        # Depth varies (h: 0.90 -> 0.50), width constant (0.80):
        # ETABS EI33 variation -> OpenCivil I22 (vertical DOFs 2, 4, 8, 10)
        s_lin = [NonprismaticSegment("B_80x90", "B_80x50", 1.0, "Proportional", "Linear", "Linear")]
        s_cub = [NonprismaticSegment("B_80x90", "B_80x50", 1.0, "Proportional", "Cubic", "Linear")]
        k_lin = compute_nonprismatic_local_stiffness(s_lin, self.secs_map, self.mats_map, L)
        k_cub = compute_nonprismatic_local_stiffness(s_cub, self.secs_map, self.mats_map, L)
        self.assertNotAlmostEqual(k_lin[2, 2], k_cub[2, 2])
        self.assertNotAlmostEqual(k_lin[4, 4], k_cub[4, 4])
        np.testing.assert_allclose(k_lin[np.ix_([1, 5, 7, 11], [1, 5, 7, 11])],
                                   k_cub[np.ix_([1, 5, 7, 11], [1, 5, 7, 11])], rtol=1e-14, atol=1e-14)

        # Width varies (b: 0.80 -> 0.40), depth constant (0.70):
        # ETABS EI22 variation -> OpenCivil I33 (horizontal DOFs 1, 5, 7, 11)
        w_lin = [NonprismaticSegment("B_80x70", "B_40x70", 1.0, "Proportional", "Linear", "Linear")]
        w_cub = [NonprismaticSegment("B_80x70", "B_40x70", 1.0, "Proportional", "Linear", "Cubic")]
        kw_lin = compute_nonprismatic_local_stiffness(w_lin, self.secs_map, self.mats_map, L)
        kw_cub = compute_nonprismatic_local_stiffness(w_cub, self.secs_map, self.mats_map, L)
        self.assertNotAlmostEqual(kw_lin[1, 1], kw_cub[1, 1])
        np.testing.assert_allclose(kw_lin[np.ix_([2, 4, 8, 10], [2, 4, 8, 10])],
                                   kw_cub[np.ix_([2, 4, 8, 10], [2, 4, 8, 10])], rtol=1e-14, atol=1e-14)

    def test_clear_span_rigid_zone_rule_self_weight_and_overflow(self):
        self.assertEqual(NONPRISMATIC_LAYOUT_DOMAIN, "clear_span")
        model = StructuralModel("HaunchRZ")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_mid)

        segs = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x90", 1.0, "Absolute", "Cubic", "Linear"),
        ]
        np_sec = NonprismaticSection("Haunch", self.mat, segs, sections_map=model.sections)
        model.add_section(np_sec)

        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(8.0, 0.0, 0.0)
        n1.restraints = [True] * 6
        n2.restraints = [True] * 6
        el = model.add_element(n1, n2, np_sec)
        el.end_offset_i = 0.5
        el.end_offset_j = 0.5
        el.rigid_zone_factor = 1.0  # L_clear = 7.0 m -> 1.0 m haunch + 5.0 m mid + 1.0 m haunch

        model.load_patterns["DEAD"] = LoadPattern("DEAD", "Dead", self_weight_multiplier=1.0)
        lc = LoadCase("DEAD", "Linear Static")
        lc.loads = [("DEAD", 1.0)]
        model.load_cases["DEAD"] = lc

        # Expected total weight:
        # rigid zones: 0.5*A_big + 0.5*A_big = 1.0 * 0.72 = 0.72 m^3
        # haunches: 2 * 1.0 * 0.5*(0.72 + 0.56) = 1.28 m^3
        # mid span: 5.0 * 0.56 = 2.80 m^3
        # total volume = 4.80 m^3 -> W = 4.80 * 24000 = 115200 N
        expected_W = (1.0 * 0.72 + 2.0 * 0.64 + 5.0 * 0.56) * 24000.0

        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "haunch_rz.mf")
            res_path = os.path.join(tmp, "haunch_rz_DEAD_results.json")
            mat_path = os.path.join(tmp, "haunch_rz_DEAD_matrices.json")
            model.save_to_file(mf_path)

            ok = run_linear_static_analysis(mf_path, res_path, "DEAD")
            self.assertTrue(ok)
            with open(res_path, "r", encoding="utf-8") as f:
                res = json.load(f)
            self.assertAlmostEqual(res["base_reaction"]["Fz"], expected_W, places=6)
            # Symmetric beam -> equal end reactions
            self.assertAlmostEqual(res["reactions"]["1"][2], 0.5 * expected_W, places=6)
            self.assertAlmostEqual(res["reactions"]["2"][2], 0.5 * expected_W, places=6)

            # MemberAnalyzer station recovery must match end forces at both faces
            from app.dialogs.spy_dialogs import MemberAnalyzer
            model.results = res
            model.has_results = True
            ma = MemberAnalyzer(el, model, num_stations=21, matrices_path=mat_path, results_dict=res)
            self.assertTrue(ma.forces_loaded)
            self.assertAlmostEqual(ma.M2[0], ma.end_forces[4], places=4)
            self.assertAlmostEqual(ma.M2[-1], -ma.end_forces[10], places=4)
            self.assertAlmostEqual(ma.V3[0], -ma.end_forces[2], places=4)
            self.assertAlmostEqual(ma.V3[-1], ma.end_forces[8], places=4)

            # Also verify partial (rz=0.5) and zero (rz=0.0) rigid_zone_factor preserve exact
            # geometric clear-span self-weight and produce matching Native vs OpenSees results
            from core.opensees_port.OS_OP import run_opensees_linear_static
            end_m_by_rz = {}
            for rz_val in (0.0, 0.5, 1.0):
                el.rigid_zone_factor = rz_val
                mf_rz = os.path.join(tmp, f"haunch_rz_{int(rz_val*10)}.mf")
                nat_rz = os.path.join(tmp, f"haunch_rz_{int(rz_val*10)}_nat.json")
                os_rz = os.path.join(tmp, f"haunch_rz_{int(rz_val*10)}_os.json")
                model.save_to_file(mf_rz)
                self.assertTrue(run_linear_static_analysis(mf_rz, nat_rz, "DEAD"))
                with open(mf_rz, "r", encoding="utf-8") as f:
                    raw_rz = json.load(f)
                self.assertTrue(run_opensees_linear_static(raw_rz, os_rz, "DEAD"))
                with open(nat_rz, "r", encoding="utf-8") as f:
                    rn = json.load(f)
                with open(os_rz, "r", encoding="utf-8") as f:
                    ro = json.load(f)
                self.assertAlmostEqual(rn["base_reaction"]["Fz"], expected_W, places=6)
                self.assertAlmostEqual(ro["base_reaction"]["Fz"], expected_W, places=4)
                m_nat = abs(rn["reactions"]["1"][4])
                m_os = abs(ro["reactions"]["1"][4])
                self.assertLess(abs(m_os - m_nat) / m_nat, 5e-3)
                end_m_by_rz[rz_val] = m_nat
            self.assertLess(end_m_by_rz[0.0], end_m_by_rz[0.5])
            self.assertLess(end_m_by_rz[0.5], end_m_by_rz[1.0])

            # Overflow error: end offsets leave L_np = 1.5 m < 2.0 m absolute haunches
            el.rigid_zone_factor = 1.0
            el.end_offset_i = 3.5
            el.end_offset_j = 3.0
            mf_bad = os.path.join(tmp, "haunch_overflow.mf")
            model.save_to_file(mf_bad)
            dm_bad = DataManager(mf_bad)
            with self.assertRaises(Exception) as ctx:
                dm_bad.process_all("DEAD")
            self.assertEqual(getattr(ctx.exception, "error_code", None), "E210")

    def test_releases_and_cardinal_top_center(self):
        model = StructuralModel("RelCard")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_small)
        np_sec = NonprismaticSection(
            "Taper",
            self.mat,
            [NonprismaticSegment("B_80x90", "B_80x50", 1.0, "Proportional", "Cubic", "Linear")],
            sections_map=model.sections,
        )
        model.add_section(np_sec)

        # Cantilever with cardinal = 8 (Top Center) under axial tip tension P = 100 kN at node 2
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(5.0, 0.0, 0.0)
        n1.restraints = [True] * 6
        el = model.add_element(n1, n2, np_sec)
        el.cardinal_point = 8  # Top Center -> centroid sits below reference line at -h/2

        model.load_patterns["LIVE"] = LoadPattern("LIVE", "Live", self_weight_multiplier=0.0)
        model.loads.append(NodalLoad(n2.id, "LIVE", fx=100000.0))
        lc = LoadCase("LIVE", "Linear Static")
        lc.loads = [("LIVE", 1.0)]
        model.load_cases["LIVE"] = lc

        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "card8.mf")
            res_path = os.path.join(tmp, "card8_LIVE_results.json")
            model.save_to_file(mf_path)
            self.assertTrue(run_linear_static_analysis(mf_path, res_path, "LIVE"))
            with open(res_path, "r", encoding="utf-8") as f:
                res = json.load(f)
            # Global reaction at support balances axial load & produces zero external net moment about node 1
            self.assertAlmostEqual(res["reactions"]["1"][0], -100000.0, places=5)
            self.assertAlmostEqual(res["reactions"]["1"][4], 0.0, places=5)
            # Because Top Center shifts centroid down by -0.45 at i and -0.25 at j, axial load induces vertical tip deflection!
            self.assertNotAlmostEqual(res["displacements"]["2"][2], 0.0, places=6)

        # Simply supported with moment releases at both ends under UDL -> zero end moments
        model2 = StructuralModel("PinnedNP")
        model2.add_material(self.mat)
        model2.add_section(self.s_big)
        model2.add_section(self.s_small)
        model2.add_section(np_sec)
        a1 = model2.add_node(0.0, 0.0, 0.0)
        a2 = model2.add_node(6.0, 0.0, 0.0)
        a1.restraints = [True] * 6
        a2.restraints = [True] * 6
        e_pin = model2.add_element(a1, a2, np_sec)
        e_pin.releases_i = [False, False, False, False, True, True]
        e_pin.releases_j = [False, False, False, False, True, True]
        model2.load_patterns["LIVE"] = LoadPattern("LIVE", "Live", self_weight_multiplier=0.0)
        model2.loads.append(MemberLoad(e_pin.id, "LIVE", wz=-10000.0, coord_system="Global"))
        lc2 = LoadCase("LIVE", "Linear Static")
        lc2.loads = [("LIVE", 1.0)]
        model2.load_cases["LIVE"] = lc2

        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "pin.mf")
            res_path = os.path.join(tmp, "pin_LIVE_results.json")
            model2.save_to_file(mf_path)
            self.assertTrue(run_linear_static_analysis(mf_path, res_path, "LIVE"))
            with open(res_path, "r", encoding="utf-8") as f:
                res = json.load(f)
            self.assertAlmostEqual(res["reactions"]["1"][4], 0.0, places=4)
            self.assertAlmostEqual(res["reactions"]["2"][4], 0.0, places=4)
            self.assertAlmostEqual(res["base_reaction"]["Fz"], 60000.0, places=5)

    def test_asymmetric_lumped_mass_and_modal(self):
        L = 5.0
        segs = [NonprismaticSegment("B_80x90", "B_80x50", 1.0, "Proportional", "Cubic", "Linear")]
        m_i, m_j = compute_nonprismatic_lumped_mass(segs, self.secs_map, self.mats_map, L, L, 0.0, 0.0)
        # Exact total mass: 0.5*(0.72 + 0.40) * 5.0 * (24000 / 9.80665)
        expected_tot = 0.5 * (0.72 + 0.40) * L * (24000.0 / G_ACCEL)
        self.assertAlmostEqual(m_i + m_j, expected_tot, places=8)
        self.assertGreater(m_i, m_j)  # Heavier at i-end (B_80x90)

        # End-to-end modal analysis on tapered cantilever
        model = StructuralModel("ModalNP")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_small)
        np_sec = NonprismaticSection("Taper", self.mat, segs, sections_map=model.sections)
        model.add_section(np_sec)

        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(L, 0.0, 0.0)
        n1.restraints = [True] * 6
        model.add_element(n1, n2, np_sec)

        ms = MassSource("MSSSRC1")
        ms.include_self_mass = True
        ms.include_patterns = False
        ms.include_nodal_mass = True
        model.mass_sources["MSSSRC1"] = ms
        lc_m = LoadCase("MODAL", "Modal")
        lc_m.num_modes = 3
        lc_m.mass_source = "MSSSRC1"
        model.load_cases["MODAL"] = lc_m

        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "modal_np.mf")
            res_path = os.path.join(tmp, "modal_np_MODAL_results.json")
            model.save_to_file(mf_path)
            ok = run_modal_analysis(mf_path, res_path, "MODAL")
            self.assertTrue(ok)
            with open(res_path, "r", encoding="utf-8") as f:
                res = json.load(f)
            periods = [row["T"] for row in res.get("tables", {}).get("periods", [])]
            self.assertGreaterEqual(len(periods), 2)
            self.assertGreater(periods[0], 0.0)
            # Tip vertical flexibility + tip lumped mass -> analytical fundamental period check!
            k_np = compute_nonprismatic_local_stiffness(segs, self.secs_map, self.mats_map, L)
            # Tip vertical stiffness k_eff = 1 / (K_tip^-1)[2,2]
            f_tip = np.linalg.inv(k_np[6:12, 6:12])
            k_z_tip = 1.0 / f_tip[2, 2]
            k_y_tip = 1.0 / f_tip[1, 1]
            T_z_exact = 2.0 * math.pi * math.sqrt(m_j / k_z_tip)
            T_y_exact = 2.0 * math.pi * math.sqrt(m_j / k_y_tip)
            self.assertAlmostEqual(periods[0], max(T_z_exact, T_y_exact), places=6)
            self.assertAlmostEqual(periods[1], min(T_z_exact, T_y_exact), places=6)


class TestNonprismaticOpenSeesSolver(unittest.TestCase):
    def setUp(self):
        self.mat = Material("C30", 3.2e10, 0.2, 24000.0, "Concrete")
        self.s_big = RectangularSection("B_80x90", self.mat, 0.80, 0.90)
        self.s_mid = RectangularSection("B_80x70", self.mat, 0.80, 0.70)
        self.s_small = RectangularSection("B_80x50", self.mat, 0.80, 0.50)

    def _build_tapered_cantilever(self, cardinal_point=10, add_tip_load=True, add_modal=True):
        model = StructuralModel("OS_CantNP")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_small)
        segs = [NonprismaticSegment("B_80x90", "B_80x50", 1.0, "Proportional", "Cubic", "Linear")]
        np_sec = NonprismaticSection("Taper", self.mat, segs, sections_map=model.sections)
        model.add_section(np_sec)

        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(6.0, 0.0, 0.0)
        n1.restraints = [True] * 6
        el = model.add_element(n1, n2, np_sec)
        el.cardinal_point = cardinal_point

        model.load_patterns["DEAD"] = LoadPattern("DEAD", "Dead", self_weight_multiplier=1.0)
        if add_tip_load:
            model.loads.append(NodalLoad(n2.id, "DEAD", fx=50000.0, fy=-20000.0, fz=-80000.0))
        lc = LoadCase("DEAD", "Linear Static")
        lc.loads = [("DEAD", 1.0)]
        model.load_cases["DEAD"] = lc

        if add_modal:
            ms = MassSource("MSSSRC1")
            ms.include_self_mass = True
            ms.include_patterns = False
            ms.include_nodal_mass = True
            model.mass_sources["MSSSRC1"] = ms
            lc_m = LoadCase("MODAL", "Modal")
            lc_m.num_modes = 3
            lc_m.mass_source = "MSSSRC1"
            model.load_cases["MODAL"] = lc_m
        return model, el

    def _build_haunched_fixed_beam(self):
        model = StructuralModel("OS_HaunchNP")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_mid)
        segs = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x90", 1.0, "Absolute", "Cubic", "Linear"),
        ]
        np_sec = NonprismaticSection("Haunch", self.mat, segs, sections_map=model.sections)
        model.add_section(np_sec)

        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(8.0, 0.0, 0.0)
        n1.restraints = [True] * 6
        n2.restraints = [True] * 6
        el = model.add_element(n1, n2, np_sec)
        el.end_offset_i = 0.5
        el.end_offset_j = 0.5
        el.rigid_zone_factor = 1.0

        model.load_patterns["DEAD"] = LoadPattern("DEAD", "Dead", self_weight_multiplier=1.0)
        model.loads.append(MemberLoad(el.id, "DEAD", wz=-25000.0, coord_system="Global"))
        lc = LoadCase("DEAD", "Linear Static")
        lc.loads = [("DEAD", 1.0)]
        model.load_cases["DEAD"] = lc
        return model, el

    def test_opensees_linear_static_cantilever_and_cardinal_top_center(self):
        from core.opensees_port.OS_OP import run_opensees_linear_static
        for cp in (10, 8):
            model, _ = self._build_tapered_cantilever(cardinal_point=cp, add_tip_load=True, add_modal=False)
            with tempfile.TemporaryDirectory() as tmp:
                mf_path = os.path.join(tmp, f"cant_cp{cp}.mf")
                nat_path = os.path.join(tmp, f"nat_cp{cp}.json")
                os_path = os.path.join(tmp, f"os_cp{cp}.json")
                model.save_to_file(mf_path)
                self.assertTrue(run_linear_static_analysis(mf_path, nat_path, "DEAD"))
                with open(mf_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                self.assertTrue(run_opensees_linear_static(raw, os_path, "DEAD"))
                with open(nat_path, "r", encoding="utf-8") as f:
                    res_nat = json.load(f)
                with open(os_path, "r", encoding="utf-8") as f:
                    res_os = json.load(f)
                # Exact force equilibrium (Fx, Fy, Fz) & O(1/N^2) self-weight moment accuracy (0.013% at N=16)
                np.testing.assert_allclose(
                    res_os["reactions"]["1"][:3], res_nat["reactions"]["1"][:3], rtol=1e-6, atol=1e-4
                )
                np.testing.assert_allclose(
                    res_os["reactions"]["1"][3:], res_nat["reactions"]["1"][3:], rtol=5e-4, atol=1e-2
                )
                # Discretized tip displacements close to exact native (N=16 -> < 0.2%)
                u_nat = np.array(res_nat["displacements"]["2"])
                u_os = np.array(res_os["displacements"]["2"])
                rel_err = np.linalg.norm(u_os - u_nat) / np.linalg.norm(u_nat)
                self.assertLess(rel_err, 5e-3)

    def test_opensees_haunched_beam_rigid_zones_and_force_recovery(self):
        from core.opensees_port.OS_OP import run_opensees_linear_static
        from core.opensees_port.os_force_recovery import recover_member_forces
        model, el = self._build_haunched_fixed_beam()
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "haunch.mf")
            nat_path = os.path.join(tmp, "nat.json")
            os_path = os.path.join(tmp, "os.json")
            model.save_to_file(mf_path)
            self.assertTrue(run_linear_static_analysis(mf_path, nat_path, "DEAD"))
            with open(mf_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self.assertTrue(run_opensees_linear_static(raw, os_path, "DEAD"))
            with open(nat_path, "r", encoding="utf-8") as f:
                res_nat = json.load(f)
            with open(os_path, "r", encoding="utf-8") as f:
                res_os = json.load(f)

            # Exact total vertical reaction (UDL + varying self-weight + rigid zones)
            self.assertAlmostEqual(
                res_os["base_reaction"]["Fz"], res_nat["base_reaction"]["Fz"], places=4
            )
            # End fixed-end moments close to exact native (< 0.2% with N=16)
            m_nat = res_nat["reactions"]["1"][4]
            m_os = res_os["reactions"]["1"][4]
            self.assertLess(abs(m_os - m_nat) / abs(m_nat), 5e-3)

            # Force recovery stitches all sub-elements cleanly across the clear span [0.5, 7.5]
            rec = res_os["opensees_forces"][str(el.id)]
            rec_out = recover_member_forces(rec, num_stations=21)
            stations = rec_out["stations"]
            self.assertAlmostEqual(float(stations[0]), 0.5, places=6)
            self.assertAlmostEqual(float(stations[-1]), 7.5, places=6)
            self.assertAlmostEqual(float(rec_out["L_clear"]), 7.0, places=6)
            self.assertGreater(len(rec["segments"]), 2)

    def test_opensees_modal_and_discretization_convergence_study(self):
        from core.opensees_port.OS_OP import OpenCivilToOpenSees
        model_c, _ = self._build_tapered_cantilever(cardinal_point=10, add_tip_load=True, add_modal=True)
        model_h, _ = self._build_haunched_fixed_beam()

        with tempfile.TemporaryDirectory() as tmp:
            mf_c = os.path.join(tmp, "conv_cant.mf")
            mf_c_os = os.path.join(tmp, "conv_cant_os.mf")
            nat_c_s = os.path.join(tmp, "nat_c_s.json")
            nat_c_m = os.path.join(tmp, "nat_c_m.json")
            os_c_m = os.path.join(tmp, "os_c_m.json")
            mf_h = os.path.join(tmp, "conv_haunch.mf")
            nat_h_s = os.path.join(tmp, "nat_h_s.json")

            model_c.save_to_file(mf_c)
            model_c.analysis_engine = "opensees"
            model_c.save_to_file(mf_c_os)
            model_h.save_to_file(mf_h)

            self.assertTrue(run_linear_static_analysis(mf_c, nat_c_s, "DEAD"))
            self.assertTrue(run_modal_analysis(mf_c, nat_c_m, "MODAL"))
            self.assertTrue(run_modal_analysis(mf_c_os, os_c_m, "MODAL"))
            self.assertTrue(run_linear_static_analysis(mf_h, nat_h_s, "DEAD"))

            with open(nat_c_s, "r", encoding="utf-8") as f:
                r_nat_c = json.load(f)
            with open(nat_c_m, "r", encoding="utf-8") as f:
                r_nat_m = json.load(f)
            with open(os_c_m, "r", encoding="utf-8") as f:
                r_os_m = json.load(f)
            with open(nat_h_s, "r", encoding="utf-8") as f:
                r_nat_h = json.load(f)
            with open(mf_c, "r", encoding="utf-8") as f:
                raw_c = json.load(f)
            with open(mf_h, "r", encoding="utf-8") as f:
                raw_h = json.load(f)

            uz_nat = r_nat_c["displacements"]["2"][2]
            my_nat = r_nat_h["reactions"]["1"][4]
            T1_nat = r_nat_m["tables"]["periods"][0]["T"]
            T1_os_engine = r_os_m["tables"]["periods"][0]["T"]
            self.assertLess(abs(T1_os_engine - T1_nat) / T1_nat, 5e-3)

            err_uz_list, err_my_list, err_T1_list = [], [], []
            print("\n--- OpenSees vs Native Nonprismatic Discretization Convergence ---")
            print(f"{'N/seg':>6} | {'Cantilever uz err%':>18} | {'Haunch M1 err%':>15} | {'Modal T1 err%':>14}")
            for n_sub in (4, 8, 16, 32):
                conv_c = OpenCivilToOpenSees(raw_c)
                conv_c.NONPRISMATIC_SUB_PER_SEG = n_sub
                conv_c.build_model("DEAD")
                self.assertEqual(conv_c.run_linear_static("DEAD"), 0)
                res_cs = conv_c.get_results_dict()
                uz_os = res_cs["displacements"][2][2]

                conv_cm = OpenCivilToOpenSees(raw_c)
                conv_cm.NONPRISMATIC_SUB_PER_SEG = n_sub
                conv_cm.build_model("MODAL")
                periods_os = conv_cm.run_modal("MODAL")
                T1_os = periods_os[0]

                conv_h = OpenCivilToOpenSees(raw_h)
                conv_h.NONPRISMATIC_SUB_PER_SEG = n_sub
                conv_h.build_model("DEAD")
                self.assertEqual(conv_h.run_linear_static("DEAD"), 0)
                res_hs = conv_h.get_results_dict()
                my_os = res_hs["reactions"][1][4]

                e_uz = abs(uz_os - uz_nat) / abs(uz_nat)
                e_my = abs(my_os - my_nat) / abs(my_nat)
                e_T1 = abs(T1_os - T1_nat) / abs(T1_nat)
                err_uz_list.append(e_uz)
                err_my_list.append(e_my)
                err_T1_list.append(e_T1)
                print(f"{n_sub:>6} | {e_uz * 100:>17.5f}% | {e_my * 100:>14.5f}% | {e_T1 * 100:>13.5f}%")

            # Monotone convergence with increasing N (O(1/N^2) midpoint rule)
            self.assertLess(err_uz_list[-1], err_uz_list[0])
            self.assertLess(err_my_list[-1], err_my_list[0])
            self.assertLess(err_T1_list[-1], err_T1_list[0])
            self.assertLess(err_uz_list[-1], 5e-4)
            self.assertLess(err_my_list[-1], 5e-4)
            self.assertLess(err_T1_list[-1], 5e-4)

    def test_opensees_python_export_bundles_nonprismatic_cleanly(self):
        from core.opensees_port.python_export import export_opensees_package
        model, _ = self._build_tapered_cantilever(cardinal_point=8, add_tip_load=True, add_modal=True)
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "exp_np.mf")
            out_dir = os.path.join(tmp, "bundle")
            model.save_to_file(mf_path)
            with open(mf_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            manifest = export_opensees_package(raw, out_dir)
            self.assertEqual(manifest["warnings"], [])
            self.assertIn("runtime/core/nonprismatic.py", manifest["runtime_files"])
            self.assertTrue(os.path.isfile(os.path.join(out_dir, "runtime", "core", "nonprismatic.py")))


if __name__ == "__main__":
    unittest.main()
