"""Atomic, JSON-only persistence and integration-point solid result access.

Integration-point histories and continuous corner phase DOFs are authoritative.
Stress/strain display uses weighted means. Phase threshold surfaces come from
the actual spatial field and represent a regularized band, not an opening jump.
The legacy viewer keys remain available so existing solid launchers work.
"""

from dataclasses import asdict, is_dataclass
from pathlib import Path
import json
import os
import tempfile

import numpy as np

_MODEL_NAMES = {"LinearElastic3D": "elastic", "J2Steel3D": "j2_steel",
                "ConcreteDamage3D": "concrete_damage", "UniaxialSteel": "steel",
                "UniaxialElastic": "uniaxial_elastic", "PhaseFieldMaterial3D": "at1_phase_field"}

_STRESS_COMPONENTS = ("sxx", "syy", "szz", "sxy", "syz", "sxz")
_STRAIN_COMPONENTS = ("exx", "eyy", "ezz", "gxy", "gyz", "gxz")
_ENERGY_COMPONENTS = ("tensile_energy", "compressive_energy", "stored_energy")
_SCALAR_COMPONENTS = ("tensile_damage", "compression_damage", "crack_indicator",
                      "phase", "degradation") + _ENERGY_COMPONENTS
_PRINCIPAL_STRESS = tuple(f"principal_stress_{i}" for i in (1, 2, 3))
_PRINCIPAL_STRAIN = tuple(f"principal_strain_{i}" for i in (1, 2, 3))
RESULT_COMPONENTS = (("von_mises",) + _STRESS_COMPONENTS + _STRAIN_COMPONENTS
                     + _PRINCIPAL_STRESS + _PRINCIPAL_STRAIN + _SCALAR_COMPONENTS)


def _json_value(value):
    if isinstance(value, np.ndarray):
        return _json_value(value.tolist())
    if isinstance(value, np.generic):
        return _json_value(value.item())
    if is_dataclass(value) and not isinstance(value, type):
        return _json_value(asdict(value))
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(v) for v in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    # Built-in material objects may be used by scripting callers. Save their
    # model parameters, never arbitrary object state or executable pickle data.
    model = _MODEL_NAMES.get(type(value).__name__)
    if model is not None:
        parameters = {k: float(getattr(value, k)) for k in
                      ("E", "nu", "fy", "H", "ft", "fc", "Gf", "Gc",
                       "length_scale", "residual_stiffness") if hasattr(value, k)}
        if hasattr(value, "integrate_scalar"):
            return {"model": model, **parameters}
        return {"solid_material": {"model": model, **parameters},
                **{k: parameters[k] for k in ("E", "nu")}}
    raise TypeError(f"Solid results cannot serialize {type(value).__name__}")


def _result_value(result, name, default=None):
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)


