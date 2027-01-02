"""Immutable validation inputs; one chronological evaluation per frozen model."""
from collections import Counter
from pathlib import Path
from datetime import datetime, timezone
import argparse, csv, hashlib, json, os, re, sys
import psutil
from validation.peerV3.runtime import HERE, ROOT, LOCK, digest, require_runtime
from validation.peerV3.artifacts import _write_json, _copy_exact
from validation.peerV3.prepare_specimen import preparation_policy, prepare
from validation.peerV3.atomic_io import atomic_replace
from validation.peerV3.mechanism_policy import VERSION

POINTER=HERE/"current_validation.json"
def read(p):return json.loads(Path(p).read_text(encoding="utf-8-sig"))
def signature(obj):return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
def directory(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}",name):raise ValueError("Invalid generation name")
    return HERE/"generations"/name
def write_state(p,obj):
    from uuid import uuid4
    tmp=p.with_name(p.name+"."+uuid4().hex+".tmp");_write_json(tmp,obj);atomic_replace(tmp,p)
def counts(s):return dict(Counter(r["status"] for r in s["specimens"].values()))
def lock_owner(root):
    p=root/"controller.lock.json"
    if not p.exists():return None
    return read(p)
def plan(root,expected=None):
    from validation.peerV3.campaign_controller import inventory
    require_runtime()
    manifest=root/"frozen.json"; pin=digest(manifest); f=read(manifest); s=read(root/"campaign_state.json")
    if f["mode"]!="validation" or f["schema"]!=4 or f["generation"]!=root.name or f["recipe_policy"]!=VERSION:raise ValueError("Wrong generation or schema")
    if (expected and expected!=pin) or s["frozen_sha256"]!=pin:raise ValueError("Frozen validation manifest changed")
    if digest(LOCK)!=f["runtime_lock_sha256"] or preparation_policy()!=f["preparation_policy"]:raise ValueError("Prepared runtime, code or policy changed; create another generation")
    src,hashes=inventory()
    if signature(src)!=f["source_inventory_sha256"] or hashes!=f["inventory_files"]:raise ValueError("Original source inventory changed")
    if len(f["specimens"])!=298 or set(s["specimens"])!=set(f["specimens"]):raise ValueError("Specimen inventory mismatch")
    for p,h in f["reports"].items():
        if digest(root/p)!=h: raise ValueError(f"Changed preparation report: {p}")
    for sid,r in f["specimens"].items():
        a=root/r["audit"]; v=s["specimens"][sid]
        if digest(a)!=r["audit_sha256"]:raise ValueError(f"Changed decision: {sid}")
        if r.get("baseline"):
            b=root/r["baseline"]
            if v["status"]=="pending" and (root/"runs"/sid).exists():raise ValueError(f"Pending record has prior trial artifacts: {sid}")
            if not b.resolve().is_relative_to(root.resolve()) or digest(b)!=r["baseline_sha256"]: raise ValueError(f"Changed baseline: {sid}")
            if v["status"]=="unsupported":raise ValueError(f"Changed disposition: {sid}")
        elif v["status"]!="unsupported":raise ValueError(f"Missing baseline: {sid}")
    return s,f
def material_summary(a):
    cmds=a.get("actual_material_commands",[])
    return ", ".join(dict.fromkeys(str(c[0]) for c in cmds))
