"""Read-only tests of factual completion reasons without fabricated errors."""
import sys
sys.dont_write_bytecode = True
import unittest
from unittest.mock import patch
import watch_peer_campaign_completion_v3 as supervisor


class FactualCompletionReasons(unittest.TestCase):
    def test_prior_actual_failure_wins(self):
        with patch.object(supervisor, "_actual_reason_previous", return_value=("Actual failure", "queue.json")):
            self.assertEqual(supervisor.actual_reason(3, {"status": "needs_native_route"}, {}),
                             ("Actual failure", "queue.json"))

    def fallback(self, budget, report):
        with patch.object(supervisor, "_actual_reason_previous", side_effect=RuntimeError("No factual logged reason exists for nonterminal ID3")), \
             patch.object(supervisor, "manifest", return_value={3: {"folder": "example"}}), \
             patch.object(supervisor, "budget", return_value=budget):
            return supervisor.actual_reason(3, {"status": "needs_native_route"}, report)

    def test_actual_exhausted_budget_is_factual(self):
        reason, source = self.fallback({"trial_count": 25, "specimen_elapsed_seconds": 40,
                                       "remaining_trial_budget": 0, "remaining_time_seconds": 1760}, {})
        self.assertIn("25 trial slots", reason)
        self.assertEqual(source, "actual_recorded_shared_budget_evidence")

    def test_successful_catchup_reports_actual_remaining_state(self):
        reason, source = self.fallback({"trial_count": 2, "specimen_elapsed_seconds": 40,
                                       "remaining_trial_budget": 23, "remaining_time_seconds": 1760}, {"exit_code": 0})
        self.assertIn("actual exit code0", reason)
        self.assertIn("remained needs_native_route", reason)
        self.assertEqual(source, "actual_catchup_exit_and_authoritative_remaining_status")

    def test_no_actual_catchup_or_exhausted_budget_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "No actual catchup outcome"):
            self.fallback({"trial_count": 2, "specimen_elapsed_seconds": 40,
                           "remaining_trial_budget": 23, "remaining_time_seconds": 1760}, {})


if __name__ == "__main__":
    unittest.main()
