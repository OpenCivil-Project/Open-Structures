"""Isolated strip verification matrix and instrumented performance report.

No PEER files are read or written. Timing wrappers observe existing callbacks
without disabling recording, changing the step count or modifying the solver.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import platform
import statistics
import sys
import time
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tests.test_opensees_uniaxial_extended import PLANAR_CASES, curve_metrics, run_case, verify_pair
from tests.test_opensees_uniaxial import command_digest, emitted, gill_no3_model
from core.opensees_port.os_drift_events import DriftEventMonitor
from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder


def profiled_case(config, mode, save_states=False):
    timings = {"monitor_s": 0., "monitor_calls": 0, "light_history_s": 0., "light_history_calls": 0}
    monitor_capture, capture_light = DriftEventMonitor.capture, OpenSeesHingeRecorder.capture_light

    def monitor(self, *args, **kwargs):
        started = time.perf_counter()
        try:
            return monitor_capture(self, *args, **kwargs)
        finally:
            timings["monitor_s"] += time.perf_counter()-started
            timings["monitor_calls"] += 1

    def light(self, *args, **kwargs):
        started = time.perf_counter()
        try:
            return capture_light(self, *args, **kwargs)
        finally:
            timings["light_history_s"] += time.perf_counter()-started
            timings["light_history_calls"] += 1

    with patch.object(DriftEventMonitor, "capture", monitor), patch.object(OpenSeesHingeRecorder, "capture_light", light):
        result = run_case(config, mode, save_states=save_states)
    timings.update({key: result[key] for key in ("wall_s", "build_s", "run_s", "analyze_s", "capture_s",
            "analyze_calls", "failed_analyze_calls", "capture_calls")})
    timings["other_run_s"] = max(0., result["run_s"]-result["analyze_s"]-result["capture_s"]
                                 -timings["monitor_s"]-timings["light_history_s"])
    timings.update(accepted_steps=result["info"]["steps"], cyclic_history_steps=len(result["u"]),
                   saved_states=len(result["info"]["states"]), fiber_counts=result["fiber_counts"])
    return result, timings


def validate_matrix():
    report = []
    configs = list(PLANAR_CASES) + [
        {"name": "XZ_two_columns_shared_section", "plane": "XZ", "b": .4, "h": .6,
         "axial_ratio": .2, "two_columns": True},
        {"name": "XZ_actual_bar_slip", "plane": "XZ", "axial_ratio": .1, "bar_slip": True,
         "targets": (.0005, -.0005, .002, -.002, 0.)},
    ]
    for config in configs:
        metrics, grid, strips = verify_pair(config)
        report.append({"configuration": config, "completed": True, **metrics,
                       "grid_failed_analyze_calls": grid["failed_analyze_calls"],
                       "strip_failed_analyze_calls": strips["failed_analyze_calls"]})
    for depth in ("local2", "local3"):
        config = {"name": f"3D_{depth}", "plane": "3D", "depth": depth,
                  "b": .4, "h": .6, "axial_ratio": .2}
        result = run_case(config)
        report.append({"configuration": config, "completed": True,
                       "fiber_counts": result["fiber_counts"], "steps": len(result["u"]),
                       "core_transverse_count": 2,
                       "failed_analyze_calls": result["failed_analyze_calls"]})
    return report


def timing_matrix(repeats):
    reports = []
    for ratio, save_states in ((16, False), (32, False), (64, False), (32, True)):
        config = {"name": f"XZ_timing_ratio{ratio}", "plane": "XZ", "ratio": ratio,
                  "axial_ratio": .42, "targets": (.0015, -.0015, .004, -.004, .004, -.004, 0.)}
        # Warm both paths, then alternate ordering to reduce initialization bias.
        warm = dict(config, targets=(.0002, -.0002, 0.))
        run_case(warm, "grid", save_states=save_states)
        run_case(warm, "uniaxial", save_states=save_states)
        trials = {"grid": [], "uniaxial": []}
        first = {}
        for repeat in range(repeats):
            for mode in (("grid", "uniaxial") if repeat%2 == 0 else ("uniaxial", "grid")):
                result, measurements = profiled_case(config, mode, save_states)
                trials[mode].append(measurements)
                first.setdefault(mode, result)
        metrics = curve_metrics(first["grid"], first["uniaxial"])
        if metrics["normalized_max_base_shear_error"] > .001:
            raise AssertionError(metrics)
        summarized = {}
        for mode, values in trials.items():
            medians = {key: statistics.median(value[key] for value in values)
                       for key in values[0] if key.endswith("_s")}
            summarized[mode] = {"median": medians, "trials": values}
        reports.append({"ratio": ratio, "save_states": save_states, "repeats": repeats,
                        "curve_metrics": metrics, "modes": summarized,
                        "wall_speedup": summarized["grid"]["median"]["wall_s"] / summarized["uniaxial"]["median"]["wall_s"],
                        "analyze_speedup": summarized["grid"]["median"]["analyze_s"] / summarized["uniaxial"]["median"]["analyze_s"]})
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--skip-timing", action="store_true")
    parser.add_argument("--timing-only", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT/"validation/uniaxial_extended_verification.json")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    import openseespy.opensees as ops
    _, default_commands, _ = emitted(gill_no3_model())
    default_digest = command_digest(default_commands)
    if default_digest != "ee604f344af5e82bae394b5b4e5283a58ecfa13bd01cdd86dfadb67b4e0c25b2":
        raise AssertionError("Default section commands no longer match the frozen baseline")
    report = {"verified_utc": datetime.now(timezone.utc).isoformat(),
              "versions": {"python": platform.python_version(), "numpy": np.__version__,
                           "openseespy": importlib.metadata.version("openseespy"), "opensees": ops.version()},
              "scope": "Synthetic numerical regressions using fixed Gill No.3 material/rebar inputs; no experimental calibration",
              "default_command_sha256": default_digest,
              "matrix": [] if args.timing_only else validate_matrix(),
              "timing": [] if args.skip_timing else timing_matrix(args.repeats),
              "instrumentation": "Observed DriftEventMonitor.capture and OpenSeesHingeRecorder.capture_light without changing solver behavior; phase timings are disjoint. failed_analyze_calls uses the existing solver counter, which counts first failures in robust steps, not every algorithm fallback.",
              "limits": "Bounded cycles up to +/-4mm and axial ratio .10/.20/.42; 3D check covers positive inertia and convergence, not weak-axis mesh accuracy after damage."}
    if args.timing_only and args.output.exists():
        previous = json.loads(args.output.read_text())
        report["matrix"] = previous.get("matrix", [])
    report["summary"] = {
        "case_count": len(report["matrix"]),
        "in_memory_solve_count": sum(2 if "normalized_max_base_shear_error" in case else 1 for case in report["matrix"]),
        "public_runner_test_separately": True,
        "max_normalized_base_shear_error": max((case.get("normalized_max_base_shear_error", 0.) for case in report["matrix"]), default=0.),
        "max_normalized_cycle_work_error": max((case.get("normalized_cycle_work_error", 0.) for case in report["matrix"]), default=0.),
    }
    report["benchmark_protocol"] = {
        "displacement_targets_m": [.0015, -.0015, .004, -.004, .004, -.004, 0.],
        "axial_load_ratio": .42, "step_size_m": .0001,
        "axial_preload_steps": 20, "cyclic_steps": 380, "total_analyze_calls": 400,
        "repetitions": args.repeats, "integration": "HingeRadau", "hinge_length_m": .2,
        "transformation": "Corotational", "section_width_m": .55, "section_depth_m": .55,
        "execution": "Both modes warmed; alternate trial order; no other agent tests running during timings.",
    }
    args.output.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "matrix_cases": len(report["matrix"]),
                      "timing_cases": len(report["timing"]),
                      "max_planar_base_shear_error": max((item.get("normalized_max_base_shear_error", 0.) for item in report["matrix"]), default=0.),
                      "timings": [{"ratio": item["ratio"], "save_states": item["save_states"],
                                   "wall_speedup": item["wall_speedup"]} for item in report["timing"]]}, indent=2))


if __name__ == "__main__":
    main()
