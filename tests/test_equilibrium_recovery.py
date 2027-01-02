import copy
import json
from pathlib import Path
import tempfile
from core.opensees_port.os_equilibrium import POLICY
from core.opensees_port.os_recovery import checked_recovery, settings_for_rung

def model():
    return {"load_cases":[{"name":"gravity","opensees":{"algorithm":"Newton","tolerance":1e-8}},
            {"name":"cycle","nl_params":{"load_application":"Displacement Control","disp_control_dof":"U1"},
             "opensees":{"step_size":.00012,"tolerance":1e-8,"relax_on_fail":True}}]}

def test_declared_rungs_start_from_unchanged_input_and_stop_at_first_balanced_completion(monkeypatch):
    m=model(); prior=copy.deepcopy(m); seen=[]
    def solve(trial,path,name,cb,*,seconds):
        settings=trial["load_cases"][-1]["opensees"]; seen.append(settings)
        assert all(c["opensees"]["relax_on_fail"] is False for c in trial["load_cases"])
        ok=len(seen)==3
        info={"analysis_outcome":"complete" if ok else "invalid_equilibrium","failed_steps":[] if ok else [{}],
              "opensees_equilibrium":{"status":"balanced" if ok else "invalid_equilibrium","checked_increments":10,"policy":POLICY}}
        Path(path).write_text(json.dumps({"status":"SUCCESS" if ok else "INVALID","info":info}))
        return ok
    with tempfile.TemporaryDirectory() as temp:
        path=Path(temp)/"analysis_results.json"
        monkeypatch.setattr("core.opensees_port.os_recovery.timed_solve",solve)
        assert checked_recovery(m,path,"cycle",None)
        assert json.loads(path.read_bytes())["info"]["recovery_rung"]==2
    assert m==prior
    assert [(s["algorithm"],s["test_type"],s["tolerance"]) for s in seen]==[
        ("Newton","NormDispIncr",1e-8),("Newton","NormUnbalance",1.),("ModifiedNewton","NormUnbalance",1.)]
    assert settings_for_rung(m,"cycle",3)["load_cases"][-1]["opensees"]["algorithm"]=="KrylovNewton"
    assert settings_for_rung(m,"cycle",4)["load_cases"][-1]["opensees"]["step_size"]==.00006


def test_limit_resets_after_numerical_failure_but_timeout_is_terminal(tmp_path,monkeypatch):
    from core.opensees_port.os_rung_worker import RungTimeout
    from core.opensees_port.OS_OP import run_opensees_nonlinear_static
    m=model();m["load_cases"][-1]["opensees"].update(equilibrium_recovery=True,recovery_rung_timeout_seconds=17)
    seen=[]
    def fake(data,output,name,callback,*,seconds):
        seen.append((data["load_cases"][-1]["opensees"]["test_type"],seconds))
        if len(seen)==2:raise RungTimeout(seconds)
        assert len(seen)==1
        Path(output).write_text(json.dumps({"status":"INCOMPLETE","info":{"analysis_outcome":"incomplete"}}))
        return False
    monkeypatch.setattr("core.opensees_port.os_recovery.timed_solve",fake)
    path=tmp_path/"results.json"
    assert run_opensees_nonlinear_static(m,str(path),"cycle") is False
    out=json.loads(path.read_bytes());info=out["info"]
    assert seen==[("NormDispIncr",17),("NormUnbalance",17)]
    assert out["status"]=="TIMEOUT" and info["analysis_outcome"]=="timeout" and info["recovery_rung"]==1
    assert [a["analysis_outcome"] for a in info["recovery_attempts"]]==["incomplete","timeout"]
    assert "opensees_history" not in info


def test_hard_limit_kills_blocked_worker_and_child(tmp_path):
    import os, sys
    import psutil
    import pytest
    from core.opensees_port.os_rung_worker import run_command, RungTimeout
    script=tmp_path/"sleeper.py"
    script.write_text("import os,subprocess,sys,time\nfrom pathlib import Path\n"
                      "sub=subprocess.Popen([sys.executable,'-I','-B','-c','import time;time.sleep(120)'])\n"
                      "Path(sys.argv[1]).write_text(str(os.getpid())+' '+str(sub.pid))\ntime.sleep(120)\n")
    pids=tmp_path/"pids.txt"
    # Use the venv redirector on Windows when available: the job must contain its interpreter too.
    exe=Path(__file__).resolve().parents[1]/"venv"/"Scripts"/"python.exe" if os.name=="nt" else Path(sys.executable)
    if not exe.is_file():exe=Path(sys.executable)
    with pytest.raises(RungTimeout):
        run_command([str(exe),"-I","-B",str(script),str(pids)],3)
    ids=[int(pid) for pid in pids.read_text().split()]
    remaining=[]
    for pid in ids:
        try:remaining.append(psutil.Process(pid))
        except psutil.NoSuchProcess:pass
    _,alive=psutil.wait_procs(remaining,timeout=3)
    assert not alive


def test_timed_child_loads_same_imports_and_forwards_progress(tmp_path):
    # Shadow only the native solve in the child. Exercise the real launch, JSON and exit-code path.
    import sys
    from core.opensees_port.os_rung_worker import timed_solve
    pkg=tmp_path/"shadow"/"core"/"opensees_port"
    pkg.mkdir(parents=True)
    (pkg.parent/"__init__.py").write_text("from pkgutil import extend_path\n__path__=extend_path(__path__,__name__)")
    (pkg/"__init__.py").write_text("")
    (pkg/"OS_OP.py").write_text("from pathlib import Path\n"
        "def _run_static_attempt(model, output, name, progress):\n"
        "    progress('mock progress',32)\n    Path(output).write_text(name)\n    return model['ok']\n")
    progress=[];out=tmp_path/"output.txt"
    from unittest.mock import patch
    with patch.object(sys,"path",[str(pkg.parents[1]),*sys.path]):
        assert timed_solve({"ok":False},str(out),"Mock",lambda *x:progress.append(x),seconds=10) is False
    assert progress==[("mock progress",32)] and out.read_text()=="Mock"


def test_case_without_ladder_keeps_ordinary_solver(monkeypatch,tmp_path):
    from core.opensees_port import OS_OP
    m=model();out=str(tmp_path/"ignored.json");calls=[]
    def ordinary(*args):
        calls.append(args)
        return True
    monkeypatch.setattr(OS_OP,"_run_static_attempt",ordinary)
    assert OS_OP.run_opensees_nonlinear_static(m,out,"cycle")
    assert calls==[(m,out,"cycle",None)]


def test_packaged_desktop_dispatches_timeout_worker_before_ui(monkeypatch,tmp_path):
    import sys,runpy
    import pytest
    from core.opensees_port import os_rung_worker as worker
    request=tmp_path/"request.json"
    monkeypatch.setattr(sys,"frozen",True,raising=False)
    argv=worker._command(request)
    assert argv==[sys.executable,"--run-opensees-rung",str(request)]
    monkeypatch.setattr(sys,"argv",argv)
    seen=[]
    monkeypatch.setattr(worker,"worker_main",lambda p:seen.append(p) or 2)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(Path(__file__).resolve().parents[1]/"app"/"main.py"),run_name="__main__")
    assert result.value.code==2 and seen==[str(request)]
