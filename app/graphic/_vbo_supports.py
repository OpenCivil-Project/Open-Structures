import numpy as np
import pyqtgraph.opengl as gl
from core.properties import resolve_link_color

def build_ltha_spring_plates(nodes_dict, links_dict=None, link_props=None, scale=1.0):
    """
    LTHA-mode companion to build_boundary_visuals(): emits ONLY the fixed
    anchor/ground plate meshes for nodal springs and 1-joint links (the ends
    that never move). Build this once when LTHA playback starts and never
    touch it again -- VectorizedLTHAEngine.compute_all_springs() handles the
    moving coil lines every frame. 2-joint links have no fixed end, so they
    contribute nothing here.
    """
    mesh_verts, mesh_faces, mesh_colors = [], [], []
    mesh_idx_offset = 0
    s = scale * 6.0
    c_link = [0.0, 0.0, 0.0, 1.0]

    def add_box(cx, cy, cz, wx, wy, wz, color):
        nonlocal mesh_idx_offset
        v = [
            [cx-wx, cy-wy, cz-wz], [cx+wx, cy-wy, cz-wz], [cx+wx, cy+wy, cz-wz], [cx-wx, cy+wy, cz-wz],
            [cx-wx, cy-wy, cz+wz], [cx+wx, cy-wy, cz+wz], [cx+wx, cy+wy, cz+wz], [cx-wx, cy+wy, cz+wz]
        ]
        f = [
            [0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7],
            [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6],
            [0, 3, 7], [0, 7, 4], [1, 2, 6], [1, 6, 5]
        ]
        mesh_verts.extend(v)
        mesh_faces.extend([[i + mesh_idx_offset for i in face] for face in f])
        for _ in range(8): mesh_colors.append(color)
        mesh_idx_offset += 8

    def add_oriented_box(center, halfs, R_g2l, color):
        nonlocal mesh_idx_offset
        c = np.asarray(center, dtype=np.float64)
        h = np.asarray(halfs, dtype=np.float64)
        v_loc = _CUBE * h[None, :]
        v = c[None, :] + (v_loc @ R_g2l if R_g2l is not None else v_loc)
        mesh_verts.extend(v.tolist())
        mesh_faces.extend([[int(i) + mesh_idx_offset for i in face] for face in _BOX_FACES])
        for _ in range(8):
            mesh_colors.append(color)
        mesh_idx_offset += 8

    for n_id, node in nodes_dict.items():
        x, y, z = node.x, node.y, node.z
        k = getattr(node, 'spring_matrix', None)
        if k is not None:
            diag = np.diag(np.diag(k))
            off_diag = k - diag
            if not np.any(np.abs(off_diag) > 1e-6):
                use_rot = (
                    getattr(node, 'is_rotated', False)
                    and str(getattr(node, 'spring_coord_system', 'LOCAL') or 'LOCAL').strip().upper() == 'LOCAL'
                )
                R_g2l = node.get_local_axes() if use_rot else None
                axes = [
                    (k[0, 0], np.array([1.0, 0.0, 0.0]), [0.90, 0.45, 0.45, 1.0]),
                    (k[1, 1], np.array([0.0, 1.0, 0.0]), [0.45, 0.75, 0.50, 1.0]),
                    (k[2, 2], np.array([0.0, 0.0, -1.0]), [0.45, 0.60, 0.90, 1.0]),
                    (k[3, 3], np.array([-1.0, 0.0, 0.0]), [0.95, 0.75, 0.40, 1.0]),
                    (k[4, 4], np.array([0.0, -1.0, 0.0]), [0.95, 0.75, 0.40, 1.0]),
                    (k[5, 5], np.array([0.0, 0.0, 1.0]), [0.95, 0.75, 0.40, 1.0]),
                ]
                length = 22 * scale
                radius = 3 * scale
                for kval, axis_vec, color in axes:
                    if abs(kval) > 1e-6:
                        world_axis = (axis_vec @ R_g2l) if R_g2l is not None else axis_vec
                        end_pt = np.array([x, y, z]) + world_axis * length
                        plate_half = radius * 1.15
                        thin = s * 0.15
                        wx = thin if abs(axis_vec[0]) > 0.5 else plate_half
                        wy = thin if abs(axis_vec[1]) > 0.5 else plate_half
                        wz = thin if abs(axis_vec[2]) > 0.5 else plate_half
                        if R_g2l is not None:
                            add_oriented_box(end_pt, [wx, wy, wz], R_g2l, color)
                        else:
                            add_box(end_pt[0], end_pt[1], end_pt[2], wx, wy, wz, color)

    if links_dict:
        link_props = link_props or {}
        for lid, link in links_dict.items():
            prop = link_props.get(link['prop_name'])
            if not prop:
                continue
            nodes = link['nodes']
            if len(nodes) == 1:
                nid = nodes[0]
                n = nodes_dict.get(nid) or nodes_dict.get(str(nid))
                if n:
                    ground_z = n.z - s * 2.2
                    link_col = resolve_link_color(link, prop)
                    add_box(n.x, n.y, ground_z - s*0.1, s*1.0, s*1.0, s*0.1, link_col)

    mesh_item = None
    if mesh_verts:
        mesh_item = gl.GLMeshItem(
            vertexes=np.array(mesh_verts, dtype=np.float32),
            faces=np.array(mesh_faces, dtype=np.int32),
            vertexColors=np.array(mesh_colors, dtype=np.float32),
            smooth=False, shader='balloon', glOptions='opaque'
        )
    return mesh_item

