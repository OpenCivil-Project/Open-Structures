"""Sparse reciprocal eigenproblem for elastic load-factor buckling.

K and G stay sparse.  One symmetric sparse LU supplies the reusable K inverse
for ARPACK; returned mode vectors are the only necessarily dense arrays.
"""
from __future__ import annotations

import math
from numbers import Integral
import time

import numpy as np
from scipy.sparse import diags, issparse
from scipy.sparse.linalg import ArpackError, ArpackNoConvergence, LinearOperator, eigsh, splu

from core.solver.linear_static.error_definitions import SolverException


class BucklingEigenpairs(list):
    """List-compatible result with additive numerical diagnostics."""

    def __init__(self, pairs=(), *, diagnostics=None):
        super().__init__(pairs)
        self.diagnostics = diagnostics or {}


def _fail(message, code="E303"):
    raise SolverException(code, "OpenSees sparse buckling: " + message)


def _request(value):
    try:
        if isinstance(value, bool):
            raise ValueError
        if isinstance(value, Integral):
            count = int(value)
        else:
            count = int(value)
            if float(value) != count:
                raise ValueError
        if count < 1:
            raise ValueError
        return count
    except (TypeError, ValueError, OverflowError):
        _fail("requested mode count must be a positive integer.", "E104")


def _matrix(value, name):
    if not issparse(value) or len(value.shape) != 2 or value.shape[0] != value.shape[1]:
        _fail(f"{name} must be a square sparse matrix.")
    if np.iscomplexobj(value.data):
        _fail(f"{name} must be real.")
    value = value.astype(np.float64, copy=True).tocsc()
    value.sum_duplicates()
    value.eliminate_zeros()
    value.sort_indices()
    if not np.all(np.isfinite(value.data)):
        _fail(f"{name} contains nonfinite entries.")
    magnitude = float(np.max(np.asarray(abs(value).sum(axis=1)).reshape(-1), initial=0.0))
    if not math.isfinite(magnitude):
        _fail(f"{name} row magnitudes exceed floating-point range.")
    difference = value - value.T
    mismatch = float(np.max(np.asarray(abs(difference).sum(axis=1)).reshape(-1), initial=0.0))
    if mismatch > 1e-10 * max(magnitude, np.finfo(float).tiny):
        _fail(f"{name} is not symmetric.")
    return ((value + value.T) * 0.5).tocsc()


def _bytes(matrix):
    return int(matrix.data.nbytes + matrix.indices.nbytes + matrix.indptr.nbytes)


def _norm(vector):
    # Scaling avoids overflow/underflow when real reference factors are extreme.
    peak = float(np.max(np.abs(vector), initial=0.0))
    return peak * float(np.linalg.norm(vector / peak)) if peak else 0.0


def _validated_pair(vector, mu, elastic, stress, original_elastic, original_stress, scale, limit):
    if not math.isfinite(mu) or mu <= 0.0:
        return None
    factor = 1.0 / mu
    if not math.isfinite(factor) or factor <= 0.0:
        return None
    vector = np.asarray(vector, dtype=float)
    a = elastic @ vector
    b = factor * (stress @ vector)
    scaled_residual = _norm(a - b) / max(_norm(a) + _norm(b), np.finfo(float).tiny)
    original_vector = scale * vector
    a_original = original_elastic @ original_vector
    b_original = factor * (original_stress @ original_vector)
    original_residual = _norm(a_original - b_original) / max(
        _norm(a_original) + _norm(b_original), np.finfo(float).tiny)
    residual = max(scaled_residual, original_residual)
    if not np.all(np.isfinite(original_vector)) or not math.isfinite(residual) or residual > limit:
        return None
    return float(factor), original_vector, float(residual)


def _complement(basis, elastic):
    """Final K-orthogonal vector without constructing a dense global matrix."""
    n = elastic.shape[0]
    seed = np.random.default_rng(1984).standard_normal(n)
    # Random first seed normally succeeds; coordinate seeds cover degenerate cases.
    for trial in range(n + 1):
        if trial:
            seed = np.zeros(n)
            seed[trial - 1] = 1.0
        vector = seed.copy()
        for _ in range(2):
            vector -= basis @ (basis.T @ (elastic @ vector))
        metric = float(vector @ (elastic @ vector))
        seed_metric = float(seed @ (elastic @ seed))
        if metric > (64 * np.finfo(float).eps)**2 * max(seed_metric, np.finfo(float).tiny):
            return vector / math.sqrt(metric)
    _fail("could not reconstruct the last independent mode.")


