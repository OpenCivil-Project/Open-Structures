"""Stateful static staging in one OpenSees domain.

The converter remains the source of frame geometry, loads, section emission,
nonlinear solution controls and force recovery. This module owns domain edits,
installation references and cumulative load bookkeeping, never a second solver.
"""
from __future__ import annotations

import copy
import json
import math
import os
import sys
import time

import numpy as np
import openseespy.opensees as ops

from core.opensees_port.OS_OP import OpenCivilToOpenSees
from core.opensees_port.os_bond import assigned_ends, connection_settings
from core.opensees_port.os_buckling_element_matrices import local_timoshenko_matrices

# Existing converter methods retain the shared solver's legacy absolute imports.
_LINEAR_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "solver", "linear_static"))
if _LINEAR_DIR not in sys.path:
    sys.path.append(_LINEAR_DIR)


def _case(raw):
    return next(c for c in raw["load_cases"] if c["name"] == "__staged__")


def _coupled(matrix):
    matrix = np.asarray(matrix, dtype=float)
    return matrix.shape != (6, 6) or np.any(matrix != np.diag(np.diag(matrix)))


def _has_fibers(raw):
    if not raw:
        return False
    sections = {s["name"]: s for s in raw.get("sections", [])}
    return any(sections[e["sec_name"]].get("reinforcement") for e in raw.get("elements", []))


