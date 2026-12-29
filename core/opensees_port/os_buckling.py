"""Elastic flexural frame buckling assembled by OpenSees.

The reference state is first order and all selected loads scale together.
K0 phi = lambda (K0 - Kref) phi; mass and nonlinear materials are not used.
The elastic converter is subclassed so existing static/modal builds are unchanged.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import time

import numpy as np
from scipy.sparse import coo_matrix
import openseespy.opensees as ops

from core.opensees_port.OS_OP import OpenCivilToOpenSees
from core.opensees_port.os_buckling_element_matrices import (
    elastic_beam_column_matrix, local_timoshenko_matrices,
)
from core.opensees_port.os_buckling_sparse_solver import eigenpairs as _eigenpairs
from core.solver.linear_static.error_definitions import SolverException


DEFAULT_SEGMENTS = 8
DEFAULT_EIGEN_TOL = 1e-9


def _fail(message, code="E104"):
    raise SolverException(code, message)


def _integer(value, name, low, high=None):
    try:
        number = int(value)
        if isinstance(value, bool) or float(value) != number or number < low or (high is not None and number > high):
            raise ValueError
        return number
    except (ValueError, TypeError, OverflowError):
        bounds = f"between {low} and {high}" if high is not None else f"at least {low}"
        _fail(f"OpenSees Buckling: {name} must be an integer {bounds}.")


def _prepare(data, case_name):
    """Validate the active reference inputs and operate on an independent copy."""
    data = copy.deepcopy(data)
    cases = data.get("load_cases", [])
    if isinstance(cases, dict):
        cases = [dict(c, name=name) for name, c in cases.items()]
    matches = [c for c in cases if c.get("name") == case_name]
    if len(matches) != 1 or matches[0].get("type") != "Buckling":
        _fail(f"Case '{case_name}' must identify one Buckling case.")
    case = matches[0]
    segments = _integer(case.get("buckling_segments", DEFAULT_SEGMENTS), "buckling_segments", 1)
    modes = _integer(case.get("num_modes", 12), "num_modes", 1)
    try:
        tolerance = float(case.get("eigen_tol", DEFAULT_EIGEN_TOL))
        if not math.isfinite(tolerance) or not 0 < tolerance < 1:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        _fail("OpenSees Buckling: eigen_tol must be finite and between zero and one.")
    area_secs = {s.get("name"): s for s in data.get("area_sections", []) if isinstance(s, dict)}
    for name in ("cables", "tendons", "slabs", "area_elements", "links"):
        entries = data.get(name)
        if name == "area_elements" and entries:
            entries = [
                ae for ae in entries
                if not isinstance(ae, dict)
                or (area_secs.get(ae.get("sec_name")) or {}).get("modeling_type")
                not in ("Tributary Area", "Code Based (TS 500)")
            ]
        if entries:
            _fail(f"OpenSees Buckling supports elastic frames; {name} are not converted.", "E305")
    if not data.get("elements"):
        _fail("OpenSees Buckling requires frame elements.", "E301")
    np_sec_names = {s.get("name") for s in data.get("sections", []) if s.get("type") == "nonprismatic"}
    if np_sec_names and any(el.get("sec_name") in np_sec_names for el in data.get("elements", [])):
        _fail("OpenSees Buckling does not support nonprismatic frame elements.", "E209")
    patterns = {p["name"]: p for p in data.get("load_patterns", [])}
    loads = {}
    for entry in case.get("loads", []):
        try:
            name, factor = entry
            factor = float(factor)
            if name not in patterns or not math.isfinite(factor):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            _fail("OpenSees Buckling reference loads must name existing patterns with finite factors.")
        loads[name] = loads.get(name, 0.0) + factor
        if not math.isfinite(loads[name]):
            _fail("OpenSees Buckling combined reference factors must remain finite.")
    loads = {name: factor for name, factor in loads.items() if factor != 0.0}
    if not loads:
        _fail("OpenSees Buckling has no nonzero reference load patterns.", "E304")
    for name in loads:
        if patterns[name].get("auto_lateral", "None") not in (None, "None", ""):
            _fail(f"OpenSees Buckling does not convert auto-lateral pattern '{name}'.", "E305")
    data["load_patterns"] = [patterns[name] for name in loads]
    data["loads"] = [ld for ld in data.get("loads", []) if ld.get("pattern") in loads]
    nodes = {n["id"]: n for n in data.get("nodes", [])}
    elements = {e["id"]: e for e in data["elements"]}
    if len(nodes) != len(data.get("nodes", [])) or len(elements) != len(data["elements"]):
        _fail("OpenSees Buckling requires unique node and element IDs.")
    sections = {s["name"]: s for s in data.get("sections", [])}
    materials = {m["name"] for m in data.get("materials", [])}
    for element in elements.values():
        if element.get("type") not in (None, "frame", "beam", "Frame", "Beam"):
            _fail("OpenSees Buckling only converts frame/beam elements.", "E305")
        if element.get("n1_id") not in nodes or element.get("n2_id") not in nodes:
            _fail("An OpenSees Buckling frame references an unknown node.")
        section = sections.get(element.get("sec_name"))
        if section is None or section.get("mat_name") not in materials:
            _fail("An OpenSees Buckling frame references a missing section or material.", "E103")
    for ld in data["loads"]:
        kind = ld.get("type")
        if kind not in ("nodal", "member_point", "member_dist"):
            _fail(f"OpenSees Buckling does not convert active load type '{kind}'.", "E305")
        if kind == "nodal" and ld.get("node_id") not in nodes:
            _fail("An active nodal load references an unknown node.")
        if kind != "nodal" and ld.get("element_id") not in elements:
            _fail("An active member load references an unknown element.")
        for key in ("fx", "fy", "fz", "mx", "my", "mz", "wx", "wy", "wz", "force", "dist"):
            if key in ld and not math.isfinite(float(ld[key])):
                _fail("OpenSees Buckling active load values must be finite.")
        for key in ("distances", "magnitudes"):
            if key in ld and not np.all(np.isfinite(ld[key])):
                _fail("OpenSees Buckling member-load tables must be finite.")
    active = (data.get("info") or {}).get("active_dofs") or [True] * 6
    if len(active) != 6:
        _fail("OpenSees Buckling requires six active-DOF flags.")
    for node in nodes.values():
        if len(node.get("restraints", [False] * 6)) != 6:
            _fail("OpenSees Buckling requires six restraint flags per node.")
        if not np.all(np.isfinite([node[k] for k in "xyz"])):
            _fail("OpenSees Buckling node coordinates must be finite.")
        spring = node.get("spring_matrix")
        if spring is not None:
            spring = np.asarray(spring, dtype=float)
            if spring.shape != (6, 6) or not np.all(np.isfinite(spring)):
                _fail("OpenSees Buckling requires finite 6 by 6 joint springs.")
    reference_name = "__OPENSEES_BUCKLING_REFERENCE__"
    while reference_name in {c.get("name") for c in cases}:
        reference_name += "_"
    data["load_cases"] = [dict(case), {"name": reference_name, "type": "Linear Static",
                                      "loads": list(loads.items()), "p_delta": False}]
    return data, case, reference_name, segments, modes, tolerance


class _BucklingConverter(OpenCivilToOpenSees):
    def __init__(self, data, segments):
        super().__init__(data)
        self.segments = segments
        self.extra_fixed = {}
        self.mesh_elements = []
        self.end_paths = {}
        self.beam_operators = []
        self.arm_operators = []
        self.operator_axes = {}
        self.connection_operators = []
        self.node_operators = []
        self.internal_nodes = set()
        self.member_loads = {}
        self.pattern_loads = {}
        for load in self.d.get("loads", []):
            self.member_loads.setdefault(load.get("element_id"), []).append(load)
            self.pattern_loads.setdefault(load.get("pattern"), []).append(load)

    def _apply_explicit_loads(self, pattern_name, scale):
        all_loads = self.d.get("loads", [])
        try:
            self.d["loads"] = self.pattern_loads.get(pattern_name, [])
            super()._apply_explicit_loads(pattern_name, scale)
        finally:
            self.d["loads"] = all_loads

    def _determine_split_points(self, eid, length):
        g = self.elem_geom[eid]
        if not math.isfinite(length) or length <= 1e-9 or not math.isfinite(g["L_clear"]) or g["L_clear"] <= 1e-9:
            _fail("OpenSees Buckling frames require positive finite clear lengths.", "E201")
        left, right = g["ri"] / length, 1.0 - g["rj"] / length
        # The inherited converter scans loads. Limit that scan to this member
        # without changing its load-boundary rules or the independent input copy.
        all_loads = self.d.get("loads", [])
        member_loads = self.member_loads.get(eid, [])
        try:
            self.d["loads"] = member_loads
            points = super()._determine_split_points(eid, length)
        finally:
            self.d["loads"] = all_loads
        # Existing trapezoidal conversion omits rigid-zone load portions.
        if (g["ri"] or g["rj"]) and any(
            ld.get("element_id") == eid and ld.get("type") == "member_dist"
            and not self._is_simple_full_span_udl(ld) for ld in member_loads
        ):
            _fail("Varying/partial member loads with rigid end zones are not supported in OpenSees Buckling.", "E305")
        points += [left + (right - left) * j / self.segments for j in range(1, self.segments)]
        return sorted({round(t, 12) for t in points if left + 1e-10 < t < right - 1e-10})

    def _end_connection(self, eid, node_id, end, rel, geometry):
        before = self._next_free_node_tag
        tag = super()._end_connection(eid, node_id, end, rel, geometry)
        path = [node_id] + list(range(before, self._next_free_node_tag))
        self.end_paths[eid, end] = path
        if any(rel):
            base = path[-2]
            constrained = {d for slave, ds in self.eq_slaves.get(base, []) if slave == tag for d in ds}
            fixed = {k for k, active in enumerate(self.active_dofs) if not active and k not in constrained}
            if fixed:
                ops.fix(tag, *[int(k in fixed) for k in range(6)])
                self.extra_fixed[tag] = fixed
            axes = np.asarray(geometry["axes"])
            gmap = np.argmax(np.abs(axes), axis=1)
            aligned = (base == node_id and node_id not in self._diaph_slave_ids
                       and len(set(gmap)) == 3
                       and np.all(np.abs(axes[np.arange(3), gmap]) > 1.0 - 1e-9))
            kt, kr = self._stiff_ref(geometry)
            tiny = max(kt, kr) * 1e-12
            diagonal = [tiny if k >= 3 and rel[k] else
                        0.0 if aligned or rel[k] else (kt if k < 3 else kr) * 1e7
                        for k in range(6)]
            stiffness = np.zeros((6, 6))
            for start in (0, 3):
                stiffness[start:start+3, start:start+3] = axes.T @ np.diag(diagonal[start:start+3]) @ axes
            self.connection_operators.append((base, tag, stiffness))
        return tag

    def _build_nodes(self):
        super()._build_nodes()
        for nid, k_sup in getattr(self, "_rotated_support_K", {}).items():
            self.node_operators.append((nid, k_sup))

    def _build_node_spring(self, nid, node):
        super()._build_node_spring(nid, node)
        stiffness = np.asarray(node["spring_matrix"], dtype=float)
        stiffness = (stiffness + stiffness.T) * 0.5
        T_j = self._node_T_joint.get(nid)
        if T_j is not None and str(node.get("spring_coord_system", "LOCAL") or "LOCAL").strip().upper() == "LOCAL":
            stiffness = T_j.T @ stiffness @ T_j
        cutoff = 1e-9 * np.max(np.abs(stiffness))
        effective = np.zeros((6, 6))
        for start in (0, 3):
            values, vectors = np.linalg.eigh(stiffness[start:start+3, start:start+3])
            values[np.abs(values) <= cutoff] = 0.0
            effective[start:start+3, start:start+3] = (vectors * values) @ vectors.T
        self.node_operators.append((nid, effective))

    def _penalty_arm(self, ni, nj, off):
        super()._penalty_arm(ni, nj, off)
        kt, kr = self._arm_scale
        length = float(np.linalg.norm(off))
        inertia = max(kr * length, kt * length ** 3)
        self.arm_operators.append((self.rigid_arm_elements[-1], ni, nj,
                                   (1.0, 1.0, kt * length, inertia, inertia, inertia, length)))

    def _emit_beam(self, tag, ni, nj, E, G, A, J, I33, I22, As3, As2, transf_tag, sec_name):
        if not np.all(np.isfinite([E, G, A, J, I33, I22, As3, As2])) or min(E, G, A, J, I33, I22, As3, As2) <= 0:
            _fail("OpenSees Buckling requires positive finite elastic frame properties.", "E202")
        # The live domain supplies a first-order reference solution/force state.
        # Buckling geometric stiffness is assembled separately from the exact
        # installed-element derivative, using this state's axial force.
        ops.element("ElasticTimoshenkoBeam", tag, ni, nj, E, G, A, J, I33, I22,
                    As3, As2, transf_tag)
        length = float(np.linalg.norm(np.asarray(ops.nodeCoord(nj)) - ops.nodeCoord(ni)))
        self.beam_operators.append((tag, ni, nj, (E, G, A, J, I33, I22, As3, As2, length)))

    def build_model(self, case_name=None):
        super().build_model(case_name)
        if self.unsupported:
            _fail("OpenSees Buckling cannot solve an incomplete conversion: " + "; ".join(self.unsupported), "E305")
        # Query installed-element axes before the reference analysis. For
        # elasticBeamColumn rigid arms, a later axis response can overwrite
        # OpenSees' cached global resisting force despite unchanged node state.
        # Exact orientation is constant in this first-order reference domain.
        for tag, *_ in self.beam_operators + self.arm_operators:
            axes = np.asarray([ops.eleResponse(tag, axis) for axis in ("xaxis", "yaxis", "zaxis")], dtype=float)
            if axes.shape != (3, 3) or not np.all(np.isfinite(axes)):
                _fail("OpenSees Buckling returned invalid element axes.", "E303")
            self.operator_axes[tag] = axes.copy()
        for parent, chain in self.split_info.items():
            self.internal_nodes.update(chain["node_chain"][1:-1])
            for tag in chain["ele_tags"]:
                ni, nj = ops.eleNodes(tag)
                self.mesh_elements.append({"id": tag, "parent_id": parent, "n1_id": ni, "n2_id": nj})
            for end in ("i", "j"):
                path = self.end_paths[parent, end]
                if end == "j":
                    path = path[::-1]
                for index, (ni, nj) in enumerate(zip(path, path[1:])):
                    self.mesh_elements.append({"id": f"connection-{end}:{parent}:{index}",
                                               "parent_id": parent, "n1_id": ni, "n2_id": nj,
                                               "rigid": True})


def _constraints(conv):
    """Physical slave components as combinations of retained physical components."""
    rules = {}
    for master, slaves in conv.rigid_slaves.items():
        for slave in slaves:
            r = np.asarray(ops.nodeCoord(slave)) - np.asarray(ops.nodeCoord(master))
            skew = np.array([[0., -r[2], r[1]], [r[2], 0., -r[0]], [-r[1], r[0], 0.]])
            for k in range(6):
                terms = {(master, k): 1.0}
                if k < 3:
                    terms.update({(master, j + 3): -skew[k, j] for j in range(3) if skew[k, j]})
                rules[slave, k] = terms
    for master, items in conv.eq_slaves.items():
        for slave, ds in items:
            for k in ds:
                rules[slave, k] = {(master, k): 1.0}
    for master, (axis, slaves) in conv.diaphragm_slave_map.items():
        p1, p2, rot = {"Z": (0, 1, 5), "X": (1, 2, 3), "Y": (2, 0, 4)}[axis]
        constrained = getattr(conv, "diaphragm_constrained_dofs", {}).get(master, (p1, p2, rot))
        if constrained == (p1, p2, rot):
            a = "XYZ".index(axis)
            for slave in slaves:
                r = np.asarray(ops.nodeCoord(slave)) - np.asarray(ops.nodeCoord(master))
                cross = np.cross(np.eye(3)[a], r)
                for k in range(3):
                    if k != a:
                        terms = {(master, k): 1.0}
                        if cross[k]:
                            terms[master, a + 3] = cross[k]
                        rules[slave, k] = terms
                rules[slave, a + 3] = {(master, a + 3): 1.0}
        else:
            for slave in slaves:
                for k in constrained:
                    rules[slave, k] = {(master, k): 1.0}
    return rules


def _fixed(conv, tag):
    if tag in conv._ground_nodes:
        return set(range(6))
    if tag in conv.nodes:
        r = conv.nodes[tag].get("restraints", [False] * 6)
        return {k for k in range(6) if r[k] or not conv.active_dofs[k]}
    if tag in conv.extra_fixed:
        return conv.extra_fixed[tag]
    if tag in conv.internal_nodes:
        return {k for k in range(6) if not conv.active_dofs[k]}
    return set()


def _reference_solve(conv, reference_name, count):
    if count == 0:
        _fail("OpenSees Buckling has no free equations.", "E304")
    for tag, (name, scale) in enumerate(conv.load_cases[reference_name]["loads"], 1):
        conv._apply_self_weight_pattern(name, tag, tag, scale)
        conv._apply_explicit_loads(name, scale)
    ops.system("UmfPack")
    ops.numberer("RCM")
    ops.constraints("Transformation")
    ops.integrator("LoadControl", 1.0)
    ops.algorithm("Linear", "-initial")
    ops.analysis("Static")
    if ops.analyze(1) != 0:
        _fail("OpenSees Buckling first-order reference solve failed; check supports and releases.", "E301")
    if ops.systemSize() != count:
        _fail("OpenSees Buckling constraint equation count is inconsistent.", "E303")


def _back_substitution(conv, rules, ids, count):
    tags = list(ops.getNodeTags())
    independent, equations = {}, {}
    for tag in tags:
        free_components = [k for k in range(6) if (tag, k) not in rules]
        # TransformationDOF_Group stores unconstrained components first,
        # followed by retained IDs. Its list is not physical component order.
        for k, equation in zip(free_components, ids[tag][:len(free_components)]):
            independent[tag, k] = equation
            if equation >= 0:
                if equation in equations:
                    _fail("OpenSees Buckling has an ambiguous constraint equation map.", "E303")
                equations[equation] = (tag, k)
    if set(equations) != set(range(count)):
        _fail("OpenSees Buckling could not map every independent equation.", "E303")
    cache, resolving = {}, set()

    def row(key):
        if key in cache:
            return cache[key]
        if key in resolving:
            _fail("OpenSees Buckling has a cyclic multipoint constraint.", "E205")
        resolving.add(key)
        result = {}
        if key in rules:
            for master, coefficient in rules[key].items():
                for equation, weight in row(master).items():
                    result[equation] = result.get(equation, 0.) + coefficient * weight
        else:
            equation = independent.get(key, -1)
            if equation >= 0:
                result[equation] = 1.
        resolving.remove(key)
        cache[key] = result
        return result

    rr, cc, vv = [], [], []
    for i, tag in enumerate(tags):
        for k in range(6):
            for equation, weight in row((tag, k)).items():
                rr.append(i * 6 + k); cc.append(equation); vv.append(weight)
    transform = coo_matrix((vv, (rr, cc)), shape=(len(tags) * 6, count)).tocsr()
    reference = np.array([ops.nodeDisp(equations[i][0], equations[i][1] + 1) for i in range(count)])
    actual = np.asarray([ops.nodeDisp(tag) for tag in tags]).reshape(-1)
    reconstructed = transform @ reference
    if not np.all(np.isfinite(actual)) or not np.allclose(reconstructed, actual, rtol=1e-9, atol=1e-12):
        _fail("OpenSees Buckling constraint reconstruction did not match its reference state.", "E303")
    return tags, transform


def _global_matrix(conv, tag, local):
    axes = conv.operator_axes[tag]
    # Four small rotation blocks: translations/rotations at both beam ends.
    rotation = np.kron(np.eye(4), axes)
    return rotation.T @ local @ rotation


def _stiffness_pair(conv, rules, count):
    """Assemble exact local operators into sparse physical and reduced pencils.

    Beam elastic/geometric matrices reproduce the installed OpenSees element.
    Axial force comes from the live first-order reference solution; positive
    tension stabilizes, and compression destabilizes. Constraint projection uses
    its unchanged static equation map. No mass, dense global matrix, or second
    OpenSees analysis is needed.
    """
    started = time.perf_counter()
    static_ids = {tag: list(ops.nodeDOFs(tag)) for tag in ops.getNodeTags()}
    tags, transform = _back_substitution(conv, rules, static_ids, count)
    indices = {tag: np.arange(i * 6, i * 6 + 6) for i, tag in enumerate(tags)}
    size = 6 * len(tags)
    capacity = (144 * (len(conv.beam_operators) + len(conv.arm_operators) + len(conv.connection_operators))
                + 36 * len(conv.node_operators))
    index_type = np.int32 if size < np.iinfo(np.int32).max else np.int64
    rows, columns = np.empty(capacity, dtype=index_type), np.empty(capacity, dtype=index_type)
    elastic_values, stress_values = np.empty(capacity), np.empty(capacity)
    used = 0

    def add(node_tags, elastic, stress=None):
        nonlocal used
        elastic = np.asarray(elastic)
        if not np.all(np.isfinite(elastic)) or (stress is not None and not np.all(np.isfinite(stress))):
            _fail("OpenSees Buckling returned an invalid stiffness matrix.", "E303")
        mask = elastic != 0.0
        if stress is not None:
            mask |= stress != 0.0
        rr, cc = np.nonzero(mask)
        dofs = np.concatenate([indices[tag] for tag in node_tags])
        end = used + len(rr)
        rows[used:end], columns[used:end] = dofs[rr], dofs[cc]
        elastic_values[used:end] = elastic[rr, cc]
        stress_values[used:end] = 0.0 if stress is None else stress[rr, cc]
        used = end

    for tag, ni, nj, properties in conv.beam_operators:
        elastic, derivative = local_timoshenko_matrices(*properties)
        forces = np.asarray(ops.eleResponse(tag, "localForce"), dtype=float)
        if forces.shape != (12,) or not np.all(np.isfinite(forces)):
            _fail("OpenSees Buckling returned invalid reference beam forces.", "E303")
        axial = (forces[6] - forces[0]) * 0.5  # OpenSees tension-positive.
        add((ni, nj), _global_matrix(conv, tag, elastic), _global_matrix(conv, tag, -axial * derivative))
    for tag, ni, nj, properties in conv.arm_operators:
        add((ni, nj), _global_matrix(conv, tag, elastic_beam_column_matrix(*properties)))
    for ni, nj, stiffness in conv.connection_operators:
        add((ni, nj), np.block([[stiffness, -stiffness], [-stiffness, stiffness]]))
    for nid, stiffness in conv.node_operators:
        add((nid,), stiffness)

    coordinates = (rows[:used], columns[:used])
    elastic = coo_matrix((elastic_values[:used], coordinates), shape=(size, size)).tocsr()
    stress = coo_matrix((stress_values[:used], coordinates), shape=(size, size)).tocsr()
    elastic.eliminate_zeros()
    stress.eliminate_zeros()
    k0 = (transform.T @ elastic @ transform).tocsr()
    geometric = (transform.T @ stress @ transform).tocsr()
    k0.eliminate_zeros()
    geometric.eliminate_zeros()
    conv.assembly_diagnostics = {
        "assembly_seconds": time.perf_counter() - started,
        "physical_rows": size, "elastic_nnz": int(k0.nnz), "geometric_nnz": int(geometric.nnz),
        "transform_nnz": int(transform.nnz),
    }
    physical_count = sum(6 - len(_fixed(conv, tag)) for tag in tags)
    return k0, geometric, tags, transform, physical_count


def run_opensees_buckling(oc_data, output_json_path, case_name, progress_callback=None):
    """Write native-compatible factors/shapes, or raise a diagnosed solver error.

    Supports elastic frame flexural buckling with converted supports, releases,
    joint springs, linear rigid offsets and diaphragms. Reference and buckling
    systems stay sparse. The caller's model dictionary is never mutated.
    """
    callback = progress_callback or (lambda message, percentage: None)
    started = time.perf_counter()
    try:
        data, case, reference, segments, requested, tolerance = _prepare(oc_data, case_name)
        callback("Building OpenSees elastic buckling mesh...", 10)
        conv = _BucklingConverter(data, segments)
        conv.build_model(reference)
        rules = _constraints(conv)
        count = sum(1 for tag in ops.getNodeTags() for k in set(range(6)) - _fixed(conv, tag)
                    if (tag, k) not in rules)
        callback(f"OpenSees Buckling: {count} reduced DOFs, {segments} divisions per member", 20)
        _reference_solve(conv, reference, count)
        # Physical forces belong to the first-order reference load state.
        # Eigenmode amplitudes are arbitrary and never replace this live state.
        reference_results = conv.get_results_dict()
        callback("Assembling sparse elastic and geometric stiffness...", 35)
        k0, geometric, tags, transform, matrix_count = _stiffness_pair(conv, rules, count)
        callback("Solving elastic buckling load factors...", 55)
        pairs = _eigenpairs(k0, geometric, requested, tolerance, callback)
        mesh_tags = [tag for tag in tags if tag not in conv._ground_nodes]
        mesh_tag_set = set(mesh_tags)
        mesh = {"nodes": {str(tag): list(ops.nodeCoord(tag)) for tag in mesh_tags},
                "elements": conv.mesh_elements, "mode_shapes": {}}
        warnings = list(pairs.diagnostics.get("warnings", []))
        if len(pairs) < requested:
            warnings.append(f"Returned {len(pairs)} finite positive modes of {requested} requested.")
        if any(ld.get("type") == "member_dist" and not conv._is_simple_full_span_udl(ld) for ld in data["loads"]):
            warnings.append("Varying member loads use the converter's piecewise-constant approximation.")
        result = {"status": "SUCCESS", "info": {
            "type": "Buckling Analysis", "engine": "opensees", "case_name": case_name,
            "version": f"OpenSees {ops.version()}", "time_elapsed": time.perf_counter() - started,
            "dofs": count, "reduced_dofs": count, "buckling_segments": segments,
            "matrix_dofs": matrix_count,
            "sparse_assembly": conv.assembly_diagnostics, "sparse_solver": pairs.diagnostics,
            "requested_modes": requested, "returned_modes": len(pairs), "eigen_tol": tolerance,
            "eigenpair_residuals": [p[2] for p in pairs],
            "formulation": "elastic_flexural_timoshenko", "method": "sparse elastic/geometric stiffness pencil",
            "reference_loads": conv.load_cases[reference]["loads"],
            "normalization": "maximum mesh translation = 1; mode amplitudes are arbitrary",
            "buckling_force_state": "reference",
            "force_state_label": "Buckling reference loads (factor 1.0)",
            "force_semantics": ("First-order internal forces and reactions for this case's defined "
                                "load patterns and factors at reference scale 1.0. Buckling mode "
                                "amplitudes are arbitrary and do not change these forces."),
            "warnings": warnings}, "tables": {"buckling_factors": []}, "mode_shapes": {},
            "buckling_mesh": mesh}
        for field in ("opensees_forces", "reactions", "base_reaction", "restrained_nodes"):
            result[field] = reference_results[field]
        result["displacements"] = {str(tag): list(values)
                                   for tag, values in reference_results["displacements"].items()}
        # Mode selection replaces results['displacements']; retain a separate
        # original-node snapshot for force inspection and reference-state views.
        result["buckling_reference_displacements"] = {
            tag: list(values) for tag, values in result["displacements"].items()}
        for i, (factor, vector, residual) in enumerate(pairs, 1):
            full = (transform @ vector).reshape(len(tags), 6)
            maximum = float(np.max(np.abs(full[:, :3]))) or float(np.max(np.abs(full)))
            full /= maximum
            # A deterministic sign helps exports; repeated eigenmode bases may still vary.
            pivot = np.unravel_index(np.argmax(np.abs(full[:, :3])), full[:, :3].shape)
            if full[pivot] < 0:
                full *= -1
            key = f"Mode {i}"
            all_shapes = {str(tag): full[j].tolist() for j, tag in enumerate(tags) if tag in mesh_tag_set}
            result["mode_shapes"][key] = {str(tag): all_shapes[str(tag)] for tag in conv.nodes}
            mesh["mode_shapes"][key] = all_shapes
            result["tables"]["buckling_factors"].append({"mode": i, "lambda": factor})
            callback(f"Mode {i}: buckling load factor = {factor:.8g}", 75)
        for warning in warnings:
            callback(warning, 85)
        callback("Writing OpenSees buckling results...", 95)
        try:
            # Stream encoding instead of retaining a second complete result string.
            result["info"]["time_elapsed"] = time.perf_counter() - started
            with Path(output_json_path).open("w", encoding="utf-8") as stream:
                json.dump(result, stream, indent=2, allow_nan=False)
        except (OSError, ValueError) as error:
            _fail(str(error), "E401")
        callback("A N A L Y S I S   C O M P L E T E (OpenSees Buckling)", 100)
        return True
    except SolverException:
        raise
    except Exception as error:
        _fail(f"OpenSees Buckling: {type(error).__name__}: {error}", "E303")
    finally:
        ops.wipe()
