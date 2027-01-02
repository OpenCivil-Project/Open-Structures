"""Future strict <5% success, coarser ordinary baseline and reviewed native route."""
from __future__ import annotations
import argparse
import importlib
from pathlib import Path
from types import SimpleNamespace
import sys

sys.dont_write_bytecode = True
import run_peer_specimen_unattended_v3 as previous
import audit_peer_material_coverage_v2 as old_audit
import audit_peer_material_coverage_v3 as new_audit

original = previous.schema.original
STANDARD_MODULE = "tune_peer_models_v4"
BUILDER_MODULE = "build_peer_models_v4"
NATIVE_MODULE = "tune_peer_native_routes_v2"
ALLOWED_STANDARD = {"tune_peer_models_v4", "tune_peer_models_v5"}
ALLOWED_BUILDER = {"build_peer_models_v3", "build_peer_models_v4"}
ALLOWED_NATIVE = {"tune_peer_native_routes_v2", "tune_peer_native_routes_v3", "tune_peer_native_routes_v4"}


def normalize(result):
    if result.get("early_stop_user_threshold"):
        result.update(early_success=True,
                      early_stop_reason=result.get("user_threshold_skip_reason", "User's strict complete full-curve <5% success rule"),
                      unattempted_materials=result.get("user_threshold_skips", {}))
    return result


def import_for_runner(name):
    if name == "tune_peer_models_v3":
        tuner = importlib.import_module(STANDARD_MODULE)
        tuner.MODEL_BUILDER_MODULE = BUILDER_MODULE
        return tuner
    return importlib.import_module(name)


def native_fallback(folder, result, circular_adapter=None):
    router = importlib.import_module(NATIVE_MODULE)
    route, shape = router.route_for(folder)
    if route == "circular":
        import csv
        with (original.PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
            sid = next(int(row["id"]) for row in csv.DictReader(handle) if row["folder"] == folder.name)
        if sid < 254:
            result = dict(result)
            result.update(status="needs_native_route", reason=str(result.get("reason", "")) +
                          "; circular native fallback deferred to source circular/spiral phase; actualshape " + str(shape))
            return result
    return normalize(router.tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=120, prior_status=result))


def audit_writer(folder, *, preflight=False, campaign_result=None):
    result = normalize(campaign_result or {})
    return new_audit.write_specimen_audit(folder, preflight=preflight, campaign_result=result)


schema_writer = original.new_json


def result_writer(path, value):
    if isinstance(value, dict) and isinstance(value.get("result"), dict):
        normalize(value["result"])
    schema_writer(path, value)


original.importlib = SimpleNamespace(import_module=import_for_runner)
original.native_fallback = native_fallback
original.new_json = result_writer
old_audit.write_specimen_audit = audit_writer


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--standard-module", choices=sorted(ALLOWED_STANDARD), default=STANDARD_MODULE)
    parser.add_argument("--model-builder-module", choices=sorted(ALLOWED_BUILDER), default=BUILDER_MODULE)
    parser.add_argument("--native-module", choices=sorted(ALLOWED_NATIVE), default=NATIVE_MODULE)
    options, remaining = parser.parse_known_args()
    STANDARD_MODULE, BUILDER_MODULE, NATIVE_MODULE = options.standard_module, options.model_builder_module, options.native_module
    for module in (STANDARD_MODULE, BUILDER_MODULE, NATIVE_MODULE):
        if not (original.PEER / (module + ".py")).is_file():
            raise FileNotFoundError("Reviewed configured module is not ready: " + module)
    sys.argv = [sys.argv[0], *remaining]
    original.main()
