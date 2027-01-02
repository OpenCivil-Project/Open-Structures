"""Isolated OpenSees editor, compatibility, preload and export regressions; no campaign dispatch."""
import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import numpy as np
from validation.peerV3 import verify_mechanisms as fixture
from validation.peerV3.runtime import HERE, ROOT, require_runtime

OUT = HERE / "_verification/production_static_v7"
GILL = ROOT / "validation/peerV2/_archive_v2/campaign/003_gill_et_al_1979_no_3_rectangular/trials/trial_0001.mf"
OLD_NAME = "HingeRadau (legacy replay)"

def read(path):
    return json.loads(path.read_bytes())

def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n", encoding="utf8")

def actual(model):
    conv = fixture.OpenCivilToOpenSees(model)
    try:
        conv.configure_nonlinear("Corotational", model["load_cases"][-1]["opensees"])
        conv.build_model()
        return list(conv._nl_builder.integration_receipts.values()), list(conv.bond_receipts)
    finally:
        fixture.ops.wipe()

def desktop(model, root, case, batch=False):
    project = root/"model.mf"
    write(project, model)
    result = root/f"model_{case}_results.json"
    req, channel = root/"request.json", root/"channel.jsonl"
    write(req, dict(input_path=str(project), output_path=str(result), case_name=case,
                    case_type="Batch Run" if batch else "Nonlinear Static"))
    subprocess.run([sys.executable,"-B","-m","app.solver_process",str(req),str(channel)],
                   cwd=ROOT, check=True, capture_output=True, timeout=120)
    rows = [json.loads(line) for line in channel.read_bytes().splitlines()]
    return rows[-1], read(result), [s for row in rows for s,_ in row.get("items",[])]

def export(model, root, case):
    from core.opensees_port.python_export import export_opensees_package
    package = root/"package"
    export_opensees_package(model, package, [case])
    proc = subprocess.run([sys.executable,"-I","-B",str(package/"run_opensees.py"),"--case",case],
                          cwd=root, env=dict(os.environ,PYTHONPATH=""), capture_output=True, timeout=120)
    row = read(package/"results/run_summary.json")["cases"][0]
    return proc.returncode, row, read(package/"results"/row["result_file"])

def editor_100(root):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication,QCheckBox,QLabel,QWidget
    from app.dialogs.load_case_dialog import NonlinearParametersDialog
    from core.model import StructuralModel
    app = QApplication.instance() or QApplication([])
    raw = fixture.short(3,[],integration="HingeRadau",hinge_length=0.)
    base_nodes=raw["nodes"]; base_el=raw["elements"][0]
    raw["nodes"]=[{**n,"id":2*k+i+1,"x":5.*k} for k in range(100) for i,n in enumerate(base_nodes)]
    raw["elements"]=[{**base_el,"id":k+1,"n1_id":2*k+1,"n2_id":2*k+2} for k in range(100)]
    write(root/"model.mf",raw); sm=StructuralModel();sm.load_from_file(str(root/"model.mf"))
    assert len(sm.elements)==100
    class DetectScan(dict):
        def scan(self,*_):raise AssertionError("load-case form enumerated the frames")
        __iter__=keys=values=items=scan
    sm.elements=DetectScan(sm.elements)
    with patch("app.graphic.opensees_section_plan.build_section_overlay",side_effect=AssertionError("case form built station plans")), \
         patch("app.graphic.opensees_section_plan.frame_topology_snapshot",side_effect=AssertionError("case form scanned topology")):
        dlg=NonlinearParametersDialog(sm.load_cases["Cyclic"],model=sm)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen);dlg.show()
        rules=[dlg.cmb_os_integ.itemText(i) for i in range(dlg.cmb_os_integ.count())]
        assert rules==["Lobatto","HingeRadau","CantileverRadau"]
        for rule,length,count,cant in (("Lobatto",False,7,False),("HingeRadau",True,6,False),
                ("CantileverRadau",True,5,True),("Lobatto",False,7,False),("HingeRadau",True,6,False)):
            dlg.cmb_os_integ.setCurrentText(rule)
            if rule=="Lobatto":dlg.in_os_nip.setValue(7)
            if cant:dlg.os_interior.setValue(3)
            assert dlg.in_os_nip.value()==count and dlg.in_os_nip.isEnabled()==(rule=="Lobatto")
            assert dlg.in_os_lp.isEnabled()==length and dlg.os_end.isEnabled()==dlg.os_interior.isEnabled()==cant
            dlg.in_os_lp.setText("100");dlg.in_os_lp.setText("0");QTest.qWait(180)
        assert not any("frame 1" in (w.toolTip()+" "+(w.text() if isinstance(w,QLabel) else "")).lower()
                       for w in dlg.findChildren(QWidget))
        boxes=[w.text() for w in dlg.findChildren(QCheckBox)]
        assert not any("bar slip" in t.lower() or "applied load" in t.lower() or "footing" in t.lower() for t in boxes)
        dlg.grab().save(str(OUT/"case_100.png"))
        dlg.save_to_case();dlg.close()
    return dict(frames=100,case_edits_enumerated_frames=False,rules=rules,
                two_end_stations=6,independent_lobatto_count=7,outer_checkboxes=boxes)

