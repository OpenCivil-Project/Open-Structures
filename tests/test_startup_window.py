"""Actual window startup checks with Qt and preferences isolated per process."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
WINDOW_SETUP = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'app'))
from app.startup import create_startup_context
context = create_startup_context([], show_splash=False)
from app import main
assert main._startup_context is None
window = main.MainWindow()
"""


class StartupWindowTests(unittest.TestCase):
    def run_window_script(self, source, setup=WINDOW_SETUP):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            temporary = home / "tmp"
            temporary.mkdir()
            env = os.environ.copy()
            env.update({
                "QT_QPA_PLATFORM": "offscreen",
                "HOME": str(home), "USERPROFILE": str(home),
                "LOCALAPPDATA": str(home / "local"),
                "XDG_CACHE_HOME": str(home / "cache"),
                "MPLCONFIGDIR": str(home / "matplotlib"),
                "TEMP": str(temporary), "TMP": str(temporary),
            })
            result = subprocess.run(
                [sys.executable, "-B", "-c", setup + textwrap.dedent(source)],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=90,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_window_keeps_two_panes_and_defers_optional_startup_features(self):
        self.run_window_script("""
            assert window.canvas_splitter.count() == 2
            assert window.canvas_splitter.widget(0) is window.canvas_frame1
            assert window.canvas_splitter.widget(1) is window.canvas_frame2
            assert window.welcome_overlay.parentWidget() is window.central_widget
            assert not window.canvas2_visible
            assert window.cmd_palette is None
            assert not hasattr(window, 'sound_effect')
            from PyQt6.QtGui import QResizeEvent
            from unittest.mock import Mock
            reposition = Mock(wraps=window._reposition_welcome_overlay)
            window._reposition_welcome_overlay = reposition
            size = window.canvas_splitter.size()
            context.app.sendEvent(window.canvas_splitter, QResizeEvent(size, size))
            reposition.assert_called_once()
            for name in ('PyQt6.QtMultimedia', 'PyQt6.QtMultimediaWidgets',
                         'app.auth.manager', 'app.ui.command_palette'):
                assert name not in sys.modules, name
        """)

    def test_single_rich_text_label_retains_all_existing_notice_content(self):
        self.run_window_script("""
            from PyQt6.QtCore import Qt
            from PyQt6.QtGui import QTextDocument
            from PyQt6.QtWidgets import QLabel, QWidget
            container = window.welcome_overlay.findChild(QWidget, 'notes_container')
            assert container is not None
            labels = container.findChildren(QLabel)
            assert len(labels) == 1, len(labels)
            label = labels[0]
            assert label.textFormat() == Qt.TextFormat.RichText
            assert label.wordWrap()
            document = QTextDocument()
            document.setHtml(label.text())
            normalize = lambda text: ' '.join(text.split())
            content = normalize(document.toPlainText())
            for title, detail in main.NOTICES:
                assert normalize(title) in content, title
                assert normalize(detail) in content, title
            for release in main.RELEASE_NOTES:
                assert normalize(release['version']) in content, release['version']
                assert normalize(release['date']) in content, release['date']
                for _, detail in release['items']:
                    assert normalize(detail) in content, detail
        """)

    def test_palette_and_animation_sound_are_created_once_on_request(self):
        self.run_window_script("""
            from types import ModuleType, SimpleNamespace
            from unittest.mock import Mock, patch
            assert window.cmd_palette is None
            palette = window._get_command_palette()
            assert palette is window._get_command_palette()
            assert window.cmd_palette is palette
            assert palette.main_window is window
            assert not palette.isVisible()

            assert not hasattr(window, 'sound_effect')
            effect = Mock()
            effect_class = Mock(return_value=effect)
            effect_class.Loop = SimpleNamespace(Infinite=SimpleNamespace(value=-1))
            multimedia = ModuleType('PyQt6.QtMultimedia')
            multimedia.QSoundEffect = effect_class
            with patch.dict(sys.modules, {multimedia.__name__: multimedia}):
                sound = window._animation_sound()
                assert sound is effect
                assert window._animation_sound() is effect
            effect_class.assert_called_once_with(window)
            effect.setLoopCount.assert_called_once_with(-1)
            effect.setVolume.assert_called_once_with(0.5)
        """)

    def test_window_reports_gui_construction_progress_only_during_startup(self):
        self.run_window_script("""
            from PyQt6.QtCore import QThread
            reports = []
            def report(message):
                assert QThread.currentThread() == context.app.thread()
                reports.append(message)
            another = main.MainWindow(startup_progress=report)
            assert len(reports) >= 3, reports
            assert any('viewport' in message.lower() for message in reports), reports
            assert another._startup_progress is None
            assert another.canvas_splitter.count() == 2
        """)

    def test_main_handoff_waits_for_project_and_handles_sign_in_outcomes(self):
        source = """
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PyQt6.QtCore import QTimer
            from PyQt6.QtWidgets import QWidget, QMessageBox
            from app import auth as auth_module
            mode = MODE
            state = {'login_calls': 0, 'restores': 0, 'finished': False,
                     'loaded': False, 'profile': False, 'tree': False, 'errors': []}
            app = context.app
            original_quit_setting = app.quitOnLastWindowClosed()
            context.ipc = Mock()
            context.session_restored = mode == 'restored'
            context.finish_step('session')
            class PreparedAuth:
                def restore_session(self):
                    state['restores'] += 1
                    raise AssertionError('Prepared session must not be restored on GUI thread')
                def login(self, parent=None, *, restore_saved=True):
                    state['login_calls'] += 1
                    assert parent is None and restore_saved is False
                    assert context.splash is not None and not context.splash.isVisible()
                    assert app.quitOnLastWindowClosed() is False
                    if mode == 'error':
                        raise RuntimeError('sign-in setup failed')
                    return mode != 'cancel'
            context.auth_manager = PreparedAuth()
            class FakeModel:
                def __init__(self, name):
                    self.graphics_settings = {}
                def load_from_file(self, path):
                    assert context.splash is not None and context.splash.isVisible()
                    assert state['profile']
                    state['loaded'] = True
            class FakeWindow(QWidget):
                def __init__(self, startup_progress=None):
                    super().__init__()
                    assert callable(startup_progress)
                    startup_progress('Building test workspace')
                    self.model = None
                    self.undo_stack = Mock()
                    self.terminal_panel = Mock()
                    self.canvas = Mock()
                    self.status = Mock()
                    self.model_tree = SimpleNamespace(refresh=self.refresh_tree)
                    self.graphics_settings = {}
                    for name in ('draw_both_canvases', 'update_yield_lines',
                                 'set_interface_state', 'update_window_title',
                                 '_record_recent_project'):
                        setattr(self, name, Mock())
                def refresh_tree(self):
                    assert context.splash is not None and context.splash.isVisible()
                    assert state['loaded']
                    state['tree'] = True
            def create_profile(manager, parent):
                assert manager is context.auth_manager
                assert context.splash is not None and context.splash.isVisible()
                state['profile'] = True
                return Mock()
            real_finish = context.finish
            def finish(window):
                assert state['loaded'] and state['tree'] and state['profile']
                assert context.splash.completed_steps == context.splash.total_steps
                real_finish(window)
                state['finished'] = window.isVisible() and context.splash is None
                QTimer.singleShot(0, app.quit)
            context.finish = finish
            project = Path.home() / 'startup-test.mf'
            project.write_bytes(b'handled by FakeModel')
            def show_error(parent, title, message):
                state['errors'].append(message)
                return QMessageBox.StandardButton.Ok
            with patch.object(main, 'MainWindow', FakeWindow), \
                 patch.object(main, 'StructuralModel', FakeModel), \
                 patch.object(auth_module, 'UserProfileWidget', create_profile), \
                 patch.object(QMessageBox, 'critical', show_error), \
                 patch.object(sys, 'argv', ['OpenStructures', str(project)]):
                assert main.main(startup=context, run_event_loop=False) is None
                QTimer.singleShot(8000, lambda: app.exit(99))
                code = app.exec()
            assert code == (1 if mode == 'error' else 0), (code, state)
            assert state['restores'] == 0
            assert state['login_calls'] == (0 if mode == 'restored' else 1)
            assert app.quitOnLastWindowClosed() == original_quit_setting
            assert context.splash is None
            if mode in ('restored', 'sign_in'):
                assert state['finished'] and state['loaded'] and not state['errors'], state
            else:
                assert not state['finished'] and not state['loaded'] and not state['profile'], state
                assert not app._main_window.isVisible()
                if mode == 'error':
                    assert len(state['errors']) == 1
                    assert 'sign-in setup failed' in state['errors'][0]
                else:
                    assert not state['errors']
        """
        setup = WINDOW_SETUP.replace('show_splash=False', 'show_splash=True').replace(
            'window = main.MainWindow()', '')
        for mode in ('restored', 'sign_in', 'cancel', 'error'):
            with self.subTest(mode=mode):
                self.run_window_script(source.replace('MODE', repr(mode)), setup=setup)


if __name__ == "__main__":
    unittest.main()
