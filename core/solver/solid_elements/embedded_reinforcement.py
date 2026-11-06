"""Perfect-bond, small-strain line reinforcement in Tet10 hosts.

Bar strain is t_i u_i,j t_j evaluated from the host interpolation, not an
independent truss displacement. Steel volume is additive (not subtracted
from concrete); use this initial model for dilute reinforcement ratios.
"""

from copy import deepcopy
from dataclasses import dataclass

import numpy as np
from numpy.polynomial.legendre import leggauss

from .materials import uniaxial_material_from_dict
from .trial_response import (DeferredIntegrationPoints, builtin_material,
                             copy_builtin_state, plain_histories)


@dataclass
class BarResponse:
    stiffness: np.ndarray
    internal_force: np.ndarray
    integration_points: list
    trial_states: list


class TrialBarResponse(DeferredIntegrationPoints, BarResponse):
    """Numerical bar response with integration-point records on demand."""


class EmbeddedBarSegment:
    def __init__(self, host, start, end, area, material, bar_id=None, order=3,
                 geometric_nonlinearity=False):
        self.host = host
        self.start = np.asarray(start, dtype=float)
        self.end = np.asarray(end, dtype=float)
        self.area = float(area)
        self.bar_id = bar_id
        self.geometric_nonlinearity = bool(geometric_nonlinearity or
                                          getattr(host, 'geometric_nonlinearity', False))
        delta = self.end - self.start
        self.length = float(np.linalg.norm(delta))
        if (self.start.shape != (3,) or self.end.shape != (3,)
                or not np.all(np.isfinite([self.start, self.end]))
                or not np.isfinite(self.area) or self.area <= 0
                or self.length <= 0):
            raise ValueError("Embedded bar needs finite endpoints, positive length and area")
        self.direction = delta / self.length
        self.material = material
        if not hasattr(material, "integrate_scalar"):
            raise TypeError("Embedded reinforcement requires an axial material")
        if int(order) < 2:
            raise ValueError("Embedded bar quadrature needs at least two points")
        abscissae, weights = leggauss(int(order))
        self.weights = weights*self.length/2
        self.positions = self.start + (abscissae[:, None]+1)*delta/2
        self.B = []
        self.shape_values = []
        kin = host.kinematics
        # Also check endpoints and intermediate points against the actual
        # isoparametric host. Multi-element splitting is restricted to affine hosts.
        for x in self.start + np.linspace(0, 1, 9)[:, None]*delta:
            kin.natural_coordinates(x, require_inside=True)
        nx, ny, nz = self.direction
        axial_projection = np.array([nx*nx, ny*ny, nz*nz, nx*ny, ny*nz, nx*nz])
        for x in self.positions:
            natural = kin.natural_coordinates(x, require_inside=True)
            n, b, _ = kin.evaluate(natural)
            self.shape_values.append(n)
            self.B.append(axial_projection @ b)
        self.B = np.asarray(self.B)
        # dN/dX . t follows directly from the cached axial small-strain B.
        # Its node blocks are (dN/dX . t)*t for any isoparametric host.
        self.directional_gradients = self.B.reshape(-1, 10, 3) @ self.direction
        self.committed_states = [None for _ in self.weights]
        self.committed_response = None

    def evaluate(self, displacement):
        u = np.asarray(displacement, dtype=float)
        if u.shape != (30,) or not np.all(np.isfinite(u)):
            raise ValueError("Embedded bar displacement must be a finite 30-vector")
        stiffness, force = np.zeros((30, 30)), np.zeros(30)
        points, states = [], []
        for q, (b, weight) in enumerate(zip(self.B, self.weights)):
            if self.geometric_nonlinearity:
                gradient = self.directional_gradients[q]
                deformed_tangent = self.direction + u.reshape(10, 3).T @ gradient
                stretch = float(np.linalg.norm(deformed_tangent))
                if stretch <= 1e-10:
                    from .total_lagrangian import InvalidDeformationError
                    raise InvalidDeformationError("Embedded bar trial deformation collapsed")
                strain = (stretch*stretch - 1)/2
                b = (gradient[:, None]*deformed_tangent).ravel()
            else:
                strain = float(b @ u)
            response = self.material.integrate_scalar(strain, deepcopy(self.committed_states[q]))
            stress, tangent = float(response.stress), float(response.tangent)
            if not np.all(np.isfinite([strain, stress, tangent])):
                raise ValueError("Nonfinite reinforcement response")
            force += b*stress*self.area*weight
            stiffness += np.outer(b, b)*tangent*self.area*weight
            if self.geometric_nonlinearity:
                stiffness += np.kron(np.outer(gradient, gradient), np.eye(3))*stress*self.area*weight
            point = {"coordinates": self.positions[q].tolist(),
                     "weight": float(weight), "strain": strain, "stress": stress,
                     "state": deepcopy(response.state)}
            point.update(deepcopy(response.outputs))
            if self.geometric_nonlinearity:
                point.update(strain_measure="green_lagrange", stress_measure="second_piola",
                             stretch=stretch, axial_force=stress*stretch*self.area)
            points.append(point)
            states.append(deepcopy(response.state))
        return BarResponse(stiffness, force, points, states)

    def evaluate_trial(self, displacement):
        """Keep the scalar bar arithmetic while deferring output dictionaries."""
        u = np.asarray(displacement, dtype=float)
        if u.shape != (30,) or not np.all(np.isfinite(u)):
            raise ValueError("Embedded bar displacement must be a finite 30-vector")
        if (type(self) is not EmbeddedBarSegment or not builtin_material(self.material, scalar=True)
                or getattr(self.evaluate, "__func__", None) is not _SCALAR_BAR_EVALUATE
                or not plain_histories(self.material, self.committed_states)):
            return self.evaluate(u)
        stiffness, force = np.zeros((30, 30)), np.zeros(30)
        count = len(self.weights)
        strains, stresses, stretches = np.empty(count), np.empty(count), np.empty(count)
        states, record_states, outputs = [], [], []
        for q, (b, weight) in enumerate(zip(self.B, self.weights)):
            if self.geometric_nonlinearity:
                gradient = self.directional_gradients[q]
                deformed_tangent = self.direction + u.reshape(10, 3).T @ gradient
                stretch = float(np.linalg.norm(deformed_tangent))
                if stretch <= 1e-10:
                    from .total_lagrangian import InvalidDeformationError
                    raise InvalidDeformationError("Embedded bar trial deformation collapsed")
                strain = (stretch*stretch - 1)/2
                b = (gradient[:, None]*deformed_tangent).ravel()
            else:
                strain = float(b @ u)
            response = self.material.integrate_scalar(strain, self.committed_states[q])
            stress, tangent = float(response.stress), float(response.tangent)
            if not np.all(np.isfinite([strain, stress, tangent])):
                raise ValueError("Nonfinite reinforcement response")
            force += b*stress*self.area*weight
            stiffness += np.outer(b, b)*tangent*self.area*weight
            if self.geometric_nonlinearity:
                stiffness += np.kron(np.outer(gradient, gradient), np.eye(3))*stress*self.area*weight
                stretches[q] = stretch
            strains[q], stresses[q] = strain, stress
            states.append(copy_builtin_state(response.state))
            record_states.append(response.state)
            outputs.append(response.outputs)
        data = dict(kind="bar", positions=self.positions.copy(), weights=self.weights.copy(),
                    strains=strains, stresses=stresses, stretches=stretches,
                    record_states=record_states, outputs=outputs,
                    geometric=self.geometric_nonlinearity, area=self.area)
        return TrialBarResponse(stiffness, force, states, data)

    def evaluate_batch_trial(self, displacement):
        """Batch axial constitutive points alongside the scalar trial oracle."""
        from .material_trial import evaluate_bar_batch_trial
        return evaluate_bar_batch_trial(self, displacement)

    def commit(self, response):
        self.committed_states = deepcopy(response.trial_states)
        self.committed_response = deepcopy(response)

    def result_record(self, host_id, response=None):
        response = response or self.committed_response
        if response is None:
            raise ValueError("No converged reinforcement response")
        return {"id": self.bar_id, "host_element_id": host_id,
                "start": self.start.tolist(), "end": self.end.tolist(),
                "area": self.area, "length": self.length,
                "integration_points": deepcopy(response.integration_points)}


