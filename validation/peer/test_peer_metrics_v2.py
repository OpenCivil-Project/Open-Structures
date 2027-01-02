import unittest
from peer_metrics_v2 import compare, rank


class CurrentMetricTests(unittest.TestCase):
    def test_monotonic_curve_kept_without_invented_energy(self):
        result = {"info": {"opensees_history": {"u_m": [1, 2], "V_N": [1, 2]}}}
        measured = compare([0, 1, 2], [0, 1, 2], result, "Shear provided", 1)
        self.assertTrue(measured["curve_eligible"])
        self.assertEqual(measured["curve_error"], 0)
        self.assertIsNone(measured["energy_error"])
        self.assertIn("energy_reason", measured)

    def test_curve_eligible_model_beats_ineligible_low_energy_model(self):
        self.assertLess(rank({"complete": True, "curve_error": .15, "energy_error": .4}),
                        rank({"complete": True, "curve_error": .21, "energy_error": .01}))

    def test_no_eligible_model_selects_lowest_curve_error(self):
        self.assertLess(rank({"complete": True, "curve_error": .21, "energy_error": .8}),
                        rank({"complete": True, "curve_error": .35, "energy_error": .01}))


if __name__ == "__main__":
    unittest.main()
