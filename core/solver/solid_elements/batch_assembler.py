"""Chunked, numerical-only solid evaluation beside the scalar element oracle.

Matrix products retain the scalar operand association. A short quadrature loop
accumulates every element in its original order, while NumPy evaluates whole
chunks of elements and bars. Any unsupported or exceptional input returns None
so the caller can replay the complete original element/bar evaluation order.
"""

from dataclasses import dataclass

import numpy as np

from .embedded_reinforcement import (EmbeddedBarSegment, TrialBarResponse,
                                     _SCALAR_BAR_EVALUATE)
from .material_batch import (MaterialPointData, builtin_batch_material,
                             pack_states, state_fingerprint)
from .materials import (ConcreteDamage3D, J2Steel3D, LinearElastic3D,
                        UniaxialElastic, UniaxialSteel)
from .viscous_concrete import ViscoConcreteDamage3D
from .nonlinear_element import (NonlinearTet10, TrialElementResponse,
                                _SCALAR_EVALUATE, _SCALAR_MATERIAL_RESPONSE)
from .total_lagrangian import TotalLagrangianTet10, _SCALAR_TOTAL_EVALUATE
from .trial_response import plain_histories, safe_record_values
from .solid_run_control import measure


@dataclass
class BatchEvaluation:
    element_stiffness: np.ndarray
    element_force: np.ndarray
    bar_stiffness: np.ndarray
    bar_force: np.ndarray
    responses: list
    bar_responses: list


_BATCH_ELEMENT_EVALUATE = NonlinearTet10.evaluate_batch_trial
_BATCH_BAR_EVALUATE = EmbeddedBarSegment.evaluate_batch_trial
_BATCH_MATERIAL_METHODS = {kind: kind.integrate_batch for kind in (
    LinearElastic3D, ConcreteDamage3D, ViscoConcreteDamage3D, J2Steel3D, UniaxialElastic, UniaxialSteel)}
_MATERIAL_FIELDS = {
    LinearElastic3D: ('C',),
    ConcreteDamage3D: ('C', 'E', 'ft', 'fc', 'Gf', 'Gc', 'mu', 'lam', 'energy_scale'),
    ViscoConcreteDamage3D: ('C', 'E', 'ft', 'fc', 'Gf', 'Gc', 'mu', 'lam', 'energy_scale', 'damage_viscosity'),
    J2Steel3D: ('C', 'G', 'fy', 'H', '_Pdev', '_Ddev', '_Dvol'),
    UniaxialElastic: ('E',),
    UniaxialSteel: ('E', 'fy', 'H'),
}


def _array_key(value):
    if type(value) is not np.ndarray or value.dtype.kind not in 'fiu':
        raise TypeError('Unsupported batch array')
    return value.dtype.str, value.shape, value.tobytes()


def _number_key(value):
    # Constructor-produced coefficients are Python floats. Exotic numeric
    # objects retain the original scalar promotion/deepcopy behavior.
    if type(value) not in (float, int, bool):
        raise TypeError('Unsupported batch coefficient')
    return type(value), value


def _material_key(material):
    if (not builtin_batch_material(material) or
            getattr(material.integrate_batch, '__func__', None)
            is not _BATCH_MATERIAL_METHODS.get(type(material))):
        raise TypeError('Unsupported batch material hook')
    fields = []
    for name in _MATERIAL_FIELDS[type(material)]:
        value = getattr(material, name)
        fields.append((name, _array_key(value) if isinstance(value, np.ndarray) else _number_key(value)))
    return type(material), tuple(fields)


def _copy_arrays(values):
    result = {name: np.array(value, copy=True) for name, value in values.items()}
    for value in result.values():
        value.flags.writeable = False
    return result


def _point_source(response, start, count):
    # Sliced arrays deepcopy only their nq contents. This object has no parent
    # batch, tangent, or stress reference, so committing one element stays small.
    stop = start+count
    return MaterialPointData({key: value[start:stop] for key, value in response.state.items()},
                             {key: value[start:stop] for key, value in response.outputs.items()},
                             count=count)


def _stress_tensors(stress):
    result = np.empty(stress.shape[:-1]+(3, 3))
    result[..., 0, 0], result[..., 1, 1], result[..., 2, 2] = (
        stress[..., 0], stress[..., 1], stress[..., 2])
    result[..., 0, 1] = result[..., 1, 0] = stress[..., 3]
    result[..., 1, 2] = result[..., 2, 1] = stress[..., 4]
    result[..., 0, 2] = result[..., 2, 0] = stress[..., 5]
    return result


