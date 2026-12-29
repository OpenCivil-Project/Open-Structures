"""
opencivil_to_opensees.py

Converts an OpenCivil model (.mf / JSON) into an OpenSees (openseespy) model and runs
Linear Static and Modal analysis so the result matches the native solver.

Verified against the native solver (core/solver/linear_static + modal) on synthetic 3D models:
    displacements / reactions      ~1e-13 relative (releases with rigid offsets ~1e-8)
    modal periods / participation  ~1e-7 (ARPACK tolerance), mode shapes MAC = 1.0

Converted (same conventions as the native solver):
    - section modifiers (A, J, I2, I3, As2, As3, Mass, Weight), theta_p, beta, local axes from the
      offset-adjusted end points; EA/GJ use L_total, bending/shear use L_clear (A, J scaled by
      L_clear/L_total on the OpenSees element)
    - joint offsets + rigid end zones (end_off * rz_factor) as explicit rigid links.
      NOTE: geomTransf -jntOffset is NOT used -- in OpenSees 3.8 an offset along the member axis
      only changes the length and transfers no moment arm.
    - member releases (zeroLength / equalDOF at the offset point, tiny rotational regularisation)
    - joint springs (6x6): translation block and rotation block, coupled terms inside a block exact;
      translation-rotation coupling is dropped with a warning
    - ground displacements on restrained DOFs, active (available) DOFs
    - rigid diaphragms: master = lowest node id, axis X/Y/Z, no extra node
    - loads: self weight (A_gross*rho*weight_mod*sw_mult*case scale), nodal, uniform member loads
      (Global/Local, projected), member point forces and moments (rigid-zone rules as native)
    - rigid-zone portions of uniform loads as statically equivalent nodal loads
    - Modal: opensees_modal_backend() is called by modal_engine.run_modal_analysis when
      info.analysis_engine == "opensees"; mass, normalisation and result tables are shared.

Known limits: trapezoidal member loads are piecewise-constant approximations and do not include their
rigid-zone portion; auto-lateral/seismic diaphragm patterns, links, cables, tendons and area elements
are not converted (reported in `unsupported`); member loads use the stiffness local axes, so with
NON-parallel joint offsets they differ from native by ~1e-6.
"""

import json
import math
from core.opensees_port.os_integration import MechanismError, canonical, emit as emit_fiber, signed_hinge_option
from core.opensees_port.os_bond import assigned_ends, connection_settings
from core.opensees_port.os_equilibrium import StaticBalance
from core.frame_axes import parse_frame_load_direction
from core.nonprismatic import (
    compute_nonprismatic_flexibility_and_stiffness,
    compute_nonprismatic_lumped_mass,
    get_cardinal_offset_from_bbox,
    get_nonprismatic_station_properties,
    resolve_flexible_span_segments,
    resolve_segments,
    validate_nonprismatic_segments,
)
import time
import numpy as np
import openseespy.opensees as ops

G_ACCEL = 9.80665                                                                 

def load_oc_model(filepath):
    with open(filepath, 'r') as f:
        return json.load(f)

def element_local_axes(ni_xyz, nj_xyz, beta_deg):
    """Returns (local_1, local_2, local_3) unit vectors, in the OpenCivil
    convention -- this is an exact port of get_rotation_matrix() from
    element_library.py (confirmed against source, NOT guessed):

        vx = normalize(p2 - p1)
        temp_v = global +X if member is ~vertical, else global +Z
        vy = normalize(cross(temp_v, vx))
        vz = cross(vx, vy)
        beta rotates (vy, vz) together about vx:
            vy_final =  vy*cos(beta) + vz*sin(beta)
            vz_final = -vy*sin(beta) + vz*cos(beta)

    NOTE: this is NOT the standard "default local-2 points up"
    convention I originally assumed -- it's a cross-product formula that
    gives the *opposite* orientation for non-vertical members (local-2
    ends up roughly horizontal, local-3 roughly vertical, for a
    horizontal member -- verified by hand-tracing the formula, not
    guessed). This was the single highest-risk assumption in this file
    and it was wrong; this port replaces it with source-verified logic.
    """
    vx = np.array(nj_xyz) - np.array(ni_xyz)
    vx = vx / np.linalg.norm(vx)

    if abs(vx[2]) > 0.999:
        temp_v = np.array([1.0, 0.0, 0.0])
    else:
        temp_v = np.array([0.0, 0.0, 1.0])

    vy = np.cross(temp_v, vx)
    vy = vy / np.linalg.norm(vy)
    vz = np.cross(vx, vy)

    beta_rad = np.radians(beta_deg)
    c, s = np.cos(beta_rad), np.sin(beta_rad)
    vy_final = vy * c + vz * s
    vz_final = -vy * s + vz * c

    return vx, vy_final, vz_final

def load_factor_step_count(targets, steps_per_unit):
    """Number of LoadControl increments for a list of absolute load-factor targets (mirrors the loop in
    run_nonlinear_static_chain). Kept at module level so it can be tested without a model."""
    cur, n = 0.0, 0
    for t in targets:
        d = abs(t - cur)
        if d > 1e-15:
            n += max(1, int(np.ceil(d * steps_per_unit - 1e-9)))
        cur = t
    return n

