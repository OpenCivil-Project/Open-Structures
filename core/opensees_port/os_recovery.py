"""Fixed numerical retries for nonlinear static cases; no changes to physical inputs."""
import json
import os
from pathlib import Path
import tempfile

from core.compact_json import write_json
from core.opensees_port.os_equilibrium import POLICY
from core.opensees_port.os_rung_worker import RungTimeout, rung_seconds, timed_solve, watchdog_settings

ALGORITHMS = ("Newton", "Newton", "ModifiedNewton", "KrylovNewton", "Newton")
RETRYABLE = {"incomplete", "invalid_equilibrium"}


def settings_for_rung(data, name, rung):
    if not 0 <= rung < len(ALGORITHMS):
        raise ValueError("Unknown equilibrium recovery rung")
    cases = []
    for original in data["load_cases"]:
        block = dict(original.get("opensees") or {})
        block.update(equilibrium_recovery=False, relax_on_fail=False, safety_check=True)
        if original["name"] == name:
            block.update(algorithm=ALGORITHMS[rung], test_type="NormUnbalance" if rung else "NormDispIncr")
            if rung:
                block["tolerance"] = POLICY["absolute_force_N"]
            if rung == 4:
                block["step_size"] = min(float(block.get("step_size", .001)), .00006)
        cases.append({**original, "opensees": block})
    return {**data, "load_cases": cases}


def checked_recovery(data, output, name, callback):
    path = Path(output)
    case = next(c for c in data["load_cases"] if c["name"] == name)
    block = case.get("opensees") or {}
    seconds = rung_seconds(block)
    marching, stall, wall = watchdog_settings(block)
    control = case.get("nl_params") or {}
    translation = (control.get("load_application", case.get("load_application")) == "Displacement Control"
                   and str(control.get("disp_control_dof", "U1")).upper() in ("U1", "U2", "U3"))
    attempts = []
    with tempfile.TemporaryDirectory(prefix="static-recovery-", dir=path.parent) as folder:
        for rung in range(5 if translation else 4):
            trial = Path(folder) / str(rung) / path.name
            trial.parent.mkdir()
            model = settings_for_rung(data, name, rung)
            settings = next(c["opensees"] for c in model["load_cases"] if c["name"] == name)
            if callback:
                callback(f"Equilibrium recovery rung {rung}: {settings['algorithm']} / {settings['test_type']}", 0)
            # The ordinary static runner rebuilds the domain and replays the whole preload.
            try:
                ok = timed_solve(model, str(trial), name, callback, seconds=seconds)
            except RungTimeout as exc:
                ok = False
                if callback:
                    callback(f"{name}, rung {rung}: {exc}", 100)
                result = {"status": "TIMEOUT", "info": {"case_name": name, "engine": "opensees",
                          "type": "Nonlinear Static", "analysis_outcome": "timeout",
                          "failed_steps": [{"case": name, "rung": rung, "reason": str(exc)}],
                          "warnings": [str(exc)], "recovery_timeout_kind": exc.kind}}
            else:
                result = json.loads(trial.read_bytes())
            info = result["info"]
            eq = info.get("opensees_equilibrium") or {}
            outcome = info["analysis_outcome"]
            complete = (ok and result["status"] == "SUCCESS" and outcome == "complete"
                        and eq.get("status") == "balanced" and eq.get("checked_increments", 0) > 0
                        and eq.get("policy") == POLICY and not info.get("failed_steps") and not info.get("relaxed_steps"))
            if outcome == "complete" and not complete:
                outcome = "invalid_equilibrium"
            attempts.append(dict(rung=rung, algorithm=settings["algorithm"], test_type=settings["test_type"],
                                 tolerance=settings.get("tolerance", 1e-6), max_increment_m=settings.get("step_size", .001),
                                 analysis_outcome=outcome, equilibrium=eq, failed_steps=info.get("failed_steps", [])))
            if complete or outcome not in RETRYABLE:
                break
        info.update(recovery_rung=rung, recovery_attempts=attempts, analysis_outcome=outcome,
                    recovery_rung_timeout_seconds=seconds, recovery_marching_watchdog=marching,
                    recovery_stall_timeout_seconds=stall, recovery_max_wall_seconds=wall)
        if not complete and outcome != "timeout":
            result["status"] = "INCOMPLETE" if outcome == "incomplete" else "INVALID"
        for field in ("engine_log", "history_csv"):
            if info.get(field):
                saved = Path(info[field])
                if saved.is_file() and saved.resolve().parent == trial.parent.resolve():
                    destination = path.parent / saved.name
                    os.replace(saved, destination)
                    info[field] = str(destination)
        with trial.open("w", encoding="utf8") as fh:
            write_json(result, fh, n_items=1000000)
        os.replace(trial, path)
    return bool(complete)
