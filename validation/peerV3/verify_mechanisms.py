"""Sequential, bounded product checks in a diagnostic directory only. No campaign dispatch."""
import argparse, copy, csv, json, math, os, subprocess, sys, tempfile
from pathlib import Path
import numpy as np
from validation.peerV3.runtime import ROOT,HERE,require_runtime,digest
from validation.peerV3.prepare_specimen import _folder,_manifest_row
from validation.peerV3 import source_model as source
from validation.peerV3.mechanism_policy import decisions,recipe,construct
from core.opensees_port.os_bond import parameters,native_command,INCH,KSI
from core.opensees_port.os_equilibrium import check
from core.opensees_port.os_integration import check_emission,quadrature,MechanismError
sys.path.insert(0,str(ROOT/"core/solver/linear_static"))
from core.opensees_port.OS_OP import OpenCivilToOpenSees,ops,run_opensees_nonlinear_static

OLD=HERE/"_verification/mechanisms_20261127"
OUT=HERE/"_verification/production_static_v2"
def read(p):return json.loads(p.read_text(encoding="utf8"))
def old_model(sid):
    return read(_folder(_manifest_row(sid))/"baseline.mf")
def short(sid,targets,**settings):
    m=old_model(sid)
    for c in m["load_cases"]:
        c["opensees"].update(integration="Lobatto",test_type="NormUnbalance",tolerance=.001,relax_on_fail=False)
        c["opensees"].update(settings)
        if c["name"]=="Cyclic":c["opensees"].update(disp_history=list(targets))
    return m
def analysis(label,m,case="Cyclic",success=True):
    path=OUT/(label+"_results.json")
    ok=run_opensees_nonlinear_static(m,str(path),case)
    r=read(path)
    assert ok==success and (r["status"]=="SUCCESS")==success,(label,ok,r["info"].get("failed_steps"))
    return r["info"]
def build(m):
    c=OpenCivilToOpenSees(m); c.configure_nonlinear("Corotational",m["load_cases"][-1]["opensees"]);c.build_model()
    return list(c._nl_builder.integration_receipts.values())
def change(m,**kw):
    for c in m["load_cases"]:c["opensees"].update(copy.deepcopy(kw))
def proxy(m,end="I"):
    return {"1":{"ends":{end:{"anchorage":"assumed","source":"Diagnostic only: fully anchored assumed; column fc proxy, not measured footing fc",
                         "fc_source":"assumed","fc_adj_Pa":m["materials"][0]["fy"]}}}}
def coupon():
    from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
    vals={}
    for sid in (175,181):
        m=old_model(sid); b=NonlinearSectionBuilder(m).plan_section("PEER_section").slip
        p=parameters(**b,fc_adj=m["materials"][0]["fy"]); vals[sid]=p["sy"]*1000
        assert abs(vals[sid]-{175:.401,181:.472}[sid])<.0005
    # Independent native zero-length law versus the exact SI gauge/area used at each bar.
    target=[0.]; amplitudes=[.05,-.2,.7,-1.35,2.5,-4,7,-8,11,-11,4,-2,0]
    for amplitude in amplitudes:target.extend(np.linspace(target[-1],amplitude*p["sy"],21)[1:].tolist())
    responses=[]; tangents=[]
    for si in (False,True):
        ops.wipe();ops.model("basic","-ndm",1,"-ndf",1);ops.node(1,0.);ops.node(2,INCH if si else 0.);ops.fix(1,1)
        ops.uniaxialMaterial(*native_command(7,p))
        area=.00021
        if si:ops.element("truss",8,1,2,area*KSI,7)
        else:ops.element("zeroLength",8,1,2,"-mat",7,"-dir",1)
        ops.timeSeries("Linear",1);ops.pattern("Plain",1,1);ops.load(2,1.)
        ops.system("BandGeneral");ops.numberer("Plain");ops.constraints("Plain");ops.algorithm("Newton")
        ops.test("NormDispIncr",1e-13,40);ops.integrator("LoadControl",0.);ops.analysis("Static")
        stress=[]; slope=[]
        for start,stop in zip(target,target[1:]):
            ops.integrator("DisplacementControl",2,1,(stop-start)/(1. if si else INCH))
            assert ops.analyze(1)==0
            ops.reactions();stress.append(-ops.nodeReaction(1,1)*(1/area if si else KSI))
            native=ops.eleResponse(8,"material",*([] if si else [1]),"tangent")
            slope.append(native[0]*KSI/INCH)
        responses.append(stress); tangents.append(slope)
    delta=float(np.max(np.abs(np.subtract(*responses))));dt=float(np.max(np.abs(np.subtract(*tangents))))
    assert delta<.01 and dt<1.,(delta,dt)
    try: parameters(**b)
    except ValueError as exc: missing_error=str(exc)
    else:raise AssertionError("missing footing strength silently substituted")
    measured=parameters(**b,sy_m=.00037,su_m=.011)
    assert measured["sy"]==.00037 and measured["su"]==.011
    return dict(missing_fc_reason=missing_error,explicit_measured_overrides_m=[measured["sy"],measured["su"]],committed_reversing_increments=len(target)-1,proxy_sy_mm=vals,max_stress_difference_Pa=delta,max_tangent_difference_Pa_per_m=dt)
