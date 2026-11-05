"""Start the existing intro using only Qt, before loading desktop tools."""

import json
import os
import sys
from importlib import import_module

from PyQt6.QtCore import Qt, QBuffer, QByteArray, QFile, QIODevice, QThread, pyqtSignal
from PyQt6.QtGui import QImageReader, QMovie, QSurfaceFormat
from PyQt6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget


class VideoSplash(QWidget):
    """Play the existing GIF once without loading a multimedia backend."""

    finished = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, animation_path):
        super().__init__(None, Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle("Open//Structures")
        self.setFixedSize(800, 450)
        self.setStyleSheet("background: black;")
        self.completed = False
        self._started = False
        self._cleaned_up = False
        self.animation_path = animation_path

        self.label = QLabel(self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)

        # Keep only the compressed GIF in memory. Remove its repeat extension
        # from this private copy so Qt emits finished naturally after one play.
        # Per-frame Python callbacks would contend with the importer's GIL.
        data = QByteArray()
        animation_file = QFile(animation_path)
        if animation_file.open(QIODevice.OpenModeFlag.ReadOnly):
            data = animation_file.readAll()
            animation_file.close()
        for identifier in (b"NETSCAPE2.0", b"ANIMEXTS1.0"):
            marker = b"!\xff\x0b" + identifier
            start = data.indexOf(marker)
            if start < 0:
                continue
            end = start + len(marker)
            while end < data.size():
                block_size = data[end][0]
                end += 1
                if block_size == 0:
                    data.remove(start, end - start)
                    break
                end += block_size
        self._animation_buffer = QBuffer(self)
        self._animation_buffer.setData(data)
        self._animation_buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self.movie = QMovie(self._animation_buffer, QByteArray(b"gif"), self)
        self.movie.setCacheMode(QMovie.CacheMode.CacheNone)
        self.movie.setSpeed(206)
        image_size = QImageReader(animation_path).size()
        if image_size.isValid():
            self.movie.setScaledSize(image_size.scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatio,
            ))
        self.label.setMovie(self.movie)
        self.movie.finished.connect(self._complete)
        self.movie.error.connect(self._complete)
        self.movie.jumpToFrame(0)

        screen = QApplication.primaryScreen()
        if screen is not None:
            self.move(screen.availableGeometry().center() - self.rect().center())

    def start(self):
        if self._started or self._cleaned_up or self.completed:
            return
        if not self.movie.isValid():
            self._complete()
            return
        self._started = True
        self.movie.start()

    def _complete(self, *_):
        if self.completed or self._cleaned_up:
            return
        self.completed = True
        self.cleanup_player()
        self.finished.emit()

    def cleanup_player(self):
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._started = False
        self.movie.stop()

    def closeEvent(self, event):
        self.cleanup_player()
        self.closed.emit()
        super().closeEvent(event)


class StartupContext:
    def __init__(self, app, splash, theme, ipc=None, is_secondary=False):
        self.app = app
        self.splash = splash
        self.theme = theme
        self.ipc = ipc
        self.is_secondary = is_secondary

    def close_splash(self):
        if self.splash is not None:
            splash = self.splash
            self.splash = None
            # close() can synchronously trigger application shutdown; detach
            # first so aboutToQuit cannot close the same widget recursively.
            splash.cleanup_player()
            splash.close()
            splash.deleteLater()


def configure_matplotlib_cache():
    """Replace PyInstaller's temporary font cache before any plotting import."""
    if not getattr(sys, "frozen", False):
        return
    if sys.platform == "win32":
        cache_root = os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"), "AppData", "Local"
        )
    else:
        cache_root = os.environ.get("XDG_CACHE_HOME") or os.path.join(
            os.path.expanduser("~"), ".cache"
        )
    cache_dir = os.path.join(cache_root, "OpenStructures", "Cache", "matplotlib")
    try:
        os.makedirs(cache_dir, exist_ok=True)
    except OSError:
        # Matplotlib can still use the temporary directory if storage is unavailable.
        return
    os.environ["MPLCONFIGDIR"] = cache_dir


