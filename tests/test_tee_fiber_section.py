"""Step 3 tests: T-beam / L-beam flanged fiber sections (TeeSection & slab rebar)."""
import copy
import json
import math
import os
import tempfile

import numpy as np
import pytest

from core.api import add_tee_section, project, wipe
from core.api.adapter_families import REGISTRY
from core.api.engine import get_active_model
from app.dialogs.rebar_size_dialog import DEFAULT_REBARS
from core.model import LoadCase, NodalLoad, StructuralModel
from core.opensees_port.OS_OP import run_opensees_nonlinear_static
from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder
from core.opensees_port.os_nonlinear import ConversionError, NonlinearSectionBuilder
from core.properties import (
    ManderConfinementData,
    Material,
    NonlinearMaterialData,
    RectangularSection,
    ReinforcementData,
    TeeSection,
)
from app.graphic.opensees_section_plan import section_model_snapshot


def _conc_material(name="C30"):
    nl = NonlinearMaterialData(
        eps_c0=0.002,
        eps_cu=0.005,
        os_concrete_model="Concrete04",
        os_confinement_model="Mander",
        mander=ManderConfinementData(mander_type="Unconfined"),
    )
    mat = Material(name, E=2.8e10, nu=0.2, density=2400.0 * 9.80665, mat_type="Concrete", fy=30e6, fu=0.0)
    mat.nonlinear = nl
    return mat


def _rebar_material(name="B420", fy=420e6, fu=550e6):
    nl = NonlinearMaterialData(
        os_steel_model="ReinforcingSteel",
        rebar_eps_sh=0.015,
        rebar_eps_su=0.10,
    )
    mat = Material(name, E=2.0e11, nu=0.3, density=7850.0 * 9.80665, mat_type="Rebar", fy=fy, fu=fu)
    mat.nonlinear = nl
    return mat


def test_tee_and_l_beam_geometry_properties_and_validation():
    conc = _conc_material()

    # Degenerate rectangular limit: b_flange == b_web matches RectangularSection
    rect = RectangularSection("R", conc, b=0.30, h=0.60)
    tee_rect = TeeSection("TR", conc, h=0.60, b_flange=0.30, t_flange=0.12, b_web=0.30)
    assert math.isclose(tee_rect.A, rect.A, rel_tol=1e-12)
    assert math.isclose(tee_rect.I22, rect.I22, rel_tol=1e-12)
    assert math.isclose(tee_rect.I33, rect.I33, rel_tol=1e-12)
    assert math.isclose(tee_rect.J, rect.J, rel_tol=1e-12)
    assert math.isclose(tee_rect.Asy, rect.Asy, rel_tol=1e-12)
    assert math.isclose(tee_rect.Asz, rect.Asz, rel_tol=1e-12)
    assert len(tee_rect.get_shape_coords()) == 4

    # Symmetric T-beam: h=0.50, bw=0.25, bf=1.05, tf=0.12 -> overhangs 0.40 each
    tee = TeeSection("T1", conc, h=0.50, b_flange=1.05, t_flange=0.12, b_web=0.25)
    a_exp = 0.25 * 0.50 + 0.80 * 0.12
    zc_exp = (0.25 * 0.50 * 0.25 + 0.80 * 0.12 * 0.44) / a_exp
    i22_exp = (
        (0.25 * 0.50**3 / 12.0 + 0.25 * 0.50 * (0.25 - zc_exp) ** 2)
        + (0.80 * 0.12**3 / 12.0 + 0.80 * 0.12 * (0.44 - zc_exp) ** 2)
    )
    i33_exp = (
        0.50 * 0.25**3 / 12.0
        + 2.0 * (0.12 * 0.40**3 / 12.0 + 0.40 * 0.12 * (0.125 + 0.20) ** 2)
    )
    assert math.isclose(tee.A, a_exp, rel_tol=1e-12)
    assert math.isclose(tee._y_c, 0.0, abs_tol=1e-15)
    assert math.isclose(tee._z_c, zc_exp, rel_tol=1e-12)
    assert math.isclose(tee.I22, i22_exp, rel_tol=1e-12)
    assert math.isclose(tee.I33, i33_exp, rel_tol=1e-12)
    assert len(tee.get_shape_coords()) == 8
    y_l, y_r, z_b, z_t = tee.get_bbox_offsets()
    assert math.isclose(y_l, 0.525, rel_tol=1e-12)
    assert math.isclose(y_r, 0.525, rel_tol=1e-12)
    assert math.isclose(z_b, zc_exp, rel_tol=1e-12)
    assert math.isclose(z_t, 0.50 - zc_exp, rel_tol=1e-12)

    # Asymmetric L-beam: right overhang only (b_left=0, b_right=0.60)
    lsec = TeeSection.from_overhangs("L1", conc, h=0.50, b_web=0.25, t_flange=0.12, b_left=0.0, b_right=0.60)
    assert lsec.b_left == 0.0
    assert math.isclose(lsec.b_right, 0.60, rel_tol=1e-12)
    assert math.isclose(lsec.b_flange, 0.85, rel_tol=1e-12)
    assert math.isclose(lsec.flange_offset, 0.30, rel_tol=1e-12)
    a_l = 0.25 * 0.50 + 0.60 * 0.12
    yc_l = (0.60 * 0.12 * (0.125 + 0.30)) / a_l
    zc_l = (0.25 * 0.50 * 0.25 + 0.60 * 0.12 * 0.44) / a_l
    assert math.isclose(lsec.A, a_l, rel_tol=1e-12)
    assert math.isclose(lsec._y_c, yc_l, rel_tol=1e-12)
    assert math.isclose(lsec._z_c, zc_l, rel_tol=1e-12)
    assert len(lsec.get_shape_coords()) == 6

    with pytest.raises(ValueError):
        TeeSection("bad_tf", conc, h=0.50, b_flange=1.0, t_flange=0.50, b_web=0.25)
    with pytest.raises(ValueError):
        TeeSection("bad_bw", conc, h=0.50, b_flange=0.20, t_flange=0.12, b_web=0.25)
    with pytest.raises(ValueError):
        TeeSection("bad_off", conc, h=0.50, b_flange=0.85, t_flange=0.12, b_web=0.25, flange_offset=0.35)


