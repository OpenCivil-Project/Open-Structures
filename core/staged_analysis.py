"""Staged case definitions and cumulative, isolated model transitions.

Solver state is deliberately absent here. A plan describes the equilibrium
models; each backend owns installation references and committed material state.
All quantities use the same SI conventions as the ordinary .mf solver input.
"""
from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import uuid

ELEMENT_FAMILIES = ("elements", "area_elements", "links", "cables", "tendons")
METHODS = ("Linear Static", "Nonlinear Static")
ACTION_TYPES = ("activate", "remove", "support", "constraint", "property", "load", "pattern")


def new_stage(name="Stage 1"):
    return {"id": str(uuid.uuid4()), "name": name, "method": "Linear Static",
            "settings": {}, "actions": []}


def model_to_raw(model):
    """Use the authoritative project serializer without changing its save path."""
    fd, path = tempfile.mkstemp(suffix=".mf", prefix="oc_stage_definition_")
    os.close(fd)
    try:
        model.save_to_file(path)
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    finally:
        os.remove(path)


def case_to_raw(case):
    if isinstance(case, dict):
        return copy.deepcopy(case)
    return {"name": case.name, "type": case.case_type,
            "loads": copy.deepcopy(case.loads),
            "staged_initial_active": copy.deepcopy(case.staged_initial_active),
            "stages": copy.deepcopy(case.stages)}


def validate_staged_combination_dependencies(cases, combinations):
    """An ordinary combination has no stage model/reference selection semantics."""
    staged = {name for name, case in cases.items()
              if (case.get("type", case.get("case_type")) if isinstance(case, dict)
                  else getattr(case, "case_type", None)) == "Staged Analysis"}
    for name, combo in combinations.items():
        pairs = combo.get("cases", []) if isinstance(combo, dict) else combo.cases
        if any(str(dependency).strip() in staged for dependency, _factor in pairs):
            raise ValueError(f"Load combination {name!r} references Staged Analysis; inspect/export the selected accepted stage directly")


def object_catalog(raw):
    return {f"{family}:{obj['id']}": obj
            for family in ELEMENT_FAMILIES for obj in raw.get(family, [])}


def _number(value, label, positive=False, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    if positive and value <= 0 or nonnegative and value < 0:
        raise ValueError(f"{label} must be {'positive' if positive else 'nonnegative'}")
    return value


def _name(value, label):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} must be nonempty text without control characters")
    return value


def _vector(value, label, size=6, boolean=False):
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise ValueError(f"{label} requires {size} values")
    for item in value:
        if boolean:
            if type(item) is not bool:
                raise ValueError(f"{label} requires booleans")
        else:
            _number(item, label)


