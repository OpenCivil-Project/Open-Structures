"""Boundary-resumable IDs15-30 controller using the latest mesh/5% rules."""
from __future__ import annotations

import argparse
import contextlib
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
import tune_peer_models_v5 as tuner
from audit_peer_material_coverage_v3 import write_specimen_audit


def new_json(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-id", type=int, default=15)
    parser.add_argument("--end-id", type=int, default=30)
    args = parser.parse_args()
    if not 15 <= args.start_id <= args.end_id <= 30:
        parser.error("This owner is assigned only IDs15-30")
    if sys.executable.lower() != str(PEER.parents[1] / ".agent" / "runtime312" / "python.exe").lower():
        raise RuntimeError("Use the designated .agent/runtime312/python.exe")
    output_folder = PEER / "parallel_results"
    output_folder.mkdir(exist_ok=True)
    batch_id = uuid.uuid4().hex
    log_path = output_folder / ("rect_batch_a_v2_" + batch_id + ".log")
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
        by_id = {int(row["id"]): row for row in csv.DictReader(stream)}
    print(json.dumps({"event": "started", "owner": "rect_batch_a", "pid": os.getpid(),
                      "ids": list(range(args.start_id, args.end_id + 1)),
                      "tuner": tuner.__name__, "worker": tuner.WORKER.name, "trial_timeout": 120,
                      "max_trials": 25, "specimen_timeout": 1800,
                      "log": str(log_path.relative_to(PEER))}), flush=True)
    with log_path.open("x", encoding="utf-8", newline="\n", buffering=1) as log:
        for sid in range(args.start_id, args.end_id + 1):
            folder = PEER / by_id[sid]["folder"]
            started = time.monotonic()
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                try:
                    result = tuner.tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=120)
                except Exception as exc:
                    result = {"specimen": folder.name, "status": "discarded", "best_model": None,
                              "best_trial": None, "curve_error": None, "energy_error": None,
                              "engine": "opensees", "reason": "Controller exception; no invented error: "
                              + type(exc).__name__ + ": " + str(exc), "elapsed_seconds": time.monotonic() - started}
                try:
                    audit_path, audit = write_specimen_audit(folder, preflight=True, campaign_result=result)
                    result.update(material_coverage_audit=str(audit_path.relative_to(PEER)),
                                  initial_catalog_requirement_satisfied=audit.get("initial_catalog_requirement_satisfied"),
                                  every_material_attempted_or_explicitly_blocked=audit.get("every_material_attempted_or_explicitly_blocked"),
                                  every_material_attempted_blocked_or_user_skipped=audit.get("every_material_attempted_blocked_or_user_skipped"),
                                  catalog_attempts_or_blocks_before_refinement=audit.get("catalog_attempts_or_blocks_before_refinement"),
                                  unattempted_catalog_laws=audit.get("unattempted_catalog_laws"))
                except Exception as exc:
                    result["material_coverage_audit_error"] = type(exc).__name__ + ": " + str(exc)
            queue_path = output_folder / f"id{sid:03d}_{uuid.uuid4().hex}.json"
            new_json(queue_path, {"id": sid, "result": result, "next_id": sid + 1,
                                  "owner": "rect_batch_a", "created_utc": datetime.now(timezone.utc).isoformat()})
            print(json.dumps({"event": "specimen_complete", "id": sid, "status": result["status"],
                              "curve_error": result.get("curve_error"), "energy_error": result.get("energy_error"),
                              "queue": str(queue_path.relative_to(PEER))}), flush=True)
    print(json.dumps({"event": "batch_complete", "owner": "rect_batch_a", "last_id": args.end_id,
                      "pid": os.getpid()}), flush=True)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