def test_tee_serialization_backward_compat_api_and_adapter(tmp_path):
    # Legacy rectangular ReinforcementData omits slab_* keys in to_dict()
    legacy = ReinforcementData(
        long_bar_material="B420",
        tie_bar_material="B420",
        design_type="beam",
        config="rectangular",
        cover_top=0.05,
        cover_bottom=0.05,
        cover_side=0.04,
        top_bar_size="D16",
        top_bar_count=2,
        bottom_bar_size="D20",
        bottom_bar_count=3,
    )
    d = legacy.to_dict()
    assert not any(k.startswith("slab_") for k in d)

    # Full save/load round-trip with T-beam & L-beam + slab rebar
    wipe()
    project("TeeRoundtrip", str(tmp_path))
    model = get_active_model()
    model.rebar_sizes = copy.deepcopy(DEFAULT_REBARS)
    conc = _conc_material()
    rebar = _rebar_material("B420")
    slab_rebar = _rebar_material("SlabMesh", fy=500e6, fu=600e6)
    model.add_material(conc)
    model.add_material(rebar)
    model.add_material(slab_rebar)

    add_tee_section("TBEAM", "C30", h=0.55, b_flange=1.05, t_flange=0.12, b_web=0.25)
    lsec = REGISTRY.create("sections", model, "tee", {
        "name": "LBEAM", "material": "C30",
        "h": 0.50, "b_flange": 0.75, "t_flange": 0.12, "b_web": 0.25, "flange_offset": 0.25,
    })
    assert isinstance(lsec, TeeSection)
    lsec.b_flange = REGISTRY.coerce_value(lsec, "b_flange", 0.85, model, "sections")
    REGISTRY.finalize("sections", model, "LBEAM", {"b_flange"})
    assert math.isclose(lsec.b_right, 0.55, rel_tol=1e-12)

    reinf_t = ReinforcementData(
        long_bar_material="B420",
        tie_bar_material="B420",
        design_type="beam",
        config="rectangular",
        cover_top=0.05,
        cover_bottom=0.05,
        cover_side=0.04,
        top_bar_size="#5",
        top_bar_count=2,
        bottom_bar_size="#6",
        bottom_bar_count=3,
        tie_bar_size="#3",
        tie_spacing=0.15,
        slab_bar_material="SlabMesh",
        slab_top_bar_size="#4",
        slab_top_bar_count=4,
        slab_bottom_bar_size="#3",
        slab_bottom_bar_count=2,
        slab_cover_top=0.03,
        slab_cover_bottom=0.03,
    )
    model.sections["TBEAM"].reinforcement = reinf_t
    model.sections["LBEAM"].reinforcement = copy.deepcopy(reinf_t)
    model.sections["LBEAM"].reinforcement.slab_top_bar_count = 3
    model.sections["LBEAM"].reinforcement.slab_bottom_bar_count = 0

    path = tmp_path / "tee_roundtrip.mf"
    model.save_to_file(str(path))

    reloaded = StructuralModel("Reloaded")
    reloaded.load_from_file(str(path))
    t_loaded = reloaded.sections["TBEAM"]
    l_loaded = reloaded.sections["LBEAM"]
    assert isinstance(t_loaded, TeeSection) and isinstance(l_loaded, TeeSection)
    assert math.isclose(t_loaded.A, model.sections["TBEAM"].A, rel_tol=1e-12)
    assert math.isclose(l_loaded.flange_offset, 0.25, rel_tol=1e-12)
    assert t_loaded.reinforcement.slab_bar_material == "SlabMesh"
    assert t_loaded.reinforcement.slab_top_bar_count == 4
    assert math.isclose(t_loaded.reinforcement.slab_cover_bottom, 0.03, rel_tol=1e-12)

    snap = section_model_snapshot(reloaded)
    assert {s["name"]: s["type"] for s in snap["sections"]} == {"TBEAM": "tee", "LBEAM": "tee"}
    wipe()


