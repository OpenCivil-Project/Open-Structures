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
                return self.M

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

        if self.M_data:
            M_coo = coo_matrix((self.M_data, (self.M_row, self.M_col)), shape=(self.total_dofs, self.total_dofs))
            self.M = M_coo.tocsc()
        else:
            self.M = csc_matrix((self.total_dofs, self.total_dofs))

        print(f"Mass Assembler: Mass Matrix Assembled. Non-zeros: {self.M.nnz}")
        return self.M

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
