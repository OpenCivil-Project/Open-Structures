"""Boundary upgrade adapter retaining descendant identities against PID reuse."""
from __future__ import annotations
import os
from pathlib import Path
import sys
sys.dont_write_bytecode = True
import upgrade_peer_queue_at_boundary as original
from peer_owned_processes import Identity, K, snapshot

claimed = {}
parent_identity = None


def descendants(parent, known=None):
    global parent_identity
    if parent_identity is None:
        parent_identity = Identity(parent)
    elif parent_identity.pid != parent:
        raise RuntimeError("Unexpected tracked subtree root")
    rows = snapshot()
    identities = {parent: parent_identity, **claimed}
    # Retained process handles plus fresh creation checks prevent a historical
    # PID reused by another agent from becoming part of the owned subtree.
    for pid, saved in identities.items():
        if pid in rows:
            current = Identity(pid)
            try:
                if current.created != saved.created or current.image != saved.image:
                    raise RuntimeError("Tracked process identity changed; skip upgrade")
            finally:
                current.close()
    allowed_console = (Path(os.environ.get("WINDIR", "C:/Windows")) / "System32" / "conhost.exe").resolve()
    changed = True
    while changed:
        changed = False
        allowed_parents = {parent} | set(claimed)
        for pid, row in rows.items():
            if pid == parent or pid in claimed or row["parent"] not in allowed_parents:
                continue
            try:
                identity = Identity(pid)
            except OSError:
                continue
            if identity.created < parent_identity.created or identity.image not in (
                    parent_identity.image, allowed_console):
                identity.close()
                raise RuntimeError("Unverified descendant; skip upgrade")
            claimed[pid] = identity
            changed = True
    return {pid for pid, identity in claimed.items() if identity.alive()}


def guard_cleanup(child, coordinator, known, log):
    if child.alive() and snapshot().get(child.pid, {}).get("parent") != coordinator.pid:
        raise RuntimeError("Captured child ancestry changed; cleanup rejected")
    live = descendants(child.pid)
    handles = []
    try:
        for pid in live:
            identity = Identity(pid, terminate=True)
            pin = claimed[pid]
            if identity.created != pin.created or identity.image != pin.image:
                identity.close()
                raise RuntimeError("Descendant guard identity differs")
            handles.append(identity)
        if child.alive() and not K.TerminateProcess(child.handle, 124):
            raise RuntimeError("Cannot terminate captured child at its recorded budget")
        for identity in handles:
            if identity.alive():
                if not K.TerminateProcess(identity.handle, 124):
                    raise RuntimeError("Verified descendant guard termination failed")
                log("guard_terminated", original.identity_details(identity))
        K.WaitForSingleObject(child.handle, 5000)
    finally:
        for identity in handles:
            identity.close()


original.descendant_ids = descendants
original.guard_cleanup = guard_cleanup


if __name__ == "__main__":
    try:
        original.main()
    finally:
        for identity in claimed.values():
            identity.close()
        if parent_identity:
            parent_identity.close()