def _make_cantilever_model(tee_sec, reinf, tip_disp, extra_mats=()):
    conc = tee_sec.material
    rebar = _rebar_material("B420")
    model = StructuralModel("TeeCantilever")
    model.rebar_sizes = copy.deepcopy(DEFAULT_REBARS)
    model.analysis_engine = "opensees"
    model.active_dofs = [True, False, True, False, True, False]
    model.add_material(conc)
    model.add_material(rebar)
    for m in extra_mats:
        model.add_material(m)
    tee_sec.reinforcement = reinf
    model.add_section(tee_sec)

    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(3.0, 0.0, 0.0)
    n1.restraints = [True] * 6
    el = model.add_element(n1, n2, tee_sec)

    model.add_load_pattern("Push", "OTHER", 0.0)
    model.loads.append(NodalLoad(n2.id, "Push", fz=1000.0 if tip_disp > 0 else -1000.0))
    lc = LoadCase("PUSH", "Nonlinear Static")
    model.add_load_case(lc)
    lc.loads = [("Push", 1.0)]
    lc.load_application = "Displacement Control"
    lc.disp_control_mode = "Conjugate"
    lc.disp_control_node_id = n2.id
    lc.disp_control_dof = "U3"
    lc.disp_control_magnitude = tip_disp
    lc.results_saved = "Multiple States"
    lc.max_steps = 40
    lc.opensees = {
        "fiber_mesh_mode": "uniaxial",
        "strip_bending_depth": "local3",
        "fiber_size_ratio": 24,
        "step_size": abs(tip_disp) / 25.0,
        "max_iter": 80,
        "tolerance": 1e-6,
    }
    return model, el.id


