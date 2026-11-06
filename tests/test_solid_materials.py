"""Independent constitutive checks for solid-only 3D and embedded-bar laws."""

import copy
import unittest

import numpy as np
from numpy.testing import assert_allclose
from scipy.integrate import quad

from core.solver.solid_elements.materials import (
    ConcreteDamage3D, J2Steel3D, LinearElastic3D, UniaxialSteel,
    elastic_matrix, material_from_dict, strain_to_tensor, stress_to_tensor,
    tensor_to_strain, tensor_to_stress, uniaxial_material_from_dict,
)


def numerical_tangent(material, strain, state=None, h=None, step=1e-8):
    """Independent centered derivative with a fixed committed state."""
    result = np.empty((6, 6))
    for j in range(6):
        increment = np.zeros(6)
        increment[j] = step
        plus = material.integrate(strain + increment, state, h).stress
        minus = material.integrate(strain - increment, state, h).stress
        result[:, j] = (plus - minus) / (2 * step)
    return result


class SolidElasticMaterialTests(unittest.TestCase):
    def test_engineering_shear_and_work_convention(self):
        e = np.array([0.001, -0.0004, 0.0002, 0.003, -0.002, 0.001])
        s = np.array([1, 2, 3, 4, 5, 6]) * 1e6
        assert_allclose(tensor_to_strain(strain_to_tensor(e)), e)
        assert_allclose(tensor_to_stress(stress_to_tensor(s)), s)
        self.assertAlmostEqual(float(s @ e),
                               float(np.sum(stress_to_tensor(s) * strain_to_tensor(e))))

    def test_3d_hooke_tensor_solution(self):
        E, nu = 31e9, 0.23
        e = np.array([0.001, -0.0004, 0.0002, 0.003, -0.002, 0.001])
        et = strain_to_tensor(e)
        G, lam = E / (2 * (1 + nu)), E * nu / ((1 + nu) * (1 - 2 * nu))
        exact = 2 * G * et + lam * np.trace(et) * np.eye(3)
        response = LinearElastic3D(E, nu).integrate(e)
        assert_allclose(stress_to_tensor(response.stress), exact, rtol=1e-14)

    def test_uniaxial_stress_and_hydrostatic_benchmarks(self):
        E, nu, eps = 200e9, 0.3, 0.0008
        law = LinearElastic3D(E, nu)
        r = law.integrate([eps, -nu * eps, -nu * eps, 0, 0, 0])
        assert_allclose(r.stress, [E * eps, 0, 0, 0, 0, 0], atol=1e-7)
        hydro = law.integrate([eps, eps, eps, 0, 0, 0])
        pressure = E / (1 - 2 * nu) * eps
        assert_allclose(hydro.stress, [pressure] * 3 + [0] * 3, rtol=1e-14)

    def test_invalid_elastic_data_and_strain_rejected(self):
        for E, nu in [(0, .2), (-1, .2), (1, .5), (1, -1), (np.inf, .2)]:
            with self.subTest(E=E, nu=nu), self.assertRaises(ValueError):
                elastic_matrix(E, nu)
        for strain in [[0] * 5, [np.nan] * 6, [[0] * 6]]:
            with self.assertRaises(ValueError):
                LinearElastic3D(1, .2).integrate(strain)


