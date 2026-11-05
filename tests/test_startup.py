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
            from pathlib import Path
            from PyQt6.QtGui import QMovie
            from PyQt6.QtTest import QTest
            from PyQt6.QtWidgets import QApplication
            from app.startup import VideoSplash, create_startup_context
            assert QApplication.instance() is None
            first = create_startup_context([])
            app = first.app
            splash = first.splash
            assert isinstance(splash, VideoSplash) and splash.isVisible()
            assert (splash.width(), splash.height()) == (800, 450)
            assert splash.label.text() == ''
            assert Path(splash.animation_path).resolve() == Path('app/graphic/Animation.gif').resolve()
            assert splash.movie.speed() == 206
            assert splash.movie.cacheMode() == QMovie.CacheMode.CacheNone
            assert splash.movie.scaledSize().width() == 800
            assert splash.movie.scaledSize().height() < 450
            frames = []
            splash.movie.frameChanged.connect(frames.append)
            QTest.qWait(200)
            assert any(frame > 0 for frame in frames), frames
            assert splash.movie.state() == QMovie.MovieState.Running
            first.close_splash()
            first.close_splash()
            assert first.splash is None and not splash.isVisible()
            assert splash.movie.state() == QMovie.MovieState.NotRunning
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

    def test_gif_completes_once_and_cleanup_is_idempotent(self):
        result = self.run_isolated("""
            import json, time
            from PyQt6.QtGui import QMovie
            from PyQt6.QtTest import QTest
            from app.startup import create_startup_context
            context = create_startup_context([])
            splash = context.splash
            assert splash.movie.loopCount() == 0
            finished = []
            splash.finished.connect(lambda: finished.append(True))
            splash.movie.setSpeed(10000)
            deadline = time.monotonic() + 6
            while not splash.completed and time.monotonic() < deadline:
                QTest.qWait(50)
            assert splash.completed, splash.movie.currentFrameNumber()
            assert splash.movie.state() == QMovie.MovieState.NotRunning
            splash.movie.finished.emit()
            splash.start()
            splash.cleanup_player()
            splash.cleanup_player()
            assert splash.movie.state() == QMovie.MovieState.NotRunning
            context.close_splash()
            print(json.dumps({'finished_count': len(finished)}))
        """)
        self.assertEqual(result["finished_count"], 1)

    def test_ipc_is_checked_once_and_secondary_and_solid_viewer_skip_intro(self):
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

    def test_missing_or_invalid_gif_has_no_replacement_splash(self):
        result = self.run_isolated("""
            import json, sys
            from pathlib import Path
            from app.startup import create_startup_context
            sys.frozen = True
            sys._MEIPASS = str(Path.home())
            missing = create_startup_context([])
            assert missing.splash is None
            animation = Path.home() / 'app' / 'graphic' / 'Animation.gif'
            animation.parent.mkdir(parents=True)
            animation.write_bytes(b'invalid gif')
            invalid = create_startup_context([])
            assert invalid.splash is None and invalid.app is missing.app
            print(json.dumps({'skipped': True}))
        """)
        self.assertTrue(result["skipped"])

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
