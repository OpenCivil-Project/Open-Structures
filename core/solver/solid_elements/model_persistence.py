"""Native-solid records carried by the desktop StructuralModel.

This module is deliberately independent of analysis/GUI dependencies. Solids
keep native node/material IDs in plain dictionaries rather than being converted
to frame objects. These hooks preserve the data when the normal desktop model
loader, history snapshots and saver are used.
"""

from collections.abc import Mapping
from copy import deepcopy


SOLID_MODEL_FIELDS = {
    "solid_elements": list,
    "solid_analysis": dict,
    "solid_reinforcement": list,
    "solid_prescribed_displacements": list,
    "solid_benchmark": dict,
}

# E, nu, rho and fy already belong to the ordinary Material object and are
# serialized from its current values. Do not overwrite those with stale copies.
SOLID_MATERIAL_KEYS = (
    "solid_model", "solid_material", "ft", "fc", "H", "Gf", "Gc",
    "hardening_modulus", "fracture_energy", "compression_fracture_energy",
    "yield_stress",
)
_CORE_MATERIAL_FIELDS = {"E": "E", "nu": "nu", "rho": "density", "fy": "fy"}


def initialize_solid_model(model):
    for field, constructor in SOLID_MODEL_FIELDS.items():
        setattr(model, field, constructor())
    model._solid_persisted_fields = set()


def _copy_fields(source):
    fields = {}
    for name, constructor in SOLID_MODEL_FIELDS.items():
        value = source.get(name, constructor())
        if not isinstance(value, constructor):
            raise ValueError(f"{name} must be a {constructor.__name__}")
        if constructor is list and any(not isinstance(item, Mapping) for item in value):
            raise ValueError(f"{name} must contain dictionary records")
        fields[name] = deepcopy(value)
    return fields


def _validate_references(model, fields):
    ids = set()
    for record in fields["solid_elements"]:
        if any(key not in record for key in ("id", "node_ids", "mat_name")):
            raise ValueError("Native solid needs id, node_ids and mat_name")
        try:
            if record["id"] in ids:
                raise ValueError(f"Duplicate native solid ID {record['id']}")
            ids.add(record["id"])
        except TypeError as exc:
            raise ValueError("Native solid ID must be hashable") from exc
        node_ids = record["node_ids"]
        if not isinstance(node_ids, list) or len(node_ids) != 10 or len(set(node_ids)) != 10:
            raise ValueError("Native Tet10 requires ten distinct node_ids")
        if any(node_id not in model.nodes for node_id in node_ids):
            raise ValueError(f"Native solid {record['id']} references a missing node")
        if record["mat_name"] not in model.materials:
            raise ValueError(f"Native solid {record['id']} references a missing material")
    for record in fields["solid_prescribed_displacements"]:
        if record.get("node_id") not in model.nodes:
            raise ValueError("Solid prescribed displacement references a missing node")
    for record in fields["solid_reinforcement"]:
        host = record.get("host_element_id")
        if host is not None and host not in ids:
            raise ValueError("Solid reinforcement references a missing host element")


def load_solid_model_data(model, data):
    """Load after ordinary nodes/materials have been mapped; never alias JSON."""
    fields = _copy_fields(data)
    _validate_references(model, fields)
    for name, value in fields.items():
        setattr(model, name, value)
    model._solid_persisted_fields = set(SOLID_MODEL_FIELDS).intersection(data)


def serialize_solid_model_data(model):
    """Return native keys only when used/present; old frame output stays unchanged."""
    fields = _copy_fields({name: getattr(model, name, constructor())
                           for name, constructor in SOLID_MODEL_FIELDS.items()})
    _validate_references(model, fields)
    present = getattr(model, "_solid_persisted_fields", set())
    return {name: value for name, value in fields.items() if value or name in present}


def load_solid_material_data(material, data):
    material.solid_metadata = {name: deepcopy(data[name])
                               for name in SOLID_MATERIAL_KEYS if name in data}
    nested = data.get("solid_material")
    nested = nested if isinstance(nested, Mapping) else {}
    selector = str(nested.get("model", nested.get("solid_model",
                           data.get("solid_model", "elastic")))).lower().replace("-", "_")
    if selector in {"j2", "j2_steel", "steel_j2", "j2steel3d"} and "fy" not in data:
        # The ordinary saver always emits fy. Populate the actual solid steel
        # strength instead of emitting a default zero that masks a valid alias.
        strength = nested.get("fy", nested.get("yield_stress", data.get("yield_stress")))
        if strength is not None:
            material.fy = float(strength)
    material._solid_material_core_values = {
        name: deepcopy(getattr(material, attribute))
        for name, attribute in _CORE_MATERIAL_FIELDS.items()
    }


def serialize_solid_material_data(material):
    metadata = getattr(material, "solid_metadata", {})
    if not isinstance(metadata, Mapping):
        raise ValueError("Material solid_metadata must be a dictionary")
    result = {name: deepcopy(metadata[name])
              for name in SOLID_MATERIAL_KEYS if name in metadata}
    baseline = getattr(material, "_solid_material_core_values", {})
    nested = result.get("solid_material")
    for name, attribute in _CORE_MATERIAL_FIELDS.items():
        current = getattr(material, attribute)
        if name in baseline and current != baseline[name]:
            # Untouched nested definitions round-trip exactly. An actual edit
            # in the ordinary material editor must affect the solid factory.
            if isinstance(nested, Mapping) and name in nested:
                nested[name] = deepcopy(current)
            if name == "fy":
                if "yield_stress" in result:
                    result["yield_stress"] = deepcopy(current)
                if isinstance(nested, Mapping) and "yield_stress" in nested:
                    nested["yield_stress"] = deepcopy(current)
    return result


def inherit_solid_material_data(material, previous):
    """Carry native metadata through same-name ordinary editor replacement."""
    material.solid_metadata = serialize_solid_material_data(previous)
    material._solid_material_core_values = deepcopy(
        getattr(previous, "_solid_material_core_values", {
            name: getattr(previous, attribute)
            for name, attribute in _CORE_MATERIAL_FIELDS.items()
        }))
