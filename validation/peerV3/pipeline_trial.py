"""Evaluate exactly one sealed specimen or a predeclared calibration candidate."""
import argparse
import copy
import json
from pathlib import Path

from validation.peerV3.pipeline_common import checked,digest,read,write,signature,LABEL,ROOT,PinViolation
from validation.peerV3.runtime import require_runtime
from validation.peerV3.metrics import reference_si,compare,MetricError
from validation.peerV3.mechanism_policy import construct,require_positive_integration
from core.opensees_port.os_equilibrium import POLICY
from core.opensees_port.os_integration import MechanismError

def run(request):
    try:require_runtime()
    except RuntimeError as exc:raise PinViolation(str(exc)) from exc
    request=Path(request).resolve();q=read(request);folder=request.parent
    base=Path(q["baseline"]).resolve();mode=q["mode"]
    if mode not in LABEL:raise PinViolation("Unknown pipeline mode")
    record={"label":LABEL[mode],"id":q["id"],"attempt":q["attempt"],"phase":q["phase"],
            "settings":q["settings"],"equilibrium":None,"rung":None,"coverage":0,
            "status":"incomplete","force_error":None,"energy_error":None,
            "request_sha256":digest(request),"baseline_sha256":q["baseline_sha256"]}
    from validation.peerV3.pipeline_common import generation
    root=generation(mode); scratch=(ROOT/"scratch").resolve()
    if not (folder.is_relative_to(scratch) or folder.is_relative_to((root/"results").resolve())):
        raise PinViolation("Trial outside mode's results or repo scratch")
    if not base.is_relative_to(root.resolve()):
        raise PinViolation("Cross-campaign baseline forbidden")
    if base.is_relative_to(root.resolve()):
        pins=read(root/"pins.json");checked(root/"manifest.json",pins["manifest.json"])
        manifest=read(root/"manifest.json")
        from validation.peerV3.pipeline_common import check_current_code
        check_current_code(manifest)
        spec=manifest["specimens"][str(q["id"])]
        for relative,original_hash in spec["sources"].items():checked(ROOT/relative,original_hash)
        if root/spec["baseline"]!=base or spec["baseline_sha256"]!=q["baseline_sha256"]:
            raise PinViolation("Trial source differs from generation manifest")
    checked(base,q["baseline_sha256"]);model=read(base)
    if model["peer_v3"]["specimen_id"]!=q["id"] or model["peer_v3"]["label"]!=LABEL[mode]:
        raise PinViolation("Wrong specimen or baseline label")
    if mode=="blind" and (q["phase"]!="baseline" or q["settings"] or q["attempt"]!=1):
        raise PinViolation("Blind validation permits only the single sealed baseline")
    try:
        if mode=="calib":
            from validation.peerV3.pipeline_calibration import candidate
            from validation.peerV3.run_specimen import fingerprint
            from validation.peerV3.pipeline_common import apply_v4_timeout
            model=candidate(model,q["settings"])
            apply_v4_timeout(model,manifest)
            # Confirm the active material law accepts the selected strain limits; never repair an invalid candidate.
            _,roles,notes=fingerprint(model)
            recipe=model["peer_v3"]; dec=copy.deepcopy(recipe["mechanisms"])
            commands=construct(model,dec)
            if recipe["mechanisms"]["source"]["configuration"] in ("Double Ended","Cantilever"):
                def quad(r):return (r["emitted_rule"],r["stations_m"],r["weights_m"],r["hinge_lengths_m"])
                if list(map(quad,dec["integration"]["receipts"]))!=list(map(quad,recipe["mechanisms"]["integration"]["receipts"])):
                    raise ValueError("Candidate would change the fixed hinge/integration decision")
            if q["phase"] in ("single","combination") and commands==recipe["actual_material_commands"] and "integration" not in q["settings"]:
                raise ValueError("Parameter is inactive for the emitted material law")
            if "integration" in q["settings"]:
                dec["integration"].update(requested=q["settings"]["integration"],selection="CALIBRATED untested rig")
                dec["hinge"].update(reason="CALIBRATED search on an untested rig; see native weights and stations.")
            if "bond_assumption_MPa" in q["settings"]:
                if not dec["bond"].get("emitted_interfaces"):raise ValueError("Assumed bond interface was not emitted")
                dec["bond"].update(requested="on",applied="emitted",anchorage="assumed",end="I",
                    adjoining_fc_Pa=q["settings"]["bond_assumption_MPa"]*1e6,adjoining_fc_source="assumed",
                    reason="Optional CALIBRATED branch: assumed full anchorage and adjoining concrete strength.")
            recipe.update(actual_material_commands=commands,material_emission_arguments=roles,mechanisms=dec,
                          selection="CALIBRATED trial",calibration_settings=q["settings"],attempt=q["attempt"])
            pv=model["peer_validation"];pv.update(peer_v3=copy.deepcopy(recipe),actual_material_commands=commands,
                         material_emission_arguments=roles,preflight_warnings=notes,calibration_settings=q["settings"])
        recipe=model["peer_v3"];expected=recipe["mechanisms"]["integration"]["receipts"]
        require_positive_integration(expected)
        if any(c["opensees"].get("relax_on_fail") or not c["opensees"].get("equilibrium_recovery")
               for c in model["load_cases"]): raise PinViolation("Missing fixed numerical policy")
        path=folder/("CALIBRATED.mf" if mode=="calib" else "BLIND.mf")
        if mode=="blind":
            with path.open("xb") as f:f.write(base.read_bytes())
            checked(path,q["baseline_sha256"])
        else:write(path,model,create=True)
        record.update(model=path.name,model_sha256=digest(path))
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        result_path=folder/"Cyclic_results.json"
        ok=run_opensees_nonlinear_static(model,str(result_path),"Cyclic")
        output=read(result_path);info=output["info"];eq=info.get("opensees_equilibrium") or {}
        record.update(rung=info.get("recovery_rung"),equilibrium=eq.get("status"),result=result_path.name,
                      result_sha256=digest(result_path),checked_increments=eq.get("checked_increments",0),
                      analysis_outcome=info.get("analysis_outcome"),failed_steps=info.get("failed_steps",[]))
        mapping={"timeout":"timeout","invalid_equilibrium":"invalid equilibrium","unsupported_equilibrium":"invalid equilibrium",
                 "invalid_integration":"invalid integration","unsupported_mechanism":"unsupported"}
        if not ok or output.get("status")!="SUCCESS" or info.get("analysis_outcome")!="complete" or info.get("failed_steps"):
            record["status"]=mapping.get(info.get("analysis_outcome"),"incomplete")
            record["reason"]=str(info.get("failed_steps") or info.get("warnings"))
        elif eq.get("policy")!=POLICY or eq.get("status")!="balanced" or not eq.get("checked_increments") or info.get("relaxed_steps"):
            record.update(status="invalid equilibrium",reason="Unchecked, unbalanced or tolerance-relaxed run")
        else:
            try:require_positive_integration(info.get("opensees_integration"))
            except ValueError as exc:raise MechanismError("invalid_integration",str(exc)) from exc
            if [{k:v for k,v in receipt.items() if k!="native_section"} for receipt in expected]!=info["opensees_integration"]:
                raise MechanismError("invalid_integration","Native readback differs from prepared specification")
            if info["opensees_material_commands"]!=recipe["actual_material_commands"] or info["opensees_bond_interfaces"]!=recipe["mechanisms"]["bond"]["emitted_interfaces"]:
                raise PinViolation("Actual material or connection commands differ from frozen input")
            h=info["opensees_history"];x,y=reference_si(model)
            if h.get("control_dof")!=1 or record["rung"] not in range(5):raise RuntimeError("Unexpected monitor or recovery rung")
            result=compare(x,y,h["u_m"],h["V_N"],equilibrium=eq)
            if not result["complete"] or result["coverage"]!=1 or not result["energy_scorable"]:
                record["reason"]=result.get("energy_reason","Missing complete chronological score")
            else:
                write(folder/"metrics.json",result,create=True)
                record.update(status="passed" if result["accepted"] else "scored miss",force_error=result["curve_error"],
                              energy_error=result["energy_error"],coverage=result["coverage"],matched_samples=result["matched_points"],
                              reference_samples=len(x),cycles=result["closed_cycles"])
    except MechanismError as exc:
        record.update(status="invalid integration" if exc.record["outcome"]=="invalid_integration" else "unsupported",
                      reason=str(exc))
    except MetricError as exc:record.update(status="incomplete",reason=str(exc))
    except ValueError as exc:
        if mode!="calib":raise
        record.update(status="unsupported",reason=f"Candidate rejected: {exc}")
    write(folder/"outcome.json",record,create=True)
    return record

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("request",type=Path);req=p.parse_args().request
    from validation.peerV3.pipeline_runner import exclusive
    with exclusive(req.parent/"worker.lock"):
        if not (req.parent/"outcome.json").exists():
            try:print(json.dumps(run(req),allow_nan=False))
            except PinViolation as exc:
                write(req.parent/"guard_failure.json",{"request_sha256":digest(req),"reason":str(exc)},create=True)
                import sys
                print(str(exc),file=sys.stderr,flush=True)
                raise SystemExit(77) from exc

