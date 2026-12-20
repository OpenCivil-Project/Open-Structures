"""Structured rectangular-prism Hex8 meshing with explicit geometry gates."""
from copy import deepcopy
from itertools import combinations, product
from types import MethodType
import numpy as np
from core.solver.linear_static.element_library import get_rotation_matrix
from core.solver.solid_elements.frame_reinforcement import _cardinal_shift
from .hex8 import Hex8Kinematics

def _positive(value, label):
    value = float(value)
    if not np.isfinite(value) or value <= 0:
        raise ValueError(f'{label} must be finite and positive')
    return value

def _prism(dm, frame, mesh_size):
    if frame.get('type') not in (None, 'frame', 'Frame', 'beam', 'Beam'):
        raise ValueError('Structured Hex8 supports straight frame members only')
    if any(frame.get(key) for key in ('curve', 'curvature', 'arc', 'control_points', 'curved')):
        raise ValueError('Structured Hex8 does not support curved members')
    sections = {section['name']: section for section in dm.raw.get('sections', [])}
    nodes = {node['id']: node for node in dm.raw['nodes']}
    section = sections[frame['sec_name']]
    if section.get('type') == 'nonprismatic':
        raise ValueError(
            f"Structured Hex8 solid meshing does not support nonprismatic frame section '{section.get('name')}'."
        )
    if section.get('type', 'rectangular') != 'rectangular':
        raise ValueError('Structured Hex8 requires rectangular frame sections')
    width, height = _positive(section['b'], 'Hex8 width'), _positive(section['h'], 'Hex8 height')
    points = [np.array([nodes[uid][axis] for axis in ('x', 'y', 'z')], dtype=float)
              for uid in (frame['n1_id'], frame['n2_id'])]
    offsets = [np.asarray(frame.get(key, [0., 0., 0.]), dtype=float) for key in ('off_i', 'off_j')]
    if any(offset.shape != (3,) or not np.all(np.isfinite(offset)) for offset in offsets):
        raise ValueError('Structured Hex8 requires three finite global offsets')
    p1, p2 = [point+offset for point, offset in zip(points, offsets)]
    length = _positive(np.linalg.norm(p2-p1), 'Hex8 member length')
    beta = float(frame.get('beta', 0.))
    if not np.isfinite(beta):
        raise ValueError('Structured Hex8 beta must be finite, in degrees')
    rotation = get_rotation_matrix(p1, p2, beta)
    if not np.allclose(rotation @ rotation.T, np.eye(3), rtol=0, atol=1e-10) or np.linalg.det(rotation) <= 0:
        raise ValueError('Structured Hex8 needs a proper orthonormal frame rotation')
    cp_y, cp_z = _cardinal_shift(frame.get('cardinal', 10), width, height)
    counts = tuple(max(1, int(np.ceil(size/mesh_size))) for size in (length, width, height))
    grid = (np.linspace(0., length, counts[0]+1),
            np.linspace(-width/2+cp_y, width/2+cp_y, counts[1]+1),
            np.linspace(-height/2+cp_z, height/2+cp_z, counts[2]+1))
    return {'raw': frame, 'section': section, 'rotation': rotation, 'p1': p1, 'p2': p2,
            'length': length, 'width': width, 'height': height, 'grid': grid, 'counts': counts,
            'center': p1+np.array((length/2, cp_y, cp_z)) @ rotation,
            'half_lengths': np.array((length, width, height))/2}

def _cap(prism, uid):
    raw = prism['raw']
    if uid == raw['n1_id']:
        station, away = 0., prism['rotation'][0]
    elif uid == raw['n2_id']:
        station, away = prism['length'], -prism['rotation'][0]
    else:
        raise ValueError('Joint is not an endpoint of this Hex8 prism')
    points = np.array([prism['p1']+np.array((station, y, z)) @ prism['rotation']
                       for y, z in product(prism['grid'][1], prism['grid'][2])])
    return points, away

