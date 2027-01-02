"""Step 2 tests: 2D planar rigid diaphragms via equalDOF and solver/modal parity."""
import copy
import json
import math
from unittest.mock import patch

import numpy as np
import openseespy.opensees as ops
import pytest

from core.opensees_port.OS_OP import OpenCivilToOpenSees, run_opensees_linear_static
from core.opensees_port.os_time_history import run_opensees_time_history
from core.properties import NonlinearMaterialData, ReinforcementData
from core.solver.linear_static.error_definitions import SolverException
from core.solver.linear_static.main_engine import run_linear_static_analysis
from core.solver.modal.modal_engine import run_modal_analysis


def _elastic_portal_3story(active_dofs, axis="Z", plane="XZ"):
    """Three-story planar portal frame with floor diaphragms at Z = 3, 6, 9 m."""
    nodes = []
    nid = 1
    for level in range(4):
        z = 3.0 * level
        for bay in range(2):
            x = 5.0 * bay if plane == "XZ" else 0.0
            y = 0.0 if plane == "XZ" else 5.0 * bay
            nodes.append({
                "id": nid,
                "x": x,
                "y": y,
                "z": z,
                "restraints": [level == 0] * 6,
                "diaphragm": f"F{level}" if level > 0 else None,
            })
            nid += 1

    elements = []
    eid = 1
    for level in range(3):
        b0 = 2 * level + 1
        elements.append({"id": eid, "n1_id": b0, "n2_id": b0 + 2, "sec_name": "Col",
                         "beta": 0.0, "rel_i": [False] * 6, "rel_j": [False] * 6,
                         "off_i": [0.0] * 3, "off_j": [0.0] * 3})
        eid += 1
        elements.append({"id": eid, "n1_id": b0 + 1, "n2_id": b0 + 3, "sec_name": "Col",
                         "beta": 0.0, "rel_i": [False] * 6, "rel_j": [False] * 6,
                         "off_i": [0.0] * 3, "off_j": [0.0] * 3})
        eid += 1
        elements.append({"id": eid, "n1_id": b0 + 2, "n2_id": b0 + 3, "sec_name": "Beam",
                         "beta": 0.0, "rel_i": [False] * 6, "rel_j": [False] * 6,
                         "off_i": [0.0] * 3, "off_j": [0.0] * 3})
        eid += 1

    b_c, h_c = 0.35, 0.35
    b_b, h_b = 0.25, 0.45
    return {
        "info": {"name": "PlanarDiaphragm", "analysis_engine": "native", "units": "kN, m, C",
                 "active_dofs": list(active_dofs)},
        "materials": [{
            "name": "Conc", "type": "concrete", "E": 3.0e10, "nu": 0.2,
            "G": 3.0e10 / 2.4, "rho": 2400.0 * 9.80665, "fy": 30e6, "fu": 0.0,
        }],
        "sections": [
            {"name": "Col", "mat_name": "Conc", "type": "rectangular", "b": b_c, "h": h_c,
             "properties": {"A": b_c * h_c, "J": 0.001, "I22": b_c * h_c**3 / 12,
                            "I33": h_c * b_c**3 / 12, "As2": b_c * h_c * 5 / 6,
                            "As3": b_c * h_c * 5 / 6, "theta_p": 0.0}, "modifiers": {}},
            {"name": "Beam", "mat_name": "Conc", "type": "rectangular", "b": b_b, "h": h_b,
             "properties": {"A": b_b * h_b, "J": 0.001, "I22": b_b * h_b**3 / 12,
                            "I33": h_b * b_b**3 / 12, "As2": b_b * h_b * 5 / 6,
                            "As3": b_b * h_b * 5 / 6, "theta_p": 0.0}, "modifiers": {}},
        ],
        "nodes": nodes,
        "elements": elements,
        "constraints": [{"name": f"F{lvl}", "axis": axis} for lvl in (1, 2, 3)],
        "load_patterns": [{"name": "Lat", "type": "OTHER", "sw_mult": 0.0, "auto_lateral": "None"}],
        "load_cases": [
            {"name": "Lat", "type": "Linear Static", "loads": [["Lat", 1.0]], "geom_nonlin": "None"},
            {"name": "Modes", "type": "Modal", "loads": [], "mass_source": "Self mass", "num_modes": 3},
        ],
        "loads": [
            {"type": "nodal", "pattern": "Lat", "node_id": 3,
             "fx": 12000.0 if plane == "XZ" else 0.0,
             "fy": 0.0 if plane == "XZ" else 12000.0,
             "fz": -5000.0, "mx": 0.0, "my": 0.0, "mz": 0.0},
            {"type": "nodal", "pattern": "Lat", "node_id": 7,
             "fx": 20000.0 if plane == "XZ" else 0.0,
             "fy": 0.0 if plane == "XZ" else 20000.0,
             "fz": -15000.0, "mx": 0.0, "my": 0.0, "mz": 0.0},
        ],
        "mass_sources": [{"name": "Self mass", "include_self_mass": True,
                          "include_patterns": False, "load_patterns": []}],
    }