def unit_column():
    results={}
    for on in (False,True):
        evidence=OLD/("unit_175_selected_"+("published" if on else "bonded")+"_kipin.history.json")
        ref=read(evidence); parent=HERE/"_verification/six_specimen_sweep_20261127/175/selected_model.mf"
        m=read(parent);n=28
        # Replay the same accepted reference increments, including reversals;
        # use stock selected materials solely as a unit-equivalence fixture.
        for c in m["load_cases"]:
            c["opensees"].update(integration="Lobatto",bar_slip=on,member_options=proxy(m) if on else {},step_size=.01)
            if c["name"]=="Cyclic":c["opensees"]["disp_history"]=ref["u_m"][:n]
        info=analysis("converted_column_"+str(on),m);hist=info["opensees_history"]
        assert len(hist["u_m"])==n
        df=max(abs(a-b) for a,b in zip(hist["V_N"],ref["F_N"]))
        du=max(abs(a-b) for a,b in zip(hist["u_m"],ref["u_m"]))
        assert df<(.001 if on else .001) and du<1e-11,(on,df,du)
        results[str(on)]=dict(increments=n,max_force_difference_N=df,max_disp_difference_m=du,
                               native_history_sha256=digest(evidence),diagnostic_parent_sha256=digest(parent))
    # Reversing I/J must preserve the physical opening sign under axial load.
    m["elements"][0].update(n1_id=2,n2_id=1)
    change(m,member_options=proxy(m,"J"))
    j=analysis("bond_J_column",m)["opensees_history"]
    results["J_end_difference_N"]=max(abs(a-b) for a,b in zip(j["V_N"],hist["V_N"]))
    assert results["J_end_difference_N"]<.001
    return results
