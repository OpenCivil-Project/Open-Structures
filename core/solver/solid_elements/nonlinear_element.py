"""Small-strain, material-nonlinear Tet10 with independent point histories.

Voigt order is xx, yy, zz, xy, yz, xz. Strain shears are engineering
shears; stress shears are tensor shears, so sigma @ epsilon is work density.
Trial evaluation is pure with respect to the committed state. Only a
converged global increment may commit an ElementResponse.
"""

from copy import deepcopy
from dataclasses import dataclass

import numpy as np

from .tet10 import Tet10Kinematics
from .trial_response import (DeferredIntegrationPoints, builtin_material,
                             copy_builtin_state, geometry_payload,
                             plain_histories, safe_record_values)


def voigt_tensor(values, engineering_strain=False):
    v = np.asarray(values, dtype=float)
    shear = 0.5 if engineering_strain else 1.0
    return np.array([[v[0], shear*v[3], shear*v[5]],
                     [shear*v[3], v[1], shear*v[4]],
                     [shear*v[5], shear*v[4], v[2]]])


def von_mises(stress):
    s = np.asarray(stress, dtype=float)
    return float(np.sqrt(0.5*((s[0]-s[1])**2 + (s[1]-s[2])**2
                             + (s[2]-s[0])**2)
                         + 3*np.dot(s[3:], s[3:])))


@dataclass
class ElementResponse:
    stiffness: np.ndarray
    internal_force: np.ndarray
    integration_points: list
    trial_states: list


class TrialElementResponse(DeferredIntegrationPoints, ElementResponse):
    """Numerical response whose original point records are built on demand."""


class NonlinearTet10:
    def __init__(self, coords, material, quadrature="four"):
        self.kinematics = Tet10Kinematics(coords, quadrature=quadrature)
        self.material = material
        self.committed_states = [None for _ in self.kinematics.weights]
        self.committed_response = None

    def material_response(self, strain, q):
        """Pure integration hook shared by local and spatial constitutive laws."""
        return self.material.integrate(
            strain, deepcopy(self.committed_states[q]),
            characteristic_length=self.kinematics.characteristic_length)

    def evaluate(self, displacement):
        u = np.asarray(displacement, dtype=float)
        if u.shape != (30,) or not np.all(np.isfinite(u)):
            raise ValueError("Tet10 displacement must be a finite 30-vector")
        k = np.zeros((30, 30))
        force = np.zeros(30)
        points, states = [], []
        kin = self.kinematics
        for q, (b, weight) in enumerate(zip(kin.B_matrices, kin.weights)):
            strain = b @ u
            response = self.material_response(strain, q)
            stress = np.asarray(response.stress, dtype=float)
            tangent = np.asarray(response.tangent, dtype=float)
            if (stress.shape != (6,) or tangent.shape != (6, 6)
                    or not np.all(np.isfinite(stress))
                    or not np.all(np.isfinite(tangent))):
                raise ValueError("Invalid 3D material stress or tangent")
            force += b.T @ stress * weight
            k += b.T @ tangent @ b * weight
            point = {
                "natural_coordinates": kin.quadrature_points[q].tolist(),
                "coordinates": (kin.shape_values[q] @ kin.coords).tolist(),
                "weight": float(weight), "strain": strain.tolist(),
                "stress": stress.tolist(), "von_mises": von_mises(stress),
                "principal_stresses": np.linalg.eigvalsh(voigt_tensor(stress))[::-1].tolist(),
                "principal_strains": np.linalg.eigvalsh(voigt_tensor(strain, True))[::-1].tolist(),
                "state": deepcopy(response.state),
            }
            point.update(deepcopy(response.outputs))
            points.append(point)
            states.append(deepcopy(response.state))
        return ElementResponse(k, force, points, states)

    def evaluate_trial(self, displacement):
        """Evaluate equilibrium only, retaining scalar evaluate as the oracle.

        Custom materials, overridden hooks and nonstandard histories keep the
        existing scalar integration/deepcopy path. The built-ins read committed
        state without mutation and return independent trial states.
        """
        u = np.asarray(displacement, dtype=float)
        if u.shape != (30,) or not np.all(np.isfinite(u)):
            raise ValueError("Tet10 displacement must be a finite 30-vector")
        if (type(self) is not NonlinearTet10 or not builtin_material(self.material)
                or getattr(self.material_response, "__func__", None) is not _SCALAR_MATERIAL_RESPONSE
                or getattr(self.evaluate, "__func__", None) is not _SCALAR_EVALUATE
                or not plain_histories(self.material, self.committed_states)):
            return self.evaluate(u)
        k, force = np.zeros((30, 30)), np.zeros(30)
        kin = self.kinematics
        strains, stresses = np.empty((len(kin.weights), 6)), np.empty((len(kin.weights), 6))
        states, record_states, outputs = [], [], []
        for q, (b, weight) in enumerate(zip(kin.B_matrices, kin.weights)):
            strain = b @ u
            response = self.material.integrate(
                strain, self.committed_states[q], characteristic_length=kin.characteristic_length)
            stress = np.asarray(response.stress, dtype=float)
            tangent = np.asarray(response.tangent, dtype=float)
            if (stress.shape != (6,) or tangent.shape != (6, 6)
                    or not np.all(np.isfinite(stress))
                    or not np.all(np.isfinite(tangent))):
                raise ValueError("Invalid 3D material stress or tangent")
            if not safe_record_values(strain, stress):
                return self.evaluate(u)
            force += b.T @ stress * weight
            k += b.T @ tangent @ b * weight
            strains[q], stresses[q] = strain, stress
            states.append(copy_builtin_state(response.state))
            record_states.append(response.state)
            outputs.append(response.outputs)
        data = geometry_payload(kin)
        data.update(kind="small_strain", strains=strains, stresses=stresses,
                    record_states=record_states, outputs=outputs)
        return TrialElementResponse(k, force, states, data)

    def evaluate_batch_trial(self, displacement):
        """Batch constitutive points while preserving scalar-q equilibrium sums."""
        from .material_trial import evaluate_element_batch_trial
        return evaluate_element_batch_trial(self, displacement)

    def commit(self, response):
        if len(response.trial_states) != len(self.committed_states):
            raise ValueError("Wrong integration-point state count")
        self.committed_states = deepcopy(response.trial_states)
        self.committed_response = deepcopy(response)

    def revert(self):
        """No action needed: evaluate never mutates committed histories."""

    def result_record(self, element_id, response=None):
        response = response or self.committed_response
        if response is None:
            raise ValueError("No converged Tet10 response available")
        points = deepcopy(response.integration_points)
        record = {
            "id": element_id, "volume": float(self.kinematics.volume),
            "characteristic_length": float(self.kinematics.characteristic_length),
            "integration_points": points,
        }
        # Keep the existing solid viewer's stress/von_mises keys, while adding
        # explicitly named point fields. These rows are NOT nodal values.
        for field in ("stress", "strain", "von_mises", "principal_stresses",
                      "principal_strains", "tensile_damage", "compression_damage",
                      "crack_indicator"):
            if all(field in point for point in points):
                record[field] = [point[field] for point in points]
        record["integration_weights"] = self.kinematics.weights.tolist()
        return record


_SCALAR_MATERIAL_RESPONSE = NonlinearTet10.material_response
_SCALAR_EVALUATE = NonlinearTet10.evaluate
