"""Direct integration vs independent native modal superposition on a two-story frame."""
import json
from types import SimpleNamespace

import numpy as np
import pytest
from test_opensees_python_export import modal_frame_model
from core.opensees_port.os_time_history import run_opensees_time_history
from core.solver.modal.modal_engine import run_modal_analysis
from core.solver.LTHA.ltha_engine import run_ltha_analysis


def frame(mode="Modal"):
    data = modal_frame_model()
    data["info"].update(analysis_engine="native",active_dofs=[True,False,False,False,True,False])
    data["nodes"] = [dict(id=i+1,x=0.,y=0.,z=3.*i,restraints=[i==0]*6) for i in range(3)]
    data["elements"] = [dict(id=i,n1_id=i,n2_id=i+1,sec_name="Rectangle", beta=0.,
                             rel_i=[False]*6,rel_j=[False]*6,off_i=[0.]*3,off_j=[0.]*3) for i in (1,2)]
    data["load_cases"] += [dict(name="Native",type="LTHA",loads=[]),
        dict(name="TH",type="Time History",th_subtype="Linear",mass_source="Self mass",
             th_damping_mode=mode,num_modes=2,th_loads=[["U1","wave",2.]],nl_params={
                 "continue_from_case":"missing", "results_saved":"Multiple States","max_saved_states":5})]
    t=np.arange(501)*.001
    data["th_functions"]=[dict(name="wave",dt=.001,values=(np.sin(20*t)*np.sin(np.pi*t/t[-1])**2).tolist())]
    return data


@pytest.mark.parametrize("mode",["Modal","Rayleigh"])
def test_native_comparison(tmp_path,mode):
    data=frame(mode)
    mf,modal,native,ospath=[tmp_path/p for p in ("frame.mf","modes.json","native_results.json","th_results.json")]
    mf.write_text(json.dumps(data))
    cb=lambda *args:None
    run_modal_analysis(str(mf),str(modal),"Modes",cb)
    mod=json.loads(modal.read_text())
    assert mod["status"]=="SUCCESS",mod
    funcs={f["name"]:f for f in data["th_functions"]}
    assert run_ltha_analysis(str(mf),str(modal),{"th_functions":funcs,"load_cases":{
        "Native":SimpleNamespace(ltha_loads=[("X","wave",2.)],damping=.05)}},str(native),"Native",cb)
    ok=run_opensees_time_history(data,ospath,"TH",cb)
    result=json.loads(ospath.read_text())
    assert ok,result.get("error")
    ref=json.loads(native.read_text())
    np.testing.assert_allclose(result["info"]["periods"][:2],[r["T"] for r in mod["tables"]["periods"]][:2],rtol=2.e-4)
    with np.load(result["history_path"]) as h,np.load(ref["history_path"]) as baseline:
        for key in ("node_3","base_reaction_history"):
            # UniformExcitation includes the same fixed-support mass input as native LTHA.
            x,y=h[key][:,0],baseline[key][:,0]
            assert np.max(abs(x-y))/np.max(abs(y)) < .008
        assert np.max(abs(h["energy_residual"]))/np.max(abs(h["energy_input"])) < .003
        assert np.max(h["energy_damping"])>0
        assert h["time"][-1]==pytest.approx(.5)
    assert result["info"]["opensees_dynamic_equilibrium"]["status"]=="balanced"
    assert result["displacements_abs"]["3"][0]==pytest.approx(ref["displacements_abs"]["3"][0],rel=.005)
    assert 1<len(result["saved_states"])<=5
    assert result["opensees_forces"]["1"]["segments"][0]["kind"]=="ElasticTimoshenkoBeam"
    assert max(result["opensees_forces_abs"]["1"]["M2"])>0


def test_diaphragm_period_without_rotational_regularization(tmp_path):
    data = frame("Rayleigh")
    data["info"]["active_dofs"] = [True]*6
    original = data["nodes"]
    data["nodes"] = [dict(n, id=n["id"]+3*j, x=j*4., diaphragm=f"F{n['id']}" if n["id"]>1 else None)
                     for j in range(2) for n in original]
    data["elements"] += [dict(e,id=e["id"]+2,n1_id=e["n1_id"]+3,n2_id=e["n2_id"]+3)
                         for e in data["elements"]]
    data["constraints"] = [dict(name=f"F{i}",axis="Z") for i in (2,3)]
    case = data["load_cases"][-1]
    case.update(th_duration=.005,th_free_vib_tail=.0025,th_output_stride=3)
    data["load_cases"][0]["num_modes"] = 3
    mf,mode,out = (tmp_path/p for p in ("floor.mf","modal.json","TH_results.json"))
    mf.write_text(json.dumps(data))
    run_modal_analysis(str(mf),str(mode),"Modes",lambda *_:None)
    reference=json.loads(mode.read_text())
    assert reference["status"]=="SUCCESS",reference
    assert run_opensees_time_history(data,out,"TH"),out.read_text()
    result=json.loads(out.read_text())
    assert result["info"]["periods"][0]==pytest.approx(reference["tables"]["periods"][0]["T"],rel=3e-5)
    with np.load(result["history_path"]) as h:
        assert h["time"][-1]==pytest.approx(.0075)
        assert h["ground_acceleration"][-1,0]==0.
        np.testing.assert_allclose(h["node_3"][:,0],h["node_6"][:,0],atol=1e-12)


@pytest.mark.parametrize("geom", ["None", "P-Delta", "Large Displacements"])
def test_three_records_hht_and_elastic_geometry(tmp_path, geom):
    data = frame("Rayleigh")
    data["info"]["active_dofs"] = [True]*6
    case = data["load_cases"][-1]
    file = tmp_path / "NS.csv"
    file.write_text("time,acceleration\n0,0\n.002,.5\n.004,1\n")
    data["th_functions"] = [
        dict(name="EW", dt=.001, values=[.2,.4,.8,.2,0.]),
        dict(name="NS", dt=.002, file_path=str(file), header_skip=1, accel_col=1),
        dict(name="UD", dt=.004, values=[0.,-.2,0.]),
    ]
    case.update(geom_nonlin=geom, th_dt=.001, th_duration=.0035, th_free_vib_tail=.003,
                th_integrator="HHT", th_alpha=.9, th_output_stride=2,
                th_rayleigh_override=True, th_alpha_m=.3, th_beta_k=.0001,
                th_loads=[["X","EW",2.],["Y","NS",-1.],["Z","UD",5.]])
    path = tmp_path / "frame_TH_results.json"
    assert run_opensees_time_history(data, path, "TH"), path.read_text()
    r = json.loads(path.read_text())
    assert r["info"]["damping"]["stiffness"] == "Initial"
    assert r["info"]["directions"] == list("XYZ")
    with np.load(r["history_path"]) as h:
        np.testing.assert_allclose(h["ground_acceleration"][1,:3], [1.6,-.5,-.5])
        np.testing.assert_allclose(h["ground_acceleration"][2:], 0.)
        np.testing.assert_allclose(h["time"], [0., .002, .004, .006, .0065])
        for dof in range(3):
            assert np.max(abs(h["node_3"][:,dof])) > 0.
    if geom != "None":
        assert r["opensees_forces"]["1"]["segments"][0]["kind"] == "forceBeamColumn (elastic section)"
    assert r["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"

