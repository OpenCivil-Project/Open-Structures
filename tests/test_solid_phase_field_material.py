"""Independent potential/derivative verification for prescribed fracture phase.

These tests validate a local 3D law, not a spatial crack propagation result.
"""

import unittest

import numpy as np
from numpy.polynomial.legendre import leggauss
from numpy.testing import assert_allclose

from core.solver.solid_elements.phase_field_material import (
    PhaseFieldMaterial3D, spectral_strain_energy_split,
)


def tensor(strain):
    x, y, z, xy, yz, xz = strain
    return np.array([[x, xy/2, xz/2], [xy/2, y, yz/2], [xz/2, yz/2, z]])


def engineering(tensor_value):
    a = tensor_value
    return np.array([a[0, 0], a[1, 1], a[2, 2], 2*a[0, 1], 2*a[1, 2], 2*a[0, 2]])


def independent_energy(strain, phase, E, nu, k):
    eigenvalues = np.linalg.eigvalsh(tensor(strain))
    trace = float(sum(strain[:3]))
    lam = E*nu/((1+nu)*(1-2*nu))
    mu = E/(2*(1+nu))
    positive = lam*max(trace, 0.)**2/2+mu*sum(max(e, 0.)**2 for e in eigenvalues)
    negative = lam*min(trace, 0.)**2/2+mu*sum(min(e, 0.)**2 for e in eigenvalues)
    return ((1-k)*(1-phase)**2+k)*positive+negative


def independent_elasticity(E, nu):
    # Compliance inversion independently checks the engineering shear convention.
    compliance = np.zeros((6, 6))
    compliance[:3, :3] = -nu/E
    np.fill_diagonal(compliance[:3, :3], 1/E)
    compliance[3:, 3:] = np.eye(3)*2*(1+nu)/E
    return np.linalg.inv(compliance)


