"""Run native OpenCivil trials, changing one recorded model parameter at a time.

Source measurements are immutable. Trial files/results are never overwritten.
The objective is max(full-path normalized force RMSE, closed-cycle energy error).
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
RUNTIME = REPOSITORY / ".agent" / "runtime312" / "python.exe"
WORKER = PEER / "run_peer_trial.py"
sys.path.insert(0, str(PEER))
sys.path.insert(0, str(REPOSITORY))

from build_peer_models import SpecimenBuildError, build_model, load_specimen, parameter_defaults, write_new_json
from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS


FIELDS = [
    "trial", "parent_trial", "changed_parameter", "changed_value", "parameters_json",
    "parameters_sha256", "complete", "curve_error_percent", "energy_error_percent",
    "objective_percent", "experiment_energy_J", "model_energy_J", "closed_cycles",
    "coverage", "accepted_steps", "relaxed_steps", "elapsed_seconds", "reason",
]


def canonical(params):
    return json.dumps(params, sort_keys=True, separators=(",", ":"), allow_nan=False)


def parameter_signature(params):
    return hashlib.sha256(canonical(params).encode("utf-8")).hexdigest()


def parameter_differences(a, b, prefix=""):
    differences = []
    for key in sorted(set(a) | set(b)):
        name = prefix + key
        if isinstance(a.get(key), dict) and isinstance(b.get(key), dict):
            differences.extend(parameter_differences(a[key], b[key], name + "."))
        elif a.get(key) != b.get(key):
            differences.append(name)
    return differences


def change_parameter(params, name, value):
    changed = copy.deepcopy(params)
    parts = name.split(".")
    target = changed
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = value
    differences = parameter_differences(params, changed)
    if differences != [name]:
        raise ValueError("A trial must change exactly one parameter: " + repr(differences))
    return changed


def read_metrics(path):
    target = path.with_name(path.stem + "_metrics.json")
    return json.loads(target.read_text(encoding="utf-8")) if target.exists() else None


def run_worker(path, timeout):
    started = time.monotonic()
    process = subprocess.Popen(
        [str(RUNTIME), "-B", str(WORKER), str(path)],
        cwd=str(REPOSITORY), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    timed_out = False
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        output, _ = process.communicate()
    metrics = read_metrics(path)
    if metrics is None:
        metrics = {
            "model": path.name, "complete": False,
            "reason": f"Trial exceeded {timeout:g} seconds; terminated without a complete curve" if timed_out else f"Worker exit {process.returncode} without metrics",
            "elapsed_seconds": time.monotonic() - started,
        }
        write_new_json(path.with_name(path.stem + "_metrics.json"), metrics)
        if output.strip():
            with path.with_name(path.stem + "_worker_exit.txt").open("x", encoding="utf-8") as handle:
                handle.write(output)
    return metrics


def log_row(path, params, metrics, parent="", changed="baseline", value=""):
    row = {
        "trial": path.name, "parent_trial": parent, "changed_parameter": changed,
        "changed_value": json.dumps(value, sort_keys=True, allow_nan=False),
        "parameters_json": canonical(params), "parameters_sha256": parameter_signature(params),
        "complete": str(bool(metrics.get("complete", False))).lower(),
        "elapsed_seconds": metrics.get("elapsed_seconds", ""), "reason": metrics.get("reason", ""),
    }
    for key in ("curve_error", "energy_error", "objective"):
        row[key + "_percent"] = 100 * metrics[key] if key in metrics else ""
    for key in ("experiment_energy_J", "model_energy_J", "closed_cycles", "coverage", "accepted_steps", "relaxed_steps"):
        row[key] = metrics.get(key, "")
    return row


def append_log(log, row):
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            if next(csv.reader(handle), None) != FIELDS:
                raise ValueError("Existing trials_log.csv has an unknown schema; preserved")
        mode = "a"
    else:
        mode = "x"
    with log.open(mode, encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        if mode == "x":
            writer.writeheader()
        writer.writerow(row)
        handle.flush()


def next_trial_path(folder):
    for index in range(1, 100000):
        path = folder / f"trial_{index:04d}.mf"
        if not path.exists() and not any(folder.glob(path.stem + "_*")):
            return path
    raise RuntimeError("No unused trial name")


def copy_final(path, model_folder):
    raw = path.read_bytes()
    for index in range(1, 100000):
        name = "peer_best.mf" if index == 1 else f"peer_best_{index:04d}.mf"
        target = model_folder / name
        if target.exists():
            if target.read_bytes() == raw:
                return target
            continue
        with target.open("xb") as handle:
            handle.write(raw)
        return target
    raise RuntimeError("No unused final-model name")


def write_status(model_folder, status):
    for index in range(1, 100000):
        path = model_folder / f"tuning_status_{index:04d}.json"
        if not path.exists():
            write_new_json(path, status)
            return path
    raise RuntimeError("No unused status name")


def tune(folder, max_trials=40, timeout=120, rounds=2, catalog_only=False):
    folder = Path(folder).resolve()
    if folder.parent != PEER:
        raise ValueError("Only direct PEER specimen folders may be tuned")
    model_folder = folder / "model"
    trials_folder = model_folder / "trials"
    trials_folder.mkdir(parents=True, exist_ok=True)
    log = trials_folder / "trials_log.csv"
    try:
        spec = load_specimen(folder)
    except (SpecimenBuildError, FileNotFoundError) as exc:
        status = {"specimen": folder.name, "status": "discarded", "reason": str(exc), "best_model": None, "curve_error": None, "energy_error": None, "trials": 0}
        if not log.exists():
            with log.open("x", encoding="utf-8", newline="") as handle:
                csv.DictWriter(handle, fieldnames=FIELDS).writeheader()
        write_status(model_folder, status)
        print(json.dumps(status, ensure_ascii=False), flush=True)
        return status

    logged = set()
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            logged = {row["trial"] for row in csv.DictReader(handle)}
    records = []
    pending = []
    for path in sorted(trials_folder.glob("*.mf")):
        data = json.loads(path.read_text(encoding="utf-8"))
        params = (data.get("peer_validation") or {}).get("trial_parameters")
        if params is None:
            raise ValueError("Existing trial lacks recorded parameters; preserved: " + str(path))
        metrics = read_metrics(path)
        if metrics is None:
            if path.with_name(path.stem + "_solver.log").exists():
                raise RuntimeError("Existing analysis is pending/incomplete; do not rerun: " + str(path))
            pending.append((path, params))
            continue
        row = log_row(path, params, metrics, changed="existing_baseline")
        if path.name not in logged:
            append_log(log, row)
            logged.add(path.name)
        records.append((path, params, metrics))

    def objective(record):
        metric = record[2]
        return metric.get("objective", math.inf) if metric.get("complete") else math.inf

    best = min(records, key=objective) if records else None
    seen = {parameter_signature(params) for _, params, metrics in records if metrics.get("complete")}
    failed_seen = {parameter_signature(params) for _, params, metrics in records if not metrics.get("complete")}
    count = len(records)

    def evaluate(params, parent="", changed="baseline", value="", path=None, retry=False):
        nonlocal best, count
        if count >= max_trials:
            return False
        signature = parameter_signature(params)
        if signature in seen or (signature in failed_seen and not retry):
            return False
        path = path or next_trial_path(trials_folder)
        if not path.exists():
            data = build_model(folder, params)
            data["peer_validation"]["parent_trial"] = parent
            data["peer_validation"]["changed_parameter"] = changed
            data["peer_validation"]["changed_value"] = value
            write_new_json(path, data)
        print(f"TRIAL {folder.name} {path.name} parent={parent} {changed}={value}", flush=True)
        metrics = run_worker(path, timeout)
        append_log(log, log_row(path, params, metrics, parent, changed, value))
        record = (path, params, metrics)
        records.append(record)
        count += 1
        (seen if metrics.get("complete") else failed_seen).add(signature)
        if best is None or objective(record) < objective(best):
            best = record
        print(f"RESULT {folder.name} {path.name}: {json.dumps(metrics, ensure_ascii=False)}", flush=True)
        return True

    for path, params in pending:
        evaluate(params, path=path, retry=True)
    if not records:
        evaluate(parameter_defaults(spec))
    if best is None:
        raise RuntimeError("No baseline trial evaluated")

    def from_best(name, value):
        params = best[1]
        try:
            changed = change_parameter(params, name, value)
        except ValueError as exc:
            if "exactly one" in str(exc):
                return False
            raise
        if name == "n_int_pts" and changed["integration"] != "Lobatto":
            return False  # HingeRadau ignores n_int_pts.
        if name.startswith("slip_") and not changed["bar_slip"]:
            return False
        return evaluate(changed, best[0].name, name, value)

    # Every available concrete and steel catalog type is tried independently.
    for name in CONCRETE_MODELS:
        from_best("concrete_model", name)
    for name in STEEL_MODELS:
        from_best("steel_model", name)

    if not catalog_only:
        for iteration in range(rounds):
            schedule = [
                ("bar_slip", [True, False]),
                ("shear_spring", [True, False]),
                ("concrete_popovics_r", [1.5, 2.0, 3.0, 4.0]),
                ("rho_s_scale", [0.6, 0.8, 1.0, 1.2, 1.4]),
                ("integration", ["Lobatto", "HingeRadau"]),
                ("n_int_pts", [3, 5, 7]),
                ("fiber_size_ratio", [12, 16, 24]),
                ("eps_c0", [0.0015, 0.002, 0.0025]),
                ("eps_cu", [0.0035, 0.005, 0.008]),
                ("steel_E", [180e9, 200e9, 220e9]),
                ("steel_eps_sh", [0.008, 0.015, 0.025]),
                ("steel_eps_su", [0.06, 0.09, 0.12]),
                ("slip_R", [0.3, 0.5, 0.8]),
                ("slip_b", [0.2, 0.3, 0.5]),
                ("slip_sy_mult", [0.7, 1.0, 1.3]),
                ("algorithm", ["NewtonLineSearch", "KrylovNewton"]),
            ]
            for name, values in schedule:
                for value in values:
                    if count >= max_trials:
                        break
                    from_best(name, value)
                if count >= max_trials:
                    break
            if count >= max_trials:
                break

    complete = bool(best[2].get("complete"))
    status = {
        "specimen": folder.name, "status": "kept" if complete and objective(best) <= 0.2 else "discarded",
        "best_trial": best[0].name if complete else None,
        "best_model": None, "curve_error": best[2].get("curve_error") if complete else None,
        "energy_error": best[2].get("energy_error") if complete else None,
        "objective": objective(best) if complete else None,
        "trials": count, "complete_trials": sum(bool(record[2].get("complete")) for record in records),
        "search": {"max_trials": max_trials, "timeout_seconds_per_trial": timeout, "coordinate_rounds": rounds, "catalog_only": catalog_only},
    }
    if complete:
        final = copy_final(best[0], model_folder)
        status["best_model"] = final.name
        if status["status"] == "discarded":
            failure = spec["metadata_sections"].get("Test Results", "")
            status["reason"] = f"Existing beam/fiber catalog and recorded one-parameter search did not match both criteria within 20%; best curve {100*best[2]['curve_error']:.3f}%, energy {100*best[2]['energy_error']:.3f}% after {count} trials. Reported test result: " + failure.split("Damage Observation:")[0].strip().replace("\n", "; ")
        else:
            status["reason"] = ""
    else:
        reasons = sorted({record[2].get("reason", "unknown incomplete analysis") for record in records})
        status["reason"] = "No complete scorable curve using tested existing software: " + " | ".join(reasons)
    write_status(model_folder, status)
    print("SPECIMEN " + json.dumps(status, ensure_ascii=False), flush=True)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder")
    parser.add_argument("--start-id", type=int, default=1)
    parser.add_argument("--end-id", type=int, default=416)
    parser.add_argument("--max-trials", type=int, default=40)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--catalog-only", action="store_true")
    args = parser.parse_args()
    if args.max_trials < 1 or args.timeout <= 0:
        parser.error("Trial count and timeout must be positive")
    if args.folder:
        folders = [Path(args.folder)]
    else:
        with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
            entries = list(csv.DictReader(handle))
        folders = [PEER / entry["folder"] for entry in entries if args.start_id <= int(entry["id"]) <= args.end_id]
    for folder in folders:
        tune(folder, args.max_trials, args.timeout, args.rounds, args.catalog_only)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
