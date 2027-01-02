"""PEER V14 desktop, native model, and campaign contracts."""

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from time import monotonic

import numpy as np
import psutil
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QDialog

from app.dialogs.load_case_dialog import NonlinearParametersDialog
from app.dialogs.reference_curve_import_dialog import ReferenceCurveImportDialog, ReferenceForceConversionDialog
from app.dialogs.reinforcement_dialog import ReinforcementDialog
from core.model import LoadCase, StructuralModel
from core.opensees_port import os_rung_worker as rung
from core.opensees_port.OS_OP import run_opensees_nonlinear_static
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from core.reference_curve import RAM_FIELDS, ram_correction_unavailable, read_peer_reference_metadata, reference_curve_label
from validation.peerV3 import prepare_specimen as source
from validation.V14 import archive, common as c, controller, models, receipts, schedule, source_policy
from validation.V14.results_io import evaluate


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def specimens(tmp_path_factory):
    root = tmp_path_factory.mktemp("peer-v14-preflight")
    saved = {}

    def get(sid):
        if sid in saved:
            return deepcopy(saved[sid])
        row = source._manifest_row(sid)
        p = c.REPO / "validation/peer" / row["folder"] / "metadata.txt"
        opt = source_policy.options(sid, read_peer_reference_metadata(metadata_path=p))
        mp = pytest.MonkeyPatch()
        with mp.context() as patch:
            patch.setattr(source, "_folder", lambda *_: root / str(sid))
            result = source.prepare(sid, c.ROOT / "test-only", label="CALIBRATED", options=opt)
        assert result["status"] == "prepared", result
        path = Path(result["baseline_model_path"])
        model = c.read(path)
        n, loss = archive.source_history(model, p.with_name("force_displacement.txt"))
        spec = dict(id=sid, immutable_sha256=c.signature(models.immutable_record(model)), reference_samples=n,
                    steel_E_Pa={r["name"]: r["E"] for r in models.steel_groups(model)}, physical=models.physical(model, sid),
                    large_drift_loss=loss, rig=model["peer_v3"]["mechanisms"]["source"]["configuration"],
                    member_length_m=max(n["z"] for n in model["nodes"]), flag="", pinned_baseline=str(path),
                    baseline_sha256=c.digest(path), **archive.flags(model))
        saved[sid] = model, spec, path
        return deepcopy(saved[sid])
    return get


@pytest.fixture
def child_solver(tmp_path, monkeypatch):
    # The actual rung process, JSONL transport and Windows process job are used.
    # A small child makes seconds of target progress and I/O reproducible.
    folder = tmp_path / "shadow/core/opensees_port"
    folder.mkdir(parents=True)
    (folder.parent / "__init__.py").write_text("from pkgutil import extend_path\n__path__=extend_path(__path__,__name__)\n")
    (folder / "__init__.py").touch()
    (folder / "OS_OP.py").write_text(
        "from pathlib import Path\nfrom time import sleep\nimport os\n"
        "def _run_static_attempt(model, output, name, progress):\n"
        "    path = Path(output)\n"
        "    path.with_name('pid').write_text(str(os.getpid()))\n"
        "    progress.watchdog_event('preload', 0, 0, 0)\n"
        "    progress.watchdog_event('targets', 1, 0, 4)\n"
        "    if model['stall']:\n"
        "        while True:\n"
        "            progress('still working on the same target', 44)\n"
        "            progress.watchdog_event('target', 1, 1, 4)\n"
        "            sleep(.20)\n"
        "    for target in range(1, 5):\n"
        "        sleep(.5)\n"
        "        progress.watchdog_event('target', 1, target, 4)\n"
        "    progress.watchdog_event('finalizing', 1, 4, 4)\n"
        "    sleep(2.25)\n"
        "    path.write_text('saved after finalization')\n"
        "    return True\n", encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(folder.parents[1]), *sys.path])
    monkeypatch.setattr(rung, "MIN_STALL_SECONDS", 1)
    return tmp_path / "out.json"


def simulate(stall):
    return {"stall": stall, "load_cases": [{"name": "Cyclic", "opensees": {c.MARCHING_SETTING: True, c.STALL_SETTING: 2}}]}


def test_headless_march_exceeds_fixed_limit_and_finalizes_after_stall_limit(child_solver):
    t = monotonic()
    assert rung.timed_solve(simulate(False), child_solver, "Cyclic", None, seconds=1)
    assert monotonic() - t > 4.
    assert child_solver.read_text() == "saved after finalization"
    progress = [json.loads(s)[2] for s in child_solver.with_name("progress.jsonl").read_bytes().splitlines()]
    assert [i for k, _, i, _, _ in progress if k == "target"] == [1, 2, 3, 4]
    assert progress[-1][0] == "finalizing"


