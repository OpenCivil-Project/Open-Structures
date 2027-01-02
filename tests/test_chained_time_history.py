"""Step 4 tests: Chained Nonlinear Time-History runs in a single OpenSees domain."""
import copy
import json
import os
from unittest.mock import patch

import numpy as np
import pytest
from test_opensees_python_export import cyclic_column_model
from test_opensees_time_history_nonlinear import column

from core.api.adapter_cases import finalize
from core.model import LoadCase, StructuralModel
from core.opensees_port import os_th_input, os_time_history as th
from core.opensees_port.OS_OP import build_nonlinear_domain


def _two_th_model(*, th1_scale=2.5, th2_scale=0.6, settle_s=0.0, auto_periods=False, stiffness="Initial"):
    data, base_th = column(preload=True, springs=False)
    # Give concrete a finite stiffness and remove springs so hysteretic RC bending is isolated & fast
    t = np.arange(81) * 0.005
    pulse1 = (18.0 * np.sin(14.0 * t) * np.sin(np.pi * t / t[-1]) ** 2).tolist()
    pulse2 = (6.0 * np.sin(14.0 * t) * np.sin(np.pi * t / t[-1]) ** 2).tolist()
    data["th_functions"] = [
        {"name": "strong", "dt": 0.005, "values": pulse1},
        {"name": "moderate", "dt": 0.005, "values": pulse2},
    ]

    th1 = copy.deepcopy(base_th)
    th1["name"] = "TH1"
    th1["th_loads"] = [["X", "strong", th1_scale]]
    th1["th_output_stride"] = 1
    th1["th_rayleigh_stiffness"] = stiffness
    if auto_periods:
        th1["th_rayleigh_override"] = False
        th1["th_t1"] = 0.0
        th1["th_t2"] = 0.0
        th1["th_zeta"] = 0.05
    th1["nl_params"]["continue_from_case"] = "Axial"
    th1["nl_params"]["results_saved"] = "Multiple States"
    th1["nl_params"]["max_saved_states"] = 5

    th2 = copy.deepcopy(th1)
    th2["name"] = "TH2"
    th2["th_loads"] = [["X", "moderate", th2_scale]]
    th2["th_settle_buffer_s"] = settle_s
    th2["nl_params"]["continue_from_case"] = "TH1"

    data["load_cases"] = [c for c in data["load_cases"] if c["name"] != "Cyclic"] + [th1, th2]
    return data


