"""Review selections using the existing Delete rules and explicit assignment actions.

Discovery is read-only. Geometry still executes with CmdDeleteSelection; this
module never treats an arbitrary model dictionary as a deletion permission.
"""

import copy
from dataclasses import dataclass
import hashlib
from contextlib import contextmanager
from collections import defaultdict, deque

import numpy as np
from PyQt6.QtGui import QUndoCommand

from app.commands import (CmdAssignJointMass, CmdAssignJointSpring,
                          CmdAssignReleases, CmdAssignRestraints,
                          CmdDeleteSelection)
from core.model_tree import _label_for


GEOMETRY = ("nodes", "elements", "area_elements", "links", "tendons", "cables")
COMMAND_ARGS = dict(nodes="node_ids", elements="elem_ids", area_elements="area_elem_ids",
                    links="link_ids", tendons="tendon_ids", cables="cable_ids")
PLAN_ATTRS = dict(nodes="node_ids_to_del", elements="elem_ids_to_del",
                  area_elements="area_elem_ids_to_del", links="link_ids_to_del",
                  tendons="tendon_ids_to_del", cables="cable_ids_to_del")
OWNER_FIELDS = dict(node_id="nodes", element_id="elements", area_id="area_elements",
                    cable_id="cables", tendon_id="tendons")


def prepare_delete_selection(model, selection):
    """The original MainWindow prefilter, shared with the review (same rules)."""
    result = {kind: list(dict.fromkeys(selection.get(kind, ()))) for kind in GEOMETRY}
    final_nodes = []
    skipped = []
    for nid in result["nodes"]:
        safe = True
        for el in model.elements.values():
            if el.node_i.id == nid or el.node_j.id == nid:
                if el.id not in result["elements"]:
                    safe = False
                    break
        if safe:
            for slab in model.slabs.values():
                if nid in [n.id for n in slab.nodes]:
                    safe = False
                    break
        if safe:
            for ae in model.area_elements.values():
                if ae.id not in result["area_elements"] and any(n.id == nid for n in ae.nodes):
                    safe = False
                    break
        (final_nodes if safe else skipped).append(nid)
    result["nodes"] = final_nodes
    auto_links = set(result["links"])
    for lid, link in getattr(model, "links", {}).items():
        nodes = link.get("nodes", []) if isinstance(link, dict) else getattr(link, "nodes", [])
        if len(nodes) == 1 and nodes[0] in skipped:
            auto_links.add(lid)
    result["links"] = list(auto_links)
    # Preserve the original aggregate early return too. In particular, a
    # protected-joint-only request cannot bypass it through a cable/tendon.
    if selection.get("nodes") and not final_nodes and not result["elements"] and not result["area_elements"] and not auto_links:
        result = {kind: [] for kind in GEOMETRY}
    return result, tuple(skipped)


