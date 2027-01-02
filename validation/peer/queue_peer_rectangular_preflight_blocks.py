"""Queue immutable both-route rectangular blockers without starting analyses.

Uses saved v3 preflight gates only. Actual trials, metrics, curves, active
controller logs, native-ready models and allocated active IDs are excluded.
The root progress monitor owns status/summary/handoff updates.
"""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_owned_processes import Mutex
from peer_campaign_status_v2 import load

EXCLUDED = set(range(1, 16)) | {33, 40}
CATALOGS = {
    "concrete": ["Concrete04", "Concrete01", "Concrete02", "ConcreteCM", "Concrete06", "ConcreteD", "Concrete07"],
    "steel": ["ReinforcingSteel", "Steel02", "Steel01", "Steel4", "SteelMPF", "Hardening", "ElasticPP", "Hysteretic"],
}
ALLOW_ORDINARY = {"opensees_route_limit", "measured_input_missing", "source_data_incomplete"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def snapshot_state():
    for attempt in range(30):
        try:
            return load()
        except (json.JSONDecodeError, FileNotFoundError):
            if attempt == 29:
                raise
            time.sleep(.1)


def new_json(path, value):
    path = Path(path).resolve()
    if not path.is_relative_to(PEER):
        raise ValueError("Output escapes validation/peer")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")


def source_hashes(folder):
    return {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
            for name in ("metadata.txt", "force_displacement.txt")}


def saved_gates(record):
    if record.get("status") != "blocked" or record.get("analysis_performed") is not False or record.get("prepared_model"):
        return None
    gates = record.get("input_gate_results") or []
    ordinary = [gate for gate in gates if gate.get("route") == "ordinary_opensees_v3"
                and gate.get("status") in ALLOW_ORDINARY and gate.get("reason")]
    native = [gate for gate in gates if str(gate.get("route", "")).startswith("native_")
              and gate.get("status") == "route_or_input_blocked" and gate.get("reason")]
    if len(ordinary) != 1:
        return None
    if ordinary[0]["status"] == "source_data_incomplete":
        return gates  # Missing experiment is a shared data gate, not an invented native attempt.
    return gates if len(native) == 1 else None


def evidence(folder, sid):
    trials = folder / "model" / "trials"
    models = list(trials.glob("*.mf"))
    rows = []
    log = trials / "trials_log.csv"
    if log.exists():
        with log.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    if any(str(row.get("analysis_attempted", "")).lower() in {"true", "1"} for row in rows):
        return "actual analysis is recorded in trials_log.csv", 0
    if any("preflight failed" in str(row.get("reason", "")).lower() for row in rows):
        return "actual parameter-trial preflight is recorded; budget/result selection must handle it", 0
    if any(trials.glob("*_metrics.json")) or any(trials.glob("*_curve.csv")):
        return "actual/incomplete trial metric or curve exists; budget/result selection must handle it", 0
    if any(path.name != "baseline_000.mf" for path in models):
        return "nonlegacy trial model exists; ongoing/preparatory trial requires ordinary result handling", 0
    # A READY v3 model and a blocked record cannot both be silently trusted.
    if (folder / "model" / "PEER_MODEL_prepared_v3.mf").exists():
        return "prepared v3 model exists; do not bulk-discard a ready model", 0
    queue = PEER / "parallel_results"
    if any(queue.glob(f"id{sid:03d}_*.json")):
        return "a compact result is already queued", 0
    for path in queue.glob(f"id{sid:03d}_*_log.txt"):
        result_path = path.with_name(path.name[:-8] + ".json")
        if not result_path.exists():
            return "an active or interrupted controller log exists; ordinary result handling required", 0
    count = len({row.get("trial") for row in rows} | {path.name for path in models})
    return None, count


def block_reason(gates):
    details = "; ".join(gate["route"] + " [" + gate["status"] + "]: " + gate["reason"] for gate in gates)
    return ("Saved source/model-input preflight blocked both current routes. " + details +
            ". No analysis or model error measured. These are source/prerequisite/current-helper mapping gates, "
            "not a claim that the corresponding feature is absent from OpenCivil.")


def write_audit(sid, folder, gates, reason, hashes, preflight_sha, batch):
    stamp = datetime.now(timezone.utc).isoformat()
    target = PEER / "material_coverage_audits" / f"id{sid:03d}_saved_gate_{uuid.uuid4().hex}.json"
    materials = {
        kind: {law: {"status": "blocked_by_saved_shared_preflight", "reason": reason,
                     "attempted_trials": [], "completed_trials": []} for law in laws}
        for kind, laws in CATALOGS.items()
    }
    new_json(target, {"id": sid, "specimen": folder.name, "created_utc": stamp,
                      "analysis_performed": False, "all_catalog_materials_attempted": False,
                      "every_material_attempted_or_explicitly_blocked": True, "materials": materials,
                      "shared_saved_preflight_gates": gates, "source_hashes": hashes,
                      "preflight_sha256": preflight_sha, "batch": batch,
                      "notes": ["The same measured source/geometry/loading gate blocks every catalog law before an analysis.",
                                "Native custom fibers/backbones exist; their current source mapping is separately recorded.",
                                "No law-specific measurement, force error or energy error is invented."]})
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    preparation = PEER / "PREPARED_MODELS_v3.json"
    all_records = read_json(preparation)
    if all_records.get("analysis_performed") is not False or len(all_records["results"]) != 416:
        raise ValueError("Saved preflight aggregate is not the complete no-analysis416 preparation")
    batch = uuid.uuid4().hex
    report = {"batch": batch, "created_utc": datetime.now(timezone.utc).isoformat(),
              "preparation_sha256": hashlib.sha256(preparation.read_bytes()).hexdigest(),
              "range": [1, 253], "excluded_ids": sorted(EXCLUDED), "analysis_performed": False,
              "queued": [], "skipped": [], "mode": "run" if args.run else "dry"}
    for record in all_records["results"]:
        sid = int(record["id"])
        if sid > 253 or record.get("status") != "blocked":
            continue
        if sid in EXCLUDED:
            report["skipped"].append({"id": sid, "reason": "explicit active/allocated exclusion"})
            continue
        if snapshot_state()["specimens"][str(sid)]["status"] in {"kept", "discarded"}:
            report["skipped"].append({"id": sid, "reason": "already terminal in status overlay"})
            continue
        folder = PEER / record["folder"]
        preflight = folder / "model" / "PEER_PREFLIGHT_v3.json"
        saved = read_json(preflight)
        if any(saved.get(key) != record.get(key) for key in
               ("id", "folder", "status", "prepared_model", "analysis_performed", "input_gate_results")):
            raise ValueError("Immutable aggregate/per-specimen preflight mismatch for ID" + str(sid))
        gates = saved_gates(saved)
        if gates is None:
            report["skipped"].append({"id": sid, "reason": "saved record does not establish both-route/shared-source blocker"})
            continue
        try:
            mutex = Mutex("Specimen_" + str(sid))
        except RuntimeError:
            report["skipped"].append({"id": sid, "reason": "specimen controller mutex is active"})
            continue
        try:
            why, count = evidence(folder, sid)
            if why:
                report["skipped"].append({"id": sid, "reason": why})
                continue
            hashes = source_hashes(folder)
            reason = block_reason(gates)
            if not args.run:
                report["queued"].append({"id": sid, "reason": reason})
                continue
            preflight_sha = hashlib.sha256(preflight.read_bytes()).hexdigest()
            audit = write_audit(sid, folder, gates, reason, hashes, preflight_sha, batch)
            if source_hashes(folder) != hashes:
                raise ValueError("Source changed during saved-gate audit; no result queued")
            why, latest_count = evidence(folder, sid)
            if why:
                report["skipped"].append({"id": sid, "reason": "final eligibility changed: " + why})
                continue
            target = PEER / "parallel_results" / f"id{sid:03d}_{uuid.uuid4().hex}.json"
            result = {"status": "discarded", "curve_error": None, "energy_error": None,
                      "best_model": None, "best_trial": None, "trial_count": latest_count,
                      "elapsed_seconds": 0.0, "specimen_elapsed_seconds": 0.0,
                      "remaining_trial_budget": max(0, 25-latest_count), "remaining_time_seconds": 1800.0,
                      "reason": reason, "engine": "source_preflight", "route": "both_saved_v3_routes_blocked",
                      "analysis_performed": False, "source_hashes": hashes}
            new_json(target, {"id": sid, "result": result, "next_id": sid+1, "owner": "queue_controller",
                              "created_utc": datetime.now(timezone.utc).isoformat(), "batch": batch,
                              "catalog_audit": str(audit.relative_to(PEER)),
                              "saved_preflight": str(preflight.relative_to(PEER)), "preflight_sha256": preflight_sha})
            report["queued"].append({"id": sid, "result": str(target.relative_to(PEER)),
                                     "audit": str(audit.relative_to(PEER)), "reason": reason})
            print("QUEUED_BLOCKER", sid, flush=True)
        finally:
            mutex.close()
    target = PEER / "preflight_block_queue_runs" / ("batch_" + batch + ".json")
    if args.run:
        new_json(target, report)
    print(json.dumps({"queued": len(report["queued"]), "skipped": len(report["skipped"]),
                      "ids": [row["id"] for row in report["queued"]],
                      "report": str(target.relative_to(PEER)) if args.run else None}, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
