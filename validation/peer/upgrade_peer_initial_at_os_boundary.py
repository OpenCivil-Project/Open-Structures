"""Verified initial1-14 parent upgrade; preserve and log its current OS outcome.

Only parent12204 is suspended. Its captured OpenSees worker continues under the
existing external guard and this helper's120s guard. New queue resumes actual
MF/metric/CSV evidence with cumulative time, without a budget reset.
"""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
ROOT = PEER.parents[1]
RUNTIME = ROOT / ".agent" / "runtime312" / "python.exe"
REPLACEMENT = PEER / "run_peer_unattended_controller_v5.py"
sys.path.insert(0, str(PEER))
import upgrade_peer_queue_at_boundary_v2 as owned
from upgrade_peer_queue_at_boundary import N, command_arguments, option
from peer_owned_processes import Identity, K, snapshot


def inspect(parent):
    if parent.image != RUNTIME.resolve():
        raise ValueError("Initial parent is not the authorized Python image")
    arguments = command_arguments(parent)
    if Path(arguments[2]).name != "run_peer_campaign_v3.py" or option(arguments, "--start") != "1" or option(arguments, "--end") != "14":
        raise ValueError("Initial parent script/range differs")
    workers = []
    for pid, row in snapshot().items():
        if row["parent"] != parent.pid or row["exe"].lower() != "python.exe":
            continue
        child = Identity(pid, terminate=True)
        try:
            args = command_arguments(child)
            if child.image != parent.image or child.created <= parent.created:
                raise ValueError("Unexpected child image/creation")
            if Path(args[2]).name not in {"run_peer_trial_compact_v2.py", "run_peer_trial_compact_v3.py"}:
                raise ValueError("Initial child is not a known compact OpenSees worker")
            model = Path(args[-1]).resolve()
            if not model.is_relative_to(PEER) or model.parent.name != "trials" or model.parent.parent.name != "model":
                raise ValueError("Initial worker model path is outside the authorized trial tree")
            data = json.loads(model.read_text(encoding="utf-8"))
            sid = int(data["peer_validation"]["specimen_id"])
            if not 4 <= sid <= 14:
                raise ValueError("Current initial specimen is outside the pending4-14 range")
            workers.append((child, model, data, sid))
        except BaseException:
            child.close()
            raise
    if len(workers) != 1:
        for child, *_ in workers:
            child.close()
        raise ValueError("No single verified live OpenSees child; skip boundary upgrade")
    return workers[0]


