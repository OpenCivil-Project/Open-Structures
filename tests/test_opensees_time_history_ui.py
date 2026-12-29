"""Time History case persistence and UI contracts (native LTHA is a separate case type)."""
import json
import os
from unittest.mock import patch

import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.model import LoadCase, MassSource, StructuralModel


def test_embedded_python_uses_checkout_for_desktop_and_solver_aliases(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    from app import prefer_checkout_imports

    current = Path(__file__).resolve().parents[1]
    old = tmp_path / "other-source"
    shared_libs = str(old / "venv" / "Lib" / "site-packages")
    entries = [str(current), str(old), shared_libs, str(old/"core"/"solver"),
               str(old/"core"/"solver"/"modal"), str(old/"app"), str(old/"core"/"opensees_port")]
    monkeypatch.setattr(sys, "path", entries)
    prefer_checkout_imports(current)
    assert sys.path == [str(current), shared_libs, str(current/"core"/"solver"),
                        str(current/"core"/"solver"/"modal"), str(current/"app"),
                        str(current/"core"/"opensees_port")]


def test_time_history_mf_roundtrip(tmp_path):
    model = StructuralModel()
    model.analysis_engine = "opensees"
    model.mass_sources = {"Seismic": MassSource("Seismic")}
    case = LoadCase("Shake", "Time History")
    case.th_loads = [("X", "EW", 9.80665), ("U2", "NS", -1.)]
    case.th_dt, case.th_duration, case.th_free_vib_tail = .005, 2., .5
    case.th_integrator, case.th_alpha = "HHT", .85
    case.th_output_stride, case.th_collapse_drift_limit = 4, .08
    case.th_rayleigh_override, case.th_alpha_m, case.th_beta_k = True, .6, .001
    case.continue_from_case = "Gravity"
    case.results_saved, case.max_saved_states = "Multiple States", 7
    case.disp_control_node_id, case.disp_control_dof = 2, "U2"
    model.load_cases = {case.name: case, "Gravity": LoadCase("Gravity", "Nonlinear Static")}
    path = tmp_path / "frame.mf"
    model.save_to_file(str(path))
    restored = StructuralModel()
    restored.load_from_file(str(path))
    loaded = restored.load_cases["Shake"]
    assert loaded.time_history_settings() == case.time_history_settings()
    assert loaded.th_loads == [("U1", "EW", 9.80665), ("U2", "NS", -1.)]
    assert loaded.mass_source == "Seismic"
    assert loaded.continue_from_case == "Gravity"
    assert loaded.th_rayleigh_stiffness == "Committed"
    assert (loaded.disp_control_node_id, loaded.disp_control_dof, loaded.max_saved_states) == (2, "U2", 7)
    loaded.th_subtype = "Linear"
    assert loaded.th_rayleigh_stiffness == "Initial"
    restored.save_to_file(str(path))
    raw = json.loads(path.read_text())
    by_name = {c["name"]: c for c in raw["load_cases"]}
    assert by_name["Shake"]["nl_params"]["continue_from_case"] is None
    assert "th_subtype" not in by_name["Gravity"]


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def transient(tmp_path, request):
    from test_opensees_time_history_nonlinear import column
    from core.opensees_port.os_time_history import run_opensees_time_history
    data, case = column()
    data["info"]["analysis_engine"] = "opensees"
    data["grid"] = {"x": [0.], "y": [0.], "z": [0., 3.]}
    for row in data["loads"]:
        if row["type"] == "nodal":
            for dof in ("fx", "fy", "fz", "mx", "my", "mz"):
                row.setdefault(dof, 0.)
    yielding_run = getattr(request, "param", "collapse") == "yielding"
    case.update(th_output_stride=2, th_collapse_drift_limit=None if yielding_run else .0002)
    case["nl_params"]["max_saved_states"] = 3
    mf, path = tmp_path / "frame.mf", tmp_path / "frame_Cyclic_results.json"
    mf.write_text(json.dumps(data))
    assert run_opensees_time_history(data, path, "Cyclic") == yielding_run
    model = StructuralModel()
    model.load_from_file(str(mf))
    model.file_path = str(mf)
    model.results = json.loads(path.read_text())
    model.valid_result_paths = [str(path)]
    info = model.results["info"]
    if yielding_run:
        assert model.results["status"] == "SUCCESS" and info["analysis_outcome"] == "complete"
        assert info["opensees_dynamic_equilibrium"]["status"] == "exceeds_tolerance"
    else:
        assert info["analysis_outcome"] == "collapse_limit_reached"
    return model, path


def test_case_editor_subtype_and_shared_parameters(app):
    from app.dialogs.load_case_dialog import LoadCaseDetailDialog, NonlinearParametersDialog, ResultsSavedDialog
    model = StructuralModel()
    c = LoadCase("Shake", "Time History")
    c.th_loads = [("U1", "wave", 9.80665)]
    c.continue_from_case = "Gravity"
    model.analysis_engine = "opensees"
    model.mass_sources = {"Seismic": MassSource("Seismic")}
    model.load_cases = {"Gravity": LoadCase("Gravity", "Nonlinear Static"), "Shake": c}
    model.th_functions = {"wave": {"dt": .01, "values": [0.,1.]}}
    dlg = LoadCaseDetailDialog(model, c)
    try:
        p = dlg.th_panel
        assert dlg.combo_type.currentText() == "Time History"
        assert p.mass.currentText() == "Seismic"
        assert dlg.radio_continue.isChecked()
        assert dlg._th_static_button.isHidden()
        with patch.object(NonlinearParametersDialog,"exec",return_value=0) as settings:
            dlg._th_params_button.click()
            settings.assert_called_once()
        with patch.object(ResultsSavedDialog,"exec",return_value=0) as results:
            dlg.open_results_saved()
            results.assert_called_once()
        p.subtype.setCurrentText("Linear")
        assert dlg.radio_zero.isChecked() and not dlg.radio_continue.isEnabled()
        assert dlg._th_params_button.isHidden() and p.damping.model().item(1).isEnabled()
        p.damping.setCurrentText("Modal")
        assert dlg.get_data().continue_from_case is None
        p.subtype.setCurrentText("Nonlinear")
        assert not dlg._th_params_button.isHidden() and dlg.radio_continue.isEnabled()
        assert p.damping.currentText() == "Rayleigh"
        p.add(); p.add(); p.add()
        assert p.table.rowCount() == 3
        saved = dlg.get_data()
        assert [d for d, _, _ in saved.th_loads] == ["U1", "U2", "U3"]
        assert saved.th_loads[0][2] == pytest.approx(9.80665)
        p.table.cellWidget(1, 0).setCurrentText("U1")
        with pytest.raises(ValueError):
            dlg.get_data()
    finally:
        dlg.close()
    model.analysis_engine = "native"
    native = LoadCaseDetailDialog(model, LoadCase("Static", "Linear Static"))
    assert native.combo_type.findText("Time History") != -1
    assert native.combo_type.findText("LTHA") == -1
    native.close()


@pytest.mark.parametrize("transient", ["collapse", "yielding"], indirect=True)
def test_history_in_plot_forces_spy_and_tables(app, transient):
    from app.dialogs.plot_function_dialog import PlotFunctionDisplayDialog, discover_ltha_cases
    from app.dialogs.display_forces_dialog import DisplayForcesDialog
    from app.dialogs.spy_dialogs import MatrixSpyDialog, MemberAnalyzer
    from app.dialogs.analysis_results_dialog import AnalysisResultsDialog
    from core.solver.LTHA.plot_function_sources import OpenSeesTHCaseData, OpenSeesJointSource, TransientSource
    model, path = transient
    result = model.results
    model.virtual_measurements = {"roof": {"name": "Roof travel", "type":"Translational",
                                         "factors":{"2":{"U1":1.}, "1":{"U1":-1.}}}}
    assert discover_ltha_cases(model) == [("Cyclic", str(path))]
    with patch.object(QMessageBox, "warning", side_effect=AssertionError), patch.object(QMessageBox, "information", side_effect=AssertionError):
        plot = PlotFunctionDisplayDialog(model=model)
        try:
            case = plot.current_case
            assert isinstance(case, OpenSeesTHCaseData)
            with np.load(result["history_path"]) as h:
                _, absolute, _ = OpenSeesJointSource(2, "Displ", "UX", True).get_series(case)
                np.testing.assert_array_equal(absolute, h["node_2"][:,0] + h["ground_displacement"][:,0])
                for quantity, key in [("Base damping force", "base_damping_history"), ("Energy strain", "energy_strain"),
                                      ("Monitored displacement", "node_2")]:
                    t, v, _ = TransientSource(quantity).get_series(case)
                    np.testing.assert_array_equal(t, h["time"])
                    expected = h[key]
                    np.testing.assert_array_equal(v, expected if expected.ndim == 1 else expected[:,0])
        finally:
            plot.close()
    forces = DisplayForcesDialog(model, available_cases=["Cyclic"], base_path=str(path.parent/"frame"))
    try:
        from PyQt6.QtTest import QTest
        for _ in range(200):
            if not forces._loading_result:
                break
            QTest.qWait(10)
        assert forces._opensees_th
        forces.rb_step.setChecked(True)
        forces.sb_step.setValue(1)
        assert "0.000 s" in forces.saved_state_label.text()
        forces.rb_envelope.setChecked(True)
        forces.th_envelope.setCurrentIndex(forces.th_envelope.findData("min"))
        assert forces.get_current_settings()["step_number"] == "min"
    finally:
        forces.close()
    spy = MatrixSpyDialog(1, model, None, results_path=str(path), step_number="min")
    try:
        assert spy.force_state_combo.currentData() == "min"
        spy.force_state_combo.setCurrentIndex(spy.force_state_combo.findData(1))
        spy.state_selector.btn_apply.click()
        assert "0.000 s" in spy.force_source_label.text()
        analyzer = MemberAnalyzer(model.elements[1],model,results_dict=result, step_number="max")
        assert analyzer.forces_loaded, analyzer.force_recovery_error
        np.testing.assert_array_equal(analyzer.M2, result["opensees_forces_max"]["1"]["M2"])
    finally:
        spy.close()
    tables = AnalysisResultsDialog(model, result)
    try:
        names = [tables.tabs.tabText(i) for i in range(tables.tabs.count())]
        assert "Joint Displacements" in names and "Joint Displacements (Rel, Min)" in names
        assert "Virtual Measurements (Recorded History)" in names
        assert "0.000 s" in tables.step_combo.itemText(1)
    finally:
        tables.close()


@pytest.mark.parametrize("transient", ["collapse", "yielding"], indirect=True)
def test_hinges_diagnostics_and_canvas_timeline(app, transient):
    from app.dialogs.opensees_diagnostics_dialog import OpenSeesDiagnosticsDialog
    from app.dialogs.opensees_hinge_results_dialog import OpenSeesHingeResultsDialog
    from test_ltha_playback import LthaPlaybackTests, _Harness
    model, path = transient
    hinge = OpenSeesHingeResultsDialog(None, model, str(path.parent/"frame"), {"Cyclic": str(path)})
    try:
        assert hinge.status == "ok"
        assert " s" in hinge.lbl_step.text()
    finally:
        hinge.close()
    diag = OpenSeesDiagnosticsDialog(str(path))
    info = model.results["info"]
    assert diag.transient and info["analysis_outcome"] in diag.status.text()
    assert diag.details["opensees_dynamic_equilibrium"] == info["opensees_dynamic_equilibrium"]
    assert diag.time_selector.count() == model.results["info"]["n_steps"]
    diag.close()
    LthaPlaybackTests.setUpClass()
    window = _Harness(model.results)
    window.switch_modal_view("LTHA_LIVE")
    with np.load(model.results["history_path"]) as h:
        assert len(h["time"]) > len(model.results["saved_states"])
        for canvas in (window.canvas, window.canvas2):
            assert canvas.ltha_mode and canvas.ltha_current_step == 0
            np.testing.assert_array_equal(canvas.opensees_th_times, h["time"])
            np.testing.assert_array_equal(canvas.ltha_history["2"],h["node_2"])


@pytest.mark.parametrize("batch", [False, True])
def test_worker_exposes_partial_transient_and_reports_time(transient, batch):
    from app.solver_worker import SolverWorker
    model, path = transient
    data = json.loads(path.with_name("frame.mf").read_text())
    data["load_cases"] = [c for c in data["load_cases"] if c["type"] == "Time History"]
    path.with_name("frame.mf").write_text(json.dumps(data))
    worker = SolverWorker(model.file_path, str(path), "Batch Run" if batch else "Time History", "Cyclic")
    messages, done = [], []
    worker.signal_progress.connect(lambda message, pct: messages.append(message))
    worker.signal_finished.connect(lambda usable, message: done.append((usable, message)))
    worker.run()
    assert done and done[-1][0], done
    assert any("Case 'Cyclic': t = " in m and " / " in m for m in messages)
    result = json.loads(path.read_text())
    assert result["status"] == "INCOMPLETE"
    assert result["info"]["analysis_outcome"] == "collapse_limit_reached"


def test_plot_discovery_distinguishes_engines_and_missing_archives(transient):
    from app.dialogs.plot_function_dialog import discover_ltha_cases
    from core.solver.LTHA.plot_function_sources import LTHACaseData, plot_case_data
    model, path = transient
    native = path.with_name("frame_Native_results.json")
    npz = path.with_name("frame_Native_LTHA_history.npz")
    np.savez(npz, node_2=np.zeros((2,6)))
    native.write_text(json.dumps({"info":{"type":"Linear Time History Analysis", "case_name":"Native",
                                         "dt":.02, "n_steps":2}, "status":"SUCCESS", "history_path":str(npz)}))
    invalid = path.with_name("frame_wrong_results.json")
    invalid.write_text(json.dumps({"info":{"type":"Time History", "engine":"native"}, "status":"SUCCESS", "saved_states":[]}))
    model.valid_result_paths += [str(native), str(invalid)]
    assert {c for c,_ in discover_ltha_cases(model)} == {"Cyclic", "Native"}
    legacy = plot_case_data(native)
    assert type(legacy) is LTHACaseData
    np.testing.assert_array_equal(legacy.time, [0.,.02])
    legacy._npz.close()
    from pathlib import Path
    Path(model.results["history_path"]).unlink()
    assert discover_ltha_cases(model) == [("Native",str(native))]

