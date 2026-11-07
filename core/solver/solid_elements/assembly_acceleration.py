"""Opt-in ordered concurrent chunks and float64 JIT solid arithmetic.

The default serial BatchedSolidEvaluator and all scalar oracle bodies remain
unchanged. Jobs are prepared serially and numerical results collected in order.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from copy import copy
from dataclasses import dataclass
from importlib import import_module
from types import MappingProxyType
from threading import Lock
import cProfile
import time
import numpy as np
from .batch_assembler import (BatchEvaluation, BatchedSolidEvaluator,
    NonlinearTet10, TotalLagrangianTet10, EmbeddedBarSegment,
    TrialElementResponse, TrialBarResponse,
    _BATCH_ELEMENT_EVALUATE, _BATCH_BAR_EVALUATE, _MATERIAL_FIELDS,
    _material_key, _point_source, _stress_tensors,
    _SCALAR_TOTAL_EVALUATE, _SCALAR_EVALUATE, _SCALAR_MATERIAL_RESPONSE,
    _SCALAR_BAR_EVALUATE)
from .trial_response import safe_record_values
from .solid_run_control import SolidRunControl, _active_control, measure, count

@dataclass(frozen=True)
class NumericalJob:
    chosen: tuple
    is_bar: bool
    geometric: bool
    points: int
    material: object
    u: object
    data: object
    old: object
    context: object
    capture_profile: bool

class WorkerCapture(SolidRunControl):
    def __init__(self):
        super().__init__(callback=lambda *args: None)
        self.intervals = []
    @contextmanager
    def measure(self, name):
        started = time.perf_counter()
        try:
            yield
        finally:
            if name == 'material_integration':
                self.intervals.append((started, time.perf_counter()))

class ThreadedBatchedSolidEvaluator(BatchedSolidEvaluator):
    def __init__(self, solver, chunk_size=256, workers=2):
        super().__init__(solver, chunk_size)
        if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
            raise ValueError('Assembly workers must be a positive integer')
        self.workers = workers
        self.scalar_fallbacks = 0
    def evaluate(self, displacement):
        value = BatchedSolidEvaluator.evaluate(self, displacement)
        if getattr(self, '_numba_failure', None) is not None and not self._numba_failure_logged:
            self._numba_failure_logged = True
            observer = _active_control.get() or getattr(self, '_run_observer', None)
            if observer is not None:
                observer.log('Numba arithmetic failed; falling back to the original NumPy arithmetic: '
                             +self._numba_failure)
        if value is None:
            self.scalar_fallbacks += 1
            count('accelerated_scalar_replays')
            observer = _active_control.get()
            if observer is not None and self.scalar_fallbacks == 1:
                observer.log('Opt-in assembly encountered unsupported or exceptional input; '
                             'replaying the complete original scalar element/bar order')
        return value
    def _execute(self, job):
        capture = WorkerCapture()
        profiler = cProfile.Profile() if job.capture_profile else None
        with capture.activate():
            if profiler is not None:
                profiler.enable()
            try:
                function = self._bars if job.is_bar else self._elements
                values = function(job.material, job.u, job.data, job.old, job.geometric)
            except (MemoryError, KeyboardInterrupt, SystemExit):
                raise
            except Exception:
                values = None
            finally:
                if profiler is not None:
                    profiler.disable()
        return values, tuple(capture.intervals), profiler
    def _execute_context(self, job):
        return job.context.run(self._execute, job)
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
        jobs = []
        run_observer = _active_control.get()
        for group, indices in groups.items():
            is_bar, geometric, q, _ = group
            for start in range(0, len(indices), self.chunk_size):
                chosen = indices[start:start+self.chunk_size]
                objects = [bars[i][1] for i in chosen] if is_bar else [elements[i] for i in chosen]
                source_geometry, source_history = (bar_geometry, bar_history) if is_bar else (geometries, histories)
                key = group+(tuple(chosen),)
                data, old = self._stack(key, [source_geometry[i] for i in chosen],
                                        [source_history[i] for i in chosen], next_cache)
                for array in tuple(data.values())+tuple(old.values()):
                    array.flags.writeable = False
                dofs = solver.dofs[[bars[i][0] for i in chosen] if is_bar else chosen]
                local_u = u[dofs]
                local_u.flags.writeable = False
                material = copy(objects[0].material)
                for name in _MATERIAL_FIELDS[type(material)]:
                    value = getattr(material, name)
                    if isinstance(value, np.ndarray):
                        value = np.array(value, copy=True)
                        value.flags.writeable = False
                        setattr(material, name, value)
                jobs.append(NumericalJob(tuple(chosen), is_bar, geometric, q,
                             material, local_u, MappingProxyType(data), MappingProxyType(old), copy_context(), bool(getattr(run_observer, 'worker_profile_required', False))))
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            outcomes = list(pool.map(self._execute_context, jobs))
        if run_observer is not None:
            intervals = [span for _, spans, _ in outcomes for span in spans]
            profiles = [profile for _, _, profile in outcomes if profile is not None]
            run_observer.record_parallel_material_intervals(intervals, profiles)
        for job, (values, intervals, profile) in zip(jobs, outcomes):
            chosen = list(job.chosen)
            is_bar, geometric, q = job.is_bar, job.geometric, job.points
            data = job.data
            source_geometry = bar_geometry if is_bar else geometries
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


class _JITMethods:
    def _disable_numba(self, error):
        with self._numba_lock:
            if self._numba_failure is None:
                self._numba_failure = type(error).__name__+': '+str(error)
                self._kernels = None
                metadata = getattr(self.solver, 'solid_assembly_metadata', None)
                if metadata is not None:
                    metadata.update(effective_numba=False, arithmetic='NumPy',
                                    fallback_reason=self._numba_failure)
    def _elements(self, material, u, data, old, geometric):
        if self._kernels is None:
            return BatchedSolidEvaluator._elements(material, u, data, old, geometric)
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
            try:
                bs = self._kernels.green_matrices(fs, gradients)
            except (MemoryError, KeyboardInterrupt, SystemExit):
                raise
            except Exception as error:
                self._disable_numba(error)
                return BatchedSolidEvaluator._elements(material, u, data, old, geometric)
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

    def _bars(self, material, u, data, old, geometric):
        if self._kernels is None:
            return BatchedSolidEvaluator._bars(material, u, data, old, geometric)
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
        gradients_for_kernel = data['gradients'] if geometric else np.empty((1, 1, 1))
        try:
            stiffness, force = self._kernels.bar_accumulation(bs, stress, tangent, data['area'], data['weights'],
                                                gradients_for_kernel, geometric)
        except (MemoryError, KeyboardInterrupt, SystemExit):
            raise
        except Exception as error:
            self._disable_numba(error)
            return BatchedSolidEvaluator._bars(material, u, data, old, geometric)
        if not np.all(np.isfinite(stiffness)) or not np.all(np.isfinite(force)):
            return None
        return stiffness, force, strains, response, extra

class JITBatchedSolidEvaluator(_JITMethods, BatchedSolidEvaluator):
    evaluate = ThreadedBatchedSolidEvaluator.evaluate
    def __init__(self, solver, kernels, chunk_size=256):
        super().__init__(solver, chunk_size)
        self._kernels = kernels
        self._numba_lock = Lock()
        self._numba_failure = None
        self._numba_failure_logged = False
        self.scalar_fallbacks = 0

class JITThreadedBatchedSolidEvaluator(_JITMethods, ThreadedBatchedSolidEvaluator):
    def __init__(self, solver, kernels, chunk_size=256, workers=2):
        super().__init__(solver, chunk_size, workers)
        self._kernels = kernels
        self._numba_lock = Lock()
        self._numba_failure = None
        self._numba_failure_logged = False

def configure_assembly(solver, settings, observer=None):
    """Install only opt-in paths; expose requested/effective availability."""
    workers, requested_numba = settings.assembly_workers, settings.use_numba
    kernels, failure = None, None
    if requested_numba:
        try:
            kernels = import_module('.assembly_kernels', __package__)
        except (MemoryError, KeyboardInterrupt, SystemExit):
            raise
        except Exception as error:
            failure = type(error).__name__+': '+str(error)
            if observer is not None:
                observer.log('Numba assembly unavailable; falling back to NumPy: '+failure)
    if workers == 1 and kernels is None:
        evaluator = BatchedSolidEvaluator(solver)
    elif kernels is None:
        evaluator = ThreadedBatchedSolidEvaluator(solver, workers=workers)
    elif workers == 1:
        evaluator = JITBatchedSolidEvaluator(solver, kernels)
    else:
        evaluator = JITThreadedBatchedSolidEvaluator(solver, kernels, workers=workers)
    solver._batch_evaluator = evaluator
    evaluator._run_observer = observer
    solver.solid_assembly_metadata = {'requested_workers': workers, 'effective_workers': workers,
        'requested_numba': requested_numba, 'effective_numba': kernels is not None,
        'chunk_size': evaluator.chunk_size, 'fallback_reason': failure,
        'path': type(evaluator).__name__, 'arithmetic': 'float64 without fastmath' if kernels is not None else 'NumPy',
        'scalar_fallback': 'complete original element/bar order on unsupported or exceptional input'}
    if observer is not None:
        observer.log(f'Assembly: {workers} worker(s); '
                     f'{"optional Numba float64/no-fastmath" if kernels is not None else "NumPy"}; '
                     'numerical chunk results collected in original order')
        if kernels is not None:
            observer.log('Initial Numba invocation can include compilation; numerical fallback remains available')
    return dict(solver.solid_assembly_metadata)
