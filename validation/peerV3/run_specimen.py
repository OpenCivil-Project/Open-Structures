"""Resume a finite app-settings sweep for the authorised PEER flexural specimen.

Every structural analysis runs in its own process with a 300-second deadline.
There is no campaign time limit, trial-count limit or early-success shortcut.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS, emit_material
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from core.opensees_port.os_confinement import MODELS as CONFINEMENT_MODELS
from validation.peerV3.atomic_io import atomic_replace
from validation.peerV3.runtime import require_runtime

LIMIT_SECONDS = 300
ACCEPTANCE = 0.15
GRID = (
    ("concrete_peak_strain", (0.002, 0.0025)),
    ("concrete_cover_endpoint", (0.005, 0.008)),
    ("steel_hardening_strain", (0.008, 0.015)),
    ("steel_ultimate_strain", (0.09, 0.12)),
)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    atomic_replace(temporary, path)


def materials(data):
    section = next(s for s in data["sections"] if s["name"] == data["elements"][0]["sec_name"])
    by_name = {m["name"]: m for m in data["materials"]}
    return by_name[section["mat_name"]], by_name[section["reinforcement"]["long_bar_material"]]


def settings(data):
    concrete, steel = materials(data)
    c, s = concrete["nonlinear"], steel["nonlinear"]
    return {
        "concrete_law": c["os_concrete_model"],
        "steel_law": s["os_steel_model"],
        "concrete_peak_strain": c["eps_c0"],
        "concrete_cover_endpoint": c["eps_cu"],
        "steel_hardening_strain": s["rebar_eps_sh"],
        "steel_ultimate_strain": s["rebar_eps_su"],
        "concrete_E_Pa": concrete["E"],
        "confinement_model": c.get("os_confinement_model", "Mander"),
    }


def variant(parent, name, value):
    data = copy.deepcopy(parent)
    concrete, steel = materials(data)
    if name == "concrete_law":
        concrete["nonlinear"]["os_concrete_model"] = value
        concrete["nonlinear"]["os_params"] = {}
    elif name == "steel_law":
        steel["nonlinear"]["os_steel_model"] = value
        steel["nonlinear"]["os_params"] = {}
    elif name == "confinement_model":
        if value not in CONFINEMENT_MODELS:
            raise ValueError("Unknown app confinement calculator: " + str(value))
        concrete["nonlinear"]["os_confinement_model"] = value
    elif name == "concrete_peak_strain":
        concrete["nonlinear"]["eps_c0"] = value
    elif name == "concrete_cover_endpoint":
        concrete["nonlinear"]["eps_cu"] = value
    elif name == "steel_hardening_strain":
        steel["nonlinear"]["rebar_eps_sh"] = value
    elif name == "steel_ultimate_strain":
        steel["nonlinear"]["rebar_eps_su"] = value
    else:
        raise ValueError("Undeclared specimen control: " + name)
    return data


class Recorder:
    def __init__(self):
        self.calls = []

    def uniaxialMaterial(self, *args):
        self.calls.append(list(args))


def fingerprint(data):
    """Plan exact material emissions without creating an OpenSees domain."""
    case = next(c for c in data["load_cases"] if c["name"] == "Cyclic")
    block = case["opensees"]
    builder = NonlinearSectionBuilder(data, ops=None, fiber_size_ratio=block["fiber_size_ratio"],
                                      n_int_pts=block["n_int_pts"])
    section = data["elements"][0]["sec_name"]
    plan = builder.plan_section(section)
    if plan is None:
        raise ValueError("No nonlinear section plan")
    calls = {}
    for role in ("cover", "core"):
        item = plan.concrete[role]
        ctx = item["params"]
        law = ctx["os_model"]
        recorder = Recorder()
        tag = emit_material(recorder, "concrete", law, 1, ctx, ctx.get("user", {}), next_tag=lambda: 2)
        if item.get("wrap"):
            recorder.uniaxialMaterial("PathIndependent", 3, tag)
        if law in ("Concrete01", "Concrete02", "Concrete04"):
            endpoint = ctx.get("user", {}).get("epsU", ctx["epscu"]) if law != "Concrete04" else ctx["epscu"]
            if not math.isfinite(endpoint) or endpoint >= ctx["epsc0"]:
                raise ValueError(f"{role} {law}: endpoint must lie beyond peak compression strain")
        calls[role] = recorder.calls
    item = plan.rebar
    ctx = item["params"]
    recorder = Recorder()
    tag = emit_material(recorder, "steel", ctx["os_model"], 1, ctx, ctx.get("user", {}),
                        rupture=ctx.get("rupture", False), next_tag=lambda: 2)
    if item.get("wrap"):
        recorder.uniaxialMaterial("PathIndependent", 3, tag)
    calls["longitudinal"] = recorder.calls
    if plan.intermediate_rebar:
        item = plan.intermediate_rebar
        ctx = item["params"]
        recorder = Recorder()
        tag = emit_material(recorder, "steel", ctx["os_model"], 1, ctx, ctx.get("user", {}),
                            rupture=ctx.get("rupture", False), next_tag=lambda: 2)
        if item.get("wrap"):
            recorder.uniaxialMaterial("PathIndependent", 3, tag)
        calls["longitudinal_intermediate"] = recorder.calls
    # Slip, reference and numerical settings also affect response/score.
    signature = {"emissions": calls, "materials": data["materials"], "section": data["sections"], "nodes": data["nodes"],
                 "elements": data["elements"], "loads": data["loads"], "cases": data["load_cases"],
                 "active_dofs": data["info"]["active_dofs"],
                 "reference": data["reference_curves"]}
    return hashlib.sha256(canonical(signature).encode()).hexdigest(), calls, list(builder.warnings)


def rank(row):
    metric = row.get("metrics") or {}
    c, e = metric.get("curve_error"), metric.get("energy_error")
    if (not metric.get("complete") or metric.get("coverage") != 1.0 or not metric.get("energy_scorable")
            or metric.get("failed_steps") or metric.get("review_required") or c is None or e is None):
        return (1, int(bool(metric.get("preflight_failed"))), float("inf"), row["trial"])
    if not all(math.isfinite(v) and v >= 0 for v in (c, e)):
        return (1, float("inf"), float("inf"), row["trial"])
    return (0, max(c, e) / ACCEPTANCE, c + e, row["trial"])


def stop_tree(process):
    import psutil
    try:
        parent = psutil.Process(process.pid)
        descendants = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        descendants = []
    for child in reversed(descendants):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=10)
    if descendants:
        psutil.wait_procs(descendants, timeout=5)


def execute(path):
    require_runtime()
    started = time.monotonic()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", QT_QPA_PLATFORM="offscreen")
    log = path.with_name(path.stem + "_worker.log")
    with log.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen([sys.executable, "-B", str(HERE / "worker.py"), str(path)],
                                   cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            process.wait(timeout=LIMIT_SECONDS)
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
            stop_tree(process)
    metrics_path = path.with_name(path.stem + "_metrics.json")
    if metrics_path.exists() and not timed_out:
        result = json.loads(metrics_path.read_text(encoding="utf-8"))
    else:
        result = {"complete": False, "accepted": False, "analysis_attempted": True,
                  "curve_error": None, "energy_error": None,
                  "reason": "Analysis exceeded 300 seconds" if timed_out else f"Worker exited {process.returncode} without metrics"}
        write_json(metrics_path, result)
    result.setdefault("analysis_attempted", True)
    if timed_out:
        result["outcome"] = "timeout"
    elif process.returncode or not metrics_path.exists() or "without metrics" in result.get("reason", ""):
        result["outcome"] = "worker_crash"
    elif result.get("analysis_outcome") in ("invalid_integration","invalid_equilibrium","unsupported_equilibrium","unsupported_mechanism","incomplete","recipe_mismatch"):
        result["outcome"]=result["analysis_outcome"]
    elif result.get("failed_steps"):
        result["outcome"] = "solver_stop"
    elif result.get("energy_scorable") and result.get("complete"):
        result["outcome"] = "scored"
    else:
        result["outcome"] = "unscored"
    result.update(timed_out=timed_out, worker_exit_code=process.returncode,
                  wall_seconds=time.monotonic() - started, analysis_limit_seconds=LIMIT_SECONDS)
    write_json(metrics_path, result)
    return result


def catalog_stage(parent, incumbent, choices, control, name, evaluate, best, record):
    """Test a complete menu from one fixed parent, then select jointly."""
    rows = [evaluate(variant(parent, control, choice), name, control, choice) for choice in choices]
    active, winner = best([incumbent, *rows])
    record(name, rows, winner)
    return active, winner


def code_hashes():
    from validation.peerV3.prepare_specimen import preparation_policy
    paths = [HERE / name for name in ("run_specimen.py", "worker.py", "metrics.py", "runtime.py", "runtime.lock.json", "atomic_io.py")]
    paths += [ROOT / "core" / "opensees_port" / name for name in
              ("OS_OP.py", "os_nonlinear.py", "os_materials.py", "os_confinement.py")]
    paths += [ROOT / "core" / name for name in ("mander_model.py", "reference_curve.py", "properties.py", "reinforcement_geometry.py")]
    paths.append(ROOT / "Documentation" / "performance_database_manual_1-0.pdf")
    hashes = preparation_policy()["code_sha256"].copy()
    hashes.update({p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})
    return hashes


class ControllerLock:
    """One controller per specimen; an abandoned PID never blocks a resume."""
    def __init__(self, folder):
        self.path = folder / "controller.lock.json"

    def __enter__(self):
        import psutil
        if self.path.exists():
            owner = json.loads(self.path.read_text(encoding="utf-8"))
            try:
                active = psutil.Process(owner["pid"])
                if abs(active.create_time() - owner["process_created"]) < 0.01:
                    raise RuntimeError(f"Pilot controller {owner['pid']} is still running")
            except psutil.NoSuchProcess:
                pass
            self.path.unlink()
        owner = {"pid": os.getpid(), "process_created": psutil.Process().create_time()}
        with self.path.open("x", encoding="utf-8") as stream:
            json.dump(owner, stream)
        return self

    def __exit__(self, *_):
        if self.path.exists():
            owner = json.loads(self.path.read_text(encoding="utf-8"))
            if owner.get("pid") == os.getpid():
                self.path.unlink()


def run(baseline_path, baseline_only=False):
    require_runtime()
    baseline_path = Path(baseline_path).resolve()
    if not baseline_path.is_relative_to(HERE/"calibration"):
        raise ValueError("Material search artifacts must be under peerV3/calibration")
    if not baseline_path.parent.is_relative_to(HERE) or baseline_path.parent == HERE:
        raise ValueError("Specimen baseline must be under peerV3")
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    identity = baseline.get("peer_v3") or baseline.get("peer_validation", {}).get("peer_v3") or {}
    specimen_id = int(identity.get("specimen_id", 0))
    if not 1 <= specimen_id <= 416 or identity.get("failure_type") != "Flexure":
        raise ValueError("Only prepared Flexure specimens may run")
    folder = baseline_path.parent
    trials = folder / "trials"
    trials.mkdir(exist_ok=True)
    state_path = folder / "specimen_state.json"
    initial_calculator = settings(baseline)["confinement_model"]
    policy = {"mode":"calibration","schema_version": 4, "specimen_id": specimen_id, "analysis_limit_seconds": LIMIT_SECONDS,
              "acceptance": ACCEPTANCE, "concrete_order": list(CONCRETE_MODELS),
              "confinement_order": list(CONFINEMENT_MODELS),
              "stage_order": ["baseline_" + initial_calculator, "concrete_" + initial_calculator, "confinement_seeds", "independent_branches: concrete_recovery_if_needed, steel, refinement, concrete_recheck", "compare_branch_winners"],
              "confinement_refinement": "Each calculator receives independent steel selection, two fixed parameter passes and its own final concrete recheck from identical frozen seed settings",
              "steel_order": list(STEEL_MODELS), "refinement_grid": GRID,
              "refinement_passes": 2, "final_concrete_recheck": True, "final_confinement_recheck": False,
              "seed_recovery": "If the chosen seed concrete fails preflight, test the complete declared concrete menu within that calculator before declaring the branch unavailable",
              "curve_metric": "chronological full-history peak-normalised RMSE",
              "energy_metric": "sum absolute corresponding cycle discrepancies / experiment loop-area sum",
              "code_sha256": code_hashes(),
              "baseline_sha256": hashlib.sha256(baseline_path.read_bytes()).hexdigest()}
    policy = json.loads(canonical(policy))
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state["policy"] != policy:
            raise ValueError("Specimen baseline or policy changed; use a separately reviewed campaign")
    else:
        state = {"policy": policy, "status": "running", "trials": [], "stages": [], "branch_summary": []}
        write_json(state_path, state)
    by_hash = {r["fingerprint"]: r for r in state["trials"] if r.get("fingerprint")}

    def evaluate(data, stage, changed="baseline", value=None):
        if code_hashes() != state["policy"]["code_sha256"]:
            raise ValueError("Preparation or analysis code changed during this specimen; a fresh reviewed run is required")
        try:
            key, emissions, warnings = fingerprint(data)
        except Exception as exc:
            key = "preflight:" + hashlib.sha256(canonical({"settings": settings(data), "stage": stage}).encode()).hexdigest()
            emissions, warnings = {}, []
            error = f"{type(exc).__name__}: {exc}"
        else:
            error = None
        if key in by_hash:
            row = by_hash[key]
            if row.get("metrics") is not None:
                return row
        else:
            number = len(state["trials"]) + 1
            path = trials / f"trial_{number:04d}.mf"
            data = copy.deepcopy(data)
            data.setdefault("peer_v3", {}).pop("actual_material_commands",None)
            data["peer_v3"].update(mode="calibration",stage=stage, changed_setting=changed,
                                                   changed_value=value, trial_settings=settings(data),
                                                   material_emission_arguments=emissions)
            if data.get("peer_validation"):
                # Per-trial planned commands replace the baseline mirror;
                # actual tagged commands are in the ordinary run result.
                pv=data["peer_validation"]
                for stale in ("actual_material_commands","resolved_catalog_parameters","material_contexts","material_wrappers","confined_fc_ratio","trial_parameters"):
                    pv.pop(stale,None)
                pv["material_emission_arguments"]=emissions
                data["peer_validation"]["v3_trial_settings"] = settings(data)
                data["peer_validation"]["peer_v3"] = copy.deepcopy(data["peer_v3"])
            path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            row = {"trial": number, "path": str(path), "fingerprint": key, "stage": stage,
                   "settings": settings(data), "preflight_warnings": warnings, "metrics": None}
            state["trials"].append(row)
            by_hash[key] = row
            state["active_trial"] = number
            write_json(state_path, state)
        print(f"START trial {row['trial']} {stage}: {row['settings']['concrete_law']} / {row['settings']['confinement_model']} / {row['settings']['steel_law']} {changed}={value}", flush=True)
        if error:
            row["metrics"] = {"complete": False, "accepted": False, "analysis_attempted": False,
                              "outcome": "preflight_unavailable",
                              "curve_error": None, "energy_error": None,
                              "preflight_failed": True, "reason": error, "wall_seconds": 0}
            write_json(Path(row["path"]).with_name(Path(row["path"]).stem + "_metrics.json"), row["metrics"])
        else:
            path = Path(row["path"])
            metrics_path = path.with_name(path.stem + "_metrics.json")
            if metrics_path.exists():
                row["metrics"] = json.loads(metrics_path.read_text(encoding="utf-8"))
            else:
                # An interrupted attempt's outputs stay intact. Retry under a
                # new basename instead of scoring a stale or partial result.
                artifacts = list(path.parent.glob(path.stem + "_Cyclic*"))
                artifacts += list(path.parent.glob(path.stem + "_solver.log"))
                if artifacts:
                    attempts = row.setdefault("interrupted_attempts", [])
                    attempts.append({"path": str(path), "retained_outputs": [str(p) for p in artifacts]})
                    retry = trials / f"trial_{row['trial']:04d}_attempt_{len(attempts) + 1:02d}.mf"
                    retry.write_bytes(path.read_bytes())
                    row["path"] = str(retry)
                    path = retry
                    write_json(state_path, state)
                row["metrics"] = execute(path)
        row["metrics"].update(confinement_model=row["settings"]["confinement_model"],
                              concrete_law=row["settings"]["concrete_law"], steel_law=row["settings"]["steel_law"])
        metric_path = Path(row["path"]).with_name(Path(row["path"]).stem + "_metrics.json")
        write_json(metric_path, row["metrics"])
        state["active_trial"] = None
        write_json(state_path, state)
        m = row["metrics"]
        fmt = lambda v: "N/A" if v is None else f"{100*v:.3f}%"
        print(f"RESULT trial {row['trial']}: complete={m.get('complete')} curve={fmt(m.get('curve_error'))} energy={fmt(m.get('energy_error'))} seconds={m.get('wall_seconds', 0):.1f} {m.get('reason', '')}", flush=True)
        return row

    def best(rows):
        winner = min(rows, key=rank)
        return json.loads(Path(winner["path"]).read_text(encoding="utf-8")), winner

    def stage_record(name, rows, winner):
        record = {"name": name, "trials": [r["trial"] for r in rows], "winner": winner["trial"],
                  "winner_settings": winner["settings"],
                  "candidates": [{"trial": r["trial"], "concrete_law": r["settings"]["concrete_law"],
                                  "confinement_model": r["settings"]["confinement_model"], "steel_law": r["settings"]["steel_law"],
                                  "analysis_attempted": bool((r["metrics"] or {}).get("analysis_attempted")),
                                  "preflight_failed": bool((r["metrics"] or {}).get("preflight_failed")),
                                  "reason": (r["metrics"] or {}).get("reason", "")} for r in rows]}
        state["stages"] = [r for r in state["stages"] if r["name"] != name] + [record]
        write_json(state_path, state)

    initial = evaluate(baseline, "baseline")
    state["baseline_trial"] = initial["trial"]
    if baseline_only:
        state["status"] = "baseline_checked"
        write_json(state_path, state)
        return state
    frozen_parent, _ = catalog_stage(baseline, initial, CONCRETE_MODELS, "concrete_law", "concrete", evaluate, best, stage_record)
    # Create all seeds before refining any branch. They differ only by the
    # confinement calculator; no winner parameters cross branch boundaries.
    seeds = {choice: variant(frozen_parent, "confinement_model", choice) for choice in CONFINEMENT_MODELS}
    seed_rows = {choice: evaluate(seed, "confinement_seed", "confinement_model", choice) for choice, seed in seeds.items()}
    stage_record("confinement_seeds", list(seed_rows.values()), min(seed_rows.values(), key=rank))
    branch_winners = []
    state["branch_summary"] = []
    for calculator in CONFINEMENT_MODELS:
        prefix = "branch_" + calculator
        active, winner = copy.deepcopy(seeds[calculator]), seed_rows[calculator]
        if (winner.get("metrics") or {}).get("preflight_failed"):
            recovery = [evaluate(variant(seeds[calculator], "concrete_law", law), prefix + "_concrete_recovery", "concrete_law", law)
                        for law in CONCRETE_MODELS]
            buildable = [row for row in recovery if not (row.get("metrics") or {}).get("preflight_failed")]
            active, winner = best(buildable or [winner, *recovery])
            stage_record(prefix + "_concrete_recovery", recovery, winner)
            if not buildable:
                rows = [row for row in state["trials"] if row["settings"]["confinement_model"] == calculator]
                state["branch_summary"].append({"confinement_model": calculator, "status": "unavailable",
                    "seed_trial": seed_rows[calculator]["trial"], "seed_settings": settings(seeds[calculator]),
                    "selected_trial": None, "selected_settings": None,
                    "selected_metrics": None, "trials": [row["trial"] for row in rows],
                    "attempted_analyses": 0, "completed_analyses": 0,
                    "reason": "Every declared concrete law failed this calculator's preflight; candidate-specific reasons are retained"})
                write_json(state_path, state)
                continue
        _, longitudinal = materials(active)
        steel_choices = list(STEEL_MODELS)
        if longitudinal.get("fu") == 0:
            steel_choices = ["ElasticPP"]
            state["equivalent_steel_choices"] = {
                "emitted_model": "ElasticPP", "catalog_labels": list(STEEL_MODELS),
                "reason": "fu unreported; all permitted catalog selections emit the same exact yield plateau"}
        active, winner = catalog_stage(active, winner, steel_choices, "steel_law", prefix + "_steel", evaluate, best, stage_record)
        for pass_number in (1, 2):
            for name, values in GRID:
                group = f"{prefix}_refine_{pass_number}_{name}"
                parent = active
                rows = [evaluate(variant(parent, name, value), group, name, value) for value in values]
                active, winner = best([winner, *rows])
                stage_record(group, rows, winner)
        active, winner = catalog_stage(active, winner, CONCRETE_MODELS, "concrete_law", prefix + "_concrete_recheck", evaluate, best, stage_record)
        # Preserve the best evidence from every candidate within this branch,
        # including the shared initial Mander concrete screen where applicable.
        rows = [row for row in state["trials"] if row["settings"]["confinement_model"] == calculator]
        active, winner = best(rows)
        metric = winner["metrics"]
        branch_accepted = rank(winner)[0] == 0 and max(metric["curve_error"], metric["energy_error"]) <= ACCEPTANCE
        branch_scored = rank(winner)[0] == 0
        state["branch_summary"].append({"confinement_model": calculator,
            "status": "accepted" if branch_accepted else "rejected" if rank(winner)[0] == 0 else "no_usable_score", "seed_trial": seed_rows[calculator]["trial"],
            "seed_settings": settings(seeds[calculator]), "selected_trial": winner["trial"] if branch_scored else None,
            "selected_settings": winner["settings"] if branch_scored else None, "selected_metrics": metric if branch_scored else None,
            "trials": [row["trial"] for row in rows],
            "attempted_analyses": sum(bool((row["metrics"] or {}).get("analysis_attempted")) for row in rows),
            "completed_analyses": sum(bool((row["metrics"] or {}).get("complete")) for row in rows),
            "shared_initial_screen_analyses": sum(bool((row["metrics"] or {}).get("analysis_attempted")) for row in rows if row["stage"] in ("baseline", "concrete")),
            "branch_analyses": sum(bool((row["metrics"] or {}).get("analysis_attempted")) for row in rows if row["stage"] not in ("baseline", "concrete")),
            "reason": "" if branch_accepted else "Scored candidate missed an acceptance criterion" if branch_scored else "No complete review-free scorable history"})
        branch_winners.append(winner)
        write_json(state_path, state)
    active, winner = best(branch_winners or list(seed_rows.values()))
    m = winner["metrics"]
    accepted = rank(winner)[0] == 0 and max(m["curve_error"], m["energy_error"]) <= ACCEPTANCE
    scored = rank(winner)[0] == 0
    selected = folder / "selected_model.mf" if scored else None
    if selected:
        selected.write_text(json.dumps(active, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    import shutil
    source = Path(winner["path"])
    for suffix in ("_Cyclic_results.json", "_Cyclic_history.csv", "_metrics.json"):
        artifact = source.with_name(source.stem + suffix)
        if selected and artifact.exists():
            shutil.copyfile(artifact, selected.with_name(selected.stem + suffix))
    from collections import Counter
    state.update(status="complete", accepted=accepted, selected_trial=winner["trial"] if scored else None,
                 trial_outcomes=dict(Counter(r["metrics"]["outcome"] for r in state["trials"])),
                 selected_model=str(selected) if selected else None, selected_metrics=m if scored else None,
                 selected_settings=winner["settings"] if scored else None,
                 attempted_analyses=sum(bool((r["metrics"] or {}).get("analysis_attempted")) for r in state["trials"]),
                 completed_analyses=sum(bool((r["metrics"] or {}).get("complete")) for r in state["trials"]))
    write_json(state_path, state)
    summary = {k: state[k] for k in ("status", "accepted", "selected_trial", "selected_model", "selected_metrics", "selected_settings",
                                    "attempted_analyses", "completed_analyses", "trial_outcomes", "policy", "baseline_trial", "stages", "branch_summary")}
    write_json(folder / "specimen_summary.json", summary)
    print("SPECIMEN COMPLETE " + canonical(summary), flush=True)
    return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--calibration",action="store_true",required=True,help="Explicitly fit to the experimental curve in a separate directory")
    args = parser.parse_args()
    from validation.peerV3.artifacts import _copy_exact
    folder=HERE/"calibration"/hashlib.sha256(args.baseline.read_bytes()).hexdigest()
    baseline=folder/"calibration_input.mf"
    _copy_exact(args.baseline,baseline)
    with ControllerLock(folder):
        run(baseline, args.baseline_only)
