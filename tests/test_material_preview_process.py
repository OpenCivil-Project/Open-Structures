"""Material previews contain native process failures and preserve numerical output."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QProgressDialog, QWidget

from app import material_preview_process as worker
from app import material_preview_runner as runner
from core.opensees_port import os_materials as osm


ROOT = Path(__file__).resolve().parents[1]


class MaterialPreviewProcessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def context():
        return dict(fpc=-30e6, epsc0=-.002, epscu=-.006, Ec=30e9, fct=3e6, et=.0011)

    def preview(self, **kwargs):
        values = dict(kind="concrete", name="Concrete04", ctx=self.context(), user={},
                      histories=[[0., -.001, -.002, 0., .0001, 0.]])
        values.update(kwargs)
        return runner.run_material_preview(**values)

    def fake_command(self, source):
        paths = []

        def command(payload, result):
            paths.extend([payload, result])
            return sys.executable, ["-B", "-u", "-c", source, payload, result]

        return command, paths

    def test_abrupt_child_failure_is_recoverable_and_temporary_files_are_removed(self):
        command, paths = self.fake_command("import os; os._exit(9)")
        with patch.object(runner, "_preview_command", side_effect=command):
            with self.assertRaisesRegex(runner.MaterialPreviewError, "stopped unexpectedly") as error:
                self.preview()
        self.assertIn("Exit code: 9", error.exception.details)
        self.assertTrue(all(not Path(path).exists() for path in paths))

    def test_timeout_kills_child_and_removes_temporary_files(self):
        command, paths = self.fake_command("import time; time.sleep(30)")
        with patch.object(runner, "_preview_command", side_effect=command), patch.object(runner, "TIMEOUT_MS", 50):
            with self.assertRaisesRegex(runner.MaterialPreviewError, "timed out"):
                self.preview()
        self.assertTrue(all(not Path(path).exists() for path in paths))

    def test_cancel_kills_child_and_removes_temporary_files(self):
        command, paths = self.fake_command("import time; time.sleep(30)")

        def cancel():
            for dialog in QApplication.topLevelWidgets():
                if isinstance(dialog, QProgressDialog):
                    dialog.canceled.emit()

        QTimer.singleShot(50, cancel)
        with patch.object(runner, "_preview_command", side_effect=command):
            with self.assertRaisesRegex(runner.MaterialPreviewError, "cancelled"):
                self.preview()
        self.assertTrue(all(not Path(path).exists() for path in paths))

    def test_failed_start_is_recoverable(self):
        with patch.object(runner, "_preview_command", return_value=(str(ROOT / "absent-preview-executable"), [])):
            with self.assertRaisesRegex(runner.MaterialPreviewError, "could not start"):
                self.preview()

    def test_parent_disabled_during_delayed_busy_interval_and_restored_after_failure(self):
        command, _ = self.fake_command("import time,os; time.sleep(.2); os._exit(9)")
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        observed = []
        QTimer.singleShot(50, lambda: observed.append(parent.isEnabled()))
        with patch.object(runner, "_preview_command", side_effect=command):
            with self.assertRaises(runner.MaterialPreviewError):
                self.preview(parent=parent)
        self.assertEqual(observed, [False])
        self.assertTrue(parent.isEnabled())
        parent.setEnabled(False)
        with patch.object(runner, "_preview_command", side_effect=command):
            with self.assertRaises(runner.MaterialPreviewError):
                self.preview(parent=parent)
        self.assertFalse(parent.isEnabled())

    def test_malformed_missing_and_nonfinite_responses_are_rejected(self):
        sources = (
            "from pathlib import Path; import sys; Path(sys.argv[-1]).write_text('{broken')",
            "pass",
            "import json,sys; json.dump({'ok':True,'results':[{'strain':[0,1],'stress':[0,float('nan')],'converged':True}]},open(sys.argv[-1],'w'))",
        )
        for source in sources:
            with self.subTest(source=source):
                command, paths = self.fake_command(source)
                with patch.object(runner, "_preview_command", side_effect=command):
                    with self.assertRaisesRegex(runner.MaterialPreviewError, "invalid response"):
                        self.preview()
                self.assertTrue(all(not Path(path).exists() for path in paths))

    def test_diagnostics_are_bounded(self):
        command, _ = self.fake_command("import os,sys; print('x'*20000,flush=True); os._exit(4)")
        with patch.object(runner, "_preview_command", side_effect=command):
            with self.assertRaises(runner.MaterialPreviewError) as error:
                self.preview()
        self.assertLessEqual(len(error.exception.details), runner.MAX_DIAGNOSTICS)

    def test_worker_python_error_is_a_structured_recoverable_failure(self):
        with self.assertRaisesRegex(runner.MaterialPreviewError, "could not calculate") as error:
            self.preview(name="ConfinementEnvelope")
        self.assertIn("calculated reference envelope", error.exception.details)

    def test_worker_rejects_nonfinite_samples(self):
        with patch.object(osm, "run_uniaxial", return_value=([0., 1.], [0., float("nan")], True)):
            with self.assertRaisesRegex(ValueError, "non-finite"):
                worker.execute_preview(dict(kind="concrete", name="Concrete04", ctx=self.context(), user={},
                                            histories=[[0., 1.]]))

    def test_nonfinite_and_import_errors_have_specific_recoverable_messages(self):
        cases = (
            ("ValueError", "OpenSees returned non-finite strain or stress.", "non-finite strain or stress"),
            ("ImportError", "Cannot load OpenSees backend", "could not load"),
        )
        for error_type, error, expected in cases:
            with self.subTest(error_type=error_type):
                source = ("import json,sys; json.dump(" + repr(dict(ok=False, error=error, error_type=error_type))
                          + ",open(sys.argv[-1],'w'))")
                command, _ = self.fake_command(source)
                with patch.object(runner, "_preview_command", side_effect=command):
                    with self.assertRaisesRegex(runner.MaterialPreviewError, expected) as raised:
                        self.preview()
                self.assertIn(error, raised.exception.details)

    def test_rupture_emitter_keeps_original_inner_tag_and_wrapper_semantics(self):
        calls = []
        context = dict(fy=500e6, fu=600e6, Es=200e9, eu=.1)
        user = {"b": .02}
        history = [0., .001]
        ops = object()

        def emit(ops_arg, kind, name, tag, ctx, params, rupture=False, next_tag=None):
            calls.append((ops_arg, kind, name, tag, ctx, params, rupture,
                          next_tag() if next_tag is not None else None))

        def drive(emitter, strains):
            emitter(ops, 1)
            self.assertEqual(strains, history)
            return strains, [0., 200e6], True

        with patch.object(osm, "emit_material", side_effect=emit), patch.object(osm, "run_uniaxial", side_effect=drive):
            result = worker.execute_preview(dict(kind="steel", name="Steel02", ctx=context, user=user,
                                                 histories=[history], rupture=True))
        self.assertEqual(calls, [(ops, "steel", "Steel02", 11, context, user, True, 1)])
        self.assertEqual(result, [dict(strain=history, stress=[0., 200e6], converged=True)])

    def test_frozen_launch_uses_early_dispatch_flag(self):
        with patch.object(sys, "frozen", True, create=True):
            executable, arguments = runner._preview_command("request", "response")
        self.assertEqual(executable, sys.executable)
        self.assertEqual(arguments, ["--run-material-preview", "request", "response"])

    def test_parent_runner_import_does_not_load_native_opensees(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c", "import app.material_preview_runner,sys; print('openseespy.opensees' in sys.modules)"],
            cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "False")

    def test_real_concrete_d_and_envelope_responses_match_original_driver_exactly(self):
        # The direct numerical baseline is also in a child, so a backend failure
        # cannot take down the test runner or application's GUI process.
        context = self.context()
        context["envelope_points"] = [[-.01, -6e6], [-.006, -6e6], [-.002, -30e6],
                                       [0., 0.], [.0001, 3e6], [.0011, 0.]]
        histories = [osm.cyclic_history([.001, .002, .004], tension=.0002, steps_per_leg=8)[0],
                     osm.monotonic_history(.005, n=30)]
        source = """