class OpenCivilToOpenSees:
    def __init__(self, oc_data, consistent_mass=None, elem_mass_per_len=None):
        self.d = oc_data
        self.materials = {m['name']: m for m in self.d['materials']}
        self.sections = {s['name']: s for s in self.d['sections']}
        self.nodes = {n['id']: n for n in self.d['nodes']}
        self.elements = {e['id']: e for e in self.d['elements']}
        self.load_patterns = {lp['name']: lp for lp in self.d['load_patterns']}
        self.load_cases = {lc['name']: lc for lc in self.d['load_cases']}

        self._consistent_mass_override = consistent_mass
        self._elem_dist_mass_override = elem_mass_per_len
        self._use_consistent_mass = False
        self._elem_dist_mass_per_len = {}

        self._transf_tag_counter = 1
        self._next_free_node_tag = (max(self.nodes) + 1) if self.nodes else 1
        _max_el_id = max(self.elements) if self.elements else 0
        _max_ae_id = max((int(ae['id']) for ae in self.d.get('area_elements', []) if 'id' in ae), default=0)
        self._next_free_ele_tag = max(_max_el_id, _max_ae_id) + 1
        self.shells = []
        self.shells_by_id = {}
        self.shell_ele_tags = {}
        self.shell_sec_tags = {}
        self.diaphragm_master_nodes = {}                               
        self.element_mass_kg = {}                                                             
        self.element_local_axes = {}                                                                 
        self.segment_axes = {}
        self.split_info = {}                                                              

        self.unsupported = []                                                         
        self.elem_geom = {}                                                                             
        self.element_weight_per_len = {}                                                           
        self.spring_nodes_static = []                                                                     
        self._viscous_ele_tags = set()
        self.link_ele_records = {}
        self.imposed = {}                                                                                    
        self.case_name = None
        self._ground_nodes = set()
        self._diaph_slave_ids = set()
        self._arm_scale = None
        self.rigid_arm_elements = []
        self.rigid_slaves = {}                                                   
        self.eq_slaves = {}                                                                 
        self.diaphragm_slave_map = {}
        self.diaphragm_constrained_dofs = {}
        self.active_dofs = list((self.d.get('info') or {}).get('active_dofs') or [True] * 6)
        self.diaphragm_groups = {}
        self.diaphragm_master = {}                                                     
        self._transf_kind = 'Linear'
        self._nl_builder = None
        self.nl_elements = []
        self._primary_alg = 'Newton'
        self._np_prismatic_props = {}
        self._np_mats_map = {}
        self._np_sub_weights = {}
        self._np_lumped_mass = {}
        from core.joint_axes import is_joint_rotated, joint_rotation_matrix, joint_transform_6x6
        self._node_R_joint = {}
        self._node_T_joint = {}
        for _nid, _n in self.nodes.items():
            _ang = _n.get('local_axes_angles')
            if is_joint_rotated(_ang):
                self._node_R_joint[_nid] = joint_rotation_matrix(_ang)
                self._node_T_joint[_nid] = joint_transform_6x6(_ang)
        self._has_rotated_nodes = bool(self._node_R_joint)
        self._rotated_support_ground = {}
        self._rotated_support_K = {}
        self._rotated_imposed = {}

    def _node_active_local_dofs(self, nid):
        T_j = self._node_T_joint.get(nid)
        if T_j is None:
            return list(self.active_dofs)
        return [
            any(abs(T_j[i, g]) > 1e-9 and self.active_dofs[g] for g in range(6))
            for i in range(6)
        ]

    def _rotated_support_stiffness(self):
        """Well-scaled translational/rotational penalty stiffness for inclined supports."""
        kt_max = 0.0
        kr_max = 0.0
        for eid in self.elements:
            try:
                g = self._element_geometry(eid)
                sp = g['props']
                L = max(float(g['L_clear']), 1e-3)
                kt_max = max(kt_max, sp['E'] * sp['A'] / L, 12.0 * sp['E'] * max(sp['I22'], sp['I33']) / (L ** 3))
                kr_max = max(kr_max, sp['G'] * sp['J'] / L, 4.0 * sp['E'] * max(sp['I22'], sp['I33']) / L)
            except Exception:
                pass
        sec_raw = {s.get('name'): s for s in self.d.get('area_sections', []) if isinstance(s, dict)}
        for ae in self.d.get('area_elements', []):
            s = sec_raw.get(ae.get('sec_name'))
            m = self.materials.get(s.get('material')) if s else None
            if s and m:
                E = float(m.get('E', 0.0) or 0.0)
                t = max(float(s.get('membrane_thickness', 0.0) or 0.0), float(s.get('bending_thickness', 0.0) or 0.0))
                kt_max = max(kt_max, E * t)
                kr_max = max(kr_max, E * (t ** 3))
        big_t = max(kt_max * 1e7, 1e14)
        big_r = max(kr_max * 1e7, 1e14)
        return float(big_t), float(big_r)

    def _prepare_nonprismatic_sections(self):
        """Two-pass section prep mirroring DataManager._parse_properties for nonprismatic frames."""
        try:
            from error_definitions import SolverException
        except ImportError:
            from core.solver.linear_static.error_definitions import SolverException

        mats_map = {}
        for mname, m in self.materials.items():
            E = m['E']
            G = m['G'] if m.get('G') else E / (2.0 * (1.0 + m['nu']))
            mats_map[mname] = {'E': E, 'G': G, 'rho': m['rho']}

        prismatic_props = {}
        pending_np = []
        for sname, sec in self.sections.items():
            if sec.get('type') == 'nonprismatic':
                pending_np.append((sname, sec))
                continue
            mat = self.materials[sec['mat_name']]
            prismatic_props[sname] = self._section_props(sec, mat)
            prismatic_props[sname]['mat_name'] = sec['mat_name']

        for sname, sec in pending_np:
            segs = sec.get('segments') or []
            try:
                validate_nonprismatic_segments(segs, prismatic_props, self_name=sname)
            except ValueError as exc:
                raise SolverException("E210", f"Section '{sname}': {exc}")
            for seg in segs:
                for ref_name in (seg.get('start_section'), seg.get('end_section')):
                    ref_p = prismatic_props.get(ref_name)
                    if ref_p and abs(ref_p.get('theta_p', 0.0)) > 1e-12:
                        raise SolverException(
                            "E209",
                            f"Nonprismatic section '{sname}' references '{ref_name}' with rotated principal axes (theta_p != 0), which is not supported.",
                        )

        self._np_prismatic_props = prismatic_props
        self._np_mats_map = mats_map

    def build_model(self, case_name=None):
        """Build geometry and constraints for the requested case and its prerequisite loads."""
        lc_req = self.load_cases.get(case_name) if case_name is not None else None
        ctype_req = lc_req.get("type") if lc_req else None
        has_np_el = False
        for eid, el in self.elements.items():
            sec = self.sections.get(el.get("sec_name"))
            if sec and sec.get("type") == "nonprismatic":
                has_np_el = True
                if (
                    self._nl_builder is not None
                    or self._transf_kind != "Linear"
                    or (ctype_req is not None and ctype_req not in ("Linear Static", "Modal"))
                ):
                    try:
                        from error_definitions import SolverException
                    except ImportError:
                        from core.solver.linear_static.error_definitions import SolverException
                    raise SolverException(
                        "E209",
                        f"Element {eid} uses nonprismatic section '{el.get('sec_name')}': "
                        f"OpenSees supports nonprismatic frames only in elastic Linear Static and Modal analyses "
                        f"(got case type '{ctype_req or 'Nonlinear'}', transf '{self._transf_kind}').",
                    )
        if has_np_el:
            self._prepare_nonprismatic_sections()
        if case_name is not None:
            from core.opensees_port.os_case_scope import case_patterns
            self.case_name = case_name
            self.chain_patterns = case_patterns(self.load_cases, case_name)
        if self._nl_builder is not None and self._nl_builder.fiber_mesh_mode == "uniaxial":
            from core.opensees_port.os_fiber_mesh import normalize_active_dofs
            self.active_dofs = list(normalize_active_dofs((self.d.get("info") or {}).get("active_dofs")))
        ops.wipe()
        ops.model('basic', '-ndm', 3, '-ndf', 6)
        self._collect_imposed()
        self._build_nodes()
        self._build_diaphragms()
        self._prepare_consistent_element_mass()
        self._build_elements()
        self._build_shells()
        self._build_links()
        self._check_unsupported_data()

    def _find_mass_source_def(self, mass_source_name):
        req = (mass_source_name or "Default").strip() or "Default"
        sources = self.d.get('mass_sources', [])
        if isinstance(sources, list):
            for ms in sources:
                if ms.get('name') == req:
                    return ms
            if req in ('Default', 'MSSSRC1') and sources:
                return sources[0]
        elif isinstance(sources, dict):
            if req in sources:
                return sources[req]
            if req in ('Default', 'MSSSRC1') and sources:
                return next(iter(sources.values()))
        return None

    def _prepare_consistent_element_mass(self):
        """Resolve whether frame elements carry distributed consistent mass (-mass/-cMass)
        and populate self._elem_dist_mass_per_len[eid] (kg/m) before _build_elements()."""
        self._use_consistent_mass = False
        self._elem_dist_mass_per_len = {}
        if self._nl_builder is not None:
            return

        lc = self.load_cases.get(self.case_name) if self.case_name else None
        ms_def = None
        if lc and lc.get('type') in ('Modal', 'Time History'):
            ms_def = self._find_mass_source_def(lc.get('mass_source', 'Default'))

        if self._consistent_mass_override is not None:
            self._use_consistent_mass = bool(self._consistent_mass_override)
        elif ms_def is not None:
            self._use_consistent_mass = bool(ms_def.get('consistent_mass', False))

        if not self._use_consistent_mass:
            return

        if self._elem_dist_mass_override is not None:
            self._elem_dist_mass_per_len = {
                int(k): float(v) for k, v in self._elem_dist_mass_override.items()
            }
            return

        if ms_def is None:
            ms_def = {'include_self_mass': True, 'include_patterns': False, 'include_nodal_mass': True}

        active_patterns = {}
        if ms_def.get('include_patterns', False):
            for item in ms_def.get('load_patterns', []):
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    active_patterns[item[0]] = float(item[1])
                elif isinstance(item, dict) and 'name' in item:
                    active_patterns[item['name']] = float(item.get('scale', 1.0))

        for eid in self.elements:
            g = self._element_geometry(eid)
            if g.get('is_nonprismatic'):
                continue
            sp = g['props']
            m_len = 0.0
            if ms_def.get('include_self_mass', True):
                m_len += sp['A_gross'] * sp['rho'] / G_ACCEL * sp['mass_mod']
            for pat_name, mult in active_patterns.items():
                lp = self.load_patterns.get(pat_name)
                if not lp:
                    continue
                sw_mult = float(lp.get('sw_mult', 0.0))
                if sw_mult != 0.0:
                    m_len += sp['A_gross'] * sp['rho'] / G_ACCEL * sp['weight_mod'] * sw_mult * mult
            if m_len > 0.0:
                self._elem_dist_mass_per_len[eid] = m_len

        if active_patterns:
            for load in self.d.get('loads', []):
                if load.get('type') != 'member_dist' or load.get('_is_sw', False):
                    continue
                if str(load.get('load_type', 'Force')) == 'Moment':
                    continue
                pat = load.get('pattern')
                if pat not in active_patterns:
                    continue
                eid = load.get('element_id')
                if eid not in self.elements:
                    continue
                g = self._element_geometry(eid)
                if g.get('is_nonprismatic'):
                    continue
                mult = active_patterns[pat]
                L_total = g['L_total']
                el = self.elements[eid]
                ni, nj = self.nodes[el['n1_id']], self.nodes[el['n2_id']]
                p1 = np.array([ni['x'], ni['y'], ni['z']], dtype=float)
                p2 = np.array([nj['x'], nj['y'], nj['z']], dtype=float)
                R_3x3 = np.array(element_local_axes(p1, p2, el.get('beta', 0.0)))
                coord_sys = str(load.get('coord', 'Global')).upper()
                proj_factor = 1.0
                if load.get('projected', False) and coord_sys == 'GLOBAL' and L_total > 1e-9:
                    proj_factor = float(np.hypot(p2[0] - p1[0], p2[1] - p1[1])) / L_total

                mags = np.array(load.get('magnitudes', [0, 0, 0, 0]), dtype=float) * mult
                dm_len = 0.0
                if any(abs(m) > 1e-9 for m in mags):
                    dists = np.array(load.get('distances', [0, 0.25, 0.75, 1.0]), dtype=float)
                    if load.get('is_relative', True):
                        dists = dists * L_total
                    tol = 1e-9 * max(L_total, 1.0)
                    if len(dists) == len(mags) and len(dists) >= 2 and dists[0] <= tol and dists[-1] >= L_total - tol:
                        dir_str = str(load.get('load_direction', 'Gravity')).upper()
                        idx_dir, sign_dir, is_loc = parse_frame_load_direction(dir_str, coord_sys, gravity_sign=1.0)
                        gz = []
                        for m in mags:
                            vec = np.zeros(3)
                            if idx_dir is not None:
                                vec[idx_dir] = sign_dir * m
                            vec_g = (R_3x3.T @ vec) if is_loc else vec
                            gz.append(vec_g[2] * proj_factor)
                        gz = np.array(gz)
                        if np.allclose(gz, gz[0], rtol=1e-7, atol=1e-9):
                            dm_len = -float(gz[0]) / G_ACCEL
                else:
                    w_def = np.array([load.get('wx', 0.0), load.get('wy', 0.0), load.get('wz', 0.0)], dtype=float) * mult
                    w_glob = (w_def if coord_sys == 'GLOBAL' else R_3x3.T @ w_def) * proj_factor
                    dm_len = -float(w_glob[2]) / G_ACCEL

                if abs(dm_len) > 1e-12:
                    self._elem_dist_mass_per_len[eid] = self._elem_dist_mass_per_len.get(eid, 0.0) + dm_len

        self._elem_dist_mass_per_len = {
            eid: val for eid, val in self._elem_dist_mass_per_len.items() if val > 1e-12
        }

    def _collect_imposed(self):
        self.imposed = {}
        self._rotated_imposed = {}
        lc = self.load_cases.get(self.case_name) if self.case_name else None
        if self._nl_builder is not None:
            # Remove fixed SPs only for DOFs actually driven in this chain.
            for load in self.d.get("loads",[]):
                if load.get("type")!="ground_displacement" or load.get("pattern") not in getattr(self,"chain_patterns",set()): continue
                nid=load["node_id"]
                T_j = self._node_T_joint.get(nid)
                if T_j is not None:
                    vals = np.array([load.get(k, 0.0) for k in ("ux","uy","uz","rx","ry","rz")], dtype=float)
                    coord = str(load.get("coord", load.get("coord_system", "GLOBAL")) or "GLOBAL").strip().upper()
                    vals_loc = vals if coord == "LOCAL" else (T_j @ vals)
                    r = self.nodes[nid].get("restraints", [False] * 6)
                    act_loc = self._node_active_local_dofs(nid)
                    for i, v in enumerate(vals_loc):
                        if abs(v) > 1e-12 and not (r[i] or not act_loc[i]):
                            raise MechanismError("unsupported_equilibrium", f"imposed displacement on free local DOF {nid}:{i+1}")
                    self._rotated_imposed[nid] = np.zeros(6, dtype=float)
                    continue
                for i,key in enumerate(("ux","uy","uz","rx","ry","rz")):
                    if load.get(key,0):
                        if not (self.nodes[nid]["restraints"][i] or not self.active_dofs[i]):
                            raise MechanismError("unsupported_equilibrium",f"imposed displacement on free DOF {nid}:{i+1}")
                        self.imposed[(nid,i+1)]=0.
            return
        if not lc or lc.get('type') not in ('Linear Static',):
            return
        scales = {}
        for pat, sc in lc.get('loads', []):
            scales[pat] = scales.get(pat, 0.0) + sc
        for ld in self.d.get('loads', []):
            if ld.get('type') != 'ground_displacement':
                continue
            pat = ld.get('pattern') or ld.get('pattern_name')
            if pat not in scales:
                continue
            nid = ld['node_id']
            if nid not in self.nodes:
                continue
            vals = [ld.get('ux', 0.0), ld.get('uy', 0.0), ld.get('uz', 0.0),
                    ld.get('rx', 0.0), ld.get('ry', 0.0), ld.get('rz', 0.0)]
            r = self.nodes[nid].get('restraints', [False] * 6)
            T_j = self._node_T_joint.get(nid)
            if T_j is not None:
                coord = str(ld.get('coord', ld.get('coord_system', 'GLOBAL')) or 'GLOBAL').strip().upper()
                vals_arr = np.asarray(vals, dtype=float)
                vals_loc = vals_arr if coord == 'LOCAL' else (T_j @ vals_arr)
                act_loc = self._node_active_local_dofs(nid)
                applied_loc = np.zeros(6, dtype=float)
                for i, v in enumerate(vals_loc):
                    if abs(v) <= 1e-12:
                        continue
                    if r[i] or not act_loc[i]:
                        applied_loc[i] = v * scales[pat]
                    else:
                        self.unsupported.append(
                            f"ground displacement on node {nid} local dof {i+1} ignored (FREE dof, same as native)")
                if np.any(np.abs(applied_loc) > 1e-12):
                    u_g = T_j.T @ applied_loc
                    prev = self._rotated_imposed.get(nid)
                    self._rotated_imposed[nid] = (prev + u_g) if prev is not None else u_g
                continue
            for i, v in enumerate(vals):
                if abs(v) <= 1e-12:
                    continue
                if r[i] or not self.active_dofs[i]:
                    key = (nid, i + 1)
                    self.imposed[key] = self.imposed.get(key, 0.0) + v * scales[pat]
                else:
                    self.unsupported.append(
                        f"ground displacement on node {nid} dof {i+1} ignored (FREE dof, same as native)")

    def _build_nodes(self):
        big_t, big_r = self._rotated_support_stiffness() if self._has_rotated_nodes else (1e14, 1e14)
        for nid, n in self.nodes.items():
            ops.node(nid, n['x'], n['y'], n['z'])
            r = n.get('restraints', [False] * 6)
            R_j = self._node_R_joint.get(nid)
            if R_j is None:
                fix = []
                for i in range(6):
                    fixed = bool(r[i]) or not self.active_dofs[i]
                    if fixed and (nid, i + 1) in self.imposed and self._nl_builder is None:
                        fixed = False
                    fix.append(1 if fixed else 0)
                if any(fix):
                    ops.fix(nid, *fix)
            else:
                T_j = self._node_T_joint[nid]
                act_loc = self._node_active_local_dofs(nid)
                # Fix globally inactive 2D DOFs directly on nid only when decoupled from active local DOFs.
                nid_fix = [0] * 6
                if not all(self.active_dofs):
                    for g_dof in range(6):
                        if not self.active_dofs[g_dof]:
                            coupled = any(abs(T_j[i, g_dof]) > 1e-9 and act_loc[i] for i in range(6))
                            if not coupled:
                                nid_fix[g_dof] = 1
                if any(nid_fix):
                    ops.fix(nid, *nid_fix)
                if any(r):
                    g = self._next_free_node_tag
                    self._next_free_node_tag += 1
                    ops.node(g, n['x'], n['y'], n['z'])
                    u_g = self._rotated_imposed.get(nid)
                    g_fix = [1] * 6
                    if u_g is not None and self._nl_builder is None:
                        for d_i in range(6):
                            if abs(u_g[d_i]) > 1e-12:
                                g_fix[d_i] = 0
                                self.imposed[(g, d_i + 1)] = float(u_g[d_i])
                    if any(g_fix):
                        ops.fix(g, *g_fix)
                    self._ground_nodes.add(g)
                    self._rotated_support_ground[nid] = g
                    mats, dirs = [], []
                    k_diag = np.zeros(6, dtype=float)
                    for i in range(6):
                        if r[i]:
                            stiff = big_t if i < 3 else big_r
                            mt = self._next_mat_tag()
                            ops.uniaxialMaterial('Elastic', mt, stiff)
                            mats.append(mt)
                            dirs.append(i + 1)
                            k_diag[i] = stiff
                    etag = self._next_free_ele_tag
                    self._next_free_ele_tag += 1
                    ops.element(
                        'zeroLength', etag, g, nid,
                        '-mat', *mats, '-dir', *dirs,
                        '-orient', *R_j[0].tolist(), *R_j[1].tolist(),
                    )
                    self._rotated_support_K[nid] = T_j.T @ np.diag(k_diag) @ T_j
            if n.get('spring_matrix') is not None or n.get('spring_damping_matrix') is not None:
                self._build_node_spring(nid, n)

    def _build_node_spring(self, nid, n):
        """Joint spring (global 6x6 stiffness & optional viscous damping, SI) -> zeroLength elements
        to a fixed ground node. Translation and rotation 3x3 blocks are each diagonalized via eigh,
        so coupled off-diagonal terms inside each block are exact."""
        from core.opensees_port.os_integration import joint_spring_stiffness
        K = joint_spring_stiffness(n["spring_matrix"]) if n.get("spring_matrix") is not None else None
        C_raw = n.get("spring_damping_matrix")
        C = None
        if C_raw is not None:
            C_arr = np.asarray(C_raw, dtype=float)
            if C_arr.shape == (6, 6) and np.all(np.isfinite(C_arr)):
                C_sym = 0.5 * (C_arr + C_arr.T)
                if float(np.max(np.abs(C_sym))) > 0.0:
                    C = C_sym
        if K is None and C is None:
            return
        T_j = self._node_T_joint.get(nid)
        if T_j is not None and str(n.get('spring_coord_system', 'LOCAL') or 'LOCAL').strip().upper() == 'LOCAL':
            if K is not None:
                K = T_j.T @ K @ T_j
            if C is not None:
                C = T_j.T @ C @ T_j
        g = self._next_free_node_tag
        self._next_free_node_tag += 1
        ops.node(g, n['x'], n['y'], n['z'])
        ops.fix(g, 1, 1, 1, 1, 1, 1)
        self._ground_nodes.add(g)

        if K is not None:
            kmax = float(np.max(np.abs(K)))
            if float(np.max(np.abs(K[:3, 3:]))) > 1e-9 * kmax:
                self.unsupported.append(
                    f"node {nid}: spring has translation-rotation coupling terms; they are dropped "
                    f"(only the translation block and the rotation block are converted)")
            for blk, dirs in ((K[:3, :3], (1, 2, 3)), (K[3:, 3:], (4, 5, 6))):
                w, V = np.linalg.eigh(blk)
                if np.max(np.abs(w)) <= 1e-9 * kmax:
                    continue
                if np.linalg.det(V) < 0:
                    V[:, 2] = -V[:, 2]
                mats, dd = [], []
                for k in range(3):
                    if abs(w[k]) <= 1e-9 * kmax:
                        continue
                    mt = self._next_mat_tag()
                    ops.uniaxialMaterial('Elastic', mt, float(w[k]))
                    mats.append(mt)
                    dd.append(dirs[k])
                if not mats:
                    continue
                etag = self._next_free_ele_tag
                self._next_free_ele_tag += 1
                ops.element('zeroLength', etag, g, nid, '-mat', *mats, '-dir', *dd,
                            '-orient', *V[:, 0].tolist(), *V[:, 1].tolist())
            self.spring_nodes_static.append({'id': nid, 'K': K})

        if C is not None:
            cmax = float(np.max(np.abs(C)))
            if float(np.max(np.abs(C[:3, 3:]))) > 1e-9 * cmax:
                self.unsupported.append(
                    f"node {nid}: spring damping has translation-rotation coupling terms; they are dropped")
            for blk, dirs in ((C[:3, :3], (1, 2, 3)), (C[3:, 3:], (4, 5, 6))):
                w, V = np.linalg.eigh(blk)
                if np.max(np.abs(w)) <= 1e-12 * cmax:
                    continue
                if np.linalg.det(V) < 0:
                    V[:, 2] = -V[:, 2]
                mats, dd = [], []
                for k in range(3):
                    if w[k] <= 1e-12 * cmax:
                        continue
                    mt = self._next_mat_tag()
                    ops.uniaxialMaterial('Viscous', mt, float(w[k]), 1.0)
                    mats.append(mt)
                    dd.append(dirs[k])
                if not mats:
                    continue
                etag = self._next_free_ele_tag
                self._next_free_ele_tag += 1
                ops.element('zeroLength', etag, g, nid, '-mat', *mats, '-dir', *dd,
                            '-orient', *V[:, 0].tolist(), *V[:, 1].tolist())
                self._viscous_ele_tags.add(etag)

    def _build_links(self):
        """Convert 1-joint and 2-joint Link elements (stiffness, fixities, viscous damping)."""
        links = self.d.get("links") or []
        if not links:
            return
        from core.solver.linear_static.element_library import get_rotation_matrix

        props = {p["name"]: p for p in (self.d.get("link_properties") or [])}
        penalty = 1e14

        for link in links:
            lid = link.get("id")
            pname = link.get("prop_name")
            prop = props.get(pname)
            if prop is None:
                self.unsupported.append(f"link {lid}: unknown link property '{pname}'")
                continue
            nodes = link.get("nodes") or []
            if len(nodes) not in (1, 2):
                self.unsupported.append(f"link {lid}: expected 1 or 2 joints, got {len(nodes)}")
                continue

            K = np.asarray(prop.get("stiffness", np.zeros((6, 6))), dtype=float).copy()
            C = np.asarray(prop.get("damping", np.zeros((6, 6))), dtype=float).copy()
            is_fixed = list(prop.get("is_fixed", [False] * 6))
            for d in range(6):
                if is_fixed[d]:
                    K[d, d] = penalty
                    C[d, d] = 0.0
            K = 0.5 * (K + K.T)
            C = 0.5 * (C + C.T)
            beta_deg = float(link.get("beta", 0.0))

            has_k = bool(np.any(np.abs(K) > 0.0))
            has_c = bool(np.any(np.abs(C) > 0.0))
            if not has_k and not has_c:
                continue

            if len(nodes) == 1:
                nid = nodes[0]
                n = self.nodes[nid]
                g = self._next_free_node_tag
                self._next_free_node_tag += 1
                ops.node(g, n["x"], n["y"], n["z"])
                ops.fix(g, 1, 1, 1, 1, 1, 1)
                self._ground_nodes.add(g)
                ni, nj = g, nid
                L = 0.0
                beta_rad = math.radians(beta_deg)
                R0 = np.array([
                    [1.0, 0.0, 0.0],
                    [0.0, math.cos(beta_rad), math.sin(beta_rad)],
                    [0.0, -math.sin(beta_rad), math.cos(beta_rad)],
                ])
                if has_k:
                    T6 = np.zeros((6, 6))
                    T6[:3, :3] = R0
                    T6[3:, 3:] = R0
                    self.spring_nodes_static.append({"id": nid, "K": T6.T @ K @ T6})
            else:
                ni, nj = nodes[0], nodes[1]
                p1 = np.array([self.nodes[ni]["x"], self.nodes[ni]["y"], self.nodes[ni]["z"]], dtype=float)
                p2 = np.array([self.nodes[nj]["x"], self.nodes[nj]["y"], self.nodes[nj]["z"]], dtype=float)
                L = float(np.linalg.norm(p2 - p1))
                if L <= 1e-10:
                    beta_rad = math.radians(beta_deg)
                    R0 = np.array([
                        [1.0, 0.0, 0.0],
                        [0.0, math.cos(beta_rad), math.sin(beta_rad)],
                        [0.0, -math.sin(beta_rad), math.cos(beta_rad)],
                    ])
                else:
                    R0 = get_rotation_matrix(p1, p2, beta_deg)

            rec_tags = []
            if L <= 1e-10:
                T6 = np.zeros((6, 6))
                T6[:3, :3] = R0
                T6[3:, 3:] = R0
                if has_k:
                    Kg = T6.T @ K @ T6
                    kmax = float(np.max(np.abs(Kg)))
                    if float(np.max(np.abs(Kg[:3, 3:]))) > 1e-9 * kmax:
                        self.unsupported.append(
                            f"link {lid}: translation-rotation stiffness coupling is not supported in OpenSees")
                    for blk, dirs in ((Kg[:3, :3], (1, 2, 3)), (Kg[3:, 3:], (4, 5, 6))):
                        w, V = np.linalg.eigh(blk)
                        if np.max(np.abs(w)) <= 1e-9 * kmax:
                            continue
                        if np.linalg.det(V) < 0:
                            V[:, 2] = -V[:, 2]
                        mats, dd = [], []
                        for k in range(3):
                            if abs(w[k]) <= 1e-9 * kmax:
                                continue
                            mt = self._next_mat_tag()
                            ops.uniaxialMaterial("Elastic", mt, float(w[k]))
                            mats.append(mt)
                            dd.append(dirs[k])
                        if mats:
                            etag = self._next_free_ele_tag
                            self._next_free_ele_tag += 1
                            ops.element("zeroLength", etag, ni, nj, "-mat", *mats, "-dir", *dd,
                                        "-orient", *V[:, 0].tolist(), *V[:, 1].tolist())
                            rec_tags.append(etag)
                if has_c:
                    Cg = T6.T @ C @ T6
                    cmax = float(np.max(np.abs(Cg)))
                    if float(np.max(np.abs(Cg[:3, 3:]))) > 1e-9 * cmax:
                        self.unsupported.append(
                            f"link {lid}: translation-rotation damping coupling is not supported in OpenSees")
                    for blk, dirs in ((Cg[:3, :3], (1, 2, 3)), (Cg[3:, 3:], (4, 5, 6))):
                        w, V = np.linalg.eigh(blk)
                        if np.max(np.abs(w)) <= 1e-12 * cmax:
                            continue
                        if np.linalg.det(V) < 0:
                            V[:, 2] = -V[:, 2]
                        mats, dd = [], []
                        for k in range(3):
                            if w[k] <= 1e-12 * cmax:
                                continue
                            mt = self._next_mat_tag()
                            ops.uniaxialMaterial("Viscous", mt, float(w[k]), 1.0)
                            mats.append(mt)
                            dd.append(dirs[k])
                        if mats:
                            etag = self._next_free_ele_tag
                            self._next_free_ele_tag += 1
                            ops.element("zeroLength", etag, ni, nj, "-mat", *mats, "-dir", *dd,
                                        "-orient", *V[:, 0].tolist(), *V[:, 1].tolist())
                            self._viscous_ele_tags.add(etag)
                            rec_tags.append(etag)
            else:
                # Finite-length 2-joint link via twoNodeLink with shearDist=(0,0) matching native T_ecc.
                kmax = float(np.max(np.abs(K))) if has_k else 0.0
                cmax = float(np.max(np.abs(C))) if has_c else 0.0
                if has_k and float(np.max(np.abs(K - np.diag(np.diag(K))))) > 1e-9 * kmax:
                    self.unsupported.append(
                        f"link {lid}: finite-length 2-joint link requires uncoupled diagonal stiffness in OpenSees")
                if has_c and float(np.max(np.abs(C - np.diag(np.diag(C))))) > 1e-9 * cmax:
                    self.unsupported.append(
                        f"link {lid}: finite-length 2-joint link requires uncoupled diagonal damping in OpenSees")
                orient = [*R0[0].tolist(), *R0[1].tolist()]
                if has_k:
                    k_mats, k_dirs = [], []
                    for d in range(6):
                        val = float(K[d, d])
                        if abs(val) > 1e-9 * kmax:
                            mt = self._next_mat_tag()
                            ops.uniaxialMaterial("Elastic", mt, val)
                            k_mats.append(mt)
                            k_dirs.append(d + 1)
                    if k_mats:
                        etag = self._next_free_ele_tag
                        self._next_free_ele_tag += 1
                        ops.element("twoNodeLink", etag, ni, nj, "-mat", *k_mats, "-dir", *k_dirs,
                                    "-orient", *orient, "-shearDist", 0.0, 0.0)
                        rec_tags.append(etag)
                if has_c:
                    c_mats, c_dirs = [], []
                    for d in range(6):
                        val = float(C[d, d])
                        if val > 1e-12 * cmax:
                            mt = self._next_mat_tag()
                            ops.uniaxialMaterial("Viscous", mt, val, 1.0)
                            c_mats.append(mt)
                            c_dirs.append(d + 1)
                    if c_mats:
                        etag = self._next_free_ele_tag
                        self._next_free_ele_tag += 1
                        ops.element("twoNodeLink", etag, ni, nj, "-mat", *c_mats, "-dir", *c_dirs,
                                    "-orient", *orient, "-shearDist", 0.0, 0.0)
                        self._viscous_ele_tags.add(etag)
                        rec_tags.append(etag)
            self.link_ele_records[lid] = rec_tags

    _mat_tag_counter = 10_000_000

    def _next_mat_tag(self):
        OpenCivilToOpenSees._mat_tag_counter += 1
        return OpenCivilToOpenSees._mat_tag_counter

    def _apply_ground_displacements(self, ts_tag, pat_tag):
        """Call once, after the load patterns, before analyze()."""
        if not self.imposed:
            return ts_tag, pat_tag
        ops.timeSeries('Linear', ts_tag)
        ops.pattern('Plain', pat_tag, ts_tag)
        for (nid, dof), v in self.imposed.items():
            ops.sp(nid, dof, float(v))
        return ts_tag + 1, pat_tag + 1

    def _build_diaphragms(self):
        """Native convention: master = node with the smallest id in the group, exact
        elimination of slave perp1/perp2/rot about the diaphragm axis (or active
        in-plane translations via equalDOF when out-of-plane rotation is locked).
        No extra node."""
        from core.solver.linear_static.error_definitions import SolverException
        constraint_axis = {c['name']: c.get('axis', 'Z') for c in self.d.get('constraints', [])}
        groups = {c: [] for c in constraint_axis}
        for nid, n in self.nodes.items():
            dname = n.get('diaphragm')
            if dname and dname in groups:
                groups[dname].append(nid)

        dofs = {'X': 1, 'Y': 2, 'Z': 3}
        elim = {'Z': (0, 1, 5), 'X': (1, 2, 3), 'Y': (2, 0, 4)}
        for dname, member_ids in groups.items():
            if len(member_ids) < 2:
                continue
            axis = constraint_axis[dname]
            if axis not in dofs:
                raise SolverException("E205", f"Diaphragm '{dname}': unsupported axis '{axis}'. Supported axes are X, Y, Z.")
            master = min(member_ids)
            slaves = [i for i in member_ids if i != master]
            p1, p2, rot = elim[axis]
            if self.active_dofs[p1] and self.active_dofs[p2] and self.active_dofs[rot]:
                constrained = (p1, p2, rot)
                for sid in slaves:
                    r = self.nodes[sid].get('restraints', [False] * 6)
                    bad = [d for d in constrained if r[d]]
                    if bad:
                        raise SolverException(
                            "E205", f"Restraint found on diaphragm-slaved DOF of node {sid}. "
                                    f"Restrain the diaphragm MASTER node instead.")
                ops.rigidDiaphragm(dofs[axis], master, *slaves)
            elif not self.active_dofs[rot] and any(self.active_dofs[d] for d in (p1, p2)):
                constrained = tuple(d for d in (p1, p2) if self.active_dofs[d])
                for sid in slaves:
                    r = self.nodes[sid].get('restraints', [False] * 6)
                    bad = [d for d in constrained if r[d]]
                    if bad:
                        raise SolverException(
                            "E205", f"Restraint found on diaphragm-slaved DOF of node {sid}. "
                                    f"Restrain the diaphragm MASTER node instead.")
                eq_dofs = tuple(d + 1 for d in constrained)
                for sid in slaves:
                    ops.equalDOF(master, sid, *eq_dofs)
            else:
                raise SolverException(
                    "E205",
                    f"Diaphragm '{dname}' (axis={axis}) is incompatible with active DOFs: "
                    f"enable both in-plane translations for 3D rigidDiaphragm, or lock "
                    f"rotation about {axis} for planar equalDOF.",
                )
            self.diaphragm_master_nodes[dname] = master
            self.diaphragm_groups[dname] = member_ids
            self.diaphragm_master[dname] = master
            self.diaphragm_slave_map[master] = (axis, slaves)
            self.diaphragm_constrained_dofs[master] = constrained
            self._diaph_slave_ids.update(slaves)

    def _resolve_section_material(self, sec_name):
        sec = self.sections[sec_name]
        mat_name = sec.get('mat_name')
        if not mat_name and sec.get('type') == 'nonprismatic':
            segs = sec.get('segments') or []
            if segs:
                ref = self.sections.get(segs[0].get('start_section')) or {}
                mat_name = ref.get('mat_name')
        mat = self.materials[mat_name]
        return sec, mat

    TRAPEZOID_SLICES_PER_SEGMENT = 8
    NONPRISMATIC_SUB_PER_SEG = 16
    _EPS_T = 1e-6

    def _point_load_t(self, load, L_total):
        is_rel = load.get('is_rel', True)
        dist = load.get('dist', 0.0)
        return dist if is_rel else dist / L_total

    def _determine_split_points(self, eid, L_total):
        """
        Normalized (0-1) positions along element `eid` where it must be
        physically split -- i.e. where a real intermediate node needs to
        exist -- to convert its member_point loads (exact application at
        the node) and genuine trapezoidal member_dist loads (piecewise-
        constant approximation, one eleLoad per slice). See
        _apply_explicit_loads docstring for why splitting is required at
        all: ElasticTimoshenkoBeam3d's eleLoad only supports full-span
        constant-intensity uniform loads (confirmed against openseespy
        3.8.0), so any load with a shape it can't express needs a real
        node at the shape's boundaries instead.
        """
        pts = set()
        scope = getattr(self, "chain_patterns", None)
        for load in self.d.get('loads', []):
            if (scope is not None and load.get("pattern") not in scope) or load.get('element_id') != eid:
                continue
            ltype = load.get('type')
            if ltype == 'member_point':
                g = self.elem_geom.get(eid)
                ri = g['ri'] if g else 0.0
                rj = g['rj'] if g else 0.0
                dist = self._point_load_t(load, L_total) * L_total
                if dist < ri - 1e-9 or dist > L_total - rj + 1e-9:
                    continue                                                                          
                if dist <= ri + 1e-6 or dist >= L_total - rj - 1e-6:
                    continue                                                                         
                t = dist / L_total
                if self._EPS_T < t < 1.0 - self._EPS_T:
                    pts.add(round(t, 9))
            elif ltype == 'member_dist':
                if self._is_simple_full_span_udl(load):
                    continue                                          
                distances = load.get('distances') or [0.0, 1.0]
                is_relative = load.get('is_relative', True)
                t_ctrl = [d if is_relative else d / L_total for d in distances]
                for i in range(len(t_ctrl) - 1):
                    a, b = t_ctrl[i], t_ctrl[i + 1]
                    if b - a <= 1e-9:
                        continue
                    for sp in np.linspace(a, b, self.TRAPEZOID_SLICES_PER_SEGMENT + 1):
                        if self._EPS_T < sp < 1.0 - self._EPS_T:
                            pts.add(round(float(sp), 9))

        g = self.elem_geom.get(eid)
        if g and g.get('is_nonprismatic') and L_total > 1e-9:
            ri = g['ri']
            rj = g['rj']
            L_clear = g['L_clear']
            t_lo = ri / L_total + self._EPS_T
            t_hi = (L_total - rj) / L_total - self._EPS_T
            pts = {t for t in pts if t_lo < t < t_hi}
            resolved = resolve_flexible_span_segments(
                g['sec_raw'].get('segments') or [], L_clear,
                flex_i=g.get('flex_i', 0.0), flex_j=g.get('flex_j', 0.0),
            )
            n_per_seg = max(1, int(self.NONPRISMATIC_SUB_PER_SEG))
            for seg in resolved:
                s_obj = seg['segment']
                s_i = s_obj.get('start_section') if isinstance(s_obj, dict) else getattr(s_obj, 'start_section', None)
                s_j = s_obj.get('end_section') if isinstance(s_obj, dict) else getattr(s_obj, 'end_section', None)
                n_div = 1 if s_i == s_j else n_per_seg
                xs = np.linspace(seg['x0'], seg['x1'], n_div + 1)
                for x_c in xs:
                    if 1e-9 < x_c < L_clear - 1e-9:
                        t_val = round(float((ri + x_c) / L_total), 9)
                        if t_lo < t_val < t_hi:
                            pts.add(t_val)
        return sorted(pts)

    def _find_chain_node_at(self, chain, t, tol=1e-6):
        for i, b in enumerate(chain['boundaries']):
            if abs(b - t) < tol:
                return chain['node_chain'][i]
        return None

    def _section_props(self, sec, mat):
        """Section properties with modifiers applied, exactly as native data_manager._parse_properties."""
        if sec.get('type') == 'nonprismatic':
            segs = sec.get('segments') or []
            refs = []
            for seg in segs:
                for rn in (seg.get('start_section'), seg.get('end_section')):
                    rsec = self.sections.get(rn)
                    if rsec and rsec.get('type') != 'nonprismatic':
                        rmat = self.materials[rsec['mat_name']]
                        refs.append(self._section_props(rsec, rmat))
            if refs:
                first = refs[0]
                return {
                    'E': first['E'], 'G': first['G'],
                    'A_gross': max(r['A_gross'] for r in refs),
                    'A': max(r['A'] for r in refs),
                    'J': max(r['J'] for r in refs),
                    'I33': max(r['I33'] for r in refs),
                    'I22': max(r['I22'] for r in refs),
                    'As2': max(r['As2'] for r in refs),
                    'As3': max(r['As3'] for r in refs),
                    'theta_p': 0.0,
                    'mass_mod': first['mass_mod'],
                    'weight_mod': first['weight_mod'],
                    'rho': first['rho'],
                }
        p = sec['properties']
        m = sec.get('modifiers') or {}
        E = mat['E']
        G = mat['G'] if mat.get('G') else E / (2 * (1 + mat['nu']))
        out = {
            'E': E, 'G': G,
            'A_gross': p.get('A', 0.0),
            'A': p.get('A', 0.0) * m.get('A', 1.0),
            'J': p.get('J', 0.0) * m.get('J', 1.0),
            'I33': p.get('I33', 0.0) * m.get('I3', 1.0),
            'I22': p.get('I22', 0.0) * m.get('I2', 1.0),
            'As2': p.get('As2', 0.0) * m.get('As2', 1.0),
            'As3': p.get('As3', 0.0) * m.get('As3', 1.0),
            'theta_p': p.get('theta_p', 0.0),
            'mass_mod': m.get('Mass', 1.0),
            'weight_mod': m.get('Weight', 1.0),
            'rho': mat['rho'],
        }
        return out

    def _element_geometry(self, eid):
        """Native-matching geometry of one frame element (data_manager._parse_elements +
        assembler._build_beam_stiffness_batched conventions)."""
        el = self.elements[eid]
        ni, nj = self.nodes[el['n1_id']], self.nodes[el['n2_id']]
        p1 = np.array([ni['x'], ni['y'], ni['z']], dtype=float)
        p2 = np.array([nj['x'], nj['y'], nj['z']], dtype=float)
        off_i = np.array(el.get('off_i', [0.0, 0.0, 0.0]), dtype=float)
        off_j = np.array(el.get('off_j', [0.0, 0.0, 0.0]), dtype=float)
        p1a, p2a = p1 + off_i, p2 + off_j
        L_total = float(np.linalg.norm(p2a - p1a))
        rz = el.get('rz_factor', 0.0)
        ri = el.get('end_off_i', 0.0) * rz
        rj = el.get('end_off_j', 0.0) * rz
        L_clear = L_total - (ri + rj)
        sec, mat = self._resolve_section_material(el['sec_name'])
        is_np = (sec.get('type') == 'nonprismatic')
        eo_i = max(0.0, float(el.get('end_off_i', 0.0)))
        eo_j = max(0.0, float(el.get('end_off_j', 0.0)))
        if is_np:
            try:
                from error_definitions import SolverException
            except ImportError:
                from core.solver.linear_static.error_definitions import SolverException
            if L_total < 1e-9:
                raise SolverException("E201", f"Element ID: {eid} connects coincident nodes.")
            cp = int(el.get('cardinal', 10))
            if cp not in (10, 11):
                R_nom = np.array(element_local_axes(p1a, p2a, el.get('beta', 0.0)))
                cy_i, cz_i = get_cardinal_offset_from_bbox(
                    cp, *(sec.get('bbox_start') or (0.0, 0.0, 0.0, 0.0))
                )
                cy_j, cz_j = get_cardinal_offset_from_bbox(
                    cp, *(sec.get('bbox_end') or (0.0, 0.0, 0.0, 0.0))
                )
                off_i = off_i + cy_i * R_nom[1] + cz_i * R_nom[2]
                off_j = off_j + cy_j * R_nom[1] + cz_j * R_nom[2]
                p1a, p2a = p1 + off_i, p2 + off_j
                L_total = float(np.linalg.norm(p2a - p1a))
                if L_total < 1e-9:
                    raise SolverException("E201", f"Element ID: {eid} has zero centroidal length after cardinal offsets.")
                L_clear = L_total - (ri + rj)
            L_np = L_total - (eo_i + eo_j)
            if L_clear <= 1e-9 or L_np <= 1e-9:
                raise SolverException(
                    "E210",
                    f"Element {eid} ('{el['sec_name']}'): end offsets consume the entire member length.",
                )
            try:
                resolve_segments(sec.get('segments') or [], L_np)
            except ValueError as exc:
                raise SolverException("E210", f"Element {eid} ('{el['sec_name']}'): {exc}")
        sp = self._section_props(sec, mat)
        beta_eff = el.get('beta', 0.0) - float(np.degrees(sp['theta_p']))
        ax = element_local_axes(p1a, p2a, beta_eff)
        R = np.array(ax)
        vx = ax[0]
        return {
            'p1': p1, 'p2': p2, 'p1a': p1a, 'p2a': p2a, 'off_i': off_i, 'off_j': off_j,
            'L_total': L_total, 'L_clear': L_clear, 'ri': ri, 'rj': rj, 'R': R, 'axes': ax,
            'jo_i': off_i + ri * vx, 'jo_j': off_j - rj * vx, 'props': sp,
            'loc_off_i': R @ off_i, 'loc_off_j': R @ off_j,
            'is_nonprismatic': is_np, 'sec_raw': sec,
            'eo_i': eo_i, 'eo_j': eo_j,
            'flex_i': max(0.0, eo_i - ri), 'flex_j': max(0.0, eo_j - rj),
        }

    def _stiff_ref(self, g):
        """Reference stiffnesses for release penalties (translational, rotational)."""
        sp, L = g['props'], max(g['L_clear'], 1e-9)
        E, G = sp['E'], sp['G']
        imax = max(sp['I22'], sp['I33'], 1e-30)
        kt = max(E * sp['A'] / L, 12 * E * imax / L ** 3)
        kr = max(4 * E * imax / L, G * sp['J'] / L)
        return kt, kr

    def _penalty_arm(self, ni, nj, off):
        """Very stiff elastic beam acting as a rigid arm node ni -> nj (nj = ni + off)."""
        if self._arm_scale is None:
            kt = kr = 1e-30
            for e in self.elements.values():
                try:
                    sp = self._section_props(*self._resolve_section_material(e['sec_name']))
                except Exception:
                    continue
                n1, n2 = self.nodes[e['n1_id']], self.nodes[e['n2_id']]
                L = max(float(np.linalg.norm([n2['x'] - n1['x'], n2['y'] - n1['y'], n2['z'] - n1['z']])), 1e-6)
                imax = max(sp['I22'], sp['I33'])
                kt = max(kt, sp['E'] * sp['A'] / L, 12 * sp['E'] * imax / L ** 3)
                kr = max(kr, 4 * sp['E'] * imax / L, sp['G'] * sp['J'] / L)
            if kt <= 1e-29:
                area_secs = {s['name']: s for s in self.d.get('area_sections', []) if isinstance(s, dict) and s.get('name')}
                for ae in self.d.get('area_elements', []):
                    sec = area_secs.get(ae.get('sec_name'))
                    if not sec:
                        continue
                    mat = self.materials.get(sec.get('material'))
                    if not mat:
                        continue
                    E_s = float(mat.get('E', 3e10))
                    tm = float(sec.get('membrane_thickness', 0.0) or sec.get('bending_thickness', 0.2) or 0.2)
                    tb = float(sec.get('bending_thickness', 0.0) or tm)
                    kt = max(kt, E_s * tm)
                    kr = max(kr, E_s * (tb ** 3) / 12.0)
            self._arm_scale = (kt * 1e6, kr * 1e6)
        kt, kr = self._arm_scale
        off = np.asarray(off, dtype=float)
        L = float(np.linalg.norm(off))
        ref = np.array([0.0, 0.0, 1.0]) if abs(off[2] / L) < 0.9 else np.array([1.0, 0.0, 0.0])
        tt = self._transf_tag_counter
        self._transf_tag_counter += 1
        ops.geomTransf('Linear', tt, *ref.tolist())
        et = self._next_free_ele_tag
        self._next_free_ele_tag += 1
        EI = max(kr * L, kt * L ** 3)
        ops.element('elasticBeamColumn', et, ni, nj, kt * L, 1.0, 1.0, EI, EI, EI, tt)
        self.rigid_arm_elements.append(et)

    def _end_connection(self, eid, node_id, end, rel, g):
        """Node tag the beam must attach to at one member end.

        Rigid offsets (joint offset + rigid end zone) are built as an explicit rigid 'beam' link to a
        new node placed at the offset point. OpenSees' geomTransf -jntOffset is NOT used: probed with
        openseespy 3.8.0, an offset along the member axis only shortens the element and transfers no
        moment arm (tip load on a 0.4 m rigid stub gave zero end moment), whereas the native solver
        (Te eccentricity matrix) transfers it exactly. A rigid link reproduces the native result.

        Releases (OC local axes) sit at the offset point: zeroLength between that point and a
        coincident node, stiff in the retained DOFs, free (tiny penalty on rotations, as native) in
        the released ones."""
        off = g['jo_i'] if end == 'i' else g['jo_j']
        n = self.nodes[node_id]
        base = node_id
        if np.any(np.abs(off) > 1e-12):
            a = self._next_free_node_tag
            self._next_free_node_tag += 1
            ops.node(a, n['x'] + off[0], n['y'] + off[1], n['z'] + off[2])
            if node_id in self._diaph_slave_ids:
                                                                                                     
                self._penalty_arm(node_id, a, off)
            else:
                ops.rigidLink('beam', node_id, a)
                self.rigid_slaves.setdefault(node_id, []).append(a)
            base = a
        if not any(rel):
            return base
        b = self._next_free_node_tag
        self._next_free_node_tag += 1
        ops.node(b, *ops.nodeCoord(base))
        kt, kr = self._stiff_ref(g)
        big_t, big_r = kt * 1e7, kr * 1e7
        tiny = max(kt, kr) * 1e-12
                                                                                                        
        gmap = []
        for k in range(3):
            comp = np.abs(g['axes'][k])
            gi = int(np.argmax(comp))
            gmap.append(gi if comp[gi] > 1.0 - 1e-9 else None)
        if base == node_id and node_id not in self._diaph_slave_ids and None not in gmap and len(set(gmap)) == 3:                                          
            keep = [gmap[k % 3] + 1 + (3 if k >= 3 else 0) for k in range(6) if not rel[k]]
            if keep:
                ops.equalDOF(base, b, *keep)
                self.eq_slaves.setdefault(base, []).append((b, [d - 1 for d in keep]))
            mats, dirs = [], []
            for k in range(3, 6):
                if rel[k]:
                    mt = self._next_mat_tag()
                    ops.uniaxialMaterial('Elastic', mt, float(tiny))
                    mats.append(mt)
                    dirs.append(gmap[k - 3] + 4)
            if mats:
                etag = self._next_free_ele_tag
                self._next_free_ele_tag += 1
                ops.element('zeroLength', etag, base, b, '-mat', *mats, '-dir', *dirs)
                self.release_elements = getattr(self, 'release_elements', [])
                self.release_elements.append(etag)
            return b
        mats, dirs = [], []
        for k in range(6):
            if not rel[k]:
                v = big_t if k < 3 else big_r
            elif k >= 3:
                v = tiny                                                                               
            else:
                continue                                                         
            mt = self._next_mat_tag()
            ops.uniaxialMaterial('Elastic', mt, float(v))
            mats.append(mt)
            dirs.append(k + 1)
        etag = self._next_free_ele_tag
        self._next_free_ele_tag += 1
        ax = g['axes']
        ops.element('zeroLength', etag, base, b, '-mat', *mats, '-dir', *dirs,
                    '-orient', *ax[0].tolist(), *ax[1].tolist())
        self.release_elements = getattr(self, 'release_elements', [])
        self.release_elements.append(etag)
        return b

    def _build_elements(self):
        for eid, el in self.elements.items():
            g = self._element_geometry(eid)
            self.elem_geom[eid] = g
            sp = g['props']
            E, G = sp['E'], sp['G']
            L_total, L_clear = g['L_total'], g['L_clear']
            if L_clear <= 1e-9:
                if self._nl_builder and self.sections[el['sec_name']].get('reinforcement'):
                    raise MechanismError('invalid_integration','rigid end zones consume the entire member',member=eid,segment_length_m=L_clear)
                self.unsupported.append(f"element {eid}: rigid end zones consume the whole member")
                continue
            scale_ax = L_clear / L_total                                                                  
            A = sp['A'] * scale_ax
            J = sp['J'] * scale_ax
            I22, I33 = sp['I22'], sp['I33']
            A_ref = max(sp['A'], 1e-30)
            As2 = sp['As2'] if sp['As2'] > 0 else A_ref * 1e8
            As3 = sp['As3'] if sp['As3'] > 0 else A_ref * 1e8

            self.element_local_axes[eid] = tuple(g['axes'])
            ax = g['axes']
            vecxz = ax[1]                                                                        
            self._cur_vecxz, self._cur_L = vecxz, L_clear
            self._cur_local_axes = ax

            rel_i = list(el.get('rel_i', [False] * 6))
            rel_j = list(el.get('rel_j', [False] * 6))
            has_rel = any(rel_i) or any(rel_j)
            if has_rel and self._nl_builder is not None:
                self.unsupported.append(
                    f"element {eid}: member releases are not converted in nonlinear runs")
                has_rel = False

            self.element_weight_per_len[eid] = sp['A_gross'] * sp['rho'] * sp['weight_mod']
            self.element_mass_kg[eid] = sp['A_gross'] * sp['rho'] / G_ACCEL * L_total * sp['mass_mod']

            split_ts = self._determine_split_points(eid, L_total)
            n1, n2 = el['n1_id'], el['n2_id']
            p1a, p2a = g['p1a'], g['p2a']

            bi = self._end_connection(eid, n1, 'i', rel_i if has_rel else [False] * 6, g)
            bj = self._end_connection(eid, n2, 'j', rel_j if has_rel else [False] * 6, g)

            def make_transf():
                tag = self._transf_tag_counter
                self._transf_tag_counter += 1
                ops.geomTransf(self._transf_kind, tag, *vecxz.tolist())
                return tag

            self._member_id = eid
            self._member_beam_nodes = (bi, bj)
            if g.get('is_nonprismatic'):
                segs = g['sec_raw'].get('segments') or []
                flex_i = g.get('flex_i', 0.0)
                flex_j = g.get('flex_j', 0.0)
                m_i, m_j = compute_nonprismatic_lumped_mass(
                    segs, self._np_prismatic_props, self._np_mats_map,
                    L_clear, L_total, g['ri'], g['rj'],
                    end_off_i=g.get('eo_i', g['ri']), end_off_j=g.get('eo_j', g['rj']),
                )
                self._np_lumped_mass[eid] = (m_i, m_j)
                self.element_mass_kg[eid] = m_i + m_j

                boundaries = [0.0] + split_ts + [1.0]
                node_chain = [n1]
                for t in split_ts:
                    new_node_tag = self._next_free_node_tag
                    self._next_free_node_tag += 1
                    pos = p1a + t * (p2a - p1a)
                    ops.node(new_node_tag, *pos.tolist())
                    if not all(self.active_dofs):
                        ops.fix(new_node_tag, *[0 if a else 1 for a in self.active_dofs])
                    node_chain.append(new_node_tag)
                node_chain.append(n2)
                beam_nodes = [bi] + node_chain[1:-1] + [bj]

                clear_bounds = [0.0] + [t * L_total - g['ri'] for t in split_ts] + [L_clear]
                n_sub = len(clear_bounds) - 1
                dxs = [clear_bounds[i + 1] - clear_bounds[i] for i in range(n_sub)]
                sub_props = [
                    get_nonprismatic_station_properties(
                        segs, self._np_prismatic_props, self._np_mats_map,
                        L_clear, 0.5 * (clear_bounds[i] + clear_bounds[i + 1]),
                        flex_i=flex_i, flex_j=flex_j,
                    )
                    for i in range(n_sub)
                ]
                bundle_np = compute_nonprismatic_flexibility_and_stiffness(
                    segs, self._np_prismatic_props, self._np_mats_map,
                    L_clear, ri=g['ri'], rj=g['rj'],
                    flex_i=flex_i, flex_j=flex_j,
                )
                k_loc_np = bundle_np['k_local']
                f_ax_sub = sum(dx / max(p['E'] * p['A'], 1e-30) for dx, p in zip(dxs, sub_props))
                f_tor_sub = sum(dx / max(p['G'] * p['J'], 1e-30) for dx, p in zip(dxs, sub_props))
                scale_ax_np = (f_ax_sub * float(k_loc_np[0, 0])) if k_loc_np[0, 0] > 0 else 1.0
                scale_tor_np = (f_tor_sub * float(k_loc_np[3, 3])) if k_loc_np[3, 3] > 0 else 1.0

                ele_tags = []
                for i in range(n_sub):
                    p = sub_props[i]
                    transf_tag = make_transf()
                    sub_tag = eid if (n_sub == 1 and not split_ts) else self._next_free_ele_tag
                    if sub_tag != eid:
                        self._next_free_ele_tag += 1
                    A_sub = p['A'] * scale_ax_np
                    J_sub = p['J'] * scale_tor_np
                    A_ref_sub = max(p['A'], 1e-30)
                    As2_sub = p['As2'] if p['As2'] > 0 else A_ref_sub * 1e8
                    As3_sub = p['As3'] if p['As3'] > 0 else A_ref_sub * 1e8
                    self._emit_beam(
                        sub_tag, beam_nodes[i], beam_nodes[i + 1],
                        p['E'], p['G'], A_sub, J_sub, p['I33'], p['I22'],
                        As3_sub, As2_sub, transf_tag, el['sec_name'],
                    )
                    ele_tags.append(sub_tag)

                p0 = get_nonprismatic_station_properties(
                    segs, self._np_prismatic_props, self._np_mats_map, L_clear, 0.0,
                    flex_i=flex_i, flex_j=flex_j,
                )
                pN = get_nonprismatic_station_properties(
                    segs, self._np_prismatic_props, self._np_mats_map, L_clear, L_clear,
                    flex_i=flex_i, flex_j=flex_j,
                )
                self._np_sub_weights[eid] = {
                    'sub_w': [p['weight_per_len'] for p in sub_props],
                    'w_ri': p0['weight_per_len'],
                    'w_rj': pN['weight_per_len'],
                }
                self.split_info[eid] = {
                    'node_chain': node_chain, 'ele_tags': ele_tags, 'boundaries': boundaries,
                }
                continue

            if not split_ts:
                transf_tag = make_transf()
                self._emit_beam(eid, bi, bj, E, G, A, J, I33, I22, As3, As2, transf_tag, el['sec_name'])
                self.split_info[eid] = {
                    'node_chain': [n1, n2], 'ele_tags': [eid], 'boundaries': [0.0, 1.0],
                }
                continue

            boundaries = [0.0] + split_ts + [1.0]
            node_chain = [n1]
            for t in split_ts:
                new_node_tag = self._next_free_node_tag
                self._next_free_node_tag += 1
                pos = p1a + t * (p2a - p1a)
                ops.node(new_node_tag, *pos.tolist())
                if not all(self.active_dofs):
                    ops.fix(new_node_tag, *[0 if a else 1 for a in self.active_dofs])
                node_chain.append(new_node_tag)
            node_chain.append(n2)
            beam_nodes = [bi] + node_chain[1:-1] + [bj]

            n_sub = len(node_chain) - 1
            ele_tags = []
            for i in range(n_sub):
                transf_tag = make_transf()
                new_ele_tag = self._next_free_ele_tag
                self._next_free_ele_tag += 1
                self._emit_beam(new_ele_tag, beam_nodes[i], beam_nodes[i + 1],
                            E, G, A, J, I33, I22, As3, As2, transf_tag, el['sec_name'])
                ele_tags.append(new_ele_tag)

            self.split_info[eid] = {
                'node_chain': node_chain, 'ele_tags': ele_tags, 'boundaries': boundaries,
            }

    def _build_shells(self):
        """Build 4-node elastic shells (ShellDKGQ / ShellMITC4) matching Native shell_element.py."""
        a_elems = self.d.get('area_elements') or []
        if not a_elems:
            return
        try:
            from error_definitions import SolverException
            import shell_element as se
        except ImportError:
            from core.solver.linear_static.error_definitions import SolverException
            from core.solver.linear_static import shell_element as se

        area_secs = {s['name']: s for s in self.d.get('area_sections', []) if isinstance(s, dict) and s.get('name')}
        skip_mtypes = ("Tributary Area", "Code Based (TS 500)")

        self.shells = []
        self.shells_by_id = {}
        self.shell_ele_tags = {}
        self.shell_sec_tags = {}

        pending_shells = []
        pending_specs = []

        for ae in a_elems:
            ae_id = ae['id']
            s = area_secs.get(ae.get('sec_name'))
            if s is None:
                raise SolverException("E103", f"Area {ae_id} references missing area section '{ae.get('sec_name')}'.")
            if s.get('type') in se._UNSUPPORTED:
                raise SolverException("E208", f"Area {ae_id}: section '{s['name']}' is a {s['type']}.")
            if str(s.get('modeling_type', 'True FEM (Shell)')) in skip_mtypes:
                continue
            stype = str(s.get('shell_type', 'Shell - Thin'))
            if 'layered' in stype.lower():
                raise SolverException("E208", f"Area {ae_id}: section '{s['name']}' is Layered/Nonlinear.")
            nids = ae.get('node_ids') or []
            if len(nids) != 4:
                raise SolverException("E207", f"Area {ae_id}: only 4-node quads are supported.")
            m = self.materials.get(s.get('material'))
            if m is None:
                raise SolverException("E103", f"Area section '{s['name']}' references missing material '{s.get('material')}'.")
            tm = float(s.get('membrane_thickness', 0.0) or 0.0)
            tb = float(s.get('bending_thickness', 0.0) or 0.0)
            if tm <= 0.0 and tb <= 0.0:
                raise SolverException("E207", f"Area section '{s['name']}' has zero thickness.")
            tm = tm if tm > 0.0 else tb
            tb = tb if tb > 0.0 else tm
            if any(nid not in self.nodes for nid in nids):
                raise SolverException("E207", f"Area {ae_id} references an unknown node.")

            mods = s.get('stiffness_modifiers') or {}
            sec_dict = {
                'name': s['name'],
                'shell_type': stype,
                'tm': tm,
                'tb': tb,
                'angle': float(s.get('material_angle', 0.0) or 0.0) + float(ae.get('local_axis_angle', 0.0) or 0.0),
                'mods': mods,
                'thin_formulation': s.get('thin_formulation'),
            }
            P = np.array([[self.nodes[nid]['x'], self.nodes[nid]['y'], self.nodes[nid]['z']] for nid in nids], dtype=float)
            sh = se.ShellElement(
                ae_id, [0, 1, 2, 3], P, m['E'], m['nu'], m['rho'], sec_dict,
                offset=ae.get('insertion_offset', 0.0),
                _defer_build=True,
                reverse_local_3=bool(ae.get('reverse_local_3', False)),
            )
            sh.node_ids = list(nids)
            sh.sec_name = s['name']

            f11 = se._mod(mods, 'f11', 1.0)
            f22 = se._mod(mods, 'f22', 1.0)
            f12 = se._mod(mods, 'f12', 1.0)
            m11 = se._mod(mods, 'm11', 1.0)
            m22 = se._mod(mods, 'm22', 1.0)
            m12 = se._mod(mods, 'm12', 1.0)
            v13 = se._mod(mods, 'v13', 1.0)
            v23 = se._mod(mods, 'v23', 1.0)

            aniso = False
            if sh.has_membrane and (max(f11, f22, f12) - min(f11, f22, f12) > 1e-6):
                aniso = True
            if sh.has_bending and (max(m11, m22, m12) - min(m11, m22, m12) > 1e-6):
                aniso = True
            if sh.has_bending and not sh.is_thin and (abs(v13 - m11) > 1e-6 or abs(v23 - m11) > 1e-6):
                aniso = True
            if aniso:
                msg = (
                    f"Area section '{s['name']}': anisotropic shell stiffness modifiers are not exact in "
                    f"OpenSees ElasticMembranePlateSection (uses isotropic f11/m11)."
                )
                if msg not in self.unsupported:
                    self.unsupported.append(msg)

            E = float(m['E'])
            nu = float(m['nu'])
            f_mod = max(f11, 1e-10)
            m_mod = max(m11, 1e-10)

            if sh.has_membrane and sh.has_bending:
                os_ele_type = 'ShellDKGQ' if sh._use_dkq() else 'ShellMITC4'
                h_eff = tb
                E_eff = E * (tm / tb) * f_mod
                Ep_mod = (tb / tm) * (m_mod / f_mod)
            elif sh.has_bending:
                os_ele_type = 'ShellDKGQ' if sh._use_dkq() else 'ShellMITC4'
                h_eff = tb
                E_eff = E * 1e-10
                Ep_mod = 1e10 * m_mod
            else:
                os_ele_type = 'ShellDKGQ'
                h_eff = tm
                E_eff = E * f_mod
                Ep_mod = 1e-10

            pending_shells.append(sh)
            pending_specs.append((os_ele_type, E_eff, nu, h_eff, Ep_mod))

        if not pending_shells:
            return

        se._build_all(pending_shells)

        for sh, (os_ele_type, E_eff, nu, h_eff, Ep_mod) in zip(pending_shells, pending_specs):
            sec_key = (round(E_eff, 6), round(nu, 9), round(h_eff, 9), round(Ep_mod, 12))
            sec_tag = self.shell_sec_tags.get(sec_key)
            if sec_tag is None:
                sec_tag = self._next_mat_tag()
                # Always pass rho=0.0: nodal/lumped masses are applied explicitly via GlobalMassAssembler / _apply_self_mass.
                ops.section('ElasticMembranePlateSection', sec_tag, float(E_eff), float(nu), float(h_eff), 0.0, float(Ep_mod))
                self.shell_sec_tags[sec_key] = sec_tag

            shell_nodes = []
            if abs(sh.offset) > 1e-12:
                for nid in sh.node_ids:
                    n = self.nodes[nid]
                    a_tag = self._next_free_node_tag
                    self._next_free_node_tag += 1
                    pos = np.array([n['x'], n['y'], n['z']], dtype=float) + sh.d_global
                    ops.node(a_tag, float(pos[0]), float(pos[1]), float(pos[2]))
                    if not all(self.active_dofs):
                        ops.fix(a_tag, *[0 if act else 1 for act in self.active_dofs])
                    if nid in self._diaph_slave_ids:
                        self._penalty_arm(nid, a_tag, sh.d_global)
                    else:
                        ops.rigidLink('beam', nid, a_tag)
                        self.rigid_slaves.setdefault(nid, []).append(a_tag)
                    shell_nodes.append(a_tag)
            else:
                shell_nodes = list(sh.node_ids)

            ele_tag = self._next_free_ele_tag
            self._next_free_ele_tag += 1
            os_nodes = (
                [shell_nodes[0], shell_nodes[3], shell_nodes[2], shell_nodes[1]]
                if getattr(sh, 'reverse_local_3', False)
                else shell_nodes
            )
            ops.element(os_ele_type, ele_tag, *os_nodes, sec_tag)
            self.shells.append(sh)
            self.shells_by_id[sh.id] = sh
            self.shell_ele_tags[sh.id] = ele_tag

    def _check_unsupported_data(self):
        scope = getattr(self, "chain_patterns", None)
        sections_by_name = {s.get("name"): s for s in self.d.get("sections", []) if s.get("name")}
        np_els = [
            el.get("id") for el in self.d.get("elements", [])
            if (sections_by_name.get(el.get("sec_name")) or {}).get("type") == "nonprismatic"
        ]
        if np_els:
            target_case = getattr(self, "case_name", None)
            lcs_to_check = [
                lc for lc in self.d.get("load_cases", [])
                if target_case is None or lc.get("name") == target_case
            ]
            bad_cases = [
                f"{lc.get('name')} ({lc.get('type')})"
                for lc in lcs_to_check
                if lc.get("type") not in ("Linear Static", "Modal")
            ]
            if getattr(self, "_nl_builder", None) is not None or bad_cases:
                detail = ", ".join(bad_cases) if bad_cases else "Nonlinear"
                self.unsupported.append(
                    f"{len(np_els)} frame element(s) use nonprismatic sections "
                    f"(OpenSees supports Linear Static and Modal only; unsupported case(s): {detail})"
                )
        for load in self.d.get('loads', []):
            if scope is not None and load.get("pattern") not in scope:
                continue
            ltype = load.get('type')
            pat = load.get('pattern')
            if ltype in ('nodal', 'member_dist', 'member_point', 'ground_displacement', 'area_uniform', 'area_gravity'):
                                                                                       
                continue
            self.unsupported.append(
                f"load type '{ltype}' (pattern '{pat}') not converted in v1")
        for name in ('tendons', 'cables', 'slabs'):
            if self.d.get(name):
                self.unsupported.append(f"{len(self.d[name])} {name} entries skipped (not supported in v1)")
        for lp in self.load_patterns.values():
            if scope is not None and lp["name"] not in scope:
                continue
            if lp.get('auto_lateral', 'None') != 'None':
                self.unsupported.append(
                    f"load pattern '{lp['name']}': auto-lateral '{lp['auto_lateral']}' not converted")

    def _apply_uniform_local(self, eid, w_oc_local):
        """Full-span uniform load (OC local components, per length) on the clear span via eleLoad,
        plus the rigid end zones as statically equivalent nodal force+moment (native
        assembler: F = w*r at the zone centroid, moment about the joint incl. the joint offset)."""
        w = np.asarray(w_oc_local, dtype=float)
        if not np.any(np.abs(w) > 1e-12):
            return
        g = self.elem_geom[eid]
        el = self.elements[eid]
        ele_tags = self.split_info[eid]['ele_tags']
        ops.eleLoad('-ele', *ele_tags, '-type', '-beamUniform', float(-w[2]), float(w[1]), float(w[0]))
        R = g['R']
        if g['ri'] > 0:
            F = w * g['ri']
            M = np.cross(np.array([g['ri'] / 2.0, 0.0, 0.0]) + g['loc_off_i'], F)
            ops.load(el['n1_id'], *(R.T @ F).tolist(), *(R.T @ M).tolist())
        if g['rj'] > 0:
            F = w * g['rj']
            M = np.cross(np.array([-g['rj'] / 2.0, 0.0, 0.0]) + g['loc_off_j'], F)
            ops.load(el['n2_id'], *(R.T @ F).tolist(), *(R.T @ M).tolist())

    def _apply_self_weight_loads(self, pattern_name, scale=1.0):
        """Adds self-weight loads for pattern_name into whichever OpenSees pattern is open."""
        lp = self.load_patterns[pattern_name]
        sw_mult = lp.get('sw_mult', 0.0)
        if sw_mult == 0.0:
            return
        for eid in self.elements:
            if eid not in self.elem_geom or eid not in self.split_info:
                continue
            if eid in self._np_sub_weights:
                info = self._np_sub_weights[eid]
                g = self.elem_geom[eid]
                el = self.elements[eid]
                R = g['R']
                ele_tags = self.split_info[eid]['ele_tags']
                for tag, w_base in zip(ele_tags, info['sub_w']):
                    w_len = w_base * sw_mult * scale
                    if abs(w_len) <= 1e-9:
                        continue
                    w = R @ np.array([0.0, 0.0, -w_len])
                    ops.eleLoad('-ele', tag, '-type', '-beamUniform', float(-w[2]), float(w[1]), float(w[0]))
                if g['ri'] > 0 and abs(info['w_ri'] * sw_mult * scale) > 1e-9:
                    w = R @ np.array([0.0, 0.0, -info['w_ri'] * sw_mult * scale])
                    F = w * g['ri']
                    M = np.cross(np.array([g['ri'] / 2.0, 0.0, 0.0]) + g['loc_off_i'], F)
                    ops.load(el['n1_id'], *(R.T @ F).tolist(), *(R.T @ M).tolist())
                if g['rj'] > 0 and abs(info['w_rj'] * sw_mult * scale) > 1e-9:
                    w = R @ np.array([0.0, 0.0, -info['w_rj'] * sw_mult * scale])
                    F = w * g['rj']
                    M = np.cross(np.array([-g['rj'] / 2.0, 0.0, 0.0]) + g['loc_off_j'], F)
                    ops.load(el['n2_id'], *(R.T @ F).tolist(), *(R.T @ M).tolist())
                continue
            w_len = self.element_weight_per_len.get(eid, 0.0) * sw_mult * scale
            if abs(w_len) <= 1e-9:
                continue
            R = self.elem_geom[eid]['R']
            self._apply_uniform_local(eid, R @ np.array([0.0, 0.0, -w_len]))
        for sh in self.shells:
            w_tot = sh.weight * sw_mult * scale
            if abs(w_tot) <= 1e-12:
                continue
            f = sh.nodal_forces_from_total([0.0, 0.0, -w_tot])
            m = sh.offset_moments(f)
            for k, nid in enumerate(sh.node_ids):
                ops.load(nid, *f[k].tolist(), *m[k].tolist())

    def _apply_self_weight_pattern(self, pattern_name, ts_tag, pattern_tag, scale=1.0):
        """Opens the OpenSees pattern for this OpenCivil pattern and adds self-weight
        (native: A_gross*rho*weight_mod*sw_mult*case_scale, global -Z, no projection)."""
        ops.timeSeries('Linear', ts_tag)
        ops.pattern('Plain', pattern_tag, ts_tag)
        self._apply_self_weight_loads(pattern_name, scale=scale)

    def _apply_explicit_loads(self, pattern_name, scale):
        """
        Applies NodalLoad and simple-UDL MemberLoad records (data['loads'])
        for one OpenCivil load pattern, into whichever OpenSees pattern is
        currently open (caller must already have called ops.pattern(...) --
        see run_linear_static(), which always calls
        _apply_self_weight_pattern() for the same pattern_name first).

        ============================================================
        v1.2 SCOPE (added 2026-09, see also module docstring SCOPE)
        ============================================================
        Converted:
            - nodal loads (data['loads'] type='nodal'): full support, any
              pattern/direction combo -- straight ops.load().
            - member_dist loads, SIMPLE-UDL case (constant intensity over
              the whole member -- see _is_simple_full_span_udl): full
              support, Global or Local coord, with projection.
            - member_dist loads with a genuine varying-magnitude profile
              (real trapezoids): APPROXIMATED by physically splitting the
              member into TRAPEZOID_SLICES_PER_SEGMENT-per-control-interval
              sub-elements (see _build_elements/_determine_split_points)
              and applying a constant-intensity eleLoad on each, sized to
              the profile's value at that slice's midpoint. Accuracy scales
              with TRAPEZOID_SLICES_PER_SEGMENT; not exact.
            - member_point loads (force OR moment): EXACT, not an
              approximation -- a real intermediate node is inserted at the
              load's position and ops.load() is called on it directly. A
              moment on a real shared node between two beam sub-elements
              is the textbook-correct way to apply an interior concentrated
              moment in a continuous frame FE model.

        Reason member-splitting is needed at all, confirmed empirically
        against openseespy 3.8.0 (not guessed): ElasticTimoshenkoBeam3d's
        eleLoad only implements the plain full-span '-beamUniform Wy Wz
        Wx' case. Both the partial-span/trapezoidal '-beamUniform' variant
        (aOverL/bOverL) and '-beamPoint' SILENTLY NO-OP on this element --
        OpenSees prints "load type unknown for element" to stderr (not
        raised as a Python exception) and applies zero force.

        Bug-for-bug parity with assembler.py, BY DESIGN (decided with
        Ahmed): the simple-UDL branch does NOT interpret `load_direction`
        at all (only the trapezoidal branch reads that field, matching
        assembler.py's compute_single_member_load_fef_global() exactly).
        The trapezoidal branch's Gravity sign (no forced sign) and its
        hardcoded-"Global" projection check are both replicated as-is,
        including their inconsistency with the point-load branch (which
        DOES force sign=-1 and coord='Global' for Gravity) -- same
        asymmetry that exists in the native solver itself.
        """
        for load in self.d.get('loads', []):
            if load.get('pattern') != pattern_name:
                continue
            ltype = load.get('type')
            if ltype=="ground_displacement" and self._nl_builder is not None:
                nid = load["node_id"]
                T_j = self._node_T_joint.get(nid)
                if T_j is not None:
                    g = self._rotated_support_ground.get(nid)
                    if g is not None:
                        vals = np.array([load.get(k, 0.0) for k in ("ux","uy","uz","rx","ry","rz")], dtype=float)
                        coord = str(load.get("coord", load.get("coord_system", "GLOBAL")) or "GLOBAL").strip().upper()
                        vals_loc = vals if coord == "LOCAL" else (T_j @ vals)
                        r_mask = np.asarray(self.nodes[nid].get("restraints", [False] * 6), dtype=bool)
                        vals_glob = (T_j.T @ np.where(r_mask, vals_loc, 0.0)) * scale
                        for i in range(6):
                            if abs(vals_glob[i]) > 1e-12:
                                identity = (g, i + 1)
                                if identity in self._driven:
                                    raise MechanismError("unsupported_equilibrium", f"multiple imposed displacement patterns on {identity}")
                                self._driven.add(identity)
                                ops.remove("sp", *identity)
                                ops.sp(*identity, float(vals_glob[i]))
                else:
                    for i,key in enumerate(("ux","uy","uz","rx","ry","rz")):
                        if load.get(key,0):
                            identity=(nid,i+1)
                            if identity in self._driven:
                                raise MechanismError("unsupported_equilibrium",f"multiple imposed displacement patterns on {identity}")
                            self._driven.add(identity)
                            ops.remove("sp",*identity)
                            ops.sp(*identity, float(load[key])*scale)
            if self._nl_builder and ltype in ("member_dist","member_point") and load.get("element_id") not in self.split_info:
                raise MechanismError("unsupported_equilibrium","member load has no constructed host",member=load.get("element_id"))
            if self._nl_builder and ltype=="member_dist" and not self._is_simple_full_span_udl(load):
                geometry=self.elem_geom[load["element_id"]]
                if geometry["ri"] or geometry["rj"]:
                    raise MechanismError("unsupported_equilibrium","trapezoidal load on a member with rigid end zones is unsupported",member=load["element_id"])
            if ltype == 'nodal':
                self._apply_nodal_load(load, scale)
            elif ltype == 'member_dist':
                if self._is_simple_full_span_udl(load):
                    self._apply_member_dist_load(load, scale)
                else:
                    self._apply_member_dist_trapezoidal(load, scale)
            elif ltype == 'member_point':
                self._apply_member_point_load(load, scale)
            elif ltype in ('area_uniform', 'area_gravity'):
                self._apply_area_load(load, scale)

    def _apply_area_load(self, load, scale):
        sh = self.shells_by_id.get(load.get('area_id'))
        if sh is None:
            return
        try:
            from shell_element import area_load_nodal_forces
        except ImportError:
            from core.solver.linear_static.shell_element import area_load_nodal_forces
        f = area_load_nodal_forces(sh, load, scale)
        if f is None:
            return
        m = sh.offset_moments(f)
        for k, nid in enumerate(sh.node_ids):
            ops.load(nid, *f[k].tolist(), *m[k].tolist())
                                                                         
    def _apply_nodal_load(self, load, scale):
        nid = load['node_id']
        f = np.array(
            [
                load.get('fx', 0.0) * scale, load.get('fy', 0.0) * scale, load.get('fz', 0.0) * scale,
                load.get('mx', 0.0) * scale, load.get('my', 0.0) * scale, load.get('mz', 0.0) * scale,
            ],
            dtype=float,
        )
        coord = str(load.get('coord', load.get('coord_system', 'GLOBAL')) or 'GLOBAL').strip().upper()
        T_j = self._node_T_joint.get(nid)
        if coord == 'LOCAL' and T_j is not None:
            f = T_j.T @ f
        ops.load(nid, *f.tolist())

    def _apply_member_point_load(self, load, scale):
        """Member point force/moment, native semantics (assembler.compute_single_member_load_fef_global):
        loads inside a rigid end zone are dropped; loads at the clear-span end go to the end node
        with the rigid-offset lever arm; interior loads go to a real split node."""
        eid = load.get('element_id')
        el = self.elements.get(eid)
        chain = self.split_info.get(eid)
        g = self.elem_geom.get(eid)
        if el is None or chain is None or g is None:
            return
        L_total, ri, rj = g['L_total'], g['ri'], g['rj']

        dir_str = str(load.get('dir', 'Gravity')).upper()
        coord_sys = load.get('coord', 'Global')
        idx, sign, is_loc = parse_frame_load_direction(dir_str, coord_sys, gravity_sign=-1.0)
        if idx is None:
            self.unsupported.append(
                f"member_point load on element {eid}: unrecognized direction "
                f"'{load.get('dir')}', skipped")
            return

        P_val = load.get('force', 0.0) * scale
        vec_defined = np.zeros(3)
        vec_defined[idx] = sign * P_val
        R = g['R']
        vec_global = (R.T @ vec_defined) if is_loc else vec_defined

        dist = self._point_load_t(load, L_total) * L_total
        if dist < ri - 1e-9 or dist > L_total - rj + 1e-9:
            if self._nl_builder and P_val:
                raise MechanismError("unsupported_equilibrium","member point load inside a rigid zone has no emitted load",member=eid)
            return
        vx = g['axes'][0]
        node_tag, lever = None, np.zeros(3)
        if dist <= ri + 1e-6:
            node_tag, lever = el['n1_id'], g['off_i'] + ri * vx
        elif dist >= L_total - rj - 1e-6:
            node_tag, lever = el['n2_id'], g['off_j'] - rj * vx
        else:
            node_tag = self._find_chain_node_at(chain, dist / L_total)
        if node_tag is None:
            self.unsupported.append(
                f"member_point load on element {eid} at dist={dist:.4f}: could not "
                f"locate its split node (unexpected -- please check), skipped")
            return

        if load.get('l_type', 'Force') == 'Moment':
            ops.load(node_tag, 0.0, 0.0, 0.0, *vec_global.tolist())
        else:
            m = np.cross(lever, vec_global)
            ops.load(node_tag, *vec_global.tolist(), *m.tolist())

    def _apply_member_dist_trapezoidal(self, load, scale):
        """
        Approximates a genuine trapezoidal (varying-magnitude) member_dist
        load by stepping through the sub-elements _build_elements() sliced
        out for this load and applying a constant-intensity eleLoad on
        each, sized to the profile's value at that sub-element's midpoint.
        Piecewise-constant approximation of a piecewise-linear profile --
        NOT exact (see _apply_explicit_loads docstring for why an exact
        conversion isn't possible on this element type). Direction/coord/
        projection logic is an exact port of assembler.py's
        _get_trapezoidal_fef_and_w() inner loop, bug-for-bug (decided with
        Ahmed) -- including its hardcoded-"Global" projection check
        regardless of this load's actual `coord`.
        """
        eid = load.get('element_id')
        el = self.elements.get(eid)
        chain = self.split_info.get(eid)
        if el is None or chain is None:
            return

        ni = self.nodes[el['n1_id']]
        nj = self.nodes[el['n2_id']]
        p1 = np.array([ni['x'], ni['y'], ni['z']])
        p2 = np.array([nj['x'], nj['y'], nj['z']])
        L_total = self.elem_geom[eid]['L_total']

        mags = np.array(load.get('magnitudes') or [0.0, 0.0], dtype=float) * scale
        distances = load.get('distances') or [0.0, 1.0]
        is_relative = load.get('is_relative', True)
        t_ctrl = np.array([d if is_relative else d / L_total for d in distances], dtype=float)

        dir_str = str(load.get('load_direction', 'Gravity')).upper()
        coord = load.get('coord', 'Global')
        local_1, local_2, local_3 = self.element_local_axes[eid]
        idx_dir, sign_dir, is_loc = parse_frame_load_direction(dir_str, coord, gravity_sign=1.0)

        def resolved_oc_local_at(t):
            m = float(np.interp(t, t_ctrl, mags))
            vec = np.zeros(3)
            if idx_dir is not None:
                vec[idx_dir] = sign_dir * m

            if not is_loc:
                v_oc_local = np.array([
                    np.dot(vec, local_1), np.dot(vec, local_2), np.dot(vec, local_3),
                ])
            else:
                v_oc_local = vec

            if load.get('projected', False):
                                                                                 
                v_oc_local = self._apply_projection_factor(v_oc_local, p1, p2, L_total, "Global")
            return v_oc_local

        boundaries = chain['boundaries']
        ele_tags = chain['ele_tags']
        t_lo, t_hi = float(t_ctrl[0]), float(t_ctrl[-1])
        for i in range(len(boundaries) - 1):
            t0, t1 = boundaries[i], boundaries[i + 1]
            if t1 <= t_lo + 1e-9 or t0 >= t_hi - 1e-9:
                continue                                                
            t_mid = 0.5 * (t0 + t1)
            v_oc_local = resolved_oc_local_at(t_mid)

            Wx_os = v_oc_local[0]
            Wy_os = -v_oc_local[2]
            Wz_os = v_oc_local[1]
            if abs(Wx_os) < 1e-12 and abs(Wy_os) < 1e-12 and abs(Wz_os) < 1e-12:
                continue
            ops.eleLoad('-ele', ele_tags[i], '-type', '-beamUniform', Wy_os, Wz_os, Wx_os)

    def _is_simple_full_span_udl(self, load):
        """
        True when a member_dist load is a plain, constant-intensity UDL
        covering the whole member -- i.e. safely convertible to a single
        eleLoad('-beamUniform', ...) with no member-splitting.

        IMPORTANT (found 2026-09, real-data bug): OpenCivil does NOT save
        a plain UDL as magnitudes=[0,0,0,0] with only wx/wy/wz set -- every
        member_dist load is stored as a general distances/magnitudes
        trapezoid table, so even a pure UDL shows up with `magnitudes`
        filled with the same nonzero value repeated (confirmed directly in
        OSOC.mf: wz=-5000.0 and magnitudes=[-5000.0]*4). The old check
        ("any nonzero magnitude => unsupported trapezoid") therefore
        silently dropped every real-world UDL and kept only the
        theoretical all-zero-magnitudes case, which apparently never
        occurs in practice. The correct test for "no splitting needed" is
        whether the magnitude profile is CONSTANT (flat table = disguised
        UDL) across the FULL member length -- a genuine trapezoid has
        magnitudes that actually vary between distance points.
        """
        distances = load.get('distances') or [0.0, 1.0]
        magnitudes = load.get('magnitudes') or [0.0, 0.0]
        if len(magnitudes) == 0:
            return True

        if (max(magnitudes) - min(magnitudes)) > 1e-9:
            return False                                     

        is_relative = load.get('is_relative', True)
        span_end = 1.0 if is_relative else self._elem_length(
            self.elements[load['element_id']])
        if abs(distances[0]) > 1e-6 or abs(distances[-1] - span_end) > 1e-6 * max(span_end, 1.0):
            return False                                    

        return True

    def _apply_member_dist_load(self, load, scale):
        if not self._is_simple_full_span_udl(load):
            return
        eid = load.get('element_id')
        g = self.elem_geom.get(eid)
        if g is None or eid not in self.split_info:
            return
        w_defined = np.array([load.get('wx', 0.0), load.get('wy', 0.0), load.get('wz', 0.0)]) * scale
        if not np.any(np.abs(w_defined) > 1e-12):
            return
        coord = load.get('coord', 'Global')
        R = g['R']
        w_oc_local = R @ w_defined if coord == 'Global' else w_defined
        if load.get('projected', False):
            w_oc_local = self._apply_projection_factor(w_oc_local, g['p1'], g['p2'], g['L_total'], coord)
        self._apply_uniform_local(eid, w_oc_local)

    def _apply_projection_factor(self, w_local, p1, p2, L_total, coord_system):
        """Exact port of assembler.py's _apply_projection_factor()."""
        if coord_system != 'Global':
            return w_local

        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        L_horizontal = float(np.sqrt(dx**2 + dy**2))

        if L_horizontal < 1e-9:
            return np.array([0.0, 0.0, 0.0])
        if L_total < 1e-9:
            return w_local

        proj_factor = L_horizontal / L_total
        return w_local * proj_factor

    def _elem_length(self, el):
        ni, nj = self.nodes[el['n1_id']], self.nodes[el['n2_id']]
        g = self.elem_geom.get(el['id'])
        if g is not None:
            return g['L_total']
        return float(np.linalg.norm(
            np.array([nj['x'], nj['y'], nj['z']]) - np.array([ni['x'], ni['y'], ni['z']])))

    def _apply_self_mass(self, mass_source_name):
        """Lumped mass at element end nodes, replicating
        mass_assembler.py's GlobalMassAssembler.build_mass_matrix():
        include_self_mass adds element self-mass once; include_patterns
        ADDS IT AGAIN if the listed pattern(s) are self-weight patterns
        (sw_mult != 0) -- this is a real double-count in this model's
        actual mass_sources config (MSSSRC1: both true, patterns=[DEAD],
        and DEAD's only load IS self-weight), confirmed by testing: without
        it my periods ran ~15-17% short of the real solver's; doubling
        self-weight-derived mass closed the gap to ~3-4%.

        NOTE: this replicates the *self-weight-pattern* case exactly
        (mass_assembler's _add_mass_from_net_loads() reduces to the same
        half-half nodal lumping as _add_element_self_mass() for a plain
        self-weight UDL). It does NOT replicate _add_mass_from_net_loads()
        for patterns containing explicit member/nodal loads beyond
        self-weight -- those aren't converted to mass in v1 (same
        limitation as explicit loads generally, see module docstring).
        The remaining ~3-4% gap after this fix is presumed to come from
        that function's FEF-based (not naive half-half) force distribution
        for elements with rigid end offsets, and/or the L_tor vs L_clear
        distinction in element_library.py that geomTransf's jntOffset
        doesn't replicate -- neither is fixed in v1.
        """
        req = (mass_source_name or "Default").strip() or "Default"
        ms_def = None
        sources = self.d.get('mass_sources', [])
        for ms in sources:
            if ms['name'] == req:
                ms_def = ms
                break
        if ms_def is None and req in ('Default', 'MSSSRC1') and sources:
            ms_def = sources[0]
        if ms_def is None:
            ms_def = {
                'include_self_mass': True,
                'include_patterns': False,
                'include_nodal_mass': True,
            }

        node_mass = {nid: np.zeros(6, dtype=float) for nid in self.nodes}
        for chain in self.split_info.values():
            for nid in chain['node_chain']:
                node_mass.setdefault(nid, np.zeros(6, dtype=float))

        def _lump_chain_mass(eid, total_mass, factor=1.0):
            if eid in self._np_lumped_mass:
                m_i, m_j = self._np_lumped_mass[eid]
                el = self.elements[eid]
                node_mass[el['n1_id']][:3] += m_i * factor
                node_mass[el['n2_id']][:3] += m_j * factor
                return
            chain = self.split_info[eid]
            node_chain = chain['node_chain']
            boundaries = chain['boundaries']
            for i in range(len(node_chain) - 1):
                frac = boundaries[i + 1] - boundaries[i]
                half = (total_mass * frac) / 2.0
                node_mass[node_chain[i]][:3] += half
                node_mass[node_chain[i + 1]][:3] += half

        if ms_def.get('include_self_mass', True):
            for eid in self.elements:
                if self._use_consistent_mass and eid in self._elem_dist_mass_per_len:
                    continue
                _lump_chain_mass(eid, self.element_mass_kg[eid], factor=1.0)
            for sh in self.shells:
                if sh.mass > 0.0:
                    f_m = sh.nodal_forces_from_total([0.0, 0.0, sh.mass])
                    for k, nid in enumerate(sh.node_ids):
                        node_mass[nid][:3] += abs(float(f_m[k, 2]))

        if ms_def.get('include_patterns', False):
            try:
                from shell_element import area_load_nodal_forces
            except ImportError:
                from core.solver.linear_static.shell_element import area_load_nodal_forces
            for pat_name, mult in ms_def.get('load_patterns', []):
                lp = self.load_patterns.get(pat_name)
                if not lp:
                    continue
                sw_mult = lp.get('sw_mult', 0.0)
                if sw_mult != 0.0:
                    for eid in self.elements:
                        if self._use_consistent_mass and eid in self._elem_dist_mass_per_len:
                            continue
                        _lump_chain_mass(eid, self.element_mass_kg[eid] * sw_mult * mult, factor=sw_mult * mult)
                    for sh in self.shells:
                        w_tot = sh.weight * sw_mult * mult
                        if abs(w_tot) > 1e-12:
                            f_w = sh.nodal_forces_from_total([0.0, 0.0, w_tot])
                            for k, nid in enumerate(sh.node_ids):
                                node_mass[nid][:3] += abs(float(f_w[k, 2])) / G_ACCEL
                for load in self.d.get('loads', []):
                    if load.get('pattern') != pat_name:
                        continue
                    if load.get('type') not in ('area_uniform', 'area_gravity'):
                        continue
                    sh = self.shells_by_id.get(load.get('area_id'))
                    if sh is None:
                        continue
                    f_a = area_load_nodal_forces(sh, load, mult)
                    if f_a is not None:
                        for k, nid in enumerate(sh.node_ids):
                            fz_abs = abs(float(f_a[k, 2]))
                            if fz_abs > 1e-12:
                                node_mass[nid][:3] += fz_abs / G_ACCEL

        if self._use_consistent_mass:
            for eid, m_len in self._elem_dist_mass_per_len.items():
                g = self.elem_geom.get(eid)
                if not g or m_len <= 0.0:
                    continue
                el = self.elements[eid]
                if g.get('ri', 0.0) > 0.0:
                    node_mass[el['n1_id']][:3] += m_len * g['ri']
                if g.get('rj', 0.0) > 0.0:
                    node_mass[el['n2_id']][:3] += m_len * g['rj']

        if ms_def.get('include_nodal_mass', True):
            for nid, n in self.nodes.items():
                raw_mass = n.get('mass')
                if raw_mass:
                    node_mass[nid] += np.asarray(raw_mass, dtype=float)

        nonzero = [float(v) for m6 in node_mass.values() for v in m6 if v > 1e-10]
        if not nonzero and self._use_consistent_mass and self._elem_dist_mass_per_len:
            nonzero = [
                float(m_len * self.elem_geom[eid]['L_clear'])
                for eid, m_len in self._elem_dist_mass_per_len.items()
                if eid in self.elem_geom and m_len > 1e-10 and self.elem_geom[eid]['L_clear'] > 1e-9
            ]
        reg_mass = (min(nonzero) * 1e-6) if nonzero else 1e-6
        for nid, m6 in node_mass.items():
            ops.mass(nid, *[float(v) if v > 0.0 else reg_mass for v in m6])

        for master_tag in self.diaphragm_master_nodes.values():
            if master_tag not in node_mass:
                ops.mass(master_tag, reg_mass, reg_mass, reg_mass, reg_mass, reg_mass, reg_mass)

    NL_DEFAULT_BLOCK = {
        "test_type": "NormDispIncr", "tolerance": 1e-6, "max_iter": 50,
        "algorithm": "Newton", "step_size": 0.001,
        "path_mode": "Single Target", "disp_history": [],
        "n_int_pts": 5, "fiber_size_ratio": 16,
        "fiber_mesh_mode": "grid", "strip_bending_depth": "local3",
        "integration": "Lobatto", "hinge_length": 0.0, "safety_check": True,
        "member_options": {}, "hinge_end": "Supported", "hinge_interior_points": 2,
        "shear_spring": None, "slip_concrete": "stiff",
        "relax_on_fail": True, "relax_ceiling": 1e-5,
        "slip_R": 0.5, "slip_b": 0.3, "slip_sy_mult": 1.0, "slip_su_mult": 35.0,
    }
    NL_FULL_LOAD_STEPS = 10
    NL_MAX_TOTAL_STEPS = 200000
    NL_MAX_CUTBACK_DEPTH = 6

    def enable_nonlinear(self, transf_kind="Linear", fiber_size_ratio=16, n_int_pts=5,
                         hinge="lobatto", hinge_lp=None, bar_slip=None, slip_R=0.5,
                         slip_sy_mult=1.0, slip_su_mult=35.0, slip_b=0.3,
                         shear_spring=None, slip_concrete="stiff",
                         fiber_mesh_mode="grid", strip_bending_depth="local3",
                         member_options=None, hinge_end="Supported", hinge_interior_points=2):
                                                                                                             
        """Call BEFORE build_model(). Frame elements whose section carries
        reinforcement + nonlinear material data become forceBeamColumn
        elements on fiber sections (os_nonlinear.py); everything else stays
        elastic and a warning is recorded in self.unsupported."""
        try:
            from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
        except ImportError:
            from os_nonlinear import NonlinearSectionBuilder
        self._transf_kind = transf_kind
        if type(n_int_pts) is not int or not 2 <= n_int_pts <= 10:
            raise MechanismError("invalid_integration","OpenSees Lobatto station count must be an integer from 2 to 10",member=list(self.elements))
        self._nl_builder = NonlinearSectionBuilder(
            self.d, ops=ops, fiber_size_ratio=int(fiber_size_ratio), n_int_pts=int(n_int_pts),
            fiber_mesh_mode=fiber_mesh_mode, strip_bending_depth=strip_bending_depth)
        self._nl_builder.preflight_confinement()
        self._nl_builder.slip_R = float(slip_R)
        self._nl_builder.slip_sy_mult = float(slip_sy_mult)                                                        
        self._nl_builder.slip_su_mult = float(slip_su_mult)
        self._nl_builder.slip_b = float(slip_b)
        self._nl_builder.slip_concrete = str(slip_concrete)
        self._nl_builder.shear_spring = dict(shear_spring) if shear_spring else None                                     
        self._nl_shear = bool(shear_spring)
        try:
            self._nl_hinge = canonical(hinge)
        except ValueError as exc:
            raise MechanismError("invalid_integration",str(exc),member=list(self.elements)) from exc
        self._member_options = member_options or {}
        if not isinstance(self._member_options,dict) or set(map(str,self._member_options))-set(map(str,self.elements)):
            raise MechanismError("unsupported_mechanism","unknown member in OpenSees member assignments")
        connections = connection_settings(dict(member_options=self._member_options, **({"bar_slip":bar_slip} if bar_slip is not None else {})))
        self._member_options = connections["member_options"]
        for eid, member in self.elements.items():
            name = member.get("sec_name")
            section = self._nl_builder.sections.get(name) or {}
            material = self._nl_builder.materials.get((section.get("reinforcement") or {}).get("long_bar_material")) or {}
            if material.get("fu") == 0:
                self._nl_builder.plan_section(name)
                opt = self._member_options.get(str(eid), self._member_options.get(eid, {}))
                if assigned_ends(opt):
                    raise MechanismError("unsupported_mechanism", "Bond_SP01 requires reported longitudinal bar ultimate strength (fu)", member=eid)
        self._hinge_end = hinge_end
        self._interior = hinge_interior_points
        self.bond_receipts = []
        if connections.get("bar_slip"):
            raise MechanismError("unsupported_mechanism","This case requested Bond_SP01 without specifying a connection. Review Member assignments: assign a frame end and its footing/joint data, or confirm that no ends have bar slip.")
        if any(assigned_ends(opt) for opt in self._member_options.values()) and slip_concrete not in ("stiff","scaled","full"):
            raise MechanismError("unsupported_mechanism","unknown concrete slip-section law")
        self._nl_hinge_lp = hinge_lp
        self.slip_elements = []
        self.spring_nodes = []                                                                          
        self.nl_elements = []

    def configure_nonlinear(self, kind, block):
        b = {**self.NL_DEFAULT_BLOCK, **block}
        self.enable_nonlinear(kind, b["fiber_size_ratio"], b["n_int_pts"], hinge=b["integration"],
            hinge_lp=b["hinge_length"], bar_slip=b.get("bar_slip"), shear_spring=b["shear_spring"],
            slip_concrete=b["slip_concrete"], slip_R=b["slip_R"], slip_b=b["slip_b"],
            slip_sy_mult=b["slip_sy_mult"], slip_su_mult=b["slip_su_mult"],
            fiber_mesh_mode=b["fiber_mesh_mode"], strip_bending_depth=b["strip_bending_depth"],
            member_options=b["member_options"], hinge_end=b["hinge_end"], hinge_interior_points=b["hinge_interior_points"])

    def _member_ends(self, ni, nj, sec, opt):
        eid = self._member_id
        el = self.elements[eid]
        assignments = assigned_ends(opt)
        if set(assignments)-{"I","J"}:
            raise ValueError("end assignment must be I or J")
        result, slip_ends = [ni,nj], []
        x, _, z = self._cur_local_axes
        for k,end in enumerate(("I","J")):
            node = el[("n1_id","n2_id")[k]]
            if result[k] != self._member_beam_nodes[k]:
                continue
            slip = end in assignments
            fixed = all(self.nodes[node].get("restraints",[False]*6)[:3])
            other = el[("n2_id","n1_id")[k]]
            shear = self._nl_shear and fixed and not all(self.nodes[other].get("restraints",[False]*6)[:3])
            if not (slip or shear): continue
            if any(el.get("rel_"+end.lower(),[])) or result[k]!=node or node in self._diaph_slave_ids:
                raise ValueError(f"end {end}: a series spring at a release, rigid offset or diaphragm slave is unsupported")
            cur = node
            rec = {"support":node,"slip":None,"shear":None}
            for mode,enabled in (("slip",slip),("shear",shear)):
                if not enabled: continue
                new = self._next_free_node_tag; self._next_free_node_tag+=1
                ops.node(new,*ops.nodeCoord(cur))
                # The coincident bond interface supplies all six components; its retained end
                # may have the usual SPs that suppress motion outside the active plane.
                if mode!="slip" and not all(self.active_dofs):
                    ops.fix(new,*[int(not d) for d in self.active_dofs])
                if mode=="slip":
                    mask=[r for active,r in zip(self.active_dofs,self.nodes[node].get("restraints",[False]*6)) if active]
                    if any(n==node for n,_ in self.imposed):
                        raise ValueError("bond gauge retained nodes with imposed support movement are unsupported")
                    if not mask or (any(mask) and not all(mask)):
                        raise ValueError("bar slip at a joint with mixed restraints in active directions is unsupported by the unit-gauge interface")
                etag=self._next_free_ele_tag; self._next_free_ele_tag+=1
                # Local x always follows member I to J: reverse connectivity at J.
                a,b=(cur,new) if k==0 else (new,cur)
                if mode=="slip":
                    record=self._nl_builder.add_slip_spring(self,etag,a,b,sec,self._cur_local_axes,assignments[end])
                    self.bond_receipts.append(dict(member=eid,end=end,**record))
                    slip_ends.append(end)
                elif not self._nl_builder.add_shear_spring(etag,a,b,sec,self._cur_L,(*x,*(-z))):
                    raise ValueError(f"end {end}: requested shear spring could not be emitted")
                self.slip_elements.append(etag)
                rec[mode]=new
                cur=new
            result[k]=cur
            self.spring_nodes.append(rec)
        return *result,slip_ends

    def _emit_beam(self, tag, ni, nj, E, G, A, J, I33, I22, As3, As2, transf_tag, sec_name):
        axes=self._cur_local_axes
        self.segment_axes[tag]=axes
        builder=self._nl_builder
        if builder is not None:
            eid=self._member_id
            el=self.elements[eid]
            opt=self._member_options.get(str(eid),self._member_options.get(eid,{}))
            try:
                requested=canonical(opt.get("integration",self._nl_hinge))
                allow_signed = signed_hinge_option(opt)
            except (AttributeError,ValueError) as exc:
                raise MechanismError("invalid_integration",str(exc),member=eid,element=tag) from exc
            ends=assigned_ends(opt)
            section=builder.sections.get(sec_name) or {}
            try:
                plan=builder.plan_section(sec_name)
                if plan is None and (ends or opt.get("integration")=="CantileverRadau"):
                    raise MechanismError("unsupported_mechanism","assigned member mechanism requires a convertible fiber section",member=eid,element=tag)
            except Exception as exc:
                from core.opensees_port.os_nonlinear import ConfinementError, MissingUltimateStrengthError
                nl=(self.materials.get(section.get("mat_name"),{}).get("nonlinear") or {})
                if (ends or requested=="CantileverRadau" or isinstance(exc,(ConfinementError,MissingUltimateStrengthError))
                    or nl.get("os_confinement_model","Mander")!="Mander" or nl.get("os_concrete_model")=="ConfinementEnvelope"):
                    raise
                plan=None
                self.unsupported.append(f"member {eid}: fiber section unavailable: {exc}")
            if plan is not None:
                initial_i,initial_j=(np.asarray(ops.nodeCoord(n),dtype=float) for n in (ni,nj))
                if getattr(self,"_use_installation_chord", False):
                    # A newly activated beam's transformation references the committed installation chord.
                    initial_i = initial_i + np.asarray(ops.nodeDisp(ni)[:3])
                    initial_j = initial_j + np.asarray(ops.nodeDisp(nj)[:3])
                L=float(np.linalg.norm(initial_j-initial_i))
                nodes=[el["n1_id"],el["n2_id"]]
                at=[ni==self._member_beam_nodes[0],nj==self._member_beam_nodes[1]]
                rule=requested; end=None; root_node=None; physical_span=self._cur_L
                try:
                    if requested=="CantileverRadau":
                        end,root_node,physical_span=self._cantilever_end(el,opt.get("hinge_end",self._hinge_end))
                        k=("I","J").index(end)
                        if nodes[k]!=root_node or not at[k]: rule="Lobatto"
                    ni_eff,nj_eff,slip=self._member_ends(ni,nj,sec_name,opt)
                except Exception as exc:
                    raise MechanismError("unsupported_mechanism",str(exc),member=eid,element=tag) from exc
                lens=[0.,0.]
                try:
                    user_lp=float(opt.get("hinge_length",self._nl_hinge_lp) or 0.) if rule!="Lobatto" else 0.
                    span=float(opt.get("shear_span_m",physical_span)) if end else physical_span
                except (TypeError,ValueError) as exc:
                    raise MechanismError("invalid_integration","hinge length and shear span must be numeric metres",member=eid,element=tag) from exc
                if not np.isfinite(user_lp) or user_lp<0 or not np.isfinite(span) or span<=0:
                    raise MechanismError("invalid_integration","invalid hinge length or shear span",member=eid,element=tag)
                mode="distributed"
                if rule!="Lobatto":
                    for k,side in enumerate(("I","J")):
                        if end and side!=end: continue
                        if user_lp:
                            lens[k]=user_lp; mode="explicit"
                        elif plan.slip:
                            from core.opensees_port.os_nonlinear import hinge_length
                            bar=plan.slip
                            lens[k]=hinge_length(span if end else L,bar["fy"],bar["fu"])
                            if side not in slip: lens[k]+=.022*bar["fy"]/1e6*bar["db"]
                            mode="empirical"
                        elif end:
                            raise MechanismError("invalid_integration","empirical single hinge needs bar diameter and fy/fu or an explicit length",member=eid,element=tag)
                        else:
                            lens[k]=.08*L; mode="existing 0.08L convention: fu missing"
                rec=dict(member=eid,element=tag,member_nodes=nodes,segment_nodes=[ni_eff,nj_eff],
                         local_x=axes[0].tolist(),requested_rule=requested,emitted_rule=rule,
                         supported_end=end,physical_support_node=root_node,physical_span_m=physical_span,segment_length_m=L,member_clear_length_m=self._cur_L,
                         segment_origin_m=initial_i.tolist(),shear_span_m=span,hinge_lengths_m=lens,
                         hinge_length_source=mode,length_evidence=opt.get("length_source"),separate_slip_ends=slip)
                if allow_signed and rule == "HingeRadau":
                    rec["allow_signed_hinge_radau"] = True
                if emit_fiber(builder,tag,ni_eff,nj_eff,transf_tag,sec_name,axes,rec,opt.get("hinge_interior_points",self._interior)):
                    self.nl_elements.append(tag)
                    return
            if section.get("reinforcement"): self.unsupported.append(f"member {eid} (section '{sec_name}'): no convertible fiber section; kept elastic")
        if self._transf_kind != "Linear" and self.load_cases.get(self.case_name, {}).get("type") == "Time History":
            # ElasticTimoshenkoBeam uses a fixed local basis. A shear-flexible
            # elastic section in forceBeamColumn honors the requested geometric transformation.
            from core.opensees_port.os_th_input import geometric_elastic_beam
            geometric_elastic_beam(self, tag, ni, nj, transf_tag, E, A, I22, I33, G, J, As3, As2)
            return
        m_len = (
            float(self._elem_dist_mass_per_len.get(self._member_id, 0.0))
            if getattr(self, '_use_consistent_mass', False) else 0.0
        )
        if m_len > 0.0:
            g_cur = self.elem_geom.get(self._member_id) or {}
            sp_cur = g_cur.get('props') or {}
            if sp_cur.get('As2', 1.0) <= 0.0 and sp_cur.get('As3', 1.0) <= 0.0:
                ops.element('elasticBeamColumn', tag, ni, nj, A, E, G, J, I33, I22, transf_tag,
                            '-mass', m_len, '-cMass')
            else:
                ops.element('ElasticTimoshenkoBeam', tag, ni, nj, E, G, A, J, I33, I22,
                            As3, As2, transf_tag, '-mass', m_len, '-cMass')
        else:
            ops.element('ElasticTimoshenkoBeam', tag, ni, nj, E, G, A, J, I33, I22, As3, As2, transf_tag)

    def _cantilever_end(self, el, selection):
        from core.opensees_port.os_integration import cantilever_end
        return cantilever_end(el, selection, self.nodes, self.elements, self.active_dofs, self._cur_L)

    def rigid_slave_tags(self):
        return {a for lst in self.rigid_slaves.values() for a in lst}

    def is_ground_node(self, tag):
        return tag in self._ground_nodes

    def _node_reaction(self, nid):
        """6-vector support reaction at a node, including the force carried to it through rigid-link and
        rigid-diaphragm slaves (ops.nodeReaction alone only reports the node's own element forces; a
        slave's residual is forwarded to its retained node by the MP constraint)."""
        r = np.array([float(v) for v in ops.nodeReaction(nid)])
        c0 = np.array(ops.nodeCoord(nid), dtype=float)
        for a in self.rigid_slaves.get(nid, []):
            fa = np.array([float(v) for v in ops.nodeReaction(a)])
            rr = np.array(ops.nodeCoord(a), dtype=float) - c0
            r[:3] += fa[:3]
            r[3:] += fa[3:] + np.cross(rr, fa[:3])
        for b, dofs in self.eq_slaves.get(nid, []):
            fb = np.array([float(v) for v in ops.nodeReaction(b)])
            for d in dofs:
                r[d] += fb[d]
        if nid in self.diaphragm_slave_map:
            axis, slaves = self.diaphragm_slave_map[nid]
            p1, p2, rot = {'Z': (0, 1, 5), 'X': (1, 2, 3), 'Y': (2, 0, 4)}[axis]
            constrained = self.diaphragm_constrained_dofs.get(nid, (p1, p2, rot))
            if constrained == (p1, p2, rot):
                for sid in slaves:
                    fs = np.array([float(v) for v in ops.nodeReaction(sid)])
                    cs = np.array(ops.nodeCoord(sid), dtype=float)
                    d1, d2 = cs[p1] - c0[p1], cs[p2] - c0[p2]
                    r[p1] += fs[p1]
                    r[p2] += fs[p2]
                    r[rot] += fs[rot] - d2 * fs[p1] + d1 * fs[p2]
            else:
                for sid in slaves:
                    fs = np.array([float(v) for v in ops.nodeReaction(sid)])
                    for d in constrained:
                        r[d] += fs[d]
        return r

    @staticmethod
    def _dof_index(label):
        """'U1'..'U3' -> 1..3, 'R1'..'R3' -> 4..6 (OpenSees 1-based DOF)."""
        s = str(label).strip().upper()
        n = int(s[-1])
        return n + (3 if s.startswith('R') else 0)

    def _support_reaction_global(self, nid):
        """Global 6-vector support reaction at physical node nid (including rotated ground node if any)."""
        r = self._node_reaction(nid)
        g = self._rotated_support_ground.get(nid)
        if g is not None:
            r = r + np.array([float(v) for v in ops.nodeReaction(g)])
        return r

    def _base_reaction_vec(self):
        """[Fx,Fy,Fz,Mx,My,Mz] summed over restrained nodes about the global origin
        (same moment-transfer formula as get_results_dict)."""
        ops.reactions()
        sx = [0.0] * 6
        for nid, n in self.nodes.items():
            if not any(n.get('restraints', [False] * 6)):
                continue
            fx, fy, fz, mx, my, mz = [float(v) for v in self._support_reaction_global(nid)]
            x, y, z = n['x'], n['y'], n['z']
            sx[0] += fx; sx[1] += fy; sx[2] += fz
            sx[3] += mx + (y * fz - z * fy)
            sx[4] += my + (z * fx - x * fz)
            sx[5] += mz + (x * fy - y * fx)
        return sx

    def _setup_solution(self, blk):
        ops.wipeAnalysis()
        ops.system('BandGeneral')
        ops.numberer('RCM')
        ops.constraints('Transformation')
        ops.test(str(blk['test_type']), float(blk['tolerance']), int(blk['max_iter']))
        self._test = (str(blk['test_type']), float(blk['tolerance']), int(blk['max_iter']))
        self._relax_on = bool(blk.get('relax_on_fail', True))
        self._relax_ceil = float(blk.get('relax_ceiling', self.NL_RELAX_CEIL) or self.NL_RELAX_CEIL)
        self._primary_alg = str(blk['algorithm'])
        try:
            ops.algorithm(self._primary_alg)
        except Exception:
            self._primary_alg = 'Newton'
            ops.algorithm('Newton')
        ops.integrator('LoadControl', 1.0)                                                
        ops.analysis('Static')

    def _restore_primary_alg(self):
        try:
            ops.algorithm(self._primary_alg)
        except Exception:
            ops.algorithm('Newton')

    def _set_test(self, cap=None):
        t, tol, mi = self._test
        ops.test(t, tol, mi if cap is None else min(mi, cap))

    NL_RELAX_MULTS = (1e2, 1e4, 1e6)                                                                    
    NL_LADDER_DEPTH = 4                                                                                     
    NL_RELAX_CEIL = 1e-5                                                                    

    def _last_resort(self, size, analyze_step=None):
        """Smallest-increment step that still failed. Try (1) other algorithms with a real
        iteration budget, then (2) the same algorithms with a progressively relaxed tolerance.
        A step accepted at a relaxed tolerance is recorded in self._relaxed so the run can
        report it as approximate. Returns 0 on success, last OpenSees status otherwise."""
        if analyze_step is None:
            analyze_step = lambda _: ops.analyze(1)  # static integrator owns the increment
        perf = self._perf
        t, tol, mi = self._test
        strict_algs = [("ModifiedNewton", "-initial"), ("KrylovNewton",), ("NewtonLineSearch",), ("Broyden", 8)]
        relaxed_algs = [("Newton",), ("NewtonLineSearch",)]
        tols = [tol]
        ceil = max(tol, getattr(self, "_relax_ceil", self.NL_RELAX_CEIL))\
            if t in ("NormDispIncr", "EnergyIncr") else tol * 1e4
        if getattr(self, "_relax_on", True):
            for m in self.NL_RELAX_MULTS:
                v = min(tol * m, ceil)
                if v > tols[-1]:
                    tols.append(v)
        ok = -1
        try:
            for li, tv in enumerate(tols):
                ops.test(t, tv, 100 if li == 0 else 50)
                for a in (strict_algs if li == 0 else relaxed_algs):
                    try:
                        ops.algorithm(*a)
                    except Exception:
                        continue
                    ok = analyze_step(size)
                    perf["analyze_n"] += 1
                    if hasattr(self,"recovery"):
                        self.recovery.append(dict(case=self.active_case,size=size,algorithm=list(a),test=t,tolerance=tv,status=int(ok)))
                    if ok == 0:
                        if tv > tol:
                            self._relaxed.append({"cmd": float(getattr(self, "_cur_cmd", 0.0)),
                                                  "tol": tv, "alg": a[0]})
                        return 0
        finally:
            ops.test(t, tol, mi)
            self._restore_primary_alg()
        return ok

    def _robust_step(self, set_integrator, size, on_ok, depth=0, analyze_step=None):
        """One increment of `size`. On failure the increment is halved (up to
        NL_MAX_CUTBACK_DEPTH times) -- cheap, and usually enough. The alternative
        algorithms are only tried at the smallest increment, as a last resort, so a
        stuck step no longer costs 4 full iteration limits at every cutback level.
        Cutback attempts are capped at 50 iterations (a converging Newton step does not
        need more). Returns 0 on success, non-zero OpenSees status on failure."""
        if analyze_step is None:
            analyze_step = lambda _: ops.analyze(1)  # static integrator owns the increment
        perf = self._perf
        set_integrator(size)
        if depth > 0:
            self._set_test(50)
        t0 = time.perf_counter()
        ok = analyze_step(size)
        perf["analyze_n"] += 1
        if ok or depth:
            if hasattr(self,"recovery"):
                self.recovery.append(dict(case=getattr(self,"active_case",None),cutback_depth=depth,size=size,primary_status=int(ok),algorithm=self._primary_alg))
        if ok != 0:
            perf["fail_n"] += 1
            if self._primary_alg != "Newton":
                                                                                                     
                try:
                    ops.algorithm("Newton")
                    self._set_test(50)
                    ok = analyze_step(size)
                    perf["analyze_n"] += 1
                finally:
                    self._restore_primary_alg()
                    self._set_test(50 if depth > 0 else None)
            if ok != 0 and depth >= self.NL_LADDER_DEPTH:
                ok = self._last_resort(size, analyze_step)
        perf["analyze_s"] += time.perf_counter() - t0
        if depth > 0:
            self._set_test()
        if ok == 0:
            return on_ok(size) or 0
        if depth >= self.NL_MAX_CUTBACK_DEPTH:
            return ok
        half = size / 2.0
        r = self._robust_step(set_integrator, half, on_ok, depth + 1, analyze_step)
        if r != 0:
            return r
        return self._robust_step(set_integrator, half, on_ok, depth + 1, analyze_step)

    def run_nonlinear_static_chain(self, chain, progress_callback=None, want_states=False, max_states=0):
        """Runs the cases in `chain` in order inside ONE OpenSees domain, so every
        case starts from the stressed state the previous one ended in (loadConst
        between cases = 'stiffness at end of nonlinear case').
        Returns an info dict describing the LAST case."""
        try:
            from error_definitions import SolverException
        except ModuleNotFoundError:
            from core.solver.linear_static.error_definitions import SolverException
        if progress_callback is None:
            def progress_callback(msg, pct):
                pass
        progress_callback = _opensees_progress(progress_callback)
        watchdog_event = getattr(progress_callback, "watchdog_event", None)
        info = {"history": None, "states": [], "failed": None, "steps": 0,
                "control_node": None, "control_dof": None}
        self.recovery=[]
        self._driven = set()
        balance=StaticBalance(self,ops)
        info["equilibrium"]=balance.report
        info["verified_cases"]=[]
        self._relaxed = []
        self._perf = {"analyze_n": 0, "analyze_s": 0.0, "fail_n": 0, "capture_n": 0, "capture_s": 0.0,
                      "t_start": time.perf_counter()}
        from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder
        hinge_recorder = OpenSeesHingeRecorder(self, ops)
        self._hinge_recorder = hinge_recorder
        monitor = {"m": None}
        info["hinge_states"] = {}
        info["hinge_sections"] = hinge_recorder.sections
        info["hinge_warnings"] = hinge_recorder.warnings
        info["hinge_history"] = hinge_recorder.history                                                           

        prog = {"n": 0, "frac": 0.0, "saved_n": None, "hinge_n": None, "stride": 1, "hstride": 1}
        HINGE_MAX_SAVES = 150                                                                             

        def _set_strides(total):
            ss = 1 if max_states <= 0 else max(1, int(np.ceil(total / max(1, max_states - 2))))
            hs = max(1, int(np.ceil(total / HINGE_MAX_SAVES)))
            prog["stride"] = ss
            prog["hstride"] = ss * int(np.ceil(hs / ss))                                            

        def _save_state(hinge=True):
            _t = time.perf_counter()
            if hinge:
                info["hinge_states"] = hinge_recorder.capture(prog["n"])
                prog["hinge_n"] = prog["n"]
                self._perf["capture_n"] += 1
            prog["saved_n"] = prog["n"]
            if want_states:
                info["states"].append(self._capture_state(
                    prog["n"], prog["frac"], info["hinge_states"] if hinge else None))
            self._perf["capture_s"] += time.perf_counter() - _t

        def _tick(n, frac):
            prog["n"], prog["frac"] = n, frac
            if want_states:
                hinge_recorder.capture_light(n)                                                                   
            if want_states and n % prog["stride"] == 0:
                _save_state(hinge=(n % prog["hstride"] == 0))

        def _finish():
                                                                      
            if prog["saved_n"] != prog["n"]:
                _save_state(hinge=True)
            elif prog["hinge_n"] != prog["n"]:
                                                                                                  
                info["hinge_states"] = hinge_recorder.capture(prog["n"])
                prog["hinge_n"] = prog["n"]
                if want_states and info["states"]:
                    info["states"][-1]["hinge_states"] = info["hinge_states"]
            pf = self._perf
            total = time.perf_counter() - pf["t_start"]
            progress_callback(
                f"  [timing] total {total:.1f}s | OpenSees analyze {pf['analyze_s']:.1f}s in {pf['analyze_n']} calls "
                f"({pf['fail_n']} failed) | hinge/state capture {pf['capture_s']:.1f}s in {pf['capture_n']} saves | "
                f"other (python per-step work) {max(0.0, total - pf['analyze_s'] - pf['capture_s']):.1f}s", 91)
        ts_tag, pat_tag = 1, 1
        n_cases = len(chain)

        for ci, name in enumerate(chain):
            self.active_case=name
            case_start_count=balance.report["checked_increments"]
            lc = self.load_cases[name]
            nlp = lc.get('nl_params') or {}
            blk = dict(self.NL_DEFAULT_BLOCK)
            blk.update(lc.get('opensees') or {})
            is_last = (ci == n_cases - 1)
            load_app = nlp.get('load_application', lc.get('load_application', 'Full Load'))
            base_pct = 20 + 70 * ci / n_cases
            span_pct = 70 / n_cases

            def target_reached(index, total, *, display=False):
                pct = base_pct + span_pct * index / total
                message = f"Case '{name}': target {index}/{total} reached" if display else None
                if watchdog_event:
                    watchdog_event("target", ci, index, total, message, pct)
                    if is_last and index == total:
                        watchdog_event("finalizing", ci, index, total, "Finalizing OpenSees results...", 91)
                elif message:
                    progress_callback(message, pct)

            for pat_name, mult in lc.get('loads', []):
                if mult == 0:
                    continue
                if pat_name not in self.load_patterns:
                    raise MechanismError("unsupported_equilibrium",f"unknown load pattern {pat_name}",case=name)
                self._apply_self_weight_pattern(pat_name, ts_tag, pat_tag, mult)
                self._apply_explicit_loads(pat_name, mult)
                ts_tag += 1
                pat_tag += 1

            if self.unsupported:
                raise MechanismError("unsupported_equilibrium","load or structural conversion needs review: "+"; ".join(self.unsupported),case=name)
            def prepare_balance():
                try:
                    balance.prepare()
                except Exception as exc:
                    raise MechanismError("unsupported_equilibrium",str(exc),case=name) from exc

            if is_last:
                                                                         
                prog.update(n=0, frac=0.0, saved_n=None, hinge_n=None)
                if want_states:
                    _save_state()

            if load_app != 'Displacement Control':
                lam_steps = max(1, int(blk.get('load_steps', self.NL_FULL_LOAD_STEPS) or self.NL_FULL_LOAD_STEPS))
                if str(blk.get('load_path_mode', 'Monotonic')) == 'History Table' and blk.get('load_history'):
                    lam_targets = [float(v) for v in blk['load_history']]
                else:
                    lam_targets = [1.0]
                lam_total = load_factor_step_count(lam_targets, lam_steps)
                if lam_total > self.NL_MAX_TOTAL_STEPS:
                    raise SolverException(
                        "E104", f"Case '{name}': load path needs {lam_total} steps at {lam_steps} per unit load "
                                f"factor (limit {self.NL_MAX_TOTAL_STEPS}). Reduce the load steps.")
                if is_last:
                    _set_strides(lam_total)
                progress_callback(f"Case '{name}': load control, {len(lam_targets)} target(s), {lam_total} steps...", base_pct)
                if watchdog_event:
                    watchdog_event("targets", ci, 0, len(lam_targets))
                self._setup_solution(blk)
                set_int = lambda size: ops.integrator('LoadControl', size)
                accepted = {"n": 0, "fraction": 0.0}

                prepare_balance()
                def on_load_ok(size):
                    _,failure=balance.increment(case=name,target_index=ti+1,target=tgt,target_units="load factor",increment=accepted["n"]+1)
                    if failure:
                        info["failed"]=failure
                        return -99
                    accepted["n"] += 1
                    accepted["fraction"] += size                                                                       
                    info["steps"] += 1
                    if is_last:
                        _tick(accepted["n"], accepted["fraction"])

                lam_cur, k = 0.0, 0
                for ti, tgt in enumerate(lam_targets):
                    delta = tgt - lam_cur
                    if abs(delta) <= 1e-15:
                        if watchdog_event:
                            target_reached(ti + 1, len(lam_targets))
                        continue
                    n = max(1, int(np.ceil(abs(delta) * lam_steps - 1e-9)))
                    dlam = delta / n
                    for _ in range(n):
                        r = self._robust_step(set_int, dlam, on_load_ok)
                        k += 1
                        if r != 0:
                            if info["failed"]: return info
                            if is_last:
                                info["failed"] = {"case": name, "step": k, "status": int(r), "target_index": ti + 1}
                                _finish()
                                return info
                            info["failed"]={"case":name,"step":k,"status":int(r),"target_index":ti+1}
                            return info
                    lam_cur = tgt
                    if watchdog_event:
                        target_reached(ti + 1, len(lam_targets))
            else:
                node = nlp.get('disp_control_node_id')
                if node is None:
                    raise SolverException(
                        "E104", f"Load Case '{name}' is set to Displacement Control but no monitored "
                                f"joint is defined.")
                node = int(node)
                if node not in self.nodes:
                    raise SolverException("E104", f"Case '{name}': monitored joint {node} does not exist.")
                dof = self._dof_index(nlp.get('disp_control_dof', 'U1'))

                if dof>3 and self._transf_kind!="Linear":
                    raise MechanismError("unsupported_equilibrium","finite-rotation global moment balance is not available for rotational control",case=name)
                if not lc.get('loads'):
                                                                                                
                    ops.timeSeries('Linear', ts_tag)
                    ops.pattern('Plain', pat_tag, ts_tag)
                    unit = [0.0] * 6
                    unit[dof - 1] = 1.0
                    ops.load(node, *unit)
                    ts_tag += 1
                    pat_tag += 1

                if str(blk['path_mode']) == 'History Table':
                    targets = [float(v) for v in blk['disp_history']]
                    if not targets:
                        raise SolverException("E104", f"Case '{name}': History Table path is empty.")
                else:
                    targets = [float(nlp.get('disp_control_magnitude', lc.get('disp_control_magnitude', 0.1)))]
                step = float(blk['step_size'])
                if step <= 0.0:
                    raise SolverException("E104", f"Case '{name}': step size must be positive.")

                initial_u=float(ops.nodeDisp(node,dof))
                cur = initial_u
                total = 0
                for t in targets:
                    total += max(1, int(np.ceil(abs(t - cur) / step - 1e-9))) if abs(t - cur) > 1e-15 else 0
                    cur = t
                if total > self.NL_MAX_TOTAL_STEPS:
                    raise SolverException(
                        "E104", f"Case '{name}': displacement path needs {total} steps at step size "
                                f"{step:g} m (limit {self.NL_MAX_TOTAL_STEPS}). Increase the step size.")

                if is_last:
                    _set_strides(total)
                self._setup_solution(blk)
                hist = {"u": [], "base": []}
                done = {"n": 0}
                state = {"cmd": initial_u}

                def on_ok(size, node=node, dof=dof, hist=hist, done=done, state=state, total=total):
                    base,failure=balance.increment(case=name,target_index=k+1,target=t,target_units="m" if dof<=3 else "rad",
                        increment=done["n"]+1,commanded_disp=float(ops.nodeDisp(node,dof)))
                    if failure:
                        info["failed"]=failure
                        return -99
                    state["cmd"] += size
                    done["n"] += 1
                    hist["u"].append(float(ops.nodeDisp(node, dof)))
                    hist["base"].append(base)
                    if is_last and monitor["m"] is not None:
                        monitor["m"].capture(done["n"], hist["u"][-1], hist["base"][-1])
                    if is_last:
                        _tick(done["n"], min(1.0, done["n"] / max(total, 1)))
                set_int = lambda size, node=node, dof=dof: ops.integrator('DisplacementControl', node, dof, size)
                progress_callback(f"Case '{name}': displacement control on joint {node}, "
                                  f"{len(targets)} target(s), ~{total} steps...", base_pct)
                if watchdog_event:
                    watchdog_event("targets", ci, 0, len(targets))
                info["control_node"], info["control_dof"] = node, dof
                if is_last and dof <= 3:
                    try:
                        from core.opensees_port.os_drift_events import DriftEventMonitor
                    except ImportError:
                        from os_drift_events import DriftEventMonitor
                    try:
                        monitor["m"] = DriftEventMonitor(self, ops, node, dof)
                        info["monitor"] = monitor["m"]
                    except Exception as _e:
                        _msg = f"drift/event monitor unavailable ({type(_e).__name__}: {_e})"
                        info["monitor_error"] = _msg
                        progress_callback(f"  [!] {_msg}", base_pct)
                prepare_balance()
                info["history"] = hist
                failed = False
                for k, t in enumerate(targets):
                    delta = t - state["cmd"]
                    display = (k + 1) % 20 == 0 or k + 1 == len(targets)
                    if abs(delta) <= 1e-15:
                        if watchdog_event:
                            target_reached(k + 1, len(targets), display=display)
                        continue
                    n = max(1, int(np.ceil(abs(delta) / step - 1e-9)))
                    du = delta / n
                    for _ in range(n):
                        self._cur_cmd = state["cmd"]
                        r = self._robust_step(set_int, du, on_ok)
                        if info["failed"]:
                            info["steps"]=done["n"]
                            return info
                        if r != 0:
                            info["failed"] = {"case": name, "target_index": k + 1,
                                              "commanded_disp": state["cmd"], "status": int(r)}
                            failed = True
                            break
                    if failed:
                        break
                    state["cmd"] = t                                                   
                    if watchdog_event or display:
                        target_reached(k + 1, len(targets), display=display)
                info["steps"] = done["n"]
                if self._relaxed:
                    info["relaxed_steps"] = list(self._relaxed)
                    progress_callback(
                        f"  [!] Case '{name}': {len(self._relaxed)} step(s) converged only at a relaxed "
                        f"tolerance (first at commanded u={self._relaxed[0]['cmd']:.6g} m, "
                        f"tol {self._relaxed[0]['tol']:.1e}, {self._relaxed[0]['alg']}); treat as approximate.",
                        base_pct)
                if failed:
                    if is_last:
                        _finish()
                        return info
                    return info

            if balance.report["checked_increments"]==case_start_count:
                _,failure=balance.increment(case=name,target_index=0,target=0.,target_units="initial state",increment=0)
                if failure:
                    info["failed"]=failure
                    return info
            info["verified_cases"].append({"case":name,"role":"target" if is_last else "internal preload",
                    "status":"balanced","checked_increments":balance.report["checked_increments"]-case_start_count})
            if not is_last:
                ops.loadConst('-time', 0.0)
                if watchdog_event:
                    watchdog_event("preload", ci, 0, 0, f"Case '{name}': preload completed and balanced", base_pct + span_pct)
        _finish()
        return info

    def _capture_state(self, step, frac, hinge_states=None):
        r = self.get_results_dict()
        state = {
            "step": int(step), "step_frac": float(frac),
            "displacements": {str(k): v for k, v in r["displacements"].items()},
            "reactions": {str(k): v for k, v in r["reactions"].items()},
            "base_reaction": r["base_reaction"],
            "opensees_forces": r["opensees_forces"],
            "hinge_states": hinge_states, "event": False,
        }
        if r.get("shell_forces"):
            state["shell_forces"] = r["shell_forces"]
        return state

    def run_linear_static(self, case_name):
        lc = self.load_cases[case_name]
        assert lc['type'] == 'Linear Static', f"{case_name} is not Linear Static"

        ts_tag, pat_tag = 1, 1
        for pat_name, mult in lc['loads']:
            if mult == 0:
                continue
            self._apply_self_weight_pattern(pat_name, ts_tag, pat_tag, mult)
            self._apply_explicit_loads(pat_name, mult)
            ts_tag += 1
            pat_tag += 1
        ts_tag, pat_tag = self._apply_ground_displacements(ts_tag, pat_tag)

        fixed_map = {tag: set(ops.getFixedDOFs(tag)) for tag in ops.getFixedNodes()}
        has_free_dof = any(
            (d not in fixed_map.get(tag, ()))
            for tag in ops.getNodeTags()
            for d in range(1, 7)
        )
        if not has_free_dof and not self.imposed:
            return 0

        ops.system('BandGeneral')
        ops.numberer('RCM')
        ops.constraints('Transformation')
        ops.integrator('LoadControl', 1.0)
        ops.algorithm('Linear')
        ops.analysis('Static')
        ok = ops.analyze(1)
        return ok

    def run_modal(self, case_name):
        lc = self.load_cases[case_name]
        assert lc['type'] == 'Modal', f"{case_name} is not Modal"
        self._apply_self_mass(lc.get('mass_source', 'Default'))
        ops.wipeAnalysis()
        ops.system('BandGeneral')
        ops.numberer('RCM')
        ops.constraints('Transformation')
        num_modes = lc.get('num_modes', 12)
        eigenvalues = ops.eigen(num_modes)
        periods = [2 * np.pi / np.sqrt(ev) if ev > 0 else float('nan') for ev in eigenvalues]
        return periods

    def get_results_dict(self):
        """
        Packages OpenSees nodal displacements/reactions into EXACTLY the
        same shape as core/solver/linear_static/solver_kernel.py's
        LinearSolver.get_results_dict(), so ResultWriter can write an
        OpenSees Linear Static result indistinguishable in format from a
        native one:

            displacements: {node_id: [ux,uy,uz,rx,ry,rz]}
            reactions:     {node_id: [Fx,Fy,Fz,Mx,My,Mz]}
            base_reaction: {Fx,Fy,Fz,Mx,My,Mz}  (summed at global origin,
                            same cross-product moment-transfer formula as
                            the native solver)
            restrained_nodes: [str(id), ...]

        Springs are NOT handled here (spring_matrix is already flagged as
        unsupported in _build_nodes()) -- reactions for restrained DOFs
        come straight from ops.nodeReaction(), free DOFs report 0.0.
        """
        ops.reactions()

        results = {"displacements": {}, "reactions": {}}

        sum_fx = sum_fy = sum_fz = 0.0
        sum_mx = sum_my = sum_mz = 0.0
        restrained_ids = []
        springs = {s_['id']: s_['K'] for s_ in self.spring_nodes_static}

        for nid, n in self.nodes.items():
            disp = np.array([float(v) for v in ops.nodeDisp(nid)])
            results["displacements"][nid] = disp.tolist()

            restraints = n.get('restraints', [False] * 6)
            K_sp = springs.get(nid)
            if any(restraints) or K_sp is not None:
                restrained_ids.append(str(nid))
                                                                                                        
            reac_os = self._support_reaction_global(nid) if any(restraints) or nid in self._rotated_support_ground or any(
                (nid, d + 1) in self.imposed for d in range(6)) else np.zeros(6)
            spring_force = -(K_sp @ disp) if K_sp is not None else np.zeros(6)
            T_j = self._node_T_joint.get(nid)
            if T_j is None:
                out = np.zeros(6)
                for i in range(6):
                    out[i] = reac_os[i] if restraints[i] else spring_force[i]
            else:
                out_loc = np.where(np.asarray(restraints, dtype=bool), T_j @ reac_os, T_j @ spring_force)
                out = T_j.T @ out_loc
            results["reactions"][nid] = out.tolist()

            fx, fy, fz, mx, my, mz = out
            x, y, z = n['x'], n['y'], n['z']
            sum_fx += fx
            sum_fy += fy
            sum_fz += fz
            sum_mx += mx + (y * fz - z * fy)
            sum_my += my + (z * fx - x * fz)
            sum_mz += mz + (x * fy - y * fx)

        results["base_reaction"] = {
            "Fx": sum_fx, "Fy": sum_fy, "Fz": sum_fz,
            "Mx": sum_mx, "My": sum_my, "Mz": sum_mz
        }
        results["restrained_nodes"] = restrained_ids

        try:
            from core.opensees_port.os_force_recovery import capture_member_forces
        except ImportError:
            from os_force_recovery import capture_member_forces
        results["opensees_forces"] = capture_member_forces(self, ops)
        if self.shells:
            from core.shell_postprocess import recover_shell_forces_from_disp_map
            disp_map = results["displacements"]
            results["shell_forces"] = recover_shell_forces_from_disp_map(
                self.shells,
                lambda nid: disp_map.get(nid, disp_map.get(str(nid))),
            )

        return results

