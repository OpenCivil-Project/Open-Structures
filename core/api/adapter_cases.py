"""Reviewed case, combination and mass-source inputs for the model adapter.

Constructors and their default objects supply the schema. The small writable
sets reflect currently validated workflows; advanced cases remain inspectable
and cloneable, with their saved numerical settings preserved.
"""
import inspect
import math
import copy

from core.model import LoadCase, LoadCombination, MassSource


families = {
    "load_cases": (LoadCase,),
    "load_combos": (LoadCombination,),
    "mass_sources": (MassSource,),
}
constructors = {cls.__name__: cls for classes in families.values() for cls in classes}
alias_names = {"case": "LoadCase", "combo": "LoadCombination", "mass_source": "MassSource"}
_defaults = {cls: cls("Adapter schema") for cls in constructors.values()}
_WRITABLE_CASES = {
    "Linear Static": {"loads"},
    "Nonlinear Static": {"opensees"},
    "Staged Analysis": {"loads", "staged_initial_active", "stages"},
    "Modal": {"mass_source", "num_modes", "modal_fiber_hinges"},
}


def readable_fields(obj):
    if type(obj) not in _defaults:
        return set()
    return {name for name in vars(obj) if not name.startswith("_")}


def writable_fields(family, obj, model=None):
    if family not in families or type(obj) not in families[family]:
        return set()
    declared = set(vars(_defaults[type(obj)]))
    if family == "load_cases":
        if obj.case_type == "Nonlinear Static" and getattr(model,"analysis_engine","native") != "opensees":
            return set()
        return declared & _WRITABLE_CASES.get(obj.case_type, set())
    return declared - {"name"}


def _name(value, label):
    if not isinstance(value, str) or not value.strip() or value.startswith("_"):
        raise ValueError(f"{label} must be a nonempty public name")
    if any(char in "/\\" or ord(char) < 32 for char in value):
        raise ValueError(f"{label} must not contain path separators or control characters")
    return value


def _number(value, label, *, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    if nonnegative and value < 0:
        raise ValueError(f"{label} must be nonnegative")
    return float(value)


def _pairs(value, collection, label, *, nonnegative=False):
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be a list of [name, factor] pairs")
    result = []
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"{label} requires [name, factor] pairs")
        name = _name(pair[0], label)
        if name not in collection:
            raise ValueError(f"{label}: reference {name!r} was not found")
        result.append((name, _number(pair[1], label, nonnegative=nonnegative)))
    return result


def coerce_value(obj, field, value, model, family):
    if field not in writable_fields(family, obj, model):
        raise ValueError(f"{field} is not a supported writable input")
    label = f"{type(obj).__name__}.{field}"
    if field=="opensees":
        from core.model import default_opensees_block, get_opensees_block
        from core.opensees_port.os_bond import connection_settings
        from core.opensees_port.os_integration import canonical, signed_hinge_option
        if getattr(model,"analysis_engine","native")!="opensees" or not isinstance(value,dict):
            raise ValueError("OpenSees case settings require an OpenSees model and a settings object")
        if set(value)-set(default_opensees_block())-{"bar_slip"}:raise ValueError("Unknown OpenSees case setting")
        block={**copy.deepcopy(get_opensees_block(obj)),**copy.deepcopy(value)}
        block["integration"] = canonical(block["integration"])
        if not isinstance(block["member_options"],dict) or set(map(str,block["member_options"]))-set(map(str,model.elements)):
            raise ValueError("OpenSees assignment references an unknown member")
        for opt in block["member_options"].values():
            if not isinstance(opt, dict):
                raise ValueError("OpenSees member settings must be an object")
            signed_hinge_option(opt)
            if "integration" in opt:
                opt["integration"] = canonical(opt["integration"])
        return connection_settings(block)
    if field in ("staged_initial_active", "stages"):
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"{label} must be a list")
        return copy.deepcopy(list(value))
    if field in ("loads", "load_patterns"):
        return _pairs(value, model.load_patterns, label, nonnegative=field == "load_patterns")
    if field == "cases":
        return _pairs(value, set(model.load_cases) | set(model.load_combos), label)
    if field == "mass_source":
        value = _name(value, label)
        if value != "Default" and value not in model.mass_sources:
            raise ValueError(f"{label}: mass source {value!r} was not found")
        return value
    if field == "combo_type":
        if value not in ("Linear Add", "Envelope"):
            raise ValueError("combo_type must be Linear Add or Envelope")
        return value
    default = getattr(_defaults[type(obj)], field)
    if type(default) is bool:
        if type(value) is not bool:
            raise ValueError(f"{label} must be a boolean")
        return value
    if type(default) is int:
        if type(value) is not int or value < 1:
            raise ValueError(f"{label} must be a positive integer")
        return value
    raise ValueError(f"{label} has no supported input type")


