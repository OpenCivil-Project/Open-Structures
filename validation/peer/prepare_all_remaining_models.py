"""Prepare add-only ordinary MF models from all416 audited sources; no analysis."""
from __future__ import annotations

import contextlib
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import uuid

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
import build_peer_models_v3 as standard
import build_peer_native_v2 as native_rect
import build_peer_native_circular as native_circle


def utc():
    return datetime.now(timezone.utc).isoformat()


def classify(text):
    sections = standard.metadata_sections(text)
    info, geometry = sections.get("Specimen Information", ""), sections.get("Geometry", "")
    kind = re.search(r"^Type:[ \t]*([^\n]*)", info, re.M)
    if kind and kind.group(1).strip().lower() == "rectangular":
        return "rectangular"
    shape = re.search(r"Cross-Section:[ \t]*([^\n]*)", geometry, re.M)
    return shape.group(1).strip().lower() if shape else "unidentified"


def new_json(path, data):
    if not path.resolve().is_relative_to(PEER):
        raise ValueError("New preparation output must remain under validation/peer")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def prepare(entry):
    sid, folder = int(entry["id"]), PEER / entry["folder"]
    target = folder / "model" / "PEER_MODEL_prepared_v3.mf"
    record_path = folder / "model" / "PEER_PREFLIGHT_v3.json"
    result = {"id": sid, "specimen": entry["name"], "folder": entry["folder"], "created_utc": utc(),
              "status": "blocked", "route": None, "prepared_model": None, "preflight_file": str(record_path.relative_to(PEER)),
              "curve_error": None, "energy_error": None, "analysis_performed": False, "input_gate_results": []}
    if target.exists() or record_path.exists():
        result.update(status="existing_paths_preserved", reason="Prepared model/preflight path already exists; neither file was overwritten")
        return result
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    shape = classify(text)
    routes = [("ordinary_opensees_v3", standard)]
    if shape == "rectangular":
        routes.append(("native_rectangular_user_fibers_v2", native_rect))
    elif shape in ("circular", "circle", "round"):
        routes.append(("native_circular_user_fibers", native_circle))
    model = None
    for route, builder in routes:
        try:
            model = builder.build_model(folder)
            result["input_gate_results"].append({"route": route, "status": "preflight_passed"})
            result.update(status="prepared_not_analyzed", route=route, prepared_model=str(target.relative_to(PEER)),
                          reason="Ordinary MF prepared from unchanged source and recorded constitutive choices; no fit result")
            break
        except (ValueError, FileNotFoundError) as exc:
            result["input_gate_results"].append({"route": route, "status": str(getattr(exc, "status", "route_or_input_blocked")),
                                                "reason": str(exc)})
            if isinstance(exc, standard.SourceDataError):
                break
    if model is not None:
        validation = model.setdefault("peer_validation", {})
        validation.update(prepared_model_only=True, preparation_helper=Path(__file__).name,
                          analysis_performed=False, curve_error=None, energy_error=None)
        result["provenance"] = validation
        new_json(target, model)
    else:
        if shape in ("square", "octagonal"):
            result["reason"] = ("No outer-shape substitution: " + shape + " native arbitrary fibers exist, but this preparation mapping needs actual polygon/hoop/bar-layout detail; inscribed D alone is not filled into a circle model")
        else:
            result["reason"] = " | ".join(item["reason"] for item in result["input_gate_results"])
        result["reason"] += "; no model error measured"
    new_json(record_path, result)
    return result


def main():
    batch_id = uuid.uuid4().hex
    csv_path, json_path = PEER / "PREPARED_MODELS_v3.csv", PEER / "PREPARED_MODELS_v3.json"
    if csv_path.exists() or json_path.exists():
        raise FileExistsError("Preparation audit files exist; preserve them")
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
        entries = list(csv.DictReader(stream))
    if len(entries) != 416 or {int(row["id"]) for row in entries} != set(range(1, 417)):
        raise ValueError("Audited manifest must cover exactly IDs1-416")
    log_path = PEER / ("prepare_all_remaining_models_" + batch_id + ".log")
    print(json.dumps({"event": "preparation_started", "pid": os.getpid(), "specimens": len(entries),
                      "log": log_path.name, "analysis": False}), flush=True)
    fields = ("id", "specimen", "folder", "status", "route", "prepared_model", "preflight_file", "reason")
    results, counts = [], {}
    with log_path.open("x", encoding="utf-8", newline="\n", buffering=1) as log, csv_path.open("x", encoding="utf-8", newline="") as audit:
        writer = csv.DictWriter(audit, fieldnames=fields)
        writer.writeheader()
        for entry in entries:
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                try:
                    result = prepare(entry)
                except Exception as exc:
                    result = {"id": int(entry["id"]), "specimen": entry["name"], "folder": entry["folder"],
                              "status": "preparation_exception", "route": None, "prepared_model": None, "preflight_file": None,
                              "reason": type(exc).__name__ + ": " + str(exc), "analysis_performed": False,
                              "curve_error": None, "energy_error": None}
            results.append(result)
            key = result["status"]
            counts[key] = counts.get(key, 0) + 1
            writer.writerow({key: result.get(key) for key in fields})
            audit.flush()
            log.write(json.dumps({key: result.get(key) for key in fields}, ensure_ascii=False) + "\n")
            if len(results) % 50 == 0:
                print(json.dumps({"event": "preparation_progress", "processed": len(results), "counts": counts}), flush=True)
    report = {"created_utc": utc(), "analysis_performed": False, "counts": counts, "results": results}
    new_json(json_path, report)
    print(json.dumps({"event": "preparation_complete", "counts": counts, "csv": csv_path.name,
                      "json": json_path.name, "pid": os.getpid()}), flush=True)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