def opensees_modal_backend(oc_data, node_index, M_diag, is_free, num_modes, case_name, progress_callback=None,
                           *, consistent_mass=False, elem_mass_per_len=None, M_full=None):
    """Eigen / static back end for modal_engine.run_modal_analysis when the Analysis Engine is OpenSees.

    modal_engine keeps doing what is not "solving" (mass assembly from the Mass Source, mode
    normalisation, participation tables, JSON layout) so the OpenSees result has exactly the native
    structure. This function replaces the K-dependent parts:

        eigen problem         -> ops.eigen on the converted model (rigid diaphragms / links /
                                 releases / springs as in the static path)
        mode reactions  K*phi -> static solve with nodal loads w^2*M*phi, reactions read from OpenSees
        static (missing-mass) -> static solves with loads M*r_d

    node_index : {node_id: native node idx}  (6 DOF per node, native ordering)
    M_diag     : native diagonal mass vector (len = 6 * n_nodes), WITHOUT the regularisation.
                 When consistent_mass=True, pass only the nodal-lumped portion (non-frame masses)
                 so beam consistent mass attached via -mass/-cMass is not double-counted.
    Returns dict(vals, phi, kphi, static_x/y/z, warnings, total_dofs); phi / kphi are
    (total_dofs, n_modes) arrays in native DOF ordering (unnormalised).
    """
    from error_definitions import SolverException
    if progress_callback is None:
        def progress_callback(msg, pct):
            pass
    conv = OpenCivilToOpenSees(
        oc_data,
        consistent_mass=bool(consistent_mass),
        elem_mass_per_len=elem_mass_per_len,
    )
    conv.build_model(case_name)
    progress_callback("OpenSees model built for modal analysis...", 36)

    total = len(M_diag)
    M_diag = np.asarray(M_diag, dtype=float)
    active = conv.active_dofs

    ref_diag = np.asarray(M_full.diagonal(), dtype=float) if M_full is not None else M_diag
    pos = ref_diag[np.asarray(is_free, dtype=bool) & (ref_diag > 1e-10)]
    reg = float(pos.min()) * 1e-6 if pos.size else 1e-6
    mass6 = {}
    for tag in ops.getNodeTags():
        mass6[tag] = np.zeros(6)
    for nid, n in conv.nodes.items():
        idx = node_index.get(nid)
        if idx is None:
            continue
        mass6[nid] = M_diag[idx * 6: idx * 6 + 6].copy()
                                                                               
    for tag, m6 in mass6.items():
        if tag in conv.nodes:
            r = conv.nodes[tag].get('restraints', [False] * 6)
            free = [not (r[k] or not active[k]) for k in range(6)]
        elif tag in conv.rigid_slave_tags():
            free = [False] * 6                                                                        
        else:
            free = list(active)
        for k in range(6):
            if free[k] and m6[k] < 1e-10:
                m6[k] = reg
    ground = set(g for g in ops.getNodeTags() if conv.is_ground_node(g))
    for tag, m6 in mass6.items():
        if tag in ground:
            continue
        ops.mass(tag, *[float(v) for v in m6])

    ops.wipeAnalysis()
    ops.system('BandGeneral')
    ops.numberer('RCM')
    ops.constraints('Transformation')
    progress_callback(f"OpenSees eigen solution ({num_modes} modes)...", 45)
    try:
        vals = list(ops.eigen(int(num_modes)))
    except Exception as e:
        raise SolverException("E303", f"OpenSees eigen failed: {e}")
    if len(vals) < int(num_modes):
        raise SolverException("E304", f"OpenSees returned {len(vals)} of {num_modes} requested modes.")
    vals = np.array([float(v) for v in vals])
    nm = len(vals)

    tags = [t for t in ops.getNodeTags() if t not in ground]
    phi_tag = {}
    for i in range(nm):
        phi_tag[i] = {t: np.array([float(v) for v in ops.nodeEigenvector(t, i + 1)]) for t in tags}
    phi = np.zeros((total, nm))
    for i in range(nm):
        for nid in conv.nodes:
            idx = node_index.get(nid)
            if idx is not None:
                phi[idx * 6: idx * 6 + 6, i] = phi_tag[i][nid]

    def static_solve(load_of_tag):
        ops.wipeAnalysis()
        ops.reset()
        ops.timeSeries('Constant', 9001)
        ops.pattern('Plain', 9001, 9001)
        for t, f in load_of_tag.items():
            if np.any(np.abs(f) > 0.0):
                ops.load(t, *[float(v) for v in f])
        ops.system('BandGeneral')
        ops.numberer('RCM')
        ops.constraints('Transformation')
        ops.integrator('LoadControl', 1.0)
        ops.algorithm('Linear')
        ops.analysis('Static')
        ok = ops.analyze(1)
        return ok

    def drop_pattern():
        ops.remove('loadPattern', 9001)
        ops.remove('timeSeries', 9001)

    kphi = np.zeros((total, nm))
    mech_floor = (2.0 * np.pi / 100.0) ** 2                                                                 
    warnings = []
    support_nodes = [nid for nid, n in conv.nodes.items()
                     if any(n.get('restraints', [False] * 6)) and nid in node_index]
    use_m_full = bool(consistent_mass) and (M_full is not None)
    for i in range(nm):
        progress_callback(f"Mode {i + 1}: support reactions...", 60 + int(8 * (i + 1) / nm))
        if vals[i] <= mech_floor:
            continue
        if use_m_full:
            f_full = vals[i] * np.asarray(M_full @ phi[:, i]).ravel()
            loads = {}
            for t in tags:
                if t in conv.nodes and t in node_index:
                    idx = node_index[t]
                    loads[t] = f_full[idx * 6: idx * 6 + 6]
                else:
                    loads[t] = vals[i] * mass6[t] * phi_tag[i][t]
        else:
            loads = {t: vals[i] * mass6[t] * phi_tag[i][t] for t in tags}
        ok = static_solve(loads)
        if ok != 0:
            warnings.append(f"mode {i + 1}: reaction solve failed (status {ok})")
            drop_pattern()
            continue
        ops.reactions()
        for nid in support_nodes:
            idx = node_index[nid]
            kphi[idx * 6: idx * 6 + 6, i] = conv._support_reaction_global(nid)
        drop_pattern()

    static = {}
    for d, name in enumerate(('x', 'y', 'z')):
        if use_m_full:
            r_d = np.zeros(total)
            r_d[d::6] = 1.0
            f_full = np.asarray(M_full @ r_d).ravel()
            loads = {}
            for t in tags:
                if t in conv.nodes and t in node_index:
                    idx = node_index[t]
                    loads[t] = f_full[idx * 6: idx * 6 + 6]
                else:
                    f = np.zeros(6)
                    f[d] = mass6[t][d]
                    loads[t] = f
        else:
            loads = {}
            for t in tags:
                f = np.zeros(6)
                f[d] = mass6[t][d]
                loads[t] = f
        ok = static_solve(loads)
        if ok != 0:
            warnings.append(f"static participation {name.upper()}: solve failed (status {ok})")
            static[name] = None
            drop_pattern()
            continue
        if use_m_full:
            u_full = np.zeros(total)
            for nid in conv.nodes:
                idx = node_index.get(nid)
                if idx is not None:
                    u_full[idx * 6: idx * 6 + 6] = [float(v) for v in ops.nodeDisp(nid)]
            Mu = np.asarray(M_full @ u_full).ravel()
            num = float(np.dot(r_d, Mu))
            den = float(np.dot(u_full, Mu))
        else:
            num = den = 0.0
            for t in tags:
                u = np.array([float(v) for v in ops.nodeDisp(t)])
                num += mass6[t][d] * u[d]
                den += float(np.dot(mass6[t] * u, u))
        static[name] = (num * num / den) if den > 0 else 0.0
        drop_pattern()

    return {"vals": vals, "phi": phi, "kphi": kphi, "static_mass": static,
            "warnings": warnings, "total_dofs": total, "unsupported": list(conv.unsupported)}