def test_marching_kills_a_worker_that_keeps_reporting_the_same_target(child_solver):
    with pytest.raises(rung.RungTimeout, match=r"stalled for 2 seconds.*target 1/4") as exc:
        rung.timed_solve(simulate(True), child_solver, "Cyclic", None, seconds=1)
    assert exc.value.kind == "stall" and not child_solver.exists()
    pid = int(child_solver.with_name("pid").read_text())
    assert not psutil.pid_exists(pid)


def test_ceiling_stops_a_continually_marching_rung(tmp_path):
    progress = tmp_path / "progress.jsonl"
    progress.write_text(json.dumps([None, 10, ["target", 1, 1, 100, 1780]]) + "\n")
    with progress.open("rb") as f:
        watch = rung.MarchingWatchdog(f, 0., 60, 1800)
        assert watch.time_left(1790.) == 10.
        with pytest.raises(rung.RungTimeout, match="marching safety ceiling"):
            watch.time_left(1800.)


def test_watchdog_dialog_model_round_trip(app, tmp_path):
    model = StructuralModel("Watchdog UI")
    model.analysis_engine = "opensees"
    case = LoadCase("Cyclic", "Nonlinear Static")
    model.add_load_case(case)
    dlg = NonlinearParametersDialog(case, model=model)
    assert dlg.rung_timeout.value() == 90 and not dlg.chk_marching_watchdog.isEnabled()
    assert dlg.stall_timeout.value() == 60 and not dlg.stall_timeout.isEnabled()
    dlg.chk_recovery.setChecked(True)
    assert dlg.rung_timeout.isEnabled()
    dlg.rung_timeout.setValue(120)
    dlg.chk_marching_watchdog.setChecked(True)
    assert dlg.stall_timeout.isEnabled() and not dlg.rung_timeout.isEnabled()
    dlg.stall_timeout.setValue(64)
    dlg.save_to_case()
    path = tmp_path / "ui.mf"
    model.save_to_file(str(path))
    reopened = StructuralModel()
    reopened.load_from_file(str(path))
    other = NonlinearParametersDialog(reopened.load_cases["Cyclic"], model=reopened)
    assert other.chk_marching_watchdog.isChecked() and other.stall_timeout.value() == 64
    assert other.rung_timeout.value() == 120 and not other.rung_timeout.isEnabled()
    other.chk_recovery.setChecked(False)
    assert not other.chk_marching_watchdog.isEnabled() and not other.stall_timeout.isEnabled()
    dlg.close()
    other.close()


@pytest.mark.parametrize("sid, mode", [(30, "strict_fh"), (166, "strict_fh"), (187, "strict_fh"),
                                       (102, "peer_eq37_equivalent"), (369, "peer_eq37_equivalent"),
                                       (157, "lmeas_chord_fh"), (380, "strict_fh")])
def test_ram_force_tiers_and_native_preflight(specimens, sid, mode):
    m, spec, _ = specimens(sid)
    curve, = m["reference_curves"]
    fields = {k: curve[k] for k in RAM_FIELDS}
    assert fields["ram_moment_mode"] == mode and curve["ram_to_fh"] is True
    assert fields["arm_unit"] == "mm"
    u, f = np.asarray(curve["x"]), np.asarray(curve["raw_y"]) * 1000.
    P, L, lm, a, b = fields["axial_load_N"], fields["L_inflection_m"], fields["Lmeas_m"], fields["L_top"] / 1000., fields["L_bottom"] / 1000.
    if sid == 30:
        expected = f + P * np.sin(np.arctan(u / a))
    else:
        expected = f - P * np.sin(np.arctan((u * (L + a) / lm) / (L + a + b)))
    if mode == "peer_eq37_equivalent":
        assert ram_correction_unavailable(**{**fields, "ram_moment_mode": ""})
        np.testing.assert_allclose(np.asarray(curve["y"]) * L + P * u, expected * L + P * u * (L + a) / lm, rtol=1e-12)
        assert "PEER Eq. 3.7" in reference_curve_label(curve)
        if sid == 369:
            assert (a, b) == pytest.approx((.1778, .45085))
        expected += P * u * a / (L * lm)
    np.testing.assert_allclose(curve["y"], expected, atol=1e-8)
    if sid == 380:
        assert spec["assumed_spiral_ltop_zero"] is True and a == 0 and b == .6
    fp = models.preflight(m, enforce_strains=False)
    assert all(min(r["weights_m"]) > 0 for r in fp["native_integration"])


