"""Pytest coverage for Consistent (Distributed) vs. Lumped Frame Mass Matrix (Native & OpenSees)."""

import copy
import json
import math
import os
from unittest.mock import patch

import numpy as np
import openseespy.opensees as ops
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication

import core.api as oc
from app.dialogs.mass_source_dialog import MassSourceDataDialog
from core.api.adapter_families import REGISTRY
from core.model import MassSource, StructuralModel
from core.opensees_port import OS_OP
from core.properties import Material, RectangularSection
from core.solver.linear_static.element_library import (
    condense_mass_matrix,
    get_local_consistent_mass_matrix,
    get_local_stiffness_matrix,
    get_rotation_matrix,
)
from core.solver.modal.modal_engine import run_modal_analysis

G = 9.80665


def _run_case(model, tmp_path, tag, case_name="MODAL", active_dofs=None, engine="native"):
    model.analysis_engine = engine
    mf_path = tmp_path / f"{tag}.mf"
    out_path = tmp_path / f"{tag}_out.json"
    model.save_to_file(mf_path)
    if active_dofs is not None:
        raw = json.loads(mf_path.read_text(encoding="utf-8"))
        raw["info"]["active_dofs"] = list(active_dofs)
        mf_path.write_text(json.dumps(raw), encoding="utf-8")
    ok = run_modal_analysis(str(mf_path), str(out_path), case_name)
    assert ok is True
    res = json.loads(out_path.read_text(encoding="utf-8"))
    assert res["status"] == "SUCCESS", res
    return res, mf_path


def test_consistent_mass_reduces_to_euler_bernoulli_and_conserves_rigid_mass():
    """Verify Phi -> 0 gives exact Euler-Bernoulli 420-matrix, PSD symmetry, and 3D invariance."""
    E, G_mod = 200e9, 80e9
    I22, I33, L = 2.0e-4, 4.0e-4, 5.0
    m_t = 120.0  # kg/m

    # Phi = 0 (As2 = As3 = 0) and rotary inertia = 0 -> exact classic Euler-Bernoulli consistent mass
    M_eb = get_local_consistent_mass_matrix(m_t, 0.0, E, G_mod, I22, I33, 0.0, 0.0, L)
    np.testing.assert_allclose(M_eb, M_eb.T, atol=1e-14)
    assert np.min(np.linalg.eigvalsh(M_eb)) >= -1e-12

    # Exact Euler-Bernoulli planar block (1-2 plane: [1, 5, 7, 11])
    c = m_t * L / 420.0
    expected_12 = c * np.array([
        [156.0, 22.0 * L, 54.0, -13.0 * L],
        [22.0 * L, 4.0 * L ** 2, 13.0 * L, -3.0 * L ** 2],
        [54.0, 13.0 * L, 156.0, -22.0 * L],
        [-13.0 * L, -3.0 * L ** 2, -22.0 * L, 4.0 * L ** 2],
    ])
    np.testing.assert_allclose(M_eb[np.ix_([1, 5, 7, 11], [1, 5, 7, 11])], expected_12, rtol=1e-13)

    # Local 1-3 plane ([2, 4, 8, 10]) has opposite sign on translation-rotation coupling
    D = np.diag([1.0, -1.0, 1.0, -1.0])
    np.testing.assert_allclose(M_eb[np.ix_([2, 4, 8, 10], [2, 4, 8, 10])], D @ expected_12 @ D, rtol=1e-13)

    # Axial block ([0, 6])
    expected_ax = (m_t * L / 6.0) * np.array([[2.0, 1.0], [1.0, 2.0]])
    np.testing.assert_allclose(M_eb[np.ix_([0, 6], [0, 6])], expected_ax, rtol=1e-13)

    # Huge shear area (Phi -> 0 limit) converges to Phi = 0 matrix
    M_lim = get_local_consistent_mass_matrix(m_t, 0.0, E, G_mod, I22, I33, 1e10, 1e10, L)
    np.testing.assert_allclose(M_lim, M_eb, rtol=1e-10, atol=1e-12)

    # Rigid-body translational mass invariance under arbitrary 3D orientation + beta angle
    M_timo = get_local_consistent_mass_matrix(m_t, 7850.0, E, G_mod, I22, I33, 0.01, 0.01, L)
    assert np.min(np.linalg.eigvalsh(M_timo)) > 0.0
    R = get_rotation_matrix(np.array([1.0, 2.0, -0.5]), np.array([4.0, 5.5, 2.5]), 37.0)
    T = np.zeros((12, 12))
    for blk in range(4):
        T[blk * 3:(blk + 1) * 3, blk * 3:(blk + 1) * 3] = R
    M_glob = T.T @ M_timo @ T
    for d in range(3):
        r = np.zeros(12)
        r[d] = 1.0
        r[6 + d] = 1.0
        assert float(r @ M_glob @ r) == pytest.approx(m_t * L, rel=1e-12)

    # Guyan release condensation preserves total translational mass
    k_loc = get_local_stiffness_matrix(E, G_mod, 0.015, 1e-4, I22, I33, 0.01, 0.01, L, L)
    rel = [[False, False, False, False, True, True], [False, False, False, False, True, True]]
    M_cond = condense_mass_matrix(k_loc, M_timo, rel)
    r_z = np.zeros(12); r_z[2] = 1.0; r_z[8] = 1.0
    assert float(r_z @ M_cond @ r_z) == pytest.approx(m_t * L, rel=1e-12)
    assert np.allclose(M_cond[4, :], 0.0) and np.allclose(M_cond[10, :], 0.0)


