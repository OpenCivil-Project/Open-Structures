"""Contain native OpenSees preview failures without blocking the Qt event loop."""

import json
import math
import os
import sys
import tempfile
from bisect import bisect_right

from PyQt6.QtCore import QEventLoop, QProcess, QProcessEnvironment, QTimer, Qt
from PyQt6.QtWidgets import QApplication, QProgressDialog


TIMEOUT_MS = 60000
BUSY_DELAY_MS = 500
MAX_DIAGNOSTICS = 6000


class MaterialPreviewError(RuntimeError):
    def __init__(self, message, details=""):
        super().__init__(message)
        self.details = str(details)[-MAX_DIAGNOSTICS:]


def reference_envelope_responses(points, histories):
    """Evaluate the full calculated reversible envelope without native execution.

    Preserve every supplied knot and the existing driver's initial (0, 0)
    sample. Outside the knot range, extend the first or last segment exactly
    as ElasticMultiLinear does rather than clamping the endpoint stress.
    """
    try:
        if len(points) < 2:
            raise ValueError("At least two envelope points are required.")
        strain_knots, stress_knots = [], []
        for point in points:
            if len(point) != 2:
                raise ValueError("Envelope points must contain strain and stress.")
            strain, stress = float(point[0]), float(point[1])
            if not math.isfinite(strain) or not math.isfinite(stress):
                raise ValueError("Envelope points must be finite.")
            if strain_knots and strain <= strain_knots[-1]:
                raise ValueError("Envelope strain coordinates must be ordered and distinct.")
            strain_knots.append(strain)
            stress_knots.append(stress)
        if not histories:
            raise ValueError("At least one preview strain history is required.")
        results = []
        for history in histories:
            if not history:
                raise ValueError("The preview strain history is empty.")
            targets = [float(value) for value in history]
            if not all(math.isfinite(value) for value in targets):
                raise ValueError("The preview strain history must contain finite values.")
            strains, stresses = [0.], [0.]
            for strain in targets[1:]:
                knot = bisect_right(strain_knots, strain) - 1
                if knot >= 0 and strain == strain_knots[knot]:
                    strains.append(strain)
                    stresses.append(stress_knots[knot])
                    continue
                index = max(0, min(knot, len(points) - 2))
                x0, x1 = strain_knots[index], strain_knots[index + 1]
                y0, y1 = stress_knots[index], stress_knots[index + 1]
                slope = (y1 - y0) / (x1 - x0)
                stress = y0 + slope * (strain - x0)
                if not math.isfinite(stress):
                    raise ValueError("The reference envelope produced non-finite stress.")
                strains.append(strain)
                stresses.append(stress)
            results.append((strains, stresses, True))
        return results
    except (ValueError, TypeError, OverflowError, ZeroDivisionError) as exc:
        raise MaterialPreviewError("The calculated reference envelope is invalid.", str(exc)) from exc


def _preview_command(payload_path, result_path):
    if getattr(sys, "frozen", False):
        return sys.executable, ["--run-material-preview", payload_path, result_path]
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "material_preview_process.py")
    return sys.executable, ["-B", "-u", script, payload_path, result_path]


def _read_results(path, expected):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            response = json.load(handle)
        if not isinstance(response, dict) or not isinstance(response.get("ok"), bool):
            raise ValueError("Missing result status")
        if not response["ok"]:
            error = str(response.get("error") or "OpenSees could not calculate this material response.")
            if "non-finite" in error:
                message = "OpenSees returned non-finite strain or stress. Check this material's parameters."
            elif response.get("error_type") in ("ImportError", "ModuleNotFoundError", "OSError"):
                message = "OpenSees could not load for the material preview."
            else:
                message = "OpenSees could not calculate this material response."
            raise MaterialPreviewError(message, error)
        results = response["results"]
        if not isinstance(results, list) or len(results) != expected:
            raise ValueError("Unexpected history count")
        decoded = []
        for result in results:
            strain, stress, converged = result["strain"], result["stress"], result["converged"]
            if (not isinstance(strain, list) or not isinstance(stress, list) or not strain
                    or len(strain) != len(stress) or not isinstance(converged, bool)):
                raise ValueError("Incomplete material response")
            if not all(type(value) in (int, float) and math.isfinite(value)
                       for values in (strain, stress) for value in values):
                raise ValueError("Non-finite material response")
            decoded.append((strain, stress, converged))
        return decoded
    except MaterialPreviewError:
        raise
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        raise MaterialPreviewError("The material preview returned an invalid response.", str(exc)) from exc