def connections(root):
    from PyQt6.QtWidgets import QApplication,QCheckBox,QDialog
    from app.dialogs.load_case_dialog import NonlinearParametersDialog
    from app.dialogs.opensees_member_ends import MemberEndsDialog
    from core.model import StructuralModel
    from core.units import unit_registry as units
    app=QApplication.instance() or QApplication([])
    raw=fixture.short(175,[],integration="Lobatto")
    n1,n2=raw["nodes"]; el=raw["elements"][0]
    raw["nodes"].extend([{**n1,"id":3,"x":3.},{**n2,"id":4,"x":3.}])
    raw["elements"].append({**el,"id":2,"n1_id":4,"n2_id":3})
    # The historical switch was OFF, but the original footing data must survive.
    old=fixture.proxy(raw)
    fixture.change(raw,bar_slip=False,member_options=old)
    p=root/"original.mf";write(p,raw);original=p.read_bytes()
    sm=StructuralModel();sm.load_from_file(str(p));case=sm.load_cases["Cyclic"]
    assert case.opensees["member_options"]["1"]["ends"]["I"]["enabled"] is False
    assert actual(raw)[1]==[]
    def edit(callback):
        d=NonlinearParametersDialog(case,model=sm)
        def interact(modal):
            assert [box for box in modal.findChildren(QCheckBox) if "bar slip" in box.text().lower()]==[modal.enable]
            callback(modal)
            modal.accept()
            assert modal.result()==QDialog.DialogCode.Accepted
            return modal.result()
        with patch.object(MemberEndsDialog,"exec",interact):
            d.btn_member_ends.click()
        d.save_to_case(); d.close()
    def assign(m):
        assert not m.enable.isChecked() and not m.fc.isEnabled() and not m.material_group.isEnabled()
        assert m.source.text()==old["1"]["ends"]["I"]["source"]
        m.enable.setChecked(True)
        m.material_fields["slip_R"].setText(".55")
        m.member.setCurrentText("2");m.end.setCurrentText("J")
        assert not m.enable.isChecked() and m.material_group.isEnabled()
        m.enable.setChecked(True);m.anchor.setCurrentText("assumed");m.fc_source.setCurrentText("assumed")
        m.fc.setText(str(units.to_display_pressure(32.e6)));m.source.setText("Synthetic second footing for regression only")
        m.rule.setCurrentText("CantileverRadau");m.lp.setText(str(units.to_display_length(.035)))
        m.member.setCurrentText("1");m.end.setCurrentText("I");assert m.enable.isChecked()
        m.member.setCurrentText("2");m.end.setCurrentText("J");assert m.enable.isChecked()
        m.grab().save(str(OUT/"member_connection.png"))
    edit(assign)
    saved=root/"assigned.mf";sm.save_to_file(str(saved)); model=read(saved)
    receipts,bonds=actual(model)
    assert [(r["member"],r["emitted_rule"]) for r in receipts]==[(1,"Lobatto"),(2,"CantileverRadau")]
    assert [(b["member"],b["end"]) for b in bonds]==[(1,"I"),(2,"J")]
    assert bonds[0]["assignment"]["fc_adj_Pa"]!=bonds[1]["assignment"]["fc_adj_Pa"]
    assert all(b["command_ksi_in"][-1]==.55 for b in bonds)
    sm.load_from_file(str(saved));case=sm.load_cases["Cyclic"]
    def disable(m):
        assert m.enable.isChecked();m.enable.setChecked(False);m.member.setCurrentText("2");m.end.setCurrentText("J")
        assert m.enable.isChecked();m.enable.setChecked(False)
    edit(disable)
    sm.save_to_file(str(root/"disabled.mf")); disabled=read(root/"disabled.mf")
    assert actual(disabled)[1]==[] and "bar_slip" not in case.opensees
    assert case.opensees["member_options"]["2"]["ends"]["J"]["fc_adj_Pa"]==bonds[1]["assignment"]["fc_adj_Pa"]
    # Also exercise old ON with no member/end. Merely opening or saving the case must not resolve it.
    fixture.change(raw,member_options={},bar_slip=True);write(root/"unassigned.mf",raw)
    sm.load_from_file(str(root/"unassigned.mf"));case=sm.load_cases["Cyclic"]
    d=NonlinearParametersDialog(case,model=sm);d.save_to_case();d.close()
    assert case.opensees.get("bar_slip") is True
    try:actual(raw)
    except fixture.MechanismError as exc: assert "without specifying a connection" in str(exc)
    else: raise AssertionError("unlocated spring accepted")
    edit(lambda m:None);assert "bar_slip" not in case.opensees and not case.opensees["member_options"]
    assert p.read_bytes()==original
    return dict(assigned=[dict(member=b["member"],end=b["end"],concrete_Pa=b["assignment"]["fc_adj_Pa"],
                               native_bond=b["command_ksi_in"]) for b in bonds],
                one_checkbox=True,disabled_interfaces=0,dormant_data_preserved=True,original_file_unchanged=True,
                unlocated_old_request_requires_review=True,regular_member="Lobatto",single_hinge_member=2)

