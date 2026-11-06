"""Compare the executed beam report with independent beam theory; no FEM rerun."""

import json
from pathlib import Path
import unittest

from validation.solid_nonlinear.editable_beam_reference import reference_parameters,relative_force_error


class ExecutedBeamReferenceTests(unittest.TestCase):
    def test_executed_case_force_resultants_match_independent_Timoshenko_reference(self):
        root=Path(__file__).resolve().parents[1]
        report=json.loads((root/'validation/solid_nonlinear/EDITABLE_BEAM_RESULTS.json').read_text(encoding='utf-8'))
        reference=reference_parameters()
        self.assertAlmostEqual(reference['compliance_m_per_N'],7.526111704568978e-8,places=20)
        self.assertEqual(report['total_accepted_steps'],16)
        self.assertEqual(report['total_rejected_targets'],0)
        previous=0.
        for case in report['cases']:
            expected_actual=previous+case['actual_lambda']*case['reference_case_resultant_Fz_N']
            self.assertAlmostEqual(case['actual_resultant_Fz_N'],expected_actual,places=7)
            error=relative_force_error(case['actual_control'],case['actual_resultant_Fz_N'])
            self.assertLess(abs(error),.03)
            self.assertLessEqual(case['residual'],case['force_tolerance'])
            previous=case['actual_resultant_Fz_N']
        first=report['first_accepted_point']
        self.assertLess(abs(relative_force_error(first['q_m'],first['actual_Fz_N_rounded'])),.03)


if __name__=='__main__': unittest.main()
