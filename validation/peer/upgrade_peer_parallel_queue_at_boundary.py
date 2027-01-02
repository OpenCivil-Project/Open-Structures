"""Replace a pinned rectangular queue only after all captured specimens finish.

Inspection is read-only. --perform freezes ONLY the verified coordinator;
every specimen keeps its own120s/25/1800s guards. Retained process handles,
creation pins, source hashes, output tokens and terminal overlay are checked.
Any uncertainty resumes the old queue. No WMI or state/summary writes.
"""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
import upgrade_peer_queue_at_boundary as shared
from peer_owned_processes import Identity, K, snapshot

PEER, ROOT, RUNTIME = shared.PEER, shared.ROOT, shared.RUNTIME
REPLACEMENT = PEER / "run_peer_unattended_controller_v6.py"


def details(identity):
    return shared.identity_details(identity)


def source_hashes(folder):
    return {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
            for name in ("metadata.txt", "force_displacement.txt")}


def safe_load():
    for attempt in range(50):
        try:
            return shared.load()
        except (FileNotFoundError, json.JSONDecodeError):
            if attempt == 49:
                raise
            time.sleep(.1)


def validate_coordinator(identity):
    if not identity.alive() or identity.image != RUNTIME.resolve():
        raise ValueError("Coordinator is exited or uses a different runtime")
    args = shared.command_arguments(identity)
    if len(args) < 3 or Path(args[2]).resolve() != PEER / "run_peer_unattended_controller_v4.py":
        raise ValueError("Coordinator script is not the allocated V4 queue")
    expected = {"--start": "31", "--end": "253", "--parallel": "2", "--exclude-ids": "40"}
    if any(shared.option(args, name) != value for name, value in expected.items()) or "--overlap-parent" not in args:
        raise ValueError("Coordinator allocation/range/parallel identity differs")


def saved_prior(folder, created_epoch):
    trials = folder / "model" / "trials"
    total, cumulative = 0.0, 0.0
    metrics_before = set()
    for path in trials.glob("*_metrics.json"):
        if path.name.endswith("_controller_recovery_metrics.json") or path.stat().st_mtime > created_epoch:
            continue
        metric = json.loads(path.read_text(encoding="utf-8"))
        total += float(metric.get("elapsed_seconds") or 0)
        stem = path.name.removesuffix("_compact_metrics.json").removesuffix("_metrics.json")
        metrics_before.add(stem + ".mf")
    log = trials / "trials_log.csv"
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                model = trials / row.get("trial", "")
                if row.get("trial") in metrics_before or (model.is_file() and model.stat().st_mtime <= created_epoch):
                    cumulative = max(cumulative, float(row.get("cumulative_specimen_seconds") or 0))
    return max(total, cumulative)