def _opensees_progress(cb):
    """Wraps a progress callback so (a) the percentage is always an int and
    (b) every status line is visibly tagged as coming from the OpenSees engine.
    Indented lines (warnings/sub-items) and blank lines are passed through as-is."""
    def tagged(msg):
        text = str(msg)
        if text and not text[0].isspace() and 'opensees' not in text.lower():
            return f"[OpenSees] {text}"
        return text
    def wrapped(msg, pct):
        cb(tagged(msg), int(round(pct)))
    if event := getattr(cb, "watchdog_event", None):
        def forward(kind, stage, index, total, message=None, percent=0):
            event(kind, stage, index, total, tagged(message) if message is not None else None, percent)
        wrapped.watchdog_event = forward
    return wrapped

def _compute_assembled_mass_dict(oc_data, case_name, output_json_path):
    """Build {str(node_id): [mx, my, mz, rx, ry, rz]} matching native linear_static."""
    try:
        import json as _json
        import os as _os
        from pathlib import Path as _Path
        from tempfile import NamedTemporaryFile as _TmpFile
        from core.solver.modal.modal_engine import DataManager, GlobalMassAssembler

        sources = oc_data.get("mass_sources") or []
        has_nodal = any(n.get("mass") is not None for n in oc_data.get("nodes", []))
        if not sources and not has_nodal:
            return None

        out_dir = _Path(output_json_path).resolve().parent
        with _TmpFile(mode="w", encoding="ascii", dir=str(out_dir), suffix=".mf", delete=False) as tf:
            tmp_path = tf.name
            _json.dump(oc_data, tf, ensure_ascii=True)
        try:
            dm = DataManager(tmp_path)
            dm.process_all(case_name=case_name)
        finally:
            if _os.path.exists(tmp_path):
                _os.remove(tmp_path)

        if isinstance(sources, list) and sources:
            ms_name = sources[0]["name"]
        elif isinstance(sources, dict) and sources:
            ms_name = next(iter(sources))
        else:
            ms_name = "Default"

        M = GlobalMassAssembler(dm).build_mass_matrix(ms_name)
        m_diag = M.diagonal()
        assembled = {}
        for node in dm.nodes:
            nid = str(node["id"])
            idx = node["idx"] * 6
            assembled[nid] = m_diag[idx : idx + 6].tolist()
        return assembled
    except Exception:
        return None