def _compatible_cap(a, b, tolerance):
    shared = set((a['raw']['n1_id'], a['raw']['n2_id'])) & set((b['raw']['n1_id'], b['raw']['n2_id']))
    if len(shared) != 1:
        return False
    uid = next(iter(shared))
    first, away_first = _cap(a, uid)
    second, away_second = _cap(b, uid)
    if np.dot(away_first, away_second) > -1+1e-10:
        return False
    if first.shape != second.shape:
        return False
    distances = np.linalg.norm(first[:, None]-second[None], axis=2)
    return bool(np.all(distances.min(axis=1) <= tolerance) and np.all(distances.min(axis=0) <= tolerance))

def _touch_or_overlap(a, b, tolerance):
    """Separating-axis gate for two oriented rectangular boxes, including touch."""
    axes = list(a['rotation'])+list(b['rotation'])
    axes += [np.cross(x, y) for x in a['rotation'] for y in b['rotation']]
    difference = b['center']-a['center']
    for axis in axes:
        length = np.linalg.norm(axis)
        if length <= 1e-12:
            continue
        axis = axis/length
        radius = (np.abs(a['rotation'] @ axis) @ a['half_lengths']
                  + np.abs(b['rotation'] @ axis) @ b['half_lengths'])
        if abs(difference @ axis) > radius+tolerance:
            return False
    return True

def generate_hex_self_weight(dm):
    loads = [load for load in dm.raw.get('loads', []) if not load.get('_solid_self_weight')]
    patterns = {pattern['name']: float(pattern.get('sw_mult', 0.))
                for pattern in dm.raw.get('load_patterns', []) if pattern.get('sw_mult', 0.) != 0.}
    for element in dm.elements:
        density = float(element['material'].get('rho', 0.))
        if not np.isfinite(density) or density < 0:
            raise ValueError('Hex8 self weight needs a nonnegative finite weight density')
        if density == 0:
            continue
        equivalent = Hex8Kinematics(element['coords']).body_force([0., 0., -density])
        for pattern, scale in patterns.items():
            for local, index in enumerate(element['node_indices']):
                forces = equivalent[3*local:3*local+3]*scale
                loads.append({'type': 'nodal', 'pattern': pattern, 'node_id': dm.nodes[index]['id'],
                              'fx': float(forces[0]), 'fy': float(forces[1]), 'fz': float(forces[2]),
                              'mx': 0., 'my': 0., 'mz': 0., '_solid_self_weight': True})
    dm.raw['loads'] = loads