_CUBE = np.array([[-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
                  [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]], dtype=np.float64)
_BOX_FACES = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7],
                       [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6],
                       [0, 3, 7], [0, 7, 4], [1, 2, 6], [1, 6, 5]], dtype=np.int64)
_BOX_EDGES = np.array([[0, 1], [1, 2], [2, 3], [3, 0],
                       [4, 5], [5, 6], [6, 7], [7, 4],
                       [0, 4], [1, 5], [2, 6], [3, 7]], dtype=np.int64)
_PYR_FACES = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 4], [0, 4, 1],
                       [1, 2, 3], [1, 3, 4]], dtype=np.int64)
_CUSTOM_FACES = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 4], [0, 4, 1],
                          [5, 2, 1], [5, 3, 2], [5, 4, 3], [5, 1, 4]], dtype=np.int64)

def _sphere_template(bands=8):
    """Unit-sphere verts (V,3) and faces (F,3), same layout the old add_sphere() produced."""
    i = np.arange(bands + 1)[:, None]
    j = np.arange(bands)[None, :]
    lat = np.pi * i / bands
    lon = 2 * np.pi * j / bands
    z = np.broadcast_to(np.cos(lat), (bands + 1, bands))
    r = np.sin(lat)
    x = r * np.cos(lon)
    y = r * np.sin(lon)
    verts = np.stack([x, y, z], axis=-1).reshape(-1, 3)

    faces = []
    for ii in range(bands):
        for jj in range(bands):
            row1, row2 = ii * bands, (ii + 1) * bands
            c1, c2 = jj, (jj + 1) % bands
            p1, p2, p3, p4 = row1 + c1, row1 + c2, row2 + c2, row2 + c1
            faces.append([p1, p2, p4])
            faces.append([p2, p3, p4])
    return verts, np.array(faces, dtype=np.int64)

_SPHERE_V, _SPHERE_F = _sphere_template(8)

