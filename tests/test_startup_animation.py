"""Real loading drives the native splash while Qt keeps handling events."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]

PREAMBLE = """
import json, threading, time
from types import SimpleNamespace
from unittest.mock import patch
from PyQt6.QtCore import QThread, QTimer
from PyQt6.QtWidgets import QMessageBox
import app.startup as bootstrap
gui_thread = threading.get_ident()
real_create = bootstrap.create_startup_context
"""


class StartupLoadingTests(unittest.TestCase):
    def run_isolated(self, source):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            env = os.environ.copy()
            env.update({
                "QT_QPA_PLATFORM": "offscreen", "HOME": directory,
                "USERPROFILE": directory, "LOCALAPPDATA": str(home / "local"),
                "XDG_CACHE_HOME": str(home / "cache"),
                "MPLCONFIGDIR": str(home / "matplotlib"),
            })
            result = subprocess.run(
                [sys.executable, "-c", textwrap.dedent(PREAMBLE) + textwrap.dedent(source)],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout.strip().splitlines()[-1])

    def test_splash_processes_events_while_loading_then_launches_once_without_delay(self):
        result = self.run_isolated("""
            state, calls, errors, updates = {}, [], [], []
            waiting, release = threading.Event(), threading.Event()
            def create_context(**kwargs):
                context = real_create([], check_ipc=False)
                state['context'] = context
                original = context.splash.set_progress
                def observe_progress(*args, **kwargs):
                    updates.append(threading.get_ident() == gui_thread)
                    return original(*args, **kwargs)
                context.splash.set_progress = observe_progress
                timer = QTimer(context.app)
                def allow_loader_when_gui_responds():
                    if waiting.is_set() and context.splash.completed_steps == 1:
                        state['responsive'] = context.splash.isVisible()
                        release.set()
                        timer.stop()
                timer.timeout.connect(allow_loader_when_gui_responds)
                timer.start(10)
                state['timer'] = timer
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def desktop_main(startup, run_event_loop):
                calls.append({
                    'gui_thread': threading.get_ident() == gui_thread,
                    'qt_gui_thread': QThread.currentThread() == startup.app.thread(),
                    'run_event_loop': run_event_loop,
                    'loader_running': startup.app._startup_loader.isRunning(),
                    'visible': startup.splash.isVisible(),
                    'completed_steps': startup.splash.completed_steps,
                })
                state['handoff_delay'] = time.monotonic() - state['ready_at']
                # Duplicate worker notifications must not construct the desktop twice.
                startup.app._startup_loader.finished.emit()
                return 0
            def load_desktop(self):
                state['worker_thread'] = threading.get_ident() != gui_thread
                self.step_started.emit('libraries')
                self.step_finished.emit('libraries')
                self.step_started.emit('desktop')
                waiting.set()
                if not release.wait(6):
                    self.error = 'GUI did not process events during loading'
                    return
                self.module = SimpleNamespace(main=desktop_main)
                self.step_finished.emit('desktop')
                state['ready_at'] = time.monotonic()
            with patch.object(bootstrap, 'create_startup_context', create_context), \
                 patch.object(bootstrap._DesktopLoader, 'run', load_desktop), \
                 patch.object(QMessageBox, 'critical', lambda *args: errors.append(args[-1])):
                code = bootstrap.run_startup()
            context = state['context']
            print(json.dumps({'code': code, 'calls': calls,
                              'responsive': state.get('responsive', False),
                              'worker_thread': state.get('worker_thread', False),
                              'gui_updates': bool(updates) and all(updates),
                              'handoff_delay': state.get('handoff_delay', 99),
                              'closed': context.splash is None,
                              'loader_released': context.app._startup_loader is None,
                              'errors': errors}))
        """)
        self.assertEqual(result["code"], 0, result)
        self.assertEqual(result["calls"], [{
            "gui_thread": True, "qt_gui_thread": True, "run_event_loop": False,
            "loader_running": False, "visible": True, "completed_steps": 2,
        }])
        self.assertTrue(result["responsive"])
        self.assertTrue(result["worker_thread"])
        self.assertTrue(result["gui_updates"])
        self.assertLess(result["handoff_delay"], 1.0)
        self.assertTrue(result["closed"])
        self.assertTrue(result["loader_released"])
        self.assertEqual(result["errors"], [])

    def test_import_failure_closes_splash_and_reports_on_gui_thread(self):
        result = self.run_isolated("""
            state, errors = {}, []
            def create_context(**kwargs):
                context = real_create([], check_ipc=False)
                state['context'] = context
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def import_desktop(name):
                state['worker_thread'] = threading.get_ident() != gui_thread
                raise RuntimeError('desktop import failed')
            def report_error(parent, title, message):
                errors.append({'gui_thread': threading.get_ident() == gui_thread,
                               'message': message})
                return QMessageBox.StandardButton.Ok
            with patch.object(bootstrap, 'create_startup_context', create_context), \
                 patch.object(bootstrap, 'import_module', import_desktop), \
                 patch.object(QMessageBox, 'critical', report_error):
                code = bootstrap.run_startup()
            context = state['context']
            print(json.dumps({'code': code, 'closed': context.splash is None,
                              'worker_thread': state['worker_thread'], 'errors': errors,
                              'loader_released': context.app._startup_loader is None}))
        """)
        self.assertEqual(result["code"], 1, result)
        self.assertTrue(result["closed"])
        self.assertTrue(result["worker_thread"])
        self.assertTrue(result["loader_released"])
        self.assertEqual(len(result["errors"]), 1)
        self.assertTrue(result["errors"][0]["gui_thread"])
        self.assertIn("desktop import failed", result["errors"][0]["message"])

    def test_early_splash_close_waits_for_loader_without_launching_desktop(self):
        source = """
            state, calls = {}, []
            imported = threading.Event()
            def create_context(**kwargs):
                context = real_create([], check_ipc=False)
                state['context'] = context
                QTimer.singleShot(50, CLOSE_METHOD)
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def load_desktop(self):
                time.sleep(0.2)
                imported.set()
                self.module = SimpleNamespace(main=lambda **kwargs: calls.append(True))
            with patch.object(bootstrap, 'create_startup_context', create_context), \
                 patch.object(bootstrap._DesktopLoader, 'run', load_desktop):
                code = bootstrap.run_startup()
            context = state['context']
            print(json.dumps({'code': code, 'calls': calls, 'import_finished': imported.is_set(),
                              'closed': context.splash is None,
                              'loader_released': context.app._startup_loader is None}))
        """
        for close_method in ("context.close_splash", "context.splash.close"):
            with self.subTest(close_method=close_method):
                result = self.run_isolated(source.replace("CLOSE_METHOD", close_method))
                self.assertEqual(result["code"], 0, result)
                self.assertEqual(result["calls"], [])
                self.assertTrue(result["import_finished"])
                self.assertTrue(result["closed"])
                self.assertTrue(result["loader_released"])

    def test_splash_close_after_imports_cancels_deferred_gui_startup(self):
        result = self.run_isolated("""
            state, calls = {}, []
            def create_context(**kwargs):
                context = real_create([], check_ipc=False)
                state['context'] = context
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def desktop_main(startup, run_event_loop):
                calls.append('desktop')
                assert startup.splash is not None and startup.splash.isVisible()
                state['guarded'] = startup.guard(lambda: calls.append('deferred'))
                QTimer.singleShot(0, startup.splash.close)
                QTimer.singleShot(50, state['guarded'])
            def load_desktop(self):
                self.module = SimpleNamespace(main=desktop_main)
            with patch.object(bootstrap, 'create_startup_context', create_context), \
                 patch.object(bootstrap._DesktopLoader, 'run', load_desktop):
                code = bootstrap.run_startup()
            context = state['context']
            # A callback already queued before cancellation must stay harmless,
            # even if the application event loop is subsequently entered again.
            state['guarded']()
            print(json.dumps({'code': code, 'calls': calls,
                              'cancelled': context.cancelled,
                              'closed': context.splash is None,
                              'loader_released': context.app._startup_loader is None}))
        """)
        self.assertEqual(result["code"], 0, result)
        self.assertEqual(result["calls"], ["desktop"])
        self.assertTrue(result["cancelled"])
        self.assertTrue(result["closed"])
        self.assertTrue(result["loader_released"])

    def test_deferred_startup_failure_is_guarded_and_cleans_up(self):
        result = self.run_isolated("""
            state, errors = {}, []
            def create_context(**kwargs):
                context = real_create([], check_ipc=False)
                state['context'] = context
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def desktop_main(startup, run_event_loop):
                def deferred_startup():
                    raise RuntimeError('workspace initialization failed')
                QTimer.singleShot(0, startup.guard(deferred_startup))
            def load_desktop(self):
                self.module = SimpleNamespace(main=desktop_main)
            def report_error(parent, title, message):
                errors.append({'gui_thread': threading.get_ident() == gui_thread,
                               'message': message})
                return QMessageBox.StandardButton.Ok
            with patch.object(bootstrap, 'create_startup_context', create_context), \
                 patch.object(bootstrap._DesktopLoader, 'run', load_desktop), \
                 patch.object(QMessageBox, 'critical', report_error):
                code = bootstrap.run_startup()
            context = state['context']
            print(json.dumps({'code': code, 'errors': errors,
                              'closed': context.splash is None,
                              'loader_released': context.app._startup_loader is None}))
        """)
        self.assertEqual(result["code"], 1, result)
        self.assertTrue(result["closed"])
        self.assertTrue(result["loader_released"])
        self.assertEqual(len(result["errors"]), 1)
        self.assertTrue(result["errors"][0]["gui_thread"])
        self.assertIn("workspace initialization failed", result["errors"][0]["message"])

    def test_startup_without_splash_still_constructs_desktop_on_gui_thread(self):
        result = self.run_isolated("""
            state, calls = {}, []
            def create_context(**kwargs):
                context = real_create([], show_splash=False, check_ipc=False)
                state['context'] = context
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def desktop_main(startup, run_event_loop):
                calls.append(startup.splash is None and QThread.currentThread() == startup.app.thread())
                return 0
            def load_desktop(self):
                self.module = SimpleNamespace(main=desktop_main)
            with patch.object(bootstrap, 'create_startup_context', create_context), \
                 patch.object(bootstrap._DesktopLoader, 'run', load_desktop):
                code = bootstrap.run_startup()
            print(json.dumps({'code': code, 'calls': calls}))
        """)
        self.assertEqual(result, {"code": 0, "calls": [True]})


if __name__ == "__main__":
    unittest.main()
