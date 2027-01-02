"""Comprehensive verification for general dynamic analysis, link/spring damping,
unified Time History UI, and 0-frame spring-mass playback across Native and OpenSees.
"""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QDialog, QWidget

from core.model import LoadCase, MassSource, StructuralModel
from core.properties import Material, RectangularSection
from core.time_history_functions import (
    evaluate_curve_with_cutoff,
    generate_function_samples,
    make_synthetic_function_dict,
)
from core.solver.LTHA.native_th_engine import run_native_time_history
from core.opensees_port.os_time_history import run_opensees_time_history


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


def _diag6(vals):
    m = np.zeros((6, 6), dtype=float)
    for i, v in enumerate(vals):
        m[i, i] = float(v)
    return m


def _sdof_link_model(k=1000.0, m_val=10.0, c_link=0.0, c_spring=0.0, use_spring=False):
    """Exact 1-DOF oscillator along global X via 2-joint link or joint spring."""
    model = {
        "info": {
            "name": "sdof",
            "analysis_engine": "native",
            "active_dofs": [True, False, False, False, False, False],
        },
        "grid": {"x": [0.0, 1.0], "y": [0.0], "z": [0.0]},
        "nodes": [
            {"id": 1, "x": 0.0, "y": 0.0, "z": 0.0, "restraints": [True] * 6},
            {
                "id": 2, "x": 1.0, "y": 0.0, "z": 0.0,
                "restraints": [False, True, True, True, True, True],
                "mass": [m_val, 0.0, 0.0, 0.0, 0.0, 0.0],
            },
        ],
        "elements": [],
        "materials": [],
        "sections": [],
        "constraints": [],
        "link_properties": [],
        "links": [],
        "mass_sources": [
            {
                "name": "M",
                "include_self_mass": True,
                "include_patterns": False,
                "include_nodal_mass": True,
                "consistent_mass": False,
                "load_patterns": [],
            }
        ],
        "load_patterns": [{"name": "P", "type": "Other", "sw_mult": 0.0}],
        "loads": [
            {"type": "nodal", "pattern": "P", "node_id": 2, "fx": 100.0, "fy": 0.0, "fz": 0.0, "mx": 0.0, "my": 0.0, "mz": 0.0}
        ],
        "th_functions": [],
        "load_cases": [
            {"name": "Pull", "type": "Linear Static", "loads": [["P", 1.0]]},
        ],
    }
    if use_spring:
        model["nodes"][1]["spring_matrix"] = _diag6([k, 0, 0, 0, 0, 0]).tolist()
        if c_spring > 0.0:
            model["nodes"][1]["spring_damping_matrix"] = _diag6([c_spring, 0, 0, 0, 0, 0]).tolist()
    else:
        model["link_properties"].append(
            {
                "name": "L1",
                "stiffness": _diag6([k, 0, 0, 0, 0, 0]).tolist(),
                "damping": _diag6([c_link, 0, 0, 0, 0, 0]).tolist(),
                "is_fixed": [False] * 6,
                "mass": 0.0,
                "weight": 0.0,
            }
        )
        model["links"].append({"id": 1, "nodes": [1, 2], "prop_name": "L1", "beta": 0.0})
    return model


