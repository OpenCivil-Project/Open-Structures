"""Immutable preparation and read-only verification for the two PEER campaigns."""
import csv
import hashlib
import html
import json
import os
import uuid
import tempfile
from collections import Counter
from pathlib import Path

from validation.peerV3.runtime import ROOT, HERE, LOCK, digest, require_runtime
from validation.peerV3.atomic_io import atomic_replace

GENERATIONS={"blind":"blind_20261129","calib":"v4_20261129"}
LABEL={"blind":"BLIND","calib":"CALIBRATED"}
ARCHIVE=ROOT.parent/"OpenCivil-Archive"/"unfitted_20261128_v7"
V7_PIN="0287667fdac014d35519a7bd0d0a9171d94478c00f3e73a27482917ce2403c6b"
FILES=("manifest.json","prepared_checkpoint.json","decisions.csv","decisions.html","counts.json","sources.json")
CAP=60
BLIND_ATTEMPT_SECONDS=1800
V4_RUNG_SECONDS=90
def generation(mode):
    return ROOT/"validation"/{"blind":"V3_blind","calib":"V4"}[mode]/GENERATIONS[mode]

def timeout_policy(mode):
    if mode=="blind":return {"timeout_seconds":BLIND_ATTEMPT_SECONDS}
    if mode!="calib":raise ValueError(mode)
    return {"rung_timeout_seconds":V4_RUNG_SECONDS,"on_rung_timeout":"end_attempt_without_retry"}

def v4_rung_seconds(manifest):
    expected=timeout_policy("calib")
    if (manifest.get("mode")!="calib" or manifest.get("generation")!=GENERATIONS["calib"]
            or "timeout_seconds" in manifest or type(manifest.get("rung_timeout_seconds")) is not int
            or any(manifest.get(k)!=v for k,v in expected.items()) or manifest.get("attempt_cap")!=CAP):
        raise PinViolation("Incorrect V4 rung timeout policy or attempt budget")
    return manifest["rung_timeout_seconds"]

def apply_v4_timeout(model,manifest):
    from core.opensees_port.os_rung_worker import SETTING
    seconds=v4_rung_seconds(manifest)
    for case in model["load_cases"]:
        block=case["opensees"]
        if block.get("equilibrium_recovery") is not True:
            raise PinViolation("V4 requires the recovery ladder for every case")
        block[SETTING]=seconds
def read(p):
    return json.loads(Path(p).read_bytes())
