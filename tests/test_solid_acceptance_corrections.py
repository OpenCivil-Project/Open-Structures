"""Operational acceptance gates and viscosity qualification orchestration."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('solid_acceptance_corrections',ROOT/'validation/solid_nonlinear/run_solid_acceptance.py')
logic=importlib.util.module_from_spec(spec); spec.loader.exec_module(logic)


class OperationalGateTests(unittest.TestCase):
    def row(self,complete=True):
        return {'newton_iterations':80,'accepted_steps':3,'rejected_attempts':2,
            'termination_reason':'complete' if complete else 'non_convergence',
            'complete_final_target':complete,'traces':{'iterations':[2,3,4],'rejected_attempts':[{'target':.1}]}}

    def test_total_failed_newton_work_is_mandatory(self):
        baseline=self.row(); changed=deepcopy(baseline); changed['newton_iterations']+=1
        result=logic.operational_trace_equivalence(baseline,changed,{'gate':True})
        self.assertTrue(all(result['identical_traces'].values()))
        self.assertFalse(result['identical_operational_trace']['newton_iterations'])
        self.assertFalse(result['full_target_gate'])

    def test_equal_incomplete_operational_traces_do_not_claim_final_target(self):
        row=self.row(False); result=logic.operational_trace_equivalence(row,deepcopy(row),{'gate':True})
        self.assertTrue(result['operational_trace_gate']); self.assertFalse(result['full_target_gate'])

    def test_cumulative_counters_override_last_case_row_and_missing_counters_fail(self):
        baseline=self.row(); actual=deepcopy(baseline)
        baseline['effective_metadata']={'counters':{'rejected_attempts':4}}
        actual['effective_metadata']={'counters':{'rejected_attempts':5}}
        self.assertFalse(logic.operational_trace_equivalence(baseline,actual,{'gate':True})['operational_trace_gate'])
        del baseline['newton_iterations']; del actual['newton_iterations']
        self.assertFalse(logic.operational_trace_equivalence(baseline,actual,{'gate':True})['identical_operational_trace']['newton_iterations'])


class TuningFlowTests(unittest.TestCase):
    def row(self,label,preset,complete,seconds):
        return {'label':label,'settings':{'preset':preset,'target_displacement':-.01},
            'complete_final_target':complete,'seconds':seconds}

    def test_robust_failure_only_at_thirty_mm_qualifies_both_viscosities_at_ten_first(self):
        calls=[]
        def trial(label,settings):
            calls.append((label,settings))
            complete='viscosity' in label
            return {'label':label,'settings':settings,'complete_final_target':complete,'seconds':1.}
        result=logic.run_terminal_candidates(trial,lambda name,**kwargs:{'preset':name,**kwargs},
            lambda **kwargs:kwargs,None,self.row('Legacy -10mm','Legacy (exact)',False,30),
            self.row('Fast -10mm','Fast',False,3),self.row('Robust -10mm','Robust cracking',True,2))
        self.assertEqual(calls[0][0],'Robust -30mm')
        self.assertEqual([settings['damage_viscosity'] for label,settings in calls[1:3]],[1e-4,1e-2])
        self.assertTrue(all(settings['target_displacement']==-.01 for label,settings in calls[1:3]))
        self.assertTrue(result['complete_final_target']); self.assertEqual(result['settings']['target_displacement'],-.03)

    def test_tuning_is_not_repeated_after_both_terminal_viscosities_fail(self):
        calls=[]
        def trial(label,settings):
            calls.append(label)
            return {'label':label,'settings':settings,'complete_final_target':'-10mm' in label,'seconds':1.}
        result=logic.run_terminal_candidates(trial,lambda name,**kwargs:{'preset':name,**kwargs},
            lambda **kwargs:kwargs,None,self.row('Legacy -10mm','Legacy (exact)',False,30),
            self.row('Fast -10mm','Fast',False,3),self.row('Robust -10mm','Robust cracking',False,2))
        self.assertIsNone(result)
        self.assertEqual(sum('-10mm' in label for label in calls),2)
        self.assertEqual(sum('-30mm' in label for label in calls),2)


if __name__=='__main__':
    unittest.main(verbosity=2)