def validate_opensees_stage(raw, stage, transition, has_prior_nonlinear=False):
    """Reject combinations that this backend cannot preserve before execution."""
    np_sec_names = {s.get("name") for s in raw.get("sections", []) if s.get("type") == "nonprismatic"}
    if np_sec_names and any(el.get("sec_name") in np_sec_names for el in raw.get("elements", [])):
        raise ValueError("OpenSees staged analysis does not support nonprismatic frame elements")
    area_secs = {s.get("name"): s for s in raw.get("area_sections", []) if isinstance(s, dict)}
    for family in ("area_elements", "slabs", "cables", "tendons"):
        entries = raw.get(family)
        if family == "area_elements" and entries:
            entries = [
                ae for ae in entries
                if not isinstance(ae, dict)
                or (area_secs.get(ae.get("sec_name")) or {}).get("modeling_type")
                not in ("Tributary Area", "Code Based (TS 500)")
            ]
        if entries:
            raise ValueError(f"OpenSees staged analysis: {family} are not converted by the static backend")
    for pattern in raw.get("load_patterns", []):
        if pattern.get("auto_lateral", "None") != "None" or pattern.get("seismic_data"):
            raise ValueError("OpenSees staging does not convert automatic lateral/seismic loads")
    for load in raw.get("loads", []):
        if load.get("type") not in ("nodal", "member_point", "member_dist", "ground_displacement"):
            raise ValueError(f"OpenSees staging cannot convert load type {load.get('type')!r}")
    properties = {p["name"]: p for p in raw.get("link_properties", [])}
    for link in raw.get("links", []):
        prop = properties[link["prop_name"]]
        if _coupled(prop["stiffness"]):
            raise ValueError("OpenSees staged links require a diagonal elastic stiffness matrix")
        if any(prop.get("is_fixed", [False] * 6)):
            raise ValueError("OpenSees staged links require explicit finite stiffness; use a constraint for fixed DOFs")
        if len(link["nodes"]) not in (1, 2):
            raise ValueError("OpenSees links require one or two joints")
        if len(link["nodes"]) == 2:
            nodes = {n["id"]: n for n in raw["nodes"]}
            a, b = (nodes[n] for n in link["nodes"])
            if any(abs(a[k] - b[k]) > 1e-10 for k in "xyz"):
                raise ValueError("OpenSees staged two-joint links require coincident joints; finite-length rigid-arm links are native-only")
    for node in raw.get("nodes", []):
        matrix = node.get("spring_matrix")
        if matrix is not None:
            matrix = np.asarray(matrix, dtype=float)
            if np.any(matrix[:3, 3:] != 0.) or np.any(matrix[3:, :3] != 0.):
                raise ValueError("OpenSees node springs cannot preserve translation/rotation coupling")
            maximum = float(np.max(np.abs(matrix)))
            if maximum:
                eigenvalues = np.r_[np.linalg.eigvalsh(matrix[:3, :3]), np.linalg.eigvalsh(matrix[3:, 3:])]
                if np.any((eigenvalues != 0.) & (abs(eigenvalues) <= 1e-9 * maximum)):
                    raise ValueError("OpenSees staged node spring has a weak stiffness component below the existing converter cutoff; use explicit diagonal links or revise the spring assignment")
    for action in transition.get("actions", []):
        if action.get("op") == "constraint":
            affected = set(action.get("node_ids", []))
            if any(n.get("diaphragm") == action.get("name") for n in raw.get("nodes", [])):
                affected |= {n["id"] for n in raw["nodes"] if n.get("diaphragm") == action["name"]}
            affected |= {n["id"] for n in (transition.get("previous_snapshot") or {}).get("nodes", [])
                         if n.get("diaphragm") == action["name"]}
            if any((e["n1_id"] in affected or e["n2_id"] in affected) and
                   (any(e.get("off_i", [])) or any(e.get("off_j", [])) or
                    e.get("end_off_i", 0) * e.get("rz_factor", 0) or
                    e.get("end_off_j", 0) * e.get("rz_factor", 0)) for e in raw.get("elements", [])):
                raise ValueError("OpenSees changing diaphragm membership at offset-frame joints requires rebuilding dependent rigid links")
    nonlinear = stage["method"] == "Nonlinear Static"
    lc = _case(raw)
    if nonlinear and lc.get("geom_nonlin", "None") != "None":
        sections = {section["name"]: section for section in raw.get("sections", [])}
        if any(not sections[element["sec_name"]].get("reinforcement") for element in raw.get("elements", [])):
            raise ValueError("OpenSees geometric staged analysis requires supported fiber frames; the ordinary elastic Timoshenko emission has no geometric stiffness")
    previous = transition.get("previous_snapshot")
    if previous:
        old_case = _case(previous)
        if nonlinear and not has_prior_nonlinear and previous.get("elements") and (
                _has_fibers(previous) or lc.get("geom_nonlin", "None") != "None"):
            raise ValueError("OpenSees linear-to-nonlinear frame conversion would reset installation/material state; start these frames in Nonlinear Static")
        if nonlinear and old_case.get("geom_nonlin", "None") != lc.get("geom_nonlin", "None"):
            raise ValueError("OpenSees retained frames require unchanged geometric formulation between nonlinear stages")
    if nonlinear and (lc.get("nl_params") or {}).get("load_application", "Full Load") == "Displacement Control":
        raise ValueError("OpenSees staged displacement control is not available; use load-controlled static stages")
    if has_prior_nonlinear and stage["method"] == "Linear Static" and (
            _has_fibers(previous or raw) or previous and _case(previous).get("geom_nonlin", "None") != "None"):
        # algorithm Linear would commit a material trial state, not freeze it.
        raise ValueError("OpenSees linear-after-nonlinear frozen-history stages are not yet supported")
    for el in raw.get("elements", []):
        if any(el.get("rel_i", [])) or any(el.get("rel_j", [])):
            raise ValueError("OpenSees staged member releases are unavailable: ordinary conversion uses rotational regularisation")
    if nonlinear:
        blk = connection_settings(lc.get("opensees") or {})
        if any(set(member)-{"ends"} or assigned_ends(member) for member in (blk.get("member_options") or {}).values()):
            raise ValueError("OpenSees staged per-member integration / connection assignments cannot be retained across stages")
        if blk.get("bar_slip") or blk.get("shear_spring"):
            raise ValueError("OpenSees staged bar-slip/shear auxiliary elements are not yet supported")
        if blk.get("load_path_mode", "Monotonic") != "Monotonic" or blk.get("load_history"):
            raise ValueError("OpenSees staged load-factor History Table is unavailable; define cumulative load actions in ordered stages")
        defaults = OpenCivilToOpenSees.NL_DEFAULT_BLOCK
        if blk.get("integration", defaults["integration"]) not in ("Lobatto", "HingeRadau"):
            raise ValueError("OpenSees staged integration requires Lobatto or HingeRadau")
        if previous and _has_fibers(previous):
            old = _case(previous).get("opensees") or {}
            fields = ("integration", "n_int_pts", "fiber_size_ratio", "hinge_length",
                      "fiber_mesh_mode", "strip_bending_depth")
            if any(old.get(field, defaults[field]) != blk.get(field, defaults[field]) for field in fields):
                raise ValueError("OpenSees retained fiber history requires unchanged integration, fiber mesh and hinge length settings")
            if (old.get("fiber_mesh_mode", "grid") == "uniaxial" and
                    (previous.get("info") or {}).get("active_dofs", [True] * 6) !=
                    (raw.get("info") or {}).get("active_dofs", [True] * 6)):
                raise ValueError("OpenSees retained uniaxial fiber history requires unchanged active DOFs; "
                                 "rebuild the model to apply the fiber mesh safeguard")
    for action in transition.get("actions", []):
        if action.get("op") == "property" and (nonlinear or has_prior_nonlinear):
            sections = {s["name"]: s for s in raw.get("sections", [])}
            elements = {f"elements:{e['id']}": e for e in raw.get("elements", [])}
            if any(target in elements and sections[elements[target]["sec_name"]].get("reinforcement")
                   for target in action.get("targets", [])):
                # Density has no constitutive/material effect and is safe.
                if set(action) - {"op", "targets", "material"} or set(action.get("material", {})) - {"rho"}:
                    raise ValueError("OpenSees nonlinear frame property changes cannot preserve fiber history; only density changes are available")
    if nonlinear:
        from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
        builder = NonlinearSectionBuilder(raw, ops=None)
        builder.preflight_confinement()
        for el in raw.get("elements", []):
            section = builder.sections[el["sec_name"]]
            if section.get("reinforcement") and builder.plan_section(el["sec_name"]) is None:
                raise ValueError(f"OpenSees staged fiber section {el['sec_name']!r} cannot be converted; elastic fallback is not permitted")
    if previous:
        old_elements = {e["id"]: e for e in previous.get("elements", [])}
        probe = OpenCivilToOpenSees(raw)
        for el in raw.get("elements", []):
            if el["id"] not in old_elements:
                continue
            geometry = probe._element_geometry(el["id"])
            before = OpenCivilToOpenSees(previous)
            before.elem_geom[el["id"]] = before._element_geometry(el["id"])
            if probe._determine_split_points(el["id"], geometry["L_total"]) != before._determine_split_points(el["id"], geometry["L_total"]):
                raise ValueError("OpenSees changing point-load positions or distributed-load subdivisions on a retained frame would reset its state")
        old_props = {p["name"]: p for p in previous.get("link_properties", [])}
        old_links = {l["id"]: l for l in previous.get("links", [])}
        for link in raw.get("links", []):
            if link["id"] in old_links:
                old = np.diag(old_props[old_links[link["id"]]["prop_name"]]["stiffness"])
                new = np.diag(properties[link["prop_name"]]["stiffness"])
                if np.any((old == 0) & (new != 0)):
                    raise ValueError("Adding a stiffness component to an existing link requires removal/reinstallation")