def signature(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
def write(p,value,*,create=False):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    payload=(json.dumps(value,indent=2,ensure_ascii=(p.suffix.lower()==".mf"),allow_nan=False)+"\n").encode()
    if create:
        # Do not expose a partially written immutable request or result to a restarting controller.
        tmp=p.with_name(p.name+"."+uuid.uuid4().hex+".tmp")
        with tmp.open("xb") as f:f.write(payload);f.flush();os.fsync(f.fileno())
        try:os.link(tmp,p)
        finally:tmp.unlink()
    else:
        tmp=p.with_name(p.name+"."+uuid.uuid4().hex+".tmp")
        with tmp.open("xb") as f:f.write(payload);f.flush();os.fsync(f.fileno())
        atomic_replace(tmp,p)
class PinViolation(RuntimeError):
    """Immutable input is missing or changed. A campaign must stop on this condition."""

def checked(p,expected):
    if not Path(p).is_file() or digest(p)!=expected:raise PinViolation(f"SHA-256 mismatch or missing file: {p}")
def csvout(p,fields,rows):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name(p.name+"."+uuid.uuid4().hex+".tmp")
    with tmp.open("x",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore");w.writeheader();w.writerows(rows)
    atomic_replace(tmp,p)
def archive_reference():
    checked(ARCHIVE/"frozen.json",V7_PIN)
    old=read(ARCHIVE/"frozen.json")
    checked(ARCHIVE/"inventory.json",old["reports"]["inventory.json"])
    policy=old["preparation_policy"]
    for name in ("validation/peer/specimens_manifest.csv","validation/peerV3/evidence/peer_original_xml.zip",
                 "validation/peerV3/evidence/tanaka_detail.pdf"):
        checked(ROOT/name,policy["code_sha256"][name])
    manual=policy["manual_evidence"];checked(ROOT/manual["path"],manual["sha256"])
    return old,{str(r["id"]):r for r in read(ARCHIVE/"inventory.json")}
def code_pins():
    from validation.peerV3.prepare_specimen import preparation_policy
    paths=set(preparation_policy()["code_sha256"])
    paths.update(p.relative_to(ROOT).as_posix() for p in HERE.glob("pipeline*") if p.is_file())
    paths.update(("validation/peerV3/verify_runtime.py","validation/peerV3/verify_sources.py",
                  "tools/peer_v3.ps1","core/opensees_port/os_recovery.py","core/opensees_port/os_case_scope.py"))
    paths.update(("core/api/adapter.py", "app/section_designer/gmsh_session.py", "app/section_designer/section_worker.py",
                  "app/section_designer/section_viewer_dialogs.py", "app/graphic/_vbo_transparency.py",
                  "examples/staged_springs.py", "validation/tidy.py", "tests/solid_performance_support.py",
                  "tests/test_animation_general_sections.py", "tests/test_function_dialog_ui.py", "tests/test_solid_frame_case.py",
                  "tests/test_opensees_confinement_integration.py", "tests/test_physical_integration.py",
                  "tests/test_equilibrium_recovery.py","tests/test_requested_case_scope.py","tests/test_case_override_ui.py",
                  "tests/test_zero_joint_spring.py","tests/test_member_option_schema.py","tests/test_verified_preload_reporting.py","tests/test_opensees_export_runner.py",
                  "tests/test_planar_bond_tip.py","tests/test_opensees_overlay_legend.py",
                  "tests/test_peer_pipeline_contracts.py","tests/test_opensees_strip_settings.py","app/startup.py",
                  "app/profile_solve.py","OpenStructures.spec","tools/tests/test_release_packaging.py",
                  "validation/linear_modal/runner.py","auth_web/firebase.cmd","docs/PEER_V3_CURRENT_SPEC.md"))
    paths.update(("tools/reuse_verified_google_provider.cjs","tests/test_opensees_section_overlay_canvas.py","docs/OPENSEES_STATIC_MECHANISMS.md",
                  "validation/peerV3/README.md","Documentation/performance_database_manual_1-0.pdf",
                  "Example_Project/Staged_Three_Story_Demo/Staged_Three_Story_Demo.mf"))
    paths.update((
        "tests/scratch_paths.py",
        "tests/test_opensees_buckling_worker_integration.py",
        "tests/test_solid_acceptance_case.py",
        "tests/test_solid_acceptance_runner.py",
        "tests/test_solid_assembly_acceleration.py",
        "tests/test_solid_backends.py",
        "tests/test_solid_hex8_acceptance_runner.py",
        "tests/test_solid_hex8_cantilever.py",
        "tests/test_solid_hex8_dialog.py",
        "tests/test_solid_hex8_engine.py",
        "tests/test_solid_hex8_formulation.py",
        "tests/test_solid_hex8_load_transfer.py",
        "tests/test_solid_hex8_viewer.py",
        "tests/test_solid_real_performance_oracle.py",
        "tests/test_solid_run_finalizer.py",
    ))
    return {p:digest(ROOT/p) for p in sorted(paths)}
def publish_generation(staging,final):
    """Expose pins last even when an active Windows file indexer prevents moving the whole tree."""
    import shutil
    staging=Path(staging);final=Path(final)
    if final.exists():raise FileExistsError(final)
    final.parent.mkdir(parents=True,exist_ok=True)
    try:staging.rename(final);return
    except PermissionError:
        # Keep the original immutable staging artifacts. A partial copy has no pins and cannot be run.
        final.mkdir(exist_ok=False)
    for source in sorted(staging.rglob("*")):
        rel=source.relative_to(staging)
        if rel.as_posix()=="pins.json":continue
        dest=final/rel
        if source.is_symlink() or source.is_junction():raise ValueError("Unexpected linked preparation artifact")
        if source.is_dir():dest.mkdir(exist_ok=True);continue
        dest.parent.mkdir(parents=True,exist_ok=True)
        with source.open("rb") as src,dest.open("xb") as dst:shutil.copyfileobj(src,dst,1024*1024)
        checked(dest,digest(source))
    seals=read(staging/"pins.json")
    for n in ("manifest.json","prepared_checkpoint.json"):checked(final/n,seals[n])
    write(final/"pins.json",seals,create=True)
    checked(final/"pins.json",digest(staging/"pins.json"))

def check_rule(record, old_rule, emitted):
    """Independent source-only audit of the prospective integration decision."""
    import math
    src=record["source_record"]["measured"];rig=src["loading"]["configuration"]
    L=src["loading"]["L_inflection_m"];strength=src["longitudinal_steel"]
    fu,fy=strength["fu_MPa"],strength["fy_MPa"];db=src["reinforcement"]["bar_diameter_mm"]
    lp=None
    if fu is not None and fy and db:
        lp=min(0.2*(fu/fy-1.),0.08)*L + 0.022*fy*(db/1000.)
    expected=("CantileverRadau" if (lp is not None and 0<4*lp<L) else "Lobatto") if rig=="Double Ended" else (
             old_rule if rig=="Cantilever" else "Lobatto")
    r,=emitted
    if r["emitted_rule"]!=expected or r["verified"] is not True or r["signed_interior_weights"]:
        raise ValueError("Native integration disagrees with independent source decision")
    if not all(math.isfinite(v) and 0<=v<=L for v in r["stations_m"]) or not all(w>0 and math.isfinite(w) for w in r["weights_m"]):
        raise ValueError("Native stations or weights are invalid")
    if expected=="CantileverRadau":
        li,lj=r["hinge_lengths_m"]
        if lp is None or not math.isclose(li,lp,rel_tol=1e-12,abs_tol=1e-14) or lj!=0.:
            raise ValueError("Hinge is not automatic at the fixed support/loading block")
        if rig=="Double Ended":
            x=[0.,8*lp/3.,(L+4*lp)/2];w=[lp,3*lp,L-4*lp]
            if not all(len(got)==3 and all(math.isclose(v,t,rel_tol=2e-9,abs_tol=1e-14) for v,t in zip(got,want))
                       for got,want in ((r["stations_m"],x),(r["weights_m"],w))):
                raise ValueError("Double Ended loading-block station or weight differs from its physical rule")

def catalog_decisions(label, flexure_rows):
    """Give each original manifest row exactly one disposition, including records outside both campaigns."""
    import re
    source = ROOT / "validation" / "peer"
    indexed = {int(row["id"]): row for row in flexure_rows}
    manifest_path = source / "specimens_manifest.csv"
    origin = list(csv.DictReader(manifest_path.read_text(encoding="utf-8-sig").splitlines()))
    if len(origin)!=416 or len({int(row["id"]) for row in origin})!=len(origin):
        raise ValueError("Source disposition report requires 416 unique catalog IDs")
    out = []
    for entry in origin:
        sid = int(entry["id"]); folder = (source / entry["folder"]).resolve()
        if not folder.is_relative_to(source.resolve()):raise ValueError("Source disposition path escapes the catalog")
        metadata = folder/"metadata.txt"
        match = re.search(r"(?im)^Failure Type:[ \t]*([^\r\n]*)",metadata.read_text(encoding="utf-8-sig"))
        if not match:raise ValueError(f"Missing source failure classification for {sid}")
        failure = match.group(1).strip(); selection = indexed.get(sid)
        if (failure == "Flexure") != (selection is not None):
            raise ValueError(f"Source catalog and prospective flexure cohort disagree at {sid}")
        out.append(dict(label=label,id=sid,specimen=entry["name"],failure_type=failure,
                        disposition=selection["disposition"] if selection else "outside cohort",
                        reason=selection["reason"] if selection else f"Source failure type is {failure!r}; campaign requires Flexure",
                        integration=selection["integration"] if selection else "",
                        metadata=metadata.relative_to(ROOT).as_posix(),metadata_sha256=digest(metadata),
                        history_sha256=digest(folder/"force_displacement.txt")))
    return out


def prepare(mode):
    from validation.peerV3.campaign_controller import inventory
    from validation.peerV3.prepare_specimen import prepare as build
    from validation.peerV3.mechanism_policy import require_positive_integration
    from validation.peerV3.verify_sources import verify as verify_xml
    require_runtime()
    root=generation(mode)
    if (root/"pins.json").exists():return verify(mode)
    if root.exists():raise FileExistsError(f"Unsealed generation preserved: {root}")
    frozen,previous=archive_reference()
    cohort,source_manifest=inventory()
    if signature(cohort)!=frozen["source_inventory_sha256"] or source_manifest!=frozen["inventory_files"]:
        raise ValueError("Recorded original inventory no longer matches v7")
    effective=code_pins();label=LABEL[mode];final=root
    staging=ROOT/"scratch"/"peer-preparation";staging.mkdir(parents=True,exist_ok=True)
    root=Path(tempfile.mkdtemp(prefix=GENERATIONS[mode]+"-",dir=staging))
    print("Building immutable baselines in",root,flush=True)
    rows=[];pins={};old_rows=[];states={}
    for original in cohort:
        sid=original["specimen_id"];key=str(sid);old=previous[key]
        result=build(sid,root/"specimens",label=label)
        audit_path=Path(result["audit_path"]);a=read(audit_path)
        checks={name:original[k] for name,k in (("metadata.txt","metadata_sha256"),("force_displacement.txt","history_sha256"))}
        if a["source_hashes"]!=checks or old["source"]["sha256"]!=checks:raise ValueError(f"Source pins differ for {sid}")
        status="pending" if result["status"]=="prepared" else "unsupported"
        pin={"audit":audit_path.relative_to(root).as_posix(),"audit_sha256":digest(audit_path),"disposition":status,
             "label":label,"sources":dict(zip(old["source"]["paths"],[checks[Path(x).name] for x in old["source"]["paths"]]))}
        m=a["mechanisms"]; it=m["integration"]; h=m["hinge"]; rc=it["receipts"]
        old_it=old["mechanisms"]["integration"]["applied"]
        record={"label":label,"id":sid,"specimen":original["name"],"rig":m["source"]["configuration"],"disposition":status,
             "reason":a.get("reason") or h["reason"],"integration":it["applied"],"v7_integration":old_it,"v7_disposition":old["status"],
             "estimated_Lp_m":h.get("estimated_Lp_m"),"end":h.get("end") if status=="pending" and it["applied"]=="CantileverRadau" else None,
             "weights_m":json.dumps([r["weights_m"] for r in rc]),"stations_m":json.dumps([r["stations_m"] for r in rc]),
             "active_dofs":None,"mesh":None,"materials":old["materials"] if status=="pending" else None,
             "equilibrium":m["equilibrium"]["applied"],"source":old["source"]["paths"][0],"audit":pin["audit"]}
        if old["status"]!=status:
            raise ValueError(f"Unexpected change of v7 eligibility for {sid}: {old['status']} -> {status}; inspect before sealing")
        if status=="pending":
            b=Path(result["baseline_model_path"]);checked(b,a["baseline_sha256"]);data=read(b);require_positive_integration(rc)
            check_rule(a,old_it,rc)
            olda=frozen["specimens"][key]
            if not olda.get("baseline"):raise ValueError(f"New support requires an independently reviewed material recipe: {sid}")
            op=ARCHIVE/olda["audit"];checked(op,olda["audit_sha256"])
            if a["actual_material_commands"]!=read(op)["actual_material_commands"]:raise ValueError(f"Frozen v7 material commands changed for {sid}")
            from core.opensees_port.os_equilibrium import POLICY
            if m["equilibrium"]["policy"]!=POLICY or m["bond"]["emitted_interfaces"]:
                raise ValueError(f"Unverified equilibrium policy or active bond: {sid}")
            for case in data["load_cases"]:
                block=case["opensees"]
                if block["relax_on_fail"] or not block["safety_check"] or block.get("bar_slip") or block.get("shear_spring"):
                    raise ValueError(f"Disabled safety policy or active slip/shear for {sid}")
                if block.get("equilibrium_recovery") is not True:raise ValueError(f"Missing recovery policy in {sid} {case['name']}")
            pin.update(baseline=b.relative_to(root).as_posix(),baseline_sha256=a["baseline_sha256"])
            record.update(active_dofs=json.dumps(data["info"]["active_dofs"]),mesh=rc[0]["native_section"]["mesh"])
        elif (audit_path.parent/"baseline.mf").exists():raise ValueError(f"Unsupported specimen {sid} has a model")
        pins[key]=pin;states[key]={"status":status};rows.append(record)
        old_rows.append(dict(id=sid,name=original["name"],status=status,source=a["source_record"],audit=pin["audit"]))
        if len(rows)%25==0:print(f"{label}: prepared {len(rows)}/{len(cohort)}",flush=True)
    if len(pins)!=len(rows) or len(rows)!=298:raise ValueError("Dispositions are not unique and exhaustive")
    # verify_sources rechecks original fields individually against the same-ID XML and every chronological sample.
    write(root/"inventory.json",old_rows,create=True)
    initial=dict(generation=GENERATIONS[mode],mode=mode,label=label,controller=None,current_specimen_ids=[],active_trials=0,
                 status="ready",inventory=cohort,specimens=states)
    xml=verify_xml(root,source_inventory=cohort);write(root/"sources.json",xml,create=True)
    aggregate={field:dict(Counter(str(r[field]) for r in rows)) for field in ("disposition","integration","rig","mesh")}
    aggregate["changes_from_v7"]=dict(Counter(f"{r['v7_disposition']}/{r['v7_integration']} -> {r['disposition']}/{r['integration']}" for r in rows))
    aggregate["pending_integration"]=dict(Counter(r["integration"] for r in rows if r["disposition"]=="pending"))
    aggregate["pending_rig_and_rule"]=dict(Counter(f"{r['rig']} / {r['integration']}" for r in rows if r["disposition"]=="pending"))
    aggregate["pending_by_rig"]=dict(Counter(r["rig"] for r in rows if r["disposition"]=="pending"))
    complete_catalog=catalog_decisions(label,rows)
    aggregate["original_catalog"]=dict(Counter(r["disposition"] for r in complete_catalog))
    csvout(root/"catalog_dispositions.csv",tuple(complete_catalog[0]),complete_catalog)
    write(root/"counts.json",aggregate,create=True);csvout(root/"decisions.csv",list(rows[0]),rows)
    fields=("id","specimen","rig","disposition","v7_integration","integration","reason","estimated_Lp_m","weights_m","stations_m","mesh","active_dofs","equilibrium")
    esc=lambda v:html.escape(str(v) if v is not None else "")
    outside=[r for r in complete_catalog if r["disposition"]=="outside cohort"]
    all_link='<p><a href="catalog_dispositions.csv">All original catalog dispositions (CSV)</a></p>'
    outside_table='<h2>Outside the flexure cohort</h2><table border="1"><tr><th>ID</th><th>Specimen</th><th>Source failure type</th></tr>'+''.join(
        '<tr><td>'+str(r["id"])+'</td><td>'+esc(r["specimen"])+'</td><td>'+esc(r["failure_type"])+'</td></tr>' for r in outside)+'</table>'
    (root/"decisions.html").write_text('<meta charset=utf-8><title>'+label+' specimen decisions</title><h1>'+label+
        ' — frozen decisions</h1><table border="1"><thead><tr>'+''.join('<th>'+esc(k)+'</th>' for k in fields)+
        '</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(r[k])+'</td>' for k in fields)+'</tr>' for r in rows)+'</tbody></table>'+all_link+outside_table,encoding="utf8")
    manifest=dict(schema=1,generation=GENERATIONS[mode],mode=mode,label=label,code_sha256=effective,runtime_sha256=digest(LOCK),
                  v7_reference_sha256=V7_PIN,source_inventory_sha256=signature(cohort),inventory_files=source_manifest,
                  specimens=pins,attempt_cap=1 if mode=="blind" else CAP,**timeout_policy(mode),
                  reports={n:digest(root/n) for n in ("inventory.json","sources.json","counts.json","decisions.csv","decisions.html","catalog_dispositions.csv")})
    write(root/"manifest.json",manifest,create=True)
    initial["manifest_sha256"]=digest(root/"manifest.json")
    initial["plan_signature"]=signature(states)
    write(root/"prepared_checkpoint.json",initial,create=True);write(root/"campaign_state.json",initial,create=True)
    write(root/"pins.json",{n:digest(root/n) for n in ("manifest.json","prepared_checkpoint.json")},create=True)
    if code_pins()!=effective:raise ValueError("Code changed during preparation; staging preserved")
    publish_generation(root,final)
    return verify(mode)

def check_current_code(manifest):
    if manifest["code_sha256"]!=code_pins() or digest(LOCK)!=manifest["runtime_sha256"]:
        raise PinViolation("Code or runtime differs from the sealed generation")

def check_checkpoint(state_bytes, initial, seal):
    state = json.loads(state_bytes)
    for key in ("generation", "mode", "label", "manifest_sha256", "plan_signature", "inventory"):
        if state.get(key) != initial.get(key):
            raise PinViolation(f"Immutable checkpoint field changed: {key}")
    if state.get("status") == "ready" and hashlib.sha256(state_bytes).hexdigest() != seal["prepared_checkpoint.json"]:
        raise PinViolation("Ready checkpoint differs from its sealed bytes")
    if state.get("status") not in {"ready", "running", "interrupted", "complete"}:
        raise PinViolation("Unknown campaign checkpoint status")
    return state


def verify(mode,*,native=False):
    from validation.peerV3.campaign_controller import inventory
    require_runtime();root=generation(mode);seal=read(root/"pins.json")
    for n in ("manifest.json","prepared_checkpoint.json"):checked(root/n,seal[n])
    m=read(root/"manifest.json");state_bytes=(root/"campaign_state.json").read_bytes();s=json.loads(state_bytes);old,_=archive_reference()
    if m["mode"]!=mode or m["generation"]!=GENERATIONS[mode] or s.get("manifest_sha256")!=seal["manifest.json"]:
        raise ValueError("Wrong mode, generation, or checkpoint manifest")
    check_current_code(m)
    if mode=="calib":v4_rung_seconds(m)
    cohort,ref=inventory()
    if signature(cohort)!=old["source_inventory_sha256"] or signature(cohort)!=m["source_inventory_sha256"] or ref!=m["inventory_files"]:
        raise ValueError("Original source inventory changed")
    if set(s["specimens"])!=set(m["specimens"]) or len(m["specimens"])!=298:raise ValueError("Disposition mismatch")
    for n,h in m["reports"].items():checked(root/n,h)
    initial=read(root/"prepared_checkpoint.json")
    check_checkpoint(state_bytes,initial,seal)
    if initial["specimens"]!={key:{"status":pin["disposition"]} for key,pin in m["specimens"].items()}:
        raise ValueError("Prepared dispositions differ")
    if initial.get("plan_signature")!=signature(initial["specimens"]):
        raise ValueError("Prepared checkpoint plan changed")
    inspected=0
    for key,pin in m["specimens"].items():
        a=root/pin["audit"];checked(a,pin["audit_sha256"])
        for relative,original_hash in pin["sources"].items():
            checked(a.parent/"source"/Path(relative).name,original_hash)
        if pin["disposition"]=="unsupported" and s["specimens"][key]["status"]!="unsupported":raise ValueError("Unsupported disposition changed")
        if "baseline" in pin:
            p=root/pin["baseline"];checked(p,pin["baseline_sha256"])
            if mode=="calib":
                from core.opensees_port.os_rung_worker import rung_seconds
                if not all(c["opensees"].get("equilibrium_recovery") is True and
                           rung_seconds(c["opensees"])==m["rung_timeout_seconds"] for c in read(p)["load_cases"]):
                    raise PinViolation(f"Baseline rung policy differs for specimen {key}")
            if native:
                from validation.peerV3.mechanism_policy import construct
                import copy
                model=read(p);recipe=model["peer_v3"];dec=copy.deepcopy(recipe["mechanisms"])
                # Ordinary desktop installations can use their local ANSI code page. Escaped JSON
                # preserves specimen names, references and source notes exactly on every installation.
                import contextlib, io
                from core.model import StructuralModel
                with contextlib.redirect_stdout(io.StringIO()):
                    opened=StructuralModel("Verify prepared model");opened.load_from_file(str(p))
                if (opened.peer_validation != model["peer_validation"] or opened.name!=model["info"]["name"] or
                    set(opened.load_cases)!=set(c["name"] for c in model["load_cases"]) or
                    len(opened.elements)!=len(model["elements"]) or list(opened.active_dofs)!=model["info"]["active_dofs"]):
                    raise ValueError(f"Desktop model readback differs from the frozen baseline for {key}")
                from core.opensees_port.os_equilibrium import POLICY
                if dec["equilibrium"]["policy"]!=POLICY or not all(
                    c["opensees"].get("equilibrium_recovery") is True and c["opensees"].get("safety_check") is True
                    and c["opensees"].get("relax_on_fail") is False for c in model["load_cases"]):
                    raise ValueError(f"Equilibrium policy lost for {key}")
                cmds=construct(model,dec)
                if cmds!=recipe["actual_material_commands"] or dec["integration"]["receipts"]!=recipe["mechanisms"]["integration"]["receipts"]:
                    raise ValueError(f"Native integration or materials changed for {key}")
                inspected+=1
    return dict(label=LABEL[mode],generation=m["generation"],manifest_sha256=seal["manifest.json"],
                prepared_checkpoint_sha256=seal["prepared_checkpoint.json"],checkpoint_sha256=hashlib.sha256(state_bytes).hexdigest(),
                counts=dict(Counter(v["status"] for v in s["specimens"].values())),controller=s["controller"],current_specimen_ids=s["current_specimen_ids"],
                active_trials=s["active_trials"],status=s["status"],native_models_rebuilt=inspected,
                active_specimens={str(i):s["specimens"][str(i)] for i in s["current_specimen_ids"]},
                results_directory_exists=(root/"results").exists(),
                trial_files=sum(1 for _ in (root/"results").rglob("request.json")) if (root/"results").exists() else 0,
                result_files=sum(1 for _ in (root/"results").rglob("outcome.json")) if (root/"results").exists() else 0)