class _MeshAcc:
    """Collects many instances of small meshes into one big vertex/face/colour array."""
    def __init__(self):
        self._v, self._f, self._c = [], [], []
        self.n = 0

    def add(self, verts, faces, colors):
        """verts (n,V,3) instance vertices, faces (F,3) local indices, colors (n,4)."""
        n = verts.shape[0]
        if n == 0:
            return
        V = verts.shape[1]
        self._v.append(verts.reshape(-1, 3))
        offs = self.n + np.arange(n, dtype=np.int64) * V
        self._f.append((faces[None, :, :] + offs[:, None, None]).reshape(-1, 3))
        self._c.append(np.repeat(np.asarray(colors, dtype=np.float64), V, axis=0))
        self.n += n * V

    def add_boxes(self, centers, halfs, colors):
        centers = np.asarray(centers, dtype=np.float64).reshape(-1, 3)
        halfs = np.broadcast_to(np.asarray(halfs, dtype=np.float64), centers.shape)
        colors = np.broadcast_to(np.asarray(colors, dtype=np.float64), (len(centers), 4))
        self.add(centers[:, None, :] + _CUBE[None] * halfs[:, None, :], _BOX_FACES, colors)

    def add_template(self, centers, local_verts, faces, color):
        centers = np.asarray(centers, dtype=np.float64).reshape(-1, 3)
        colors = np.broadcast_to(np.asarray(color, dtype=np.float64), (len(centers), 4))
        self.add(centers[:, None, :] + local_verts[None], faces, colors)

    def result(self):
        if self.n == 0:
            return None
        return (np.concatenate(self._v).astype(np.float32),
                np.concatenate(self._f).astype(np.int32),
                np.concatenate(self._c).astype(np.float32))

def _coil_lines(P1, P2, color, radius, turns, lead_frac):
    """
    Vectorised version of the old add_line_spring(): for m springs returns
    (verts (K,3), colors (K,4)) as GL_LINES pairs.  Each spring is a straight
    lead, a helical coil and a straight lead.  Springs shorter than 1e-6 are skipped.
    """
    P1 = np.asarray(P1, dtype=np.float64).reshape(-1, 3)
    P2 = np.asarray(P2, dtype=np.float64).reshape(-1, 3)
    color = np.broadcast_to(np.asarray(color, dtype=np.float64), (len(P1), 4))
    radius = np.broadcast_to(np.asarray(radius, dtype=np.float64), (len(P1),))

    vec = P2 - P1
    L = np.linalg.norm(vec, axis=1)
    ok = L >= 1e-6
    if not ok.any():
        return np.zeros((0, 3)), np.zeros((0, 4))
    P1, P2, vec, L, color, radius = P1[ok], P2[ok], vec[ok], L[ok], color[ok], radius[ok]
    m = len(P1)

    u = vec / L[:, None]
    up = np.tile(np.array([0.0, 0.0, 1.0]), (m, 1))
    up[np.abs(u[:, 2]) > 0.99] = [0.0, 1.0, 0.0]
    v = np.cross(u, up)
    v /= np.linalg.norm(v, axis=1)[:, None]
    w = np.cross(u, v)

    lead1_end = P1 + u * (L * lead_frac)[:, None]
    lead2_start = P2 - u * (L * lead_frac)[:, None]
    coil_len = L * (1.0 - 2.0 * lead_frac)

    total = turns * 12
    t = np.arange(1, total + 1) / total
    ang = t * turns * 2 * np.pi
    centers = lead1_end[:, None, :] + u[:, None, :] * (coil_len[:, None, None] * t[None, :, None])
    pts = centers + radius[:, None, None] * (np.cos(ang)[None, :, None] * v[:, None, :]
                                             + np.sin(ang)[None, :, None] * w[:, None, :])

    poly = np.concatenate([P1[:, None], lead1_end[:, None], pts,
                           lead2_start[:, None], P2[:, None]], axis=1)                        
    verts = np.stack([poly[:, :-1], poly[:, 1:]], axis=2).reshape(-1, 3)                        
    cols = np.repeat(color, (total + 3) * 2, axis=0)
    return verts, cols

def _wire_boxes(centers, halfs, color):
    centers = np.asarray(centers, dtype=np.float64).reshape(-1, 3)
    corners = centers[:, None, :] + _CUBE[None] * halfs
    verts = corners[:, _BOX_EDGES, :].reshape(-1, 3)
    cols = np.tile(np.asarray(color, dtype=np.float64), (len(verts), 1))
    return verts, cols

MASS_SPHERE_RADIUS_FACTOR = 1.45