@pytest.mark.parametrize("sid", [102, 157])
def test_force_conversion_editor_and_project_round_trip(app, tmp_path, specimens, sid):
    m, _, source_file = specimens(sid)
    initial, = m["reference_curves"]
    record = {key: initial[key] for key in (*RAM_FIELDS, "configuration")}
    dlg = ReferenceForceConversionDialog(None, record, active=True)
    assert dlg.combo_ram_moment_mode.currentData() == record["ram_moment_mode"]
    dlg._on_accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert dlg.result_conversion() == (record, True)
    assert ("Eq. 3.7" if sid == 102 else "Lmeas") in dlg.lbl_details.text()
    parent = ReferenceCurveImportDialog(None, [], curve=initial)
    parent._on_accept()
    assert parent.result_curve() == initial
    model = StructuralModel()
    model.load_from_file(str(source_file))
    path = tmp_path / "converted.mf"
    model.save_to_file(str(path))
    reopened = c.read(path)
    assert reopened["reference_curves"][0] == initial
    assert models.cyclic(reopened)["opensees"][c.MARCHING_SETTING] is True
    parent.close()
    dlg.close()


def test_bayrak_two_members_and_actual_measurement_control(specimens, tmp_path):
    m, spec, _ = specimens(157)
    nodes = {n["id"]: n for n in m["nodes"]}
    assert nodes[2]["z"] == pytest.approx(1.842) and nodes[3]["z"] == pytest.approx(1.473)
    assert all(nodes[1]["restraints"]) and not any(nodes[3]["restraints"])
    assert {(el["n1_id"], el["n2_id"]) for el in m["elements"]} == {(1, 3), (3, 2)}
    assert [(load["node_id"], load["fx"], load["fz"]) for load in m["loads"]] == [(2, 0., -m["peer_v3"]["reference"]["axial_load_N"]), (2, 1., 0.)]
    cy = models.cyclic(m)
    assert cy["nl_params"]["disp_control_node_id"] == 3 and cy["nl_params"]["disp_control_dof"] == "U1"
    with_hinge = deepcopy(m)
    models.configure_integration(with_hinge, spec, models.RAD)
    fp = models.preflight(with_hinge, enforce_strains=False)
    assert fp["integration"] == "CantileverRadau + Lobatto 5"
    # Exercise the full native preload and a short signed displacement path at node 3.
    cy["opensees"]["disp_history"] = [0., .00005, -.00005, 0.]
    path = tmp_path / "Cyclic_results.json"
    assert run_opensees_nonlinear_static(m, str(path), "Cyclic")
    info = c.read(path)["info"]
    assert info["opensees_history"]["control_node"] == 3 and info["opensees_history"]["control_dof"] == 1
    assert info["opensees_equilibrium"]["status"] == "balanced" and not info["relaxed_steps"]


@pytest.mark.parametrize("sid", [20, 201])
def test_open_cage_volume_and_no_confinement_keep_core_patches(app, tmp_path, specimens, sid):
    m, spec, _ = specimens(sid)
    sec, = m["sections"]
    r = sec["reinforcement"]
    inputs = m["peer_v3"]["confinement_preflight"]["candidates"]["ModifiedKentPark"]["derived"]
    area = next(b["area"] for b in m["rebar_sizes"] if b["id"] == r["tie_bar_size"])
    assert r["tie_layout"] == "rect_volumetric_open"
    assert inputs["rho_s"] == pytest.approx(r["num_ties_3dir"] * area / (inputs["hc"] * r["tie_spacing"])
                                            + r["num_ties_2dir"] * area / (inputs["bc"] * r["tie_spacing"]))
    trial = models.candidate(m, spec, {"confinement": "Unconfined"})
    assert trial["sections"][0]["reinforcement"]["rho_s_scale"] == 0.
    fp = models.preflight(trial, enforce_strains=False)
    g, = fp["native_geometry"]
    assert g["concrete_tags"]["cover"] != g["concrete_tags"]["core"]
    plan = NonlinearSectionBuilder(trial).plan_section(sec["name"])
    assert plan.concrete["core"]["params"]["fpc"] == plan.concrete["cover"]["params"]["fpc"]
    path = tmp_path / "open-cage.mf"
    c.write(path, trial)
    desktop = StructuralModel()
    desktop.load_from_file(str(path))
    reinforcement = desktop.sections[sec["name"]].reinforcement
    dlg = ReinforcementDialog(desktop, "rectangular", reinforcement=reinforcement, confinement_model="Unconfined")
    dlg._save()
    assert dlg.result_data.tie_layout == r["tie_layout"] and dlg.result_data.rho_s_scale == 0.
    dlg.close()


