"""Bounded add-only PEER trials using surveyed, effective OpenCivil features.

Curve <=20% determines eligibility; closed-cycle energy informs model ranking.
Never overwrites trial/model outputs. The campaign owns summary/status files.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import importlib
import json
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
RUNTIME = REPOSITORY / ".agent" / "runtime312" / "python.exe"
WORKER = PEER / "run_peer_trial_compact_v2.py"
sys.path.insert(0, str(PEER))
sys.path.insert(0, str(REPOSITORY))
FIELDS = [
    "trial", "parent_trial", "changed_parameter", "changed_value", "parameters_json",
    "resolved_material_parameters_json", "analysis_attempted", "complete",
    "curve_error_percent", "energy_error_percent", "objective_percent",
    "experiment_energy_J", "model_energy_J", "closed_cycles", "coverage",
    "accepted_steps", "relaxed_steps", "elapsed_seconds",
    "cumulative_specimen_seconds", "reason", "energy_reason", "source_hashes_json",
]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def read_feature_requirements():
    hashes = {}
    for name in ("SOFTWARE_FEATURES.md", "MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md"):
        contents = (PEER / name).read_bytes()
        if not contents.strip():
            raise RuntimeError("Feature prerequisite is empty: " + name)
        contents.decode("utf-8")
        hashes[name] = hashlib.sha256(contents).hexdigest()
    return hashes


def differences(a, b, prefix=""):
    output = []
    for key in sorted(set(a) | set(b)):
        name = prefix + key
        if isinstance(a.get(key), dict) and isinstance(b.get(key), dict):
            output.extend(differences(a[key], b[key], name + "."))
        elif a.get(key) != b.get(key):
            output.append(name)
    return output


def one_change(params, name, value):
    updated = copy.deepcopy(params)
    parts, target = name.split("."), updated
    for key in parts[:-1]:
        target = target.setdefault(key, {})
    target[parts[-1]] = value
    changed = differences(params, updated)
    if changed != [name]:
        raise ValueError("Expected exactly one changed parameter, got " + repr(changed))
    return updated


def effective_parameter(params, name, specimen):
    """Reject an inactive menu choice before spending an analysis trial."""
    if name == "n_int_pts":
        return params.get("integration") == "Lobatto"
    if name == "hinge_length":
        return params.get("integration") == "HingeRadau"
    if name.startswith("slip_"):
        return bool(params.get("bar_slip"))
    if name.startswith("shear_parameters."):
        return bool(params.get("shear_spring")) and specimen.get("shape") == "rectangular"
    if name == "shear_spring":
        return specimen.get("shape") == "rectangular"
    if name in ("eps_cu", "core_eps_cu_mode", "core_eps_cu_user"):
        return (params.get("concrete_model") in ("Concrete01", "Concrete02", "Concrete04")
                and (name != "core_eps_cu_user" or params.get("core_eps_cu_mode") == "User"))
    if name.startswith("steel_os_params."):
        from core.opensees_port.os_materials import STEEL_MODELS
        field = name.split(".", 1)[1]
        entry = STEEL_MODELS.get(params.get("steel_model"), {})
        if field not in {p["key"] for p in entry.get("params", [])}:
            return False
        extras = params.get("steel_os_params") or {}
        if params.get("steel_model") == "ReinforcingSteel":
            if field in ("lsr", "beta", "r", "gama", "alpha") and extras.get("buckle", "None") == "None":
                return False
            if field in ("Cf", "alpha_f", "Cd") and not extras.get("fatigue", False):
                return False
            if field in ("a1", "limit") and not extras.get("iso", False):
                return False
        return True
    if name.startswith("concrete_os_params."):
        from core.opensees_port.os_materials import CONCRETE_MODELS
        entry = CONCRETE_MODELS.get(params.get("concrete_model"), {})
        return name.split(".", 1)[1] in {p["key"] for p in entry.get("params", [])}
    return name in params


def source_hashes(folder):
    return {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
            for name in ("metadata.txt", "force_displacement.txt")}


def read_trial_metrics(path):
    for suffix in ("_compact_metrics.json", "_metrics.json"):
        target = path.with_name(path.stem + suffix)
        if target.exists():
            return json.loads(target.read_text(encoding="utf-8"))
    return None


def make_log_row(path, data, metrics, cumulative_seconds, hashes, *, attempted=True):
    validation = data.get("peer_validation") or {}
    row = {
        "trial": path.name, "parent_trial": validation.get("parent_trial", ""),
        "changed_parameter": validation.get("changed_parameter", "existing_baseline"),
        "changed_value": canonical(validation.get("changed_value", "")),
        "parameters_json": canonical(validation.get("trial_parameters") or {}),
        "resolved_material_parameters_json": canonical({"material_contexts": validation.get("material_contexts", {}), "resolved_catalog_parameters": validation.get("resolved_catalog_parameters", {}), "material_wrappers": validation.get("material_wrappers", {}), "material_emission_arguments": validation.get("material_emission_arguments", {}), "legacy_provenance": data.get("provenance", {})}),
        "analysis_attempted": str(bool(attempted)).lower(),
        "complete": str(bool(metrics.get("complete", False))).lower(),
        "elapsed_seconds": metrics.get("elapsed_seconds", ""),
        "cumulative_specimen_seconds": cumulative_seconds,
        "reason": metrics.get("reason", ""), "energy_reason": metrics.get("energy_reason", ""),
        "source_hashes_json": canonical(hashes),
    }
    for field in ("curve_error", "energy_error", "objective"):
        number = metrics.get(field)
        row[field + "_percent"] = 100 * number if number is not None else ""
    for field in ("experiment_energy_J", "model_energy_J", "closed_cycles", "coverage", "accepted_steps", "relaxed_steps"):
        number = metrics.get(field)
        row[field] = number if number is not None else ""
    return row


def append_trial_log(path, row):
    """Append only to this campaign's new, schema-checked trial log."""
    path = Path(path).resolve()
    if not path.is_relative_to(PEER) or path.name != "trials_log.csv" or path.parent.name != "trials":
        raise ValueError("Trial log must be model/trials/trials_log.csv within validation/peer")
    if path.exists():
        with path.open(encoding="utf-8", newline="") as handle:
            if next(csv.reader(handle), None) != FIELDS:
                raise ValueError("Existing trial log schema differs; protected")
        mode = "a"
    else:
        mode = "x"
    with path.open(mode, encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        if mode == "x":
            writer.writeheader()
        writer.writerow(row)
        handle.flush()


def new_json(path, data):
    path = Path(path).resolve()
    if not path.is_relative_to(PEER):
        raise ValueError("Output escapes validation/peer")
    contents = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(contents)


def new_trial_path(folder, reserved):
    for number in range(1, 100000):
        path = folder / f"v2_trial_{number:04d}.mf"
        if path.name not in reserved and not path.exists() and not any(folder.glob(path.stem + "_*")):
            return path
    raise RuntimeError("No unused trial filename")


def worker(path, timeout):
    for suffix in ("_compact_metrics.json", "_curve.csv"):
        if path.with_name(path.stem + suffix).exists():
            raise FileExistsError("Existing worker output is protected")
    started = time.monotonic()
    process = subprocess.Popen([str(RUNTIME), "-B", str(WORKER), str(path)],
                               cwd=str(REPOSITORY), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace")
    expired = False
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        expired = True
        process.kill()
        output, _ = process.communicate()
    metrics = read_trial_metrics(path)
    if metrics is None:
        metrics = {"model": path.name, "complete": False, "curve_error": None, "energy_error": None,
                   "elapsed_seconds": time.monotonic() - started, "output_mode": "curve_and_metrics_only",
                   "reason": f"Analysis exceeded its {timeout:g}-second remaining limit and was killed; no full curve scored" if expired
                   else f"Worker exited {process.returncode} without metrics: {output.strip()[:700]}"}
        new_json(path.with_name(path.stem + "_compact_metrics.json"), metrics)
    return metrics


def copy_best(path, model_folder):
    contents = path.read_bytes()
    for number in range(1, 100000):
        name = "MODEL_best_v2.mf" if number == 1 else f"MODEL_best_v2_{number:04d}.mf"
        target = model_folder / name
        if target.exists():
            if target.read_bytes() == contents:
                return target
            continue
        with target.open("xb") as handle:
            handle.write(contents)
        return target
    raise RuntimeError("No unused final model filename")


def route_status(exc):
    """An automatic adapter limitation is not a software-wide missing feature."""
    message = str(exc)
    category = str(getattr(exc, "status", getattr(exc, "category", ""))).lower()
    source_issue = category in ("source", "source_data", "source_data_incomplete", "data_incomplete", "unavailable", "measured_input_missing") or any(
        text in message.lower() for text in ("source data incomplete", "force-displacement resource unavailable",
                                             "no numerical force-displacement", "no resources link", "resources unavailable"))
    if source_issue:
        return "discarded", message
    return "needs_native_route", "Automatic OpenSees preflight: " + message + "; assess existing native custom-fiber route"


def tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=600):
    features = read_feature_requirements()
    if not 1 <= max_trials <= 25 or not 0 < specimen_timeout <= 1800 or not 0 < trial_timeout <= 600:
        raise ValueError("Limits are 1-25 trials, <=1800 seconds/specimen, <=600 seconds/analysis")
    folder = Path(folder).resolve()
    if folder.parent != PEER:
        raise ValueError("Specimen must be directly under validation/peer")
    builder = importlib.import_module("build_peer_models_v2")
    from peer_metrics_v2 import rank
    from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS

    model_folder, trials_folder = folder / "model", folder / "model" / "trials"
    trials_folder.mkdir(parents=True, exist_ok=True)
    log, hashes = trials_folder / "trials_log.csv", source_hashes(folder)
    rows = []
    if log.exists():
        with log.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames != FIELDS:
                raise ValueError("Existing trial log has different schema; protected")
            rows = list(reader)
    logged, reserved = {row["trial"] for row in rows}, {row["trial"] for row in rows}
    records, unrun = [], []
    for path in sorted(trials_folder.glob("*.mf")):
        data = json.loads(path.read_text(encoding="utf-8"))
        params = (data.get("peer_validation") or {}).get("trial_parameters")
        if not params:
            raise ValueError("Existing trial has no recorded parameters: " + path.name)
        metric = read_trial_metrics(path)
        if metric is None:
            unrun.append((path, data))
        else:
            records.append({"path": path, "data": data, "params": params, "metrics": metric})

    prior_elapsed = max(sum(float(record["metrics"].get("elapsed_seconds") or 0) for record in records),
                        max((float(row.get("cumulative_specimen_seconds") or 0) for row in rows), default=0))
    started = time.monotonic()
    deadline = started + max(0.0, specimen_timeout - prior_elapsed)
    def elapsed():
        return prior_elapsed + time.monotonic() - started
    def log_record(path, data, metric, attempted=True):
        append_trial_log(log, make_log_row(path, data, metric, elapsed(), hashes, attempted=attempted))
        logged.add(path.name)
        reserved.add(path.name)
    for record in records:
        if record["path"].name not in logged:
            log_record(record["path"], record["data"], record["metrics"])
    for path, data in unrun:
        if not path.name.startswith("v2_") and path.name not in logged:
            log_record(path, data, {"complete": False, "reason": "Preserved preparatory model; not analyzed; v2 baseline used", "elapsed_seconds": 0}, False)
    count = len(logged)
    try:
        specimen, defaults = builder.load_specimen(folder), None
        defaults = builder.parameter_defaults(specimen)
    except (ValueError, FileNotFoundError) as exc:
        status, reason = route_status(exc)
        if not log.exists():
            with log.open("x", encoding="utf-8", newline="") as handle:
                csv.DictWriter(handle, fieldnames=FIELDS).writeheader()
        return {"specimen": folder.name, "status": status, "reason": reason,
                "best_model": None, "best_trial": None, "curve_error": None, "energy_error": None,
                "trials": count, "trial_count": count, "specimen_elapsed_seconds": elapsed(), "elapsed_seconds": elapsed(),
                "remaining_trial_budget": max(0, max_trials-count), "remaining_time_seconds": max(0, deadline-time.monotonic()),
                "feature_sources_sha256": features, "source_hashes": hashes}

    # Legacy metrics may win final selection. New child trials use a full v2
    # schema so newly introduced defaults cannot change implicitly in a child.
    active = [record for record in records if set(record["params"]) == set(defaults)]
    signatures = {canonical(record["params"]): record for record in active}
    route_block = None
    def best_active():
        return min(active, key=lambda record: rank(record["metrics"])) if active else None
    def evaluate(params, parent=None, changed="baseline", value="", existing_path=None):
        nonlocal count, route_block
        key = canonical(params)
        if key in signatures:
            return signatures[key]
        if count >= max_trials or time.monotonic() >= deadline:
            return None
        if parent is not None:
            changed_fields = differences(parent["params"], params)
            if changed_fields != [changed]:
                raise ValueError("Parent/child changes multiple parameters: " + repr(changed_fields))
            if not effective_parameter(params, changed, specimen):
                return None
        path = existing_path or new_trial_path(trials_folder, reserved)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["peer_validation"]["trial_parameters"] != params:
                raise ValueError("Existing baseline parameters differ; protected")
        else:
            try:
                data = builder.build_model(folder, copy.deepcopy(params))
            except ValueError as exc:
                if parent is None and getattr(exc, "native_candidate", False):
                    route_block = exc
                dummy = {"peer_validation": {"trial_parameters": params, "parent_trial": parent["path"].name if parent else "",
                         "changed_parameter": changed, "changed_value": value}}
                log_record(path, dummy, {"complete": False, "reason": "Variant preflight failed: " + str(exc), "elapsed_seconds": 0}, False)
                count += 1
                return None
            if data["peer_validation"]["trial_parameters"] != params:
                raise ValueError("Builder changed requested trial parameters unexpectedly")
            data["peer_validation"].update(parent_trial=parent["path"].name if parent else "", changed_parameter=changed,
                                          changed_value=value, source_hashes=hashes, feature_sources_sha256=features)
            new_json(path, data)
        print(f"TRIAL {folder.name} {count+1}/{max_trials} {path.name} {changed}={value}", flush=True)
        allowed = min(trial_timeout, max(0.0, deadline-time.monotonic()))
        if allowed <= 0:
            metric = {"complete": False, "curve_error": None, "energy_error": None, "elapsed_seconds": 0, "reason": "Specimen time budget exhausted during model preparation; analysis not started"}
            new_json(path.with_name(path.stem + "_compact_metrics.json"), metric)
            log_record(path, data, metric, False)
            count += 1
            return None
        metric = worker(path, allowed)
        log_record(path, data, metric)
        count += 1
        record = {"path": path, "data": data, "params": params, "metrics": metric}
        records.append(record)
        active.append(record)
        signatures[key] = record
        curve, energy = metric.get("curve_error"), metric.get("energy_error")
        curve_text = f"{100*curve:.3f}%" if curve is not None else "N/A"
        energy_text = f"{100*energy:.3f}%" if energy is not None else "N/A"
        print(f"RESULT {path.name} complete={bool(metric.get('complete'))} curve={curve_text} energy={energy_text} seconds={metric.get('elapsed_seconds',0):.2f} {metric.get('reason','')[:160]}", flush=True)
        return record

    for path, data in unrun:
        if path.name.startswith("v2_") and set(data["peer_validation"]["trial_parameters"]) == set(defaults):
            evaluate(data["peer_validation"]["trial_parameters"], existing_path=path)
    if not active:
        evaluate(defaults)
    def variant(name, value, parent=None):
        parent = parent or best_active()
        if parent is None or not effective_parameter(parent["params"], name, specimen):
            return None
        try:
            params = one_change(parent["params"], name, value)
        except ValueError:
            return parent
        return evaluate(params, parent, name, value)
    def catalog_variant(field, value):
        overrides = "concrete_os_params" if field == "concrete_model" else "steel_os_params"
        candidates = [record for record in active if not record["params"].get(overrides)]
        parent = min(candidates, key=lambda record: rank(record["metrics"])) if candidates else None
        return variant(field, value, parent) if parent else None
    for name in CONCRETE_MODELS:
        catalog_variant("concrete_model", name)
    for name in STEEL_MODELS:
        catalog_variant("steel_model", name)

    import re
    test_results = specimen.get("metadata_sections", {}).get("Test Results", "")
    def observed(label):
        match = re.search(label + r":\s*([0-9.]+)", test_results, re.I)
        return bool(match and float(match.group(1)) > 0)
    rs_parent = next((record for record in reversed(active) if record["params"].get("steel_model") == "ReinforcingSteel"), None)
    if observed("Long Bar Buckling") and rs_parent is not None:
        variant("steel_os_params.buckle", "DM", rs_parent)
    elif observed("Long Bar Fracture") and rs_parent is not None:
        variant("steel_os_params.fatigue", True, rs_parent)
    else:
        variant("eps_c0", 0.0025)
    lobatto = variant("integration", "Lobatto")
    if lobatto is not None and lobatto["params"].get("integration") == "Lobatto":
        variant("n_int_pts", 3, lobatto)
        variant("n_int_pts", 7, lobatto)
    for name, value in (("fiber_size_ratio", 24), ("rho_s_scale", 1.2), ("concrete_popovics_r", 3.0)):
        variant(name, value)
    slipped = variant("bar_slip", True)
    if slipped is not None and slipped["params"].get("bar_slip"):
        variant("slip_concrete", "scaled", slipped)
    shear = variant("shear_spring", True)
    if shear is not None and shear["params"].get("shear_spring"):
        variant("shear_parameters.damage2", 0.05, shear)
    if observed("Long Bar Fracture"):
        variant("os_rupture", True)
    for name, value in [
        ("rho_s_scale", 0.8), ("concrete_popovics_r", 1.5), ("eps_cu", 0.008),
        ("steel_eps_sh", 0.008), ("steel_eps_su", 0.12), ("fiber_size_ratio", 12),
        ("slip_sy_mult", 0.75), ("slip_R", 0.3), ("shear_parameters.k0_scale", 0.7),
        ("shear_parameters.Vy_scale", 1.2), ("shear_parameters.pinchX", 0.3),
        ("algorithm", "NewtonLineSearch"), ("eps_c0", 0.0015), ("integration", "HingeRadau"),
    ]:
        if count >= max_trials or time.monotonic() >= deadline:
            break
        variant(name, value)

    selected = min(records, key=lambda record: rank(record["metrics"])) if records else None
    complete = bool(selected and selected["metrics"].get("complete") and selected["metrics"].get("curve_error") is not None)
    curve = selected["metrics"].get("curve_error") if complete else None
    status = {"specimen": folder.name, "status": "kept" if complete and curve <= 0.2 else "discarded",
              "best_trial": selected["path"].name if complete else None, "best_model": None, "curve_error": curve,
              "energy_error": selected["metrics"].get("energy_error") if complete else None,
              "trials": count, "trial_count": count, "complete_trials": sum(bool(record["metrics"].get("complete")) for record in records),
              "specimen_elapsed_seconds": elapsed(), "elapsed_seconds": elapsed(), "remaining_trial_budget": max(0, max_trials-count),
              "remaining_time_seconds": max(0, deadline-time.monotonic()), "feature_sources_sha256": features,
              "source_hashes": hashes, "engine": "opensees"}
    if complete:
        status["best_model"] = copy_best(selected["path"], model_folder).name
        compact_curve = selected["path"].with_name(selected["path"].stem + "_curve.csv")
        status["best_curve"] = compact_curve.name if compact_curve.exists() else None
        status["energy_reason"] = selected["metrics"].get("energy_reason", "")
        status["reason"] = "" if curve <= 0.2 else f"Full-curve error {100*curve:.3f}% exceeds20% after {count} bounded catalog/parameter trials; tested models did not meet the criterion"
    else:
        reasons = sorted({record["metrics"].get("reason", "incomplete analysis") for record in records})
        if route_block is not None:
            status["status"], status["reason"] = route_status(route_block)
        else:
            status["reason"] = "No complete scorable curve within trial/time limit: " + " | ".join(reasons)[:1800]
    print("SPECIMEN " + canonical(status), flush=True)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder")
    parser.add_argument("--ids", nargs="+", type=int)
    parser.add_argument("--max-trials", type=int, default=25)
    parser.add_argument("--specimen-timeout", type=float, default=1800)
    parser.add_argument("--trial-timeout", type=float, default=600)
    args = parser.parse_args()
    if bool(args.folder) == bool(args.ids):
        parser.error("Choose one folder or an ordered specimen ID list")
    if args.folder:
        folders = [Path(args.folder)]
    else:
        with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
            by_id = {int(row["id"]): PEER / row["folder"] for row in csv.DictReader(handle)}
        folders = [by_id[number] for number in args.ids]
    for folder in folders:
        tune(folder, args.max_trials, args.specimen_timeout, args.trial_timeout)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
