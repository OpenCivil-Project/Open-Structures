"""Bounded native custom-fiber trials sharing all PEER campaign budgets.

Use imported tune() in the campaign. The native controller owns its one child and
kills it at <=120 seconds; do not wrap its default CLI in a second timed child.
"""
from __future__ import annotations
import argparse
import copy
import csv
import json
import math
from pathlib import Path
import re
import sys
import time

sys.dont_write_bytecode=True
PEER=Path(__file__).resolve().parent
sys.path.insert(0,str(PEER))
from build_peer_native_history import circular as builder
from peer_metrics_v2 import rank
from tune_peer_models_v3 import (FIELDS,append_trial_log,canonical,differences,make_log_row,
    new_json,one_change,read_feature_requirements,read_trial_metrics,source_hashes)
from run_peer_native_compact_v2 import run as run_native_worker


def new_trial_path(folder,reserved):
    for number in range(1,100000):
        path=folder/f"native_circular_history_v2_trial_{number:04d}.mf"
        if path.name not in reserved and not path.exists() and not any(folder.glob(path.stem+"_*")):
            return path
    raise RuntimeError("No unused native trial filename")


def copy_best(path,folder):
    contents=path.read_bytes()
    for number in range(1,100000):
        target=folder/("MODEL_best_native_circular_adaptive.mf" if number==1 else f"MODEL_best_native_circular_adaptive_{number:04d}.mf")
        if target.exists():
            if target.read_bytes()==contents:
                return target
            continue
        with target.open("xb") as stream:
            stream.write(contents)
        return target
    raise RuntimeError("No unused native final model filename")


def positive_number(value):
    number=float(value or 0)
    if not math.isfinite(number) or number<0:
        raise ValueError("Invalid prior campaign budget accounting")
    return number


def effective_parameter(params,name,spec):
    real_hardening=spec.get("long_fu") is not None and spec["long_fu"]>spec["long_fy"]
    if name in ("rebar_backbone","steel_eps_sh","steel_eps_su"):
        return real_hardening
    if name in ("tie_eps_sh","tie_eps_su"):
        return spec.get("tie_fu") is not None and spec["tie_fu"]>spec["tie_fy"]
    return name in params


def precise_mapping_reason(exc,folder):
    message=str(exc)
    if "P-D observable" in message:
        from build_peer_models import metadata_sections
        sections=metadata_sections((folder/"metadata.txt").read_text(encoding="utf-8-sig"))
        loading=sections.get("Loading","")
        match=re.search(r"^P-D:\s*([^\n]*)",loading,re.M)
        raw=match.group(1).strip() if match else None
        return "Native force-normalization/axial-ram mapping is not established for the source P-D label "+repr(raw)+"; the force curve is present. Required ram geometry/follower-load mapping cannot be inferred from the present metadata. Reported P==0 cases use the exact zero-correction derivation."
    if "noninteger measured reported shear legs" in message:
        return "Source reports an effective fractional shear-leg count. Existing native rectangular Mander int() casts the leg fields; this helper refuses rounding/truncation. An explicit derived confinement/backbone mapping remains possible in native User Defined materials; the current mapping is not ready, not a missing confinement feature."
    return message