def _case_dependencies(model, name, visiting=None, done=None):
    visiting = set() if visiting is None else visiting
    done = set() if done is None else done
    if name in visiting:
        raise ValueError("Load case dependency cycle detected")
    if name in done:
        return
    case = model.load_cases[name]
    visiting.add(name)
    continued = getattr(case, "continue_from_case", None)
    if continued:
        if continued not in model.load_cases:
            raise ValueError(f"Missing continued load case {continued!r}")
        pred = model.load_cases[continued]
        is_cur_nl_static = case.case_type == "Nonlinear Static"
        is_cur_th = case.case_type == "Time History"
        is_cur_nl_th = is_cur_th and getattr(case, "th_subtype", "Nonlinear") == "Nonlinear"
        is_cur_lin_th = is_cur_th and not is_cur_nl_th
        is_pred_lin_static = pred.case_type == "Linear Static"
        is_pred_nl_static = pred.case_type == "Nonlinear Static"
        is_pred_nl_th = (
            pred.case_type == "Time History"
            and getattr(pred, "th_subtype", "Nonlinear") == "Nonlinear"
        )
        if is_cur_nl_static:
            if not is_pred_nl_static:
                raise ValueError("Nonlinear Static continuation requires another Nonlinear Static case")
        elif is_cur_nl_th:
            if not (is_pred_lin_static or is_pred_nl_static or is_pred_nl_th):
                raise ValueError("Time History continuation requires a Linear Static, Nonlinear Static, or Nonlinear Time History case")
        elif is_cur_lin_th:
            if not is_pred_lin_static:
                raise ValueError("Linear Time History continuation requires a Linear Static case")
        else:
            raise ValueError("Case continuation requires Nonlinear Static or Time History cases")
        _case_dependencies(model, continued, visiting, done)
    modal = getattr(case, "modal_case", None)
    if modal:
        if modal not in model.load_cases or model.load_cases[modal].case_type != "Modal":
            raise ValueError(f"Missing Modal case dependency {modal!r}")
        _case_dependencies(model, modal, visiting, done)
    visiting.remove(name)
    done.add(name)


def _combination_dependencies(model, name, visiting=None, done=None):
    visiting = set() if visiting is None else visiting
    done = set() if done is None else done
    if name in visiting:
        raise ValueError("Load combination dependency cycle detected")
    if name in done:
        return
    visiting.add(name)
    combo = model.load_combos[name]
    pairs = _pairs(combo.cases, set(model.load_cases) | set(model.load_combos), "cases")
    for dependency, _factor in pairs:
        if dependency in model.load_cases and dependency in model.load_combos:
            raise ValueError(f"Ambiguous case/combination reference {dependency!r}")
        if dependency in model.load_cases and model.load_cases[dependency].case_type == "Staged Analysis":
            raise ValueError("Load combinations cannot reference Staged Analysis; select an accepted stage directly")
        if dependency in model.load_combos:
            _combination_dependencies(model, dependency, visiting, done)
    visiting.remove(name)
    done.add(name)


