"""Future bounded PEER trials: complete <5% success and explicit coarse mesh.

This new module clones the protected v3 orchestration into private globals.
Existing trials, running processes, measured inputs and solver code are intact.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path
import sys
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_metrics_v2 import rank

USER_CURVE_TARGET = 0.05
MODEL_BUILDER_MODULE = "build_peer_models_v4"
DENSE_FIBER_COUNT = 200
COARSE_BASELINE_RATIO = 12
USER_SKIP_STATUS = "user_requested_early_success_skip"


def full_curve_target_reached(metrics):
    if not metrics or not metrics.get("complete") or metrics.get("coverage") != 1.0:
        return False
    curve = metrics.get("curve_error")
    return (not isinstance(curve, bool) and isinstance(curve, (int, float))
            and math.isfinite(curve) and 0 <= curve < USER_CURVE_TARGET)


def target_record(records):
    candidates = [record for record in records if full_curve_target_reached(record.get("metrics"))]
    return min(candidates, key=lambda record: rank(record["metrics"])) if candidates else None


def select_record(records):
    reached = [record for record in records if full_curve_target_reached(record.get("metrics"))]
    candidates = reached or records
    return min(candidates, key=lambda record: rank(record["metrics"])) if candidates else None


def mesh_performance_pilot(record, builder):
    """Return only a genuine reduction of a dense existing converter mesh."""
    if record is None or full_curve_target_reached(record.get("metrics")):
        return None
    old_ratio = record["params"].get("fiber_size_ratio")
    if not isinstance(old_ratio, (int, float)) or old_ratio <= COARSE_BASELINE_RATIO:
        return None
    old = builder.planned_fiber_count(record["data"], old_ratio)
    coarse = builder.planned_fiber_count(record["data"], COARSE_BASELINE_RATIO)
    if old["total_fibers_per_section"] < DENSE_FIBER_COUNT or coarse["total_fibers_per_section"] >= old["total_fibers_per_section"]:
        return None
    return {"parent_trial": record["path"].name, "changed_parameter": "fiber_size_ratio",
            "changed_value": COARSE_BASELINE_RATIO, "old_mesh": old, "proposed_mesh": coarse,
            "dense_mesh_threshold_fibers": DENSE_FIBER_COUNT,
            "reason": "User-authorized mesh performance pilot before catalogs; the existing dense mesh has not met the complete full-curve <5% target. Geometry, bars and material parameters are preserved."}


def attempted_catalog_laws(records, trials_folder):
    """Preparatory files and failed builder preflights are not material attempts."""
    by_trial = {}
    log = Path(trials_folder) / "trials_log.csv"
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("analysis_attempted", "")).lower() == "true":
                    by_trial[row["trial"]] = True
    seen = {"concrete_model": set(), "steel_model": set()}
    for record in records:
        actual = bool(record.get("analysis_attempted")) or by_trial.get(record["path"].name, False)
        if not actual:
            continue
        for field in seen:
            if record.get("params", {}).get(field):
                seen[field].add(record["params"][field])
    return seen


def write_user_threshold_skips(records, status, trials_folder):
    selected = target_record(records)
    if selected is None:
        return
    from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS
    seen = attempted_catalog_laws(records, trials_folder)
    skipped = {"concrete": [law for law in CONCRETE_MODELS if law not in seen["concrete_model"]],
               "steel": [law for law in STEEL_MODELS if law not in seen["steel_model"]]}
    reason = ("Latest user rule: complete full-curve error below5%; remaining materials/refinements skipped. "
              f"Reached {100*selected['metrics']['curve_error']:.6g}% in {selected['path'].name}.")
    artifact = Path(trials_folder) / ("USER_THRESHOLD_SKIPS_" + uuid.uuid4().hex + ".json")
    entries = {family: {law: {"status": USER_SKIP_STATUS, "reason": reason,
                             "analysis_attempted": False} for law in laws}
               for family, laws in skipped.items()}
    payload = {"status": USER_SKIP_STATUS, "reason": reason, "user_curve_target": USER_CURVE_TARGET,
               "target_trial": selected["path"].name, "target_curve_error": selected["metrics"]["curve_error"],
               "target_energy_error": selected["metrics"].get("energy_error"),
               "remaining_catalog_laws": skipped, "material_entries": entries,
               "remaining_parameter_refinements": USER_SKIP_STATUS,
               "analysis_attempted_for_skipped_laws": False, "additional_trial_slots_consumed": 0}
    new_json(artifact, payload)
    status.update(early_success=True, early_stop_reason=reason, unattempted_materials=skipped,
                  early_stop_user_threshold=True, user_curve_target=USER_CURVE_TARGET,
                  user_threshold_trial=selected["path"].name, user_threshold_skips=skipped,
                  user_threshold_skip_status=USER_SKIP_STATUS,
                  user_threshold_skip_reason=reason, user_threshold_skip_log=artifact.name)


_source = (PEER / "tune_peer_models_v3.py").read_text(encoding="utf-8")
_footer = 'if __name__ == "__main__":\n    sys.stdout.reconfigure(encoding="utf-8")\n    main()'
if _source.count(_footer) != 1:
    raise RuntimeError("Protected v3 CLI footer changed; inspect before cloning")
_source = _source.replace(_footer, "")
_pilot_before = '    for name in CONCRETE_MODELS:\n        catalog_variant("concrete_model", name)'
_pilot_after = '''    mesh_pilot_log = None
    mesh_pilot = mesh_performance_pilot(best_active(), builder)
    if mesh_pilot is not None and target_record(records) is None:
        parent = best_active()
        outcome = variant("fiber_size_ratio", COARSE_BASELINE_RATIO, parent)
        mesh_pilot["result_trial"] = outcome["path"].name if outcome else None
        mesh_pilot["result_complete"] = bool(outcome and outcome["metrics"].get("complete"))
        mesh_pilot_log = trials_folder / ("MESH_PERFORMANCE_PILOT_" + uuid.uuid4().hex + ".json")
        new_json(mesh_pilot_log, mesh_pilot)
    for name in CONCRETE_MODELS:
        catalog_variant("concrete_model", name)'''
_changes = [
    ('WORKER = PEER / "run_peer_trial_compact_v2.py"', 'WORKER = PEER / "run_peer_trial_compact_v3.py"', 1),
    ('("SOFTWARE_FEATURES.md", "MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md")',
     '("SOFTWARE_FEATURES.md", "MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md", "RUNTIME_POLICY_v2.txt", "MODEL_BUILD_GUIDE_RUNTIME_SUPPLEMENT.md")', 1),
    ('builder = importlib.import_module("build_peer_models_v2")', 'builder = importlib.import_module(MODEL_BUILDER_MODULE)', 1),
    ('def tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=600):',
     'def tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=120):', 1),
    ('not 0 < trial_timeout <= 600:', 'not 0 < trial_timeout <= 120:', 1),
    ('<=600 seconds/analysis', '<=120 seconds/analysis', 1),
    ('parser.add_argument("--trial-timeout", type=float, default=600)',
     'parser.add_argument("--trial-timeout", type=float, default=120)', 1),
    ('if count >= max_trials or time.monotonic() >= deadline:',
     'if target_record(records) is not None or count >= max_trials or time.monotonic() >= deadline:', 2),
    ('return min(active, key=lambda record: rank(record["metrics"])) if active else None',
     'return select_record(active)', 1),
    ('record = {"path": path, "data": data, "params": params, "metrics": metric}',
     'record = {"path": path, "data": data, "params": params, "metrics": metric, "analysis_attempted": True}', 1),
    (_pilot_before, _pilot_after, 1),
    ('(("fiber_size_ratio", 24), ("rho_s_scale", 1.2), ("concrete_popovics_r", 3.0))',
     '(("fiber_size_ratio", 8), ("rho_s_scale", 1.2), ("concrete_popovics_r", 3.0))', 1),
    ('("steel_eps_sh", 0.008), ("steel_eps_su", 0.12), ("fiber_size_ratio", 12)',
     '("steel_eps_sh", 0.008), ("steel_eps_su", 0.12), ("fiber_size_ratio", 18)', 1),
    ('selected = min(records, key=lambda record: rank(record["metrics"])) if records else None',
     'selected = select_record(records)', 1),
    ('    print("SPECIMEN " + canonical(status), flush=True)\n    return status',
     '    status["mesh_performance_pilot_log"] = mesh_pilot_log.name if mesh_pilot_log else None\n    write_user_threshold_skips(records, status, trials_folder)\n    print("SPECIMEN " + canonical(status), flush=True)\n    return status', 1),
]
for _before, _after, _count in _changes:
    if _source.count(_before) != _count:
        raise RuntimeError("Protected v3 tuner call site changed: " + _before)
    _source = _source.replace(_before, _after)
exec(compile(_source, str(Path(__file__)), "exec"), globals())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
