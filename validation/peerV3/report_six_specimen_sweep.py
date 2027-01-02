"""Read ordinary six-specimen search output; report all attempts and plot only audited full histories."""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path, PureWindowsPath
import time

from validation.peerV3.metrics import compare, match_targets, reference_si
from validation.peerV3.runtime import HERE, digest
from validation.peerV3.six_specimen_sweep import DEST, IDS

OUTPUT=HERE/"reports"/"six_specimen_sweep_20261127"
DIAG=HERE/"_verification"/"c5_integration_20261127"
OLD=HERE/"_verification"/"feature_pilot_20261127"
SHORT={3:"Gill No. 3",18:"Tanaka Unit 1",22:"Tanaka Unit 5",24:"Tanaka Unit 7",175:"Matamoros C10-05N",181:"Matamoros C5-00N"}


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


def write_csv(path, records):
    if not records:
        raise ValueError(f"No rows: {path}")
    with path.open("w",newline="",encoding="utf8") as out:
        writer=csv.DictWriter(out,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def history(path):
    model=read(path)
    metric=read(path.with_name(path.stem+"_metrics.json"))
    res=read(path.with_name(path.stem+"_Cyclic_results.json"))["info"]
    u,f=reference_si(model)
    h=res["opensees_history"]; initial=tuple(model["peer_v3"]["initial_lateral_state"])
    checked=compare(u,f,h["u_m"],h["V_N"],failed_steps=res.get("failed_steps"),initial=initial)
    for k in ("curve_error","energy_error","matched_points","closed_cycles"):
        assert abs(checked[k]-metric[k])<1e-9
    assert len(u)==metric["matched_points"] and res["fiber_elements"]==1
    return u,f,match_targets(u,h["u_m"],h["V_N"],initial=initial),h,metric


def pct(value):
    return None if value is None else 100*value


def style(ax):
    ax.spines[["right","top"]].set_visible(False)
    ax.axhline(0,color="#bfc7ca",lw=.65,zorder=0)
    ax.axvline(0,color="#bfc7ca",lw=.65,zorder=0)
    ax.tick_params(labelsize=9)


def diagram():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    out=HERE/"reports"/"c5_integration_20261127"
    out.mkdir(parents=True,exist_ok=True)
    fig,axes=plt.subplots(1,3,figsize=(13,4.8))
    fig.subplots_adjust(left=.063,right=.988,top=.73,bottom=.17,wspace=.26)
    fig.text(.063,.945,"C5-00N  |  One change to member integration",weight="bold",fontsize=18,color="#172e39")
    fig.text(.063,.864,"Same measured section, Concrete01 / Steel02, Mander confinement and 1,955 targets. Experiment in black.",fontsize=10.5)
    colors={"old":"#a1491f","new":"#006f97","exp":"#222c31"}
    hist={}
    for ax,label,path,title in zip(axes[:2],("old","new"),(OLD/"181"/"fallback_source.mf",DIAG/"fallback_source_lobatto5.mf"),("Original HingeRadau","Five-point Lobatto")):
        u,obs,pred,h,m=history(path)
        hist[label]=h
        xx=[v*1000 for v in u]; yy=[v/1000 for v in obs]
        ax.plot(xx,[v/1000 for v in pred],lw=.95,color=colors[label],label="OpenSees")
        ax.plot(xx,yy,lw=1.05,color=colors["exp"],alpha=.86,label="PEER")
        ax.set_title(f'{title}\nForce {100*m["curve_error"]:.1f}% · Energy {100*m["energy_error"]:.1f}%',loc="left",fontsize=11)
        ax.set_xlim(-55,57); ax.set_ylim(-143,143); ax.set_xlabel("Displacement (mm)")
        style(ax)
    axes[0].set_ylabel("Horizontal force (kN)")
    ax=axes[2]; end=next(i for i,v in enumerate(u) if v>.005)
    for label,caption in (("old","HingeRadau"),("new","Lobatto")):
        h=hist[label]; n=next(i for i,v in enumerate(h["u_m"]) if v>u[end])+1
        ax.plot([v*1000 for v in h["u_m"][:n]],[v/1000 for v in h["V_N"][:n]],lw=1.55,color=colors[label],label=caption)
    ax.plot(xx[:end+1],yy[:end+1],color=colors["exp"],lw=1,marker=".",ms=4,label="PEER")
    ax.set_xlim(-.15,5.24); ax.set_ylim(-5,139); style(ax)
    ax.set_title("First loading excursion\nEvery accepted solver increment",loc="left",fontsize=11)
    ax.set_xlabel("Displacement (mm)"); ax.legend(fontsize=8,loc="upper left",frameon=False)
    fig.text(.063,.045,"The jump near 2.45 mm is numerical. The Lobatto model still exceeds the measured initial stiffness and dissipates too much energy.",fontsize=9)
    for ext in ("png","pdf"):
        fig.savefig(out/("c5_response."+ext),dpi=175,facecolor="white")
    plt.close(fig)


def audit_prepared():
    out=HERE/"reports"/"c5_integration_20261127"
    out.mkdir(parents=True,exist_ok=True)
    rows=[]
    for p in sorted((HERE/"specimens").glob("*/baseline.mf")):
        d=read(p); v=d["peer_validation"]["resolved_model_parameters"]
        assert v["integration"]=="HingeRadau" and len(v["member_lengths_m"])==len(v["hinge_lengths_m"])
        for e,L,lp in zip(d["elements"],v["member_lengths_m"],v["hinge_lengths_m"]):
            residual=L-8*lp
            rows.append(dict(id=d["peer_v3"]["specimen_id"],member=e["id"],length_m=L,lp_each_end_m=lp,
                             interior_length_m=residual,interior_weight_each_m=residual/2,overlap=residual<0))
    write_csv(out/"prepared_hinge_screen.csv",rows)


def report():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    finished=read(DEST/"finished.json")
    plan=read(DEST/"plan.json")
    assert finished["campaign_state_unchanged"] and digest(HERE/"campaign_state.json")==plan["campaign_state_sha256"]
    OUTPUT.mkdir(parents=True,exist_ok=True)
    summary=[]; trials=[]; branches=[]; curves=[]; traces={}
    for sid in sorted(IDS):
        p=DEST/f"{sid:03d}"
        s=read(p/"specimen_state.json")
        assert s["status"]=="complete"
        m=s.get("selected_metrics") or {}; chosen=s.get("selected_settings") or {}
        event=(m.get("validity") or {}).get("first_exceedance") or {}
        tally=Counter(t["metrics"]["outcome"] for t in s["trials"])
        assert len(s["trials"])==sum(tally.values())
        srow=dict(id=sid,name=SHORT[sid],trial=s.get("selected_trial"),concrete=chosen.get("concrete_law"),
                  steel=chosen.get("steel_law"),confinement=chosen.get("confinement_model"),
                  force_pct=pct(m.get("curve_error")),energy_pct=pct(m.get("energy_error")),matched=m.get("matched_points"),
                  cycles=m.get("closed_cycles"),accepted=s["accepted"],trial_records=len(s["trials"]),
                  analyses=s["attempted_analyses"],scored=tally["scored"],timeouts=tally["timeout"],stops=tally["solver_stop"],
                  crashes=tally["worker_crash"],preflight=tally["preflight_unavailable"],strain_event_step=event.get("step"),
                  strain_event_law=event.get("law"),strain_event_meaning=event.get("meaning"))
        summary.append(srow)
        for t in s["trials"]:
            f=t["metrics"]; a=t["settings"]; e=(f.get("validity") or {}).get("first_exceedance") or {}
            model_path=p/"trials"/PureWindowsPath(t["path"]).name
            meta=read(model_path)["peer_v3"]
            if (meta["specimen_id"],meta["stage"],meta["trial_settings"])!=(sid,t["stage"],a):
                raise ValueError(f"Trial model and checkpoint disagree: {model_path}")
            trials.append(dict(id=sid,trial=t["trial"],stage=t["stage"],change=meta["changed_setting"],value=meta["changed_value"],
                **a,outcome=f["outcome"],selected=s["selected_trial"]==t["trial"],force_pct=pct(f.get("curve_error")),
                energy_pct=pct(f.get("energy_error")),targets=f.get("matched_points"),cycles=f.get("closed_cycles"),
                analysis_attempted=f["analysis_attempted"],accepted_steps=f.get("accepted_steps"),
                wall_seconds=f["wall_seconds"],strain_event_step=e.get("step"),strain_event_law=e.get("law"),reason=f.get("reason")))
        for b in s["branch_summary"]:
            q=b["selected_metrics"] or {}; a=b["selected_settings"] or {}
            branches.append(dict(id=sid,confinement=b["confinement_model"],status=b["status"],trial=b["selected_trial"],
                concrete=a.get("concrete_law"),steel=a.get("steel_law"),force_pct=pct(q.get("curve_error")),
                energy_pct=pct(q.get("energy_error")),analyses=b["attempted_analyses"],completed=b["completed_analyses"],reason=b["reason"]))
        if s["selected_model"]:
            u,obs,pred,h,f=history(p/"selected_model.mf")
            traces[sid]=(u,obs,pred)
            for i,(x,y,z) in enumerate(zip(u,obs,pred),1):
                curves.append(dict(id=sid,target=i,displacement_mm=1000*x,experiment_FH_kN=y/1000,selected_FH_kN=z/1000))
    write_csv(OUTPUT/"specimens.csv",summary);write_csv(OUTPUT/"all_trials.csv",trials)
    write_csv(OUTPUT/"confinement_branches.csv",branches)
    if curves: write_csv(OUTPUT/"selected_histories.csv",curves)
    launched=[t for t in trials if t["analysis_attempted"]]
    counted=[t["accepted_steps"] for t in launched if t["accepted_steps"] is not None]
    elapsed=datetime.fromisoformat(finished["finished_utc"])-datetime.fromisoformat(plan["start_utc"])
    runtime=dict(start_utc=plan["start_utc"],finished_utc=finished["finished_utc"],elapsed_seconds=elapsed.total_seconds(),
                 trial_records=len(trials),analyses_launched=len(launched),outcomes=dict(Counter(t["outcome"] for t in trials)),
                 aggregate_trial_seconds=sum(t["wall_seconds"] for t in launched),
                 aggregate_timeout_seconds=sum(t["wall_seconds"] for t in launched if t["outcome"]=="timeout"),
                 analyses_reporting_steps=len(counted),recorded_accepted_increments=sum(counted))
    (OUTPUT/"runtime.json").write_text(json.dumps(runtime,indent=2)+"\n",encoding="utf8")
    fig,axes=plt.subplots(2,3,figsize=(13,8))
    fig.subplots_adjust(left=.072,right=.988,top=.822,bottom=.11,wspace=.23,hspace=.53)
    fig.text(.072,.958,"Six-specimen material search  |  Selected cyclic responses",fontsize=18,weight="bold",color="#172e39")
    fig.text(.072,.905,"Black: measured force. Blue: best full history under the declared search. All use positive-weight five-point Lobatto integration.",fontsize=10)
    for ax,s in zip(axes.flat,summary):
        sid=s["id"]; style(ax)
        if sid in traces:
            x,y,z=traces[sid]; xx=[v*1000 for v in x]
            ax.plot(xx,[a/1000 for a in z],color="#0879a0",lw=1.05)
            ax.plot(xx,[a/1000 for a in y],color="#252c30",lw=1.05,alpha=.85)
            score=f'Force {s["force_pct"]:.2f}% · Energy {s["energy_pct"]:.2f}%'
        else: score="No scorable model"
        ax.set_title(f'#{sid}   {SHORT[sid]}\n{score}',loc="left",fontsize=11)
    for ax in axes[:,0]: ax.set_ylabel("Horizontal force (kN)")
    for ax in axes[-1,:]: ax.set_xlabel("Displacement (mm)")
    fig.text(.072,.035,"Models were selected against these same experiments. Numerical fit does not independently validate the model or its local fiber strains.",fontsize=9)
    for ext in ("pdf","png"): fig.savefig(OUTPUT/("selected_curves."+ext),dpi=170,facecolor="white")
    plt.close(fig)


def write_overview(*, final=False):
    from validation.peerV3.atomic_io import atomic_replace
    OUTPUT.mkdir(parents=True,exist_ok=True)
    lines=["# Six-specimen V3 material search",
        "", "Only Gill #3, Tanaka #18/#22/#24 and Matamoros #175/#181 are in this run. The full V3 database campaign is stopped.",
        "",("**Complete.**" if final else "**Live progress.** Only completed specimen searches have scores below."),
        "", "Two specimen slots. Within each the ordinary V3 controller screens eight concrete laws, tests eight steel laws and refines the concrete and steel strain settings within each compatible confinement branch. RJ permits Modified Kent–Park only. The ordinary 300 s per-trial limit and both 15% thresholds apply. The documented cage, covers, material strengths, loads and displacement history are fixed. All six use the same five-point Lobatto rule; each emitted station lies inside its member and every integration weight is positive.",
        "", "| Specimen | Search | Best concrete / steel / confinement | Force error | Energy error | Analyses / scored |",
        "| --- | --- | --- | ---: | ---: | ---: |"]
    totals=Counter(); options=[]
    fmt=lambda v: f"{100*v:.2f}%" if v is not None else "—"
    for sid in sorted(IDS):
        folder=DEST/f"{sid:03d}"
        if not (folder/"specimen_summary.json").is_file():
            lines.append(f'| #{sid} {SHORT[sid]} | {"Running" if (folder/"specimen_state.json").is_file() else "Queued"} | — | — | — | — |')
            continue
        s=read(folder/"specimen_summary.json"); m=s.get("selected_metrics") or {}; settings=s.get("selected_settings") or {}
        c,e=m.get("curve_error"),m.get("energy_error")
        label="Pass" if s["accepted"] else "No usable score" if c is None else "Near miss" if max(c,e)<=.20 else "Outside"
        law=" / ".join(settings.get(k,"—") for k in ("concrete_law","steel_law","confinement_model"))
        tally=s["trial_outcomes"];totals.update(tally)
        if s["selected_model"]:
            opts=f'[model](../../_verification/{DEST.name}/{sid:03d}/selected_model.mf) · '
        else:
            opts=""
        options.append(f'- #{sid}: {opts}[specimen summary](../../_verification/{DEST.name}/{sid:03d}/specimen_summary.json)')
        lines.append(f'| #{sid} {SHORT[sid]} | {label} | {law} | {fmt(c)} | {fmt(e)} | {s["attempted_analyses"]} / {tally.get("scored",0)} |')
    lines+=["","**Pass:** complete, scorable, no review warning and both errors ≤15%. **Near miss:** both ≤20% but at least one >15%. Energy is the sum of the absolute differences in matched closed-loop areas divided by total experimental area. A timeout or solver stop does not measure accuracy. Choosing the best law on the same experimental history is calibration; fiber strain limit crossings are retained in the data.",
            "", "[C5-00N integration investigation and comparison](../c5_integration_20261127/README.md) · [run plan and source hashes](../../_verification/"+DEST.name+"/plan.json)"]
    if final:
        r=read(OUTPUT/"runtime.json")
        hrs,rem=divmod(int(r["elapsed_seconds"]),3600); mins,secs=divmod(rem,60)
        worker=r["aggregate_trial_seconds"]; timeout=r["aggregate_timeout_seconds"]
        lines+=["","[Measured and selected curves (PDF)](selected_curves.pdf) · [PNG](selected_curves.png) · [Specimen results](specimens.csv) · [All trials](all_trials.csv) · [Every confinement branch](confinement_branches.csv) · [Chronological target forces](selected_histories.csv)",
                "", "## Runtime and scope", "",
                f"{r['trial_records']} trial configurations; {r['analyses_launched']} analyses launched. Two specimen slots took {hrs} h {mins:02d} min {secs:02d} s elapsed. Summed across the slots, trials used {worker/3600:.2f} hours, including {timeout/3600:.2f} hours ({100*timeout/worker:.1f}%) on timeouts. These clocks overlap.",
                "", "Attempt counts: "+", ".join(f"{v} {k}" for k,v in sorted(totals.items()))+".",
                "", f"{r['analyses_reporting_steps']} analyses returned step counts totaling {r['recorded_accepted_increments']:,} accepted increments. The timeouts did not return final counts. The reports do not contain a total of internal Newton iterations. [Machine-readable timing and counts](runtime.json).",
                "", "This timing covers the six material searches only. The earlier geometry pilot and the C5-00N and Tanaka Unit 7 investigations were separate.",
                "", "Gill had already passed in V2. Of the five previously unsupported specimens in this sample, only Tanaka Unit 1 now meets both fit criteria. A documented cage or cover does not establish which change caused a fit. The sample was chosen to exercise these cases and does not estimate a database-wide pass rate.",
                "", "Keep the full campaign on hold: the [C5-00N investigation](../c5_integration_20261127/README.md) found overlapping integration regions in 97 of 159 prepared baselines. The six searches used a separate, positive-weight integration rule. The [Tanaka Unit 7 source and model audit](../tanaka24_source_audit_20261127/README.md) shows that its force still depends strongly on how the member represents bending near the base."]
        if (OUTPUT/"v1_saved_histories_comparison.csv").is_file():
            lines+=["", "## Comparison with the V1 meeting set", "",
                    "The [V1 register](../../../../meeting_peer_2026-11-11/specimen_data.csv) retained Gill #3 and Tanaka #18, #22 and #24. Neither V3 pass is new to that set. The [meeting brief](../../../../meeting_peer_2026-11-11/MEETING_BRIEF.md) used a 20% force criterion and reported energy separately.",
                    "", "The saved V1 and V3 models for those four specimens have identical experimental displacement and force arrays. Recomputing V1's saved responses at the same targets with today's cycle-by-cycle energy score gives 13.80% force / 12.92% energy for #22 and 13.76% / 4.39% for #24. Both older curves meet today's two numerical thresholds. Both older input files specify a generic rectangular tie layout, a transverse reinforcement multiplier of 1.2 and a shear spring. The settings, integration and materials changed together; the comparison cannot identify an individual cause or validate the older detailing.",
                    "", "[V1 and V3 curves against the experiment for #22 and #24 (PDF)](v1_v3_tanaka.pdf) · [Scores and V1 model settings for this sample](v1_saved_histories_comparison.csv). This comparison read existing files after the six searches finished; it did not feed V1 settings into the V3 search."]
    if options:
        lines+=["","## Completed searches",""]+options
    lines+=["","Read current status from the repository root:","","```powershell",
            ".\\venv\\Scripts\\python.exe -B -m validation.peerV3.six_specimen_sweep --status","```"]
    dest=OUTPUT/"README.md"; temp=dest.with_suffix(".md.tmp")
    temp.write_text("\n".join(lines)+"\n",encoding="utf8")
    atomic_replace(temp,dest)


def follow():
    from validation.peerV3.run_specimen import ControllerLock
    OUTPUT.mkdir(parents=True,exist_ok=True)
    with ControllerLock(OUTPUT):
        prev=None
        while not (DEST/"finished.json").is_file():
            now=tuple(((DEST/f"{i:03d}"/"specimen_state.json").is_file(),(DEST/f"{i:03d}"/"specimen_summary.json").is_file()) for i in IDS)
            if now!=prev:
                write_overview()
                prev=now
            time.sleep(20)
        report();write_overview(final=True)
        print("Finished writing verified tables and figures",datetime.now(timezone.utc).isoformat(),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("diagnostic","sweep","follow"))
    mode=parser.parse_args().mode
    if mode=="diagnostic":
        diagram();audit_prepared()
    elif mode=="follow":
        follow()
    else:
        report();write_overview(final=True)
