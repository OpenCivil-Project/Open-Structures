"""Startup regressions without loading scientific tools or the main window."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class StartupTests(unittest.TestCase):
    def run_isolated(self, source, home=None):
        """Keep Qt's singleton and user preferences isolated from other tests."""
        if home is None:
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            home = Path(directory.name)
        env = os.environ.copy()
        env.update({
            "QT_QPA_PLATFORM": "offscreen",
            "HOME": str(home),
            "USERPROFILE": str(home),
            "LOCALAPPDATA": str(home / "local"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "MPLCONFIGDIR": str(home / "pyinstaller-temporary-cache"),
        })
        result = subprocess.run(
            [sys.executable, "-c", textwrap.dedent(source)], cwd=ROOT,
            env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_factory_shows_closes_and_reuses_app_without_scientific_imports(self):
        result = self.run_isolated("""
            import json, sys
            from PyQt6.QtWidgets import QApplication, QSplashScreen
            from app.startup import LoadingSplash, create_startup_context
            assert QApplication.instance() is None
            first = create_startup_context([])
            app = first.app
            splash = first.splash
            assert isinstance(splash, LoadingSplash) and isinstance(splash, QSplashScreen)
            assert splash.isVisible()
            assert (splash.width(), splash.height()) == (800, 450)
            assert not hasattr(splash, 'movie')
            first.close_splash()
            first.close_splash()
            assert first.splash is None and not splash.isVisible()
            app.setProperty('os_ui_theme', 'Dark')
            second = create_startup_context([], show_splash=False)
            assert second.app is app and second.splash is None
            assert second.theme == 'Dark'
            heavy = ('numpy', 'scipy', 'pandas', 'matplotlib', 'numba',
                     'pyqtgraph', 'OpenGL', 'gmsh', 'openseespy',
                     'PyQt6.QtMultimedia', 'PyQt6.QtMultimediaWidgets')
            loaded = [name for name in heavy if name in sys.modules]
            print(json.dumps({'loaded': loaded}))
        """)
        self.assertEqual(result["loaded"], [])

    def test_preferences_configure_surface_before_qapplication_creation(self):
        result = self.run_isolated("""
            import json
            from pathlib import Path
            from unittest.mock import patch
            from PyQt6.QtCore import Qt
            from PyQt6.QtGui import QSurfaceFormat
            from PyQt6.QtWidgets import QApplication
            from app.startup import create_startup_context
            (Path.home() / '.OpenStructures_prefs.json').write_text(
                json.dumps({'msaa_level': 2, 'ui_theme': 'Dark'}), encoding='utf-8')
            observed = []
            class ObservedApplication(QApplication):
                def __init__(self, argv):
                    fmt = QSurfaceFormat.defaultFormat()
                    observed.append([fmt.samples(), fmt.depthBufferSize(),
                                     self.testAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)])
                    super().__init__(argv)
            with patch('app.startup.QApplication', ObservedApplication):
                context = create_startup_context([], show_splash=False)
            print(json.dumps({'before_create': observed, 'theme': context.theme,
                              'property': context.app.property('os_ui_theme')}))
        """)
        self.assertEqual(result["before_create"], [[8, 24, True]])
        self.assertEqual(result["theme"], "Dark")
        self.assertEqual(result["property"], "Dark")

    def test_progress_changes_only_for_completed_work_and_click_keeps_splash(self):
        result = self.run_isolated("""
            import json
            from PyQt6.QtCore import Qt
            from PyQt6.QtTest import QTest
            from app.startup import STARTUP_STEPS, create_startup_context
            context = create_startup_context([])
            splash = context.splash
            assert splash.completed_steps == 0
            assert splash.total_steps == len(STARTUP_STEPS)
            context.begin_step('libraries', 'Loading numerical libraries')
            assert splash.status == 'Loading numerical libraries'
            QTest.qWait(250)
            assert splash.completed_steps == 0
            context.finish_step('libraries')
            assert splash.completed_steps == 1
            context.finish_step('libraries')
            assert splash.completed_steps == 1
            context.begin_step('model', 'Loading structural model')
            QTest.qWait(250)
            assert splash.completed_steps == 1
            assert splash.status == 'Loading structural model'
            QTest.mouseClick(splash, Qt.MouseButton.LeftButton)
            assert splash.isVisible()
            context.set_status('Preparing sign-in')
            context.hide_splash()
            assert not splash.isVisible() and context.splash is splash
            context.show_splash()
            assert splash.isVisible() and splash.completed_steps == 1
            assert splash.status == 'Preparing sign-in'
            context.close_splash()
            print(json.dumps({'work_driven': True}))
        """)
        self.assertTrue(result["work_driven"])

    def test_finish_hands_over_to_visible_window_and_closes_once(self):
        result = self.run_isolated("""
            import json
            from PyQt6.QtWidgets import QWidget
            from app.startup import STARTUP_STEPS, create_startup_context
            context = create_startup_context([])
            splash = context.splash
            closed = []
            splash.closed.connect(lambda: closed.append(context.splash is None))
            for step in STARTUP_STEPS:
                context.begin_step(step)
                context.finish_step(step)
            assert splash.completed_steps == splash.total_steps
            window = QWidget()
            window.show()
            context.finish(window)
            assert window.isVisible()
            assert context.splash is None and not splash.isVisible()
            context.finish(window)
            context.close_splash()
            assert closed == [True], closed
            print(json.dumps({'closed_count': len(closed)}))
        """)
        self.assertEqual(result["closed_count"], 1)

    def test_animation_repaints_without_advancing_real_loading_progress(self):
        result = self.run_isolated("""
            import json
            from unittest.mock import patch
            from PyQt6.QtTest import QTest
            from app.startup import LoadingSplash, create_startup_context
            class ObservedSplash(LoadingSplash):
                paints = 0
                def paintEvent(self, event):
                    self.paints += 1
                    super().paintEvent(event)
            with patch('app.startup.LoadingSplash', ObservedSplash):
                context = create_startup_context([])
            splash = context.splash
            context.begin_step('libraries', 'Loading numerical libraries')
            first = splash.grab().toImage()
            paints_before = splash.paints
            QTest.qWait(250)
            # A timer must repaint the visible widget, not merely change what
            # grab() would produce on demand from a continuously running clock.
            assert splash.paints > paints_before
            second = splash.grab().toImage()
            assert first != second
            assert splash.completed_steps == 0
            assert splash.status == 'Loading numerical libraries'
            context.close_splash()
            print(json.dumps({'animated': True, 'progress_unchanged': True}))
        """)
        self.assertTrue(result["animated"])
        self.assertTrue(result["progress_unchanged"])

    def test_animation_pauses_when_hidden_and_never_delays_handoff(self):
        result = self.run_isolated("""
            import json
            from types import SimpleNamespace
            from PyQt6.QtTest import QTest
            from PyQt6.QtWidgets import QWidget
            from app.startup import create_startup_context
            context = create_startup_context([])
            splash = context.splash
            assert splash._animation_timer.parent() is splash
            assert splash._animation_timer.isActive()
            entrance_started = splash._animation_clock.msecsSinceReference()
            elapsed_before_hide = splash._animation_clock.elapsed()
            context.hide_splash()
            assert not splash._animation_timer.isActive()
            QTest.qWait(80)
            context.show_splash()
            assert splash._animation_timer.isActive()
            assert splash._animation_clock.msecsSinceReference() == entrance_started
            assert splash._animation_clock.elapsed() >= elapsed_before_hide + 60

            # Hold the decorative entrance at its first frame. Real readiness
            # must still close immediately, with no animation-finished gate.
            splash._animation_clock = SimpleNamespace(isValid=lambda: True, elapsed=lambda: 0)
            window = QWidget()
            window.show()
            context.app.processEvents()
            context.finish(window)
            assert context.splash is None and not splash.isVisible()
            assert not splash._animation_timer.isActive()
            window.close()

            closing = create_startup_context([])
            closed_splash = closing.splash
            assert closed_splash._animation_timer.isActive()
            closing.close_splash()
            assert not closed_splash._animation_timer.isActive()
            print(json.dumps({'lifecycle_safe': True}))
        """)
        self.assertTrue(result["lifecycle_safe"])

    def test_ipc_is_checked_once_and_secondary_and_solid_viewer_skip_splash(self):
        result = self.run_isolated("""
            import json, sys
            from pathlib import Path
            from unittest.mock import patch
            from app.startup import create_startup_context
            class FakeIPC:
                secondary = False
                def __init__(self): self.calls = []
                def connect_to_primary(self):
                    self.calls.append('connect')
                    return self.secondary
                def start_server(self): self.calls.append('start')
            with patch('app.ipc.IPCManager', FakeIPC):
                primary = create_startup_context([], check_ipc=True)
                assert primary.splash is not None and not primary.is_secondary
                assert primary.ipc.calls == ['connect', 'start']
                primary.close_splash()
                FakeIPC.secondary = True
                secondary = create_startup_context([], check_ipc=True)
                assert secondary.splash is None and secondary.is_secondary
                assert secondary.ipc.calls == ['connect']
                FakeIPC.secondary = False
                payload = Path.home() / 'results.pkl'
                payload.write_bytes(b'not-read-by-bootstrap')
                sys.frozen = True
                sys._MEIPASS = str(Path.cwd())
                viewer = create_startup_context([str(payload)], check_ipc=True)
                assert viewer.splash is None
                assert viewer.ipc.calls == ['connect', 'start']
                reused = create_startup_context([], show_splash=False)
                assert reused.ipc is None
                assert reused.app is primary.app is secondary.app is viewer.app
            print(json.dumps({'skipped': True}))
        """)
        self.assertTrue(result["skipped"])

    def test_native_splash_does_not_require_animation_or_other_artwork(self):
        result = self.run_isolated("""
            import json, sys
            from pathlib import Path
            from app.startup import LoadingSplash, create_startup_context
            sys.frozen = True
            sys._MEIPASS = str(Path.home())
            missing = create_startup_context([])
            assert isinstance(missing.splash, LoadingSplash)
            assert missing.splash.isVisible()
            missing.close_splash()
            animation = Path.home() / 'app' / 'graphic' / 'Animation.gif'
            animation.parent.mkdir(parents=True)
            animation.write_bytes(b'invalid gif')
            invalid = create_startup_context([])
            assert isinstance(invalid.splash, LoadingSplash)
            assert invalid.splash.isVisible() and invalid.app is missing.app
            assert not invalid.splash.grab().isNull()
            invalid.close_splash()
            print(json.dumps({'native': True}))
        """)
        self.assertTrue(result["native"])

    def test_invalid_preferences_fall_back_to_defaults(self):
        result = self.run_isolated("""
            import json
            from pathlib import Path
            from PyQt6.QtGui import QSurfaceFormat
            from app.startup import create_startup_context
            (Path.home() / '.OpenStructures_prefs.json').write_text('{broken', encoding='utf-8')
            context = create_startup_context([], show_splash=False)
            print(json.dumps({'theme': context.theme,
                              'samples': QSurfaceFormat.defaultFormat().samples()}))
        """)
        self.assertEqual(result, {"theme": "Light", "samples": 4})

    def test_frozen_font_cache_persists_across_processes_and_bundle_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            first = self.run_isolated("""
                import json, os, sys
                from pathlib import Path
                from app.startup import configure_matplotlib_cache
                sys.frozen = True
                sys._MEIPASS = str(Path.home() / 'first-bundle')
                configure_matplotlib_cache()
                cache = Path(os.environ['MPLCONFIGDIR'])
                (cache / 'font-cache-marker').write_text('retained', encoding='utf-8')
                print(json.dumps({'cache': str(cache)}))
            """, home)
            second = self.run_isolated("""
                import json, os, sys
                from pathlib import Path
                from app.startup import configure_matplotlib_cache
                sys.frozen = True
                sys._MEIPASS = str(Path.home() / 'second-bundle')
                os.environ['MPLCONFIGDIR'] = str(Path.home() / 'another-temporary-cache')
                configure_matplotlib_cache()
                cache = Path(os.environ['MPLCONFIGDIR'])
                print(json.dumps({'cache': str(cache),
                                  'marker': (cache / 'font-cache-marker').read_text(encoding='utf-8')}))
            """, home)
            self.assertEqual(first["cache"], second["cache"])
            self.assertEqual(second["marker"], "retained")

    def test_font_cache_preserves_source_settings_and_temporary_fallback(self):
        result = self.run_isolated("""
            import json, os, sys
            from unittest.mock import patch
            from app.startup import configure_matplotlib_cache
            original = os.environ['MPLCONFIGDIR']
            configure_matplotlib_cache()
            assert os.environ['MPLCONFIGDIR'] == original
            sys.frozen = True
            with patch('app.startup.os.makedirs', side_effect=PermissionError('read only')):
                configure_matplotlib_cache()
            print(json.dumps({'preserved': os.environ['MPLCONFIGDIR'] == original}))
        """)
        self.assertTrue(result["preserved"])

    def test_solver_dispatch_keeps_opengl_options_and_never_starts_gui(self):
        result = self.run_isolated("""
            import json, runpy, sys, types
            opengl = types.ModuleType('OpenGL')
            opengl.ERROR_CHECKING = opengl.ERROR_LOGGING = True
            sys.modules['OpenGL'] = opengl
            solver = types.ModuleType('app.solver_process')
            observed = {}
            def solver_main(argv):
                observed.update(argv=argv[1:],
                                error_checking=opengl.ERROR_CHECKING,
                                error_logging=opengl.ERROR_LOGGING,
                                qt_loaded='PyQt6' in sys.modules,
                                startup_loaded='app.startup' in sys.modules)
                return 17
            solver.main = solver_main
            sys.modules['app.solver_process'] = solver
            sys.argv = ['app/main.py', '--run-solver', 'model.json']
            try:
                runpy.run_path('app/main.py', run_name='__main__')
            except SystemExit as exc:
                observed['exit_code'] = exc.code
            print(json.dumps(observed))
        """)
        self.assertEqual(result, {
            "argv": ["--run-solver", "model.json"], "error_checking": False,
            "error_logging": False, "qt_loaded": False,
            "startup_loaded": False, "exit_code": 17,
        })


if __name__ == "__main__":
    unittest.main()
