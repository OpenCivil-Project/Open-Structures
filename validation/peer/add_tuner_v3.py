"""Add corrected tuner version without modifying the preserved v2 file."""
from pathlib import Path
import ast
import sys

sys.dont_write_bytecode = True
p = Path(__file__).resolve().with_name("tune_peer_models_v2.py")
s = p.read_text(encoding="utf-8")
replacements = [
    (
        'canonical(validation.get("resolved_material_parameters", data.get("provenance", {})))',
        'canonical({"material_contexts": validation.get("material_contexts", {}), "resolved_catalog_parameters": validation.get("resolved_catalog_parameters", {}), "material_wrappers": validation.get("material_wrappers", {}), "material_emission_arguments": validation.get("material_emission_arguments", {}), "legacy_provenance": data.get("provenance", {})})',
    ),
    (
        'category = str(getattr(exc, "category", "")).lower()',
        'category = str(getattr(exc, "status", getattr(exc, "category", ""))).lower()',
    ),
    (
        'category in ("source", "source_data", "data_incomplete", "unavailable")',
        'category in ("source", "source_data", "source_data_incomplete", "data_incomplete", "unavailable", "measured_input_missing")',
    ),
    (
        '"trials": count, "trial_count": count, "specimen_elapsed_seconds": elapsed(),',
        '"trials": count, "trial_count": count, "specimen_elapsed_seconds": elapsed(), "elapsed_seconds": elapsed(),',
    ),
    (
        '"specimen_elapsed_seconds": elapsed(), "remaining_trial_budget": max(0, max_trials-count),',
        '"specimen_elapsed_seconds": elapsed(), "elapsed_seconds": elapsed(), "remaining_trial_budget": max(0, max_trials-count),',
    ),
    (
        'signatures = {canonical(record["params"]): record for record in active}',
        'signatures = {canonical(record["params"]): record for record in active}\n    route_block = None',
    ),
    ('nonlocal count\n        key', 'nonlocal count, route_block\n        key'),
    (
        'except ValueError as exc:\n                dummy =',
        'except ValueError as exc:\n                if parent is None and getattr(exc, "native_candidate", False):\n                    route_block = exc\n                dummy =',
    ),
    (
        'allowed = min(trial_timeout, max(0.001, deadline-time.monotonic()))\n        metric = worker(path, allowed)',
        'allowed = min(trial_timeout, max(0.0, deadline-time.monotonic()))\n        if allowed <= 0:\n            metric = {"complete": False, "curve_error": None, "energy_error": None, "elapsed_seconds": 0, "reason": "Specimen time budget exhausted during model preparation; analysis not started"}\n            new_json(path.with_name(path.stem + "_compact_metrics.json"), metric)\n            log_record(path, data, metric, False)\n            count += 1\n            return None\n        metric = worker(path, allowed)',
    ),
    (
        'for name in CONCRETE_MODELS:\n        variant("concrete_model", name)\n    for name in STEEL_MODELS:\n        variant("steel_model", name)',
        'def catalog_variant(field, value):\n        overrides = "concrete_os_params" if field == "concrete_model" else "steel_os_params"\n        candidates = [record for record in active if not record["params"].get(overrides)]\n        parent = min(candidates, key=lambda record: rank(record["metrics"])) if candidates else None\n        return variant(field, value, parent) if parent else None\n    for name in CONCRETE_MODELS:\n        catalog_variant("concrete_model", name)\n    for name in STEEL_MODELS:\n        catalog_variant("steel_model", name)',
    ),
    (
        'status["reason"] = "No complete scorable curve within trial/time limit: " + " | ".join(reasons)[:1800]',
        'if route_block is not None:\n            status["status"], status["reason"] = route_status(route_block)\n        else:\n            status["reason"] = "No complete scorable curve within trial/time limit: " + " | ".join(reasons)[:1800]',
    ),
]
for before, after in replacements:
    assert s.count(before) == 1, (before, s.count(before))
    s = s.replace(before, after)
ast.parse(s)
out = p.with_name("tune_peer_models_v3.py")
with out.open("x", encoding="utf-8", newline="\n") as handle:
    handle.write(s)
print("Added bounded tuner v3; syntax OK; no model analysis run")
