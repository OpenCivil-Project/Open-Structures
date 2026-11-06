"""Intermediate material batching with original scalar quadrature arithmetic.

Kinematics and quadrature accumulation deliberately follow evaluate_trial in
their original order. Only constitutive point/column loops are batched here.
"""

import numpy as np

from .material_batch import builtin_batch_material, pack_states, state_fingerprint
from .trial_response import geometry_payload, plain_histories, safe_record_values


def _shapes_match(values):
    return all(getattr(array, "shape", None) == shape for array, shape in values)


def _packed_histories(element):
    fingerprint = state_fingerprint(element.committed_states)
    saved = getattr(element, "_batch_history_cache", None)
    if saved is None or saved[0] is not element.material or saved[1] != fingerprint:
        packed = pack_states(element.material, element.committed_states)
        element._batch_history_cache = (element.material, fingerprint, packed)
    return element._batch_history_cache[2]


def evaluate_element_batch_trial(element, displacement):
    from .nonlinear_element import (NonlinearTet10, TrialElementResponse,
                                    _SCALAR_EVALUATE, _SCALAR_MATERIAL_RESPONSE, voigt_tensor)
    from .total_lagrangian import (TotalLagrangianTet10, _SCALAR_TOTAL_EVALUATE,
                                   tensor_voigt, green_strain_matrix)
    u = np.asarray(displacement, dtype=float)
    if u.shape != (30,) or not np.all(np.isfinite(u)):
        raise ValueError("Tet10 displacement must be a finite 30-vector")
    geometric = type(element) is TotalLagrangianTet10
    expected = _SCALAR_TOTAL_EVALUATE if geometric else _SCALAR_EVALUATE
    if (type(element) not in (NonlinearTet10, TotalLagrangianTet10)
            or not builtin_batch_material(element.material)
            or getattr(element.material_response, "__func__", None) is not _SCALAR_MATERIAL_RESPONSE
            or getattr(element.evaluate, "__func__", None) is not expected
            or not plain_histories(element.material, element.committed_states)):
        return element.evaluate_trial(u)
    kin = element.kinematics
    # Unsupported cache mutations must retain the scalar zip/index behavior,
    # including its error order, instead of introducing new validation errors.
    if getattr(kin.weights, "ndim", None) != 1:
        return element.evaluate(u)
    count = len(kin.weights)
    interpolation = kin.gradients if geometric else kin.B_matrices
    shape = (count, 3, 10) if geometric else (count, 6, 30)
    if (count == 0 or len(element.committed_states) != count or not _shapes_match((
            (interpolation, shape), (kin.quadrature_points, (count, 3)),
            (kin.shape_values, (count, 10)), (kin.coords, (10, 3))))):
        return element.evaluate(u)
    strains = np.empty((count, 6))
    bs = []
    if geometric:
        nodes = u.reshape(10, 3)
        gradients, fs, tensors, jacobians = kin.gradients, [], [], []
        for gradient in gradients:
            f = np.eye(3)+nodes.T @ gradient.T
            jacobian = float(np.linalg.det(f))
            # Replay the scalar q order on any exceptional point: an earlier
            # material failure must still precede a later invalid deformation.
            if not np.isfinite(jacobian) or jacobian <= 1e-10:
                return element.evaluate(u)
            tensor = (f.T @ f-np.eye(3))/2
            fs.append(f); tensors.append(tensor); jacobians.append(jacobian)
        for q, (f, tensor, gradient) in enumerate(zip(fs,tensors,gradients)):
            strains[q] = tensor_voigt(tensor, engineering_strain=True)
            bs.append(green_strain_matrix(f,gradient))
    else:
        bs = kin.B_matrices
        for q,b in enumerate(bs):
            strains[q] = b @ u
    if not np.all(np.isfinite(strains)) or not safe_record_values(strains):
        return element.evaluate(u)
    try:
        response = element.material.integrate_batch(strains, _packed_histories(element),
            characteristic_length=kin.characteristic_length)
    except Exception:
        # Existing scalar APIs define both type and message for failures.
        return element.evaluate(u)
    stress, tangent = response.stress, response.tangent
    if (stress.shape != (count,6) or tangent.shape != (count,6,6)
            or not np.all(np.isfinite(stress)) or not np.all(np.isfinite(tangent))
            or not safe_record_values(strains,stress)):
        return element.evaluate(u)
    if geometric and not safe_record_values(np.asarray(fs)):
        return element.evaluate(u)
    stiffness, force = np.zeros((30,30)), np.zeros(30)
    for q,(b,weight) in enumerate(zip(bs,kin.weights)):
        if geometric:
            force += (b.T @ stress[q])*weight
            stiffness += (b.T @ tangent[q] @ b
                + np.kron(gradients[q].T @ voigt_tensor(stress[q]) @ gradients[q], np.eye(3)))*weight
        else:
            force += b.T @ stress[q]*weight
            stiffness += b.T @ tangent[q] @ b*weight
    point_data = response.point_data()
    data = geometry_payload(kin)
    data.update(kind="total_lagrangian" if geometric else "small_strain",
                strains=strains,stresses=stress,record_states=point_data,outputs=point_data)
    if geometric:
        data.update(deformation_gradients=np.array(fs),strain_tensors=np.array(tensors),jacobians=np.array(jacobians))
    return TrialElementResponse(stiffness,force,point_data,data)