class OpenSeesStagedBackend:
    """One live domain per sequence; accepted states never rebuild retained elements."""

    def __init__(self, raw=None):
        self.conv = None
        self.previous = None
        self.pattern_tags = []
        self.series_tags = []
        self.next_pattern = 100000
        self.next_parameter = 1
        self.support_refs = {}
        self.frame_refs = {}
        self.frame_aux = {}
        self.link_records = {}
        self.spring_records = {}
        self.had_nonlinear = False
        self.count = 0
        self.raw = raw

    def begin(self, raw):
        self.raw = raw
        return self

    def close(self):
        ops.wipe()
        self.conv = None

    def _sync_metadata(self, raw):
        conv = self.conv
        conv.d = raw
        conv.materials = {v["name"]: v for v in raw.get("materials", [])}
        conv.sections = {v["name"]: v for v in raw.get("sections", [])}
        conv.nodes = {v["id"]: v for v in raw.get("nodes", [])}
        conv.elements = {v["id"]: v for v in raw.get("elements", [])}
        conv.load_cases = {v["name"]: v for v in raw.get("load_cases", [])}
        conv.load_patterns = {v["name"]: v for v in raw.get("load_patterns", [])}
        if conv._nl_builder is not None:
            conv._nl_builder.d = raw
            conv._nl_builder.materials = conv.materials
            conv._nl_builder.sections = conv.sections

    def _enable_nonlinear(self, lc):
        blk = dict(OpenCivilToOpenSees.NL_DEFAULT_BLOCK)
        blk.update(lc.get("opensees") or {})
        kind = {"None": "Linear", "P-Delta": "PDelta", "Large Displacements": "Corotational"}[lc.get("geom_nonlin", "None")]
        self.conv.configure_nonlinear(kind,blk)

    def _new_pattern(self, kind="Linear"):
        tag = self.next_pattern
        self.next_pattern += 1
        ops.timeSeries(kind, tag)
        ops.pattern("Plain", tag, tag)
        self.pattern_tags.append(tag)
        self.series_tags.append(tag)
        return tag

    def _clear_patterns(self):
        for tag in self.pattern_tags:
            ops.remove("loadPattern", tag)
        for tag in self.series_tags:
            ops.remove("timeSeries", tag)
        self.pattern_tags.clear()
        self.series_tags.clear()

    def _set_supports(self, raw, transition, initial=False):
        current = {nid: list(ops.nodeDisp(nid)) for nid in self.conv.nodes}
        movements = {}
        for action in transition.get("actions", []):
            if action.get("op") == "support" and "imposed" in action:
                for nid in action["node_ids"]:
                    movements[nid] = np.asarray(movements.get(nid, [0.] * 6)) + action["imposed"]
        active = raw.get("info", {}).get("active_dofs", [True] * 6)
        participants = self._participating_dofs(raw)
        previous_nodes = {n["id"]: n for n in (self.previous or {}).get("nodes", [])}
        imposed = {}
        factors = dict(raw.get("_staged_loads", _case(raw).get("loads", [])))
        for load in raw.get("loads", []):
            if load.get("type") == "ground_displacement":
                nid = load["node_id"]
                value = [load.get(k, 0.0) * factors.get(load.get("pattern"), 0.0)
                         for k in ("ux", "uy", "uz", "rx", "ry", "rz")]
                imposed[nid] = np.asarray(imposed.get(nid, [0.0] * 6)) + value
        self._new_pattern("Constant")
        for nid, node in self.conv.nodes.items():
            old = previous_nodes.get(nid, {}).get("restraints", [False] * 6)
            desired = node.get("restraints", [False] * 6)
            for d in range(6):
                ops.remove("sp", nid, d + 1)
                physically_fixed = bool(desired[d]) or not active[d]
                gauge = not participants[nid][d] and not physically_fixed
                key = (nid, d)
                if physically_fixed:
                    if initial:
                        self.support_refs[key] = 0.0
                    elif not old[d]:
                        self.support_refs[key] = current[nid][d]
                    if nid in movements:
                        self.support_refs[key] = self.support_refs.get(key, 0.0) + movements[nid][d]
                    value = self.support_refs.get(key, 0.0) + imposed.get(nid, [0.0] * 6)[d]
                    ops.sp(nid, d + 1, float(value))
                elif gauge:
                    # This DOF has no physical stiffness in the active model.
                    # Retain its previous displacement as a coordinate gauge.
                    if self._nodal_target(raw, nid)[d] != 0.0:
                        raise ValueError(f"Loaded disconnected DOF at node {nid}, component {d + 1}")
                    ops.sp(nid, d + 1, float(current[nid][d]))

    @staticmethod
    def _nodal_target(raw, nid):
        from core.joint_axes import is_joint_rotated, joint_transform_6x6
        value = np.zeros(6)
        factors = dict(raw.get("_staged_loads", []))
        node_data = next((n for n in raw.get("nodes", []) if n["id"] == nid), None)
        ang = node_data.get("local_axes_angles") if node_data else None
        T_j = joint_transform_6x6(ang) if is_joint_rotated(ang) else None
        for load in raw.get("loads", []):
            if load.get("type") == "nodal" and load["node_id"] == nid:
                vec = np.array([load.get(k, 0) for k in ("fx", "fy", "fz", "mx", "my", "mz")], dtype=float)
                coord = str(load.get("coord", load.get("coord_system", "GLOBAL")) or "GLOBAL").strip().upper()
                if coord == "LOCAL" and T_j is not None:
                    vec = T_j.T @ vec
                value += factors.get(load.get("pattern"), 0) * vec
        return value

    @staticmethod
    def _participating_dofs(raw):
        result = {n["id"]: np.zeros(6, dtype=bool) for n in raw["nodes"]}
        for el in raw.get("elements", []):
            result[el["n1_id"]][:] = True
            result[el["n2_id"]][:] = True
        props = {p["name"]: p for p in raw.get("link_properties", [])}
        for link in raw.get("links", []):
            stiffness = np.asarray(props[link["prop_name"]]["stiffness"])
            beta = math.radians(float(link.get("beta", 0)))
            rot = np.array([[1., 0., 0.], [0., math.cos(beta), math.sin(beta)],
                            [0., -math.sin(beta), math.cos(beta)]])
            transform = np.zeros((6, 6))
            transform[:3, :3] = transform[3:, 3:] = rot
            has = np.any(np.abs(transform.T @ stiffness @ transform) > 0, axis=0)
            for nid in link["nodes"]:
                result[nid] |= has
        for node in raw["nodes"]:
            if node.get("spring_matrix") is not None:
                result[node["id"]] |= np.any(np.abs(node["spring_matrix"]) > 0, axis=0)
        return result

    def _build_frames(self, eids, nonlinear, initial=False):
        conv = self.conv
        all_elements = conv.elements
        # Reserve user identities even when inactive so auxiliary IDs never
        # collide with a later activation. Root passes the complete raw model.
        catalog_raw = self.raw or conv.d
        max_node = max((n["id"] for n in catalog_raw.get("nodes", [])), default=0)
        max_ele = max((e["id"] for e in catalog_raw.get("elements", [])), default=0)
        conv._next_free_node_tag = max(conv._next_free_node_tag, max_node + 1)
        conv._next_free_ele_tag = max(conv._next_free_ele_tag, max_ele + 1)
        for eid in eids:
            el = all_elements[eid]
            refs = {nid: np.asarray(ops.nodeDisp(nid), dtype=float) for nid in (el["n1_id"], el["n2_id"])}
            is_fiber = nonlinear and bool(conv.sections[el["sec_name"]].get("reinforcement"))
            old_nodes, old_eles = set(ops.getNodeTags()), set(ops.getEleTags())
            conv.elements = {eid: el}
            # ElasticTimoshenkoBeam takes the current displaced chord length
            # but does not subtract the installation displacement in its force
            # response. Build its original linear geometry, then apply the
            # exact K*u_install reference term in domain equilibrium/results.
            if not is_fiber:
                for nid in refs:
                    for d in range(6):
                        ops.setNodeDisp(nid, d + 1, 0.0, "-commit")
            try:
                conv._use_installation_chord = is_fiber and not initial
                conv._build_elements()
            finally:
                conv._use_installation_chord = False
                if not is_fiber:
                    for nid, vector in refs.items():
                        for d in range(6):
                            ops.setNodeDisp(nid, d + 1, float(vector[d]), "-commit")
                conv.elements = all_elements
            auxiliaries = set(ops.getNodeTags()) - old_nodes
            for nid in auxiliaries:
                # Split-node installation references are interpolated from
                # the two stable host joint identities.
                p = np.asarray(ops.nodeCoord(nid))
                p1 = np.asarray(ops.nodeCoord(el["n1_id"]))
                p2 = np.asarray(ops.nodeCoord(el["n2_id"]))
                t = float(np.dot(p - p1, p2 - p1) / np.dot(p2 - p1, p2 - p1))
                v = (1 - t) * refs[el["n1_id"]] + t * refs[el["n2_id"]]
                for parent, children in conv.rigid_slaves.items():
                    if nid in children and parent in refs:
                        v = refs[parent].copy()
                        v[:3] += np.cross(v[3:], p - np.asarray(ops.nodeCoord(parent)))
                for d in range(6):
                    ops.setNodeDisp(nid, d + 1, float(v[d]), "-commit")
            self.frame_aux[eid] = (set(ops.getEleTags()) - old_eles, auxiliaries)
            self.frame_refs[eid] = {nid: np.asarray(ops.nodeDisp(nid), dtype=float)
                                    for nid in set(refs) | auxiliaries}

    def _remove_frame(self, eid):
        conv = self.conv
        elements, nodes = self.frame_aux.pop(eid)
        for tag in elements:
            ops.remove("element", tag)
        for tag in nodes:
            ops.remove("mp", tag)
            ops.remove("node", tag)
        for registry in (conv.split_info, conv.elem_geom, conv.element_local_axes,
                         conv.element_weight_per_len, conv.element_mass_kg, self.frame_refs):
            registry.pop(eid, None)
        conv.nl_elements = [tag for tag in conv.nl_elements if tag not in elements]
        for registry in (conv.rigid_slaves, conv.eq_slaves):
            for nid in list(registry):
                registry[nid] = [entry for entry in registry[nid]
                                 if (entry[0] if isinstance(entry, tuple) else entry) not in nodes]

    def _build_links(self, raw):
        props = {p["name"]: p for p in raw.get("link_properties", [])}
        for link in raw.get("links", []):
            lid = link["id"]
            prop = props[link["prop_name"]]
            stiffness = np.diag(prop["stiffness"])
            old = self.link_records.get(lid)
            if old and np.array_equal(old["stiffness"], stiffness):
                continue
            if old:
                # Elastic parameter updates preserve zeroLength's installed
                # displacement reference, unlike replacing the element.
                material_index = 0
                for index, (material, value) in enumerate(zip(old["materials"], stiffness)):
                    if material is None and value:
                        raise ValueError("Adding a stiffness component to an existing link requires removal/reinstallation")
                    if material is not None:
                        material_index += 1
                        self._parameter(old["tag"], ("material", material_index, "E"), float(value))
                old["stiffness"] = stiffness.copy()
                continue
            node_ids = link["nodes"]
            ground = None
            if len(node_ids) == 1:
                ground = self.conv._next_free_node_tag
                self.conv._next_free_node_tag += 1
                ops.node(ground, *ops.nodeCoord(node_ids[0]))
                ops.fix(ground, *([1] * 6))
                ni, nj = ground, node_ids[0]
            else:
                ni, nj = node_ids
            materials, emitted, dirs = [], [], []
            for d, value in enumerate(stiffness):
                if value:
                    mt = self.conv._next_mat_tag()
                    ops.uniaxialMaterial("Elastic", mt, float(value))
                    emitted.append(mt)
                    dirs.append(d + 1)
                    materials.append(mt)
                else:
                    materials.append(None)
            tag = self.conv._next_free_ele_tag
            self.conv._next_free_ele_tag += 1
            if emitted:
                # Coincident links use the existing zero-length/global-axis
                # convention; beta is an explicit rotation about local X.
                beta = math.radians(float(link.get("beta", 0)))
                ops.element("zeroLength", tag, ni, nj, "-mat", *emitted, "-dir", *dirs,
                            "-orient", 1., 0., 0., 0., math.cos(beta), math.sin(beta))
            self.link_records[lid] = {"tag": tag if emitted else None, "ground": ground,
                                      "materials": materials, "stiffness": stiffness.copy(),
                                      "nodes": (ni, nj)}

    def _build_springs(self, raw):
        active = {n["id"]: n for n in raw["nodes"] if n.get("spring_matrix") is not None}
        for nid in set(self.spring_records) - set(active):
            record = self.spring_records.pop(nid)
            for tag in record["elements"]:
                ops.remove("element", tag)
            for tag in record["ground"]:
                ops.remove("node", tag)
        for nid, node in active.items():
            matrix = np.asarray(node["spring_matrix"], dtype=float)
            record = self.spring_records.get(nid)
            if record and np.array_equal(record["matrix"], matrix):
                continue
            displacement = np.asarray(ops.nodeDisp(nid), dtype=float)
            reference = record["reference"] if record else displacement.copy()
            if record:
                for tag in record["elements"]:
                    ops.remove("element", tag)
                for tag in record["ground"]:
                    ops.remove("node", tag)
            # Elastic-only reconstruction retains the original installation
            # strain; no nonlinear material is replaced or reset here.
            for d in range(6):
                ops.setNodeDisp(nid, d + 1, float(reference[d]), "-commit")
            old_nodes, old_eles = set(ops.getNodeTags()), set(ops.getEleTags())
            self.conv._build_node_spring(nid, node)
            for d in range(6):
                ops.setNodeDisp(nid, d + 1, float(displacement[d]), "-commit")
            self.spring_records[nid] = {"matrix": matrix.copy(), "reference": reference,
                                         "elements": set(ops.getEleTags()) - old_eles,
                                         "ground": set(ops.getNodeTags()) - old_nodes}
        # Reactions are read from the real zeroLength elements, not K*u_total.
        self.conv.spring_nodes_static = []

    def _parameter(self, element, args, value):
        tag = self.next_parameter
        self.next_parameter += 1
        ops.parameter(tag, "element", element, *args)
        ops.updateParameter(tag, value)
        ops.remove("parameter", tag)

    def _update_properties(self, raw):
        conv = self.conv
        for eid in conv.elements:
            g = conv._element_geometry(eid)
            old = conv.elem_geom[eid]
            sp = g["props"]
            if not any(tag in conv.nl_elements for tag in conv.split_info[eid]["ele_tags"]):
                scale = g["L_clear"] / g["L_total"]
                values = {"E": sp["E"], "G": sp["G"], "A": sp["A"] * scale,
                          "J": sp["J"] * scale, "Iz": sp["I22"], "Iy": sp["I33"],
                          "Avy": sp["As3"] or max(sp["A"], 1e-30) * 1e8,
                          "Avz": sp["As2"] or max(sp["A"], 1e-30) * 1e8}
                if sp != old["props"]:
                    for tag in conv.split_info[eid]["ele_tags"]:
                        for key, value in values.items():
                            self._parameter(tag, (key,), value)
            conv.elem_geom[eid] = g
            conv.element_weight_per_len[eid] = sp["A_gross"] * sp["rho"] * sp["weight_mod"]

    def _effective_loads(self, raw):
        if raw is None:
            return []
        factors = dict(raw.get("_staged_loads", []))
        result = [(copy.deepcopy(load), factors.get(load.get("pattern"), 0.0))
                  for load in raw.get("loads", []) if load.get("type") != "ground_displacement"]
        sections = {s["name"]: s for s in raw.get("sections", [])}
        materials = {m["name"]: m for m in raw.get("materials", [])}
        sw = sum(factors.get(p["name"], 0) * p.get("sw_mult", 0) for p in raw.get("load_patterns", []))
        if sw:
            for element in raw.get("elements", []):
                section = sections[element["sec_name"]]
                sp = self.conv._section_props(section, materials[section["mat_name"]])
                w = -sp["A_gross"] * sp["rho"] * sp["weight_mod"] * sw
                result.append(({"type": "member_dist", "element_id": element["id"],
                                "wx": 0., "wy": 0., "wz": w, "coord": "Global"}, 1.0))
            props = {p["name"]: p for p in raw.get("link_properties", [])}
            for link in raw.get("links", []):
                for nid in link["nodes"]:
                    result.append(({"type": "nodal", "node_id": nid, "fz":
                                    -props[link["prop_name"]].get("weight", 0) * sw / len(link["nodes"])}, 1.0))
        return [(load, factor) for load, factor in result if factor]

    def _apply_loads(self, records):
        conv = self.conv
        for load, factor in records:
            if load.get("type") == "nodal":
                conv._apply_nodal_load(load, factor)
            elif load.get("element_id") in conv.elements:
                if load["type"] == "member_point":
                    conv._apply_member_point_load(load, factor)
                elif not conv._is_simple_full_span_udl(load):
                    conv._apply_member_dist_trapezoidal(load, factor)
                else:
                    conv._apply_member_dist_load(load, factor)

    def _frame_reference_forces(self):
        result = {}
        for eid, refs in self.frame_refs.items():
            for tag in self.conv.split_info[eid]["ele_tags"]:
                if tag in self.conv.nl_elements:
                    continue
                ni, nj = ops.eleNodes(tag)
                axes = np.asarray([ops.eleResponse(tag, axis) for axis in ("xaxis", "yaxis", "zaxis")])
                length = np.linalg.norm(np.asarray(ops.nodeCoord(nj)) - ops.nodeCoord(ni))
                sp = self.conv.elem_geom[eid]["props"]
                g = self.conv.elem_geom[eid]
                scale = g["L_clear"] / g["L_total"]
                k, _ = local_timoshenko_matrices(sp["E"], sp["G"], sp["A"] * scale,
                    sp["J"] * scale, sp["I33"], sp["I22"],
                    sp["As3"] or max(sp["A"], 1e-30) * 1e8,
                    sp["As2"] or max(sp["A"], 1e-30) * 1e8, length)
                vector = np.r_[refs.get(ni, np.zeros(6)), refs.get(nj, np.zeros(6))]
                local = (vector.reshape(4, 3) @ axes.T).ravel()
                force = k @ local
                global_force = (force.reshape(4, 3) @ axes).ravel()
                result[tag] = force
                ops.load(ni, *global_force[:6].tolist())
                ops.load(nj, *global_force[6:].tolist())
        return result

    def _results(self, reference_forces):
        result = self.conv.get_results_dict()
        # Domain reference forces are fixed constitutive terms, not physical
        # external loads. Subtract them in force records and support residuals.
        for eid, record in result["opensees_forces"].items():
            for segment in record["segments"]:
                force = reference_forces.get(segment["tag"])
                if force is not None:
                    corrected = np.asarray(segment["local_forces"]) - force
                    segment["local_forces"] = corrected.tolist()
                    segment["end_forces"] = (corrected.reshape(4, 3) @ np.asarray(segment["to_opencivil"]).T).ravel().tolist()
            record["end_forces"] = record["segments"][0]["end_forces"][:6] + record["segments"][-1]["end_forces"][6:]
        result["link_forces"] = {str(lid): list(ops.eleForce(rec["tag"])) if rec["tag"] is not None else [0.] * 12
                                  for lid, rec in self.link_records.items()}
        # Independent ground links carry a reaction on their active joint.
        base = result["base_reaction"]
        for nid, rec in self.spring_records.items():
            force = -sum((np.asarray(ops.eleForce(tag)[6:]) for tag in rec["elements"]), start=np.zeros(6))
            out = np.asarray(result["reactions"][nid])
            fixed = self.conv.nodes[nid].get("restraints", [False] * 6)
            contribution = force.copy()
            result["reactions"][nid] = (out + contribution).tolist()
            xyz = np.array([self.conv.nodes[nid][k] for k in "xyz"])
            contribution[3:] += np.cross(xyz, contribution[:3])
            for key, value in zip(("Fx", "Fy", "Fz", "Mx", "My", "Mz"), contribution):
                base[key] += float(value)
            if str(nid) not in result["restrained_nodes"]:
                result["restrained_nodes"].append(str(nid))
        for lid, rec in self.link_records.items():
            if rec["ground"] is None or rec["tag"] is None:
                continue
            nid = rec["nodes"][1]
            force = -np.asarray(ops.eleForce(rec["tag"])[6:])
            out = np.asarray(result["reactions"][nid])
            fixed = self.conv.nodes[nid].get("restraints", [False] * 6)
            contribution = force.copy()
            result["reactions"][nid] = (out + contribution).tolist()
            xyz = np.array([self.conv.nodes[nid][k] for k in "xyz"])
            contribution[3:] += np.cross(xyz, contribution[:3])
            for key, value in zip(("Fx", "Fy", "Fz", "Mx", "My", "Mz"), contribution):
                base[key] += float(value)
            if str(nid) not in result["restrained_nodes"]:
                result["restrained_nodes"].append(str(nid))
        return result

    def solve_stage(self, raw, stage, prior_state=None, transition=None, progress_callback=None):
        transition = transition or {"actions": []}
        cb = progress_callback or (lambda message, pct: None)
        validate_opensees_stage(raw, stage, transition, self.had_nonlinear)
        lc = _case(raw)
        nonlinear = stage["method"] == "Nonlinear Static"
        if self.conv is None:
            self.conv = OpenCivilToOpenSees(raw)
            if nonlinear:
                self._enable_nonlinear(lc)
            ops.wipe()
            ops.model("basic", "-ndm", 3, "-ndf", 6)
            for nid, node in self.conv.nodes.items():
                ops.node(nid, node["x"], node["y"], node["z"])
            self._build_frames(list(self.conv.elements), nonlinear, initial=True)
            self.conv._build_diaphragms()
        else:
            old_case = _case(self.previous)
            if nonlinear and not self.had_nonlinear and self.previous.get("elements") and (
                    _has_fibers(self.previous) or lc.get("geom_nonlin", "None") != "None"):
                raise ValueError("OpenSees linear-to-nonlinear frame conversion would reset installation/material state; start these frames in Nonlinear Static")
            if nonlinear and old_case.get("geom_nonlin", "None") != lc.get("geom_nonlin", "None"):
                raise ValueError("OpenSees retained frames require unchanged geometric formulation between nonlinear stages")
            self._clear_patterns()
            old_ids = set(self.conv.elements)
            new_ids = {e["id"] for e in raw.get("elements", [])}
            for eid in old_ids - new_ids:
                self._remove_frame(eid)
            for lid in set(self.link_records) - {l["id"] for l in raw.get("links", [])}:
                rec = self.link_records.pop(lid)
                if rec["tag"] is not None:
                    ops.remove("element", rec["tag"])
                if rec["ground"] is not None:
                    ops.remove("node", rec["ground"])
            self._sync_metadata(raw)
            if nonlinear and self.conv._nl_builder is None:
                self._enable_nonlinear(lc)
            self._build_frames(list(new_ids - old_ids), nonlinear)
            self._update_properties(raw)
            if any(a.get("op") == "constraint" for a in transition.get("actions", [])):
                for slaves in self.conv.diaphragm_slave_map.values():
                    for nid in slaves[1]:
                        ops.remove("mp", nid)
                self.conv.diaphragm_slave_map.clear()
                self.conv.diaphragm_constrained_dofs.clear()
                self.conv.diaphragm_groups.clear()
                self.conv.diaphragm_master.clear()
                self.conv._diaph_slave_ids.clear()
                self.conv._build_diaphragms()
        self._build_links(raw)
        self._build_springs(raw)
        self._set_supports(raw, transition, initial=self.previous is None)
        self._new_pattern("Constant")
        references = self._frame_reference_forces()
        new_loads = self._effective_loads(raw)
        old_loads = self._effective_loads(self.previous)
        # Hosted loads disappear with a removed element, while independent
        # nodal loads survive. Applying retained old loads once and their
        # signed difference makes stage actions cumulative without duplication.
        retained = [(load, factor) for load, factor in old_loads
                    if "element_id" not in load or load["element_id"] in self.conv.elements]
        self._new_pattern("Constant")
        self._apply_loads(retained)
        self._new_pattern("Linear")
        self._apply_loads(new_loads)
        self._apply_loads([(load, -factor) for load, factor in retained])
        ops.setTime(0.)
        if nonlinear:
            blk = dict(OpenCivilToOpenSees.NL_DEFAULT_BLOCK)
            blk.update(lc.get("opensees") or {})
            self.conv._setup_solution(blk)
            # UmfPack also handles a domain whose final free DOF is restrained.
            ops.system("UmfPack")
            self.conv._perf = {"analyze_n": 0, "analyze_s": 0., "fail_n": 0}
            self.conv._relaxed = []
            steps = max(1, int(blk.get("load_steps", 10)))
            from core.opensees_port.os_equilibrium import StaticBalance
            balance=StaticBalance(self.conv,ops)
            balance.prepare()
            accepted = []
            def accept_increment(size):
                _,failure=balance.increment(case=lc["name"],target_index=step+1,target=(step+1)/steps,
                                            target_units="load factor",increment=len(accepted)+1)
                if failure:
                    from core.opensees_port.os_integration import MechanismError
                    raise MechanismError("invalid_equilibrium",str(failure),balance=failure)
                accepted.append(size)
            for step in range(steps):
                cb(f"Load increment {step + 1}/{steps}; restoring staged equilibrium", 20 + 65 * step / steps)
                ok = self.conv._robust_step(lambda size: ops.integrator("LoadControl", size), 1. / steps,
                                           accept_increment)
                if ok:
                    raise RuntimeError(f"OpenSees stage failed to converge at increment {step + 1}, status {ok}")
            from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder
            recorder = OpenSeesHingeRecorder(self.conv, ops)
            hinge_states = recorder.capture(len(accepted))
        else:
            ops.wipeAnalysis()
            ops.system("UmfPack")
            ops.numberer("RCM")
            ops.constraints("Transformation")
            ops.integrator("LoadControl", 1.)
            ops.algorithm("Linear")
            ops.analysis("Static")
            cb("Solving equilibrium increment about the carried state", 40)
            ok = ops.analyze(1)
            if ok:
                raise RuntimeError(f"OpenSees staged linear system is unstable or failed, status {ok}")
            hinge_states = None
        result = self._results(references)
        if not all(np.all(np.isfinite(vector)) for vector in result["displacements"].values()):
            raise RuntimeError("OpenSees stage returned non-finite displacements")
        result["info"] = {"type": stage["method"], "engine": "opensees", "case_name": "__staged__",
                           "steps": steps if nonlinear else 1}
        if nonlinear:
            result["info"]["opensees_equilibrium"]=balance.report
            result["info"]["opensees_integration"]=list(self.conv._nl_builder.integration_receipts.values())
            result["info"]["relaxed_steps"] = copy.deepcopy(self.conv._relaxed)
        if hinge_states:
            result["hinge_states"] = hinge_states
            result["hinge_sections"] = recorder.sections
            result["info"].update(opensees_hinge_schema=1,
                                   opensees_hinge_sections=recorder.sections,
                                   opensees_hinge_warnings=recorder.warnings,
                                   opensees_fiber_validity=recorder.validity.result())
        result = _json_safe(result)
        self.previous = copy.deepcopy(raw)
        self.had_nonlinear |= nonlinear
        self.count += 1
        ops.loadConst("-time", 0.)
        state = {"accepted_stage": stage["id"], "displacements": copy.deepcopy(result["displacements"]),
                 "installation_references": {str(eid): {str(nid): v.tolist() for nid, v in refs.items()}
                                             for eid, refs in self.frame_refs.items()},
                 "history": "OpenSees committed domain; retained elements are never reconstructed"}
        if hinge_states:
            state["committed_section_observations"] = copy.deepcopy(result["hinge_states"])
        state["support_references"] = {f"{nid}:{d + 1}": float(value)
                                       for (nid, d), value in self.support_refs.items()}
        state["link_observations"] = copy.deepcopy(result["link_forces"])
        return result, state, {}


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value
