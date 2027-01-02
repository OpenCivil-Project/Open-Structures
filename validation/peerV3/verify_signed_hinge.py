"""Isolated HingeRadau checks. No campaign dispatch or parameter search."""
import argparse
import copy
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
import zipfile

import numpy as np
from validation.peerV3 import verify_desktop_settings as desktop
from validation.peerV3.runtime import HERE, ROOT, digest, require_runtime
from core.opensees_port.os_integration import MechanismError, check_emission

TRIAL = desktop.GILL
ARCHIVE = TRIAL.parents[3] / "trial_outputs" / (TRIAL.parents[1].name + ".zip")
PROJECT = ROOT / "Output/Gill_No3_HingeRadau_294mm/Gill_No3.mf"
RESULT = PROJECT.with_name(PROJECT.stem + "_Cyclic_results.json")
FLAG = "allow_signed_hinge_radau"
OUT = HERE / "_verification/production_static_v7"

def original_inputs():
    assert digest(TRIAL) == "b201a4a36776913706c066fc04c95ed73f325863382961ae5ef3b745445e84e3"
    model = desktop.read(PROJECT)
    plain = copy.deepcopy(model)
    for case in plain["load_cases"]:
        assert case["opensees"].pop("member_options") == {"1": {FLAG: True}}
    assert plain == desktop.read(TRIAL)
    return model

def curve(tmp):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.pushover_curve_dialog import PushoverCurveDialog
    from app.ui.theme import set_theme
    from core.model import StructuralModel
    m = original_inputs()
    result = desktop.read(RESULT)
    info = result["info"]
    assert result["status"] == "SUCCESS" and info["analysis_outcome"] == "complete" and not info["failed_steps"]
    assert info["chain"] == ["AXIAL", "Cyclic"] and not info["opensees_bond_interfaces"]
    assert digest(ARCHIVE) == "72959a332be665b83fbe0683cbcd54107511b47ecdac4dd691b00cd95a5d89f6"
    with zipfile.ZipFile(ARCHIVE) as archive:
        old = json.loads(archive.read("trial_0001_Cyclic_results.json"))["info"]
    r, = info["opensees_integration"]
    assert r["verified"] and r["signed_interior_weights"] and r[FLAG]
    assert r["beam_integration_command"][0] == "HingeRadau"
    sections = sorted(old["opensees_hinge_sections"].values(), key=lambda s:s["section_index"])
    for key, attr in (("stations_m","position_m"), ("weights_m","integration_weight_m")):
        np.testing.assert_allclose(r[key], [s[attr] for s in sections], rtol=0, atol=1e-14)
    np.testing.assert_allclose(r["weights_m"], [.294,.882,-.576,-.576,.882,.294], rtol=0, atol=1e-14)
    history = info["opensees_history"]
    differences = {}
    for key, limit in (("u_m",1e-13), ("V_N",.02), ("base_reaction",.02)):
        a, b = [np.array(i["opensees_history"][key]) for i in (info,old)]
        assert a.shape == b.shape and len(a) == 3791
        differences[key] = np.max(abs(a-b),axis=0).tolist()
        np.testing.assert_allclose(a,b,rtol=0,atol=limit)
    eq = info["opensees_equilibrium"]
    assert eq["status"] == "balanced" and eq["checked_increments"] == 3801
    np.testing.assert_allclose(np.array(history["base_reaction"])[:,2],2719000.,rtol=0,atol=1.)
    app = QApplication.instance() or QApplication([])
    set_theme("Light",app)
    sm = StructuralModel(); sm.load_from_file(str(PROJECT))
    dlg = PushoverCurveDialog(None,str(PROJECT.with_suffix("")),{"Cyclic":str(RESULT)},sm)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.resize(1060,820); dlg.show(); app.processEvents()
    dlg.combo_units.setCurrentText("kN, mm, C"); dlg._redraw()
    line, = (line for line in dlg.ax.lines if line.get_label()=="Analysis: Cyclic")
    assert len(line.get_xdata()) == 3792 and len(m["reference_curves"][0]["x"]) == 701
    np.testing.assert_allclose(line.get_xdata()[1:],np.array(history["u_m"])*1000,rtol=1e-14,atol=1e-14)
    np.testing.assert_allclose(line.get_ydata()[1:],np.array(history["V_N"])/1000,rtol=1e-14,atol=1e-14)
    ref, = (line for line in dlg.ax.lines if len(line.get_xdata())==701)
    np.testing.assert_allclose(ref.get_xdata(),np.array(m["reference_curves"][0]["x"])*1000,rtol=1e-12,atol=1e-12)
    np.testing.assert_allclose(ref.get_ydata(),np.array(m["reference_curves"][0]["y"])/1000,rtol=1e-12,atol=1e-12)
    assert not dlg._case_data["Cyclic"]["unscored_reason"] and "replay" not in dlg.lbl_status.text().lower()
    assert dlg.grab().save(str(OUT/"gill_curve.png"))
    dlg.close()
    metrics = desktop.read(TRIAL.with_name("trial_0001_metrics.json"))
    return dict(project=str(PROJECT.relative_to(ROOT)), project_sha256=digest(PROJECT),original_sha256=digest(TRIAL),
                archive_sha256=digest(ARCHIVE), entry="trial_0001_Cyclic_results.json",result_sha256=digest(RESULT),
                setting_is_only_input_difference=True,desktop_outcome=info["analysis_outcome"], cyclic_steps=3791,
                max_abs_difference=differences, base_reaction_units=["N","N","N","N m","N m","N m"],
                equilibrium=eq, native_readback=r, warning=info["warnings"],archived_experimental_metrics={
                    k:metrics[k] for k in ("curve_error","energy_error","closed_cycles","matched_points")},
                plot="3791 accepted cyclic points plus initial preload; all plotted X/Y and all 701 reference points checked")

