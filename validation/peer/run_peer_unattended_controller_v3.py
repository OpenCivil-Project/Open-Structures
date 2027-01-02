"""Allocated live queue:31-253 excluding nativeagent40; compact results only."""
from __future__ import annotations
from collections import deque
import sys
import time
import uuid

sys.dont_write_bytecode = True
import run_peer_unattended_controller_v2 as previous
import run_peer_specimen_unattended_v3

base = previous.original
base.WORKER = base.PEER / "run_peer_specimen_unattended_v3.py"
excluded = {40}
if "--exclude-ids" in sys.argv:
    first = sys.argv.index("--exclude-ids")
    last = first + 1
    while last < len(sys.argv) and not sys.argv[last].startswith("--"):
        excluded.add(int(sys.argv[last]))
        last += 1
    del sys.argv[first:last]
prior_plan = base.plan


def plan(state, start=1, end=416):
    return [[row for row in phase if row["id"] not in excluded] for phase in prior_plan(state, start, end)]


def fault(entry, reason):
    from run_peer_specimen_unattended import recover_completed
    target = base.PEER / "parallel_results" / f"id{entry['id']:03d}_{uuid.uuid4().hex}.json"
    result = recover_completed(base.PEER / entry["folder"], reason)
    if result.get("curve_error") is None:
        result["status"] = "needs_native_route"
    run_peer_specimen_unattended_v3.schema.queue_json(target, {"id": entry["id"], "result": result})
    print("RESULT_READY", entry["id"], str(target.relative_to(base.PEER)), result["status"], flush=True)


def run_phase(entries, args, parallel):
    pending, active = deque(entries), []
    try:
        while pending or active:
            while pending and len(active) < parallel:
                entry = pending.popleft()
                if base.status.load()["specimens"][str(entry["id"])]["status"] in ("kept", "discarded"):
                    continue
                try:
                    active.append(base.launch(entry, args))
                except Exception as exc:
                    fault(entry, "Controller launch/setup failure: " + type(exc).__name__ + ": " + str(exc))
            for job in list(active):
                expired = time.monotonic() >= job["deadline"]
                if job["process"].poll() is not None or expired:
                    try:
                        base.finish(job, args, expired)
                    except Exception as exc:
                        fault(job["entry"], "Controller finish/recovery failure: " + type(exc).__name__ + ": " + str(exc))
                        try:
                            base.terminate_owned_tree(job["identity"], base.RUNTIME)
                        finally:
                            job["identity"].close()
                    active.remove(job)
            if active:
                time.sleep(1)
    finally:
        for job in active:
            try:
                base.terminate_owned_tree(job["identity"], base.RUNTIME)
            finally:
                job["identity"].close()


base.plan = plan
base.run_phase = run_phase


if __name__ == "__main__":
    if "--blas-threads" not in sys.argv:
        import os
        sys.argv.extend(["--blas-threads", str(max(1, (os.cpu_count() or 1)//3))])
    base.main()