def run_opensees_linear_static(oc_data, output_json_path, case_name, progress_callback=None):
    """
    Runs a single Linear Static case through OpenSees (openseespy) and
    writes results to output_json_path in the SAME JSON shape ResultWriter
    produces for the native solver -- so anything downstream that reads a
    results.json (dialogs, element_forces.py, etc.) doesn't need to care
    which engine produced it.

    oc_data: the raw OpenCivil model dict -- i.e. DataManager(...).raw,
    or an equivalent json.load() of the .mf file. Deliberately NOT run
    through DataManager.process_all(): this converter reads load_patterns'
    sw_mult itself and generates its own self-weight loads, independent of
    the native pipeline's load-injection (cables/tendons/auto-seismic are
    native-only concerns for now -- see module docstring SCOPE section).

    case_name must refer to a "Linear Static" case; anything else raises
    SolverException("E104", ...), same error code main_engine.py already
    uses for "case not found / wrong type".
    """
    import time
    from result_writer import ResultWriter
    from error_definitions import SolverException

    if progress_callback is None:
        def progress_callback(msg, pct):
            pass

    progress_callback = _opensees_progress(progress_callback)
    start_time = time.time()

    progress_callback("Building OpenSees model...", 10)
    conv = OpenCivilToOpenSees(oc_data)
    conv.build_model(case_name)

    lc = conv.load_cases.get(case_name)
    if lc is None:
        raise SolverException("E104", f"Case '{case_name}' not found (OpenSees engine).")
    if lc['type'] != 'Linear Static':
        raise SolverException(
            "E104",
            f"Case '{case_name}' is type '{lc['type']}' -- only 'Linear Static' "
            f"is supported via the OpenSees engine right now."
        )

    if conv.unsupported:
        progress_callback("OpenSees conversion warnings (not converted, v1 scope):", 15)
        for w in conv.unsupported:
            progress_callback(f"  [!] {w}", 15)
        progress_callback("", 15)

    progress_callback(f"Solving '{case_name}' via OpenSees...", 40)
    ok = conv.run_linear_static(case_name)
    if ok != 0:
        raise SolverException(
            "E301", f"OpenSees analyze() returned status {ok} (non-zero = failure) for case '{case_name}'."
        )

    progress_callback("Extracting results...", 70)
    results = conv.get_results_dict()

    elapsed = time.time() - start_time
    meta_info = {
        "version": "OpenSees (openseespy)",
        "time_elapsed": f"{elapsed:.4f} sec",
        "dofs": len(conv.nodes) * 6,
        "case_name": case_name,
        "type": "Linear Static",
        "engine": "opensees"
    }

    progress_callback("Writing results to disk...", 90)
    assembled_mass = _compute_assembled_mass_dict(oc_data, case_name, output_json_path)
    writer = ResultWriter(output_json_path)
    writer.write_results(results, meta_info, assembled_mass=assembled_mass)

    progress_callback("A N A L Y S I S   C O M P L E T E (OpenSees)", 100)
    return True

