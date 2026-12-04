"""Evaluate the release recipe with inert PyInstaller stubs; never build/import app."""

from pathlib import Path
import os
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]

class PackagingSafetyTests(unittest.TestCase):
    def setUp(self):
        hooks = ModuleType("PyInstaller.utils.hooks")
        self.collected_packages = []

        def collect_all(package):
            self.collected_packages.append(package)
            return [], [], [package]

        hooks.collect_all = collect_all
        hooks.collect_dynamic_libs = lambda _: []
        self.hooks = hooks
        self.recorded = {}
        self.ops = SimpleNamespace(version=Mock(return_value="3.8.0"))

        def analysis(scripts, **kwargs):
            self.recorded.update(kwargs)
            self.analysis_path = os.environ.get("PATH", "")
            return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])

        self.namespace = {"SPECPATH": str(ROOT), "Analysis": analysis,
                          "PYZ": lambda *_: None, "EXE": lambda *_, **__: None,
                          "COLLECT": lambda *_, **__: None}

    def evaluate_recipe(self, *, platform=None, import_error=None):
        with patch.dict(sys.modules, {"PyInstaller.utils.hooks": self.hooks}), \
                patch.dict(os.environ), \
                patch("importlib.import_module", return_value=self.ops,
                      side_effect=import_error) as import_module, \
                patch.object(sys, "platform", platform or sys.platform):
            exec(compile((ROOT / "OpenStructures.spec").read_text(encoding="utf-8-sig"),
                         "OpenStructures.spec", "exec"), self.namespace)
        return import_module

    def test_recipe_only_copies_public_assets_and_excludes_operator_modules(self):
        self.evaluate_recipe()
        paths = [Path(source) for source, _ in self.recorded["datas"]]
        self.assertTrue(any(path.name == "logo.ico" for path in paths))
        self.assertTrue(any(path.name == "font_atlas.json" for path in paths))
        self.assertTrue(any(path.name.endswith(".xlsx") for path in paths))
        self.assertFalse(any(path.suffix in {".bin", ".env", ".pem", ".key"}
                             for path in paths))
        # The octagon runtime uses the shared public section FEM. Audit that exact
        # dependency closure; a new UI, operator or credential module still fails.
        section_fem = {
            "app/__init__.py", "app/section_designer/__init__.py",
            "app/section_designer/section_worker.py", "app/section_designer/gmsh_session.py",
        }
        app_sources = set()
        for source, destination in self.recorded["datas"]:
            if Path(source).suffix == ".py":
                relative = Path(source).relative_to(ROOT).as_posix()
                if not Path(source).is_relative_to(ROOT / "core"):
                    self.assertIn(relative, section_fem)
                    app_sources.add(relative)
                self.assertEqual(
                    Path(destination),
                    Path("opensees_export_sources") / Path(source).relative_to(ROOT).parent,
                )
        self.assertEqual(app_sources, section_fem)
        self.assertFalse(any("auth" in path.parts or "auth_web" in path.parts
                             or "tools" in path.parts for path in paths))
        self.assertIn("firebase_admin", self.recorded["excludes"])
        self.assertIn("pymongo", self.recorded["excludes"])
        self.assertNotIn("app.auth.encrypt_secrets", self.recorded["hiddenimports"])
        self.assertNotIn("app.auth.db", self.recorded["hiddenimports"])

    def test_recipe_carries_standalone_opensees_solver_sources(self):
        self.evaluate_recipe()
        source_paths = {
            Path(source).relative_to(ROOT).as_posix()
            for source, destination in self.recorded["datas"]
            if Path(destination).parts
            and Path(destination).parts[0] == "opensees_export_sources"
        }
        self.assertTrue({
            "core/opensees_port/OS_OP.py",
            "core/opensees_port/os_nonlinear.py",
            "core/opensees_port/os_materials.py",
            "core/opensees_port/os_confinement.py",
            "core/opensees_port/python_export_runner.py",
            "core/solver/linear_static/result_writer.py",
            "core/solver/linear_static/error_definitions.py",
            "core/solver/modal/modal_engine.py",
            "core/solver/modal/mass_assembler.py",
            "core/properties.py",
            "core/mander_model.py",
            "core/reinforcement_geometry.py",
            "core/compact_json.py",
            "core/units.py",
        }.issubset(source_paths))

    def test_windows_recipe_loads_and_collects_the_native_solver(self):
        import_module = self.evaluate_recipe(platform="win32")
        import_module.assert_any_call("openseespy.opensees")
        self.ops.version.assert_called_once_with()
        self.assertIn("openseespy", self.collected_packages)
        self.assertIn("openseespywin", self.collected_packages)
        self.assertIn("openseespywin", self.recorded["hiddenimports"])
        self.assertNotIn("openseespylinux", self.collected_packages)
        self.assertNotIn("openseespymac", self.collected_packages)

    def test_windows_build_ignores_foreign_dll_directories_on_path(self):
        foreign_directory = str(ROOT / "scratch" / "foreign-poppler" / "Library" / "bin")
        system_root = ROOT / "scratch" / "packaging-fixture" / "Windows"
        with patch.dict(os.environ, {"PATH": foreign_directory, "SystemRoot": str(system_root)}):
            self.evaluate_recipe(platform="win32")
            # evaluate_recipe must also restore its environment mutations.
            self.assertEqual(os.environ["PATH"], foreign_directory)
        search_paths = {
            os.path.normcase(os.path.normpath(path))
            for path in self.analysis_path.split(os.pathsep) if path
        }
        self.assertNotIn(os.path.normcase(foreign_directory), search_paths)
        self.assertIn(os.path.normcase(str(Path(sys.executable).parent)),
                      search_paths)
        self.assertIn(os.path.normcase(str(system_root / "System32")),
                      search_paths)

    def test_missing_solver_stops_the_build_before_analysis(self):
        with self.assertRaises(RuntimeError) as error:
            self.evaluate_recipe(import_error=ModuleNotFoundError(
                "No module named 'openseespy'"))
        self.assertFalse(self.recorded)
        self.assertIn(sys.executable, str(error.exception))
        self.assertIn("requirements.txt", str(error.exception))

    def test_wrapped_native_dll_failure_stops_the_build_before_analysis(self):
        # The OpenSees Windows loader wraps DLL import errors in RuntimeError.
        with self.assertRaises(RuntimeError) as error:
            self.evaluate_recipe(import_error=RuntimeError(
                "Failed to import openseespy on Windows: DLL load failed"))
        self.assertFalse(self.recorded)
        self.assertIn("requirements.txt", str(error.exception))

if __name__ == "__main__":
    unittest.main()
