"""Isolated checks of the closed prospective design; no campaign or solver is started."""
import copy
import pytest
from tests.test_opensees_uniaxial import gill_no3_model
from validation.peerV3.pipeline_calibration import candidate, combination_plan, optional_plan, rank, select, singles
from validation.peerV3.pipeline_common import CAP, generation

def baseline(rig="Double Ended"):
    m=gill_no3_model()
    m["peer_v3"]={"label":"CALIBRATED","mechanisms":{"source":{"configuration":rig},"bond":{"applicability":"unknown"}}}
    return m

def result(n, f, e, **kwargs):
    return dict(dict(attempt=n, force_error=f, energy_error=e, status="passed" if max(f,e)<=.15 else "scored miss",
                equilibrium="balanced",coverage=1.,phase="single",settings={str(n):n}),**kwargs)

def test_calibration_selection_requires_two_passes_and_verified_history():
    rows=[result(1,.01,.17),result(2,.13,.13),result(3,.08,.14),
          result(4,.001,.001,equilibrium="unchecked"),result(5,.003,.003,coverage=.99)]
    assert select(rows)==(rows[2],"accepted")
    assert select([rows[0],rows[3]])==(rows[0],"best calibrated, not accepted")
    assert select([rows[3],rows[4]])==(None,"no scored attempt")

def test_population_and_automatic_lengths_remain_fixed():
    assert generation("calib").parent!=generation("blind").parent
    for rig in ("Cantilever","Double Ended","Double Cantilever"):
        m=baseline(rig);original=copy.deepcopy(m)
        designs=singles(m)
        assert len(designs)+len(optional_plan())<=CAP and designs[0]==("baseline",{})
        assert all(len(s)==1 for _,s in designs[1:])
        assert any("integration" in s for _,s in designs)==(rig=="Double Cantilever")
        if rig!="Double Cantilever":
            with pytest.raises(ValueError,match="Fixed integration"):candidate(m,{"integration":"Lobatto 3"})
        model=candidate(m,{"concrete":"Concrete02","steel":"Steel02"})
        for key in ("nodes","elements","loads","load_cases","sections","rebar_sizes"):
            assert model[key]==m[key]
        assert m==original
    assert len(combination_plan([result(i,.1,.1) for i in range(6)],4))==4

def test_partial_generation_never_has_a_launch_seal(tmp_path,monkeypatch):
    from pathlib import Path
    from validation.peerV3.pipeline_common import checked, digest, publish_generation, read, write
    stage=tmp_path/"scratch-stage";stage.mkdir()
    for name in ("manifest.json","prepared_checkpoint.json","specimens/s1/baseline.mf"):
        write(stage/name,dict(label="BLIND"),create=True)
    seals={n:digest(stage/n) for n in ("manifest.json","prepared_checkpoint.json")}
    write(stage/"pins.json",seals,create=True)
    final=tmp_path/"published"
    def blocked(self,target):raise PermissionError("Windows directory busy")
    monkeypatch.setattr(Path,"rename",blocked)
    publish_generation(stage,final)
    assert read(final/"pins.json")==seals
    assert digest(stage/"specimens/s1/baseline.mf")==digest(final/"specimens/s1/baseline.mf")
    with pytest.raises(FileExistsError):publish_generation(stage,final)
    # Corrupt staging must fail before the seal is written.
    write(stage/"manifest.json",{"label":"changed"})
    from validation.peerV3.pipeline_common import PinViolation
    broken=tmp_path/"broken"
    with pytest.raises(PinViolation):publish_generation(stage,broken)
    assert not (broken/"pins.json").exists()

def test_optional_bond_is_separate_and_annotated():
    base=baseline()
    for _,changes in optional_plan():
        m=candidate(base,changes)
        for case in m["load_cases"]:
            b=case["opensees"]
            assert b["slip_concrete"]==changes["slip_section_concrete"]
            assert b["member_options"]["1"]["ends"]["I"]["fc_adj_Pa"]==21.4e6
        assert "member_options" not in base["load_cases"][0]["opensees"]
    with pytest.raises(ValueError):candidate(base,{"bond_assumption_MPa":33.})
    with pytest.raises(ValueError):candidate(base,{"hardening_onset":.333})


