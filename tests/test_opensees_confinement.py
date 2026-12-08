"""Numerical checks of the supplied confinement equations and their domains."""
import math
import unittest

from core.opensees_port.os_confinement import (
    compression_stress, modified_kent_park, saatcioglu_razvi,
    sr_effective_pressure,
)


class ModifiedKentParkTests(unittest.TestCase):
    def test_fixed_si_reference_points(self):
        # Hand calculation with fc=30 MPa, fyh=400 MPa, rho=.01, h/s=3.
        r = modified_kent_park(30e6, 0.01, 400e6, 0.3, 0.1)
        self.assertAlmostEqual(r["fcc"], 34e6)
        self.assertAlmostEqual(r["eps_peak"], 0.002266666666666667, places=15)
        self.assertAlmostEqual(r["Z_m"], 35.17101486573636, places=12)
        self.assertAlmostEqual(r["eps20"], 0.025012669392319057, places=15)
        self.assertAlmostEqual(r["epscu"], 0.016, places=15)
        self.assertAlmostEqual(compression_stress(0.5 * r["eps_peak"], r), 25.5e6)
        self.assertAlmostEqual(compression_stress(r["eps_peak"] + 0.5 / r["Z_m"], r), 17e6)
        self.assertAlmostEqual(compression_stress(r["eps20"], r), 6.8e6)
        self.assertEqual(compression_stress(1.0, r), 6.8e6)
        self.assertGreater(r["eps20"], r["epscu"])

    def test_explicit_ultimate_convention_does_not_change_envelope(self):
        automatic = modified_kent_park(30e6, .01, 400e6, .3, .1)
        fixed = modified_kent_park(30e6, .01, 400e6, .3, .1, ultimate_strain=.04)
        self.assertEqual(fixed["epscu"], .04)
        for key in ("fcc", "eps_peak", "Z_m", "eps20"):
            self.assertEqual(fixed[key], automatic[key])

    def test_zero_steel_and_strength_domain(self):
        r = modified_kent_park(30e6, 0, 400e6, .3, .1)
        self.assertEqual(r["fcc_ratio"], 1.0)
        self.assertEqual(r["eps_peak"], .002)
        for fc in (0, 5e6, 1000e6 / 145, float("nan"), float("inf")):
            with self.subTest(fc=fc), self.assertRaises(ValueError):
                modified_kent_park(fc, .01, 400e6, .3, .1)

    def test_invalid_softening_and_ultimate_fail_explicitly(self):
        with self.assertRaisesRegex(ValueError, "denominator"):
            modified_kent_park(30e6, .02, 2000e6, .3, 1000.0)
        with self.assertRaisesRegex(ValueError, "exceed peak"):
            modified_kent_park(30e6, .01, 400e6, .3, .1, ultimate_strain=.001)

    def test_increased_unconfined_peak_moves_the_tail_without_changing_its_slope(self):
        args = (99.5e6, 0., 400e6, .3, .1)
        original = modified_kent_park(*args)
        revised = modified_kent_park(*args, eps_c0=.0033)
        self.assertEqual(revised["Z_m"], original["Z_m"])
        self.assertAlmostEqual(revised["eps20"] - original["eps20"], .0013)
        self.assertAlmostEqual(revised["epscu"], .0046)
        with self.assertRaisesRegex(ValueError, "exceed peak"):
            modified_kent_park(*args, eps_c0=.0033, ultimate_strain=.003)


class SaatciogluRazviTests(unittest.TestCase):
    def test_fixed_mpa_conversion_reference(self):
        r = saatcioglu_razvi(30e6, .01, 2e6, bc=.3, spacing=.1, sl=.15)
        self.assertAlmostEqual(r["k2"], .4503332099679081, places=15)
        self.assertAlmostEqual(r["fle"], 900666.4199358162, places=8)
        self.assertAlmostEqual(r["fcc"], 36142750.82080034, places=7)
        self.assertAlmostEqual(r["eps_peak"], .004047583606933447, places=15)
        self.assertAlmostEqual(r["eps85"], .014323717378026962, places=15)
        self.assertAlmostEqual(r["eps20"], .05885363038609887, places=15)
        x = .5
        expected = r["fcc"] * .75 ** (1.0 / (1.0 + 2.0 * r["K_sr"]))
        self.assertAlmostEqual(compression_stress(x * r["eps_peak"], r), expected)
        self.assertAlmostEqual(compression_stress(r["eps85"], r), .85 * r["fcc"])

    def test_continuity_and_residual(self):
        for r in (saatcioglu_razvi(30e6, .01, 2e6, circular=True),
                  modified_kent_park(30e6, .01, 400e6, .3, .1)):
            with self.subTest(model=r["model"]):
                self.assertEqual(compression_stress(0, r), 0)
                self.assertEqual(compression_stress(r["eps_peak"], r), r["fcc"])
                left = compression_stress(math.nextafter(r["eps_peak"], 0), r)
                right = compression_stress(math.nextafter(r["eps_peak"], math.inf), r)
                self.assertAlmostEqual(left, right, delta=r["fcc"] * 1e-14)
                self.assertAlmostEqual(compression_stress(r["eps20"], r), .2 * r["fcc"])
                self.assertEqual(compression_stress(2 * r["eps20"], r), .2 * r["fcc"])

    def test_pressure_limit_and_zero_limit(self):
        self.assertEqual(sr_effective_pressure(0, .3, .1, .15), (0.0, 0.0))
        self.assertEqual(sr_effective_pressure(1e5, .3, .1, .15), (1.0, 1e5))
        r = saatcioglu_razvi(30e6, 0, 0, bc=.3, spacing=.1, sl=.15)
        self.assertEqual(r["fcc"], 30e6)
        self.assertEqual(r["eps85"], .0038)
        self.assertAlmostEqual(r["eps20"], .0116, places=15)

    def test_invalid_inputs_and_unordered_postpeak_are_rejected(self):
        for args in ((-1, .3, .1, .15), (1e6, .3, 0, .15),
                     (1e6, .3, .1, 0), (float("nan"), .3, .1, .15)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                sr_effective_pressure(*args)
        with self.assertRaisesRegex(ValueError, "85%"):
            saatcioglu_razvi(30e6, 0, 20e6, circular=True)


if __name__ == "__main__":
    unittest.main()
