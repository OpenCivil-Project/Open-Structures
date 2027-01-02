"""V5 bounds/early success plus source-reported shear/slip pilots before laws.

No current files or processes are changed by importing this future tuner.
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent


def run_reported_mechanism_pilots(specimen, builder, records, best_active, variant, trials_folder):
    priority = builder.reported_failure_mechanisms(specimen)
    controls = priority["priority_controls"]
    if not controls and not priority["route_notes"]:
        return None
    decisions = []
    for name in controls:
        if target_record(records) is not None:
            decisions.append({"parameter": name, "status": USER_SKIP_STATUS, "analysis_attempted": False})
            continue
        parent = best_active()
        if parent is None:
            decisions.append({"parameter": name, "status": "no_runnable_parent", "analysis_attempted": False})
            continue
        if parent["params"].get(name):
            decisions.append({"parameter": name, "status": "already_enabled_in_parent",
                              "parent_trial": parent["path"].name, "analysis_attempted": False})
            continue
        before = len(records)
        outcome = variant(name, True, parent)
        actual = len(records) > before
        decisions.append({"parameter": name, "changed_value": True, "parent_trial": parent["path"].name,
                          "status": "analysis_attempted" if actual else "reused_or_budget_preflight_blocked",
                          "analysis_attempted": actual, "result_trial": outcome["path"].name if outcome else None,
                          "complete": bool(outcome and outcome["metrics"].get("complete")),
                          "curve_error": outcome["metrics"].get("curve_error") if outcome else None,
                          "energy_error": outcome["metrics"].get("energy_error") if outcome else None})
    artifact = Path(trials_folder) / ("REPORTED_MECHANISM_PRIORITY_" + uuid.uuid4().hex + ".json")
    new_json(artifact, {"source_priority": priority, "decisions": decisions,
                       "ordering": "after optional coarse-mesh performance pilot, before concrete/steel catalogs",
                       "single_parameter_changes": True, "shared_trial_time_budgets": True,
                       "remaining_catalogs_required_unless_complete_curve_below5_percent": True})
    return artifact


# Clone the protected future v5 source, whose controlled v3 clone already
# implements120s/25/1800 bounds, strict full-coverage<5%, and8/18 mesh choices.
_source = (PEER / "tune_peer_models_v5.py").read_text(encoding="utf-8")
_footer = 'if __name__ == "__main__":\n    sys.stdout.reconfigure(encoding="utf-8")\n    main()'
if _source.count(_footer) != 1:
    raise RuntimeError("Protected v5 CLI footer changed")
_source = _source.replace(_footer, "")
_changes = [
    ('MODEL_BUILDER_MODULE = "build_peer_models_v4"', 'MODEL_BUILDER_MODULE = "build_peer_models_v6"', 1),
    ('    for name in CONCRETE_MODELS:\n        catalog_variant("concrete_model", name)',
     '    reported_mechanism_log = run_reported_mechanism_pilots(specimen, builder, records, best_active, variant, trials_folder)\n    for name in CONCRETE_MODELS:\n        catalog_variant("concrete_model", name)', 1),
    ('status["mesh_performance_pilot_log"] = mesh_pilot_log.name if mesh_pilot_log else None',
     'status["reported_mechanism_priority_log"] = reported_mechanism_log.name if reported_mechanism_log else None\\n    status["mesh_performance_pilot_log"] = mesh_pilot_log.name if mesh_pilot_log else None', 1),
]
for _before, _after, _count in _changes:
    if _source.count(_before) != _count:
        raise RuntimeError("Protected v5 priority site changed: " + _before)
    _source = _source.replace(_before, _after)
exec(compile(_source, str(Path(__file__)), "exec"), globals())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
