"""Controlled model families for the dynamic adapter.

Reflection supplies field names and constructor signatures; these hooks decide
which inputs have a safe edit path and keep calculated data/references current.
Values are in the core's stored units, as with the existing Python API.
"""
from __future__ import annotations

import copy
from dataclasses import fields, is_dataclass
import inspect
import math
from types import UnionType
from typing import get_args, get_origin, get_type_hints

import numpy as np

from core.mesh import Node, FrameElement
from core.nonprismatic import is_nonprismatic_section
from core.integrity_checks import check_section_material_change_allowed, nonprismatic_referencing_section
from . import adapter_cases
from core.model import LoadPattern
from core.properties import (
    Material, MaterialDamping, NonlinearMaterialData, ManderConfinementData,
    ReinforcementData, Section, RectangularSection, CircularSection, PipeSection,
    TubeSection, TrapezoidalSection, TeeSection, ISection, OctagonalSection, GeneralSection,
    refresh_derived_twins,
)


_SECTIONS = (RectangularSection, CircularSection, PipeSection, TubeSection,
             TrapezoidalSection, TeeSection, ISection, OctagonalSection, GeneralSection)
_NESTED = (MaterialDamping, NonlinearMaterialData, ManderConfinementData,
           ReinforcementData)
_DERIVED = {"G", "A", "J", "I33", "I22", "Asy", "Asz", "S33", "S22",
            "Z33", "Z22", "r33", "r22", "y_bar", "element_type",
            "_b_left", "_b_right", "_y_c", "_z_c", "_outline"}
_GENERAL_INPUTS = {"A", "J", "I33", "I22", "Asy", "Asz", "theta_p"}
_ENUMS = {
    (Material, "mat_type"): {"Steel", "Concrete", "Rebar", "Tendon", "Other"},
    (NonlinearMaterialData, "hysteresis_type"): {
        "Elastic", "Kinematic", "Takeda", "Pivot", "Concrete", "BRB Hardening",
        "Degrading", "Isotropic"},
    (NonlinearMaterialData, "curve_mode"): {"Parametric"},
    (NonlinearMaterialData, "parametric_model"): {"Mander (Exact)", "Simple", "Park"},
    (NonlinearMaterialData, "rebar_parametric_model"): {"Park", "Simple"},
    (NonlinearMaterialData, "core_eps_cu_mode"): {"Mander", "User"},
    (ManderConfinementData, "mander_type"): {
        "Unconfined", "Confined_Rect", "Confined_Circ_Hoop", "Confined_Circ_Spiral"},
    (ManderConfinementData, "source_mode"): {"user"},
    (ManderConfinementData, "bar_size_mode"): {"size", "area"},
    (ManderConfinementData, "long_bar_mode"): {"count", "area"},
    (ManderConfinementData, "confinement_curve_model"): {"Park", "Simple"},
    (ReinforcementData, "design_type"): {"column", "beam"},
    (ReinforcementData, "config"): {"rectangular", "circular"},
    (ReinforcementData, "confinement_type"): {"ties", "spiral"},
}
for _cls in (ManderConfinementData, ReinforcementData):
    _ENUMS[_cls, "tie_layout"] = {"rect", "rect_octagonal", "rect_interlocking", "rect_j_hooks"}


