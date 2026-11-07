"""Accepted snapshots retain equal histories without duplicate point dictionaries."""

from copy import deepcopy
import sys
import unittest

import numpy as np

from core.solver.solid_elements.material_batch import MaterialPointData
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.viscous_concrete import (
    ViscoConcreteDamage3D, attempt_path_increment,
)
from test_solid_lazy import assert_tree_equal, coordinates, materials


def retained_bytes(value, seen=None):
    """Count unique retained Python objects and owned NumPy buffers."""
    seen = set() if seen is None else seen
    if id(value) in seen:
        return 0
    seen.add(id(value))
    total = sys.getsizeof(value)
    if isinstance(value, np.ndarray):
        if not value.flags.owndata and value.base is not None:
            total += retained_bytes(value.base, seen)
    elif isinstance(value, dict):
        total += sum(retained_bytes(key, seen) + retained_bytes(item, seen)
                     for key, item in value.items())
    elif isinstance(value, (tuple, list)):
        total += sum(retained_bytes(item, seen) for item in value)
    elif hasattr(value, "__dict__"):
        total += retained_bytes(vars(value), seen)
    return total


def viscous_trial():
    element = NonlinearTet10(coordinates(),
        ViscoConcreteDamage3D(32e9, .2, 3e6, 28e6, 100., 15000., 1e-3), "keast14")
    displacement = (coordinates() @ np.diag([2.6e-4, 4e-5, -6e-5])).ravel()
    with attempt_path_increment(.002):
        return element, element.evaluate_batch_trial(displacement)


class SnapshotCompactionTests(unittest.TestCase):
    def test_committing_equal_states_does_not_inflate_retained_history(self):
        element, response = viscous_trial()
        unread_history = [response.record_snapshot() for _ in range(12)]
        unread_bytes = retained_bytes(unread_history)
        expected_states = deepcopy(response.trial_states)
        element.commit(response)
        committed_history = [element.committed_response.record_snapshot() for _ in range(12)]
        self.assertLessEqual(retained_bytes(committed_history), unread_bytes * 1.10)
        expected_record = element.result_record(17, unread_history[0])
        snapshot = committed_history[0]
        self.assertIsNone(snapshot.stiffness)
        self.assertIsNone(snapshot.internal_force)
        assert_tree_equal(self, snapshot.trial_states, expected_states)
        assert_tree_equal(self, element.result_record(17, snapshot), expected_record)
        response.trial_states[0]["kappa_t"] += 1.
        response._state_source.state["kappa_t"][0] += 2.
        response.integration_points[0]["stress"][0] += 3.
        assert_tree_equal(self, snapshot.trial_states, expected_states)
        assert_tree_equal(self, element.result_record(17, snapshot), expected_record)

    def test_mutated_trial_states_keep_their_values_separate_from_export(self):
        element, response = viscous_trial()
        expected_record = element.result_record(18, response)
        response.trial_states[0]["kappa_t"] += 1.
        expected_states = deepcopy(response.trial_states)
        snapshot = response.record_snapshot()
        response.trial_states[0]["kappa_t"] += 2.
        assert_tree_equal(self, snapshot.trial_states, expected_states)
        assert_tree_equal(self, element.result_record(18, snapshot), expected_record)

    def test_scalar_signed_zero_type_and_field_order_are_preserved(self):
        for mutation in ("signed_zero", "type", "order", "extra"):
            with self.subTest(mutation=mutation):
                _, response = viscous_trial()
                row = response.trial_states[0]
                self.assertEqual(row["compression_damage"], 0.)
                if mutation == "signed_zero":
                    row["compression_damage"] = -0.
                elif mutation == "type":
                    row["compression_damage"] = np.float64(row["compression_damage"])
                elif mutation == "order":
                    first = next(iter(row))
                    row[first] = row.pop(first)
                else:
                    row["custom_history"] = [1., 2.]
                expected = deepcopy(row)
                actual = response.record_snapshot().trial_states[0]
                self.assertEqual(list(actual), list(expected))
                self.assertIs(type(actual["compression_damage"]), type(expected["compression_damage"]))
                if mutation == "signed_zero":
                    self.assertEqual(actual["compression_damage"].hex(), (-0.).hex())
                assert_tree_equal(self, actual, expected)

    def test_array_dtype_and_signed_zero_survive_snapshot_and_source_edits(self):
        for mutation in ("equal", "dtype", "signed_zero"):
            with self.subTest(mutation=mutation):
                element = NonlinearTet10(coordinates(), materials()[2], "keast14")
                response = element.evaluate_batch_trial(np.zeros(30))
                row = response.trial_states[0]
                if mutation == "dtype":
                    row["plastic_strain"] = row["plastic_strain"].astype(np.float32)
                elif mutation == "signed_zero":
                    row["plastic_strain"][0] = -0.
                expected = row["plastic_strain"].copy()
                snapshot = response.record_snapshot()
                row["plastic_strain"][:] = 1.
                actual = snapshot.trial_states[0]["plastic_strain"]
                self.assertEqual(actual.dtype, expected.dtype)
                self.assertEqual(actual.shape, expected.shape)
                self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_public_setter_and_custom_point_source_retain_copy_contract(self):
        _, response = viscous_trial()
        replacement = deepcopy(response.trial_states)
        replacement[0]["custom_history"] = {"value": 7.}
        response.trial_states = replacement
        snapshot = response.record_snapshot()
        replacement[0]["custom_history"]["value"] = 8.
        self.assertEqual(snapshot.trial_states[0]["custom_history"]["value"], 7.)

        class CustomPointData(MaterialPointData):
            def state_dicts(self):
                rows = super().state_dicts()
                rows[0]["custom_history"] = 9.
                return rows

        _, response = viscous_trial()
        original = response._state_source
        custom = CustomPointData(original.state, original.outputs, original._count)
        response._state_source = custom
        response._record_data["record_states"] = custom
        response._record_data["outputs"] = custom
        expected = deepcopy(response.trial_states)
        snapshot = response.record_snapshot()
        response.trial_states[0]["custom_history"] = 10.
        assert_tree_equal(self, snapshot.trial_states, expected)

    def test_exact_point_source_conversion_failures_keep_deepcopy_behavior(self):
        class CustomConversionError(Exception):
            pass

        class ConversionFailure:
            def __init__(self, exception):
                self.exception = exception

            def __getitem__(self, index):
                raise self.exception("Unsupported state conversion")

        for exception in (OverflowError, CustomConversionError):
            with self.subTest(exception=exception.__name__):
                element, response = viscous_trial()
                expected_states = deepcopy(response.trial_states)
                expected_record = element.result_record(19, response)
                source = response._state_source
                self.assertIs(type(source), MaterialPointData)
                source.state["kappa_t"] = ConversionFailure(exception)
                snapshot = response.record_snapshot()
                assert_tree_equal(self, snapshot.trial_states, expected_states)
                assert_tree_equal(self, element.result_record(19, snapshot), expected_record)
                self.assertIsNot(snapshot._state_source.state["kappa_t"], source.state["kappa_t"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