def bounds(tmp):
    from app.graphic.opensees_section_plan import build_section_overlay
    m = original_inputs()
    rows = {}
    def rejection(label, model, reason):
        try: desktop.actual(model)
        except MechanismError as exc:
            f = exc.record
            assert f["member"] == f["element"] == 1 and not f["element_emitted"] and reason in f["reason"],f
            rows[label] = f["reason"]
        else: raise AssertionError(label)
    strict = desktop.read(TRIAL)
    rejection("strict_automatic",strict,"overlap")
    c = m["load_cases"][-1]["opensees"]
    c["hinge_length"] = .298
    r, = desktop.actual(m)[0]
    np.testing.assert_allclose(r["weights_m"], [.298,.894,-.592,-.592,.894,.298],rtol=0,atol=1e-14)
    plan = build_section_overlay(m,"Cyclic")
    f, = plan["frames"]
    for key, col in (("weights_m","weight"),("stations_m","distance")):
        np.testing.assert_allclose(r[key],[s[col] for s in f["stations"]],rtol=0,atol=1e-14)
    assert any("negative weights" in msg for msg in plan["messages"])
    rows["explicit_298mm"] = r
    for key, vals in (("stations_m",sorted(r["stations_m"])), ("stations_m",[0,*r["stations_m"][1:-1],1.21]),
                      ("stations_m",r["stations_m"][:-1]),("weights_m",[.298,.894,.592,-.592,.894,.298]),
                      ("weights_m",[.298,.894,0,-.592,.894,.298]),("weights_m",[.298,.894,-.60,-.584,.894,.298]),
                      ("weights_m",[.298,.894,float("nan"),-.592,.894,.298])):
        try: check_emission({**r,key:vals},r["stations_m"],r["weights_m"])
        except ValueError: pass
        else: raise AssertionError((key,vals))
    rows["corrupt_native_readbacks_rejected"] = 7
    c["hinge_length"] = .15
    rejection("zero_span",m,"consume")
    c["hinge_length"] = .6
    rejection("out_of_span",m,"outside")
    assert not build_section_overlay(m,"Cyclic")["frames"][0]["stations"]
    c.update(integration="CantileverRadau",hinge_length=.35)
    rejection("single_hinge_still_strict",m,"overlap")
    c.update(integration="Lobatto",hinge_length=.6)
    r, = desktop.actual(m)[0]
    assert min(r["weights_m"])>0 and FLAG not in r and not r.get("signed_interior_weights")
    rows["lobatto_ignores_lp_and_flag"] = r["weights_m"]
    c.update(integration="HingeRadau",hinge_length=.1)
    r, = desktop.actual(m)[0]
    assert not r.get("signed_interior_weights") and min(r["weights_m"])>0
    del c["member_options"]
    ordinary, = desktop.actual(m)[0]
    assert {k:v for k,v in r.items() if k!=FLAG} == ordinary
    rows["positive_hingeradau_same_with_flag_on_or_off"] = r["weights_m"]
    # An explicit exception on one frame must never apply to its neighbor.
    second = original_inputs()
    second["nodes"] += [dict(n,id=n["id"]+2,x=3.) for n in second["nodes"]]
    second["elements"].append(dict(second["elements"][0],id=2,n1_id=3,n2_id=4))
    try: desktop.actual(second)
    except MechanismError as exc:
        assert exc.record["member"] == 2 and "overlap" in exc.record["reason"]
    else: raise AssertionError("exception leaked to second member")
    rows["adjacent_member_without_permission_rejected"] = 2
    return rows

