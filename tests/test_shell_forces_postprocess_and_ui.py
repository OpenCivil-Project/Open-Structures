"""
Tests for Shell Forces/Stresses Post-Processing, Multi-Engine Recovery,
DisplayShellForcesDialog, AnalysisResultsDialog Shell Tabs, & Live 3D
Pure-Shell Time History Animation.
"""
import copy
import json
import math
import os
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.model import LoadCase, StructuralModel
from core.properties import Material, ShellSection
from core.shell_postprocess import (
    E_GP_TO_CORNER,
    SHELL_FORCE_COMPONENTS,
    SHELL_STRESS_COMPONENTS,
    apply_joint_averaging,
    build_joint_averaging_map,
    build_subquad_template,
    combine_shell_forces_directional,
    combine_shell_forces_envelope,
    combine_shell_forces_linear,
    compute_shell_contour_field,
    eval_bilinear_weights,
    evaluate_gp_record_component,
    evaluate_gp_record_stresses,
    extrapolate_gp_to_corners,
    inverse_bilinear_quad_2d,
    shell_component_unit_info,
)
from core.solver.RSA.rsa_engine import RSAEngine
from core.solver.combo_engine import compute_load_combinations
from core.solver.linear_static.nonlinear_engine import run_nonlinear_analysis
from core.solver.modal.modal_engine import run_modal_analysis
from core.opensees_port.OS_OP import run_opensees_nonlinear_static
from core.units import UnitConverter


def _build_two_slab_plus_wall_model():
    """2 coplanar horizontal slab quads (areas 1 & 2) + 1 orthogonal vertical wall quad (area 3)."""
    m = StructuralModel("ShellPostTest")
    mat = Material("C30", E=3.0e10, nu=0.2, density=24000.0, mat_type="Concrete")
    m.add_material(mat)
    sec_slab = ShellSection("SLAB", mat, membrane_thickness=0.2, bending_thickness=0.2, shell_type="Shell - Thin")
    sec_wall = ShellSection("WALL", mat, membrane_thickness=0.25, bending_thickness=0.25, shell_type="Shell - Thin")
    m.add_area_section(sec_slab)
    m.add_area_section(sec_wall)

    n1 = m.add_node(0.0, 0.0, 0.0)
    n2 = m.add_node(2.0, 0.0, 0.0)
    n3 = m.add_node(2.0, 2.0, 0.0)
    n4 = m.add_node(0.0, 2.0, 0.0)
    n5 = m.add_node(4.0, 0.0, 0.0)
    n6 = m.add_node(4.0, 2.0, 0.0)
    n7 = m.add_node(2.0, 0.0, 3.0)
    n8 = m.add_node(2.0, 2.0, 3.0)

    a1 = m.add_area_element([n1, n2, n3, n4], sec_slab)
    a2 = m.add_area_element([n2, n5, n6, n3], sec_slab)
    a3 = m.add_area_element([n2, n3, n8, n7], sec_wall)
    return m, (a1, a2, a3)


