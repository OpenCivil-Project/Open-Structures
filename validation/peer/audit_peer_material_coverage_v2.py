"""Coverage audit adapter including unlogged legacy trials in shared budgets."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
import audit_peer_material_coverage as original

CATALOGS = original.CATALOGS
FIELDS = original.FIELDS


def audit(folder, *, preflight=True, campaign_result=None):
    data = original.audit(folder, preflight=preflight, campaign_result=campaign_result)
    result = campaign_result or {}
    events = data["trial_evidence"]
    prior_slots = max(data["logged_trial_rows"], len(events),
                      int(result.get("trial_count") or result.get("trials") or 0))
    prior_seconds = max(data["recorded_elapsed_seconds"],
                        sum(float(event["elapsed_seconds"] or 0) for event in events))
    data.update(total_trial_slots_including_unlogged_models=prior_slots,
                remaining_trial_budget=max(0, 25 - prior_slots),
                recorded_elapsed_seconds=prior_seconds,
                remaining_time_seconds=max(0.0, 1800 - prior_seconds),
                audit_version="audit_peer_material_coverage_v2.py")
    accounted_statuses = {"attempted", "preparation_blocked", "blocked_by_shared_preflight"}
    for kind, materials in data["materials"].items():
        for law, entry in materials.items():
            if entry["status"] not in {"not_attempted", "not_attempted_budget_exhausted"}:
                continue
            if data["remaining_trial_budget"] <= 0:
                entry.update(status="not_attempted_budget_exhausted",
                             reason="All 25 trial slots are counted, including logged rows and unlogged preserved model files")
            elif data["remaining_time_seconds"] <= 0:
                entry.update(status="not_attempted_budget_exhausted",
                             reason="Cumulative recorded specimen analysis/time evidence has reached 1800 seconds")
    data["every_material_attempted_or_explicitly_blocked"] = all(
        entry["status"] in accounted_statuses for materials in data["materials"].values()
        for entry in materials.values())
    data["all_runnable_materials_attempted"] = data["every_material_attempted_or_explicitly_blocked"]
    first = data["first_refinement"]
    missing_at_refinement = {"concrete": [], "steel": []}
    if first:
        seen = {kind: set() for kind in CATALOGS}
        for event in events:
            if event["trial"] == first["trial"]:
                break
            for kind, field in FIELDS.items():
                if event["qualifying_catalog_attempt"] or (
                    event["state"] == "preparation_blocked"
                    and event["changed_parameter"] in {field, "baseline", "existing_baseline"}
                ):
                    if event[field] in CATALOGS[kind]:
                        seen[kind].add(event[field])
        missing_at_refinement = {kind: [law for law in CATALOGS[kind] if law not in seen[kind]]
                                 for kind in CATALOGS}
    data["runnable_laws_unaccounted_for_before_first_refinement"] = missing_at_refinement
    data["catalog_attempts_or_blocks_before_refinement"] = all(
        not values for values in missing_at_refinement.values())
    return data


def write_specimen_audit(folder, *, preflight=True, campaign_result=None):
    data = audit(folder, preflight=preflight, campaign_result=campaign_result)
    output_folder = PEER / "material_coverage_audits"
    output_folder.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_name = Path(folder).name.replace(" ", "_").replace(",", "")
    target = output_folder / (safe_name + "_v2_" + stamp + ".json")
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
    return target, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--ids", type=int, nargs="+")
    selector.add_argument("--all", action="store_true")
    parser.add_argument("--no-preflight", action="store_true")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
        entries = list(csv.DictReader(handle))
    chosen = set(args.ids) if args.ids else {int(row["id"]) for row in entries}
    for row in entries:
        if int(row["id"]) not in chosen:
            continue
        path, data = write_specimen_audit(PEER / row["folder"], preflight=not args.no_preflight)
        print(json.dumps({"id": int(row["id"]), "audit": str(path.relative_to(PEER)),
                          "complete": data["all_catalog_materials_attempted"],
                          "accounted_for": data["every_material_attempted_or_explicitly_blocked"],
                          "before_refinement": data["catalog_attempts_or_blocks_before_refinement"],
                          "unattempted": data["unattempted_catalog_laws"],
                          "preflight": data["shared_preflight"]["status"],
                          "remaining_trials": data["remaining_trial_budget"],
                          "elapsed_seconds": data["recorded_elapsed_seconds"]},
                         ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
