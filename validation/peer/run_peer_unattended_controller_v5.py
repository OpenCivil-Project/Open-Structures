"""Reviewed module forwarding; optional third slot only after initial14terminal."""
from __future__ import annotations
import argparse
from collections import deque
import os
import sys
import time

sys.dont_write_bytecode = True
import run_peer_unattended_controller_v4 as previous
base = previous.base
base.WORKER = base.PEER / "run_peer_specimen_unattended_v5.py"
MAX_AFTER_INITIAL = None


def run_phase(entries, args, parallel):
    if entries and min(row["id"] for row in entries) >= 254:
        while any(row["status"] not in {"kept", "discarded"} for sid, row in previous.safe_load()["specimens"].items() if int(sid) <= 253):
            print("WAIT_RECTANGULAR_TERMINAL", flush=True)
            time.sleep(30)
    pending, active = deque(entries), []
    try:
        while pending or active:
            state = previous.safe_load()
            initial_done = all(state["specimens"][str(sid)]["status"] in {"kept", "discarded"} for sid in range(1, 15))
            capacity = (MAX_AFTER_INITIAL if MAX_AFTER_INITIAL and initial_done and entries and min(row["id"] for row in entries) > 14 else parallel)
            while pending and len(active) < capacity:
                entry = pending.popleft()
                if previous.safe_load()["specimens"][str(entry["id"])]["status"] in {"kept", "discarded"}:
                    continue
                try:
                    active.append(base.launch(entry, args))
                except Exception as exc:
                    previous.previous.fault(entry, "Controller launch/setup failure: " + type(exc).__name__ + ": " + str(exc))
            for job in list(active):
                expired = time.monotonic() >= job["deadline"]
                if job["process"].poll() is not None or expired:
                    try:
                        base.finish(job, args, expired)
                    except Exception as exc:
                        previous.previous.fault(job["entry"], "Controller finish failure: " + type(exc).__name__ + ": " + str(exc))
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


base.run_phase = run_phase


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--tuner-module", "--standard-module", dest="standard", choices=["tune_peer_models_v4", "tune_peer_models_v5"], default="tune_peer_models_v5")
    parser.add_argument("--model-builder-module", choices=["build_peer_models_v3", "build_peer_models_v4"], default="build_peer_models_v4")
    parser.add_argument("--native-router", "--native-module", dest="native", choices=["tune_peer_native_routes_v2", "tune_peer_native_routes_v3", "tune_peer_native_routes_v4"], default="tune_peer_native_routes_v4")
    parser.add_argument("--max-after-initial", type=int, choices=[1, 2, 3])
    options, remaining = parser.parse_known_args()
    previous.STANDARD_MODULE, previous.BUILDER_MODULE, previous.NATIVE_MODULE = options.standard, options.model_builder_module, options.native
    MAX_AFTER_INITIAL = options.max_after_initial
    for module in (options.standard, options.model_builder_module, options.native):
        if not (base.PEER / (module + ".py")).is_file():
            raise FileNotFoundError("Reviewed module is not ready: " + module)
    if not base.WORKER.is_file():
        raise FileNotFoundError("New reviewed specimen runnerV5 is not ready")
    sys.argv = [sys.argv[0], *remaining]
    if "--blas-threads" not in sys.argv:
        sys.argv.extend(["--blas-threads", str(max(1, (os.cpu_count() or 1)//3))])
    base.main()