class StructuredHex8Mesher:
    def __init__(self, dm, mesh_size=.15, merge_tol=1e-9):
        self.dm = dm
        self.mesh_size = _positive(mesh_size, 'Hex8 mesh size')
        self.merge_tol = _positive(merge_tol, 'Hex8 node merge tolerance')
        self._frame_nodes = deepcopy(dm.nodes)

    def mesh_all(self):
        return self.mesh_subset(None)

    def mesh_subset(self, identifiers):
        dm = self.dm
        if dm.raw.get('solid_elements') or dm.elements:
            raise ValueError('Structured Hex8 rejects native or mixed solid meshes')
        frames = sorted(dm.raw.get('elements', []), key=lambda frame: (str(type(frame['id'])), frame['id']))
        frame_ids = [frame['id'] for frame in frames]
        if len(set(frame_ids)) != len(frame_ids):
            raise ValueError('Structured Hex8 requires unique source member IDs')
        if identifiers is not None:
            chosen = set(identifiers)
            frames = [frame for frame in frames if frame['id'] in chosen]
        if not frames:
            raise ValueError('Structured Hex8 requires at least one straight rectangular prism')
        prisms = [_prism(dm, frame, self.mesh_size) for frame in frames]
        materials = {prism['section']['mat_name'] for prism in prisms}
        if len(materials) != 1 or not materials <= set(dm.materials):
            raise ValueError('Structured Hex8 requires one known host material')
        material = deepcopy(dm.materials[next(iter(materials))])
        span = max(max(prism['length'], prism['width'], prism['height']) for prism in prisms)
        tolerance = max(self.merge_tol, span*1e-10)
        connected = {}
        for prism in prisms:
            for uid in (prism['raw']['n1_id'], prism['raw']['n2_id']):
                connected.setdefault(uid, []).append(prism)
        if any(len(group) > 2 for group in connected.values()):
            raise ValueError('Structured Hex8 rejects joints with more than two members')
        for a, b in combinations(prisms, 2):
            shared = set((a['raw']['n1_id'], a['raw']['n2_id'])) & set((b['raw']['n1_id'], b['raw']['n2_id']))
            compatible = _compatible_cap(a, b, tolerance)
            if shared and not compatible:
                raise ValueError('Structured Hex8 requires collinear members with compatible shared-cap grids')
            if _touch_or_overlap(a, b, tolerance) and not compatible:
                raise ValueError('Structured Hex8 rejects intersecting, overlapping, or unsupported touching prisms')
        nodes, elements, buckets, caps = [], [], {}, {}
        def node_index(point):
            key = tuple(np.floor(point/tolerance).astype(np.int64))
            for shift in product((-1, 0, 1), repeat=3):
                for index in buckets.get(tuple(value+offset for value, offset in zip(key, shift)), []):
                    if np.linalg.norm(nodes[index]['coords']-point) <= tolerance:
                        return index
            index = len(nodes)
            nodes.append({'id': index+1, 'idx': index, 'coords': point.copy(),
                          'restraints': [False]*3, 'is_midedge': False})
            buckets.setdefault(key, []).append(index)
            return index
        for prism in prisms:
            nx, ny, nz = prism['counts']
            indices = np.empty((nx+1, ny+1, nz+1), dtype=np.int64)
            for i, j, k in product(range(nx+1), range(ny+1), range(nz+1)):
                local = np.array((prism['grid'][0][i], prism['grid'][1][j], prism['grid'][2][k]))
                indices[i, j, k] = node_index(prism['p1']+local @ prism['rotation'])
            caps[(prism['raw']['id'], True)] = indices[0].ravel().tolist()
            caps[(prism['raw']['id'], False)] = indices[-1].ravel().tolist()
            for i, j, k in product(range(nx), range(ny), range(nz)):
                connectivity = [indices[i, j, k], indices[i+1, j, k], indices[i+1, j+1, k], indices[i, j+1, k],
                                indices[i, j, k+1], indices[i+1, j, k+1], indices[i+1, j+1, k+1], indices[i, j+1, k+1]]
                coordinates = np.array([nodes[index]['coords'] for index in connectivity])
                Hex8Kinematics(coordinates)
                elements.append({'id': len(elements)+1, 'node_indices': list(map(int, connectivity)),
                                 'coords': coordinates, 'material': deepcopy(material),
                                 'element_type': 'Hex8 B-bar', 'source_member_id': prism['raw']['id']})
        rigid_links = []
        total_dofs = len(nodes)*3
        for joint in self._frame_nodes:
            if not any(joint['restraints']):
                continue
            group = connected.get(joint['id'], [])
            if not group:
                continue
            slaves = set()
            for prism in group:
                raw = prism['raw']
                slaves.update(caps[(raw['id'], joint['id'] == raw['n1_id'])])
            rigid_links.append({'master_coords': joint['coords'].copy(), 'restraints': joint['restraints'],
                                'slave_indices': sorted(slaves), 'master_dof_start': total_dofs})
            total_dofs += 6
        dm.nodes, dm.elements, dm.rigid_links, dm.total_dofs = nodes, elements, rigid_links, total_dofs
        dm.node_id_to_idx = {node['id']: node['idx'] for node in nodes}
        dm.mesh_size = self.mesh_size
        dm.mesh_formulation = 'Hex8 B-bar small-strain'
        from .hex8_load_transfer import Hex8FrameLoadTransfer
        dm.solid_load_transfer = Hex8FrameLoadTransfer(dm, frames)
        # Keep later regeneration on the same eight-node body-load adapter.
        # A bound method also rebinds correctly when virgin meshes are copied.
        dm._generate_self_weight = MethodType(generate_hex_self_weight, dm)
        dm._generate_self_weight()
        return dm
