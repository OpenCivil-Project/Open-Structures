"""Committed transient state, RC fiber damage, preload, cutback and partial output."""
import json

import numpy as np
import pytest
from test_opensees_python_export import cyclic_column_model
from core.opensees_port import os_time_history as th


def column(preload=False, springs=False):
    data=cyclic_column_model()
    c=data["load_cases"][-1]
    c.update(type="Time History",th_subtype="Nonlinear",th_loads=[["X","pulse",1.]],
             th_zeta=.025,th_rayleigh_override=True,th_alpha_m=.35,th_beta_k=.0002,mass_source="Floor")
    c["nl_params"].update(continue_from_case="Axial" if preload else None,max_saved_states=9)
    if not springs:
        c["opensees"].update(integration="Lobatto",member_options={},shear_spring=None)
    data["load_patterns"].append(dict(name="Mass",sw_mult=0.,type="OTHER"))
    data["loads"].append(dict(type="nodal",pattern="Mass",node_id=2,fz=-98066.5))
    data["mass_sources"]=[dict(name="Floor",include_self_mass=False,include_patterns=True,load_patterns=[["Mass",1.]])]
    t=np.arange(181)*.005
    data["th_functions"]=[dict(name="pulse",dt=.005,values=(9.*np.sin(17*t)*np.sin(np.pi*t/t[-1])**2).tolist())]
    return data,c


def run(data,tmp_path,**kwargs):
    out=tmp_path/"motion_results.json"
    ok=th.run_opensees_time_history(data,out,"Cyclic",**kwargs)
    result=json.loads(out.read_text())
    assert result["status"] in ("SUCCESS","INCOMPLETE"),result.get("error")
    return ok,result


@pytest.mark.parametrize("stiffness,expected_balance", [
    ("Committed", "exceeds_tolerance"), ("Initial", "balanced"),
])
def test_concrete_reversals_and_hinge_history(tmp_path, stiffness, expected_balance):
    data,c=column()
    c["th_rayleigh_stiffness"] = stiffness
    ok,r=run(data,tmp_path)
    assert ok,r["info"]
    info = r["info"]
    assert r["status"] == "SUCCESS" and info["analysis_outcome"] == "complete"
    assert info["steps_accepted"] == 180 and not info.get("failed_steps")
    assert info["opensees_dynamic_equilibrium"]["status"] == expected_balance
    if stiffness == "Committed":
        assert any("committed stiffness" in w for w in info["warnings"])
    assert info["fiber_elements"]==1
    with np.load(r["history_path"]) as h:
        u=h["node_2"][:,0]
        v=h["base_reaction_history"][:,0]
        assert min(u)<-.005 and max(u)>.005
        assert abs(np.trapz(v,u))>20.
    key=next(iter(r["info"]["opensees_hinge_history"]))
    assert len(r["info"]["opensees_hinge_history"][key]["steps"])==181
    assert max(abs(np.array(r["saved_states"][-1]["hinge_states"][key]["fiber_strain"])))>.0001
    assert r["info"]["opensees_drift_history"]["time_s"][-1]==pytest.approx(.9)
    events = r["info"]["opensees_damage_events"]
    assert any(e["event"] == "first_yield" and 0. < e["time_s"] < .9 for e in events)


def test_frozen_axial_load_and_region_excludes_springs(tmp_path):
    data,c=column(True,True)
    c.update(th_duration=.04,th_loads=[["X","pulse",.01]])
    ok,r=run(data,tmp_path)
    assert ok,r["info"]
    assert r["info"]["verified_cases"][0]["case"]=="Axial"
    assert r["info"]["preload_equilibrium"]["status"]=="balanced"
    assert r["info"]["opensees_bond_interfaces"]
    frames=r["info"]["damping"]["stiffness_elements"]
    assert frames==[1]
    for s in r["saved_states"]:
        assert abs(s["opensees_forces"]["1"]["end_forces"][0])==pytest.approx(50000.,rel=.001)
    assert r["saved_states"][0]["time_s"]==0.


@pytest.mark.parametrize("fail_second",[False,True])
def test_sharp_pulse_cutback_uses_actual_substep(tmp_path,monkeypatch,fail_second):
    data,c=column()
    c.update(th_dt=.01,th_duration=.02,th_output_stride=10)
    data["th_functions"][0]["values"]=[0.,6.,0.,-6.,0.]
    original=th.ops.analyze
    def reject_big(n,dt):
        if dt>.0050001 or (fail_second and th.ops.getTime()>=.005):
            return -1
        return original(n,dt)
    monkeypatch.setattr(th.ops,"analyze",reject_big)
    ok,r=run(data,tmp_path)
    assert ok!=fail_second
    assert r["info"]["numerical_recovery"]
    with np.load(r["history_path"]) as h:
        assert h["time"][-1]==pytest.approx(.005 if fail_second else .02)
        assert len(h["time"])==2
    assert r["saved_states"][-1]["time_s"]==pytest.approx(horizon:=r["info"]["stopped_time_s"])
    assert horizon>0


def test_collapse_and_cancel_preserve_last_state(tmp_path):
    data,c=column()
    c.update(th_collapse_drift_limit=.0002,th_output_stride=16)
    ok,r=run(data,tmp_path)
    assert not ok and r["info"]["analysis_outcome"]=="collapse_limit_reached"
    assert r["info"]["stopped_time_s"]<.9
    with np.load(r["history_path"]) as h:
        assert abs(h["node_2"][-1,0])/3 >= .0002
        assert h["time"][-1]==r["saved_states"][-1]["time_s"]
    c["th_collapse_drift_limit"]=None
    ok,r=run(data,tmp_path,cancel_check=lambda:th.ops.getTime()>.011)
    assert not ok and r["info"]["analysis_outcome"]=="cancelled"
    assert r["info"]["stopped_time_s"]==pytest.approx(.015)

