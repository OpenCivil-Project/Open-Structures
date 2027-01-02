"""Source-mechanism V6 runner, reviewed native early success and loading guard.

Only new compact outputs are written. Loading-detail blocks identify exact
audited missing source schedules, without claiming absent software mechanics.
"""
from __future__ import annotations
import argparse
import csv
import json
from pathlib import Path
from types import SimpleNamespace
import sys

sys.dont_write_bytecode = True
import run_peer_specimen_unattended_v5 as previous
from peer_loading_detail_guard import loading_detail_reason

original = previous.original
STANDARD_MODULE = "tune_peer_models_v6"
BUILDER_MODULE = "build_peer_models_v6"
NATIVE_MODULE = "tune_peer_native_routes_v4"
ALLOWED_STANDARD = set(previous.ALLOWED_STANDARD) | {STANDARD_MODULE}
ALLOWED_BUILDER = set(previous.ALLOWED_BUILDER) | {BUILDER_MODULE}
ALLOWED_NATIVE = set(previous.ALLOWED_NATIVE)
previous.ALLOWED_STANDARD.update(ALLOWED_STANDARD)
previous.ALLOWED_BUILDER.update(ALLOWED_BUILDER)
normalize = previous.normalize
native_previous = original.native_fallback
import_previous = previous.previous.import_for_runner


def loading_block(folder, reason):
    trials = Path(folder) / "model" / "trials"
    names = {path.name for path in trials.glob("*.mf")}
    elapsed, metric_elapsed = 0.0, 0.0
    log = trials / "trials_log.csv"
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                names.add(row["trial"])
                elapsed = max(elapsed, float(row.get("cumulative_specimen_seconds") or 0))
    for path in trials.glob("*_metrics.json"):
        if path.name.endswith("_controller_recovery_metrics.json"):
            continue
        metric_elapsed += float(json.loads(path.read_text(encoding="utf-8")).get("elapsed_seconds") or 0)
    elapsed = max(elapsed, metric_elapsed)
    return {"status": "discarded", "curve_error": None, "energy_error": None,
            "reason": reason, "trial_count": len(names), "elapsed_seconds": elapsed,
            "remaining_trial_budget": max(0, 25-len(names)),
            "remaining_time_seconds": max(0.0, 1800-elapsed)}


class GuardedTuner:
    def __init__(self, tuner):
        object.__setattr__(self, "_tuner", tuner)

    def __getattr__(self, name):
        return getattr(self._tuner, name)

    def __setattr__(self, name, value):
        setattr(self._tuner, name, value)

    def tune(self, folder, *args, **kwargs):
        reason = loading_detail_reason(folder)
        if reason:
            return loading_block(folder, reason)
        return self._tuner.tune(folder, *args, **kwargs)


def import_for_runner(name):
    module = import_previous(name)
    return GuardedTuner(module) if name == "tune_peer_models_v3" else module


def native_fallback(folder, result, circular_adapter=None):
    reason = loading_detail_reason(folder)
    if reason:
        return loading_block(folder, reason)
    return normalize(native_previous(folder, result, circular_adapter))


def recover_completed(folder, reason):
    detail = loading_detail_reason(folder)
    result = loading_block(folder, detail) if detail else previous.recover_completed(Path(folder), reason)
    result = normalize(result)
    # The outer coordinator's watchdog recovery does not pass through main's
    # normal audit stage, so retain a factual immutable law audit here too.
    try:
        from audit_peer_material_coverage_v3 import write_specimen_audit
        path, _ = write_specimen_audit(Path(folder), campaign_result=result)
        result["recovery_catalog_audit"] = str(path.relative_to(original.PEER))
    except Exception as exc:
        result["recovery_catalog_audit_error"] = type(exc).__name__+": "+str(exc)
    return result


def configure(standard=STANDARD_MODULE, builder=BUILDER_MODULE, native=NATIVE_MODULE):
    previous.configure(standard, builder, native)
    original.importlib = SimpleNamespace(import_module=import_for_runner)
    original.native_fallback = native_fallback
    original.recover_completed = recover_completed


configure()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--tuner-module", "--standard-module", dest="standard",
                        choices=sorted(ALLOWED_STANDARD), default=STANDARD_MODULE)
    parser.add_argument("--model-builder-module", dest="builder",
                        choices=sorted(ALLOWED_BUILDER), default=BUILDER_MODULE)
    parser.add_argument("--native-router", "--native-module", dest="native",
                        choices=sorted(ALLOWED_NATIVE), default=NATIVE_MODULE)
    options, remaining = parser.parse_known_args()
    configure(options.standard, options.builder, options.native)
    sys.argv = [sys.argv[0], *remaining]
    original.main()