def tune(folder,max_trials=25,specimen_timeout=1800,trial_timeout=120,prior_status=None,stop_request=None):
    """Limits are absolute shared totals; prior_status may supply higher audited totals."""
    if not 1<=max_trials<=25 or not 0<specimen_timeout<=1800 or not 0<trial_timeout<=120:
        raise ValueError("Shared limits are <=25 trials, <=1800 seconds/specimen and <=120 seconds/analysis")
    features=read_feature_requirements()
    folder=Path(folder).resolve()
    if folder.parent!=PEER:
        raise ValueError("Specimen must be directly under validation/peer")
    model_folder,trials_folder=folder/"model",folder/"model"/"trials"
    trials_folder.mkdir(parents=True,exist_ok=True)
    log=trials_folder/"trials_log.csv"
    hashes=source_hashes(folder)
    rows=[]
    if log.exists():
        with log.open(encoding="utf-8",newline="") as stream:
            reader=csv.DictReader(stream)
            if reader.fieldnames!=FIELDS:
                raise ValueError("Existing trial log schema differs; protected")
            rows=list(reader)
    logged={row["trial"] for row in rows}
    reserved=set(logged)
    records,unrun=[],[]
    for path in sorted(trials_folder.glob("*.mf")):
        data=json.loads(path.read_text(encoding="utf-8-sig"))
        metric=read_trial_metrics(path)
        if metric is None:
            unrun.append((path,data))
        else:
            records.append({"path":path,"data":data,"params":(data.get("peer_validation") or {}).get("trial_parameters") or {},"metrics":metric})
    prior_status=prior_status or {}
    prior_elapsed=max(sum(positive_number(record["metrics"].get("elapsed_seconds")) for record in records),
        max((positive_number(row.get("cumulative_specimen_seconds")) for row in rows),default=0),
        positive_number(prior_status.get("specimen_elapsed_seconds",prior_status.get("elapsed_seconds"))))
    started=time.monotonic()
    deadline=started+max(0.0,specimen_timeout-prior_elapsed)
    def early_success():
        return any(record["metrics"].get("complete") and record["metrics"].get("curve_error") is not None and record["metrics"]["curve_error"]<0.05 for record in records)
    def cooperative_stop():
        return stop_request is not None and Path(stop_request).exists()
    def elapsed():
        return prior_elapsed+time.monotonic()-started
    def log_record(path,data,metric,attempted=True):
        append_trial_log(log,make_log_row(path,data,metric,elapsed(),hashes,attempted=attempted))
        logged.add(path.name); reserved.add(path.name)
    for record in records:
        if record["path"].name not in logged:
            log_record(record["path"],record["data"],record["metrics"],bool(record["metrics"].get("analysis_attempted",True)))
    for path,data in unrun:
        if path.name not in logged:
            log_record(path,data,{"complete":False,"elapsed_seconds":0,"reason":"Preserved preparatory model; not analyzed. Counts toward the shared25-trial limit."},False)
    count=max(len(logged),int(positive_number(prior_status.get("trial_count",prior_status.get("trials")))))

    def selection_status(reason="",blocked=False):
        eligible_records=[record for record in records if record["metrics"].get("complete") and record["metrics"].get("curve_error") is not None]
        fast_records=[record for record in eligible_records if record["metrics"]["curve_error"]<0.05]
        selection=fast_records or eligible_records
        selected=min(selection,key=lambda record:rank(record["metrics"])) if selection else None
        complete=selected is not None
        curve=selected["metrics"].get("curve_error") if selected else None
        status={"specimen":folder.name,"status":"kept" if complete and curve<=0.2 else "discarded","engine":"native",
            "route":"native_custom_circular_finite_fiber_hinge","best_model":None,"best_trial":selected["path"].name if selected else None,
            "curve_error":curve,"energy_error":selected["metrics"].get("energy_error") if selected else None,
            "trial_count":count,"trials":count,"complete_trials":len(eligible_records),"elapsed_seconds":elapsed(),"specimen_elapsed_seconds":elapsed(),
            "remaining_trial_budget":max(0,max_trials-count),"remaining_time_seconds":max(0,deadline-time.monotonic()),
            "source_hashes":hashes,"feature_sources_sha256":features,"native_mapping_blocked":blocked,"catalog_coverage_blocked":"OpenSees catalog material laws are not emitted by the native fiber route; see NATIVE_MATERIAL_ROUTE_READINESS.md"}
        if selected:
            status["best_model"]=copy_best(selected["path"],model_folder).name
            curve_path=selected["path"].with_name(selected["path"].stem+"_curve.csv")
            status["best_curve"]=curve_path.name if curve_path.exists() else None
            status["energy_reason"]=selected["metrics"].get("energy_reason","")
            status["engine"]=selected["data"].get("info",{}).get("analysis_engine","native")
            status["route"]=(selected["data"].get("peer_validation") or {}).get("engine_route",status["engine"])
            status["reason"]="" if curve<=0.2 else (reason or f"Best full-curve error {100*curve:.3f}% exceeds20% within the shared {count}/{max_trials} trials and30-minute limit; native Takeda finite-hinge/elastic-shear route and tested choices did not meet the criterion.")
        else:
            reasons=sorted({str(record["metrics"].get("reason","incomplete analysis")) for record in records})
            status["reason"]=reason or "No complete scorable force curve within shared trial/time limit: "+" | ".join(reasons)[:1800]
        status["stopped_on_user_curve_threshold"]=bool(complete and curve<0.05)
        if status["stopped_on_user_curve_threshold"]:
            status["material_tests_skipped_reason"]="User requested stop after a complete chronological force-curve error below5%; energy remains reported"
            status["reason"]=status["material_tests_skipped_reason"]
        return status

    try:
        spec=builder.load_circular_specimen(folder)
        baseline_model=builder.build_model(folder)
        defaults=baseline_model["peer_validation"]["trial_parameters"]
    except (ValueError,FileNotFoundError) as exc:
        if not log.exists():
            with log.open("x",encoding="utf-8",newline="") as stream:
                csv.DictWriter(stream,fieldnames=FIELDS).writeheader()
        return selection_status(precise_mapping_reason(exc,folder),True)

    # A legacy absent history_mode is FULL only when its actual saved controls
    # exactly match every experimental reference displacement in SI. In-memory
    # default inheritance does not modify the protected parent MF or its log.
    for record in records:
        params=record["params"]
        if "history_mode" in params or record["data"].get("info",{}).get("analysis_engine","native")!="native":
            continue
        cases={case["name"]:case for case in record["data"].get("load_cases",[])}
        references=record["data"].get("reference_curves") or []
        if references and (cases.get("Cyclic",{}).get("nl_params") or {}).get("disp_history")==[x/1000 for x in references[0]["raw_x"]]:
            record["params"]=dict(params,history_mode="full")
    active=[record for record in records if record["data"].get("info",{}).get("analysis_engine","native")=="native" and set(record["params"])==set(defaults)]
    signatures={canonical(record["params"]):record for record in active}
    def best_active():
        return min(active,key=lambda record:rank(record["metrics"])) if active else None
    def evaluate(params,parent=None,changed="native_baseline",value=""):
        nonlocal count
        key=canonical(params)
        if key in signatures:
            return signatures[key]
        if count>=max_trials or time.monotonic()>=deadline or cooperative_stop() or early_success():
            return None
        if parent is not None:
            if differences(parent["params"],params)!=[changed]:
                raise ValueError("Native parent/child must change exactly one effective parameter")
            if not effective_parameter(params,changed,spec):
                return None
        path=new_trial_path(trials_folder,reserved)
        try:
            data=builder.build_model(folder,copy.deepcopy(params))
        except ValueError as exc:
            dummy={"peer_validation":{"trial_parameters":params,"parent_trial":parent["path"].name if parent else "", "changed_parameter":changed,"changed_value":value}}
            log_record(path,dummy,{"complete":False,"reason":"Native variant preflight failed: "+str(exc),"elapsed_seconds":0},False)
            count+=1
            return None
        validation=data["peer_validation"]
        validation["legacy_full_history_default_inheritance"]="A missing parent history_mode is treated asfull only when its saved controls exactly equal allreference displacements/1000; parentfileunchanged"
        if params.get("confinement_form")!="source" or params.get("bar_phase_degrees")!=defaults["bar_phase_degrees"]:
            raise ValueError("Circular tuner must preserve source confinement form and bar layout convention")
        validation["catalog_route_audit"]={"native_catalog_laws_emitted":False,"native_choices":"Mander/User Defined/Park/Simple with Takeda",
            "reason":"OpenSees catalog names are inactive in native FiberSection; no15-law native sweep claimed","reference":"NATIVE_MATERIAL_ROUTE_READINESS.md"}
        if validation["trial_parameters"]!=params:
            raise ValueError("Native builder altered requested parameters")
        validation.update(parent_trial=parent["path"].name if parent else "",changed_parameter=changed,changed_value=value,
                          source_hashes=hashes,feature_sources_sha256=features)
        builder.write_model(path,data)
        allowed=min(trial_timeout,max(0,deadline-time.monotonic()))
        attempted=allowed>0
        print(f"NATIVE TRIAL {folder.name} {count+1}/{max_trials} {path.name} {changed}={value}",flush=True)
        if attempted:
            # Imported outer controller owns exactly one worker child; no second
            # parent timeout can strand a grandchild.
            metric=run_native_worker(path,allowed)
        else:
            metric={"model":path.name,"complete":False,"curve_error":None,"energy_error":None,"elapsed_seconds":0,
                    "reason":"Shared specimen time exhausted during native model preparation; analysis not started","analysis_attempted":False}
            new_json(path.with_name(path.stem+"_compact_metrics.json"),metric)
        if source_hashes(folder)!=hashes:
            raise ValueError("Source files changed during the trial; existing outputs remain protected")
        log_record(path,data,metric,attempted)
        count+=1
        record={"path":path,"data":data,"params":params,"metrics":metric}
        records.append(record); active.append(record); signatures[key]=record
        print("NATIVE RESULT "+canonical({"trial":path.name,"complete":metric.get("complete"),"curve_error":metric.get("curve_error"),"energy_error":metric.get("energy_error"),"elapsed_seconds":metric.get("elapsed_seconds"),"reason":metric.get("reason","")[:220]}),flush=True)
        return record
    if not active and count<max_trials and time.monotonic()<deadline:
        evaluate(defaults)
    def variant(name,value):
        parent=best_active()
        if parent is None or not effective_parameter(parent["params"],name,spec):
            return None
        if parent["params"].get(name)==value:
            return parent
        return evaluate(one_change(parent["params"],name,value),parent,name,value)

    numerical_choices=[] if any(record["metrics"].get("complete") for record in active) else [("iter_conv_tol",1e-4),("use_line_search",True),("max_nr_iter",120)]
    history_choices=[("history_mode","exact_monotonic_reversals"),("fiber_divisions",2),("fiber_sectors",16),("native_steps",500),("use_event_stepping",True)]
    choices=numerical_choices+history_choices+[("hinge_length_ratio",0.16),("hinge_length_ratio",0.32),("hinge_length_ratio",0.6),
        ("concrete_popovics_r",3.0),("concrete_popovics_r",1.5),("rho_s_scale",1.2),("rho_s_scale",0.8),
        ("eps_c0",0.0025),("eps_c0",0.0015),("rebar_backbone","Simple"),
        ("fiber_divisions",4),("fiber_divisions",2),("fiber_sectors",32),("fiber_sectors",8),("core_postpeak_strain_scale",1.25),("core_postpeak_strain_scale",0.75),
        ("cover_eps_cu",0.008),("cover_eps_cu",0.003),("tie_eps_su",0.12),("tie_eps_su",0.06),
        ("steel_eps_sh",0.008),("steel_eps_su",0.12),("hinge_length_ratio",1.0),("fiber_divisions",6),
        ("use_line_search",True),("max_nr_iter",120),("core_postpeak_strain_scale",2.0),("hinge_length_ratio",0.04)]
    for name,value in choices:
        if count>=max_trials or time.monotonic()>=deadline or cooperative_stop() or early_success():
            break
        variant(name,value)
    status=selection_status()
    status["cooperative_stop_requested"]=cooperative_stop()
    if cooperative_stop() and status.get("curve_error") is None:
        status["status"]="needs_native_route"
        status["reason"]="Native controller stopped cooperatively after its owned trial; full-curve scoring remains unavailable and shared budgets are retained for resume"
    print("NATIVE SPECIMEN "+canonical(status),flush=True)
    return status


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--folder",required=True)
    parser.add_argument("--max-trials",type=int,default=25)
    parser.add_argument("--specimen-timeout",type=float,default=1800)
    parser.add_argument("--trial-timeout",type=float,default=120)
    parser.add_argument("--prior-status-json",help="Optional previous route result; limits remain absolute totals")
    args=parser.parse_args()
    prior=json.loads(Path(args.prior_status_json).read_text(encoding="utf-8")) if args.prior_status_json else None
    sys.stdout.reconfigure(encoding="utf-8")
    result=tune(args.folder,args.max_trials,args.specimen_timeout,args.trial_timeout,prior)
    print(json.dumps(result,ensure_ascii=False,allow_nan=False),flush=True)