def create_startup_context(argv=None, show_splash=True, check_ipc=False):
    configure_matplotlib_cache()
    arguments = sys.argv if argv is None else argv

    theme = "Light"
    msaa_level = 1
    prefs_path = os.path.join(os.path.expanduser("~"), ".OpenStructures_prefs.json")
    try:
        with open(prefs_path, encoding="utf-8") as stream:
            prefs = json.load(stream)
        msaa_level = int(prefs.get("msaa_level", 1))
        theme = prefs.get("ui_theme", "Light")
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        pass

    app = QApplication.instance()
    if app is None:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "metu.civil.OpenCivil.v03"
            )
            platform = os.environ.get("QT_QPA_PLATFORM", "windows").split(":darkmode=")[0]
            os.environ["QT_QPA_PLATFORM"] = f"{platform}:darkmode=0"

        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        fmt = QSurfaceFormat()
        fmt.setSamples({0: 0, 1: 4, 2: 8, 3: 16, 4: 2, 5: 0}.get(msaa_level, 0))
        fmt.setDepthBufferSize(24)
        QSurfaceFormat.setDefaultFormat(fmt)
        app = QApplication(arguments)
        app.setProperty("os_ui_theme", theme)
    else:
        theme = app.property("os_ui_theme") or theme

    ipc = None
    is_secondary = False
    if check_ipc:
        from app.ipc import IPCManager
        ipc = IPCManager()
        is_secondary = ipc.connect_to_primary()
        if not is_secondary:
            ipc.start_server()

    is_solid_viewer = getattr(sys, "frozen", False) and any(
        argument.endswith(".pkl") and os.path.exists(argument)
        for argument in arguments
    )
    splash = None
    if show_splash and not is_secondary and not is_solid_viewer:
        if getattr(sys, "frozen", False):
            root = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        else:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        animation_path = os.path.join(root, "app", "graphic", "Animation.gif")
        if os.path.isfile(animation_path):
            intro = VideoSplash(animation_path)
            if intro.movie.isValid() and not intro.completed:
                splash = intro
                splash.show()
                splash.start()
                app.processEvents()
            else:
                intro.cleanup_player()
                intro.deleteLater()

    return StartupContext(app, splash, theme, ipc, is_secondary)


class _DesktopLoader(QThread):
    """Import class definitions and numerical modules without blocking the GIF."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.module = None
        self.error = None

    def run(self):
        try:
            self.module = import_module("app.main")
        except Exception as exc:
            self.error = str(exc)


def run_startup():
    """Keep the GUI event loop free until the intro and desktop imports finish."""
    startup = create_startup_context(check_ipc=True)
    app = startup.app
    loader = _DesktopLoader(app)
    launched = False
    app._startup_loader = loader
    app._startup_context = startup

    def report_error(message):
        nonlocal launched
        from PyQt6.QtWidgets import QMessageBox
        launched = True
        startup.close_splash()
        QMessageBox.critical(None, "Open//Structures", f"Unable to start the application.\n{message}")
        app.exit(1)

    def launch_when_ready():
        nonlocal launched
        if launched or loader.isRunning() or loader.module is None:
            return
        if startup.splash is not None and not startup.splash.completed:
            return
        launched = True
        try:
            # Widgets, icon fonts, styling and OpenGL contexts belong to the
            # GUI thread. Only imports ran in the loader thread.
            result = loader.module.main(startup=startup, run_event_loop=False)
        except Exception as exc:
            report_error(str(exc))
            return
        if result is not None:
            startup.close_splash()
            app.exit(result)

    def imports_finished():
        if loader.error is not None:
            report_error(loader.error)
        else:
            launch_when_ready()

    loader.finished.connect(imports_finished)
    if startup.splash is not None:
        startup.splash.finished.connect(launch_when_ready)
        startup.splash.closed.connect(lambda: app.quit() if not launched else None)
    app.aboutToQuit.connect(startup.close_splash)
    loader.start(QThread.Priority.LowPriority)
    try:
        return app.exec()
    finally:
        # An early close must not destroy a running QThread or QApplication
        # underneath a native module import.
        loader.wait()
        startup.close_splash()
        app._startup_loader = None
        app._startup_context = None
