"""Reviewed future queue: explicit tuner/native versions; spiral waits allrectterminal."""
from __future__ import annotations
import argparse
import json
import os
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
import run_peer_unattended_controller_v3 as previous
base = previous.base
base.WORKER = base.PEER / "run_peer_specimen_unattended_v4.py"
STANDARD_MODULE = "tune_peer_models_v4"
BUILDER_MODULE = "build_peer_models_v4"
NATIVE_MODULE = "tune_peer_native_routes_v2"
load_original = base.status.load


def safe_load():
    for attempt in range(50):
        try:
            return load_original()
        except (json.JSONDecodeError, FileNotFoundError):
            if attempt == 49:
                raise
            time.sleep(.1)


def launch(entry, args):
    token = uuid.uuid4().hex
    output = base.PEER / "parallel_results" / f"id{entry['id']:03d}_{token}.json"
    output.parent.mkdir(exist_ok=True)
    command = [str(base.RUNTIME), "-B", str(base.WORKER), "--id", str(entry["id"]),
               "--output", str(output), "--run-token", token, "--blas-threads", str(args.blas_threads),
               "--standard-module", STANDARD_MODULE, "--model-builder-module", BUILDER_MODULE,
               "--native-module", NATIVE_MODULE]
    environment = dict(os.environ)
    for key in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        environment[key] = str(args.blas_threads)
    prior = base.prior_elapsed(base.PEER / entry["folder"])
    process = subprocess.Popen(command, cwd=str(base.ROOT), env=environment, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    identity = base.Identity(process.pid, terminate=True)
    print("START", entry["id"], "PID", process.pid, "output", output.name,
          "standard", STANDARD_MODULE, "native", NATIVE_MODULE, flush=True)
    return {"entry": entry, "process": process, "identity": identity, "output": output, "token": token,
            "deadline": time.monotonic() + max(60.0, 1800-prior+60.0)}


phase_original = base.run_phase


def run_phase(entries, args, parallel):
    if entries and min(row["id"] for row in entries) >= 254:
        while True:
            state = safe_load()
            unfinished = [int(sid) for sid, row in state["specimens"].items()
                          if int(sid) <= 253 and row["status"] not in {"kept", "discarded"}]
            if not unfinished:
                break
            print("WAIT_RECTANGULAR_TERMINAL", len(unfinished), "next", min(unfinished), flush=True)
            time.sleep(30)
    phase_original(entries, args, parallel)


base.status.load = safe_load
base.launch = launch
base.run_phase = run_phase


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--standard-module", choices=["tune_peer_models_v4", "tune_peer_models_v5"], default=STANDARD_MODULE)
    parser.add_argument("--model-builder-module", choices=["build_peer_models_v3", "build_peer_models_v4"], default=BUILDER_MODULE)
    parser.add_argument("--native-module", choices=["tune_peer_native_routes_v2", "tune_peer_native_routes_v3", "tune_peer_native_routes_v4"], default=NATIVE_MODULE)
    options, remaining = parser.parse_known_args()
    STANDARD_MODULE, BUILDER_MODULE, NATIVE_MODULE = options.standard_module, options.model_builder_module, options.native_module
    for module in (STANDARD_MODULE, BUILDER_MODULE, NATIVE_MODULE):
        if not (base.PEER / (module + ".py")).is_file():
            raise FileNotFoundError("Reviewed configured module is not ready: " + module)
    sys.argv = [sys.argv[0], *remaining]
    if "--blas-threads" not in sys.argv:
        sys.argv.extend(["--blas-threads", str(max(1, (os.cpu_count() or 1)//3))])
    base.main()
