"""Run isolated Gill No.3 strip timing trials without touching PEER campaigns.

Usage: .venv-build/Scripts/python.exe -B validation/benchmark_uniaxial_gill.py
Writes only JSON to stdout. Use --repeats for a different median sample size.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
import platform
from pathlib import Path
import statistics
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tests.test_opensees_uniaxial import SPACE, XZ, command_digest, emitted, gill_no3_model, run_gill

DEFAULT_COMMAND_SHA256 = "ee604f344af5e82bae394b5b4e5283a58ecfa13bd01cdd86dfadb67b4e0c25b2"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--ratio", type=int, default=16)
    parser.add_argument("--output", type=Path, help="Optional JSON report destination")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.ratio < 1:
        parser.error("--ratio must be positive")
    _, recorder, _ = emitted(gill_no3_model())
    default_digest = command_digest(recorder)
    if default_digest != DEFAULT_COMMAND_SHA256:
        raise AssertionError(f"Default emission differs from the pre-feature baseline: {default_digest}")
    results = {"grid": [], "uniaxial": []}
    # Warm the native library before timing, then alternate trials.
    run_gill("grid", XZ, ratio=args.ratio, targets=(.0002, -.0002, 0.))
    for repeat in range(args.repeats):
        for mode in (("grid", "uniaxial") if repeat % 2 == 0 else ("uniaxial", "grid")):
            result = run_gill(mode, XZ, ratio=args.ratio)
            if result["info"]["failed"]:
                raise RuntimeError(result["info"]["failed"])
            results[mode].append(result)
    grid, strips = results["grid"][0], results["uniaxial"][0]
    np.testing.assert_allclose(strips["u"], grid["u"], atol=1e-10, rtol=0.)
    curve_error = float(np.max(abs(strips["V"]-grid["V"]))/np.max(abs(grid["V"])))
    if curve_error > .001:
        raise AssertionError(f"Hysteresis error exceeds 0.1%: {curve_error}")
    spatial = run_gill("uniaxial", SPACE, ratio=args.ratio, weak_force=1.)
    if spatial["info"]["failed"]:
        raise RuntimeError(spatial["info"]["failed"])
    import openseespy.opensees as ops
    report = {"verified_utc": datetime.now(timezone.utc).isoformat(),
              "versions": {"python": platform.python_version(), "numpy": np.__version__,
                           "openseespy": importlib.metadata.version("openseespy"),
                           "opensees": ops.version()},
              "default_command_sha256": default_digest,
              "specimen": "Gill et al. 1979 No.3 source properties",
              "model": "1.2 m equivalent cantilever for double-ended inflection length",
              "axial_load_N": 2719000., "transformation": "Corotational",
              "repeats": args.repeats, "fiber_size_ratio": args.ratio,
              "normalized_max_base_shear_error": curve_error,
              "planar": {}, "3d_completed": True,
              "3d_fiber_count": spatial["fiber_count"]}
    for mode, trials in results.items():
        report["planar"][mode] = {
            "fiber_count": trials[0]["fiber_count"],
            "wall_s_median": statistics.median(trial["wall_s"] for trial in trials),
            "analyze_s_median": statistics.median(trial["analyze_s"] for trial in trials),
            "wall_s_trials": [trial["wall_s"] for trial in trials]}
    report["fiber_reduction"] = grid["fiber_count"]/strips["fiber_count"]
    report["wall_speedup"] = (report["planar"]["grid"]["wall_s_median"] /
                               report["planar"]["uniaxial"]["wall_s_median"])
    report["analyze_speedup"] = (report["planar"]["grid"]["analyze_s_median"] /
                                  report["planar"]["uniaxial"]["analyze_s_median"])
    text = json.dumps(report, indent=2) + "\n"
    if args.output is not None:
        args.output.write_text(text, encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
