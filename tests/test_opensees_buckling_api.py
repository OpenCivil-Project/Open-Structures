"""The scripting API must dispatch the selected buckling case and propagate failure."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.api import engine


class OpenSeesBucklingApiTests(unittest.TestCase):
    def test_selected_case_and_saved_snapshot_reach_the_opensees_backend(self):
        with tempfile.TemporaryDirectory(prefix="buckling-api-") as directory:
            path = Path(directory) / "script.mf"
            snapshot = {"info": {"analysis_engine": "opensees"},
                        "load_cases": [{"name": "Stability", "type": "Buckling", "loads": [["P", 2.0]]}]}
            model = SimpleNamespace(name="script", analysis_engine="opensees",
                                    active_project_dir=directory, active_model_path=str(path),
                                    load_cases={"Stability": SimpleNamespace(case_type="Buckling")})

            def save_snapshot(saved):
                self.assertIs(saved, model)
                path.write_text(json.dumps(snapshot), encoding="utf-8")

            with patch.object(engine, "_active_model", model), \
                 patch.object(engine, "_save_project_model", side_effect=save_snapshot) as save, \
                 patch("core.opensees_port.os_buckling.run_opensees_buckling", return_value=True) as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                engine.solve("Stability")
            save.assert_called_once_with(model)
            run.assert_called_once_with(snapshot, str(Path(directory) / "script_Stability_results.json"), "Stability")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), snapshot)

    def test_backend_failure_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory(prefix="buckling-api-failure-") as directory:
            path = Path(directory) / "script.mf"
            path.write_text("{}", encoding="utf-8")
            model = SimpleNamespace(name="script", analysis_engine="opensees",
                                    active_project_dir=directory, active_model_path=str(path),
                                    load_cases={"Stability": SimpleNamespace(case_type="Buckling")})
            output = io.StringIO()
            with patch.object(engine, "_active_model", model), patch.object(engine, "_save_project_model"), \
                 patch("core.opensees_port.os_buckling.run_opensees_buckling", side_effect=RuntimeError("unstable")), \
                 contextlib.redirect_stdout(output):
                with self.assertRaisesRegex(RuntimeError, "unstable"):
                    engine.solve("Stability")
            self.assertNotIn("results saved", output.getvalue())


if __name__ == "__main__":
    unittest.main()
