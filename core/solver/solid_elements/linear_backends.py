"""Solid-only linear backends; legacy SciPy calls remain in the Newton driver.

Auto is conservative: optional backends need a recorded full real-beam agreement
for the exact source/mesh before selection. Validation runs explicitly bypass
that gate, and are never treated as production validation by this module.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import ctypes
import hashlib
import importlib
import os
from pathlib import Path
import sys
import threading
import time

import numpy as np
from scipy import linalg
import scipy
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import (cg, gmres, minres, splu, spilu, LinearOperator)

try:
    from core.solver.solid_elements.solid_run_control import measure as run_measure
except ImportError:
    @contextmanager
    def run_measure(name):
        yield


@dataclass(frozen=True)
class BackendCapabilities:
    symbolic_analysis_reuse: bool = False
    numeric_factorization_reuse: bool = True
    multi_rhs: bool = True
    requires_spd: bool = False
    requires_symmetric: bool = False
    analysis_note: str = ''


def _structure_key(matrix, boundary_key=None):
    digest = hashlib.sha256()
    digest.update(matrix.indices.tobytes())
    digest.update(matrix.indptr.tobytes())
    return matrix.shape, digest.hexdigest(), boundary_key


def _matrix(matrix):
    result = matrix.tocsc(copy=True)
    result.sum_duplicates()
    result.sort_indices()
    if result.shape[0] != result.shape[1] or result.shape[0] < 1:
        raise ValueError('Solid backend requires a nonempty square matrix')
    if not np.all(np.isfinite(result.data)):
        raise ValueError('Solid backend matrix must be finite')
    return result


def _symmetric(matrix):
    difference = matrix-matrix.T
    asymmetry = float(np.max(np.abs(difference.data))) if difference.nnz else 0.
    scale = float(np.max(np.abs(matrix.data))) if matrix.nnz else 0.
    return asymmetry <= 1e-12*max(scale, np.finfo(float).tiny)


def _verified_spd(matrix, importer=importlib.import_module):
    """Verify using Cholesky, never infer SPD merely from symmetry/diagonals."""
    if not _symmetric(matrix):
        return False
    try:
        if matrix.shape[0] <= 256:
            linalg.cholesky(matrix.toarray(), lower=True, check_finite=True)
        else:
            cholmod = importer('sksparse.cholmod')
            factor = cholmod.cholesky(matrix)
            del factor
        return True
    except Exception:
        return False


class LinearBackend:
    name = 'abstract'
    capabilities = BackendCapabilities()

    def __init__(self, log=None):
        self.log = log or (lambda message: None)
        self.timings = {'analysis': 0., 'factorization': 0., 'back_substitution': 0.}
        self.counters = {'pattern_changes': 0, 'symbolic_analyses': 0,
                         'factorizations': 0, 'solves': 0,
                         'direct_fallbacks': 0, 'cache_invalidations': 0}
        self.matrix = None
        self._key = None
        self._factor = None
        self.selection_events = []

    @contextmanager
    def _measure(self, name):
        started = time.perf_counter()
        try:
            # Nested direct fallback factorization subtracts from the outer
            # solve bucket through the run observer's exclusive timing stack.
            with run_measure('factorization' if name == 'analysis' else name):
                yield
        finally:
            self.timings[name] += time.perf_counter()-started

    def pattern_analysis(self, matrix, boundary_key=None):
        selected = _matrix(matrix)
        key = _structure_key(selected, boundary_key)
        if key != self._key:
            if self._key is not None:
                self.counters['cache_invalidations'] += 1
            self.cleanup()
            self._key = key
            self.counters['pattern_changes'] += 1
        self.matrix = selected
        return selected

    def numeric_factorization(self, matrix, boundary_key=None):
        raise NotImplementedError

    def solve(self, right_hand_side):
        raise NotImplementedError

    def _rhs(self, rhs):
        if self.matrix is None:
            raise ValueError('Solid backend has no factorized matrix')
        rhs = np.asarray(rhs, dtype=float)
        if rhs.ndim not in (1, 2) or rhs.shape[0] != self.matrix.shape[0] or not np.all(np.isfinite(rhs)):
            raise ValueError('Solid backend RHS must be a finite compatible vector or matrix')
        return rhs

    def cleanup(self):
        self._factor = None

    def metadata(self):
        return {'backend': self.name, 'capabilities': asdict(self.capabilities),
                'timings_seconds': dict(self.timings), 'counters': dict(self.counters),
                'selection_events': list(self.selection_events)}


class SuperLUBackend(LinearBackend):
    name = 'scipy'
    capabilities = BackendCapabilities(analysis_note=
        'SciPy splu performs fresh symbolic analysis with each numeric factorization.')

    def __init__(self, log=None, cached_ordering=False):
        super().__init__(log)
        self.cached_ordering = bool(cached_ordering)
        self._ordering = None
        if self.cached_ordering:
            self.log('SuperLU cached ordering enabled; this does not reuse symbolic analysis')

    def cleanup(self):
        super().cleanup()
        self._ordering = None

    def numeric_factorization(self, matrix, boundary_key=None):
        matrix = self.pattern_analysis(matrix, boundary_key)
        with self._measure('factorization'):
            if self.cached_ordering and self._ordering is not None:
                self._factor = splu(matrix[:, self._ordering].tocsc(), permc_spec='NATURAL')
            else:
                self._factor = splu(matrix)
                if self.cached_ordering:
                    # perm_c maps an original column to its permuted position.
                    self._ordering = np.argsort(self._factor.perm_c)
                    self._first_factor_unpermuted = True
            self.counters['factorizations'] += 1
            self.counters['symbolic_analyses'] += 1
        if not self.cached_ordering or getattr(self, '_first_factor_unpermuted', False):
            self._solution_ordering = None
            self._first_factor_unpermuted = False
        else:
            self._solution_ordering = self._ordering
        return self

    def solve(self, right_hand_side):
        rhs = self._rhs(right_hand_side)
        if self._factor is None:
            raise ValueError('SuperLU numeric factorization has not run')
        with self._measure('back_substitution'):
            result = self._factor.solve(rhs)
            if self._solution_ordering is not None:
                reordered = np.empty_like(result)
                reordered[self._solution_ordering] = result
                result = reordered
            self.counters['solves'] += 1
        return result


class CholmodBackend(LinearBackend):
    name = 'cholmod'
    capabilities = BackendCapabilities(symbolic_analysis_reuse=True, requires_spd=True, requires_symmetric=True,
        analysis_note='CHOLMOD analyze reuses symbolic analysis when CSC structure and boundaries agree.')

    def __init__(self, log=None, importer=importlib.import_module):
        super().__init__(log)
        self.module = importer('sksparse.cholmod')

    def numeric_factorization(self, matrix, boundary_key=None):
        matrix = self.pattern_analysis(matrix, boundary_key)
        if not _symmetric(matrix):
            raise ValueError('CHOLMOD requires a symmetric positive-definite solid tangent')
        if self._factor is None:
            with self._measure('analysis'):
                self._factor = self.module.analyze(matrix)
                self.counters['symbolic_analyses'] += 1
        with self._measure('factorization'):
            # Failure here is the actual SPD rejection, including cracked or
            # geometric tangents whose symmetry alone does not establish SPD.
            self._factor.cholesky_inplace(matrix)
            self.counters['factorizations'] += 1
        return self

    def solve(self, right_hand_side):
        rhs = self._rhs(right_hand_side)
        if self._factor is None:
            raise ValueError('CHOLMOD numeric factorization has not run')
        with self._measure('back_substitution'):
            result = np.asarray(self._factor.solve_A(rhs))
            self.counters['solves'] += 1
        return result


class PardisoBackend(LinearBackend):
    name = 'pardiso'
    capabilities = BackendCapabilities(analysis_note=
        'pypardiso public factorize combines pattern analysis and numeric factorization; no symbolic reuse claimed.')

    def __init__(self, log=None, importer=importlib.import_module):
        super().__init__(log)
        self._adapter = importer('pypardiso').PyPardisoSolver()

    def numeric_factorization(self, matrix, boundary_key=None):
        matrix = self.pattern_analysis(matrix, boundary_key)
        with self._measure('factorization'):
            self._adapter.factorize(matrix)
            self.counters['factorizations'] += 1
            self.counters['symbolic_analyses'] += 1
        self._factor = self._adapter
        return self

    def solve(self, right_hand_side):
        rhs = self._rhs(right_hand_side)
        if self._factor is None:
            raise ValueError('PARDISO numeric factorization has not run')
        with self._measure('back_substitution'):
            result = np.asarray(self._adapter.solve(self.matrix, rhs))
            self.counters['solves'] += 1
        return result

    def cleanup(self):
        if hasattr(self, '_adapter'):
            self._adapter.free_memory(everything=True)
        super().cleanup()


class KrylovBackend(LinearBackend):
    capabilities = BackendCapabilities(numeric_factorization_reuse=False,
        analysis_note='Krylov prepares its preconditioner for each tangent; true residual is checked after every RHS.')

    def __init__(self, method='gmres', log=None, tolerance=1e-11, max_iterations=None,
                 use_pyamg=False, importer=importlib.import_module):
        super().__init__(log)
        if method not in ('cg', 'minres', 'gmres'):
            raise ValueError('Unsupported solid Krylov method')
        if not np.isfinite(tolerance) or tolerance <= 0 or tolerance > 1e-9:
            raise ValueError('Krylov tolerance must be positive and no looser than 1e-9')
        self.name = method
        self.tolerance = float(tolerance)
        self.max_iterations = (20 if method == 'gmres' else 500) if max_iterations is None else max_iterations
        if isinstance(self.max_iterations, bool) or not isinstance(self.max_iterations, int) or self.max_iterations < 1:
            raise ValueError('Krylov iteration limit must be a positive integer')
        self.restart = 30
        self.use_pyamg = bool(use_pyamg)
        self.importer = importer
        self._preconditioner = None
        self._direct = None
        self.counters['iterative_solves'] = 0
        self.counters['successful_iterative_solves'] = 0
        self.counters['iterative_iterations'] = 0
        self.true_relative_residuals = []
        self.capabilities = BackendCapabilities(requires_spd=method == 'cg', requires_symmetric=method in ('cg', 'minres'),
            numeric_factorization_reuse=False, analysis_note=type(self).capabilities.analysis_note)

    def cleanup(self):
        super().cleanup()
        self._preconditioner = None
        if getattr(self, '_direct', None) is not None:
            self._direct.cleanup()
        self._direct = None

    def _prepare_direct(self, reason):
        self.log(f'{self.name} fallback to SciPy SuperLU: {reason}')
        self.counters['direct_fallbacks'] += 1
        self._direct = SuperLUBackend(self.log)
        self._direct.numeric_factorization(self.matrix, self._key[-1])

    def numeric_factorization(self, matrix, boundary_key=None):
        matrix = self.pattern_analysis(matrix, boundary_key)
        self._preconditioner = None
        self._direct = None
        with self._measure('factorization'):
            if self.name in ('cg', 'minres'):
                if self.name == 'cg' and not _verified_spd(matrix, self.importer):
                    self._prepare_direct('tangent was not verified SPD by Cholesky')
                    return self
                if self.name == 'minres' and not _symmetric(matrix):
                    self._prepare_direct('MINRES tangent was not verified symmetric')
                    return self
                # Absolute diagonal Jacobi is strictly positive and symmetric,
                # including on a symmetric indefinite tangent. ILU is never
                # used with MINRES because it is not an SPD preconditioner.
                diagonal = np.abs(matrix.diagonal())
                diagonal = np.maximum(diagonal,max(float(np.max(diagonal)),1.)*1e-12)
                self._preconditioner = LinearOperator(matrix.shape,
                    matvec=lambda vector: vector/diagonal, dtype=float)
            elif self.use_pyamg:
                try:
                    amg = self.importer('pyamg').smoothed_aggregation_solver(matrix)
                    self._preconditioner = amg.aspreconditioner()
                except Exception as failure:
                    self.log(f'pyamg unavailable or failed; using ILU: {failure}')
            if self.name == 'gmres' and self._preconditioner is None:
                try:
                    ilu = spilu(matrix)
                    self._preconditioner = LinearOperator(matrix.shape, matvec=ilu.solve, dtype=float)
                except Exception as failure:
                    self._prepare_direct(f'ILU failed: {failure}')
            self.counters['factorizations'] += 1
        return self

    def _single_solve(self, rhs):
        if not np.any(rhs):
            return np.zeros_like(rhs)
        if self._direct is not None:
            return self._direct.solve(rhs)
        function = {'cg': cg, 'minres': minres, 'gmres': gmres}[self.name]
        kwargs = dict(rtol=self.tolerance, maxiter=self.max_iterations, M=self._preconditioner)
        def iteration_callback(value):
            self.counters['iterative_iterations'] += 1
        kwargs['callback'] = iteration_callback
        if self.name == 'gmres':
            kwargs.update(restart=self.restart, callback_type='pr_norm')
        if self.name != 'minres':
            kwargs['atol'] = 0.
        try:
            self.counters['iterative_solves'] += 1
            answer, info = function(self.matrix, rhs, **kwargs)
            residual = np.linalg.norm(self.matrix @ answer-rhs)/np.linalg.norm(rhs)
            self.true_relative_residuals.append(float(residual))
            if info != 0 or not np.all(np.isfinite(answer)) or not np.isfinite(residual) or residual > self.tolerance:
                raise ValueError(f'iteration info {info}, true relative residual {residual:.6g}')
            self.counters['successful_iterative_solves'] += 1
            return answer
        except Exception as failure:
            self._prepare_direct(str(failure))
            return self._direct.solve(rhs)

    def solve(self, right_hand_side):
        rhs = self._rhs(right_hand_side)
        with self._measure('back_substitution'):
            answer = self._single_solve(rhs) if rhs.ndim == 1 else np.column_stack(
                [self._single_solve(rhs[:, column]) for column in range(rhs.shape[1])])
            self.counters['solves'] += 1
        return answer

    def metadata(self):
        result = super().metadata()
        successful = self.counters['successful_iterative_solves']
        result['effective_backend'] = ('scipy' if not successful else 'mixed') if self.counters['direct_fallbacks'] else self.name
        result['iterative_tolerance'] = self.tolerance
        result['iteration_limit'] = self.max_iterations
        if self.name == 'gmres':
            result['restart'] = self.restart
            result['iteration_limit_note'] = f'At most {self.max_iterations} restart cycles of {self.restart} inner iterations.'
        result['true_relative_residuals'] = list(self.true_relative_residuals)
        if self._direct is not None:
            result['last_direct_fallback'] = self._direct.metadata()
        return result


class BackendValidationRegistry:
    """Session-only real-beam gates keyed by source and mesh identity."""
    def __init__(self, importer=importlib.import_module):
        self._records = {}
        self.importer = importer

    def _environment(self, backend):
        modules = {'pardiso': 'pypardiso', 'cholmod': 'sksparse.cholmod'}
        adapter_version = None
        if backend in modules:
            adapter = self.importer(modules[backend])
            adapter_version = getattr(adapter, '__version__', None)
            if adapter_version is None and backend == 'cholmod':
                adapter_version = getattr(self.importer('sksparse'), '__version__', 'unreported')
        data = (sys.version, np.__version__, scipy.__version__, backend, adapter_version)
        return hashlib.sha256(repr(data).encode('utf-8')).hexdigest()

    def record(self, backend, actual, expected, *, source_sha256, mesh_sha256,
               real_beam=False, complete=False, effective_backend=None):
        if not real_beam or not complete or not source_sha256 or not mesh_sha256:
            raise ValueError('Backend validation requires a complete real-beam run and source/mesh hashes')
        if effective_backend != backend:
            raise ValueError('Backend validation requires a complete run using the requested backend; fallback-only or mixed runs do not validate it')
        actual, expected = np.asarray(actual, dtype=float), np.asarray(expected, dtype=float)
        if actual.shape != expected.shape or not actual.size or not np.all(np.isfinite(actual)) or not np.all(np.isfinite(expected)):
            raise ValueError('Backend validation solution vectors must be finite and identical in shape')
        error = float(np.linalg.norm(actual-expected))
        scale = float(np.linalg.norm(expected))
        relative = error/scale if scale else (0. if error == 0 else float('inf'))
        if relative > 1e-9:
            raise ValueError(f'Backend real-beam agreement failed: {relative:.6g} exceeds 1e-9')
        self._records[(backend, source_sha256, mesh_sha256, self._environment(backend))] = relative
        return relative

    def validated(self, backend, source_sha256, mesh_sha256):
        try:
            return (backend, source_sha256, mesh_sha256, self._environment(backend)) in self._records
        except ImportError:
            return False


def select_backend(requested='scipy', *, log=None, registry=None,
                   source_sha256=None, mesh_sha256=None, validation_mode=False,
                   cached_ordering=False, tolerance=1e-11, use_pyamg=False,
                   importer=importlib.import_module):
    receiver = log or (lambda message: None)
    events = []
    def log(message):
        events.append(str(message))
        receiver(message)
    if requested not in ('scipy', 'auto', 'pardiso', 'cholmod', 'cg', 'minres', 'gmres'):
        raise ValueError('Unsupported solid backend')
    def permitted(name):
        return name == 'scipy' or validation_mode or (registry is not None and
            registry.validated(name, source_sha256, mesh_sha256))
    candidates = ('pardiso', 'cholmod', 'scipy') if requested == 'auto' else (requested, 'scipy')
    for candidate in candidates:
        if not permitted(candidate):
            log(f'{candidate} fallback: no passing complete real-beam agreement for this source/mesh')
            continue
        try:
            if candidate == 'pardiso':
                backend = PardisoBackend(log, importer)
            elif candidate == 'cholmod':
                backend = CholmodBackend(log, importer)
            elif candidate in ('cg', 'minres', 'gmres'):
                backend = KrylovBackend(candidate, log, tolerance, use_pyamg=use_pyamg, importer=importer)
            else:
                backend = SuperLUBackend(log, cached_ordering)
            log(f'Solid linear backend selected: {backend.name}; {backend.capabilities.analysis_note}')
            backend.selection_events = events
            return backend
        except Exception as failure:
            log(f'{candidate} fallback: adapter unavailable or initialization failed: {failure}')
    raise RuntimeError('No solid linear backend is available')


class FallbackBackend(LinearBackend):
    """Numeric optional-backend failures use direct SciPy on the same tangent."""
    def __init__(self, selected, log=None):
        super().__init__(log or selected.log)
        self.selected = selected
        self.name = selected.name
        self.capabilities = selected.capabilities
        self._fallback = None
        self.counters['successful_selected_solves'] = 0

    def numeric_factorization(self, matrix, boundary_key=None):
        self.matrix = _matrix(matrix)
        self._key = _structure_key(self.matrix, boundary_key)
        self._fallback = None
        try:
            self.selected.numeric_factorization(self.matrix, boundary_key)
        except Exception as failure:
            self._fallback_direct(failure)
        return self

    def _fallback_direct(self, failure):
        self.log(f'{self.selected.name} fallback to SciPy SuperLU: {failure}')
        self.counters['direct_fallbacks'] += 1
        self._fallback = SuperLUBackend(self.log)
        self._fallback.numeric_factorization(self.matrix, self._key[-1])

    def solve(self, right_hand_side):
        rhs = self._rhs(right_hand_side)
        try:
            answer = (self._fallback or self.selected).solve(rhs)
            if not np.all(np.isfinite(answer)):
                raise ValueError('Nonfinite linear correction')
            if self.selected.name != 'scipy' and self._fallback is None:
                columns = [rhs] if rhs.ndim == 1 else list(rhs.T)
                solutions = [answer] if answer.ndim == 1 else list(answer.T)
                for column, solution in zip(columns, solutions):
                    norm = np.linalg.norm(column)
                    residual = np.linalg.norm(self.matrix @ solution-column)
                    if residual > 1e-11*max(norm, np.finfo(float).tiny):
                        raise ValueError(f'True linear residual {residual/max(norm, np.finfo(float).tiny):.6g} exceeds 1e-11')
            if self._fallback is None:
                self.counters['successful_selected_solves'] += 1
            return answer
        except Exception as failure:
            if self._fallback is not None:
                raise
            self._fallback_direct(failure)
            return self._fallback.solve(rhs)

    def cleanup(self):
        errors = []
        if hasattr(self, 'selected'):
            try:
                self.selected.cleanup()
            except Exception as failure:
                errors.append(str(failure))
        if getattr(self, '_fallback', None) is not None:
            try:
                self._fallback.cleanup()
            except Exception as failure:
                errors.append(str(failure))
        self._fallback = None
        super().cleanup()
        if errors:
            raise RuntimeError('Solid backend cleanup failed: '+'; '.join(errors))

    def metadata(self):
        result = self.selected.metadata()
        result['numeric_fallback_count'] = self.counters['direct_fallbacks']
        if self.counters['direct_fallbacks']:
            result['effective_backend'] = 'mixed' if self.counters['successful_selected_solves'] else 'scipy'
        else:
            result.setdefault('effective_backend', self.selected.name)
        if self._fallback is not None:
            result['fallback'] = self._fallback.metadata()
        return result


_THREAD_LIMIT_LOCK = threading.RLock()


@dataclass
class OpenBLASProvider:
    library: str
    symbols: str
    dll: object
    get_threads: object
    set_threads: object


class OpenBLASRestorationError(RuntimeError):
    pass


def native_openblas_providers():
    """Find already loaded NumPy/SciPy OpenBLAS DLLs without loading extra pools."""
    if os.name != 'nt':
        return []
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel.GetModuleHandleW.restype = ctypes.c_void_p
    kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
    kernel.GetModuleFileNameW.restype = ctypes.c_uint
    candidates = []
    for package in (np, scipy):
        directory = Path(package.__file__).resolve().parent.parent/(package.__name__+'.libs')
        candidates.extend(directory.glob('*openblas*.dll'))
    if not candidates:
        # Frozen apps place their libraries beside the runtime. Only loaded
        # handles are considered, including when a package's virtual __file__
        # has no corresponding numpy.libs/scipy.libs directory.
        directory = Path(getattr(sys, '_MEIPASS', Path(sys.executable).parent))
        candidates.extend(directory.glob('*openblas*.dll'))
    providers, seen = [], set()
    for path in candidates:
        handle = kernel.GetModuleHandleW(str(path)) or kernel.GetModuleHandleW(path.name)
        if not handle or handle in seen:
            continue
        dll = ctypes.CDLL(str(path), handle=handle)
        for suffix in ('64_', '', '_'):
            for prefix in ('openblas_', 'scipy_openblas_'):
                try:
                    getter = getattr(dll, prefix+'get_num_threads'+suffix)
                    setter = getattr(dll, prefix+'set_num_threads'+suffix)
                except AttributeError:
                    continue
                getter.argtypes, getter.restype = [], ctypes.c_int
                setter.argtypes, setter.restype = [ctypes.c_int], None
                buffer = ctypes.create_unicode_buffer(32768)
                actual = kernel.GetModuleFileNameW(handle, buffer, len(buffer))
                providers.append(OpenBLASProvider(buffer.value if actual else str(path),
                    prefix+'*'+suffix, dll, getter, setter))
                seen.add(handle)
                break
            else:
                continue
            break
    return providers


def observed_thread_pools(native_finder=native_openblas_providers):
    """Observe loaded pools without importing a controller or changing limits."""
    errors=[]
    module=sys.modules.get('threadpoolctl')
    if module is not None and callable(getattr(module,'threadpool_info',None)):
        try:
            return {'pools':[dict(pool) for pool in module.threadpool_info()],
                    'observation_source':'loaded_threadpoolctl',
                    'observation_scope':'Already loaded BLAS/OpenMP pools reported by threadpoolctl.',
                    'observation_errors':errors}
        except Exception as failure:
            errors.append(f'Loaded threadpoolctl observation failed: {failure}')
    pools=[]
    try:
        providers=list(native_finder())
    except Exception as failure:
        providers=[]
        errors.append(f'Loaded native OpenBLAS discovery failed: {failure}')
    for provider in providers:
        try:
            threads=int(provider.get_threads())
            if threads<1:
                raise ValueError(f'Invalid observed thread count: {threads}')
            pools.append({'library':provider.library,'symbols':provider.symbols,'num_threads':threads})
        except Exception as failure:
            errors.append(f'{provider.library}: {failure}')
    return {'pools':pools,'observation_source':'loaded_native_openblas',
            'observation_scope':'Only supported loaded OpenBLAS providers observed; other pool types unobserved.',
            'observation_errors':errors}


class NativeOpenBLASLimits:
    """Scoped fallback controlling only already loaded OpenBLAS providers."""
    def __init__(self, limit, finder=native_openblas_providers):
        self.limit = int(limit)
        if self.limit < 1:
            raise ValueError('Native OpenBLAS thread limit must be positive')
        self.finder = finder
        self.providers = []
        self._restore_values = []

    def _restore(self):
        failures = []
        for provider, previous in reversed(self._restore_values):
            try:
                provider.set_threads(previous)
                current = int(provider.get_threads())
                if current != previous:
                    raise RuntimeError(f'expected {previous}, measured {current}')
            except Exception as failure:
                failures.append(f'{provider.library}: {failure}')
        self._restore_values = []
        if failures:
            raise OpenBLASRestorationError('OpenBLAS exact thread restoration failed: '+'; '.join(failures))

    def __enter__(self):
        self.providers = list(self.finder())
        if not self.providers:
            raise RuntimeError('No supported already loaded OpenBLAS provider was found')
        try:
            for provider in self.providers:
                previous = int(provider.get_threads())
                if previous < 1:
                    raise RuntimeError(f'Invalid previous OpenBLAS thread count: {previous}')
                # Record first: a setter which raises after a partial mutation
                # still needs restoration, as do all earlier provider changes.
                self._restore_values.append((provider, previous))
                provider.set_threads(self.limit)
                if int(provider.get_threads()) < 1:
                    raise RuntimeError('OpenBLAS returned an invalid effective thread count')
        except Exception as failure:
            try:
                self._restore()
            except Exception as restoration:
                raise restoration from failure
            raise
        return self

    def __exit__(self, exception_type, exception, traceback):
        try:
            self._restore()
        except Exception as restoration:
            raise restoration from exception
        return False

    def metadata(self):
        previous = {id(provider): value for provider, value in self._restore_values}
        return [{'library': provider.library, 'symbols': provider.symbols,
                 'previous_threads': previous.get(id(provider)),
                 'num_threads': int(provider.get_threads())} for provider in self.providers]


@contextmanager
def solid_thread_limits(choice='auto', log=None, importer=importlib.import_module,
                        native_finder=native_openblas_providers):
    """Legacy Auto is a no-op; explicit threadpool limits restore on all exits."""
    log = log or (lambda message: None)
    if choice == 'auto':
        observation=observed_thread_pools(native_finder)
        log(f'Solid CPU threads: Auto; existing thread limits unchanged; '
            f'effective pools {observation["pools"]}; {observation["observation_scope"]}')
        if observation['observation_errors']:
            log(f'Solid Auto thread observation limitations: {observation["observation_errors"]}')
        yield {'requested': 'auto', 'limit': None, 'applied': False, **observation}
        return
    if not ((type(choice) is int and choice in (1, 2, 4)) or choice == 'all'):
        raise ValueError('Solid CPU threads must be Auto, 1, 2, 4, or all')
    limit = max(os.cpu_count() or 1, 1) if choice == 'all' else int(choice)
    try:
        module = importer('threadpoolctl')
    except ImportError as failure:
        log(f'threadpoolctl unavailable; trying scoped native OpenBLAS control: {failure}')
        with _THREAD_LIMIT_LOCK:
            native = NativeOpenBLASLimits(limit, native_finder)
            try:
                native.__enter__()
            except OpenBLASRestorationError:
                # A failed restoration cannot truthfully be described as an
                # unavailable optimization which leaves the old limits intact.
                raise
            except Exception as unavailable:
                log(f'Solid thread limit unavailable; existing limits unchanged: {unavailable}')
                yield {'requested': choice, 'limit': None, 'applied': False, 'controller': None}
            else:
                pools = native.metadata()
                log(f'Solid CPU threads: requested {choice}; native OpenBLAS scoped limit {limit}; '
                    f'effective pools {pools}; other thread pools unchanged')
                try:
                    yield {'requested': choice, 'limit': limit, 'applied': True,
                           'controller': 'native_openblas', 'pools': pools,
                           'scope_note': 'Only supported loaded OpenBLAS providers controlled; other pools unchanged.'}
                finally:
                    native.__exit__(*sys.exc_info())
        return
    with _THREAD_LIMIT_LOCK, module.threadpool_limits(limits=limit):
        pools = module.threadpool_info()
        log(f'Solid CPU threads: requested {choice}; scoped limit {limit}; pools {pools}')
        yield {'requested': choice, 'limit': limit, 'applied': True,
               'controller': 'threadpoolctl', 'pools': pools}
