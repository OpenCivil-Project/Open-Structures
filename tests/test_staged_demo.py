"""Staged examples must load and draw through the normal desktop Open path."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from core.model import StructuralModel
from core.staged_analysis import validate_staged_case
from examples.staged_springs import build_model
from tests import test_startup_window


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "Example_Project/Staged_Three_Story_Demo/Staged_Three_Story_Demo.mf"


class StagedDemoTests(unittest.TestCase):
    def load(self, path):
        model = StructuralModel("Example check")
        with contextlib.redirect_stdout(io.StringIO()):
            model.load_from_file(str(path))
        return model

    def test_three_story_demo_has_drawable_grids_and_valid_sequence(self):
        model = self.load(DEMO)
        self.assertEqual(model.grid.x_grids, [0., 3., 6.])
        self.assertEqual(model.grid.y_grids, [0., 2., 4.])
        self.assertEqual(model.grid.z_grids, [0., 3., 6., 9.])
        for lines in (model.grid.x_lines, model.grid.y_lines, model.grid.z_lines):
            for line in lines:
                self.assertIsInstance(line, dict)
                self.assertTrue({"id", "ord", "visible", "bubble"}.issubset(line))
        self.assertEqual(set(model.load_cases), {"STAGED_DEMO"})
        self.assertEqual(len(model.load_cases["STAGED_DEMO"].stages), 19)
        self.assertEqual((len(model.nodes), len(model.elements), len(model.area_elements)),
                         (36, 63, 12))
        raw = json.loads(DEMO.read_text(encoding="utf-8"))
        validate_staged_case(raw, raw["load_cases"][0], "native")

    def test_generated_spring_examples_have_drawable_grids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spring.mf"
            for backend in ("native", "opensees"):
                with self.subTest(backend=backend):
                    raw = build_model(backend)
                    path.write_text(json.dumps(raw), encoding="utf-8")
                    model = self.load(path)
                    self.assertEqual(model.grid.x_grids, [0.])
                    self.assertEqual(model.grid.y_grids, [0.])
                    self.assertEqual(model.grid.z_grids, [0.])
                    self.assertEqual(len(model.load_cases["Assembly"].stages), 3)

    def test_desktop_open_draws_both_canvases_and_reopens_demo(self):
        # Reuse isolated Qt/preferences setup without inheriting its test cases.
        test_startup_window.StartupWindowTests.run_window_script(self, """
            from unittest.mock import patch
            from PyQt6.QtWidgets import QMessageBox
            import shutil
            import tempfile
            with tempfile.TemporaryDirectory() as directory:
                source = Path.cwd() / 'Example_Project/Staged_Three_Story_Demo/Staged_Three_Story_Demo.mf'
                path = Path(directory) / source.name
                shutil.copyfile(source, path)
                with patch.object(QMessageBox, 'critical') as errors:
                    for attempt in range(2):
                        window.on_open_model(str(path))
                        errors.assert_not_called()
                        assert window.model.name == 'Staged_Three_Story_Demo'
                        assert set(window.model.load_cases) == {'STAGED_DEMO'}
                        assert len(window.model.load_cases['STAGED_DEMO'].stages) == 19
                        assert window.model.grid.x_grids == [0., 3., 6.]
                        window.btn_dual_view.setChecked(True)
                        window._toggle_dual_view(True)
                        window.draw_both_canvases()
                        assert window.canvas.current_model is window.model
                        assert window.canvas2.current_model is window.model
                        context.app.processEvents()
                        errors.assert_not_called()
                        window.on_close_project()
                        assert window.model is None
                        assert window.canvas.current_model is None
                        assert window.canvas2.current_model is None
                    errors.assert_not_called()
            context.app.processEvents()
        """)


if __name__ == "__main__":
    unittest.main()