@pytest.mark.parametrize("sid", [215, 221])
def test_mixed_bar_groups_emit_correct_fibers_and_preserve_strengths(app, tmp_path, specimens, sid):
    m, spec, source_file = specimens(sid)
    section, = m["sections"]
    r = section["reinforcement"]
    areas = {b["id"]: b["area"] for b in m["rebar_sizes"]}
    n_intermediate = 2 * (r["num_bars_2dir"] - 2) + 2 * (r["num_bars_3dir"] - 2)
    trial = models.candidate(m, spec, {"steel": {"law": "Steel02", "R0": 10., "cR1": .88}})
    for steel, pin in zip(models.steel_groups(trial), models.steel_groups(m), strict=True):
        assert (steel["fy"], steel["fu"]) == (pin["fy"], pin["fu"])
        assert steel["nonlinear"]["os_steel_model"] == "Steel02"
        assert steel["nonlinear"]["os_params"] == {"R0": 10., "cR1": .88}
    g, = models.preflight(trial, enforce_strains=False)["native_geometry"]
    assert g["steel_tags_by_bar"].count(g["steel_tag"]) == 4
    assert g["steel_tags_by_bar"].count(g["intermediate_steel_tag"]) == n_intermediate
    assert sum(a for _, _, a in g["bars_y_z_area_m_m_m2"]) == pytest.approx(4 * areas[r["long_bar_size"]] + n_intermediate * areas[r["intermediate_bar_size"]])
    models.steel_groups(trial)[1]["fu"] *= 1.01
    with pytest.raises(c.PinViolation, match="measured strengths"):
        models.guard_model(trial, spec)
    desktop = StructuralModel()
    desktop.load_from_file(str(source_file))
    sec = desktop.sections[section["name"]]
    dlg = ReinforcementDialog(desktop, "rectangular", reinforcement=sec.reinforcement)
    dlg._save()
    assert dlg.result_data.intermediate_bar_material == r["intermediate_bar_material"]
    assert dlg.result_data.intermediate_bar_size == r["intermediate_bar_size"]
    sec.reinforcement = dlg.result_data
    mf = tmp_path / "mixed.mf"
    desktop.save_to_file(str(mf))
    out = c.read(mf)
    assert out["sections"][0]["reinforcement"]["intermediate_bar_size"] == r["intermediate_bar_size"]
    dlg.close()


def qualified(f, e, **fields):
    return dict(force_error=f, energy_error=e, qualification="full balanced history", equilibrium="balanced", coverage=1.,
                checked_increments=100, reference_samples=10, matched_samples=10, preload_checked=True, positive_weights=True,
                relaxed_steps=0, receipt=f"attempt-{f}-{e}", **fields)


def test_winner_selection_is_non_stopping_and_floor_uses_strict_rank():
    floor = qualified(.144, .10)
    replay = qualified(.10, .10, replay=True)
    near = qualified(.05, .15)
    worse = qualified(.144, .11)
    better = qualified(.144, .09)
    best = qualified(.08, .08)
    assert controller.select_winner({"carried": floor}, [replay, near, worse]) == (floor, "carried pass")
    assert controller.select_winner({"carried": floor}, [replay, near, worse, better, best]) == (best, "improved carried pass")
    assert controller.select_winner({"carried": None}, [worse, better, best]) == (best, "new pass")
    assert receipts.fixed_clock_timeout({"status": "timeout", "rung_timeout_seconds": 120})
    assert not receipts.fixed_clock_timeout({"status": "scored miss", "rung_timeout_seconds": 90})


def test_anchor_matrix_and_extended_probe_grid(specimens):
    m, spec, _ = specimens(20)
    anchors = schedule.anchors(spec, m)
    assert len(anchors) == 20
    assert {p["settings"].get("confinement", "ModifiedKentPark") for p in anchors} == {"Unconfined", "ModifiedKentPark"}
    assert schedule.TAIL == (1.6, 2., 2.3, 3., 4., 6.) and set(schedule.CRUSH) == {-.006, -.020, -.050}
    assert any(v.get("steel", {}).get("buckle") == "DM" for v in schedule.extended_steel(m))