def _stiffness(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 6:
        raise ValueError(f"{label} requires six entries or a 6 by 6 matrix")
    if all(isinstance(row, (list, tuple)) for row in value):
        for row in value:
            _vector(row, label)
        for i in range(6):
            for j in range(6):
                if not math.isclose(value[i][j], value[j][i], rel_tol=1e-10, abs_tol=1e-12):
                    raise ValueError(f"{label} must be symmetric")
        # Passive elastic springs must not add energy from a negative stiffness.
        import numpy as np
        a = np.asarray(value, dtype=float)
        if np.linalg.eigvalsh(a).min() < -1e-10 * max(1.0, abs(a).max()):
            raise ValueError(f"{label} must be positive semidefinite")
        return copy.deepcopy(value)
    _vector(value, label)
    for item in value:
        _number(item, label, nonnegative=True)
    return [[value[i] if i == j else 0.0 for j in range(6)] for i in range(6)]


def _keys(record, allowed, label):
    unknown = set(record) - set(allowed)
    if unknown:
        raise ValueError(f"{label}: unsupported fields {', '.join(sorted(unknown))}")


def _node_ids(value, nodes, label, nonempty=True):
    if not isinstance(value, list) or (nonempty and not value):
        raise ValueError(f"{label} requires node IDs")
    if len(set(value)) != len(value):
        raise ValueError(f"{label}: duplicate node IDs")
    if any(type(nid) is not int or nid not in nodes for nid in value):
        raise ValueError(f"{label}: missing or invalid node ID")


LOAD_FIELDS = {
    "nodal": ("node_id", ("fx", "fy", "fz", "mx", "my", "mz")),
    "ground_displacement": ("node_id", ("ux", "uy", "uz", "rx", "ry", "rz")),
    "member_dist": ("element_id", ("wx", "wy", "wz")),
    "member_point": ("element_id", ("force", "dist")),
    "area_uniform": ("area_id", ("load",)),
    "area_gravity": ("area_id", ("gx", "gy", "gz")),
    "cable_dist": ("cable_id", ("val",)),
}


def _load(value, raw, catalog, patterns, nodes):
    if not isinstance(value, dict) or value.get("type") not in LOAD_FIELDS:
        raise ValueError("Stage load requires a supported static load type")
    value = copy.deepcopy(value)
    kind = value["type"]
    optional = {
        "nodal": ("coord",), "ground_displacement": ("coord",),
        "member_dist": ("projected", "coord", "distances", "magnitudes", "is_relative", "load_direction", "load_type"),
        "member_point": ("is_rel", "coord", "dir", "l_type"),
        "area_uniform": ("coord", "direction"), "area_gravity": ("coord",),
        "cable_dist": ("direction", "coord_system", "load_type"),
    }
    target_field, fields = LOAD_FIELDS[kind]
    _keys(value, ("type", "pattern", target_field, *fields, *optional[kind]), "Stage load")
    target = value.get(target_field)
    family = {"element_id": "elements", "area_id": "area_elements", "cable_id": "cables"}.get(target_field)
    if type(target) is not int or (target not in nodes if family is None else f"{family}:{target}" not in catalog):
        raise ValueError(f"Stage load references missing {target_field}")
    if value.get("pattern") not in patterns:
        raise ValueError("Stage load references missing load pattern")
    for field in fields:
        value.setdefault(field, 0.0)
        _number(value[field], f"Stage load {field}")
    for field in ("distances", "magnitudes"):
        if field in value:
            if not isinstance(value[field], (list, tuple)):
                raise ValueError(f"Stage load {field} must be a list")
            for item in value[field]:
                _number(item, f"Stage load {field}")
    if kind in ("nodal", "ground_displacement") and "coord" in value:
        if not isinstance(value["coord"], str) or value["coord"].lower() not in ("global", "local"):
            raise ValueError("Stage load coordinates require GLOBAL or LOCAL")
        value["coord"] = value["coord"].upper()
    if kind in ("member_point", "member_dist", "area_uniform", "area_gravity"):
        value.setdefault("coord", "Global")
        if not isinstance(value["coord"], str) or value["coord"].lower() not in ("global", "local"):
            raise ValueError("Stage load coordinates require Global or Local")
        value["coord"] = value["coord"].capitalize()
    if kind == "member_point":
        value.setdefault("is_rel", True)
        value.setdefault("dir", "Gravity")
        value.setdefault("l_type", "Force")
        if value["l_type"] not in ("Force", "Moment"):
            raise ValueError("Point loads require Force or Moment")
        if type(value["is_rel"]) is not bool:
            raise ValueError("Point load relative position flag must be boolean")
        aliases = {"X": "x", "Y": "y", "Z": "z", "GLOBAL X": "x", "GLOBAL Y": "y", "GLOBAL Z": "z",
                   "LOCAL 1": "1", "LOCAL 2": "2", "LOCAL 3": "3",
                   "1 (AXIAL)": "1", "2 (MAJOR)": "2", "3 (MINOR)": "3", "GRAVITY": "Gravity"}
        value["dir"] = aliases.get(str(value["dir"]).upper(), value["dir"])
        if value["dir"] not in ("x", "y", "z", "1", "2", "3", "Gravity"):
            raise ValueError("Unknown point load direction")
        if value["dist"] < 0 or value["is_rel"] and value["dist"] > 1:
            raise ValueError("Point load position is outside the member")
    if kind == "member_dist":
        if value.get("load_type", "Force") != "Force":
            raise ValueError("Distributed member moments are not implemented by the static backends")
        if "distances" in value or "magnitudes" in value:
            distances, magnitudes = value.get("distances", []), value.get("magnitudes", [])
            if len(distances) != len(magnitudes) or len(distances) < 2:
                raise ValueError("Distributed load distances/magnitudes require equal lists with at least two points")
            if any(b < a for a, b in zip(distances, distances[1:])):
                raise ValueError("Distributed load positions must be ordered")
            if min(distances) < 0 or value.get("is_relative", True) and max(distances) > 1:
                raise ValueError("Distributed load positions are outside the member")
            direction = str(value.get("load_direction", "Gravity")).upper()
            dir_aliases = {"1 (AXIAL)": "1", "2 (MAJOR)": "2", "3 (MINOR)": "3"}
            direction = dir_aliases.get(direction, direction)
            if direction not in ("GRAVITY", "X", "Y", "Z", "1", "2", "3",
                                 "GLOBAL X", "GLOBAL Y", "GLOBAL Z", "LOCAL 1", "LOCAL 2", "LOCAL 3"):
                raise ValueError("Unknown distributed load direction")
            # Flat full-span profiles are emitted through the ordinary UDL
            # branch in OpenSees, which reads wx/wy/wz. Keep those components
            # consistent with the explicit profile used by the native driver.
            if value.get("is_relative", True) and distances[0] == 0. and distances[-1] == 1. and len(set(magnitudes)) == 1 and magnitudes[0]:
                if value.get("coord", "Global") == "Local" and direction != "GRAVITY":
                    if direction.endswith(("X", "1")):
                        axis, sign = "x", 1.0
                    elif direction.endswith(("Y", "2")):
                        axis, sign = "z", 1.0
                    else:
                        axis, sign = "y", -1.0
                    for component in "xyz":
                        value["w" + component] = (sign * magnitudes[0]) if component == axis else 0.
                else:
                    axis = ("z" if direction == "GRAVITY" else
                            "x" if direction.endswith(("X", "1")) else
                            "y" if direction.endswith(("Y", "2")) else "z")
                    for component in "xyz":
                        value["w" + component] = magnitudes[0] if component == axis else 0.
        for field in ("projected", "is_relative"):
            if field in value and type(value[field]) is not bool:
                raise ValueError(f"{field} must be boolean")
    if kind in ("area_uniform", "cable_dist"):
        value.setdefault("direction", "Gravity")
    if kind == "area_uniform":
        aliases = {"X": "Global X", "Y": "Global Y", "Z": "Global Z",
                   "1": "Local 1", "2": "Local 2", "3": "Local 3"}
        value["direction"] = aliases.get(value["direction"], value["direction"])
        if value["direction"] not in ("Gravity", "Global X", "Global Y", "Global Z", "Local 1", "Local 2", "Local 3"):
            raise ValueError("Unknown area load direction")
    if kind == "cable_dist":
        value.setdefault("coord_system", "Global")
        value.setdefault("load_type", "Force")
    return value


def _validated_saved_load(load, raw, catalog, patterns, nodes):
    """Normalize saved assignments too; backend-only provenance stays attached."""
    provenance = {key: value for key, value in load.items()
                  if key in ("is_tributary", "_is_tendon_auto", "_stage_id", "_is_sw")}
    validated = _load({key: value for key, value in load.items() if key not in provenance},
                      raw, catalog, patterns, nodes)
    validated.update(copy.deepcopy(provenance))
    return validated


class StageModel:
    """The full editable model and load registry, independent of accepted results."""

    def __init__(self, raw, case):
        self.raw = copy.deepcopy(raw)
        self.case = case_to_raw(case)
        self.catalog = object_catalog(self.raw)
        self.nodes = {n["id"]: n for n in self.raw.get("nodes", [])}
        self.patterns = {p["name"] for p in self.raw.get("load_patterns", [])}
        initial = self.case.get("staged_initial_active")
        if not isinstance(initial, list) or len(set(initial)) != len(initial):
            raise ValueError("Staged Analysis requires an explicit initial active set without duplicates")
        self._targets(initial, "Initial active set", nonempty=False)
        self.active = set(initial)
        self.factors = {}
        for pair in self.case.get("loads", []):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2 or pair[0] not in self.patterns:
                raise ValueError("Initial staged loads require existing [pattern, factor] pairs")
            if pair[0] in self.factors:
                raise ValueError("Duplicate initial load pattern")
            self.factors[pair[0]] = _number(pair[1], "Load pattern factor")
        self.loads = {}
        for index, load in enumerate(self.raw.get("loads", [])):
            if load.get("_is_sw"):
                continue
            key = load.get("_stage_id", f"load:{index}")
            if key in self.loads:
                raise ValueError("Duplicate stage load identity")
            self.loads[key] = _validated_saved_load(load, self.raw, self.catalog, self.patterns, self.nodes)

    def _targets(self, targets, label, nonempty=True):
        if not isinstance(targets, list) or (nonempty and not targets):
            raise ValueError(f"{label} requires object targets")
        if len(set(targets)) != len(targets):
            raise ValueError(f"{label}: duplicate object targets")
        missing = [key for key in targets if key not in self.catalog]
        if missing:
            raise ValueError(f"{label}: missing object(s) {', '.join(map(str, missing))}")

    def apply(self, stage):
        if not isinstance(stage, dict):
            raise ValueError("Each stage must be a stage definition")
        _keys(stage, ("id", "name", "method", "settings", "actions"), "Stage")
        _name(stage.get("id"), "Stage ID")
        _name(stage.get("name"), "Stage name")
        if stage.get("method") not in METHODS:
            raise ValueError("Stages support Linear Static or Nonlinear Static only")
        settings = stage.get("settings", {})
        if not isinstance(settings, dict):
            raise ValueError("Stage settings must be a dictionary")
        _keys(settings, ("geom_nonlin", "nl_params", "opensees", "frozen_history"), "Stage settings")
        from core.model import LoadCase, default_opensees_block
        non_stage_fields = {"name", "case_type", "loads", "staged_initial_active", "stages", "mass_source",
                            "geom_nonlin", "opensees", "modal_case", "num_modes", "modal_fiber_hinges", "ltha_loads"}
        defaults = {key: value for key, value in vars(LoadCase("Stage settings")).items()
                    if key not in non_stage_fields}
        for block, supported in (("nl_params", defaults), ("opensees", default_opensees_block())):
            values = settings.get(block, {})
            if not isinstance(values, dict):
                raise ValueError(f"{block} settings must be a dictionary")
            _keys(values, supported, block)
            for key, value in values.items():
                default = supported[key]
                if isinstance(default, bool) and type(value) is not bool:
                    raise ValueError(f"{key} must be a boolean")
                if isinstance(default, (int, float)) and not isinstance(default, bool):
                    _number(value, key)
                    if isinstance(default, int) and (type(value) is not int or value < 0):
                        raise ValueError(f"{key} must be a nonnegative integer")
                if isinstance(value, (list, dict)):
                    json.dumps(value, allow_nan=False)
        if "frozen_history" in settings and type(settings["frozen_history"]) is not bool:
            raise ValueError("Frozen history declaration must be boolean")
        if settings.get("geom_nonlin", "None") not in ("None", "P-Delta", "Large Displacements"):
            raise ValueError("Unsupported stage geometric formulation")
        if stage["method"] == "Linear Static" and settings.get("geom_nonlin", "None") != "None":
            raise ValueError("Linear stages do not enable geometric nonlinearity")
        if settings.get("nl_params", {}).get("continue_from_case"):
            raise ValueError("Stages continue from their preceding accepted stage")
        actions = stage.get("actions", [])
        if not isinstance(actions, list):
            raise ValueError("Stage actions must be a list")
        transition = {"activated": [], "removed": [], "actions": copy.deepcopy(actions)}
        for action in actions:
            if not isinstance(action, dict) or action.get("op") not in ACTION_TYPES:
                raise ValueError("Unknown stage action")
            op = action["op"]
            if op in ("activate", "remove"):
                _keys(action, ("op", "targets"), op)
                targets = action.get("targets")
                self._targets(targets, op)
                for key in targets:
                    if op == "activate":
                        if key in transition["removed"]:
                            raise ValueError("Remove and reinstall an object in separate stages")
                        if key in self.active:
                            raise ValueError(f"{key} is already active")
                        self.active.add(key)
                        transition["activated"].append(key)
                    else:
                        if key in transition["activated"]:
                            raise ValueError("Activate and remove an object in separate stages")
                        if key not in self.active:
                            raise ValueError(f"{key} is already inactive")
                        self.active.remove(key)
                        transition["removed"].append(key)
            elif op == "support":
                _keys(action, ("op", "node_ids", "restraints", "spring_matrix", "imposed"), op)
                _node_ids(action.get("node_ids"), self.nodes, op)
                _vector(action.get("restraints"), "Support restraints", boolean=True)
                if "imposed" in action:
                    _vector(action["imposed"], "Imposed support movement")
                    if any(v and not r for v, r in zip(action["imposed"], action["restraints"])):
                        raise ValueError("Imposed movement requires a restrained DOF")
                stiffness = action.get("spring_matrix")
                if stiffness is not None:
                    stiffness = _stiffness(stiffness, "Support stiffness")
                for nid in action["node_ids"]:
                    self.nodes[nid]["restraints"] = list(action["restraints"])
                    if "spring_matrix" in action:
                        self.nodes[nid]["spring_matrix"] = copy.deepcopy(stiffness)
            elif op == "constraint":
                _keys(action, ("op", "name", "axis", "node_ids", "remove"), op)
                name = _name(action.get("name"), "Constraint name")
                if "remove" in action and type(action["remove"]) is not bool:
                    raise ValueError("Constraint removal flag must be boolean")
                constraints = self.raw.setdefault("constraints", [])
                exists = any(c["name"] == name for c in constraints)
                for node in self.nodes.values():
                    if node.get("diaphragm") == name:
                        node["diaphragm"] = None
                self.raw["constraints"] = [c for c in constraints if c["name"] != name]
                if action.get("remove"):
                    if not exists:
                        raise ValueError(f"Constraint {name} does not exist")
                else:
                    _node_ids(action.get("node_ids"), self.nodes, op)
                    if len(action["node_ids"]) < 2 or action.get("axis", "Z") not in ("X", "Y", "Z"):
                        raise ValueError("Diaphragm requires at least two nodes and an X/Y/Z axis")
                    self.raw["constraints"].append({"name": name, "axis": action.get("axis", "Z")})
                    for nid in action["node_ids"]:
                        if self.nodes[nid].get("diaphragm"):
                            raise ValueError("A node cannot belong to two diaphragm constraints")
                        self.nodes[nid]["diaphragm"] = name
            elif op == "property":
                self._property(action)
            elif op == "pattern":
                _keys(action, ("op", "name", "factor"), op)
                if action.get("name") not in self.patterns:
                    raise ValueError("Stage pattern is not defined")
                self.factors[action["name"]] = _number(action.get("factor"), "Pattern factor")
            elif op == "load":
                _keys(action, ("op", "id", "value", "remove"), op)
                key = _name(action.get("id"), "Load action ID")
                if "remove" in action and type(action["remove"]) is not bool:
                    raise ValueError("Load removal flag must be boolean")
                if action.get("remove"):
                    if "value" in action or key not in self.loads:
                        raise ValueError("Remove load requires an existing ID and no value")
                    del self.loads[key]
                else:
                    self.loads[key] = _load(action.get("value"), self.raw, self.catalog, self.patterns, self.nodes)
        return self.snapshot(stage), transition

    def _property(self, action):
        _keys(action, ("op", "targets", "material", "section", "link", "area", "area_section"), "Property action")
        self._targets(action.get("targets"), "Property action")
        blocks = {key: action[key] for key in ("material", "section", "link", "area", "area_section") if key in action}
        if not blocks or any(not isinstance(v, dict) or not v for v in blocks.values()):
            raise ValueError("Property action requires explicit property values")
        allowed = {"material": ("E", "G", "nu", "rho"),
                   "section": ("A", "J", "I22", "I33", "As2", "As3"),
                   "link": ("stiffness", "weight"),
                   "area": ("membrane_thickness", "bending_thickness"),
                   "area_section": ("membrane_thickness", "bending_thickness")}
        for block, values in blocks.items():
            _keys(values, allowed[block], f"{block} properties")
            for key, value in values.items():
                if key == "stiffness":
                    _stiffness(value, "Link stiffness")
                else:
                    _number(value, key, positive=key not in ("rho", "weight", "nu"), nonnegative=key in ("rho", "weight"))
                    if key == "nu" and not -1 < value < 0.5:
                        raise ValueError("Poisson ratio must be between -1 and 0.5")
        for target in action["targets"]:
            family, _ = target.split(":", 1)
            obj = self.catalog[target]
            if family == "links":
                if set(blocks) != {"link"}:
                    raise ValueError("Link targets require link properties")
                prop = self._local_definition("link_properties", obj, "prop_name", target)
                prop.update(copy.deepcopy(blocks["link"]))
                if "stiffness" in prop:
                    prop["stiffness"] = _stiffness(prop["stiffness"], "Link stiffness")
                continue
            if "link" in blocks:
                raise ValueError("Link properties require link targets")
            section_family = {"elements": "sections", "area_elements": "area_sections",
                              "cables": "cable_sections", "tendons": "tendon_sections"}[family]
            section = self._local_definition(section_family, obj, "sec_name", target)
            if "material" in blocks:
                mat_field = "material" if family == "area_elements" else "mat_name"
                material = self._local_definition("materials", section, mat_field, target)
                material.update(copy.deepcopy(blocks["material"]))
                if "E" in blocks["material"] or "nu" in blocks["material"]:
                    if "G" not in blocks["material"]:
                        material["G"] = material["E"] / (2 * (1 + material["nu"]))
            if "section" in blocks:
                if family == "cables":
                    # The native cable bridge stores a circular-equivalent
                    # bending I for both axes, with the existing cable schema.
                    values = blocks["section"]
                    if "I22" in values and "I33" in values and values["I22"] != values["I33"]:
                        raise ValueError("Cable bridge requires equal I22/I33")
                    if "As2" in values and "As3" in values and values["As2"] != values["As3"]:
                        raise ValueError("Cable bridge requires equal As2/As3")
                    for key, value in values.items():
                        section[{"A": "area", "J": "J", "I22": "I", "I33": "I",
                                 "As2": "As", "As3": "As"}[key]] = value
                elif family != "elements":
                    raise ValueError("Frame section properties require frame targets")
                else:
                    section.setdefault("properties", {}).update(copy.deepcopy(blocks["section"]))
            for key in ("area", "area_section"):
                if key in blocks:
                    if family != "area_elements":
                        raise ValueError("Area properties require area targets")
                    section.update(copy.deepcopy(blocks[key]))

    def _local_definition(self, registry, obj, reference_field, target):
        definitions = self.raw.setdefault(registry, [])
        source_name = obj.get(reference_field)
        source = next((v for v in definitions if v["name"] == source_name), None)
        if source is None:
            raise ValueError(f"{target} references missing {registry} definition {source_name}")
        local_name = f"__staged_{registry}_{target.replace(':', '_')}"
        if source_name == local_name:
            return source
        if any(v["name"] == local_name for v in definitions):
            raise ValueError(f"Reserved stage definition name collides: {local_name}")
        local = copy.deepcopy(source)
        local["name"] = local_name
        definitions.append(local)
        obj[reference_field] = local_name
        return local

    def snapshot(self, stage):
        snapshot = copy.deepcopy(self.raw)
        for family in ELEMENT_FAMILIES:
            snapshot[family] = [obj for obj in snapshot.get(family, []) if f"{family}:{obj['id']}" in self.active]
        # The explicit staged active set supersedes the legacy cable checkbox.
        for cable in snapshot.get("cables", []):
            cable["is_active"] = True
        snapshot["frame_hinges"] = [h for h in snapshot.get("frame_hinges", [])
                                     if f"elements:{h.get('element_id')}" in self.active]
        loads = []
        for identity, load in self.loads.items():
            host = next((f"{family}:{load[field]}" for field, family in
                         (("element_id", "elements"), ("area_id", "area_elements"), ("cable_id", "cables"))
                         if field in load), None)
            if host is not None and host not in self.active:
                continue
            value = copy.deepcopy(load)
            value["_stage_id"] = identity
            loads.append(value)
        snapshot["loads"] = loads
        snapshot["load_combos"] = []
        snapshot["_staged_loads"] = list(map(list, self.factors.items()))
        settings = copy.deepcopy(stage.get("settings", {}))
        settings.pop("frozen_history", None)
        snapshot["load_cases"] = [{"name": "__staged__", "type": stage["method"],
                                   "loads": snapshot["_staged_loads"], **settings}]
        return snapshot


def plan_staged_case(raw, case, backend=None):
    """Validate the complete sequence before starting either numerical backend."""
    case = case_to_raw(case)
    if case.get("type", case.get("case_type")) != "Staged Analysis":
        raise ValueError("Expected a Staged Analysis case")
    stages = case.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("Staged Analysis requires at least one stage")
    backend = backend or raw.get("info", {}).get("analysis_engine", "native")
    if backend not in ("native", "opensees"):
        raise ValueError(f"Unsupported staged backend {backend}")
    np_sec_names = {s.get("name") for s in raw.get("sections", []) if s.get("type") == "nonprismatic"}
    if np_sec_names and any(el.get("sec_name") in np_sec_names for el in raw.get("elements", [])):
        raise ValueError("Staged Analysis does not support nonprismatic frame elements")
    model = StageModel(raw, case)
    if any(obj.get("solver_mesh") for obj in raw.get("area_elements", [])):
        raise ValueError("Staged Analysis requires explicit FEM mesh objects; clear analysis-time area mesh assignments or mesh the model before defining stages")
    plan, ids = [], set()
    had_nonlinear = False
    for index, stage in enumerate(stages):
        try:
            snapshot, transition = model.apply(stage)
            transition["previous_stage"] = plan[-1][0] if plan else None
            transition["previous_snapshot"] = plan[-1][1] if plan else None
            transition["previous_nonlinear_stage"] = next(
                (entry[0] for entry in reversed(plan) if entry[0]["method"] == "Nonlinear Static"), None)
            if stage["id"] in ids:
                raise ValueError("Duplicate stage ID")
            ids.add(stage["id"])
            if had_nonlinear and stage["method"] == "Linear Static" and not stage.get("settings", {}).get("frozen_history"):
                raise ValueError("Linear after nonlinear requires an explicit frozen-history linearization")
            if backend == "native" and had_nonlinear and stage["method"] == "Linear Static":
                previous = plan[-1][1]
                for family in (*ELEMENT_FAMILIES, "materials", "sections", "area_sections", "link_properties", "cable_sections"):
                    if snapshot.get(family, []) != previous.get(family, []):
                        raise ValueError("Native frozen-history linearization requires unchanged element topology/properties")
            if backend == "native":
                from core.solver.linear_static.staged_engine import validate_native_stage
                validate_native_stage(snapshot, stage, transition, had_nonlinear)
            else:
                from core.opensees_port.os_staged import validate_opensees_stage
                validate_opensees_stage(snapshot, stage, transition, had_nonlinear)
            for load in snapshot.get("loads", []):
                if load.get("type") == "ground_displacement":
                    node = next(n for n in snapshot["nodes"] if n["id"] == load["node_id"])
                    factor = dict(snapshot["_staged_loads"]).get(load["pattern"], 0.)
                    if any(factor * load.get(field, 0.) and not node["restraints"][d]
                           for d, field in enumerate(("ux", "uy", "uz", "rx", "ry", "rz"))):
                        raise ValueError("Ground displacement requires a restrained DOF; install the support first")
            plan.append((copy.deepcopy(stage), snapshot, transition))
            had_nonlinear |= stage["method"] == "Nonlinear Static"
        except (ValueError, NotImplementedError) as error:
            label = stage.get('name', '?') if isinstance(stage, dict) else '?'
            wrapped = ValueError(f"Stage {index + 1} ({label}): {error}")
            wrapped.stage_index = index + 1
            raise wrapped from error
    return plan


def validate_staged_case(raw, case, backend=None):
    plan_staged_case(raw, case, backend)
    return True