def test_2d_xz_diaphragm_emits_equaldof_and_matches_native_static_and_modal(tmp_path):
    xz = [True, False, True, False, True, False]
    data = _elastic_portal_3story(xz, axis="Z", plane="XZ")

    # Verify equalDOF is emitted instead of rigidDiaphragm and no E205 is raised.
    eq_calls = []
    rd_calls = []
    orig_eq = ops.equalDOF
    orig_rd = ops.rigidDiaphragm

    def spy_eq(*args):
        eq_calls.append(args)
        return orig_eq(*args)

    def spy_rd(*args):
        rd_calls.append(args)
        return orig_rd(*args)

    conv = OpenCivilToOpenSees(data)
    with patch("core.opensees_port.OS_OP.ops.equalDOF", side_effect=spy_eq), \
         patch("core.opensees_port.OS_OP.ops.rigidDiaphragm", side_effect=spy_rd):
        conv.build_model("Lat")
    try:
        assert not rd_calls
        assert eq_calls == [(3, 4, 1), (5, 6, 1), (7, 8, 1)]
        assert conv.diaphragm_constrained_dofs == {3: (0,), 5: (0,), 7: (0,)}
    finally:
        ops.wipe()

    # OpenSees vs Native Linear Static parity
    mf = tmp_path / "xz_frame.mf"
    nat_json = tmp_path / "nat_static.json"
    os_json = tmp_path / "os_static.json"
    mf.write_text(json.dumps(data), encoding="utf-8")

    assert run_linear_static_analysis(str(mf), str(nat_json), "Lat")
    assert run_opensees_linear_static(data, str(os_json), "Lat")
    nat = json.loads(nat_json.read_text(encoding="utf-8"))
    osr = json.loads(os_json.read_text(encoding="utf-8"))
    for nid in range(1, 9):
        np.testing.assert_allclose(osr["displacements"][str(nid)], nat["displacements"][str(nid)], atol=1e-11, rtol=1e-9)
        np.testing.assert_allclose(osr["reactions"][str(nid)], nat["reactions"][str(nid)], atol=1e-6, rtol=1e-9)
    # Floor UX is locked equal, while asymmetric vertical loads keep UZ & RY independent
    for m, s in ((3, 4), (5, 6), (7, 8)):
        assert osr["displacements"][str(m)][0] == pytest.approx(osr["displacements"][str(s)][0], abs=1e-13)
    assert abs(osr["displacements"]["7"][2] - osr["displacements"]["8"][2]) > 1e-6

    # Native vs OpenSees Modal parity (including modal_engine n_elim fix)
    nat_modal = tmp_path / "nat_modal.json"
    os_modal = tmp_path / "os_modal.json"
    run_modal_analysis(str(mf), str(nat_modal), "Modes")
    data_os = copy.deepcopy(data)
    data_os["info"]["analysis_engine"] = "opensees"
    mf_os = tmp_path / "xz_frame_os.mf"
    mf_os.write_text(json.dumps(data_os), encoding="utf-8")
    run_modal_analysis(str(mf_os), str(os_modal), "Modes")

    nm = json.loads(nat_modal.read_text(encoding="utf-8"))
    om = json.loads(os_modal.read_text(encoding="utf-8"))
    assert nm["status"] == "SUCCESS", nm
    assert om["status"] == "SUCCESS", om
    t_nat = [r["T"] for r in nm["tables"]["periods"]]
    t_os = [r["T"] for r in om["tables"]["periods"]]
    np.testing.assert_allclose(t_os, t_nat, rtol=1e-5)