def evaluate_bar_batch_trial(bar, displacement):
    from .embedded_reinforcement import EmbeddedBarSegment, TrialBarResponse, _SCALAR_BAR_EVALUATE
    u = np.asarray(displacement,dtype=float)
    if u.shape != (30,) or not np.all(np.isfinite(u)):
        raise ValueError("Embedded bar displacement must be a finite 30-vector")
    if (type(bar) is not EmbeddedBarSegment or not builtin_batch_material(bar.material)
            or getattr(bar.evaluate,"__func__",None) is not _SCALAR_BAR_EVALUATE
            or not plain_histories(bar.material,bar.committed_states)):
        return bar.evaluate_trial(u)
    if getattr(bar.weights, "ndim", None) != 1:
        return bar.evaluate(u)
    count = len(bar.weights)
    if (count == 0 or len(bar.committed_states) != count or not _shapes_match((
            (bar.B, (count, 30)), (bar.positions, (count, 3))))):
        return bar.evaluate(u)
    if bar.geometric_nonlinearity and not _shapes_match((
            (bar.directional_gradients, (count, 10)), (bar.direction, (3,)))):
        return bar.evaluate(u)
    strains, stretches = np.empty(count), np.empty(count)
    bs = []
    for q,b in enumerate(bar.B):
        if bar.geometric_nonlinearity:
            gradient = bar.directional_gradients[q]
            deformed_tangent = bar.direction+u.reshape(10,3).T @ gradient
            stretch = float(np.linalg.norm(deformed_tangent))
            if stretch <= 1e-10:
                return bar.evaluate(u)
            strains[q] = (stretch*stretch-1)/2
            b = (gradient[:,None]*deformed_tangent).ravel()
            stretches[q] = stretch
        else:
            strains[q] = float(b @ u)
        bs.append(b)
    if not np.all(np.isfinite(strains)):
        return bar.evaluate(u)
    try:
        response = bar.material.integrate_batch(strains,_packed_histories(bar))
    except Exception:
        return bar.evaluate(u)
    stress, tangent = response.stress, response.tangent
    if (stress.shape != (count,) or tangent.shape != (count,)
            or not np.all(np.isfinite([strains,stress,tangent]))):
        return bar.evaluate(u)
    stiffness, force = np.zeros((30,30)), np.zeros(30)
    for q,(b,weight) in enumerate(zip(bs,bar.weights)):
        force += b*float(stress[q])*bar.area*weight
        stiffness += np.outer(b,b)*float(tangent[q])*bar.area*weight
        if bar.geometric_nonlinearity:
            gradient = bar.directional_gradients[q]
            stiffness += np.kron(np.outer(gradient,gradient),np.eye(3))*float(stress[q])*bar.area*weight
    point_data = response.point_data()
    data = dict(kind="bar",positions=bar.positions.copy(),weights=bar.weights.copy(),
                strains=strains,stresses=stress,stretches=stretches,
                record_states=point_data,outputs=point_data,
                geometric=bar.geometric_nonlinearity,area=bar.area)
    return TrialBarResponse(stiffness,force,point_data,data)
