"""Actual desktop worker/subprocess routing for native Tet10 files.

These tests exercise the ordinary Run path, including persisted displacement,
nonzero reactions, material damage and embedded-steel response. Native cases
must not call or clean up the frame analysis pipeline.
"""

import contextlib
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication

from app.solver_worker import SolverWorker


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "validation/solid_nonlinear/rc_tension_patch.mf"
# Retain a widget-capable application for subsequent viewer tests in the same
# unittest interpreter. A QCoreApplication would make their QWidget creation
# abort the process even though these routing tests passed in isolation.
_APPLICATION = None


class NativeSolidDesktopRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global _APPLICATION
        _APPLICATION = QApplication.instance() or QApplication([])
        if not isinstance(_APPLICATION, QApplication):
            raise RuntimeError("Solid GUI routing requires a widget-capable QApplication")
        cls.app = _APPLICATION

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.input_path = self.directory / "native.mf"
        shutil.copyfile(EXAMPLE, self.input_path)
        self.output_path = self.directory / "native_RC_TENSION_PATCH_results.json"

    def _worker(self, case_type="Nonlinear Static", case_name="RC_TENSION_PATCH"):
        worker = SolverWorker(str(self.input_path), str(self.output_path), case_type, case_name)
        finished, progress = [], []
        worker.signal_finished.connect(lambda ok, message: finished.append((ok, message)))
        worker.signal_progress.connect(lambda message, percent: progress.append((message, percent)))
        with contextlib.redirect_stdout(io.StringIO()):
            worker.run()
        self.assertEqual(len(finished), 1)
        return worker, finished[0], progress

    def _assert_nonlinear_result(self):
        data = json.loads(self.output_path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], {"name": "opencivil.solid_result", "version": 1})
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["info"]["engine"], "native-solid")
        self.assertEqual(data["info"]["case_name"], "RC_TENSION_PATCH")
        self.assertEqual(len(data["elements"]), 6)
        self.assertEqual(len(data["stress_results"]), 6)
        self.assertEqual(len(data["steps"]), 5)
        u, reaction = np.asarray(data["U_full"]), np.asarray(data["reactions"])
        self.assertTrue(np.all(np.isfinite(u)))
        self.assertTrue(np.all(np.isfinite(reaction)))
        self.assertAlmostEqual(float(u[0::3].max()), .0008, places=13)
        self.assertGreater(float(np.linalg.norm(reaction)), 1000.)
        self.assertGreater(max(p["tensile_damage"] for e in data["stress_results"]
                               for p in e["integration_points"]), .99)
        self.assertTrue(data["reinforcement_results"])
        for step in data["steps"]:
            self.assertLessEqual(step["residual_norm"], step["force_tolerance"])
        # No counterfeit frame member forces or six-DOF displacement dict.
        self.assertNotIn("element_forces", data)
        return data

    def test_worker_runs_actual_native_patch_before_frame_cleanup(self):
        sentinel = self.directory / "native_OLD_results.json"
        sentinel.write_text('{"preserve":true}')
        with patch("app.solver_worker.run_linear_static_analysis") as linear, \
                patch("app.solver_worker.run_nonlinear_analysis") as frame_nonlinear, \
                patch("app.solver_worker.purge_old_project_files") as purge:
            worker, finished, progress = self._worker()
        self.assertTrue(finished[0], finished[1])
        linear.assert_not_called()
        frame_nonlinear.assert_not_called()
        purge.assert_not_called()
        self.assertTrue(sentinel.exists())
        self.assertEqual(worker.analysis_domain, "solid")
        self.assertEqual(worker.result_paths, [str(self.output_path)])
        self.assertTrue(any("accepted factor" in message for message, _ in progress))
        self._assert_nonlinear_result()

    def test_worker_linear_case_is_elastic_solid_with_prescribed_displacement(self):
        raw = json.loads(self.input_path.read_text())
        raw["load_cases"][0]["type"] = "Linear Static"
        self.input_path.write_text(json.dumps(raw))
        worker, finished, _ = self._worker(case_type="Linear Static")
        self.assertTrue(finished[0], finished[1])
        data = json.loads(self.output_path.read_text())
        self.assertEqual(data["analysis"]["nonlinearity"], "none")
        self.assertEqual(data["info"]["type"], "Linear Solid")
        self.assertEqual(len(data["steps"]), 1)
        self.assertAlmostEqual(max(data["U_full"]), .0008, places=13)
        for element in data["stress_results"]:
            for point in element["integration_points"]:
                self.assertAlmostEqual(point["stress"][0], 30e9 * .004, delta=.01)
                self.assertNotIn("tensile_damage", point)

    def test_native_unsupported_case_fails_without_frame_solver(self):
        raw = json.loads(self.input_path.read_text())
        raw["load_cases"][0]["type"] = "Modal"
        self.input_path.write_text(json.dumps(raw))
        with patch("app.solver_worker.run_modal_analysis") as modal:
            worker, finished, _ = self._worker(case_type="Modal")
        self.assertFalse(finished[0])
        self.assertIn("does not support", finished[1])
        modal.assert_not_called()
        data = json.loads(self.output_path.read_text())
        self.assertEqual(data["status"], "FAILED")
        self.assertFalse(data["analysis"]["converged"])

    def test_native_invalid_material_is_failure_not_zero_load_success(self):
        raw = json.loads(self.input_path.read_text())
        raw["materials"][0]["solid_material"]["ft"] = -1.
        self.input_path.write_text(json.dumps(raw))
        worker, finished, _ = self._worker()
        self.assertFalse(finished[0])
        data = json.loads(self.output_path.read_text())
        self.assertEqual(data["status"], "FAILED")
        self.assertIn("Concrete tensile strength", data["error"]["message"])
        self.assertEqual(data["convergence"]["accepted_steps"], 0)

    def test_native_batch_solves_static_case_using_solid_schema(self):
        worker, finished, _ = self._worker(case_type="Batch Run", case_name="ALL")
        self.assertTrue(finished[0], finished[1])
        self.assertFalse(worker.batch_case_failures)
        self._assert_nonlinear_result()

    def test_native_unloaded_orphan_model_is_not_false_zero_convergence(self):
        raw = json.loads(self.input_path.read_text())
        raw["solid_prescribed_displacements"] = []
        for node in raw["nodes"]:
            node["restraints"] = [False] * 6
        self.input_path.write_text(json.dumps(raw))
        worker, finished, _ = self._worker()
        self.assertFalse(finished[0])
        data = json.loads(self.output_path.read_text())
        self.assertEqual(data["status"], "FAILED")
        self.assertEqual(data["convergence"]["accepted_steps"], 0)
        self.assertTrue("rank" in data["error"]["message"] or "Singular" in data["error"]["message"])

    def test_native_mixed_domain_connectivity_is_rejected(self):
        for key in ("elements", "area_elements", "slabs", "cables", "links", "tendons"):
            with self.subTest(domain=key):
                raw = json.loads(EXAMPLE.read_text())
                raw[key] = [{"id": 999}]
                self.input_path.write_text(json.dumps(raw))
                worker, finished, _ = self._worker()
                self.assertFalse(finished[0])
                self.assertIn("Coupled", finished[1])

    def test_frame_file_retains_existing_engine_and_cleanup_route(self):
        self.input_path.write_text(json.dumps({"nodes": [], "elements": [], "load_cases": [], "solid_elements": []}))
        with patch("app.solver_worker.run_linear_static_analysis", return_value=True) as linear, \
                patch("app.solver_worker.purge_old_project_files") as purge:
            worker, finished, _ = self._worker(case_type="Linear Static", case_name="DEAD")
        self.assertTrue(finished[0])
        self.assertEqual(worker.analysis_domain, "frame")
        purge.assert_called_once_with(str(self.input_path))
        linear.assert_called_once()

    def test_actual_solver_subprocess_writes_finite_native_solid_result(self):
        payload, channel = self.directory / "payload.json", self.directory / "channel.log"
        payload.write_text(json.dumps({"input_path": str(self.input_path),
                                       "output_path": str(self.output_path),
                                       "case_type": "Nonlinear Static", "case_name": "RC_TENSION_PATCH"}))
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
        completed = subprocess.run([sys.executable, "-u", str(ROOT / "app/solver_process.py"),
                                    str(payload), str(channel)], cwd=ROOT, env=env,
                                   capture_output=True, text=True, encoding="utf-8", timeout=90)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        messages = [json.loads(line) for line in channel.read_text(encoding="utf-8").splitlines()]
        final = messages[-1]
        self.assertTrue(final["ok"], final["msg"])
        self.assertEqual(final["analysis_domain"], "solid")
        self.assertEqual(final["result_schema"]["name"], "opencivil.solid_result")
        self.assertEqual(final["result_paths"], [str(self.output_path)])
        self.assertTrue(any("accepted factor" in str(message.get("items")) for message in messages))
        self._assert_nonlinear_result()

    def test_actual_process_runner_propagates_native_result_domain(self):
        from app.solver_runner import SolverProcessRunner
        loop = QEventLoop()
        runner = SolverProcessRunner(str(self.input_path), str(self.output_path),
                                     "Nonlinear Static", "RC_TENSION_PATCH")
        finished = []
        def done(ok, message):
            finished.append((ok, message))
            loop.quit()
        runner.signal_finished.connect(done)
        watchdog = QTimer()
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(loop.quit)
        watchdog.start(60000)
        runner.start()
        loop.exec()
        watchdog.stop()
        if not finished:
            runner.cancel()
            self.fail("Native solver subprocess did not finish")
        self.assertTrue(finished[0][0], finished[0][1])
        self.assertEqual(runner.analysis_domain, "solid")
        self.assertEqual(runner.result_schema["name"], "opencivil.solid_result")
        self._assert_nonlinear_result()


if __name__ == "__main__":
    unittest.main()
