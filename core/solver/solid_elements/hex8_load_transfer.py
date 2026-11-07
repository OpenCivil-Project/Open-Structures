"""Conservative section integration for structured affine Hex8 prisms."""
import numpy as np
from core.solver.solid_elements.solid_load_transfer import SolidFrameLoadTransfer, _Section
from core.solver.linear_static.element_library import get_rotation_matrix
from core.solver.solid_elements.frame_reinforcement import _cardinal_shift
from .hex8 import Hex8Kinematics, shape_functions

class Hex8Member:
    def __init__(self, dm, raw):
        self.dm, self.raw, self.id = dm, raw, raw['id']
        nodes = {node['id']: node for node in dm.raw['nodes']}
        def xyz(uid):
            return np.array([nodes[uid][axis] for axis in ('x', 'y', 'z')], dtype=float)
        self.joint_i, self.joint_j = xyz(raw['n1_id']), xyz(raw['n2_id'])
        self.p1 = self.joint_i+np.asarray(raw.get('off_i', [0., 0., 0.]))
        self.p2 = self.joint_j+np.asarray(raw.get('off_j', [0., 0., 0.]))
        self.length = float(np.linalg.norm(self.p2-self.p1))
        self.rotation = get_rotation_matrix(self.p1, self.p2, raw.get('beta', 0.))
        self.elements = [element for element in dm.elements if element.get('source_member_id') == self.id]
        if not self.elements or any(element.get('element_type') != 'Hex8 B-bar' for element in self.elements):
            raise ValueError('Hex8 section transfer requires its structured member-owned cells')
        self.coords = np.array([element['coords'] for element in self.elements])
        self.local = (self.coords-self.p1) @ self.rotation.T
        self.ranges = np.stack((self.local[:, :, 0].min(axis=1), self.local[:, :, 0].max(axis=1)), axis=1)
        self.kinematics = [Hex8Kinematics(element['coords']) for element in self.elements]
        self.tolerance = max(self.length, np.linalg.norm(np.ptp(self.coords.reshape(-1, 3), axis=0)))*1e-10
        self.cache = {}

    def point(self, station):
        return self.p1+station*self.rotation[0]

    def section(self, station):
        station = float(station)
        if station in self.cache:
            return self.cache[station]
        tol = self.tolerance
        if not np.isfinite(station) or station < -tol or station > self.length+tol:
            raise ValueError('Hex8 section station is outside its member')
        sums, area, first, inertia = {}, 0., np.zeros(3), np.zeros((3, 3))
        gauss = (-1/np.sqrt(3), 1/np.sqrt(3))
        for index, (low, high) in enumerate(self.ranges):
            if station < low-tol or station > high+tol:
                continue
            if high-station <= tol and station < self.length-tol:
                continue
            if station-low <= tol and station >= self.length-tol:
                continue
            y0, z0 = self.local[index, :, 1:].min(axis=0)
            y1, z1 = self.local[index, :, 1:].max(axis=0)
            quadrature_weight = (y1-y0)*(z1-z0)/4
            for gy in gauss:
                for gz in gauss:
                    y, z = (y0+y1)/2+gy*(y1-y0)/2, (z0+z1)/2+gz*(z1-z0)/2
                    point = self.p1+np.array((station, y, z)) @ self.rotation
                    relative = point-self.point(station)
                    shape = shape_functions(self.kinematics[index].natural_coordinates(point, require_inside=True))
                    area += quadrature_weight
                    first += relative*quadrature_weight
                    inertia += (np.dot(relative, relative)*np.eye(3)-np.outer(relative, relative))*quadrature_weight
                    for node, value in zip(self.elements[index]['node_indices'], shape):
                        entry = sums.setdefault(node, np.zeros(4))
                        entry[0] += value*quadrature_weight
                        entry[1:] += value*quadrature_weight*relative
        if area <= tol*tol:
            raise ValueError('Hex8 section transfer found no valid cross section')
        center = first/area
        inertia -= area*(np.dot(center, center)*np.eye(3)-np.outer(center, center))
        if np.linalg.eigvalsh(inertia).min() <= area*tol*tol:
            raise ValueError('Hex8 section cannot transmit all force and moment components')
        indices = np.array(sorted(sums))
        values = np.array([sums[index] for index in indices])
        section = _Section(indices, values[:, 0]/area,
                           values[:, 1:]-values[:, 0, None]*center,
                           self.point(station)+center, np.linalg.inv(inertia))
        self.cache[station] = section
        return section

class Hex8FrameLoadTransfer(SolidFrameLoadTransfer):
    def __init__(self, dm, frames):
        super().__init__(dm, frames, lambda section: (float(section['b']), float(section['h'])), _cardinal_shift)

    def member(self, uid):
        if uid not in self.frame_elements:
            if uid in self.all_member_ids:
                return None
            raise ValueError(f'Hex8 load references unknown member {uid}')
        if uid not in self.members:
            self.members[uid] = Hex8Member(self.dm, self.frame_elements[uid])
        return self.members[uid]
