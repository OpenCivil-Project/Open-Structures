"""
SolidMesher — OpenCivil (Gmsh Edition)
=======================================
Converts frame elements from a .mf model into a conforming Tet10 solid mesh
using the Gmsh OpenCASCADE kernel. 

Features:
- Boolean fragments of overlapping members, preserving joint interfaces.
- Unstructured tetrahedral meshing.
- Automatic boundary condition mapping to joint faces.
"""

import numpy as np
import gmsh
from functools import wraps
from threading import RLock
if __package__:
    from ..linear_static.element_library import get_rotation_matrix
else:
    from linear_static.element_library import get_rotation_matrix

_GMSH_LOCK = RLock()


def _gmsh_session(method):
    """Serialize this global library and finalize even when meshing fails."""
    @wraps(method)
    def run(*args, **kwargs):
        with _GMSH_LOCK:
            if gmsh.isInitialized():
                raise RuntimeError('Solid meshing requires its own Gmsh session')
            gmsh.initialize(interruptible=False)
            try:
                return method(*args, **kwargs)
            finally:
                gmsh.finalize()
    return run


class SolidMesher:
    def __init__(self, solid_data_manager, mesh_size=0.15, merge_tol=1e-6, **kwargs):
        """
        Args:
            solid_data_manager : SolidDataManager (process_all() already called)
            mesh_size          : Target edge length for the tetrahedral mesh
            merge_tol          : Tolerance for node distance checks
        """
        self.dm        = solid_data_manager
        self.mesh_size = mesh_size
        self.merge_tol = merge_tol

        self._frame_nodes = list(self.dm.nodes)

    @_gmsh_session
    def mesh_all(self):
        """
        Builds CSG geometry, meshes via Gmsh, and populates dm.
        """
        raw_elements  = self.dm.raw.get('elements', [])
        raw_sections  = {s['name']: s for s in self.dm.raw.get('sections', [])}
        for el in raw_elements:
            sec = raw_sections.get(el.get('sec_name'))
            if sec and sec.get('type') == 'nonprismatic':
                raise ValueError(
                    f"Solid meshing does not support nonprismatic frame section '{sec.get('name')}' "
                    f"(Element {el.get('id')})."
                )
        raw_nodes_map = {n['id']: n for n in self.dm.raw['nodes']}

        print(f"SolidMesher: Building geometry in Gmsh (mesh_size={self.mesh_size})...")

        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("OpenCivil_Joint")

        vols = []
        global_mat = self._material_for_frames(raw_elements, raw_sections)

        for el in raw_elements:
            sec = raw_sections.get(el['sec_name'])
            if not sec: continue

            if global_mat is None:
                mat_name = sec.get('mat_name', list(self.dm.materials.keys())[0])
                global_mat = self.dm.materials.get(mat_name)

            b, h = self._section_bbox(sec)
            n1d = raw_nodes_map[el['n1_id']]
            n2d = raw_nodes_map[el['n2_id']]
            p1  = np.array([n1d['x'], n1d['y'], n1d['z']], dtype=float)
            p2  = np.array([n2d['x'], n2d['y'], n2d['z']], dtype=float)

            off_i = np.array(el.get('off_i', [0.0, 0.0, 0.0]), dtype=float)
            off_j = np.array(el.get('off_j', [0.0, 0.0, 0.0]), dtype=float)
            p1_adj = p1 + off_i
            p2_adj = p2 + off_j

            L = np.linalg.norm(p2_adj - p1_adj)
            if L < 1e-9: continue

            cardinal = el.get('cardinal', 10)
            cp_y, cp_z = self._cardinal_offset(cardinal, b, h)

            vol_tag = self._add_section_volume(sec, L, cp_y, cp_z)
            if vol_tag is None:
                continue

            T = self._get_transform_matrix(p1_adj, p2_adj, el.get('beta', 0.0))
            gmsh.model.occ.affineTransform([(3, vol_tag)], T)
            vols.append((3, vol_tag))

        if not vols:
            print("  SolidMesher: No valid volumes generated.")
            return

        print("  SolidMesher: Creating conforming member/joint interfaces...")
        if len(vols) > 1:
            gmsh.model.occ.fragment([vols[0]], vols[1:])
        gmsh.model.occ.synchronize()

        gmsh.model.occ.removeAllDuplicates()
        gmsh.model.occ.synchronize()

        print("  SolidMesher: Generating Tet10 mesh...")
        gmsh.option.setNumber("Mesh.CharacteristicLengthMin", self.mesh_size)
        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", self.mesh_size)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        
        gmsh.model.mesh.generate(3)

        self._extract_and_populate(global_mat, raw_elements, raw_sections)

        self.dm._generate_self_weight()

        print(f"SolidMesher: done. "
              f"{len(self.dm.nodes)} nodes, "
              f"{len(self.dm.elements)} elements, "
              f"{self.dm.total_dofs} DOFs.")

    @_gmsh_session
    def mesh_subset(self, selected_element_ids):
        """
        Builds CSG geometry ONLY for the selected frame elements,
        meshes via Gmsh, and populates dm.
        """
        raw_elements  = self.dm.raw.get('elements', [])
        
        target_elements = [el for el in raw_elements if el['id'] in selected_element_ids]
        
        if not target_elements:
            print("  SolidMesher: No valid elements selected for submodeling.")
            return

        raw_sections  = {s['name']: s for s in self.dm.raw.get('sections', [])}
        raw_nodes_map = {n['id']: n for n in self.dm.raw['nodes']}

        print(f"SolidMesher: Building subset geometry for elements {selected_element_ids} (mesh_size={self.mesh_size})...")

        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("OpenCivil_Submodel")

        vols = []
        global_mat = self._material_for_frames(target_elements, raw_sections)

        for el in target_elements:
            sec = raw_sections.get(el['sec_name'])
            if not sec: continue

            if global_mat is None:
                mat_name = sec.get('mat_name', list(self.dm.materials.keys())[0])
                global_mat = self.dm.materials.get(mat_name)

            b, h = self._section_bbox(sec)
            n1d = raw_nodes_map[el['n1_id']]
            n2d = raw_nodes_map[el['n2_id']]
            p1  = np.array([n1d['x'], n1d['y'], n1d['z']], dtype=float)
            p2  = np.array([n2d['x'], n2d['y'], n2d['z']], dtype=float)

            off_i = np.array(el.get('off_i', [0.0, 0.0, 0.0]), dtype=float)
            off_j = np.array(el.get('off_j', [0.0, 0.0, 0.0]), dtype=float)
            p1_adj = p1 + off_i
            p2_adj = p2 + off_j

            L = np.linalg.norm(p2_adj - p1_adj)
            if L < 1e-9: continue

            cardinal = el.get('cardinal', 10)
            cp_y, cp_z = self._cardinal_offset(cardinal, b, h)

            vol_tag = self._add_section_volume(sec, L, cp_y, cp_z)
            if vol_tag is None:
                continue

            T = self._get_transform_matrix(p1_adj, p2_adj, el.get('beta', 0.0))
            gmsh.model.occ.affineTransform([(3, vol_tag)], T)
            vols.append((3, vol_tag))

        if not vols:
            print("  SolidMesher: No valid volumes generated for subset.")
            return

        print("  SolidMesher: Creating conforming subset interfaces...")
        if len(vols) > 1:
            gmsh.model.occ.fragment([vols[0]], vols[1:])
        gmsh.model.occ.synchronize()

        print("  SolidMesher: Generating Tet10 mesh for subset...")
        gmsh.option.setNumber("Mesh.CharacteristicLengthMin", self.mesh_size)
        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", self.mesh_size)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        
        gmsh.model.mesh.generate(3)

        self._extract_and_populate(global_mat, target_elements, raw_sections)

        self.dm._generate_self_weight()

        print(f"SolidMesher: Subset meshing done. "
              f"{len(self.dm.nodes)} nodes, "
              f"{len(self.dm.elements)} elements, "
              f"{self.dm.total_dofs} DOFs.")

    def _material_for_frames(self, elements, sections):
        """A fused mesh presently has one material; never misassign another."""
        names = set()
        for element in elements:
            section = sections.get(element.get('sec_name'))
            if section is None:
                raise ValueError(f"Unknown solid source section {element.get('sec_name')}")
            name = section.get('mat_name')
            if name not in self.dm.materials:
                raise ValueError(f"Unknown solid source material {name}")
            names.add(name)
        if len(names) > 1:
            raise ValueError('The fused solid mesh requires one host material; separate concrete/steel material domains are not yet supported')
        return self.dm.materials[next(iter(names))] if names else None

    def _add_section_volume(self, sec, L, cp_y=0.0, cp_z=0.0):
        """
        Creates a Gmsh OCC volume for the given section extruded along local X (length L).
        cp_y, cp_z : cardinal point offsets in local Y and Z.
        Returns the volume tag, or None on failure.

        Section types handled:
            rectangular  → addBox  (same as before)
            circular     → addCylinder
            pipe         → addCylinder outer − inner (BooleanCut)
            i_section    → polygon extrude  (I-shape outline)
            tube         → polygon extrude  (hollow rectangle outline)
            trapezoidal  → polygon extrude  (trapezoid outline)
            general / *  → falls back to rectangular bbox
        """
        t = sec.get('type', 'rectangular')

        if t == 'rectangular':
            b, h = float(sec['b']), float(sec['h'])
            return gmsh.model.occ.addBox(0, -b/2 + cp_y, -h/2 + cp_z, L, b, h)

        elif t == 'circular':
            r = float(sec['d']) / 2.0
                                                                   
            return gmsh.model.occ.addCylinder(0, cp_y, cp_z, L, 0, 0, r)

        elif t == 'pipe':
            r_out = float(sec['d']) / 2.0
            t_thk = float(sec.get('t', r_out * 0.1))
            r_in  = max(r_out - t_thk, 1e-6)
            outer = gmsh.model.occ.addCylinder(0, cp_y, cp_z, L, 0, 0, r_out)
            inner = gmsh.model.occ.addCylinder(0, cp_y, cp_z, L, 0, 0, r_in)
            result, _ = gmsh.model.occ.cut([(3, outer)], [(3, inner)])
            return result[0][1] if result else None

        elif t == 'i_section':
            h     = float(sec['h'])
            wt    = float(sec.get('w_top', 0.2))
            tt    = float(sec.get('t_top', 0.012))
            wb    = float(sec.get('w_bot', 0.2))
            tb    = float(sec.get('t_bot', 0.012))
            tw    = float(sec.get('t_web', 0.008))
                                                                     
            y0, z0 = cp_y, cp_z
            hw = h / 2.0                                        

            pts_yz = [
                                             
                (-wb/2,  -hw), ( wb/2,  -hw),
                                        
                ( wb/2,  -hw + tb), ( tw/2, -hw + tb),
                                         
                ( tw/2,   hw - tt),
                                         
                ( wt/2,   hw - tt), ( wt/2,  hw), (-wt/2,  hw),
                (-wt/2,   hw - tt),
                                          
                (-tw/2,   hw - tt), (-tw/2, -hw + tb),
                (-wb/2,  -hw + tb),
            ]
            return self._extrude_polygon(pts_yz, L, y0, z0)

        elif t == 'arbitrary':
            pts_yz = sec.get('vertices', [])
            if not pts_yz or len(pts_yz) < 3:
                print("  Warning: Arbitrary section has missing or invalid vertices.")
                return None
            return self._extrude_polygon(pts_yz, L, cp_y, cp_z)

        elif t == 'tube':
            d  = float(sec.get('d', 0.2))               
            b  = float(sec.get('b', 0.15))              
            tf = float(sec.get('tf', 0.01))                   
            tw = float(sec.get('tw', 0.01))                
            y0, z0 = cp_y, cp_z
            hw, hb = d / 2.0, b / 2.0
                                                   
            outer = gmsh.model.occ.addBox(0, -hb + y0, -hw + z0, L, b, d)
            i_b   = max(b - 2*tw, 1e-4)
            i_d   = max(d - 2*tf, 1e-4)
            inner = gmsh.model.occ.addBox(0, -(i_b/2) + y0, -(i_d/2) + z0, L, i_b, i_d)
            result, _ = gmsh.model.occ.cut([(3, outer)], [(3, inner)])
            return result[0][1] if result else None

        elif t == 'trapezoidal':
            d    = float(sec['d'])
            w_top = float(sec.get('w_top', 0.2))
            w_bot = float(sec.get('w_bot', 0.3))
            y0, z0 = cp_y, cp_z
            hw = d / 2.0
            pts_yz = [
                (-w_bot/2, -hw), ( w_bot/2, -hw),
                ( w_top/2,  hw), (-w_top/2,  hw),
            ]
            return self._extrude_polygon(pts_yz, L, y0, z0)

        else:
            b = float(sec.get('b', 0.3))
            h = float(sec.get('h', 0.3))
            return gmsh.model.occ.addBox(0, -b/2 + cp_y, -h/2 + cp_z, L, b, h)

    def _extrude_polygon(self, pts_yz, L, offset_y=0.0, offset_z=0.0):
        """
        Helper: creates a closed polygon in the Y-Z plane at X=0,
        then extrudes it along +X by length L.
        pts_yz : list of (y, z) tuples (already centred / offset as needed)
        Returns the resulting volume tag.
        """
        pt_tags = []
        for (y, z) in pts_yz:
            pt_tags.append(gmsh.model.occ.addPoint(0, y + offset_y, z + offset_z))

        line_tags = []
        n = len(pt_tags)
        for i in range(n):
            line_tags.append(gmsh.model.occ.addLine(pt_tags[i], pt_tags[(i+1) % n]))

        loop = gmsh.model.occ.addCurveLoop(line_tags)
        surf = gmsh.model.occ.addPlaneSurface([loop])

        extruded = gmsh.model.occ.extrude([(2, surf)], L, 0, 0)
                                                                  
        for dim, tag in extruded:
            if dim == 3:
                return tag
        return None

    def _section_bbox(self, sec):
        """Returns (width_y, height_z) bounding box in local frame."""
        t = sec.get('type', 'rectangular')
        if t == 'rectangular':  return float(sec['b']), float(sec['h'])
        if t == 'circular':     return float(sec['d']), float(sec['d'])
        if t == 'pipe':         return float(sec['d']), float(sec['d'])
        if t == 'i_section':    return max(float(sec.get('w_top', 0.3)), float(sec.get('w_bot', 0.3))), float(sec['h'])
        if t == 'tube':         return float(sec.get('b', 0.3)), float(sec.get('d', 0.3))
        if t == 'trapezoidal':  return max(float(sec.get('w_top', 0.3)), float(sec.get('w_bot', 0.3))), float(sec['d'])
        if t == 'arbitrary':
            verts = sec.get('vertices', [])
            if verts:
                ys = [v[0] for v in verts]
                zs = [v[1] for v in verts]
                return float(max(ys) - min(ys)), float(max(zs) - min(zs))
            
    def _cardinal_offset(self, cardinal, b, h):
        """
        Returns (offset_y, offset_z) in local coords to shift box origin.
        Matches the sign convention from mesh.py exactly.
        """
        offsets = {
            1:  (+b/2,  +h/2),                
            2:  ( 0.0,  +h/2),                  
            3:  (-b/2,  +h/2),                 
            4:  (+b/2,   0.0),                
            5:  ( 0.0,   0.0),                             
            6:  (-b/2,   0.0),                 
            7:  (+b/2,  -h/2),             
            8:  ( 0.0,  -h/2),               
            9:  (-b/2,  -h/2),              
            10: ( 0.0,   0.0),                         
            11: ( 0.0,   0.0),                                           
        }
        return offsets.get(cardinal, (0.0, 0.0))

    def _get_transform_matrix(self, p1, p2, beta_deg):
        """Builds a 4x4 row-major affine transformation matrix for Gmsh."""
        R = get_rotation_matrix(p1, p2, beta_deg)
        
        vx_frame = R[0]
        vy_frame = R[1]
        vz_frame = R[2]

        x_g = vx_frame
        y_g = vy_frame 
        z_g = vz_frame 

        return [
            x_g[0], y_g[0], z_g[0], p1[0],
            x_g[1], y_g[1], z_g[1], p1[1],
            x_g[2], y_g[2], z_g[2], p1[2],
            0.0,    0.0,    0.0,    1.0
        ]

    def _extract_and_populate(self, mat, raw_elements, raw_sections):
        """Extracts Gmsh data into OpenCivil's DataManager."""
        nodeTags, coords_flat, _ = gmsh.model.mesh.getNodes()
        coords = coords_flat.reshape(-1, 3)
        
        tag_to_idx = {tag: i for i, tag in enumerate(nodeTags)}

        new_nodes = []
        for i, c in enumerate(coords):
            new_nodes.append({
                'id':         i + 1,
                'idx':        i,
                'coords':     np.array(c, dtype=float),
                'restraints': [False, False, False],
                'is_midedge': False
            })

        raw_nodes_map_local = {n['id']: n for n in self.dm.raw['nodes']}
        self.dm.rigid_links = []

        for fn in self._frame_nodes:
            if not any(fn['restraints']):
                continue

            slave_indices = set()
            connected_count = 0
            for el in raw_elements:
                n1d = raw_nodes_map_local.get(el['n1_id'])
                n2d = raw_nodes_map_local.get(el['n2_id'])
                if n1d is None or n2d is None:
                    continue
                p1 = np.array([n1d['x'], n1d['y'], n1d['z']], dtype=float)
                p2 = np.array([n2d['x'], n2d['y'], n2d['z']], dtype=float)
                p1 += np.asarray(el.get('off_i', [0., 0., 0.]), dtype=float)
                p2 += np.asarray(el.get('off_j', [0., 0., 0.]), dtype=float)
                endpoint = None
                if el['n1_id'] == fn['id']:
                    endpoint = p1
                elif el['n2_id'] == fn['id']:
                    endpoint = p2
                if endpoint is not None and np.linalg.norm(p2-p1) > 1e-9:
                    connected_count += 1
                    rotation = get_rotation_matrix(p1, p2, el.get('beta', 0.))
                    sec  = raw_sections.get(el.get('sec_name', ''), {})
                    sb, sh = self._section_bbox(sec)
                    cp_y, cp_z = self._cardinal_offset(el.get('cardinal', 10), sb, sh)
                    y_bounds, z_bounds = (-sb/2, sb/2), (-sh/2, sh/2)
                    if sec.get('type') == 'arbitrary' and sec.get('vertices'):
                        vertices = np.asarray(sec['vertices'], dtype=float)
                        y_bounds = (vertices[:, 0].min(), vertices[:, 0].max())
                        z_bounds = (vertices[:, 1].min(), vertices[:, 1].max())
                    tolerance = max(self.merge_tol, np.linalg.norm(p2-p1)*1e-9)
                    local = (coords-endpoint) @ rotation.T
                    on_cap = ((np.abs(local[:, 0]) <= tolerance)
                              & (local[:, 1] >= y_bounds[0]-cp_y-tolerance)
                              & (local[:, 1] <= y_bounds[1]-cp_y+tolerance)
                              & (local[:, 2] >= z_bounds[0]-cp_z-tolerance)
                              & (local[:, 2] <= z_bounds[1]-cp_z+tolerance))
                    slave_indices.update(np.flatnonzero(on_cap).tolist())
            if connected_count and not slave_indices:
                raise ValueError(f"No mesh nodes on the support section at joint {fn['id']}; refine or partition the mesh at that joint")
            if slave_indices:
                self.dm.rigid_links.append({
                    'master_coords': fn['coords'].copy(),
                    'restraints': fn['restraints'],
                    'slave_indices': sorted(slave_indices)
                })

        self.dm.node_id_to_idx = {n['id']: n['idx'] for n in new_nodes}
        self.dm.nodes          = new_nodes
        self.dm.total_dofs     = len(new_nodes) * 3

        for rl in self.dm.rigid_links:
            rl['master_dof_start'] = self.dm.total_dofs
            self.dm.total_dofs += 6

        elemTypes, elemTags, elemNodeTags = gmsh.model.mesh.getElements(dim=3)
        new_elems = []
        
        if 11 in elemTypes:  
            type_idx = list(elemTypes).index(11)
                                                          
            # Gmsh type 11 ends with midsides 03,23,13; the solid
            # formulation uses 03,13,23. Verify against Gmsh's actual local
            # node coordinates in test_solid_gmsh.py, not documentation labels.
            tet_tags = elemNodeTags[type_idx].reshape(-1, 10)[:,
                [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]]
            
            for eid, t_tags in enumerate(tet_tags):
                n_indices = [tag_to_idx[t] for t in t_tags]

                for n_idx in n_indices[4:]:
                    new_nodes[n_idx]['is_midedge'] = True
                
                new_elems.append({
                    'id':           eid + 1,
                    'node_indices': n_indices,
                    'coords':       np.array([coords[i] for i in n_indices], dtype=float),
                    'material':     mat,
                })

        self.dm.elements = new_elems
        self._remap_loads(raw_elements)

    def _remap_loads(self, frame_elements=None):
        """Attach consistent section-resultant transfer without changing .mf loads."""
        if frame_elements is None:
            frame_elements = self.dm.raw.get('elements', [])
        if not frame_elements:
            return
        if __package__:
            from .solid_load_transfer import SolidFrameLoadTransfer
        else:
            from solid_load_transfer import SolidFrameLoadTransfer
        self.dm.solid_load_transfer = SolidFrameLoadTransfer(
            self.dm, frame_elements, self._section_bbox, self._cardinal_offset)


def patch_data_manager(dm):
    dm.sections_raw = {
        s['name']: {'mat_name': s['mat_name']}
        for s in dm.raw.get('sections', [])
    }
