"""Isolated PEER feature pilot. Run from the repository root with the pinned Python.

All decisions below are fixed before a run. This never dispatches the campaign.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import threading

from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from validation.peerV3 import campaign_controller as controller
from validation.peerV3.artifacts import _write_json
from validation.peerV3.campaign_mesh import configure
from validation.peerV3.metrics import reference_si
from validation.peerV3.run_specimen import LIMIT_SECONDS, execute, fingerprint, settings, variant, write_json
from validation.peerV3.runtime import HERE, LOCK, ROOT, digest, require_runtime


SPECIMENS = (3, 18, 175, 22, 181, 24)
RJ = {18, 22, 24}
COVERS = {175, 181}
LABELS = {3:"Gill No. 3", 18:"Tanaka Unit 1", 22:"Tanaka Unit 5", 24:"Tanaka Unit 7",
          175:"Matamoros C10-05N", 181:"Matamoros C5-00N"}
PRIMARY = ("Concrete02", "Steel02")      # Existing Gill verification recipe; same for every specimen.
FALLBACK = ("Concrete01", "Steel02")     # Both sides, only if the primary pair cannot be scored.
NOTES = {
    "source": "Source geometry, loads, and chronological target history.",
    "perimeter_only": "Diagnostic counterfactual: retain the perimeter hoop; omit interior J-hook shanks and their supported-bar lists. Not the physical specimen.",
    "shared_width_cover": "Diagnostic counterfactual: apply measured width cover to both directions using the legacy single field. Not the physical specimen.",
}


def band(metric):
    ok = (metric.get("outcome") == "scored" and metric.get("complete") and metric.get("coverage") == 1
          and metric.get("energy_scorable") and not metric.get("review_required") and not metric.get("failed_steps"))
    if not ok:
        return "unscored"
    worst = max(metric["curve_error"], metric["energy_error"])
    return "strong" if worst <= .15 else "near" if worst <= .20 else "outside"


def case_models(raw, sid, recipe):
    if recipe == "default":
        return {"source":copy.deepcopy(raw)}
    concrete, steel = PRIMARY if recipe == "fixed" else FALLBACK
    physical = variant(variant(raw, "concrete_law", concrete), "steel_law", steel)
    variants = {"source":physical}
    if sid == 3:
        return variants
    alt = copy.deepcopy(physical)
    bars = alt["sections"][0]["reinforcement"]
    if sid in RJ:
        assert bars["tie_layout"] == "rect_j_hooks" and not bars["tie_paths"]
        bars.update(tie_layout="rect", num_ties_2dir=2, num_ties_3dir=2, tie_supported_x=[], tie_supported_y=[])
        variants["perimeter_only"] = alt
    else:
        assert sid in COVERS and bars["clear_cover"] != bars["clear_cover_local3"]
        del bars["clear_cover_local3"]
        variants["shared_width_cover"] = alt
    # Define the contrast solely in the reinforcement dictionary. Materials,
    # solver, geometry outside the section, preload and source tables stay identical.
    control = copy.deepcopy(alt)
    control["sections"][0]["reinforcement"] = physical["sections"][0]["reinforcement"]
    assert control == physical
    return variants


def describe(model, raw, recipe, role):
    cyc = next(c for c in model["load_cases"] if c["name"] == "Cyclic")
    h = cyc["opensees"]
    u, _ = reference_si(model)
    assert h["disp_history"] == raw["load_cases"][-1]["opensees"]["disp_history"] and len(u) == len(h["disp_history"])
    sec = model["sections"][0]
    r = sec["reinforcement"]
    pv = raw["peer_v3"]
    mesh = configure(model, {"shape":"rectangular", "comments":pv["source_record"]["measured"]["comments"] or ""})
    assert model["info"]["active_dofs"] == raw["info"]["active_dofs"] and model["load_cases"] == raw["load_cases"]
    assert mesh["mode"] == "uniaxial" and model["loads"] == raw["loads"]
    plan = NonlinearSectionBuilder(model, fiber_mesh_mode=h["fiber_mesh_mode"],
                                   fiber_size_ratio=h["fiber_size_ratio"]).plan_section(sec["name"])
    x0,y0,x1,y1 = plan.patches[0]["geom"]
    params = plan.concrete["core"]["params"]
    signature, calls, warnings = fingerprint(model)
    row = {"recipe":recipe, "geometry":role, "note":NOTES[role], "settings":settings(model),
           "targets":len(u), "covers_mm":[r["clear_cover"]*1000,r.get("clear_cover_local3",r["clear_cover"])*1000],
           "tie_layout":r["tie_layout"],"core_b_h_mm":[(x1-x0)*1000,(y1-y0)*1000],
           "rho_s":params["confinement"]["rho_s"],"confined_peak_MPa":-params["fpc"]/1e6,
           "bars":len(plan.bars),"fibers":mesh["frames"][0]["fiber_count"],"mesh":mesh["mode"],
           "active_dofs":mesh["active_dofs"],"fingerprint":signature,"preflight_warnings":warnings}
    if recipe != "default":
        # The measured baseline and its complete audit stay in specimens/. Mark
        # these trial copies distinctly; don't attach baseline emissions to a new law.
        project = {k:copy.deepcopy(pv[k]) for k in ("schema_version","specimen_id","specimen_name","case_name",
                   "failure_type","source_folder","source_hashes","source_record","reference","initial_lateral_state")}
        project["feature_pilot"] = row
        model["peer_v3"] = project
        model["peer_validation"] = {"builder":"peerV3/feature_pilot.py","specimen_id":pv["specimen_id"],
                                    "peer_v3":project,"planned_mesh":mesh,"material_emission_arguments":calls}
        assert reference_si(model) == reference_si(raw)
    return row


def run(dest):
    runtime = require_runtime()
    state = controller.read_json(controller.STATE_PATH)
    controller.validate_inputs(state)
    assert state["status"] == "ready" and not state.get("current_specimen_ids")
    dest = dest.resolve()
    if dest.parent != (HERE / "_verification").resolve():
        raise ValueError("Pilot output must be a fresh folder under peerV3/_verification")
    dest.mkdir(exist_ok=False)
    policy = {"ids":list(SPECIMENS),"primary_recipe":PRIMARY,"baseline_recipe":"unaltered V3 baseline on every specimen",
              "fallback_recipe":FALLBACK, "fallback_trigger":"On non-Gill specimens only: if either fixed primary side is unscored, run both fallback sides. Never triggered by a high scored error.",
              "geometry":NOTES, "bands":"Complete review-free histories only; strong max(error)<=15%, near 15%<max<=20%, outside max>20%. No partial scores.",
              "max_concurrent_specimens":2, "per_analysis_wall_limit_seconds":LIMIT_SECONDS,
              "runtime_lock_sha256":digest(LOCK),"runtime":runtime,"campaign_state_before_sha256":digest(controller.STATE_PATH),
              "driver_sha256":digest(__file__),"created_utc":datetime.now(timezone.utc).isoformat(),
              "source_baselines":{}, "scheduled":{}}
    jobs = {}
    for sid in SPECIMENS:
        source = Path(state["specimens"][str(sid)]["baseline_model_path"])
        audit = controller.read_json(source.parent / "preparation_audit.json")
        assert digest(source) == audit["baseline_sha256"]
        raw = controller.read_json(source)
        meta = raw["peer_v3"]
        assert meta["specimen_id"] == sid
        for filename, expected in meta["source_hashes"].items():
            assert digest(Path(meta["source_folder"]) / filename) == expected
        policy["source_baselines"][sid] = {"path":source.relative_to(ROOT).as_posix(),"sha256":digest(source),
                                            "source_hashes":meta["source_hashes"],"name":meta["specimen_name"]}
        jobs[sid] = {}
        for recipe in (("fixed","default") if sid==3 else ("fixed","default","fallback")):
            group = []
            for role, model in case_models(raw,sid,recipe).items():
                path = dest / f"{sid:03d}" / (recipe+"_"+role+".mf")
                row = describe(model,raw,recipe,role)
                if recipe == "default":
                    path.parent.mkdir(exist_ok=True)
                    shutil.copyfile(source,path)
                    assert digest(path)==digest(source)
                else:
                    _write_json(path,model)
                row.update(model=path.relative_to(dest).as_posix(),sha256=digest(path))
                group.append(row)
            jobs[sid][recipe] = group
    policy["scheduled"] = jobs
    _write_json(dest / "plan.json",policy)
    lock = threading.Lock()
    completed = {}
    def one(sid,row):
        p=dest/row["model"]
        print(f"START {sid} {p.stem}",flush=True)
        result=execute(p)
        with lock:
            completed[row["model"]] = {"outcome":result["outcome"],"band":band(result),"force":result.get("curve_error"),
                "energy":result.get("energy_error"),"wall_seconds":result["wall_seconds"],"reason":result.get("reason")}
            write_json(dest/"progress.json",completed)
        print(f"DONE {sid} {p.stem}: {completed[row['model']]}",flush=True)
        return result
    def specimen(sid):
        primary = [one(sid,row) for row in jobs[sid]["fixed"]]
        if sid!=3 and any(band(r) == "unscored" for r in primary):
            for row in jobs[sid]["fallback"]:
                one(sid,row)
        for row in jobs[sid]["default"]:
            one(sid,row)
    # Two specimen slots; a slow run cannot make the next experiment use
    # different parameters. Each worker still has its independent hard deadline.
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(specimen,SPECIMENS))
    assert digest(controller.STATE_PATH)==policy["campaign_state_before_sha256"]
    _write_json(dest / "finished.json",{"finished_utc":datetime.now(timezone.utc).isoformat(),"trials":len(completed),
                "campaign_state_unchanged":True})


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path,help="New directory immediately under validation/peerV3/_verification")
    run(parser.parse_args().output)