@pytest.mark.parametrize("use_spring", [False, True])
@pytest.mark.parametrize("zeta", [0.0, 0.05])
@pytest.mark.parametrize("init_mode", ["direct_ic", "static_release"])
def test_chopra_free_vibration_native_and_opensees(tmp_path, use_spring, zeta, init_mode):
    """Exact Chopra undamped & viscously damped free vibration (link & joint spring dampers)."""
    k, m_val = 1000.0, 10.0
    wn = math.sqrt(k / m_val)
    c_val = 2.0 * zeta * math.sqrt(k * m_val)
    model = _sdof_link_model(
        k=k, m_val=m_val,
        c_link=0.0 if use_spring else c_val,
        c_spring=c_val if use_spring else 0.0,
        use_spring=use_spring,
    )
    u0 = 0.1
    v0 = 0.25 if init_mode == "direct_ic" else 0.0

    case = {
        "name": "FV",
        "type": "Time History",
        "th_subtype": "Linear",
        "mass_source": "M",
        "th_dt": 0.002,
        "th_duration": 1.2,
        "th_damping_mode": "Rayleigh",
        "th_zeta": 0.0,
        "th_loads": [],
        "th_pattern_loads": [],
        "th_initial_conditions": [[2, "U1", u0, v0]] if init_mode == "direct_ic" else [],
        "th_initial_load_mode": "Release" if init_mode == "static_release" else "Hold",
        "nl_params": {"continue_from_case": "Pull" if init_mode == "static_release" else None},
    }
    model["load_cases"].append(case)

    mf = tmp_path / "sdof.mf"
    mf.write_text(json.dumps(model), encoding="utf-8")
    n_out = tmp_path / "sdof_FV_native_results.json"
    o_out = tmp_path / "sdof_FV_os_results.json"

    assert run_native_time_history(str(mf), str(n_out), "FV"), n_out.read_text()
    os_data = copy.deepcopy(model)
    os_data["info"]["analysis_engine"] = "opensees"
    assert run_opensees_time_history(os_data, o_out, "FV"), o_out.read_text()

    rn = json.loads(n_out.read_text())
    ro = json.loads(o_out.read_text())
    assert ro["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"

    with np.load(rn["history_path"]) as hn, np.load(ro["history_path"]) as ho:
        t = hn["time"]
        un = hn["node_2"][:, 0]
        uo = ho["node_2"][:, 0]
        wd = wn * math.sqrt(1.0 - zeta * zeta)
        exact = np.exp(-zeta * wn * t) * (
            u0 * np.cos(wd * t) + ((v0 + zeta * wn * u0) / wd) * np.sin(wd * t)
        )
        assert float(np.max(np.abs(un - exact))) / u0 < 1e-3
        assert float(np.max(np.abs(uo - exact))) / u0 < 1e-3
        assert float(np.max(np.abs(un - uo))) / u0 < 1e-6
        assert float(np.max(np.abs(hn["energy_residual"]))) < 1e-6
        if zeta > 0.0:
            assert float(hn["energy_damping"][-1]) > 1.0
            assert float(ho["energy_damping"][-1]) == pytest.approx(float(hn["energy_damping"][-1]), rel=5e-3)


def test_chopra_rectangular_pulse_and_multistage_ramp_release(tmp_path):
    """Verify exact rectangular pulse DAF and multi-stage Ramp -> Hold -> Release -> 2nd Kick."""
    k, m_val = 400.0 * math.pi**2, 10.0  # f_n = 1.0 Hz -> T_n = 1.0 s? Wait: wn=2*pi*sqrt(40/10)?
    # Set exact T_n = 1.0 s: wn = 2*pi, k = m * wn^2
    wn = 2.0 * math.pi
    k = m_val * wn * wn
    p0 = 100.0
    u_st = p0 / k

    model = _sdof_link_model(k=k, m_val=m_val, c_link=0.0)
    model["loads"][0]["fx"] = p0
    # Rectangular pulse of duration td = 0.5 * T_n = 0.5 s => Chopra exact peak DAF Rd = 2.0!
    model["th_functions"] = [
        make_synthetic_function_dict(
            "RectHalfT", "Pulse",
            {"pulse_shape": "Rectangular", "t_start": 0.0, "pulse_duration": 0.5, "amplitude": 1.0, "t_tail": 0.0, "dt": 0.002},
        ),
        make_synthetic_function_dict(
            "MultiStage", "UserPoints",
            {
                "points": [
                    [0.0, 0.0], [0.25, 1.0], [0.6, 1.0], [0.6, 0.0],
                    [1.6, 0.0], [1.7, -0.8], [2.0, -0.8], [2.0, 0.0], [3.0, 0.0],
                ],
                "dt": 0.002,
            },
        ),
    ]
    model["load_cases"].extend([
        {
            "name": "RectPulse", "type": "Time History", "th_subtype": "Linear", "mass_source": "M",
            "th_dt": 0.002, "th_duration": 0.5, "th_free_vib_tail": 1.5,
            "th_damping_mode": "Rayleigh", "th_zeta": 0.0,
            "th_loads": [], "th_pattern_loads": [["P", "RectHalfT", 1.0, 0.0]],
        },
        {
            "name": "MultiStageCase", "type": "Time History", "th_subtype": "Linear", "mass_source": "M",
            "th_dt": 0.002, "th_duration": 3.0, "th_free_vib_tail": 0.0,
            "th_integrator": "HHT", "th_alpha": 0.95,
            "th_damping_mode": "Rayleigh", "th_zeta": 0.0,
            "th_loads": [], "th_pattern_loads": [["P", "MultiStage", 1.0, 0.0]],
        },
    ])
    mf = tmp_path / "pulse.mf"
    mf.write_text(json.dumps(model), encoding="utf-8")

    # 1. Rectangular pulse exact DAF = 2.0 (Chopra Ch. 4)
    n1, o1 = tmp_path / "n1_results.json", tmp_path / "o1_results.json"
    assert run_native_time_history(str(mf), str(n1), "RectPulse")
    os_data = copy.deepcopy(model)
    os_data["info"]["analysis_engine"] = "opensees"
    assert run_opensees_time_history(os_data, o1, "RectPulse")
    r_n1, r_o1 = json.loads(n1.read_text()), json.loads(o1.read_text())
    assert r_o1["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"
    with np.load(r_n1["history_path"]) as hn, np.load(r_o1["history_path"]) as ho:
        un, uo = hn["node_2"][:, 0], ho["node_2"][:, 0]
        assert np.max(np.abs(un)) / u_st == pytest.approx(2.0, rel=5e-3)
        assert np.max(np.abs(uo)) / u_st == pytest.approx(2.0, rel=5e-3)
        assert float(np.max(np.abs(un - uo))) / u_st < 5e-4
        # Applied load history must be p0 during [0, 0.5) and 0.0 during free-vibration tail (> 0.51)
        assert float(hn["applied_force_history"][10, 0]) == pytest.approx(p0)
        assert float(hn["applied_force_history"][-1, 0]) == pytest.approx(0.0)
        np.testing.assert_allclose(hn["applied_force_history"], ho["applied_force_history"], atol=1e-9)

    # 2. Multi-stage Ramp -> Hold -> Release -> 2nd Kick with HHT integrator
    n2, o2 = tmp_path / "n2_results.json", tmp_path / "o2_results.json"
    assert run_native_time_history(str(mf), str(n2), "MultiStageCase")
    assert run_opensees_time_history(os_data, o2, "MultiStageCase")
    r_n2, r_o2 = json.loads(n2.read_text()), json.loads(o2.read_text())
    assert r_o2["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"
    with np.load(r_n2["history_path"]) as hn, np.load(r_o2["history_path"]) as ho:
        un, uo = hn["node_2"][:, 0], ho["node_2"][:, 0]
        assert float(np.max(np.abs(un - uo))) / float(np.max(np.abs(un))) < 5e-3


def test_2story_frame_with_diagonal_damped_links_and_preload_hold(tmp_path):
    """Verify Native vs OpenSees parity on a 2-story frame with diagonal damped links + held gravity."""
    from examples.dynamic_showcase import build_three_story_shear_frame
    model, cases = build_three_story_shear_frame()
    mf = tmp_path / "shear3.mf"
    model.save_to_file(str(mf))
    raw = json.loads(mf.read_text(encoding="utf-8"))

    for cname in ("Roof_Pluck_Free_Vib", "Multi_Stage_Lateral"):
        n_out = tmp_path / f"n_{cname}_results.json"
        o_out = tmp_path / f"o_{cname}_results.json"
        assert run_native_time_history(str(mf), str(n_out), cname), n_out.read_text()
        os_raw = copy.deepcopy(raw)
        os_raw["info"]["analysis_engine"] = "opensees"
        assert run_opensees_time_history(os_raw, o_out, cname), o_out.read_text()
        rn, ro = json.loads(n_out.read_text()), json.loads(o_out.read_text())
        assert ro["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"
        with np.load(rn["history_path"]) as hn, np.load(ro["history_path"]) as ho:
            un, uo = hn["node_7"][:, 0], ho["node_7"][:, 0]
            assert float(np.max(np.abs(un))) > 1e-4
            assert float(np.max(np.abs(un - uo))) / float(np.max(np.abs(un))) < 5e-3
            assert float(hn["energy_damping"][-1]) > 0.0
            assert float(ho["energy_damping"][-1]) == pytest.approx(float(hn["energy_damping"][-1]), rel=2e-2)


def test_ui_damping_dialogs_synthetic_functions_and_legacy_ltha_migration(qt_app, tmp_path):
    """Verify Link damping tab, Joint spring damping, synthetic TH functions, unified TH UI & LTHA migration."""
    from app.dialogs.define_link_dialog import LinkPropertyDataDialog
    from app.dialogs.assign_spring_dialog import AssignJointSpringDialog
    from app.dialogs.time_history_function_dialog import TimeHistoryFunctionDialog
    from app.dialogs.load_case_dialog import LoadCaseDetailDialog
    from app.dialogs.plot_function_dialog import PlotFunctionDisplayDialog, discover_ltha_cases
    from core.solver.LTHA.plot_function_sources import AppliedLoadSource, TransientSource

    # 1. LinkPropertyDataDialog Linear Damping tab enabled & roundtrips SI values
    prop_in = {
        "mass": 0.0, "weight": 0.0, "r1": 0.0, "r2": 0.0, "r3": 0.0,
        "is_fixed": [False] * 6,
        "stiffness": _diag6([5000.0, 0, 0, 0, 0, 0]),
        "damping": _diag6([250.0, 0, 0, 0, 0, 12.0]),
    }
    ldlg = LinkPropertyDataDialog(prop_name="DAMPER1", prop_data=prop_in)
    try:
        assert ldlg.tabs.isTabEnabled(1)
        out = ldlg._extract_si_from_ui()
        assert out is not None
        assert out["damping"][0, 0] == pytest.approx(250.0, rel=1e-3)
        assert out["damping"][5, 5] == pytest.approx(12.0, rel=1e-3)
    finally:
        ldlg.close()

    # 2. Joint spring damping dialog + Undo/Redo command + .mf roundtrip
    model = StructuralModel("UIRoundtrip")
    n1 = model.add_node(0.0, 0.0, 0.0)
    cmds = []
    stub_win = QWidget()
    stub_win.model = model
    stub_win.selected_node_ids = [n1.id]
    stub_win.selected_ids = []
    stub_win.status = SimpleNamespace(showMessage=lambda *_: None)
    stub_win.add_command = lambda cmd: (cmd.redo(), cmds.append(cmd))
    sdlg = AssignJointSpringDialog(stub_win)
    try:
        sdlg.in_ux.setText("10")
        sdlg.in_cx.setText("2.5")
        sdlg.apply_springs()
        assert len(cmds) == 1
        assert n1.spring_matrix is not None and n1.spring_matrix[0, 0] > 0.0
        assert n1.spring_damping_matrix is not None and n1.spring_damping_matrix[0, 0] > 0.0
        saved_c = float(n1.spring_damping_matrix[0, 0])
        cmds[0].undo()
        assert n1.spring_damping_matrix is None
        cmds[0].redo()
        assert n1.spring_damping_matrix[0, 0] == pytest.approx(saved_c)
    finally:
        sdlg.close()
        stub_win.close()

    # 3. Synthetic Time History Function dialog modes
    fdlg = TimeHistoryFunctionDialog()
    try:
        fdlg.input_name.setText("MyRamp")
        fdlg.combo_source.setCurrentIndex(fdlg.combo_source.findData("RampHold"))
        fdlg.rh_t_rise.setText("0.4")
        fdlg.rh_t_hold.setText("0.6")
        fdlg.rh_t_fall.setText("0.0")
        fdlg.rh_t_tail.setText("1.0")
        fdlg._on_ok()
        assert fdlg.result() == QDialog.DialogCode.Accepted
        fdata = fdlg.get_data()
        assert fdata["type"] == "RampHold"
        assert len(fdata["values"]) > 10
        # Reopen into a fresh dialog
        fdlg2 = TimeHistoryFunctionDialog()
        fdlg2.populate(fdata)
        assert fdlg2._current_source_type() == "RampHold"
        fdlg2.close()
    finally:
        fdlg.close()

    # 4. Legacy LTHA .mf auto-migration to unified Time History + LoadCaseDetailDialog
    legacy_mf = tmp_path / "legacy.mf"
    model.th_functions["MyRamp"] = fdata
    model.add_load_pattern("PUSH", "Other", 0.0)
    model.mass_sources = {"Default": MassSource("Default")}
    model.save_to_file(str(legacy_mf))
    raw = json.loads(legacy_mf.read_text(encoding="utf-8"))
    raw["load_cases"].append({
        "name": "OldLTHA", "type": "LTHA", "loads": [],
        "ltha_damping": 0.03, "ltha_loads": [["X", "MyRamp", 9.81]],
    })
    legacy_mf.write_text(json.dumps(raw), encoding="utf-8")

    restored = StructuralModel()
    restored.load_from_file(str(legacy_mf))
    assert restored.nodes[n1.id].spring_damping_matrix[0, 0] == pytest.approx(saved_c)
    migrated = restored.load_cases["OldLTHA"]
    assert migrated.case_type == "Time History"
    assert migrated.th_subtype == "Linear"
    assert migrated.th_damping_mode == "Modal"
    assert migrated.th_zeta == pytest.approx(0.03)
    assert migrated.th_loads == [("U1", "MyRamp", 9.81)]

    # Unified LoadCaseDetailDialog in Native mode supports Time History + pattern loads + release
    restored.analysis_engine = "native"
    lc_new = LoadCase("DynForce", "Time History")
    lc_new.th_subtype = "Linear"
    lc_new.th_pattern_loads = [("PUSH", "MyRamp", 1.5, 0.2)]
    lc_new.th_initial_conditions = [(n1.id, "U1", 0.05, 0.0)]
    lc_new.th_initial_load_mode = "Release"
    lc_new.continue_from_case = "DEAD"
    restored.load_cases["DynForce"] = lc_new
    lcd = LoadCaseDetailDialog(restored, lc_new)
    try:
        assert lcd.combo_type.findText("Time History") != -1
        assert lcd.combo_type.findText("LTHA") == -1
        assert lcd.th_panel is not None
        assert lcd.th_panel.pattern_table.rowCount() == 1
        assert lcd.th_panel.init_mode.currentIndex() == 1
        saved_lc = lcd.get_data()
        assert saved_lc.th_pattern_loads == [("PUSH", "MyRamp", 1.5, 0.2)]
        assert saved_lc.th_initial_conditions == [(n1.id, "U1", 0.05, 0.0)]
        assert saved_lc.th_initial_load_mode == "Release"
        assert saved_lc.continue_from_case == "DEAD"
    finally:
        lcd.close()

    # 5. Native TH results discovery & Applied Dynamic Load + Energy Balance plotting
    from examples.dynamic_showcase import build_spring_mass_train
    train, t_cases = build_spring_mass_train()
    train_mf = tmp_path / "train.mf"
    train.save_to_file(str(train_mf))
    train.file_path = str(train_mf)
    out_p = tmp_path / "train_Locomotive_Shunt_results.json"
    assert run_native_time_history(str(train_mf), str(out_p), "Locomotive_Shunt")
    train.valid_result_paths = [str(out_p)]
    assert discover_ltha_cases(train) == [("Locomotive_Shunt", str(out_p))]
    plot = PlotFunctionDisplayDialog(model=train)
    try:
        t_app, v_app, _ = AppliedLoadSource("FX").get_series(plot.current_case)
        assert len(t_app) > 100 and float(np.max(np.abs(v_app))) == pytest.approx(3000.0)
        t_ed, v_ed, _ = TransientSource("Energy Damping").get_series(plot.current_case)
        assert len(t_ed) == len(t_app) and float(v_ed[-1]) > 0.0
    finally:
        plot.close()


def test_zero_frame_spring_mass_ltha_vbo_setup(qt_app):
    """Pure spring-link-mass model (0 frame elements) builds moving springs + mass spheres."""
    import ast
    import pyqtgraph.opengl as gl
    from examples.dynamic_showcase import build_spring_mass_train
    from app.graphic.ltha_renderer import VectorizedLTHAEngine
    from app.graphic._vbo_supports import build_ltha_spring_plates

    canvas_path = Path(__file__).resolve().parents[1] / "app" / "canvas.py"
    tree = ast.parse(canvas_path.read_text(encoding="utf-8"))
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MCanvas3D")
    wanted = {"_build_ltha_vbo", "_build_ltha_mass_frame"}
    methods = [m for m in owner.body if isinstance(m, ast.FunctionDef) and m.name in wanted]
    for m in methods:
        m.decorator_list = []
    ns = {
        "np": np,
        "gl": gl,
        "VectorizedLTHAEngine": VectorizedLTHAEngine,
        "build_ltha_spring_plates": build_ltha_spring_plates,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])), str(canvas_path), "exec"), ns)

    train, _ = build_spring_mass_train()
    assert len(train.elements) == 0

    added = []
    fake_vbo = SimpleNamespace(
        is_initialized=True,
        allocate_ltha_buffers=lambda nl, ne: None,
        upload_spring_geometry=lambda v, c: None,
    )
    stub = SimpleNamespace(
        current_model=train,
        ltha_history={str(nid): np.zeros((5, 6), dtype=np.float32) for nid in train.nodes},
        ltha_n_steps=5,
        deflection_scale=1.0,
        contour_active=False,
        contour_component="Resultant",
        contour_absolute=False,
        display_config={"extrude_opacity": 0.35},
        vbo_manager=fake_vbo,
        _support_items=[],
        _vo_state=lambda kind, oid: 2,
        _end_states=lambda kind, el: (2, 2),
        _screen_scale=lambda: 0.1,
        _clear_static_elements=lambda: None,
        makeCurrent=lambda: None,
        addItem=lambda item: added.append(item),
        removeItem=lambda item: None,
    )
    ok = ns["_build_ltha_vbo"](stub)
    assert ok is True
    assert isinstance(stub.ltha_engine, VectorizedLTHAEngine)
    assert stub.ltha_engine.n_link2_springs == 4
    assert stub._ltha_mass_mesh_item is not None
    assert len(stub._ltha_mass_node_indices) == 4
    # Advance one frame with non-zero displacement on moving masses
    stub.ltha_tensor[:, 2, 0] = 0.25
    ns["_build_ltha_mass_frame"](stub, 2)
    verts, _ = stub.ltha_engine.compute_all_springs(stub.ltha_tensor[:, 2, :], 1.0)
    assert len(verts) > 0
    # Simulate scene clear detaching _ltha_mass_mesh_item -> _build_ltha_mass_frame must re-attach it
    stub.items = []
    ns["_build_ltha_mass_frame"](stub, 2)
    assert stub._ltha_mass_mesh_item in added


