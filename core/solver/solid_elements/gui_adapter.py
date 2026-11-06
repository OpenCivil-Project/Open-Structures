"""Native solid dispatch for the ordinary desktop analysis worker.

Only nonempty native Tet10 models enter this adapter. Frame analysis and its
result cleanup retain their existing path. Solid results use their own schema,
not a fabricated six-DOF frame result with empty member forces.
"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json
import os
import tempfile

import numpy as np

from .materials import LinearElastic3D, UniaxialElastic
from .solid_data_manager import SolidDataManager
from .solid_main_engine import run_solid_analysis
from .solid_result_io import save_result


SOLID_SCHEMA = {"name": "opencivil.solid_result", "version": 1}
STATIC_CASE_TYPES = ("Linear Static", "Nonlinear Static")


def read_native_solid_model(path):
    """Return raw native data, or None for the existing frame workflow."""
    with open(path, "r", encoding="utf-8-sig") as stream:
        raw = json.load(stream)
    return raw if isinstance(raw, dict) and raw.get("solid_elements") else None


def _cases(raw):
    cases = raw.get("load_cases", [])
    if isinstance(cases, dict):
        return [dict(case, name=name) for name, case in cases.items()]
    if not isinstance(cases, list):
        raise ValueError("Native solid load_cases must be a list or mapping")
    return cases


def _case_info(name, case_type):
    return {"case_name": name, "case": name, "engine": "native-solid",
            "domain": "solid", "type": {"Nonlinear Static": "Nonlinear Solid",
                                           "Linear Static": "Linear Solid"}.get(case_type, "Unsupported Solid Case"),
            "requested_case_type": case_type}


def _write_output(path, dm, result, info, success, error=None, metadata=None):
    """Publish the result and desktop status together in one atomic replace."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".solid.tmp",
                                    dir=destination.parent)
    os.close(handle)
    try:
        save_result(name, dm, result, metadata=metadata)
        with open(name, "r", encoding="utf-8") as stream:
            payload = json.load(stream)
        payload["status"] = "SUCCESS" if success else "FAILED"
        payload["info"] = info
        if info["requested_case_type"] == "Linear Static":
            payload["analysis"]["nonlinearity"] = "none"
        if error is not None:
            payload["error"] = {"message": str(error)}
        with open(name, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, destination)
    finally:
        if os.path.exists(name):
            os.remove(name)


def _failed_output(path, name, case_type, error, dm=None, result=None):
    if dm is None:
        dm = SimpleNamespace(nodes=[], elements=[], total_dofs=0)
    if result is None:
        result = {"converged": False, "load_factor": 0., "element_results": [],
                  "displacements": None, "reactions": None, "steps": []}
    _write_output(path, dm, result, _case_info(name, case_type), False, error=error)


def _notify(callback, message, percent):
    if callback is not None:
        callback(str(message), int(percent))


