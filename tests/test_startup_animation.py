"""Real intro playback stays on Qt's event loop while desktop imports run."""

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
from PyQt6.QtGui import QMovie
from PyQt6.QtWidgets import QMessageBox
import app.startup as bootstrap
gui_thread = threading.get_ident()
real_create = bootstrap.create_startup_context
"""


class StartupAnimationTests(unittest.TestCase):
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

    def test_desktop_launches_once_on_gui_thread_after_both_completion_orders(self):
        for mode in ("imports_first", "animation_first"):
            with self.subTest(mode=mode):
                result = self.run_isolated("""
                    mode = ORDER_MODE
                    imported = threading.Event()
                    animated = threading.Event()
                    order, frames, calls, errors = [], [], [], []
                    state = {}
                    def create_context(**kwargs):
                        context = real_create([], check_ipc=False)
                        state['context'] = context
                        splash = context.splash
                        assert splash.movie.speed() == 206
                        splash.movie.setSpeed(2000)
                        splash.movie.frameChanged.connect(frames.append)
                        def animation_finished():
                            if not animated.is_set():
                                order.append('animation')
                                animated.set()
                        splash.finished.connect(animation_finished)
                        if mode == 'imports_first':
                            splash.movie.setPaused(True)
                            timer = QTimer(splash)
                            def resume_after_import():
                                if imported.is_set():
                                    timer.stop()
                                    splash.movie.setPaused(False)
                            timer.timeout.connect(resume_after_import)
                            timer.start(10)
                            state['timer'] = timer
                        QTimer.singleShot(8000, lambda: context.app.exit(99))
                        return context
                    def desktop_main(startup, run_event_loop):
                        calls.append({
                            'gui_thread': threading.get_ident() == gui_thread,
                            'qt_gui_thread': QThread.currentThread() == startup.app.thread(),
                            'run_event_loop': run_event_loop,
                            'animated': startup.splash.completed,
                            'imported': imported.is_set(),
                            'loader_running': startup.app._startup_loader.isRunning(),
                        })
                        # Duplicate notifications must not enter desktop_main again.
                        startup.splash.finished.emit()
                        startup.app._startup_loader.finished.emit()
                        return 0
                    def import_desktop(name):
                        state['worker_thread'] = threading.get_ident() != gui_thread
                        assert name == 'app.main'
                        time.sleep(0.2)
                        if mode == 'animation_first':
                            assert animated.wait(6), 'intro never completed'
                        order.append('imports')
                        imported.set()
                        return SimpleNamespace(main=desktop_main)
                    with patch.object(bootstrap, 'create_startup_context', create_context), \
                         patch.object(bootstrap, 'import_module', import_desktop), \
                         patch.object(QMessageBox, 'critical', lambda *args: errors.append(args[-1])):
                        code = bootstrap.run_startup()
                    context = state['context']
                    print(json.dumps({'code': code, 'order': order, 'calls': calls,
                                      'worker_thread': state.get('worker_thread'),
                                      'frames_advanced': len(frames) > 1 and max(frames) > 0,
                                      'closed': context.splash is None,
                                      'loader_released': context.app._startup_loader is None,
                                      'errors': errors}))
                """.replace("ORDER_MODE", repr(mode)))
                self.assertEqual(result["code"], 0, result)
                expected = ["imports", "animation"] if mode == "imports_first" else ["animation", "imports"]
                self.assertEqual(result["order"], expected)
                self.assertEqual(result["calls"], [{
                    "gui_thread": True, "qt_gui_thread": True, "run_event_loop": False,
                    "animated": True, "imported": True, "loader_running": False,
                }])
                self.assertTrue(result["worker_thread"])
                self.assertTrue(result["frames_advanced"])
                self.assertTrue(result["closed"])
                self.assertTrue(result["loader_released"])
                self.assertEqual(result["errors"], [])

    def test_import_failure_closes_intro_and_reports_on_gui_thread(self):
        result = self.run_isolated("""
            state, errors = {}, []
            def create_context(**kwargs):
                context = real_create([], check_ipc=False)
                state['context'] = context
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def import_desktop(name):
                state['worker_thread'] = threading.get_ident() != gui_thread
                time.sleep(0.2)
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

    def test_early_intro_close_waits_for_loader_without_launching_desktop(self):
        source = """
            state, calls = {}, []
            imported = threading.Event()
            def create_context(**kwargs):
                context = real_create([], check_ipc=False)
                state['context'] = context
                QTimer.singleShot(50, CLOSE_METHOD)
                QTimer.singleShot(8000, lambda: context.app.exit(99))
                return context
            def import_desktop(name):
                time.sleep(0.2)
                imported.set()
                return SimpleNamespace(main=lambda **kwargs: calls.append(True))
            with patch.object(bootstrap, 'create_startup_context', create_context), \
                 patch.object(bootstrap, 'import_module', import_desktop):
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

    def test_full_loop_holds_actual_last_frame_at_completion(self):
        result = self.run_isolated("""
            context = real_create([], check_ipc=False)
            splash = context.splash
            splash.movie.setSpeed(2000)
            frame_count = splash.movie.frameCount()
            state = {'finishes': 0}
            def capture_frame(frame):
                if frame == frame_count - 1:
                    state['last_image'] = splash.movie.currentPixmap().toImage().copy()
            def finish():
                state['finishes'] += 1
                state['displayed_image'] = splash.movie.currentPixmap().toImage().copy()
                state['last_number'] = splash.movie.currentFrameNumber()
                context.app.exit(0)
            splash.movie.frameChanged.connect(capture_frame)
            splash.finished.connect(finish)
            QTimer.singleShot(8000, lambda: context.app.exit(99))
            code = context.app.exec()
            retained = (state.get('last_image') is not None and
                        state.get('displayed_image') == state['last_image'])
            completed = splash.completed
            splash.movie.finished.emit()
            splash.start()
            stopped = splash.movie.state() == QMovie.MovieState.NotRunning
            context.close_splash()
            print(json.dumps({'code': code, 'completed': completed,
                              'finishes': state['finishes'], 'retained': retained,
                              'last_number': state.get('last_number'),
                              'expected_last': frame_count - 1, 'stopped': stopped}))
        """)
        self.assertEqual(result["code"], 0, result)
        self.assertTrue(result["completed"])
        self.assertEqual(result["finishes"], 1)
        self.assertTrue(result["retained"])
        self.assertEqual(result["last_number"], result["expected_last"])
        self.assertTrue(result["stopped"])


if __name__ == "__main__":
    unittest.main()
