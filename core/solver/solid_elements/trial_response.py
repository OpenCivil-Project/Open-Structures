"""Deferred record payloads for the numerical-only solid trial API.

The scalar element APIs stay the reference implementation. These helpers hold
independent numeric snapshots, without constructing point dictionaries or
evaluating plotting diagnostics until a consumer requests integration_points.
"""

from copy import deepcopy

import numpy as np

from .materials import (ConcreteDamage3D, J2Steel3D, LinearElastic3D,
                        UniaxialElastic, UniaxialSteel)
from .viscous_concrete import ViscoConcreteDamage3D, VISCOUS_STATE_KEYS


_BUILTIN_METHODS = {kind: kind.integrate for kind in (
    LinearElastic3D, J2Steel3D, ConcreteDamage3D, ViscoConcreteDamage3D)}
_BUILTIN_METHODS.update({kind: kind.integrate_scalar for kind in (
    UniaxialElastic, UniaxialSteel)})


def builtin_material(material, scalar=False):
    """Allow direct read-only integration only for the unmodified built-ins."""
    accepted = (UniaxialElastic, UniaxialSteel) if scalar else (
        LinearElastic3D, J2Steel3D, ConcreteDamage3D, ViscoConcreteDamage3D)
    kind = type(material)
    method = "integrate_scalar" if scalar else "integrate"
    return (kind in accepted and getattr(getattr(material, method), "__func__", None)
            is _BUILTIN_METHODS[kind])


def _plain_number(value):
    return (type(value) in (float, int, bool) or
            isinstance(value, np.generic) and value.dtype.kind in "fiub")


def plain_histories(material, states):
    """Custom state objects retain the scalar deepcopy/validation contract."""
    if type(material) is ViscoConcreteDamage3D:
        keys = VISCOUS_STATE_KEYS
    elif type(material) is ConcreteDamage3D:
        keys = {"kappa_t", "kappa_c", "tensile_damage", "compression_damage",
                "characteristic_length"}
    elif type(material) in (J2Steel3D, UniaxialSteel):
        keys = {"plastic_strain", "equivalent_plastic_strain"}
    else:
        keys = set()
    for state in states:
        if state is None:
            continue
        if type(state) is not dict or not state.keys() <= keys:
            return False
        for key, value in state.items():
            if key == "plastic_strain" and type(material) is J2Steel3D:
                if type(value) is np.ndarray and value.dtype.kind in "fiu":
                    continue
                if type(value) is list and all(_plain_number(v) for v in value):
                    continue
                return False
            if not _plain_number(value):
                return False
    return True


def copy_builtin_state(state):
    """Copy the built-in returned state without recursive per-point deepcopy."""
    return {key: value.copy() if type(value) is np.ndarray else value
            for key, value in state.items()}


def geometry_payload(kinematics):
    """Snapshot interpolation data while deferring physical point coordinates."""
    return {"natural_coordinates": kinematics.quadrature_points.copy(),
            "shape_values": kinematics.shape_values.copy(),
            "coordinates": kinematics.coords.copy(),
            "weights": kinematics.weights.copy()}


def safe_record_values(*arrays):
    """Exceptional finite magnitudes keep scalar diagnostic exception timing."""
    return all(np.max(np.abs(values)) <= 1e40 for values in arrays)


def _point_mapping(source, index, method):
    getter = getattr(source, method, None)
    return getter(index) if getter is not None else source[index]


