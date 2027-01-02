"""Single-controller, resumable execution for either independently sealed generation."""
import argparse
import csv
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import contextmanager
import psutil

from validation.peerV3.pipeline_common import (ROOT, CAP, BLIND_ATTEMPT_SECONDS, GENERATIONS, LABEL, read, write,
    generation, verify, checked, digest, signature, csvout)

FIELDS=("label","id","attempt","phase","settings","status","force_error","energy_error","equilibrium","rung",
        "coverage","reference_samples","matched_samples","model","result","reason")
def table(path,rows,fields=FIELDS):
    csvout(path,fields,[{k:json.dumps(v,sort_keys=True) if isinstance(v,(dict,list)) else v
                         for k,v in row.items()} for row in rows])

@contextmanager
def exclusive(path):
    import msvcrt
    path.parent.mkdir(parents=True,exist_ok=True)
    f=path.open("a+b")
    try:
        if path.stat().st_size==0:f.write(b"1");f.flush()
        f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
    except Exception:
        f.close();raise RuntimeError(f"Another process owns {path}")
    try:yield
    finally:
        f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1);f.close()

def alive(pid,born):
    try:return abs(psutil.Process(pid).create_time()-born)<.02
    except psutil.NoSuchProcess:return False

def stop_worker(proc):
    try:
        children=psutil.Process(proc.pid).children(recursive=True)
        for child in reversed(children):
            try:child.kill()
            except psutil.NoSuchProcess:pass
        proc.kill();proc.wait(15);psutil.wait_procs(children,timeout=10)
    except psutil.NoSuchProcess:pass

def fallback(q,status,reason):
    return dict(label=LABEL[q["mode"]],id=q["id"],attempt=q["attempt"],phase=q["phase"],settings=q["settings"],
                status=status,reason=reason,equilibrium=None,rung=None,coverage=0,force_error=None,energy_error=None)