def _number(value, label, *, positive=False, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    if positive and value <= 0:
        raise ValueError(f"{label} must be positive")
    if nonnegative and value < 0:
        raise ValueError(f"{label} must be nonnegative")
    return float(value)


def _boolean_vector(value, label):
    if not isinstance(value, list) or len(value) != 6 or any(type(item) is not bool for item in value):
        raise ValueError(f"{label} requires six booleans")
    return list(value)


def _finite_data(value, label):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{label} must contain finite numbers")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or key.startswith("_"):
                raise ValueError(f"{label} has an invalid key")
            _finite_data(item, label)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _finite_data(item, label)
    elif value is not None and not isinstance(value, (str, bool, int, float)):
        raise ValueError(f"{label} must contain plain input values")


def _typed(value, hint, label):
    origin = get_origin(hint)
    if origin is UnionType or (origin is not None and str(origin) == "typing.Union"):
        for member in get_args(hint):
            try:
                return _typed(value, member, label)
            except (ValueError, TypeError):
                pass
        raise ValueError(f"{label} has the wrong type")
    if hint is type(None):
        if value is None:
            return None
        raise ValueError(f"{label} must be null")
    if hint is bool:
        if type(value) is not bool:
            raise ValueError(f"{label} must be a boolean")
        return value
    if hint is int:
        if type(value) is not int:
            raise ValueError(f"{label} must be an integer")
        return value
    if hint is float:
        return _number(value, label)
    if hint is str:
        if not isinstance(value, str):
            raise ValueError(f"{label} must be a string")
        return value
    if hint in _NESTED:
        if isinstance(value, hint):
            value = {field.name: getattr(value, field.name) for field in fields(value)}
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be an object")
        obj = hint()
        for name, item in value.items():
            if name not in REGISTRY.writable_fields("materials", obj):
                if name in {field.name for field in fields(obj)} and item == getattr(obj, name):
                    continue
                raise ValueError(f"{label}.{name} is not a supported input")
            setattr(obj, name, REGISTRY.coerce_value(obj, name, item, None, "materials"))
        return obj
    if hint in (list, dict):
        if not isinstance(value, hint):
            raise ValueError(f"{label} must be a {hint.__name__}")
        _finite_data(value, label)
        return copy.deepcopy(value)
    raise ValueError(f"{label} has no supported input type")


class FamilyRegistry:
    def __init__(self):
        self.families = {
            "materials": (Material,), "sections": _SECTIONS,
            "nodes": (Node,), "elements": (FrameElement,),
            "load_patterns": (LoadPattern,),
        }
        self.constructors = {cls.__name__: cls for cls in
                             (Material, *_SECTIONS, Node, FrameElement, LoadPattern)}
        self.alias_names = {
            "material": "Material", "rect": "RectangularSection",
            "rectangular": "RectangularSection", "circ": "CircularSection",
            "circular": "CircularSection", "pipe": "PipeSection",
            "tube": "TubeSection", "trap": "TrapezoidalSection",
            "trapezoidal": "TrapezoidalSection", "tee": "TeeSection",
            "t_beam": "TeeSection", "i_sec": "ISection",
            "general": "GeneralSection", "gen": "GeneralSection",
            "octagonal": "OctagonalSection", "node": "Node",
            "frame": "FrameElement", "pattern": "LoadPattern",
        }
        self.families.update(adapter_cases.families)
        self.constructors.update(adapter_cases.constructors)
        self.alias_names.update(adapter_cases.alias_names)

    def readable_fields(self, obj):
        if is_dataclass(obj):
            result = {field.name for field in fields(obj)}
        else:
            result = {name for name in vars(obj) if not name.startswith("_")}
        result.update(name for name, item in vars(type(obj)).items()
                      if isinstance(item, property) and not name.startswith("_"))
        return result

    def writable_fields(self, family, obj, model=None):
        if family in adapter_cases.families:
            return adapter_cases.writable_fields(family, obj, model)
        if isinstance(obj, _NESTED):
            result = {field.name for field in fields(obj)}
            # These require dedicated workflow/catalog/topology validation. Saved
            # definitions remain inspectable and cloneable without rewriting them.
            result -= {"native_hysteresis_backup", "os_params", "user_points",
                       "frame_section_name", "tie_paths", "tie_supported_x",
                       "tie_supported_y", "cm_xcrn", "cm_rt", "cm_xcrp"}
            if isinstance(obj, ManderConfinementData):
                result.discard("tie_bar_material")
            if isinstance(obj, ManderConfinementData) and obj.source_mode == "frame":
                return set()
            return result
        if family not in self.families or type(obj) not in self.families[family]:
            return set()
        if family == "materials":
            if obj.derived_from:
                return set()
            return {field.name for field in fields(obj)} - {"name", "derived_from", "mat_type"}
        if family == "sections":
            if is_nonprismatic_section(obj):
                return set()
            constructor = inspect.signature(type(obj)).parameters
            result = set(constructor) - {"name", "props", "props_dict", "color"}
            result.update({"modifiers", "reinforcement", "color"})
            if type(obj) is GeneralSection:
                result.update(_GENERAL_INPUTS)
            if isinstance(obj, OctagonalSection):
                result -= {"d", "material"}
            return result
        if family == "nodes":
            return {"x", "y", "z", "restraints", "mass", "label"}
        if family == "elements":
            return {"node_i", "node_j", "section", "beta_angle", "end_offset_i",
                    "end_offset_j", "rigid_zone_factor", "cardinal_point",
                    "joint_offset_i", "joint_offset_j", "releases_i", "releases_j", "label"}
        return {"pattern_type", "self_weight_multiplier"}

    def coerce_value(self, obj, field, value, model, family):
        if family in adapter_cases.families:
            return adapter_cases.coerce_value(obj, field, value, model, family)
        if field not in self.writable_fields(family, obj):
            raise ValueError(f"{field} is not a supported writable input")
        label = f"{type(obj).__name__}.{field}"
        if isinstance(obj, Material) and field == "nonlinear" and obj.nonlinear is not None:
            previous = obj.nonlinear.mander
            if previous is not None and (previous.source_mode == "frame" or previous.tie_bar_material):
                raise ValueError("Replacing frame/tie-sourced nonlinear definitions requires the material dialog workflow")
        if isinstance(obj, Section) and field == "reinforcement" and obj.reinforcement is not None:
            if obj.reinforcement.tie_paths:
                raise ValueError("Replacing explicit hoop topology requires the section modeling workflow")
        reference = {"material": "materials", "section": "sections",
                     "node_i": "nodes", "node_j": "nodes"}.get(field)
        if reference and isinstance(obj, (Section, FrameElement)):
            if model is None:
                raise ValueError(f"{label} requires a model reference")
            collection = getattr(model, reference)
            key = value
            if not isinstance(key, (str, int)) or isinstance(key, bool) or key not in collection:
                raise ValueError(f"{label}: {reference} reference {value!r} was not found")
            return collection[key]
        if is_dataclass(obj):
            result = _typed(value, get_type_hints(type(obj))[field], label)
        elif field == "reinforcement":
            result = None if value is None else _typed(value, ReinforcementData, label)
        elif field == "modifiers":
            if not isinstance(value, dict) or set(value) != set(obj.modifiers):
                raise ValueError("modifiers must contain exactly the existing modifier keys")
            result = {key: _number(item, key, nonnegative=True) for key, item in value.items()}
        elif field == "color":
            if not isinstance(value, (list, tuple)) or len(value) != 4:
                raise ValueError("color must contain four RGBA components")
            result = tuple(_number(item, "color component", nonnegative=True) for item in value)
            if any(item > 1 for item in result):
                raise ValueError("color components must be between zero and one")
        elif field in {"restraints", "releases_i", "releases_j"}:
            result = _boolean_vector(value, label)
        elif field == "mass":
            if value is None:
                result = None
            else:
                if not isinstance(value, (list, tuple)) or len(value) != 6:
                    raise ValueError(f"{label} requires six nonnegative numbers [Mx, My, Mz, Rx, Ry, Rz]")
                vals = [_number(item, label, nonnegative=True) for item in value]
                result = vals if any(v > 0.0 for v in vals) else None
        elif field in {"joint_offset_i", "joint_offset_j"}:
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise ValueError(f"{label} requires three coordinates")
            result = np.array([_number(item, label) for item in value])
        elif field == "cardinal_point":
            result = _typed(value, int, label)
            if not 1 <= result <= 11:
                raise ValueError("cardinal_point must be between 1 and 11")
        elif field in {"pattern_type", "label"}:
            result = _typed(value, str, label)
            if not result.strip():
                raise ValueError(f"{label} must not be empty")
        else:
            result = _number(value, label)
        enum = _ENUMS.get((type(obj), field))
        if enum is not None and result not in enum:
            raise ValueError(f"{label} must be one of {sorted(enum)}")
        if isinstance(obj, NonlinearMaterialData):
            if field in {"os_concrete_model", "os_steel_model"}:
                from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS
                catalog = CONCRETE_MODELS if field == "os_concrete_model" else STEEL_MODELS
                if result not in catalog:
                    raise ValueError(f"Unknown OpenSees material model {result!r}")
            elif field == "os_confinement_model":
                from core.opensees_port.os_confinement import MODELS
                if result not in MODELS:
                    raise ValueError(f"Unknown confinement model {result!r}")
            elif field == "hysteresis_type" and model is not None:
                from core.opensees_port.os_capabilities import is_opensees, hysteresis_supported
                if is_opensees(model) and not hysteresis_supported(result):
                    raise ValueError(f"{result} is unavailable for the OpenSees engine")
        if isinstance(obj, (ManderConfinementData, ReinforcementData)):
            if isinstance(result, (int, float)) and not isinstance(result, bool):
                _number(result, label, nonnegative=True)
            if field in {"num_x_legs", "num_y_legs", "num_ties_3dir", "num_ties_2dir"} and model is not None:
                if getattr(model, "analysis_engine", "native") != "opensees":
                    if not float(result).is_integer():
                        raise ValueError("Native confinement requires integral tie leg counts")
                else:
                    from core.mander_model import effective_leg_count
                    inactive = isinstance(obj, ManderConfinementData) and obj.mander_type != "Confined_Rect"
                    result = effective_leg_count(result, allow_incomplete=inactive or result == getattr(obj, field))
            if field in {"long_bar_material", "tie_bar_material", "slab_bar_material"} and result and model is not None:
                material = model.materials.get(result)
                if material is None or material.mat_type.lower() != "rebar":
                    raise ValueError(f"{label} must reference a Rebar material")
        return result

    def finalize(self, family, model, key, changed_fields=()):
        if family in adapter_cases.families:
            return adapter_cases.finalize(family, model, key, changed_fields)
        obj = getattr(model, family)[key]
        if type(obj) not in self.families[family]:
            raise ValueError(f"Unsupported {family} type {type(obj).__name__}")
        changed = {name.split(".")[0] for name in changed_fields}
        if family == "materials":
            self._validate_material(obj, model)
            if changed & {"E", "fy", "fu", "nonlinear"}:
                for mat in model.materials.values():
                    mander = getattr(getattr(mat, "nonlinear", None), "mander", None)
                    if mander is not None and mander.tie_bar_material == obj.name:
                        raise ValueError("Tie material edits with stored confinement require the material dialog workflow")
            if "nu" in changed and any(type(sec) is OctagonalSection and sec.material is obj
                                       for sec in model.sections.values()):
                raise ValueError("Poisson ratio edits for octagonal section materials require the section FEM workflow")
            old_twins = {name: mat for name, mat in model.materials.items()
                         if mat.derived_from == obj.name}
            refresh_derived_twins(model, obj.name)
            for name, previous in old_twins.items():
                previous.__dict__.update(model.materials[name].__dict__)
                model.materials[name] = previous
            self.rebind_materials(model)
        elif family == "sections":
            if is_nonprismatic_section(obj):
                raise ValueError("Nonprismatic sections must be edited via the Nonprismatic Section workflow")
            if "material" in changed:
                ok_mat, msg_mat = check_section_material_change_allowed(model, obj.name, obj.material.name)
                if not ok_mat:
                    raise ValueError(msg_mat)
            self._validate_section(obj, model)
            geometry_fields = set(inspect.signature(type(obj)).parameters) - {
                "name", "material", "props", "props_dict", "color"}
            if changed & (geometry_fields | {"reinforcement"}):
                if obj.reinforcement is not None and obj.reinforcement.tie_paths:
                    raise ValueError("Section edits with explicit hoop topology require the section modeling workflow")
                for mat in model.materials.values():
                    mander = getattr(getattr(mat, "nonlinear", None), "mander", None)
                    if mander is not None and mander.source_mode == "frame" and mander.frame_section_name == obj.name:
                        raise ValueError("Section changes with frame-sourced confinement require the material dialog workflow")
            if changed & geometry_fields and type(obj) is not GeneralSection:
                kwargs = {name: getattr(obj, name) for name in geometry_fields}
                calculated = type(obj)(obj.name, obj.material, **kwargs)
                for name in _DERIVED:
                    if name in vars(calculated):
                        setattr(obj, name, getattr(calculated, name))
            for frame in model.elements.values():
                if frame.section.name == obj.name:
                    frame.section = obj
            for np_name in nonprismatic_referencing_section(model, obj.name):
                np_sec = model.sections.get(np_name)
                if np_sec is not None and hasattr(np_sec, "sync_summary"):
                    np_sec.sync_summary(model.sections)
        elif family == "nodes":
            for axis in ("x", "y", "z"):
                _number(getattr(obj, axis), axis)
            _boolean_vector(obj.restraints, "restraints")
            coordinates_changed = bool(changed & {"x", "y", "z"})
            if coordinates_changed:
                if any(key in link.get("nodes", ()) for link in model.links.values() if isinstance(link, dict)):
                    raise ValueError("Node coordinate edits attached to links require the link modeling workflow")
                if obj.diaphragm_name or any(key in {getattr(node, "id", node) for node in constraint.nodes}
                                             for constraint in model.constraints.values()):
                    raise ValueError("Node coordinate edits in diaphragms require the constraint modeling workflow")
                connected_frames = {frame.id for frame in model.elements.values()
                                    if frame.node_i.id == key or frame.node_j.id == key}
                if any(connected_frames.intersection(tendon.host_element_ids) for tendon in model.tendons.values()):
                    raise ValueError("Node coordinate edits on tendon hosts require the tendon modeling workflow")
            for collection in (model.elements, model.tendons, model.cables):
                for member in collection.values():
                    if member.node_i.id == key or member.node_j.id == key:
                        if coordinates_changed and collection is not model.elements:
                            raise ValueError("Node coordinate edits attached to tendons/cables require their modeling workflow")
                        if member.length() <= 0:
                            raise ValueError("Node update would create a zero-length member")
                        if collection is model.elements:
                            self._validate_frame(member, model)
            if coordinates_changed and any(key in area.nodes if isinstance(area.nodes[0], int) else
                   any(node.id == key for node in area.nodes)
                   for area in (*model.area_elements.values(), *model.slabs.values()) if area.nodes):
                raise ValueError("Node coordinate edits attached to area elements require the area modeling workflow")
        elif family == "elements":
            self._validate_frame(obj, model)
            if changed & {"node_i", "node_j"}:
                if any(key in getattr(tendon, "host_element_ids", []) for tendon in model.tendons.values()):
                    raise ValueError("Frame connectivity edits with tendon hosts require the tendon modeling workflow")
                if any(load.element_id == key for load in model.loads if hasattr(load, "element_id")):
                    raise ValueError("Frame connectivity edits with assigned loads require the frame modeling workflow")
        else:
            _number(obj.self_weight_multiplier, "self_weight_multiplier")
            if changed and obj.auto_lateral != "None":
                raise ValueError("Automatic lateral patterns require their dedicated modeling workflow")
        return obj

    def _validate_material(self, obj, model):
        _number(obj.E, "E", positive=True)
        _number(obj.nu, "nu")
        if not -1 < obj.nu < .5:
            raise ValueError("nu must be between -1 and 0.5")
        _number(obj.density, "density", nonnegative=True)
        for name in ("fy", "fu", "fye", "fue"):
            _number(getattr(obj, name), name, nonnegative=True)
        if obj.mat_type.lower() in {"steel", "rebar", "tendon"} and obj.fu and obj.fu < obj.fy:
            raise ValueError("Reported fu must be at least fy; zero preserves missing fu")
        if obj.damping:
            for item in fields(obj.damping):
                _number(getattr(obj.damping, item.name), item.name, nonnegative=True)
            if obj.damping.modal_ratio > 1:
                raise ValueError("modal_ratio must be between zero and one")
        nl = obj.nonlinear
        if nl:
            from core.opensees_port.os_capabilities import is_opensees, hysteresis_supported
            if is_opensees(model) and not hysteresis_supported(nl.hysteresis_type):
                raise ValueError(f"{nl.hysteresis_type} is unavailable for the OpenSees engine")
            for name in ("eps_c0", "eps_cu", "rebar_eps_sh", "rebar_eps_su",
                         "steel_eps_sh", "steel_eps_su", "steel_eps_rupture"):
                _number(getattr(nl, name), name, positive=True)
            if nl.eps_cu < nl.eps_c0 or nl.rebar_eps_su < nl.rebar_eps_sh or not (
                    nl.steel_eps_sh <= nl.steel_eps_su <= nl.steel_eps_rupture):
                raise ValueError("Ultimate strains must follow peak/hardening strains")
            if nl.core_eps_cu_user >= 0:
                raise ValueError("core_eps_cu_user uses negative compression strain")
            _number(nl.core_eps_cu_user, "core_eps_cu_user")
            from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS
            from core.opensees_port.os_confinement import MODELS
            if nl.os_concrete_model not in CONCRETE_MODELS or nl.os_steel_model not in STEEL_MODELS:
                raise ValueError("Unknown OpenSees material model")
            if nl.os_confinement_model not in MODELS:
                raise ValueError("Unknown OpenSees confinement model")
            if nl.mander:
                for item in fields(nl.mander):
                    value = getattr(nl.mander, item.name)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        _number(value, item.name, nonnegative=True)
                tie_name = nl.mander.tie_bar_material
                if tie_name and (tie_name not in model.materials or model.materials[tie_name].mat_type.lower() != "rebar"):
                    raise ValueError("Confinement tie_bar_material must reference a Rebar material")
                if nl.mander.source_mode == "frame" and nl.mander.frame_section_name not in model.sections:
                    raise ValueError("Confinement frame section reference is missing")
                for name in ("num_x_legs", "num_y_legs"):
                    self._validate_legs(getattr(nl.mander, name), model)
            if is_opensees(model) and obj.mat_type.lower() in {"steel", "rebar"} and obj.fu == 0:
                from core.opensees_port.os_materials import missing_fu_option_reason
                reason = missing_fu_option_reason(nl.os_steel_model, nl.os_params)
                if reason:
                    raise ValueError(reason)

    @staticmethod
    def _validate_legs(value, model):
        if getattr(model, "analysis_engine", "native") == "opensees":
            from core.mander_model import effective_leg_count
            effective_leg_count(value, allow_incomplete=True)
        elif not float(value).is_integer():
            raise ValueError("Native confinement requires integral tie leg counts")

    def _validate_section(self, obj, model):
        if obj.material.name not in model.materials:
            raise ValueError("Section material is missing")
        obj.material = model.materials[obj.material.name]
        dims = set(inspect.signature(type(obj)).parameters) - {
            "name", "material", "props", "props_dict", "color"}
        for name in dims:
            _number(getattr(obj, name), name, positive=(name != "flange_offset"))
        if isinstance(obj, PipeSection) and obj.t * 2 >= obj.d:
            raise ValueError("Pipe thickness must be less than half the diameter")
        if isinstance(obj, TubeSection) and (obj.tf * 2 >= obj.d or obj.tw * 2 >= obj.b):
            raise ValueError("Tube thicknesses must leave positive inner dimensions")
        if isinstance(obj, ISection) and (obj.t_top + obj.t_bot >= obj.h or
                                         obj.t_web >= min(obj.w_top, obj.w_bot)):
            raise ValueError("I-section dimensions must leave a positive web and flange projections")
        if isinstance(obj, TeeSection) and (obj.t_flange >= obj.h or obj.b_web > obj.b_flange or
                                            abs(obj.flange_offset) > 0.5 * (obj.b_flange - obj.b_web) + 1e-12):
            raise ValueError("Tee-section dimensions must leave positive web/flange clearance and valid flange offset")
        if type(obj) is GeneralSection:
            for name in _GENERAL_INPUTS - {"theta_p"}:
                _number(getattr(obj, name), name, positive=(name == "A"), nonnegative=True)
            _number(obj.theta_p, "theta_p")
        self.coerce_value(obj, "color", obj.color, model, "sections")
        self.coerce_value(obj, "modifiers", obj.modifiers, model, "sections")
        reinf = obj.reinforcement
        if reinf:
            for item in fields(reinf):
                value = getattr(reinf, item.name)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    _number(value, item.name, nonnegative=True)
            for name in ("long_bar_material", "tie_bar_material", "slab_bar_material"):
                value = getattr(reinf, name)
                if value and (value not in model.materials or model.materials[value].mat_type.lower() != "rebar"):
                    raise ValueError(f"{name} must reference a Rebar material")
            for name in ("long_bar_size", "tie_bar_size", "top_bar_size", "bottom_bar_size",
                         "slab_top_bar_size", "slab_bottom_bar_size"):
                value = getattr(reinf, name)
                if value and value not in {bar["id"] for bar in model.rebar_sizes}:
                    raise ValueError(f"{name} references an undefined bar size")
            depth = getattr(obj, "d", getattr(obj, "h", math.inf))
            width = getattr(obj, "b", getattr(obj, "b_web", depth))
            if (getattr(model, "analysis_engine", "native") == "opensees"
                    and isinstance(obj, RectangularSection) and reinf.design_type == "column"):
                from core.reinforcement_geometry import rectangular_covers
                c2, c3 = rectangular_covers(reinf)
                if 2*c2 >= width or 2*c3 >= depth:
                    raise ValueError("Directional covers must leave a positive reinforced core in both axes")
            elif reinf.clear_cover * 2 >= min(depth, width):
                raise ValueError("clear_cover must leave a positive reinforced core")
            for name in ("num_ties_3dir", "num_ties_2dir"):
                self._validate_legs(getattr(reinf, name), model)

    @staticmethod
    def _validate_frame(obj, model):
        if obj.node_i.id not in model.nodes or obj.node_j.id not in model.nodes or obj.section.name not in model.sections:
            raise ValueError("Frame references are missing")
        obj.node_i = model.nodes[obj.node_i.id]
        obj.node_j = model.nodes[obj.node_j.id]
        obj.section = model.sections[obj.section.name]
        if obj.length() <= 0:
            raise ValueError("Frames must have positive length")
        _number(obj.beta_angle, "beta_angle")
        _boolean_vector(obj.releases_i, "releases_i")
        _boolean_vector(obj.releases_j, "releases_j")
        if type(obj.cardinal_point) is not int or not 1 <= obj.cardinal_point <= 11:
            raise ValueError("cardinal_point must be an integer between 1 and 11")
        for name in ("joint_offset_i", "joint_offset_j"):
            vector = getattr(obj, name)
            if not isinstance(vector, (list, tuple, np.ndarray)) or len(vector) != 3:
                raise ValueError(f"{name} requires three coordinates")
            for value in vector:
                _number(value, name)
        for name in ("end_offset_i", "end_offset_j", "rigid_zone_factor"):
            _number(getattr(obj, name), name, nonnegative=True)
        if obj.rigid_zone_factor > 1:
            raise ValueError("rigid_zone_factor must be between zero and one")
        if obj.end_offset_i + obj.end_offset_j >= obj.length():
            raise ValueError("End offsets must leave a positive flexible span")

    @staticmethod
    def rebind_materials(model):
        for collection in (model.sections, model.area_sections, model.tendon_sections,
                           model.cable_sections, model.slabs):
            for item in collection.values():
                mat = getattr(item, "material", None)
                if mat is not None and mat.name in model.materials:
                    item.material = model.materials[mat.name]

    @staticmethod
    def has_material_dependencies(model, name):
        """Whether a legacy material type change would reinterpret another input."""
        for family in ("sections", "area_sections", "tendon_sections", "cable_sections", "slabs"):
            for item in getattr(model, family, {}).values():
                if getattr(getattr(item, "material", None), "name", None) == name:
                    return True
                reinforcement = getattr(item, "reinforcement", None)
                if reinforcement is not None and name in (
                        reinforcement.long_bar_material, reinforcement.tie_bar_material,
                        reinforcement.slab_bar_material):
                    return True
        for material in model.materials.values():
            if material.derived_from == name:
                return True
            mander = getattr(getattr(material, "nonlinear", None), "mander", None)
            if mander is not None and mander.tie_bar_material == name:
                return True
        for hinge in model.hinge_properties.values():
            if hinge.cover_material == name or any(fiber.get("material") == name for fiber in hinge.fibers):
                return True
        return False

    def create(self, family, model, type_name, kwargs):
        if family in adapter_cases.families:
            return adapter_cases.create(family, model, type_name, kwargs)
        type_name = self.alias_names.get(type_name, type_name)
        cls = self.constructors.get(type_name)
        if family not in self.families or cls not in self.families[family]:
            raise ValueError(f"Unsupported constructor {type_name!r} for {family}")
        kwargs = dict(kwargs)
        if cls in {Node, FrameElement}:
            if "id" in kwargs:
                raise ValueError("Object IDs are allocated by the model")
            signature = inspect.signature(cls)
            signature = signature.replace(parameters=[p for name, p in signature.parameters.items() if name != "id"])
        else:
            signature = inspect.signature(cls)
        bound = signature.bind(**kwargs)
        bound.apply_defaults()
        kwargs = dict(bound.arguments)
        if cls not in {Node, FrameElement}:
            name = kwargs["name"]
            if not isinstance(name, str) or not name.strip() or name.startswith("_"):
                raise ValueError("Definition name must be a nonempty public name")
            if name in getattr(model, family):
                raise ValueError(f"{family}.{name} already exists")
        if cls is Material:
            for item in fields(Material):
                if item.name in kwargs:
                    if item.name == "derived_from" and kwargs[item.name]:
                        raise ValueError("derived_from is managed by material dependencies")
                    if item.name == "name":
                        continue
                    if item.name in {"nonlinear", "damping"} and kwargs[item.name] is None:
                        continue
                    kwargs[item.name] = _typed(kwargs[item.name], get_type_hints(Material)[item.name], item.name)
            if kwargs["mat_type"] not in _ENUMS[Material, "mat_type"]:
                raise ValueError("Unsupported material type")
            obj = cls(**kwargs)
            self._validate_material(obj, model)
            return model.add_material(obj)
        if cls is Node:
            for name in ("x", "y", "z"):
                kwargs[name] = _number(kwargs[name], name)
            return model.add_node(**kwargs)
        if cls is FrameElement:
            for name, collection_name in (("node_i", "nodes"), ("node_j", "nodes"), ("section", "sections")):
                collection = getattr(model, collection_name)
                value = kwargs[name]
                if not isinstance(value, (str, int)) or isinstance(value, bool) or value not in collection:
                    raise ValueError(f"Missing {collection_name} reference {value!r}")
                kwargs[name] = collection[value]
            kwargs["beta_angle"] = _number(kwargs["beta_angle"], "beta_angle")
            candidate = cls(0, **kwargs)
            self._validate_frame(candidate, model)
            return model.add_element(kwargs["node_i"], kwargs["node_j"], kwargs["section"], kwargs["beta_angle"])
        if cls is LoadPattern:
            _typed(kwargs["pattern_type"], str, "pattern_type")
            _number(kwargs["self_weight_multiplier"], "self_weight_multiplier")
            model.add_load_pattern(kwargs["name"], kwargs["pattern_type"], kwargs["self_weight_multiplier"])
            return model.load_patterns[kwargs["name"]]
        material = kwargs["material"]
        if not isinstance(material, str) or material not in model.materials:
            raise ValueError(f"Missing material reference {material!r}")
        kwargs["material"] = model.materials[material]
        for name, value in kwargs.items():
            if name not in {"name", "material", "props", "props_dict", "color"}:
                kwargs[name] = _number(value, name, positive=(name != "flange_offset"))
        if cls is PipeSection and kwargs["t"] * 2 >= kwargs["d"]:
            raise ValueError("Pipe thickness must be less than half the diameter")
        if cls is TubeSection and (kwargs["tf"] * 2 >= kwargs["d"] or kwargs["tw"] * 2 >= kwargs["b"]):
            raise ValueError("Tube thicknesses must leave positive inner dimensions")
        if cls is ISection and (kwargs["t_top"] + kwargs["t_bot"] >= kwargs["h"] or
                               kwargs["t_web"] >= min(kwargs["w_top"], kwargs["w_bot"])):
            raise ValueError("I-section dimensions must leave a positive web and flange projections")
        if cls is TeeSection and (kwargs["t_flange"] >= kwargs["h"] or kwargs["b_web"] > kwargs["b_flange"] or
                                  abs(kwargs["flange_offset"]) > 0.5 * (kwargs["b_flange"] - kwargs["b_web"]) + 1e-12):
            raise ValueError("Tee-section dimensions must leave positive web/flange clearance and valid flange offset")
        if cls is OctagonalSection and kwargs.get("props") is None:
            raise ValueError("Octagonal creation requires saved FEM properties; use the section FEM workflow for new geometry")
        if kwargs.get("color") is not None:
            color = kwargs["color"]
            if not isinstance(color, (list, tuple)) or len(color) != 4 or any(
                    _number(component, "color component", nonnegative=True) > 1 for component in color):
                raise ValueError("color must contain four RGBA components between zero and one")
        for name in ("props", "props_dict"):
            if kwargs.get(name) is not None:
                _finite_data(kwargs[name], name)
                if not isinstance(kwargs[name], dict):
                    raise ValueError(f"{name} must be a property object")
                allowed = _GENERAL_INPUTS | {"As2", "As3", "S33", "S22", "Z33", "Z22", "r33", "r22"}
                if set(kwargs[name]) - allowed:
                    raise ValueError(f"Unsupported property keys in {name}")
                for prop_name, value in kwargs[name].items():
                    _number(value, prop_name, nonnegative=(prop_name != "theta_p"))
        obj = cls(**kwargs)
        self._validate_section(obj, model)
        return model.add_section(obj)


REGISTRY = FamilyRegistry()
