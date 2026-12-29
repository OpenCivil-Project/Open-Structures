import json
import numpy as np
from error_definitions import SolverException
import math
from element_library import get_rotation_matrix
from core.joint_axes import (
    is_joint_rotated,
    joint_rotation_matrix,
    joint_transform_6x6,
    normalize_joint_angles,
)
from core.nonprismatic import (
    compute_nonprismatic_self_weight_profile,
    get_cardinal_offset_from_bbox,
    resolve_segments,
    validate_nonprismatic_segments,
)

class DataManager:
    def __init__(self, json_path):
        try:
            with open(json_path, 'r') as f:
                self.raw = json.load(f)
        except FileNotFoundError:
            raise SolverException("E101", f"Path: {json_path}")
        except json.JSONDecodeError:
            raise SolverException("E102", f"File: {json_path}")

        self.active_dofs = self.raw.get("info", {}).get("active_dofs", [True, True, True, True, True, True])
        
        self.node_id_to_idx = {}                         
        self.materials = {}                              
        self.sections = {}                              
        
        self.nodes = []                                      
        self.elements = []   
        self.link_properties = {}
        self.links_1j = []
        self.shells = []                                                                             
        self.links_2j = []                                   
        self.load_case = None                                       
        self.total_dofs = 0                                      

    def _generate_self_weight(self):
        """
        Calculates self-weight for frames and links, injecting them as 
        loads into the raw load list.
        """
        if 'load_patterns' not in self.raw: return
        
        active_pattern_names = {p[0] for p in self.load_case['patterns']} 
        
        target_patterns = []
        for pat in self.raw['load_patterns']:
            if pat['name'] in active_pattern_names and pat['sw_mult'] != 0:
                target_patterns.append(pat)

        if not target_patterns: return

        print(f"      Generating self-weight for patterns: {[p['name'] for p in target_patterns]}")

        count = 0

        from shell_element import generate_shell_self_weight_loads
        count += generate_shell_self_weight_loads(self, target_patterns)
        
        for el in self.elements:
            if el.get('is_nonprismatic'):
                rz = el.get('rz_factor', 0.0)
                eo_i = max(0.0, float(el.get('end_off_i', 0.0)))
                eo_j = max(0.0, float(el.get('end_off_j', 0.0)))
                ri = eo_i * rz
                rj = eo_j * rz
                dists, weights = compute_nonprismatic_self_weight_profile(
                    el['section']['segments'],
                    self.sections,
                    self.materials,
                    el['L_clear'],
                    el['L_total'],
                    ri,
                    rj,
                    end_off_i=eo_i,
                    end_off_j=eo_j,
                )
                if not any(w > 1e-9 for w in weights):
                    continue
                for pat in target_patterns:
                    mult = pat['sw_mult']
                    new_load = {
                        'type': 'member_dist',
                        'pattern': pat['name'],
                        'element_id': el['id'],
                        'wx': 0.0,
                        'wy': 0.0,
                        'wz': 0.0,
                        'distances': dists,
                        'magnitudes': [-1.0 * w * mult for w in weights],
                        'is_relative': False,
                        'load_direction': 'Gravity',
                        'coord': 'Global',
                        'projected': False,
                        '_is_sw': True,
                    }
                    if 'loads' not in self.raw:
                        self.raw['loads'] = []
                    self.raw['loads'].append(new_load)
                    count += 1
                continue

            A_gross = el['section'].get('A_gross', el['section']['A'])
            gamma = el['material']['rho']                                  
            weight_mod = el['section'].get('weight_mod', 1.0)
            
            w_per_len = A_gross * gamma * weight_mod
            
            if w_per_len <= 1e-9: continue

            for pat in target_patterns:
                mult = pat['sw_mult']
                w_z = -1.0 * w_per_len * mult
                
                new_load = {
                    'type': 'member_dist',
                    'pattern': pat['name'],
                    'element_id': el['id'],
                    'wx': 0.0, 
                    'wy': 0.0, 
                    'wz': w_z,
                    'coord': 'Global',
                    'projected': False,
                    '_is_sw': True
                }
                
                if 'loads' not in self.raw: self.raw['loads'] = []
                self.raw['loads'].append(new_load)
                count += 1
                
        for link in self.raw.get('links', []):
            prop = self.link_properties.get(link['prop_name'])
            if not prop: continue
            
            weight = prop.get('weight', 0.0)
            if weight <= 1e-9: continue
            
            nodes = link.get('nodes', [])
            if not nodes: continue
            
            weight_per_node = weight / len(nodes)
            
            for pat in target_patterns:
                mult = pat['sw_mult']
                fz = -1.0 * weight_per_node * mult
                
                for nid in nodes:
                    new_load = {
                        'type': 'nodal',
                        'pattern': pat['name'],
                        'node_id': nid,
                        'fx': 0.0, 'fy': 0.0, 'fz': fz,
                        'mx': 0.0, 'my': 0.0, 'mz': 0.0,
                        '_is_sw': True
                    }
                    if 'loads' not in self.raw: self.raw['loads'] = []
                    self.raw['loads'].append(new_load)
                    count += 1

        if count > 0:
            print(f"      -> Injected {count} self-weight load records.")
            
    def process_all(self, case_name="DEAD"):
        """The master sequence to prepare the solver data."""
        self._parse_properties()
        self._map_nodes()
        self._parse_elements()
        self._parse_shells()
        self._parse_links()
        self._parse_cables()
        self._prepare_load_case(case_name)
        self._generate_self_weight()
        self._generate_cable_self_weight()
        self._generate_tendon_loads()
        
        from auto_seismic import AutoSeismicGenerator
        AutoSeismicGenerator(self).generate_loads()

    def _parse_shells(self):
        """
        Additive hook -> shell_element.py. No-op (touches nothing) if the .mf has no
        "area_elements", so every frame-only model is completely unaffected.
        """
        from shell_element import build_shell_elements
        build_shell_elements(self)

    def _parse_cables(self):
        """
        Additive hook -> cable_elements.py. No-op (touches nothing) if the
        .mf has no "cables" key, so every existing non-cable model is
        completely unaffected. See cable_elements.build_cable_elements for
        the actual logic.
        """
        if not self.raw.get('cables', []):
            # Match build_cable_elements' empty-model initialization while
            # avoiding its optional catenary/SciPy imports for ordinary frames.
            self.cable_segments = {}
            self.cable_solve_results = {}
            self.cable_meta = {}
            return
        from cable_elements import build_cable_elements
        build_cable_elements(self)

    def _generate_cable_self_weight(self):
        """
        Additive hook -> cable_elements.py, mirrors _generate_self_weight()
        above but for cables (nodal-lumped, not member_dist -- see that
        module's docstring for why). No-op if there are no cables.
        """
        if not getattr(self, 'cable_meta', None):
            return
        from cable_elements import generate_cable_self_weight_loads
        generate_cable_self_weight_loads(self)

    def _map_nodes(self):
        # List positions must match DOF indices: the batched assembler and
        # element parsers access self.nodes[node_idx] for member coordinates.
        ordered_nodes = sorted(self.raw['nodes'], key=lambda node: node['id'])
        user_ids = [node['id'] for node in ordered_nodes]
        for idx, u_id in enumerate(user_ids):
            self.node_id_to_idx[u_id] = idx
            
        for n_data in ordered_nodes:
            angles = normalize_joint_angles(n_data.get('local_axes_angles'))
            rot = is_joint_rotated(angles)
            R_j = joint_rotation_matrix(angles) if rot else None
            T_j = joint_transform_6x6(angles) if rot else None
            spring_coord = str(n_data.get('spring_coord_system', 'LOCAL') or 'LOCAL').strip().upper()
            k_sp = np.array(n_data['spring_matrix'], dtype=float) if n_data.get('spring_matrix') is not None else None
            c_sp = (
                np.array(n_data['spring_damping_matrix'], dtype=float)
                if n_data.get('spring_damping_matrix') is not None
                else None
            )
            if rot and spring_coord == 'LOCAL':
                if k_sp is not None:
                    k_sp = T_j.T @ k_sp @ T_j
                if c_sp is not None:
                    c_sp = T_j.T @ c_sp @ T_j
            self.nodes.append({
                'id': n_data['id'],
                'idx': self.node_id_to_idx[n_data['id']],
                'coords': np.array([n_data['x'], n_data['y'], n_data['z']]),
                'restraints': n_data['restraints'],
                'diaphragm': n_data.get('diaphragm', None),
                'mass': np.array(n_data['mass'], dtype=float) if n_data.get('mass') else None,
                'spring_matrix': k_sp,
                'spring_damping_matrix': c_sp,
                'local_axes_angles': angles,
                'is_rotated': rot,
                'R_joint': R_j,
                'T_joint': T_j,
                'spring_coord_system': spring_coord,
            })
            
        self.total_dofs = len(user_ids) * 6
        self.has_rotated_nodes = any(n['is_rotated'] for n in self.nodes)
        if self.has_rotated_nodes:
            from scipy.sparse import block_diag
            blocks = [n['T_joint'].T if n['is_rotated'] else np.eye(6) for n in self.nodes]
            self.Q_joint = block_diag(blocks, format='csr')
        else:
            self.Q_joint = None

        self.diaphragm_groups = {}
        self.diaphragm_axis = {}
        for c in self.raw.get('constraints', []):
            self.diaphragm_groups[c['name']] = []
                                                                         
            self.diaphragm_axis[c['name']] = c.get('axis', 'Z')
        for node in self.nodes:
            dia = node['diaphragm']
            if dia and dia in self.diaphragm_groups:
                self.diaphragm_groups[dia].append(node['id'])
        
        active = {k: v for k, v in self.diaphragm_groups.items() if len(v) >= 2}
        if active:
            print(f"      Diaphragms found: { {k: len(v) for k, v in active.items()} }")

    def _parse_properties(self):
                            
        for mat in self.raw['materials']:
            self.materials[mat['name']] = {
                'E': mat['E'], 
                'G': mat['G'], 
                'rho': mat['rho']
            }
            
        pending_np = []
        for sec in self.raw['sections']:
            if sec.get('type') == 'nonprismatic':
                pending_np.append(sec)
                continue
            p = sec['properties']
            mods = sec.get('modifiers', {})                                       
            
            self.sections[sec['name']] = {
                'mat_name': sec['mat_name'],
                'A_gross': p.get('A', 0.0),                                                  
                'A':   p.get('A', 0.0) * mods.get('A', 1.0),
                'J':   p.get('J', 0.0) * mods.get('J', 1.0),
                'I33': p.get('I33', 0.0) * mods.get('I3', 1.0),
                'I22': p.get('I22', 0.0) * mods.get('I2', 1.0),
                'As2': p.get('As2', 0.0) * mods.get('As2', 1.0),
                'As3': p.get('As3', 0.0) * mods.get('As3', 1.0),
                'theta_p': p.get('theta_p', 0.0),
                'mass_mod': mods.get('Mass', 1.0),
                'weight_mod': mods.get('Weight', 1.0)
            }

        for sec in pending_np:
            segs = sec.get('segments', [])
            try:
                shared_mat = validate_nonprismatic_segments(segs, self.sections, self_name=sec['name'])
            except ValueError as exc:
                raise SolverException("E210", f"Section '{sec['name']}': {exc}")
            for seg in segs:
                for ref_name in (seg.get('start_section'), seg.get('end_section')):
                    ref_s = self.sections.get(ref_name)
                    if ref_s and abs(ref_s.get('theta_p', 0.0)) > 1e-12:
                        raise SolverException(
                            "E209",
                            f"Nonprismatic section '{sec['name']}' references '{ref_name}' with rotated principal axes (theta_p != 0), which is not supported.",
                        )
            first_ref = self.sections[segs[0]['start_section']]
            self.sections[sec['name']] = {
                'is_nonprismatic': True,
                'type': 'nonprismatic',
                'name': sec['name'],
                'mat_name': shared_mat,
                'segments': segs,
                'bbox_start': list(sec.get('bbox_start') or (0.0, 0.0, 0.0, 0.0)),
                'bbox_end': list(sec.get('bbox_end') or (0.0, 0.0, 0.0, 0.0)),
                'A_gross': first_ref['A_gross'],
                'A': first_ref['A'],
                'J': first_ref['J'],
                'I33': first_ref['I33'],
                'I22': first_ref['I22'],
                'As2': first_ref['As2'],
                'As3': first_ref['As3'],
                'theta_p': 0.0,
                'mass_mod': first_ref['mass_mod'],
                'weight_mod': first_ref['weight_mod'],
            }
                                                                                
        for lp in self.raw.get('link_properties', []):
            self.link_properties[lp['name']] = {
                'stiffness': np.array(lp.get('stiffness', np.zeros((6, 6)))),
                'damping': np.array(lp.get('damping', np.zeros((6, 6)))),
                'is_fixed': lp.get('is_fixed', [False] * 6),
                'mass': lp.get('mass', 0.0),
                'weight': lp.get('weight', 0.0),
                'r1': lp.get('r1', 0.0),
                'r2': lp.get('r2', 0.0),
                'r3': lp.get('r3', 0.0)
            }
        
    def _coords_by_idx(self):
        """idx -> coords. FIRST node with a given idx wins, exactly like the old
        next(... for n in self.nodes if n['idx'] == i) scans, but O(1) per lookup."""
        d = {}
        for n in self.nodes:
            d.setdefault(n['idx'], n['coords'])
        return d

    def _parse_elements(self):
        coords_by_idx = self._coords_by_idx()
        for el_data in self.raw['elements']:
                              
            idx_i = self.node_id_to_idx[el_data['n1_id']]
            idx_j = self.node_id_to_idx[el_data['n2_id']]
            
            p1 = coords_by_idx[idx_i]
            p2 = coords_by_idx[idx_j]
            
            off_i = np.array(el_data.get('off_i', [0,0,0]))
            off_j = np.array(el_data.get('off_j', [0,0,0]))

            p1_adj = p1 + off_i
            p2_adj = p2 + off_j
            
            L_total = np.linalg.norm(p2_adj - p1_adj)
            
            L_total = np.linalg.norm(p2_adj - p1_adj)
            
            if L_total < 1e-9:
                raise SolverException("E201", f"Element ID: {el_data['id']} connects coincident nodes.")

            end_off_i = el_data.get('end_off_i', 0.0)
            end_off_j = el_data.get('end_off_j', 0.0)
            rz_factor = el_data.get('rz_factor', 0.0)
            
            rigid_i = end_off_i * rz_factor
            rigid_j = end_off_j * rz_factor
            L_clear = L_total - (rigid_i + rigid_j)
            
            try:
                sec_dict = self.sections[el_data['sec_name']]
                mat_dict = self.materials[sec_dict['mat_name']]
            except KeyError as e:
                raise SolverException("E103", f"Element {el_data['id']} references missing section: {e}")

            el_rec = {
                'id': el_data['id'],
                'node_indices': [idx_i, idx_j],
                'section': sec_dict,
                'material': mat_dict,
                'L_total': L_total,
                'L_clear': L_clear,
                'end_off_i': end_off_i,
                'end_off_j': end_off_j,
                'rz_factor': rz_factor,
                'beta': el_data['beta'],
                'releases': [el_data['rel_i'], el_data['rel_j']],
                'offsets': [el_data['off_i'], el_data['off_j']]
            }
            if sec_dict.get('is_nonprismatic'):
                cp = int(el_data.get('cardinal', 10))
                if cp not in (10, 11):
                    # Convert per-end cardinal point offsets into global joint offsets along the
                    # nominal element axes so the centroidal axis p1_adj -> p2_adj preserves
                    # exact rigid-body equilibrium even when start/end depths differ.
                    R_nom = get_rotation_matrix(p1_adj, p2_adj, el_data['beta'])
                    cy_i, cz_i = get_cardinal_offset_from_bbox(
                        cp, *(sec_dict.get('bbox_start') or (0.0, 0.0, 0.0, 0.0))
                    )
                    cy_j, cz_j = get_cardinal_offset_from_bbox(
                        cp, *(sec_dict.get('bbox_end') or (0.0, 0.0, 0.0, 0.0))
                    )
                    off_i = np.asarray(off_i, dtype=float) + cy_i * R_nom[1] + cz_i * R_nom[2]
                    off_j = np.asarray(off_j, dtype=float) + cy_j * R_nom[1] + cz_j * R_nom[2]
                    p1_adj = p1 + off_i
                    p2_adj = p2 + off_j
                    L_total = float(np.linalg.norm(p2_adj - p1_adj))
                    if L_total < 1e-9:
                        raise SolverException(
                            "E201",
                            f"Element ID: {el_data['id']} has zero centroidal length after cardinal offsets.",
                        )
                    L_clear = L_total - (rigid_i + rigid_j)
                    el_rec['L_total'] = L_total
                    el_rec['L_clear'] = L_clear
                    el_rec['offsets'] = [off_i.tolist(), off_j.tolist()]
                eo_i = max(0.0, float(end_off_i))
                eo_j = max(0.0, float(end_off_j))
                L_np = L_total - (eo_i + eo_j)
                if L_clear <= 1e-9 or L_np <= 1e-9:
                    raise SolverException(
                        "E210",
                        f"Element {el_data['id']} ('{el_data['sec_name']}'): end offsets consume the entire member length.",
                    )
                try:
                    resolve_segments(sec_dict['segments'], L_np)
                except ValueError as exc:
                    raise SolverException(
                        "E210",
                        f"Element {el_data['id']} ('{el_data['sec_name']}'): {exc}",
                    )
                el_rec['is_nonprismatic'] = True
                el_rec['cardinal'] = cp
                el_rec['flex_i'] = max(0.0, eo_i - rigid_i)
                el_rec['flex_j'] = max(0.0, eo_j - rigid_j)
            self.elements.append(el_rec)

    def _prepare_load_case(self, case_name):
                                
        case_data = next((c for c in self.raw['load_cases'] if c['name'] == case_name), None)
        
        if not case_data and case_name == "DEAD" and len(self.raw['load_cases']) > 0:
             case_data = self.raw['load_cases'][0]

        if not case_data:
            raise SolverException("E104", f"Load Case '{case_name}' is not defined in the input.")
            
        self.load_case = {
            'name': case_name,
            'patterns': case_data.get('loads', []),
        }
        
    def node_free_mask_joint(self):
        """Return bool mask of free DOFs in Joint coordinates (Global for unrotated nodes)."""
        is_free = np.ones(self.total_dofs, dtype=bool)
        for node in self.nodes:
            s = node['idx'] * 6
            restraints = node['restraints']
            T_j = node.get('T_joint')
            if T_j is None:
                for i in range(6):
                    if restraints[i] or not self.active_dofs[i]:
                        is_free[s + i] = False
            else:
                for i in range(6):
                    active_loc = any(abs(T_j[i, g]) > 1e-9 and self.active_dofs[g] for g in range(6))
                    if restraints[i] or not active_loc:
                        is_free[s + i] = False
        return is_free

    def build_load_vector(self, assembled_mass=None):
        """Constructs the global P vector for the selected Load Case."""
        P = np.zeros(self.total_dofs)
        
        active_patterns = {pat: scale for pat, scale in self.load_case['patterns']}
        
        for load in self.raw.get('loads', []):
            if load['pattern'] not in active_patterns: continue
            scale = active_patterns[load['pattern']]
            
            if load['type'] == 'nodal':
                node_idx = self.node_id_to_idx[load['node_id']]
                start_row = node_idx * 6
                forces = np.array([load['fx'], load['fy'], load['fz'], load['mx'], load['my'], load['mz']], dtype=float)
                coord = str(load.get('coord', load.get('coord_system', 'GLOBAL')) or 'GLOBAL').strip().upper()
                T_j = self.nodes[node_idx].get('T_joint')
                if coord == 'LOCAL' and T_j is not None:
                    forces = T_j.T @ forces
                P[start_row : start_row + 6] += forces * scale

        node_by_id = {}
        for _n in self.nodes:
            node_by_id.setdefault(_n['id'], _n)

        for pat_data in self.raw.get('load_patterns', []):
            pat_name = pat_data['name']
            if pat_name not in active_patterns: continue
            
            seismic_data = pat_data.get('seismic_data')
            if not seismic_data: continue

            scale = active_patterns[pat_name]
            ecc_ratio = seismic_data.get('eccentricity', 0.05)
            diaph_loads = seismic_data.get('diaphragm_loads', {})

            for dia_name, loads in diaph_loads.items():
                if dia_name not in self.diaphragm_groups: continue
                
                node_ids = self.diaphragm_groups[dia_name]
                if len(node_ids) < 2: continue

                master_id = min(node_ids)
                master_node = node_by_id[master_id]
                m_idx = master_node['idx'] * 6
                Xm, Ym = master_node['coords'][0], master_node['coords'][1]

                sum_mass = 0.0
                sum_mx = 0.0
                sum_my = 0.0
                X_min, Y_min = float('inf'), float('inf')
                X_max, Y_max = float('-inf'), float('-inf')

                for nid in node_ids:
                    n = node_by_id[nid]
                    x, y = n['coords'][0], n['coords'][1]
                    
                    X_min, X_max = min(X_min, x), max(X_max, x)
                    Y_min, Y_max = min(Y_min, y), max(Y_max, y)

                    m = 1.0 
                    if assembled_mass and str(nid) in assembled_mass:
                        m = assembled_mass[str(nid)][0]          

                    sum_mass += m
                    sum_mx += m * x
                    sum_my += m * y

                if sum_mass == 0: sum_mass = 1.0           
                X_com = sum_mx / sum_mass
                Y_com = sum_my / sum_mass

                Lx = X_max - X_min
                Ly = Y_max - Y_min

                Fx = loads.get('Fx', 0.0) * scale
                Fy = loads.get('Fy', 0.0) * scale
                Mz_user = loads.get('Mz', 0.0) * scale

                Mz_accidental = Fy * (ecc_ratio * Lx) - Fx * (ecc_ratio * Ly)
                
                Mz_offset = Fy * (X_com - Xm) - Fx * (Y_com - Ym)

                Mz_total = Mz_user + Mz_accidental + Mz_offset

                P[m_idx + 0] += Fx
                P[m_idx + 1] += Fy
                P[m_idx + 5] += Mz_total

                print(f"      Quake '{pat_name}' -> Diaphragm '{dia_name}': Fx={Fx:.2f}, Fy={Fy:.2f}, Mz={Mz_total:.2f} (Applied at Master Node {master_id})")

        return P
    
    def _parse_links(self):
        """Routes links into 1-Joint or 2-Joint categories. Generates phantom nodes for 1-Joint links."""
        coords_by_idx = self._coords_by_idx()
        for link_data in self.raw.get('links', []):
            prop = self.link_properties[link_data['prop_name']]

            if len(link_data['nodes']) == 1:
                                              
                parent_id = link_data['nodes'][0]
                parent_idx = self.node_id_to_idx[parent_id]
                parent_node = {'coords': coords_by_idx[parent_idx]}
                
                phantom_id = f"{parent_id}~Link"
                if self.raw.get('_staged_exact'):
                    phantom_id = f"{parent_id}~Link{link_data['id']}"
                phantom_idx = len(self.nodes)                       
                
                self.node_id_to_idx[phantom_id] = phantom_idx
                self.nodes.append({
                    'id': phantom_id,
                    'idx': phantom_idx,
                    'coords': np.copy(parent_node['coords']),
                    'restraints': [True, True, True, True, True, True],                  
                    'diaphragm': None,
                    'spring_matrix': None,
                    'spring_damping_matrix': None,
                })
                
                self.total_dofs += 6 
                coords_by_idx.setdefault(phantom_idx, self.nodes[-1]['coords'])
                
                self.links_2j.append({
                    'id': link_data['id'],
                    'node_indices': [parent_idx, phantom_idx],
                    'property': prop,
                    'beta': link_data.get('beta', 0.0),
                    'p1': np.copy(parent_node['coords']),
                    'p2': np.copy(parent_node['coords']) 
                })

            elif len(link_data['nodes']) == 2:
                idx_i = self.node_id_to_idx[link_data['nodes'][0]]
                idx_j = self.node_id_to_idx[link_data['nodes'][1]]

                p1 = coords_by_idx[idx_i]
                p2 = coords_by_idx[idx_j]
                
                self.links_2j.append({
                    'id': link_data['id'],
                    'node_indices': [idx_i, idx_j],
                    'property': prop,
                    'beta': link_data.get('beta', 0.0),
                    'p1': p1,
                    'p2': p2
                })

    def _generate_tendon_loads(self):
        """
        Calculates equivalent loads for tendons modeled as 'Loads'.
        UPDATED: Discretizes the tendon into straight segments to match benchmark
        exact approximations, applying concentrated deviation forces at the kinks
        instead of analytical continuous distributed loads.
        """
        return
        if 'tendons' not in self.raw: return
        active_pattern_names = {p[0] for p in self.load_case['patterns']}
        from core.prestress.tendon_evaluator import TendonEvaluator
        from element_library import get_rotation_matrix
        import math
        import numpy as np
        
        if 'loads' in self.raw:
            self.raw['loads'] = [ld for ld in self.raw['loads'] if not ld.get('_is_tendon_auto')]
        
        count = 0
        for t_data in self.raw['tendons']:
            if t_data.get('modeling_option', 'Loads') != 'Loads': continue
            
            active_loads = [ld for ld in t_data.get('loads', []) if ld['pattern'] in active_pattern_names]
            if not active_loads: continue
                
            sec_name = t_data['sec_name']
            t_sec_data = next((s for s in self.raw.get('tendon_sections', []) if s['name'] == sec_name), None)
            if not t_sec_data: continue
                
            class MockTendonSection:
                def __init__(self, data):
                    self.area = data.get('area', 0.0)
                    class MockMat: E = 200e9 
                    self.material = MockMat()
            
            mock_sec = MockTendonSection(t_sec_data)
            layout_pts = t_data.get('layout_points', [])
            if not layout_pts: continue
            total_length = max(p['coord1'] for p in layout_pts)
            
            max_len = t_data.get('max_discretization_length', 1.524)
            discrete_x = set()
            for p in layout_pts:
                discrete_x.add(p['coord1'])
            
            for i in range(len(layout_pts) - 1):
                x_start = layout_pts[i]['coord1']
                x_end = layout_pts[i+1]['coord1']
                seg_len = x_end - x_start
                if seg_len > 1e-6:
                    num_subs = max(1, math.ceil(seg_len / max_len))
                    for j in range(1, num_subs):
                        discrete_x.add(x_start + j * (seg_len / num_subs))
                        
            discrete_x = sorted(list(discrete_x))
            
            for load_data in active_loads:
                pat_name = load_data['pattern']
                evaluator = TendonEvaluator(layout_pts, mock_sec, load_data, total_length)
                
                elevations = []
                for x in discrete_x:
                    e2 = evaluator.get_eccentricity(x)[1]
                    e3 = evaluator.get_eccentricity(x)[2]
                    P = evaluator.get_force(x)
                    elevations.append((x, e2, e3, P))
                
                for end_type, host_id in [('I-End', t_data.get('host_element_ids', [])[0]),
                                          ('J-End', t_data.get('host_element_ids', [])[-1])]:
                    host_el = next((e for e in self.elements if e['id'] == host_id), None)
                    if not host_el: continue
                    
                    if end_type == 'I-End':
                        x_eval, e2, e3, P_val = elevations[0]
                        x_next, e2_next, e3_next, _ = elevations[1]
                        dx = x_next - x_eval
                        m2 = (e2_next - e2) / dx if dx != 0 else 0.0
                        m3 = (e3_next - e3) / dx if dx != 0 else 0.0
                        sign = 1.0
                    else:
                        x_eval, e2, e3, P_val = elevations[-1]
                        x_prev, e2_prev, e3_prev, _ = elevations[-2]
                        dx = x_eval - x_prev
                        m2 = (e2 - e2_prev) / dx if dx != 0 else 0.0
                        m3 = (e3 - e3_prev) / dx if dx != 0 else 0.0
                        sign = -1.0
                        
                    if P_val <= 1e-9: continue
                    
                    t_vec = np.array([1.0, m2, m3])
                    t_vec = t_vec / np.linalg.norm(t_vec)
                    
                    Fx = sign * P_val * t_vec[0]
                    f2 = sign * P_val * t_vec[1]
                    f3 = sign * P_val * t_vec[2]
                    
                    F_local = np.zeros(3)
                    F_local[0] = Fx
                    F_local[2] = f2
                    F_local[1] = -f3
                    ecc_vec = np.array([0.0, -e3, e2])
                    M_local = np.cross(ecc_vec, F_local)
                    
                    idx_i, idx_j = host_el['node_indices']
                    p1 = next(n['coords'] for n in self.nodes if n['idx'] == idx_i)
                    p2 = next(n['coords'] for n in self.nodes if n['idx'] == idx_j)
                    
                    tendon_angle = t_data.get('local_axis_angle', 0.0)
                    R_tendon = get_rotation_matrix(p1, p2, tendon_angle)
                    
                    F_global = R_tendon.T @ F_local
                    M_global = R_tendon.T @ M_local
                    
                    target_idx = idx_i if end_type == 'I-End' else idx_j
                    target_node_id = next(n['id'] for n in self.nodes if n['idx'] == target_idx)
                    
                    if 'loads' not in self.raw: self.raw['loads'] = []
                    self.raw['loads'].append({
                        'type': 'nodal', 'pattern': pat_name, 'node_id': target_node_id,
                        'fx': float(F_global[0]), 'fy': float(F_global[1]), 'fz': float(F_global[2]),
                        'mx': float(M_global[0]), 'my': float(M_global[1]), 'mz': float(M_global[2]),
                        '_is_tendon_auto': True
                    })
                    count += 1
                    
                for i in range(1, len(discrete_x) - 1):
                    x_prev, e2_prev, e3_prev, _ = elevations[i-1]
                    x_kink, e2_kink, e3_kink, P_kink = elevations[i]
                    x_next, e2_next, e3_next, _ = elevations[i+1]
                    
                    dx_before = x_kink - x_prev
                    dx_after = x_next - x_kink
                    
                    m2_before = (e2_kink - e2_prev) / dx_before if dx_before != 0 else 0.0
                    m2_after = (e2_next - e2_kink) / dx_after if dx_after != 0 else 0.0
                    
                    m3_before = (e3_kink - e3_prev) / dx_before if dx_before != 0 else 0.0
                    m3_after = (e3_next - e3_kink) / dx_after if dx_after != 0 else 0.0
                    
                    u_before = np.array([1.0, m2_before, m3_before])
                    u_before = u_before / np.linalg.norm(u_before)
                    
                    u_after = np.array([1.0, m2_after, m3_after])
                    u_after = u_after / np.linalg.norm(u_after)
                    
                    F_kink_tendon = P_kink * u_after - P_kink * u_before
                    
                    Fx = F_kink_tendon[0]
                    f2 = F_kink_tendon[1]
                    f3 = F_kink_tendon[2]
                    
                    F_local = np.zeros(3)
                    F_local[0] = Fx
                    F_local[2] = f2
                    F_local[1] = -f3
                    
                    ecc_vec = np.array([0.0, -e3_kink, e2_kink])
                    M_local = np.cross(ecc_vec, F_local)
                    
                    if np.max(np.abs(F_local)) > 1e-9 or np.max(np.abs(M_local)) > 1e-9:
                        current_x = 0.0
                        for host_id in t_data.get('host_element_ids', []):
                            host_el = next((e for e in self.elements if e['id'] == host_id), None)
                            if not host_el: continue
                            el_len = host_el['L_total']
                            
                            if current_x - 1e-5 <= x_kink <= current_x + el_len + 1e-5:
                                idx_i, idx_j = host_el['node_indices']
                                p1 = next(n['coords'] for n in self.nodes if n['idx'] == idx_i)
                                p2 = next(n['coords'] for n in self.nodes if n['idx'] == idx_j)
                                
                                tendon_angle = t_data.get('local_axis_angle', 0.0)
                                R_tendon = get_rotation_matrix(p1, p2, tendon_angle)
                                
                                F_global = R_tendon.T @ F_local
                                M_global = R_tendon.T @ M_local
                                
                                rel_dist = max(0.0, min(1.0, (x_kink - current_x) / el_len)) 
                                if 'loads' not in self.raw: self.raw['loads'] = []
                                
                                for axis_idx, dir_str in enumerate(['X', 'Y', 'Z']):
                                    if abs(F_global[axis_idx]) > 1e-9:
                                        self.raw['loads'].append({'type': 'member_point', 'pattern': pat_name, 'element_id': host_id, 'dir': dir_str, 'force': float(F_global[axis_idx]), 'dist': rel_dist, 'is_rel': True, 'coord': 'Global', 'l_type': 'Force', '_is_tendon_auto': True})
                                        count += 1
                                    if abs(M_global[axis_idx]) > 1e-9:
                                        self.raw['loads'].append({'type': 'member_point', 'pattern': pat_name, 'element_id': host_id, 'dir': dir_str, 'force': float(M_global[axis_idx]), 'dist': rel_dist, 'is_rel': True, 'coord': 'Global', 'l_type': 'Moment', '_is_tendon_auto': True})
                                        count += 1
                                break 
                            current_x += el_len
                                 
        if count > 0:
            print(f"      -> Injected {count} equivalent prestress load records.")
