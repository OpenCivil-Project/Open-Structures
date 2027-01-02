"""Reviewed V5 runner aliases and native complete-curve early-success audit.

This configures imported earlier orchestration only in this process. Existing
scripts, models, measured files and running controllers remain protected.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
import run_peer_specimen_unattended_v4 as previous

original = previous.original
STANDARD_MODULE = "tune_peer_models_v5"
BUILDER_MODULE = "build_peer_models_v4"
NATIVE_MODULE = "tune_peer_native_routes_v4"
ALLOWED_STANDARD = set(previous.ALLOWED_STANDARD)
ALLOWED_BUILDER = set(previous.ALLOWED_BUILDER)
ALLOWED_NATIVE = set(previous.ALLOWED_NATIVE)
normalize_previous = previous.normalize
recover_previous = original.recover_completed


def normalize(result):
    result = normalize_previous(result)
    if result.get("stopped_on_user_curve_threshold"):
        result.update(
            early_success=True,
            early_stop_reason=result.get("material_tests_skipped_reason") or
                "User requested stop after a complete chronological force-curve error strictly below5%; energy remains reported",
        )
    return result


def recover_completed(folder, reason):
    """Preserve the user's <5% selection rule even after a runner exception."""
    result = recover_previous(folder, reason)
    from peer_metrics_v2 import rank
    from tune_peer_models_v3 import copy_best
    records = []
    for path in (Path(folder) / "model" / "trials").glob("*.mf"):
        for suffix in ("_compact_metrics.json", "_metrics.json"):
            metric_path = path.with_name(path.stem + suffix)
            if not metric_path.exists():
                continue
            try:
                metric = json.loads(metric_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                break
            if metric.get("complete") and metric.get("curve_error") is not None and 0 <= metric["curve_error"] < .05:
                records.append((path, metric))
            break
    if records:
        path, metric = min(records, key=lambda record: rank(record[1]))
        result.update(
            status="kept", best_trial=path.name,
            best_model=copy_best(path, Path(folder) / "model").name,
            curve_error=metric["curve_error"], energy_error=metric.get("energy_error"),
            energy_reason=metric.get("energy_reason", ""),
            early_success=True,
            early_stop_reason="User requested stop after an actual complete full-curve error strictly below5%; recovered that successful model after the controller exception",
        )
    return normalize(result)


def configure(standard=STANDARD_MODULE, builder=BUILDER_MODULE, native=NATIVE_MODULE):
    if standard not in ALLOWED_STANDARD or builder not in ALLOWED_BUILDER or native not in ALLOWED_NATIVE:
        raise ValueError("Runner requires a reviewed local tuner, builder and native route")
    for module in (standard, builder, native):
        if not (original.PEER / (module + ".py")).is_file():
            raise FileNotFoundError("Reviewed configured module is not ready: " + module)
    previous.STANDARD_MODULE = standard
    previous.BUILDER_MODULE = builder
    previous.NATIVE_MODULE = native
    previous.normalize = normalize
    original.recover_completed = recover_completed


configure()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--tuner-module", "--standard-module", dest="standard", choices=sorted(ALLOWED_STANDARD), default=STANDARD_MODULE)
    parser.add_argument("--model-builder-module", dest="builder", choices=sorted(ALLOWED_BUILDER), default=BUILDER_MODULE)
    parser.add_argument("--native-router", "--native-module", dest="native", choices=sorted(ALLOWED_NATIVE), default=NATIVE_MODULE)
    options, remaining = parser.parse_known_args()
    configure(options.standard, options.builder, options.native)
    sys.argv = [sys.argv[0], *remaining]
    original.main()
