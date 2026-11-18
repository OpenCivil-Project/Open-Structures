"""Execute a validated staged case through the existing static backends."""
from __future__ import annotations

import copy
from dataclasses import asdict, is_dataclass
import json
import os
import tempfile

from core.staged_analysis import plan_staged_case


def _observe(callback, message, percent):
    """A progress observer cannot reject an already accepted numerical state."""
    try:
        callback(message, percent)
    except (StageCancelled, KeyboardInterrupt):
        raise
    except Exception:
        pass


class StageCancelled(Exception):
    pass


def _json_default(value):
    if hasattr(value, "tolist"):
        return value.tolist()
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, set):
        return sorted(value, key=str)
    raise TypeError(f"Cannot persist staged state {type(value).__name__}")


def _frozen(value):
    return json.loads(json.dumps(value, default=_json_default, allow_nan=False))


def _atomic_write(path, value):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix="oc_stage_result_", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, default=_json_default, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def _difference(current, previous):
    """Differences are result changes, not an independent equilibrium solution."""
    if isinstance(current, dict):
        previous = previous if isinstance(previous, dict) else {}
        return {key: _difference(value, previous.get(key)) for key, value in current.items()}
    if isinstance(current, list):
        previous = previous if isinstance(previous, list) else []
        return [_difference(value, previous[i] if i < len(previous) else None)
                for i, value in enumerate(current)]
    if isinstance(current, (float, int)) and not isinstance(current, bool):
        return current - (previous if isinstance(previous, (float, int)) else 0)
    return copy.deepcopy(current)


def _force_difference(current, previous):
    """Keep force-record coordinates/tags/properties while subtracting force values."""
    if not isinstance(current, dict):
        return _difference(current, previous)
    result = copy.deepcopy(current)
    previous = previous if isinstance(previous, dict) else {}
    for eid, record in result.items():
        old = previous.get(eid, {})
        if not isinstance(record, dict):
            result[eid] = _difference(record, old)
            continue
        if "end_forces" in record:
            record["end_forces"] = _difference(record["end_forces"], old.get("end_forces"))
        for index, segment in enumerate(record.get("segments", [])):
            old_segments = old.get("segments", [])
            old_segment = old_segments[index] if index < len(old_segments) else {}
            for field in ("end_forces", "local_forces"):
                if field in segment:
                    segment[field] = _difference(segment[field], old_segment.get(field))
    return result


def _shell_difference(current, previous):
    result = _difference(current, previous)
    # Recovery coordinates identify integration points; they are not a force or
    # displacement change and must remain usable by table/export consumers.
    for eid, points in current.items():
        for index, point in enumerate(points):
            if "xyz" in point:
                result[eid][index]["xyz"] = copy.deepcopy(point["xyz"])
    return result


def _elastic_shell_stresses(result, raw):
    """Elastic stress components from stored shell resultants and stage thickness.

    Bending is the signed face-stress amplitude 6 M / t²; the opposite face
    has its negative. Transverse shear is its through-thickness average.
    These are derived observations, not another element formulation.
    """
    sections = {section["name"]: section for section in raw.get("area_sections", [])}
    areas = {str(area["id"]): area for area in raw.get("area_elements", [])}
    stresses = {}
    for eid, points in result.get("shell_forces", {}).items():
        section = sections[areas[eid]["sec_name"]]
        tm = section.get("membrane_thickness", 0.) or section.get("bending_thickness", 0.)
        tb = section.get("bending_thickness", 0.) or tm
        records = []
        for point in points:
            record = {"xyz": copy.deepcopy(point.get("xyz", []))}
            for force, stress in (("F11", "membrane_11"), ("F22", "membrane_22"), ("F12", "membrane_12")):
                if force in point:
                    record[stress] = point[force] / tm
            for moment, stress in (("M11", "bending_face_amplitude_11"), ("M22", "bending_face_amplitude_22"), ("M12", "bending_face_amplitude_12")):
                if moment in point:
                    record[stress] = 6 * point[moment] / tb ** 2
            for force, stress in (("V13", "average_shear_13"), ("V23", "average_shear_23")):
                if force in point:
                    record[stress] = point[force] / tb
            records.append(record)
        stresses[eid] = records
    if stresses:
        result["shell_stresses"] = stresses


def mark_staged_cancelled(path, message="Analysis cancelled; accepted earlier stages are retained."):
    """Process cancellation cannot execute child cleanup; preserve its last checkpoint."""
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
        if data.get("info", {}).get("type") == "Staged Analysis" and data.get("status") == "RUNNING":
            data["status"] = "CANCELLED"
            data["error"] = {"message": message, "stage": data.get("next_stage", 1)}
            _atomic_write(path, data)
    except (OSError, ValueError):
        pass


