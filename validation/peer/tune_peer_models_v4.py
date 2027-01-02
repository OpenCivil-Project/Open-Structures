"""Add-only v3 clone with the user's complete full-curve <5% early stop.

Existing files/processes are untouched. The cloned tuner functions use this
module's globals, including WORKER and MODEL_BUILDER_MODULE, for future runs.
"""
from __future__ import annotations

import math
from pathlib import Path
import sys
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_metrics_v2 import rank

USER_CURVE_TARGET = 0.05
MODEL_BUILDER_MODULE = "build_peer_models_v3"


def full_curve_target_reached(metrics):
    """Only an explicitly complete, fully covered, finite curve can stop work."""
    if not metrics or not metrics.get("complete") or metrics.get("coverage") != 1.0:
        return False
    curve = metrics.get("curve_error")
    return not isinstance(curve, bool) and isinstance(curve, (int, float)) and math.isfinite(curve) and 0 <= curve < USER_CURVE_TARGET


def target_record(records):
    candidates = [record for record in records if full_curve_target_reached(record.get("metrics"))]
    return min(candidates, key=lambda record: rank(record["metrics"])) if candidates else None


def select_record(records):
    # Retain a model meeting the user's stop target; energy ranks those models.
    reached = [record for record in records if full_curve_target_reached(record.get("metrics"))]
    candidates = reached or records
    return min(candidates, key=lambda record: rank(record["metrics"])) if candidates else None


def write_user_threshold_skips(records, status, trials_folder):
    selected = target_record(records)
    if selected is None:
        return
    from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS
    seen = {"concrete_model": set(), "steel_model": set()}
    for record in records:
        for field in seen:
            if record.get("params", {}).get(field):
                seen[field].add(record["params"][field])
    skipped = {"concrete": [law for law in CONCRETE_MODELS if law not in seen["concrete_model"]],
               "steel": [law for law in STEEL_MODELS if law not in seen["steel_model"]]}
    reason = ("Latest user rule: complete full-curve error below5%; remaining materials/refinements skipped. "
              f"Reached {100*selected['metrics']['curve_error']:.6g}% in {selected['path'].name}.")
    artifact = Path(trials_folder) / ("USER_THRESHOLD_SKIPS_" + uuid.uuid4().hex + ".json")
    payload = {"reason": reason, "user_curve_target": USER_CURVE_TARGET,
               "target_trial": selected["path"].name, "target_curve_error": selected["metrics"]["curve_error"],
               "remaining_catalog_laws": skipped, "remaining_parameter_refinements": "skipped_by_user_threshold",
               "analysis_attempted_for_skipped_laws": False, "additional_trial_slots_consumed": 0}
    new_json(artifact, payload)
    status.update(early_stop_user_threshold=True, user_curve_target=USER_CURVE_TARGET,
                  user_threshold_trial=selected["path"].name, user_threshold_skips=skipped,
                  user_threshold_skip_reason=reason, user_threshold_skip_log=artifact.name)


# Clone the existing Python tuner into this NEW module, changing only controlled
# call sites. No existing module globals/files or numerical solver code changes.
_source = (PEER / "tune_peer_models_v3.py").read_text(encoding="utf-8")
_footer = 'if __name__ == "__main__":\n    sys.stdout.reconfigure(encoding="utf-8")\n    main()'
if _source.count(_footer) != 1:
    raise RuntimeError("Protected v3 CLI footer changed; inspect before cloning")
_source = _source.replace(_footer, "")
_changes = [
    ('WORKER = PEER / "run_peer_trial_compact_v2.py"', 'WORKER = PEER / "run_peer_trial_compact_v3.py"', 1),
    ('builder = importlib.import_module("build_peer_models_v2")', 'builder = importlib.import_module(MODEL_BUILDER_MODULE)', 1),
    ('def tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=600):',
     'def tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=120):', 1),
    ('parser.add_argument("--trial-timeout", type=float, default=600)',
     'parser.add_argument("--trial-timeout", type=float, default=120)', 1),
    ('if count >= max_trials or time.monotonic() >= deadline:',
     'if target_record(records) is not None or count >= max_trials or time.monotonic() >= deadline:', 2),
    ('selected = min(records, key=lambda record: rank(record["metrics"])) if records else None',
     'selected = select_record(records)', 1),
    ('    print("SPECIMEN " + canonical(status), flush=True)\n    return status',
     '    write_user_threshold_skips(records, status, trials_folder)\n    print("SPECIMEN " + canonical(status), flush=True)\n    return status', 1),
]
for _before, _after, _count in _changes:
    if _source.count(_before) != _count:
        raise RuntimeError("Protected v3 tuner call site changed: " + _before)
    _source = _source.replace(_before, _after)
exec(compile(_source, str(Path(__file__)), "exec"), globals())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
