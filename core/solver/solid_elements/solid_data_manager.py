"""
SolidDataManager  — reads OpenCivil .mf files
===============================================
Replaces the old solid_data_manager.py that expected a custom JSON.
Now reads the same .mf format the rest of OpenCivil uses.

Provides the same interface the SolidAssembler expects:
    dm.nodes        — list of node dicts
    dm.elements     — list of element dicts (populated by SolidMesher later)
    dm.total_dofs   — int  (n_nodes * 3)
    dm.build_load_vector() → np.ndarray (total_dofs,)
"""

import json
import numpy as np
if __package__:
    from ..linear_static.element_library import get_rotation_matrix
else:
    from linear_static.element_library import get_rotation_matrix

class SolidDataManager:
    def __init__(self, mf_path):
        try:
            with open(mf_path, 'r') as f:
                self.raw = json.load(f)
        except FileNotFoundError:
            raise FileNotFoundError(f"SolidDataManager: File not found: {mf_path}")
        except json.JSONDecodeError:
            raise ValueError(f"SolidDataManager: Invalid JSON: {mf_path}")

        self.node_id_to_idx = {}
        self.materials       = {}                        

        self.nodes       = []
        self.rigid_links = []                                                             
        self.elements    = []                                       
        self.total_dofs  = 0
        self.mesh_size   = 0.15                           

        self._load_case  = None                                          

    def process_all(self, case_name="DEAD"):
        """Parse materials, nodes, and load case. Call before assembling."""
        self._parse_materials()
        self._map_nodes()
        self._prepare_load_case(case_name)
        self._map_native_solids()
        self._generate_self_weight()                                        

        print(f"SolidDataManager: {len(self.nodes)} nodes -> {self.total_dofs} DOFs")
        print(f"SolidDataManager: materials = {list(self.materials.keys())}")
        print(f"SolidDataManager: load case = '{self._load_case['name']}' "
              f"patterns = {self._load_case['patterns']}")

    def build_load_vector(self):
        if hasattr(self, 'solid_load_transfer'):
            return self.solid_load_transfer.build(self._load_case['patterns'])
        P = np.zeros(self.total_dofs)
        active = self._load_case['patterns']

        for load in self.raw.get('loads', []):
            if load.get('type') != 'nodal':
                continue
            pat = load.get('pattern', '')
            if pat not in active:
                continue

            scale    = active[pat]
            node_idx = self.node_id_to_idx.get(load['node_id'])
            if node_idx is None:
                print(f"  Warning: load references unknown node id {load['node_id']}, skipped.")
                continue

            start = node_idx * 3
            P[start    ] += load.get('fx', 0.0) * scale
            P[start + 1] += load.get('fy', 0.0) * scale
            P[start + 2] += load.get('fz', 0.0) * scale
        return P

    def _get_section_bbox(self, sec):
        """Returns (width_y, height_z) — mirrors SolidMesher._section_bbox."""
        t = sec.get('type', 'rectangular')
        if t == 'rectangular':  return float(sec.get('b', 0.3)), float(sec.get('h', 0.3))
        if t == 'circular':     return float(sec.get('d', 0.3)), float(sec.get('d', 0.3))
        if t == 'pipe':         return float(sec.get('d', 0.3)), float(sec.get('d', 0.3))
        if t == 'i_section':    return max(float(sec.get('w_top', 0.3)), float(sec.get('w_bot', 0.3))), float(sec.get('h', 0.3))
        if t == 'tube':         return float(sec.get('b', 0.3)), float(sec.get('d', 0.3))
        if t == 'trapezoidal':  return max(float(sec.get('w_top', 0.3)), float(sec.get('w_bot', 0.3))), float(sec.get('d', 0.3))
        if t == 'arbitrary':
            verts = sec.get('vertices', [])
            if verts:
                ys = [v[0] for v in verts]
                zs = [v[1] for v in verts]
                return float(max(ys) - min(ys)), float(max(zs) - min(zs))
        return float(sec.get('b', 0.3)), float(sec.get('h', 0.3))

    def _parse_materials(self):
        for mat in self.raw.get('materials', []):
            self.materials[mat['name']] = {
                'E':   mat['E'],
                'nu':  mat['nu'],
                'rho': mat.get('rho', 0.0),                                 
            }
            for key in ('solid_model', 'solid_material', 'ft', 'fc', 'fy', 'H',
                        'Gf', 'Gc', 'yield_stress', 'hardening_modulus', 'fracture_energy',
                        'compression_fracture_energy'):
                if key in mat:
                    self.materials[mat['name']][key] = mat[key]

    def _map_native_solids(self):
        """Optional native Tet10 connectivity; legacy frame meshing is retained."""
        nodes_by_index = {n['idx']: n for n in self.nodes}
        for element in self.raw.get('solid_elements', []):
            node_ids = element['node_ids']
            if len(node_ids) != 10 or len(set(node_ids)) != 10:
                raise ValueError('Native Tet10 requires ten distinct node_ids')
            try:
                indices = [self.node_id_to_idx[uid] for uid in node_ids]
                material = self.materials[element['mat_name']]
            except KeyError as exc:
                raise ValueError(f'Unknown native solid node or material: {exc}') from exc
            self.elements.append({
                'id': element['id'], 'node_indices': indices,
                'coords': np.array([nodes_by_index[i]['coords'] for i in indices]),
                'material': material,
            })

    def _map_nodes(self):
        user_ids = sorted(n['id'] for n in self.raw['nodes'])
        for idx, uid in enumerate(user_ids):
            self.node_id_to_idx[uid] = idx

        for n in sorted(self.raw['nodes'], key=lambda node: node['id']):
            idx        = self.node_id_to_idx[n['id']]
            raw_res    = n.get('restraints', [False] * 6)

            restraints = [bool(raw_res[i]) if i < len(raw_res) else False for i in range(6)]

            self.nodes.append({
                'id':         n['id'],
                'idx':        idx,
                'coords':     np.array([n['x'], n['y'], n['z']], dtype=float),
                'restraints': restraints,                                   
            })

        self.total_dofs = len(user_ids) * 3

    def _prepare_load_case(self, case_name):
        cases = self.raw.get('load_cases', [])
        case  = next((c for c in cases if c['name'] == case_name), None)

        if case is None and cases:
            case = cases[0]
            print(f"  Warning: load case '{case_name}' not found, "
                  f"using '{case['name']}' instead.")

        if case is None:
            raise ValueError(f"SolidDataManager: No load cases defined in model.")

        patterns = {p[0]: float(p[1]) for p in case.get('loads', [])}

        self._load_case = {
            'name':     case['name'],
            'patterns': patterns,
        }

    def _generate_self_weight(self):
        """
        Injects self-weight as nodal loads after elements are added by SolidMesher.
        Called again by SolidMesher.attach() once elements are populated.
        If elements list is empty now, this is a no-op (will be called again later).
        """
        # Rebuilding loads must be idempotent after preview or remeshing.
        self.raw['loads'] = [load for load in self.raw.get('loads', [])
                             if not load.get('_solid_self_weight', False)]
        if not self.elements:
            return                                                              

        active = self._load_case['patterns']

        sw_patterns = {}
        for pat in self.raw.get('load_patterns', []):
            if pat['name'] in active and pat.get('sw_mult', 0.0) != 0.0:
                sw_patterns[pat['name']] = pat['sw_mult']

        if not sw_patterns:
            return

        count = 0
        if __package__:
            from .tet10 import Tet10Kinematics, EDGES
        else:
            from tet10 import Tet10Kinematics, EDGES

        for el in self.elements:
            mat = el['material']
            rho = mat.get('rho', 0.0)                                         
            if rho <= 0:
                continue

            coords = np.asarray(el['coords'])
            midpoints = np.array([(coords[i]+coords[j])/2 for i, j in EDGES])
            scale = np.linalg.norm(np.ptp(coords, axis=0))
            affine = np.allclose(coords[4:], midpoints, rtol=0, atol=scale*1e-12)
            # OpenCivil rho is weight density (force/volume), as in the
            # existing frame exporter. Do not multiply it by gravity again.
            equivalent = Tet10Kinematics(coords, quadrature='four' if affine else 'duffy4').body_force([0, 0, -rho])

            for pat_name, total_scale in sw_patterns.items():
                                                                             
                for i_local, n_idx in enumerate(el['node_indices']):
                    
                    self.raw.setdefault('loads', []).append({
                        'type':    'nodal',
                        'pattern': pat_name,
                        'node_id': self.nodes[n_idx]['id'],
                        'fx': equivalent[i_local*3] * total_scale,
                        'fy': equivalent[i_local*3+1] * total_scale,
                        'fz': equivalent[i_local*3+2] * total_scale,
                        'mx': 0.0, 'my': 0.0, 'mz': 0.0,
                        '_solid_self_weight': True,
                    })
                    count += 1
        if count:
            print(f"  SolidDataManager: injected {count} self-weight nodal loads "
                  f"for patterns {list(sw_patterns.keys())}")
            
    def prep_submodel_boundaries(self, selected_element_ids, linear_results_path):
        """
        Identifies the boundary 'Cut Nodes' between selected and unselected elements,
        extracts their global displacements, and preps them as fixed boundaries.
        """
        import json
        
        print("SolidDataManager: Prepping Submodel Boundaries...")
        
        try:
            with open(linear_results_path, 'r') as f:
                results = json.load(f)
        except Exception as e:
            raise RuntimeError(f"Could not load linear results from {linear_results_path}: {e}")
            
        displacements = results.get("displacements", {})
        
        selected_nodes = set()
        unselected_nodes = set()
        
        for el in self.raw.get('elements', []):
            if el['id'] in selected_element_ids:
                selected_nodes.add(el['n1_id'])
                selected_nodes.add(el['n2_id'])
            else:
                unselected_nodes.add(el['n1_id'])
                unselected_nodes.add(el['n2_id'])
                
        cut_nodes = selected_nodes.intersection(unselected_nodes)
        
        for n in self.raw.get('nodes', []):
            if n['id'] in selected_nodes and any(n.get('restraints', [False]*6)):
                cut_nodes.add(n['id'])

        print(f"  -> Identified Cut Nodes: {list(cut_nodes)}")

        self.prescribed_displacements = {}                                                  
        
        count = 0
        for n in self.nodes:
            if n['id'] in cut_nodes:
                nid_str = str(n['id'])
                if nid_str in displacements:
                                                                                      
                    self.prescribed_displacements[n['idx']] = displacements[nid_str]
                    
                    n['restraints'] = [True, True, True, True, True, True]
                    count += 1
                else:
                    print(f"  Warning: Cut Node {n['id']} not found in linear results!")
                    
        print(f"  -> Loaded exact global displacements for {count} boundary nodes.")

    def prep_submodel_boundaries_force_based(self, selected_element_ids,
                                              linear_results_path, matrices_path):
        """
        Force-based submodeling.

        Instead of imposing global displacements at cut nodes (which requires
        the K_fs * U_s partition trick), this method:
          1. Computes the internal end-forces at the cut from the global frame solution
          2. Applies them as external nodal loads on the rigid-link master DOFs
          3. Real support nodes inside the selection still get disp=0 BCs to kill RBD

        Inputs
        ------
        selected_element_ids : set/list of frame element IDs in the submodel
        linear_results_path  : path to  *_results.json  (displacements per node)
        matrices_path        : path to  *_matrices.json (k, t, fef per element)

        Outputs stored on self
        ----------------------
        self.cut_node_forces              : {node_id: np.array(6,) global}
        self.cut_nodes                    : set of node IDs with force BCs
        self.support_nodes_in_selection   : set of node IDs with disp=0 BCs
        """
        import json

        print("SolidDataManager: Prepping Force-Based Submodel Boundaries...")

        try:
            with open(linear_results_path, 'r') as f:
                results = json.load(f)
            with open(matrices_path, 'r') as f:
                matrices = json.load(f)
        except Exception as e:
            raise RuntimeError(f"Could not load results/matrices: {e}")

        displacements = results.get("displacements", {})

        selected_nodes   = set()
        unselected_nodes = set()

        for el in self.raw.get('elements', []):
            ni, nj = el['n1_id'], el['n2_id']
            if el['id'] in selected_element_ids:
                selected_nodes.add(ni)
                selected_nodes.add(nj)
            else:
                unselected_nodes.add(ni)
                unselected_nodes.add(nj)

        boundary_cut_nodes = selected_nodes & unselected_nodes

        support_nodes_in_selection = set()
        for n in self.raw.get('nodes', []):
            if n['id'] in selected_nodes and any(n.get('restraints', [False] * 6)):
                support_nodes_in_selection.add(n['id'])

        all_rigid_link_nodes = boundary_cut_nodes | support_nodes_in_selection

        print(f"  -> Boundary cut nodes  (force BCs) : {sorted(boundary_cut_nodes)}")
        print(f"  -> Support nodes in selection (disp=0): {sorted(support_nodes_in_selection)}")

        self.cut_node_forces = {}                                            

        for el in self.raw.get('elements', []):
            if el['id'] in selected_element_ids:
                continue                                          

            ni_id, nj_id = el['n1_id'], el['n2_id']
            ni_is_cut = ni_id in boundary_cut_nodes
            nj_is_cut = nj_id in boundary_cut_nodes

            if not ni_is_cut and not nj_is_cut:
                continue                                 

            str_id = str(el['id'])
            if str_id not in matrices:
                print(f"  Warning: No matrix data for element {el['id']}, skipping.")
                continue

            mat_data = matrices[str_id]
            k   = np.array(mat_data['k'])                           
            t   = np.array(mat_data['t'])                                   
            fef = np.array(mat_data['fef'])                                 

            u_i = np.array(displacements.get(str(ni_id), [0.0] * 6))
            u_j = np.array(displacements.get(str(nj_id), [0.0] * 6))
            u_global_12 = np.concatenate([u_i, u_j])

            end_forces_local = k @ (t @ u_global_12) + fef

            R_3x3 = t[0:3, 0:3]

            def _to_global(F_loc6):
                """Rotate a 6-DOF local force vector to global coords."""
                out = np.zeros(6)
                out[0:3] = R_3x3.T @ F_loc6[0:3]           
                out[3:6] = R_3x3.T @ F_loc6[3:6]            
                return out

            if ni_is_cut:
                F_g = _to_global(end_forces_local[0:6])
                                                                    
                self.cut_node_forces[ni_id] = (
                    self.cut_node_forces.get(ni_id, np.zeros(6)) - F_g
                )

            if nj_is_cut:
                F_g = _to_global(end_forces_local[6:12])
                                                                    
                self.cut_node_forces[nj_id] = (
                    self.cut_node_forces.get(nj_id, np.zeros(6)) - F_g
                )

        print(f"  -> Computed cut forces for {len(self.cut_node_forces)} boundary nodes:")
        for nid, F in self.cut_node_forces.items():
            print(f"     Node {nid}: "
                  f"Fx={F[0]:.3f}  Fy={F[1]:.3f}  Fz={F[2]:.3f} | "
                  f"Mx={F[3]:.3f}  My={F[4]:.3f}  Mz={F[5]:.3f}")

        self.cut_nodes                  = boundary_cut_nodes
        self.support_nodes_in_selection = support_nodes_in_selection

        for n in self.nodes:
            if n['id'] in all_rigid_link_nodes:
                n['restraints'] = [True, True, True, True, True, True]

        print(f"  -> Force-based boundary prep complete. "
              f"{len(all_rigid_link_nodes)} rigid-link nodes flagged.")

if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "test.mf"

    dm = SolidDataManager(path)
    dm.process_all(case_name="DEAD")

    print(f"\nFirst 3 nodes:")
    for n in dm.nodes[:3]:
        print(f"  id={n['id']}  idx={n['idx']}  "
              f"coords={n['coords']}  restraints={n['restraints']}")

    P = dm.build_load_vector()
    nonzero = [(i, v) for i, v in enumerate(P) if abs(v) > 1e-9]
    print(f"\nLoad vector non-zeros ({len(nonzero)} entries):")
    for i, v in nonzero[:10]:
        print(f"  DOF {i}: {v:.4e}")
