"""Exercise the desktop load/save/Run/result path, not only the solid API."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SolidDesktopIntegrationTests(unittest.TestCase):
    def test_main_window_opens_saves_runs_and_displays_native_rc_patch(self):
        self._run_desktop("offscreen")

    @unittest.skipUnless(os.environ.get("OPENCIVIL_SOLID_VISUAL_SMOKE") == "1",
                         "Native OpenGL capture is an explicitly selected visual check")
    def test_native_windows_opengl_capture(self):
        self._run_desktop("windows", capture=True)

    def _run_desktop(self, platform, capture=False):
        source = textwrap.dedent(r'''
            import json, os, shutil, sys, tempfile, time
            from pathlib import Path
            from unittest.mock import patch
            from PyQt6.QtCore import QCoreApplication, QEvent
            from PyQt6.QtWidgets import QApplication, QMessageBox
            repo = Path.cwd()
            sys.path.insert(0, str(repo / "app"))
            app = QApplication([])
            from app.main import MainWindow
            from app.dialogs.solid_analysis_dialog import SolidAnalysisDialog
            saved_stdout, saved_stderr = sys.stdout, sys.stderr
            with tempfile.TemporaryDirectory() as tmp:
                model_path = Path(tmp) / "rc_tension_patch.mf"
                shutil.copyfile(repo / "validation/solid_nonlinear/rc_tension_patch.mf", model_path)
                def fail_dialog(*args, **kwargs):
                    raise AssertionError("Unexpected failure dialog: " + str(args[2:]))
                with patch("pathlib.Path.home", return_value=Path(tmp)), \
                     patch.object(QMessageBox, "critical", side_effect=fail_dialog), \
                     patch.object(QMessageBox, "warning", side_effect=fail_dialog):
                    window = MainWindow()
                    window.resize(1100, 760)
                    if os.environ.get("OC_CAPTURE") == "1":
                        window.show()
                        for _ in range(20):
                            app.processEvents()
                            time.sleep(.03)
                    window.on_open_model(str(model_path))
                    assert len(window.model.solid_elements) == 6
                    assert list(window.model.load_cases) == ["RC_TENSION_PATCH"]
                    assert window.canvas._solid_surface_geometry.faces.shape == (48, 3)
                    # The dedicated solid dialog must neither invent DEAD nor
                    # retain a global stdout reference to a disposable Qt widget.
                    terminal_stdout = sys.stdout
                    dialog = SolidAnalysisDialog(window)
                    assert sys.stdout is terminal_stdout
                    assert dialog.cmb_cases.currentText() == "RC_TENSION_PATCH"
                    dialog.accept()
                    dialog.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    assert sys.stdout is terminal_stdout
                    if os.environ.get("OC_CAPTURE") == "1":
                        for _ in range(20):
                            app.processEvents()
                            time.sleep(.03)
                        assert window.canvas.context().isValid(), "No native OpenGL context"
                        assert window.grab().save(str(repo / ".agent/rc_tension_model.png"))
                    # This is the exact normal Run workflow: atomic model save,
                    # solver process, completion handler, and results display.
                    window.start_analysis_sequence("RC_TENSION_PATCH", show_log=False)
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        app.processEvents()
                        worker = getattr(window, "worker", None)
                        if worker is not None and not worker.isRunning():
                            for _ in range(10):
                                app.processEvents()
                                time.sleep(.01)
                            break
                        time.sleep(.02)
                    else:
                        raise AssertionError("Desktop solver did not complete")
                    disk_model = json.loads(model_path.read_text(encoding="utf-8-sig"))
                    assert len(disk_model["solid_elements"]) == 6
                    assert disk_model["materials"][0]["solid_material"]["model"] == "concrete_damage"
                    assert len(disk_model["solid_prescribed_displacements"]) == 27
                    output = Path(window.solver_output_path)
                    data = json.loads(output.read_text(encoding="utf-8-sig"))
                    assert data["schema"] == {"name": "opencivil.solid_result", "version": 1}
                    assert data["status"] == "SUCCESS"
                    assert len(data["stress_results"]) == 6 and len(data["steps"]) == 5
                    assert sum(len(r["integration_points"]) for r in data["stress_results"]) == 24
                    assert abs(max(data["U_full"]) - .0008) < 1e-12
                    assert max(abs(v) for v in data["reactions"]) > 10000
                    assert window.model.has_results
                    viewer = window._solid_results_viewer
                    assert len(viewer.results) == 6 and viewer.reinforcement_results
                    assert "tensile_damage" in [viewer.combo.itemText(i) for i in range(viewer.combo.count())]
                    assert "reinforcement_stress" in [viewer.combo.itemText(i) for i in range(viewer.combo.count())]
                    if os.environ.get("OC_CAPTURE") == "1":
                        viewer.combo.setCurrentText("tensile_damage")
                        for _ in range(20):
                            app.processEvents()
                            time.sleep(.03)
                        assert viewer.gl_view.context().isValid()
                        assert viewer.grab().save(str(repo / ".agent/rc_tension_damage.png"))
                    # Reject the exact obsolete frame output that prompted this fix.
                    stale = Path(tmp) / "stale_frame_results.json"
                    stale.write_text(json.dumps({"status":"SUCCESS", "displacements": {}}))
                    assert not window._apply_result_case({"path":str(stale), "mode":"MAIN"})
                    viewer.close()
                    window.undo_stack.setClean()
                    window.close()
                    window.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    app.processEvents()
                    # A disposed solid dialog/window must not leave a stream
                    # wrapper that writes through a deleted Qt C++ object.
                    sys.stdout.write("after solid window teardown\n")
                    sys.stdout.flush()
                    sys.stdout, sys.stderr = saved_stdout, saved_stderr
            print("desktop native solid integration passed")
        ''')
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = platform
        env["OC_CAPTURE"] = "1" if capture else "0"
        result = subprocess.run([sys.executable, "-c", source], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=100)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("desktop native solid integration passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
