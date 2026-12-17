"""Planning and execution helpers for moving (and optionally merging) model nodes."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import math
import numpy as np

DEFAULT_MERGE_TOLERANCE = 0.005  # meters, matching get_or_create_node & Merge Joints


def format_length_input(val: float) -> str:
    """Format a length value cleanly for dialog text fields without '-0'."""
    if abs(val) < 1e-12:
        val = 0.0
    text = f"{val:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _obj_node_ids(obj) -> tuple[int, ...]:
    if obj is None:
        return ()
    if isinstance(obj, dict):
        return tuple(n.id if hasattr(n, "id") else int(n) for n in obj.get("nodes", ()))
    if hasattr(obj, "nodes"):
        return tuple(n.id if hasattr(n, "id") else int(n) for n in obj.nodes)
    ids = []
    for attr in ("node_i", "node_j"):
        node = getattr(obj, attr, None)
        if node is not None:
            ids.append(node.id if hasattr(node, "id") else int(node))
    return tuple(ids)


def _is_nodal_load(load) -> bool:
    return (
        not isinstance(load, dict)
        and hasattr(load, "node_id")
        and hasattr(load, "fx")
        and not hasattr(load, "ux")
    )


def _is_ground_disp(load) -> bool:
    return (
        not isinstance(load, dict)
        and hasattr(load, "node_id")
        and hasattr(load, "ux")
    )


def _is_member_point_load(load) -> bool:
    return (
        not isinstance(load, dict)
        and hasattr(load, "element_id")
        and hasattr(load, "force")
        and hasattr(load, "dist")
    )


def _is_member_dist_load(load) -> bool:
    return (
        not isinstance(load, dict)
        and hasattr(load, "element_id")
        and hasattr(load, "wx")
    )


def _load_pattern(load) -> str:
    return getattr(load, "pattern_name", None) or getattr(load, "load_pattern_name", "")


def _obj_label(prefix: str, obj_id, obj) -> str:
    label = getattr(obj, "label", None) if not isinstance(obj, dict) else obj.get("label")
    return label or f"{prefix}{obj_id}"


def collect_move_node_ids(
    model,
    node_ids=(),
    elem_ids=(),
    area_ids=(),
    link_ids=(),
    cable_ids=(),
    tendon_ids=(),
) -> list[int]:
    """Return unique valid node IDs gathered from all selected model objects."""
    if model is None:
        return []

    collected: list[int] = []
    seen: set[int] = set()

    def _add(nid):
        if nid in model.nodes and nid not in seen:
            seen.add(nid)
            collected.append(nid)

    for nid in node_ids or ():
        _add(nid)

    collections = (
        (getattr(model, "elements", {}), elem_ids),
        (getattr(model, "area_elements", {}), area_ids),
        (getattr(model, "links", {}), link_ids),
        (getattr(model, "cables", {}), cable_ids),
        (getattr(model, "tendons", {}), tendon_ids),
    )
    for store, ids in collections:
        for oid in ids or ():
            obj = store.get(oid)
            for nid in _obj_node_ids(obj):
                _add(nid)

    return collected


def summarize_move_selection(
    model,
    node_ids=(),
    elem_ids=(),
    area_ids=(),
    link_ids=(),
    cable_ids=(),
    tendon_ids=(),
) -> dict:
    """Summarize moving joints and connected geometry for UI feedback."""
    if model is None:
        return {
            "total_nodes": 0,
            "direct_nodes": 0,
            "extra_nodes": 0,
            "affected_frames": 0,
            "affected_areas": 0,
            "affected_links": 0,
        }

    direct = [nid for nid in dict.fromkeys(node_ids or ()) if nid in model.nodes]
    all_nodes = collect_move_node_ids(
        model, node_ids, elem_ids, area_ids, link_ids, cable_ids, tendon_ids
    )
    moving_set = set(all_nodes)

    affected_frames = sum(
        1
        for el in getattr(model, "elements", {}).values()
        if el.node_i.id in moving_set or el.node_j.id in moving_set
    )
    affected_areas = sum(
        1
        for ae in getattr(model, "area_elements", {}).values()
        if any(n.id in moving_set for n in ae.nodes)
    )
    affected_links = sum(
        1
        for link in getattr(model, "links", {}).values()
        if any(nid in moving_set for nid in _obj_node_ids(link))
    )

    return {
        "total_nodes": len(all_nodes),
        "direct_nodes": len(direct),
        "extra_nodes": len(all_nodes) - len(direct),
        "affected_frames": affected_frames,
        "affected_areas": affected_areas,
        "affected_links": affected_links,
    }


@dataclass
class MovePlan:
    node_ids: list[int]
    dx: float
    dy: float
    dz: float
    merge_duplicates: bool
    tolerance: float
    merge_map: dict[int, int] = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    reference_updates: list[str] = field(default_factory=list)
    diaphragm_conflicts: list[dict] = field(default_factory=list)


def _polygon_area_3d(coords: list[tuple[float, float, float]]) -> float:
    if len(coords) < 3:
        return 0.0
    p0 = np.asarray(coords[0], dtype=float)
    total = 0.0
    for idx in range(1, len(coords) - 1):
        v1 = np.asarray(coords[idx], dtype=float) - p0
        v2 = np.asarray(coords[idx + 1], dtype=float) - p0
        total += 0.5 * float(np.linalg.norm(np.cross(v1, v2)))
    return total


def _dist_3d(p1: tuple[float, float, float], p2: tuple[float, float, float]) -> float:
    return math.sqrt((p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2 + (p1[2] - p2[2]) ** 2)


def _node_has_spring(node) -> bool:
    mat = getattr(node, "spring_matrix", None)
    return mat is not None and bool(np.any(np.abs(np.asarray(mat, dtype=float)) > 0.0))


def _node_has_mass(node) -> bool:
    mass = getattr(node, "mass", None)
    return bool(mass and any(float(v) > 0.0 for v in mass))


def plan_move_nodes(
    model,
    node_ids,
    dx: float,
    dy: float,
    dz: float,
    merge_duplicates: bool = True,
    tolerance: float = DEFAULT_MERGE_TOLERANCE,
) -> MovePlan:
    """Validate a node move in SI meters without mutating `model`."""
    valid_ids = list(dict.fromkeys(nid for nid in node_ids if nid in model.nodes))
    plan = MovePlan(
        node_ids=valid_ids,
        dx=float(dx),
        dy=float(dy),
        dz=float(dz),
        merge_duplicates=bool(merge_duplicates),
        tolerance=float(tolerance),
    )

    if not valid_ids:
        plan.blockers.append("No valid joints selected to move.")
        return plan

    if not all(math.isfinite(v) for v in (plan.dx, plan.dy, plan.dz)):
        plan.blockers.append("Move translation values must be finite numbers.")
        return plan

    if math.sqrt(plan.dx ** 2 + plan.dy ** 2 + plan.dz ** 2) <= 1e-12:
        plan.blockers.append("Translation vector (dx, dy, dz) is zero.")
        return plan

    moving_set = set(valid_ids)
    stationary_nodes = [
        n for nid, n in sorted(model.nodes.items()) if nid not in moving_set
    ]

    # 1. Detect merges onto stationary joints only (preserving coincident 2-joint links moved together).
    if plan.merge_duplicates and stationary_nodes:
        claimed_targets: dict[int, list[int]] = defaultdict(list)
        for nid in sorted(moving_set):
            node = model.nodes[nid]
            target_pt = (node.x + plan.dx, node.y + plan.dy, node.z + plan.dz)
            matches = []
            for other in stationary_nodes:
                d = _dist_3d(target_pt, (other.x, other.y, other.z))
                if d < plan.tolerance:
                    matches.append((d, other.id))
            if matches:
                matches.sort(key=lambda item: (item[0], item[1]))
                master_id = matches[0][1]
                if len(matches) > 1:
                    other_lbls = ", ".join(f"N{mid}" for _, mid in matches[1:])
                    plan.warnings.append(
                        f"Joint N{nid} lands near multiple stationary joints; merging with closest N{master_id} (others: {other_lbls})."
                    )
                claimed_targets[master_id].append(nid)
                plan.merge_map[nid] = master_id

        for master_id, slaves in sorted(claimed_targets.items()):
            if len(slaves) > 1:
                slv_txt = ", ".join(f"N{s}" for s in slaves)
                plan.blockers.append(
                    f"Multiple selected joints ({slv_txt}) would merge into N{master_id}. Run Edit > Merge Joints first."
                )

    def _eff_id(nid: int) -> int:
        return plan.merge_map.get(nid, nid)

    def _eff_coords(nid: int) -> tuple[float, float, float]:
        eid = _eff_id(nid)
        n = model.nodes[eid]
        if eid in moving_set and eid not in plan.merge_map:
            return (n.x + plan.dx, n.y + plan.dy, n.z + plan.dz)
        return (n.x, n.y, n.z)

    # 2. Index loads for fast per-frame and per-node lookup.
    frame_loads_by_elem: dict[int, list] = defaultdict(list)
    nodal_loads_by_node: dict[int, list] = defaultdict(list)
    ground_disps_by_node: dict[int, list] = defaultdict(list)
    for load in getattr(model, "loads", ()):
        if isinstance(load, dict):
            continue
        if hasattr(load, "element_id"):
            frame_loads_by_elem[load.element_id].append(load)
        elif _is_ground_disp(load):
            ground_disps_by_node[load.node_id].append(load)
        elif _is_nodal_load(load):
            nodal_loads_by_node[load.node_id].append(load)

    # 3. Frame geometry, end offsets, absolute loads, and overlap checks.
    frame_pairs: dict[frozenset[int], list[tuple[int, object, bool]]] = defaultdict(list)
    for eid, el in getattr(model, "elements", {}).items():
        ni, nj = el.node_i.id, el.node_j.id
        affected = ni in moving_set or nj in moving_set
        ei, ej = _eff_id(ni), _eff_id(nj)
        frame_pairs[frozenset((ei, ej))].append((eid, el, affected))
        if not affected:
            continue

        label = _obj_label("F", eid, el)
        new_len = _dist_3d(_eff_coords(ni), _eff_coords(nj))
        if ei == ej or new_len <= 1e-6:
            plan.blockers.append(f"Frame {label} would become zero-length.")
            continue

        off = float(getattr(el, "end_offset_i", 0.0) or 0.0) + float(
            getattr(el, "end_offset_j", 0.0) or 0.0
        )
        if off > 0.0 and off >= new_len - 1e-6:
            plan.blockers.append(
                f"Frame {label} new length ({new_len:.4g} m) is shorter than its combined end offsets ({off:.4g} m)."
            )

        for load in frame_loads_by_elem.get(eid, ()):
            if _is_member_point_load(load):
                if not getattr(load, "is_relative", True) and abs(float(load.force)) > 0.0:
                    if load.dist < -1e-9 or load.dist > new_len + 1e-9:
                        plan.blockers.append(
                            f"Frame {label} has an absolute point load at {load.dist:.4g} m, outside its new length ({new_len:.4g} m)."
                        )
            elif _is_member_dist_load(load):
                if hasattr(load, "is_relative") and not load.is_relative:
                    dists = getattr(load, "distances", None) or ()
                    mags = getattr(load, "magnitudes", None) or ()
                    if dists and mags and any(abs(float(m)) > 0.0 for m in mags):
                        if min(dists) < -1e-9 or max(dists) > new_len + 1e-9:
                            plan.blockers.append(
                                f"Frame {label} has an absolute distributed load outside its new length ({new_len:.4g} m)."
                            )

    for pair, items in frame_pairs.items():
        if len(pair) == 2 and len(items) > 1 and any(aff for _, _, aff in items):
            names = ", ".join(_obj_label("F", eid, el) for eid, el, _ in items)
            plan.blockers.append(
                f"Moving would create duplicate overlapping frames ({names}) between the same joints."
            )

    # 4. Links: never collapse a 2-joint link onto a single node ID.
    for lid, link in getattr(model, "links", {}).items():
        lnodes = _obj_node_ids(link)
        if len(lnodes) == 2 and lnodes[0] != lnodes[1]:
            if _eff_id(lnodes[0]) == _eff_id(lnodes[1]):
                eff = _eff_id(lnodes[0])
                plan.blockers.append(
                    f"2-joint Link L{lid} would collapse onto a single joint N{eff}. "
                    "Uncheck 'Merge duplicate joints' to keep two coincident joints."
                )

    # 5. Cables & Tendons (block zero-length collapse; warn if cable chord changes).
    for cid, cable in getattr(model, "cables", {}).items():
        ni, nj = cable.node_i.id, cable.node_j.id
        if ni not in moving_set and nj not in moving_set:
            continue
        ei, ej = _eff_id(ni), _eff_id(nj)
        new_len = _dist_3d(_eff_coords(ni), _eff_coords(nj))
        label = _obj_label("C", cid, cable)
        if ei == ej or new_len <= 1e-6:
            plan.blockers.append(f"Cable {label} would become zero-length.")
        else:
            old_len = cable.length()
            if abs(new_len - old_len) > 1e-6:
                plan.warnings.append(
                    f"Cable {label} chord length will update from {old_len:.4g} m to {new_len:.4g} m."
                )

    for tid, tendon in getattr(model, "tendons", {}).items():
        ni, nj = tendon.node_i.id, tendon.node_j.id
        if ni not in moving_set and nj not in moving_set:
            continue
        ei, ej = _eff_id(ni), _eff_id(nj)
        new_len = _dist_3d(_eff_coords(ni), _eff_coords(nj))
        label = _obj_label("T", tid, tendon)
        if ei == ej or new_len <= 1e-6:
            plan.blockers.append(f"Tendon {label} would become zero-length.")

    # 6. Area elements & Slabs (collapse, zero area, overlapping areas).
    area_sets: dict[frozenset[int], list[tuple[int, object, bool]]] = defaultdict(list)
    for aid, ae in getattr(model, "area_elements", {}).items():
        raw_ids = [n.id for n in ae.nodes]
        eff_ids = [_eff_id(nid) for nid in raw_ids]
        affected = any(nid in moving_set for nid in raw_ids)
        area_sets[frozenset(eff_ids)].append((aid, ae, affected))
        if not affected:
            continue
        label = _obj_label("A", aid, ae)
        if len(set(eff_ids)) < len(eff_ids) or len(set(eff_ids)) < 3:
            plan.blockers.append(f"Area {label} would collapse (duplicate corner joints).")
            continue
        coords = [_eff_coords(nid) for nid in raw_ids]
        if _polygon_area_3d(coords) <= 1e-9:
            plan.blockers.append(f"Area {label} would become degenerate (zero area).")

    for key, items in area_sets.items():
        if len(key) >= 3 and len(items) > 1 and any(aff for _, _, aff in items):
            names = ", ".join(_obj_label("A", aid, ae) for aid, ae, _ in items)
            plan.blockers.append(
                f"Moving would create duplicate overlapping area elements ({names})."
            )

    for sid, slab in getattr(model, "slabs", {}).items():
        raw_ids = [n.id for n in slab.nodes]
        if not any(nid in moving_set for nid in raw_ids):
            continue
        eff_ids = [_eff_id(nid) for nid in raw_ids]
        label = _obj_label("S", sid, slab)
        if len(set(eff_ids)) < len(eff_ids) or len(set(eff_ids)) < 3:
            plan.blockers.append(f"Slab {label} would collapse (duplicate corner joints).")
        elif _polygon_area_3d([_eff_coords(nid) for nid in raw_ids]) <= 1e-9:
            plan.blockers.append(f"Slab {label} would become degenerate (zero area).")

    # 7. Merge attribute conflicts & warnings.
    for slave_id, master_id in sorted(plan.merge_map.items()):
        slave = model.nodes[slave_id]
        master = model.nodes[master_id]

        # Conflicting GroundDisplacements on the same pattern block the merge.
        master_gds = {_load_pattern(gd): gd for gd in ground_disps_by_node.get(master_id, ())}
        for gd in ground_disps_by_node.get(slave_id, ()):
            pat = _load_pattern(gd)
            mgd = master_gds.get(pat)
            if mgd is not None:
                diffs = [
                    abs(float(getattr(gd, c)) - float(getattr(mgd, c))) > 1e-9
                    for c in ("ux", "uy", "uz", "rx", "ry", "rz")
                ]
                if any(diffs):
                    plan.blockers.append(
                        f"Cannot merge N{slave_id} into N{master_id}: conflicting ground displacements in pattern '{pat}'."
                    )

        combined_bits = []
        if any(slave.restraints) or any(master.restraints):
            if any(slave.restraints) and any(master.restraints):
                combined_bits.append("restraints (OR)")
            elif any(slave.restraints):
                combined_bits.append("restraints copied")
        if _node_has_spring(slave) and _node_has_spring(master):
            combined_bits.append("springs summed")
        elif _node_has_spring(slave):
            combined_bits.append("spring copied")
        if _node_has_mass(slave) and _node_has_mass(master):
            combined_bits.append("masses summed")
        elif _node_has_mass(slave):
            combined_bits.append("mass copied")
        if nodal_loads_by_node.get(slave_id) and nodal_loads_by_node.get(master_id):
            combined_bits.append("nodal loads summed")
        elif nodal_loads_by_node.get(slave_id):
            combined_bits.append("nodal loads transferred")

        detail = f" ({', '.join(combined_bits)})" if combined_bits else ""
        plan.warnings.append(f"Joint N{slave_id} will merge into existing joint N{master_id}{detail}.")

        s_diaph = getattr(slave, "diaphragm_name", None)
        m_diaph = getattr(master, "diaphragm_name", None)
        if s_diaph and m_diaph and s_diaph != m_diaph:
            plan.diaphragm_conflicts.append({
                "kind": "merge_mismatch",
                "node_id": master_id,
                "diaphragm": m_diaph,
                "other_diaphragm": s_diaph,
                "message": (
                    f"Merged joint N{slave_id} (diaphragm '{s_diaph}') onto N{master_id} "
                    f"(diaphragm '{m_diaph}')."
                ),
            })
        elif s_diaph and not m_diaph:
            const = getattr(model, "constraints", {}).get(s_diaph)
            axis = getattr(const, "axis", "Z")
            coord_idx = {"X": 0, "Y": 1, "Z": 2}.get(axis, 2)
            s_val = (slave.x, slave.y, slave.z)[coord_idx]
            m_val = (master.x, master.y, master.z)[coord_idx]
            if abs(m_val - s_val) > plan.tolerance:
                plan.diaphragm_conflicts.append({
                    "kind": "out_of_plane",
                    "node_id": master_id,
                    "diaphragm": s_diaph,
                    "other_diaphragm": None,
                    "message": (
                        f"Joint N{master_id} inherits diaphragm '{s_diaph}' from N{slave_id} "
                        f"but sits off its {axis}-plane."
                    ),
                })

    # 8. Out-of-plane diaphragm conflicts for non-merged moving joints.
    diaphragm_members: dict[str, set[int]] = defaultdict(set)
    for nid, n in model.nodes.items():
        dname = getattr(n, "diaphragm_name", None)
        if dname:
            diaphragm_members[dname].add(nid)

    for nid in sorted(moving_set - set(plan.merge_map.keys())):
        node = model.nodes[nid]
        dname = getattr(node, "diaphragm_name", None)
        if not dname:
            continue
        const = getattr(model, "constraints", {}).get(dname)
        axis = getattr(const, "axis", "Z")
        delta = {"X": plan.dx, "Y": plan.dy, "Z": plan.dz}.get(axis, plan.dz)
        if abs(delta) > plan.tolerance:
            members = diaphragm_members.get(dname, set())
            if any(other_id not in moving_set for other_id in members):
                plan.diaphragm_conflicts.append({
                    "kind": "out_of_plane",
                    "node_id": nid,
                    "diaphragm": dname,
                    "other_diaphragm": None,
                    "message": (
                        f"Joint N{nid} moves out of diaphragm '{dname}' ({axis}-axis by {delta:+.4g} m) "
                        "while other joints in the diaphragm stay behind."
                    ),
                })

    # 9. Node-ID reference updates (Pushover, Staged Analysis, Virtual Measurements, Plot Functions).
    if plan.merge_map:
        for lc in getattr(model, "load_cases", {}).values():
            ctrl = getattr(lc, "disp_control_node_id", None)
            if ctrl in plan.merge_map:
                plan.reference_updates.append(
                    f"Load case '{lc.name}' monitored displacement node: N{ctrl} -> N{plan.merge_map[ctrl]}"
                )
            if getattr(lc, "case_type", None) == "Staged Analysis":
                for stage in getattr(lc, "stages", ()) or ():
                    sname = stage.get("name", "Stage")
                    support_actions_seen: dict[int, tuple] = {}
                    for action in stage.get("actions", ()) or ():
                        op = action.get("op")
                        if op in ("support", "constraint") and "node_ids" in action:
                            orig_ids = list(action.get("node_ids") or ())
                            if any(nid in plan.merge_map for nid in orig_ids):
                                new_ids = list(dict.fromkeys(_eff_id(nid) for nid in orig_ids))
                                if op == "constraint" and not action.get("remove") and len(new_ids) < 2:
                                    cname = action.get("name", "")
                                    plan.blockers.append(
                                        f"Staged case '{lc.name}' stage '{sname}' constraint '{cname}' would have fewer than 2 distinct joints after merging."
                                    )
                                else:
                                    plan.reference_updates.append(
                                        f"Staged case '{lc.name}' stage '{sname}' ({op} action) node IDs updated"
                                    )
                            if op == "support":
                                res_key = tuple(bool(r) for r in (action.get("restraints") or ()))
                                for nid in orig_ids:
                                    eff = _eff_id(nid)
                                    prev = support_actions_seen.get(eff)
                                    if prev is not None and prev != res_key:
                                        plan.warnings.append(
                                            f"Staged case '{lc.name}' stage '{sname}' has multiple support actions merging onto N{eff}."
                                        )
                                    support_actions_seen[eff] = res_key
                        elif op == "load":
                            val = action.get("value")
                            if isinstance(val, dict) and val.get("node_id") in plan.merge_map:
                                old_id = val["node_id"]
                                plan.reference_updates.append(
                                    f"Staged case '{lc.name}' stage '{sname}' load node: N{old_id} -> N{plan.merge_map[old_id]}"
                                )

        for vm in (getattr(model, "virtual_measurements", None) or {}).values():
            if not isinstance(vm, dict):
                continue
            factors = vm.get("factors")
            if not isinstance(factors, dict):
                continue
            hits = [s for s in plan.merge_map if str(s) in factors]
            if hits:
                vname = vm.get("name", "Measurement")
                pairs = ", ".join(f"N{s}->N{plan.merge_map[s]}" for s in sorted(hits))
                plan.reference_updates.append(
                    f"Virtual measurement '{vname}' updated ({pairs})"
                )

        for pf in getattr(model, "plot_functions", None) or ():
            if isinstance(pf, dict) and pf.get("joint_id") in plan.merge_map:
                old_id = pf["joint_id"]
                pname = pf.get("name") or pf.get("kind", "Plot Function")
                plan.reference_updates.append(
                    f"Plot function '{pname}' joint: N{old_id} -> N{plan.merge_map[old_id]}"
                )

    return plan


def _remove_node_from_constraints(model, node_id: int) -> None:
    for const in getattr(model, "constraints", {}).values():
        nodes = getattr(const, "nodes", None)
        if not nodes:
            continue
        const.nodes = [
            item for item in nodes
            if (item.id if hasattr(item, "id") else item) != node_id
        ]


def apply_move_nodes(model, plan: MovePlan, diaphragm_policy: str = "keep") -> dict:
    """Execute a validated `MovePlan` on `model`."""
    if plan.blockers:
        raise ValueError("; ".join(plan.blockers))
    if diaphragm_policy not in ("keep", "remove"):
        raise ValueError(f"Unsupported diaphragm_policy {diaphragm_policy!r}")

    remap = dict(plan.merge_map)
    moving_set = set(plan.node_ids)

    # Record cable old chord lengths before mutating node coordinates.
    old_cable_chords = {}
    for cid, cable in getattr(model, "cables", {}).items():
        if cable.node_i.id in moving_set or cable.node_j.id in moving_set:
            old_cable_chords[cid] = cable.chord_length

    # 1. Translate surviving moving nodes.
    for nid in plan.node_ids:
        if nid not in remap and nid in model.nodes:
            node = model.nodes[nid]
            node.x += plan.dx
            node.y += plan.dy
            node.z += plan.dz

    conflict_remove_ids = (
        {c["node_id"] for c in plan.diaphragm_conflicts}
        if diaphragm_policy == "remove"
        else set()
    )

    # 2. Merge slave nodes into stationary master nodes and remap all references.
    if remap:
        for slave_id, master_id in sorted(remap.items()):
            slave = model.nodes[slave_id]
            master = model.nodes[master_id]

            master.restraints = [bool(a or b) for a, b in zip(master.restraints, slave.restraints)]

            s_spring = getattr(slave, "spring_matrix", None)
            m_spring = getattr(master, "spring_matrix", None)
            if s_spring is not None:
                if m_spring is not None:
                    master.spring_matrix = np.asarray(m_spring, dtype=float) + np.asarray(s_spring, dtype=float)
                else:
                    master.spring_matrix = np.asarray(s_spring, dtype=float).copy()

            s_mass = getattr(slave, "mass", None)
            m_mass = getattr(master, "mass", None)
            if s_mass is not None or m_mass is not None:
                base_m = [float(v) for v in m_mass] if m_mass is not None else [0.0] * 6
                add_m = [float(v) for v in s_mass] if s_mass is not None else [0.0] * 6
                summed = [a + b for a, b in zip(base_m, add_m)]
                master.mass = summed if any(v > 0.0 for v in summed) else None

            if master_id in conflict_remove_ids:
                master.diaphragm_name = None
            elif not getattr(master, "diaphragm_name", None) and getattr(slave, "diaphragm_name", None):
                master.diaphragm_name = slave.diaphragm_name

        # Geometry collections
        for el in getattr(model, "elements", {}).values():
            if el.node_i.id in remap:
                el.node_i = model.nodes[remap[el.node_i.id]]
            if el.node_j.id in remap:
                el.node_j = model.nodes[remap[el.node_j.id]]

        for ae in getattr(model, "area_elements", {}).values():
            ae.nodes = [model.nodes[remap.get(n.id, n.id)] for n in ae.nodes]

        for slab in getattr(model, "slabs", {}).values():
            slab.nodes = [model.nodes[remap.get(n.id, n.id)] for n in slab.nodes]

        for link in getattr(model, "links", {}).values():
            if isinstance(link, dict) and "nodes" in link:
                link["nodes"] = [remap.get(nid, nid) for nid in link["nodes"]]
            elif hasattr(link, "nodes"):
                link.nodes = [
                    model.nodes[remap[n.id]] if hasattr(n, "id") and n.id in remap else remap.get(n, n)
                    for n in link.nodes
                ]

        for coll_name in ("cables", "tendons"):
            for obj in getattr(model, coll_name, {}).values():
                if obj.node_i.id in remap:
                    obj.node_i = model.nodes[remap[obj.node_i.id]]
                if obj.node_j.id in remap:
                    obj.node_j = model.nodes[remap[obj.node_j.id]]

        # Loads (sum NodalLoad by (node_id, pattern); deduplicate identical GroundDisplacement)
        new_loads = []
        nodal_by_key: dict[tuple[int, str], object] = {}
        gd_seen: set[tuple[int, str]] = set()
        for load in getattr(model, "loads", ()):
            if isinstance(load, dict):
                nid = load.get("node_id")
                if nid in remap:
                    load["node_id"] = remap[nid]
                new_loads.append(load)
                continue

            if _is_ground_disp(load):
                target_id = remap.get(load.node_id, load.node_id)
                load.node_id = target_id
                key = (target_id, _load_pattern(load))
                if key not in gd_seen:
                    gd_seen.add(key)
                    new_loads.append(load)
                continue

            if _is_nodal_load(load):
                target_id = remap.get(load.node_id, load.node_id)
                load.node_id = target_id
                key = (target_id, _load_pattern(load))
                existing = nodal_by_key.get(key)
                if existing is not None:
                    existing.fx += load.fx
                    existing.fy += load.fy
                    existing.fz += load.fz
                    existing.mx += load.mx
                    existing.my += load.my
                    existing.mz += load.mz
                else:
                    nodal_by_key[key] = load
                    new_loads.append(load)
                continue

            new_loads.append(load)
        model.loads = new_loads

        # Diaphragm constraint node lists
        for cname, const in getattr(model, "constraints", {}).items():
            nodes = getattr(const, "nodes", None)
            if not nodes:
                continue
            deduped = []
            seen_ids: set[int] = set()
            for item in nodes:
                raw_id = item.id if hasattr(item, "id") else int(item)
                eff_id = remap.get(raw_id, raw_id)
                if raw_id in remap and eff_id in model.nodes:
                    if getattr(model.nodes[eff_id], "diaphragm_name", None) != cname:
                        continue
                if eff_id in seen_ids:
                    continue
                seen_ids.add(eff_id)
                if hasattr(item, "id"):
                    if eff_id in model.nodes:
                        deduped.append(model.nodes[eff_id])
                else:
                    deduped.append(eff_id)
            const.nodes = deduped

        # Load cases (pushover disp_control_node_id & Staged Analysis node references)
        for lc in getattr(model, "load_cases", {}).values():
            if getattr(lc, "disp_control_node_id", None) in remap:
                lc.disp_control_node_id = remap[lc.disp_control_node_id]
            if getattr(lc, "case_type", None) == "Staged Analysis":
                for stage in getattr(lc, "stages", ()) or ():
                    for action in stage.get("actions", ()) or ():
                        op = action.get("op")
                        if op in ("support", "constraint") and "node_ids" in action:
                            action["node_ids"] = list(
                                dict.fromkeys(remap.get(nid, nid) for nid in action["node_ids"])
                            )
                        elif op == "load":
                            val = action.get("value")
                            if isinstance(val, dict) and val.get("node_id") in remap:
                                val["node_id"] = remap[val["node_id"]]

        # Virtual measurements (merge factor entries cleanly by summing DOF weights)
        for vm in (getattr(model, "virtual_measurements", None) or {}).values():
            if not isinstance(vm, dict):
                continue
            factors = vm.get("factors")
            if not isinstance(factors, dict):
                continue
            for slave_id, master_id in remap.items():
                s_key, m_key = str(slave_id), str(master_id)
                if s_key not in factors:
                    continue
                s_dofs = factors.pop(s_key) or {}
                m_dofs = factors.setdefault(m_key, {})
                for dof, coeff in s_dofs.items():
                    m_dofs[dof] = float(m_dofs.get(dof, 0.0)) + float(coeff)

        # Plot functions
        for pf in getattr(model, "plot_functions", None) or ():
            if isinstance(pf, dict) and pf.get("joint_id") in remap:
                pf["joint_id"] = remap[pf["joint_id"]]

        # Remove merged slave nodes
        for slave_id in remap:
            model.nodes.pop(slave_id, None)

        # Ensure master nodes with cleared diaphragm are not kept in constraint.nodes
        for master_id in set(remap.values()):
            mnode = model.nodes.get(master_id)
            if mnode is not None and not getattr(mnode, "diaphragm_name", None):
                _remove_node_from_constraints(model, master_id)

    # 3. Apply explicit diaphragm removal for non-merged (or merged) conflict nodes.
    for nid in conflict_remove_ids:
        if nid in model.nodes:
            model.nodes[nid].diaphragm_name = None
        _remove_node_from_constraints(model, nid)

    # 4. Keep cable chord lengths synchronized.
    for cid, old_chord in old_cable_chords.items():
        cable = model.cables.get(cid)
        if cable is None:
            continue
        new_chord = cable._calculate_chord_length()
        cable.chord_length = new_chord
        if abs(getattr(cable, "undeformed_length", new_chord) - old_chord) <= 1e-6:
            cable.undeformed_length = new_chord

    return {
        "moved": len(plan.node_ids) - len(remap),
        "merged": len(remap),
        "merge_map": remap,
        "reference_updates": list(plan.reference_updates),
    }
