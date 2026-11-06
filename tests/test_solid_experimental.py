"""Execute a sourced RC diagnostic; experimental accuracy is NOT a pass claim."""

import json
from pathlib import Path
import unittest

from validation.solid_nonlinear.experimental_comparison import nonlinear_compare


class ReinforcedConcreteExperimentalDiagnostic(unittest.TestCase):
    def test_gill_displacement_loading_records_equilibrium_and_discrepancy(self):
        report = nonlinear_compare((6, 2, 2), control="displacement")
        self.assertEqual(report["control"], "displacement")
        self.assertEqual(report["nonlinear_experimental_validation"], "not_established")
        root = Path(__file__).resolve().parents[1]
        (root / "validation/solid_nonlinear/gill_no2_displacement_comparison.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        # Strict equilibrium for reached targets; unreached targets are failures
        # in the numerical report, not successful experimental validations.
        for point in report["points"]:
            if point["target_reached"]:
                self.assertLessEqual(point["equilibrium_residual_norm_N"],
                                     point["equilibrium_force_tolerance_N"])
                self.assertAlmostEqual(point["imposed_displacement_mm"],
                                       point["measured_displacement_mm"], delta=1e-10)
        self.assertTrue(report["points"][0]["target_reached"],
                        "Even the initial experimental displacement could not be reached")


if __name__ == "__main__":
    unittest.main()
