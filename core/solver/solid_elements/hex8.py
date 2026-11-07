"""Affine eight-point Hex8 B-bar and separate embedded reinforcement."""
from copy import deepcopy
from itertools import product
import numpy as np

from core.solver.solid_elements.nonlinear_element import (
    ElementResponse, NonlinearTet10, voigt_tensor, von_mises)
from core.solver.solid_elements.embedded_reinforcement import BarResponse, EmbeddedBarSegment
from core.solver.solid_elements.materials import uniaxial_material_from_dict

from .hex8_kinematics import (NATURAL_CORNERS,FACES,TETRAHEDRA,
    shape_functions,shape_gradients,strain_displacement,Hex8Kinematics)

class NonlinearHex8Bbar:
    geometric_nonlinearity = False
    def __init__(self, coordinates, material, quadrature='eight'):
        if quadrature != 'eight':
            raise ValueError('Hex8 B-bar requires eight Gauss points')
        self.kinematics = Hex8Kinematics(coordinates)
        self.material = material
        self.committed_states = [None]*8
        self.committed_response = None

    def evaluate(self, displacement):
        u = np.asarray(displacement, dtype=float)
        if u.shape != (24,) or not np.all(np.isfinite(u)):
            raise ValueError('Hex8 displacement needs 24 finite values')
        stiffness, force = np.zeros((24, 24)), np.zeros(24)
        points, states = [], []
        kin = self.kinematics
        for q, (b, weight) in enumerate(zip(kin.B_bar_matrices, kin.weights)):
            strain = b @ u
            response = self.material.integrate(strain, deepcopy(self.committed_states[q]),
                                               characteristic_length=kin.characteristic_length)
            stress, tangent = np.asarray(response.stress), np.asarray(response.tangent)
            if stress.shape != (6,) or tangent.shape != (6, 6) or not np.all(np.isfinite(stress)) or not np.all(np.isfinite(tangent)):
                raise ValueError('Hex8 material produced invalid stress or tangent')
            force += b.T @ stress*weight
            stiffness += b.T @ tangent @ b*weight
            point = {'natural_coordinates': kin.quadrature_points[q].tolist(),
                     'coordinates': (kin.shape_values[q] @ kin.coords).tolist(),
                     'weight': float(weight), 'strain': strain.tolist(), 'stress': stress.tolist(),
                     'von_mises': von_mises(stress),
                     'principal_stresses': np.linalg.eigvalsh(voigt_tensor(stress))[::-1].tolist(),
                     'principal_strains': np.linalg.eigvalsh(voigt_tensor(strain, True))[::-1].tolist(),
                     'state': deepcopy(response.state)}
            point.update(deepcopy(response.outputs))
            points.append(point)
            states.append(deepcopy(response.state))
        return ElementResponse(stiffness, force, points, states)

    def commit(self, response):
        if len(response.trial_states) != 8:
            raise ValueError('Hex8 commit needs eight integration-point states')
        self.committed_states = deepcopy(response.trial_states)
        self.committed_response = deepcopy(response)

    def result_record(self, identifier, response=None):
        return NonlinearTet10.result_record(self, identifier, response)

