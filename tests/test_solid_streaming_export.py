"""Atomic export keeps complete recovery histories without eager cache growth."""

from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from core.solver.solid_elements import solid_result_io
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidResult
from core.solver.solid_elements.result_snapshots import (
    DeferredList, DeferredRecords, SnapshotStep, element_snapshots,
)
from core.solver.solid_elements.viscous_concrete import (
    ViscoConcreteDamage3D, attempt_path_increment,
)
from test_solid_lazy import coordinates
from test_solid_results import fixture, phase_fixture
from test_solid_snapshot_compaction import retained_bytes


def legacy_writer(stream, payload):
    stream.write(json.dumps(solid_result_io._json_value(payload),
        ensure_ascii=False, allow_nan=False, separators=(",", ":")))


def native_fixture(count=12):
    dm, _ = fixture()
    coords = coordinates()
    material = ViscoConcreteDamage3D(32e9, .2, 3e6, 28e6, 100., 15000., 1e-3)
    element = NonlinearTet10(coords, material, "keast14")
    dm.elements[0].update(coords=coords, material=material)
    for node, point in zip(dm.nodes, coords):
        node["coords"] = point
    steps = []
    for index in range(count):
        factor = (index + 1) / count
        displacement = (coords @ np.diag([2.6e-4, 4e-5, -6e-5]) * factor).ravel()
        with attempt_path_increment(.002):
            element.commit(element.evaluate_batch_trial(displacement))
        records = element_snapshots([element], [1])
        steps.append(SnapshotStep(dict(load_factor=factor, path_factor=factor,
            control_displacement=float(displacement[0]), iterations=3,
            residual_norm=1e-8, residual_history=[.1, 1e-8],
            displacements=DeferredList(displacement), reactions=DeferredList(np.zeros(30)),
            element_results=records.fork(), reinforcement_results=DeferredRecords([]))))
    result = NonlinearSolidResult(displacement, np.zeros(30), records, DeferredRecords([]),
        steps, False, factor, np.arange(30.), factor, float(displacement[0]),
        dict(node_ids=np.arange(10)), "incomplete")
    result.accepted_step_count = count
    return dm, result


class StreamingExportTests(unittest.TestCase):
    def assert_byte_agreement(self, factory, metadata=None):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            dm, result = factory()
            solid_result_io.save_result(directory / "streamed.json", dm, result, metadata)
            dm, result = factory()
            with patch.object(solid_result_io, "_write_result_payload", side_effect=legacy_writer):
                solid_result_io.save_result(directory / "legacy.json", dm, result, metadata)
            self.assertEqual((directory / "streamed.json").read_bytes(),
                             (directory / "legacy.json").read_bytes())

    def test_ordinary_and_phase_json_are_byte_identical_to_legacy(self):
        @dataclass
        class MetadataRow:
            negative_zero: float
            values: np.ndarray

        metadata = {"unicode": "béton λ", "collision": {1: "first", "1": "last"},
                    "data": MetadataRow(-0., np.array([np.int64(2), np.float64(.3)]))}
        self.assert_byte_agreement(fixture, metadata)
        self.assert_byte_agreement(phase_fixture, metadata)

    def test_complete_native_recovery_states_are_byte_identical(self):
        self.assert_byte_agreement(native_fixture, {"termination_reason": "stopped"})

    def test_export_does_not_format_or_cache_unselected_native_histories(self):
        dm, result = native_fixture()
        deferred = [dict.__getitem__(step, "element_results") for step in result.steps]
        arrays = [dict.__getitem__(step, "displacements") for step in result.steps]
        # Count the retained numerical wrappers directly, avoiding the public
        # SnapshotStep.items hook that itself resolves deferred values.
        retained_before = retained_bytes((deferred[:-1], arrays[:-1]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "partial.json"
            solid_result_io.save_result(path, dm, result)
            payload = solid_result_io.load_result(path)
        self.assertEqual(payload["accepted_step_count"], 12)
        self.assertEqual(payload["convergence"]["saved_steps"], 12)
        self.assertEqual(len(payload["steps"]), 12)
        self.assertTrue(all(len(step["element_results"][0]["integration_points"]) == 14
                            for step in payload["steps"]))
        self.assertTrue(all(record.value is None for record in deferred))
        self.assertTrue(all(array.value is None for array in arrays))
        # The final root record is needed for analysis/classification. Earlier
        # accepted states must retain only their original numerical payloads.
        self.assertTrue(all(response._integration_points is None
            for records in deferred[:-1] for _, _, _, response in records.entries))
        self.assertEqual(retained_bytes((deferred[:-1], arrays[:-1])), retained_before)
        self.assertTrue(all(isinstance(dict.__getitem__(step, "element_results"), DeferredRecords)
                            for step in result.steps))

    def test_already_resolved_public_history_edits_are_preserved(self):
        dm, result = native_fixture(3)
        result.steps[0]["element_results"][0]["integration_points"][0]["stress"][0] = -123.5
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "edited.json"
            solid_result_io.save_result(path, dm, result)
            payload = solid_result_io.load_result(path)
        self.assertEqual(payload["steps"][0]["element_results"][0]["integration_points"][0]["stress"][0], -123.5)

    def test_serialization_errors_preserve_existing_file_and_remove_temporary(self):
        for bad, exception in ((float("nan"), ValueError), (object(), TypeError)):
            with self.subTest(exception=exception):
                dm, result = fixture()
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "previous.json"
                    path.write_bytes(b"previous result\n")
                    with self.assertRaises(exception) as caught:
                        solid_result_io.save_result(path, dm, result, {"bad": bad})
                    with self.assertRaises(exception) as legacy:
                        json.dumps(solid_result_io._json_value({"bad": bad}),
                            ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                    self.assertEqual(str(caught.exception), str(legacy.exception))
                    self.assertEqual(path.read_bytes(), b"previous result\n")
                    self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), [path.name])

    def test_mid_write_fsync_and_replace_failures_keep_atomicity(self):
        def interrupted(stream, payload):
            stream.write('{"unfinished":')
            raise OSError("injected write failure")

        for target, failure in (("_write_result_payload", interrupted),
                                ("os.fsync", OSError("injected fsync failure")),
                                ("os.replace", OSError("injected replace failure"))):
            with self.subTest(target=target):
                dm, result = fixture()
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "previous.json"
                    path.write_bytes(b"previous result\n")
                    with patch("core.solver.solid_elements.solid_result_io." + target, side_effect=failure):
                        with self.assertRaises(OSError):
                            solid_result_io.save_result(path, dm, result)
                    self.assertEqual(path.read_bytes(), b"previous result\n")
                    self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), [path.name])


if __name__ == "__main__":
    unittest.main(verbosity=2)