def test_checkpoint_keeps_prepared_inputs_and_untouched_ready_bytes(tmp_path):
    import json
    from validation.peerV3.pipeline_common import check_checkpoint, digest, PinViolation, write
    initial = dict(generation="blind_test", mode="blind", label="BLIND", manifest_sha256="frozen",
                   plan_signature="original", inventory=[{"id": 1}], specimens={"1": {"status": "pending"}},
                   status="ready", active_trials=0)
    file = tmp_path / "prepared_checkpoint.json"
    write(file, initial, create=True)
    seal = {"prepared_checkpoint.json": digest(file)}
    assert check_checkpoint(file.read_bytes(), initial, seal) == initial
    with pytest.raises(PinViolation, match="sealed bytes"):
        check_checkpoint(json.dumps({**initial, "active_trials": 1}).encode(), initial, seal)
    active = {**initial, "status": "running", "active_trials": 1}
    assert check_checkpoint(json.dumps(active).encode(), initial, seal)["status"] == "running"
    with pytest.raises(PinViolation, match="inventory"):
        check_checkpoint(json.dumps({**active, "inventory": []}).encode(), initial, seal)


def test_models_preserve_non_ascii_source_text_in_the_desktop_reader_encoding(tmp_path):
    from validation.peerV3.artifacts import _write_json
    from validation.peerV3.pipeline_common import read, write
    model={"name":"No. 18 – source", "note":"µ and °"}
    for name, writer in (("prepared.mf",_write_json),("selected.mf",write)):
        path=tmp_path/name; writer(path,model)
        assert path.read_bytes().isascii()
        assert read(path)==model
        import json
        assert json.loads(path.read_bytes().decode("cp1252"))==model

def test_calibration_respects_source_geometry_eligibility_for_candidate_confinement():
    m=baseline();m["peer_v3"]["confinement_preflight"]={"candidates":{
        "Mander":{"supported_geometry":False,"geometry_reason":"hook pressure is unreported"},
        "ModifiedKentPark":{"supported_geometry":True}}}
    with pytest.raises(ValueError, match="hook pressure is unreported"):candidate(m,{"confinement":"Mander"})
    assert candidate(m,{"confinement":"ModifiedKentPark"})["materials"]!=m["materials"]


def test_v4_manifest_and_all_cases_share_one_deadline():
    from validation.peerV3.pipeline_common import (GENERATIONS, timeout_policy, v4_rung_seconds,
                                                    apply_v4_timeout, PinViolation)
    m=baseline()
    for c in m["load_cases"]:c["opensees"]["equilibrium_recovery"]=True
    before=copy.deepcopy(m)
    manifest=dict(mode="calib",generation=GENERATIONS["calib"],attempt_cap=60,**timeout_policy("calib"))
    assert generation("calib").parts[-2:]==("V4","v4_20261129")
    assert v4_rung_seconds(manifest)==90 and "timeout_seconds" not in manifest
    apply_v4_timeout(m,manifest)
    for c in m["load_cases"]:assert c["opensees"].pop("recovery_rung_timeout_seconds")==90
    assert m==before
    for wrong in ({"timeout_seconds":1800},{"rung_timeout_seconds":91},{"on_rung_timeout":"retry"}):
        with pytest.raises(PinViolation):v4_rung_seconds({**manifest,**wrong})


def test_timeout_resume_without_owner_or_attempt_deadline_never_relaunches(tmp_path,monkeypatch):
    from validation.peerV3 import pipeline_runner as runner
    from validation.peerV3.pipeline_common import write,read
    q=dict(mode="calib",id=1,attempt=2,phase="single",settings={"steel":"Steel02"})
    write(tmp_path/"request.json",q)
    write(tmp_path/"worker.json",dict(pid=234,created=123))
    write(tmp_path/"Cyclic_results.json",dict(status="TIMEOUT",info=dict(analysis_outcome="timeout",
         recovery_rung=2,failed_steps=[{"reason":"reached 90 seconds"}])))
    owner_alive=iter([True,True,False])
    monkeypatch.setattr(runner,"alive",lambda *args:next(owner_alive))
    monkeypatch.setattr(runner.time,"sleep",lambda _:None)
    monkeypatch.setattr(runner.subprocess,"Popen",lambda *a,**kw:pytest.fail("Attempt replayed"))
    r=runner.attempt(q,tmp_path)
    assert r["status"]=="timeout" and r["rung"]==2 and r["coverage"]==0
    assert r["force_error"] is r["energy_error"] is None
    assert runner.attempt(q,tmp_path)==r==read(tmp_path/"outcome.json")
    assert select([r])==(None,"no scored attempt")