def _build_points(data):
    # Local imports avoid an element/helper import cycle and use the exact
    # scalar diagnostic functions without retaining a bound element callback.
    from .nonlinear_element import voigt_tensor, von_mises
    from .total_lagrangian import tensor_voigt

    points = []
    kind = data["kind"]
    for q, weight in enumerate(data["weights"]):
        state = _point_mapping(data["record_states"], q, "point_state")
        outputs = _point_mapping(data["outputs"], q, "point_outputs")
        if kind == "bar":
            strain, stress = float(data["strains"][q]), float(data["stresses"][q])
            point = {"coordinates": data["positions"][q].tolist(),
                     "weight": float(weight), "strain": strain, "stress": stress,
                     "state": deepcopy(state)}
            point.update(deepcopy(outputs))
            if data["geometric"]:
                stretch = float(data["stretches"][q])
                point.update(strain_measure="green_lagrange", stress_measure="second_piola",
                             stretch=stretch, axial_force=stress*stretch*data["area"])
        else:
            strain, stress = data["strains"][q], data["stresses"][q]
            if kind == "total_lagrangian":
                f, jacobian = data["deformation_gradients"][q], float(data["jacobians"][q])
                cauchy = tensor_voigt(f @ voigt_tensor(stress) @ f.T/jacobian)
                point = {
                    "natural_coordinates": data["natural_coordinates"][q].tolist(),
                    "coordinates": (data["shape_values"][q] @ data["coordinates"]).tolist(),
                    "weight": float(weight), "strain": strain.tolist(),
                    "stress": cauchy.tolist(), "second_piola_stress": stress.tolist(),
                    "deformation_gradient": f.tolist(), "volume_ratio": jacobian,
                    "strain_measure": "green_lagrange", "stress_measure": "cauchy",
                    "von_mises": von_mises(cauchy),
                    "principal_stresses": np.linalg.eigvalsh(voigt_tensor(cauchy))[::-1].tolist(),
                    "principal_strains": np.linalg.eigvalsh(data["strain_tensors"][q])[::-1].tolist(),
                    "state": deepcopy(state),
                }
            else:
                point = {
                    "natural_coordinates": data["natural_coordinates"][q].tolist(),
                    "coordinates": (data["shape_values"][q] @ data["coordinates"]).tolist(),
                    "weight": float(weight), "strain": strain.tolist(),
                    "stress": stress.tolist(), "von_mises": von_mises(stress),
                    "principal_stresses": np.linalg.eigvalsh(voigt_tensor(stress))[::-1].tolist(),
                    "principal_strains": np.linalg.eigvalsh(voigt_tensor(strain, True))[::-1].tolist(),
                    "state": deepcopy(state),
                }
            point.update(deepcopy(outputs))
        points.append(point)
    return points


def _snapshot_states_match(states, source):
    """Compact only unchanged array-backed states; preserve all other copies."""
    from .material_batch import MaterialPointData
    if (type(source) is not MaterialPointData or type(states) is not list
            or set(vars(source)) != {'state', 'outputs', '_count'}
            or type(source.state) is not dict or type(source._count) is not int
            or len(states) != source._count
            or any(type(key) is not str for key in source.state)):
        return False
    try:
        for index, actual in enumerate(states):
            expected = source.point_state(index)
            if type(actual) is not dict or list(actual) != list(expected):
                return False
            for key, value in actual.items():
                reference = expected[key]
                if type(value) is not type(reference):
                    return False
                if type(value) is float:
                    if value != value or reference != reference or value.hex() != reference.hex():
                        return False
                elif type(value) in (int, bool):
                    if value != reference:
                        return False
                elif type(value) is np.ndarray:
                    if (value.dtype.kind not in 'fiub' or value.dtype != reference.dtype
                            or value.dtype.metadata is not None or reference.dtype.metadata is not None
                            or value.shape != reference.shape or not value.flags.c_contiguous
                            or not reference.flags.c_contiguous
                            or value.flags.writeable != reference.flags.writeable
                            or value.tobytes() != reference.tobytes()):
                        return False
                else:
                    return False
    except Exception:
        # This is an optional retention optimization. Custom conversion
        # failures must keep the original deepcopy path and its behavior.
        return False
    return True


class DeferredIntegrationPoints:
    """Mixin preserving response fields while deferring record construction."""
    def __init__(self, stiffness, internal_force, trial_states, record_data):
        self.stiffness = stiffness
        self.internal_force = internal_force
        self._trial_states = trial_states if isinstance(trial_states, list) else None
        self._state_source = None if isinstance(trial_states, list) else trial_states
        self._record_data = record_data
        self._integration_points = None

    @property
    def trial_states(self):
        if self._trial_states is None:
            self._trial_states = self._state_source.state_dicts()
        return self._trial_states

    @trial_states.setter
    def trial_states(self, states):
        self._trial_states = states
        self._state_source = None

    @property
    def integration_points(self):
        if self._integration_points is None:
            self._integration_points = _build_points(self._record_data)
        return self._integration_points

    @integration_points.setter
    def integration_points(self, points):
        self._integration_points = points

    def record_snapshot(self):
        """Independent export payload without retaining Newton stiffness/force."""
        snapshot = type(self).__new__(type(self))
        snapshot.stiffness = None
        snapshot.internal_force = None
        trial_states = self._trial_states
        if (type(self._record_data) is dict
                and self._state_source is self._record_data.get('record_states')
                and _snapshot_states_match(trial_states, self._state_source)):
            # The existing getter recreates equal private state dictionaries.
            # Mutated/custom states keep their independent deepcopy below.
            trial_states = None
        (snapshot._trial_states, snapshot._state_source, snapshot._record_data,
         snapshot._integration_points) = deepcopy((
             trial_states, self._state_source, self._record_data,
             self._integration_points))
        return snapshot