def test_2d_yz_diaphragm_emits_equaldof_2_and_matches_native(tmp_path):
    yz = [False, True, True, True, False, False]
    data = _elastic_portal_3story(yz, axis="Z", plane="YZ")
    conv = OpenCivilToOpenSees(data)
    conv.build_model("Lat")
    try:
        assert conv.diaphragm_constrained_dofs == {3: (1,), 5: (1,), 7: (1,)}
    finally:
        ops.wipe()

    mf = tmp_path / "yz_frame.mf"
    nat_json = tmp_path / "yz_nat.json"
    os_json = tmp_path / "yz_os.json"
    mf.write_text(json.dumps(data), encoding="utf-8")
    assert run_linear_static_analysis(str(mf), str(nat_json), "Lat")
    assert run_opensees_linear_static(data, str(os_json), "Lat")
    nat = json.loads(nat_json.read_text(encoding="utf-8"))
    osr = json.loads(os_json.read_text(encoding="utf-8"))
    for nid in range(1, 9):
        np.testing.assert_allclose(osr["displacements"][str(nid)], nat["displacements"][str(nid)], atol=1e-11, rtol=1e-9)


def test_2d_diaphragm_restraint_validation_and_master_reaction_transfer():
    xz = [True, False, True, False, True, False]

    # Slave UX restraint must still raise E205
    bad_data = _elastic_portal_3story(xz, axis="Z", plane="XZ")
    bad_data["nodes"][3]["restraints"][0] = True  # node 4 (slave of F1) UX restrained
    conv = OpenCivilToOpenSees(bad_data)
    with pytest.raises(SolverException) as exc_info:
        conv.build_model("Lat")
    assert exc_info.value.error_code == "E205"
    ops.wipe()

    # Incompatible active_dofs (RZ active while UY inactive) must raise E205
    incompat = _elastic_portal_3story([True, False, True, False, True, True], axis="Z", plane="XZ")
    conv_inc = OpenCivilToOpenSees(incompat)
    with pytest.raises(SolverException) as exc_inc:
        conv_inc.build_model("Lat")
    assert exc_inc.value.error_code == "E205"
    ops.wipe()

    # Restrained master UX in 2D XZ works and sums reactions at master
    master_fix = _elastic_portal_3story(xz, axis="Z", plane="XZ")
    master_fix["nodes"][2]["restraints"][0] = True  # node 3 (master of F1) UX restrained
    conv_m = OpenCivilToOpenSees(master_fix)
    conv_m.build_model("Lat")
    try:
        ok = conv_m.run_linear_static("Lat")
        assert ok == 0
        res = conv_m.get_results_dict()
        assert res["base_reaction"]["Fx"] == pytest.approx(-32000.0, rel=1e-9)
    finally:
        ops.wipe()