def new_json(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=int, default=12204)
    parser.add_argument("--expect-parent-created", type=int, default=134385623587268143)
    parser.add_argument("--perform", action="store_true")
    args = parser.parse_args()
    parent = child = None
    extra, frozen, log_handle = None, False, None
    def log(event, details):
        text = json.dumps({"utc": datetime.now(timezone.utc).isoformat(), "event": event, "details": details},
                          ensure_ascii=False, allow_nan=False)
        print(text, flush=True)
        if log_handle:
            log_handle.write(text+"\n")
            log_handle.flush()
    try:
        parent = Identity(args.parent, terminate=True)
        if parent.created != args.expect_parent_created:
            raise ValueError("Initial parent creation pin differs")
        child, model, data, sid = inspect(parent)
        target = model.with_name(model.stem+"_compact_metrics.json")
        source_folder = model.parent.parent.parent
        hashes = {name: hashlib.sha256((source_folder/name).read_bytes()).hexdigest()
                  for name in ("metadata.txt", "force_displacement.txt")}
        csv_path = model.parent / "trials_log.csv"
        rows = []
        if csv_path.exists():
            with csv_path.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
        prior = max((float(row.get("cumulative_specimen_seconds") or 0) for row in rows), default=0.0)
        anchor = csv_path.stat().st_mtime if csv_path.exists() else child.created/10000000-11644473600
        deadline = child.created/10000000-11644473600 + 120
        log("validated_initial_boundary", {"parent_pid": parent.pid, "parent_created": parent.created,
            "child_pid": child.pid, "child_created": child.created, "id": sid, "trial": model.name,
            "guard_remaining_seconds": max(0.0, deadline-time.time()), "suspension_performed": False})
        if not args.perform:
            return
        for filename in ("run_peer_specimen_unattended_v5.py", "run_peer_unattended_controller_v5.py",
                         "tune_peer_models_v5.py", "build_peer_models_v4.py", "tune_peer_native_routes_v4.py"):
            if not (PEER/filename).is_file():
                raise FileNotFoundError("Reviewed future module not ready: "+filename)
        token = uuid.uuid4().hex
        directory = PEER / "queue_upgrade_runs"
        directory.mkdir(exist_ok=True)
        log_handle = (directory/("initial_upgrade_"+token+"_log.txt")).open("x", encoding="utf-8", buffering=1)
        extra = K.OpenProcess(0x100000 | 0x1000 | 0x801, False, parent.pid)
        if not extra:
            raise RuntimeError("Parent suspend permission unavailable")
        known = owned.descendants(child.pid) | {child.pid}
        if N.NtSuspendProcess(extra) != 0:
            raise RuntimeError("Initial parent suspension rejected")
        frozen = True
        current = {pid for pid, row in snapshot().items() if row["parent"] == parent.pid and row["exe"].lower() == "python.exe"}
        if current - {child.pid}:
            raise RuntimeError("Parent crossed into another trial; resume and skip")
        log("frozen_initial_parent_only", {"pid": parent.pid, "child_continues": child.pid})
        guarded = False
        while child.alive() or owned.descendants(child.pid, known):
            known |= owned.descendants(child.pid, known)
            if time.time() >= deadline:
                owned.guard_cleanup(child, parent, known, log)
                guarded = True
                if not target.exists():
                    new_json(target, {"model": model.name, "complete": False, "curve_error": None,
                        "energy_error": None, "elapsed_seconds": time.time()-(child.created/10000000-11644473600),
                        "reason": "Verified OpenSees worker exceeded120 seconds during initial queue handoff and was killed; no full curve scored",
                        "output_mode": "curve_and_metrics_only"})
                break
            K.WaitForSingleObject(child.handle, 1000) if child.alive() else time.sleep(.1)
        if child.alive() or owned.descendants(child.pid, known):
            raise RuntimeError("Initial worker tree is not empty; resume and skip")
        metric = json.loads(target.read_text(encoding="utf-8"))
        if metric.get("model") != model.name:
            raise ValueError("Captured worker metric identity differs")
        from tune_peer_models_v3 import FIELDS, make_log_row, append_trial_log
        latest = []
        if csv_path.exists():
            with csv_path.open(encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                if reader.fieldnames != FIELDS:
                    raise ValueError("Existing campaign trial-log schema differs")
                latest = list(reader)
        cumulative = max(prior + max(0.0, time.time()-anchor),
                         max((float(row.get("cumulative_specimen_seconds") or 0) for row in latest), default=0.0))
        if model.name not in {row["trial"] for row in latest}:
            append_trial_log(csv_path, make_log_row(model, data, metric, cumulative, hashes))
        if any(hashlib.sha256((source_folder/name).read_bytes()).hexdigest()!=value for name, value in hashes.items()):
            raise RuntimeError("Source integrity changed; resume and skip")
        if any(row["parent"] == parent.pid for row in snapshot().values()):
            raise RuntimeError("Initial parent still has child processes; resume and skip")
        if not K.TerminateProcess(parent.handle, 0):
            raise RuntimeError("Empty initial parent termination failed")
        K.WaitForSingleObject(parent.handle, 5000)
        if parent.alive():
            raise RuntimeError("Initial parent termination unconfirmed")
        frozen = False
        log("terminated_empty_initial_parent", {"pid": parent.pid, "preserved_trial": model.name,
            "preserved_cumulative_seconds": cumulative, "child_120_guard_used": guarded})
        launch_log = (directory/("initial_upgrade_"+token+"_replacement_log.txt")).open("x", encoding="utf-8", buffering=1)
        command = [str(RUNTIME), "-B", str(REPLACEMENT), "--start", "1", "--end", "14", "--parallel", "1",
                   "--wait-parent", str(parent.pid), "--tuner-module", "tune_peer_models_v5",
                   "--model-builder-module", "build_peer_models_v4", "--native-router", "tune_peer_native_routes_v4"]
        process = subprocess.Popen(command, cwd=str(ROOT), stdout=launch_log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        launch_log.close()
        log("launched_initial_replacement", {"pid": process.pid, "id": sid, "script": REPLACEMENT.name})
    except Exception as exc:
        log("skipped_initial_upgrade", {"reason": type(exc).__name__+": "+str(exc)})
    finally:
        if frozen and parent and parent.alive() and extra:
            log("resumed_initial_parent", {"status": N.NtResumeProcess(extra)})
        if extra:
            K.CloseHandle(extra)
        if child:
            child.close()
        if parent:
            parent.close()
        for identity in owned.claimed.values():
            identity.close()
        if owned.parent_identity:
            owned.parent_identity.close()
        if log_handle:
            log_handle.close()


if __name__ == "__main__":
    main()