def equilibrium():
    rows={}
    for sid in (175,181):
        m=short(sid,[.00005,-.00008,0.]);i=analysis("balance_"+str(sid),m)
        e=i["opensees_equilibrium"];assert e["status"]=="balanced";rows[sid]=e
    # Fault injection occurs AFTER ops.analyze returns 0: pollute the reaction
    # at increment two only, using the historical C5 magnitude at target 1572.
    badfile=OLD/"unit_181_selected_published_kipin.history.json"
    raw=read(badfile);ix=1571;bad=raw["F_N"][ix];assert abs(bad)>1e19
    original=OpenCivilToOpenSees._node_reaction;calls=[]
    def broken(self,nid):
        v=original(self,nid)
        if self.active_case=="Cyclic" and nid==1 and ops.getTime()!=0:
            calls.append(ops.getTime())
            if len(set(calls))>=2:v[0]=bad
        return v
    from unittest.mock import patch
    m=short(181,[.00002,.00004,-.00002,0.])
    m["load_cases"][-1]["nl_params"]["results_saved"]="Final State Only"
    with patch.object(OpenCivilToOpenSees,"_node_reaction",broken):
        i=analysis("unbalanced",m,success=False)
    assert i["analysis_outcome"]=="invalid_equilibrium" and len(i["opensees_history"]["u_m"])==1
    f=i["failed_steps"][0]; assert f["component"]=="Fx" and abs(f["reaction"])>1e19
    from validation.peerV3.metrics import compare,MetricError
    try:compare([0.,1.],[0.,1.],[1.],[1.],equilibrium=i["opensees_equilibrium"])
    except MetricError:pass
    else:raise AssertionError("invalid equilibrium was scored")
    # Pass the ordinary runner's actual rejected result through the worker's
    # result reader. Keep all files under this diagnostic directory.
    from validation.peerV3 import worker
    import shutil
    def rejected_result(_model, output, _case, **kwargs):
        shutil.copyfile(OUT/"unbalanced_results.json",output)
        return False
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        fixture=Path(tmp)/"rejected.mf"; fixture.write_text(json.dumps(short(181,[.00002,.00004])),encoding="utf8")
        with patch("core.opensees_port.OS_OP.run_opensees_nonlinear_static",rejected_result):
            rejected=worker.run(fixture)
        assert rejected["analysis_outcome"]=="invalid_equilibrium" and not rejected["accepted"]
        assert rejected["curve_error"] is None and rejected["energy_error"] is None
    # Pure applied moment + eccentric nodal load on multiple restrained joints,
    # imposed support displacement and load-factor reversal, no experiment.
    m=short(175,[]);m["elements"][0].update(n1_id=1,n2_id=2)
    m["nodes"][1]["restraints"]=[True,False,False,False,False,False]
    lc=m["load_cases"][0]; lc.update(geom_nonlin="None");lc["opensees"].update(load_path_mode="History Table",load_history=[.4,-.2,1.],load_steps=2)
    pat=m["loads"][0]["pattern"];m["loads"][0].update(fz=-4000.,mx=0.,my=241.,fx=1300.)
    m["loads"].append(dict(type="ground_displacement",node_id=2,ux=.00001,pattern=pat))
    i=analysis("multiple_supports",m,"AXIAL");assert len(i["opensees_equilibrium"]["checked_components"])==6
    multi=i["opensees_equilibrium"]
    # Uniform load is read from the actual beamUniform pattern, about the
    # global origin; this also checks an oblique member and force reversal.
    m=short(181,[]);lc=m["load_cases"][0];lc["geom_nonlin"]="None";m["nodes"][1]["x"]=.17
    m["loads"].append(dict(type="member_dist",element_id=1,pattern=m["loads"][0]["pattern"],coord="Global",wx=2300.,wy=0.,wz=-1400.))
    i=analysis("member_load_balance",m,"AXIAL")
    return dict(cases=rows,uniform_load=i["opensees_equilibrium"],multiple_supports=multi,invalid_fixture=f,source_index=ix+1,source_u_m=raw["u_m"][ix],
                worker_outcome=rejected["analysis_outcome"],curve_error=rejected["curve_error"],energy_error=rejected["energy_error"],accuracy_score=None)
def stations():
    rows={};m=short(181,[],integration="HingeRadau")
    r=analysis("overlap",m,success=False);err=r["failed_steps"][0];assert err["member"]==1 and "overlap" in err["reason"]
    rows["overlap"]=err
    for law,lp in (("Lobatto",0.),("HingeRadau",.03),("CantileverRadau",.04)):
        change(m,integration=law,hinge_length=lp);rows[law]=build(m)
    sample=rows["Lobatto"][0];x,w=quadrature("Lobatto",.61,5)
    for col,data in (("stations_m",[0.,.2,.19,.3,.61]),("stations_m",[0.,.1,.3,.4,.64]),("weights_m",[.02,-.02,.2,.2,.21])):
        try: check_emission({**sample,col:data},x,w)
        except ValueError:pass
        else:raise AssertionError("invalid runtime station set accepted")
    return rows