def test_chained_th_cumulative_plastic_damage_and_separate_outputs(tmp_path, monkeypatch):
    data = _two_th_model(th1_scale=3.0, th2_scale=0.8, stiffness="Initial")
    out1 = tmp_path / "m_TH1_results.json"
    out2 = tmp_path / "m_TH2_results.json"

    wipe_calls = 0
    orig_wipe = th.ops.wipe

    def counting_wipe():
        nonlocal wipe_calls
        wipe_calls += 1
        return orig_wipe()

    monkeypatch.setattr(th.ops, "wipe", counting_wipe)

    ok_map = th.run_opensees_time_history_chain(
        data, {"TH1": out1, "TH2": out2}, "TH2"
    )
    assert ok_map == {"TH1": True, "TH2": True}
    # ops.wipe() called only once at model build start + once in finally (never between TH1 and TH2)
    assert wipe_calls == 2

    r1 = json.loads(out1.read_text(encoding="utf-8"))
    r2 = json.loads(out2.read_text(encoding="utf-8"))
    assert r1["status"] == "SUCCESS" and r2["status"] == "SUCCESS"
    assert r1["info"]["chain"] == ["Axial", "TH1"]
    assert r2["info"]["chain"] == ["Axial", "TH1", "TH2"]
    assert r2["info"]["continue_from_case"] == "TH1"
    assert r1["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"
    assert r2["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"
    assert r1["info"]["opensees_fiber_validity"]["available"] is True
    assert r2["info"]["opensees_fiber_validity"]["available"] is True

    # Separate .npz histories, both reset to t = 0.0, with exact state continuity at hand-off
    assert r1["history_path"] != r2["history_path"]
    with np.load(r1["history_path"]) as h1, np.load(r2["history_path"]) as h2:
        assert h1["time"][0] == pytest.approx(0.0)
        assert h2["time"][0] == pytest.approx(0.0)
        u_end_1 = h1["node_2"][-1]
        u_start_2 = h2["node_2"][0]
        # Plastic residual drift exists after strong pulse TH1
        assert abs(u_end_1[0]) > 1e-4
        np.testing.assert_allclose(u_start_2, u_end_1, atol=1e-12)
        # Preload axial force (~50 kN) stays frozen and continuous from TH1 end into TH2 start
        p1_start = abs(r1["saved_states"][0]["opensees_forces"]["1"]["end_forces"][0])
        p1_end = abs(r1["saved_states"][-1]["opensees_forces"]["1"]["end_forces"][0])
        p2_start = abs(r2["saved_states"][0]["opensees_forces"]["1"]["end_forces"][0])
        assert p1_start == pytest.approx(50000.0, rel=1e-3)
        assert p2_start == pytest.approx(p1_end, rel=1e-9)

    # Compare TH2 against an unchained fresh run directly from Axial (proving cumulative memory)
    fresh_data = copy.deepcopy(data)
    th2_fresh = next(c for c in fresh_data["load_cases"] if c["name"] == "TH2")
    th2_fresh["nl_params"]["continue_from_case"] = "Axial"
    out_fresh = tmp_path / "m_TH2_fresh_results.json"
    assert th.run_opensees_time_history(fresh_data, out_fresh, "TH2")
    r_fresh = json.loads(out_fresh.read_text(encoding="utf-8"))
    with np.load(r2["history_path"]) as h2, np.load(r_fresh["history_path"]) as hf:
        assert abs(hf["node_2"][0, 0]) < 1e-8
        assert not np.allclose(h2["node_2"][:, 0], hf["node_2"][:, 0], atol=1e-4)


def test_chained_th_caches_undamaged_periods_single_eigen(tmp_path, monkeypatch):
    data = _two_th_model(th1_scale=2.5, th2_scale=0.6, auto_periods=True)
    out1 = tmp_path / "p_TH1_results.json"
    out2 = tmp_path / "p_TH2_results.json"

    eigen_calls = 0
    orig_eigen = os_th_input.eigenvalues

    def counting_eigen(*args, **kwargs):
        nonlocal eigen_calls
        eigen_calls += 1
        return orig_eigen(*args, **kwargs)

    monkeypatch.setattr(os_th_input, "eigenvalues", counting_eigen)

    ok_map = th.run_opensees_time_history_chain(data, {"TH1": out1, "TH2": out2}, "TH2")
    assert ok_map == {"TH1": True, "TH2": True}
    assert eigen_calls == 1

    r1 = json.loads(out1.read_text(encoding="utf-8"))
    r2 = json.loads(out2.read_text(encoding="utf-8"))
    assert r1["info"]["damping"]["periods"] == r2["info"]["damping"]["periods"]
    assert r2["info"]["damping"]["periods_source"] == "cached_undamaged"
    assert r1["info"]["damping"]["alpha_M"] == pytest.approx(r2["info"]["damping"]["alpha_M"])
    assert r1["info"]["damping"]["beta_K"] == pytest.approx(r2["info"]["damping"]["beta_K"])


def test_chained_th_settle_buffer_damps_velocity_keeps_plastic_drift(tmp_path):
    data_no_buf = _two_th_model(th1_scale=3.0, th2_scale=0.5, settle_s=0.0)
    data_with_buf = _two_th_model(th1_scale=3.0, th2_scale=0.5, settle_s=3.0)
    for d in (data_no_buf, data_with_buf):
        for cname in ("TH1", "TH2"):
            lc = next(c for c in d["load_cases"] if c["name"] == cname)
            lc["th_rayleigh_override"] = True
            lc["th_alpha_m"] = 2.0
            lc["th_beta_k"] = 0.002

    out2_no = tmp_path / "nb_TH2_results.json"
    out2_yes = tmp_path / "yb_TH2_results.json"

    assert th.run_opensees_time_history(data_no_buf, out2_no, "TH2")
    assert th.run_opensees_time_history(data_with_buf, out2_yes, "TH2")

    r_no = json.loads(out2_no.read_text(encoding="utf-8"))
    r_yes = json.loads(out2_yes.read_text(encoding="utf-8"))
    assert r_yes["info"]["th_settle_buffer_s"] == pytest.approx(3.0)

    with np.load(r_no["history_path"]) as h_no, np.load(r_yes["history_path"]) as h_yes:
        assert h_yes["time"][0] == pytest.approx(0.0)
        v0_no = abs(h_no["vel_node_2"][0, 0])
        v0_yes = abs(h_yes["vel_node_2"][0, 0])
        assert v0_no > 0.01
        assert v0_yes < 0.05 * v0_no
        assert abs(r_yes["saved_states"][0]["opensees_forces"]["1"]["end_forces"][0]) == pytest.approx(50000.0, rel=1e-2)


def test_chained_th_validation_and_early_stop_propagation(tmp_path):
    # Linear TH cannot be in a chain
    d_lin = _two_th_model()
    d_lin["load_cases"][-2]["th_subtype"] = "Linear"
    res = th.run_opensees_time_history_chain(
        d_lin, {"TH2": tmp_path / "lin_TH2_results.json"}, "TH2"
    )
    assert res == {"TH2": False}
    assert json.loads((tmp_path / "lin_TH2_results.json").read_text())["status"] == "INVALID"

    # Static case continuing from a TH case (TH -> Static -> TH) rejected
    d_bad = _two_th_model()
    static2 = copy.deepcopy(d_bad["load_cases"][0])
    static2["name"] = "Static2"
    static2["nl_params"]["continue_from_case"] = "TH1"
    d_bad["load_cases"].append(static2)
    d_bad["load_cases"][-2]["nl_params"]["continue_from_case"] = "Static2"
    with pytest.raises(Exception, match="cannot continue from Time History"):
        build_nonlinear_domain(d_bad, "TH2", lambda *_: None, for_transient=True)

    # Mismatched mass sources between TH1 and TH2 rejected cleanly
    d_ms = _two_th_model()
    d_ms["mass_sources"].append({"name": "Self", "include_self_mass": True, "include_patterns": False, "load_patterns": []})
    d_ms["load_cases"][-1]["mass_source"] = "Self"
    out_m1 = tmp_path / "ms_TH1_results.json"
    out_m2 = tmp_path / "ms_TH2_results.json"
    res_ms = th.run_opensees_time_history_chain(d_ms, {"TH1": out_m1, "TH2": out_m2}, "TH2")
    assert res_ms == {"TH1": False, "TH2": False}
    assert "same mass source" in json.loads(out_m2.read_text())["error"]

    # Collapse stop in TH1 writes TH1 INCOMPLETE and TH2 INVALID without running TH2
    d_col = _two_th_model(th1_scale=2.5)
    d_col["load_cases"][-2]["th_collapse_drift_limit"] = 0.0002
    out_c1 = tmp_path / "col_TH1_results.json"
    out_c2 = tmp_path / "col_TH2_results.json"
    res_col = th.run_opensees_time_history_chain(d_col, {"TH1": out_c1, "TH2": out_c2}, "TH2")
    assert res_col == {"TH1": False, "TH2": False}
    assert json.loads(out_c1.read_text())["info"]["analysis_outcome"] == "collapse_limit_reached"
    assert json.loads(out_c2.read_text())["status"] == "INVALID"


def test_batch_run_single_pass_adapter_and_ui(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.load_case_dialog import LoadCaseDetailDialog
    from app.solver_worker import SolverWorker, _order_for_chaining

    # Model persistence + UI continuation & settle buffer round-trip
    _ = QApplication.instance() or QApplication([])
    model = StructuralModel("ChainUI")
    model.analysis_engine = "opensees"
    model.th_functions = {"eq1": {"dt": 0.01, "values": [0.0, 1.0, 0.0]}}
    grav = LoadCase("Gravity", "Nonlinear Static")
    th1 = LoadCase("TH1", "Time History")
    th1.th_loads = [("U1", "eq1", 1.0)]
    th1.continue_from_case = "Gravity"
    th2 = LoadCase("TH2", "Time History")
    th2.th_loads = [("U1", "eq1", 2.0)]
    th2.continue_from_case = "TH1"
    th2.th_settle_buffer_s = 1.25
    model.load_cases = {"TH2": th2, "TH1": th1, "Gravity": grav}

    ordered = _order_for_chaining(["TH2", "TH1", "Gravity"], model.load_cases)
    assert ordered == ["Gravity", "TH1", "TH2"]

    # Adapter dependency checks
    finalize("load_cases", model, "TH2")
    bad_static = LoadCase("StaticAfterTH", "Nonlinear Static")
    bad_static.continue_from_case = "TH1"
    model.load_cases["StaticAfterTH"] = bad_static
    with pytest.raises(ValueError):
        finalize("load_cases", model, "StaticAfterTH")
    del model.load_cases["StaticAfterTH"]

    dlg = LoadCaseDetailDialog(model, th2)
    try:
        items = [dlg.combo_continue_case.itemText(i) for i in range(dlg.combo_continue_case.count())]
        assert "Gravity" in items and "TH1" in items and "TH2" not in items
        assert dlg.radio_continue.isChecked()
        assert dlg.combo_continue_case.currentText() == "TH1"
        assert dlg.th_panel.settle.value() == pytest.approx(1.25)
        dlg.th_panel.settle.setValue(0.75)
        saved_th2 = dlg.get_data()
        assert saved_th2.continue_from_case == "TH1"
        assert saved_th2.th_settle_buffer_s == pytest.approx(0.75)
        # Linear TH excludes TH continuation
        dlg.th_panel.subtype.setCurrentText("Linear")
        assert dlg.radio_zero.isChecked()
        assert not dlg.radio_continue.isEnabled()
    finally:
        dlg.close()

    # Batch Run executes TH1 -> TH2 in a single domain call
    data = _two_th_model(th1_scale=2.0, th2_scale=0.5)
    data["grid"] = {"x": [0.0], "y": [0.0], "z": [0.0, 3.0]}
    for row in data["loads"]:
        if row["type"] == "nodal":
            for dof in ("fx", "fy", "fz", "mx", "my", "mz"):
                row.setdefault(dof, 0.0)
    data["load_cases"] = [data["load_cases"][2], data["load_cases"][1], data["load_cases"][0]]
    mf_path = tmp_path / "batch_chain.mf"
    mf_path.write_text(json.dumps(data), encoding="utf-8")

    chain_calls = []
    orig_chain = th.run_opensees_time_history_chain

    def spy_chain(oc_data, output_paths_by_case, terminal_case_name, progress_callback=None, *, cancel_check=None):
        chain_calls.append((list(output_paths_by_case.keys()), terminal_case_name))
        return orig_chain(
            oc_data, output_paths_by_case, terminal_case_name,
            progress_callback=progress_callback, cancel_check=cancel_check,
        )

    worker = SolverWorker(str(mf_path), str(tmp_path / "batch_chain_results.json"), "Batch Run", "All")
    with patch("core.opensees_port.os_time_history.run_opensees_time_history_chain", side_effect=spy_chain):
        worker.run()

    assert chain_calls == [(["TH1", "TH2"], "TH2")]
    assert not worker.batch_case_failures
    assert (tmp_path / "batch_chain_TH1_results.json").exists()
    assert (tmp_path / "batch_chain_TH2_results.json").exists()
    assert (tmp_path / "batch_chain_TH1_OSTH_history.npz").exists()
    assert (tmp_path / "batch_chain_TH2_OSTH_history.npz").exists()