def _build_cantilever_model(n_div=1, consistent_mass=True, euler_bernoulli=True):
    """Slender 2D XZ cantilever beam L = 4.0 m, 80x80 mm steel section."""
    L = 4.0
    E = 200e9
    rho_w = 7850.0 * G  # N/m^3 -> mass density = 7850 kg/m^3
    b = h = 0.08

    m = StructuralModel(f"Cantilever_{n_div}_{consistent_mass}")
    mat = Material("Steel", E=E, nu=0.3, density=rho_w, mat_type="Steel")
    sec = RectangularSection("S80", mat, b=b, h=h)
    if euler_bernoulli:
        sec.modifiers["As2"] = 0.0
        sec.modifiers["As3"] = 0.0
    m.add_material(mat)
    m.add_section(sec)

    n1 = m.add_node(0.0, 0.0, 0.0)
    n2 = m.add_node(L, 0.0, 0.0)
    n1.restraints = [True] * 6
    el = m.add_element(n1, n2, sec)
    if n_div > 1:
        m.divide_frame_by_number(el.id, n_div)

    ms = MassSource("MS_CANT")
    ms.include_self_mass = True
    ms.include_patterns = False
    ms.include_nodal_mass = False
    ms.consistent_mass = consistent_mass
    m.mass_sources["MS_CANT"] = ms

    m.load_cases["MODAL"].mass_source = "MS_CANT"
    m.load_cases["MODAL"].num_modes = 4 if n_div >= 4 else 1
    return m, E, b * h**3 / 12.0, (b * h) * 7850.0, L