def _refine(vector, mu, factor, elastic, stress, earlier, validate):
    """Refine a Ritz vector, retaining its mode instead of dropping its rank.

    K inverse iteration reuses the existing factor. Deflation prevents a later
    mode drifting into a stronger earlier mode. A shifted sparse inverse is
    needed only when the cheap iteration cannot meet the same residual gate.
    """
    def normalized(value):
        value = np.asarray(value, dtype=float)
        if earlier:
            basis = np.column_stack(earlier)
            for _ in range(2):
                value -= basis @ (basis.T @ (elastic @ value))
        metric = float(value @ (elastic @ value))
        if not math.isfinite(metric) or metric <= 0.0:
            return None
        return value / math.sqrt(metric)

    current = normalized(vector.copy())
    if current is None:
        return None, vector, 0
    for _ in range(5):
        candidate = normalized(factor.solve(stress @ current))
        if candidate is None:
            break
        current = candidate
        value = float(current @ (stress @ current)) / float(current @ (elastic @ current))
        pair = validate(current, value)
        if pair is not None:
            return pair, current, 0
    try:
        shifted = splu((stress - mu * (1.0 + 1e-6) * elastic).tocsc(),
                       permc_spec="MMD_AT_PLUS_A")
    except RuntimeError:
        return None, vector, 0
    current = normalized(vector.copy())
    if current is None:
        return None, vector, 1
    for _ in range(8):
        candidate = normalized(shifted.solve(elastic @ current))
        if candidate is None:
            break
        current = candidate
        value = float(current @ (stress @ current)) / float(current @ (elastic @ current))
        pair = validate(current, value)
        if pair is not None:
            return pair, current, 1
    return None, vector, 1


