"""Upgrade a precisely identified direct-worker batch without losing guards.

Only the pinned batch parent is suspended. Its one verified worker retains a
creation-time120s guard here. Unknown identities resume the original parent.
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
RUNTIME = (ROOT / ".agent" / "runtime312" / "python.exe").resolve()
OLD = (PEER / "run_rect_batch_a.py").resolve()
NEW = (PEER / "run_rect_batch_a_v2.py").resolve()
WORKER = (PEER / "run_peer_trial_compact_v3.py").resolve()
sys.path.insert(0, str(PEER))
from peer_owned_processes import Identity, K, snapshot
from upgrade_peer_queue_at_boundary import N, command_arguments, identity_details


def resolve_argument(value):
    path = Path(value)
    return (path if path.is_absolute() else ROOT / path).resolve()


def epoch(identity):
    return identity.created / 10000000 - 11644473600


def inspect_parent(parent, expected):
    if not parent.alive() or parent.created != expected or parent.image != RUNTIME:
        raise ValueError("Batch parent image/creation identity differs")
    args = command_arguments(parent)
    if len(args) != 3 or resolve_argument(args[0]) != RUNTIME or args[1] != "-B" or resolve_argument(args[2]) != OLD:
        raise ValueError("Expected run_rect_batch_a.py identity differs")
    children = [pid for pid, row in snapshot().items() if row["parent"] == parent.pid]
    if len(children) != 1:
        raise ValueError("Expected exactly one batch child; no suspension")
    return children[0]


def validate_worker(parent, child):
    if not child.alive() or child.image != RUNTIME or child.created <= parent.created:
        raise ValueError("Worker image/creation identity differs")
    rows = snapshot()
    if rows.get(child.pid, {}).get("parent") != parent.pid:
        raise ValueError("Captured worker ancestry differs")
    if any(row["parent"] == child.pid for row in rows.values()):
        raise ValueError("Unexpected worker descendant; do not freeze or terminate")
    args = command_arguments(child)
    if len(args) != 4 or resolve_argument(args[0]) != RUNTIME or args[1] != "-B" or resolve_argument(args[2]) != WORKER:
        raise ValueError("Expected compactV3 worker identity differs")
    model = resolve_argument(args[3])
    if not model.is_relative_to(PEER) or model.suffix != ".mf" or model.parent.name != "trials" or model.parent.parent.name != "model":
        raise ValueError("Worker model path leaves assigned PEER trial scope")
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
        folders = {int(row["id"]): (PEER / row["folder"]).resolve() for row in csv.DictReader(handle)}
    current = next((number for number in (16, 17) if model.parent.parent.parent == folders[number]), None)
    if current is None:
        raise ValueError("Current worker is outside the authorized IDs16/17 upgrade boundary")
    data = json.loads(model.read_text(encoding="utf-8"))
    pv = data.get("peer_validation", {})
    if int(pv.get("specimen_id", -1)) != current:
        raise ValueError("Trial specimen ID does not match its measured source folder")
    source = pv.get("source_hashes", {})
    for name in ("metadata.txt", "force_displacement.txt"):
        actual = hashlib.sha256((folders[current] / name).read_bytes()).hexdigest()
        if source.get(name) != actual:
            raise ValueError("Trial source hash is missing or differs")
    return current, model, hashlib.sha256(model.read_bytes()).hexdigest()


def new_json(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=int, default=13444)
    parser.add_argument("--expect-parent-created", type=int, required=True)
    parser.add_argument("--perform", action="store_true")
    args = parser.parse_args()
    parent = child = None
    suspend_handle = None
    frozen = False
    directory = PEER / "batch_upgrade_runs"
    directory.mkdir(exist_ok=True)
    token = uuid.uuid4().hex
    log_path = directory / ("upgrade_" + token + ".jsonl")
    with log_path.open("x", encoding="utf-8", buffering=1) as handle:
        def log(event, details=None):
            row = {"utc": datetime.now(timezone.utc).isoformat(), "event": event, "details": details}
            contents = json.dumps(row, ensure_ascii=False, allow_nan=False)
            handle.write(contents + "\n")
            handle.flush()
            print(contents, flush=True)
        try:
            parent = Identity(args.parent, terminate=True)
            child = Identity(inspect_parent(parent, args.expect_parent_created), terminate=True)
            current, model, model_hash = validate_worker(parent, child)
            deadline = epoch(child) + 120.0
            log("verified_read_only", {"parent": identity_details(parent), "worker": identity_details(child),
                "current_id": current, "model": str(model.relative_to(PEER)),
                "remaining_worker_seconds": max(0, deadline-time.time()), "log": str(log_path.relative_to(PEER))})
            if not args.perform:
                return 0
            if not NEW.is_file() or not (PEER / "tune_peer_models_v5.py").is_file():
                raise FileNotFoundError("Ready V5 replacement is required before suspension")
            # Verify the replacement imports and CLI without creating analyses.
            checked = subprocess.run([str(RUNTIME), "-B", str(NEW), "--help"], cwd=str(ROOT),
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
            if checked.returncode != 0:
                raise RuntimeError("Replacement import/CLI check failed; no suspension")
            if inspect_parent(parent, args.expect_parent_created) != child.pid:
                raise RuntimeError("Batch advanced to another worker; retry without suspension")
            validate_worker(parent, child)
            suspend_handle = K.OpenProcess(0x100000 | 0x1000 | 0x801, False, parent.pid)
            if not suspend_handle or not parent.alive():
                raise RuntimeError("Pinned batch cannot be suspended")
            # A fresh query pins the PID while the retained parent handle prevents reuse.
            fresh = Identity(parent.pid)
            try:
                if fresh.created != parent.created or fresh.image != parent.image:
                    raise RuntimeError("Parent PID identity changed before suspension")
            finally:
                fresh.close()
            if N.NtSuspendProcess(suspend_handle) != 0:
                raise RuntimeError("Parent suspension rejected")
            frozen = True
            children = [pid for pid, row in snapshot().items() if row["parent"] == parent.pid]
            if children != [child.pid]:
                raise RuntimeError("Suspension crossed a worker boundary; resume and retry")
            if hashlib.sha256(model.read_bytes()).hexdigest() != model_hash:
                raise RuntimeError("Captured model changed; resume original batch")
            log("suspended_only_verified_parent", {"parent_pid": parent.pid, "worker_pid": child.pid,
                "worker_deadline_utc": datetime.fromtimestamp(deadline, timezone.utc).isoformat()})
            timed_out = False
            while child.alive():
                rows = snapshot()
                if rows.get(child.pid, {}).get("parent") != parent.pid or any(row["parent"] == child.pid for row in rows.values()):
                    raise RuntimeError("Worker ancestry/descendants changed; resume without any process kill")
                remaining = deadline - time.time()
                if remaining <= 0:
                    if not K.TerminateProcess(child.handle, 124):
                        raise RuntimeError("Verified worker120s guard termination failed; resume original batch")
                    timed_out = True
                    K.WaitForSingleObject(child.handle, 5000)
                    log("worker_actual_120s_timeout", identity_details(child))
                    break
                K.WaitForSingleObject(child.handle, max(1, min(1000, int(remaining*1000))))
            if child.alive():
                raise RuntimeError("Worker exit unconfirmed; resume original batch")
            if any(row["parent"] in (child.pid, parent.pid) for row in snapshot().values()):
                raise RuntimeError("Frozen batch still has descendants; resume without unrelated cleanup")
            metrics_path = model.with_name(model.stem + "_compact_metrics.json")
            if timed_out and not metrics_path.exists():
                new_json(metrics_path, {"model": model.name, "complete": False, "coverage": None,
                    "curve_error": None, "energy_error": None, "elapsed_seconds": max(120.0, time.time()-epoch(child)),
                    "analysis_attempted": True, "output_mode": "curve_and_metrics_only",
                    "reason": "Actual verified worker exceeded its120-second limit during safe parent upgrade and was killed; no full curve scored",
                    "guard": Path(__file__).name, "worker_created_filetime": child.created})
            if metrics_path.exists():
                metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
                log("preserved_worker_metrics", {"model": model.name, "complete": bool(metrics.get("complete")),
                    "curve_error": metrics.get("curve_error"), "energy_error": metrics.get("energy_error")})
            elif not timed_out:
                # V5 can recover this unlogged, unrun model under the shared budget.
                log("worker_exited_without_metrics", {"model": model.name, "invented_metrics": False})
            if not parent.alive() or any(row["parent"] == parent.pid for row in snapshot().values()):
                raise RuntimeError("Parent is not verified alive and empty; skip replacement")
            if not K.TerminateProcess(parent.handle, 0):
                raise RuntimeError("Empty frozen parent termination failed")
            K.WaitForSingleObject(parent.handle, 5000)
            if parent.alive():
                raise RuntimeError("Empty parent exit unconfirmed")
            frozen = False
            log("terminated_empty_frozen_parent", identity_details(parent))
            launch_path = directory / ("upgrade_" + token + "_replacement.log")
            with launch_path.open("x", encoding="utf-8", buffering=1) as output:
                replacement = subprocess.Popen([str(RUNTIME), "-B", str(NEW), "--start-id", str(current), "--end-id", "30"],
                    cwd=str(ROOT), stdout=output, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            log("launched_replacement_v5", {"pid": replacement.pid, "current_id": current, "end_id": 30,
                "script": NEW.name, "launch_log": str(launch_path.relative_to(PEER)),
                "shared_budgets_preserved": True})
            return 0
        except Exception as exc:
            log("upgrade_skipped", {"reason": type(exc).__name__ + ": " + str(exc)})
            return 1
        finally:
            if frozen and parent and parent.alive() and suspend_handle:
                resumed = N.NtResumeProcess(suspend_handle)
                log("resumed_original_parent", {"pid": parent.pid, "nt_status": resumed})
            if suspend_handle:
                K.CloseHandle(suspend_handle)
            if child:
                child.close()
            if parent:
                parent.close()


if __name__ == "__main__":
    raise SystemExit(main())