def run_staged_analysis(input_json_path, output_json_path, target_case_name,
                        progress_callback=None, cancel_check=None):
    callback = progress_callback or (lambda message, percent: None)
    cancelled = cancel_check or (lambda: False)
    output = {"status": "RUNNING", "info": {"type": "Staged Analysis", "case_name": target_case_name},
              "stages": [], "displacements": {}, "reactions": {}, "base_reaction": {}}
    backend_instance = None
    index = 0
    try:
        with open(input_json_path, encoding="utf-8") as source:
            raw = json.load(source)
        case = next((case for case in raw.get("load_cases", []) if case["name"] == target_case_name), None)
        if case is None:
            raise ValueError(f"Staged case {target_case_name!r} does not exist")
        backend = raw.get("info", {}).get("analysis_engine", "native")
        output["info"]["engine"] = backend
        plan = plan_staged_case(raw, case, backend)
        output["stage_count"] = len(plan)
        output["next_stage"] = 1
        _atomic_write(output_json_path, output)
        if backend == "opensees":
            from core.opensees_port.os_staged import OpenSeesStagedBackend
            backend_instance = OpenSeesStagedBackend(raw)
            solve = backend_instance.solve_stage
        else:
            from core.solver.linear_static.staged_engine import solve_native_stage
            solve = solve_native_stage
        state, previous = None, {}
        for index, (stage, snapshot, transition) in enumerate(plan):
            def stage_progress(message, percent):
                if cancelled():
                    raise StageCancelled()
                callback(f"Stage {index + 1}/{len(plan)} · {stage['name']} · {message}",
                         min(99, int((index + max(0, min(100, percent)) / 100) * 100 / len(plan))))

            stage_progress("Restoring equilibrium", 0)
            results, next_state, matrices = solve(snapshot, stage, state, transition, stage_progress)
            if results.get("status", "SUCCESS") != "SUCCESS":
                raise RuntimeError(results.get("error", "Stage did not converge"))
            if cancelled():
                raise StageCancelled()
            _elastic_shell_stresses(results, snapshot)
            immutable_results = _frozen(results)
            increments = {key: _difference(immutable_results.get(key, {}), previous.get(key, {}))
                          for key in ("displacements", "reactions", "base_reaction", "shell_forces",
                                      "opensees_forces", "element_forces", "link_forces", "shell_stresses")
                          if key in immutable_results}
            if "opensees_forces" in immutable_results:
                increments["opensees_forces"] = _force_difference(immutable_results["opensees_forces"],
                                                                  previous.get("opensees_forces", {}))
            if "shell_forces" in immutable_results:
                increments["shell_forces"] = _shell_difference(immutable_results["shell_forces"],
                                                                previous.get("shell_forces", {}))
            if "shell_stresses" in immutable_results:
                increments["shell_stresses"] = _shell_difference(immutable_results["shell_stresses"],
                                                                  previous.get("shell_stresses", {}))
            record = {"id": stage["id"], "name": stage["name"], "method": stage["method"],
                      "model_snapshot": _frozen(snapshot), "results": immutable_results,
                      "increment": increments, "matrices": _frozen(matrices), "state": _frozen(next_state)}
            output["stages"].append(record)
            # Existing table/export consumers can read the final accepted total.
            for key in ("displacements", "reactions", "base_reaction", "restrained_nodes",
                        "shell_forces", "shell_stresses", "opensees_forces", "hinge_states", "element_forces", "link_forces"):
                if key in immutable_results:
                    output[key] = copy.deepcopy(immutable_results[key])
                else:
                    output.pop(key, None)
            output["next_stage"] = index + 2
            _atomic_write(output_json_path, output)
            state, previous = next_state, immutable_results
        output["status"] = "SUCCESS"
        output["selected_stage_id"] = output["stages"][-1]["id"]
        output.pop("next_stage", None)
        _atomic_write(output_json_path, output)
        matrices_path = (output_json_path[:-len("_results.json")] + "_matrices.json"
                         if output_json_path.endswith("_results.json") else
                         os.path.splitext(output_json_path)[0] + "_matrices.json")
        _atomic_write(matrices_path, output["stages"][-1]["matrices"])
        _observe(callback, f"Completed {len(plan)} accepted stages", 100)
        return True
    except (StageCancelled, KeyboardInterrupt):
        output["status"] = "CANCELLED"
        output["error"] = {"message": "Analysis cancelled; accepted earlier stages are retained.", "stage": index + 1}
    except Exception as error:
        output["status"] = "FAILED"
        output["error"] = {"message": str(error), "stage": getattr(error, "stage_index", index + 1)}
        _observe(callback, f"Staged Analysis stopped: {error}", 100)
    finally:
        if backend_instance is not None:
            close = getattr(backend_instance, "close", None)
            if close is not None:
                close()
    _atomic_write(output_json_path, output)
    return False
