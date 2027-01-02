"""Passive owned-process completion and one bounded catchup per PEER phase.

The progress monitor alone writes campaign status, events, summary and handoff.
This supervisor adds immutable identity, catchup, recovery and final reports.
Command lines are used only in memory for runtime/script/range validation.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
from datetime import datetime, timezone
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
ROOT = PEER.parents[1]
RUNTIME = (ROOT / ".agent" / "runtime312" / "python.exe").resolve()
HERE = Path(__file__).resolve()
sys.path.insert(0, str(PEER))
from peer_owned_processes import Identity, Mutex, snapshot
from peer_campaign_status_v2 import load
from upgrade_peer_queue_at_boundary import command_arguments

TERMINAL = {"kept", "discarded"}
SEEDS = {
    15572: ("run_peer_unattended_controller_v5.py", (1, 14)),
    13244: ("run_rect_batch_a_v2.py", (17, 30)),
    12236: ("run_peer_unattended_controller_v5.py", (31, 253)),
    5252: ("watch_peer_spiral_phase_v2.py", (254, 416)),
    19900: ("peer_parallel_progress_v5.py", None),
}
SCRIPT = re.compile(r"(?:run_peer_(?:unattended_controller|specimen_unattended|trial(?:_compact)?|native_compact)(?:_v\d+)?|run_rect_batch_a(?:_v\d+)?|run_peer_campaign(?:_v\d+)?|upgrade_peer_[A-Za-z0-9_]+|watch_peer_spiral_phase(?:_v\d+)?|peer_parallel_progress(?:_v\d+)?|run_native40_assignment)\.py$")


def utc():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def new_json(path, data):
    path = Path(path).resolve()
    if not path.is_relative_to(PEER):
        raise ValueError("Completion output must remain under validation/peer")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def safe_load():
    for attempt in range(50):
        try:
            state = load()
            if set(state["specimens"]) != {str(sid) for sid in range(1, 417)}:
                raise ValueError("Authoritative campaign must contain exactly416 specimens")
            return state
        except (FileNotFoundError, json.JSONDecodeError):
            if attempt == 49:
                raise
            time.sleep(.1)


def unfinished(state, bounds):
    return [sid for sid in range(bounds[0], bounds[1]+1)
            if state["specimens"][str(sid)]["status"] not in TERMINAL]


def manifest():
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
        rows = {int(row["id"]): row for row in csv.DictReader(handle)}
    if set(rows) != set(range(1, 417)):
        raise ValueError("Manifest must contain exactly416 specimens")
    return rows


def number(value):
    value = float(value or 0)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Invalid actual prior budget evidence")
    return value


def budget(folder, prior):
    trials = Path(folder) / "model" / "trials"
    names = {path.name for path in trials.glob("*.mf")}
    recorded = number(prior.get("specimen_elapsed_seconds", prior.get("elapsed_seconds")))
    log = trials / "trials_log.csv"
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if row.get("trial"):
                    names.add(row["trial"])
                recorded = max(recorded, number(row.get("cumulative_specimen_seconds")))
    metric_elapsed = 0.0
    for path in trials.glob("*_metrics.json"):
        if path.name.endswith("_controller_recovery_metrics.json"):
            continue
        metric_elapsed += number(read_json(path).get("elapsed_seconds"))
    count = max(len(names), int(number(prior.get("trial_count", prior.get("trials")))))
    elapsed = max(recorded, metric_elapsed)
    return {"trial_count": count, "elapsed_seconds": elapsed, "specimen_elapsed_seconds": elapsed,
            "remaining_trial_budget": max(0, 25-count), "remaining_time_seconds": max(0.0, 1800-elapsed)}


def pending_queues(bounds=(1, 416)):
    pending, uncertain = [], []
    for path in sorted((PEER / "parallel_results").glob("id*.json")):
        if (PEER / "parallel_acknowledgments" / path.name).exists():
            continue
        try:
            data = read_json(path)
            sid = int(data["id"])
            if not isinstance(data["result"], dict) or not 1 <= sid <= 416:
                raise ValueError("Invalid result identity/schema")
            if bounds[0] <= sid <= bounds[1]:
                pending.append((path, data))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            uncertain.append(path.name)
    return pending, uncertain


def option(arguments, names):
    for name in names:
        if name in arguments:
            offset = arguments.index(name)+1
            if offset < len(arguments):
                return arguments[offset]
    return None


def process_fields(identity, processes, folders):
    """Return only approved fields, never the raw argument list or command line."""
    if identity.image != RUNTIME:
        return None
    arguments = command_arguments(identity)
    script = next((Path(item).resolve() for item in arguments[1:] if item.endswith(".py")), None)
    if script is None or not script.is_relative_to(PEER):
        return None
    if script == HERE:
        if "--catchup-driver" not in arguments:
            return None
        role = "controller"
    elif not SCRIPT.fullmatch(script.name) and not (
            script.parent.name == "trials" and script.name.endswith("_worker.py")):
        return None
    elif script.name.startswith("upgrade_peer_"):
        role = "upgrader"
    elif script.name.startswith("peer_parallel_progress"):
        role = "monitor"
    elif script.name.startswith("watch_peer_spiral_phase"):
        role = "spiral_watcher"
    else:
        role = "controller" if "controller" in script.name or "batch" in script.name else "trial"
    lo = option(arguments, ("--start", "--start-id"))
    hi = option(arguments, ("--end", "--end-id"))
    sid = option(arguments, ("--id",))
    bounds = (int(lo), int(hi)) if lo and hi else ((int(sid), int(sid)) if sid else None)
    if bounds is None:
        if role == "spiral_watcher":
            bounds = (254, 416)
        elif script.name == "run_native40_assignment.py":
            bounds = (40, 40)
        elif script.name.startswith("run_rect_batch_a"):
            bounds = (15, 30)
        else:
            # Trial CLI carries the model path; keep only its manifest ID.
            for argument in arguments[1:]:
                if not argument.endswith(".mf"):
                    continue
                model = Path(argument).resolve()
                for folder, specimen_id in folders.items():
                    if model.is_relative_to(folder):
                        bounds = (specimen_id, specimen_id)
                        break
    del arguments
    if bounds is not None and not 1 <= bounds[0] <= bounds[1] <= 416:
        raise ValueError("Approved process has invalid specimen range")
    return {"pid": identity.pid, "created": identity.created, "script": script.name,
            "range": list(bounds) if bounds else None, "role": role,
            "parent": processes[identity.pid]["parent"]}


class Owners:
    def __init__(self):
        self.handles = {}
        self.folders = {(PEER / row["folder"]).resolve(): sid for sid, row in manifest().items()}

    def scan(self):
        processes = snapshot()
        uncertain = []
        for pid, row in processes.items():
            if pid == os.getpid() or row["exe"].lower() != "python.exe":
                continue
            if any(key[0] == pid and identity.alive() for key, (identity, _) in self.handles.items()):
                continue
            identity = None
            try:
                identity = Identity(pid)
                fields = process_fields(identity, processes, self.folders)
                if fields:
                    self.handles[(pid, identity.created)] = (identity, fields)
                    identity = None
            except OSError:
                if pid in SEEDS or row["parent"] in {key[0] for key, (item, _) in self.handles.items() if item.alive()}:
                    uncertain.append(pid)
            except (ValueError, RuntimeError):
                # An unavailable identity for a task descendant prevents launch.
                if pid in SEEDS or row["parent"] in {key[0] for key, (item, _) in self.handles.items() if item.alive()}:
                    uncertain.append(pid)
            finally:
                if identity:
                    identity.close()
        live = [dict(fields) for identity, fields in self.handles.values() if identity.alive()]
        # Fill unknown trial ranges only from still-live verified ancestors.
        by_pid = {item["pid"]: item for item in live}
        for item in live:
            if item["range"] is None and item["role"] == "trial":
                parent = by_pid.get(item["parent"])
                if parent and parent["created"] <= item["created"]:
                    item["range"] = parent["range"]
        return sorted(live, key=lambda item: item["pid"]), uncertain

    def initial(self):
        live, uncertain = self.scan()
        found = {item["pid"]: item for item in live}
        validation = []
        for pid, (script, bounds) in SEEDS.items():
            item = found.get(pid)
            if item:
                if item["script"] != script or (bounds and item["range"] != list(bounds)):
                    raise ValueError("Initial owned process script/range mismatch for PID"+str(pid))
                validation.append({**item, "validation": "runtime_script_creation_pinned"})
            elif pid not in snapshot():
                validation.append({"pid": pid, "script": script, "range": list(bounds) if bounds else None,
                                   "validation": "already_exited_no_PID_ownership_assumed"})
            else:
                # A reused PID is never adopted as the old owner.
                validation.append({"pid": pid, "script": script, "range": list(bounds) if bounds else None,
                                   "validation": "not_current_expected_owner_no_PID_ownership_assumed"})
        if uncertain:
            raise ValueError("Initial task identity query uncertain")
        return validation, live

    def close(self):
        for identity, _ in self.handles.values():
            identity.close()


def blockers(live, bounds):
    return [item for item in live if item["role"] == "upgrader" or
            (item["role"] == "spiral_watcher" and bounds[0] >= 254) or
            (item["role"] in {"trial", "controller"} and
             (item["range"] is None or item["range"][0] <= bounds[1] and item["range"][1] >= bounds[0]))]


def sources(folder):
    return {name: hashlib.sha256((Path(folder) / name).read_bytes()).hexdigest()
            for name in ("metadata.txt", "force_displacement.txt")}


def final_recovery(folder, prior, reason):
    """Only actual complete metrics/curves can pass; no analysis or source edit."""
    from peer_metrics_v2 import rank
    records = []
    trials = Path(folder) / "model" / "trials"
    for model in trials.glob("*.mf"):
        for suffix in ("_compact_metrics.json", "_metrics.json"):
            metric_path = model.with_name(model.stem+suffix)
            if not metric_path.exists():
                continue
            metric = read_json(metric_path)
            curve = model.with_name(model.stem+"_curve.csv")
            if metric.get("complete") and metric.get("curve_error") is not None and curve.exists():
                error = float(metric["curve_error"])
                if math.isfinite(error) and error >= 0:
                    records.append((model, metric, curve))
            break
    early = [entry for entry in records if entry[1]["curve_error"] < .05]
    best = min(early or records, key=lambda entry: rank(entry[1])) if records else None
    result = {"status": "discarded", "curve_error": None, "energy_error": None,
              "best_model": None, "best_trial": None, "best_curve": None,
              "reason": reason, "source_hashes": sources(folder), **budget(folder, prior)}
    if best:
        model, metric, curve = best
        # Preserve the actual trial directly; selected files need not be recopied.
        result.update(status="kept" if metric["curve_error"] <= .2 else "discarded",
                      best_trial=model.name, best_model=str(model.relative_to(Path(folder) / "model")),
                      best_curve=str(curve.relative_to(Path(folder) / "model")),
                      curve_error=metric["curve_error"], energy_error=metric.get("energy_error"),
                      energy_reason=metric.get("energy_reason", ""),
                      recovered_complete_metrics=str(model.with_name(model.stem+"_compact_metrics.json").relative_to(PEER))
                      if model.with_name(model.stem+"_compact_metrics.json").exists() else
                      str(model.with_name(model.stem+"_metrics.json").relative_to(PEER)))
        result["reason"] += "; retained the best actual complete curve"
        if metric["curve_error"] < .05:
            result.update(early_success=True, early_stop_reason="User's strict complete full-curve error <5% success rule")
    return result


def actual_reason(sid, prior, driver_report):
    candidates = []
    for path in (PEER / "parallel_results").glob(f"id{sid:03d}_*.json"):
        data = read_json(path)
        if int(data["id"]) == sid and data.get("result", {}).get("reason"):
            candidates.append((path.stat().st_mtime_ns, path, data["result"]["reason"]))
    if candidates:
        _, path, reason = max(candidates)
        return str(reason), str(path.relative_to(PEER))
    if prior.get("reason"):
        return str(prior["reason"]), "authoritative_prior_reason"
    if driver_report.get("exception"):
        return str(driver_report["exception"]), "actual_catchup_driver_exception"
    if driver_report.get("exit_code") not in (None, 0):
        return "Reviewed catchup controller exited with actual exit code "+str(driver_report["exit_code"]), "actual_catchup_exit_code"
    raise RuntimeError("No factual logged reason exists for nonterminal ID"+str(sid))


def catchup_driver(args):
    """Fresh controller globals; latest reviewed runner owns its bounded children."""
    report = {"created_utc": utc(), "pid": os.getpid(), "range": [args.start, args.end],
              "controller": args.controller, "builder": args.builder,
              "max_trials": 25, "specimen_timeout": 1800, "trial_timeout": 120}
    phase_mutex = Mutex("CompletionPhase_"+str(args.start)+"_"+str(args.end))
    tracker = Owners()
    try:
        live, uncertain = tracker.scan()
        if blockers(live, (args.start, args.end)) or uncertain or any(pending_queues((args.start, args.end))):
            raise RuntimeError("Catchup lost exclusive idle phase or queued-result acknowledgment gate")
        controller = importlib.import_module(Path(args.controller).stem)
        controller.configure("tune_peer_models_v6", args.builder, "tune_peer_native_routes_v4")
        base = controller.base
        # This new driver is entered only after all current owners have exited.
        # Permit ID40 if it is genuinely nonterminal; its earlier agent is done.
        module_v3 = importlib.import_module("run_peer_unattended_controller_v3")
        module_v3.excluded.clear()
        original_plan = base.plan
        original_launch = base.launch
        rows = manifest()

        def eligible(state, start=1, end=416):
            phases = original_plan(state, start, end)
            return [[row for row in phase if budget(PEER / row["folder"], state["specimens"][str(row["id"])])["remaining_trial_budget"] > 0
                     and budget(PEER / row["folder"], state["specimens"][str(row["id"])])["remaining_time_seconds"] > 0]
                    for phase in phases]

        def guarded_launch(entry, options):
            state = safe_load()
            sid = entry["id"]
            pending, uncertain_queue = pending_queues((sid, sid))
            remaining = budget(PEER / rows[sid]["folder"], state["specimens"][str(sid)])
            if state["specimens"][str(sid)]["status"] in TERMINAL or pending or uncertain_queue:
                raise RuntimeError("Catchup launch eligibility changed for ID"+str(sid))
            if not remaining["remaining_trial_budget"] or not remaining["remaining_time_seconds"]:
                raise RuntimeError("Actual prior25-trial/1800-second specimen budget exhausted for ID"+str(sid))
            try:
                guard = Mutex("Specimen_"+str(sid))
            except RuntimeError:
                raise RuntimeError("Existing specimen owner mutex became active for ID"+str(sid))
            guard.close()
            return original_launch(entry, options)

        base.plan = eligible
        base.launch = guarded_launch
        sys.argv = [str(PEER / args.controller), "--start", str(args.start), "--end", str(args.end),
                    "--parallel", "3", "--wait-parent", "0", "--blas-threads", str(max(1, (os.cpu_count() or 1)//3))]
        base.main()
        report["exit_code"] = 0
    except Exception as exc:
        report.update(exit_code=1, exception=type(exc).__name__+": "+str(exc))
        print("CATCHUP_DRIVER_EXCEPTION", report["exception"], flush=True)
    finally:
        tracker.close()
        phase_mutex.close()
        new_json(args.driver_report, report)
    return report["exit_code"]


def idle_twice(tracker, bounds, interval):
    for _ in range(2):
        live, uncertain = tracker.scan()
        pending, unknown = pending_queues(bounds)
        if blockers(live, bounds) or uncertain or pending or unknown:
            return False
        time.sleep(interval)
    return True


def audit_final(state, rows):
    source_audit = read_json(PEER / "source_header_audit_all_416.json")
    baseline = {int(row["id"]): row for row in source_audit["resources"]}
    issues, kept, skips = [], [], []
    for sid, entry in rows.items():
        folder = PEER / entry["folder"]
        row = state["specimens"][str(sid)]
        hashes = sources(folder)
        if hashes["force_displacement.txt"] != baseline[sid]["sha256"]:
            issues.append({"id": sid, "issue": "force_displacement source hash differs from immutable scrape audit"})
        if row["status"] == "kept":
            name = row.get("best_trial")
            evidence = None
            if name and Path(name).name == name:
                model = folder / "model" / "trials" / name
                for suffix in ("_compact_metrics.json", "_metrics.json"):
                    metric_path = model.with_name(model.stem+suffix)
                    if metric_path.exists():
                        metric = read_json(metric_path)
                        curve = model.with_name(model.stem+"_curve.csv")
                        evidence = metric if metric.get("complete") and curve.exists() else None
                        break
            if not evidence or evidence.get("curve_error") is None or evidence["curve_error"] > .2 or evidence["curve_error"] != row.get("curve_error"):
                issues.append({"id": sid, "issue": "kept row lacks matching actual complete <=20% trial curve evidence"})
            else:
                kept.append(sid)
    # Existing immutable V3 audits are read rather than regenerated.
    for path in (PEER / "material_coverage_audits").glob("*.json"):
        audit = read_json(path)
        if not audit.get("early_success"):
            continue
        entries = [entry for group in audit.get("materials", {}).values() for entry in group.values()
                   if entry.get("status") == "skipped_under_user_5_percent_success_rule"]
        if entries:
            valid = bool(audit.get("skip_reason")) and all(entry.get("reason") for entry in entries)
            skips.append({"audit": str(path.relative_to(PEER)), "skip_count": len(entries), "reason_recorded": valid})
            if not valid:
                issues.append({"audit": path.name, "issue": "early-success material skips lack actual recorded reason"})
    return {"source_hashes_checked": 416, "kept_curve_evidence_checked": kept,
            "material_skip_records_checked": skips, "issues": issues, "verification_passed": not issues}


def watch(args):
    mutex = Mutex("CampaignCompletionSupervisor")
    tracker = Owners()
    run = uuid.uuid4().hex
    rows = manifest()
    directory = PEER / "completion_watchers"
    previous = None
    heartbeat = 0.0
    try:
        pins, initial = tracker.initial()
        new_json(directory / ("supervisor_"+run+"_identity.json"),
                 {"created_utc": utc(), "pid": os.getpid(), "script": HERE.name, "initial_pins": pins,
                  "initial_owned_processes": initial, "rect_controller": args.rect_controller,
                  "spiral_controller": args.spiral_controller, "spiral_builder": args.spiral_builder,
                  "mode": "passive_until_all_current_phase_owners_and_upgraders_exit", "single_progress_writer_pid": 19900})
        for bounds, controller_name, builder in (((1, 253), args.rect_controller, "build_peer_models_v6"),
                                                ((254, 416), args.spiral_controller, args.spiral_builder)):
            attempted = False
            driver_report = {}
            while True:
                state = safe_load()
                remaining = unfinished(state, bounds)
                live, uncertain = tracker.scan()
                active = blockers(live, bounds)
                queued, unknown = pending_queues(bounds)
                current = (bounds, len(remaining), tuple(item["pid"] for item in active), len(queued), len(uncertain)+len(unknown))
                if current != previous or time.monotonic()-heartbeat >= 300:
                    print(utc(), "PASSIVE_PHASE_WAIT", bounds, "nonterminal", len(remaining),
                          "owned_active", [item["pid"] for item in active], "unacknowledged", len(queued),
                          "uncertain", len(uncertain)+len(unknown), flush=True)
                    previous, heartbeat = current, time.monotonic()
                if active or uncertain or queued or unknown:
                    time.sleep(args.poll_seconds)
                    continue
                if not idle_twice(tracker, bounds, min(args.poll_seconds, 3)):
                    continue
                state = safe_load()
                remaining = unfinished(state, bounds)
                if not remaining:
                    print(utc(), "PHASE_ALL_TERMINAL_AND_ACKNOWLEDGED", bounds, flush=True)
                    break
                if not attempted:
                    required = [controller_name, builder+".py", "tune_peer_models_v6.py", "tune_peer_native_routes_v4.py"]
                    missing = [name for name in required if not (PEER / name).exists()]
                    if missing:
                        print(utc(), "WAIT_REVIEWED_CATCHUP_FILES", missing, flush=True)
                        time.sleep(args.poll_seconds)
                        continue
                    hashes = {name: hashlib.sha256((PEER / name).read_bytes()).hexdigest() for name in required}
                    for name in required:
                        compile((PEER / name).read_text(encoding="utf-8"), str(PEER / name), "exec")
                    driver_path = directory / ("catchup_"+run+"_"+str(bounds[0])+"_report.json")
                    log_path = directory / ("catchup_"+run+"_"+str(bounds[0])+".log")
                    command = [str(RUNTIME), "-B", str(HERE), "--catchup-driver", "--start", str(bounds[0]),
                               "--end", str(bounds[1]), "--controller", controller_name, "--builder", builder,
                               "--driver-report", str(driver_path)]
                    with log_path.open("x", encoding="utf-8", buffering=1) as log:
                        process = subprocess.Popen(command, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
                                                   creationflags=subprocess.CREATE_NO_WINDOW)
                    identity = Identity(process.pid)
                    try:
                        fields = process_fields(identity, snapshot(), tracker.folders)
                        if not fields or fields["script"] != HERE.name or fields["range"] != list(bounds):
                            raise RuntimeError("New catchup child failed runtime/script/creation validation")
                        tracker.handles[(identity.pid, identity.created)] = (identity, fields)
                        identity = None
                        new_json(directory / ("catchup_"+run+"_"+str(bounds[0])+"_launch.json"),
                                 {"created_utc": utc(), "owner": fields, "controller": controller_name,
                                  "builder": builder, "source_sha256": hashes, "nonterminal_before": remaining,
                                  "log": str(log_path.relative_to(PEER)), "report": str(driver_path.relative_to(PEER))})
                    finally:
                        if identity:
                            identity.close()
                    attempted = True
                    print(utc(), "START_ONE_BOUNDED_CATCHUP", bounds, process.pid, flush=True)
                    # The controller has per-specimen120s and shared25/1800 guards.
                    while process.poll() is None:
                        tracker.scan()
                        time.sleep(args.poll_seconds)
                    driver_report = read_json(driver_path) if driver_path.exists() else {"exit_code": process.returncode}
                    print(utc(), "CATCHUP_EXIT", bounds, process.returncode, flush=True)
                    continue
                # Catchup has ended, every child exited, and every result is ACKed.
                phase_guard = Mutex("CompletionPhase_"+str(bounds[0])+"_"+str(bounds[1]))
                try:
                    if not idle_twice(tracker, bounds, min(args.poll_seconds, 3)):
                        continue
                    for sid in remaining:
                        guard = Mutex("Specimen_"+str(sid))
                        try:
                            prior = safe_load()["specimens"][str(sid)]
                            if prior["status"] in TERMINAL or any(pending_queues((sid, sid))):
                                continue
                            reason, reason_source = actual_reason(sid, prior, driver_report)
                            folder = PEER / rows[sid]["folder"]
                            result = final_recovery(folder, prior, reason)
                            from audit_peer_material_coverage_v3 import write_specimen_audit
                            audit_path, _ = write_specimen_audit(folder, campaign_result=result)
                            target = PEER / "parallel_results" / f"id{sid:03d}_{uuid.uuid4().hex}.json"
                            new_json(target, {"id": sid, "result": result, "owner": "completion_supervisor",
                                              "next_id": sid+1, "created_utc": utc(), "run": run,
                                              "reason_source": reason_source,
                                              "catalog_audit": str(audit_path.relative_to(PEER)),
                                              "catchup_attempted_once": True})
                            print(utc(), "QUEUED_FACTUAL_FINAL_RECOVERY", sid, result["status"], flush=True)
                        finally:
                            guard.close()
                finally:
                    phase_guard.close()
                time.sleep(args.poll_seconds)
        state = safe_load()
        while unfinished(state, (1, 416)) or any(pending_queues()) or not idle_twice(tracker, (1, 416), 3):
            time.sleep(args.poll_seconds)
            state = safe_load()
        report = {"created_utc": utc(), "run": run, "status": "all416_terminal_and_queues_acknowledged",
                  "counts": {status: sum(row["status"] == status for row in state["specimens"].values()) for status in TERMINAL},
                  "verification": audit_final(state, rows)}
        target = directory / ("campaign_complete_"+run+".json")
        new_json(target, report)
        print(utc(), "CAMPAIGN_COMPLETION_REPORT", str(target.relative_to(PEER)), report["verification"]["verification_passed"], flush=True)
    finally:
        tracker.close()
        mutex.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--log")
    parser.add_argument("--poll-seconds", type=float, default=10)
    parser.add_argument("--rect-controller", default="run_peer_unattended_controller_v6.py")
    parser.add_argument("--spiral-controller", default="run_peer_unattended_controller_v7.py")
    parser.add_argument("--spiral-builder", default="build_peer_models_v7")
    parser.add_argument("--catchup-driver", action="store_true")
    parser.add_argument("--start", type=int)
    parser.add_argument("--end", type=int)
    parser.add_argument("--controller")
    parser.add_argument("--builder")
    parser.add_argument("--driver-report")
    args = parser.parse_args()
    if Path(sys.executable).resolve() != RUNTIME:
        raise RuntimeError("Use the designated .agent/runtime312/python.exe -B")
    if not 1 <= args.poll_seconds <= 60:
        raise ValueError("Polling must remain between1 and60seconds")
    if args.inspect:
        tracker = Owners()
        try:
            pins, live = tracker.initial()
            print(json.dumps({"initial_pins": pins, "live_owned_processes": live}, indent=2))
        finally:
            tracker.close()
        return 0
    if args.catchup_driver:
        if (args.start, args.end) not in {(1, 253), (254, 416)}:
            raise ValueError("Catchup driver permits only the complete rectangular or spiral phase")
        if args.controller not in {"run_peer_unattended_controller_v6.py", "run_peer_unattended_controller_v7.py"} or args.builder not in {"build_peer_models_v6", "build_peer_models_v7"}:
            raise ValueError("Catchup requires reviewed controller/builder versions")
        if not args.driver_report:
            raise ValueError("Catchup must write its new actual exception/exit report")
        return catchup_driver(args)
    if not args.log:
        raise ValueError("Passive supervisor requires a new compact log path")
    log_path = Path(args.log).resolve()
    if not log_path.is_relative_to(PEER):
        raise ValueError("Supervisor log must remain under validation/peer")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("x", encoding="utf-8", buffering=1) as log, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        print(utc(), "PASSIVE_COMPLETION_SUPERVISOR_PID", os.getpid(), flush=True)
        watch(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
