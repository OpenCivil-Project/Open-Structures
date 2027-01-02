"""One specimen, compact add-only result/log; never writes global campaign state."""
from __future__ import annotations
import argparse
import contextlib
import csv
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import re
import sys
import time

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
ROOT = PEER.parents[1]
RUNTIME = ROOT / ".agent" / "runtime312" / "python.exe"
sys.path.insert(0, str(PEER))
from peer_owned_processes import Mutex


def new_json(path, value):
    path = Path(path).resolve()
    if not path.is_relative_to(PEER):
        raise ValueError("Output must remain under validation/peer")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")


def folder_for(specimen_id):
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
        entries = list(csv.DictReader(handle))
    entry = next(row for row in entries if int(row["id"]) == specimen_id)
    return PEER / entry["folder"]


def metadata_type(folder):
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    match = re.search(r"^Type:[ \t]*([^\n]+)", text, re.M)
    return match.group(1).strip().lower() if match else "unspecified"


def native_fallback(folder, result, circular_adapter=None):
    if metadata_type(folder) == "rectangular":
        native = importlib.import_module("tune_peer_native")
    elif circular_adapter:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", circular_adapter):
            raise ValueError("Native adapter must be a reviewed local module name")
        if not (PEER / (circular_adapter + ".py")).is_file():
            raise FileNotFoundError("Reviewed circular native adapter is not ready")
        native = importlib.import_module(circular_adapter)
        if not getattr(native, "CIRCULAR_PARAMETER_MAPPING_REVIEWED", False):
            raise ValueError("Circular native adapter has no reviewed shape-specific parameter mapping")
    else:
        result = dict(result)
        result["status"] = "needs_native_route"
        result["reason"] = (str(result.get("reason", "")) +
            "; native custom fibers/circular confinement exist, but this controller has no reviewed circular/nonrectangular native tuner adapter configured; no rectangular parameter mapping substituted")
        return result
    return native.tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=120, prior_status=result)


def recover_completed(folder, reason):
    """Retain an actual full-curve result after a controller failure; no analyses."""
    from peer_metrics_v2 import rank
    from tune_peer_models_v3 import copy_best
    records = []
    trials = folder / "model" / "trials"
    for path in trials.glob("*.mf"):
        for suffix in ("_compact_metrics.json", "_metrics.json"):
            metric_path = path.with_name(path.stem + suffix)
            if not metric_path.exists():
                continue
            try:
                metrics = json.loads(metric_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                break
            if metrics.get("complete") and metrics.get("curve_error") is not None:
                records.append((path, metrics))
            break
    count, elapsed = 0, 0.0
    log = trials / "trials_log.csv"
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        count = len({row["trial"] for row in rows} | {path.name for path in trials.glob("*.mf")})
        elapsed = max((float(row.get("cumulative_specimen_seconds") or 0) for row in rows), default=0.0)
    result = {"status": "discarded", "curve_error": None, "energy_error": None, "reason": reason,
              "trial_count": count, "elapsed_seconds": elapsed, "remaining_trial_budget": max(0, 25-count),
              "remaining_time_seconds": max(0.0, 1800-elapsed)}
    if records:
        path, metric = min(records, key=lambda record: rank(record[1]))
        result.update(status="kept" if metric["curve_error"] <= 0.2 else "discarded",
                      curve_error=metric["curve_error"], energy_error=metric.get("energy_error"),
                      best_trial=path.name, best_model=copy_best(path, folder / "model").name,
                      energy_reason=metric.get("energy_reason", ""))
        result["reason"] += "; retained the best actual completed curve"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", type=int, required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--run-token", required=True)
    parser.add_argument("--blas-threads", type=int, default=1)
    parser.add_argument("--native-circular-adapter")
    args = parser.parse_args()
    if not 1 <= args.id <= 416 or args.blas_threads < 1:
        raise ValueError("Invalid specimen ID or numeric thread budget")
    # Child dictionary in the coordinator and inherited worker environment;
    # no shell prefixes, no affinity or priority restrictions.
    for key in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[key] = str(args.blas_threads)
    output = Path(args.output).resolve()
    if not output.is_relative_to(PEER) or output.exists():
        raise ValueError("Result must be a new file within validation/peer")
    folder = folder_for(args.id)
    output.parent.mkdir(parents=True, exist_ok=True)
    log_path = output.with_name(output.stem + "_log.txt")
    started = time.monotonic()
    mutex = Mutex("Specimen_" + str(args.id))
    try:
        with log_path.open("x", encoding="utf-8", buffering=1) as log, \
                contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            try:
                tuner = importlib.import_module("tune_peer_models_v3")
                tuner.WORKER = PEER / "run_peer_trial_compact_v3.py"
                result = tuner.tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=120)
                if result.get("status") == "needs_native_route":
                    result = native_fallback(folder, result, args.native_circular_adapter)
            except Exception as exc:
                result = recover_completed(folder, "Controller exception: " + type(exc).__name__ + ": " + str(exc))
                if result["curve_error"] is None:
                    result["status"] = "needs_native_route"
            audit_path, audit_error = None, None
            try:
                from audit_peer_material_coverage_v2 import write_specimen_audit
                audit_path, audit = write_specimen_audit(folder, campaign_result=result)
                print("MATERIAL_COVERAGE", audit["every_material_attempted_or_explicitly_blocked"], audit["unattempted_catalog_laws"], flush=True)
            except Exception as exc:
                audit_error = type(exc).__name__ + ": " + str(exc)
            new_json(output, {"id": args.id, "folder": folder.name, "run_token": args.run_token,
                             "created_utc": datetime.now(timezone.utc).isoformat(), "result": result,
                             "controller_seconds": time.monotonic()-started, "controller_pid": os.getpid(),
                             "catalog_audit": str(audit_path.relative_to(PEER)) if audit_path else None,
                             "catalog_audit_error": audit_error, "log": str(log_path.relative_to(PEER))})
    finally:
        mutex.close()


if __name__ == "__main__":
    main()