def finalize(family, model, key, changed_fields=()):
    obj = getattr(model, family)[key]
    if type(obj) not in families[family]:
        raise ValueError(f"Unsupported {family} type {type(obj).__name__}")
    _name(obj.name, "name")
    if obj.name != key:
        raise ValueError("Definition name must match its registry key")
    if family == "load_cases":
        # Advanced controls are preserved; only references are checked on clones.
        _pairs(obj.loads, model.load_patterns, "loads")
        if obj.case_type == "Staged Analysis":
            from core.staged_analysis import model_to_raw, validate_staged_case
            validate_staged_case(model_to_raw(model), obj, getattr(model, "analysis_engine", "native"))
        if obj.mass_source != "Default" and obj.mass_source not in model.mass_sources:
            raise ValueError(f"Missing mass source {obj.mass_source!r}")
        if obj.case_type == "Modal":
            coerce_value(obj, "num_modes", obj.num_modes, model, family)
            coerce_value(obj, "modal_fiber_hinges", obj.modal_fiber_hinges, model, family)
        node_id = getattr(obj, "disp_control_node_id", None)
        if node_id is not None and (type(node_id) is not int or node_id not in model.nodes):
            raise ValueError("Missing displacement control node")
        for field, collection in (("rsa_loads", model.functions), ("ltha_loads", model.th_functions)):
            for item in getattr(obj, field, ()):
                if not isinstance(item, (list, tuple)) or len(item) != 3 or item[1] not in collection:
                    raise ValueError(f"{field} requires a defined function reference")
                _number(item[2], field)
        for item in getattr(obj, "th_pattern_loads", ()):
            if not isinstance(item, (list, tuple)) or len(item) not in (3, 4):
                raise ValueError("th_pattern_loads requires (pattern, function, scale[, arrival_time])")
            if item[0] not in model.load_patterns:
                raise ValueError(f"th_pattern_loads: missing load pattern {item[0]!r}")
            if item[1] not in model.th_functions:
                raise ValueError(f"th_pattern_loads: missing time history function {item[1]!r}")
            _number(item[2], "th_pattern_loads")
            if len(item) == 4:
                _number(item[3], "th_pattern_loads", nonnegative=True)
        for item in getattr(obj, "th_initial_conditions", ()):
            if not isinstance(item, (list, tuple)) or len(item) != 4:
                raise ValueError("th_initial_conditions requires (node_id, dof, u0, v0)")
            if int(item[0]) not in model.nodes:
                raise ValueError(f"th_initial_conditions: missing joint {item[0]!r}")
            _number(item[2], "th_initial_conditions")
            _number(item[3], "th_initial_conditions")
        _case_dependencies(model, key)
    elif family == "load_combos":
        coerce_value(obj, "combo_type", obj.combo_type, model, family)
        _combination_dependencies(model, key)
    else:
        for field in writable_fields(family, obj):
            coerce_value(obj, field, getattr(obj, field), model, family)
    return obj


def create(family, model, type_name, kwargs):
    type_name = alias_names.get(type_name, type_name)
    cls = constructors.get(type_name)
    if family not in families or cls not in families[family]:
        raise ValueError(f"Unsupported constructor {type_name!r} for {family}")
    kwargs = dict(kwargs)
    signature = inspect.signature(cls)
    constructor_args = {key: kwargs.pop(key) for key in list(kwargs) if key in signature.parameters}
    bound = signature.bind(**constructor_args)
    bound.apply_defaults()
    name = _name(bound.arguments["name"], "name")
    if name in getattr(model, family):
        raise ValueError(f"{family}.{name} already exists")
    if family in ("load_cases", "load_combos"):
        other = model.load_combos if family == "load_cases" else model.load_cases
        if name in other:
            raise ValueError(f"Case/combination name {name!r} already exists")
    obj = cls(**bound.arguments)
    if cls is LoadCase and (obj.case_type not in _WRITABLE_CASES or
                           (obj.case_type == "Nonlinear Static" and getattr(model, "analysis_engine", "native") != "opensees")):
        raise ValueError("Create supports Linear Static, Modal and Staged Analysis cases; clone saved advanced cases")
    for field, value in kwargs.items():
        setattr(obj, field, coerce_value(obj, field, value, model, family))
    getattr(model, family)[name] = obj
    finalize(family, model, name, kwargs)
    if family == "load_cases":
        model.add_load_case(obj)
    return obj
