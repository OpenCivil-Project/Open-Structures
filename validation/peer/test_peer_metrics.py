"""Synthetic checks for comparison logic; no specimen data are generated."""
import unittest
from peer_metrics import compare, cycle_energy, match_targets


class MetricTests(unittest.TestCase):
    def test_chronological_reversals_and_repeated_targets(self):
        targets = [0, 1, 1, -1, 0, 1]
        actual = match_targets(targets, [0.5, 1, 0, -1, 0, 1], [5, 10, -4, -10, 3, 9])
        self.assertEqual(actual, [0, 10, 10, -10, 3, 9])

    def test_incomplete_history_rejected(self):
        with self.assertRaisesRegex(ValueError, "ended before"):
            match_targets([0, 1, -1], [0.5, 1, 0], [5, 10, 0])

    def test_wrong_branch_rejected(self):
        with self.assertRaisesRegex(ValueError, "reversed before"):
            match_targets([0, 1], [0.5, 0.4], [5, 4])

    def test_closed_energy_excludes_open_terminal_work(self):
        u = [0, 1, 0, -1, 0, 1]
        force = [1, 1, -1, -1, 1, 100]
        energy, count, work = cycle_energy(u, force)
        self.assertEqual(count, 1)
        self.assertAlmostEqual(energy, 2)
        self.assertAlmostEqual(work, 52.5)

    def test_negative_initial_direction(self):
        energy, count, _ = cycle_energy([0, -1, 0, 1, 0], [-1, -1, 1, 1, -1])
        self.assertEqual(count, 1)
        self.assertAlmostEqual(energy, 2)

    def test_energy_unavailable_on_monotonic_curve(self):
        with self.assertRaisesRegex(ValueError, "No complete closed"):
            cycle_energy([0, 1, 2], [0, 1, 2])

    def test_perfect_full_path_and_energy_match(self):
        u = [0, 1, 0, -1, 0]
        force = [0, 1, -1, -1, 0]
        result = {"info": {"failed_steps": [], "opensees_history": {"u_m": u[1:], "V_N": force[1:]}}}
        measured = compare(u, force, result, "Shear provided", 1)
        self.assertEqual(measured["curve_error"], 0)
        self.assertEqual(measured["energy_error"], 0)
        self.assertEqual(measured["coverage"], 1)

    def test_feff_uses_base_moment_over_length(self):
        u = [0, 1, 0, -1, 0]
        force = [0, 1, -1, -1, 0]
        result = {"info": {"failed_steps": [], "opensees_history": {"u_m": u[1:], "V_N": [99] * 4, "base_reaction": [[0, 0, 0, 0, -2 * value, 0] for value in force[1:]]}}}
        measured = compare(u, force, result, "Feff provided", 2)
        self.assertEqual(measured["curve_error"], 0)

    def test_early_stop_never_scored_as_full_match(self):
        with self.assertRaisesRegex(ValueError, "stopped early"):
            compare([0, 1, 0, -1, 0], [0, 1, -1, -1, 0], {"info": {"failed_steps": [{"target_index": 2}]}}, "Shear provided", 1)


if __name__ == "__main__":
    unittest.main()