def hinge():
    rows={};targets=[.0001,-.00012,.00018,0.]
    for sid in (22,24):
        m=short(sid,targets,integration="CantileverRadau"); i=analysis("hinge_"+str(sid),m)
        rows[str(sid)]=i["opensees_integration"]; force=i["opensees_history"]["V_N"]
        if sid==24:
            change(m,hinge_interior_points=3);i=analysis("hinge_24_gauss3",m)
            refined=i["opensees_history"]["V_N"]; rows["refinement_delta_N"]=max(abs(a-b) for a,b in zip(refined,force))
            change(m,hinge_interior_points=2);m["elements"][0].update(n1_id=2,n2_id=1)
            i=analysis("hinge_24_J",m);h=i["opensees_history"];rows["J_end"]=i["opensees_integration"]
            assert rows["J_end"][0]["supported_end"]=="J"
            rows["reversal_delta_N"]=max(abs(a-b) for a,b in zip(h["V_N"],force));assert rows["reversal_delta_N"]<.02
            m["loads"].append(dict(type="member_point",dist=.1,is_rel=True,element_id=1,pattern="unused"))
            q=build(m);assert [r["emitted_rule"] for r in q]==["Lobatto","CantileverRadau"];rows["split"]=q
            change(m,bar_slip=True,member_options=proxy(m,"J"));q=build(m);assert q[1]["hinge_lengths_m"][1]<rows["J_end"][0]["hinge_lengths_m"][1]
            rows["with_separate_slip"]=q
    # Two explicit, collinear frame objects and a mixed I/J order. One
    # physical footprint; the shear span is the full continuous member.
    m=short(24,targets,integration="CantileverRadau")
    tip=m["nodes"][1];mid={**copy.deepcopy(tip),"id":3,"z":.9*tip["z"]};m["nodes"].append(mid)
    e=m["elements"][0];em=copy.deepcopy(e);e["n2_id"]=3;em.update(id=2,n1_id=2,n2_id=3);m["elements"].append(em)
    q=build(m);assert [r["emitted_rule"] for r in q]==["CantileverRadau","Lobatto"]
    assert math.isclose(q[0]["hinge_lengths_m"][0],rows["24"][0]["hinge_lengths_m"][0])
    rows["two_frames"]=q
    # Rotate the physical model about its in-plane bending axis: X -> Z, Z -> -X.
    m=short(22,targets,integration="CantileverRadau");orig=analysis("orientation_control",m)["opensees_history"]["V_N"]
    for n in m["nodes"]:n["x"],n["z"]=-n["z"],n["x"]
    m["loads"][0]["fx"],m["loads"][0]["fz"]=-m["loads"][0]["fz"],0.
    m["load_cases"][-1]["nl_params"]["disp_control_dof"]="U3"
    i=analysis("rotated",m);rows["rotated_delta_N"]=max(abs(a-b) for a,b in zip(orig,i["opensees_history"]["V_N"]))
    assert rows["rotated_delta_N"]<.05
    return rows