def test_plot_functions_unit_awareness_for_applied_load_energy_rotation_and_vm():
    from unittest.mock import patch
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.plot_function_dialog import PlotFunctionDisplayDialog
    from core.solver.LTHA.plot_function_sources import (
        AppliedLoadSource,
        JointResponseSource,
        TransientSource,
        VirtualMeasurementSource,
    )
    from core.units import unit_registry

    QApplication.instance() or QApplication([])
    prev = unit_registry.current_unit_label
    try:
        unit_registry.set_unit_system("kN, mm, C")
        with patch("app.dialogs.plot_function_dialog.QMessageBox.information"):
            dlg = PlotFunctionDisplayDialog(model=None)
        try:
            # Applied Dynamic Load FX: 2500 N -> 2.5 kN; MX: 5000 N*m -> 5000 kN*mm
            vals_f, unit_f = dlg._display_series(AppliedLoadSource("FX"), np.array([2500.0]))
            assert unit_f == "kN" and vals_f[0] == pytest.approx(2.5)
            vals_m, unit_m = dlg._display_series(AppliedLoadSource("MX"), np.array([5000.0]))
            assert unit_m == "kN\u00b7mm" and vals_m[0] == pytest.approx(5000.0)

            # Energy damping: 1000 J (N*m) -> 1000 kN*mm
            vals_e, unit_e = dlg._display_series(TransientSource("Energy damping"), np.array([1000.0]))
            assert unit_e == "kN\u00b7mm" and vals_e[0] == pytest.approx(1000.0)

            # Rotational Joint Response: stays in rad / rad/s / rad/s^2 (never scaled by mm!)
            vals_r, unit_r = dlg._display_series(JointResponseSource(3, "Displ", "RZ"), np.array([0.05]))
            assert unit_r == "rad" and vals_r[0] == pytest.approx(0.05)
            vals_rv, unit_rv = dlg._display_series(JointResponseSource(3, "Vel", "RX"), np.array([0.2]))
            assert unit_rv == "rad/s" and vals_rv[0] == pytest.approx(0.2)

            # Virtual Measurement translational (mm) vs rotational (rad)
            vm_t = VirtualMeasurementSource("drift", {3: {"U1": 1.0}, 2: {"U1": -1.0}}, "Displ", "Drift")
            vals_vt, unit_vt = dlg._display_series(vm_t, np.array([0.012]))
            assert unit_vt == "mm" and vals_vt[0] == pytest.approx(12.0)
            vm_r = VirtualMeasurementSource("twist", {3: {"R3": 1.0}}, "Displ", "Twist")
            vals_vr, unit_vr = dlg._display_series(vm_r, np.array([0.012]))
            assert unit_vr == "rad" and vals_vr[0] == pytest.approx(0.012)
        finally:
            dlg.close()
            dlg.deleteLater()
    finally:
        unit_registry.set_unit_system(prev)