def test_cantilever_beam_consistent_vs_lumped_and_analytical(tmp_path):
    """Compare cantilever frequencies (1 elem vs 10 elems, consistent vs lumped, analytical & OpenSees)."""
    active_2d = [True, False, True, False, True, False]  # 2D XZ: UX, UZ, RY

    # 1. Analytical Euler-Bernoulli first 4 bending frequencies
    beta_L = np.array([1.87510407, 4.69409113, 7.85475744, 10.99554073])
    m10_c, E, I_bend, m_len, L = _build_cantilever_model(n_div=10, consistent_mass=True, euler_bernoulli=True)
    f_exact = (beta_L ** 2) / (2.0 * np.pi * L ** 2) * math.sqrt(E * I_bend / m_len)

    # 1-element comparison (Mode 1): consistent is already within ~0.5%, lumped is ~30% off
    m1_c, *_ = _build_cantilever_model(n_div=1, consistent_mass=True, euler_bernoulli=True)
    m1_l, *_ = _build_cantilever_model(n_div=1, consistent_mass=False, euler_bernoulli=True)
    res_1c, _ = _run_case(m1_c, tmp_path, "cant_1c", active_dofs=active_2d, engine="native")
    res_1l, _ = _run_case(m1_l, tmp_path, "cant_1l", active_dofs=active_2d, engine="native")
    f1_1c = res_1c["tables"]["periods"][0]["f"]
    f1_1l = res_1l["tables"]["periods"][0]["f"]
    assert abs(f1_1c - f_exact[0]) / f_exact[0] < 0.01
    assert abs(f1_1l - f_exact[0]) / f_exact[0] > 0.25  # coarse 1-elem lumped underestimates by ~30%

    # 10-element Euler-Bernoulli comparison (first 4 modes): Consistent matches analytical closely
    m10_l, *_ = _build_cantilever_model(n_div=10, consistent_mass=False, euler_bernoulli=True)
    res_10c, _ = _run_case(m10_c, tmp_path, "cant_10c", active_dofs=active_2d, engine="native")
    res_10l, _ = _run_case(m10_l, tmp_path, "cant_10l", active_dofs=active_2d, engine="native")
    res_10c_os, _ = _run_case(m10_c, tmp_path, "cant_10c_os", active_dofs=active_2d, engine="opensees")

    f_10c = np.array([r["f"] for r in res_10c["tables"]["periods"][:4]])
    f_10l = np.array([r["f"] for r in res_10l["tables"]["periods"][:4]])
    f_10c_os = np.array([r["f"] for r in res_10c_os["tables"]["periods"][:4]])

    # Note: Native consistent includes Rayleigh rotary inertia (tiny ~0.15% shift on mode 4 for L/h=50);
    # OpenSees elasticBeamColumn -cMass omits rotary inertia and matches pure EB to < 0.1% at 10 elems.
    np.testing.assert_allclose(f_10c, f_exact, rtol=3e-3)
    np.testing.assert_allclose(f_10c_os, f_exact, rtol=1.5e-3)
    # 10-elem consistent mass is more accurate than 10-elem lumped mass across all 4 modes
    err_10c = np.max(np.abs(f_10c - f_exact) / f_exact)
    err_10l = np.max(np.abs(f_10l - f_exact) / f_exact)
    assert err_10c < err_10l

    # Timoshenko cantilever (stocky h = 0.40 m, L = 4.0 m, As > 0): Native == OpenSees ElasticTimoshenkoBeam -cMass
    mt = StructuralModel("TimoCant")
    mat_t = Material("Conc", E=30e9, nu=0.2, density=24000.0, mat_type="Concrete")
    sec_t = RectangularSection("R40", mat_t, b=0.30, h=0.40)
    mt.add_material(mat_t)
    mt.add_section(sec_t)
    na = mt.add_node(0.0, 0.0, 0.0); nb = mt.add_node(4.0, 0.0, 0.0)
    na.restraints = [True] * 6
    e_t = mt.add_element(na, nb, sec_t)
    mt.divide_frame_by_number(e_t.id, 10)
    ms_t = MassSource("MS_T")
    ms_t.include_self_mass = True; ms_t.include_patterns = False; ms_t.include_nodal_mass = False
    ms_t.consistent_mass = True
    mt.mass_sources["MS_T"] = ms_t
    mt.load_cases["MODAL"].mass_source = "MS_T"
    mt.load_cases["MODAL"].num_modes = 4
    r_nat, _ = _run_case(mt, tmp_path, "timo_nat", active_dofs=active_2d, engine="native")
    r_os, _ = _run_case(mt, tmp_path, "timo_os", active_dofs=active_2d, engine="opensees")
    f_nat = np.array([r["f"] for r in r_nat["tables"]["periods"][:4]])
    f_os = np.array([r["f"] for r in r_os["tables"]["periods"][:4]])
    np.testing.assert_allclose(f_os, f_nat, rtol=1e-4)


