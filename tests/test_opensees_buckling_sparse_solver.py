"""Sparse buckling pencils with independently known spectra and failure states."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np
from scipy.sparse import csc_matrix, csr_matrix, diags, eye
from scipy.sparse.linalg import ArpackNoConvergence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.opensees_port import os_buckling_sparse_solver as solver
from core.solver.linear_static.error_definitions import SolverException


def known_pencil(values):
    """K=B B.T, G=B diag(values) B.T have reciprocal eigenvalues values."""
    values = np.asarray(values, dtype=float)
    n = len(values)
    basis = diags([np.ones(n), np.full(max(0, n - 1), 0.1)], [0, -1], shape=(n, n), format="csc")
    return (basis @ basis.T).tocsc(), (basis @ diags(values) @ basis.T).tocsc()


class SparseBucklingEigenproblemTests(unittest.TestCase):
    def solve(self, k, g, requested, tolerance=1e-9):
        before_k, before_g = k.copy(), g.copy()
        with patch.object(csc_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")), \
                patch.object(csr_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")):
            pairs = solver.eigenpairs(k, g, requested, tolerance)
        self.assertEqual((k != before_k).nnz, 0)
        self.assertEqual((g != before_g).nnz, 0)
        self.assertEqual([pair[0] for pair in pairs], sorted(pair[0] for pair in pairs))
        for factor, vector, residual in pairs:
            self.assertGreater(factor, 0.0)
            self.assertTrue(np.isfinite(factor))
            self.assertEqual(vector.shape, (k.shape[0],))
            a, b = k @ vector, factor * (g @ vector)
            actual = np.linalg.norm(a - b) / max(np.linalg.norm(a) + np.linalg.norm(b), np.finfo(float).tiny)
            self.assertLess(actual, max(tolerance, 1e-12))
            self.assertLess(residual, max(tolerance, 1e-12))
        return pairs

    def test_scalar_and_diagonal_pencils(self):
        pairs = self.solve(csc_matrix([[6.0]]), csc_matrix([[3.0]]), 1000000)
        self.assertAlmostEqual(pairs[0][0], 2.0)
        pairs = self.solve(diags([4., 9., 16., 25.]), diags([2., 0., -8., 25.]), 1000000)
        np.testing.assert_allclose([p[0] for p in pairs], [1., 2.])

    def test_diagonal_weak_compression_is_not_lost_amid_large_tension(self):
        pairs = self.solve(eye(4, format="csc"), diags([1e-8, -1e12, -1e12, -1e12]), 4)
        self.assertEqual(len(pairs), 1)
        self.assertAlmostEqual(pairs[0][0], 1e8)

    def test_sparse_congruence_pencil_has_the_independent_known_spectrum(self):
        k, g = known_pencil([-3., 0., 1., 2., 7., -1.])
        pairs = self.solve(k, g, 3)
        np.testing.assert_allclose([p[0] for p in pairs], [1 / 7, 1 / 2, 1.], rtol=1e-8)

    def test_requested_count_at_or_above_dimension_recovers_all_independent_modes(self):
        for request in (2, 1000000):
            with self.subTest(request=request):
                k, g = known_pencil([1., 3.])
                pairs = self.solve(k, g, request)
                np.testing.assert_allclose([p[0] for p in pairs], [1 / 3, 1.], rtol=1e-8)
        k, g = known_pencil([1., 2., 3., 4., 5.])
        pairs = self.solve(k, g, 1000000)
        self.assertEqual(len(pairs), 5)
        np.testing.assert_allclose([p[0] for p in pairs], [1 / 5, 1 / 4, 1 / 3, 1 / 2, 1.], rtol=1e-8)

    def test_repeated_spectrum_full_request_returns_independent_vectors(self):
        k, _ = known_pencil([1.] * 5)
        pairs = self.solve(k, k * 0.75, 1000000)
        self.assertEqual(len(pairs), 5)
        vectors = np.column_stack([pair[1] for pair in pairs])
        np.testing.assert_allclose(vectors.T @ (k @ vectors), np.eye(5), atol=1e-8)
        np.testing.assert_allclose([p[0] for p in pairs], [4 / 3] * 5, rtol=1e-8)

    def test_large_sparse_pencil_uses_one_reusable_factorization(self):
        n = 25000
        values = np.full(n, -1.0)
        values[np.linspace(0, n - 1, 6, dtype=int)] = np.arange(1., 7.)
        k, g = known_pencil(values)
        with patch.object(solver, "splu", wraps=solver.splu) as factor:
            pairs = self.solve(k, g, 6)
        self.assertEqual(factor.call_count, 1)
        np.testing.assert_allclose([p[0] for p in pairs], 1 / np.arange(6., 0., -1.), rtol=1e-8)
        self.assertEqual(pairs.diagnostics["equations"], n)
        self.assertLess(pairs.diagnostics["factor_l_nnz"], 4 * n)
        self.assertLess(pairs.diagnostics["factor_u_nnz"], 4 * n)

    def test_indefinite_elastic_matrix_with_positive_diagonal_is_rejected(self):
        # Positive LU pivots alone can miss this matrix after row-only permutations.
        k = csc_matrix([[1., 1., 0.], [1., 1., 1.], [0., 1., 1.]])
        with self.assertRaises(SolverException) as caught:
            solver.eigenpairs(k, eye(3), 1, 1e-9)
        self.assertEqual(caught.exception.error_code, "E301")

    def test_mechanism_zero_stress_and_tensile_pencils_are_rejected(self):
        cases = [(csc_matrix([[1., -1.], [-1., 1.]]), eye(2)),
                 (eye(3), csc_matrix((3, 3))), (eye(3), -eye(3))]
        for k, g in cases:
            with self.subTest(k_nnz=k.nnz, g_nnz=g.nnz):
                with self.assertRaises(SolverException):
                    solver.eigenpairs(k, g, 2, 1e-9)

    def test_asymmetry_nonfinite_input_and_invalid_controls_are_rejected(self):
        cases = [(csc_matrix([[2., 1.], [0., 2.]]), eye(2), 1, 1e-9),
                 (eye(2), csc_matrix([[float("nan"), 0.], [0., 1.]]), 1, 1e-9),
                 (eye(2), eye(2), 0, 1e-9), (eye(2), eye(2), 1.5, 1e-9),
                 (eye(2), eye(2), 1, 0.), (eye(2), eye(2), 1, float("inf"))]
        for k, g, count, tolerance in cases:
            with self.subTest(count=count, tolerance=tolerance):
                with self.assertRaises(SolverException):
                    solver.eigenpairs(k, g, count, tolerance)

    def test_arpack_partial_convergence_retains_only_validated_modes_and_reports_it(self):
        k, _ = known_pencil([1.] * 4)
        g = k * 2.0
        vector = np.array([[1.], [0.], [0.], [0.]])
        partial = ArpackNoConvergence("Synthetic partial convergence", np.array([2.]), vector)
        progress = []
        with patch.object(solver, "eigsh", side_effect=partial):
            pairs = solver.eigenpairs(k, g, 2, 1e-9, lambda message, percent: progress.append(message))
        self.assertEqual(len(pairs), 1)
        self.assertAlmostEqual(pairs[0][0], 0.5)
        self.assertTrue(pairs.diagnostics["partial_convergence"])
        self.assertTrue(any("partial" in message.lower() for message in progress))

    def test_invalid_arpack_modes_cannot_be_reported_as_success(self):
        k, g = known_pencil([0., 1., 2., 3.])
        vector = np.array([[1.], [0.], [0.], [0.]])
        with patch.object(solver, "eigsh", return_value=(np.array([2.]), vector)):
            with self.assertRaises(SolverException) as caught:
                solver.eigenpairs(k, g, 1, 1e-9)
        self.assertEqual(caught.exception.error_code, "E303")

    def test_refinement_recovers_a_true_leading_mode_instead_of_dropping_it(self):
        k, g = known_pencil([1., 2., 3., 4., 5., 6.])
        def eigenvector(index):
            original = np.zeros(6)
            original[index] = 1.0
            for i in range(index - 1, -1, -1):
                original[i] = -0.1 * original[i + 1]
            return original * np.sqrt(k.diagonal())
        leading, later = eigenvector(5), eigenvector(4)
        inaccurate = np.column_stack((leading + 1e-5 * later, later))
        with patch.object(solver, "eigsh", return_value=(np.array([6.000001, 5.]), inaccurate)):
            pairs = self.solve(k, g, 2)
        np.testing.assert_allclose([p[0] for p in pairs], [1 / 6, 1 / 5], rtol=1e-9)
        self.assertGreater(pairs.diagnostics["refined_modes"], 0)

    def test_an_unrecoverable_leading_mode_cannot_be_replaced_by_a_later_mode(self):
        k, g = known_pencil([0., 1., 2., 3.])
        null = np.array([1., 0., 0., 0.])
        valid = np.array([-0.001, 0.01, -0.1, 1.]) * np.sqrt(k.diagonal())
        with patch.object(solver, "eigsh", return_value=(np.array([10., 3.]), np.column_stack((null, valid)))):
            with self.assertRaises(SolverException) as caught:
                solver.eigenpairs(k, g, 2, 1e-9)
        self.assertIn("leading", str(caught.exception).lower())

    def test_arpack_without_converged_modes_is_a_diagnosed_failure(self):
        k, g = known_pencil([1., 2., 3.])
        partial = ArpackNoConvergence("Synthetic no convergence", np.empty(0), np.empty((3, 0)))
        with patch.object(solver, "eigsh", side_effect=partial):
            with self.assertRaises(SolverException):
                solver.eigenpairs(k, g, 2, 1e-9)


if __name__ == "__main__":
    unittest.main()