def gill_valid(root):
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.pushover_curve_dialog import PushoverCurveDialog
    from core.model import StructuralModel
    app=QApplication.instance() or QApplication([])
    model=read(GILL); c=model["load_cases"][-1]
    c["opensees"].update(hinge_length=.1, disp_history=[.00012,-.00018,.00023,0.])
    done,result,log=desktop(model,root,"Cyclic")
    info=result["info"]; r,=info["opensees_integration"];h=info["opensees_history"]
    assert done["ok"] and result["status"]=="SUCCESS" and info["analysis_outcome"]=="complete"
    assert r["beam_integration_command"][0]=="HingeRadau" and len(r["stations_m"])==6
    np.testing.assert_allclose(r["weights_m"],[.1,.3,.2,.2,.3,.1],atol=1e-13,rtol=0)
    assert sum("Case 'AXIAL': load control" in s for s in log)==1
    assert info["opensees_equilibrium"]["checked_increments"]==10+len(h["u_m"])
    np.testing.assert_allclose(np.asarray(h["base_reaction"])[:,2],2719000.,atol=2.,rtol=0)
    assert not any(s in (" ".join(log)+str(done)).lower() for s in ("historical replay","accuracy score"))
    code,summary,standalone=export(model,root,"Cyclic")
    assert code==0 and summary["status"]=="complete" and info["opensees_integration"]==standalone["info"]["opensees_integration"]
    assert h==standalone["info"]["opensees_history"]
    sm=StructuralModel();sm.load_from_file(str(root/"model.mf"))
    chart=PushoverCurveDialog(None,str(root/"model"),{"Cyclic":str(root/"model_Cyclic_results.json")},sm)
    chart.combo_units.setCurrentText("kN, mm, C");chart._redraw()
    line,=(l for l in chart.ax.lines if l.get_label()=="Analysis: Cyclic")
    np.testing.assert_allclose(line.get_ydata()[-len(h["V_N"]):],np.asarray(h["V_N"])/1000.,rtol=1e-13)
    assert not chart._case_data["Cyclic"]["unscored_reason"] and "historical" not in chart.lbl_status.text().lower()
    chart.close()
    return dict(command=r["beam_integration_command"],stations_m=r["stations_m"],weights_m=r["weights_m"],
                preload_count=1,root_axial_reaction_N=h["base_reaction"][-1][2],status=done,
                export_summary=summary,full_resolution_plotted=True,balance=info["opensees_equilibrium"])