def reports(root,rows):
    _write_json(root/"inventory.json",rows)
    flat=[]; aggregated={}
    for r in rows:
        m=r["mechanisms"]; h=m["hinge"]; integ=m["integration"]; src=r["source"]["measured"]
        live=integ["receipts"]
        hinge_basis=("excluded before analysis" if r["status"]=="unsupported" else "empirical supported end" if h["applied"]=="CantileverRadau"
                     else "fu missing" if h["applicability"]=="yes" and h["bar_inputs"]["fu_Pa"] is None
                     else "hinge region does not fit" if h["applicability"]=="yes" else "no established rigid-base cantilever")
        flat.append(dict(id=r["id"],name=r["name"],rig=m["source"]["configuration"],prior=r["prior"],disposition=r["status"],
            reason=r["reason"] or "One frozen validation recipe",hinge_applicability=h["applicability"],requested_hinge=h["requested"],
            applied_hinge=h["applied"],end=h.get("end"),estimated_Lp_m=h.get("estimated_Lp_m"),hinge_basis=hinge_basis,hinge_reason=h["reason"],
            integration=integ["applied"],emitted_stations_m=json.dumps([e["stations_m"] for e in integ["receipts"]]),
            emitted_weights_m=json.dumps([e["weights_m"] for e in integ["receipts"]]),bond_applicability=m["bond"]["applicability"],
            bond=m["bond"]["applied"],bond_reason=m["bond"]["reason"],adjoining_fc_Pa=m["bond"]["adjoining_fc_Pa"],
            equilibrium=m["equilibrium"]["applied"],mesh=live[0]["native_section"]["mesh"] if live else None,
            section_shape=src["shape"],fiber_counts=json.dumps([e["native_section"]["fiber_count"] for e in live]),
            native_integration_commands=json.dumps([e["beam_integration_command"] for e in live]),
            materials=r["materials"],source_citation=m["source"]["citation"],
            evidence=r["source"]["paths"][0],xml=r["source"]["xml_crosscheck"]["member"],audit=r["audit"]))
    for field in ("disposition","rig","hinge_applicability","hinge_basis","applied_hinge","integration","bond_applicability","bond","equilibrium","mesh","materials","reason"):
        aggregated[field]=dict(Counter(str(v[field]) for v in flat))
    aggregated["runnable_mesh_by_shape"]=dict(Counter(f"{v['section_shape']}: {v['mesh']}" for v in flat if v["disposition"]=="pending"))
    aggregated["native_readback"]={
        "fiber_members":sum(len(r["mechanisms"]["integration"]["receipts"]) for r in rows),
        "stations":sum(e["native_section"]["stations_checked"] for r in rows for e in r["mechanisms"]["integration"]["receipts"]),
        "fiber_rows":sum(e["native_section"]["stations_checked"]*e["native_section"]["fiber_count"] for r in rows for e in r["mechanisms"]["integration"]["receipts"])}
    aggregated["changes_from_previous"]=dict(Counter(f"{v['prior']} -> {v['disposition']}" for v in flat))
    with (root/"specimen_decisions.csv").open("x",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=flat[0]); w.writeheader(); w.writerows(flat)
    _write_json(root/"counts.json",aggregated)
    import html
    esc=lambda v:html.escape(str(v or ""))
    with (root/"specimen_decisions.html").open("x",encoding="utf8") as page:
        page.write('<meta charset=utf-8><title>PEER specimen decisions</title><style>body{font:13px system-ui} article{break-inside:avoid;border-top:1px solid #999} h3{margin-bottom:0} p{margin:.35em 0} @page{margin:14mm}</style><h1>PEER V3: '+esc(root.name)+'</h1><p>Source decisions before analysis. All lengths in metres. Print this page for the complete specimen report.</p>')
        for v in flat:
            page.write("<article><h3>"+esc(v['id'])+" &middot; "+esc(v['name'])+"</h3><p>"+esc(v['rig'])+" | "+esc(v['disposition'])+": "+esc(v['reason'])+"</p><p>Hinge: "+esc(v['applied_hinge'])+"; "+esc(v['hinge_reason'])+"<br>Bond: "+esc(v['bond_reason'])+"<br>Integration: "+esc(v['integration'])+"; stations "+esc(v['emitted_stations_m'])+"; weights "+esc(v['emitted_weights_m'])+"<br>Equilibrium: "+esc(v['equilibrium'])+"<br>Fiber mesh: "+esc(v['mesh'] or "not emitted")+"; counts "+esc(v['fiber_counts'])+"; material commands: "+esc(v['materials'] or "none")+"<br>Source: "+esc(v['source_citation'])+"; PEER XML "+esc(v['xml'])+'</p><a href="'+esc(v['audit'])+'">Specimen sources, inputs and verification</a></article>')
