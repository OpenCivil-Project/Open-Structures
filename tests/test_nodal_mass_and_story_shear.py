import copy
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import openseespy.opensees as ops
import pytest

import core.api as oc
from app.dialogs.rebar_size_dialog import DEFAULT_REBARS
from core.api.adapter_families import REGISTRY
from core.mesh import FrameElement
from core.model import MassSource, StructuralModel
from core.opensees_port import OS_OP
from core.opensees_port import os_time_history as th
from core.properties import (
    Material,
    ManderConfinementData,
    NonlinearMaterialData,
    RectangularSection,
    ReinforcementData,
    TeeSection,
)
from core.solver.LTHA.plot_function_sources import (
    OpenSeesTHCaseData,
    StoryDriftSource,
    StoryShearSource,
)
from core.solver.modal.modal_engine import run_modal_analysis
from core.units import UnitConverter, unit_registry


def test_nodal_mass_model_roundtrip_api_adapter_and_units(tmp_path):
    conv = UnitConverter()
    conv.set_unit_system("kip, in, F")
    assert conv.mass_unit == "kip\u00b7s\u00b2/in"
    assert conv.rot_inertia_unit == "kip\u00b7in\u00b7s\u00b2"
    m_si = conv.from_display_mass(0.05)  # 0.05 kip*s^2/in -> kg
    assert m_si == pytest.approx(0.05 * 4448.2216152605 / 0.0254, rel=1e-12)
    assert conv.to_display_mass(m_si) == pytest.approx(0.05, rel=1e-12)
    r_si = conv.from_display_rot_inertia(12.0)
    assert conv.to_display_rot_inertia(r_si) == pytest.approx(12.0, rel=1e-12)

    si = UnitConverter()
    si.set_unit_system("N, m, C")
    assert si.mass_unit == "kg"
    assert si.rot_inertia_unit == "kg\u00b7m\u00b2"

    # Python API + StructuralModel.assign_nodal_mass + .mf round-trip
    oc.wipe()
    oc.project("MassTest", str(tmp_path))
    model = oc.get_active_model()
    n1 = oc.node(0.0, 0.0, 0.0)
    n2 = oc.node(0.0, 0.0, 3.0)
    oc.nodal_mass(n2, mx=1500.0, my=1200.0, mz=800.0, rz=450.0)
    assert model.nodes[n2].mass == [1500.0, 1200.0, 800.0, 0.0, 0.0, 450.0]

    # Add & delete modes
    oc.nodal_mass(n2, mx=500.0, mode="add")
    assert model.nodes[n2].mass == [2000.0, 1200.0, 800.0, 0.0, 0.0, 450.0]
    with pytest.raises(ValueError):
        model.assign_nodal_mass(n2, mx=-1.0)
    with pytest.raises(ValueError):
        model.assign_nodal_mass(n2, mz=float("nan"))

    mf = tmp_path / "nodal_mass.mf"
    model.save_to_file(mf)
    raw = json.loads(mf.read_text(encoding="utf-8"))
    raw_nodes = {n["id"]: n for n in raw["nodes"]}
    assert "mass" not in raw_nodes[n1]
    assert raw_nodes[n2]["mass"] == [2000.0, 1200.0, 800.0, 0.0, 0.0, 450.0]

    loaded = StructuralModel("Loaded")
    loaded.load_from_file(mf)
    assert loaded.nodes[n1].mass is None
    assert loaded.nodes[n2].mass == [2000.0, 1200.0, 800.0, 0.0, 0.0, 450.0]

    # Adapter validation
    assert "mass" in REGISTRY.writable_fields("nodes", model.nodes[n2])
    assert REGISTRY.coerce_value(model.nodes[n1], "mass", [100, 100, 0, 0, 0, 5], model, "nodes") == [
        100.0, 100.0, 0.0, 0.0, 0.0, 5.0,
    ]
    assert REGISTRY.coerce_value(model.nodes[n1], "mass", [0, 0, 0, 0, 0, 0], model, "nodes") is None
    assert REGISTRY.coerce_value(model.nodes[n1], "mass", None, model, "nodes") is None
    for bad in ([1.0, 2.0, 3.0], [-1.0, 0, 0, 0, 0, 0], [float("inf"), 0, 0, 0, 0, 0], [True, 0, 0, 0, 0, 0]):
        with pytest.raises(ValueError):
            REGISTRY.coerce_value(model.nodes[n1], "mass", bad, model, "nodes")