def gill_invalid(root):
    from core.model import StructuralModel
    from app.graphic.opensees_section_plan import build_section_overlay
    from app.dialogs.pushover_curve_dialog import _load_pushover_case
    from core.metrics import series_from_opensees_history
    m=read(GILL);fixture.change(m,integration=OLD_NAME)
    done,result,_=desktop(m,root,"AXIAL")
    fail=result["info"]["failed_steps"][0]
    assert not done["ok"] and result["status"]=="INVALID"
    assert fail["member"]==1 and fail["element"]==1 and fail["outcome"]=="invalid_integration" and "overlap" in fail["reason"]
    assert not fail["element_emitted"] and fail["emitted_rule"] is None
    code,row,other=export(m,root,"Cyclic")
    assert code==1 and row["status"]=="invalid_integration" and other["info"]["failed_steps"][0]["reason"]==fail["reason"]
    p=root/"model.mf";source=p.read_bytes();sm=StructuralModel();sm.load_from_file(str(p))
    assert sm.load_cases["Cyclic"].opensees["integration"]=="HingeRadau"
    # Use this check's rejected result. The user's desktop Gill project may have been re-run.
    rejected=root/"model_AXIAL_results.json"
    assert _load_pushover_case(str(rejected),"AXIAL") is None and series_from_opensees_history(read(rejected)) is None
    assert p.read_bytes()==source
    # The free-tip cluster in the screenshot: a numerical example, not Gill's physical rig.
    samples={}
    for n in (2,4):
        fixture.change(m,integration="CantileverRadau",hinge_interior_points=n)
        r,=actual(m)[0]; frame=build_section_overlay(m,"Cyclic",[1])["frames"][0]
        assert [s["family"] for s in frame["stations"]]==["Radau","Radau"]+["Gauss"]*n
        np.testing.assert_allclose(r["stations_m"],[s["distance"] for s in frame["stations"]],rtol=0,atol=1e-13)
        samples[n]=r["stations_m"]
    return dict(standalone_exit=code,export=row,desktop=done,rejection=fail,rejected_result_excluded=True,
                old_setting_reads_as="HingeRadau",screenshot_example_stations_m=samples)

def axial_batch(root):
    m=read(GILL)
    m["load_cases"][-1]["opensees"].update(hinge_length=.1,disp_history=[.0001,-.0001,0.])
    m["load_cases"][0]["opensees"]["hinge_length"]=.1
    done,cyclic,_=desktop(m,root,"Cyclic",batch=True)
    axial=read(root/"model_AXIAL_results.json")
    assert done["ok"] and not done["case_failures"] and axial["status"]==cyclic["status"]=="SUCCESS"
    assert axial["info"]["opensees_equilibrium"]["checked_increments"]==10
    failed=root/"preload";failed.mkdir();m["load_cases"][0]["loads"]=[["Missing axial pattern",1.]]
    error,result,_=desktop(m,failed,"Cyclic")
    assert not error["ok"] and "AXIAL (preload for Cyclic)" in error["msg"] and "Missing axial pattern" in error["msg"]
    assert result["status"]=="INVALID" and not result["info"].get("opensees_history")
    return dict(batch=done,axial_increments=10,failed_preload=error,invalid_target_has_history=False)

CHECKS={f.__name__:f for f in (editor_100,connections,gill_valid,gill_invalid,axial_batch)}
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("check",choices=CHECKS);a=p.parse_args()
    require_runtime();os.environ.setdefault("QT_QPA_PLATFORM","offscreen");OUT.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        result=CHECKS[a.check](Path(tmp))
    write(OUT/(a.check+".json"),result);print("PASS",a.check)