def eigenpairs(k0, geometric, requested, tolerance, progress_callback=None):
    """Return positive load factors/vectors/residuals for G x = mu K x.

    Indefinite and singular G are supported.  No equation-count limit or dense
    stiffness conversion is used.  ARPACK partial convergence is reported, and
    conditional sparse inverse refinement enforces the original residual gate.
    Only a validated leading sequence is returned; an unvalidated first mode
    fails explicitly instead of promoting a higher mode to the critical rank.
    """
    started = time.perf_counter()
    callback = progress_callback or (lambda message, percentage: None)
    requested = _request(requested)
    try:
        tolerance = float(tolerance)
        if not math.isfinite(tolerance) or not 0.0 < tolerance < 1.0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        _fail("eigenvalue tolerance must be finite and between zero and one.", "E104")
    original_elastic = _matrix(k0, "elastic stiffness")
    original_stress = _matrix(geometric, "geometric stiffness")
    if original_elastic.shape != original_stress.shape or original_elastic.shape[0] == 0:
        _fail("the two stiffness matrices must have the same nonempty shape.")
    n = original_elastic.shape[0]
    diagonal = original_elastic.diagonal()
    if np.any(diagonal <= 0.0):
        _fail("elastic stiffness has a mechanism or nonpositive diagonal.", "E301")
    scale = 1.0 / np.sqrt(diagonal)
    scaling = diags(scale, format="csc")
    elastic = (scaling @ original_elastic @ scaling).tocsc()
    stress = (scaling @ original_stress @ scaling).tocsc()
    if not np.all(np.isfinite(elastic.data)) or not np.all(np.isfinite(stress.data)):
        _fail("diagonal equilibration exceeds floating-point range.")
    diagnostics = {
        "method": "sparse reciprocal ARPACK",
        "equations": n, "requested_modes": requested, "available_modes": n,
        "elastic_nnz": int(elastic.nnz), "geometric_nnz": int(stress.nnz),
        "input_sparse_bytes": _bytes(original_elastic) + _bytes(original_stress),
        "factorization_seconds": 0.0, "eigen_seconds": 0.0,
        "refined_modes": 0, "refinement_factorizations": 0, "refinement_seconds": 0.0,
        "partial_convergence": False, "warnings": [],
    }
    limit = max(tolerance, 64 * np.finfo(float).eps)
    if elastic.nnz == n and np.array_equal(elastic.indices, np.arange(n)) and (
            stress.nnz == 0 or (stress - diags(stress.diagonal(), format="csc")).nnz == 0):
        # Exact diagonal pencils also preserve genuine weak compression amid large tension.
        diagnostics["method"] = "sparse diagonal pencil"
        values = original_stress.diagonal() / diagonal
        pairs = []
        for index in np.argsort(values)[::-1]:
            mu = float(values[index])
            if mu <= 0.0 or not math.isfinite(mu):
                continue
            vector = np.zeros(n)
            vector[index] = 1.0
            pair = _validated_pair(vector, mu, elastic, stress, original_elastic, original_stress, scale, limit)
            if pair is not None:
                pairs.append(pair)
            if len(pairs) >= min(requested, n):
                break
        if not pairs:
            _fail("reference loads produce no finite positive buckling factors.", "E304")
        diagnostics["returned_modes"] = len(pairs)
        diagnostics["total_seconds"] = time.perf_counter() - started
        return BucklingEigenpairs(pairs, diagnostics=diagnostics)

    callback(f"Factoring sparse elastic stiffness ({n} equations)...", 58)
    factor_started = time.perf_counter()
    try:
        factor = splu(elastic, permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0.0,
                      options={"SymmetricMode": True, "Equil": False})
    except RuntimeError as error:
        _fail(f"elastic stiffness is singular; check supports and releases ({error}).", "E301")
    pivots = factor.U.diagonal()
    if (not np.array_equal(factor.perm_r, factor.perm_c) or
            not np.all(np.isfinite(pivots)) or np.any(pivots <= 0.0)):
        _fail("elastic stiffness is not positive definite; check supports, releases and springs.", "E301")
    diagnostics["factorization_seconds"] = time.perf_counter() - factor_started
    diagnostics["factor_l_nnz"] = int(factor.L.nnz)
    diagnostics["factor_u_nnz"] = int(factor.U.nnz)
    if stress.nnz == 0:
        _fail("reference loads produce no geometric stiffness / compression.", "E304")
    inverse = LinearOperator(elastic.shape, matvec=factor.solve,
                             rmatvec=lambda vector: factor.solve(vector, trans="T"),
                             matmat=factor.solve, dtype=np.float64)
    count = min(requested, n - 1)
    callback(f"Solving {min(requested, n)} sparse buckling modes...", 65)
    eigen_started = time.perf_counter()
    try:
        values, vectors = eigsh(stress, M=elastic, Minv=inverse, k=count, which="LA",
                               tol=max(tolerance * 0.1, np.finfo(float).eps),
                               maxiter=max(1000, 10 * n), ncv=min(n, max(20, 2 * count + 1)),
                               v0=np.random.default_rng(1984).standard_normal(n))
    except ArpackNoConvergence as error:
        values = np.asarray(error.eigenvalues if error.eigenvalues is not None else [], dtype=float)
        vectors = error.eigenvectors
        if vectors is None:
            vectors = np.empty((n, 0))
        diagnostics["partial_convergence"] = True
        warning = f"ARPACK converged {len(values)} of {count} attempted modes; only validated partial modes are retained."
        diagnostics["warnings"].append(warning)
        callback(warning, 72)
    except ArpackError as error:
        _fail(f"sparse eigenvalue iteration failed ({error}).")
    diagnostics["eigen_seconds"] = time.perf_counter() - eigen_started
    if requested >= n and vectors.shape[1] == n - 1:
        missing = _complement(vectors, elastic)
        mu = float(missing @ (stress @ missing)) / float(missing @ (elastic @ missing))
        values = np.append(values, mu)
        vectors = np.column_stack((vectors, missing))
    pairs, earlier, rejected = [], [], 0
    for index in np.argsort(values)[::-1]:
        mu = float(values[index])
        if not math.isfinite(mu) or mu <= 0.0:
            continue
        vector = vectors[:, index]
        pair = _validated_pair(vector, mu, elastic, stress,
                               original_elastic, original_stress, scale, limit)
        if pair is None:
            callback(f"Refining sparse buckling mode {len(pairs) + 1}...", 70)
            refinement_started = time.perf_counter()
            pair, vector, extra_factors = _refine(
                vector, mu, factor, elastic, stress, earlier,
                lambda candidate, value: _validated_pair(candidate, value, elastic, stress,
                    original_elastic, original_stress, scale, limit))
            diagnostics["refinement_seconds"] += time.perf_counter() - refinement_started
            diagnostics["refinement_factorizations"] += extra_factors
            if pair is None:
                rejected += 1
                if not pairs:
                    _fail("the leading positive mode failed residual validation after sparse refinement.")
                # Return only the validated leading prefix: never renumber a
                # lower critical factor across an unvalidated positive mode.
                break
            diagnostics["refined_modes"] += 1
        pairs.append(pair)
        metric = float(vector @ (elastic @ vector))
        earlier.append(vector / math.sqrt(metric))
    pairs.sort(key=lambda pair: pair[0])
    if rejected:
        warning = "Stopped at an unvalidated trailing positive mode; retained only the validated leading modes."
        diagnostics["warnings"].append(warning)
        callback(warning, 73)
    if not pairs:
        if rejected:
            _fail("no positive eigenpairs passed the requested residual tolerance.")
        _fail("reference loads produce no finite positive buckling factors.", "E304")
    diagnostics["returned_modes"] = len(pairs)
    diagnostics["total_seconds"] = time.perf_counter() - started
    callback(f"Validated {len(pairs)} sparse buckling modes.", 75)
    return BucklingEigenpairs(pairs, diagnostics=diagnostics)
