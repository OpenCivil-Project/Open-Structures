import json
from app import solver_worker

def test_standalone_failure_and_internal_verified_preload_are_independent(monkeypatch,tmp_path):
    def run(_model,path,name,progress_callback):
        ok=name=="Cyclic"
        data={"status":"SUCCESS" if ok else "INVALID","info":{"analysis_outcome":"complete" if ok else "invalid_equilibrium",
              "failed_steps":[] if ok else [{"case":"AXIAL","component":"Fz","reason":"unbalanced"}],
              "verified_cases":[{"case":"AXIAL","role":"internal preload","status":"balanced","checked_increments":10}] if ok else []}}
        path.write_text(json.dumps(data));return ok
    monkeypatch.setattr(solver_worker,"run_nonlinear_analysis",run)
    path=tmp_path/"out.json"
    first=solver_worker._opensees_static("model",path,"AXIAL",None)
    second=solver_worker._opensees_static("model",path,"Cyclic",None)
    assert first[:2]==(False,"invalid_equilibrium") and "AXIAL" in first[2]
    assert second[:2]==(True,"complete") and "Internal preload verified: AXIAL" in second[2]


def test_batch_signal_preserves_partial_success_and_distinguishes_total_failure(monkeypatch, tmp_path):
    from pathlib import Path
    from core.model import LoadCase, StructuralModel
    from app.solver_worker import SolverWorker

    model = StructuralModel("Batch")
    model.analysis_engine = "opensees"
    axial = LoadCase("AXIAL", "Nonlinear Static")
    cyclic = LoadCase("Cyclic", "Nonlinear Static")
    cyclic.continue_from_case = "AXIAL"
    model.load_cases = {case.name: case for case in (axial, cyclic)}
    filename = tmp_path / "batch.mf"
    model.save_to_file(str(filename))

    def run_batch(completes):
        def solve(_model, path, name, progress_callback):
            complete = name in completes
            verified = [{"case": "AXIAL", "role": "internal preload",
                         "status": "balanced", "checked_increments": 10}] if complete else []
            backend = {"status": "SUCCESS" if complete else "INVALID", "info": {
                "analysis_outcome": "complete" if complete else "invalid_equilibrium",
                "failed_steps": [] if complete else [{"case": name, "component": "Fz", "reason": "unbalanced"}],
                "verified_cases": verified}}
            Path(path).write_text(json.dumps(backend), encoding="utf8")
            return complete
        monkeypatch.setattr(solver_worker, "run_nonlinear_analysis", solve)
        worker = SolverWorker(str(filename), str(tmp_path / "summary.json"), "Batch Run")
        finished = []
        worker.signal_finished.connect(lambda ok, msg: finished.append((ok, msg)))
        worker.run()
        assert len(finished) == 1
        return finished[0], worker.batch_case_failures

    (ok, message), failures = run_batch({"Cyclic"})
    assert ok and message.startswith("Partial success: Cyclic") and "Failed: AXIAL" in message
    assert [item["case"] for item in failures] == ["AXIAL"]
    assert failures[0]["completed_cases"] == ["Cyclic"]
    assert failures[0]["batch_outcome"] == "partial success"
    assert "Internal preload verified: AXIAL" in failures[0]["verified_siblings"][0]

    (ok, message), failures = run_batch(set())
    assert not ok and message.startswith("All requested cases failed:") and "AXIAL" in message and "Cyclic" in message
    assert {item["case"] for item in failures} == {"AXIAL", "Cyclic"}
    assert all(item["batch_outcome"] == "failed" and not item["completed_cases"] for item in failures)