def run_material_preview(kind, name, ctx, user, histories, rupture=False, parent=None):
    """Return one (strain, stress, converged) tuple per unchanged strain history.

    QProcess and a nested event loop keep repainting and Cancel available during
    this short modal operation. The UI process never loads native OpenSees.
    """
    if QApplication.instance() is None:
        raise MaterialPreviewError("The material preview requires an active application.")
    payload = {"kind": kind, "name": name, "ctx": ctx, "user": user,
               "histories": histories, "rupture": bool(rupture)}
    if not isinstance(histories, (list, tuple)) or not histories:
        raise MaterialPreviewError("No strain history was supplied for the material preview.")
    with tempfile.TemporaryDirectory(prefix="oc_material_preview_") as folder:
        payload_path = os.path.join(folder, "request.json")
        result_path = os.path.join(folder, "response.json")
        try:
            with open(payload_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise MaterialPreviewError("The material preview inputs are invalid.", str(exc)) from exc

        process = QProcess()
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("PYTHONIOENCODING", "utf-8")
        environment.insert("PYTHONUNBUFFERED", "1")
        process.setProcessEnvironment(environment)
        loop = QEventLoop()
        timeout = QTimer()
        timeout.setSingleShot(True)
        state = {"error": None, "diagnostics": "", "exit_code": None, "exit_status": None, "done": False}
        progress = QProgressDialog("Calculating material response…", "Cancel", 0, 0, parent)
        progress.setWindowTitle("Material Preview")
        progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        progress.setMinimumDuration(BUSY_DELAY_MS)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setValue(0)

        def drain():
            data = bytes(process.readAllStandardOutput()).decode("utf-8", errors="replace")
            state["diagnostics"] = (state["diagnostics"] + data)[-MAX_DIAGNOSTICS:]

        def finished(code, status):
            drain()
            state["exit_code"], state["exit_status"] = code, status
            state["done"] = True
            loop.quit()

        def error(error_code):
            if error_code == QProcess.ProcessError.FailedToStart:
                state["error"] = MaterialPreviewError("The material preview process could not start.", process.errorString())
                loop.quit()

        def stop(message):
            if state["done"] or state["error"] is not None:
                return
            state["error"] = MaterialPreviewError(message)
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
            else:
                loop.quit()

        process.readyReadStandardOutput.connect(drain)
        process.finished.connect(finished)
        process.errorOccurred.connect(error)
        progress.canceled.connect(lambda: stop("Material preview cancelled."))
        timeout.timeout.connect(lambda: stop("The material preview timed out."))
        application = QApplication.instance()
        quit_handler = lambda: stop("Material preview cancelled.")
        application.aboutToQuit.connect(quit_handler)
        parent_enabled = parent.isEnabled() if parent is not None else None
        try:
            # The delayed busy popup leaves a short interval before modality is
            # visible; disable this editor immediately to prevent a second run.
            if parent is not None:
                parent.setEnabled(False)
                progress.setEnabled(True)
            executable, arguments = _preview_command(payload_path, result_path)
            # Start inside the loop so even an immediate FailedToStart event
            # cannot arrive before the loop is ready to receive quit().
            QTimer.singleShot(0, lambda: process.start(executable, arguments))
            timeout.start(TIMEOUT_MS)
            loop.exec()
        finally:
            timeout.stop()
            state["done"] = True
            progress.close()
            application.aboutToQuit.disconnect(quit_handler)
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
                process.waitForFinished(1000)
            drain()
            progress.deleteLater()
            if parent is not None:
                try:
                    parent.setEnabled(parent_enabled)
                except RuntimeError:
                    pass  # The owner can be destroyed during application shutdown.
        if state["error"] is not None:
            state["error"].details = (state["error"].details + "\n" + state["diagnostics"])[-MAX_DIAGNOSTICS:]
            raise state["error"]
        if state["exit_status"] != QProcess.ExitStatus.NormalExit or state["exit_code"] != 0:
            raise MaterialPreviewError(
                "OpenSees stopped unexpectedly while calculating this material response.",
                f"Exit code: {state['exit_code']}\n{state['diagnostics']}")
        try:
            return _read_results(result_path, len(histories))
        except MaterialPreviewError as exc:
            exc.details = (exc.details + "\n" + state["diagnostics"])[-MAX_DIAGNOSTICS:]
            raise