class PhaseFieldMaterialTests(unittest.TestCase):
    def setUp(self):
        self.material = PhaseFieldMaterial3D(30e9, .2, 100., .02, 1e-6)
        self.strain = np.array([.001, -.0004, .00025, .0006, -.0003, .0002])

    def test_intact_phase_exactly_recovers_independent_3d_elasticity(self):
        response = self.material.evaluate(self.strain, 0.)
        C = independent_elasticity(30e9, .2)
        self.assertEqual(response.degradation, 1.)
        assert_allclose(response.stress, C @ self.strain, rtol=2e-15, atol=1e-8)
        assert_allclose(response.tangent, C, rtol=2e-15, atol=1e-5)
        self.assertAlmostEqual(response.energy, float(self.strain @ C @ self.strain)/2, places=9)

    def test_spectral_branches_sum_to_elastic_potential_and_derivatives(self):
        split = spectral_strain_energy_split(self.strain, 30e9, .2)
        C = independent_elasticity(30e9, .2)
        self.assertGreater(split.tensile_energy, 0.)
        self.assertGreater(split.compressive_energy, 0.)
        assert_allclose(split.positive_stress+split.negative_stress, C @ self.strain,
                        rtol=2e-15, atol=1e-8)
        assert_allclose(split.positive_tangent+split.negative_tangent, C, rtol=2e-15, atol=1e-5)
        self.assertAlmostEqual(split.tensile_energy+split.compressive_energy,
                               float(self.strain @ C @ self.strain)/2, places=9)

    def test_independent_energy_gradient_and_consistent_tangent(self):
        phase = .43
        response = self.material.evaluate(self.strain, phase)
        h = 1e-8
        gradient = np.zeros(6)
        tangent = np.zeros((6, 6))
        for j in range(6):
            delta = np.eye(6)[j]*h
            gradient[j] = (independent_energy(self.strain+delta, phase, 30e9, .2, 1e-6)
                           - independent_energy(self.strain-delta, phase, 30e9, .2, 1e-6))/(2*h)
            tangent[:, j] = (self.material.evaluate(self.strain+delta, phase).stress
                             - self.material.evaluate(self.strain-delta, phase).stress)/(2*h)
        assert_allclose(response.stress, gradient, rtol=2e-8, atol=.02)
        assert_allclose(response.tangent, tangent, rtol=3e-8, atol=20.)
        assert_allclose(response.tangent, response.tangent.T, rtol=2e-15, atol=1e-5)

    def test_phase_energy_derivatives_and_symmetric_mixed_coupling(self):
        phase = .37
        response = self.material.evaluate(self.strain, phase)
        h = 1e-4
        plus = self.material.evaluate(self.strain, phase+h)
        minus = self.material.evaluate(self.strain, phase-h)
        self.assertAlmostEqual(response.energy_phase_derivative,
                               (plus.energy-minus.energy)/(2*h), places=6)
        second_fd = (plus.energy-2*response.energy+minus.energy)/h**2
        assert_allclose(response.energy_phase_second_derivative, second_fd, rtol=2e-8, atol=.002)
        assert_allclose(response.stress_phase_coupling, (plus.stress-minus.stress)/(2*h),
                        rtol=2e-11, atol=.0001)
        mixed = np.zeros(6)
        for j in range(6):
            delta = np.eye(6)[j]*1e-8
            mixed[j] = (self.material.evaluate(self.strain+delta, phase).energy_phase_derivative
                        -self.material.evaluate(self.strain-delta, phase).energy_phase_derivative)/(2e-8)
        assert_allclose(response.stress_phase_coupling, mixed, rtol=3e-8, atol=.03)

    def test_uniaxial_tension_and_engineering_pure_shear_analytical_values(self):
        material = PhaseFieldMaterial3D(30e9, 0., 100., .02, .001)
        d = .6
        g = .999*(1-d)**2+.001
        response = material.evaluate([.001, 0., 0., 0., 0., 0.], d)
        self.assertAlmostEqual(response.stress[0], g*30e9*.001, places=7)
        self.assertAlmostEqual(response.tangent[0, 0], g*30e9, places=5)
        self.assertAlmostEqual(response.energy, g*30e9*.001**2/2, places=10)
        gamma = .002
        shear = material.evaluate([0., 0., 0., gamma, 0., 0.], d)
        self.assertAlmostEqual(shear.tensile_energy, 30e9*gamma**2/8, places=9)
        self.assertAlmostEqual(shear.compressive_energy, 30e9*gamma**2/8, places=9)
        self.assertAlmostEqual(shear.stress[3], 30e9*gamma*(1+g)/4, places=7)
        self.assertAlmostEqual(shear.tangent[3, 3], 30e9*(1+g)/4, places=5)

    def test_irreversible_fixed_phase_unilateral_compression_closure(self):
        compression = np.array([-.001, -.0008, -.0006, .0001, .00005, -.00008])
        self.assertTrue(np.all(np.linalg.eigvalsh(tensor(compression)) < 0))
        C = independent_elasticity(30e9, .2)
        fully_fractured = self.material.evaluate(compression, 1.)
        assert_allclose(fully_fractured.stress, C @ compression, rtol=2e-15, atol=1e-8)
        assert_allclose(fully_fractured.tangent, C, rtol=2e-15, atol=1e-5)
        self.assertEqual(fully_fractured.tensile_energy, 0.)
        assert_allclose(fully_fractured.stress_phase_coupling, np.zeros(6), rtol=0, atol=0)
        self.assertEqual(fully_fractured.energy_phase_derivative, 0.)
        # Reloading the same opening retains exactly the same degraded response.
        opening = self.material.evaluate(self.strain, 1.)
        reloaded = self.material.evaluate(self.strain, 1.)
        assert_allclose(opening.stress, reloaded.stress, rtol=0, atol=0)

    def test_fixed_phase_closed_strain_loop_zero_work_across_unilateral_switches(self):
        # Diagonal piecewise linear strains let us split at every exact zero
        # principal strain/trace. Each piece has a quadratic potential, so two
        # Gauss points integrate the work exactly, without a relaxed tolerance.
        points = np.array([[.001, -.0007, .0002, 0., 0., 0.],
                           [-.0008, -.0007, .0002, 0., 0., 0.],
                           [-.0008, .0012, -.0005, 0., 0., 0.],
                           [.001, .0012, -.0005, 0., 0., 0.],
                           [.001, -.0007, .0002, 0., 0., 0.]])
        x, w = leggauss(2)
        work = 0.
        for start, end in zip(points[:-1], points[1:]):
            delta = end-start
            values = list(start[:3])+[float(sum(start[:3]))]
            slopes = list(delta[:3])+[float(sum(delta[:3]))]
            breaks = sorted([0., 1.]+[-a/b for a, b in zip(values, slopes)
                                     if b and 0 < -a/b < 1])
            for lo, hi in zip(breaks[:-1], breaks[1:]):
                for q, weight in zip(x, w):
                    t = (lo+hi)/2+q*(hi-lo)/2
                    work += float(self.material.evaluate(start+t*delta, .73).stress @ delta)*weight*(hi-lo)/2
        self.assertLess(abs(work), 1e-9)

    def test_phase_growth_reduces_stored_energy_and_releases_nonnegative_energy(self):
        phases = np.linspace(0., 1., 25)
        energies = [self.material.evaluate(self.strain, d).energy for d in phases]
        self.assertTrue(np.all(np.diff(energies) <= 0.))
        for phase in phases:
            response = self.material.evaluate(self.strain, phase)
            self.assertLessEqual(response.energy_phase_derivative, 0.)
            self.assertGreaterEqual(response.energy_phase_second_derivative, 0.)
        # Fixed-strain mechanical release equals the exact integral of its
        # conjugate. Global fracture surface energy is required to balance it.
        x, weights = leggauss(2)
        release = -sum(self.material.evaluate(self.strain, (q+1)/2).energy_phase_derivative*w/2
                       for q, w in zip(x, weights))
        self.assertAlmostEqual(release, energies[0]-energies[-1], places=9)

    def test_objectivity_and_repeated_eigenvalues(self):
        angle = .43
        Q = np.array([[np.cos(angle), -np.sin(angle), 0.],
                      [np.sin(angle), np.cos(angle), 0.], [0., 0., 1.]])
        response = self.material.evaluate(self.strain, .6)
        rotated = self.material.evaluate(engineering(Q @ tensor(self.strain) @ Q.T), .6)
        s = response.stress
        stress_tensor = np.array([[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])
        expected = Q @ stress_tensor @ Q.T
        expected_voigt = np.array([expected[0, 0], expected[1, 1], expected[2, 2],
                                   expected[0, 1], expected[1, 2], expected[0, 2]])
        # Spectral reconstruction and stress subtraction have cancellation.
        # Use an absolute machine-roundoff bound based on E*|strain| rather
        # than a relative error of a nearly cancelled individual component.
        roundoff = 16*np.finfo(float).eps*30e9*np.linalg.norm(self.strain)
        assert_allclose(rotated.stress, expected_voigt, rtol=0, atol=roundoff)
        self.assertAlmostEqual(rotated.energy, response.energy, places=9)
        C = independent_elasticity(30e9, .2)
        for value in (.001, -.001):
            repeated = self.material.evaluate([value, value, value, 0., 0., 0.], .6)
            expected = C*(repeated.degradation if value > 0 else 1.)
            assert_allclose(repeated.tangent, expected, rtol=2e-15, atol=1e-5)

    def test_small_distinct_principal_strains_preserve_correct_closure_tangent(self):
        strain = self.strain*1e-11
        phase = .81
        response = self.material.evaluate(strain, phase)
        tangent = np.zeros((6, 6))
        h = 1e-19
        for j in range(6):
            delta = np.eye(6)[j]*h
            tangent[:, j] = (self.material.evaluate(strain+delta, phase).stress
                             -self.material.evaluate(strain-delta, phase).stress)/(2*h)
        assert_allclose(response.tangent, tangent, rtol=3e-8, atol=20.)
        larger = self.material.evaluate(self.strain, phase)
        assert_allclose(response.tangent, larger.tangent, rtol=0,
                        atol=16*np.finfo(float).eps*30e9)

    def test_zero_strain_uses_centered_generalized_derivative(self):
        response = self.material.evaluate(np.zeros(6), .4)
        C = independent_elasticity(30e9, .2)
        assert_allclose(response.tangent, (1+response.degradation)*C/2, rtol=2e-15, atol=1e-5)
        for j in range(6):
            delta = np.eye(6)[j]*1e-7
            centered = (self.material.evaluate(delta, .4).stress
                        -self.material.evaluate(-delta, .4).stress)/(2e-7)
            assert_allclose(centered, response.tangent[:, j], rtol=2e-15, atol=1e-5)

    def test_invalid_parameters_phase_and_strain_rejected_without_clipping(self):
        bad = [(-1., .2, 100., .02, 1e-8), (30e9, -.1, 100., .02, 1e-8),
               (30e9, .5, 100., .02, 1e-8), (30e9, .2, 0., .02, 1e-8),
               (30e9, .2, 100., 0., 1e-8), (30e9, .2, 100., .02, -1e-8),
               (30e9, .2, 100., .02, 1.), (30e9, .2, 100., .02, float("nan"))]
        for parameters in bad:
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                PhaseFieldMaterial3D(*parameters)
        for phase in (-.001, 1.001, float("nan"), float("inf")):
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                self.material.evaluate(self.strain, phase)
        for strain in ([0.]*5, [0., 0., 0., 0., 0., float("nan")]):
            with self.assertRaises(ValueError):
                self.material.evaluate(strain, .3)
        untouched = self.strain.copy()
        self.material.evaluate(self.strain, .3)
        assert_allclose(self.strain, untouched, rtol=0, atol=0)


if __name__ == "__main__":
    unittest.main()