def test_tee_and_l_fiber_builder_patches_bars_and_uniaxial_strips(tmp_path):
    conc = _conc_material()
    tee = TeeSection("T_S", conc, h=0.50, b_flange=1.05, t_flange=0.12, b_web=0.25)
    lsec = TeeSection.from_overhangs("L_S", conc, h=0.50, b_web=0.25, t_flange=0.12, b_left=0.0, b_right=0.60)
    reinf = ReinforcementData(
        long_bar_material="B420",
        tie_bar_material="B420",
        design_type="beam",
        config="rectangular",
        long_bar_size="",  # Explicitly test fix for empty beam long_bar_size
        cover_top=0.04,
        cover_bottom=0.04,
        cover_side=0.035,
        top_bar_size="#5",
        top_bar_count=2,
        bottom_bar_size="#6",
        bottom_bar_count=3,
        tie_bar_size="#3",
        tie_spacing=0.15,
        slab_bar_material="SlabMesh",
        slab_top_bar_size="#4",
        slab_top_bar_count=4,
        slab_bottom_bar_size="#3",
        slab_bottom_bar_count=2,
        slab_cover_top=0.03,
        slab_cover_bottom=0.03,
    )
    slab_mat = _rebar_material("SlabMesh", fy=500e6, fu=600e6)
    model, _ = _make_cantilever_model(tee, reinf, tip_disp=0.05, extra_mats=(slab_mat,))
    lsec.reinforcement = copy.deepcopy(reinf)
    lsec.reinforcement.slab_top_bar_count = 3
    lsec.reinforcement.slab_bottom_bar_count = 0
    model.add_section(lsec)

    mf_path = tmp_path / "tee_mesh.mf"
    model.save_to_file(str(mf_path))
    data = json.loads(mf_path.read_text(encoding="utf-8"))

    # Grid mode checks
    b_grid = NonlinearSectionBuilder(data, ops=None, fiber_size_ratio=20, fiber_mesh_mode="grid")
    plan_t = b_grid.plan_section("T_S")
    assert plan_t is not None and plan_t.shape == "tee"
    assert plan_t.slab_rebar is not None
    assert len(plan_t.patches) == 3
    assert len(plan_t.bars) == 2 + 3 + 4 + 2

    # Concrete patch areas sum exactly to tee.A (no double counting at junction)
    mesh_t = b_grid.mesh_summary(plan_t)
    t_area = sum(
        (p["geom"][2] - p["geom"][0]) * (p["geom"][3] - p["geom"][1]) for p in mesh_t["patches"]
    )
    assert math.isclose(t_area, tee.A, rel_tol=1e-12)

    # Symmetric T-beam splits 4 top slab bars 2 left / 2 right symmetrically about y=0
    slab_top_ys = sorted(
        y for idx, (y, _z, _a) in enumerate(plan_t.bars)
        if plan_t.bar_meta[idx]["role"] == "slab_top"
    )
    assert len(slab_top_ys) == 4
    assert slab_top_ys[0] < -0.125 and slab_top_ys[1] < -0.125
    assert slab_top_ys[2] > 0.125 and slab_top_ys[3] > 0.125
    np.testing.assert_allclose(slab_top_ys[:2], [-slab_top_ys[3], -slab_top_ys[2]], atol=1e-12)

    # L-beam has 2 concrete patches (web + right wing) and places all 3 slab bars in right wing
    plan_l = b_grid.plan_section("L_S")
    assert plan_l is not None and len(plan_l.patches) == 2
    mesh_l = b_grid.mesh_summary(plan_l)
    l_area = sum(
        (p["geom"][2] - p["geom"][0]) * (p["geom"][3] - p["geom"][1]) for p in mesh_l["patches"]
    )
    assert math.isclose(l_area, lsec.A, rel_tol=1e-12)
    l_slab_ys = [
        plan_l.bars[idx][0] + lsec._y_c
        for idx in plan_l.slab_bars
    ]
    assert all(0.125 < y_ref < 0.125 + 0.60 for y_ref in l_slab_ys)

    # 2D Uniaxial strip mode reduces transverse subdivisions to 1 per patch while keeping area
    b_uni = NonlinearSectionBuilder(data, ops=None, fiber_size_ratio=20, fiber_mesh_mode="uniaxial",
                                    strip_bending_depth="local3")
    mesh_uni = b_uni.mesh_summary(b_uni.plan_section("T_S"), local_axes=[[1, 0, 0], [0, -1, 0], [0, 0, 1]])
    assert mesh_uni["policy"]["mode"] == "uniaxial"
    assert all(p["nz"] == 1 for p in mesh_uni["patches"])
    assert mesh_uni["concrete_count"] < mesh_t["concrete_count"]

    prev = b_uni.preview_section("T_S")
    assert len(prev["reinforcement_geometry"]["outline"]) == 8
    assert any(f.get("material_tag") == "rebar-slab" for f in prev["fibers"])


