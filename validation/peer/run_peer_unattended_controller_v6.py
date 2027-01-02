"""Future queue with source-mechanism pilots and reviewed native early success.

Only immutable compact results are published. Existing controllers/files are
unchanged; a verified boundary helper owns any replacement of a live queue.
"""
from __future__ import annotations
import argparse
import os
import sys

sys.dont_write_bytecode = True
import run_peer_unattended_controller_v5 as previous
base = previous.base
base.WORKER = base.PEER / "run_peer_specimen_unattended_v6.py"


def configure(standard="tune_peer_models_v6", builder="build_peer_models_v6",
              native="tune_peer_native_routes_v4"):
    # Import the reviewed runner so outer watchdog/exception recovery also
    # preserves its actual complete-curve <5% selection and coverage audit.
    import run_peer_specimen_unattended_v6 as runner
    runner.configure(standard, builder, native)
    previous.previous.STANDARD_MODULE = standard
    previous.previous.BUILDER_MODULE = builder
    previous.previous.NATIVE_MODULE = native


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--tuner-module", "--standard-module", dest="standard",
                        choices=["tune_peer_models_v4", "tune_peer_models_v5", "tune_peer_models_v6"],
                        default="tune_peer_models_v6")
    parser.add_argument("--model-builder-module", dest="builder",
                        choices=["build_peer_models_v3", "build_peer_models_v4", "build_peer_models_v6"],
                        default="build_peer_models_v6")
    parser.add_argument("--native-router", "--native-module", dest="native",
                        choices=["tune_peer_native_routes_v2", "tune_peer_native_routes_v3", "tune_peer_native_routes_v4"],
                        default="tune_peer_native_routes_v4")
    parser.add_argument("--max-after-initial", type=int, choices=[1, 2, 3])
    options, remaining = parser.parse_known_args()
    configure(options.standard, options.builder, options.native)
    previous.MAX_AFTER_INITIAL = options.max_after_initial
    if not base.WORKER.is_file():
        raise FileNotFoundError("Reviewed specimen runnerV6 is not ready")
    sys.argv = [sys.argv[0], *remaining]
    if "--blas-threads" not in sys.argv:
        sys.argv.extend(["--blas-threads", str(max(1, (os.cpu_count() or 1)//3))])
    base.main()