def roundtrip():
    from PyQt6.QtWidgets import QApplication
    from core.model import StructuralModel
    from core.api.adapter_cases import coerce_value
    from app.dialogs.load_case_dialog import NonlinearParametersDialog
    from app.dialogs.opensees_member_ends import MemberEndsDialog
    from core.units import unit_registry
    from core.opensees_port.python_export import export_opensees_package
    app=QApplication.instance() or QApplication([])
    m=short(175,[.00003,-.00004,0.],integration="CantileverRadau",hinge_length=.035);opt=proxy(m)
    change(m,bar_slip=True,member_options=opt,hinge_end="I")
    m["info"]["units"]="kip, ft, F";src=OUT/"roundtrip_input.mf";src.write_text(json.dumps(m),encoding="utf8")
    sm=StructuralModel();sm.load_from_file(str(src));unit_registry.set_unit_system(sm.saved_unit_system);c=sm.load_cases["Cyclic"]
    options=coerce_value(c,"opensees",dict(member_options=opt),sm,"load_cases"); c.opensees=options
    gui=NonlinearParametersDialog(c,model=sm);gui.save_to_case()
    editor=MemberEndsDialog(sm.elements,c.opensees["member_options"])
    assert editor.fc_source.currentText()=="assumed" and editor.save_row()
    assert math.isclose(editor.options["1"]["ends"]["I"]["fc_adj_Pa"],m["materials"][0]["fy"],rel_tol=1e-12)
    c.opensees["member_options"]=editor.options
    saved=OUT/"roundtrip_saved.mf";sm.save_to_file(str(saved));r=read(saved)
    for case in r["load_cases"]:
        assert case["opensees"]["integration"]=="CantileverRadau" and case["opensees"]["member_options"]==opt
    with tempfile.TemporaryDirectory() as d:
        outside=Path(d);package=outside/"model";export_opensees_package(r,package,["Cyclic"])
        env=dict(os.environ,PYTHONPATH="");child=subprocess.run([sys.executable,"-I","-B",str(package/"run_opensees.py")],
            cwd=outside,env=env,capture_output=True,timeout=70)
        assert not child.returncode,(child.stdout[-1100:],child.stderr[-1100:])
        info=read(next((package/"results").glob("*_results.json")))["info"]
        exp=next((package/"results").glob("*_history.csv"))
        with exp.open() as f:rows=list(csv.DictReader(f))
        assert all(math.isclose(float(v["V_kip"]),float(v["V_N"])/4448.22,rel_tol=1e-8,abs_tol=1e-9) and
                   math.isclose(float(v["u_ft"]),float(v["u_m"])*3.28084,rel_tol=1e-8,abs_tol=1e-12) for v in rows)
        display=info["opensees_history"]
        r["info"]["units"]="N, m, C";i=analysis("export_SI_control",r)
        assert display==i["opensees_history"] and i["opensees_integration"]==info["opensees_integration"] and info["opensees_bond_interfaces"]==i["opensees_bond_interfaces"]
        scratch=decisions(m["peer_v3"]["source_record"]["measured"],"")
        commands=construct(r,scratch)
        assert commands==i["opensees_material_commands"]==info["opensees_material_commands"]
        assert {c[0] for c in commands} >= {"Elastic","Bond_SP01"}
        assert [{k:v for k,v in e.items() if k!="native_section"} for e in scratch["integration"]["receipts"]]==i["opensees_integration"]
        return dict(standalone_exit=child.returncode,isolated_interpreter=True,units=["kip, ft, F","N, m, C"],maximum_force_difference_N=0.,
                    SI_history=display,recipe_fields_after_reload=c.opensees["member_options"],saved_sha256=digest(saved),balance=i["opensees_equilibrium"])
