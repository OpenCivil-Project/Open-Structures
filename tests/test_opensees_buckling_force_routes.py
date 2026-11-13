"""Force inspection keeps buckling modes separate from reference displacements."""
import ast
import copy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]


class BucklingForceViewRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = ROOT / "app/main.py"
        tree = ast.parse(source.read_bytes())
        owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
        method = next(node for node in owner.body if isinstance(node, ast.FunctionDef)
                      and node.name == "_set_force_view_results")
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        cls.apply_results = staticmethod(namespace["_set_force_view_results"])

    def result(self, case="BUCK", engine="opensees", kind="Buckling Analysis"):
        # Fixed original endpoints have identical zero mode values; identity must
        # preserve Mode 2 instead of selecting Mode 1 by value equality.
        return {"info": {"type": kind, "engine": engine, "case_name": case},
                "displacements": {"1": [0., 0., -.001, 0., 0., 0.]},
                "buckling_reference_displacements": {"1": [0., 0., -.001, 0., 0., 0.]},
                "mode_shapes": {"Mode 1": {"1": [0.] * 6}, "Mode 2": {"1": [0.] * 6}},
                "opensees_forces": {"53": {"end_forces": [1.] * 12}}}

    def host(self, current):
        canvases = [SimpleNamespace(invalidate_deflection_cache=Mock(),
                                   animation_manager=SimpleNamespace(invalidate_prerender=Mock()))
                    for _ in range(2)]
        return SimpleNamespace(model=SimpleNamespace(results=current), canvas=canvases[0], canvas2=canvases[1])

    def test_force_load_preserves_selected_mode_and_reference_state(self):
        current = self.result()
        current["displacements"] = current["mode_shapes"]["Mode 2"]
        saved = self.result()
        before = copy.deepcopy(saved)
        host = self.host(current)
        self.apply_results(host, saved)
        displayed = host.model.results
        self.assertIs(displayed["displacements"], saved["mode_shapes"]["Mode 2"])
        self.assertEqual(displayed["_base_displacements"], saved["buckling_reference_displacements"])
        self.assertIsNot(displayed["_base_displacements"], saved["buckling_reference_displacements"])
        self.assertIs(displayed["opensees_forces"], saved["opensees_forces"])
        self.assertEqual(saved, before)
        for canvas in (host.canvas, host.canvas2):
            canvas.invalidate_deflection_cache.assert_called_once()
            canvas.animation_manager.invalidate_prerender.assert_called_once()

    def test_new_buckling_case_defaults_to_its_first_mode(self):
        current = self.result("OLD")
        current["displacements"] = current["mode_shapes"]["Mode 2"]
        saved = self.result("NEW")
        host = self.host(current)
        self.apply_results(host, saved)
        self.assertIs(host.model.results["displacements"], saved["mode_shapes"]["Mode 1"])

    def test_static_and_native_result_loading_keep_existing_displacements(self):
        for engine, kind in (("opensees", "Linear Static"), ("native", "Buckling Analysis")):
            with self.subTest(engine=engine, kind=kind):
                saved = self.result(engine=engine, kind=kind)
                host = self.host(self.result())
                self.apply_results(host, saved)
                self.assertIs(host.model.results["displacements"], saved["displacements"])
                self.assertNotIn("_base_displacements", host.model.results)
                host.canvas.invalidate_deflection_cache.assert_not_called()


if __name__ == "__main__":
    unittest.main()
