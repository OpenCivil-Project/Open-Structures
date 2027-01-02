"""Coverage audit honoring the user's strict full-curve <5% early-success rule."""
from __future__ import annotations
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import uuid

sys.dont_write_bytecode = True
import audit_peer_material_coverage_v2 as prior
PEER = prior.PEER


def audit(folder, *, preflight=False, campaign_result=None):
    result = campaign_result or {}
    data = prior.audit(folder, preflight=preflight, campaign_result=result)
    verified = None
    name = result.get("best_trial")
    if name and Path(name).name == name:
        model = Path(folder) / "model" / "trials" / name
        for suffix in ("_compact_metrics.json", "_metrics.json"):
            path = model.with_name(model.stem + suffix)
            if path.exists():
                metric = json.loads(path.read_text(encoding="utf-8"))
                if metric.get("complete") and metric.get("curve_error") is not None and metric["curve_error"] < .05:
                    verified = metric
                break
    early = bool(result.get("early_success")) and verified is not None
    data.update(audit_version="audit_peer_material_coverage_v3.py", early_success=early,
                early_success_rule="strict complete chronological force-curve error <5%",
                skip_reason="")
    if early:
        reason = (f"Skipped under the user's <5% full-curve success rule: {name} has "
                  f"complete curve error {100*verified['curve_error']:.6f}%; remaining laws/refinements were not required.")
        data["skip_reason"] = reason
        for materials in data["materials"].values():
            for entry in materials.values():
                if entry["status"] != "attempted":
                    entry["prior_status"] = entry["status"]
                    entry["prior_reason"] = entry["reason"]
                    entry.update(status="skipped_under_user_5_percent_success_rule", reason=reason)
        data["notes"].append("Untried laws remain untried; user-authorized early skips are not material attempts or missing-feature blocks.")
    accepted = {"attempted", "preparation_blocked", "blocked_by_shared_preflight",
                "skipped_under_user_5_percent_success_rule"}
    data["every_material_attempted_blocked_or_user_skipped"] = all(
        entry["status"] in accepted for materials in data["materials"].values() for entry in materials.values())
    data["initial_catalog_requirement_satisfied"] = data["every_material_attempted_blocked_or_user_skipped"]
    return data


def write_specimen_audit(folder, *, preflight=False, campaign_result=None):
    data = audit(folder, preflight=preflight, campaign_result=campaign_result)
    target = PEER / "material_coverage_audits" / (
        Path(folder).name.replace(" ", "_").replace(",", "") + "_v3_" + uuid.uuid4().hex + ".json")
    target.parent.mkdir(exist_ok=True)
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
    return target, data