def _build_two_story_portal_frame(n_div=1, consistent_mass=True, use_gui_magnitudes=False):
    """2-story, 1-bay 2D XZ portal frame (L = 5 m, H = 3 m/story) with 40 kN/m beam load + self-weight."""
    m = StructuralModel(f"Portal2S_{n_div}_{consistent_mass}")
    mat = Material("C30", E=30e9, nu=0.2, density=24000.0, mat_type="Concrete")
    col_sec = RectangularSection("Col35", mat, b=0.35, h=0.35)
    beam_sec = RectangularSection("Beam30x50", mat, b=0.30, h=0.50)
    m.add_material(mat)
    m.add_section(col_sec)
    m.add_section(beam_sec)
    m.add_load_pattern("SDL", "DEAD", 0.0)

    n1 = m.add_node(0.0, 0.0, 0.0); n2 = m.add_node(5.0, 0.0, 0.0)
    n3 = m.add_node(0.0, 0.0, 3.0); n4 = m.add_node(5.0, 0.0, 3.0)
    n5 = m.add_node(0.0, 0.0, 6.0); n6 = m.add_node(5.0, 0.0, 6.0)
    n1.restraints = [True] * 6
    n2.restraints = [True] * 6

    e_c1 = m.add_element(n1, n3, col_sec)
    e_c2 = m.add_element(n2, n4, col_sec)
    e_b1 = m.add_element(n3, n4, beam_sec)
    e_c3 = m.add_element(n3, n5, col_sec)
    e_c4 = m.add_element(n4, n6, col_sec)
    e_b2 = m.add_element(n5, n6, beam_sec)

    for b_el in (e_b1, e_b2):
        if use_gui_magnitudes:
            m.assign_member_load(
                b_el.id, "SDL", 0.0, 0.0, -40000.0,
                coord_system="Global",
                distances=[0.0, 0.25, 0.75, 1.0],
                magnitudes=[-40000.0, -40000.0, -40000.0, -40000.0],
                is_relative=True,
                load_direction="Gravity",
            )
        else:
            m.assign_member_load(b_el.id, "SDL", 0.0, 0.0, -40000.0, coord_system="Global")

    if n_div > 1:
        for eid in [e_c1.id, e_c2.id, e_b1.id, e_c3.id, e_c4.id, e_b2.id]:
            m.divide_frame_by_number(eid, n_div)

    ms = MassSource("MS_PORTAL")
    ms.include_self_mass = True
    ms.include_patterns = True
    ms.include_nodal_mass = False
    ms.consistent_mass = consistent_mass
    ms.load_patterns = [("SDL", 1.0)]
    m.mass_sources["MS_PORTAL"] = ms

    m.load_cases["MODAL"].mass_source = "MS_PORTAL"
    m.load_cases["MODAL"].num_modes = 4
    return m


