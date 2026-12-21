import numpy as np
from scipy.sparse import coo_matrix, csc_matrix
from core.nonprismatic import (
    compute_nonprismatic_local_stiffness,
    compute_nonprismatic_lumped_mass,
    compute_nonprismatic_varying_fef,
)

class GlobalMassAssembler:
    def __init__(self, data_manager):
        self.dm = data_manager
        self.total_dofs = self.dm.total_dofs
        
        self.element_by_id = {el['id']: el for el in self.dm.elements}
        
        self.M_row = []
        self.M_col = []
        self.M_data = []
        
        self.M = None
        # Consistent (distributed) frame mass support. Prismatic frame elements collect their
        # translational mass per length (self mass + uniform full-span gravity loads / g) and
        # the self-mass density used for rotary inertia; everything else stays lumped.
        self.is_consistent = False
        self.element_dist_mass_per_len = {}
        self.element_rotary_rho = {}
        self.nodal_only_mass_diag = np.zeros(self.total_dofs, dtype=float)
        print(" [DEBUG] Initialized Mass Assembler (V5 - Batched Net Force Method)")

    def build_mass_matrix(self, mass_source_name, progress_callback=None):
        print(f"Mass Assembler: Building M for source '{mass_source_name}'...")
        
        req_name = (mass_source_name or "Default").strip() or "Default"
        ms_def = self._find_mass_source(req_name)
        if not ms_def:
            has_sources = bool(self.dm.raw.get("mass_sources"))
            if (not has_sources) and req_name in ("Default", "MSSSRC1") and any(n.get("mass") is not None for n in self.dm.nodes):
                ms_def = {
                    "include_self_mass": True,
                    "include_patterns": False,
                    "include_nodal_mass": True,
                }
            else:
                print(f"Error: Mass Source '{mass_source_name}' not found. Using zero mass.")
                self.M = csc_matrix((self.total_dofs, self.total_dofs))
                self.nodal_only_mass_diag = np.zeros(self.total_dofs, dtype=float)
                return self.M

        self.is_consistent = bool(ms_def.get("consistent_mass", False))
        self.element_dist_mass_per_len = {}
        self.element_rotary_rho = {}
        if self.is_consistent:
            print("   -> Frame mass formulation: CONSISTENT (Timoshenko distributed mass)")

        if ms_def.get("include_self_mass", True):
            if progress_callback:
                progress_callback("Adding element self-weight mass...", 29)
            self._add_element_self_mass()

        if ms_def.get("include_patterns", False):
            patterns = ms_def.get("load_patterns", []) 
            if progress_callback:
                progress_callback("Adding load pattern mass...", 33)
            self._add_mass_from_net_loads(patterns)

        if ms_def.get("include_nodal_mass", True):
            if progress_callback:
                progress_callback("Adding direct nodal masses...", 35)
            self._add_direct_nodal_mass()

        if self.is_consistent:
            self._assemble_consistent_frames()

        if self.M_data:
            M_coo = coo_matrix((self.M_data, (self.M_row, self.M_col)), shape=(self.total_dofs, self.total_dofs))
            self.M = M_coo.tocsc()
        else:
            self.M = csc_matrix((self.total_dofs, self.total_dofs))

        if not self.is_consistent:
            self.nodal_only_mass_diag = np.asarray(self.M.diagonal(), dtype=float).copy()

        print(f"Mass Assembler: Mass Matrix Assembled. Non-zeros: {self.M.nnz}")
        return self.M

    def effective_diagonal(self):
        """Diagonal usable by code that needs one mass per DOF (seismic loads, reactions,
        joint-mass tables). Lumped: M.diagonal(). Consistent: translational entries are the
        rigid-body row sums (M @ r_d), which preserve every element's total mass."""
        if self.M is None:
            return np.zeros(self.total_dofs)
        d = np.asarray(self.M.diagonal(), dtype=float).copy()
        if not self.is_consistent:
            return d
        for k in range(3):
            r = np.zeros(self.total_dofs)
            r[k::6] = 1.0
            d[k::6] = np.asarray(self.M @ r)[k::6]
        return d

    def _is_consistent_frame(self, el):
        return self.is_consistent and not el.get('is_nonprismatic')

    def _extract_uniform_gravity_mass_per_len(self, el, load, multiplier, R_3x3):
        """(mass per length, ok) for a full-span uniform member_dist load, from its global
        Z component (same w/g rule as the lumped net-force method). Handles both the API form
        (wx/wy/wz) and the dialog form (four equal station magnitudes). ok=False means the load
        is not uniform over the full span and must be lumped through its fixed-end forces."""
        g = 9.80665
        if str(load.get('load_type', 'Force')) == 'Moment':
            return 0.0, False
        idx_i, idx_j = el['node_indices']
        p1 = self.dm.nodes[idx_i]['coords']
        p2 = self.dm.nodes[idx_j]['coords']
        L_total = el['L_total']
        coord_sys = str(load.get('coord', 'Global')).upper()
        proj_factor = 1.0
        if load.get('projected', False) and coord_sys == 'GLOBAL':
            dx = p2[0] - p1[0]
            dy = p2[1] - p1[1]
            L_horiz = np.sqrt(dx ** 2 + dy ** 2)
            if L_total > 1e-9:
                proj_factor = L_horiz / L_total

        mags = np.array(load.get('magnitudes', [0, 0, 0, 0]), dtype=float) * multiplier
        if any(abs(m) > 1e-9 for m in mags):
            dists = np.array(load.get('distances', [0, 0.25, 0.75, 1.0]), dtype=float)
            if load.get('is_relative', True):
                dists = dists * L_total
            if len(dists) != len(mags) or len(dists) < 2:
                return 0.0, False
            tol = 1e-9 * max(L_total, 1.0)
            if dists[0] > tol or dists[-1] < L_total - tol:
                return 0.0, False
            dir_str = str(load.get('load_direction', 'Gravity')).upper()
            gz = []
            for m in mags:
                vec = np.zeros(3)
                if "GRAVITY" in dir_str: vec[2] = m
                elif "X" in dir_str or "1" in dir_str: vec[0] = m
                elif "Y" in dir_str or "2" in dir_str: vec[1] = m
                elif "Z" in dir_str or "3" in dir_str: vec[2] = m
                vec_g = vec if coord_sys == 'GLOBAL' else R_3x3.T @ vec
                gz.append(vec_g[2] * proj_factor)
            gz = np.array(gz)
            if not np.allclose(gz, gz[0], rtol=1e-7, atol=1e-9):
                return 0.0, False
            return -float(gz[0]) / g, True

        w_def = np.array([load.get('wx', 0.0), load.get('wy', 0.0), load.get('wz', 0.0)], dtype=float) * multiplier
        w_glob = (w_def if coord_sys == 'GLOBAL' else R_3x3.T @ w_def) * proj_factor
        return -float(w_glob[2]) / g, True

    def _assemble_consistent_frames(self):
        """Adds T^T M_e T of every prismatic frame element (Timoshenko consistent mass, same
        phi, rotation, beta/theta_p and eccentricity transform as the stiffness assembler).
        Rigid end zones carry their share as lumped joint mass."""
        from element_library import (get_local_consistent_mass_matrix, condense_mass_matrix,
                                     get_local_stiffness_matrix, get_rotation_matrix,
                                     get_eccentricity_matrix)
        r_app = self.M_row.append
        c_app = self.M_col.append
        d_app = self.M_data.append

        active = {}
        for eid, m_len in self.element_dist_mass_per_len.items():
            rho_rot = self.element_rotary_rho.get(eid, 0.0)
            if m_len < -1e-9:
                print(f"   WARNING: element {eid} has net negative distributed mass ({m_len:.4g} kg/m); "
                      f"upward loads exceed the gravity mass. Element mass skipped.")
                continue
            if m_len <= 1e-12 and rho_rot <= 0.0:
                continue
            active[eid] = (max(m_len, 0.0), rho_rot)

        # Rigid end zones: translational mass of the stub, lumped at the joint.
        for eid, (m_len, _rho) in active.items():
            el = self.element_by_id[eid]
            rz = el.get('rz_factor', 0.0)
            ri = max(0.0, float(el.get('end_off_i', 0.0))) * rz
            rj = max(0.0, float(el.get('end_off_j', 0.0))) * rz
            for n_idx, r_len in ((el['node_indices'][0], ri), (el['node_indices'][1], rj)):
                if r_len > 0.0 and m_len > 0.0:
                    for k in range(3):
                        r_app(n_idx * 6 + k); c_app(n_idx * 6 + k); d_app(m_len * r_len)

        # Everything assembled so far is diagonal (lumped). Keep it for back ends that build
        # the element mass themselves (OpenSees -cMass).
        nod = np.zeros(self.total_dofs, dtype=float)
        if self.M_data:
            rows = np.asarray(self.M_row)
            cols = np.asarray(self.M_col)
            vals = np.asarray(self.M_data, dtype=float)
            mask = rows == cols
            np.add.at(nod, rows[mask], vals[mask])
        self.nodal_only_mass_diag = nod
        self.element_dist_mass_per_len = {eid: v[0] for eid, v in active.items()}
        self.element_rotary_rho = {eid: v[1] for eid, v in active.items()}

        for eid, (m_len, rho_rot) in active.items():
            el = self.element_by_id[eid]
            mat, sec = el['material'], el['section']
            L_clear, L_total = el['L_clear'], el['L_total']
            if L_clear <= 1e-9:
                continue
            M_loc = get_local_consistent_mass_matrix(
                m_len, rho_rot, mat['E'], mat['G'], sec['I22'], sec['I33'],
                sec['As2'], sec['As3'], L_clear, L_total)
            if any(el['releases'][0]) or any(el['releases'][1]):
                k_raw = get_local_stiffness_matrix(
                    E=mat['E'], G=mat['G'], A=sec['A'], J=sec['J'], I22=sec['I22'], I33=sec['I33'],
                    As2=sec['As2'], As3=sec['As3'], L=L_clear, L_tor=L_total)
                M_loc = condense_mass_matrix(k_raw, M_loc, el['releases'])

            idx_i, idx_j = el['node_indices']
            p1 = np.asarray(self.dm.nodes[idx_i]['coords'], dtype=float)
            p2 = np.asarray(self.dm.nodes[idx_j]['coords'], dtype=float)
            off_i = np.asarray(el['offsets'][0], dtype=float)
            off_j = np.asarray(el['offsets'][1], dtype=float)
            beta_eff = el['beta'] - np.degrees(sec.get('theta_p', 0.0))
            R_3x3 = get_rotation_matrix(p1 + off_i, p2 + off_j, beta_eff)
            T_rot = np.zeros((12, 12))
            for b in range(4):
                T_rot[b * 3:(b + 1) * 3, b * 3:(b + 1) * 3] = R_3x3
            rz = el.get('rz_factor', 0.0)
            loc_i = R_3x3 @ off_i
            loc_j = R_3x3 @ off_j
            loc_i[0] += el.get('end_off_i', 0.0) * rz
            loc_j[0] -= el.get('end_off_j', 0.0) * rz
            T_total = get_eccentricity_matrix(loc_i, loc_j) @ T_rot
            M_g = T_total.T @ M_loc @ T_total
            M_g = 0.5 * (M_g + M_g.T)

            dof_map = np.concatenate([idx_i * 6 + np.arange(6), idx_j * 6 + np.arange(6)])
            thr = 1e-16 * max(float(np.max(np.abs(M_g))), 1e-300)
            rr, cc = np.nonzero(np.abs(M_g) > thr)
            self.M_row.extend(dof_map[rr].tolist())
            self.M_col.extend(dof_map[cc].tolist())
            self.M_data.extend(M_g[rr, cc].tolist())

    def _add_direct_nodal_mass(self):
        r_app = self.M_row.append
        c_app = self.M_col.append
        d_app = self.M_data.append
        for node in self.dm.nodes:
            m6 = node.get("mass")
            if m6 is None:
                continue
            start_dof = node["idx"] * 6
            for k in range(6):
                val = float(m6[k])
                if val > 0.0:
                    r_app(start_dof + k)
                    c_app(start_dof + k)
                    d_app(val)

    def _find_mass_source(self, name):
        req = (name or "Default").strip() or "Default"
        sources = self.dm.raw.get("mass_sources", [])
        if isinstance(sources, list):
            for s in sources:
                if s["name"] == req:
                    return s
        elif isinstance(sources, dict):
            if req in sources:
                return sources[req]

        if req in ("Default", "MSSSRC1") and sources:
            if isinstance(sources, list):
                return sources[0]
            if isinstance(sources, dict):
                return list(sources.values())[0]
        return None

    def _add_element_self_mass(self, scale_factor=1.0):
        print(f"   -> Adding Element Self-Mass (Lumped, Scale={scale_factor:.2f})...")
        
        r_app = self.M_row.append
        c_app = self.M_col.append
        d_app = self.M_data.append
        
        for el in self.dm.elements:
            if self._is_consistent_frame(el):
                A_g = el['section'].get('A_gross', el['section']['A'])
                rho_m = el['material']['rho'] / 9.80665 * el['section'].get('mass_mod', 1.0) * scale_factor
                eid = el['id']
                self.element_dist_mass_per_len[eid] = self.element_dist_mass_per_len.get(eid, 0.0) + A_g * rho_m
                self.element_rotary_rho[eid] = self.element_rotary_rho.get(eid, 0.0) + rho_m
                continue
            if el.get('is_nonprismatic'):
                rz = el.get('rz_factor', 0.0)
                eo_i = max(0.0, float(el.get('end_off_i', 0.0)))
                eo_j = max(0.0, float(el.get('end_off_j', 0.0)))
                ri = eo_i * rz
                rj = eo_j * rz
                m_i, m_j = compute_nonprismatic_lumped_mass(
                    el['section']['segments'],
                    self.dm.sections,
                    self.dm.materials,
                    el['L_clear'],
                    el['L_total'],
                    ri,
                    rj,
                    end_off_i=eo_i,
                    end_off_j=eo_j,
                )
                for n_idx, m_end in ((el['node_indices'][0], m_i * scale_factor),
                                     (el['node_indices'][1], m_j * scale_factor)):
                    start_dof = n_idx * 6
                    r_app(start_dof + 0); c_app(start_dof + 0); d_app(m_end)
                    r_app(start_dof + 1); c_app(start_dof + 1); d_app(m_end)
                    r_app(start_dof + 2); c_app(start_dof + 2); d_app(m_end)
                continue

            A_gross = el['section'].get('A_gross', el['section']['A'])
            rho = el['material']['rho'] 
            L = el['L_total']
            g = 9.80665
            mass_density = rho / g
            mass_mod = el['section'].get('mass_mod', 1.0)
                                          
            total_mass = A_gross * mass_density * L * mass_mod * scale_factor 
            
            for n_idx in el['node_indices']:
                start_dof = n_idx * 6
                half_mass = total_mass / 2.0
                
                r_app(start_dof + 0); c_app(start_dof + 0); d_app(half_mass)
                r_app(start_dof + 1); c_app(start_dof + 1); d_app(half_mass)
                r_app(start_dof + 2); c_app(start_dof + 2); d_app(half_mass)

        for sh in getattr(self.dm, 'shells', []):
            m_nodes = sh.nodal_forces_from_total([sh.mass * scale_factor] * 3)                                       
            for k, n_idx in enumerate(sh.node_indices):
                start_dof = n_idx * 6
                r_app(start_dof + 0); c_app(start_dof + 0); d_app(m_nodes[k, 0])
                r_app(start_dof + 1); c_app(start_dof + 1); d_app(m_nodes[k, 1])
                r_app(start_dof + 2); c_app(start_dof + 2); d_app(m_nodes[k, 2])

        for link in self.dm.raw.get('links', []):
            prop = self.dm.link_properties.get(link['prop_name'])
            if not prop: continue
            
            link_mass = prop.get('mass', 0.0) * scale_factor
            r1 = prop.get('r1', 0.0) * scale_factor
            r2 = prop.get('r2', 0.0) * scale_factor
            r3 = prop.get('r3', 0.0) * scale_factor
            
            if link_mass <= 1e-9 and r1 <= 1e-9 and r2 <= 1e-9 and r3 <= 1e-9:
                continue
            
            nodes = link.get('nodes', [])
            if not nodes: continue
            
            m_split = link_mass / len(nodes)
            r1_split = r1 / len(nodes)
            r2_split = r2 / len(nodes)
            r3_split = r3 / len(nodes)
            
            for nid in nodes:
                node_idx = self.dm.node_id_to_idx.get(nid)
                if node_idx is None: continue
                
                start_dof = node_idx * 6
                
                r_app(start_dof + 0); c_app(start_dof + 0); d_app(m_split)
                r_app(start_dof + 1); c_app(start_dof + 1); d_app(m_split)
                r_app(start_dof + 2); c_app(start_dof + 2); d_app(m_split)
                
                r_app(start_dof + 3); c_app(start_dof + 3); d_app(r1_split)
                r_app(start_dof + 4); c_app(start_dof + 4); d_app(r2_split)
                r_app(start_dof + 5); c_app(start_dof + 5); d_app(r3_split)

    def _add_mass_from_net_loads(self, pattern_list):
        print("   -> Calculating Net Nodal Forces (Algebraic Sum)...")
        g = 9.80665
        from element_library import get_rotation_matrix
        
        F_accum = np.zeros(self.total_dofs)
        
        active_patterns = {}
        for item in pattern_list:
             if isinstance(item, list): active_patterns[item[0]] = item[1]
             elif isinstance(item, dict): active_patterns[item["name"]] = item["scale"]

        if not active_patterns: return

        original_patterns = self.dm.load_case.get('patterns', [])
        
        if 'loads' in self.dm.raw:
            self.dm.raw['loads'] = [L for L in self.dm.raw['loads'] if not L.get('_is_sw', False)]
            
        self.dm.load_case['patterns'] = pattern_list
        self.dm._generate_self_weight()
        
        self.dm.load_case['patterns'] = original_patterns
                                                                   
        for load in self.dm.raw.get("loads", []):
            pat = load["pattern"]
            if pat not in active_patterns: continue
            
            multiplier = active_patterns[pat]
            
            if load["type"] == "nodal":
                node_idx = self.dm.node_id_to_idx[load["node_id"]]
                start_dof = node_idx * 6
                
                F_accum[start_dof + 0] += load.get("fx", 0.0) * multiplier
                F_accum[start_dof + 1] += load.get("fy", 0.0) * multiplier
                F_accum[start_dof + 2] += load.get("fz", 0.0) * multiplier

            elif load["type"] == "member_dist":
                                                     
                el = self.element_by_id.get(load['element_id'])
                if not el: continue

                if self._is_consistent_frame(el):
                    from element_library import get_rotation_matrix as _grm
                    _p1 = self.dm.nodes[el['node_indices'][0]]['coords']
                    _p2 = self.dm.nodes[el['node_indices'][1]]['coords']
                    m_len, ok = self._extract_uniform_gravity_mass_per_len(
                        el, load, multiplier, _grm(_p1, _p2, el['beta']))
                    if ok:
                        eid = el['id']
                        self.element_dist_mass_per_len[eid] = self.element_dist_mass_per_len.get(eid, 0.0) + m_len
                        if load.get('_is_sw', False):
                            A_g = el['section'].get('A_gross', el['section']['A'])
                            if A_g > 0:
                                self.element_rotary_rho[eid] = self.element_rotary_rho.get(eid, 0.0) + m_len / A_g
                        continue

                idx_i, idx_j = el['node_indices']
                p1 = self.dm.nodes[idx_i]['coords']
                p2 = self.dm.nodes[idx_j]['coords']

                L_clear = el['L_clear']
                L_total = el['L_total']
                if el.get('is_nonprismatic'):
                    rz = el.get('rz_factor', 0.0)
                    ri = el.get('end_off_i', 0.0) * rz
                    rj = el.get('end_off_j', 0.0) * rz
                else:
                    ri = el.get('end_off_i', 0.0)
                    rj = el.get('end_off_j', 0.0)

                mat, sec = el['material'], el['section']

                from element_library import get_rotation_matrix, get_varying_fef_via_integration, get_eccentricity_matrix, condense_fef, get_local_stiffness_matrix
                if el.get('is_nonprismatic'):
                    R_3x3 = get_rotation_matrix(
                        p1 + np.array(el['offsets'][0]),
                        p2 + np.array(el['offsets'][1]),
                        el['beta'],
                    )
                else:
                    R_3x3 = get_rotation_matrix(p1, p2, el['beta'])

                proj_factor = 1.0
                coord_sys = str(load.get('coord', 'Global')).upper()
                if load.get('projected', False) and coord_sys == 'GLOBAL':
                    dx = p2[0] - p1[0]
                    dy = p2[1] - p1[1]
                    L_horiz = np.sqrt(dx**2 + dy**2)
                    if L_total > 1e-9: proj_factor = L_horiz / L_total

                mags = np.array(load.get('magnitudes', [0,0,0,0])) * multiplier
                
                if any(abs(m) > 1e-9 for m in mags):
                                                                               
                    dists = np.array(load.get('distances', [0, 0.25, 0.75, 1.0]))
                    if load.get('is_relative', True): dists = dists * L_total
                    dir_str = str(load.get('load_direction', 'Gravity')).upper()
                    
                    w_vectors_local = []
                    for m in mags:
                        vec = np.zeros(3)
                        if "GRAVITY" in dir_str: vec[2] = m 
                        elif "X" in dir_str or "1" in dir_str: vec[0] = m
                        elif "Y" in dir_str or "2" in dir_str: vec[1] = m
                        elif "Z" in dir_str or "3" in dir_str: vec[2] = m
                        
                        if coord_sys == 'GLOBAL': vec_local = R_3x3 @ vec
                        else: vec_local = vec
                        
                        vec_local *= proj_factor
                        w_vectors_local.append(vec_local)
                    
                    if el.get('is_nonprismatic'):
                        fef_local, F_ri, M_ri_cent, F_rj, M_rj_cent = compute_nonprismatic_varying_fef(
                            sec['segments'], self.dm.sections, self.dm.materials,
                            L_clear, L_total, ri, rj, dists, w_vectors_local,
                            flex_i=el.get('flex_i', 0.0), flex_j=el.get('flex_j', 0.0),
                        )
                    else:
                        fef_local, F_ri, M_ri_cent, F_rj, M_rj_cent = get_varying_fef_via_integration(
                            L_clear, L_total, ri, rj, dists, w_vectors_local, mat, sec
                        )
                    
                    if any(el['releases'][0]) or any(el['releases'][1]):
                        if el.get('is_nonprismatic'):
                            k_raw = compute_nonprismatic_local_stiffness(
                                sec['segments'], self.dm.sections, self.dm.materials, L_clear,
                                ri=ri, rj=rj, flex_i=el.get('flex_i', 0.0), flex_j=el.get('flex_j', 0.0),
                            )
                        else:
                            k_raw = get_local_stiffness_matrix(E=mat['E'], G=mat['G'], A=sec['A'], J=sec['J'], I22=sec['I22'], I33=sec['I33'], As2=sec['As2'], As3=sec['As3'], L=L_clear, L_tor=L_total)
                        fef_local = condense_fef(k_raw, fef_local, el['releases'])

                    T_rot = np.zeros((12, 12))
                    for i in range(4): T_rot[i*3:(i+1)*3, i*3:(i+1)*3] = R_3x3
                    
                    loc_off_insertion_i = R_3x3 @ np.array(el['offsets'][0])
                    loc_off_insertion_j = R_3x3 @ np.array(el['offsets'][1])
                    
                    loc_off_total_i = loc_off_insertion_i.copy()
                    loc_off_total_j = loc_off_insertion_j.copy()
                    loc_off_total_i[0] += ri
                    loc_off_total_j[0] -= rj

                    T_ecc = get_eccentricity_matrix(loc_off_total_i, loc_off_total_j)
                    T_total = T_ecc @ T_rot

                    fef_global = T_total.T @ fef_local

                    if ri > 0:
                        M_rigid_i = M_ri_cent + np.cross(loc_off_insertion_i, F_ri)
                        fef_global[0:3] -= R_3x3.T @ F_ri
                        fef_global[3:6] -= R_3x3.T @ M_rigid_i
                    if rj > 0:
                        M_rigid_j = M_rj_cent + np.cross(loc_off_insertion_j, F_rj)
                        fef_global[6:9] -= R_3x3.T @ F_rj
                        fef_global[9:12] -= R_3x3.T @ M_rigid_j

                    equiv_nodal_force = -fef_global

                else:
                                                                                      
                    w_defined = np.array([load.get('wx', 0.0), load.get('wy', 0.0), load.get('wz', 0.0)]) * multiplier
                    if coord_sys == 'GLOBAL': w_local = R_3x3 @ w_defined
                    else: w_local = w_defined
                    w_local *= proj_factor
                    
                    if el.get('is_nonprismatic'):
                        fef_local, F_ri, M_ri_cent, F_rj, M_rj_cent = compute_nonprismatic_varying_fef(
                            sec['segments'], self.dm.sections, self.dm.materials,
                            L_clear, L_total, ri, rj, [0.0, L_total], [w_local, w_local],
                            flex_i=el.get('flex_i', 0.0), flex_j=el.get('flex_j', 0.0),
                        )
                        if any(el['releases'][0]) or any(el['releases'][1]):
                            k_raw = compute_nonprismatic_local_stiffness(
                                sec['segments'], self.dm.sections, self.dm.materials, L_clear,
                                ri=ri, rj=rj, flex_i=el.get('flex_i', 0.0), flex_j=el.get('flex_j', 0.0),
                            )
                            fef_local = condense_fef(k_raw, fef_local, el['releases'])
                        T_rot = np.zeros((12, 12))
                        for i in range(4): T_rot[i*3:(i+1)*3, i*3:(i+1)*3] = R_3x3
                        loc_off_insertion_i = R_3x3 @ np.array(el['offsets'][0])
                        loc_off_insertion_j = R_3x3 @ np.array(el['offsets'][1])
                        loc_off_total_i = loc_off_insertion_i.copy(); loc_off_total_i[0] += ri
                        loc_off_total_j = loc_off_insertion_j.copy(); loc_off_total_j[0] -= rj
                        T_ecc = get_eccentricity_matrix(loc_off_total_i, loc_off_total_j)
                        T_total = T_ecc @ T_rot
                        fef_global = T_total.T @ fef_local
                        if ri > 0:
                            M_rigid_i = M_ri_cent + np.cross(loc_off_insertion_i, F_ri)
                            fef_global[0:3] -= R_3x3.T @ F_ri
                            fef_global[3:6] -= R_3x3.T @ M_rigid_i
                        if rj > 0:
                            M_rigid_j = M_rj_cent + np.cross(loc_off_insertion_j, F_rj)
                            fef_global[6:9] -= R_3x3.T @ F_rj
                            fef_global[9:12] -= R_3x3.T @ M_rigid_j
                        equiv_nodal_force = -fef_global
                    else:
                        wx, wy, wz = w_local
                        fef_local = np.zeros(12)
                        fef_local[0] = -wx * L_clear / 2;    fef_local[6] = -wx * L_clear / 2
                        fef_local[1] = -wy * L_clear / 2;    fef_local[7] = -wy * L_clear / 2
                        fef_local[5] = -wy * L_clear**2/12;  fef_local[11]=  wy * L_clear**2/12
                        fef_local[2] = -wz * L_clear / 2;    fef_local[8] = -wz * L_clear / 2
                        fef_local[4] =  wz * L_clear**2/12;  fef_local[10]= -wz * L_clear**2/12

                        if any(el['releases'][0]) or any(el['releases'][1]):
                            k_raw = get_local_stiffness_matrix(E=mat['E'], G=mat['G'], A=sec['A'], J=sec['J'], I22=sec['I22'], I33=sec['I33'], As2=sec['As2'], As3=sec['As3'], L=L_clear, L_tor=L_total)
                            fef_local = condense_fef(k_raw, fef_local, el['releases'])

                        T_rot = np.zeros((12, 12))
                        for i in range(4): T_rot[i*3:(i+1)*3, i*3:(i+1)*3] = R_3x3
                        
                        loc_off_total_i = R_3x3 @ np.array(el['offsets'][0])
                        loc_off_total_j = R_3x3 @ np.array(el['offsets'][1])
                        loc_off_insertion_i = loc_off_total_i.copy()
                        loc_off_insertion_j = loc_off_total_j.copy()
                        loc_off_total_i[0] += ri
                        loc_off_total_j[0] -= rj

                        T_ecc = get_eccentricity_matrix(loc_off_total_i, loc_off_total_j)
                        T_total = T_ecc @ T_rot

                        fef_global = T_total.T @ fef_local

                        if ri > 0:
                            F_rigid_i = np.array([wx, wy, wz]) * ri
                            centroid_i = np.array([ri/2.0, 0, 0]) + loc_off_insertion_i
                            M_rigid_i = np.cross(centroid_i, F_rigid_i)
                            fef_global[0:3] -= R_3x3.T @ F_rigid_i
                            fef_global[3:6] -= R_3x3.T @ M_rigid_i
                        if rj > 0:
                            F_rigid_j = np.array([wx, wy, wz]) * rj
                            centroid_j = np.array([-rj/2.0, 0, 0]) + loc_off_insertion_j
                            M_rigid_j = np.cross(centroid_j, F_rigid_j)
                            fef_global[6:9] -= R_3x3.T @ F_rigid_j
                            fef_global[9:12] -= R_3x3.T @ M_rigid_j

                        equiv_nodal_force = -fef_global
                
                dof_i = idx_i * 6
                dof_j = idx_j * 6
                F_accum[dof_i + 0] += equiv_nodal_force[0]
                F_accum[dof_i + 1] += equiv_nodal_force[1]
                F_accum[dof_i + 2] += equiv_nodal_force[2]
                F_accum[dof_j + 0] += equiv_nodal_force[6]
                F_accum[dof_j + 1] += equiv_nodal_force[7]
                F_accum[dof_j + 2] += equiv_nodal_force[8]

            elif load["type"] in ("area_uniform", "area_gravity"):
                from shell_element import area_load_nodal_forces
                sh = {s.id: s for s in getattr(self.dm, 'shells', [])}.get(load["area_id"])
                if sh is None: continue
                f_sh = area_load_nodal_forces(sh, load, multiplier)
                for k, n_idx in enumerate(sh.node_indices):
                    F_accum[n_idx * 6: n_idx * 6 + 3] += f_sh[k]

            elif load["type"] == "member_point":
                                                              
                if load.get("l_type", "Force") == "Moment":
                    continue 
                
                el = self.element_by_id.get(load['element_id'])
                if not el: continue
                
                dir_str = str(load.get('dir', 'Gravity')).upper()
                P_val = load['force'] * multiplier
                
                vec_defined = np.zeros(3)
                if "GRAVITY" in dir_str: vec_defined[2] = -P_val
                elif "X" in dir_str or "1" in dir_str: vec_defined[0] = P_val
                elif "Y" in dir_str or "2" in dir_str: vec_defined[1] = P_val
                elif "Z" in dir_str or "3" in dir_str: vec_defined[2] = P_val
                
                coord_sys = load.get('coord', 'Global')
                if "GRAVITY" in dir_str: coord_sys = 'Global'
                
                if coord_sys == 'Global':
                    vec_global = vec_defined
                else:
                    idx_i, idx_j = el['node_indices']
                    p1 = self.dm.nodes[idx_i]['coords']
                    p2 = self.dm.nodes[idx_j]['coords']
                    from element_library import get_rotation_matrix
                    R_3x3 = get_rotation_matrix(p1, p2, el['beta'])
                    vec_global = R_3x3.T @ vec_defined 
                    
                L_total = el['L_total']
                dist = load['dist']
                if load.get('is_rel', False): 
                    dist *= L_total
                
                frac_j = dist / L_total
                frac_i = 1.0 - frac_j
                
                idx_i, idx_j = el['node_indices']
                dof_i = idx_i * 6
                dof_j = idx_j * 6
                
                F_accum[dof_i + 0] += vec_global[0] * frac_i
                F_accum[dof_i + 1] += vec_global[1] * frac_i
                F_accum[dof_i + 2] += vec_global[2] * frac_i
                
                F_accum[dof_j + 0] += vec_global[0] * frac_j
                F_accum[dof_j + 1] += vec_global[1] * frac_j
                F_accum[dof_j + 2] += vec_global[2] * frac_j

        print("   -> Converting NET Gravity Forces to Mass...")
        mass_added_count = 0

        r_app = self.M_row.append
        c_app = self.M_col.append
        d_app = self.M_data.append

        for i in range(2, self.total_dofs, 6):
            Fz_net = F_accum[i]
            
            mass_val = -Fz_net / g
            
            if abs(mass_val) > 1e-8:
                                 
                r_app(i-2); c_app(i-2); d_app(mass_val)
                r_app(i-1); c_app(i-1); d_app(mass_val)
                r_app(i);   c_app(i);   d_app(mass_val)
                mass_added_count += 1
            
        print(f"   -> Added Net Mass to {mass_added_count} nodes.")