def build_boundary_visuals(nodes_dict, links_dict=None, link_props=None, scale=1.0,
                            show_1joint_links=True, show_2joint_links=True,
                            show_support_glyphs=True, show_mass_glyphs=True,
                            selected_node_ids=None,
                            node_displacements=None, disp_scale=0.0):
    """
    Generates unified boundary conditions in a single pass:
    - Meshes: Fixed, Pinned, Roller, Custom supports + Coupled Spring warnings.
    - Lines: Standard 6-DOF springs.

    node_displacements: optional {node_id: [dx,dy,dz,rx,ry,rz]} results dict.
    disp_scale: scalar multiplier applied to node_displacements (e.g. deflection_scale * anim_factor).
    When provided, nodal springs and 1-joint links attach to the DISPLACED node
    position, while their ground/anchor ends stay fixed at the node's original
    (undeformed) position. 2-joint links are never displaced.
    """
    s = scale * 6.0

    c_x = [0.90, 0.45, 0.45, 1.0]
    c_y = [0.45, 0.75, 0.50, 1.0]
    c_z = [0.45, 0.60, 0.90, 1.0]
    c_rot = [0.95, 0.75, 0.40, 1.0]
    c_link = [0.0, 0.0, 0.0, 1.0]

    mesh = _MeshAcc()
    line_v, line_c = [], []

    node_displacements = node_displacements or {}
    use_disp = bool(disp_scale) and bool(node_displacements)

    def displaced(n_id, base):
        if use_disp:
            d = node_displacements.get(str(n_id))
            if d is not None:
                return base + np.array(d[:3], dtype=np.float64) * disp_scale
        return base

    fixed, pinned, roller, custom = [], [], [], []
    rot_supports = []
    spr_ids, spr_base, spr_K, spr_R = [], [], [], []
    mass_ids, mass_base, mass_vecs = [], [], []

    for n_id, node in nodes_dict.items():
        is_rot = bool(getattr(node, 'is_rotated', False))
        R_node = node.get_local_axes() if is_rot else None
        r = getattr(node, 'restraints', None)
        if show_support_glyphs and r is not None and any(r):
            pos = (node.x, node.y, node.z)
            if all(r[:3]) and all(r[3:]):
                kind = 'fixed'
            elif all(r[:3]) and not any(r[3:]):
                kind = 'pinned'
            elif r[2] and not any(r[0:2]) and not any(r[3:]):
                kind = 'roller'
            else:
                kind = 'custom'
            if is_rot:
                rot_supports.append((np.array(pos, dtype=np.float64), R_node, kind))
            elif kind == 'fixed':
                fixed.append(pos)
            elif kind == 'pinned':
                pinned.append(pos)
            elif kind == 'roller':
                roller.append(pos)
            else:
                custom.append(pos)

        k = getattr(node, 'spring_matrix', None)
        if k is not None:
            spr_ids.append(n_id)
            spr_base.append((node.x, node.y, node.z))
            spr_K.append(k)
            use_sp_rot = (
                is_rot
                and str(getattr(node, 'spring_coord_system', 'LOCAL') or 'LOCAL').strip().upper() == 'LOCAL'
            )
            spr_R.append(R_node if use_sp_rot else None)

        m = getattr(node, 'mass', None)
        if show_mass_glyphs and m is not None and any(float(v) > 0.0 for v in m):
            mass_ids.append(n_id)
            mass_base.append((node.x, node.y, node.z))
            mass_vecs.append([float(v) for v in m[:6]])

    plate_half = np.array([1.2 * s, 1.2 * s, 0.1 * s])

    if fixed:
        P = np.array(fixed, dtype=np.float64)
        col = [0.40, 0.45, 0.50, 1.0]
        mesh.add_boxes(P + [0, 0, -s], [0.8 * s, 0.8 * s, s], col)
        mesh.add_boxes(P + [0, 0, -2.1 * s], plate_half, col)

    if pinned:
        P = np.array(pinned, dtype=np.float64)
        col = [0.25, 0.55, 0.75, 1.0]
        w, h = 0.8 * s, 1.8 * s
        pyr = np.array([[0, 0, 0], [-w, -w, -h], [w, -w, -h], [w, w, -h], [-w, w, -h]])
        mesh.add_template(P, pyr, _PYR_FACES, col)
        mesh.add_boxes(P + [0, 0, -1.9 * s], plate_half, col)

    if roller:
        P = np.array(roller, dtype=np.float64)
        col = [0.20, 0.65, 0.50, 1.0]
        sph = _SPHERE_V * (0.9 * s) + np.array([0.0, 0.0, -0.9 * s])
        mesh.add_template(P, sph, _SPHERE_F, col)
        mesh.add_boxes(P + [0, 0, -1.9 * s], plate_half, col)

    if custom:
        P = np.array(custom, dtype=np.float64)
        col = [0.85, 0.55, 0.20, 1.0]
        w, h = 0.6 * s, s
        pyr = np.array([[0, 0, 0], [-w, -w, -h], [w, -w, -h], [w, w, -h], [-w, w, -h]])
        mesh.add_template(P, pyr, _PYR_FACES, col)
        bip = np.array([[0, 0, 0], [-w, -w, -s], [w, -w, -s], [w, w, -s], [-w, w, -s], [0, 0, -2 * s]])
        mesh.add_template(P, bip, _CUSTOM_FACES, col)

    if rot_supports:
        def _add_rot_box(center, local_center, halfs, R_g2l, col):
            v = center[None, :] + (local_center[None, :] + _CUBE * np.asarray(halfs)[None, :]) @ R_g2l
            mesh.add(v[None, :, :], _BOX_FACES, np.asarray([col], dtype=np.float64))

        def _add_rot_tpl(center, local_verts, faces, R_g2l, col):
            v = center[None, :] + local_verts @ R_g2l
            mesh.add(v[None, :, :], faces, np.asarray([col], dtype=np.float64))

        for center, R_g2l, kind in rot_supports:
            if kind == 'fixed':
                col = [0.40, 0.45, 0.50, 1.0]
                _add_rot_box(center, np.array([0.0, 0.0, -s]), [0.8 * s, 0.8 * s, s], R_g2l, col)
                _add_rot_box(center, np.array([0.0, 0.0, -2.1 * s]), plate_half, R_g2l, col)
            elif kind == 'pinned':
                col = [0.25, 0.55, 0.75, 1.0]
                w, h = 0.8 * s, 1.8 * s
                pyr = np.array([[0, 0, 0], [-w, -w, -h], [w, -w, -h], [w, w, -h], [-w, w, -h]])
                _add_rot_tpl(center, pyr, _PYR_FACES, R_g2l, col)
                _add_rot_box(center, np.array([0.0, 0.0, -1.9 * s]), plate_half, R_g2l, col)
            elif kind == 'roller':
                col = [0.20, 0.65, 0.50, 1.0]
                sph = _SPHERE_V * (0.9 * s) + np.array([0.0, 0.0, -0.9 * s])
                _add_rot_tpl(center, sph, _SPHERE_F, R_g2l, col)
                _add_rot_box(center, np.array([0.0, 0.0, -1.9 * s]), plate_half, R_g2l, col)
            else:
                col = [0.85, 0.55, 0.20, 1.0]
                w, h = 0.6 * s, s
                pyr = np.array([[0, 0, 0], [-w, -w, -h], [w, -w, -h], [w, w, -h], [-w, w, -h]])
                bip = np.array([[0, 0, 0], [-w, -w, -s], [w, -w, -s], [w, w, -s], [-w, w, -s], [0, 0, -2 * s]])
                _add_rot_tpl(center, pyr, _PYR_FACES, R_g2l, col)
                _add_rot_tpl(center, bip, _CUSTOM_FACES, R_g2l, col)

    if spr_K:
        base = np.array(spr_base, dtype=np.float64)
        struct = np.array([displaced(i, b) for i, b in zip(spr_ids, base)], dtype=np.float64)\
            if use_disp else base
        K = np.asarray(np.stack(spr_K), dtype=np.float64)                                
        eye = np.eye(6, dtype=bool)
        coupled = (np.abs(K[:, ~eye]) > 1e-6).any(axis=1)

        if coupled.any():
            wv, wc = _wire_boxes(base[coupled], 0.8 * s, [0.0, 0.0, 0.0, 1.0])
            line_v.append(wv); line_c.append(wc)

        simple = ~coupled
        if simple.any():
            length = 22 * scale
            radius = 3 * scale
            plate = radius * 1.15
            thin = s * 0.15
            axes = [
                (0, np.array([1.0, 0.0, 0.0]), c_x),
                (1, np.array([0.0, 1.0, 0.0]), c_y),
                (2, np.array([0.0, 0.0, -1.0]), c_z),
                (3, np.array([-1.0, 0.0, 0.0]), c_rot),
                (4, np.array([0.0, -1.0, 0.0]), c_rot),
                (5, np.array([0.0, 0.0, 1.0]), c_rot),
            ]
            has_rot_sp = np.array([r_m is not None for r_m in spr_R], dtype=bool)
            for dof, axis_vec, col in axes:
                sel_unrot = simple & (~has_rot_sp) & (np.abs(K[:, dof, dof]) > 1e-6)
                if sel_unrot.any():
                    end_pt = base[sel_unrot] + axis_vec * length
                    cv, cc = _coil_lines(struct[sel_unrot], end_pt, col, radius, 3, 0.2)
                    line_v.append(cv); line_c.append(cc)
                    halfs = np.where(np.abs(axis_vec) > 0.5, thin, plate)
                    mesh.add_boxes(end_pt, halfs, col)
                sel_rot_idx = np.flatnonzero(simple & has_rot_sp & (np.abs(K[:, dof, dof]) > 1e-6))
                if len(sel_rot_idx):
                    halfs = np.where(np.abs(axis_vec) > 0.5, thin, plate)
                    for idx_r in sel_rot_idx:
                        R_g2l = spr_R[idx_r]
                        world_axis = axis_vec @ R_g2l
                        end_pt = base[idx_r] + world_axis * length
                        cv, cc = _coil_lines(struct[idx_r:idx_r+1], end_pt[None, :], col, radius, 3, 0.2)
                        line_v.append(cv); line_c.append(cc)
                        v_box = end_pt[None, :] + (_CUBE * halfs[None, :]) @ R_g2l
                        mesh.add(v_box[None, :, :], _BOX_FACES, np.asarray([col], dtype=np.float64))

    if mass_vecs:
        base = np.array(mass_base, dtype=np.float64)
        P_mass = np.array([displaced(i, b) for i, b in zip(mass_ids, base)], dtype=np.float64)\
            if use_disp else base
        M_arr = np.asarray(mass_vecs, dtype=np.float64)

        mass_col = [0.72, 0.20, 0.82, 1.0]
        mesh.add_template(P_mass, _SPHERE_V * (MASS_SPHERE_RADIUS_FACTOR * s), _SPHERE_F, mass_col)

        sel_keys = {str(nid) for nid in (selected_node_ids or ())}
        sel_mask = np.array([str(nid) in sel_keys for nid in mass_ids], dtype=bool)
        if sel_mask.any():
            r_in = 1.62 * s
            r_out = 2.85 * s
            head_len = 0.55 * s
            head_w = 0.30 * s
            trans_axes = [
                (0, np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, 1.0, 0.0]), c_x),
                (1, np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]), c_y),
                (2, np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), c_z),
            ]
            for dof, axis_vec, p1_vec, p2_vec, col in trans_axes:
                sel = sel_mask & (M_arr[:, dof] > 0.0)
                if not sel.any():
                    continue
                pts = P_mass[sel]
                p_pos_in = pts + axis_vec * r_in
                p_pos = pts + axis_vec * r_out
                p_neg_in = pts - axis_vec * r_in
                p_neg = pts - axis_vec * r_out
                segs = [p_pos_in, p_pos, p_neg_in, p_neg]
                for perp in (p1_vec, p2_vec):
                    segs.extend([
                        p_pos, p_pos - axis_vec * head_len + perp * head_w,
                        p_pos, p_pos - axis_vec * head_len - perp * head_w,
                        p_neg, p_neg + axis_vec * head_len + perp * head_w,
                        p_neg, p_neg + axis_vec * head_len - perp * head_w,
                    ])
                lv = np.stack(segs, axis=1).reshape(-1, 3)
                lc = np.tile(np.asarray(col, dtype=np.float64), (len(lv), 1))
                line_v.append(lv); line_c.append(lc)

            rot_r = 2.05 * s
            ang = np.linspace(0.25, 0.25 + 1.45 * np.pi, 21)
            cos_a = np.cos(ang)
            sin_a = np.sin(ang)
            tip_len = 0.38 * s
            tip_rad = 0.22 * s
            rot_axes = [
                (3, np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), c_x),
                (4, np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]), c_y),
                (5, np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), c_z),
            ]
            for dof, u_vec, v_vec, col in rot_axes:
                sel = sel_mask & (M_arr[:, dof] > 0.0)
                if not sel.any():
                    continue
                pts = P_mass[sel]
                offsets = rot_r * (cos_a[:, None] * u_vec[None, :] + sin_a[:, None] * v_vec[None, :])
                arc_pts = pts[:, None, :] + offsets[None, :, :]
                arc_segs = np.stack([arc_pts[:, :-1, :], arc_pts[:, 1:, :]], axis=2).reshape(-1, 3)
                rad_end = cos_a[-1] * u_vec + sin_a[-1] * v_vec
                tan_end = -sin_a[-1] * u_vec + cos_a[-1] * v_vec
                tip = arc_pts[:, -1, :]
                wing_a = tip - tan_end * tip_len + rad_end * tip_rad
                wing_b = tip - tan_end * tip_len - rad_end * tip_rad
                tip_segs = np.stack([tip, wing_a, tip, wing_b], axis=1).reshape(-1, 3)
                lv = np.concatenate([arc_segs, tip_segs], axis=0)
                lc = np.tile(np.asarray(col, dtype=np.float64), (len(lv), 1))
                line_v.append(lv); line_c.append(lc)

    if links_dict:
        link_props = link_props or {}
        one_base, one_p1, one_cols = [], [], []
        two_p1, two_p2, two_cols = [], [], []

        for lid, link in links_dict.items():
            prop = link_props.get(link['prop_name'])
            if not prop:
                continue
            nodes = link['nodes']
            link_col = resolve_link_color(link, prop)

            if len(nodes) == 1:
                if not show_1joint_links:
                    continue
                nid = nodes[0]
                n = nodes_dict.get(nid) or nodes_dict.get(str(nid))
                if n:
                    b = np.array([n.x, n.y, n.z], dtype=np.float64)
                    one_base.append(b)
                    one_p1.append(displaced(nid, b))
                    one_cols.append(link_col)

            elif len(nodes) == 2:
                if not show_2joint_links:
                    continue
                nid_i, nid_j = nodes
                n_i = nodes_dict.get(nid_i) or nodes_dict.get(str(nid_i))
                n_j = nodes_dict.get(nid_j) or nodes_dict.get(str(nid_j))
                if n_i and n_j:
                    two_p1.append(displaced(nid_i, np.array([n_i.x, n_i.y, n_i.z], dtype=np.float64)))
                    two_p2.append(displaced(nid_j, np.array([n_j.x, n_j.y, n_j.z], dtype=np.float64)))
                    two_cols.append(link_col)

        if one_base:
            B = np.array(one_base)
            C1 = np.array(one_cols, dtype=np.float64)
            ground = B.copy()
            ground[:, 2] = B[:, 2] - s * 2.2
            cv, cc = _coil_lines(np.array(one_p1), ground, C1, s * 0.5, 4, 0.15)
            line_v.append(cv); line_c.append(cc)
            mesh.add_boxes(ground + [0, 0, -s * 0.1], [s, s, s * 0.1], C1)

        if two_p1:
            C2 = np.array(two_cols, dtype=np.float64)
            cv, cc = _coil_lines(np.array(two_p1), np.array(two_p2), C2, s * 0.6, 5, 0.4)
            line_v.append(cv); line_c.append(cc)

    mesh_item = None
    res = mesh.result()
    if res is not None:
        mv, mf, mc = res
        mesh_item = gl.GLMeshItem(
            vertexes=mv, faces=mf, vertexColors=mc,
            smooth=False, shader='balloon', glOptions='opaque'
        )

    line_item = None
    if line_v:
        lv = np.concatenate(line_v).astype(np.float32)
        lc = np.concatenate(line_c).astype(np.float32)
        if len(lv):
            line_item = gl.GLLinePlotItem(pos=lv, color=lc, mode='lines', width=1.75, antialias=True)

    return mesh_item, line_item