class EmbeddedHex8Bar:
    geometric_nonlinearity = False
    def __init__(self, host, start, end, area, material, bar_id=None, order=3):
        self.host, self.material, self.bar_id = host, material, bar_id
        self.start, self.end = np.asarray(start, dtype=float), np.asarray(end, dtype=float)
        self.area = float(area)
        if self.start.shape != (3,) or self.end.shape != (3,) or not np.all(np.isfinite([self.start, self.end])):
            raise ValueError('Hex8 bar needs finite endpoints')
        delta = self.end-self.start
        self.length = float(np.linalg.norm(delta))
        if self.length <= 0 or not np.isfinite(self.area) or self.area <= 0:
            raise ValueError('Hex8 bar needs positive length and area')
        if not hasattr(material, 'integrate_scalar'):
            raise TypeError('Hex8 bar needs an axial material')
        if int(order) != order or isinstance(order, bool) or order < 2:
            raise ValueError('Hex8 bar quadrature requires at least two points')
        self.direction = delta/self.length
        abscissae, weights = np.polynomial.legendre.leggauss(order)
        self.weights = weights*self.length/2
        self.positions = self.start+(abscissae[:, None]+1)*delta/2
        for point in (self.start, self.end):
            host.kinematics.natural_coordinates(point, require_inside=True)
        t = self.direction
        projection = np.r_[t*t, t[0]*t[1], t[1]*t[2], t[0]*t[2]]
        self.B, self.shape_values = [], []
        for point in self.positions:
            shape, b, _ = host.kinematics.evaluate(host.kinematics.natural_coordinates(point, require_inside=True))
            self.shape_values.append(shape)
            self.B.append(projection @ b)
        self.B, self.shape_values = np.asarray(self.B), np.asarray(self.shape_values)
        self.committed_states = [None]*len(self.weights)
        self.committed_response = None

    def evaluate(self, displacement):
        u = np.asarray(displacement, dtype=float)
        if u.shape != (24,) or not np.all(np.isfinite(u)):
            raise ValueError('Hex8 bar displacement needs 24 finite values')
        stiffness, force = np.zeros((24, 24)), np.zeros(24)
        points, states = [], []
        for q, (b, weight) in enumerate(zip(self.B, self.weights)):
            strain = float(b @ u)
            response = self.material.integrate_scalar(strain, deepcopy(self.committed_states[q]))
            stress, tangent = float(response.stress), float(response.tangent)
            if not np.all(np.isfinite([stress, tangent])):
                raise ValueError('Hex8 bar material produced nonfinite stress or tangent')
            force += b*stress*self.area*weight
            stiffness += np.outer(b, b)*tangent*self.area*weight
            point = {'coordinates': self.positions[q].tolist(), 'weight': float(weight),
                     'strain': strain, 'stress': stress, 'state': deepcopy(response.state)}
            point.update(deepcopy(response.outputs))
            points.append(point)
            states.append(deepcopy(response.state))
        return BarResponse(stiffness, force, points, states)

    def commit(self, response):
        if len(response.trial_states) != len(self.weights):
            raise ValueError('Hex8 bar commit needs its exact integration-point count')
        self.committed_states = deepcopy(response.trial_states)
        self.committed_response = deepcopy(response)

    def result_record(self, host_id, response=None):
        return EmbeddedBarSegment.result_record(self, host_id, response)

def clip_bar_to_box(start, end, kinematics, tolerance=1e-10):
    """Return exact normalized segment interval in an affine rectangular box."""
    origin = kinematics.natural_coordinates(start)
    delta = kinematics.natural_coordinates(end)-origin
    lower, upper = 0., 1.
    for a, d in zip(origin, delta):
        if abs(d) <= tolerance:
            if abs(a) > 1+tolerance:
                return None
        else:
            left, right = sorted(((-1-a)/d, (1-a)/d))
            lower, upper = max(lower, left), min(upper, right)
            if upper-lower <= tolerance:
                return None
    return max(0., lower), min(1., upper)

def build_embedded_hex_bars(definitions, elements, identifiers):
    output = []
    lookup = {identifier: index for index, identifier in enumerate(identifiers)}
    for definition in definitions or []:
        start, end = np.asarray(definition['start'], dtype=float), np.asarray(definition['end'], dtype=float)
        delta = end-start
        material = definition['material']
        if not hasattr(material, 'integrate_scalar'):
            material = uniaxial_material_from_dict(material)
        area, identifier = definition['area'], definition.get('id')
        if definition.get('host_element_id') is not None:
            host = lookup[definition['host_element_id']]
            output.append((host, EmbeddedHex8Bar(elements[host], start, end, area, material, identifier)))
            continue
        clips = [(index, interval) for index, element in enumerate(elements)
                 if (interval := clip_bar_to_box(start, end, element.kinematics)) is not None]
        if not clips:
            raise ValueError(f'Hex8 bar {identifier} has no affine-box host coverage')
        knots = sorted({max(0., min(1., value)) for _, interval in clips for value in interval})
        clean = []
        for value in knots:
            if not clean or value-clean[-1] > 1e-9:
                clean.append(value)
        if clean[0] > 1e-9 or clean[-1] < 1-1e-9:
            raise ValueError(f'Hex8 bar {identifier} extends outside its host mesh')
        clean[0], clean[-1] = 0., 1.
        for left, right in zip(clean[:-1], clean[1:]):
            mid = (left+right)/2
            hosts = [index for index, (lo, hi) in clips if lo-1e-10 <= mid <= hi+1e-10]
            if not hosts:
                raise ValueError(f'Hex8 bar {identifier} crosses an uncovered gap')
            host = min(hosts)
            output.append((host, EmbeddedHex8Bar(elements[host], start+left*delta, start+right*delta,
                                                area, material, identifier)))
    return output