def run_opensees_nonlinear_static(oc_data, output_json_path, case_name, progress_callback=None):
    from core.opensees_port.os_recovery import checked_recovery
    case = next((c for c in oc_data.get("load_cases", []) if c["name"] == case_name), {})
    enabled = (case.get("opensees") or {}).get("equilibrium_recovery", False)
    if type(enabled) is not bool:
        raise ValueError("equilibrium_recovery must be true or false")
    if enabled:
        return checked_recovery(oc_data, output_json_path, case_name, progress_callback)
    return _run_static_attempt(oc_data, output_json_path, case_name, progress_callback)


def _run_static_attempt(oc_data, output_json_path, case_name, progress_callback=None):
    from pathlib import Path
    from core.compact_json import write_json as write_compact
    path=Path(output_json_path)
    log=path.with_suffix(".opensees.log")
    ops.logFile(str(log), "-noEcho")
    try:
        ok,payload=_nonlinear_static(oc_data,str(path),case_name,progress_callback)
    except MechanismError as error:
        error.record.setdefault("case", case_name)
        if progress_callback:
            progress_callback(f"OpenSees {error.record['case']}: {error}", 98)
        payload={"status":"INVALID","info":{"engine":"opensees","type":"Nonlinear Static","case_name":case_name,
                 "analysis_outcome":error.record["outcome"],"failed_steps":[error.record],"warnings":[str(error)]}}
        ok=False
    finally:
        import os
        ops.logFile(os.devnull)  # release the case log and restore console echo
    engine_warnings=[]; validity=[]
    if log.exists():
        with log.open(encoding="utf8",errors="replace") as lines:
            for line in lines:
                lower=line.lower()
                if any(s in lower for s in ("warning","unknown","not supported","failed","invalid")):
                    message=line.strip()
                    if any(s in lower for s in ("input values in ksi","unknown","not supported","not implemented","ignoring","invalid material")) and message not in validity:
                        validity.append(message)
                    if message not in engine_warnings and len(engine_warnings)<100: engine_warnings.append(message)
    meta=payload["info"]
    meta.update(engine_log=str(log),engine_warnings=engine_warnings)
    # Convergence/cutback messages accompany rejected numerical attempts. A
    # missing load/material or incompatible unit warning invalidates the model.
    if validity:
        meta.update(analysis_outcome="unsupported_equilibrium",opensees_history=None)
        meta.setdefault("failed_steps",[]).append(dict(case=case_name,outcome="unsupported_equilibrium",reason=validity))
        meta["warnings"].extend(validity)
        ok=False
    if not ok: payload["status"]="INCOMPLETE" if meta.get("analysis_outcome")=="incomplete" else "INVALID"
    if progress_callback:
        progress_callback("Writing results to disk...",96)
    with path.open("w",encoding="utf8") as stream:
        write_compact(payload,stream,n_items=1000000)
    if progress_callback and not ok and meta.get("opensees_equilibrium") and meta["failed_steps"]:
        failed=meta["failed_steps"][0]
        progress_callback(f"OpenSees stopped in {failed['case']}: {failed}",98)
    if ok and progress_callback:
        progress_callback("Static analysis complete; equilibrium checked.",100)
    return ok