def prepare_generation(name):
    from validation.peerV3.campaign_controller import inventory
    from validation.peerV3.verify_sources import verify
    root=directory(name)
    if root.exists():raise FileExistsError("Generation preserved; choose a new --generation")
    require_runtime();src,hashes=inventory();prior=read(HERE/"campaign_state.json")
    root.mkdir(parents=True);records={}; pins={};rows=[]
    for candidate in src:
        sid=candidate["specimen_id"]; key=str(sid)
        result=prepare(sid,root/"specimens"); a=read(result["audit_path"]); rel=Path(result["audit_path"]).relative_to(root).as_posix()
        status="pending" if result["status"]=="prepared" else "unsupported"
        pin=dict(audit=rel,audit_sha256=digest(root/rel),status=status)
        if status=="pending":
            b=Path(result["baseline_model_path"]);pin.update(baseline=b.relative_to(root).as_posix(),baseline_sha256=digest(b))
            d=read(b);meta=d["peer_v3"]
            assert meta==d["peer_validation"]["peer_v3"] and meta["mode"]=="validation"
            assert meta["actual_material_commands"]==a["actual_material_commands"]==d["peer_validation"]["actual_material_commands"]
            assert len(a["mechanisms"]["integration"]["receipts"])==len(d["elements"]) and all(e["verified"] for e in a["mechanisms"]["integration"]["receipts"])
            frames={frame["frame"]:frame for frame in a["current_section_preflight"]["planned_mesh"]["frames"]}
            for e in a["mechanisms"]["integration"]["receipts"]:
                live=e["native_section"]; planned=frames[e["member"]]
                assert live["mesh"]==planned["policy"]["mode"] and live["fiber_count"]==planned["fiber_count"]
            assert all(c["opensees"]["safety_check"] and not c["opensees"]["relax_on_fail"] for c in d["load_cases"])
        rows.append(dict(id=sid,name=candidate["name"],status=status,prior=prior["specimens"][key]["status"],reason=a.get("reason"),source=a["source_record"],
            mechanisms=a["mechanisms"],materials=material_summary(a),audit=rel,mesh={k:v for k,v in (a.get("current_section_preflight",{}).get("planned_mesh") or {}).items() if k in ("mode","fallback","active_dofs")}))
        pins[key]=pin; records[key]=dict(status=status)
        if len(rows)%25==0:print(f"Reviewed {len(rows)}/298",flush=True)
    reports(root,rows)
    s=dict(schema=4,status="preparing",generation=name,mode="validation",controller=None,current_specimen_ids=[],active_trials=0,
           inventory=src,specimens=records);write_state(root/"campaign_state.json",s)
    verification=verify(root);_write_json(root/"source_verification.json",verification)
    report_names=("inventory.json","source_verification.json","specimen_decisions.csv","specimen_decisions.html","counts.json")
    f=dict(schema=4,mode="validation",generation=name,recipe_policy=VERSION,preparation_policy=preparation_policy(),runtime_lock_sha256=digest(LOCK),
           source_inventory_sha256=signature(src),inventory_files=hashes,prior_checkpoint_sha256=digest(HERE/"campaign_state.json"),specimens=pins,
           reports={p:digest(root/p) for p in report_names},numerics="One attempt; ordinary fixed cutbacks/algorithms; no tolerance relaxation. 300 s deadline.",
           acceptance="complete balanced chronology, force RMSE/peak <=0.15 and matched loop-area error <=0.15; no structural warning requiring review")
    _write_json(root/"frozen.json",f);s.update(status="ready",frozen_sha256=digest(root/"frozen.json"),counts=counts(s));write_state(root/"campaign_state.json",s)
    plan(root,s["frozen_sha256"])
    write_state(POINTER,dict(generation=name,frozen_sha256=s["frozen_sha256"]))
    return root