def test_clean_6dof_mass_glyphs_and_frozen_world_load_scale():
    from app.graphic._vbo_supports import build_boundary_visuals, MASS_SPHERE_RADIUS_FACTOR
    from app.graphic.load_view_geometry import LoadViewGeometry

    assert MASS_SPHERE_RADIUS_FACTOR == pytest.approx(1.45)

    for combo in (
        [50.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 0.0, 0.0, 5.0],
        [50.0, 0.0, 50.0, 0.0, 2.0, 0.0],
        [45.0, 45.0, 45.0, 2.0, 2.0, 2.0],
    ):
        node = SimpleNamespace(id=1, x=0.0, y=0.0, z=1.0, restraints=[False] * 6, spring_matrix=None, mass=combo)
        mesh_u, line_u = build_boundary_visuals({1: node}, scale=0.05, selected_node_ids=[])
        assert mesh_u is not None and line_u is None
        mesh_s, line_s = build_boundary_visuals({1: node}, scale=0.05, selected_node_ids=[1])
        assert mesh_s is not None and line_s is not None and len(line_s.pos) > 0
        # Verify selected DOF glyphs lie cleanly outside the mass sphere (r = 1.45 * 6 * 0.05 = 0.435)
        dists = np.linalg.norm(line_s.pos - np.array([0.0, 0.0, 1.0]), axis=1)
        assert float(dists.min()) >= 1.45 * 6.0 * 0.05

    # Verify LoadViewGeometry.apply_world_scale keeps off-screen arrows visible and world-scaled
    canvas_stub = SimpleNamespace(
        _pending_load_fill_verts=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 0.0, 1.0]],
        _pending_load_line_pos=[
            [0.0, 0.0, 1.0], [0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0], [0.1, 0.0, 0.2],
            [0.0, 0.0, 0.0], [-0.1, 0.0, 0.2],
        ],
        _pending_load_line_colors=[[0.1, 0.2, 0.8, 1.0]] * 6,
        load_labels=[],
    )
    arrows = [{
        "index": 0,
        "tip": [0.0, 0.0, 0.0],
        "direction": [0.0, 0.0, -1.0],
        "side": [1.0, 0.0, 0.0],
        "nominal": 2.0,
        "maximum": 40.0,
        "minimum": 10.0,
        "head": 0.25,
        "wing": 0.5,
        "profile": None,
    }]
    lvg = LoadViewGeometry(canvas_stub, arrows, profiles=[], leaders=[], label_start=0)
    lvg.apply_world_scale(px_world=0.02)
    shaft_len = float(np.linalg.norm(lvg.line_positions[1] - lvg.line_positions[0]))
    assert shaft_len == pytest.approx(40.0 * 0.02)
    assert np.all(lvg.line_colors[:, 3] == 1.0)