def build_nonlinear_domain(oc_data, case_name, progress_callback, *, for_transient=False):
    """Build one domain using the target's elements and the strongest transformation in the chain.

    For a transient target the returned chain contains only its static predecessors.
    """
    try:
        from error_definitions import SolverException
    except ModuleNotFoundError:
        from core.solver.linear_static.error_definitions import SolverException
    np_sec_names = {s.get("name") for s in oc_data.get("sections", []) if s.get("type") == "nonprismatic"}
    if np_sec_names and any(el.get("sec_name") in np_sec_names for el in oc_data.get("elements", [])):
        raise SolverException(
            "E209",
            "OpenSees Nonlinear analysis does not support nonprismatic frame elements.",
        )
    lcs = {lc['name']: lc for lc in oc_data.get('load_cases', [])}
    if case_name not in lcs:
        raise SolverException("E104", f"Case '{case_name}' not found (OpenSees engine).")

    target = lcs[case_name]
    cur = case_name
    chain = []
    th_chain = []
    if for_transient:
        from core.opensees_port.os_case_scope import time_history_subtype
        if target.get("type") != "Time History" or time_history_subtype(target) != "Nonlinear":
            raise SolverException("E104", "Static preload requires a nonlinear Time History target.")
        seen = []
        while cur:
            if cur in seen:
                raise SolverException("E104", f"Circular 'continue from case' chain at '{cur}'.")
            lc = lcs.get(cur)
            if lc is None:
                raise SolverException("E104", f"Case '{cur}' (continue-from chain) not found.")
            seen.append(cur)
            ctype = lc.get("type")
            if ctype == "Time History":
                if time_history_subtype(lc) != "Nonlinear":
                    raise SolverException(
                        "E104",
                        f"Case '{cur}' is Linear Time History; only Nonlinear Time History cases can be chained.",
                    )
                if chain:
                    raise SolverException(
                        "E104",
                        f"Nonlinear Static case '{chain[0]}' cannot continue from Time History case '{cur}'.",
                    )
                th_chain.insert(0, cur)
            elif ctype in ("Nonlinear Static", "Linear Static"):
                chain.insert(0, cur)
            else:
                raise SolverException(
                    "E104",
                    f"Case '{cur}' is type '{ctype}'; Time History chains support Linear Static, Nonlinear Static, and Nonlinear Time History predecessors only.",
                )
            cur = (lc.get("nl_params") or {}).get("continue_from_case") or lc.get("continue_from_case")
    else:
        while cur:
            if cur in chain:
                raise SolverException("E104", f"Circular 'continue from case' chain at '{cur}'.")
            lc = lcs.get(cur)
            if lc is None:
                raise SolverException("E104", f"Case '{cur}' (continue-from chain) not found.")
            if lc.get('type') != 'Nonlinear Static':
                raise SolverException(
                    "E104", f"Case '{cur}' is type '{lc.get('type')}'; the OpenSees nonlinear runner chains "
                            f"Nonlinear Static cases only.")
            chain.insert(0, cur)
            cur = (lc.get('nl_params') or {}).get('continue_from_case') or lc.get('continue_from_case')

    rank = {"None": 0, "P-Delta": 1, "Large Displacements": 2}
    kinds = ["Linear", "PDelta", "Corotational"]
    all_chain = [*chain, *(th_chain if for_transient else [case_name])]
    worst = max(rank.get(lcs[c].get('geom_nonlin', 'None'), 0) for c in all_chain)
    target_blk = dict(OpenCivilToOpenSees.NL_DEFAULT_BLOCK)
    target_blk.update(lcs[case_name].get('opensees') or {})

    progress_callback("Building OpenSees model...", 10)
    conv = OpenCivilToOpenSees(oc_data)
    conv.configure_nonlinear(kinds[worst], target_blk)
    progress_callback(f"INTEGRATION: {conv._nl_hinge}",11)
    conv.build_model(case_name)
    conv.static_chain = list(chain)
    if for_transient:
        conv.th_chain = list(th_chain)

    return conv, chain, worst