class J2MaterialTests(unittest.TestCase):
    def setUp(self):
        self.law = J2Steel3D(200e9, 0.3, 400e6, 2e9)

    def test_pure_shear_radial_return_against_scalar_solution(self):
        gamma = 0.012
        E, nu, fy, H = 200e9, .3, 400e6, 2e9
        G = E / (2 * (1 + nu))
        qtrial = np.sqrt(3) * G * gamma
        dp = (qtrial - fy) / (3 * G + H)
        exact_tau = (fy + H * dp) / np.sqrt(3)
        r = self.law.integrate([0, 0, 0, gamma, 0, 0])
        assert_allclose(r.stress, [0, 0, 0, exact_tau, 0, 0], rtol=1e-13)
        self.assertAlmostEqual(r.state["equivalent_plastic_strain"], dp, places=14)
        self.assertAlmostEqual(r.state["plastic_strain"][3], np.sqrt(3) * dp, places=14)

    def test_hydrostatic_loading_does_not_yield(self):
        r = self.law.integrate([0.02, .02, .02, 0, 0, 0])
        assert_allclose(r.tangent, self.law.C)
        self.assertEqual(r.state["equivalent_plastic_strain"], 0)
        assert_allclose(r.state["plastic_strain"], 0)

    def test_exact_consistent_tangent_plastic_loading(self):
        e = np.array([.004, -.001, -.0008, .006, .001, .002])
        r = self.law.integrate(e)
        fd = numerical_tangent(self.law, e)
        assert_allclose(r.tangent, fd, rtol=2e-8, atol=40)
        assert_allclose(r.tangent, r.tangent.T, rtol=1e-13, atol=1e-4)

    def test_committed_state_elastic_unload_and_trial_rollback(self):
        e = np.array([0, 0, 0, .012, 0, 0])
        initial = self.law.initial_state()
        saved = copy.deepcopy(initial)
        loaded = self.law.integrate(e, initial)
        assert_allclose(initial["plastic_strain"], saved["plastic_strain"])
        self.assertEqual(initial["equivalent_plastic_strain"], 0)
        unloaded_e = e.copy()
        unloaded_e[3] -= .0002
        unloaded = self.law.integrate(unloaded_e, loaded.state)
        assert_allclose(unloaded.tangent, self.law.C)
        assert_allclose(unloaded.stress,
                        loaded.stress + self.law.C @ (unloaded_e - e), atol=1e-6)
        self.assertEqual(unloaded.state["equivalent_plastic_strain"],
                         loaded.state["equivalent_plastic_strain"])
        # A large rejected trial cannot contaminate a subsequent trial.
        self.law.integrate(e * 10, loaded.state)
        repeated = self.law.integrate(unloaded_e, loaded.state)
        assert_allclose(repeated.stress, unloaded.stress)

    def test_rotation_covariance_with_plastic_history(self):
        e0 = np.array([.004, -.001, -.0008, .006, .001, .002])
        first = self.law.integrate(e0)
        a = .73
        Q = np.array([[np.cos(a), -np.sin(a), 0],
                      [np.sin(a), np.cos(a), 0], [0, 0, 1]])
        rotated_ep = tensor_to_strain(Q @ strain_to_tensor(first.state["plastic_strain"]) @ Q.T)
        rotated_state = {"plastic_strain": rotated_ep,
                         "equivalent_plastic_strain": first.state["equivalent_plastic_strain"]}
        e1 = e0 + np.array([.001, -.0005, -.0005, .002, .001, -.001])
        reference = self.law.integrate(e1, first.state)
        rotated = self.law.integrate(tensor_to_strain(Q @ strain_to_tensor(e1) @ Q.T),
                                    rotated_state)
        assert_allclose(stress_to_tensor(rotated.stress),
                        Q @ stress_to_tensor(reference.stress) @ Q.T,
                        rtol=1e-13, atol=1e-6)


class EmbeddedSteelMaterialTests(unittest.TestCase):
    def test_bilinear_envelope_and_tangent(self):
        E, fy, H, strain = 200e9, 400e6, 2e9, .006
        r = UniaxialSteel(E, fy, H).integrate_scalar(strain)
        Et = E * H / (E + H)
        self.assertAlmostEqual(r.stress, fy + Et * (strain - fy / E), places=6)
        self.assertAlmostEqual(r.tangent, Et, places=6)

    def test_cyclic_yield_surface_and_unloading(self):
        law = UniaxialSteel(200e9, 400e6, 2e9)
        state = law.initial_state()
        previous_alpha = 0
        for e in [.006, .005, .003, -.006, -.005, .008]:
            r = law.integrate_scalar(e, state)
            self.assertLessEqual(abs(r.stress), law.fy + law.H * r.state["equivalent_plastic_strain"] + 1e-6)
            self.assertGreaterEqual(r.state["equivalent_plastic_strain"], previous_alpha)
            previous_alpha = r.state["equivalent_plastic_strain"]
            state = r.state
        loaded = law.integrate_scalar(.006)
        unloaded = law.integrate_scalar(.0059, loaded.state)
        self.assertEqual(unloaded.tangent, law.E)
        self.assertAlmostEqual(unloaded.stress, loaded.stress - .0001 * law.E, places=6)

    def test_scalar_tangent_and_no_mutation(self):
        law = UniaxialSteel(200e9, 400e6, 2e9)
        state = law.initial_state()
        r = law.integrate_scalar(.006, state)
        fd = (law.integrate_scalar(.006 + 1e-8, state).stress
              - law.integrate_scalar(.006 - 1e-8, state).stress) / 2e-8
        self.assertAlmostEqual(r.tangent / fd, 1, places=8)
        self.assertEqual(state, law.initial_state())