def test_direct_nodal_mass_native_opensees_and_analytic_modal_parity(tmp_path):
    """2-story 2D XZ frame with massless members and pure direct nodal mass."""
    m_model = StructuralModel("ModalParity")
    mat = Material("ZeroRho", E=30e9, nu=0.2, density=0.0, mat_type="Steel")
    col_sec = RectangularSection("Col", mat, h=0.35, b=0.35)
    beam_sec = RectangularSection("Beam", mat, h=0.40, b=0.30)
    m_model.add_material(mat)
    m_model.add_section(col_sec)
    m_model.add_section(beam_sec)

    # 1-bay, 2-story XZ frame, H = 3 m each, L = 4 m
    n1 = m_model.add_node(0.0, 0.0, 0.0)
    n2 = m_model.add_node(4.0, 0.0, 0.0)
    n3 = m_model.add_node(0.0, 0.0, 3.0)
    n4 = m_model.add_node(4.0, 0.0, 3.0)
    n5 = m_model.add_node(0.0, 0.0, 6.0)
    n6 = m_model.add_node(4.0, 0.0, 6.0)
    for nb in (n1, n2):
        nb.restraints = [True] * 6

    m_model.add_constraint("S1", "Z")
    m_model.add_constraint("S2", "Z")
    n3.diaphragm_name = n4.diaphragm_name = "S1"
    n5.diaphragm_name = n6.diaphragm_name = "S2"

    # Story 1: 8000 kg total, Story 2: 6000 kg total (decoupled from any gravity load!)
    m_model.assign_nodal_mass(n3.id, mx=4000.0, mz=4000.0)
    m_model.assign_nodal_mass(n4.id, mx=4000.0, mz=4000.0)
    m_model.assign_nodal_mass(n5.id, mx=3000.0, mz=3000.0)
    m_model.assign_nodal_mass(n6.id, mx=3000.0, mz=3000.0)

    m_model.add_element(n1, n3, col_sec)
    m_model.add_element(n2, n4, col_sec)
    m_model.add_element(n3, n4, beam_sec)
    m_model.add_element(n3, n5, col_sec)
    m_model.add_element(n4, n6, col_sec)
    m_model.add_element(n5, n6, beam_sec)

    ms = MassSource("OnlyNodal")
    ms.include_self_mass = False
    ms.include_patterns = False
    ms.include_nodal_mass = True
    m_model.mass_sources["OnlyNodal"] = ms
    m_model.load_cases["Modes"] = copy.deepcopy(m_model.load_cases["MODAL"])
    m_model.load_cases["Modes"].name = "Modes"
    m_model.load_cases["Modes"].mass_source = "OnlyNodal"
    m_model.load_cases["Modes"].num_modes = 2

    mf_nat = tmp_path / "modal_nat.mf"
    m_model.analysis_engine = "native"
    m_model.save_to_file(mf_nat)
    raw = json.loads(mf_nat.read_text(encoding="utf-8"))
    raw["info"]["active_dofs"] = [True, False, True, False, True, False]
    mf_nat.write_text(json.dumps(raw), encoding="utf-8")

    mf_os = tmp_path / "modal_os.mf"
    raw_os = copy.deepcopy(raw)
    raw_os["info"]["analysis_engine"] = "opensees"
    mf_os.write_text(json.dumps(raw_os), encoding="utf-8")

    out_nat = tmp_path / "nat_modal.json"
    out_os = tmp_path / "os_modal.json"
    run_modal_analysis(str(mf_nat), str(out_nat), "Modes")
    run_modal_analysis(str(mf_os), str(out_os), "Modes")

    nm = json.loads(out_nat.read_text(encoding="utf-8"))
    om = json.loads(out_os.read_text(encoding="utf-8"))
    assert nm["status"] == "SUCCESS", nm
    assert om["status"] == "SUCCESS", om
    assert nm["total_mass"]["x"] == pytest.approx(14000.0, rel=1e-9)
    assert om["total_mass"]["x"] == pytest.approx(14000.0, rel=1e-9)

    t_nat = [r["T"] for r in nm["tables"]["periods"]]
    t_os = [r["T"] for r in om["tables"]["periods"]]
    np.testing.assert_allclose(t_os, t_nat, rtol=1e-4)

    # Also test standalone OS_OP.run_modal path directly
    conv = OS_OP.OpenCivilToOpenSees(raw_os)
    conv.build_model("Modes")
    try:
        t_standalone = conv.run_modal("Modes")
        np.testing.assert_allclose(t_standalone[:2], t_nat[:2], rtol=5e-4)
    finally:
        ops.wipe()

    # Verify turning include_nodal_mass=False produces E105 zero mass
    raw_off = copy.deepcopy(raw)
    for s in raw_off["mass_sources"]:
        if s["name"] == "OnlyNodal":
            s["include_nodal_mass"] = False
    mf_off = tmp_path / "modal_off.mf"
    mf_off.write_text(json.dumps(raw_off), encoding="utf-8")
    out_off = tmp_path / "off_modal.json"
    run_modal_analysis(str(mf_off), str(out_off), "Modes")
    res_off = json.loads(out_off.read_text(encoding="utf-8"))
    assert res_off["status"] == "FAILED"
    assert "zero mass" in res_off["error"]["desc"].lower()


def _make_unconfined_concrete(name, fc_pa, ec_pa):
    nl = NonlinearMaterialData(
        eps_c0=0.002,
        eps_cu=0.005,
        os_concrete_model="Concrete04",
        os_confinement_model="Mander",
        mander=ManderConfinementData(mander_type="Unconfined"),
    )
    return Material(name, E=ec_pa, nu=0.2, density=0.0, mat_type="Concrete", fy=fc_pa, fu=0.0, nonlinear=nl)


def _make_steel(name, fy_pa, es_pa):
    nl = NonlinearMaterialData(
        os_steel_model="ReinforcingSteel",
        rebar_eps_sh=0.015,
        rebar_eps_su=0.10,
    )
    return Material(name, E=es_pa, nu=0.3, density=0.0, mat_type="Rebar", fy=fy_pa, fu=1.25 * fy_pa, nonlinear=nl)


