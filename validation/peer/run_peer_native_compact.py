"""Bounded, add-only runner for OpenCivil's existing native cyclic fiber route.

The nonlinear engine and all mechanics are unchanged. In this child process,
matrix export is an in-memory round trip and ResultWriter captures only the
control displacement and support reaction. Persisted outputs are curve/metrics.
"""
from __future__ import annotations
import argparse
import builtins
import contextlib
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
for directory in (REPOSITORY, REPOSITORY / "core", REPOSITORY / "core" / "solver" / "linear_static", PEER):
    sys.path.insert(0, str(directory))


def paths_for(model_path):
    path = Path(model_path).resolve()
    if not path.is_relative_to(PEER) or path.parent.name != "trials" or path.parent.parent.name != "model":
        raise ValueError("Only validation/peer specimen model/trials files may run")
    return path, path.with_name(path.stem + "_compact_metrics.json"), path.with_name(path.stem + "_curve.csv")


def new_outputs(model_path):
    path, metrics_path, curve_path = paths_for(model_path)
    if metrics_path.exists() or curve_path.exists():
        raise FileExistsError("Existing trial outputs are protected")
    return path, metrics_path, curve_path


def write_metrics(path, metrics):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(metrics, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


class _MemoryWrite(io.StringIO):
    def __init__(self, registry, key):
        super().__init__()
        self.registry, self.key = registry, key

    def close(self):
        if not self.closed:
            self.registry[self.key] = self.getvalue()
        super().close()


@contextlib.contextmanager
def memory_native_exports(allowed_paths):
    """Intercept expected native export I/O only; reject other process writes."""
    allowed = {str(Path(path).resolve()) for path in allowed_paths}
    contents = {}
    original_open, original_io_open = builtins.open, io.open

    def guarded_open(path, mode="r", *args, **kwargs):
        if isinstance(path, (str, bytes, os.PathLike)):
            key = str(Path(os.fsdecode(path)).resolve())
            if key in allowed:
                if "b" in mode:
                    raise ValueError("Native export unexpectedly requested binary I/O")
                if mode.startswith(("w", "x")) and "+" not in mode:
                    return _MemoryWrite(contents, key)
                if mode.startswith("r") and "+" not in mode:
                    if key not in contents:
                        raise FileNotFoundError("Native matrix export was not produced")
                    return io.StringIO(contents[key])
                raise ValueError("Unexpected native export mode")
            if any(flag in mode for flag in ("w", "a", "x", "+")):
                raise PermissionError("Compact native worker refuses unexpected filesystem writes")
        return original_open(path, mode, *args, **kwargs)

    builtins.open = guarded_open
    io.open = guarded_open
    try:
        yield contents
    finally:
        builtins.open, io.open = original_open, original_io_open


def case_chain(data, target="Cyclic"):
    cases = {case["name"]: case for case in data.get("load_cases", [])}
    chain, current = [], target
    while current:
        if current in chain:
            raise ValueError("Circular case continuation")
        if current not in cases:
            raise ValueError("Required load case is missing: " + current)
        chain.insert(0, current)
        current = (cases[current].get("nl_params") or {}).get("continue_from_case")
    return cases, chain


def validated_model(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("info", {}).get("analysis_engine", "native") != "native":
        raise ValueError("Native worker requires an ordinary native-engine MF model")
    cases, chain = case_chain(data)
    material_by_name = {m["name"]: m for m in data.get("materials", [])}
    fibers = [fiber for prop in data.get("hinge_properties", []) for fiber in prop.get("fibers", [])]
    if not fibers or not data.get("frame_hinges"):
        raise ValueError("Native RC route requires populated assigned user fiber hinges")
    if any(str((material_by_name[f["material"]].get("nonlinear") or {}).get("hysteresis_type", "")).lower() != "takeda" for f in fibers):
        raise ValueError("All native cyclic fibers must explicitly use the existing Takeda law")
    for case in chain:
        item, nl = cases[case], cases[case].get("nl_params") or {}
        if item.get("geom_nonlin") != "P-Delta" or nl.get("hinge_snap", False):
            raise ValueError("Native cyclic fiber chain requires P-Delta and Hinge Snap=No")
    cyclic = cases["Cyclic"].get("nl_params") or {}
    if cyclic.get("load_application") != "Displacement Control" or not cyclic.get("disp_history"):
        raise ValueError("Native campaign requires the complete explicit cyclic displacement history")
    if cyclic.get("results_saved") != "Multiple States" or int(cyclic.get("max_saved_states", 100) or 0) > 0:
        raise ValueError("Compact comparison requires all chronological converged states")
    return data, cases, chain


def run_worker(model_path):
    path, metrics_path, curve_path = new_outputs(model_path)
    started = time.monotonic()
    metrics = {"model": path.name, "complete": False, "engine_route": "native_custom_finite_fiber_hinge",
               "output_mode": "curve_and_metrics_only", "model_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    messages, case_info, history = [], {}, {}
    stdout_fd, stderr_fd = os.dup(1), os.dup(2)
    sys.stdout.flush(); sys.stderr.flush()
    with open(os.devnull, "w") as discarded_output:
        os.dup2(discarded_output.fileno(), 1); os.dup2(discarded_output.fileno(), 2)
        try:
            # These flags only produce optional debug files. No mechanics flag is changed.
            for name in ("MF_EIG", "MF_DUMP", "MF_PROBE", "MF_PROBE_OUT"):
                os.environ.pop(name, None)
            if os.environ.get("MF_NO_HYSTERESIS", "0") not in ("", "0"):
                raise ValueError("MF_NO_HYSTERESIS would disable the required cyclic law")
            data, cases, chain = validated_model(path)
            import nonlinear_engine
            import result_writer
            from peer_metrics_v2 import compare
            control_node = str(cases["Cyclic"]["nl_params"]["disp_control_node_id"])
            dof_names = ("U1", "U2", "U3", "R1", "R2", "R3")
            dof = dof_names.index(str(cases["Cyclic"]["nl_params"]["disp_control_dof"]).upper())
            if dof != 0:
                raise ValueError("Present PEER native mapping compares the global X/U1 lateral observable")
            nodes = {str(n["id"]): n for n in data["nodes"]}
            restrained = [n for n in data["nodes"] if any(n.get("restraints", []))]
            if len(restrained) != 1:
                raise ValueError("Present PEER mapping requires a single support for referenced Feff moments")
            support = restrained[0]
            L = abs(nodes[control_node]["z"] - support["z"])
            if L <= 0:
                raise ValueError("Equivalent cantilever length is nonpositive")
            base_keys = ("Fx", "Fy", "Fz", "Mx", "My", "Mz")

            class CompactResultWriter:
                def __init__(self, output_path):
                    self.output_path = output_path

                def write_results(self, results_dict, info=None, assembled_mass=None, saved_states=None, hinge_states=None):
                    info = info or {}
                    name = info.get("case_name", "unknown")
                    case_info[name] = {key: info.get(key) for key in ("steps_accepted", "failed_steps", "stopped_at_fiber_failure", "stop_load_fraction", "n_cutbacks", "n_events")}
                    if name == "Cyclic":
                        u, bases, shear = [], [], []
                        for state in saved_states or []:
                            displacement = state.get("displacements", {}).get(control_node)
                            if displacement is None:
                                raise ValueError("Controlled node is missing from native saved state")
                            base = [float((state.get("base_reaction") or {}).get(key, 0)) for key in base_keys]
                            # Native aggregate moments are about the global origin.
                            x, y, z = support["x"], support["y"], support["z"]
                            base[3] -= y*base[2] - z*base[1]
                            base[4] -= z*base[0] - x*base[2]
                            base[5] -= x*base[1] - y*base[0]
                            u.append(float(displacement[dof])); bases.append(base); shear.append(-base[dof])
                        history.update(u_m=u, V_N=shear, base_reaction=bases)
                    return True

            planned = [str(path.with_name(path.stem + "_native_" + case + "_results.json")) for case in chain]
            matrix_paths = [name.replace("_results.json", "_matrices.json") for name in planned]
            if any(Path(name).exists() for name in planned + matrix_paths):
                raise FileExistsError("Existing native diagnostic paths are protected")
            old_writer = result_writer.ResultWriter
            result_writer.ResultWriter = CompactResultWriter
            case_states = {}

            def progress(message, percent):
                text = str(message)
                if any(word in text.lower() for word in ("failed", "stopped", "warning", "[!]")) and len(messages) < 20:
                    messages.append(text[:500])

            try:
                with memory_native_exports(planned + matrix_paths) as memory:
                    for case, output in zip(chain, planned):
                        predecessor = (cases[case].get("nl_params") or {}).get("continue_from_case")
                        nonlinear_engine.run_nonlinear_analysis(str(path), output, case, progress,
                            prior_case_state=case_states.get(predecessor), case_states_out=case_states)
                        if output in memory:
                            error = json.loads(memory[output])
                            raise ValueError("Native solver failure: " + json.dumps(error.get("error", error), ensure_ascii=False))
                        if case not in case_info:
                            raise ValueError("Native solver produced no successful output for " + case)
                        if case_info[case].get("failed_steps") or case_info[case].get("stopped_at_fiber_failure"):
                            raise ValueError("Native case did not finish its complete history: " + case)
                        if case not in case_states or not case_states[case].converged:
                            raise ValueError("Native continuation state is absent or unconverged: " + case)
            finally:
                result_writer.ResultWriter = old_writer
            observable = data["peer_validation"]["p_delta_source"]
            u, shear, bases = history.get("u_m", []), history.get("V_N", []), history.get("base_reaction", [])
            forces = [-base[4]/L for base in bases] if observable == "Feff provided" else shear
            curve = data["reference_curves"][0]
            compact_result = {"info": {"failed_steps": case_info["Cyclic"].get("failed_steps") or [], "warnings": [],
                "steps_accepted": case_info["Cyclic"].get("steps_accepted"), "relaxed_steps": [], "opensees_history": history}}
            metrics.update(compare([x*1e-3 for x in curve["raw_x"]], [f*1e3 for f in curve["raw_y"]], compact_result, observable, L))
            metrics["complete"] = True
            if not u or not all(math.isfinite(v) for row in zip(u,forces,shear) for v in row):
                raise ValueError("Native curve is empty or nonfinite")
            with curve_path.open("x", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["u_m", "comparison_force_N", "base_shear_N"])
                writer.writerows(zip(u,forces,shear))
        except Exception as exc:
            metrics["complete"] = False
            metrics["reason"] = type(exc).__name__ + ": " + str(exc)
        finally:
            sys.stdout.flush(); sys.stderr.flush()
            os.dup2(stdout_fd, 1); os.dup2(stderr_fd, 2)
            os.close(stdout_fd); os.close(stderr_fd)
    metrics["elapsed_seconds"] = time.monotonic() - started
    if case_info:
        metrics["native_cases"] = case_info
    if messages:
        metrics["solver_messages"] = messages
    write_metrics(metrics_path, metrics)
    return metrics


def run(model_path, timeout_seconds=600):
    path, metrics_path, curve_path = new_outputs(model_path)
    timeout = min(600.0, float(timeout_seconds))
    if timeout <= 0:
        raise ValueError("Remaining analysis budget must be positive")
    started = time.monotonic()
    command = [sys.executable, "-B", str(Path(__file__).resolve()), str(path), "--worker"]
    try:
        completed = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        reason = "Native child exited without compact metrics; return code " + str(completed.returncode)
    except subprocess.TimeoutExpired:
        reason = "Analysis timeout at " + str(timeout) + " seconds; child process killed"
    if metrics_path.exists():
        return json.loads(metrics_path.read_text(encoding="utf-8"))
    metrics = {"model": path.name, "complete": False, "engine_route": "native_custom_finite_fiber_hinge",
               "output_mode": "curve_and_metrics_only", "elapsed_seconds": time.monotonic()-started, "reason": reason,
               "model_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    write_metrics(metrics_path, metrics)
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    result = run_worker(args.model) if args.worker else run(args.model,args.timeout)
    print(json.dumps(result,ensure_ascii=False,allow_nan=False),flush=True)
