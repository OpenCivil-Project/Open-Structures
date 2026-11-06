"""Objective total-Lagrangian Tet10 for continuum geometric stiffness.

Reference gradients and volume are used throughout equilibrium. The material
receives Green-Lagrange strain (engineering shear) and returns second Piola
stress and its algorithmic derivative. Output ``stress`` is Cauchy stress.
This extension provides continuum P-Delta and large-rotation kinematics. It
does not turn the reference-strain J2/axial laws into finite-strain plasticity.
"""

from copy import deepcopy

import numpy as np

from .nonlinear_element import (NonlinearTet10, ElementResponse, TrialElementResponse,
                                voigt_tensor, von_mises, _SCALAR_MATERIAL_RESPONSE)
from .trial_response import (builtin_material, copy_builtin_state,
                             geometry_payload, plain_histories, safe_record_values)


class InvalidDeformationError(ValueError):
    """A trial deformation has inverted or collapsed a material volume."""


def tensor_voigt(tensor, engineering_strain=False):
    factor = 2.0 if engineering_strain else 1.0
    return np.array([tensor[0, 0], tensor[1, 1], tensor[2, 2],
                     factor*tensor[0, 1], factor*tensor[1, 2],
                     factor*tensor[0, 2]])


def green_strain_matrix(deformation_gradient, gradients):
    """d[Exx,Eyy,Ezz,2Exy,2Eyz,2Exz]/du, node-major translations."""
    f = np.asarray(deformation_gradient)
    g = np.asarray(gradients)
    b = np.empty((6, 30))
    for row, a in enumerate(range(3)):
        b[row] = (g[a, :, None]*f[:, a]).ravel()
    for row, (a, c) in enumerate(((0, 1), (1, 2), (0, 2)), 3):
        b[row] = (g[c, :, None]*f[:, a] + g[a, :, None]*f[:, c]).ravel()
    return b


class TotalLagrangianTet10(NonlinearTet10):
    geometric_nonlinearity = True

    def evaluate(self, displacement):
        u = np.asarray(displacement, dtype=float)
        if u.shape != (30,) or not np.all(np.isfinite(u)):
            raise ValueError("Tet10 displacement must be a finite 30-vector")
        nodes = u.reshape(10, 3)
        kin = self.kinematics
        stiffness, force = np.zeros((30, 30)), np.zeros(30)
        points, states = [], []
        for q, (gradients, weight) in enumerate(zip(kin.gradients, kin.weights)):
            f = np.eye(3) + nodes.T @ gradients.T
            jacobian = float(np.linalg.det(f))
            if not np.isfinite(jacobian) or jacobian <= 1e-10:
                raise InvalidDeformationError("Tet10 trial deformation is inverted or collapsed")
            strain_tensor = (f.T @ f - np.eye(3))/2
            strain = tensor_voigt(strain_tensor, engineering_strain=True)
            response = self.material_response(strain, q)
            stress = np.asarray(response.stress, dtype=float)
            tangent = np.asarray(response.tangent, dtype=float)
            if (stress.shape != (6,) or tangent.shape != (6, 6)
                    or not np.all(np.isfinite(stress))
                    or not np.all(np.isfinite(tangent))):
                raise ValueError("Invalid reference-strain material stress or tangent")
            second_piola = voigt_tensor(stress)
            b = green_strain_matrix(f, gradients)
            force += (b.T @ stress)*weight
            stiffness += (b.T @ tangent @ b
                          + np.kron(gradients.T @ second_piola @ gradients,
                                    np.eye(3)))*weight
            cauchy = tensor_voigt(f @ second_piola @ f.T/jacobian)
            point = {
                "natural_coordinates": kin.quadrature_points[q].tolist(),
                "coordinates": (kin.shape_values[q] @ kin.coords).tolist(),
                "weight": float(weight), "strain": strain.tolist(),
                "stress": cauchy.tolist(), "second_piola_stress": stress.tolist(),
                "deformation_gradient": f.tolist(), "volume_ratio": jacobian,
                "strain_measure": "green_lagrange",
                "stress_measure": "cauchy", "von_mises": von_mises(cauchy),
                "principal_stresses": np.linalg.eigvalsh(voigt_tensor(cauchy))[::-1].tolist(),
                "principal_strains": np.linalg.eigvalsh(strain_tensor)[::-1].tolist(),
                "state": deepcopy(response.state),
            }
            point.update(deepcopy(response.outputs))
            points.append(point)
            states.append(deepcopy(response.state))
        return ElementResponse(stiffness, force, points, states)

    def evaluate_trial(self, displacement):
        """Original total-Lagrangian arithmetic without eager result records."""
        u = np.asarray(displacement, dtype=float)
        if u.shape != (30,) or not np.all(np.isfinite(u)):
            raise ValueError("Tet10 displacement must be a finite 30-vector")
        if (type(self) is not TotalLagrangianTet10 or not builtin_material(self.material)
                or getattr(self.material_response, "__func__", None) is not _SCALAR_MATERIAL_RESPONSE
                or getattr(self.evaluate, "__func__", None) is not _SCALAR_TOTAL_EVALUATE
                or not plain_histories(self.material, self.committed_states)):
            return self.evaluate(u)
        nodes = u.reshape(10, 3)
        kin = self.kinematics
        stiffness, force = np.zeros((30, 30)), np.zeros(30)
        count = len(kin.weights)
        strains, stresses = np.empty((count, 6)), np.empty((count, 6))
        deformation_gradients, strain_tensors = np.empty((count, 3, 3)), np.empty((count, 3, 3))
        jacobians = np.empty(count)
        states, record_states, outputs = [], [], []
        for q, (gradients, weight) in enumerate(zip(kin.gradients, kin.weights)):
            f = np.eye(3) + nodes.T @ gradients.T
            jacobian = float(np.linalg.det(f))
            if not np.isfinite(jacobian) or jacobian <= 1e-10:
                raise InvalidDeformationError("Tet10 trial deformation is inverted or collapsed")
            strain_tensor = (f.T @ f - np.eye(3))/2
            strain = tensor_voigt(strain_tensor, engineering_strain=True)
            response = self.material.integrate(
                strain, self.committed_states[q], characteristic_length=kin.characteristic_length)
            stress = np.asarray(response.stress, dtype=float)
            tangent = np.asarray(response.tangent, dtype=float)
            if (stress.shape != (6,) or tangent.shape != (6, 6)
                    or not np.all(np.isfinite(stress))
                    or not np.all(np.isfinite(tangent))):
                raise ValueError("Invalid reference-strain material stress or tangent")
            if not safe_record_values(strain, stress, f):
                return self.evaluate(u)
            second_piola = voigt_tensor(stress)
            b = green_strain_matrix(f, gradients)
            force += (b.T @ stress)*weight
            stiffness += (b.T @ tangent @ b
                          + np.kron(gradients.T @ second_piola @ gradients,
                                    np.eye(3)))*weight
            strains[q], stresses[q] = strain, stress
            deformation_gradients[q], strain_tensors[q], jacobians[q] = f, strain_tensor, jacobian
            states.append(copy_builtin_state(response.state))
            record_states.append(response.state)
            outputs.append(response.outputs)
        data = geometry_payload(kin)
        data.update(kind="total_lagrangian", strains=strains, stresses=stresses,
                    deformation_gradients=deformation_gradients,
                    strain_tensors=strain_tensors, jacobians=jacobians,
                    record_states=record_states, outputs=outputs)
        return TrialElementResponse(stiffness, force, states, data)


_SCALAR_TOTAL_EVALUATE = TotalLagrangianTet10.evaluate
