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
    def run_window_script(self, source):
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
                [sys.executable, "-B", "-c", WINDOW_SETUP + textwrap.dedent(source)],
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


if __name__ == "__main__":
    unittest.main()