def editor(tmp):
    from PyQt6.QtWidgets import QApplication, QDialog
    from app.dialogs.opensees_member_ends import MemberEndsDialog
    from app.dialogs.load_case_dialog import NonlinearParametersDialog
    from core.api.adapter_cases import coerce_value
    from core.model import StructuralModel
    app = QApplication.instance() or QApplication([])
    sm = StructuralModel(); sm.load_from_file(str(TRIAL))
    for case_name in ("AXIAL","Cyclic"):
        case = sm.load_cases[case_name]
        outer = NonlinearParametersDialog(case,model=sm)
        assert outer.cmb_os_integ.currentText()=="HingeRadau" and outer.cmb_os_integ.count()==3
        def interact(d):
            assert d.rule.currentText() == "Use case setting" and d.signed.isEnabled() and not d.signed.isChecked()
            for rule in ("Lobatto","CantileverRadau"):
                d.rule.setCurrentText(rule)
                assert not d.signed.isEnabled() and d.signed.isHidden()
            d.rule.setCurrentText("Use case setting"); d.signed.setChecked(True)
            d.end.setCurrentText("J")
            assert d.signed.isChecked() and not d.enable.isChecked()
            d.accept()
            assert d.result() == QDialog.DialogCode.Accepted
            return d.result()
        with patch.object(MemberEndsDialog,"exec",interact):
            outer.btn_member_ends.click()
        outer.save_to_case(); outer.close()
        assert case.opensees["member_options"] == {"1":{FLAG:True}} and case.opensees["hinge_length"]==0.
    saved = tmp/"edited.mf"; sm.save_to_file(str(saved))
    reloaded = StructuralModel(); reloaded.load_from_file(str(saved))
    for case in reloaded.load_cases.values():
        assert case.opensees["member_options"] == {"1":{FLAG:True}}
        block = coerce_value(case,"opensees",{"member_options":{"1":{FLAG:True}}},reloaded,"load_cases")
        assert block["member_options"] == case.opensees["member_options"]
        for value in ("false",1):
            try: coerce_value(case,"opensees",{"member_options":{"1":{FLAG:value}}},reloaded,"load_cases")
            except ValueError: pass
            else: raise AssertionError(value)
        d = MemberEndsDialog(sm.elements,case.opensees["member_options"],case_rule="HingeRadau")
        assert d.signed.isChecked()
        d.signed.setChecked(False); d.accept()
        assert d.options == {} and case.opensees["member_options"] == {"1":{FLAG:True}}
    r, = desktop.actual(desktop.read(saved))[0]
    assert r["signed_interior_weights"] and not r["separate_slip_ends"]
    return dict(ordinary_rules=3,inherited_rule=True,off_by_default=True,
                signed_only_visible_for_hinge_radau=True,roundtrip_cases=["AXIAL","Cyclic"],
                api_rejected_non_booleans=True,no_bar_slip_emitted=True,native_readback=r)

