"""Controlled, introspected model access shared by scripts and both terminals.

Numbers use existing core SI inputs, independent of display units. Material
density retains the existing unit-weight convention (N/m³).
Reflection describes registered inputs; it never grants arbitrary method or
attribute access. Mutations validate an isolated candidate before committing.
"""

import builtins
import copy
import inspect as introspection
import json
import math
import re
from dataclasses import is_dataclass

from core.model import StructuralModel
from .adapter_families import REGISTRY
from .transactions import commit_edit


def _tokens(path):
    if not isinstance(path, str) or not path:
        raise ValueError("Use a nonempty registered model path")
    tokens = []
    pos = 0
    while pos < len(path):
        if path[pos] == "[":
            decoder = json.JSONDecoder()
            try:
                key, end = decoder.raw_decode(path, pos + 1)
            except ValueError as error:
                raise ValueError("Bracket keys must be JSON strings or integer IDs") from error
            if end >= len(path) or path[end] != "]" or isinstance(key, bool) or not isinstance(key, (str, int)):
                raise ValueError("Bracket keys must be JSON strings or integer IDs")
            tokens.append(key)
            pos = end + 1
        else:
            match = re.match(r"[^.\[\]]+", path[pos:])
            if not match:
                raise ValueError("Invalid model path")
            tokens.append(match.group())
            pos += len(match.group())
        if pos < len(path) and path[pos] == ".":
            pos += 1
            if pos == len(path) or path[pos] in ".[":
                raise ValueError("Invalid model path")
        elif pos < len(path) and path[pos] != "[":
            raise ValueError("Invalid model path")
    if any(isinstance(token, str) and (not token or token.startswith("_")) for token in tokens):
        raise ValueError("Private paths are not exposed")
    return tokens


def _key(collection, token):
    if token in collection:
        return token
    if isinstance(token, str) and re.fullmatch(r"\d+", token) and int(token) in collection:
        return int(token)
    raise KeyError(f"Model entry {token!r} not found")