import json, sys
from core.opensees_port import os_materials as osm
payload=json.load(open(sys.argv[-2],encoding='utf-8'))
def emit(ops,tag):
    osm.emit_material(ops,payload['kind'],payload['name'],tag,payload['ctx'],payload['user'])
results=[osm.run_uniaxial(emit,history) for history in payload['histories']]
json.dump(results,open(sys.argv[-1],'w',encoding='utf-8'),allow_nan=False)
"""
        for name in ("ConcreteD", "ConfinementEnvelope"):
            with self.subTest(name=name):
                payload = dict(kind="concrete", name=name, ctx=context, user={}, histories=histories)
                protected = copy.deepcopy(payload)
                with tempfile.TemporaryDirectory() as folder:
                    request, response = Path(folder) / "request.json", Path(folder) / "baseline.json"
                    request.write_text(json.dumps(payload), encoding="utf-8")
                    result = subprocess.run([sys.executable, "-B", "-u", "-c", source, str(request), str(response)],
                                            cwd=ROOT, capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    expected = json.loads(response.read_text(encoding="utf-8"))
                actual = runner.run_material_preview(**payload)
                self.assertEqual(actual, [tuple(values) for values in expected])
                self.assertEqual(payload, protected)

    def test_reference_envelope_keeps_all_knots_and_extrapolates_both_tails(self):
        points = [[-2., -8.], [-1., -2.], [0., 0.], [1., 3.]]
        histories = [[99., -3., -2., -1., 0., 1., 2., -.5]]
        protected = copy.deepcopy((points, histories))
        result = runner.reference_envelope_responses(points, histories)
        self.assertEqual(result, [([0., -3., -2., -1., 0., 1., 2., -.5],
                                   [0., -14., -8., -2., 0., 3., 6., -1.], True)])
        self.assertEqual((points, histories), protected)

    def test_reference_envelope_rejects_invalid_knots_histories_and_outputs(self):
        cases = (
            ([], [[0.]]),
            ([[0., 0.]], [[0.]]),
            ([[0., 0.], [0., 1.]], [[0., 1.]]),
            ([[1., 0.], [0., 1.]], [[0., 1.]]),
            ([[0., 0.], [1., float("inf")]], [[0., 1.]]),
            ([[0., 0.], [1., 1.]], [[]]),
            ([[0., 0.], [1., 1.]], [[0., float("nan")]]),
            ([[0., 0.], [1e-308, 1e308]], [[0., 1.]]),
        )
        for points, histories in cases:
            with self.subTest(points=points, histories=histories):
                with self.assertRaises(runner.MaterialPreviewError):
                    runner.reference_envelope_responses(points, histories)

    def test_full_mander_reference_matches_native_piecewise_linear_response(self):
        import numpy as np
        from core.opensees_port.os_nonlinear import concrete04_params
        from core.properties import NonlinearMaterialData

        data = NonlinearMaterialData(os_concrete_model="ConfinementEnvelope")
        context = concrete04_params({"name": "Reference", "fy": 30e6, "E": 30e9}, data, None, {})
        points = context["envelope_points"]
        self.assertEqual(len(points), 516)
        e0, ecu = abs(context["epsc0"]), abs(context["epscu"])
        top = ecu if ecu > 1.05 * e0 else 1.5 * e0
        histories = [osm.cyclic_history([.5 * e0, e0, .5 * (e0 + top), .98 * top],
                                        tension=2 * context["et"])[0],
                     osm.monotonic_history(1.25 * top)]
        actual = runner.reference_envelope_responses(points, histories)
        # Native 3.5's ElasticMultiLinear parser can crash on long point lists.
        # Query the version in a disposable process before selecting the baseline.
        version = subprocess.run([sys.executable, "-B", "-c",
                                  "import openseespy.opensees as ops; print(ops.version())"],
                                 cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(version.returncode, 0, version.stderr)
        if not version.stdout.strip().startswith("3.8"):
            self.assertTrue(all(result[2] for result in actual))
            return
        expected = runner.run_material_preview("concrete", "ConfinementEnvelope", context,
                                               context["user"], histories)
        for result, native in zip(actual, expected):
            self.assertEqual(result[0], native[0])
            np.testing.assert_allclose(result[1], native[1], rtol=1e-14, atol=1e-8)
            self.assertEqual(result[2], native[2])


if __name__ == "__main__":
    unittest.main()