def test_two_story_portal_frame_consistent_vs_lumped_and_opensees(tmp_path):
    """Verify 2-story portal frame first 4 frequencies: consistent vs lumped (1 vs 10 elems) & OpenSees."""
    active_2d = [True, False, True, False, True, False]

    # Converged 10-element consistent reference
    m10_c = _build_two_story_portal_frame(n_div=10, consistent_mass=True)
    m10_l = _build_two_story_portal_frame(n_div=10, consistent_mass=False)
    m1_c = _build_two_story_portal_frame(n_div=1, consistent_mass=True)
    m1_c_gui = _build_two_story_portal_frame(n_div=1, consistent_mass=True, use_gui_magnitudes=True)
    m1_l = _build_two_story_portal_frame(n_div=1, consistent_mass=False)

    res_10c, _ = _run_case(m10_c, tmp_path, "p2s_10c", active_dofs=active_2d, engine="native")
    res_10l, _ = _run_case(m10_l, tmp_path, "p2s_10l", active_dofs=active_2d, engine="native")
    res_1c, _ = _run_case(m1_c, tmp_path, "p2s_1c", active_dofs=active_2d, engine="native")
    res_1c_gui, _ = _run_case(m1_c_gui, tmp_path, "p2s_1c_gui", active_dofs=active_2d, engine="native")
    res_1l, _ = _run_case(m1_l, tmp_path, "p2s_1l", active_dofs=active_2d, engine="native")
    res_10c_os, mf_os = _run_case(m10_c, tmp_path, "p2s_10c_os", active_dofs=active_2d, engine="opensees")

    f_10c = np.array([r["f"] for r in res_10c["tables"]["periods"][:4]])
    f_10l = np.array([r["f"] for r in res_10l["tables"]["periods"][:4]])
    f_1c = np.array([r["f"] for r in res_1c["tables"]["periods"][:4]])
    f_1c_gui = np.array([r["f"] for r in res_1c_gui["tables"]["periods"][:4]])
    f_1l = np.array([r["f"] for r in res_1l["tables"]["periods"][:4]])
    f_10c_os = np.array([r["f"] for r in res_10c_os["tables"]["periods"][:4]])

    # API uniform wz and GUI 4-station uniform magnitudes produce identical consistent mass frequencies
    np.testing.assert_allclose(f_1c_gui, f_1c, rtol=1e-9)

    # At 10 subdivisions, consistent and lumped converge to the same frequencies across all 4 modes
    np.testing.assert_allclose(f_10c, f_10l, rtol=3e-3)

    # 1-element consistent matches converged sway modes 1 & 2 closely and beats 1-element lumped
    np.testing.assert_allclose(f_1c[:2], f_10c[:2], rtol=5e-3)
    assert np.max(np.abs(f_1c[:2] - f_10c[:2]) / f_10c[:2]) < np.max(np.abs(f_1l[:2] - f_10c[:2]) / f_10c[:2])

    # Native consistent matches OpenSees consistent (-mass ... -cMass) on all 4 modes
    np.testing.assert_allclose(f_10c_os, f_10c, rtol=5e-3)

    # Participation mass ratio sanity: cumulative SumUx <= 1.0 (not > 100% from diagonal-only bug)
    last_pm = res_10c["tables"]["participation_mass"][-1]
    assert 0.0 < last_pm["SumUx"] <= 1.0 + 1e-6
    assert 0.0 < res_10c_os["tables"]["participation_mass"][-1]["SumUx"] <= 1.0 + 1e-6

    # Standalone OS_OP.run_modal also respects consistent_mass=True
    raw_os = json.loads(mf_os.read_text(encoding="utf-8"))
    conv = OS_OP.OpenCivilToOpenSees(raw_os)
    conv.build_model("MODAL")
    try:
        assert conv._use_consistent_mass is True
        t_standalone = conv.run_modal("MODAL")
        f_standalone = np.array([1.0 / t for t in t_standalone[:4]])
        np.testing.assert_allclose(f_standalone, f_10c_os, rtol=1e-4)
    finally:
        ops.wipe()


def test_consistent_mass_persistence_api_adapter_and_dialog(tmp_path):
    """Verify .mf save/load round-trip, Python API, adapter schema, and MassSourceDataDialog toggle."""
    oc.wipe()
    oc.project("ConsistentPersistence", str(tmp_path))
    oc.add_mass_source("MS_CONS", include_self_mass=True, consistent_mass=True)
    model = oc.get_active_model()
    ms = model.mass_sources["MS_CONS"]
    assert ms.consistent_mass is True
    assert "consistent_mass" in REGISTRY.writable_fields("mass_sources", ms)
    assert REGISTRY.coerce_value(ms, "consistent_mass", False, model, "mass_sources") is False
    with pytest.raises(ValueError):
        REGISTRY.coerce_value(ms, "consistent_mass", "yes", model, "mass_sources")

    mf = tmp_path / "consistent.mf"
    model.save_to_file(mf)
    loaded = StructuralModel("Reloaded")
    loaded.load_from_file(mf)
    assert loaded.mass_sources["MS_CONS"].consistent_mass is True

    # PyQt6 dialog toggle test (offscreen)
    app = QApplication.instance() or QApplication([])
    dlg = MassSourceDataDialog(loaded, loaded.mass_sources["MS_CONS"])
    try:
        assert dlg.rb_consistent_mass.isChecked() is True
        assert dlg.rb_lumped_mass.isChecked() is False
        dlg.rb_lumped_mass.setChecked(True)
        dlg.on_ok()
        assert loaded.mass_sources["MS_CONS"].consistent_mass is False
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