class ConcreteDamageMaterialTests(unittest.TestCase):
    def setUp(self):
        # Exact scalar envelope calibration of the energy split is at nu=0.
        # Nonzero Poisson response is checked separately in genuine 3D tests.
        self.law = ConcreteDamage3D(30e9, 0, 3e6, 30e6, 100, 12000)
        self.h = .1

    def uniaxial(self, epsilon, state=None):
        return self.law.integrate([epsilon, 0, 0, 0, 0, 0],
                                  state, self.h)

    def test_uniaxial_tension_strength_and_exponential_envelope(self):
        onset = self.law.ft / self.law.E
        r0 = self.uniaxial(onset)
        self.assertAlmostEqual(r0.stress[0], self.law.ft, places=6)
        e = .0004
        length = self.law.Gf / (self.h * self.law.ft) - onset / 2
        exact = self.law.ft * np.exp(-(e - onset) / length)
        r = self.uniaxial(e)
        self.assertAlmostEqual(r.stress[0], exact, places=7)
        self.assertGreater(r.outputs["tensile_damage"], 0)
        self.assertEqual(r.outputs["compression_damage"], 0)
        self.assertEqual(r.outputs["crack_indicator"], 1)

    def test_uniaxial_compression_strength_and_softening(self):
        onset = self.law.fc / self.law.E
        r0 = self.uniaxial(-onset)
        self.assertAlmostEqual(r0.stress[0], -self.law.fc, places=6)
        magnitude = .004
        length = self.law.Gc / (self.h * self.law.fc) - onset / 2
        exact = -self.law.fc * np.exp(-(magnitude - onset) / length)
        r = self.uniaxial(-magnitude)
        self.assertAlmostEqual(r.stress[0], exact, places=6)
        self.assertEqual(r.outputs["tensile_damage"], 0)
        self.assertGreater(r.outputs["compression_damage"], 0)

    def test_irreversible_damage_secant_unload_reload_and_closure(self):
        loaded = self.uniaxial(.0005)
        old = copy.deepcopy(loaded.state)
        unloaded = self.uniaxial(.0002, loaded.state)
        self.assertEqual(loaded.state, old)
        self.assertEqual(unloaded.outputs["tensile_damage"], loaded.outputs["tensile_damage"])
        self.assertAlmostEqual(unloaded.stress[0], loaded.stress[0] * .0002 / .0005, places=7)
        reloaded = self.uniaxial(.0005, unloaded.state)
        assert_allclose(reloaded.stress, loaded.stress, atol=1e-7)
        compression = self.uniaxial(-.0005, loaded.state)
        self.assertAlmostEqual(compression.stress[0], -15e6, places=6)
        self.assertEqual(compression.outputs["tensile_damage"], loaded.outputs["tensile_damage"])

    def test_algorithmic_tangent_mixed_3d_damage(self):
        # All effective principal values distinct and away from zero/switches.
        e = np.array([.0013, -.003, -.0006, .0007, -.0003, .0002])
        law = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000)
        r = law.integrate(e, None, self.h)
        self.assertGreater(r.outputs["tensile_damage"], 0)
        self.assertGreater(r.outputs["compression_damage"], 0)
        assert_allclose(r.tangent, numerical_tangent(law, e, h=self.h),
                        rtol=2e-7, atol=5)
        assert_allclose(r.tangent, r.tangent.T, rtol=1e-13, atol=1e-4)

    def test_algorithmic_tangent_unloading_and_degenerate_positive_spectrum(self):
        law = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000)
        old = law.integrate([.004, -.005, -.001, .001, 0, .001], None, self.h).state
        e = np.array([.001, -.002, -.0004, .0003, .0001, .0002])
        r = law.integrate(e, old, self.h)
        assert_allclose(r.tangent, numerical_tangent(law, e, old, self.h),
                        rtol=2e-7, atol=5)
        # Repeated positive stress eigenvalues with fixed histories: derivative
        # of the positive spectral projector must have no division by zero.
        fixed = {"kappa_t": .1, "kappa_c": .1, "characteristic_length": self.h}
        e = np.array([.0002, .0002, .0002, 0, 0, 0])
        repeated = law.integrate(e, fixed, self.h)
        self.assertTrue(np.all(np.isfinite(repeated.tangent)))
        assert_allclose(repeated.tangent, numerical_tangent(law, e, fixed, self.h),
                        atol=1e-4)

    def test_fracture_energy_independent_monotonic_work_for_three_lengths(self):
        # Independent numerical work integral, not the model's damage function.
        # This checks crack-band energy calibration; it does not establish
        # general multidimensional mesh objectivity or resolved crack paths.
        for strength, energy, sign in [(3e6, 100, 1), (30e6, 12000, -1)]:
            for h in [.03, .1, .2]:
                with self.subTest(strength=strength, h=h):
                    law = ConcreteDamage3D(30e9, 0, 3e6, 30e6, 100, 12000)
                    onset = strength / law.E
                    length = energy / (h * strength) - onset / 2
                    def work_density(e):
                        strain = [sign * e, 0, 0, 0, 0, 0]
                        return sign * law.integrate(strain, None, h).stress[0]
                    elastic = quad(work_density, 0, onset, epsabs=1e-7)[0]
                    softening = quad(work_density, onset, onset + 35 * length,
                                     epsabs=1e-7, epsrel=1e-10)[0]
                    self.assertAlmostEqual(h * (elastic + softening) / energy, 1, places=9)

    def test_rotation_covariance(self):
        law = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000)
        e = np.array([.0013, -.003, -.0006, .0007, -.0003, .0002])
        angle = .81
        Q = np.array([[1, 0, 0], [0, np.cos(angle), -np.sin(angle)],
                      [0, np.sin(angle), np.cos(angle)]])
        r = law.integrate(e, None, self.h)
        rotated = law.integrate(tensor_to_strain(Q @ strain_to_tensor(e) @ Q.T),
                                    None, self.h)
        assert_allclose(stress_to_tensor(rotated.stress),
                        Q @ stress_to_tensor(r.stress) @ Q.T, rtol=1e-12, atol=1e-7)
        self.assertAlmostEqual(rotated.outputs["tensile_damage"], r.outputs["tensile_damage"])
        self.assertAlmostEqual(rotated.outputs["compression_damage"], r.outputs["compression_damage"])

    def test_fixed_unequal_damage_closed_cycles_have_zero_work(self):
        law = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000)
        fixed = {"kappa_t": .003, "kappa_c": .003, "characteristic_length": self.h}
        # Mixed strain signs and nonzero Poisson coupling expose the previous
        # effective-stress split's nonconservative unequal-damage tangent.
        vertices = np.array([[.0014, -.0016, -.0004, 0, 0, 0],
                             [.0015, -.0016, -.0004, 0, 0, 0],
                             [.0015, -.0015, -.0004, 0, 0, 0],
                             [.0014, -.0015, -.0004, 0, 0, 0],
                             [.0014, -.0016, -.0004, 0, 0, 0]])
        for path in [vertices, vertices[::-1]]:
            work = 0.
            for a, b in zip(path[:-1], path[1:]):
                ra, rb = law.integrate(a, fixed, self.h), law.integrate(b, fixed, self.h)
                self.assertNotEqual(ra.outputs["tensile_damage"], ra.outputs["compression_damage"])
                self.assertEqual(ra.outputs["damage_dissipation_increment"], 0.)
                assert_allclose(ra.tangent, ra.tangent.T, atol=1e-5, rtol=1e-13)
                work += .5 * (ra.stress + rb.stress) @ (b-a)
            self.assertAlmostEqual(work, 0., places=7)

    def test_stress_is_derivative_of_stored_energy_fixed_history(self):
        law = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000)
        fixed = {"kappa_t": .006, "kappa_c": .008, "characteristic_length": self.h}
        e = np.array([.0013, -.003, -.0006, .0007, -.0003, .0002])
        r = law.integrate(e, fixed, self.h)
        gradient = np.zeros(6)
        step = 1e-8
        for j in range(6):
            delta = np.zeros(6)
            delta[j] = step
            plus = law.integrate(e+delta, fixed, self.h).outputs["stored_energy"]
            minus = law.integrate(e-delta, fixed, self.h).outputs["stored_energy"]
            gradient[j] = (plus-minus)/(2*step)
        assert_allclose(r.stress, gradient, rtol=1e-7, atol=.001)

    def test_nonnegative_damage_dissipation_multiaxial_cycle_and_energy_limit(self):
        law = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000)
        state, old_dissipation = None, 0.
        path = [[.0004, -.0002, -.0001, .0003, 0, 0],
                [.001, -.003, -.0007, .0008, -.0004, 0],
                [.0002, -.0002, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0],
                [-.004, .0008, .0005, -.001, 0, .0003]]
        for strain in path:
            r = law.integrate(strain, state, self.h)
            self.assertGreaterEqual(r.outputs["stored_energy"], 0.)
            self.assertGreaterEqual(r.outputs["damage_dissipation_increment"], 0.)
            self.assertGreaterEqual(r.outputs["damage_dissipation"], old_dissipation)
            old_dissipation = r.outputs["damage_dissipation"]
            state = r.state
        complete = law.integrate([1., 0, 0, 0, 0, 0], None, self.h)
        # Independent total-energy target: fully degraded tension branch
        # dissipates Gf/h for nu>0 as well as the nu0 work benchmark above.
        self.assertAlmostEqual(complete.outputs["damage_dissipation"]*self.h/law.Gf, 1., places=10)

    def test_virgin_tensile_onset_and_elasticity_nonzero_poisson(self):
        law = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000)
        epsilon = law.ft/law.E
        strain = np.array([epsilon, -.2*epsilon, -.2*epsilon, 0, 0, 0])
        r = law.integrate(strain, None, self.h)
        assert_allclose(r.stress, [law.ft, 0, 0, 0, 0, 0], atol=1e-7)
        self.assertLess(r.outputs["tensile_damage"], 1e-12)
        elastic = law.integrate(strain*.9, None, self.h)
        assert_allclose(elastic.tangent, law.C, atol=1e-5)

    def test_invalid_energy_length_and_changed_history_length_rejected(self):
        with self.assertRaises(ValueError):
            self.law.integrate(np.zeros(6))
        max_length = 2 * self.law.E * self.law.Gf / self.law.ft**2
        with self.assertRaises(ValueError):
            self.law.integrate(np.zeros(6), None, max_length * 1.001)
        r = self.uniaxial(.0002)
        with self.assertRaises(ValueError):
            self.law.integrate(np.zeros(6), r.state, self.h * 2)


