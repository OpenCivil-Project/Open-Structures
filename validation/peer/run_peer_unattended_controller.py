"""Add-only unattended process queue; defer status during the old live campaign.

Dry plan performs no analyses/writes. Default waits for initial PID12204.
Explicit --overlap-parent plus --start31 --parallel1 is the current allocated
live slot. Result files are immutable; root can serialize overlay updates.
"""
from __future__ import annotations
import argparse
from collections import deque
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
WORKER = PEER / "run_peer_specimen_unattended.py"
sys.path.insert(0, str(PEER))
from peer_owned_processes import Identity, Mutex, terminate_owned_tree, wait_for_parent
import peer_campaign_status_v2 as status


def plan(state, start=1, end=416):
    eligible = lambda row: start <= row["id"] <= end and row["status"] in ("pending", "needs_native_route")
    entries = [row for row in status.manifest() if eligible({**row, "status": state["specimens"][str(row["id"])]["status"]})]
    return [[row for row in entries if low <= row["id"] <= high]
            for low, high in ((1, 14), (15, 253), (254, 416))]


def next_unfinished(state):
    numbers = [int(number) for number, row in state["specimens"].items() if row["status"] in ("pending", "needs_native_route")]
    return min(numbers) if numbers else None


def prior_elapsed(folder):
    import csv
    trials = folder / "model" / "trials"
    total, recorded = 0.0, 0.0
    for path in trials.glob("*_metrics.json"):
        if path.name.endswith("_controller_recovery_metrics.json"):
            continue
        try:
            metric = json.loads(path.read_text(encoding="utf-8"))
            total += float(metric.get("elapsed_seconds") or 0)
        except (OSError, ValueError):
            pass
    log = trials / "trials_log.csv"
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            recorded = max((float(row.get("cumulative_specimen_seconds") or 0) for row in csv.DictReader(handle)), default=0)
    return max(total, recorded)


def launch(entry, args):
    token = uuid.uuid4().hex
    results = PEER / "parallel_results"
    results.mkdir(exist_ok=True)
    output = results / f"specimen_{entry['id']:03d}_{token}.json"
    command = [str(RUNTIME), "-B", str(WORKER), "--id", str(entry["id"]), "--output", str(output),
               "--run-token", token, "--blas-threads", str(args.blas_threads)]
    if args.native_circular_adapter:
        command += ["--native-circular-adapter", args.native_circular_adapter]
    environment = dict(os.environ)
    for key in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        environment[key] = str(args.blas_threads)
    process = subprocess.Popen(command, cwd=str(ROOT), env=environment, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    identity = Identity(process.pid, terminate=True)
    deadline = time.monotonic() + max(60.0, 1800-prior_elapsed(PEER / entry["folder"])+60.0)
    print("START", entry["id"], "PID", process.pid, "output", output.name, flush=True)
    return {"entry": entry, "process": process, "identity": identity, "output": output,
            "token": token, "deadline": deadline}


def finish(job, args, timed_out=False):
    from run_peer_specimen_unattended import new_json, recover_completed
    output, entry = job["output"], job["entry"]
    tree_notes = terminate_owned_tree(job["identity"], RUNTIME)
    job["process"].wait(timeout=10)
    if output.exists():
        try:
            payload = json.loads(output.read_text(encoding="utf-8"))
            if payload["id"] != entry["id"] or payload["run_token"] != job["token"]:
                raise ValueError("Result identity differs from the launched controller")
        except (ValueError, KeyError) as exc:
            payload = {"id": entry["id"], "run_token": job["token"],
                       "result": recover_completed(PEER / entry["folder"], "Invalid/partial compact controller result: " + str(exc))}
            recovered = output.with_name(output.stem + "_recovery.json")
            new_json(recovered, payload)
            output = recovered
    else:
        reason = ("Specimen controller exceeded remaining30-minute budget plus60-second output allowance; verified child tree terminated"
                  if timed_out else "Specimen controller exited without a compact result, exitcode " + str(job["process"].returncode))
        payload = {"id": entry["id"], "run_token": job["token"], "result": recover_completed(PEER / entry["folder"], reason),
                   "tree_cleanup": tree_notes}
        if not timed_out and payload["result"]["curve_error"] is None:
            payload["result"]["status"] = "needs_native_route"
        new_json(output, payload)
    job["identity"].close()
    if args.write_status:
        state = status.load()
        state["specimens"][str(entry["id"])].update(payload["result"])
        status.update(entry["id"], payload["result"], next_unfinished(state))
    print("RESULT_READY", entry["id"], str(output.relative_to(PEER)),
          payload["result"].get("status"), flush=True)


def run_phase(entries, args, parallel):
    pending, active = deque(entries), []
    try:
        while pending or active:
            while pending and len(active) < parallel:
                entry = pending.popleft()
                if status.load()["specimens"][str(entry["id"])]["status"] in ("kept", "discarded"):
                    continue
                active.append(launch(entry, args))
            for job in list(active):
                expired = time.monotonic() >= job["deadline"]
                if job["process"].poll() is not None or expired:
                    finish(job, args, expired)
                    active.remove(job)
            if active:
                time.sleep(1)
    finally:
        for job in active:
            try:
                terminate_owned_tree(job["identity"], RUNTIME)
            finally:
                job["identity"].close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int, default=416)
    parser.add_argument("--parallel", type=int, default=3)
    parser.add_argument("--wait-parent", type=int, default=12204)
    parser.add_argument("--overlap-parent", action="store_true")
    parser.add_argument("--write-status", action="store_true")
    parser.add_argument("--blas-threads", type=int)
    parser.add_argument("--native-circular-adapter")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.start <= args.end <= 416 or not 1 <= args.parallel <= 3:
        raise ValueError("IDs1-416, at most3 specimen controllers")
    args.blas_threads = args.blas_threads or max(1, (os.cpu_count() or 1)//args.parallel)
    if args.overlap_parent and (args.start < 15 or args.write_status):
        raise ValueError("Overlapping initial1-14 requires IDs>=15 and deferred status writes")
    phases = plan(status.load(), args.start, args.end)
    if args.dry_run:
        print(json.dumps({"dry_run": True, "phases": [[row["id"] for row in phase] for phase in phases],
                          "parallel_after_initial": args.parallel, "trial_seconds": 120,
                          "max_trials": 25, "specimen_seconds": 1800, "write_status": args.write_status,
                          "wait_parent": None if args.overlap_parent else args.wait_parent}, separators=(",", ":")))
        return
    mutex = Mutex("QueueCoordinator_" + str(args.start) + "_" + str(args.end))
    try:
        if not args.overlap_parent:
            wait_for_parent(args.wait_parent, RUNTIME)
        if args.write_status:
            from refresh_peer_handoff import update_handoff
            status.update_handoff = update_handoff
        phases = plan(status.load(), args.start, args.end)
        for index, phase in enumerate(phases):
            run_phase(phase, args, 1 if index == 0 else args.parallel)
        if args.write_status:
            state = status.load()
            state["next_id"] = next_unfinished(state)
            status.update_handoff(state, "Unattended controller phase complete; resume overlay and immutable parallel_results.")
        print("CONTROLLER_COMPLETE", args.start, args.end, flush=True)
    finally:
        mutex.close()


if __name__ == "__main__":
    main()