def test_end_to_end_3story_rc_frame_steps_1_through_5(tmp_path):
    """End-to-end 3-story 2D XZ RC frame combining Imperial inputs (Step 1),
    2D Rigid Diaphragms (Step 2), T-Beam fibers (Step 3), Chained TH with settle
    buffer (Step 4), and Direct Nodal Mass + Story Shear Aggregation (Step 5)."""
    u = UnitConverter()
    u.set_unit_system("kip, in, F")
    in_to_m = u.from_display_length
    ksi_to_pa = u.from_display_pressure
    kip_to_n = u.from_display_force
    m_kip_s2_in = u.from_display_mass

    fc = ksi_to_pa(4.0)
    ec = 4700e6 * math.sqrt(fc / 1e6)
    fy = ksi_to_pa(60.0)
    es = ksi_to_pa(29000.0)

    model = StructuralModel("Shake3Story")
    model.analysis_engine = "opensees"
    model.rebar_sizes = copy.deepcopy(DEFAULT_REBARS)
    conc = _make_unconfined_concrete("Conc4", fc, ec)
    rebar = _make_steel("Gr60", fy, es)
    slab_bar = _make_steel("SlabWire", ksi_to_pa(50.0), es)
    model.add_material(conc)
    model.add_material(rebar)
    model.add_material(slab_bar)

    # 10" x 10" RC Columns (254 mm)
    col_sec = RectangularSection("RC_Col", conc, h=in_to_m(10.0), b=in_to_m(10.0))
    col_sec.reinforcement = ReinforcementData(
        long_bar_material="Gr60",
        tie_bar_material="Gr60",
        design_type="column",
        config="rectangular",
        clear_cover=in_to_m(1.0),
        num_bars_3dir=3,
        num_bars_2dir=3,
        long_bar_size="#5",
        tie_bar_size="#3",
        tie_spacing=in_to_m(4.0),
        num_ties_3dir=2,
        num_ties_2dir=2,
    )
    model.add_section(col_sec)

    # Monolithic T-beam: h=14", b_web=8", b_flange=30", t_flange=3.5"
    beam_sec = TeeSection(
        "RC_TBeam",
        conc,
        h=in_to_m(14.0),
        b_flange=in_to_m(30.0),
        t_flange=in_to_m(3.5),
        b_web=in_to_m(8.0),
    )
    beam_sec.reinforcement = ReinforcementData(
        long_bar_material="Gr60",
        tie_bar_material="Gr60",
        design_type="beam",
        cover_top=in_to_m(1.25),
        cover_bottom=in_to_m(1.25),
        cover_side=in_to_m(1.25),
        top_bar_size="#5",
        top_bar_count=3,
        bottom_bar_size="#5",
        bottom_bar_count=3,
        tie_bar_size="#3",
        tie_spacing=in_to_m(4.0),
        slab_bar_material="SlabWire",
        slab_top_bar_size="#3",
        slab_top_bar_count=4,
        slab_bottom_bar_size="#3",
        slab_bottom_bar_count=4,
        slab_cover_top=in_to_m(0.75),
        slab_cover_bottom=in_to_m(0.75),
    )
    model.add_section(beam_sec)

    # 3 stories: 120 in (3.048 m), 108 in (2.7432 m), 108 in (2.7432 m); bay = 144 in (3.6576 m)
    z_levels = [0.0, in_to_m(120.0), in_to_m(228.0), in_to_m(336.0)]
    bay = in_to_m(144.0)
    left = [model.add_node(0.0, 0.0, z) for z in z_levels]
    right = [model.add_node(bay, 0.0, z) for z in z_levels]
    left[0].restraints = [True] * 6
    right[0].restraints = [True] * 6

    for lvl in (1, 2, 3):
        cname = f"Floor{lvl}"
        model.add_constraint(cname, "Z")
        left[lvl].diaphragm_name = cname
        right[lvl].diaphragm_name = cname
        # Direct lumped mass decoupled from gravity loads: 0.04 kip*s^2/in (~7005 kg) per side
        m_floor = m_kip_s2_in(0.04)
        model.assign_nodal_mass(left[lvl].id, mx=m_floor, mz=m_floor)
        model.assign_nodal_mass(right[lvl].id, mx=m_floor, mz=m_floor)

    # Mix column node order (story 2 right column drawn top-down) to verify order independence
    col_elems = []
    for lvl in range(3):
        c1 = model.add_element(left[lvl], left[lvl + 1], col_sec)
        if lvl == 1:
            c2 = model.add_element(right[lvl + 1], right[lvl], col_sec)
        else:
            c2 = model.add_element(right[lvl], right[lvl + 1], col_sec)
        b1 = model.add_element(left[lvl + 1], right[lvl + 1], beam_sec)
        col_elems.append(sorted((c1.id, c2.id)))

    # Pure direct nodal mass source
    ms = MassSource("LumpedOnly")
    ms.include_self_mass = False
    ms.include_patterns = False
    ms.include_nodal_mass = True
    model.mass_sources["LumpedOnly"] = ms

    # Gravity loads decoupled from mass (5 kips per column joint per floor)
    model.assign_joint_load(left[1].id, "DEAD", fz=-kip_to_n(5.0))
    model.assign_joint_load(right[1].id, "DEAD", fz=-kip_to_n(5.0))
    model.assign_joint_load(left[2].id, "DEAD", fz=-kip_to_n(5.0))
    model.assign_joint_load(right[2].id, "DEAD", fz=-kip_to_n(5.0))
    model.assign_joint_load(left[3].id, "DEAD", fz=-kip_to_n(4.0))
    model.assign_joint_load(right[3].id, "DEAD", fz=-kip_to_n(4.0))

    mf_path = tmp_path / "shake_3story.mf"
    model.save_to_file(mf_path)
    data = json.loads(mf_path.read_text(encoding="utf-8"))
    data["info"]["active_dofs"] = [True, False, True, False, True, False]

    # Simple smooth sine pulse ground motions (converted from in/s^2)
    dt = 0.01
    t = np.arange(0.0, 0.30 + dt / 2.0, dt)
    pulse = np.sin(2.0 * np.pi * t / 0.30) * u.from_display_acceleration(180.0)
    data["th_functions"] = [
        {"name": "Pulse1", "dt": dt, "values": pulse.tolist()},
        {"name": "Pulse2", "dt": dt, "values": (0.7 * pulse).tolist()},
    ]

    data["load_cases"] = [
        {
            "name": "Gravity",
            "type": "Nonlinear Static",
            "loads": [["DEAD", 1.0]],
            "geom_nonlin": "P-Delta",
            "nl_params": {
                "target_steps": 4,
                "max_total_steps": 40,
                "disp_control_node_id": left[3].id,
                "disp_control_dof": "U1",
                "results_saved": "Final Only",
            },
            "opensees": {
                "n_int_pts": 3,
                "fiber_size_ratio": 10,
                "fiber_mesh_mode": "uniaxial",
                "max_iter": 60,
                "tolerance": 1e-6,
            },
        },
        {
            "name": "EQ1",
            "type": "Time History",
            "th_type": "Nonlinear (Direct Integration)",
            "mass_source": "LumpedOnly",
            "th_loads": [("U1", "Pulse1", 1.0)],
            "th_dt": dt,
            "th_duration": 0.30,
            "th_free_vib_tail": 0.05,
            "th_settle_buffer_s": 0.0,
            "th_integrator": "Newmark",
            "th_gamma": 0.5,
            "th_beta": 0.25,
            "th_damping_mode": "Rayleigh",
            "th_rayleigh_stiffness": "Initial",
            "th_zeta": 0.02,
            "th_t1": "Auto",
            "th_t2": "Auto",
            "th_output_stride": 1,
            "geom_nonlin": "P-Delta",
            "nl_params": {
                "continue_from_case": "Gravity",
                "disp_control_node_id": left[3].id,
                "disp_control_dof": "U1",
                "results_saved": "Multiple States",
                "max_saved_states": 12,
            },
            "opensees": {
                "n_int_pts": 3,
                "fiber_size_ratio": 10,
                "fiber_mesh_mode": "uniaxial",
                "max_iter": 60,
                "tolerance": 1e-6,
            },
        },
        {
            "name": "EQ2",
            "type": "Time History",
            "th_type": "Nonlinear (Direct Integration)",
            "mass_source": "LumpedOnly",
            "th_loads": [("U1", "Pulse2", 1.0)],
            "th_dt": dt,
            "th_duration": 0.30,
            "th_free_vib_tail": 0.05,
            "th_settle_buffer_s": 0.05,
            "th_integrator": "Newmark",
            "th_gamma": 0.5,
            "th_beta": 0.25,
            "th_damping_mode": "Rayleigh",
            "th_rayleigh_stiffness": "Initial",
            "th_zeta": 0.02,
            "th_t1": "Auto",
            "th_t2": "Auto",
            "th_output_stride": 1,
            "geom_nonlin": "P-Delta",
            "nl_params": {
                "continue_from_case": "EQ1",
                "disp_control_node_id": left[3].id,
                "disp_control_dof": "U1",
                "results_saved": "Multiple States",
                "max_saved_states": 12,
            },
            "opensees": {
                "n_int_pts": 3,
                "fiber_size_ratio": 10,
                "fiber_mesh_mode": "uniaxial",
                "max_iter": 60,
                "tolerance": 1e-6,
            },
        },
    ]

    out1 = tmp_path / "shake_EQ1_results.json"
    out2 = tmp_path / "shake_EQ2_results.json"
    outcomes = th.run_opensees_time_history_chain(data, {"EQ1": out1, "EQ2": out2}, "EQ2")
    assert outcomes == {"EQ1": True, "EQ2": True}

    for out_path in (out1, out2):
        res = json.loads(out_path.read_text(encoding="utf-8"))
        assert res["status"] == "SUCCESS", res
        assert res["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"
        stories = res["info"]["stories"]
        assert [s["story"] for s in stories] == [1, 2, 3]
        assert [s["label"] for s in stories] == ["Story 1", "Story 2", "Story 3"]
        for k, st in enumerate(stories):
            assert st["height"] == pytest.approx(z_levels[k + 1] - z_levels[k], abs=1e-6)
            assert st["elements"] == col_elems[k]

        with np.load(res["history_path"]) as h:
            # Equilibrium identity: Story 1 shear == -base_reaction_history[:, :2] at EVERY step!
            np.testing.assert_allclose(
                h["story_shear_1"][:, 0],
                -h["base_reaction_history"][:, 0],
                rtol=1e-9,
                atol=1e-6,
            )
            # Drift identity for every story
            for k in (1, 2, 3):
                h_k = stories[k - 1]["height"]
                u_bot = 0.5 * (h[f"node_{left[k - 1].id}"][:, 0] + h[f"node_{right[k - 1].id}"][:, 0])
                u_top = 0.5 * (h[f"node_{left[k].id}"][:, 0] + h[f"node_{right[k].id}"][:, 0])
                expected_drift = (u_top - u_bot) / h_k
                np.testing.assert_allclose(h[f"story_drift_{k}"][:, 0], expected_drift, atol=1e-12)
                assert res["story_shear_abs"][str(k)][0] == pytest.approx(
                    float(np.max(np.abs(h[f"story_shear_{k}"][:, 0]))), rel=1e-9
                )
                assert res["story_drift_abs"][str(k)][0] == pytest.approx(
                    float(np.max(np.abs(h[f"story_drift_{k}"][:, 0]))), rel=1e-9
                )

        # Plot function sources
        case = OpenSeesTHCaseData(str(out_path), res)
        try:
            ts, vs, ls = StoryShearSource(story=2, direction="X").get_series(case)
            td, vd, ld = StoryDriftSource(story=2, direction="X", ratio=True).get_series(case)
            ti, vi, li = StoryDriftSource(story=2, direction="X", ratio=False).get_series(case)
            assert len(ts) == len(vs) == len(td) == len(vd) == len(ti) == len(vi)
            assert "Story 2 Shear X" in ls
            assert "Story 2 Drift Ratio X" in ld
            assert np.max(np.abs(vs)) > 1e3
            np.testing.assert_allclose(vd * stories[1]["height"], vi, atol=1e-12)
        finally:
            case.close()


def test_story_aggregator_noop_for_horizontal_beam(tmp_path):
    """Models without vertical stories omit story metadata without failing."""
    model = StructuralModel("FlatBeam")
    mat = Material("S", E=200e9, nu=0.3, density=7850.0 * 9.80665, mat_type="Steel")
    sec = RectangularSection("R", mat, h=0.3, b=0.2)
    model.add_material(mat)
    model.add_section(sec)
    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(4.0, 0.0, 0.0)
    n1.restraints = [True] * 6
    n2.restraints = [False, True, True, True, True, False]
    model.add_element(n1, n2, sec)
    model.assign_nodal_mass(n2.id, mx=1000.0)

    mf = tmp_path / "flat.mf"
    model.save_to_file(mf)
    data = json.loads(mf.read_text(encoding="utf-8"))
    data["mass_sources"] = [{"name": "M", "include_self_mass": False, "include_patterns": False, "include_nodal_mass": True, "load_patterns": []}]
    data["th_functions"] = [{"name": "S", "dt": 0.01, "values": [0.0, 1.0, 0.0, -1.0, 0.0]}]
    data["load_cases"] = [
        {
            "name": "TH",
            "type": "Time History",
            "th_type": "Linear (Direct Integration)",
            "mass_source": "M",
            "th_loads": [("U1", "S", 1.0)],
            "th_dt": 0.01,
            "th_duration": 0.04,
            "th_free_vib_tail": 0.0,
            "th_integrator": "Newmark",
            "th_gamma": 0.5,
            "th_beta": 0.25,
            "th_damping_mode": "Rayleigh",
            "th_zeta": 0.0,
        }
    ]
    out = tmp_path / "flat_TH_results.json"
    assert th.run_opensees_time_history(data, out, "TH")
    res = json.loads(out.read_text(encoding="utf-8"))
    assert "stories" not in res["info"]
    assert "story_shear_abs" not in res


def test_qt_ui_assign_mass_mass_source_and_story_plot_dialogs(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])

    from app.dialogs.assign_mass_dialog import AssignJointMassDialog
    from app.dialogs.mass_source_dialog import MassSourceDataDialog
    from app.dialogs.plot_function_dialog import AddPlotFunctionDialog, PlotFunctionDisplayDialog

    model = StructuralModel("UIMass")
    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(0.0, 0.0, 3.0)
    pushed = []

    class DummyMW:
        def __init__(self, m):
            self.model = m
            self.selected_node_ids = [n2.id]
            self.selected_ids = []
            self.status = None
            self._supports_only_refresh = False

        def add_command(self, cmd):
            cmd.redo()
            pushed.append(cmd)

    orig_units = unit_registry.current_unit_label
    try:
        unit_registry.set_unit_system("kip, in, F")
        mw = DummyMW(model)
        dlg = AssignJointMassDialog(mw)
        assert dlg.lbl_trans_units[0].text() == "kip\u00b7s\u00b2/in"
        dlg.in_mx.setText("0.02")
        dlg.in_rz.setText("5.0")
        assert dlg.apply_masses()
        assert len(pushed) == 1
        assert model.nodes[n2.id].mass[0] == pytest.approx(unit_registry.from_display_mass(0.02), rel=1e-12)
        assert model.nodes[n2.id].mass[5] == pytest.approx(unit_registry.from_display_rot_inertia(5.0), rel=1e-12)
        pushed[0].undo()
        assert model.nodes[n2.id].mass is None
        pushed[0].redo()
        assert model.nodes[n2.id].mass is not None

        # Weight mode
        mw.selected_node_ids = [n1.id]
        dlg.rb_weight.setChecked(True)
        assert dlg.lbl_trans_units[0].text() == "kip"
        dlg.in_mx.setText("10.0")
        assert dlg.apply_masses()
        expected_kg = unit_registry.from_display_force(10.0) / 9.80665
        assert model.nodes[n1.id].mass[0] == pytest.approx(expected_kg, rel=1e-12)
        dlg.close()

        # MassSourceDataDialog toggle
        ms = MassSource("MS1")
        ms_dlg = MassSourceDataDialog(model, ms)
        ms_dlg.chk_nodal_mass.setChecked(False)
        ms_dlg.on_ok()
        assert ms.include_nodal_mass is False
        ms_dlg.close()

        # Story Shear / Story Drift in AddPlotFunctionDialog & PlotFunctionDisplayDialog serialization
        npz_path = tmp_path / "c_TH_OSTH_history.npz"
        np.savez(
            npz_path,
            time=np.array([0.0, 0.01]),
            ground_velocity=np.zeros((2, 6)),
            story_shear_1=np.array([[0.0, 0.0], [4448.2216152605, 0.0]]),
            story_drift_1=np.array([[0.0, 0.0], [0.005, 0.0]]),
            story_disp_1=np.array([[0.0, 0.0], [0.015, 0.0]]),
        )
        json_path = tmp_path / "c_TH_results.json"
        res_payload = {
            "status": "SUCCESS",
            "history_path": str(npz_path),
            "accel_history": {"X": [0.0, 0.0]},
            "info": {
                "engine": "opensees",
                "type": "Time History",
                "case_name": "TH",
                "dt": 0.01,
                "history_dt": 0.01,
                "directions": ["X"],
                "stories": [{"story": 1, "label": "Story 1", "z_bot": 0.0, "z_top": 3.0, "height": 3.0, "elements": [1], "nodes_bot": [1], "nodes_top": [2]}],
            },
        }
        json_path.write_text(json.dumps(res_payload), encoding="utf-8")
        case_data = OpenSeesTHCaseData(str(json_path), res_payload)
        try:
            add_dlg = AddPlotFunctionDialog(case_data=case_data, model=model)
            items = [add_dlg.type_combo.itemText(i) for i in range(add_dlg.type_combo.count())]
            assert "Story Shear" in items and "Story Drift" in items
            add_dlg.type_combo.setCurrentText("Story Shear")
            add_dlg._on_ok()
            s_shear = add_dlg.get_sources()[0]
            assert isinstance(s_shear, StoryShearSource)

            add_dlg.type_combo.setCurrentText("Story Drift")
            add_dlg._on_ok()
            s_drift = add_dlg.get_sources()[0]
            assert isinstance(s_drift, StoryDriftSource)
            add_dlg.close()

            model.file_path = str(tmp_path / "c.mf")
            model.plot_functions = [
                {"kind": "StoryShearSource", "story": 1, "direction": "X", "checked": True, "name": "S1 Shear"},
                {"kind": "StoryDriftSource", "story": 1, "direction": "X", "ratio": True, "checked": True, "name": "S1 Drift"},
            ]
            disp_dlg = PlotFunctionDisplayDialog(model=model)
            assert len(disp_dlg.defined_functions) == 2
            assert isinstance(disp_dlg.defined_functions[0], StoryShearSource)
            assert isinstance(disp_dlg.defined_functions[1], StoryDriftSource)
            shear_disp, unit_s = disp_dlg._display_series(disp_dlg.defined_functions[0], np.array([4448.2216152605]))
            drift_disp, unit_d = disp_dlg._display_series(disp_dlg.defined_functions[1], np.array([0.005]))
            assert unit_s == "kip" and shear_disp[0] == pytest.approx(1.0, rel=1e-9)
            assert unit_d == "%" and drift_disp[0] == pytest.approx(0.5, rel=1e-9)
            disp_dlg.close()
        finally:
            case_data.close()
    finally:
        unit_registry.set_unit_system(orig_units)


