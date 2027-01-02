"""One isolated peerV3 trial using the app's ordinary OpenSees result writer."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
import traceback

sys.dont_write_bytecode = True
CAMPAIGN = Path(__file__).resolve().parent
REPOSITORY = CAMPAIGN.parents[1]
sys.path.insert(0, str(REPOSITORY))
sys.path.insert(0, str(REPOSITORY / "core" / "solver" / "linear_static"))
sys.path.insert(0, str(CAMPAIGN))
from metrics import campaign_metadata, compare, reference_si
from validation.peerV3.runtime import require_runtime


def output_paths(model_path):
    path = Path(model_path)
    return {"results": path.with_name(path.stem + "_Cyclic_results.json"),
            "history": path.with_name(path.stem + "_Cyclic_history.csv"),
            "log": path.with_name(path.stem + "_solver.log"),
            "metrics": path.with_name(path.stem + "_metrics.json")}


def run(model_path):
    require_runtime()
    path = Path(model_path).resolve()
    if not path.is_relative_to(CAMPAIGN) or path.suffix.lower() != ".mf":
        raise ValueError("Only peerV3 .mf models may be analyzed by this worker")
    outputs = output_paths(path)
    for output in outputs.values():
        if output.exists():
            raise FileExistsError("Existing trial output preserved: " + str(output))
    started = time.monotonic()
    metric = {"model": path.name, "complete": False, "accepted": False,
              "coverage": 0.0, "curve_error": None, "energy_error": None,
              "energy_scorable": False, "analysis_attempted": False,
              "results_file": outputs["results"].name, "history_file": outputs["history"].name,
              "solver_log": outputs["log"].name}
    with outputs["log"].open("x", encoding="utf-8", buffering=1) as log:
        stdout_fd, stderr_fd = os.dup(1), os.dup(2)
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if path.is_relative_to(CAMPAIGN/"generations"):
                from validation.peerV3.validation_generation import verify_worker
                verify_worker(path,data)
            exp_u, exp_force = reference_si(data)
            case = next(c for c in data["load_cases"] if c["name"] == "Cyclic")
            settings = case.get("nl_params") or {}
            if settings.get("results_saved") != "Multiple States" or not 2 <= int(settings.get("max_saved_states", 0)) <= 50:
                raise ValueError("Pilot must save Multiple States with a declared cap from 2 to 50")
            if str(settings.get("disp_control_dof", "U1")).upper() != "U1":
                raise ValueError("This pilot requires the audited FH/U1 force convention")
            initial = tuple(campaign_metadata(data).get("initial_lateral_state", [0.0, 0.0]))
            if len(initial) != 2:
                raise ValueError("Initial lateral state must contain displacement m and FH N")
            # The ordinary runner records every accepted control-node/base step;
            # the saved-state cap limits viewer snapshots only, never scoring.
            from core.opensees_port.OS_OP import run_opensees_nonlinear_static
            metric["analysis_attempted"] = True
            run_opensees_nonlinear_static(data, str(outputs["results"]), "Cyclic",
                                         progress_callback=lambda message, percent: log.write(str(message) + "\n"))
            result = json.loads(outputs["results"].read_text(encoding="utf-8"))
            info = result.get("info") or {}
            history = info.get("opensees_history") or {}
            metric.update(accepted_steps=info.get("steps_accepted"),
                          relaxed_steps=len(info.get("relaxed_steps") or []),
                          warnings=info.get("warnings") or [],
                          failed_steps=info.get("failed_steps") or [],
                          validity=info.get("opensees_fiber_validity"),
                          viewer_states=len(result.get("saved_states") or []),
                          history_points=len(history.get("u_m") or []))
            metric["equilibrium"]=info.get("opensees_equilibrium") or {}
            metric["analysis_outcome"]=info.get("analysis_outcome","unsupported_equilibrium")
            metric["engine_warnings"]=info.get("engine_warnings",[])
            if metric["analysis_outcome"]!="complete" or metric["equilibrium"].get("status")!="balanced":
                raise ValueError("Unscored static analysis: "+metric["analysis_outcome"])
            from validation.peerV3.mechanism_policy import require_positive_integration
            try:
                require_positive_integration(info.get("opensees_integration"))
            except ValueError:
                metric["analysis_outcome"] = "invalid_integration"
                raise
            if path.is_relative_to(CAMPAIGN/"generations"):
                recipe=data["peer_v3"]
                prepared=[{k:v for k,v in entry.items() if k!="native_section"}
                          for entry in recipe["mechanisms"]["integration"]["receipts"]]
                if (prepared != info.get("opensees_integration")
                        or recipe["actual_material_commands"] != info.get("opensees_material_commands")
                        or recipe["mechanisms"]["bond"]["emitted_interfaces"] != info.get("opensees_bond_interfaces")):
                    metric["analysis_outcome"]="recipe_mismatch"
                    raise ValueError("Emitted commands, physical stations or interfaces differ from the frozen model")
            if history.get("control_dof") != 1:
                raise ValueError("Solver control DOF differs from the audited U1 force convention")
            metric.update(compare(exp_u, exp_force, history.get("u_m") or [], history.get("V_N") or [],
                                  failed_steps=info.get("failed_steps"), initial=initial,equilibrium=metric["equilibrium"]))
            # Conversion/monitor warnings require review; retain full scored
            # evidence and diagnostics, but never label that trial accepted.
            metric["review_required"] = bool(metric["warnings"])
            if metric["review_required"]:
                metric["accepted"] = False
                metric["review_reason"] = "App conversion/monitor warnings require review"
        except Exception as exc:
            metric["reason"] = type(exc).__name__ + ": " + str(exc)
            traceback.print_exc(file=log)
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(stdout_fd, 1)
            os.dup2(stderr_fd, 2)
            os.close(stdout_fd)
            os.close(stderr_fd)
    metric["elapsed_seconds"] = time.monotonic() - started
    with outputs["metrics"].open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(metric, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps(metric, allow_nan=False), flush=True)
    return metric


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    arguments = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    run(arguments.model)