def _plain(value, seen=None):
    """Return detached data, with references represented by canonical names/IDs."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Exposed model values must be finite")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "tolist"):
        return _plain(value.tolist(), seen)
    seen = builtins.set() if seen is None else seen
    if isinstance(value, dict):
        return {key: _plain(item, seen) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item, seen) for item in value]
    if id(value) in seen:
        return getattr(value, "name", getattr(value, "id", None))
    seen = seen | {id(value)}
    result = {}
    for name in sorted(REGISTRY.readable_fields(value)):
        item = getattr(value, name)
        if name in ("material", "section", "node_i", "node_j"):
            result[name] = getattr(item, "name", getattr(item, "id", None))
        else:
            result[name] = _plain(item, seen)
    return result


def _finite(value, name="value"):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


def _typed(value, kind, name):
    if kind is float:
        return float(_finite(value, name))
    if kind is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be an integer")
    elif kind is bool:
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be a boolean")
    elif kind is str:
        if not isinstance(value, str):
            raise ValueError(f"{name} must be a string")
    elif kind is list:
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"{name} must be a list")
        value = list(value)
        for item in value:
            _finite(item, name)
    return value


# Only reviewed modeling methods. Their signatures/defaults remain authoritative.
OPERATIONS = {
    "divide_frame_by_number": {"element_id": int, "num_frames": int},
    "divide_frame_at_params": {"element_id": int, "t_values": list},
    "divide_frame_at_coordinate_plane": {"element_id": int, "plane": str, "coordinate": float},
    "divide_frame_at_grid_planes": {"element_id": int},
    "assign_joint_load": {"node_id": int, "pattern_name": str},
    "assign_ground_displacement": {"node_id": int, "pattern_name": str},
    "assign_member_load": {"element_id": int, "pattern_name": str, "distances": list, "magnitudes": list},
    "assign_member_point_load": {"element_id": int, "pattern_name": str, "force": float,
                                 "dist": float, "is_relative": bool, "coord_system": str, "direction": str},
}


class ModelAdapter:
    """Bind to a model or a provider returning the current session's model.

    ``mutation_runner(edit, label)`` may integrate the validated candidate with
    a host Undo stack. The runner must call edit on a candidate and commit only
    on success. The default runner provides atomic in-memory edits and Undo.
    """

    def __init__(self, model, *, mutation_runner=None):
        self._provider = model if callable(model) else lambda: model
        self._runner = mutation_runner
        self._undo = []
        self._redo = []
        self._session = None

    @property
    def model(self):
        model = self._provider()
        if model is None:
            raise RuntimeError("No active model")
        if model is not self._session:
            self._undo.clear()
            self._redo.clear()
            self._session = model
        return model

    def _guard(self):
        model = self.model
        if any(getattr(model, name, False) for name in ("is_locked", "locked", "analysis_running")):
            raise RuntimeError("Model is locked or an analysis is active")
        return model

    def _mutate(self, edit, label):
        model = self._guard()
        def validated(candidate):
            result = edit(candidate)
            # Serialization belongs inside the transaction; terminals must not
            # report a failed command after its model edit has committed.
            json.dumps(result, allow_nan=False)
            return result
        if self._runner is not None:
            return self._runner(validated, label)
        result, before, after = commit_edit(model, validated)
        self._undo.append((before, after))
        self._undo[:] = self._undo[-50:]
        self._redo.clear()
        return result

    def undo(self):
        from .transactions import invalidate_results
        model = self._guard()
        if self._runner is not None:
            raise RuntimeError("Use the host application's Undo")
        if not self._undo:
            return False
        before, after = self._undo.pop()
        before.apply(model)
        invalidate_results(model)
        self._redo.append((before, after))
        return True

    def redo(self):
        from .transactions import invalidate_results
        model = self._guard()
        if self._runner is not None:
            raise RuntimeError("Use the host application's Redo")
        if not self._redo:
            return False
        before, after = self._redo.pop()
        after.apply(model)
        invalidate_results(model)
        self._undo.append((before, after))
        return True

    def _resolve(self, model, path):
        tokens = _tokens(path)
        family = tokens[0]
        if family not in REGISTRY.families:
            raise ValueError(f"Unsupported family {family!r}; inspect() lists available families")
        collection = getattr(model, family)
        if len(tokens) == 1:
            return family, None, collection, None, tokens
        key = _key(collection, tokens[1])
        obj = collection[key]
        if not isinstance(obj, REGISTRY.families[family]):
            raise ValueError(f"Unsupported {family} type {type(obj).__name__}")
        parent = None
        for token in tokens[2:]:
            parent = obj
            if isinstance(obj, dict):
                obj = obj[_key(obj, token)]
            elif isinstance(obj, (list, tuple)):
                index = int(token) if isinstance(token, str) and token.isdigit() else token
                if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                    raise ValueError("Use a nonnegative list index")
                obj = obj[index]
            elif isinstance(token, str) and token in REGISTRY.readable_fields(obj):
                obj = getattr(obj, token)
            else:
                raise ValueError(f"Field {token!r} is not exposed")
        return family, key, obj, parent, tokens

    def get(self, path):
        """Read detached data; returned values cannot mutate the model."""
        return _plain(self._resolve(self.model, path)[2])

    def inspect(self, path=None):
        """Describe registered families, constructor signatures and input fields."""
        if path is None:
            return {"units": "Core SI inputs: N, m, Pa; material density is unit weight N/m³; display units are unchanged",
                    "families": list(REGISTRY.families),
                    "constructors": {name: str(introspection.signature(cls))
                                     for name, cls in REGISTRY.constructors.items()},
                    "operations": {name: str(introspection.signature(getattr(self.model, name)))
                                   for name in OPERATIONS}}
        if path in OPERATIONS:
            method = getattr(self.model, path)
            return {"operation": path, "signature": str(introspection.signature(method)),
                    "documentation": introspection.getdoc(method)}
        family, key, obj, parent, tokens = self._resolve(self.model, path)
        if key is None:
            return {"family": family, "keys": list(obj), "types": [cls.__name__ for cls in REGISTRY.families[family]]}
        fields = REGISTRY.readable_fields(obj) if hasattr(obj, "__dict__") else builtins.set()
        writable = REGISTRY.writable_fields(family, obj, self.model) if fields else builtins.set()
        return {"path": path, "type": type(obj).__name__, "value": _plain(obj),
                "fields": {name: {"type": type(getattr(obj, name)).__name__, "writable": name in writable}
                           for name in sorted(fields)}}

    def _update_candidate(self, model, path, changes):
        family, key, root, _, tokens = self._resolve(model, path)
        if key is None or len(tokens) != 2:
            raise ValueError("update() requires a registered family object path")
        if not REGISTRY.writable_fields(family, root, model):
            raise ValueError("This definition has no supported writable inputs")
        changed = []
        for field_path, value in changes.items():
            parts = _tokens(field_path)
            obj = root
            for part in parts[:-1]:
                if (not isinstance(part, str) or part not in REGISTRY.writable_fields(family, obj, model)
                        or not is_dataclass(getattr(obj, part, None))):
                    raise ValueError("Nested writes require declared input dataclasses; edit references at their canonical paths")
                obj = getattr(obj, part)
            field = parts[-1]
            if not isinstance(field, str) or field not in REGISTRY.writable_fields(family, obj, model):
                raise ValueError(f"Field {field_path!r} is not a writable input")
            coerced = REGISTRY.coerce_value(obj, field, value, model, family)
            previous = getattr(obj, field)
            if is_dataclass(previous) and type(previous) is type(coerced):
                previous.__dict__.clear()
                previous.__dict__.update(vars(coerced))
            else:
                setattr(obj, field, coerced)
            changed.append(field_path)
        REGISTRY.finalize(family, model, key, changed)
        return _plain(root)

    def update(self, path, values=None, **kwargs):
        """Atomically update several inputs, allowing dotted nested fields."""
        changes = dict(values or {})
        if builtins.set(changes) & builtins.set(kwargs):
            raise ValueError("Duplicate update fields")
        changes.update(kwargs)
        if not changes:
            raise ValueError("Provide at least one input update")
        return self._mutate(lambda model: self._update_candidate(model, path, changes), f"Update {path}")

    def set(self, path, value):
        tokens = _tokens(path)
        if len(tokens) < 3:
            raise ValueError("set() requires a field path")
        root_path = str(tokens[0]) + "[" + json.dumps(tokens[1]) + "]"
        field_path = ".".join(str(token) for token in tokens[2:])
        return self.update(root_path, {field_path: value})

    def create(self, family, type_name=None, **kwargs):
        """Create from a registered core constructor; references use names/IDs."""
        if family not in REGISTRY.families:
            raise ValueError(f"Unsupported family {family!r}")
        if type_name is None:
            types = REGISTRY.families[family]
            if len(types) != 1:
                raise ValueError("Specify a registered constructor type; inspect() lists them")
            type_name = types[0].__name__
        return self._mutate(lambda model: _plain(REGISTRY.create(family, model, type_name, kwargs)), f"Create {type_name}")

    def call(self, operation, **kwargs):
        """Call a reviewed core operation using its actual signature/defaults."""
        if operation not in OPERATIONS:
            raise ValueError(f"Operation {operation!r} is not registered")

        def edit(model):
            method = getattr(model, operation)
            signature = introspection.signature(method)
            bound = signature.bind(**kwargs)
            bound.apply_defaults()
            args = dict(bound.arguments)
            for name, value in args.items():
                if value is None:
                    continue
                default = signature.parameters[name].default
                kind = OPERATIONS[operation].get(name)
                if kind is None and default is not introspection.Parameter.empty:
                    kind = float if isinstance(default, (float, int)) and not isinstance(default, bool) else type(default)
                args[name] = _typed(value, kind, name)
            self._validate_operation(model, operation, args)
            result = method(**args)
            if operation.startswith("divide_frame"):
                for element_id in result.get("created_elem_ids", ()):
                    REGISTRY.finalize("elements", model, element_id)
                for element_id in result.get("created_elem_ids", ()):
                    for load in model.loads:
                        if getattr(load, "element_id", None) == element_id and hasattr(load, "dist"):
                            limit = 1.0 if load.is_relative else model.elements[element_id].length()
                            if not 0 <= load.dist <= limit:
                                raise ValueError("Division would leave a load outside its member")
            return _plain(result)
        return self._mutate(edit, f"Call {operation}")

    @staticmethod
    def _validate_operation(model, operation, args):
        for field, collection in (("element_id", model.elements), ("node_id", model.nodes)):
            if field in args and args[field] not in collection:
                raise KeyError(f"Unknown {field}: {args[field]}")
        if "pattern_name" in args and args["pattern_name"] not in model.load_patterns:
            raise KeyError(f"Unknown load pattern {args['pattern_name']!r}")
        if operation.startswith("divide_frame"):
            element_id = args["element_id"]
            if any(element_id in tendon.host_element_ids for tendon in model.tendons.values()):
                raise ValueError("Dividing tendon hosts requires the tendon modeling workflow")
            if any(hinge.element_id == element_id for hinge in model.frame_hinges.values()):
                raise ValueError("Dividing frames with hinges requires the frame modeling workflow")
        if "mode" in args and args["mode"] not in ("replace", "add", "delete"):
            raise ValueError("mode must be replace, add or delete")
        if "coord_system" in args and args["coord_system"] not in ("Global", "Local", "GLOBAL"):
            raise ValueError("coord_system must be Global or Local")
        if operation == "divide_frame_at_params":
            if args["tol"] <= 0 or any(not 0 < t < 1 for t in args["t_values"]):
                raise ValueError("Division points must be interior and tolerance positive")
        if operation == "assign_member_load":
            distances, magnitudes = args["distances"], args["magnitudes"]
            if (distances is None) != (magnitudes is None):
                raise ValueError("Supply both distances and magnitudes")
            if distances is not None:
                limit = 1.0 if args["is_relative"] else model.elements[args["element_id"]].length()
                if len(distances) != len(magnitudes) or len(distances) != 4:
                    raise ValueError("Member loads require four distance/magnitude pairs")
                if any(not 0 <= d <= limit for d in distances) or distances != sorted(distances):
                    raise ValueError("Member load distances must be ordered and lie on the frame")
            if args["load_direction"] not in ("Gravity", "Global X", "Global Y", "Global Z", "Local 1", "Local 2", "Local 3"):
                raise ValueError("Unsupported member load direction")
        if operation == "assign_member_point_load":
            limit = 1.0 if args["is_relative"] else model.elements[args["element_id"]].length()
            if not 0 <= args["dist"] <= limit or args["direction"] not in ("x", "y", "z", "1", "2", "3", "Gravity"):
                raise ValueError("Point load requires a valid direction and distance on the frame")
        if "load_type" in args and args["load_type"] not in ("Force", "Moment"):
            raise ValueError("load_type must be Force or Moment")

    def clone(self, path, name, *, source_file=None, updates=None):
        """Clone a registered definition, optionally reading a saved .mf.

        Saved sections import missing material dependencies. Existing dependency
        names must contain identical definitions, preventing silent replacement.
        Frame-sourced confinement imports require its section already in-session.
        """
        source = self.model
        if source_file is not None:
            source = StructuralModel("Adapter import")
            source.load_from_file(source_file)
        family, key, original, _, tokens = self._resolve(source, path)
        if len(tokens) != 2 or family not in ("materials", "sections", "load_cases", "load_combos", "mass_sources"):
            raise ValueError("Clone supports registered material, section, case, combination and mass definitions")
        if (not isinstance(name, str) or not name.strip() or name.startswith("_")
                or any(char in name for char in ("/", "\\")) or any(ord(char) < 32 for char in name)):
            raise ValueError("Use a nonempty public definition name")

        def edit(model):
            collection = getattr(model, family)
            if name in collection:
                raise ValueError(f"Definition {name!r} already exists")
            if family in ("load_cases", "load_combos"):
                other = model.load_combos if family == "load_cases" else model.load_cases
                if name in other:
                    raise ValueError("Case/combination name already exists")

            importing_materials = builtins.set()

            def material_dependency(mat_name):
                if not mat_name:
                    return
                if mat_name not in source.materials:
                    raise ValueError(f"Missing material dependency {mat_name!r}")
                if mat_name in importing_materials:
                    raise ValueError("Saved material dependency cycle detected")
                material = source.materials[mat_name]
                if mat_name in model.materials:
                    if _plain(model.materials[mat_name]) != _plain(material):
                        raise ValueError(f"Material dependency {mat_name!r} conflicts with the current model")
                    return
                importing_materials.add(mat_name)
                twin_parent = getattr(material, "derived_from", "")
                if twin_parent:
                    material_dependency(twin_parent)
                confinement = getattr(getattr(material, "nonlinear", None), "mander", None)
                if confinement is not None and confinement.tie_bar_material:
                    if confinement.tie_bar_material == mat_name:
                        raise ValueError("Material confinement dependency cannot reference itself")
                    material_dependency(confinement.tie_bar_material)
                model.materials[mat_name] = copy.deepcopy(material)
                REGISTRY.finalize("materials", model, mat_name)
                importing_materials.remove(mat_name)

            importing = builtins.set()

            def definition_dependency(dependency_family, dependency_name):
                if not dependency_name or (dependency_family == "mass_sources" and dependency_name == "Default"):
                    return
                token = (dependency_family, dependency_name)
                if token in importing:
                    raise ValueError("Saved definition dependency cycle detected")
                source_collection = getattr(source, dependency_family)
                target_collection = getattr(model, dependency_family)
                if dependency_name not in source_collection:
                    if dependency_name in target_collection:
                        return
                    raise ValueError(f"Missing {dependency_family} dependency {dependency_name!r}")
                obj = source_collection[dependency_name]
                if dependency_name in target_collection:
                    if _plain(target_collection[dependency_name]) != _plain(obj):
                        raise ValueError(f"Conflicting {dependency_family} dependency {dependency_name!r}")
                    return
                importing.add(token)
                dependencies(obj, dependency_family)
                target_collection[dependency_name] = copy.deepcopy(obj)
                REGISTRY.finalize(dependency_family, model, dependency_name)
                importing.remove(token)

            def dependencies(obj, obj_family):
                if obj_family == "load_cases":
                    if obj.case_type == "Staged Analysis" and source_file:
                        raise ValueError("Staged cases target project object identities; cross-project case-only cloning is guarded. Clone within this project or load the complete project.")
                    if obj.case_type not in ("Linear Static", "Modal") and source.analysis_engine != model.analysis_engine:
                        raise ValueError("Advanced saved cases require the same analysis engine")
                    if obj.mass_source == "Default" and obj.case_type not in ("Linear Static", "Staged Analysis"):
                        def effective_default(owner):
                            default = owner.mass_sources.get("Default")
                            if default is None:
                                default = next(iter(owner.mass_sources.values()), None)
                            return _plain(default)
                        if effective_default(source) != effective_default(model):
                            raise ValueError("Saved Default mass source differs; define/select an explicit matching source before cloning")
                    for pattern, factor in obj.loads:
                        definition_dependency("load_patterns", pattern)
                    if obj.case_type != "Staged Analysis":
                        definition_dependency("mass_sources", obj.mass_source)
                    for field in ("continue_from_case", "modal_case"):
                        definition_dependency("load_cases", getattr(obj, field, None))
                elif obj_family == "load_combos":
                    for case_name, factor in obj.cases:
                        case_family = "load_cases" if case_name in source.load_cases else "load_combos"
                        definition_dependency(case_family, case_name)
                elif obj_family == "mass_sources":
                    for pattern, factor in obj.load_patterns:
                        definition_dependency("load_patterns", pattern)

            cloned = copy.deepcopy(original)
            cloned.name = name
            if family == "sections":
                material_dependency(original.material.name)
                cloned.material = model.materials[original.material.name]
                reinforcement = getattr(cloned, "reinforcement", None)
                if reinforcement is not None:
                    for field in ("long_bar_material", "tie_bar_material"):
                        material_dependency(getattr(reinforcement, field, ""))
                    for field in ("long_bar_size", "tie_bar_size", "top_bar_size", "bottom_bar_size"):
                        bar_id = getattr(reinforcement, field, "")
                        if not bar_id:
                            continue
                        source_bar = next((bar for bar in source.rebar_sizes if bar["id"] == bar_id), None)
                        current_bar = next((bar for bar in model.rebar_sizes if bar["id"] == bar_id), None)
                        if source_bar is None:
                            raise ValueError(f"Missing rebar size dependency {bar_id!r}")
                        if current_bar is not None and current_bar != source_bar:
                            raise ValueError(f"Conflicting rebar size dependency {bar_id!r}")
                        if current_bar is None:
                            model.rebar_sizes.append(copy.deepcopy(source_bar))
            elif getattr(cloned, "derived_from", ""):
                raise ValueError("Clone the parent material; derived twins are maintained by the core")
            if family == "materials":
                confinement = getattr(getattr(cloned, "nonlinear", None), "mander", None)
                if confinement is not None and confinement.tie_bar_material:
                    material_dependency(confinement.tie_bar_material)
            if family in ("load_cases", "load_combos", "mass_sources"):
                dependencies(cloned, family)
            getattr(model, family)[name] = cloned
            REGISTRY.finalize(family, model, name)
            if updates:
                return self._update_candidate(model, family + "[" + json.dumps(name) + "]", updates)
            return _plain(cloned)
        return self._mutate(edit, f"Clone {path} as {name}")


def active_adapter():
    """A provider-bound script adapter; never binds to the GUI's model."""
    from .engine import get_active_model
    return ModelAdapter(get_active_model)


_script_adapter = active_adapter()


def get(path):
    return _script_adapter.get(path)


def inspect(path=None):
    return _script_adapter.inspect(path)


def set(path, value):
    return _script_adapter.set(path, value)


def update(path, values=None, **kwargs):
    return _script_adapter.update(path, values, **kwargs)


def create(family, type_name=None, **kwargs):
    return _script_adapter.create(family, type_name, **kwargs)


def call(operation, **kwargs):
    return _script_adapter.call(operation, **kwargs)


def clone(path, name, **kwargs):
    return _script_adapter.clone(path, name, **kwargs)
