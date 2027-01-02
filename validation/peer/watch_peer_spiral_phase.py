"""Wait for all rectangle decisions, queue saved blockers, then run spiral V5.

The root progress monitor is the sole campaign/summary/handoff writer. This
watcher adds immutable queue/audit/provenance files and owns one phase mutex.
No source preflight, model analysis or spiral decision occurs before IDs1-253
are all kept/discarded in the authoritative campaign overlay.
"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
ROOT = PEER.parents[1]
RUNTIME = ROOT / ".agent" / "runtime312" / "python.exe"
sys.path.insert(0, str(PEER))
from peer_owned_processes import Mutex
from peer_campaign_status_v2 import load
import queue_peer_rectangular_preflight_blocks as gates_helper

CONTROLLER = PEER / "run_peer_unattended_controller_v5.py"
REQUIRED_MODULES = (
    "run_peer_unattended_controller_v5", "run_peer_specimen_unattended_v5",
    "tune_peer_models_v5", "build_peer_models_v4", "tune_peer_native_routes_v4",
    "audit_peer_material_coverage_v3",
)
TERMINAL = {"kept", "discarded"}


def utc():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def new_json(path, data):
    path = Path(path).resolve()
    if not path.is_relative_to(PEER):
        raise ValueError("Watcher output must remain under validation/peer")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def safe_load():
    for attempt in range(50):
        try:
            state = load()
            if not all(str(sid) in state["specimens"] for sid in range(1, 417)):
                raise ValueError("Authoritative overlay does not contain all416 specimen IDs")
            return state
        except (json.JSONDecodeError, FileNotFoundError):
            if attempt == 49:
                raise
            time.sleep(.1)


def rectangles_unfinished(state):
    return [sid for sid in range(1, 254) if state["specimens"][str(sid)]["status"] not in TERMINAL]


def saved_gates(record):
    if record.get("status") != "blocked" or record.get("analysis_performed") is not False or record.get("prepared_model"):
        return None
    gates = record.get("input_gate_results") or []
    ordinary = [gate for gate in gates if gate.get("route") == "ordinary_opensees_v3"
                and gate.get("status") in gates_helper.ALLOW_ORDINARY and gate.get("reason")]
    if len(ordinary) != 1:
        return None
    if ordinary[0]["status"] == "source_data_incomplete":
        return gates
    native = [gate for gate in gates if str(gate.get("route", "")).startswith("native_")
              and gate.get("status") not in {None, "preflight_passed"} and gate.get("reason")]
    # Polygon-only ordinary gates never establish an attempted native mapping.
    return gates if len(native) == 1 else None


def number(value):
    result = float(value or 0)
    if not math.isfinite(result) or result < 0:
        raise ValueError("Invalid shared prior budget evidence")
    return result


def queue_saved_blockers(batch):
    if rectangles_unfinished(safe_load()):
        raise RuntimeError("Rectangle phase became unfinished before spiral saved-gate handling")
    preparation_path = PEER / "PREPARED_MODELS_v3.json"
    preparation = read_json(preparation_path)
    if preparation.get("analysis_performed") is not False or len(preparation["results"]) != 416:
        raise ValueError("Saved preparation must cover416 no-analysis records")
    sources = read_json(PEER / "source_header_audit_all_416.json")
    source_rows = {int(row["id"]): row for row in sources["resources"]}
    report = {"batch": batch, "created_utc": utc(), "range": [254, 416],
              "analysis_performed": False, "queued": [], "skipped": [],
              "preparation_sha256": hashlib.sha256(preparation_path.read_bytes()).hexdigest()}
    from audit_peer_material_coverage_v3 import audit as audit_v3
    for record in preparation["results"]:
        sid = int(record["id"])
        if sid < 254 or record.get("status") != "blocked":
            continue
        state = safe_load()
        if state["specimens"][str(sid)]["status"] in TERMINAL:
            report["skipped"].append({"id": sid, "reason": "already terminal in authoritative overlay"})
            continue
        gates = saved_gates(record)
        if gates is None:
            report["skipped"].append({"id": sid, "reason": "saved preparation does not establish both-route/shared-source blocker; controller will assess actual geometry"})
            continue
        folder = PEER / record["folder"]
        if folder.parent != PEER:
            raise ValueError("Invalid saved specimen folder")
        preflight_path = folder / "model" / "PEER_PREFLIGHT_v3.json"
        saved = read_json(preflight_path)
        if any(saved.get(key) != record.get(key) for key in
               ("id", "folder", "status", "prepared_model", "analysis_performed", "input_gate_results")):
            raise ValueError("Saved aggregate/specimen preflight mismatch: ID" + str(sid))
        try:
            mutex = Mutex("Specimen_" + str(sid))
        except RuntimeError:
            report["skipped"].append({"id": sid, "reason": "specimen controller mutex is active"})
            continue
        try:
            why, count = gates_helper.evidence(folder, sid)
            if why:
                report["skipped"].append({"id": sid, "reason": why})
                continue
            hashes = gates_helper.source_hashes(folder)
            source = source_rows[sid]
            if hashes["force_displacement.txt"] != source["sha256"]:
                raise ValueError("Fetched source hash differs from immutable source audit: ID" + str(sid))
            reason = gates_helper.block_reason(gates)
            prior = state["specimens"][str(sid)]
            count = max(count, int(number(prior.get("trial_count", prior.get("trials")))))
            elapsed = number(prior.get("specimen_elapsed_seconds", prior.get("elapsed_seconds")))
            result = {"status": "discarded", "curve_error": None, "energy_error": None,
                      "best_model": None, "best_trial": None, "trial_count": count,
                      "elapsed_seconds": elapsed, "specimen_elapsed_seconds": elapsed,
                      "remaining_trial_budget": max(0, 25-count), "remaining_time_seconds": max(0, 1800-elapsed),
                      "reason": reason, "engine": "source_preflight", "route": "both_saved_v3_routes_blocked",
                      "analysis_performed": False, "source_hashes": hashes}
            audit = audit_v3(folder, preflight=False, campaign_result=result)
            if any(event["analysis_attempted"] for event in audit["trial_evidence"]):
                report["skipped"].append({"id": sid, "reason": "actual trial evidence appeared; controller must select results and account budgets"})
                continue
            result["trial_count"] = max(count, audit["total_trial_slots_including_unlogged_models"])
            result["elapsed_seconds"] = result["specimen_elapsed_seconds"] = max(elapsed, audit["recorded_elapsed_seconds"])
            result["remaining_trial_budget"] = max(0, 25-result["trial_count"])
            result["remaining_time_seconds"] = max(0, 1800-result["elapsed_seconds"])
            audit.update(shared_preflight={"status": "saved_both_route_or_shared_source_blocked", "reason": reason},
                         shared_saved_preflight_gates=gates, analysis_performed=False,
                         source_hashes=hashes, preflight_sha256=hashlib.sha256(preflight_path.read_bytes()).hexdigest(),
                         saved_gate_audit_supplement=Path(__file__).name, initial_pass_timeout_seconds=120)
            for materials in audit["materials"].values():
                for entry in materials.values():
                    entry.update(prior_status=entry["status"], prior_reason=entry["reason"],
                                 status="blocked_by_shared_preflight", reason=reason)
            audit.update(every_material_attempted_or_explicitly_blocked=True,
                         every_material_attempted_blocked_or_user_skipped=True,
                         initial_catalog_requirement_satisfied=True, all_runnable_materials_attempted=True)
            audit["notes"].append("V3 audit uses saved exact route/input gates without a new source preflight or analysis. Every untried law is blocked by the same prerequisite; no material attempt or curve/energy error is invented.")
            audit_path = PEER / "material_coverage_audits" / f"id{sid:03d}_spiral_saved_v3_{uuid.uuid4().hex}.json"
            new_json(audit_path, audit)
            if gates_helper.source_hashes(folder) != hashes:
                raise ValueError("Source changed while preparing saved-gate audit: ID" + str(sid))
            why, _ = gates_helper.evidence(folder, sid)
            if why or safe_load()["specimens"][str(sid)]["status"] in TERMINAL:
                report["skipped"].append({"id": sid, "reason": "final eligibility changed: " + str(why or "already terminal")})
                continue
            target = PEER / "parallel_results" / f"id{sid:03d}_{uuid.uuid4().hex}.json"
            new_json(target, {"id": sid, "result": result, "next_id": sid+1, "owner": "spiral_phase_watcher",
                              "created_utc": utc(), "batch": batch, "catalog_audit": str(audit_path.relative_to(PEER)),
                              "saved_preflight": str(preflight_path.relative_to(PEER)),
                              "preflight_sha256": audit["preflight_sha256"]})
            report["queued"].append({"id": sid, "result": str(target.relative_to(PEER)), "audit": str(audit_path.relative_to(PEER))})
            print(utc(), "QUEUED_SAVED_BLOCKER", sid, flush=True)
        finally:
            mutex.close()
    target = PEER / "preflight_block_queue_runs" / ("spiral_batch_" + batch + ".json")
    new_json(target, report)
    print(utc(), "SAVED_BLOCKERS", len(report["queued"]), "skipped", len(report["skipped"]), flush=True)
    return report


def pending_spiral_acknowledgments():
    missing = []
    acknowledgments = PEER / "parallel_acknowledgments"
    for path in (PEER / "parallel_results").glob("id*.json"):
        if (acknowledgments / (path.stem + ".json")).exists():
            continue
        try:
            data = read_json(path)
        except json.JSONDecodeError:
            continue
        if 254 <= int(data["id"]) <= 416:
            missing.append(path.name)
    return missing


def watch():
    mutex = Mutex("SpiralPhaseWatcher")
    batch = uuid.uuid4().hex
    try:
        new_json(PEER / "phase_watchers" / ("spiral_" + batch + ".json"),
                 {"pid": os.getpid(), "created_utc": utc(), "batch": batch,
                  "watcher": Path(__file__).name, "controller": CONTROLLER.name,
                  "required_rectangular_terminal_ids": [1, 253], "phase_range": [254, 416],
                  "parallel_specimens": 3, "monitor_expected_pid": 15664})
        previous = None
        heartbeat = 0.0
        while True:
            unfinished = rectangles_unfinished(safe_load())
            if not unfinished:
                break
            current = (len(unfinished), min(unfinished))
            if current != previous or time.monotonic()-heartbeat >= 300:
                print(utc(), "WAIT_RECTANGULAR_TERMINAL", current[0], "next", current[1], flush=True)
                previous, heartbeat = current, time.monotonic()
            time.sleep(30)
        print(utc(), "RECTANGULAR_PHASE_TERMINAL", flush=True)
        queue_saved_blockers(batch)
        while True:
            pending = pending_spiral_acknowledgments()
            missing = [module+".py" for module in REQUIRED_MODULES if not (PEER / (module+".py")).is_file()]
            unfinished = rectangles_unfinished(safe_load())
            if not pending and not missing and not unfinished:
                break
            print(utc(), "WAIT_REVIEWED_PHASE_READY", "queued_unacknowledged", len(pending),
                  "missing_files", missing, "rectangles_unfinished", len(unfinished), flush=True)
            time.sleep(30)
        # All files are new reviewed versions; never fall back to older logic.
        for module in REQUIRED_MODULES:
            path = PEER / (module+".py")
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        command = [str(RUNTIME), "-B", str(CONTROLLER), "--run", "--overlap-parent",
                   "--start", "254", "--end", "416", "--parallel", "3",
                   "--tuner-module", "tune_peer_models_v5", "--model-builder-module", "build_peer_models_v4",
                   "--native-router", "tune_peer_native_routes_v4"]
        process = subprocess.Popen(command, cwd=str(ROOT), stdout=sys.stdout, stderr=sys.stderr,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        new_json(PEER / "phase_watchers" / ("spiral_controller_" + batch + ".json"),
                 {"pid": process.pid, "watcher_pid": os.getpid(), "created_utc": utc(), "batch": batch,
                  "controller": CONTROLLER.name, "source_range": [254, 416], "parallel_specimens": 3,
                  "standard_tuner": "tune_peer_models_v5", "builder": "build_peer_models_v4", "native_router": "tune_peer_native_routes_v4"})
        print(utc(), "START_REVIEWED_SPIRAL_CONTROLLER", process.pid, flush=True)
        result = process.wait()
        print(utc(), "SPIRAL_CONTROLLER_EXIT", result, flush=True)
        return result
    finally:
        mutex.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", required=True)
    args = parser.parse_args()
    path = Path(args.log).resolve()
    if not path.is_relative_to(PEER):
        raise ValueError("Watcher log must remain under validation/peer")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n", buffering=1) as log, \
            contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        print(utc(), "SPIRAL_WATCHER_PID", os.getpid(), "NO_ANALYSIS_BEFORE_RECTANGLES_TERMINAL", flush=True)
        raise SystemExit(watch())