def geometry():
    result={}
    for sid in (3,18,22,24,175,181,260):
        m=short(sid,[]);r=m["sections"][0]["reinforcement"]
        source_rec=m["peer_v3"]["source_record"]["measured"]
        d=decisions(source_rec,"");spec=source.load_specimen(source.PEER_ROOT/_manifest_row(sid)["folder"])
        freeze=recipe(spec,source.parameter_defaults(spec),d)
        change(m,integration=freeze["integration"])
        commands=construct(m,d); rec=d["integration"]["receipts"][0]
        assert rec["native_section"]["stations_checked"]==len(rec["stations_m"]) and any(c[0]=="Elastic" for c in commands)
        result[sid]=dict(physical_rig=spec["test_configuration"],hinge=d["hinge"],layout=r["tie_layout"],covers_m=[r["clear_cover"],r.get("clear_cover_local3")],
            mesh=m["load_cases"][-1]["opensees"]["fiber_mesh_mode"],stations_checked=rec["verified"],native_section=rec["native_section"])
    assert result[3]["covers_m"][0]==result[3]["covers_m"][1] and result[18]["hinge"]["applicability"]=="no"
    assert all(result[i]["layout"]=="rect_j_hooks" for i in (18,22,24)) and result[260]["mesh"]=="grid"
    assert np.allclose(result[175]["covers_m"],[.04,.0327],rtol=0,atol=1e-14) and np.allclose(result[181]["covers_m"],[.024,.0146],rtol=0,atol=1e-14)
    return result
def preview():
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.load_case_dialog import NonlinearParametersDialog
    from app.dialogs.opensees_member_ends import MemberEndsDialog, CantileverEndHints
    from app.graphic.opensees_section_plan import build_section_overlay
    from app.graphic.opensees_section_overlay import frame_overlay_geometry
    from core.model import StructuralModel
    app=QApplication.instance() or QApplication([])
    # Reproduce the historical Gill two-end request on its 1.2 m member.
    m=short(3,[],integration="HingeRadau",hinge_length=0.);original=copy.deepcopy(m)
    frame=build_section_overlay(m,"Cyclic",[1])["frames"][0]
    issue=frame["integration_error"]
    assert frame["detailed"] and not frame["stations"] and not frame["hinge_regions"]
    assert math.isclose(issue["segment_length_m"],1.2) and math.isclose(issue["hinge_region_total_m"],2.352)
    layers,_=frame_overlay_geometry(frame)
    wire=next(v["positions"] for v in layers if v.get("role")=="mesh")
    assert not any(v["kind"]=="points" for v in layers)
    mid=(np.array(frame["origin"])+frame["end"])/2
    assert np.max(np.abs((wire-mid)@frame["axes"][0]))<1e-12 and m==original
    try:build(m)
    except MechanismError as exc: assert exc.record["outcome"]=="invalid_integration"
    else:raise AssertionError("invalid Gill setup passed engine construction")
    finally:ops.wipe()
    result=dict(overlap=issue,fibers_visible=frame["fiber_count"],inspection_plane_m=mid.tolist(),station_markers=0)
    # A bad end overrides only the stations, never the cross-section. Use true
    # cantilevers for the two orientations; construct one domain at a time.
    for end,wrong in (("I","J"),("J","I")):
        m=short(24,[],integration="Lobatto")
        if end=="J":m["elements"][0].update(n1_id=2,n2_id=1)
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"member.mf";path.write_text(json.dumps(m),encoding="utf8")
            sm=StructuralModel();sm.load_from_file(str(path))
            case=NonlinearParametersDialog(sm.load_cases["Cyclic"],model=sm)
            for rule,enabled in (("Lobatto",False),("HingeRadau",False),("CantileverRadau",True)):
                case.cmb_os_integ.setCurrentText(rule)
                assert case.os_end.isEnabled()==case.os_interior.isEnabled()==enabled
            assert not case.os_end.model().item(case.os_end.findText(wrong)).isEnabled()
            case.os_interior.setValue(4)
            case.cmb_os_integ.setCurrentText("Lobatto")
            editor=MemberEndsDialog(sm.elements,{},case_rule="Lobatto",case_interior=4,end_hints=CantileverEndHints(sm))
            assert not editor.interior.isEnabled() and not editor.support.isEnabled()
            editor.rule.setCurrentText("CantileverRadau");assert editor.interior.isEnabled() and editor.support.isEnabled()
            assert f"at {end} (node 1)" in editor.support_hint.text()
            assert not editor.support.model().item(editor.support.findText(wrong)).isEnabled()
            editor.support.setCurrentText("Supported");editor.interior.setValue(3)
            editor.rule.setCurrentText("HingeRadau");assert not editor.interior.isEnabled() and not editor.support.isEnabled()
            editor.rule.setCurrentText("CantileverRadau");assert editor.interior.value()==3 and editor.save_row()
            case.member_options=editor.options;case.save_to_case()
            sm.save_to_file(str(path));sm2=StructuralModel();sm2.load_from_file(str(path))
            assert sm2.load_cases["Cyclic"].opensees["member_options"]==editor.options
            inherited=MemberEndsDialog(sm2.elements,{},case_rule="CantileverRadau",case_interior=4,end_hints=CantileverEndHints(sm2))
            assert inherited.support.isEnabled() and inherited.interior.isEnabled() and inherited.interior.value()==0
            change(m,member_options=editor.options,hinge_interior_points=4)
            for dlg in (inherited,editor,case):dlg.close()
        frame=build_section_overlay(m,"Cyclic",[1])["frames"][0]
        live=build(m)[0];assert live["supported_end"]==end and len(frame["stations"])==len(live["stations_m"])==5
        assert np.allclose([s["distance"] for s in frame["stations"]],live["stations_m"],atol=1e-13,rtol=0)
        ops.wipe()
        opt=copy.deepcopy(editor.options);opt["1"]["hinge_end"]=wrong;change(m,member_options=opt)
        bad=build_section_overlay(m,"Cyclic",[1])["frames"][0]
        assert bad["detailed"] and not bad["stations"] and f"Choose Supported or {end}." in bad["integration_error"]["reason"]
        try:build(m)
        except MechanismError as exc:assert exc.record["reason"]==bad["integration_error"]["reason"]
        else:raise AssertionError("wrong supported end was accepted")
        finally:ops.wipe()
        result[end]=dict(case_and_member_gating=True,physical_root=live["physical_support_node"],wrong_end=bad["integration_error"]["reason"],
                         member_interior_points=3,stations_m=live["stations_m"],readback_matches_preview=True)
    return result