def test_compact_time_history_panel_popups_and_waveform_preview_rendering():
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QImage, QPainter
    from PyQt6.QtWidgets import QApplication, QStyleOptionViewItem
    from app.dialogs.opensees_time_history_panel import TimeHistoryPanel
    from app.dialogs.time_history_manager import TimeHistoryManagerDialog, WAVEFORM_META_ROLE, record_preview
    from core.time_history_functions import make_synthetic_function_dict

    QApplication.instance() or QApplication([])

    for engine in ("native", "opensees"):
        m = StructuralModel(f"Compact_{engine}")
        m.analysis_engine = engine
        m.mass_sources = {"M1": MassSource("M1")}
        m.add_load_pattern("P1", "Other", 0.0)
        m.th_functions["FlickPulse"] = make_synthetic_function_dict(
            "FlickPulse", "Pulse",
            {"pulse_shape": "Half-Sine", "t_start": 0.1, "pulse_duration": 0.12, "amplitude": 1.0, "t_tail": 0.0, "dt": 0.005},
        )
        m.th_functions["SecondTap"] = make_synthetic_function_dict(
            "SecondTap", "Pulse",
            {"pulse_shape": "Triangular", "t_start": 0.0, "pulse_duration": 0.15, "amplitude": -0.7, "t_tail": 0.0, "dt": 0.005},
        )
        c = LoadCase("TH1", "Time History")
        c.th_subtype = "Linear"
        c.mass_source = "M1"
        c.th_pattern_loads = [("P1", "FlickPulse", 1.0, 0.0)]
        c.th_zeta = 0.02
        panel = TimeHistoryPanel(m, c)
        try:
            assert panel.excitation_tabs.count() == 2
            assert panel.excitation_tabs.tabText(0) == "Dynamic Load Patterns (1)"
            assert panel.excitation_tabs.tabText(1) == "Ground Acceleration (0)"
            assert panel.pattern_table.verticalHeader().defaultSectionSize() >= 38
            assert "Rayleigh" in panel.lbl_damping_summary.text()
            assert "Newmark" in panel.lbl_integration_summary.text()
            panel.damping.setCurrentText("None (Undamped)")
            assert panel.lbl_damping_summary.text() == "None (Undamped)"
            panel.integrator.setCurrentText("HHT")
            assert "HHT" in panel.lbl_integration_summary.text()
        finally:
            panel.close()
            panel.deleteLater()

    # Render FlickPulse and SecondTap through WaveformDelegate offscreen
    m_fn = StructuralModel("FnPreview")
    m_fn.th_functions = {
        "FlickPulse": make_synthetic_function_dict(
            "FlickPulse", "Pulse",
            {"pulse_shape": "Half-Sine", "t_start": 0.1, "pulse_duration": 0.12, "amplitude": 1.0, "t_tail": 0.0, "dt": 0.005},
        ),
        "SecondTap": make_synthetic_function_dict(
            "SecondTap", "Pulse",
            {"pulse_shape": "Triangular", "t_start": 0.0, "pulse_duration": 0.15, "amplitude": -0.7, "t_tail": 0.0, "dt": 0.005},
        ),
    }
    mgr = TimeHistoryManagerDialog(m_fn)
    try:
        assert mgr.table.horizontalHeaderItem(4).text() == "PGA"
        assert mgr.table.item(0, 1).data(WAVEFORM_META_ROLE) == "Half-Sine Pulse"
        assert mgr.table.item(1, 1).data(WAVEFORM_META_ROLE) == "Triangular Pulse"
        img = QImage(420, 72, QImage.Format.Format_ARGB32)
        img.fill(0xFFFFFFFF)
        painter = QPainter(img)
        try:
            for row in range(2):
                opt = QStyleOptionViewItem()
                opt.rect = QRect(0, 0, 420, 72)
                mgr.waveform_delegate.paint(painter, opt, mgr.table.model().index(row, 1))
        finally:
            painter.end()
        assert record_preview(m_fn.th_functions["FlickPulse"])[2] == pytest.approx(1.0)
    finally:
        mgr.close()
        mgr.deleteLater()