def _run_case(input_path, output_path, raw, case_name, requested_type, callback):
    case = next((c for c in _cases(raw) if c.get("name") == case_name), None)
    if case is None:
        raise ValueError(f"Native solid load case {case_name!r} does not exist")
    case_type = case.get("type", case.get("case_type", "Linear Static"))
    if case_type not in STATIC_CASE_TYPES:
        raise ValueError(f"Native Tet10 analysis does not support {case_type!r}; choose a solid static case")
    if requested_type not in (case_type, "Batch Run"):
        raise ValueError(f"Selected case {case_name!r} is {case_type}, not {requested_type}")
    if any(raw.get(key) for key in ("elements", "areas", "area_elements", "slabs",
                                    "cables", "links", "tendons")):
        raise ValueError("Coupled frame/shell and native solid models are not implemented; this route analyzes native Tet10 solids only")
    if case.get("continue_from_case") or case.get("nl_params", {}).get("continue_from_case"):
        raise ValueError("Native solid case chaining is not implemented; each solid case starts from the virgin state")
    geometry = case.get("geom_nonlin", "None")
    if geometry not in (None, "None", "none", "", False):
        raise ValueError("Native solids currently support small-strain material nonlinearity only")
    _notify(callback, f"Native Tet10: initializing {case_name!r} ({case_type})", 5)
    dm = SolidDataManager(input_path)
    # Case collections saved by the desktop can be mappings. Normalize only
    # this independent solid data manager; the user file is never rewritten.
    dm.raw["load_cases"] = deepcopy(_cases(raw))
    dm.process_all(case_name=case_name)
    if not dm.elements:
        raise ValueError("Native solid analysis requires a nonempty Tet10 mesh")
    config = deepcopy(raw.get("solid_analysis", {}))
    case_config = case.get("solid_analysis", {})
    if not isinstance(config, dict) or not isinstance(case_config, dict):
        raise ValueError("solid_analysis configuration must be a mapping")
    config.update(deepcopy(case_config))
    reinforcement = deepcopy(raw.get("solid_reinforcement", []))
    nonlinear = case_type == "Nonlinear Static"
    if not nonlinear:
        # Independent initial-elastic solid analysis still uses the common
        # solid equilibrium/BC machinery, which correctly applies native
        # prescribed deformation and embedded steel. No frame kernel is used.
        for element in dm.elements:
            mat = element["material"]
            element["material"] = LinearElastic3D(mat["E"], mat["nu"])
        for definition in reinforcement:
            data = definition["material"]
            E = data.E if hasattr(data, "integrate_scalar") else data["E"]
            definition["material"] = UniaxialElastic(E)
        config["load_factors"] = [1.]
    dm.raw["solid_analysis"] = config
    _notify(callback, f"Native Tet10: {len(dm.elements)} elements, {dm.total_dofs} translation DOFs", 10)
    success, returned_dm, records, displacement = run_solid_analysis(
        input_path, case_name=case_name, existing_dm=dm, nonlinear=True,
        reinforcement=reinforcement, progress_callback=callback)
    dm = returned_dm or dm
    result = getattr(dm, "solid_result", None)
    if not success or result is None or not result.converged:
        message = getattr(dm, "solid_error", None) or "Native solid equilibrium did not converge"
        _failed_output(output_path, case_name, case_type, message, dm=dm, result=result)
        return False, message
    if not np.all(np.isfinite(displacement)) or not np.all(np.isfinite(result.reactions)):
        raise ValueError("Native solid solver returned nonfinite displacement or reaction")
    solver = dm.solid_solver
    _write_output(output_path, dm, result, _case_info(case_name, case_type), True,
                  metadata={"quadrature": config.get("quadrature", "four"),
                            "failed_attempts": solver.failed_attempts,
                            "concrete_formulation": "spectral_strain_energy_split",
                            "requested_case_type": case_type})
    _notify(callback, f"Native Tet10: {case_name!r} converged; max displacement {np.max(np.abs(displacement)):.6g} m", 100)
    return True, f"Native solid analysis {case_name!r} completed successfully."


def run_native_solid_worker(worker, raw):
    """Run one selected native case or a native static batch; return ok/message."""
    worker.analysis_domain = "solid"
    worker.result_schema = SOLID_SCHEMA.copy()
    worker.result_paths = []
    callback = worker.signal_progress.emit
    if worker.case_type != "Batch Run":
        try:
            outcome = _run_case(worker.input_path, worker.output_path, raw,
                                worker.case_name, worker.case_type, callback)
        except Exception as error:
            _failed_output(worker.output_path, worker.case_name, worker.case_type, error)
            outcome = False, str(error)
        worker.result_paths.append(worker.output_path)
        return outcome
    cases = _cases(raw)
    if not cases:
        return False, "Native solid model has no load cases"
    base = Path(worker.input_path).with_suffix("")
    for i, case in enumerate(cases):
        name = case.get("name", "")
        case_type = case.get("type", case.get("case_type", "Linear Static"))
        output = str(base) + f"_{name}_results.json"
        def case_progress(message, percent, index=i):
            callback(message, int((index + percent / 100.) * 100. / len(cases)))
        try:
            ok, message = _run_case(worker.input_path, output, raw, name, "Batch Run", case_progress)
        except Exception as error:
            ok, message = False, str(error)
            _failed_output(output, name, case_type, error)
        worker.result_paths.append(output)
        if not ok:
            worker.batch_case_failures.append({"case": name, "message": message})
    if raw.get("load_combos"):
        worker.batch_case_failures.append({"case": "Load combinations",
                                          "message": "Native nonlinear solid load-combination superposition is not implemented"})
    if worker.batch_case_failures:
        return False, f"Native solid batch: {len(worker.batch_case_failures)} case(s) failed or unsupported."
    return True, f"Native solid batch completed {len(cases)} static case(s)."
