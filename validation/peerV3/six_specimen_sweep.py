"""Ordinary staged V3 material search for exactly the six pilot specimens, isolated from the campaign."""
import argparse
import copy
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from validation.peerV3 import campaign_controller as campaign
from validation.peerV3.check_c5_integration import quadrature
from validation.peerV3.metrics import reference_si
from validation.peerV3.run_specimen import ControllerLock, code_hashes, fingerprint, rank, write_json
from validation.peerV3.runtime import HERE, LOCK, ROOT, digest, require_runtime

DEST = HERE / "_verification" / "six_specimen_sweep_20261127"
IDS = (181, 24, 18, 175, 22, 3)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def stamp():
    return datetime.now(timezone.utc).isoformat()


def setup():
    runtime = require_runtime()
    state = read(campaign.STATE_PATH)
    assert state["status"] == "ready" and not state["current_specimen_ids"]
    campaign.validate_inputs(state)
    manifest = DEST / "plan.json"
    if manifest.exists():
        plan = read(manifest)
        assert (list(IDS), code_hashes(), digest(LOCK), digest(campaign.STATE_PATH)) == (
            plan["ids"],plan["search_code_sha256"],plan["runtime_lock_sha256"],plan["campaign_state_sha256"])
        for rec in plan["specimens"].values():
            assert digest(DEST / rec["baseline"]) == rec["baseline_sha256"]
        return plan
    plan = dict(ids=list(IDS), start_utc=stamp(), runtime=runtime, runtime_lock_sha256=digest(LOCK),
                campaign_state_sha256=digest(campaign.STATE_PATH), search_code_sha256=code_hashes(),
                method="Ordinary unmodified run_specimen staged search on documented cases. Two concurrent specimens, 300 s per analysis. No copied trials, no early success exit.",
                integration="Five-point distributed Lobatto on every specimen; chosen after the C5 diagnostic found invalid overlapping HingeRadau end regions in all six. Check locations and weights on the emitted element before dispatch.",
                specimens={})
    for sid in IDS:
        src = Path(state["specimens"][str(sid)]["baseline_model_path"])
        raw = read(src)
        assert digest(src) == read(src.parent/"preparation_audit.json")["baseline_sha256"]
        meta = raw["peer_v3"]
        assert meta["specimen_id"] == sid and meta["failure_type"]=="Flexure"
        for fname, expected in meta["source_hashes"].items():
            assert digest(Path(meta["source_folder"])/fname) == expected
        model = copy.deepcopy(raw)
        for case in model["load_cases"]:
            cfg = case["opensees"]
            assert cfg["integration"]=="HingeRadau" and cfg["n_int_pts"]==5
            cfg["integration"]="Lobatto"
        restored=copy.deepcopy(model)
        for case in restored["load_cases"]:
            case["opensees"]["integration"]="HingeRadau"
        assert restored==raw and reference_si(model)==reference_si(raw)
        assert fingerprint(raw)[1] == fingerprint(model)[1]
        quad=quadrature(model)
        v=model["peer_validation"]
        length=v["resolved_model_parameters"]["member_lengths_m"][0]
        pts,w=quad["points_m"],quad["weights_m"]
        assert len(pts)==len(w)==5 and all(b>a for a,b in zip(pts,pts[1:]))
        assert min(w)>0 and abs(sum(w)-length)<1e-9*length
        assert abs(pts[0])<1e-11 and abs(pts[-1]-length)<1e-9*length
        v["trial_parameters"]["integration"]="Lobatto"
        v["resolved_model_parameters"].update(integration="Lobatto",active_gauss_count=5)
        v["resolved_model_parameters"].pop("hinge_lengths_m",None)
        v["inactive_parameters"]=[s for s in v["inactive_parameters"] if not s.startswith("n_int_pts:")]
        v["inactive_parameters"].append("hinge_length: Lobatto has no end-hinge rule")
        for pv in (model["peer_v3"],v["peer_v3"]):
            pv["six_specimen_search"]={"source_baseline_sha256":digest(src),"integration":quad,
                    "note":"Independent material search; published physical inputs and full chronological history retained."}
        folder=DEST/f"{sid:03d}"
        folder.mkdir(exist_ok=True)
        derived=folder/"baseline.mf"
        if (folder/"specimen_state.json").exists():
            raise ValueError("An existing specimen search has no matching plan")
        write_json(derived,model)
        plan["specimens"][sid]=dict(name=meta["specimen_name"],source_folder=meta["source_folder"],
            source_hashes=meta["source_hashes"],source_baseline=str(src),source_baseline_sha256=digest(src),
            baseline=derived.relative_to(DEST).as_posix(),baseline_sha256=digest(derived),actual_quadrature=quad)
    write_json(manifest,plan)
    return plan


def status():
    state=[]
    for sid in IDS:
        case=DEST/f"{sid:03d}"/"specimen_state.json"
        if not case.exists():
            state.append({"id":sid,"status":"queued"})
            continue
        s=read(case)
        done=[t for t in s["trials"] if t.get("metrics")]
        best=min(done,key=rank) if done else None
        valid=best and rank(best)[0]==0
        row=dict(id=sid,status=s["status"],finished_trials=len(done),current=s.get("active_trial"),
                 branch=s["trials"][-1]["stage"] if s["trials"] else None,
                 best_force_pct=round(100*best["metrics"]["curve_error"],3) if valid else None,
                 best_energy_pct=round(100*best["metrics"]["energy_error"],3) if valid else None)
        state.append(row)
    return state


def run():
    DEST.mkdir(exist_ok=True)
    with ControllerLock(DEST):
        plan=setup()
        def one(sid):
            folder=DEST/f"{sid:03d}"
            path=folder/"specimen_state.json"
            if path.exists() and read(path)["status"]=="complete":
                return sid,0
            print("START specimen",sid,stamp(),flush=True)
            with (folder/"controller.log").open("a",encoding="utf8") as log:
                rc=subprocess.run([sys.executable,"-u","-B","-m","validation.peerV3.run_specimen",
                                   "--baseline",str(folder/"baseline.mf")],
                                  cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1"),
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)).returncode
            print("END specimen",sid,"code",rc,stamp(),flush=True)
            return sid,rc
        with ThreadPoolExecutor(max_workers=2) as pool:
            errors={sid:rc for f in as_completed([pool.submit(one,sid) for sid in IDS]) for sid,rc in [f.result()] if rc}
        if errors:
            raise RuntimeError(f"See specimen controller logs: {errors}")
        assert digest(campaign.STATE_PATH)==plan["campaign_state_sha256"]
        assert all(x["status"]=="complete" for x in status())
        write_json(DEST/"finished.json",dict(finished_utc=stamp(), campaign_state_unchanged=True,specimens=status()))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    opts=parser.add_mutually_exclusive_group(required=True)
    opts.add_argument("--run",action="store_true")
    opts.add_argument("--status",action="store_true")
    args=parser.parse_args()
    if args.status:
        print(json.dumps(status(),indent=2))
    else:
        run()
