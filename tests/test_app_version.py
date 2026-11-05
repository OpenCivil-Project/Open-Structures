"""Editing the release version updates bootstrap and project titles together."""

import ast
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import textwrap
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "app" / "main.py"


def source_with_version(version):
    """Simulate the maintainer changing only the one documented constant."""
    source = ast.parse(MAIN.read_text(encoding="utf-8"), filename=str(MAIN))
    for node in source.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "APP_VERSION"
            for target in node.targets
        ):
            node.value = ast.Constant(version)
            return ast.fix_missing_locations(source)
    raise AssertionError("main.py must expose the release version to maintainers")


class AppVersionTests(unittest.TestCase):
    def run_qt_script(self, source):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            env = os.environ.copy()
            env.update(QT_QPA_PLATFORM="offscreen", HOME=directory,
                       USERPROFILE=directory, LOCALAPPDATA=str(profile / "local"),
                       MPLCONFIGDIR=str(profile / "matplotlib"))
            result = subprocess.run(
                [sys.executable, "-B", "-c", textwrap.dedent(source)],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def run_bootstrap(self, version, *, frozen=False):
        startup = ModuleType("app.startup")
        observed = {}
        startup.create_startup_context = lambda **kwargs: None

        def launch(**kwargs):
            observed.update(kwargs)
            return 17

        startup.run_startup = launch
        namespace = {"__name__": "__main__", "__file__": str(MAIN)}
        with patch.dict(sys.modules, {"app.startup": startup}), \
             patch.object(sys, "argv", [str(MAIN)]), \
             patch.object(sys, "frozen", frozen, create=True), \
             patch.object(sys, "_MEIPASS", str(ROOT), create=True):
            with self.assertRaises(SystemExit) as stopped:
                exec(compile(source_with_version(version), str(MAIN), "exec"), namespace)
        self.assertEqual(stopped.exception.code, 17)
        return namespace, observed

    def test_edited_version_reaches_script_and_frozen_bootstrap_before_desktop_imports(self):
        for frozen in (False, True):
            with self.subTest(frozen=frozen):
                before = set(sys.modules)
                namespace, observed = self.run_bootstrap("9.8.7-beta.2", frozen=frozen)
                self.assertEqual(observed, {"app_version": "9.8.7-beta.2"})
                self.assertEqual(namespace["APP_TITLE"], "Open//Structures v9.8.7-beta.2")
                newly_imported = set(sys.modules) - before
                self.assertFalse(newly_imported & {"OpenGL", "PyQt6", "numpy", "scipy"})

    def test_edited_version_is_used_with_empty_saved_and_dirty_project_titles(self):
        namespace, _ = self.run_bootstrap("9.8.7")
        source = source_with_version("9.8.7")
        window_class = next(node for node in source.body
                            if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
        update_title = next(node for node in window_class.body
                            if isinstance(node, ast.FunctionDef) and node.name == "update_window_title")
        # Exercise the actual method without creating unrelated OpenGL widgets.
        namespace["os"] = os
        exec(compile(ast.Module(body=[update_title], type_ignores=[]), str(MAIN), "exec"), namespace)
        titles = []
        window = SimpleNamespace(model=None, setWindowTitle=titles.append)
        namespace["update_window_title"](window)
        self.assertEqual(titles[-1], "Open//Structures v9.8.7")

        window.model = SimpleNamespace(name="Bridge", file_path="models/bridge.mf")
        window.undo_stack = SimpleNamespace(isClean=lambda: True)
        namespace["update_window_title"](window)
        self.assertEqual(titles[-1], "Open//Structures v9.8.7 - Bridge [bridge.mf]")

        window.undo_stack.isClean = lambda: False
        namespace["update_window_title"](window)
        self.assertEqual(titles[-1], "Open//Structures v9.8.7 - Bridge [bridge.mf] *")

    def test_supplied_release_version_is_available_on_the_first_splash_paint(self):
        result = self.run_qt_script("""
            import json
            from unittest.mock import patch
            import app.startup as bootstrap
            painted_versions = []
            class ObservedSplash(bootstrap.LoadingSplash):
                def drawContents(self, painter):
                    painted_versions.append(self.app_version)
                    super().drawContents(painter)
            with patch.object(bootstrap, 'LoadingSplash', ObservedSplash):
                context = bootstrap.create_startup_context([], app_version='9.8.7')
            splash = context.splash
            assert splash.isVisible()
            assert painted_versions and painted_versions[0] == '9.8.7'
            assert context.app.applicationVersion() == '9.8.7'
            assert splash.windowTitle() == 'Open//Structures v9.8.7'
            context.set_version('9.8.8')
            assert context.app.applicationVersion() == splash.app_version == '9.8.8'
            assert splash.windowTitle() == 'Open//Structures v9.8.8'
            context.close_splash()
            print(json.dumps({'first_paint': painted_versions[0], 'updated': splash.app_version}))
        """)
        self.assertEqual(result, {"first_paint": "9.8.7", "updated": "9.8.8"})

    def test_console_loader_publishes_main_version_to_gui_before_session_check_finishes(self):
        result = self.run_qt_script("""
            import json, sys, threading
            from types import ModuleType, SimpleNamespace
            from unittest.mock import patch
            from PyQt6.QtCore import QThread, QTimer
            import app.startup as bootstrap
            delivered = threading.Event()
            state = {'gui_updates': [], 'launched': False}
            create = bootstrap.create_startup_context
            def create_context(**kwargs):
                context = create([], check_ipc=False, app_version=kwargs.get('app_version', ''))
                state['context'] = context
                assert context.splash.app_version == ''
                set_version = context.set_version
                def observe_version(version):
                    state['gui_updates'].append(QThread.currentThread() == context.app.thread())
                    set_version(version)
                    if version == '9.8.7' and context.splash.app_version == version:
                        delivered.set()
                context.set_version = observe_version
                QTimer.singleShot(5000, lambda: context.app.exit(99))
                return context
            def desktop_main(startup, run_event_loop):
                assert not run_event_loop
                assert startup.splash.app_version == startup.app.applicationVersion() == '9.8.7'
                state['launched'] = True
                return 0
            class PreparedAuth:
                def restore_session(self):
                    assert delivered.wait(3), 'Worker version was not delivered while session was loading'
                    return True
            def import_module(name):
                if name == 'app.main':
                    return SimpleNamespace(APP_VERSION='9.8.7', main=desktop_main)
                if name == 'app.auth.manager':
                    return SimpleNamespace(GoogleAuthManager=PreparedAuth)
                return SimpleNamespace()
            with patch.object(bootstrap, 'create_startup_context', create_context), \\
                 patch.object(bootstrap, 'import_module', import_module), \\
                 patch.dict(sys.modules, {'OpenGL': ModuleType('OpenGL')}):
                code = bootstrap.run_startup()
            assert code == 0
            assert state['launched'] and state['gui_updates'] and all(state['gui_updates'])
            assert state['context'].splash is None
            print(json.dumps({'launched': state['launched'], 'gui_delivery': all(state['gui_updates'])}))
        """)
        self.assertEqual(result, {"launched": True, "gui_delivery": True})


if __name__ == "__main__":
    unittest.main()