def test_direct_nodal_mass_drives_rsa_and_native_ltha(tmp_path):
    """Verify direct nodal masses drive RSA base shear & Native LTHA response cleanly."""
    from core.model import LoadCase
    from core.solver.LTHA.ltha_engine import run_ltha_analysis
    from core.solver.RSA.rsa_engine import RSAEngine

    m = StructuralModel("RSALTHAMass")
    mat = Material("ZeroRho", E=30e9, nu=0.2, density=0.0, mat_type="Steel")
    col = RectangularSection("Col", mat, h=0.35, b=0.35)
    beam = RectangularSection("Beam", mat, h=0.40, b=0.30)
    m.add_material(mat)
    m.add_section(col)
    m.add_section(beam)

    n1 = m.add_node(0.0, 0.0, 0.0)
    n2 = m.add_node(4.0, 0.0, 0.0)
    n3 = m.add_node(0.0, 0.0, 3.0)
    n4 = m.add_node(4.0, 0.0, 3.0)
    n1.restraints = [True] * 6
    n2.restraints = [True] * 6
    m.add_constraint("Roof", "Z")
    n3.diaphragm_name = n4.diaphragm_name = "Roof"
    m.add_element(n1, n3, col)
    m.add_element(n2, n4, col)
    m.add_element(n3, n4, beam)

    # Pure direct nodal mass (zero self mass, zero gravity loads): 5000 kg total
    m.assign_nodal_mass(n3.id, mx=2500.0, mz=2500.0)
    m.assign_nodal_mass(n4.id, mx=2500.0, mz=2500.0)

    ms = MassSource("OnlyNodal")
    ms.include_self_mass = False
    ms.include_patterns = False
    ms.include_nodal_mass = True
    m.mass_sources["OnlyNodal"] = ms

    m.load_cases["MODAL"].mass_source = "OnlyNodal"
    m.load_cases["MODAL"].num_modes = 2

    m.functions["FlatHalfG"] = {
        "name": "FlatHalfG",
        "type": "Arbitrary",
        "Mode": "Table",
        "Table": [[0.0, 0.5], [10.0, 0.5]],
        "Interp": "linear",
        "OrdinateScale": 9.80665,
        "Xi0": 0.05,
        "Correction": "None",
    }
    m.th_functions["PulseX"] = {
        "name": "PulseX",
        "dt": 0.01,
        "values": (np.sin(2.0 * np.pi * np.arange(0.0, 0.25, 0.01) / 0.25) * 4.0).tolist(),
    }
    ltha_case = LoadCase("LTHA_Mass", "Linear Time History Analysis")
    ltha_case.ltha_loads = [("X", "PulseX", 1.0)]
    ltha_case.damping = 0.02
    m.load_cases["LTHA_Mass"] = ltha_case

    mf = tmp_path / "rsa_ltha_mass.mf"
    m.save_to_file(mf)
    raw = json.loads(mf.read_text(encoding="utf-8"))
    raw["info"]["active_dofs"] = [True, False, True, False, True, False]
    mf.write_text(json.dumps(raw), encoding="utf-8")

    modal_out = tmp_path / "rsa_ltha_mass_MODAL_results.json"
    run_modal_analysis(str(mf), str(modal_out), "MODAL")
    modal_res = json.loads(modal_out.read_text(encoding="utf-8"))
    assert modal_res["status"] == "SUCCESS"
    assert modal_res["total_mass"]["x"] == pytest.approx(5000.0, rel=1e-9)

    rsa = RSAEngine(str(modal_out), {"functions": m.functions})
    rsa_res = rsa.run(function_name="FlatHalfG", direction="X", modal_comb="SRSS", eq_scale=9.80665)
    assert rsa_res["status"] == "SUCCESS"
    expected_vx = 0.5 * 9.80665 * 5000.0
    assert rsa_res["base_reaction"]["Fx"] == pytest.approx(expected_vx, rel=0.01)

    ltha_out = tmp_path / "rsa_ltha_mass_LTHA_Mass_results.json"
    ok = run_ltha_analysis(
        str(mf),
        str(modal_out),
        {"load_cases": m.load_cases, "th_functions": m.th_functions},
        str(ltha_out),
        case_name="LTHA_Mass",
    )
    assert ok
    ltha_res = json.loads(ltha_out.read_text(encoding="utf-8"))
    assert ltha_res["status"] == "SUCCESS"
    assert abs(ltha_res["base_reaction"]["Fx"]) > 100.0
    assert max(abs(ltha_res["displacements_min"][str(n3.id)][0]), abs(ltha_res["displacements_max"][str(n3.id)][0])) > 1e-4