class TestShellPostprocessMathAndUnits(unittest.TestCase):
    def test_all_resultant_and_stress_components_closed_form(self):
        rec = {
            "xyz": [1.0, 2.0, 0.0],
            "F11": 200_000.0, "F22": -100_000.0, "F12": 60_000.0,
            "M11": 40_000.0, "M22": 10_000.0, "M12": -15_000.0,
            "V13": 30_000.0, "V23": 40_000.0,
        }
        # Principal membrane forces
        favg = 0.5 * (200_000.0 - 100_000.0)
        frad = math.hypot(150_000.0, 60_000.0)
        self.assertAlmostEqual(evaluate_gp_record_component(rec, "Fmax"), favg + frad, places=6)
        self.assertAlmostEqual(evaluate_gp_record_component(rec, "Fmin"), favg - frad, places=6)
        # Principal moments
        mavg = 0.5 * (40_000.0 + 10_000.0)
        mrad = math.hypot(15_000.0, -15_000.0)
        self.assertAlmostEqual(evaluate_gp_record_component(rec, "Mmax"), mavg + mrad, places=6)
        self.assertAlmostEqual(evaluate_gp_record_component(rec, "Mmin"), mavg - mrad, places=6)
        # Resultant shear
        self.assertAlmostEqual(evaluate_gp_record_component(rec, "Vmax"), 50_000.0, places=6)

        # Stresses at Top (+t/2), Bottom (-t/2), Middle (0) for tm = tb = 0.2 m
        tm = tb = 0.2
        st_top = evaluate_gp_record_stresses(rec, face="Top", tm=tm, tb=tb)
        st_bot = evaluate_gp_record_stresses(rec, face="Bottom", tm=tm, tb=tb)
        st_mid = evaluate_gp_record_stresses(rec, face="Middle", tm=tm, tb=tb)

        s11_mem = 200_000.0 / 0.2
        s11_bend = 6.0 * 40_000.0 / (0.2 ** 2)
        self.assertAlmostEqual(st_top["S11"], s11_mem + s11_bend, places=4)
        self.assertAlmostEqual(st_bot["S11"], s11_mem - s11_bend, places=4)
        self.assertAlmostEqual(st_mid["S11"], s11_mem, places=4)
        expected_svm = math.sqrt(
            st_top["S11"] ** 2 - st_top["S11"] * st_top["S22"] + st_top["S22"] ** 2 + 3.0 * st_top["S12"] ** 2
        )
        self.assertAlmostEqual(st_top["SVM"], expected_svm, places=4)

        for comp in SHELL_FORCE_COMPONENTS:
            self.assertTrue(math.isfinite(evaluate_gp_record_component(rec, comp)))
        for comp in SHELL_STRESS_COMPONENTS:
            self.assertTrue(math.isfinite(evaluate_gp_record_component(rec, comp, face="Top", tm=tm, tb=tb)))

    def test_unit_conversions(self):
        u_kn_m = UnitConverter()
        u_kn_m.set_unit_system("kN, m, C")
        s_f, lbl_f = shell_component_unit_info("F11", u_kn_m)
        s_m, lbl_m = shell_component_unit_info("M11", u_kn_m)
        s_s, lbl_s = shell_component_unit_info("SVM", u_kn_m)
        self.assertAlmostEqual(s_f, 1e-3)
        self.assertEqual(lbl_f, "kN/m")
        self.assertAlmostEqual(s_m, 1e-3)
        self.assertEqual(lbl_m, "kN\u00b7m/m")
        self.assertAlmostEqual(s_s, 1e-3)
        self.assertEqual(lbl_s, "kN/m\u00b2")

        u_n_mm = UnitConverter()
        u_n_mm.set_unit_system("N, mm, C")
        self.assertAlmostEqual(shell_component_unit_info("F11", u_n_mm)[0], 1e-3)
        self.assertAlmostEqual(shell_component_unit_info("M11", u_n_mm)[0], 1.0)
        self.assertAlmostEqual(shell_component_unit_info("SVM", u_n_mm)[0], 1e-6)

        u_kip_in = UnitConverter()
        u_kip_in.set_unit_system("kip, in, F")
        _, lbl_ksi = shell_component_unit_info("S11", u_kip_in)
        self.assertEqual(lbl_ksi, "ksi")

    def test_gauss_to_corner_extrapolation_exact_on_bilinear_field(self):
        gp = 1.0 / math.sqrt(3.0)
        gp_pts = [(-gp, -gp), (gp, -gp), (gp, gp), (-gp, gp)]
        corners = [(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)]
        f = lambda r, s: 12.5 - 3.2 * r + 4.7 * s + 1.9 * r * s
        gp_vals = np.array([[f(r, s) for (r, s) in gp_pts]])
        extrap = extrapolate_gp_to_corners(gp_vals, component="M11")[0]
        expected = np.array([f(r, s) for (r, s) in corners])
        np.testing.assert_allclose(extrap, expected, atol=1e-13)

    def test_smart_joint_averaging_and_subquad_refinement(self):
        m, (a1, a2, a3) = _build_two_slab_plus_wall_model()
        # Area 1 has M11=10 kN*m/m, Area 2 has M11=20 kN*m/m, Orthogonal Wall Area 3 has M11=1000 kN*m/m
        def _const_gp(val):
            return [{"xyz": [0.0, 0.0, 0.0], "F11": 0.0, "F22": 0.0, "F12": 0.0,
                     "M11": val, "M22": 0.0, "M12": 0.0, "V13": 0.0, "V23": 0.0} for _ in range(4)]

        res = {"shell_forces": {str(a1.id): _const_gp(10_000.0), str(a2.id): _const_gp(20_000.0), str(a3.id): _const_gp(1_000_000.0)}}
        u = UnitConverter()
        u.set_unit_system("kN, m, C")

        # Unaveraged: each area keeps its exact value
        f_unavg = compute_shell_contour_field(m, res, {"component": "M11", "averaging": False, "refinement": 1}, units=u)
        np.testing.assert_allclose(f_unavg["corners_by_id"][a1.id], [10.0] * 4, atol=1e-10)
        np.testing.assert_allclose(f_unavg["corners_by_id"][a2.id], [20.0] * 4, atol=1e-10)
        np.testing.assert_allclose(f_unavg["corners_by_id"][a3.id], [1000.0] * 4, atol=1e-10)

        # Averaged: shared slab joints (n2, n3) average to 15.0; wall stays 1000.0 (NOT smeared!)
        f_avg = compute_shell_contour_field(m, res, {"component": "M11", "averaging": True, "refinement": 4}, units=u)
        np.testing.assert_allclose(f_avg["corners_by_id"][a1.id], [10.0, 15.0, 15.0, 10.0], atol=1e-10)
        np.testing.assert_allclose(f_avg["corners_by_id"][a2.id], [15.0, 20.0, 20.0, 15.0], atol=1e-10)
        np.testing.assert_allclose(f_avg["corners_by_id"][a3.id], [1000.0] * 4, atol=1e-10)

        # Sub-quad templates 1x1, 2x2, 4x4
        for k, exp_v, exp_f in ((1, 5, 4), (2, 13, 16), (4, 41, 64)):
            W, F = build_subquad_template(k)
            self.assertEqual(W.shape, (exp_v, 4))
            self.assertEqual(F.shape, (exp_f, 3))
            np.testing.assert_allclose(W.sum(axis=1), 1.0, atol=1e-6)

        # Inverse bilinear mapping for hover cursor readout
        quad_2d = np.array([[100.0, 200.0], [300.0, 210.0], [290.0, 420.0], [110.0, 400.0]])
        r_true, s_true = 0.35, -0.45
        pt = eval_bilinear_weights(r_true, s_true) @ quad_2d
        r_est, s_est = inverse_bilinear_quad_2d(pt[0], pt[1], quad_2d)
        self.assertAlmostEqual(r_est, r_true, places=8)
        self.assertAlmostEqual(s_est, s_true, places=8)

    def test_combo_and_rsa_shell_force_combination_preserves_xyz(self):
        sf_a = {"1": [{"xyz": [0.5, 0.5, 3.0], "F11": 100.0, "F22": 50.0, "F12": 0.0, "M11": 10.0, "M22": 20.0, "M12": 0.0, "V13": 5.0, "V23": 0.0}]}
        sf_b = {"1": [{"xyz": [0.5, 0.5, 3.0], "F11": -40.0, "F22": 20.0, "F12": 10.0, "M11": 30.0, "M22": -5.0, "M12": 2.0, "V13": -2.0, "V23": 4.0}]}

        acc = {}
        combine_shell_forces_linear(acc, sf_a, 1.2)
        combine_shell_forces_linear(acc, sf_b, 1.6)
        self.assertEqual(acc["1"][0]["xyz"], [0.5, 0.5, 3.0])
        self.assertAlmostEqual(acc["1"][0]["F11"], 1.2 * 100.0 + 1.6 * (-40.0))
        self.assertAlmostEqual(acc["1"][0]["M11"], 1.2 * 10.0 + 1.6 * 30.0)

        hi, lo = {}, {}
        combine_shell_forces_envelope(hi, lo, sf_a, 1.0)
        combine_shell_forces_envelope(hi, lo, sf_b, 1.0)
        self.assertEqual(hi["1"][0]["xyz"], [0.5, 0.5, 3.0])
        self.assertAlmostEqual(hi["1"][0]["F11"], 100.0)
        self.assertAlmostEqual(lo["1"][0]["F11"], -40.0)

        dir_srss = combine_shell_forces_directional([sf_a, sf_b], method="SRSS")
        self.assertEqual(dir_srss["1"][0]["xyz"], [0.5, 0.5, 3.0])
        self.assertAlmostEqual(dir_srss["1"][0]["F11"], math.hypot(100.0, -40.0))


