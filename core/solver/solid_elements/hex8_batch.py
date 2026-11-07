import numpy as np
from core.solver.solid_elements.batch_assembler import *
from core.solver.solid_elements.batch_assembler import (
    _material_key, _array_key, _number_key, _copy_arrays, _point_source)
from .hex8 import NonlinearHex8Bbar, EmbeddedHex8Bar

_HEX_EVALUATE = NonlinearHex8Bbar.evaluate
_HEX_BAR_EVALUATE = EmbeddedHex8Bar.evaluate

class BatchedHex8Evaluator(BatchedSolidEvaluator):
    def _geometry(self, obj, geometric, bar=False):
        if geometric:
            raise ValueError('Hex8 B-bar numerical batching is small-strain only')
        if bar:
            values = dict(weights=obj.weights, positions=obj.positions, B_matrices=obj.B)
            scalar = {'area': obj.area}
            q = len(obj.weights)
            shapes = {'weights': (q,), 'positions': (q, 3), 'B_matrices': (q, 24)}
        else:
            kin = obj.kinematics
            values = dict(weights=kin.weights, natural_coordinates=kin.quadrature_points,
                          shape_values=kin.shape_values, coordinates=kin.coords, B_matrices=kin.B_bar_matrices)
            scalar = {'characteristic_length': kin.characteristic_length}
            q = len(kin.weights)
            shapes = dict(weights=(q,), natural_coordinates=(q, 3), shape_values=(q, 8),
                          coordinates=(8, 3), B_matrices=(q, 6, 24))
        if q == 0 or any(value.shape != shapes[name] for name, value in values.items()):
            raise ValueError('Unsupported Hex8 batch interpolation shape')
        fingerprint = (bar, geometric, tuple((name, _array_key(value)) for name, value in values.items()),
                       tuple((name, _number_key(value)) for name, value in scalar.items()))
        saved = self._geometry_cache.get(id(obj))
        if saved is None or saved[0] is not obj or saved[1] != fingerprint:
            data = _copy_arrays(values)
            data.update(scalar)
            saved = (obj, fingerprint, data)
            self._geometry_cache[id(obj)] = saved
        return saved[2], q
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
            geometric = False
            if type(element) is not NonlinearHex8Bbar or getattr(element.evaluate, '__func__', None) is not _HEX_EVALUATE:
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
            if type(bar) is not EmbeddedHex8Bar or getattr(bar.evaluate, '__func__', None) is not _HEX_BAR_EVALUATE:
                return None
            material_key = _material_key(bar.material)
            geometric = bool(bar.geometric_nonlinearity)
            bar_geometry[number], q = self._geometry(bar, geometric, bar=True)
            bar_history[number] = self._history(bar, q)
            groups.setdefault((True, geometric, q, material_key), []).append(number)
        element_k, element_f = np.empty((len(elements), 24, 24)), np.empty((len(elements), 24))
        bar_k, bar_f = np.empty((len(bars), 24, 24)), np.empty((len(bars), 24))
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
        if geometric:
            return None
        weights, count, q = data['weights'], len(u), data['weights'].shape[1]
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
        stiffness_q *= weights[..., None, None]
        stiffness, force = np.zeros((count, 24, 24)), np.zeros((count, 24))
        for point in range(q):
            stiffness += stiffness_q[:, point]
            force += force_q[:, point]
        if not np.all(np.isfinite(stiffness)) or not np.all(np.isfinite(force)):
            return None
        return stiffness, force, strains, response, {}

    @staticmethod
    def _bars(material, u, data, old, geometric):
        if geometric:
            return None
        count, q = data['weights'].shape
        bs = data['B_matrices']
        strains = (bs[..., None, :] @ u[:, None, :, None])[..., 0, 0]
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
        area, weights = data['area'][:, None], data['weights']
        force_q = bs*stress[..., None]*area[..., None]*weights[..., None]
        stiffness_q = bs[..., :, None]*bs[..., None, :]*tangent[..., None, None]*area[..., None, None]*weights[..., None, None]
        stiffness, force = np.zeros((count, 24, 24)), np.zeros((count, 24))
        for point in range(q):
            force += force_q[:, point]
            stiffness += stiffness_q[:, point]
        if not np.all(np.isfinite(stiffness)) or not np.all(np.isfinite(force)):
            return None
        return stiffness, force, strains, response, {}
