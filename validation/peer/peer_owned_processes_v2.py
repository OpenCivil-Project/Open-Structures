"""Add-only process helper refinement: include children spawned during shutdown."""
from __future__ import annotations
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from peer_owned_processes import Identity, Mutex, K, snapshot, wait_for_parent


def terminate_owned_tree(root, expected_runtime):
    if root.pid == os.getpid() or root.image != Path(expected_runtime).resolve():
        raise RuntimeError("Refusing an unowned/wrong-image process root")
    first = snapshot()
    if root.pid in first and first[root.pid]["parent"] != os.getpid():
        raise RuntimeError("Root process is not this coordinator's direct Popen child")
    known = {root.pid}
    notes = []
    # Capture descendants before stopping root, retaining identities and times.
    def discover(processes):
        while True:
            expanded = known | {pid for pid, item in processes.items() if item["parent"] in known}
            if expanded == known:
                return
            known.update(expanded)
    discover(first)
    captured = {}
    def capture(pid):
        if pid in captured or pid == root.pid:
            return
        try:
            identity = Identity(pid, terminate=True)
        except OSError as exc:
            notes.append({"pid": pid, "action": "exited_or_inaccessible", "reason": str(exc)})
            return
        if identity.created < root.created or identity.image != root.image:
            notes.append({"pid": pid, "action": "refused_identity_mismatch"})
            identity.close()
            return
        captured[pid] = identity
    try:
        for pid in known - {root.pid}:
            capture(pid)
        if root.alive():
            terminated = bool(K.TerminateProcess(root.handle, 124))
            notes.append({"pid": root.pid, "terminated": terminated})
            if not terminated and root.alive():
                raise OSError("Cannot terminate our controller root")
        K.WaitForSingleObject(root.handle, 5000)
        for _ in range(3):
            discover(snapshot())  # Covers the interval between first snapshot and root stop.
            for pid in known - {root.pid}:
                capture(pid)
            for pid, identity in list(captured.items()):
                if identity.alive():
                    notes.append({"pid": pid, "terminated": bool(K.TerminateProcess(identity.handle, 124)),
                                  "verified_creation": identity.created})
                    K.WaitForSingleObject(identity.handle, 1000)
        return notes
    finally:
        for identity in captured.values():
            identity.close()