class TestMultiEngineShellForcesCoverage(unittest.TestCase):
    def test_nonlinear_static_saved_states_and_rsa_and_combo_populate_shell_forces(self):
        E = 3.0e10
        nu = 0.2
        G = E / (2.0 * (1.0 + nu))
        raw = {
            "info": {"analysis_engine": "native", "active_dofs": [True] * 6},
            "nodes": [
                {"id": 1, "x": 0.0, "y": 0.0, "z": 0.0, "coords": [0.0, 0.0, 0.0], "restraints": [True] * 6},
                {"id": 2, "x": 2.0, "y": 0.0, "z": 0.0, "coords": [2.0, 0.0, 0.0], "restraints": [True] * 6},
                {"id": 3, "x": 2.0, "y": 2.0, "z": 0.0, "coords": [2.0, 2.0, 0.0], "restraints": [False] * 6},
                {"id": 4, "x": 0.0, "y": 2.0, "z": 0.0, "coords": [0.0, 2.0, 0.0], "restraints": [False] * 6},
            ],
            "materials": [{"name": "C30", "E": E, "G": G, "nu": nu, "rho": 24000.0}],
            "sections": [],
            "elements": [],
            "area_sections": [{
                "name": "SLAB", "type": "ShellSection", "modeling_type": "True FEM (Shell)",
                "shell_type": "Shell - Thin", "membrane_thickness": 0.2, "bending_thickness": 0.2,
                "material": "C30",
            }],
            "area_elements": [{"id": 1, "sec_name": "SLAB", "node_ids": [1, 2, 3, 4]}],
            "load_patterns": [{"name": "DEAD", "type": "Dead", "sw_mult": 1.0}],
            "loads": [{"type": "area_uniform", "pattern": "DEAD", "area_id": 1, "load": 4000.0, "direction": "Gravity"}],
            "mass_sources": [{"name": "Default", "include_self_mass": True, "include_nodal_mass": True, "include_patterns": False}],
            "functions": {
                "RS1": {
                    "Ss": 1.0,
                    "S1": 0.3,
                    "SiteClass": "ZC",
                    "R": 1.0,
                    "D": 1.0,
                    "I": 1.0,
                    "TL": 6.0,
                    "Direction": "Vertical",
                }
            },
            "load_cases": [
                {
                    "name": "NL_DEAD", "type": "Nonlinear Static", "loads": [["DEAD", 1.0]],
                    "geom_nonlin": "None",
                    "nl_params": {"num_steps": 4, "results_saved": "Multiple States", "max_saved_states": 10},
                },
                {"name": "MODAL", "type": "Modal", "num_modes": 3, "mass_source": "Default"},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            mf = os.path.join(td, "m.mf")
            out_nl_nat = os.path.join(td, "m_NL_DEAD_results.json")
            out_nl_os = os.path.join(td, "m_NL_OS_results.json")
            out_modal = os.path.join(td, "m_MODAL_results.json")
            json.dump(raw, open(mf, "w", encoding="utf-8"))

            self.assertTrue(run_nonlinear_analysis(mf, out_nl_nat, target_case_name="NL_DEAD"))
            nl_nat = json.load(open(out_nl_nat, "r", encoding="utf-8"))
            self.assertIn("shell_forces", nl_nat)
            self.assertTrue(nl_nat.get("saved_states"))
            self.assertIn("shell_forces", nl_nat["saved_states"][0])

            raw_os = copy.deepcopy(raw)
            raw_os["info"]["analysis_engine"] = "opensees"
            self.assertTrue(run_opensees_nonlinear_static(raw_os, out_nl_os, "NL_DEAD"))
            nl_os = json.load(open(out_nl_os, "r", encoding="utf-8"))
            self.assertIn("shell_forces", nl_os)
            self.assertTrue(nl_os.get("saved_states"))
            self.assertIn("shell_forces", nl_os["saved_states"][-1])

            # Modal + RSA CQC shell_forces (testing production StructuralModel.__dict__ path)
            self.assertTrue(run_modal_analysis(mf, out_modal, target_case_name="MODAL"))
            m_rsa = StructuralModel("RSAShell")
            mat_r = Material("C30", E=E, nu=nu, density=24000.0, mat_type="Concrete")
            m_rsa.add_material(mat_r)
            sec_r = ShellSection("SLAB", mat_r, membrane_thickness=0.2, bending_thickness=0.2, shell_type="Shell - Thin")
            m_rsa.add_area_section(sec_r)
            rn = [m_rsa.add_node(nd["x"], nd["y"], nd["z"]) for nd in raw["nodes"]]
            m_rsa.add_area_element(rn, sec_r)
            m_rsa.functions = dict(raw["functions"])
            rsa_engine = RSAEngine(out_modal, m_rsa.__dict__)
            rsa_res = rsa_engine.run("RS1", direction="Z", modal_comb="CQC", damping_ratio=0.05)
            self.assertIn("shell_forces", rsa_res)
            self.assertIn("1", rsa_res["shell_forces"])
            self.assertGreater(rsa_res["shell_forces"]["1"][0]["M22"], 0.0)

            # Combo engine preserves xyz and scales shell_forces
            combo_model = SimpleNamespace(
                load_combos={"C1": SimpleNamespace(cases=[("NL_DEAD", 1.5)])}
            )
            compute_load_combinations(combo_model, mf)
            c1_path = os.path.join(td, "m_C1_results.json")
            self.assertTrue(os.path.exists(c1_path))
            c1 = json.load(open(c1_path, "r", encoding="utf-8"))
            self.assertIn("shell_forces", c1)
            self.assertEqual(c1["shell_forces"]["1"][0]["xyz"], nl_nat["shell_forces"]["1"][0]["xyz"])
            self.assertAlmostEqual(
                c1["shell_forces"]["1"][0]["M22"],
                1.5 * nl_nat["shell_forces"]["1"][0]["M22"],
                places=4,
            )


class TestShellUIAndLiveLTHAPlayback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_display_shell_forces_dialog_controls_and_zero_inline_css(self):
        from PyQt6.QtWidgets import QWidget
        from app.dialogs.display_shell_forces_dialog import DisplayShellForcesDialog

        m, _ = _build_two_slab_plus_wall_model()
        m.add_load_case(LoadCase("DEAD", "Linear Static"))
        m.results = {"info": {"case_name": "DEAD", "type": "Linear Static"}, "shell_forces": {}}

        dlg = DisplayShellForcesDialog(m, available_cases=["DEAD"])
        # Zero inline CSS on child widgets (only apply_dialog_style on dialog itself!)
        for child in dlg.findChildren(QWidget):
            self.assertEqual(child.styleSheet(), "", f"Inline stylesheet found on {child}")

        received = []
        dlg.apply_shell_forces_signal.connect(received.append)

        # Switch to Stresses, SVM, Bottom face, Unaveraged, 4x4 sub-grid, deformed
        dlg.rb_stresses.setChecked(True)
        dlg.stress_radios["SVM"].setChecked(True)
        dlg.cb_face.setCurrentIndex(dlg.cb_face.findData("Bottom"))
        dlg.cb_averaging.setCurrentIndex(dlg.cb_averaging.findData(False))
        dlg.cb_refinement.setCurrentIndex(dlg.cb_refinement.findData(4))
        dlg.chk_deformed.setChecked(True)
        dlg.apply_settings()

        self.assertEqual(len(received), 1)
        s = received[0]
        self.assertEqual(s["mode"], "stresses")
        self.assertEqual(s["component"], "SVM")
        self.assertEqual(s["face"], "Bottom")
        self.assertFalse(s["averaging"])
        self.assertEqual(s["refinement"], 4)
        self.assertTrue(s["deformed"])
        dlg.close()

    def test_display_shell_forces_dialog_non_si_units_no_sb_min_error(self):
        """Regression test: constructing DisplayShellForcesDialog in kN, m, C must not hit AttributeError on sb_min."""
        from core.units import unit_registry
        from app.dialogs.display_shell_forces_dialog import DisplayShellForcesDialog

        prev_unit = unit_registry.current_unit_label
        prev_last = dict(DisplayShellForcesDialog.last_settings)
        try:
            DisplayShellForcesDialog.last_settings = {}
            unit_registry.set_unit_system("kN, m, C")

            m, _ = _build_two_slab_plus_wall_model()
            m.add_load_case(LoadCase("DEAD", "Linear Static"))
            m.results = {"info": {"case_name": "DEAD", "type": "Linear Static"}, "shell_forces": {}}

            dlg = DisplayShellForcesDialog(m, available_cases=["DEAD"])
            # Initial range must stay in display units (0..100), not get scaled by 0.001 during __init__
            self.assertAlmostEqual(dlg.sb_min.value(), 0.0, places=6)
            self.assertAlmostEqual(dlg.sb_max.value(), 100.0, places=6)
            self.assertIn("kN", dlg.lbl_units.text())

            # Toggling components and unit systems updates smoothly without AttributeError
            dlg.force_radios["F11"].setChecked(True)
            dlg.force_radios["V13"].setChecked(True)
            dlg.rb_stresses.setChecked(True)
            dlg.stress_radios["S11"].setChecked(True)
            dlg.stress_radios["SVM"].setChecked(True)
            self.assertIn("kN/m", dlg.lbl_units.text())

            unit_registry.set_unit_system("N, mm, C")
            dlg.refresh_units()
            self.assertIn("N/mm", dlg.lbl_units.text())
            dlg.close()
        finally:
            DisplayShellForcesDialog.last_settings = prev_last
            unit_registry.set_unit_system(prev_unit)

    def test_shell_forces_dialog_stepwise_playback_and_steady_range(self):
        """Verify step-wise shell force playback controls (TH & NL) and locked steady contour range."""
        import json
        import time
        from core.units import unit_registry
        from app.dialogs.display_shell_forces_dialog import DisplayShellForcesDialog

        mf_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "examples", "dynamic_models", "05_shear_wall_slab_building.mf")
        )
        base_path = os.path.splitext(mf_path)[0]
        m = StructuralModel()
        m.load_from_file(mf_path)
        m.file_path = mf_path

        th_res_path = f"{base_path}_TH_WALL_BLAST_results.json"
        nl_res_path = f"{base_path}_NL_PUSH_X_results.json"
        with open(th_res_path, "r", encoding="utf-8") as fh:
            th_data = json.load(fh)
        with open(nl_res_path, "r", encoding="utf-8") as fh:
            nl_data = json.load(fh)

        prev_last = dict(DisplayShellForcesDialog.last_settings)
        try:
            DisplayShellForcesDialog.last_settings = {}
            m.results = th_data
            dlg = DisplayShellForcesDialog(m, base_path=base_path)
            dlg.show()

            self.assertTrue(dlg.gb_multi.isVisible())
            self.assertTrue(dlg.w_step_player.isVisible())
            self.assertGreater(dlg.sb_step.maximum(), 10)

            emitted = []
            dlg.apply_shell_forces_signal.connect(emitted.append)

            # Switch to Step / Time and step forward/backward
            dlg.rb_step.setChecked(True)
            self.assertTrue(dlg.w_step_player.isEnabled())
            dlg.sb_step.setValue(1)
            emitted.clear()

            dlg.btn_step_next.click()
            self.assertEqual(dlg.sb_step.value(), 2)
            self.assertEqual(len(emitted), 1)
            self.assertTrue(emitted[-1].get("_fast_step"))
            self.assertFalse(emitted[-1].get("is_envelope"))

            dlg.btn_step_prev.click()
            self.assertEqual(dlg.sb_step.value(), 1)

            # Start playback and advance via simulated wall-clock tick
            emitted.clear()
            dlg.btn_step_play.setChecked(True)
            self.assertTrue(dlg._play_timer.isActive())
            self.assertGreaterEqual(len(emitted), 1)
            step_before = dlg.sb_step.value()
            dlg._play_last_tick = time.perf_counter() - 0.1
            dlg._on_play_timer_tick()
            self.assertGreater(dlg.sb_step.value(), step_before)

            # Stop playback cleanly
            dlg.stop_step_playback()
            self.assertFalse(dlg._play_timer.isActive())
            self.assertFalse(dlg.btn_step_play.isChecked())

            # External sync must update UI without echoing back apply_shell_forces_signal
            emitted.clear()
            dlg.sync_external_step(25)
            self.assertEqual(dlg.sb_step.value(), 25)
            self.assertEqual(len(emitted), 0)

            # Nonlinear multi-step case also exposes player & wraps from last step to 1
            nl_multi_data = dict(nl_data)
            nl_multi_data["saved_states"] = [
                {
                    "step": i + 1,
                    "step_frac": (i + 1) / 5.0,
                    "displacements": nl_data.get("displacements", {}),
                    "shell_forces": nl_data.get("shell_forces", {}),
                }
                for i in range(5)
            ]
            dlg._apply_case_metadata("NL_PUSH_X", nl_multi_data)
            self.assertTrue(dlg.w_step_player.isVisible())
            self.assertEqual(dlg.sb_step.maximum(), 5)
            dlg.sb_step.setValue(5)
            dlg.btn_step_next.click()
            self.assertEqual(dlg.sb_step.value(), 1)

            # Verify compute_shell_contour_field locks c_min/c_max when _locked_auto_range is provided
            sf_step1 = nl_data["shell_forces"]
            field_locked = compute_shell_contour_field(
                m,
                {"shell_forces": sf_step1},
                {
                    "mode": "forces",
                    "component": "M11",
                    "face": "Top",
                    "averaging": True,
                    "refinement": 2,
                    "auto_range": True,
                    "_locked_auto_range": (-250.0, 250.0),
                },
                unit_registry,
            )
            self.assertAlmostEqual(field_locked["c_min"], -250.0, places=6)
            self.assertAlmostEqual(field_locked["c_max"], 250.0, places=6)
            dlg.close()
        finally:
            DisplayShellForcesDialog.last_settings = prev_last

    def test_analysis_results_dialog_shell_forces_and_stresses_tabs(self):
        from app.dialogs.analysis_results_dialog import AnalysisResultsDialog

        m, (a1, _, _) = _build_two_slab_plus_wall_model()
        gp_rec = {
            "xyz": [1.0, 1.0, 0.0],
            "F11": 50_000.0, "F22": 20_000.0, "F12": 5_000.0,
            "M11": 12_000.0, "M22": 8_000.0, "M12": 1_000.0,
            "V13": 4_000.0, "V23": 3_000.0,
        }
        results = {
            "status": "SUCCESS",
            "info": {"case_name": "DEAD", "type": "Linear Static"},
            "displacements": {str(nid): [0.0] * 6 for nid in m.nodes},
            "reactions": {},
            "base_reaction": {"Fx": 0.0, "Fy": 0.0, "Fz": 0.0, "Mx": 0.0, "My": 0.0, "Mz": 0.0},
            "restrained_nodes": [],
            "shell_forces": {str(a1.id): [dict(gp_rec) for _ in range(4)]},
        }
        dlg = AnalysisResultsDialog(m, results)
        tab_names = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
        self.assertIn("Shell Forces", tab_names)
        self.assertIn("Shell Stresses", tab_names)
        self.assertEqual(dlg.tab_shell_forces.rowCount(), 4)
        self.assertEqual(dlg.tab_shell_stresses.rowCount(), 4)
        dlg.close()

    def test_headless_zero_frame_pure_shell_ltha_live_animation_and_contour(self):
        """Verify 0-frame pure-shell models build LTHA area VBOs and animate per step t."""
        import sys
        app_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
        if app_dir not in sys.path:
            sys.path.insert(0, app_dir)
        from app.canvas import MCanvas3D

        m, (a1, a2, _) = _build_two_slab_plus_wall_model()
        # Keep only horizontal slabs, 0 frame elements!
        m.area_elements = {a1.id: a1, a2.id: a2}
        self.assertEqual(len(m.elements), 0)

        n_steps = 5
        ltha_hist = {}
        for nid, node in m.nodes.items():
            arr = np.zeros((n_steps, 6), dtype=np.float32)
            for t in range(n_steps):
                # Sinusoidal vertical deflection + curvature across steps
                arr[t, 2] = -0.01 * (t + 1) * (node.x / 4.0)
                arr[t, 4] = 0.005 * (t + 1)
            ltha_hist[str(nid)] = arr

        uploaded = []
        fast_updates = []

        class _FakeVBO:
            is_initialized = True
            def init_gl(self): pass
            def allocate_ltha_buffers(self, a, b): pass
            def upload_area_geometry(self, fv, fc, ff, ev, ec, fill_normals=None):
                uploaded.append((fv.copy(), fc.copy(), ff.copy(), ev.copy()))
            def fast_update_areas(self, fill_buf, edge_buf):
                fast_updates.append((fill_buf.copy(), edge_buf.copy()))
                return True

        fake_canvas = SimpleNamespace(
            current_model=m,
            ltha_history=ltha_hist,
            ltha_n_steps=n_steps,
            ltha_current_step=0,
            deflection_scale=10.0,
            view_extruded=False,
            show_slabs=True,
            show_supports=True,
            active_view_plane=None,
            contour_active=False,
            contour_component="Resultant",
            contour_absolute=False,
            shell_contour_active=True,
            shell_contour_settings={
                "mode": "stresses", "component": "SVM", "face": "Top",
                "averaging": True, "refinement": 2, "auto_range": True,
            },
            display_config={"slab_opacity": 0.45, "extrude_opacity": 0.65, "edge_color": (0, 0, 0, 1)},
            vbo_manager=_FakeVBO(),
            _support_items=[],
            makeCurrent=lambda: None,
            _clear_static_elements=lambda: None,
            _vo_state=lambda kind, oid: 2,
            _end_states=lambda kind, el: (2, 2),
            _visual_scale=lambda: 0.1,
            _contour_colormap_array=lambda arr, alpha=1.0: MCanvas3D._contour_colormap_array(fake_canvas, arr, alpha=alpha),
        )
        fake_canvas._build_ltha_area_metadata = lambda dummy: MCanvas3D._build_ltha_area_metadata(fake_canvas, dummy)
        fake_canvas._build_ltha_area_frame = lambda t: MCanvas3D._build_ltha_area_frame(fake_canvas, t)

        ok = MCanvas3D._build_ltha_vbo(fake_canvas)
        self.assertTrue(ok, "0-frame pure-shell model should successfully build LTHA VBOs!")
        self.assertEqual(len(uploaded), 1)
        # Step 0 already uploaded; now step to t=1 and t=4 via fast_update_areas
        MCanvas3D._build_ltha_area_frame(fake_canvas, 1)
        MCanvas3D._build_ltha_area_frame(fake_canvas, 4)
        self.assertEqual(len(fast_updates), 2)

        f1 = fast_updates[0][0]
        f4 = fast_updates[1][0]
        # Z vertex positions AND contour colors must evolve dynamically from step 1 to step 4
        self.assertGreater(float(np.max(np.abs(f4[:, 2] - f1[:, 2]))), 0.1)
        self.assertGreater(float(np.max(np.abs(f4[:, 6:9] - f1[:, 6:9]))), 0.05)

    def test_canvas_selection_on_shell_model(self):
        """Regression test: box- and click-selecting nodes, frames, and shells works without NameError."""
        import sys
        from PyQt6.QtCore import QPoint

        app_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
        if app_dir not in sys.path:
            sys.path.insert(0, app_dir)
        from app.canvas import MCanvas3D

        mf_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "examples", "dynamic_models", "05_shear_wall_slab_building.mf")
        )
        m = StructuralModel()
        m.load_from_file(mf_path)
        self.assertEqual(len(m.nodes), 61)
        self.assertEqual(len(m.elements), 42)
        self.assertEqual(len(m.area_elements), 36)

        cvs = MCanvas3D()
        cvs.resize(800, 600)
        cvs.draw_model(m)
        center, diag, _ = cvs.compute_model_bbox()
        cvs.setCameraPosition(
            pos=center,
            distance=cvs._fit_distance(diag, cvs.opts.get("fov", 60)) * 1.3,
            elevation=30,
            azimuth=-135,
        )

        box_hits = []
        area_hits = []
        cvs.signal_box_selection.connect(
            lambda n, e, l, t, c, add, des: box_hits.append((list(n), list(e), list(l)))
        )
        cvs.signal_area_box_selection.connect(
            lambda a, add, des: area_hits.append(list(a))
        )

        # 1. Full-viewport window selection should select every node, frame, and shell
        cvs.process_box_selection(QPoint(0, 0), QPoint(800, 600), is_single_click=False)
        self.assertEqual(len(box_hits), 1)
        self.assertEqual(len(area_hits), 1)
        self.assertEqual(len(box_hits[-1][0]), 61)
        self.assertEqual(len(box_hits[-1][1]), 42)
        self.assertEqual(len(area_hits[-1]), 36)

        # Compute exact MVP to find clean single-click targets
        w, h = cvs.width(), cvs.height()
        full_area = (0, 0, w, h)
        mvp = np.array((cvs.projectionMatrix(region=full_area, viewport=full_area) * cvs.viewMatrix()).data()).reshape(4, 4).T
        node_xy = {}
        for nid, node in m.nodes.items():
            sp = cvs._project_to_screen(node.x, node.y, node.z, mvp, w, h)
            if sp is not None:
                node_xy[nid] = sp

        def seg_dist(px, py, a, b):
            ax, ay = a
            bx, by = b
            l2 = (bx - ax) ** 2 + (by - ay) ** 2
            if l2 == 0.0:
                return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
            t = max(0.0, min(1.0, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / l2))
            return ((px - (ax + t * (bx - ax))) ** 2 + (py - (ay + t * (by - ay))) ** 2) ** 0.5

        # 2. Single-click on a projected joint selects that joint
        target_nid, (nx, ny) = next(iter(node_xy.items()))
        pt_n = QPoint(int(round(nx)), int(round(ny)))
        box_hits.clear()
        cvs.process_box_selection(pt_n, pt_n, is_single_click=True)
        self.assertEqual(len(box_hits), 1)
        self.assertTrue(len(box_hits[-1][0]) >= 1, "Single-click on joint should select a node")

        # 3. Single-click on a projected frame midpoint (away from joints) selects a frame element
        frame_click = None
        for eid, el in m.elements.items():
            p1 = node_xy.get(el.node_i.id)
            p2 = node_xy.get(el.node_j.id)
            if not (p1 and p2):
                continue
            mx_f, my_f = 0.5 * (p1[0] + p2[0]), 0.5 * (p1[1] + p2[1])
            min_node_d = min(((mx_f - x) ** 2 + (my_f - y) ** 2) ** 0.5 for x, y in node_xy.values())
            if min_node_d > 15.0:
                frame_click = (eid, mx_f, my_f)
                break
        self.assertIsNotNone(frame_click, "Expected at least one frame midpoint well-separated from nodes")
        pt_f = QPoint(int(round(frame_click[1])), int(round(frame_click[2])))
        box_hits.clear()
        cvs.process_box_selection(pt_f, pt_f, is_single_click=True)
        self.assertEqual(len(box_hits), 1)
        self.assertTrue(len(box_hits[-1][1]) >= 1, "Single-click on frame midpoint should select a frame")

        # 4. Single-click on a projected shell interior point (away from joints & frames) selects a shell
        area_click = None
        for aeid, ae in m.area_elements.items():
            c_pts = [node_xy.get(n.id) for n in ae.nodes]
            if any(p is None for p in c_pts) or len(c_pts) < 3:
                continue
            cx = sum(p[0] for p in c_pts) / len(c_pts)
            cy = sum(p[1] for p in c_pts) / len(c_pts)
            if not cvs._point_in_polygon_2d(cx, cy, c_pts):
                continue
            min_nd = min(((cx - x) ** 2 + (cy - y) ** 2) ** 0.5 for x, y in node_xy.values())
            min_fd = min(
                seg_dist(cx, cy, node_xy[el.node_i.id], node_xy[el.node_j.id])
                for el in m.elements.values()
                if el.node_i.id in node_xy and el.node_j.id in node_xy
            )
            if min_nd > 15.0 and min_fd > 15.0:
                area_click = (aeid, cx, cy)
                break
        self.assertIsNotNone(area_click, "Expected at least one shell centroid separated from joints and frames")
        pt_a = QPoint(int(round(area_click[1])), int(round(area_click[2])))
        area_hits.clear()
        cvs.process_box_selection(pt_a, pt_a, is_single_click=True)
        self.assertEqual(len(area_hits), 1)
        self.assertTrue(len(area_hits[-1]) >= 1, "Single-click on shell interior should select an area element")

        # 5. Selection continues working with shell_contour_active=True and ltha_mode=True
        m.has_results = True
        m.results = {"displacements": {str(nid): [0.001, 0.0, 0.0, 0.0, 0.0, 0.0] for nid in m.nodes}}
        cvs.shell_contour_active = True
        cvs.shell_contour_settings = {"mode": "forces", "component": "M11"}
        box_hits.clear()
        area_hits.clear()
        cvs.process_box_selection(QPoint(0, 0), QPoint(800, 600), is_single_click=False)
        self.assertEqual(len(box_hits[-1][0]), 61)
        self.assertEqual(len(area_hits[-1]), 36)

        cvs.ltha_mode = True
        cvs.view_deflected = True
        cvs.deflection_scale = 5.0
        cvs.ltha_current_step = 1
        cvs.ltha_node_map = {str(nid): idx for idx, nid in enumerate(m.nodes.keys())}
        cvs.ltha_tensor = np.zeros((len(m.nodes), 3, 6), dtype=np.float32)
        cvs.ltha_tensor[:, 1, 0] = 0.01
        box_hits.clear()
        area_hits.clear()
        cvs.process_box_selection(QPoint(0, 0), QPoint(800, 600), is_single_click=False)
        self.assertEqual(len(box_hits[-1][0]), 61)
        self.assertEqual(len(area_hits[-1]), 36)
        cvs.close()

    def test_display_joint_reactions_with_show_hinges_and_playback_handoff(self):
        """Regression test: Display Joint Reactions renders with default show_hinges=True,
        clears active shell contours, scales with _load_glyph_unit, and supports Abs Max."""
        import json
        import sys
        from PyQt6.QtWidgets import QWidget

        app_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
        if app_dir not in sys.path:
            sys.path.insert(0, app_dir)
        from app.canvas import MCanvas3D
        from app.dialogs.display_reactions_dialog import DisplayReactionsDialog

        mf_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "examples", "dynamic_models", "05_shear_wall_slab_building.mf")
        )
        base_path = os.path.splitext(mf_path)[0]
        m = StructuralModel()
        m.load_from_file(mf_path)
        with open(f"{base_path}_DEAD_results.json", "r", encoding="utf-8") as fh:
            dead_res = json.load(fh)
        m.results = dead_res
        m.has_results = True

        restrained = {str(x) for x in dead_res.get("restrained_nodes", [])}
        rx_data = {str(nid): dofs for nid, dofs in dead_res["reactions"].items() if str(nid) in restrained}
        self.assertGreater(len(rx_data), 0)

        cvs = MCanvas3D()
        cvs.resize(800, 600)
        cvs.draw_model(m)
        self.assertTrue(cvs.show_hinges, "Default MCanvas3D has show_hinges=True")

        # Activate shell contour first, then switch to reaction diagram
        cvs.set_shell_contour({"mode": "forces", "component": "M11", "show_edges": True})
        self.assertTrue(cvs.shell_contour_active)

        ok = cvs.show_reaction_diagram(m, rx_data, sign_convention="ground_on_structure")
        self.assertTrue(ok)
        self.assertFalse(cvs.shell_contour_active, "show_reaction_diagram should clear shell contour")
        self.assertTrue(cvs.reaction_diagram_active)
        self.assertGreater(
            len(getattr(cvs, "_pending_load_line_pos", [])),
            0,
            "Reaction arrows must be generated even when show_hinges=True",
        )
        self.assertGreater(
            len(getattr(cvs, "load_labels", [])),
            0,
            "Reaction force/moment labels must be generated even when show_hinges=True",
        )

        # Updating selection overlay while reactions are active must not raise NameError or clear arrows
        cvs.update_selection_overlay([], [next(iter(m.nodes.keys()))], [])
        self.assertGreater(len(getattr(cvs, "_pending_load_line_pos", [])), 0)
        self.assertGreater(len(getattr(cvs, "load_labels", [])), 0)
        cvs.close()

        # Verify DisplayReactionsDialog supports Max, Min, and Abs Max without inline CSS
        prev_last = dict(DisplayReactionsDialog.last_settings)
        try:
            DisplayReactionsDialog.last_settings = {}
            dlg = DisplayReactionsDialog(["DEAD", "TH_WALL_BLAST"], base_path)
            for child in dlg.findChildren(QWidget):
                self.assertEqual(child.styleSheet(), "", f"Inline stylesheet found on {child}")
            emitted = []
            dlg.apply_reactions_signal.connect(emitted.append)
            dlg.combo_cases.setCurrentText("TH_WALL_BLAST")
            abs_idx = dlg.envelope_combo.findText("Abs Max")
            self.assertGreaterEqual(abs_idx, 0)
            dlg.envelope_combo.setCurrentIndex(abs_idx)
            dlg.on_apply()
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["envelope"], "abs")
            dlg.close()

            # Reopen and verify "abs" restores "Abs Max"
            dlg2 = DisplayReactionsDialog(["DEAD", "TH_WALL_BLAST"], base_path)
            self.assertEqual(dlg2.envelope_combo.currentText(), "Abs Max")
            dlg2.close()
        finally:
            DisplayReactionsDialog.last_settings = prev_last


if __name__ == "__main__":
    unittest.main()