def test_opensees_tee_and_l_cantilever_asymmetric_bending_and_validity(tmp_path):
    conc = _conc_material()
    slab_mat = _rebar_material("SlabMesh", fy=500e6, fu=600e6)

    def _run_push(tip_disp, slab_top_count, with_separate_mat=False, sec_factory=None):
        sec = sec_factory(_conc_material()) if sec_factory else TeeSection(
            "T_Beam", _conc_material(), h=0.50, b_flange=1.05, t_flange=0.12, b_web=0.25
        )
        reinf = ReinforcementData(
            long_bar_material="B420",
            tie_bar_material="B420",
            design_type="beam",
            config="rectangular",
            cover_top=0.04,
            cover_bottom=0.04,
            cover_side=0.035,
            top_bar_size="#5",
            top_bar_count=2,
            bottom_bar_size="#7",
            bottom_bar_count=3,
            tie_bar_size="#3",
            tie_spacing=0.15,
            slab_bar_material="SlabMesh" if with_separate_mat and slab_top_count > 0 else "",
            slab_top_bar_size="#4" if slab_top_count > 0 else "",
            slab_top_bar_count=slab_top_count,
            slab_bottom_bar_size="",
            slab_bottom_bar_count=0,
            slab_cover_top=0.03 if slab_top_count > 0 else None,
        )
        model, _ = _make_cantilever_model(
            sec, reinf, tip_disp=tip_disp, extra_mats=(slab_mat,) if with_separate_mat else ()
        )
        mf_path = tmp_path / f"{sec.name}_{tip_disp}_{slab_top_count}.mf"
        out_path = tmp_path / f"{sec.name}_{tip_disp}_{slab_top_count}.json"
        model.save_to_file(str(mf_path))
        ok = run_opensees_nonlinear_static(
            json.loads(mf_path.read_text(encoding="utf-8")), str(out_path), "PUSH"
        )
        res = json.loads(out_path.read_text(encoding="utf-8"))
        assert ok, f"Pushover failed: {res.get('info', {}).get('failed_steps')}"
        assert res["info"]["fiber_elements"] == 1
        val = res["info"]["opensees_fiber_validity"]
        assert val["available"] is True, f"Fiber validity failed: {val}"
        return abs(res["base_reaction"]["My"]), res

    # Sagging (+Z tip disp -> top flange in compression, bottom web steel in tension)
    m_pos_no_slab, _ = _run_push(+0.06, slab_top_count=0)
    # Hogging (-Z tip disp -> bottom web concrete in compression, top steel in tension)
    m_neg_no_slab, _ = _run_push(-0.06, slab_top_count=0)
    # With 6 slab top bars in separate material
    m_pos_with_slab, _ = _run_push(+0.06, slab_top_count=6, with_separate_mat=True)
    m_neg_with_slab, res_neg_slab = _run_push(-0.06, slab_top_count=6, with_separate_mat=True)

    # T-beam positive vs negative bending capacity is distinctly asymmetric
    assert m_pos_no_slab > m_neg_no_slab * 1.15
    # Adding top slab bars significantly boosts hogging (-M) capacity while sagging (+M) changes little
    assert m_neg_with_slab > m_neg_no_slab * 1.25
    assert abs(m_pos_with_slab - m_pos_no_slab) / m_pos_no_slab < 0.05

    # Verify both rebar material tags were registered and checked in hinge strain_limits
    first_sec = next(iter(res_neg_slab["info"]["opensees_hinge_sections"].values()))
    steel_roles = [v for v in first_sec["strain_limits"]["materials"].values() if v.get("role") == "steel"]
    assert len(steel_roles) == 2

    # Also verify asymmetric L-beam fiber centroid reconstruction passes FiberValidityTracker cleanly
    m_l_neg, res_l = _run_push(
        -0.05,
        slab_top_count=3,
        with_separate_mat=True,
        sec_factory=lambda c: TeeSection.from_overhangs(
            "L_Beam", c, h=0.50, b_web=0.25, t_flange=0.12, b_left=0.0, b_right=0.60
        ),
    )
    assert m_l_neg > 0.0
    assert res_l["info"]["opensees_fiber_validity"]["available"] is True