def run_static_preloads(conv, chain, progress_callback, *, release=False):
    """Leave verified static loads and stresses committed at time zero (or release loads for free vibration)."""
    if not chain:
        return {"verified_cases": [], "equilibrium": None, "failed": None}
    info = conv.run_nonlinear_static_chain(chain, progress_callback)
    if not info["failed"]:
        for receipt in info["verified_cases"]:
            receipt["role"] = "internal preload"
        if release:
            for ptag in list(ops.getPatterns()):
                ops.remove("loadPattern", ptag)
            ops.setTime(0.0)
        else:
            ops.loadConst("-time", 0.0)
    return info


def _nonlinear_static(oc_data, output_json_path, case_name, progress_callback=None):
    """
    Run one static case and return its success flag and result payload. Use the
    native solver's JSON shape, plus the full control-node history and a CSV
    alongside the results for comparison with test data.

    Chaining: if the case has nl_params.continue_from_case, the predecessor
    chain is re-run inside the same OpenSees domain first (gravity -> loadConst
    -> next case), so no solver_worker state hand-off is needed. Only the target
    case's results are written.

    Everything in oc_data is SI (m, N); the CSV also gets display-unit columns.
    """
    import time

    if progress_callback is None:
        def progress_callback(msg, pct):
            pass

    progress_callback = _opensees_progress(progress_callback)

    start_time = time.time()
    conv, chain, worst = build_nonlinear_domain(oc_data, case_name, progress_callback)
    lcs = conv.load_cases

    progress_callback(f"OPENSEES NONLINEAR STATIC  | chain: {' -> '.join(chain)}", 12)
    if len(chain) > 1:
        progress_callback(f"Preload and target use the elements and integration from '{case_name}' in one OpenSees domain.",12)
    progress_callback(f"GEOMETRIC NONLINEARITY: {['None', 'P-Delta', 'Large Displacements'][worst]}", 12)
    progress_callback(f"FIBER ELEMENTS (forceBeamColumn): {len(conv.nl_elements)} of {len(conv.elements)}", 12)
    if conv._nl_builder is not None and conv._nl_builder.warnings:
        for w in conv._nl_builder.warnings:
            progress_callback(f"  [!] {w}", 14)
    if conv.unsupported:
        progress_callback("OpenSees conversion warnings:", 15)
        for w in conv.unsupported:
            progress_callback(f"  [!] {w}", 15)
        progress_callback("", 15)

    tnl = lcs[case_name].get('nl_params') or {}
    want_states = (tnl.get('results_saved', 'Final State Only') == 'Multiple States')
    info = conv.run_nonlinear_static_chain(chain, progress_callback, want_states=want_states,
                                           max_states=int(tnl.get('max_saved_states', 100) or 0))

    if watchdog_event := getattr(progress_callback, "watchdog_event", None):
        # Give incomplete rungs time to serialize their failure evidence too.
        watchdog_event("finalizing", len(chain) - 1, 0, 0)
    progress_callback("Extracting results...", 92)
    failed=info.get("failed")
    invalid=bool(failed and failed.get("outcome"))
    # The engine has committed the rejected increment; never display that state.
    results=({"displacements":{},"reactions":{},"base_reaction":{}} if invalid else conv.get_results_dict())
    try:
        from core.units import make_unit_converter
        unit_registry=make_unit_converter(oc_data.get("info",{}).get("units") or "Model display units")
        to_len, to_force = unit_registry.to_display_length, unit_registry.to_display_force
        len_name, force_name = unit_registry.length_unit_name, unit_registry.force_unit_name
    except Exception:
        to_len = to_force = (lambda v: v)
        len_name, force_name = "m", "N"

    mon = info.get("monitor")
    drift_rec = mon.drift_record() if mon is not None else None
    events = mon.event_list() if mon is not None else []
    if mon is not None:
        for _ln in mon.summary_lines(to_len, len_name):
            progress_callback(_ln, 91)
    drift_by_step = {}
    if drift_rec:
        for _i, _st in enumerate(drift_rec["steps"]):
            drift_by_step[_st] = (drift_rec["u_slip"][_i], drift_rec["u_shear"][_i], drift_rec["u_flex"][_i])

    hist_meta, csv_path = None, None
    if info.get("history") and info["history"]["u"]:
        dof = info["control_dof"]
        u = info["history"]["u"]
        V = [-b[dof - 1] for b in info["history"]["base"]]                                     
        rotation=dof>3
        if rotation:
            to_force=lambda v: unit_registry.to_display_force(v)*unit_registry.to_display_length(1.)
            to_len=lambda v:v
            len_name,force_name="rad",force_name+"_"+len_name
        hist_meta = {"control_node": info["control_node"], "control_dof": dof,
                     ("rotation_rad" if rotation else "u_m"):u, ("moment_Nm" if rotation else "V_N"):V,
                     "base_reaction": info["history"]["base"]}
        csv_path = (output_json_path[:-len("_results.json")] + "_history.csv"
                    if output_json_path.endswith("_results.json") else output_json_path + ".history.csv")
        try:
            with open(csv_path, 'w') as f:
                f.write(f"step,u_{len_name},V_{force_name},{'rotation_rad,moment_Nm' if rotation else 'u_m,V_N'},u_slip_m,u_shear_m,u_flex_m\n")
                for i, (ui, vi) in enumerate(zip(u, V), start=1):
                    _d = drift_by_step.get(i)
                    _dd = ",".join(f"{x:.9g}" for x in _d) if _d else ",,"
                    f.write(f"{i},{to_len(ui):.9g},{to_force(vi):.9g},{ui:.12g},{vi:.9g},{_dd}\n")
        except OSError as e:
            progress_callback(f"  [!] could not write history CSV: {e}", 93)
            csv_path = None

    saved_states = None
    if want_states and info["states"]:
        _msv = int(tnl.get('max_saved_states', 100) or 0)
        mx = 10**9 if _msv <= 0 else max(1, _msv)                                      
        st = info["states"]
        if len(st) > mx:
            idx = sorted({int(round(i * (len(st) - 1) / (mx - 1))) for i in range(mx)}) if mx > 1 else [len(st) - 1]
            st = [st[i] for i in idx]
        saved_states = st

    ctrl_node = info.get("control_node") or tnl.get("disp_control_node_id")
    ctrl_dof = str(tnl.get("disp_control_dof", "U1")).strip().upper()
    if ctrl_node is None or int(ctrl_node) not in conv.nodes:
        ctrl_node, best_d, best_v = next(iter(conv.nodes)), 0, -1.0
        for nid, disp_vec in results["displacements"].items():
            for d_idx in (0, 1, 2):
                if abs(disp_vec[d_idx]) > best_v:
                    ctrl_node, best_d, best_v = nid, d_idx, abs(disp_vec[d_idx])
        ctrl_dof = ("U1", "U2", "U3")[best_d]

    failed = info.get("failed")
    receipts = list(conv._nl_builder.integration_receipts.values())
    meta_info = {
        "version": "OpenSees (openseespy)",
        "type": "Nonlinear Static",
        "case_name": case_name,
        "engine": "opensees",
        "chain": chain,
        "element_settings_case": case_name,
        "geom_nonlin": ['None', 'P-Delta', 'Large Displacements'][worst],
        "dofs": len(conv.nodes) * 6,
        "steps_accepted": info["steps"],
        "analysis_outcome": failed.get("outcome","incomplete") if failed else "complete",
        "opensees_equilibrium":info["equilibrium"],
        "verified_cases":info["verified_cases"],
        "opensees_integration":receipts,
        "opensees_bond_interfaces":conv.bond_receipts,
        "opensees_material_commands":conv._nl_builder.material_commands,
        "opensees_bond_formulation":"SI model with native ksi/in Bond_SP01 unit gauges, v1" if conv.bond_receipts else None,
        "fiber_elements": len(conv.nl_elements),
        "failed_steps": [failed] if failed else [],
        "relaxed_steps": list(conv._relaxed),
        "numerical_recovery":conv.recovery,
        "time_elapsed": f"{time.time() - start_time:.4f} sec",
        "history_csv": csv_path,
        "disp_control": bool(saved_states),
        "disp_control_node_id": int(ctrl_node),
        "disp_control_dof": ctrl_dof,
        "results_saved_multiple": bool(saved_states),
        "event_to_event": False,
        "n_events": 0,
        "events": [],
        "opensees_history": hist_meta,
        "opensees_fiber_validity": conv._hinge_recorder.validity.result(),
        "opensees_hinge_schema": 1,
        "opensees_hinge_sections": info["hinge_sections"],
        "opensees_hinge_warnings": info["hinge_warnings"],
        "opensees_hinge_history": info["hinge_history"] or None,
        "opensees_drift_history": drift_rec,
        "opensees_damage_events": events,
        "warnings": (list(conv.unsupported) + list(conv._nl_builder.warnings)
                     + ([f"[monitor] {info['monitor_error']}"] if info.get("monitor_error") else [])
                     + ([f"[monitor] {w}" for w in mon.warnings] if mon is not None else [])),
    }
    # Match ResultWriter's top-level schema. The attempt adds native log
    # diagnostics in memory, then serializes this payload exactly once.
    payload = {"status": "SUCCESS", "info": meta_info,
               "restrained_nodes": results.get("restrained_nodes", []),
               "displacements": results["displacements"], "reactions": results["reactions"],
               "base_reaction": results.get("base_reaction", {})}
    if "opensees_forces" in results:
        payload["opensees_forces"] = results["opensees_forces"]
    if results.get("shell_forces"):
        payload["shell_forces"] = results["shell_forces"]
    if saved_states is not None:
        payload["saved_states"] = saved_states
    if invalid or info["hinge_states"] is not None:
        payload["hinge_states"] = {} if invalid else info["hinge_states"]
    return not bool(failed),payload

if __name__ == '__main__':
    import sys

    path = sys.argv[1] if len(sys.argv) > 1 else 'Example_File.mf'
    oc = load_oc_model(path)
    conv = OpenCivilToOpenSees(oc)
    conv.build_model()

    print(f"Nodes: {len(conv.nodes)}  Elements: {len(conv.elements)}")
    if conv.unsupported:
        print("\n--- NOT CONVERTED (v1 scope) ---")
        for w in conv.unsupported:
            print(" -", w)

    total_self_weight = sum(conv.element_mass_kg.values()) * G_ACCEL
    print(f"\nTotal self-weight (all elements, DEAD sw_mult=1.0 basis): {total_self_weight:,.1f} N")

    print("\n--- Linear Static: DEAD ---")
    ok = conv.run_linear_static('DEAD')
    print("analyze() returned:", ok, "(0 = success)")

    ops.reactions()
    base_nodes = [nid for nid, n in conv.nodes.items() if any(n['restraints'])]
    rz_sum = sum(ops.nodeReaction(nid)[2] for nid in base_nodes)
    print(f"Sum of base reaction Fz: {rz_sum:,.1f} N  vs total self-weight: {total_self_weight:,.1f} N "
          f"(should match closely -- pure gravity, no other loads)")

    print("\n--- Modal ---")
    ops.wipeAnalysis()
    periods = conv.run_modal('MODAL')
    print("First periods (s):", [f"{t:.6f}" for t in periods[:6]])
