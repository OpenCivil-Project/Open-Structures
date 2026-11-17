"""Bounded source-screen tests: no specimen construction or structural solve."""
import copy
import csv
import unittest
from unittest.mock import patch

from validation.peer import screen_missing_longitudinal_fu as audit


class MissingFuScreenTests(unittest.TestCase):
    def test_current_reference_population_has_only_three_new_mapping_candidates(self):
        with patch.object(audit.builder, "source_gate", side_effect=AssertionError("source gate/refetch prohibited")), \
                patch.object(audit.builder, "build_model", side_effect=AssertionError("specimen construction prohibited")):
            rows = audit.screen(check_loader=False)
        reference = [row for row in rows if row["population"] == "reference_only_32"]
        self.assertEqual(len(reference), 32)
        self.assertEqual([row["specimen_id"] for row in reference if row["zero_drop_mapping_after"]], [30, 31, 32])
        self.assertEqual([row["specimen_id"] for row in reference if row["missing_fu_convention_applies"]], [30, 31, 32])
        self.assertTrue(all(not row["ordinary_loader_ready"] for row in reference))

    def test_twelve_sole_I01_sources_pass_loader_without_model_construction(self):
        with patch.object(audit.builder, "build_model", side_effect=AssertionError("specimen construction prohibited")):
            rows = audit.screen()
        strict = [row for row in rows if row["population"] == "strict_sole_I01_12"]
        self.assertEqual({row["specimen_id"] for row in strict}, audit.SOLE_I01_IDS)
        self.assertTrue(all(row["ordinary_loader_ready"] for row in strict))
        self.assertTrue(all(row["long_fu_MPa"] == 0 and row["long_fy_MPa"] > 0 for row in strict))
        self.assertTrue(all(row["strict_review_gaps_before"] == "I01" and row["strict_review_gaps_after"] == "" for row in strict))

    def test_original_FD_incompleteness_remains_visible(self):
        rows = audit.screen(check_loader=False)
        incomplete = {row["specimen_id"]: (row["original_fd_numeric_pairs"], row["original_fd_declared_pairs"])
                      for row in rows if row["original_fd_numeric_pairs"] < row["original_fd_declared_pairs"]}
        self.assertEqual(incomplete, {165: (1932, 1935), 169: (9435, 9441),
                                      170: (9438, 9441), 171: (9438, 9441)})
        for row in rows:
            if row["specimen_id"] in incomplete:
                self.assertIn("Original FD source incomplete", row["remaining_mapping_blockers"])

    def test_positive_invalid_fu_is_not_missing_and_topology_still_blocks(self):
        path = audit.ROOT / "validation/peer/Ohno and Nishioka 1984, L1 (Rectangular)/metadata.txt"
        values, lines, _ = audit.read_metadata(path)
        table = audit.builder.parse_force_displacement(path.with_name("force_displacement.txt"))
        self.assertEqual(lines["long_fu_MPa"], 11)
        self.assertEqual(values["L_top_raw"], "3,000")
        self.assertIsNone(values["L_top_unit_declared"])
        changed = copy.deepcopy(values)
        changed["long_fu_MPa"] = changed["intermediate_fu_MPa"] = 350.
        self.assertIn("Longitudinal strength data are invalid; missing-fu convention does not apply", audit.reference_blockers(changed, table))
        changed["long_fu_MPa"] = changed["intermediate_fu_MPa"] = 0.
        changed["tie_code"] = "RI"
        self.assertTrue(any("Interlocking" in reason for reason in audit.reference_blockers(changed, table)))

    def test_saved_report_matches_fresh_source_screen(self):
        path = audit.ROOT / "docs/PEER_MISSING_FU_RESCREEN.csv"
        with path.open(encoding="utf-8", newline="") as handle:
            stored = list(csv.DictReader(handle))
        current = audit.screen()
        self.assertEqual(len(stored), 44)
        for saved, fresh in zip(stored, current):
            for key, value in fresh.items():
                self.assertEqual(saved[key], "" if value is None else str(value), (fresh["specimen_id"], key))


if __name__ == "__main__":
    unittest.main()