def test_tee_section_ui_dialogs_roundtrip(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.reinforcement_dialog import ReinforcementDialog
    from app.dialogs.section_dialog import AddSectionDialog

    app = QApplication.instance() or QApplication([])
    _ = app

    model = StructuralModel("UISection")
    conc = _conc_material()
    rebar = _rebar_material("B420")
    slab_rebar = _rebar_material("SlabMesh", fy=500e6, fu=600e6)
    model.add_material(conc)
    model.add_material(rebar)
    model.add_material(slab_rebar)

    # Create T-beam reinforcement in inches via ReinforcementDialog(flanged_beam=True)
    rdlg = ReinforcementDialog(model, config="rectangular", length_unit="in", flanged_beam=True)
    assert not rdlg.slab_group.isHidden()
    assert not rdlg.radio_column.isEnabled()
    rdlg.slab_bar_mat.setCurrentIndex(rdlg.slab_bar_mat.findData("SlabMesh"))
    rdlg.slab_top_count.setText("4")
    rdlg.slab_bot_count.setText("2")
    rdlg.slab_cover_top.setText("1.5")   # 1.5 in -> 0.0381 m
    rdlg.slab_cover_bot.setText("1.25")  # 1.25 in -> 0.03175 m
    rdlg._save()
    reinf = rdlg.result_data
    assert reinf is not None
    assert reinf.design_type == "beam"
    assert reinf.slab_bar_material == "SlabMesh"
    assert reinf.slab_top_bar_count == 4
    assert reinf.slab_bottom_bar_count == 2
    assert math.isclose(reinf.slab_cover_top, 1.5 * 0.0254, rel_tol=1e-9)
    assert math.isclose(reinf.slab_cover_bottom, 1.25 * 0.0254, rel_tol=1e-9)

    # Create TeeSection in AddSectionDialog (index 8), save, and reload into dialog
    sdlg = AddSectionDialog(model, preselected_index=8, preselected_category="concrete")
    sdlg.name_edit.setText("T_UI")
    sdlg.tee_h_spin.setValue(0.6)
    sdlg.tee_bw_spin.setValue(0.3)
    sdlg.tee_bf_spin.setValue(1.1)
    sdlg.tee_tf_spin.setValue(0.15)
    sdlg.tee_off_spin.setValue(0.10)
    sdlg.pending_reinforcement = reinf
    sdlg.save()

    created = model.sections["T_UI"]
    assert isinstance(created, TeeSection)
    assert math.isclose(created.flange_offset, 0.10, rel_tol=1e-12)
    assert created.reinforcement is reinf

    # Reload into modify mode
    sdlg2 = AddSectionDialog(model, section_data=created)
    assert sdlg2.type_combo.currentIndex() == 8
    assert sdlg2.pending_reinforcement.slab_top_bar_count == 4
    assert sdlg2.preview_widget.params["type"] == "tee"
    assert len(sdlg2.preview_widget.params["rebars"]) == 3 + 3 + 4 + 2


def test_tee_planned_mesh_and_hinge_results_dialogs(tmp_path):
    """T/L flanged beams work in LoadCase Planned Fiber Mesh, OpenSees Hinge Results
    (including 1x1 overhang grid meshes and legacy fallback without snapshot), and
    Hinge Property rebar preview."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.hinge_dialog import HingePropertyDialog
    from app.dialogs.load_case_dialog import NonlinearParametersDialog
    from app.dialogs.opensees_hinge_results_dialog import OpenSeesHingeResultsDialog, _build_geometry
    from app.dialogs.opensees_planned_mesh_dialog import OpenSeesPlannedMeshDialog
    from core.properties import compute_rebar_positions

    _app = QApplication.instance() or QApplication([])
    model = StructuralModel("TeeViewers")
    model.analysis_engine = "opensees"
    model.rebar_sizes = copy.deepcopy(DEFAULT_REBARS)
    conc = _conc_material()
    rebar = _rebar_material("B420")
    model.add_material(conc)
    model.add_material(rebar)

    sym = TeeSection("Sym1x1", conc, h=0.50, b_flange=0.45, t_flange=0.10, b_web=0.25)
    sym.reinforcement = ReinforcementData(
        long_bar_material="B420",
        tie_bar_material="B420",
        design_type="beam",
        cover_top=0.04,
        cover_bottom=0.04,
        cover_side=0.04,
        top_bar_size="#5",
        top_bar_count=2,
        bottom_bar_size="#5",
        bottom_bar_count=2,
        slab_top_bar_size="#3",
        slab_top_bar_count=2,
    )
    lsec = TeeSection("L1x1", conc, h=0.50, b_flange=0.35, t_flange=0.10, b_web=0.25, flange_offset=0.05)
    lsec.reinforcement = copy.deepcopy(sym.reinforcement)
    model.add_section(sym)
    model.add_section(lsec)

    # Beam/Tee rebar preview helper
    assert len(compute_rebar_positions(sym, model.rebar_sizes)) == 6
    assert len(compute_rebar_positions(lsec, model.rebar_sizes)) == 6

    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(4.0, 0.0, 0.0)
    n3 = model.add_node(8.0, 0.0, 0.0)
    n1.restraints = [True] * 6
    n3.restraints = [True] * 6
    el1 = model.add_element(n1, n2, sym)
    el2 = model.add_element(n2, n3, lsec)
    model.assign_joint_load(n2.id, "DEAD", fz=-10000.0)

    nl_case = LoadCase("NL", "Nonlinear Static")
    nl_case.loads = [("DEAD", 1.0)]
    nl_case.opensees["fiber_size_ratio"] = 6
    model.load_cases["NL"] = nl_case

    # 1. NonlinearParametersDialog Planned Fiber Mesh snapshot + Planned Mesh Viewer (grid + uniaxial)
    lc_dlg = NonlinearParametersDialog(nl_case, model=model)
    snap = lc_dlg._opensees_mesh_snapshot()
    snap_names = {s["name"]: s for s in snap["sections"]}
    assert snap_names["Sym1x1"]["type"] == "tee"
    assert snap_names["L1x1"]["type"] == "tee"
    summary_text = lc_dlg._planned_opensees_mesh_text()
    assert "Sym1x1" in summary_text and "L1x1" in summary_text
    assert "unavailable" not in summary_text.lower()
    lc_dlg.close()

    for mode in ("grid", "uniaxial"):
        pm_dlg = OpenSeesPlannedMeshDialog(snap, {"fiber_mesh_mode": mode, "fiber_size_ratio": 6})
        assert pm_dlg.combo_frame.count() == 2
        for idx in range(2):
            pm_dlg.combo_frame.setCurrentIndex(idx)
            assert pm_dlg.geometry is not None
            assert all(cell is not None for cell in pm_dlg.geometry["cells"])
            assert pm_dlg.geometry["warning"] is None
        pm_dlg.close()

    # 2. HingePropertyDialog shows full T/L rebar dots & disables native automatic calculation cleanly
    hp_dlg = HingePropertyDialog(model)
    hp_dlg.section_combo.setCurrentText("Sym1x1")
    assert not hp_dlg.default_radio.isEnabled()
    assert len(hp_dlg.preview_widget.rebars) == 6
    hp_dlg.close()

    # 3. Recorded OpenSees Hinge Results dialog with coarse 1x1 overhangs on both Sym & L beams
    mf = tmp_path / "tee_view.mf"
    model.save_to_file(mf)
    raw = json.loads(mf.read_text(encoding="utf-8"))
    raw["load_cases"] = [
        {
            "name": "NL",
            "type": "Nonlinear Static",
            "loads": [["DEAD", 1.0]],
            "geom_nonlin": "None",
            "nl_params": {"target_steps": 1, "max_total_steps": 5, "results_saved": "Multiple States"},
            "opensees": {"fiber_mesh_mode": "grid", "fiber_size_ratio": 6},
        }
    ]
    out_json = tmp_path / "tee_view_NL_results.json"
    assert run_opensees_nonlinear_static(raw, str(out_json), "NL")

    res_dlg = OpenSeesHingeResultsDialog(None, model, str(tmp_path / "tee_view"), {"NL": str(out_json)})
    assert res_dlg.status == "ok"
    res_dlg.tabs.setCurrentIndex(1)
    seen = set()
    for idx in range(res_dlg.combo_section.count()):
        res_dlg.combo_section.setCurrentIndex(idx)
        sec = res_dlg._section()
        seen.add(sec["section_name"])
        geo = res_dlg._geometry()
        assert geo is not None and geo["warning"] is None
        assert all(cell is not None for cell in geo["cells"])
        for cell in geo["cells"]:
            assert float(np.ptp(cell[:, 0])) < 0.30 and float(np.ptp(cell[:, 1])) < 0.30
        # Also verify current-model fallback when saved reinforcement_geometry / polygon are stripped
        legacy_sec = copy.deepcopy(sec)
        legacy_sec.pop("reinforcement_geometry", None)
        for fib in legacy_sec["fibers"]:
            fib.pop("polygon", None)
        legacy_geo = _build_geometry(model, legacy_sec)
        assert legacy_geo["warning"] is None
        for cell in legacy_geo["cells"]:
            if cell is not None:
                assert float(np.ptp(cell[:, 0])) < 0.30 and float(np.ptp(cell[:, 1])) < 0.30
    assert seen == {"Sym1x1", "L1x1"}
    res_dlg.close()