def save_result(path, dm, result, metadata=None):
    """Write complete solid results atomically; preserve old file on failure.

    ``result`` accepts NonlinearSolidResult or a dictionary with its fields.
    ``metadata`` can include solver options, quadrature and failed attempts.
    Internal material states and accepted step snapshots are preserved exactly.
    """
    records = _result_value(result, "element_results", None)
    if records is None:
        records = _result_value(result, "stress_results", [])
    displacement = _result_value(result, "displacements", None)
    if displacement is None:
        displacement = _result_value(result, "U_full", None)
    steps = _result_value(result, "steps", [])
    converged = bool(_result_value(result, "converged", True))
    load_factor = float(_result_value(result, "load_factor", 1.0))
    accepted_steps = int(_result_value(result,"accepted_step_count",len(steps)))
    strain_measures = sorted({point.get("strain_measure", "infinitesimal")
        for record in records for point in record.get("integration_points", [])}) or ["infinitesimal"]
    stress_measures = sorted({point.get("stress_measure", "cauchy")
        for record in records for point in record.get("integration_points", [])}) or ["cauchy"]
    finite_strain = "green_lagrange" in strain_measures
    phase_field = any("phase_field" in record for record in records)
    material_models = set()
    for element in dm.elements:
        material = element.get("material")
        if isinstance(material,dict):
            definition = material.get("solid_material",material)
            material_models.add(str(definition.get("model","elastic")))
        else:
            material_models.add(_MODEL_NAMES.get(type(material).__name__,type(material).__name__))
    if phase_field:
        material_models = {"at1_phase_field"}
    kinematics = ("mixed" if len(strain_measures) > 1 else
                  "total_lagrangian" if finite_strain else "small_strain")
    material_nonlinear = bool(material_models-{"elastic","linear_elastic"})
    nonlinearity = "spatial_fracture" if phase_field else "material" if material_nonlinear else "none"
    if finite_strain and nonlinearity != "none":
        nonlinearity += "_and_geometric"
    elif finite_strain:
        nonlinearity = "geometric"
    path_factor = _result_value(result, "path_factor", None)
    control_displacement = _result_value(result, "control_displacement", None)
    external_loads = _result_value(result, "external_loads", None)
    phase_material = getattr(getattr(dm,"solid_solver",None),"phase_material",None)
    if phase_material is None:
        phase_material = next((element.get("material") for element in dm.elements
            if type(element.get("material")).__name__ == "PhaseFieldMaterial3D"),None)
    phase_nodes, phase_values = None,None
    if phase_field:
        try:
            from .phase_field_visualization import corner_phase_values
        except ImportError:
            from phase_field_visualization import corner_phase_values
        phase = corner_phase_values(dm.elements,records)
        phase_nodes = sorted(phase)
        phase_values = [phase[node] for node in phase_nodes]
    payload = {
        "schema": {"name": "opencivil.solid_result", "version": 1},
        "status": "SUCCESS" if converged else "FAILED",
        "analysis": {"kinematics": kinematics, "nonlinearity": nonlinearity,
                     "material_models": sorted(material_models),
                     "strain_measures": strain_measures, "stress_measures": stress_measures,
                     "fracture_model": "AT1" if phase_field else None,
                     "phase_field_material": (_json_value(phase_material)["solid_material"]
                                              if phase_material is not None else None),
                     "converged": converged, "load_factor": load_factor,
                     "path_factor": path_factor, "control_displacement": control_displacement},
        "voigt": {"order": ["xx", "yy", "zz", "xy", "yz", "xz"],
                  "strain_shear": "engineering", "stress_shear": "tensor"},
        "display_recovery": ("Volume-weighted integration-point stress/strain means; smoothed at nodes. "
            + ("Phase is the continuous corner-linear field. Iso surfaces mark a regularized fracture band, "
               "without displacement jumps or contact." if phase_field else
               "Damage and crack indicators are not explicit physical cracks.")),
        "nodes": dm.nodes, "elements": dm.elements, "total_dofs": int(dm.total_dofs),
        "U_full": displacement,
        "external_loads": external_loads,
        "path_factor": path_factor,
        "control_displacement": control_displacement,
        "state_signature": _result_value(result,"state_signature",None),
        "accepted_step_count": accepted_steps,
        "phase_node_indices": phase_nodes,
        "phase_values": phase_values,
        "reactions": _result_value(result, "reactions", None),
        "stress_results": records,
        "integration_points": [{"element_id": r["id"], "points": r.get("integration_points", [])}
                               for r in records],
        "states": [{"element_id": r["id"], "states": [p.get("state", {})
                    for p in r.get("integration_points", [])]} for r in records],
        "steps": steps,
        "reinforcement_results": _result_value(result, "reinforcement_results", []),
        "convergence": {"converged": converged, "load_factor": load_factor,
                        "path_factor": path_factor, "control_displacement": control_displacement,
                        "external_load_norm": float(np.linalg.norm(external_loads)) if external_loads is not None else None,
                        "accepted_steps": accepted_steps, "saved_steps": len(steps),
                        "step_diagnostics": [{k: v for k, v in step.items() if k not in
                            ("displacements", "reactions", "external_loads", "phase_node_indices",
                             "phase_values", "element_results", "reinforcement_results")}
                            for step in steps], "metadata": metadata or {}},
    }
    encoded = json.dumps(_json_value(payload), ensure_ascii=False, allow_nan=False,
                         separators=(",", ":"))
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=destination.name + ".", suffix=".tmp",
                                         dir=str(destination.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise
    return destination


def load_result(path):
    """Read new or legacy JSON results and restore arrays used by the viewer."""
    with open(path, "r", encoding="utf-8-sig") as stream:
        payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError("Solid result JSON must contain an object")
    schema = payload.get("schema")
    if schema is not None and schema != {"name": "opencivil.solid_result", "version": 1}:
        raise ValueError("Unsupported solid result schema")
    for required in ("nodes", "elements", "total_dofs", "stress_results"):
        if required not in payload:
            raise ValueError(f"Solid result is missing {required}")
    for node in payload["nodes"]:
        node["coords"] = np.asarray(node["coords"], dtype=float)
    for element in payload["elements"]:
        element["coords"] = np.asarray(element["coords"], dtype=float)
    for key in ("U_full", "reactions", "external_loads", "phase_values"):
        if payload.get(key) is not None:
            payload[key] = np.asarray(payload[key], dtype=float)
    if payload.get("phase_node_indices") is not None:
        payload["phase_node_indices"] = np.asarray(payload["phase_node_indices"],dtype=int)
    for step in payload.get("steps", []):
        for key in ("displacements", "reactions", "external_loads", "phase_values"):
            if step.get(key) is not None:
                step[key] = np.asarray(step[key], dtype=float)
        if step.get("phase_node_indices") is not None:
            step["phase_node_indices"] = np.asarray(step["phase_node_indices"], dtype=int)
    return payload


def _field_rows(record, field):
    points = record.get("integration_points")
    if points:
        if not all(field in p for p in points):
            raise KeyError(field)
        values = [p[field] for p in points]
    elif field in record:
        values = record[field]
    else:
        raise KeyError(field)
    return np.asarray(values, dtype=float)


def _tensor_rows(values, engineering=False):
    values = np.atleast_2d(values)
    if values.shape[1] != 6:
        raise ValueError("Solid stress/strain must have six Voigt components")
    output = np.zeros((len(values), 3, 3))
    output[:, 0, 0], output[:, 1, 1], output[:, 2, 2] = values[:, :3].T
    shears = values[:, 3:] * (.5 if engineering else 1.)
    output[:, 0, 1] = output[:, 1, 0] = shears[:, 0]
    output[:, 1, 2] = output[:, 2, 1] = shears[:, 1]
    output[:, 0, 2] = output[:, 2, 0] = shears[:, 2]
    return output


def _component_values(record, component):
    if component in _STRESS_COMPONENTS:
        return np.atleast_2d(_field_rows(record, "stress"))[:, _STRESS_COMPONENTS.index(component)]
    if component in _STRAIN_COMPONENTS:
        return np.atleast_2d(_field_rows(record, "strain"))[:, _STRAIN_COMPONENTS.index(component)]
    if component in _PRINCIPAL_STRESS or component in _PRINCIPAL_STRAIN:
        strain = component in _PRINCIPAL_STRAIN
        field = "principal_strains" if strain else "principal_stresses"
        index = (_PRINCIPAL_STRAIN if strain else _PRINCIPAL_STRESS).index(component)
        try:
            return np.atleast_2d(_field_rows(record, field))[:, index]
        except KeyError:
            tensors = _tensor_rows(_field_rows(record, "strain" if strain else "stress"), strain)
            return np.linalg.eigvalsh(tensors)[:, ::-1][:, index]
    if component == "von_mises":
        try:
            return np.atleast_1d(_field_rows(record, component))
        except KeyError:
            s = np.atleast_2d(_field_rows(record, "stress"))
            return np.sqrt(.5*((s[:,0]-s[:,1])**2+(s[:,1]-s[:,2])**2+(s[:,2]-s[:,0])**2)
                           + 3*np.sum(s[:,3:]**2, axis=1))
    if component in _SCALAR_COMPONENTS:
        return np.atleast_1d(_field_rows(record, component))
    raise ValueError(f"Unsupported solid result component {component!r}")


def result_component_values(records, component):
    """Return per-element integration-point value vectors and physical weights.

    Legacy stress arrays without weights use equal IP weights; no Gauss point
    is ever interpreted as a particular corner or midside node.
    """
    values, weights = [], []
    for record in records:
        vector = np.asarray(_component_values(record, component), dtype=float)
        if vector.ndim != 1 or not len(vector) or not np.all(np.isfinite(vector)):
            raise ValueError("Solid result component must be a finite integration-point vector")
        if "integration_weights" in record:
            weight = np.asarray(record["integration_weights"], dtype=float)
        elif record.get("integration_points") and all("weight" in p for p in record["integration_points"]):
            weight = np.asarray([p["weight"] for p in record["integration_points"]], dtype=float)
        else:
            weight = np.full(len(vector), float(record.get("volume", 1.))/len(vector))
        if weight.shape != vector.shape or not np.all(np.isfinite(weight)) or np.any(weight <= 0):
            raise ValueError("Solid integration weights must be finite, positive and match the result values")
        values.append(vector)
        weights.append(weight)
    return values, weights


def available_result_components(records):
    """Return only fields available for every displayed solid element."""
    if not records:
        return []
    available = []
    for component in RESULT_COMPONENTS:
        try:
            result_component_values(records, component)
        except (KeyError, ValueError, IndexError):
            continue
        available.append(component)
    return available


def component_unit(component):
    """Unit of each scalar display field; engineering strain is dimensionless."""
    if component in (("von_mises",) + _STRESS_COMPONENTS + _PRINCIPAL_STRESS + ("reinforcement_stress",)):
        return "Pa"
    if component in _ENERGY_COMPONENTS:
        return "J/m^3"
    return "1"