def test_3story_2d_xz_rc_frame_nonlinear_th_with_diaphragms(tmp_path):
    xz = [True, False, True, False, True, False]
    data = _elastic_portal_3story(xz, axis="Z", plane="XZ")
    data["info"]["analysis_engine"] = "opensees"

    conc_nl = NonlinearMaterialData(os_concrete_model="Concrete04", os_confinement_model="Mander").to_dict()
    rebar_nl = NonlinearMaterialData(os_steel_model="ReinforcingSteel").to_dict()
    data["materials"] = [
        {"name": "Conc", "type": "concrete", "E": 3.0e10, "nu": 0.2, "G": 3.0e10 / 2.4,
         "rho": 2400.0 * 9.80665, "fy": 30e6, "fu": 0.0, "nonlinear": conc_nl},
        {"name": "Rebar", "type": "rebar", "E": 2.0e11, "nu": 0.3, "G": 2.0e11 / 2.6,
         "rho": 7850.0 * 9.80665, "fy": 420e6, "fu": 620e6, "nonlinear": rebar_nl},
    ]
    data["rebar_sizes"] = [
        {"id": "D16", "diameter": 0.016, "area": math.pi * 0.016**2 / 4},
        {"id": "D8", "diameter": 0.008, "area": math.pi * 0.008**2 / 4},
    ]
    data["sections"][0]["reinforcement"] = ReinforcementData(
        long_bar_material="Rebar", tie_bar_material="Rebar", design_type="column",
        clear_cover=0.03, num_bars_3dir=3, num_bars_2dir=3, long_bar_size="D16",
        tie_bar_size="D8", tie_spacing=0.12, num_ties_3dir=2, num_ties_2dir=2,
    ).to_dict()
    data["sections"][1]["reinforcement"] = ReinforcementData(
        long_bar_material="Rebar", tie_bar_material="Rebar", design_type="beam",
        cover_top=0.04, cover_bottom=0.04, cover_side=0.03,
        long_bar_size="D16", top_bar_size="D16", top_bar_count=3,
        bottom_bar_size="D16", bottom_bar_count=3,
        tie_bar_size="D8", tie_spacing=0.12,
    ).to_dict()

    data["load_patterns"] = [
        {"name": "DEAD", "type": "DEAD", "sw_mult": 1.0, "auto_lateral": "None"},
        {"name": "MassPat", "type": "OTHER", "sw_mult": 0.0, "auto_lateral": "None"},
    ]
    data["loads"] = [
        {"type": "nodal", "pattern": "MassPat", "node_id": nid, "fz": -8000.0 * 9.80665}
        for nid in (3, 5, 7)
    ]
    data["mass_sources"] = [
        {"name": "FloorMass", "include_self_mass": False, "include_patterns": True,
         "load_patterns": [["MassPat", 1.0]]}
    ]
    t = np.arange(81) * 0.005
    data["th_functions"] = [
        {"name": "pulse", "dt": 0.005, "values": (4.0 * np.sin(14.0 * t) * np.sin(np.pi * t / t[-1])**2).tolist()}
    ]
    data["load_cases"] = [
        {"name": "Gravity", "type": "Nonlinear Static", "loads": [["DEAD", 1.0]],
         "geom_nonlin": "P-Delta", "nl_params": {"load_application": "Full Load"},
         "opensees": {"fiber_size_ratio": 6, "n_int_pts": 3}},
        {"name": "Shake", "type": "Time History", "th_subtype": "Nonlinear",
         "geom_nonlin": "P-Delta", "mass_source": "FloorMass",
         "th_loads": [["U1", "pulse", 1.0]], "th_zeta": 0.03,
         "th_rayleigh_stiffness": "Initial", "th_output_stride": 1,
         "nl_params": {"continue_from_case": "Gravity", "disp_control_node_id": 7,
                       "disp_control_dof": "U1", "results_saved": "Multiple States", "max_saved_states": 5},
         "opensees": {"fiber_size_ratio": 6, "n_int_pts": 3, "fiber_mesh_mode": "uniaxial"}},
    ]

    out = tmp_path / "shake_results.json"
    ok = run_opensees_time_history(data, str(out), "Shake")
    res = json.loads(out.read_text(encoding="utf-8"))
    assert ok, res
    assert res["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"
    with np.load(res["history_path"]) as h:
        assert max(abs(h["node_7"][:, 0])) > 1e-4
        for m, s in ((3, 4), (5, 6), (7, 8)):
            np.testing.assert_allclose(h[f"node_{m}"][:, 0], h[f"node_{s}"][:, 0], atol=1e-12)