def attempt(q,folder):
    request=folder/"request.json";outcome=folder/"outcome.json";owner=folder/"worker.json"
    folder.mkdir(parents=True,exist_ok=True)
    def completed():
        r=read(outcome)
        if (r.get("id"),r.get("attempt"),r.get("label"),r.get("request_sha256"))!=(q["id"],q["attempt"],LABEL[q["mode"]],digest(request)):
            raise ValueError("Attempt receipt does not match its immutable request")
        for name in ("model","result"):
            if r.get(name):checked(folder/r[name],r[name+"_sha256"])
        return r
    if request.exists():
        if read(request)!=q:raise ValueError(f"Attempt plan changed: {request}")
    else:write(request,q,create=True)
    def guard():
        if (folder/"guard_failure.json").exists():
            from validation.peerV3.pipeline_common import PinViolation
            failure=read(folder/"guard_failure.json")
            raise PinViolation(f"Attempt stopped at an immutable-input check: {failure['reason']}")
    guard()
    if outcome.exists():return completed()
    # The V4 worker enforces its limit around each native solve, even if the controller exits.
    limit=BLIND_ATTEMPT_SECONDS if q["mode"]=="blind" else None
    def interrupted(status,reason):
        result=fallback(q,status,reason)
        output=folder/"Cyclic_results.json"
        if q["mode"]=="calib" and output.is_file():
            try:info=read(output)["info"]
            except (KeyError,ValueError):return result
            if info.get("analysis_outcome")=="timeout":
                result.update(status="timeout",analysis_outcome="timeout",rung=info["recovery_rung"],
                              result=output.name,result_sha256=digest(output),reason=str(info.get("failed_steps")))
        return result
    if owner.exists():
        w=read(owner)
        if alive(w["pid"],w["created"]):
            # The old worker owns its remaining time. Never start a duplicate.
            while alive(w["pid"],w["created"]) and not outcome.exists():
                if limit is not None and time.time()>=w["deadline"]:
                    process=psutil.Process(w["pid"])
                    for ch in reversed(process.children(recursive=True)):
                        try:ch.kill()
                        except psutil.NoSuchProcess:pass
                    try:process.kill();process.wait(15)
                    except psutil.NoSuchProcess:pass
                    break
                time.sleep(.5)
        guard()
        if outcome.exists():return completed()
        status="timeout" if limit is not None and time.time()>=w["deadline"] else "incomplete"
        result=interrupted(status,"Prior worker stopped before producing a complete outcome")
    elif (folder/"worker.log").exists():
        # Controller may have stopped between process creation and writing its PID.
        # The worker takes its own lock before constructing a native domain.
        with exclusive(folder/"worker.lock"):
            guard()
            if outcome.exists():return completed()
            result=interrupted("incomplete","Interrupted worker launch; preserved all trial files")
    else:
        with (folder/"worker.log").open("xb") as log:
            argv=[sys.executable,"-I","-B","-X","pycache_prefix="+os.environ["PYTHONPYCACHEPREFIX"],
                  "-m","validation.peerV3.pipeline_trial",str(request)]
            proc=subprocess.Popen(argv,cwd=ROOT,env=os.environ.copy(),stdout=log,stderr=subprocess.STDOUT,
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            w={"pid":proc.pid,"created":psutil.Process(proc.pid).create_time()}
            if limit is not None:w["deadline"]=time.time()+limit
            write(owner,w,create=True)
            try:rc=proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                stop_worker(proc);result=fallback(q,"timeout",f"Exceeded {limit} seconds")
            else:
                if outcome.is_file() and rc==0:return completed()
                if rc==77:
                    from validation.peerV3.pipeline_common import PinViolation
                    raise PinViolation(f"Worker stopped at an immutable-input check: {folder/'worker.log'}")
                if rc==0:raise RuntimeError("Worker returned success without outcome")
                result=interrupted("incomplete",f"Worker exit {rc}; consult worker.log")
    if not outcome.exists():
        result["request_sha256"]=digest(request);write(outcome,result,create=True)
    return completed()

def baseline_query(mode,sid,base,pin,no,phase,settings):
    return dict(mode=mode,id=sid,baseline=str(base.resolve()),baseline_sha256=pin,attempt=no,phase=phase,settings=settings)

def execute_specimen(mode,sid,base,pin,folder,with_slip,publish):
    from validation.peerV3.pipeline_calibration import singles,combination_plan,select,optional_plan
    checked(base,pin);model=read(base);rows=[]
    first=singles(model) if mode=="calib" else [("baseline",{})]
    def evaluate(plans,branch="attempts"):
        for phase,settings in plans:
            n=len(rows)+1
            dest=folder/branch/f"{n:03d}";q=baseline_query(mode,sid,base,pin,n,phase,settings)
            publish(n,phase,settings)
            if n>(1 if mode=="blind" else CAP):raise RuntimeError("Attempt limit exceeded")
            r=attempt(q,dest)
            if r.get("model"):
                f=dest/r["model"];checked(f,r["model_sha256"]);r={**r,"model":f.relative_to(folder).as_posix()}
            if r.get("result"):r={**r,"result":(dest/r["result"]).relative_to(folder).as_posix()}
            rows.append(r);table(folder/"attempts.csv",rows)
    evaluate(first)
    if mode=="calib":
        budget=CAP-len(rows)-(len(optional_plan()) if with_slip else 0)
        if budget>0:evaluate(combination_plan(rows,budget))
        # Selection is blind to the optional bond branch. Its independent result is kept separately.
        if with_slip:evaluate(optional_plan(),"optional_bond")
        winner,selection=select([r for r in rows if r["phase"]!="optional assumed bond"])
    else:
        winner=rows[0];selection=winner["status"]
    rec=dict(id=sid,label=LABEL[mode],selection=selection,attempt_count=len(rows),
             status=winner["status"] if winner else "no scored attempt",selected_attempt=None,
             force_error=None,energy_error=None,rung=None,settings={})
    if winner is not None:
        rec.update(selected_attempt=winner["attempt"],settings=winner["settings"],
                   force_error=winner.get("force_error"),energy_error=winner.get("energy_error"),rung=winner["rung"])
        if winner.get("model"):
            name=LABEL[mode]+"_selected.mf" if mode=="calib" else "BLIND.mf"
            src=folder/winner["model"];checked(src,winner["model_sha256"]);dst=folder/name
            if dst.exists():checked(dst,winner["model_sha256"])
            else:
                from validation.peerV3.artifacts import _copy_exact
                _copy_exact(src,dst)
            # The desktop metadata points at source/ relative to the selected model.
            from validation.peerV3.artifacts import _copy_exact
            for ref in ("metadata.txt","force_displacement.txt"):
                evidence=base.parent/"source"/ref
                checked(evidence,model["peer_v3"]["source_hashes"][ref])
                _copy_exact(evidence,folder/"source"/ref)
            rec.update(model=name,model_sha256=digest(dst))
    if mode=="calib" and with_slip:
        optional,verdict=select([r for r in rows if r["phase"]=="optional assumed bond"])
        note=dict(label="CALIBRATED",branch="optional assumed bond",selection=verdict,selected_attempt=None,
                  assumption_MPa=21.4,force_error=None,energy_error=None)
        if optional:
            from validation.peerV3.artifacts import _copy_exact
            selected=folder/"optional_bond"/"CALIBRATED_selected.mf"
            _copy_exact(folder/optional["model"],selected)
            for ref in ("metadata.txt","force_displacement.txt"):
                evidence=base.parent/"source"/ref;checked(evidence,model["peer_v3"]["source_hashes"][ref])
                _copy_exact(evidence,selected.parent/"source"/ref)
            note.update(selected_attempt=optional["attempt"],model=selected.relative_to(folder).as_posix(),
                        model_sha256=digest(selected),force_error=optional["force_error"],energy_error=optional["energy_error"],
                        settings=optional["settings"],rung=optional["rung"])
        rec["optional_bond_selection"]=note
    if not (folder/"outcome.json").exists():write(folder/"outcome.json",rec,create=True)
    return rec

def report(mode,root):
    results=root/"results"
    if not results.exists():return
    outcomes=[read(p) for p in sorted(results.glob("[0-9]*/outcome.json"))]
    fields=("label","id","selection","force_error","energy_error","rung","settings","selected_attempt","attempt_count","model")
    table(results/"specimens.csv",outcomes,fields)
    if mode=="calib":
        table(results/"all_attempts.csv",[read(p) for p in sorted(results.glob("[0-9]*/*/[0-9]*/outcome.json"))])
    both={m:generation(m)/"results" for m in GENERATIONS}
    if mode=="calib" and all(p.is_dir() and any(p.glob("[0-9]*/outcome.json")) for p in both.values()):
        indexed={m:{r["id"]:r for r in (read(p) for p in root_.glob("[0-9]*/outcome.json"))} for m,root_ in both.items()}
        compare=[]
        for sid in sorted(indexed["blind"].keys()&indexed["calib"].keys()):
            b,c=indexed["blind"][sid],indexed["calib"][sid]
            compare.append(dict(id=sid,blind_force=b["force_error"],blind_energy=b["energy_error"],blind_status=b["status"],
                                calibrated_force=c["force_error"],calibrated_energy=c["energy_error"],calibrated_selection=c["selection"],
                                changed_settings=c["settings"]))
        if compare:table(both["calib"]/"BLIND_vs_CALIBRATED.csv",compare,tuple(compare[0]))

def controller(mode,with_slip=False):
    root=generation(mode)
    if mode=="blind" and with_slip:raise ValueError("No bond search in blind")
    if not (root/"pins.json").is_file():raise ValueError("Prepare and verify the sealed generation first")
    with exclusive(root/"controller.lock"):
        verify(mode);path=root/"campaign_state.json";s=read(path);m=read(root/"manifest.json")
        if s.get("with_assumed_bond",with_slip)!=with_slip:raise ValueError("Cannot change a sealed launch option on resume")
        s.update(controller={"pid":os.getpid(),"created":psutil.Process().create_time()},status="running",with_assumed_bond=with_slip)
        write(path,s)
        try:
            for key,pin in sorted(m["specimens"].items(),key=lambda pair:int(pair[0])):
                if pin["disposition"]!="pending":continue
                sid=int(key);dest=root/"results"/f"{sid:03d}"; result=dest/"outcome.json"
                if result.exists():
                    previous=s["specimens"][key]
                    if previous.get("outcome_sha256"):checked(result,previous["outcome_sha256"])
                    rec=read(result)
                    if rec.get("model"):checked(dest/rec["model"],rec["model_sha256"])
                    if rec.get("id")!=sid or rec.get("label")!=LABEL[mode]:raise ValueError("Wrong specimen result")
                else:
                    def publish(n,phase,settings):
                        s.update(current_specimen_ids=[sid],active_trials=1)
                        s["specimens"][key]=dict(status="running",attempt=n,phase=phase,settings=settings);write(path,s)
                    rec=execute_specimen(mode,sid,root/pin["baseline"],pin["baseline_sha256"],dest,with_slip,publish)
                s["specimens"][key]=dict(status=rec["status"],selection=rec["selection"],outcome= str(result.relative_to(root)),
                                        outcome_sha256=digest(result))
                s.update(current_specimen_ids=[],active_trials=0);write(path,s);report(mode,root)
            s["status"]="complete"
        except BaseException as exc:
            s.update(status="interrupted",error=str(exc));raise
        finally:
            s.update(controller=None,current_specimen_ids=[],active_trials=0);write(path,s)

def dry_plan(ids,dest,assumed=False):
    from validation.peerV3.pipeline_calibration import singles
    verify("calib");root=generation("calib");m=read(root/"manifest.json")
    if not dest.resolve().is_relative_to((ROOT/"scratch").resolve()):raise ValueError("Plan output must be in repo scratch")
    rows=[]
    for sid in ids:
        pin=m["specimens"][str(sid)];model=read(root/pin["baseline"])
        from validation.peerV3.pipeline_calibration import candidate, optional_plan
        from validation.peerV3.mechanism_policy import construct
        from core.model import StructuralModel
        import copy, contextlib, io
        plans=singles(model)
        for i,(phase,vals) in enumerate(plans,1):
            rows.append(dict(label="CALIBRATED",id=sid,attempt=i,phase=phase,settings=vals))
        # Exercise the candidate builder, the ordinary file reader and native domain emission. No analyze call.
        choice=next((plan for plan in plans if plan[1].get("concrete")=="Concrete02"),plans[0])
        from validation.peerV3.pipeline_common import apply_v4_timeout
        sample=candidate(model,choice[1]);apply_v4_timeout(sample,m)
        meta=sample["peer_v3"];dec=copy.deepcopy(meta["mechanisms"])
        meta.update(calibration_settings=choice[1],selection="CALIBRATED read-only plan preview",actual_material_commands=construct(sample,dec),mechanisms=dec)
        sample["peer_validation"]["peer_v3"]=copy.deepcopy(meta)
        preview=dest/str(sid)/"CALIBRATED_plan_preview.mf";write(preview,sample,create=True)
        from validation.peerV3.artifacts import _copy_exact
        for srcname,h in meta["source_hashes"].items():
            original=(root/pin["baseline"]).parent/"source"/srcname;checked(original,h)
            _copy_exact(original,preview.parent/"source"/srcname)
        with contextlib.redirect_stdout(io.StringIO()):
            opened=StructuralModel("Plan preview");opened.load_from_file(str(preview))
        if len(opened.elements)!=len(sample["elements"]) or "Cyclic" not in opened.load_cases:raise ValueError("Preview failed desktop round-trip")
        if assumed:
            rows.extend(dict(label="CALIBRATED",id=sid,attempt="reserved",phase=phase,settings=vals) for phase,vals in optional_plan())
    table(dest/"CALIBRATED_plan.csv",rows,("label","id","attempt","phase","settings"))
    write(dest/"CALIBRATED_plan.json",dict(label="CALIBRATED",ids=ids,cap=CAP,first_stage=rows,
          second_stage="Pairs then triples of each dimension's best complete single; sum of errors; no more than remaining cap",
          optional_bond=assumed,analyses_launched=0),create=True)
    return len(rows)