def test_assign_joint_mass_dialog_modes_undo_delete_and_model_swap():
    from PyQt6.QtGui import QUndoStack
    from PyQt6.QtTest import QTest
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QMessageBox
    from app.commands import CmdReplicate
    from app.delete_selection import DeleteSelectionReview
    from app.dialogs.assign_mass_dialog import AssignJointMassDialog

    app = QApplication.instance() or QApplication([])
    unit_registry.set_unit_system("kN, m, C")

    m1 = StructuralModel("M1")
    n1 = m1.add_node(0.0, 0.0, 0.0)
    m2 = StructuralModel("M2")
    n2 = m2.add_node(0.0, 0.0, 3.0)
    m2_other = m2.add_node(4.0, 0.0, 3.0)

    class _Status:
        def __init__(self):
            self.messages = []

        def showMessage(self, msg, *_args):
            self.messages.append(msg)

    class _MainWin:
        def __init__(self, model):
            self.model = model
            self.undo_stack = QUndoStack()
            self.selected_node_ids = []
            self.selected_ids = []
            self.status = _Status()
            self._supports_only_refresh = False
            self._loads_only_refresh = False

        def add_command(self, cmd):
            self.undo_stack.push(cmd)

        def draw_both_canvases(self):
            pass

    mw = _MainWin(m1)
    dlg = AssignJointMassDialog(mw)

    # Zero mass in Replace mode warns and does not push a command
    warnings = []
    orig_warn = QMessageBox.warning
    QMessageBox.warning = lambda *args, **kwargs: warnings.append(args[1:])
    try:
        mw.selected_node_ids = [n1.id]
        assert dlg.apply_masses() is False
        assert warnings and "Zero Mass" in warnings[-1][0]
        assert mw.undo_stack.count() == 0

        # Swap model while dialog stays open -> must act on m2, not stale m1
        mw.model = m2
        mw.selected_node_ids = [n2.id]

        # 1) Mass in SI (kg / kg*m^2) with comma decimal
        dlg.rb_mass_kg.setChecked(True)
        dlg.in_mx.setText("2500,5")
        dlg.in_my.setText("1500")
        dlg.in_rz.setText("120")
        QTest.mouseClick(dlg.btn_apply, Qt.MouseButton.LeftButton)
        assert n1.mass is None
        assert n2.mass == pytest.approx([2500.5, 1500.0, 0.0, 0.0, 0.0, 120.0], rel=1e-9)
        assert mw.selected_node_ids == []
        assert mw._supports_only_refresh is True

        # Undo & Redo
        mw.undo_stack.undo()
        assert n2.mass is None
        mw.undo_stack.redo()
        assert n2.mass == pytest.approx([2500.5, 1500.0, 0.0, 0.0, 0.0, 120.0], rel=1e-9)

        # 2) Consistent display units (kN*s^2/m = 1000 kg) with Add mode
        dlg.rb_mass.setChecked(True)
        dlg.rb_add.setChecked(True)
        dlg.in_mx.setText("1.5")
        dlg.in_my.setText("0")
        dlg.in_mz.setText("2.0")
        dlg.in_rz.setText("0")
        assert dlg.apply_masses() is False  # Wait: n2 is unselected! Reselect n2 first.
        mw.selected_node_ids = [n2.id]
        assert dlg.apply_masses() is True
        assert n2.mass == pytest.approx([4000.5, 1500.0, 2000.0, 0.0, 0.0, 120.0], rel=1e-9)

        # 3) Weight mode (W / g) in Replace mode
        mw.selected_node_ids = [m2_other.id]
        dlg.rb_weight.setChecked(True)
        dlg.rb_replace.setChecked(True)
        dlg.in_mx.setText("98.0665")  # kN -> 10,000 kg
        dlg.in_my.setText("0")
        dlg.in_mz.setText("0")
        assert dlg.apply_masses() is True
        assert m2_other.mass == pytest.approx([10000.0, 0.0, 0.0, 0.0, 0.0, 0.0], rel=1e-9)

        # 4) DeleteSelectionReview discovers Joint masses and removes + undoes cleanly
        review = DeleteSelectionReview(m2, {"nodes": [m2_other.id]})
        mass_entries = [e for e in review.entries if e.key[0] == "mass"]
        assert len(mass_entries) == 1
        review.set_checked([mass_entries[0].key], True)
        geo_key = ("geometry", "nodes", m2_other.id)
        if any(e.key == geo_key for e in review.entries):
            review.set_checked([geo_key], False)
        del_cmd = review.build_command(mw)
        mw.add_command(del_cmd)
        assert m2_other.mass is None
        mw.undo_stack.undo()
        assert m2_other.mass == pytest.approx([10000.0, 0.0, 0.0, 0.0, 0.0, 0.0], rel=1e-9)

        # 5) Replication preserves node.mass when carried by an element
        rep_mat = Material("RepMat", E=30e9, nu=0.2, density=0.0, mat_type="Steel")
        rep_sec = RectangularSection("RepCol", rep_mat, h=0.3, b=0.3)
        m2.add_material(rep_mat)
        m2.add_section(rep_sec)
        n2_base = m2.add_node(0.0, 0.0, 0.0)
        col_rep = m2.add_element(n2_base, n2, rep_sec)
        rep_cmd = CmdReplicate(m2, mw, [n2.id], [col_rep.id], [], 5.0, 0.0, 0.0, 1)
        mw.add_command(rep_cmd)
        assert rep_cmd.created_node_ids
        cloned = next(
            m2.nodes[nid] for nid in rep_cmd.created_node_ids
            if math.isclose(m2.nodes[nid].z, n2.z, abs_tol=1e-6)
        )
        assert cloned.mass == pytest.approx(n2.mass, rel=1e-9)
    finally:
        QMessageBox.warning = orig_warn
        dlg.close()
        dlg.deleteLater()
        app.processEvents()


