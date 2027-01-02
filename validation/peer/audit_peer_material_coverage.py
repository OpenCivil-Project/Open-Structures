"""Read-only catalog coverage audit; add immutable audit JSON files only.

An attempted worker is a material's initial chance, even if its curve failed.
Preparation, setup failures and native backbones do not count as catalog trials.
Pure optional builder preflight reports actual adapter/source blockers; no solver
or analysis is run. Call write_specimen_audit(folder, campaign_result=result)
after a specimen, or use --ids / --all from the command line.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
ROOT = PEER.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(PEER))
from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS

CATALOGS = {"concrete": list(CONCRETE_MODELS), "steel": list(STEEL_MODELS)}
FIELDS = {"concrete": "concrete_model", "steel": "steel_model"}
CATALOG_CHANGES = {"baseline", "existing_baseline", "concrete_model", "steel_model"}


def boolean(value):
    return value is True or str(value).strip().lower() in {"true", "1"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def feature_hashes():
    output = {}
    for name in ("SOFTWARE_FEATURES.md", "MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md"):
        raw = (PEER / name).read_bytes()
        if not raw.strip():
            raise ValueError("Empty feature prerequisite: " + name)
        raw.decode("utf-8")
        output[name] = hashlib.sha256(raw).hexdigest()
    return output


def metrics_for(path):
    for suffix in ("_compact_metrics.json", "_metrics.json"):
        candidate = path.with_name(path.stem + suffix)
        if candidate.exists():
            try:
                return read_json(candidate), candidate.name
            except json.JSONDecodeError:
                return None, candidate.name + " (write in progress)"
    return None, None


def trial_events(folder):
    """Use logs first; recover unlogged completed/prepared files without writes."""
    trials = folder / "model" / "trials"
    path = trials / "trials_log.csv"
    rows = []
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    paths = {row["trial"]: trials / row["trial"] for row in rows}
    paths.update({model.name: model for model in trials.glob("*.mf")})
    by_name = {row["trial"]: row for row in rows}
    ordered = [row["trial"] for row in rows]
    ordered.extend(name for name in sorted(paths) if name not in by_name)
    output = []
    for name in ordered:
        model, row = paths[name], by_name.get(name, {})
        data = read_json(model) if model.exists() else {}
        validation = data.get("peer_validation") or {}
        params = (json.loads(row["parameters_json"]) if row.get("parameters_json")
                  else validation.get("trial_parameters") or {})
        metric, metric_name = metrics_for(model)
        reason = str(row.get("reason") or (metric or {}).get("reason") or "")
        attempted = (boolean(row["analysis_attempted"]) if "analysis_attempted" in row
                     else boolean((metric or {}).get("analysis_attempted", metric is not None)))
        complete = (boolean(row["complete"]) if "complete" in row
                    else boolean((metric or {}).get("complete", False)))
        engine = (data.get("info") or {}).get("analysis_engine")
        native = str(engine).lower() == "native" or name.startswith("native_")
        setup_failure = any(term in reason.lower() for term in
                            ("no module named", "modulenotfounderror", "importerror",
                             "worker exited") if term != "worker exited")
        changed = row.get("changed_parameter") or validation.get("changed_parameter") or "existing_baseline"
        if attempted and not setup_failure:
            state = "attempted"
        elif setup_failure:
            state = "setup_failed"
        elif "preflight failed" in reason.lower():
            state = "preparation_blocked"
        elif reason and not attempted:
            state = "prepared_not_analyzed"
        else:
            state = "prepared_awaiting_result"
        output.append({
            "trial": name, "log_order": len(output) + 1, "logged": bool(row),
            "analysis_attempted": attempted, "qualifying_catalog_attempt": attempted and not setup_failure and not native,
            "complete": complete, "state": state, "reason": reason,
            "changed_parameter": changed, "parent_trial": row.get("parent_trial") or validation.get("parent_trial") or "",
            "concrete_model": params.get("concrete_model"), "steel_model": params.get("steel_model"),
            "engine": "native" if native else (engine or ("opensees" if params.get("concrete_model") else "unknown")),
            "elapsed_seconds": (metric or {}).get("elapsed_seconds"),
            "cumulative_specimen_seconds": float(row.get("cumulative_specimen_seconds") or 0),
            "metrics_file": metric_name,
        })
    return output, len(rows)


def pure_preflight(folder):
    """Find shared prerequisites using the current builder, without analyses."""
    import build_peer_models_v2 as builder
    try:
        spec = builder.load_specimen(folder)
        builder.build_model(folder, builder.parameter_defaults(spec))
        return {"status": "ready", "reason": "", "native_candidate": False}
    except (ValueError, FileNotFoundError) as exc:
        return {"status": getattr(exc, "status", type(exc).__name__),
                "reason": str(exc), "native_candidate": bool(getattr(exc, "native_candidate", False)),
                "scope": "automatic OpenSees model builder; not a software-wide missing-feature claim"}


def audit(folder, *, preflight=True, campaign_result=None):
    folder = Path(folder).resolve()
    if folder.parent != PEER:
        raise ValueError("Specimen must be directly under validation/peer")
    features = feature_hashes()
    events, logged_rows = trial_events(folder)
    gate = pure_preflight(folder) if preflight else {"status": "not_checked", "reason": ""}
    result = campaign_result or {}
    elapsed = max([event["cumulative_specimen_seconds"] for event in events]
                  + [float(result.get("specimen_elapsed_seconds") or result.get("elapsed_seconds") or 0)])
    remaining_trials = max(0, 25 - max(logged_rows, int(result.get("trial_count") or result.get("trials") or 0)))
    remaining_time = max(0.0, 1800 - elapsed)
    materials = {}
    for kind, catalog in CATALOGS.items():
        field = FIELDS[kind]
        materials[kind] = {}
        for law in catalog:
            relevant = [event for event in events if event[field] == law and event["engine"] != "native"]
            attempted = [event for event in relevant if event["qualifying_catalog_attempt"]]
            blocked = [event for event in relevant if event["state"] == "preparation_blocked"
                       and event["changed_parameter"] in {field, "baseline", "existing_baseline"}]
            prepared = [event for event in relevant if not event["analysis_attempted"]]
            if attempted:
                status, reason = "attempted", ""
            elif blocked:
                status, reason = "preparation_blocked", blocked[-1]["reason"]
            elif gate["status"] not in {"ready", "not_checked"}:
                status = "blocked_by_shared_preflight"
                reason = (gate["status"] + ": " + gate["reason"]
                          + "; this is the existing automatic adapter's shared gate, not an invented law-specific prerequisite")
            elif prepared:
                status, reason = "prepared_not_attempted", prepared[-1]["reason"] or "Prepared model has no completed worker/log evidence yet"
            elif remaining_trials <= 0:
                status, reason = "not_attempted_budget_exhausted", "All 25 total trial rows are already counted, including legacy preparation/setup failures"
            elif remaining_time <= 0:
                status, reason = "not_attempted_budget_exhausted", "The recorded cumulative specimen time has reached 1800 seconds"
            else:
                status, reason = "not_attempted", "No catalog worker attempt is present in the current trial evidence"
            materials[kind][law] = {
                "status": status, "reason": reason, "attempted_trials": [event["trial"] for event in attempted],
                "completed_trials": [event["trial"] for event in attempted if event["complete"]],
                "preparation_trials": [event["trial"] for event in prepared],
                "setup_failure_trials": [event["trial"] for event in relevant if event["state"] == "setup_failed"],
            }
    seen = {"concrete": set(), "steel": set()}
    first_refinement = None
    for event in events:
        if not event["qualifying_catalog_attempt"]:
            continue
        if event["changed_parameter"] not in CATALOG_CHANGES and first_refinement is None:
            missing = {kind: [law for law in CATALOGS[kind] if law not in seen[kind]] for kind in CATALOGS}
            first_refinement = {"trial": event["trial"], "changed_parameter": event["changed_parameter"],
                                "catalog_laws_not_yet_attempted": missing}
        for kind, field in FIELDS.items():
            if event[field] in CATALOGS[kind]:
                seen[kind].add(event[field])
    missing = {kind: [law for law, entry in materials[kind].items() if entry["status"] != "attempted"] for kind in CATALOGS}
    ready_missing_count = sum(len(names) for names in missing.values()) if gate["status"] == "ready" else None
    if ready_missing_count and all(not seen[kind] for kind in CATALOGS):
        ready_missing_count -= 1  # One baseline attempts one concrete and one steel.
    return {
        "specimen": folder.name, "created_utc": datetime.now(timezone.utc).isoformat(),
        "catalog": CATALOGS, "materials": materials, "shared_preflight": gate,
        "all_catalog_materials_attempted": all(not names for names in missing.values()),
        "unattempted_catalog_laws": missing, "first_refinement": first_refinement,
        "catalog_complete_before_refinement": (not first_refinement or
            all(not names for names in first_refinement["catalog_laws_not_yet_attempted"].values())),
        "logged_trial_rows": logged_rows, "prepared_or_result_model_count": len(events),
        "remaining_trial_budget": remaining_trials, "recorded_elapsed_seconds": elapsed,
        "remaining_time_seconds": remaining_time, "missing_ready_catalog_attempts": ready_missing_count,
        "initial_pass_timeout_seconds": 90,
        "initial_pass_minimum_trials_without_legacy": len(CONCRETE_MODELS) + len(STEEL_MODELS) - 1,
        "feature_sources_sha256": features, "trial_evidence": events,
        "notes": ["An incomplete/convergence-failed material analysis still counts as an initial material chance.",
                  "Setup/import failures and unrun preparatory models consume the user's trial budget but do not count as material chances.",
                  "Native FiberSection uses native Takeda/backbones and does not emit the OpenSees catalog laws.",
                  "Blocked-law reasons refer to measured source and the current adapter; no missing values or curve errors are invented."],
    }


def write_specimen_audit(folder, *, preflight=True, campaign_result=None):
    data = audit(folder, preflight=preflight, campaign_result=campaign_result)
    output_folder = PEER / "material_coverage_audits"
    output_folder.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_name = Path(folder).name.replace(" ", "_").replace(",", "")
    target = output_folder / (safe_name + "_" + stamp + ".json")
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
    chosen = {int(value) for value in args.ids} if args.ids else {int(row["id"]) for row in entries}
    for row in entries:
        if int(row["id"]) not in chosen:
            continue
        path, data = write_specimen_audit(PEER / row["folder"], preflight=not args.no_preflight)
        print(json.dumps({"id": int(row["id"]), "audit": str(path.relative_to(PEER)),
                          "complete": data["all_catalog_materials_attempted"],
                          "unattempted": data["unattempted_catalog_laws"],
                          "preflight": data["shared_preflight"]["status"],
                          "remaining_trials": data["remaining_trial_budget"]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