class MaterialFactoryTests(unittest.TestCase):
    def test_legacy_types_remain_elastic_and_uniaxial_models_rejected(self):
        for data in [{"E": 30e9, "nu": .2},
                     {"E": 30e9, "nu": .2, "type": "concrete", "os_model": "Concrete04"}]:
            self.assertIs(type(material_from_dict(data)), LinearElastic3D)
        with self.assertRaises(ValueError):
            material_from_dict({"E": 30e9, "nu": .2, "solid_model": "Concrete04"})

    def test_explicit_solid_and_bar_selectors(self):
        concrete = material_from_dict({"E": 30e9, "nu": .2,
                                       "solid_material": {"model": "concrete_damage",
                                                          "ft": 3e6, "fc": 30e6,
                                                          "Gf": 100, "Gc": 12000}})
        self.assertIsInstance(concrete, ConcreteDamage3D)
        steel = material_from_dict({"E": 200e9, "nu": .3, "solid_model": "j2",
                                    "fy": 400e6, "H": 2e9})
        self.assertIsInstance(steel, J2Steel3D)
        bar = uniaxial_material_from_dict({"E": 200e9, "fy": 400e6, "H": 2e9})
        self.assertIsInstance(bar, UniaxialSteel)
        with self.assertRaises(ValueError):
            material_from_dict({"E": 30e9, "nu": .2,
                                "solid_material": {"model": "concrete_damage", "ft": 3e6,
                                                   "fc": 30e6, "Gf": 100}})


if __name__ == "__main__":
    unittest.main()