def verify_worker(path,model):
    root=path.parents[2]
    if root.parent!=HERE/"generations" or path.parent.parent!=root/"runs":raise ValueError("Validation worker requires a generation trial path")
    pointer=read(POINTER);f=read(root/"frozen.json");key=str(model["peer_v3"]["specimen_id"]);r=f["specimens"][key]
    if (root.name!=pointer["generation"] or digest(root/"frozen.json")!=pointer["frozen_sha256"] or
        preparation_policy()!=f["preparation_policy"] or digest(path)!=r["baseline_sha256"] or path.parent.name!=key or
        read(root/"campaign_state.json")["specimens"][key]["status"]!="running"):raise ValueError("Validation worker recipe/generation/code pin mismatch")
def status(root,expected):
    s,f=plan(root,expected);run=root/"runs";results=list(run.rglob("*_metrics.json")) if run.exists() else []
    return dict(generation=root.name,status=s["status"],mode="validation",source_entries=416,source_flexure=298,counts=counts(s),
        controller=lock_owner(root),current_specimen_ids=s["current_specimen_ids"],active_trials=s["active_trials"],campaign_results=len(results),
        trial_files=sum(1 for p in run.rglob("*") if p.is_file()) if run.exists() else 0,
        frozen_sha256=digest(root/"frozen.json"),checkpoint_sha256=digest(root/"campaign_state.json"),
        runtime_lock_sha256=f["runtime_lock_sha256"],code_policy_sha256=signature(f["preparation_policy"]),
        source_inventory_sha256=f["source_inventory_sha256"],launch_plan="one hash-verified baseline per pending record; worker.py, no material search")
def launch(root,expected):
    # The read-only plan and guard are identical to --status. Never resume
    # an interrupted attempt by silently starting another physical recipe.
    from validation.peerV3.run_specimen import execute
    s,f=plan(root,expected)
    if s["status"]=="complete":return
    if s["current_specimen_ids"]:raise RuntimeError("Review the interrupted specimen and retained artifacts before resuming")
    lock=root/"controller.lock.json"
    with lock.open("x",encoding="utf8") as l:json.dump(dict(pid=os.getpid(),created=psutil.Process().create_time()),l)
    try:
        for key,row in s["specimens"].items():
            if row["status"]!="pending":continue
            r=f["specimens"][key];model=root/"runs"/key/"frozen.mf"
            if model.parent.exists():raise RuntimeError("Prior trial artifacts preserved: "+key)
            _copy_exact(root/r["baseline"],model)
            s.update(status="running",current_specimen_ids=[int(key)],active_trials=1);row["status"]="running"
            write_state(root/"campaign_state.json",s)
            metric=execute(model);outcome=metric["outcome"]
            if outcome=="scored":
                outcome="review_required" if metric.get("review_required") else "scored_pass" if metric["accepted"] else "scored_miss"
            row.update(status=outcome,metrics=str(model.with_name("frozen_metrics.json").relative_to(root)),attempts=1)
            s.update(current_specimen_ids=[],active_trials=0,counts=counts(s));write_state(root/"campaign_state.json",s)
        s["status"]="complete";write_state(root/"campaign_state.json",s)
    finally:lock.unlink()
def main():
    p=argparse.ArgumentParser(description=__doc__);g=p.add_mutually_exclusive_group(required=True)
    for cmd in ("prepare","status","all-flexure"):g.add_argument("--"+cmd,action="store_true")
    p.add_argument("--mode",choices=["validation"],default="validation");p.add_argument("--generation");args=p.parse_args()
    if args.prepare:
        name=args.generation or datetime.now(timezone.utc).strftime("unfitted_%Y%m%d_%H%M%S")
        root=prepare_generation(name)
    pointer=read(POINTER);root=directory(args.generation or pointer["generation"])
    if root.name!=pointer["generation"]:raise ValueError("Generation differs from the verified active pointer")
    if args.all_flexure:launch(root,pointer["frozen_sha256"])
    print(json.dumps(status(root,pointer["frozen_sha256"]),indent=2))
