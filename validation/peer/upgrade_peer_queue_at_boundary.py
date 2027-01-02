"""Reviewed-only queue upgrade at an idle boundary; default inspection is read-only.

Never suspends a specimen/analysis. --perform requires explicit creation-time
pins from inspection and a ready replacement. Only the verified old coordinator
is frozen; specimen33 keeps its own120s and25/1800 guards. If uncertain, resume
old coordinator and skip. No WMI, no existing-file edits and no state publishing.
"""
from __future__ import annotations
import argparse
import ctypes
from ctypes import wintypes as W
from datetime import datetime, timezone
import json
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
REPLACEMENT = PEER / "run_peer_unattended_controller_v4.py"
sys.path.insert(0, str(PEER))
from peer_owned_processes import Identity, K, snapshot
from peer_campaign_status_v2 import load

N = ctypes.WinDLL("ntdll", use_last_error=True)
N.NtQueryInformationProcess.argtypes = [W.HANDLE, W.ULONG, ctypes.c_void_p, W.ULONG, ctypes.POINTER(W.ULONG)]
N.NtQueryInformationProcess.restype = ctypes.c_long
N.NtSuspendProcess.argtypes = [W.HANDLE]
N.NtSuspendProcess.restype = ctypes.c_long
N.NtResumeProcess.argtypes = [W.HANDLE]
N.NtResumeProcess.restype = ctypes.c_long
S = ctypes.WinDLL("shell32", use_last_error=True)
S.CommandLineToArgvW.argtypes = [W.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
S.CommandLineToArgvW.restype = ctypes.POINTER(W.LPWSTR)
K.LocalFree.argtypes = [ctypes.c_void_p]
K.LocalFree.restype = ctypes.c_void_p


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", W.USHORT), ("MaximumLength", W.USHORT), ("Buffer", ctypes.c_void_p)]


def command_arguments(identity):
    size = W.ULONG()
    N.NtQueryInformationProcess(identity.handle, 60, None, 0, ctypes.byref(size))
    if not ctypes.sizeof(UNICODE_STRING) < size.value < 1048576:
        raise RuntimeError("Command-line identity query is unavailable; do not suspend")
    buffer = ctypes.create_string_buffer(size.value)
    if N.NtQueryInformationProcess(identity.handle, 60, buffer, size.value, ctypes.byref(size)) != 0:
        raise RuntimeError("Command-line identity query was rejected; do not suspend")
    text = UNICODE_STRING.from_buffer(buffer)
    arguments_count = ctypes.c_int()
    arguments = S.CommandLineToArgvW(ctypes.wstring_at(text.Buffer, text.Length//2), ctypes.byref(arguments_count))
    if not arguments:
        raise RuntimeError("Cannot parse process identity")
    try:
        return [arguments[i] for i in range(arguments_count.value)]
    finally:
        K.LocalFree(arguments)


def option(arguments, name):
    if name not in arguments:
        raise ValueError("Expected task argument is missing: " + name)
    return arguments[arguments.index(name)+1]


def validate(coordinator, child):
    if coordinator.image != RUNTIME.resolve() or child.image != RUNTIME.resolve():
        raise ValueError("Process image differs from authorized runtime")
    ca, sa = command_arguments(coordinator), command_arguments(child)
    if len(ca) < 3 or Path(ca[2]).name != "run_peer_unattended_controller_v3.py":
        raise ValueError("Coordinator script identity differs")
    if option(ca, "--start") != "31" or option(ca, "--end") != "253" or option(ca, "--parallel") != "1":
        raise ValueError("Coordinator range/parallel identity differs")
    if "--overlap-parent" not in ca or option(ca, "--exclude-ids") != "40":
        raise ValueError("Coordinator allocation identity differs")
    if len(sa) < 3 or Path(sa[2]).name != "run_peer_specimen_unattended_v3.py" or option(sa, "--id") != "33":
        raise ValueError("Expected specimen33 script identity differs")
    if snapshot().get(child.pid, {}).get("parent") != coordinator.pid or child.created <= coordinator.created:
        raise ValueError("Specimen is not the captured coordinator child")
    target = Path(option(sa, "--output")).resolve()
    token = option(sa, "--run-token")
    if target.parent != PEER / "parallel_results" or target.name != "id033_" + token + ".json":
        raise ValueError("Child queue-result identity differs")
    if len(token) != 32 or any(letter not in "0123456789abcdef" for letter in token):
        raise ValueError("Unexpected queue token")
    return target, token


def descendant_ids(parent, known=None):
    known = set(known or {parent})
    rows = snapshot()
    while True:
        expanded = known | {pid for pid, row in rows.items() if row["parent"] in known}
        if expanded == known:
            return known - {parent}
        known = expanded


def identity_details(identity):
    return {"pid": identity.pid, "created_filetime": identity.created, "image": str(identity.image)}


def prior_seconds(child):
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
        import csv
        folder = next(PEER / row["folder"] for row in csv.DictReader(handle) if int(row["id"]) == 33)
    created = child.created/10000000 - 11644473600
    elapsed = 0.0
    for path in (folder / "model" / "trials").glob("*_metrics.json"):
        if path.stat().st_mtime <= created:
            elapsed += float(json.loads(path.read_text(encoding="utf-8")).get("elapsed_seconds") or 0)
    return created, elapsed


def guard_cleanup(child, coordinator, known, log):
    # Explicit captured-child guard, not the generic direct-Popen helper.
    if snapshot().get(child.pid, {}).get("parent") != coordinator.pid:
        if child.alive():
            raise RuntimeError("Captured child ancestry changed; guard cleanup rejected")
    identities = []
    allowed_console = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32" / "conhost.exe"
    try:
        for pid in descendant_ids(child.pid, known | {child.pid}):
            try:
                identity = Identity(pid, terminate=True)
            except OSError:
                continue
            if identity.created < child.created or identity.image not in (child.image, allowed_console.resolve()):
                identity.close()
                raise RuntimeError("Unexpected descendant identity; no unverified cleanup")
            identities.append(identity)
        if child.alive() and not K.TerminateProcess(child.handle, 124):
            raise RuntimeError("Captured child guard could not terminate its controller")
        for identity in identities:
            if identity.alive():
                if not K.TerminateProcess(identity.handle, 124):
                    raise RuntimeError("Verified descendant guard termination failed")
                log("guard_terminated", identity_details(identity))
        K.WaitForSingleObject(child.handle, 5000)
    finally:
        for identity in identities:
            identity.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coordinator", type=int, default=16112)
    parser.add_argument("--child", type=int, default=12420)
    parser.add_argument("--perform", action="store_true")
    parser.add_argument("--expect-coordinator-created", type=int)
    parser.add_argument("--expect-child-created", type=int)
    args = parser.parse_args()
    coordinator = child = None
    suspend_handle, frozen = None, False
    log_handle = None
    def log(event, details=None):
        row = {"utc": datetime.now(timezone.utc).isoformat(), "event": event, "details": details}
        text = json.dumps(row, ensure_ascii=False, allow_nan=False)
        print(text, flush=True)
        if log_handle:
            log_handle.write(text+"\n")
            log_handle.flush()
    try:
        coordinator = Identity(args.coordinator, terminate=True)
        child = Identity(args.child, terminate=True)
        target, token = validate(coordinator, child)
        created, prior = prior_seconds(child)
        deadline = created + max(60.0, 1800-prior+60.0)
        log("validated_read_only", {"coordinator": identity_details(coordinator), "child": identity_details(child),
            "result": str(target.relative_to(PEER)), "remaining_guard_seconds": max(0.0, deadline-time.time()),
            "replacement_exists": REPLACEMENT.exists(), "suspension_performed": False})
        if not args.perform:
            return
        if args.expect_coordinator_created != coordinator.created or args.expect_child_created != child.created:
            raise ValueError("Creation-time pins are required and must match; no suspension")
        if not REPLACEMENT.is_file():
            raise FileNotFoundError("Reviewed replacement controller is not ready; no suspension")
        run = uuid.uuid4().hex
        directory = PEER / "queue_upgrade_runs"
        directory.mkdir(exist_ok=True)
        log_handle = (directory / ("upgrade_"+run+"_log.txt")).open("x", encoding="utf-8", buffering=1)
        suspend_handle = K.OpenProcess(0x100000 | 0x1000 | 0x801, False, coordinator.pid)
        if not suspend_handle:
            raise RuntimeError("Suspend permission unavailable; no suspension")
        validate(coordinator, child)
        known = descendant_ids(child.pid) | {child.pid}
        if N.NtSuspendProcess(suspend_handle) != 0:
            raise RuntimeError("Coordinator suspension rejected")
        frozen = True
        direct_python = {pid for pid, row in snapshot().items()
                         if row["parent"] == coordinator.pid and row["exe"].lower() == "python.exe"}
        if direct_python - {child.pid}:
            raise RuntimeError("Coordinator crossed into another specimen; resume and skip")
        log("coordinator_frozen_only", identity_details(coordinator))
        while child.alive() or descendant_ids(child.pid, known):
            known |= descendant_ids(child.pid, known)
            if time.time() >= deadline:
                guard_cleanup(child, coordinator, known, log)
                raise RuntimeError("Captured child guard expired; resume original coordinator for result recovery, skip upgrade")
            K.WaitForSingleObject(child.handle, 10000) if child.alive() else time.sleep(1)
        for attempt in range(30):
            try:
                queued = json.loads(target.read_text(encoding="utf-8"))
                if queued["id"] != 33 or queued["run_token"] != token or not isinstance(queued["result"], dict):
                    raise ValueError("Queued specimen-result identity differs")
                if load()["specimens"]["33"]["status"] in {"kept", "discarded"}:
                    break
            except (FileNotFoundError, json.JSONDecodeError):
                pass
            time.sleep(1)
        else:
            raise RuntimeError("Final33 result/terminal overlay not established; resume and skip upgrade")
        if any(row["parent"] == coordinator.pid for row in snapshot().values()):
            raise RuntimeError("Frozen coordinator still has descendants; resume and skip")
        if not K.TerminateProcess(coordinator.handle, 0):
            raise RuntimeError("Empty frozen coordinator termination failed")
        K.WaitForSingleObject(coordinator.handle, 5000)
        if coordinator.alive():
            raise RuntimeError("Old coordinator termination unconfirmed")
        frozen = False
        log("terminated_empty_coordinator", identity_details(coordinator))
        command = [str(RUNTIME), "-B", str(REPLACEMENT), "--start", "31", "--end", "253",
                   "--parallel", "2", "--overlap-parent", "--exclude-ids", "40"]
        launch_log = (directory / ("upgrade_"+run+"_replacement_log.txt")).open("x", encoding="utf-8", buffering=1)
        process = subprocess.Popen(command, cwd=str(ROOT), stdout=launch_log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        launch_log.close()
        log("launched_replacement", {"pid": process.pid, "script": REPLACEMENT.name, "parallel": 2})
    except Exception as exc:
        log("skipped_upgrade", {"reason": type(exc).__name__ + ": " + str(exc)})
    finally:
        if frozen and coordinator and coordinator.alive() and suspend_handle:
            status = N.NtResumeProcess(suspend_handle)
            log("resumed_original_coordinator", {"status": status})
        if suspend_handle:
            K.CloseHandle(suspend_handle)
        if child:
            child.close()
        if coordinator:
            coordinator.close()
        if log_handle:
            log_handle.close()


if __name__ == "__main__":
    main()