class TrackedChild:
    def __init__(self, identity, coordinator, folders):
        self.identity, self.claimed = identity, {}
        args = shared.command_arguments(identity)
        if not identity.alive() or identity.image != RUNTIME.resolve() or len(args) < 3 or Path(args[2]).resolve() != PEER / "run_peer_specimen_unattended_v4.py":
            raise ValueError("Unverified specimen process script/runtime")
        self.sid = int(shared.option(args, "--id"))
        if not 31 <= self.sid <= 253 or self.sid == 40:
            raise ValueError("Specimen is outside the allocated rectangular range")
        if snapshot().get(identity.pid, {}).get("parent") != coordinator.pid or identity.created <= coordinator.created:
            raise ValueError("Specimen is not a direct child of the pinned queue")
        self.target = Path(shared.option(args, "--output")).resolve()
        self.token = shared.option(args, "--run-token")
        if len(self.token) != 32 or any(c not in "0123456789abcdef" for c in self.token):
            raise ValueError("Specimen output token is invalid")
        if self.target.parent != PEER / "parallel_results" or self.target.name != f"id{self.sid:03d}_{self.token}.json":
            raise ValueError("Specimen output path/token differs")
        self.folder = folders[self.sid]
        self.hashes = source_hashes(self.folder)
        created = identity.created / 10000000 - 11644473600
        self.prior = saved_prior(self.folder, created)
        self.deadline = created + max(60.0, 1800-self.prior+60.0)

    def live_descendants(self):
        rows = snapshot()
        known = {self.identity.pid: self.identity, **self.claimed}
        for pid, pin in known.items():
            if pid not in rows:
                continue
            try:
                current = Identity(pid)
            except OSError:
                if pin.alive():
                    raise RuntimeError("Live tracked process identity cannot be verified")
                continue
            try:
                if current.created != pin.created or current.image != pin.image:
                    raise RuntimeError("Tracked PID was reused; resume queue and skip")
            finally:
                current.close()
        console = (Path(os.environ.get("WINDIR", "C:/Windows")) / "System32" / "conhost.exe").resolve()
        changed = True
        while changed:
            changed = False
            parents = {self.identity.pid} | set(self.claimed)
            for pid, row in rows.items():
                if pid in parents or row["parent"] not in parents:
                    continue
                try:
                    identity = Identity(pid, terminate=True)
                except OSError:
                    continue
                if identity.created < self.identity.created or identity.image not in (RUNTIME.resolve(), console):
                    identity.close()
                    raise RuntimeError("Unknown owned-descendant image; resume and skip")
                self.claimed[pid] = identity
                changed = True
        return [identity for identity in self.claimed.values() if identity.alive()]

    def guard_cleanup(self, coordinator, log):
        if self.identity.alive() and snapshot().get(self.identity.pid, {}).get("parent") != coordinator.pid:
            raise RuntimeError("Guard root ancestry differs; no cleanup")
        descendants = self.live_descendants()
        if self.identity.alive() and not K.TerminateProcess(self.identity.handle, 124):
            raise RuntimeError("Captured specimen budget guard failed")
        for _ in range(3):
            descendants += self.live_descendants()
            for identity in descendants:
                if identity.alive():
                    if not K.TerminateProcess(identity.handle, 124):
                        raise RuntimeError("Verified owned-descendant budget guard failed")
                    log("guard_terminated", details(identity))
            K.WaitForSingleObject(self.identity.handle, 1000)

    def completed(self, state):
        if source_hashes(self.folder) != self.hashes:
            raise RuntimeError("Measured source hash changed; skip replacement")
        try:
            queued = json.loads(self.target.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return False
        if queued.get("id") != self.sid or queued.get("run_token") != self.token or not isinstance(queued.get("result"), dict):
            raise ValueError("Captured specimen final result identity differs")
        return state["specimens"][str(self.sid)]["status"] in {"kept", "discarded"}

    def close(self):
        for identity in self.claimed.values():
            identity.close()
        self.identity.close()


def direct_python(coordinator):
    return {pid for pid, row in snapshot().items()
            if row["parent"] == coordinator.pid and row["exe"].lower() == "python.exe"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coordinator", type=int, default=12236)
    parser.add_argument("--perform", action="store_true")
    parser.add_argument("--expect-coordinator-created", type=int)
    parser.add_argument("--expect-children", help="Exact comma-separated pid:FILETIME pins from inspection")
    args = parser.parse_args()
    coordinator, children, frozen, suspend_handle, log_handle = None, [], False, None, None
    def log(event, value=None):
        line = json.dumps({"utc": datetime.now(timezone.utc).isoformat(), "event": event, "details": value}, allow_nan=False)
        print(line, flush=True)
        if log_handle:
            log_handle.write(line+"\n")
            log_handle.flush()
    try:
        coordinator = Identity(args.coordinator, terminate=True)
        validate_coordinator(coordinator)
        with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
            folders = {int(row["id"]): PEER / row["folder"] for row in csv.DictReader(handle)}
        for pid in direct_python(coordinator):
            identity = Identity(pid, terminate=True)
            try:
                child = TrackedChild(identity, coordinator, folders)
            except BaseException:
                identity.close()
                raise
            children.append(child)
        if not 1 <= len(children) <= 2 or len({child.sid for child in children}) != len(children):
            raise ValueError("Allocated queue needs one or two unique verified active specimens")
        for child in children:
            child.live_descendants()
        pins = {child.identity.pid: child.identity.created for child in children}
        log("validated_read_only", {"coordinator": details(coordinator), "children": [
            {**details(child.identity), "id": child.sid, "token": child.token,
             "prior_seconds": child.prior, "remaining_guard_seconds": max(0.0, child.deadline-time.time())}
            for child in children], "replacement_exists": REPLACEMENT.is_file(), "suspension_performed": False})
        if not args.perform:
            return
        expected = {int(pid): int(created) for pid, created in (pair.split(":") for pair in (args.expect_children or "").split(",") if pair)}
        if args.expect_coordinator_created != coordinator.created or expected != pins:
            raise ValueError("Exact current coordinator and complete-child pins are required; no suspension")
        required = (REPLACEMENT, PEER / "run_peer_specimen_unattended_v6.py", PEER / "tune_peer_models_v6.py", PEER / "build_peer_models_v6.py", PEER / "tune_peer_native_routes_v4.py")
        if not all(path.is_file() for path in required):
            raise FileNotFoundError("Reviewed replacement modules are not all ready")
        run = uuid.uuid4().hex
        directory = PEER / "queue_upgrade_runs"
        directory.mkdir(exist_ok=True)
        log_handle = (directory / ("parallel_upgrade_"+run+"_log.txt")).open("x", encoding="utf-8", buffering=1)
        suspend_handle = K.OpenProcess(0x100000 | 0x1000 | 0x801, False, coordinator.pid)
        if not suspend_handle:
            raise RuntimeError("Coordinator-only suspension permission is unavailable")
        validate_coordinator(coordinator)
        if direct_python(coordinator) != set(pins):
            raise RuntimeError("Queue crossed a specimen boundary; no suspension")
        if shared.N.NtSuspendProcess(suspend_handle) != 0:
            raise RuntimeError("Coordinator suspension was rejected")
        frozen = True
        if direct_python(coordinator) - set(pins):
            raise RuntimeError("Queue crossed during suspension; resume and skip")
        log("frozen_coordinator_only", {"coordinator": details(coordinator), "captured_ids": [child.sid for child in children]})
        while True:
            active = [child for child in children if child.identity.alive() or child.live_descendants()]
            if not active:
                break
            for child in active:
                if time.time() >= child.deadline:
                    child.guard_cleanup(coordinator, log)
                    raise RuntimeError("Captured specimen exceeded its remaining30-minute guard; resume original queue for recovery")
            time.sleep(5)
        for attempt in range(60):
            state = safe_load()
            if all(child.completed(state) for child in children):
                break
            time.sleep(1)
        else:
            raise RuntimeError("All captured final queues and terminal overlay were not established; resume and skip")
        if direct_python(coordinator) - set(pins):
            raise RuntimeError("Frozen queue has an unexpected new child")
        for pid, row in snapshot().items():
            if row["parent"] != coordinator.pid:
                continue
            try:
                identity = Identity(pid)
            except OSError:
                continue
            try:
                if identity.alive():
                    raise RuntimeError("Frozen queue still has a live direct process; resume and skip")
            finally:
                identity.close()
        validate_coordinator(coordinator)
        if not K.TerminateProcess(coordinator.handle, 0):
            raise RuntimeError("Empty verified coordinator termination failed")
        K.WaitForSingleObject(coordinator.handle, 5000)
        if coordinator.alive():
            raise RuntimeError("Empty coordinator exit was not confirmed")
        frozen = False
        log("terminated_empty_coordinator", details(coordinator))
        command = [str(RUNTIME), "-B", str(REPLACEMENT), "--start", "31", "--end", "253", "--parallel", "3",
                   "--overlap-parent", "--exclude-ids", "40", "--tuner-module", "tune_peer_models_v6",
                   "--model-builder-module", "build_peer_models_v6", "--native-router", "tune_peer_native_routes_v4"]
        launch_log = (directory / ("parallel_upgrade_"+run+"_replacement_log.txt")).open("x", encoding="utf-8", buffering=1)
        try:
            process = subprocess.Popen(command, cwd=str(ROOT), stdout=launch_log, stderr=subprocess.STDOUT,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            launch_log.close()
        new_identity = Identity(process.pid)
        try:
            log("launched_replacement", {**details(new_identity), "script": REPLACEMENT.name, "parallel": 3,
                                         "completed_before_replacement": [child.sid for child in children]})
        finally:
            new_identity.close()
    except Exception as exc:
        log("skipped_upgrade", {"reason": type(exc).__name__+": "+str(exc)})
    finally:
        if frozen and coordinator and coordinator.alive() and suspend_handle:
            log("resumed_original_coordinator", {"status": shared.N.NtResumeProcess(suspend_handle)})
        if suspend_handle:
            K.CloseHandle(suspend_handle)
        for child in children:
            child.close()
        if coordinator:
            coordinator.close()
        if log_handle:
            log_handle.close()


if __name__ == "__main__":
    main()
