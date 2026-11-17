"""In-memory model transactions that retain existing object identities.

The desktop's Undo commands and open inspectors can hold individual model
objects. Replacing a model's dictionaries with a deepcopy would detach those
references. These snapshots instead replay a validated graph onto its original
objects, including references shared between collections.
"""

import copy
from dataclasses import dataclass, is_dataclass

import numpy as np


RESULT_FIELDS = frozenset((
    "results", "has_results", "active_results_path", "active_modal_results_path",
    "valid_result_paths", "last_run_case", "_mesh_map", "_canvas_mesh_map",
    "_last_new_mesh_nodes", "_is_solver_mesh_copy",
))


def invalidate_results(model):
    """Discard selections/caches after an input edit; never remove result files."""
    model.results = {}
    model.has_results = False
    model.last_run_case = None
    for name in ("active_results_path", "active_modal_results_path", "_mesh_map",
                 "_canvas_mesh_map", "_last_new_mesh_nodes"):
        if hasattr(model, name):
            setattr(model, name, None)
    if hasattr(model, "_is_solver_mesh_copy"):
        model._is_solver_mesh_copy = False
    if hasattr(model, "valid_result_paths"):
        model.valid_result_paths = []


def _walk_objects(value, found):
    if id(value) in found:
        return
    found[id(value)] = value
    if isinstance(value, dict):
        for key, item in value.items():
            _walk_objects(key, found)
            _walk_objects(item, found)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _walk_objects(item, found)
    elif hasattr(value, "__dict__") and not isinstance(value, type):
        for item in vars(value).values():
            _walk_objects(item, found)


def clone_model(model):
    """Return an isolated candidate and a candidate-to-live identity map.

    Results are excluded from the copy because mutations operate on inputs.
    They remain untouched on the live model until a successful commit.
    """
    memo = {}
    previous = {}
    # Shallow copy the root first so omitting large result histories does not
    # temporarily alter the model seen by inspectors or worker callbacks.
    root = copy.copy(model)
    root.__dict__ = {key: value for key, value in vars(model).items()
                     if key not in RESULT_FIELDS}
    originals = {}
    _walk_objects(root, originals)
    previous[id(root)] = model
    candidate = copy.deepcopy(root, memo)
    origins = {id(cloned): previous.get(key, originals[key])
               for key, cloned in memo.items() if key in originals}
    return candidate, origins


@dataclass(frozen=True)
class _Ref:
    key: int


class ModelState:
    """A frozen input graph with replay targets, suitable for Undo and Redo."""

    def __init__(self, root, records):
        self.root = root
        self.records = records

    @classmethod
    def capture(cls, model, origins=None):
        origins = dict(origins or {})
        root_target = origins.get(id(model), model)
        # Some existing core operations replace root collections (notably
        # loads), rather than mutating them. Rebase those replacements onto
        # the live containers retained by open inspectors and commands.
        for name, value in vars(model).items():
            if name in RESULT_FIELDS or id(value) in origins:
                continue
            previous = getattr(root_target, name, None)
            if (type(value) is type(previous)
                    and isinstance(value, (dict, list, set))):
                origins[id(value)] = previous
        records = {}

        def encode(value, is_root=False):
            if isinstance(value, (str, bytes, int, float, bool, type(None), complex,
                                  np.generic)):
                return value
            if isinstance(value, tuple):
                return tuple(encode(item) for item in value)
            if isinstance(value, frozenset):
                return frozenset(encode(item) for item in value)
            key = id(value)
            if key in records:
                return _Ref(key)
            target = origins.get(key, value)
            # Reserve first, so shared references and cycles remain shared.
            records[key] = (target, None, None)
            if isinstance(value, dict):
                kind = "dict"
                payload = tuple((encode(k), encode(v)) for k, v in value.items())
            elif isinstance(value, list):
                kind = "list"
                payload = tuple(encode(item) for item in value)
            elif isinstance(value, set):
                kind = "set"
                payload = tuple(encode(item) for item in value)
            elif isinstance(value, np.ndarray):
                kind = "array"
                payload = value.copy()
            elif hasattr(value, "__dict__") and not isinstance(value, type):
                kind = "object"
                # Rebuilding derived twins and replacing nested definitions
                # can allocate new input dataclasses. Their owner remains the
                # same live object, so retain inspector references to those
                # owned values. Canonical material/section/node references
                # intentionally do not participate in this rebasing.
                if key in origins:
                    for name in ("nonlinear", "damping", "mander", "reinforcement"):
                        item = getattr(value, name, None)
                        previous = getattr(target, name, None)
                        if (id(item) not in origins and is_dataclass(item)
                                and type(item) is type(previous)):
                            origins[id(item)] = previous
                payload = {name: encode(item) for name, item in vars(value).items()
                           if not is_root or name not in RESULT_FIELDS}
            else:
                # Unknown runtime objects cannot be patched safely.
                raise TypeError(f"Cannot snapshot model input {type(value).__name__}")
            records[key] = (target, kind, payload)
            return _Ref(key)

        return cls(encode(model, is_root=True), records)

    def apply(self, model):
        """Replay into the same model; callers own validation and result disposal."""
        targets = {key: record[0] for key, record in self.records.items()}
        if targets[self.root.key] is not model:
            raise RuntimeError("This transaction belongs to a different model session")
        for key, (target, kind, payload) in self.records.items():
            if kind == "array" and (target.shape != payload.shape
                                    or target.dtype != payload.dtype):
                targets[key] = payload.copy()

        def decode(value):
            if isinstance(value, _Ref):
                return targets[value.key]
            if isinstance(value, tuple):
                return tuple(decode(item) for item in value)
            if isinstance(value, frozenset):
                return frozenset(decode(item) for item in value)
            return value

        for key, (_target, kind, payload) in self.records.items():
            target = targets[key]
            if kind == "dict":
                values = [(decode(k), decode(v)) for k, v in payload]
                target.clear()
                target.update(values)
            elif kind == "list":
                target[:] = [decode(item) for item in payload]
            elif kind == "set":
                target.clear()
                target.update(decode(item) for item in payload)
            elif kind == "array":
                np.copyto(target, payload)
            elif kind == "object":
                preserved = ({name: item for name, item in vars(target).items()
                              if name in RESULT_FIELDS}
                             if key == self.root.key else {})
                target.__dict__.clear()
                target.__dict__.update(preserved)
                target.__dict__.update({name: decode(item)
                                        for name, item in payload.items()})


def commit_edit(model, edit):
    """Validate an edit on a candidate, then replay it atomically in memory."""
    before = ModelState.capture(model)
    candidate, origins = clone_model(model)
    result = edit(candidate)
    after = ModelState.capture(candidate, origins)
    try:
        after.apply(model)
    except Exception:
        before.apply(model)
        raise
    invalidate_results(model)
    return result, before, after