def portable(tmp):
    m = original_inputs()
    # Use the first four unchanged original targets in both isolated processes.
    c = m["load_cases"][-1]["opensees"]
    c["disp_history"] = c["disp_history"][:4]
    (tmp/"desktop").mkdir()
    done, res, _ = desktop.desktop(m,tmp/"desktop","Cyclic")
    assert done["ok"] and res["status"] == "SUCCESS"
    code,summary,other = desktop.export(m,tmp,"Cyclic")
    assert code == 0 and summary["status"] == "complete"
    assert desktop.read(tmp/"package/model.json")["load_cases"] == m["load_cases"]
    for key in ("opensees_history","opensees_integration","opensees_equilibrium","opensees_material_commands","warnings"):
        assert res["info"][key] == other["info"][key],key
    r, = other["info"]["opensees_integration"]
    assert r["signed_interior_weights"]
    return dict(desktop=done,standalone=summary,identical_emitted_command=r["beam_integration_command"],
                identical_full_histories=True,targets=c["disp_history"],balance=res["info"]["opensees_equilibrium"])

def eligibility(tmp):
    from validation.peerV3.mechanism_policy import require_positive_integration
    from validation.peerV3 import worker
    from validation.peerV3.verify_mechanisms import short
    info = desktop.read(RESULT)["info"]; receipts = info["opensees_integration"]
    r, = receipts
    # Both the explicit marker and the numerical weights are independently checked.
    for candidate in (receipts,[{k:v for k,v in r.items() if k!="signed_interior_weights"}],[]):
        try: require_positive_integration(candidate)
        except ValueError: pass
        else: raise AssertionError("signed or missing receipt eligible")
    # Feed the actual completed desktop result to the scoring branch, without launching a trial.
    # The worker needs a V3 reference, so use the frozen source model for that metadata only.
    with tempfile.TemporaryDirectory(dir=OUT) as td:
        model = Path(td)/"eligibility.mf"; desktop.write(model,short(3,[]))
        def use_result(_,path,*args,**kwargs):
            Path(path).write_bytes(RESULT.read_bytes())
        with patch("core.opensees_port.OS_OP.run_opensees_nonlinear_static",side_effect=use_result), \
             patch.object(worker,"compare",side_effect=AssertionError("scorer called")) as score:
            metric = worker.run(model)
            score.assert_not_called()
    assert metric["analysis_outcome"]=="invalid_integration" and metric["equilibrium"]["status"]=="balanced"
    assert not metric["accepted"] and metric["curve_error"] is None and metric["energy_error"] is None
    return dict(outcome=metric["analysis_outcome"],reason=metric["reason"],equilibrium=metric["equilibrium"]["status"],
                accepted=metric["accepted"],curve_error=None,energy_error=None,score_called=False,
                fixture="actual completed desktop result supplied to worker; no numerical job or campaign trial")

if __name__ == "__main__":
    checks = {f.__name__:f for f in (curve,bounds,editor,portable,eligibility)}
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument("check",choices=checks)
    key = parser.parse_args().check
    require_runtime()
    os.environ.setdefault("QT_QPA_PLATFORM","windows" if key=="curve" and os.name=="nt" else "offscreen")
    OUT.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory() as tmp: receipt = checks[key](Path(tmp))
    desktop.write(OUT/(key+".json"),receipt)
    print("PASS",key)
