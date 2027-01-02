"""Queue-only live runner, with safe Win32 tree cleanup and root monitor schema.

Current allocated command: --start31 --end253 --parallel1 --overlap-parent.
Default without overlap waits initialPID12204, handles remaining1-14 sequentially,
then rectangular and spiral phases with at most3 controllers. Status writing is
opt-in only after the initial parent has ended. No analyses in --dry-run.
"""
from __future__ import annotations
from pathlib import Path
import os
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
import run_peer_unattended_controller as original
import run_peer_specimen_unattended_v2  # Decorates compact recovery JSONs too.
from peer_owned_processes_v2 import Identity, Mutex, terminate_owned_tree, wait_for_parent

original.Identity = Identity
original.Mutex = Mutex
original.terminate_owned_tree = terminate_owned_tree
original.wait_for_parent = wait_for_parent
original.WORKER = original.PEER / "run_peer_specimen_unattended_v2.py"


def launch(entry, args):
    token = uuid.uuid4().hex
    results = original.PEER / "parallel_results"
    results.mkdir(exist_ok=True)
    output = results / f"id{entry['id']:03d}_{token}.json"
    command = [str(original.RUNTIME), "-B", str(original.WORKER), "--id", str(entry["id"]),
               "--output", str(output), "--run-token", token, "--blas-threads", str(args.blas_threads)]
    if args.native_circular_adapter:
        command += ["--native-circular-adapter", args.native_circular_adapter]
    environment = dict(os.environ)
    for key in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        environment[key] = str(args.blas_threads)
    prior = original.prior_elapsed(original.PEER / entry["folder"])
    process = subprocess.Popen(command, cwd=str(original.ROOT), env=environment, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        identity = Identity(process.pid, terminate=True)
    except OSError:
        # A very early setup failure may exit before OpenProcess. Retain its
        # Popen handle; queue an actual exit result without any process-tree kill.
        process.wait(timeout=10)
        from run_peer_specimen_unattended import recover_completed
        run_peer_specimen_unattended_v2.queue_json(output, {
            "id": entry["id"], "run_token": token,
            "result": recover_completed(original.PEER / entry["folder"],
                                        "Specimen controller exited before process-identity capture"),
        })
        raise RuntimeError("Early controller exit recorded: " + str(output))
    deadline = time.monotonic() + max(60.0, 1800-prior+60.0)
    print("START", entry["id"], "PID", process.pid, "output", output.name, flush=True)
    return {"entry": entry, "process": process, "identity": identity,
            "output": output, "token": token, "deadline": deadline}


original.launch = launch


if __name__ == "__main__":
    # Three independently allocated specimen slots share the numeric CPU budget.
    # No affinity/priority restriction; native/OpenSees workers inherit this env.
    if "--blas-threads" not in sys.argv:
        sys.argv.extend(["--blas-threads", str(max(1, (os.cpu_count() or 1)//3))])
    original.main()