def test_v4_new_worker_has_no_whole_attempt_deadline(tmp_path,monkeypatch):
    from validation.peerV3 import pipeline_runner as runner
    from validation.peerV3.pipeline_common import digest,read,write
    q=dict(mode="calib",id=1,attempt=1,phase="baseline",settings={})
    class FakeWorker:
        pid=341
        def create_time(self):return 1.
        def wait(self,timeout):
            assert timeout is None
            r=runner.fallback(q,"timeout","reached 90 seconds")
            write(tmp_path/"outcome.json",{**r,"request_sha256":digest(tmp_path/"request.json")})
            return 0
    monkeypatch.setattr(runner.subprocess,"Popen",lambda *a,**kw:FakeWorker())
    monkeypatch.setattr(runner.psutil,"Process",lambda p:FakeWorker())
    assert runner.attempt(q,tmp_path)["status"]=="timeout"
    assert "deadline" not in read(tmp_path/"worker.json")


def test_trial_records_timeout_and_never_scores(tmp_path,monkeypatch):
    from core.opensees_port import OS_OP
    from validation.peerV3 import pipeline_common as c, pipeline_trial as t, run_specimen
    root=tmp_path/"V4";folder=tmp_path/"scratch"/"trial";base=root/"baseline.mf"
    model=baseline("Double Cantilever")
    for case in model["load_cases"]:case["opensees"]["equilibrium_recovery"]=True
    model["peer_validation"]={}
    model["peer_v3"].update(specimen_id=1,actual_material_commands=[])
    model["peer_v3"]["mechanisms"]["integration"]={"receipts":[]}
    c.write(base,model)
    man=dict(mode="calib",generation=c.GENERATIONS["calib"],attempt_cap=60,**c.timeout_policy("calib"),
             specimens={"1":{"baseline":"baseline.mf","baseline_sha256":c.digest(base),"sources":{}}})
    c.write(root/"manifest.json",man);c.write(root/"pins.json",{"manifest.json":c.digest(root/"manifest.json")})
    req=folder/"request.json";c.write(req,dict(mode="calib",id=1,attempt=1,phase="baseline",settings={},
                                               baseline=str(base),baseline_sha256=c.digest(base)))
    monkeypatch.setattr(c,"generation",lambda _:root)
    monkeypatch.setattr(c,"check_current_code",lambda _:None)
    monkeypatch.setattr(t,"ROOT",tmp_path);monkeypatch.setattr(t,"require_runtime",lambda:None)
    monkeypatch.setattr(run_specimen,"fingerprint",lambda _:({}, {}, []))
    monkeypatch.setattr(t,"construct",lambda *a:[])
    monkeypatch.setattr(t,"require_positive_integration",lambda _:None)
    monkeypatch.setattr(t,"compare",lambda *a,**kw:pytest.fail("Timeout was scored"))
    def fake(model,path,name):
        assert all(case["opensees"]["recovery_rung_timeout_seconds"]==90 for case in model["load_cases"])
        c.write(path,{"status":"TIMEOUT","info":{"recovery_rung":0,"analysis_outcome":"timeout",
                                                  "failed_steps":[{"reason":"reached 90 seconds"}]}})
        return False
    monkeypatch.setattr(OS_OP,"run_opensees_nonlinear_static",fake)
    outcome=t.run(req)
    assert outcome["status"]=="timeout" and outcome["rung"]==0
    assert outcome["force_error"] is outcome["energy_error"] is None and not (folder/"metrics.json").exists()
    assert c.read(folder/"outcome.json")==outcome