def _green_matrices(fs, gradients):
    count, points = fs.shape[:2]
    result = np.empty((count, points, 6, 30))
    for a in range(3):
        result[:, :, a] = (gradients[:, :, a, :, None]*fs[:, :, None, :, a]).reshape(count, points, 30)
    for row, (a, c) in enumerate(((0, 1), (1, 2), (0, 2)), 3):
        result[:, :, row] = (gradients[:, :, c, :, None]*fs[:, :, None, :, a]
                              + gradients[:, :, a, :, None]*fs[:, :, None, :, c]).reshape(count, points, 30)
    return result


class BatchedSolidEvaluator:
    def __init__(self, solver, chunk_size=256):
        self.solver = solver
        self.chunk_size = int(chunk_size)
        if self.chunk_size < 1:
            raise ValueError('Batch chunk size must be positive')
        self._geometry_cache = {}
        self._history_cache = {}
        self._group_cache = {}

    def _geometry(self, obj, geometric, bar=False):
        if bar:
            values = dict(weights=obj.weights, positions=obj.positions, B_matrices=obj.B)
            if geometric:
                values.update(gradients=obj.directional_gradients, direction=obj.direction)
            scalar = {'area': obj.area}
            q = len(obj.weights)
            shapes = {'weights': (q,), 'positions': (q, 3), 'B_matrices': (q, 30)}
            if geometric:
                shapes.update(gradients=(q, 10), direction=(3,))
        else:
            kin = obj.kinematics
            values = dict(weights=kin.weights, natural_coordinates=kin.quadrature_points,
                          shape_values=kin.shape_values, coordinates=kin.coords)
            values['gradients' if geometric else 'B_matrices'] = kin.gradients if geometric else kin.B_matrices
            scalar = {'characteristic_length': kin.characteristic_length}
            q = len(kin.weights)
            shapes = dict(weights=(q,), natural_coordinates=(q, 3), shape_values=(q, 10), coordinates=(10, 3))
            shapes['gradients' if geometric else 'B_matrices'] = (q, 3, 10) if geometric else (q, 6, 30)
        if q == 0 or any(value.shape != shapes[name] for name, value in values.items()):
            raise ValueError('Unsupported batch interpolation shape')
        fingerprint = (bar, geometric, tuple((name, _array_key(value)) for name, value in values.items()),
                       tuple((name, _number_key(value)) for name, value in scalar.items()))
        saved = self._geometry_cache.get(id(obj))
        if saved is None or saved[0] is not obj or saved[1] != fingerprint:
            data = _copy_arrays(values)
            data.update(scalar)
            saved = (obj, fingerprint, data)
            self._geometry_cache[id(obj)] = saved
        return saved[2], q

    def _history(self, obj, count):
        if (len(obj.committed_states) != count or
                not plain_histories(obj.material, obj.committed_states)):
            raise ValueError('Unsupported batch history')
        fingerprint = (type(obj.material), id(obj.committed_states), state_fingerprint(obj.committed_states))
        saved = self._history_cache.get(id(obj))
        if saved is None or saved[0] is not obj or saved[1] != fingerprint:
            saved = (obj, fingerprint, pack_states(obj.material, obj.committed_states, count))
            self._history_cache[id(obj)] = saved
        return saved[2]

    def _stack(self, key, geometries, histories, next_cache):
        saved = self._group_cache.get(key)
        geometry_sources, history_sources = tuple(geometries), tuple(histories)
        same_geometry = saved is not None and all(a is b for a, b in zip(saved[0], geometry_sources))
        same_history = saved is not None and all(a is b for a, b in zip(saved[1], history_sources))
        if same_geometry:
            stacked = saved[2]
        else:
            stacked = {name: np.stack([row[name] for row in geometries]) for name in geometries[0]}
        if same_history:
            packed = saved[3]
        else:
            packed = {name: np.concatenate([row[name] for row in histories], axis=0) for name in histories[0]}
        next_cache[key] = (geometry_sources, history_sources, stacked, packed)
        return stacked, packed

    def evaluate(self, displacement):
        """Return batch arrays, or None for a complete scalar-order replay."""
        try:
            return self._evaluate(displacement)
        except (MemoryError, KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            return None

    def _evaluate(self, displacement):
        solver = self.solver
        u = np.asarray(displacement, dtype=float)
        if u.shape != (solver.total_dofs,) or not np.all(np.isfinite(u)):
            return None
        elements, bars = solver.elements, solver.bars
        if not elements:
            return None
        groups = {}
        geometries, histories = {}, {}
        for index, element in enumerate(elements):
            geometric = type(element) is TotalLagrangianTet10
            if type(element) not in (NonlinearTet10, TotalLagrangianTet10):
                return None
            expected = _SCALAR_TOTAL_EVALUATE if geometric else _SCALAR_EVALUATE
            if (getattr(element.material_response, '__func__', None) is not _SCALAR_MATERIAL_RESPONSE
                    or getattr(element.evaluate, '__func__', None) is not expected
                    or getattr(element.evaluate_batch_trial, '__func__', None) is not _BATCH_ELEMENT_EVALUATE):
                return None
            material_key = _material_key(element.material)
            geometries[index], q = self._geometry(element, geometric)
            histories[index] = self._history(element, q)
            groups.setdefault((False, geometric, q, material_key), []).append(index)
        bar_geometry, bar_history = {}, {}
        for number, (host, bar) in enumerate(bars):
            # Scalar NumPy indexing permits negative hosts. Replay that path
            # rather than let aliased negative/positive hosts enter batch layers.
            if (isinstance(host, (bool, np.bool_)) or
                    not isinstance(host, (int, np.integer)) or
                    not 0 <= host < len(elements)):
                return None
            if (type(bar) is not EmbeddedBarSegment or
                    getattr(bar.evaluate, '__func__', None) is not _SCALAR_BAR_EVALUATE
                    or getattr(bar.evaluate_batch_trial, '__func__', None) is not _BATCH_BAR_EVALUATE):
                return None
            material_key = _material_key(bar.material)
            geometric = bool(bar.geometric_nonlinearity)
            bar_geometry[number], q = self._geometry(bar, geometric, bar=True)
            bar_history[number] = self._history(bar, q)
            groups.setdefault((True, geometric, q, material_key), []).append(number)
        element_k, element_f = np.empty((len(elements), 30, 30)), np.empty((len(elements), 30))
        bar_k, bar_f = np.empty((len(bars), 30, 30)), np.empty((len(bars), 30))
        responses, bar_responses = [None]*len(elements), [None]*len(bars)
        next_cache = {}
        for group, indices in groups.items():
            is_bar, geometric, q, _ = group
            for start in range(0, len(indices), self.chunk_size):
                chosen = indices[start:start+self.chunk_size]
                objects = [bars[i][1] for i in chosen] if is_bar else [elements[i] for i in chosen]
                source_geometry, source_history = (bar_geometry, bar_history) if is_bar else (geometries, histories)
                key = group+(tuple(chosen),)
                data, old = self._stack(key, [source_geometry[i] for i in chosen],
                                        [source_history[i] for i in chosen], next_cache)
                dofs = solver.dofs[[bars[i][0] for i in chosen] if is_bar else chosen]
                local_u = u[dofs]
                if is_bar:
                    values = self._bars(objects[0].material, local_u, data, old, geometric)
                else:
                    values = self._elements(objects[0].material, local_u, data, old, geometric)
                if values is None:
                    return None
                stiffness, force, strains, material, extra = values
                target_k, target_f, target_responses = (bar_k, bar_f, bar_responses) if is_bar else (element_k, element_f, responses)
                target_k[chosen], target_f[chosen] = stiffness, force
                stress = np.asarray(material.stress, dtype=float).reshape((len(chosen), q)+(() if is_bar else (6,)))
                for local, index in enumerate(chosen):
                    source = _point_source(material, local*q, q)
                    record_fields = ('weights', 'positions') if is_bar else (
                        'weights', 'natural_coordinates', 'shape_values', 'coordinates')
                    # Metadata keeps each scalar element's original dtype and
                    # dot-product operands even in mixed-dtype numeric groups.
                    record = {name: source_geometry[index][name] for name in record_fields}
                    record.update(kind='bar' if is_bar else 'total_lagrangian' if geometric else 'small_strain',
                                  strains=strains[local], stresses=stress[local], record_states=source, outputs=source)
                    record.update({name: value[local] for name, value in extra.items()})
                    if is_bar:
                        record['geometric'] = geometric
                        record['area'] = float(data['area'][local])
                    response_type = TrialBarResponse if is_bar else TrialElementResponse
                    target_responses[index] = response_type(target_k[index], target_f[index], source, record)
        self._group_cache = next_cache
        current_objects = {id(obj) for obj in elements+[bar for _, bar in bars]}
        self._geometry_cache = {key: value for key, value in self._geometry_cache.items() if key in current_objects}
        self._history_cache = {key: value for key, value in self._history_cache.items() if key in current_objects}
        return BatchEvaluation(element_k, element_f, bar_k, bar_f, responses, bar_responses)

    @staticmethod
    def _elements(material, u, data, old, geometric):
        weights, count, q = data['weights'], len(u), data['weights'].shape[1]
        extra = {}
        if geometric:
            gradients = data['gradients']
            fs = np.eye(3)+u.reshape(count, 10, 3)[:, None].swapaxes(-1, -2) @ gradients.swapaxes(-1, -2)
            jacobians = np.linalg.det(fs)
            if not np.all(np.isfinite(jacobians)) or np.any(jacobians <= 1e-10):
                return None
            tensors = (fs.swapaxes(-1, -2) @ fs-np.eye(3))/2
            strains = np.stack((tensors[...,0,0], tensors[...,1,1], tensors[...,2,2],
                                2*tensors[...,0,1], 2*tensors[...,1,2], 2*tensors[...,0,2]), axis=-1)
            bs = _green_matrices(fs, gradients)
            extra.update(deformation_gradients=fs, strain_tensors=tensors, jacobians=jacobians)
            if not safe_record_values(fs):
                return None
        else:
            bs = data['B_matrices']
            strains = (bs @ u[:, None, :, None])[..., 0]
        if not safe_record_values(strains):
            return None
        with measure('material_integration'):
            response = material.integrate_batch(strains.reshape(-1, 6), old,
                characteristic_length=np.repeat(data['characteristic_length'], q))
        if response._scalar_records is not None:
            return None
        stress = np.asarray(response.stress, dtype=float).reshape(count, q, 6)
        tangent = np.asarray(response.tangent, dtype=float).reshape(count, q, 6, 6)
        if not safe_record_values(stress) or not np.all(np.isfinite(tangent)):
            return None
        transpose = bs.swapaxes(-1, -2)
        force_q = (transpose @ stress[..., None])[..., 0]*weights[..., None]
        stiffness_q = (transpose @ tangent) @ bs
        if geometric:
            geometric_q = (gradients.swapaxes(-1, -2) @ _stress_tensors(stress)) @ gradients
            blocks = stiffness_q.reshape(count, q, 10, 3, 10, 3)
            for component in range(3):
                blocks[:, :, :, component, :, component] += geometric_q
        stiffness_q *= weights[..., None, None]
        stiffness, force = np.zeros((count, 30, 30)), np.zeros((count, 30))
        for point in range(q):
            stiffness += stiffness_q[:, point]
            force += force_q[:, point]
        if not np.all(np.isfinite(stiffness)) or not np.all(np.isfinite(force)):
            return None
        return stiffness, force, strains, response, extra

    @staticmethod
    def _bars(material, u, data, old, geometric):
        count, q = data['weights'].shape
        bs = data['B_matrices']
        extra = {}
        if geometric:
            gradients = data['gradients']
            deformed = data['direction'][:, None]+(
                u.reshape(count, 10, 3)[:, None].swapaxes(-1, -2) @ gradients[..., None])[...,0]
            stretch = np.sqrt((deformed[...,None,:] @ deformed[...,None])[...,0,0])
            if np.any(stretch <= 1e-10):
                return None
            strains = (stretch*stretch-1)/2
            bs = (gradients[...,None]*deformed[:,:,None,:]).reshape(count, q, 30)
            extra['stretches'] = stretch
        else:
            strains = (bs[...,None,:] @ u[:,None,:,None])[...,0,0]
        if not safe_record_values(strains):
            return None
        with measure('material_integration'):
            response = material.integrate_batch(strains.ravel(), old)
        if response._scalar_records is not None:
            return None
        stress = np.asarray(response.stress, dtype=float).reshape(count, q)
        tangent = np.asarray(response.tangent, dtype=float).reshape(count, q)
        if not np.all(np.isfinite(stress)) or not np.all(np.isfinite(tangent)):
            return None
        area, weights = data['area'][:,None], data['weights']
        force_q = bs*stress[...,None]*area[...,None]*weights[...,None]
        stiffness_q = bs[..., :, None]*bs[..., None, :]*tangent[..., None, None]*area[...,None,None]*weights[...,None,None]
        if geometric:
            geometric_q = gradients[..., :, None]*gradients[..., None, :]
            geometric_q = geometric_q*stress[...,None,None]*area[...,None,None]*weights[...,None,None]
        stiffness, force = np.zeros((count,30,30)), np.zeros((count,30))
        for point in range(q):
            force += force_q[:,point]
            stiffness += stiffness_q[:,point]
            if geometric:
                blocks = stiffness.reshape(count,10,3,10,3)
                for component in range(3):
                    blocks[:,:,component,:,component] += geometric_q[:,point]
        if not np.all(np.isfinite(stiffness)) or not np.all(np.isfinite(force)):
            return None
        return stiffness, force, strains, response, extra