def envelope():
    from validation.peerV3.verify_runtime import verify
    from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
    result=verify()
    # This probe cannot call the native long-table parser. Check that the
    # production command receipt does not mask the engine-version guard.
    class Older:
        def version(self):return "3.7.1"
        def uniaxialMaterial(self,*args):raise AssertionError("unqualified material command emitted")
    m=old_model(3);m["materials"][0]["nonlinear"]["os_concrete_model"]="ConfinementEnvelope"
    b=NonlinearSectionBuilder(m,Older());p=b.plan_section("PEER_section")
    try:b._emit_material(p.concrete["cover"])
    except ValueError as exc:
        assert "not qualified" in str(exc);result["old_runtime_rejected_before_native_command"]=str(exc)
    else:raise AssertionError("missing engine version guard")
    return result
def canvas():
    from validation.peerV3.verify_canvas import verify
    return verify(OUT, _folder(_manifest_row(18))/"baseline.mf", build, ops)

CHECKS={k:globals()[k] for k in ("coupon","unit_column","equilibrium","stations","hinge","roundtrip","geometry","envelope","preview","canvas")}
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("check",choices=CHECKS)
    p.add_argument("--output-dir",type=Path,help="Separate folder under peerV3/_verification to preserve historical receipts")
    a=p.parse_args()
    if a.output_dir:
        OUT=a.output_dir.resolve()
        if not OUT.is_relative_to((HERE/"_verification").resolve()):p.error("--output-dir must be under peerV3/_verification")
    require_runtime();OUT.mkdir(parents=True,exist_ok=True)
    os.environ.setdefault("QT_QPA_PLATFORM","windows" if a.check=="canvas" else "offscreen")
    report=CHECKS[a.check]()
    (OUT/(a.check+".json")).write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf8")
    print("PASS "+a.check)
