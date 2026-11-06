"""Atomic, JSON-only persistence and integration-point solid result access.

Numerical integration-point records are authoritative. Display recovery uses
weighted element means and is explicitly smoothing, not crack geometry.
The legacy viewer keys remain available so existing solid launchers work.
"""

from dataclasses import asdict, is_dataclass
from pathlib import Path
import json
import os
import tempfile

import numpy as np


_STRESS_COMPONENTS = ("sxx", "syy", "szz", "sxy", "syz", "sxz")
_STRAIN_COMPONENTS = ("exx", "eyy", "ezz", "gxy", "gyz", "gxz")
_SCALAR_COMPONENTS = ("tensile_damage", "compression_damage", "crack_indicator")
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
    models = {"LinearElastic3D": "elastic", "J2Steel3D": "j2_steel",
              "ConcreteDamage3D": "concrete_damage", "UniaxialSteel": "steel",
              "UniaxialElastic": "uniaxial_elastic"}
    model = models.get(type(value).__name__)
    if model is not None:
        parameters = {k: float(getattr(value, k)) for k in
                      ("E", "nu", "fy", "H", "ft", "fc", "Gf", "Gc") if hasattr(value, k)}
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
    payload = {
        "schema": {"name": "opencivil.solid_result", "version": 1},
        "analysis": {"kinematics": "small_strain", "nonlinearity": "material",
                     "converged": converged, "load_factor": load_factor},
        "voigt": {"order": ["xx", "yy", "zz", "xy", "yz", "xz"],
                  "strain_shear": "engineering", "stress_shear": "tensor"},
        "display_recovery": "Volume-weighted integration-point element means; smoothed at nodes. "
                            "Damage and crack indicators are not explicit physical cracks.",
        "nodes": dm.nodes, "elements": dm.elements, "total_dofs": int(dm.total_dofs),
        "U_full": displacement,
        "reactions": _result_value(result, "reactions", None),
        "stress_results": records,
        "integration_points": [{"element_id": r["id"], "points": r.get("integration_points", [])}
                               for r in records],
        "states": [{"element_id": r["id"], "states": [p.get("state", {})
                    for p in r.get("integration_points", [])]} for r in records],
        "steps": steps,
        "reinforcement_results": _result_value(result, "reinforcement_results", []),
        "convergence": {"converged": converged, "load_factor": load_factor,
                        "accepted_steps": len(steps),
                        "step_diagnostics": [{k: v for k, v in step.items() if k not in
                            ("displacements", "reactions", "element_results", "reinforcement_results")}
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
    for key in ("U_full", "reactions"):
        if payload.get(key) is not None:
            payload[key] = np.asarray(payload[key], dtype=float)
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
    return "1"