def test_joint_mass_canvas_glyphs_and_element_info_dialog():
    import sys
    app_dir = os.path.abspath("app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    from PyQt6.QtWidgets import QApplication, QTableWidget
    from app.canvas import MCanvas3D
    from app.dialogs.element_info_dialog import ObjectInfoDialog
    from app.graphic._vbo_supports import build_boundary_visuals

    app = QApplication.instance() or QApplication([])
    unit_registry.set_unit_system("kN, m, C")

    m = StructuralModel("VisualInfoTest")
    n1 = m.add_node(0.0, 0.0, 3.0)

    # Before mass assignment: not in boundary sparse set, Info shows None
    assert n1.id not in MCanvas3D._boundary_nodes_sparse(SimpleNamespace(_boundary_node_cache=None), m)
    dlg_before = ObjectInfoDialog(n1, m)
    try:
        tables = dlg_before.findChildren(QTableWidget)
        texts = [
            tables[1].item(r, c).text()
            for r in range(tables[1].rowCount())
            for c in range(tables[1].columnCount())
            if tables[1].item(r, c) is not None
        ]
        assert "Joint Mass" in texts
        assert any(t == "None" for t in texts)
    finally:
        dlg_before.close()
        dlg_before.deleteLater()

    # Assign joint mass (Mx, My, Rz)
    m.assign_nodal_mass(n1.id, mx=5000.0, my=3000.0, rz=250.0)
    dummy_canvas = SimpleNamespace(_boundary_node_cache=None)
    sparse = MCanvas3D._boundary_nodes_sparse(dummy_canvas, m)
    assert n1.id in sparse

    # Unselected joint: ball shown, arrows hidden
    mesh_unsel, line_unsel = build_boundary_visuals(sparse, scale=0.05, selected_node_ids=[])
    assert mesh_unsel is not None
    assert line_unsel is None

    # Selected joint: ball AND directional arrows shown
    mesh_sel, line_sel = build_boundary_visuals(sparse, scale=0.05, selected_node_ids=[n1.id])
    assert mesh_sel is not None
    assert line_sel is not None
    assert len(line_sel.pos) > 0

    # Deformed shape view: both ball and arrows hidden
    deflected_canvas = SimpleNamespace(
        ltha_mode=False,
        force_diagram_active=False,
        view_deflected=True,
        deflection_scale=10.0,
        anim_factor=1.0,
        selected_node_ids=[n1.id],
    )
    def_model = SimpleNamespace(has_results=True, results={"displacements": {str(n1.id): [0.1, 0.0, 0.0, 0.0, 0.0, 0.0]}})
    def_kwargs = MCanvas3D._boundary_visuals_kwargs(deflected_canvas, def_model)
    assert def_kwargs["show_mass_glyphs"] is False
    assert build_boundary_visuals(sparse, scale=0.05, **def_kwargs) == (None, None)

    dlg_after = ObjectInfoDialog(n1, m)
    try:
        tables = dlg_after.findChildren(QTableWidget)
        row_map = {}
        tbl = tables[1]
        for r in range(tbl.rowCount()):
            k = tbl.item(r, 0).text() if tbl.item(r, 0) else ""
            v = tbl.item(r, 1).text() if tbl.item(r, 1) else ""
            row_map[k] = v
        assert "Translational Mass (Mx, My, Mz)" in row_map
        assert "5, 3, 0" in row_map["Translational Mass (Mx, My, Mz)"]
        assert "5000, 3000, 0 kg" in row_map["Translational Mass (Mx, My, Mz)"]
        assert "Rotational Inertia (Rx, Ry, Rz)" in row_map
        assert "250" in row_map["Rotational Inertia (Rx, Ry, Rz)"]
    finally:
        dlg_after.close()
        dlg_after.deleteLater()
        app.processEvents()


def test_joint_mass_default_msssrc1_and_solver_pipeline_all_engines(tmp_path):
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.load_case_dialog import LoadCaseDetailDialog
    from app.dialogs.mass_source_dialog import MassSourceManagerDialog
    from core.opensees_port.OS_OP import run_opensees_linear_static

    app = QApplication.instance() or QApplication([])

    # Verify MassSourceManagerDialog initializes MSSSRC1 when model.mass_sources is empty dict
    ms_model = StructuralModel("MSSInit")
    assert ms_model.mass_sources == {}
    ms_dlg = MassSourceManagerDialog(ms_model)
    try:
        assert "MSSSRC1" in ms_model.mass_sources
    finally:
        ms_dlg.close()
        ms_dlg.deleteLater()

    # Build simple 1-column 2D XZ frame, with NO explicit mass_sources
    # and MODAL mass_source='MSSSRC1' (matching default LoadCaseDetailDialog behavior)
    m = StructuralModel("EmptySourcesTest")
    mat = Material("ZeroRho", E=30e9, nu=0.2, density=0.0, mat_type="Steel")
    col = RectangularSection("C30", mat, h=0.30, b=0.30)
    m.add_material(mat)
    m.add_section(col)

    n1 = m.add_node(0.0, 0.0, 0.0)
    n2 = m.add_node(0.0, 0.0, 3.0)
    n3 = m.add_node(4.0, 0.0, 0.0)
    n4 = m.add_node(4.0, 0.0, 3.0)
    n1.restraints = [True] * 6
    n3.restraints = [True] * 6
    m.add_element(n1, n2, col)
    m.add_element(n3, n4, col)
    m.add_element(n2, n4, col)
    # Give n2 and n4 direct nodal mass (3000 kg each = 6000 kg total)
    m.assign_nodal_mass(n2.id, mx=3000.0, mz=3000.0)
    m.assign_nodal_mass(n4.id, mx=3000.0, mz=3000.0)

    # LoadCaseDetailDialog must not save an empty mass_source when model.mass_sources is empty
    lc_dlg = LoadCaseDetailDialog(m, m.load_cases["MODAL"])
    try:
        saved_lc = lc_dlg.get_data()
        assert saved_lc.mass_source == "Default"
    finally:
        lc_dlg.close()
        lc_dlg.deleteLater()

    # Force mass_source='MSSSRC1' with empty mass_sources (legacy/uninitialized project case)
    m.load_cases["MODAL"].mass_source = "MSSSRC1"
    m.load_cases["MODAL"].num_modes = 2

    # Also attach a node on column span to force write_solver_copy() to copy & split frames
    mid_n = m.add_node(0.0, 0.0, 1.5)
    m.assign_nodal_mass(mid_n.id, mx=500.0, mz=500.0)

    mf = tmp_path / "pipeline.mf"
    m.save_to_file(mf)
    ctx = m.write_solver_copy(str(mf))
    assert ctx is not None
    solver_mf = Path(ctx["dest_path"])
    raw_copy = json.loads(solver_mf.read_text(encoding="utf-8"))
    raw_copy["info"]["active_dofs"] = [True, False, True, False, True, False]
    solver_mf.write_text(json.dumps(raw_copy), encoding="utf-8")

    # Verify write_solver_copy preserved nodal masses & MODAL mass_source
    reloaded = StructuralModel("Reloaded")
    reloaded.load_from_file(solver_mf)
    assert reloaded.load_cases["MODAL"].mass_source == "MSSSRC1"
    assert reloaded.nodes[n2.id].mass[0] == pytest.approx(3000.0)
    assert reloaded.nodes[mid_n.id].mass[0] == pytest.approx(500.0)

    # Native Modal with empty mass_sources & mass_source='MSSSRC1' -> 6500 kg total
    out_nat = tmp_path / "pipe_nat_modal.json"
    run_modal_analysis(str(solver_mf), str(out_nat), "MODAL")
    nm = json.loads(out_nat.read_text(encoding="utf-8"))
    assert nm["status"] == "SUCCESS", nm
    assert nm["total_mass"]["x"] == pytest.approx(6500.0, rel=1e-9)

    # OpenSees Modal
    raw_os = copy.deepcopy(raw_copy)
    raw_os["info"]["analysis_engine"] = "opensees"
    os_mf = tmp_path / "pipeline_os.mf"
    os_mf.write_text(json.dumps(raw_os), encoding="utf-8")
    out_os = tmp_path / "pipe_os_modal.json"
    run_modal_analysis(str(os_mf), str(out_os), "MODAL")
    om = json.loads(out_os.read_text(encoding="utf-8"))
    assert om["status"] == "SUCCESS", om
    assert om["total_mass"]["x"] == pytest.approx(6500.0, rel=1e-9)

    # OpenSees Linear Static writes assembled_mass (so UI Assembled Joint Masses tab shows up)
    m_stat = StructuralModel("StaticOS")
    m_stat.analysis_engine = "opensees"
    m_stat.add_material(mat)
    m_stat.add_section(col)
    sn1 = m_stat.add_node(0.0, 0.0, 0.0)
    sn2 = m_stat.add_node(0.0, 0.0, 3.0)
    sn1.restraints = [True] * 6
    m_stat.add_element(sn1, sn2, col)
    m_stat.assign_nodal_mass(sn2.id, mx=1200.0)
    m_stat.assign_joint_load(sn2.id, "DEAD", fx=1000.0)
    stat_mf = tmp_path / "stat_os.mf"
    m_stat.save_to_file(stat_mf)
    raw_stat = json.loads(stat_mf.read_text(encoding="utf-8"))
    stat_out = tmp_path / "stat_os_DEAD_results.json"
    assert run_opensees_linear_static(raw_stat, str(stat_out), "DEAD")
    stat_res = json.loads(stat_out.read_text(encoding="utf-8"))
    assert stat_res["assembled_mass"][str(sn2.id)][0] == pytest.approx(1200.0)

    # OpenSees Time History with empty mass_sources & mass_source='MSSSRC1'
    raw_th = copy.deepcopy(raw_os)
    raw_th["th_functions"] = [{"name": "Pulse", "dt": 0.01, "values": [0.0, 2.0, 4.0, 2.0, 0.0]}]
    raw_th["load_cases"].append({
        "name": "TH_MSS",
        "type": "Time History",
        "th_subtype": "Linear",
        "mass_source": "MSSSRC1",
        "th_loads": [("U1", "Pulse", 1.0)],
        "th_dt": 0.01,
        "th_duration": 0.04,
        "th_free_vib_tail": 0.02,
        "th_damping_mode": "Rayleigh",
        "th_zeta": 0.02,
    })
    th_out = tmp_path / "pipe_th_results.json"
    assert th.run_opensees_time_history(raw_th, str(th_out), "TH_MSS")
    th_res = json.loads(th_out.read_text(encoding="utf-8"))
    assert th_res["status"] == "SUCCESS"
    assert abs(th_res["base_reaction"]["Fx"]) > 10.0
    app.processEvents()