_SCALAR_BAR_EVALUATE = EmbeddedBarSegment.evaluate


def _affine_clip(kinematics, start, end, tolerance=1e-10):
    corners = kinematics.coords[:4]
    pairs = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
    midpoints = np.array([(corners[a]+corners[b])/2 for a, b in pairs])
    scale = np.max(np.linalg.norm(corners-corners[0], axis=1))
    if not np.allclose(kinematics.coords[4:], midpoints, rtol=0,
                       atol=scale*1e-10):
        raise ValueError("Automatic bar splitting requires straight-sided Tet10 hosts; "
                         "provide host_element_id and contained segments for curved hosts")
    matrix = np.vstack((corners.T, np.ones(4)))
    a = np.linalg.solve(matrix, np.r_[start, 1.0])
    b = np.linalg.solve(matrix, np.r_[end, 1.0])-a
    lo, hi = 0.0, 1.0
    for value, slope in zip(a, b):
        if abs(slope) < tolerance:
            if value < -tolerance:
                return None
        elif slope > 0:
            lo = max(lo, -value/slope)
        else:
            hi = min(hi, -value/slope)
    return (max(0.0, lo), min(1.0, hi)) if hi-lo > tolerance else None


def build_embedded_bars(definitions, elements, element_ids):
    """Return (host index, segment) pairs; split full straight bars exactly.

    A bar on a shared tetrahedron face is assigned once, deterministically.
    Reject uncovered intervals, so steel outside the solid is never dropped.
    """
    result = []
    id_to_index = {eid: i for i, eid in enumerate(element_ids)}
    for number, definition in enumerate(definitions or []):
        start = np.asarray(definition["start"], dtype=float)
        end = np.asarray(definition["end"], dtype=float)
        delta = end-start
        data = definition["material"]
        material = data if hasattr(data, "integrate_scalar") else uniaxial_material_from_dict(data)
        bar_id = definition.get("id", number+1)
        host_id = definition.get("host_element_id")
        if host_id is not None:
            if host_id not in id_to_index:
                raise ValueError(f"Unknown bar host element {host_id}")
            segments = [(id_to_index[host_id], 0.0, 1.0)]
        else:
            intervals = []
            for index, element in enumerate(elements):
                interval = _affine_clip(element.kinematics, start, end)
                if interval:
                    intervals.append((index, *interval))
            cuts = sorted(set([0.0, 1.0] + [v for _, a, b in intervals for v in (a, b)]))
            segments = []
            for a, b in zip(cuts[:-1], cuts[1:]):
                if b-a <= 1e-10:
                    continue
                mid = (a+b)/2
                covering = [index for index, lo, hi in intervals if lo-1e-10 <= mid <= hi+1e-10]
                if not covering:
                    raise ValueError(f"Bar {bar_id} lies outside the solid over [{a}, {b}]")
                interior_hosts = []
                for index in covering:
                    corners = elements[index].kinematics.coords[:4]
                    barycentric = np.linalg.solve(np.vstack((corners.T, np.ones(4))),
                                                  np.r_[start+mid*delta, 1.0])
                    if np.min(barycentric) > 1e-9:
                        interior_hosts.append(index)
                if len(interior_hosts) > 1:
                    raise ValueError(f"Bar {bar_id} crosses overlapping solid host interiors")
                index = min(covering)
                if segments and segments[-1][0] == index and abs(segments[-1][2]-a) < 1e-10:
                    segments[-1] = (index, segments[-1][1], b)
                else:
                    segments.append((index, a, b))
        for index, a, b in segments:
            segment = EmbeddedBarSegment(elements[index], start+a*delta, start+b*delta,
                                         definition["area"], material, bar_id=bar_id,
                                         order=definition.get("quadrature_order", 3))
            result.append((index, segment))
    return result
