"""Read-only safety gates for the add-only passive completion supervisor."""
import sys
sys.dont_write_bytecode = True
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import watch_peer_campaign_completion_v2 as supervisor


class CompletionGates(unittest.TestCase):
    def owner(self, role, bounds=None):
        return {"pid": 77, "created": 10, "role": role, "range": bounds,
                "script": "approved.py", "parent": 1}

    def test_rectangle_ignores_passive_spiral_watcher_and_monitor(self):
        live = [self.owner("spiral_watcher", [254, 416]), self.owner("monitor")]
        self.assertEqual(supervisor.blockers(live, (1, 253)), [])
        self.assertEqual(supervisor.blockers(live, (254, 416)), live[:1])

    def test_upgrade_or_unknown_trial_blocks_phase(self):
        for role in ("upgrader", "trial", "controller"):
            with self.subTest(role=role):
                owner = self.owner(role)
                self.assertEqual(supervisor.blockers([owner], (1, 253)), [owner])
                self.assertEqual(supervisor.blockers([owner], (254, 416)), [owner])

    def test_same_phase_trial_controller_are_required_to_exit(self):
        rectangle = self.owner("trial", [253, 253])
        spiral = self.owner("controller", [254, 416])
        self.assertEqual(supervisor.blockers([rectangle, spiral], (1, 253)), [rectangle])
        self.assertEqual(supervisor.blockers([rectangle, spiral], (254, 416)), [spiral])

    def test_wrong_runtime_is_never_owned(self):
        identity = SimpleNamespace(image=supervisor.PEER / "python.exe")
        with patch.object(supervisor, "command_arguments", side_effect=AssertionError("should not inspect")):
            self.assertIsNone(supervisor.process_fields(identity, {}, {}))

    def test_approved_range_fields_omit_other_arguments(self):
        identity = SimpleNamespace(image=supervisor.RUNTIME, pid=77, created=123)
        arguments = [str(supervisor.RUNTIME), "-B", str(supervisor.PEER / "run_peer_unattended_controller_v7.py"),
                     "--start", "254", "--end", "416", "--irrelevant", "private value"]
        with patch.object(supervisor, "command_arguments", return_value=arguments):
            fields = supervisor.process_fields(identity, {77: {"parent": 1}}, {})
        self.assertEqual(fields["range"], [254, 416])
        self.assertEqual(fields["created"], 123)
        self.assertNotIn("private value", str(fields))
        self.assertEqual(set(fields), {"pid", "created", "script", "range", "role", "parent"})

    def test_unapproved_script_is_not_owned(self):
        identity = SimpleNamespace(image=supervisor.RUNTIME, pid=77, created=123)
        arguments = [str(supervisor.RUNTIME), "-B", str(supervisor.PEER / "unrelated.py")]
        with patch.object(supervisor, "command_arguments", return_value=arguments):
            self.assertIsNone(supervisor.process_fields(identity, {77: {"parent": 1}}, {}))

    def test_catchup_driver_identity_has_exact_phase(self):
        identity = SimpleNamespace(image=supervisor.RUNTIME, pid=77, created=123)
        arguments = [str(supervisor.RUNTIME), "-B", str(supervisor.HERE), "--catchup-driver",
                     "--start", "1", "--end", "253"]
        with patch.object(supervisor, "command_arguments", return_value=arguments):
            fields = supervisor.process_fields(identity, {77: {"parent": 1}}, {})
        self.assertEqual(fields["role"], "controller")
        self.assertEqual(fields["range"], [1, 253])

    def test_invalid_budget_evidence_is_rejected(self):
        for value in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                supervisor.number(value)


if __name__ == "__main__":
    unittest.main()