def _field(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _owner(load):
    for field, category in OWNER_FIELDS.items():
        value = _field(load, field)
        if value is not None:
            return category, value
    return None


def _nodes(obj):
    if isinstance(obj, dict):
        return tuple(n.id if hasattr(n, "id") else n for n in obj.get("nodes", ()))
    if hasattr(obj, "nodes"):
        return tuple(n.id if hasattr(n, "id") else n for n in obj.nodes)
    return tuple(n.id for n in (getattr(obj, "node_i", None), getattr(obj, "node_j", None))
                 if n is not None)


def _fingerprint(value, seen=None):
    """Comparable content without walking cycles or copying model collections."""
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, (float, np.floating)):
        return repr(float(value))
    if isinstance(value, np.ndarray):
        return str(value.dtype), value.shape, hashlib.sha256(value.tobytes()).digest()
    seen = set() if seen is None else seen
    if id(value) in seen:
        return ("reference", id(value))
    seen.add(id(value))
    if isinstance(value, dict):
        return tuple((str(k), _fingerprint(v, seen)) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return tuple(_fingerprint(v, seen) for v in value)
    if hasattr(value, "__dict__"):
        return type(value).__name__, tuple((k, _fingerprint(v, seen))
                                          for k, v in vars(value).items())
    return repr(value)


def _record_state(obj):
    return copy.deepcopy(obj if isinstance(obj, dict) else vars(obj))


def _restore_record(obj, saved):
    target = obj if isinstance(obj, dict) else vars(obj)
    target.clear()
    target.update(copy.deepcopy(saved))


@dataclass
class DeleteEntry:
    key: tuple
    group: str
    label: str
    checked: bool = False
    enabled: bool = True
    reason: str = ""
    owner: tuple = None
    source: object = None


class DeleteSelectionReview:
    def __init__(self, model, selection):
        self.model = model
        self._selection = selection
        self._observed = set()
        self._requested = set()
        self._kept = set()
        self._chosen = set()
        self._display_geometry = {kind: set() for kind in GEOMETRY}
        self.entries = []
        self.message = ""
        self._notice = ""
        self.approved_signature = None
        self.refresh()

    def _current_selection(self):
        raw = self._selection() if callable(self._selection) else self._selection
        return {kind: [eid for eid in dict.fromkeys(raw.get(kind, ()))
                       if eid in getattr(self.model, kind, {})] for kind in GEOMETRY}

    def _plan(self, raw=None):
        if raw is None:
            raw = {kind: [key[2] for key in self._requested
                          if key[0] == "geometry" and key[1] == kind]
                   for kind in GEOMETRY}
        prepared, skipped = prepare_delete_selection(self.model, raw)
        cmd = CmdDeleteSelection(self.model, None, plan_only=True,
                                 **{COMMAND_ARGS[k]: prepared[k] for k in GEOMETRY})
        affected = {kind: set(getattr(cmd, PLAN_ATTRS[kind])) & set(getattr(self.model, kind))
                    for kind in GEOMETRY}
        # remove_element has a second, existing orphan-cleanup path. Query that
        # exact predicate too; do not reproduce a different connectivity rule.
        for eid in affected["elements"]:
            for nid in _nodes(self.model.elements[eid]):
                if self.model._can_cleanup_orphan_node(nid, affected["elements"]):
                    affected["nodes"].add(nid)
        return raw, prepared, affected, skipped

    def _entry_deleted(self, entry, affected):
        if entry.key[0] == "geometry":
            return entry.key[2] in affected[entry.key[1]]
        return entry.owner is not None and entry.owner[1] in affected[entry.owner[0]]

    def _roots_for(self, entry, affected):
        owner = (entry.key[1], entry.key[2]) if entry.key[0] == "geometry" else entry.owner
        if owner is None:
            return set()
        category, eid = owner
        roots = {key for key in self._requested if key[1:] == owner}
        if category == "nodes":
            for key in self._requested:
                if key[1] != "nodes" and eid in _nodes(getattr(self.model, key[1]).get(key[2])):
                    roots.add(key)
        elif category == "tendons":
            host_ids = set(getattr(self.model.tendons.get(eid), "host_element_ids", ()))
            roots.update(key for key in self._requested
                         if key[1] == "elements" and key[2] in host_ids)
        elif category == "links":
            linked_nodes = set(_nodes(self.model.links.get(eid)))
            for key in self._requested:
                if key[1] == "nodes" and key[2] in linked_nodes:
                    roots.add(key)
                elif key[1] != "nodes" and linked_nodes.intersection(
                        _nodes(getattr(self.model, key[1]).get(key[2]))):
                    roots.add(key)
        return roots

    def _discover(self, selection, affected, skipped):
        entries = []
        relevant = {kind: set(selection[kind]) | affected[kind] | self._display_geometry[kind]
                    for kind in GEOMETRY}
        # Associated joint assignments can be reviewed, even on a joint that
        # remains shared. They are never checked merely because they were found.
        for kind in GEOMETRY[1:]:
            for eid in relevant[kind]:
                relevant["nodes"].update(_nodes(getattr(self.model, kind).get(eid)))
        for kind in GEOMETRY:
            for eid in sorted(self._display_geometry[kind], key=str):
                obj = getattr(self.model, kind).get(eid)
                key = ("geometry", kind, eid)
                blocked = kind == "nodes" and eid not in affected[kind] and eid in skipped
                label = f"{_label_for(kind).rstrip('s')} {eid}"
                if kind == "nodes":
                    label = f"Joint {eid}"
                elif kind == "elements":
                    label = f"Frame {eid}"
                elif kind == "area_elements":
                    label = f"Area {eid}"
                name = _field(obj, "name") or _field(obj, "label")
                if name and name != label:
                    label += f" — {name}"
                if blocked:
                    label += " (shared; kept)"
                entries.append(DeleteEntry(key, _label_for(kind), label,
                                           eid in affected[kind], not blocked,
                                           "Still used by a retained object." if blocked else "",
                                           source=obj))
        seen_loads = set()
        for load in self.model.loads:
            if id(load) in seen_loads:
                continue
            seen_loads.add(id(load))
            owner = _owner(load)
            if owner is None or owner[1] not in relevant[owner[0]]:
                continue
            if isinstance(load, dict):
                # Tendon-auto records are outputs of source tendon assignments.
                # They must never be removed independently of those assignments.
                continue
            pattern = _field(load, "pattern_name", _field(load, "load_pattern_name", ""))
            class_name = type(load).__name__
            labels = {"NodalLoad": "Joint loads", "MemberLoad": "Distributed frame loads",
                      "MemberPointLoad": "Point frame loads", "GroundDisplacement": "Ground displacements",
                      "AreaGravityLoad": "Area gravity loads", "AreaUniformLoad": "Area uniform loads",
                      "CableDistributedLoad": "Cable loads"}
            # Generic object-shaped loads are safe only with the same known
            # ownership fields that current Delete already understands.
            group = labels.get(class_name, "Assigned loads")
            direction = _field(load, "direction", _field(load, "load_direction", ""))
            label = f"{_label_for(owner[0]).rstrip('s')} {owner[1]} · {pattern}"
            if direction:
                label += f" · {direction}"
            if hasattr(load, "dist"):
                label += f" · at {load.dist:g}{' L' if load.is_relative else ' m'}"
            entry = DeleteEntry(("load", id(load)), group, label, owner=owner, source=load)
            entry.checked = self._entry_deleted(entry, affected) or entry.key in self._chosen
            entries.append(entry)
        for eid in sorted(relevant["elements"], key=str):
            element = self.model.elements.get(eid)
            if element and (any(element.releases_i) or any(element.releases_j)):
                key = ("release", eid)
                entries.append(DeleteEntry(key, "Frame end releases", f"Frame {eid}",
                                           eid in affected["elements"] or key in self._chosen,
                                           owner=("elements", eid), source=element))
        for hid, hinge in self.model.frame_hinges.items():
            eid = hinge.element_id
            if eid in relevant["elements"]:
                key = ("hinge_assignment", hid)
                entries.append(DeleteEntry(key, "Frame hinge assignments",
                                           f"Frame {eid} · {hinge.hinge_name} · at {hinge.rel_dist:g} L",
                                           eid in affected["elements"] or key in self._chosen,
                                           owner=("elements", eid), source=hinge))
        for nid in sorted(relevant["nodes"], key=str):
            node = self.model.nodes.get(nid)
            if node is None:
                continue
            for category, exists, label in (
                ("spring", getattr(node, "spring_matrix", None) is not None, "Joint springs"),
                ("mass", bool(getattr(node, "mass", None) and any(float(v) > 0.0 for v in node.mass)), "Joint masses"),
                ("restraint", any(node.restraints), "Joint restraints"),
                ("diaphragm", bool(node.diaphragm_name), "Diaphragm assignments"),
            ):
                if exists:
                    key = (category, nid)
                    detail = f"Joint {nid}"
                    if category == "diaphragm":
                        detail += f" · {node.diaphragm_name}"
                    entries.append(DeleteEntry(key, label, detail,
                                               nid in affected["nodes"] or key in self._chosen,
                                               owner=("nodes", nid), source=node))
        for tid in sorted(relevant["tendons"], key=str):
            tendon = self.model.tendons.get(tid)
            if tendon is None:
                continue
            seen_sources = set()
            for load in getattr(tendon, "loads", ()):
                if id(load) in seen_sources:
                    continue
                seen_sources.add(id(load))
                key = ("tendon_load", tid, id(load))
                entries.append(DeleteEntry(key, "Tendon loads",
                                           f"Tendon {tid} · {_field(load, 'pattern', '')}",
                                           tid in affected["tendons"] or key in self._chosen,
                                           owner=("tendons", tid), source=load))
        diaphragms = {self.model.nodes[nid].diaphragm_name for nid in relevant["nodes"]
                      if nid in self.model.nodes and self.model.nodes[nid].diaphragm_name}
        for name, pattern in self.model.load_patterns.items():
            data = getattr(pattern, "seismic_data", None)
            for diaphragm, load in getattr(data, "diaphragm_loads", {}).items():
                if diaphragm in diaphragms:
                    key = ("seismic_load", name, diaphragm)
                    entries.append(DeleteEntry(key, "Seismic diaphragm loads",
                                               f"{name} · {diaphragm} (whole diaphragm)",
                                               key in self._chosen,
                                               reason="This assignment belongs to the whole diaphragm.",
                                               source=load))
        return entries

    def refresh(self):
        # Checked assignments remain chosen when their hosts are unchecked:
        # this is the useful "delete loads, keep members" operation.
        self._chosen.update(e.key for e in self.entries
                            if e.checked and e.key[0] != "geometry" and e.key not in self._kept)
        selection = self._current_selection()
        _, _, scope, _ = self._plan(selection)
        self._display_geometry = {kind: set(selection[kind]) | scope[kind] for kind in GEOMETRY}
        current = {("geometry", kind, eid) for kind in GEOMETRY for eid in selection[kind]}
        self._requested.update(current - self._observed - self._kept)
        # Geometry added explicitly from an automatic cleanup row remains a
        # request until the source selection/object disappears.
        self._requested = {key for key in self._requested
                           if key[2] in self._display_geometry[key[1]]}
        self._requested.difference_update(self._observed - current)
        self._observed = current
        retained_hosts = False
        invalid_reference = False
        while True:
            raw, prepared, affected, skipped = self._plan()
            # The old runtime orphan cleanup differs from its command planner
            # for retained cables/tendons/slabs. Do not let that mismatch create
            # a dangling node reference. Retain the triggering selection using
            # the same linked-choice mechanism, without weakening either guard.
            required_nodes = set()
            for kind in GEOMETRY[1:]:
                for eid, obj in getattr(self.model, kind).items():
                    if eid not in affected[kind]:
                        required_nodes.update(_nodes(obj))
            for slab in self.model.slabs.values():
                required_nodes.update(_nodes(slab))
            unsafe_nodes = required_nodes.intersection(affected["nodes"])
            if unsafe_nodes:
                unsafe_entries = [DeleteEntry(("geometry", "nodes", nid), "", "")
                                  for nid in unsafe_nodes]
                roots = set().union(*(self._roots_for(entry, affected) for entry in unsafe_entries))
                if not roots:
                    roots = set(self._requested)
                if roots:
                    self._requested.difference_update(roots)
                    invalid_reference = True
                    continue
            entries = self._discover(selection, affected, skipped)
            violations = [entry for entry in entries
                          if entry.key in self._kept and self._entry_deleted(entry, affected)]
            if not violations:
                break
            roots = set().union(*(self._roots_for(entry, affected) for entry in violations))
            if not roots:
                # No valid combination should be allowed to lose a kept item.
                # Conservatively retain requested geometry rather than bypass a guard.
                roots = set(self._requested)
            if not roots:
                break
            self._requested.difference_update(roots)
            retained_hosts = True
        self.geometry_selection = raw
        self.prepared_selection = prepared
        self.affected = affected
        self.entries = entries
        self._by_key = {entry.key: entry for entry in entries}
        if invalid_reference:
            self._notice = "Objects were kept because their joints are still required."
        elif retained_hosts:
            self._notice = "Related objects were kept to preserve unchecked items."
        self.message = self._notice or (
            "Shared joints are kept." if skipped
            else "Keeping an assignment also keeps any object required by it.")
        self.signature = tuple((e.key, e.group, e.label, e.checked, e.enabled, e.reason,
                                id(e.source), _fingerprint(e.source))
                               for e in entries), self.message

    def set_checked(self, keys, checked):
        self._notice = ""
        for key in keys:
            entry = self._by_key.get(key)
            if entry is None or not entry.enabled:
                continue
            if checked:
                self._kept.discard(key)
                if key[0] == "geometry":
                    self._requested.add(key)
                else:
                    self._chosen.add(key)
            else:
                self._kept.add(key)
                self._requested.discard(key)
                self._chosen.discard(key)
        self.refresh()

    @property
    def requires_dialog(self):
        return (len(self._observed) > 1 or any(e.key[0] != "geometry" for e in self.entries)
                or any(e.key[0] == "geometry" and e.key[1] in ("links", "tendons")
                       and e.key not in self._observed for e in self.entries))

    @property
    def delete_count(self):
        return sum(e.checked and e.enabled for e in self.entries)

    @property
    def has_changes(self):
        return self.delete_count > 0

    def build_command(self, main_window):
        self.refresh()
        if getattr(main_window, "model", self.model) is not self.model:
            self._notice = self.message = "Model changed. Review the selection again."
            return None
        if self.approved_signature is not None and self.signature != self.approved_signature:
            self._notice = self.message = "Selection changed. Review it again."
            return None
        if not self.has_changes or getattr(main_window, "is_locked", False):
            return None
        geometry = None
        if any(self.prepared_selection.values()):
            geometry = CmdDeleteSelection(self.model, main_window,
                                          **{COMMAND_ARGS[k]: self.prepared_selection[k] for k in GEOMETRY})
        assignments = [e for e in self.entries if e.checked and e.enabled and e.key[0] != "geometry"
                       and not self._entry_deleted(e, self.affected)]
        if geometry is None and not assignments:
            return None
        return CmdReviewedDelete(self.model, main_window, geometry, assignments, self.affected["nodes"])


class CmdReviewedDelete(QUndoCommand):
    """One undo action, using existing geometry/assignment semantics and exact records."""
    def __init__(self, model, main_window, geometry, assignments, affected_node_ids=()):
        super().__init__("Delete Selection")
        self.model, self.main_window, self.geometry = model, main_window, geometry
        self.assignments = assignments
        # Runtime remove_element cleanup can remove nodes beyond the command's
        # initial plan. Keep their original objects so retained cable/tendon
        # endpoint references reconnect correctly on Undo as well.
        planned_nodes = set(geometry.node_ids_to_del) if geometry else set()
        self._extra_nodes = {nid: model.nodes[nid] for nid in affected_node_ids
                             if nid not in planned_nodes and nid in model.nodes}
        # Preserve record order and generated outputs during Undo. This also
        # avoids index-based identities drifting when several loads are removed.
        self._loads_before = list(model.loads)
        self._tendon_before = {tid: list(getattr(t, "loads", ())) for tid, t in model.tendons.items()}
        self._hinges_before = dict(model.frame_hinges)
        records = self._loads_before + [ld for loads in self._tendon_before.values() for ld in loads]
        records += list(self._hinges_before.values())
        self._record_snapshots = [(obj, _record_state(obj)) for obj in {id(r): r for r in records}.values()]
        # Upstream assignment commands may recreate equivalent records on Redo.
        # Keep original ordered occurrences and immutable values to resolve those
        # replacements without conflating equal records or patterns.
        self._load_values = [_record_state(ld) for ld in self._loads_before]
        self._tendon_values = {tid: [_record_state(ld) for ld in loads]
                               for tid, loads in self._tendon_before.items()}
        self._geometry_snapshots = {}
        if geometry:
            for kind in GEOMETRY:
                name = dict(nodes="saved_nodes", elements="saved_elems", area_elements="saved_area_elems",
                            links="saved_links", tendons="saved_tendons", cables="saved_cables")[kind]
                self._geometry_snapshots[name] = copy.deepcopy(getattr(geometry, name))
        self._seismic_before = {}
        self._assignment_commands = []
        self._diaphragm_before = {}
        for entry in assignments:
            kind = entry.key[0]
            if kind == "spring":
                self._assignment_commands.append(CmdAssignJointSpring(
                    model, main_window, [entry.key[1]], np.zeros((6, 6)), "delete"))
            elif kind == "mass":
                self._assignment_commands.append(CmdAssignJointMass(
                    model, main_window, [entry.key[1]], [0.0] * 6, "delete"))
            elif kind == "restraint":
                self._assignment_commands.append(CmdAssignRestraints(
                    model, main_window, [entry.key[1]], [False] * 6))
            elif kind == "release":
                self._assignment_commands.append(CmdAssignReleases(
                    model, main_window, [entry.key[1]], [False] * 6, [False] * 6))
            elif kind == "diaphragm":
                self._diaphragm_before[entry.key[1]] = model.nodes[entry.key[1]].diaphragm_name
            elif kind == "seismic_load":
                self._seismic_before[entry.key[1:]] = copy.deepcopy(entry.source)
        self._regenerate_tendons = any(e.key[0] == "tendon_load" for e in assignments)
        if geometry and geometry.tendon_ids_to_del:
            self._regenerate_tendons = True
        self.error = ""

    @staticmethod
    def _replay_record_map(original, values, current):
        mapping = {}
        used = set()
        identities = defaultdict(list)
        for index, obj in enumerate(current):
            identities[id(obj)].append(index)
        # Reserve surviving identities first. An earlier equal-value replacement
        # must never consume a later record the user explicitly chose to keep.
        for source in original:
            candidates = identities.get(id(source), ())
            if candidates:
                mapping[id(source)] = current[candidates[0]]
                used.update(candidates)
        current_values = [(type(obj), _fingerprint(obj if isinstance(obj, dict) else vars(obj)))
                          for obj in current]
        by_value = defaultdict(deque)
        for index, value in enumerate(current_values):
            if index not in used:
                by_value[value].append(index)
        for index, source in enumerate(original):
            if id(source) in mapping:
                continue
            candidates = []
            value = type(source), _fingerprint(values[index])
            if index < len(current) and index not in used:
                if current_values[index] == value:
                    candidates = [index]
            if not candidates:
                pool = by_value[value]
                while pool and pool[0] in used:
                    pool.popleft()
                if pool:
                    candidates = [pool.popleft()]
            if candidates:
                match = candidates[0]
                used.add(match)
                mapping[id(source)] = current[match]
        return mapping

    def _resolve_replayed_records(self):
        mappings = {}
        if any(e.key[0] == "load" for e in self.assignments):
            mappings["load"] = self._replay_record_map(self._loads_before, self._load_values, self.model.loads)
        source_tids = {e.key[1] for e in self.assignments if e.key[0] == "tendon_load"}
        for tid in source_tids:
            original = self._tendon_before[tid]
            tendon = self.model.tendons.get(tid)
            mappings[("tendon_load", tid)] = self._replay_record_map(
                original, self._tendon_values[tid], getattr(tendon, "loads", ()))
        resolved = {}
        for entry in self.assignments:
            kind = entry.key[0]
            if kind in ("load", "tendon_load"):
                group = kind if kind == "load" else (kind, entry.key[1])
                match = mappings[group].get(id(entry.source))
                if match is None:
                    raise ValueError("An assigned load changed; review the selection again")
                resolved[entry.key] = match
        return resolved

    def _prepared_tendon_outputs(self):
        # Evaluate derived output on an isolated view before applying any live
        # deletion. A failed generator cannot leave geometry/source loads half deleted.
        shadow = copy.copy(self.model)
        for kind in GEOMETRY:
            removed = set(getattr(self.geometry, PLAN_ATTRS[kind])) if self.geometry else set()
            setattr(shadow, kind, {eid: obj for eid, obj in getattr(self.model, kind).items()
                                   if eid not in removed})
        shadow.tendons = {tid: copy.copy(t) for tid, t in shadow.tendons.items()}
        for tid, tendon in shadow.tendons.items():
            removed_ids = {id(self._execution_sources[e.key]) for e in self.assignments
                           if e.key[0] == "tendon_load" and e.key[1] == tid}
            tendon.loads = [ld for ld in getattr(tendon, "loads", ()) if id(ld) not in removed_ids]
        shadow.loads = []
        shadow.generate_tendon_loads()
        return [ld for ld in shadow.loads if isinstance(ld, dict) and ld.get("_is_tendon_auto")]

    def redo(self):
        try:
            self._execution_sources = self._resolve_replayed_records()
            outputs = self._prepared_tendon_outputs() if self._regenerate_tendons else None
            rollback = self._capture_live_state()
        except Exception as exc:
            self.error = f"Nothing deleted: the deletion could not be prepared ({exc})."
            self.setObsolete(True)
            return
        try:
            self._apply_changes(outputs)
        except Exception as exc:
            self._restore_live_state(rollback)
            self.error = f"Nothing deleted: the deletion could not be completed ({exc})."
            self.setObsolete(True)

    def _capture_live_state(self):
        containers = {kind: dict(getattr(self.model, kind)) for kind in GEOMETRY}
        fields = []
        names = dict(spring=("spring_matrix",), mass=("mass",), restraint=("restraints",),
                     release=("releases_i", "releases_j"), diaphragm=("diaphragm_name",))
        for entry in self.assignments:
            # A later geometry command's Undo may replace the live node/frame
            # object. Assignment commands act on that live object by ID too.
            kind = entry.key[0]
            target = (self.model.elements.get(entry.key[1]) if kind == "release"
                      else self.model.nodes.get(entry.key[1]) if kind in names
                      else entry.source)
            for name in names.get(entry.key[0], ()):
                fields.append((target, name, copy.deepcopy(getattr(target, name, None))))
        return dict(containers=containers, fields=fields, loads=list(self.model.loads),
                    hinges=dict(self.model.frame_hinges),
                    tendons={tid: list(getattr(t, "loads", ())) for tid, t in self.model.tendons.items()},
                    seismic={(e.key[1], e.key[2]): copy.deepcopy(
                        self.model.load_patterns[e.key[1]].seismic_data.diaphragm_loads[e.key[2]])
                        for e in self.assignments if e.key[0] == "seismic_load"},
                    selection={attr: list(getattr(self.main_window, attr, ())) for attr in (
                        "selected_ids", "selected_node_ids", "selected_area_ids", "selected_link_ids",
                        "selected_tendon_ids", "selected_cable_ids")})

    def _restore_live_state(self, snapshot):
        for kind, contents in snapshot["containers"].items():
            container = getattr(self.model, kind)
            container.clear()
            container.update(contents)
        self.model.loads[:] = snapshot["loads"]
        self.model.frame_hinges.clear()
        self.model.frame_hinges.update(snapshot["hinges"])
        for tid, loads in snapshot["tendons"].items():
            self.model.tendons[tid].loads = list(loads)
        for obj, name, value in snapshot["fields"]:
            setattr(obj, name, value)
        for (pattern, diaphragm), load in snapshot["seismic"].items():
            self.model.load_patterns[pattern].seismic_data.diaphragm_loads[diaphragm] = load
        for attr, values in snapshot["selection"].items():
            setattr(self.main_window, attr, values)
        self.main_window._supports_only_refresh = False
        self.main_window._loads_only_refresh = False
        try:
            self.main_window.draw_both_canvases()
        except Exception:
            # A rendering error cannot prevent restoring the actual model.
            pass

    def _apply_changes(self, outputs):
        # Geometry runs first so independent assignment deletion cannot change
        # which joints the existing orphan/support safeguards protect.
        if self.geometry:
            self.geometry.redo()
        load_ids = {id(self._execution_sources[e.key]) for e in self.assignments if e.key[0] == "load"}
        self.model.loads[:] = [ld for ld in self.model.loads if id(ld) not in load_ids]
        for entry in self.assignments:
            kind = entry.key[0]
            if kind == "tendon_load":
                tendon = self.model.tendons.get(entry.key[1])
                if tendon:
                    source = self._execution_sources[entry.key]
                    tendon.loads = [ld for ld in getattr(tendon, "loads", ()) if ld is not source]
            elif kind == "diaphragm" and entry.key[1] in self.model.nodes:
                self.model.nodes[entry.key[1]].diaphragm_name = None
            elif kind == "seismic_load":
                self.model.load_patterns[entry.key[1]].seismic_data.diaphragm_loads.pop(entry.key[2], None)
        removed_hinges = {e.key[1] for e in self.assignments if e.key[0] == "hinge_assignment"}
        deleted_frames = set(self.geometry.elem_ids_to_del) if self.geometry else set()
        self.model.frame_hinges = {hid: hinge for hid, hinge in self.model.frame_hinges.items()
                                   if hid not in removed_hinges and hinge.element_id not in deleted_frames}
        for cmd in self._assignment_commands:
            cmd.redo()
        if outputs is not None:
            self.model.loads[:] = [ld for ld in self.model.loads
                                   if not (isinstance(ld, dict) and ld.get("_is_tendon_auto"))]
            self.model.loads.extend(outputs)
        self._refresh()

    @contextmanager
    def _without_intermediate_refresh(self):
        original = self.main_window.draw_both_canvases
        had_instance_hook = "draw_both_canvases" in vars(self.main_window)
        self.main_window.draw_both_canvases = lambda *args, **kwargs: None
        try:
            yield
        finally:
            if had_instance_hook:
                self.main_window.draw_both_canvases = original
            else:
                del self.main_window.draw_both_canvases

    def undo(self):
        # Restore everything before repainting. Python exceptions must not escape
        # a Qt Undo callback, including a failing intermediate render hook.
        with self._without_intermediate_refresh():
            self._restore_before_delete()
        try:
            self._refresh()
        except Exception:
            pass

    def _restore_before_delete(self):
        for obj, saved in self._record_snapshots:
            _restore_record(obj, saved)
        self.model.nodes.update(self._extra_nodes)
        if self.geometry:
            for name, saved in self._geometry_snapshots.items():
                setattr(self.geometry, name, copy.deepcopy(saved))
            self.geometry.undo()
        for cmd in reversed(self._assignment_commands):
            cmd.undo()
            if isinstance(cmd, CmdAssignJointSpring):
                for nid in cmd.node_ids:
                    node = self.model.nodes[nid]
                    if node.spring_matrix is not None:
                        node.spring_matrix = node.spring_matrix.copy()
                    if getattr(node, 'spring_damping_matrix', None) is not None:
                        node.spring_damping_matrix = node.spring_damping_matrix.copy()
            elif isinstance(cmd, CmdAssignJointMass):
                for nid in cmd.node_ids:
                    node = self.model.nodes.get(nid)
                    if node is not None and node.mass is not None:
                        node.mass = list(node.mass)
        self.model.loads[:] = self._loads_before
        self.model.frame_hinges.clear()
        self.model.frame_hinges.update(self._hinges_before)
        for tid, loads in self._tendon_before.items():
            if tid in self.model.tendons:
                self.model.tendons[tid].loads = list(loads)
        for nid, name in self._diaphragm_before.items():
            if nid in self.model.nodes:
                self.model.nodes[nid].diaphragm_name = name
        for (name, diaphragm), load in self._seismic_before.items():
            self.model.load_patterns[name].seismic_data.diaphragm_loads[diaphragm] = copy.deepcopy(load)

    def _refresh(self):
        for attr in ("selected_ids", "selected_node_ids", "selected_area_ids", "selected_link_ids",
                     "selected_tendon_ids", "selected_cable_ids"):
            setattr(self.main_window, attr, [])
        self.main_window._supports_only_refresh = False
        self.main_window._loads_only_refresh = False
        self.main_window.draw_both_canvases()
