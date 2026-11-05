"""Show a native splash while real desktop initialization runs."""

import json
import math
import os
import sys
from functools import wraps
from importlib import import_module

from PyQt6.QtCore import (
    Qt, QElapsedTimer, QLineF, QPointF, QRectF, QThread, QTimer,
    pyqtSignal, pyqtSlot, QObject,
)
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QLinearGradient, QPen, QPixmap,
    QPolygonF, QRadialGradient, QSurfaceFormat,
)
from PyQt6.QtWidgets import QApplication, QSplashScreen, QWidget


# Completed units of work, not estimates of elapsed time. A slow import or
# network check never advances the bar until that work returns.
STARTUP_STEPS = {
    "libraries": "Loading numerical libraries...",
    "model": "Loading structural model...",
    "graphics": "Loading 3D graphics...",
    "desktop": "Loading desktop tools...",
    "session": "Checking saved session...",
    "theme": "Applying appearance...",
    "workspace": "Building workspace...",
    "project": "Preparing project...",
}


class LoadingSplash(QSplashScreen):
    """Resolution-independent branding with progress supplied by startup work."""

    closed = pyqtSignal()

    def __init__(self, app_version=""):
        canvas = QPixmap(800, 450)
        canvas.fill(QColor("#0d121b"))
        super().__init__(canvas, Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.app_version = str(app_version)
        self.setWindowTitle("Open//Structures" + (f" v{self.app_version}" if self.app_version else ""))
        self.completed_steps = 0
        self.total_steps = len(STARTUP_STEPS)
        self.status = "Starting Open//Structures..."
        # Visuals use wall-clock time independently of loading progress. A late
        # frame catches up rather than stretching the intro or delaying launch.
        self._animation_clock = QElapsedTimer()
        self._animation_timer = QTimer(self)
        self._animation_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._animation_timer.setInterval(16)
        self._animation_timer.timeout.connect(self.update)
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.move(screen.availableGeometry().center() - self.rect().center())

    def set_progress(self, completed_steps, message):
        self.completed_steps = max(0, min(self.total_steps, completed_steps))
        self.status = message
        self.setAccessibleName(f"{self.windowTitle()} startup")
        self.setAccessibleDescription(
            f"{message} {self.completed_steps} of {self.total_steps} stages complete."
        )
        # QSplashScreen.repaint() also pumps the application's event queue.
        # Use QWidget's paint-only implementation so a progress report cannot
        # dispatch input/timers into a partially constructed MainWindow.
        QWidget.repaint(self)

    def set_version(self, app_version):
        self.app_version = str(app_version)
        self.setWindowTitle("Open//Structures" + (f" v{self.app_version}" if self.app_version else ""))
        self.set_progress(self.completed_steps, self.status)

    @staticmethod
    def _font(size, *, bold=False, spacing=0):
        font = QFont("Segoe UI")
        font.setPixelSize(size)
        if bold:
            font.setWeight(QFont.Weight.Bold)
        if spacing:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        return font

    @staticmethod
    def _reveal(elapsed, start, duration):
        value = max(0.0, min(1.0, (elapsed - start) / duration))
        return value * value * (3.0 - 2.0 * value)

    @staticmethod
    def _settle(elapsed, start, duration):
        """A small ease-out bias gives movement a softer arrival, without bounce."""
        value = max(0.0, min(1.0, (elapsed - start) / duration))
        smooth = value * value * (3.0 - 2.0 * value)
        cubic_out = 1.0 - (1.0 - value) ** 3
        return 0.7 * smooth + 0.3 * cubic_out

    def _draw_background(self, painter, elapsed):
        seconds = elapsed / 1000.0
        painter.save()
        painter.setOpacity(self._reveal(elapsed, 0, 650))
        # Broad pools of blue light give the dark surface depth. The breathing
        # is slow; only the slim travelling highlights draw the eye during load.
        glow = QRadialGradient(QPointF(610 + 18 * math.sin(seconds * 0.22), 130), 420)
        glow.setColorAt(0, QColor(0, 100, 176, int(50 + 7 * math.sin(seconds * 0.7))))
        glow.setColorAt(0.5, QColor(0, 69, 126, 23))
        glow.setColorAt(1, QColor(0, 45, 91, 0))
        painter.fillRect(QRectF(0, 0, 800, 450), glow)
        rim = QRadialGradient(QPointF(245, 330), 280)
        rim.setColorAt(0, QColor(0, 83, 141, 20))
        rim.setColorAt(1, QColor(0, 55, 112, 0))
        painter.fillRect(QRectF(0, 0, 800, 450), rim)
        # Slow parallax and sparse travelling highlights keep the original
        # blue structural threads alive without competing with the wordmark.
        lines = (
            (-100, 125, 275, -55, 170), (-60, 157, 600, -65, 150),
            (-30, 170, 905, -10, 135), (-50, 182, 860, 25, 155),
            (-20, 192, 740, -50, 120), (-40, 211, 905, 43, 130),
            (-90, 238, 810, 68, 95), (-10, 269, 920, 65, 100),
            (-40, 303, 890, 112, 90), (-50, 345, 845, 151, 80),
            (-20, 355, 890, 196, 60), (90, 102, 360, -30, 115),
        )
        for index, (x1, y1, x2, y2, alpha) in enumerate(lines):
            drift = 11 * math.sin(seconds * 0.38 + index * 0.7)
            line = QLineF(x1, y1 + drift, x2, y2 + drift * 0.4)
            color = QColor("#196a8c")
            color.setAlpha(min(255, alpha + 18))
            painter.setPen(QPen(color, 1.7))
            painter.drawLine(line)
            if index in (0, 2, 5, 8):
                position = (seconds / 7 + index * 0.23) % 1.35 - 0.2
                start, end = line.pointAt(position), line.pointAt(position + 0.18)
                glow = QLinearGradient(start, end)
                glow.setColorAt(0, QColor(38, 147, 198, 0))
                glow.setColorAt(0.5, QColor(56, 173, 225, 170))
                glow.setColorAt(1, QColor(38, 147, 198, 0))
                painter.setPen(QPen(glow, 2.0))
                painter.drawLine(QLineF(start, end))
        painter.restore()

    def _draw_wordmark(self, painter, elapsed):
        font = self._font(72, bold=True)
        font.setStretch(85)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        open_width = metrics.horizontalAdvance("OPEN")
        structures_width = metrics.horizontalAdvance("STRUCTURES")
        separator_width = 64
        x = (800 - open_width - separator_width - structures_width) / 2
        separator_center = x + open_width + separator_width / 2

        # OPEN leads the entrance. Its fixed position anchors the logo while
        # STRUCTURES glides left into place and the upright bars become slashes.
        open_reveal = self._reveal(elapsed, 60, 460)
        painter.save()
        painter.setOpacity(open_reveal)
        painter.setPen(QColor("#f5f8fb"))
        painter.drawText(QPointF(x, 167 + 6 * (1 - open_reveal)), "OPEN")
        painter.restore()

        # Actual vector bars turn from || to //. The final separator is part
        # of the drawing, so there is no glyph swap or jump at the end.
        painter.save()
        painter.setOpacity(self._reveal(elapsed, 300, 300))
        painter.setPen(Qt.PenStyle.NoPen)
        tilt = self._settle(elapsed, 620, 680)
        skew = 14 * tilt
        white, blue = QColor("#f5f8fb"), QColor("#108fd2")
        bar_color = QColor.fromRgbF(
            white.redF() + (blue.redF() - white.redF()) * tilt,
            white.greenF() + (blue.greenF() - white.greenF()) * tilt,
            white.blueF() + (blue.blueF() - white.blueF()) * tilt,
        )
        bar_fill = QLinearGradient(0, 103, 0, 179)
        bar_fill.setColorAt(0, bar_color.lighter(115))
        bar_fill.setColorAt(1, bar_color)
        painter.setBrush(bar_fill)
        for offset in (-12, 12):
            cx = separator_center + offset
            painter.drawPolygon(QPolygonF([
                QPointF(cx - 4 + skew, 103), QPointF(cx + 4 + skew, 103),
                QPointF(cx + 4 - skew, 179), QPointF(cx - 4 - skew, 179),
            ]))
        painter.restore()

        reveal = self._reveal(elapsed, 640, 620)
        slide = self._settle(elapsed, 620, 780)
        painter.save()
        painter.setOpacity(reveal)
        text_origin = QPointF(x + open_width + separator_width + 72 * (1 - slide), 167)
        lettering = QLinearGradient(0, 110, 0, 170)
        lettering.setColorAt(0, QColor("#30a6e6"))
        lettering.setColorAt(0.45, QColor("#0e8bce"))
        lettering.setColorAt(1, QColor("#0768a2"))
        painter.setPen(QPen(QBrush(lettering), 1))
        painter.drawText(text_origin, "STRUCTURES")
        painter.restore()

        painter.save()
        painter.setOpacity(self._reveal(elapsed, 1280, 480))
        painter.setFont(self._font(13, spacing=4))
        painter.setPen(QColor("#8799ac"))
        painter.drawText(QRectF(0, 194, 800, 25), Qt.AlignmentFlag.AlignCenter,
                         "STRUCTURAL ANALYSIS PROGRAM")
        painter.restore()

    def drawContents(self, painter):
        elapsed = self._animation_clock.elapsed() if self._animation_clock.isValid() else 0
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setRenderHint(painter.RenderHint.TextAntialiasing)
        painter.scale(self.width() / 800, self.height() / 450)
        background = QLinearGradient(0, 0, 800, 450)
        background.setColorAt(0, QColor("#080f19"))
        background.setColorAt(1, QColor("#0d192a"))
        painter.fillRect(QRectF(0, 0, 800, 450), background)

        self._draw_background(painter, elapsed)
        self._draw_wordmark(painter, elapsed)

        painter.save()
        painter.setOpacity(self._reveal(elapsed, 200, 500))
        painter.setFont(self._font(13, spacing=0.5))
        painter.setPen(QColor("#a2b5c9"))
        message = QFontMetricsF(painter.font()).elidedText(
            self.status, Qt.TextElideMode.ElideRight, 380,
        )
        painter.drawText(QRectF(190, 262, 420, 28), Qt.AlignmentFlag.AlignLeft, message)
        # An activity pulse shows that startup is alive. It never affects the
        # bar, which still advances only when a real loading stage completes.
        painter.setPen(Qt.PenStyle.NoPen)
        for index in range(3):
            pulse = (1 + math.sin(elapsed / 260 - index * 0.8)) / 2
            painter.setBrush(QColor(68, 159, 207, int(65 + 150 * pulse)))
            painter.drawEllipse(QPointF(588 + index * 8, 272), 1.6, 1.6)
        painter.fillRect(QRectF(190, 304, 420, 2), QColor("#263344"))
        width = 420 * self.completed_steps / self.total_steps
        if width:
            painter.fillRect(QRectF(190, 301, width, 8), QColor(0, 142, 215, 12))
            bar = QLinearGradient(190, 0, 190 + width, 0)
            bar.setColorAt(0, QColor("#006fb4"))
            bar.setColorAt(1, QColor("#24adee"))
            painter.fillRect(QRectF(190, 304, width, 2), bar)
            painter.fillRect(QRectF(190 + width - 2, 303, 2, 4), QColor("#8ddfff"))
        painter.setFont(self._font(10, spacing=1))
        painter.setPen(QColor("#5f91ae"))
        painter.drawText(QRectF(190, 317, 420, 20), Qt.AlignmentFlag.AlignRight,
                         f"{self.completed_steps} / {self.total_steps}")
        painter.restore()
        painter.save()
        painter.setOpacity(self._reveal(elapsed, 1350, 500))
        painter.setFont(self._font(10, spacing=2))
        painter.setPen(QColor("#687e95"))
        footer = "Open//Civil"
        if self.app_version:
            footer = f"v{self.app_version}  ·  {footer}"
        painter.drawText(QRectF(0, 375, 800, 24), Qt.AlignmentFlag.AlignCenter,
                         footer)
        painter.restore()

    def showEvent(self, event):
        if not self._animation_clock.isValid():
            self._animation_clock.start()
        self._animation_timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._animation_timer.stop()
        super().hideEvent(event)

    def mousePressEvent(self, event):
        # QSplashScreen normally hides on click, even while work is unfinished.
        event.accept()

    def closeEvent(self, event):
        self._animation_timer.stop()
        self.closed.emit()
        super().closeEvent(event)


class StartupContext(QObject):
    def __init__(self, app, splash, theme, ipc=None, is_secondary=False,
                 is_solid_viewer=False):
        super().__init__(app)
        self.app = app
        self.splash = splash
        self.theme = theme
        self.ipc = ipc
        self.is_secondary = is_secondary
        self.is_solid_viewer = is_solid_viewer
        self.auth_manager = None
        self.session_restored = None
        self.cancelled = False
        self._completed_steps = set()
        self._status = "Starting Open//Structures..."
        self._failed = False

    @pyqtSlot(str)
    def set_version(self, app_version):
        self.app.setApplicationVersion(str(app_version))
        if self.splash is not None:
            self.splash.set_version(app_version)

    @pyqtSlot(str)
    def begin_step(self, key, message=None):
        self.set_status(message or STARTUP_STEPS[key])

    @pyqtSlot(str)
    def finish_step(self, key):
        if key not in STARTUP_STEPS:
            raise ValueError(f"Unknown startup step: {key}")
        self._completed_steps.add(key)
        self.set_status(self._status)

    def set_status(self, message):
        self._status = message
        if self.splash is not None:
            self.splash.set_progress(len(self._completed_steps), message)

    def hide_splash(self):
        if self.splash is not None:
            self.splash.hide()

    def show_splash(self):
        if self.splash is not None:
            self.splash.show()
            self.splash.raise_()

    def finish(self, window):
        self.set_status("Ready")
        if self.splash is not None:
            # Qt waits for the real destination window to be exposed.
            splash = self.splash
            self.splash = None
            splash.finish(window)
            splash.deleteLater()

    def close_splash(self):
        if self.splash is not None:
            splash = self.splash
            self.splash = None
            # Detach first: close() can synchronously trigger aboutToQuit.
            splash.close()
            splash.deleteLater()

    def report_error(self, message):
        if self._failed:
            return
        from PyQt6.QtWidgets import QMessageBox
        self._failed = True
        self.close_splash()
        QMessageBox.critical(None, "Open//Structures",
                             f"Unable to start the application.\n{message}")
        self.app.exit(1)

    def guard(self, callback):
        @wraps(callback)
        def guarded(*args, **kwargs):
            if self.cancelled:
                return None
            try:
                return callback(*args, **kwargs)
            except Exception as exc:
                self.report_error(str(exc))
        return guarded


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
        return
    os.environ["MPLCONFIGDIR"] = cache_dir


def create_startup_context(argv=None, show_splash=True, check_ipc=False, app_version=""):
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
        # On Windows Qt otherwise inherits python.exe's file version. Only
        # publish the release supplied by main.py, never the interpreter version.
        app.setApplicationVersion(str(app_version))
        app.setProperty("os_ui_theme", theme)
    else:
        theme = app.property("os_ui_theme") or theme
    if app_version:
        app.setApplicationVersion(str(app_version))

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
        from app.splash_focus import present_splash_once
        splash = LoadingSplash(app_version)
        splash.show()
        present_splash_once(splash)
        app.processEvents()

    return StartupContext(app, splash, theme, ipc, is_secondary, is_solid_viewer)


class _DesktopLoader(QThread):
    """Import modules and restore credentials; never construct GUI objects."""

    step_started = pyqtSignal(str)
    step_finished = pyqtSignal(str)
    version_loaded = pyqtSignal(str)

    def __init__(self, parent=None, *, restore_session=True):
        super().__init__(parent)
        self.module = None
        self.error = None
        self.auth_manager = None
        self.session_restored = None
        self._restore_session = restore_session

    def run(self):
        try:
            for key, modules in (
                ("libraries", ("numpy", "scipy")),
                ("model", ("core.model",)),
                ("graphics", ("app.canvas",)),
                ("desktop", ("app.main",)),
            ):
                if self.isInterruptionRequested():
                    return
                self.step_started.emit(key)
                if key == "graphics":
                    import OpenGL
                    OpenGL.ERROR_CHECKING = False
                    OpenGL.ERROR_LOGGING = False
                for name in modules:
                    module = import_module(name)
                    if name == "app.main":
                        self.module = module
                        # Console entry points learn the same version as soon as
                        # desktop definitions load, without importing them early.
                        version = getattr(module, "APP_VERSION", "")
                        if version:
                            self.version_loaded.emit(str(version))
                self.step_finished.emit(key)
            if self._restore_session and not self.isInterruptionRequested():
                self.step_started.emit("session")
                manager_module = import_module("app.auth.manager")
                self.auth_manager = manager_module.GoogleAuthManager()
                self.session_restored = self.auth_manager.restore_session()
                self.step_finished.emit("session")
        except Exception as exc:
            self.error = str(exc)


def run_startup(app_version=""):
    """Launch as soon as dependencies are ready, with no animation gate."""
    # Installed console scripts and python -m must also resolve legacy
    # app-local imports, just like the script/PyInstaller entry point.
    app_dir = os.path.dirname(os.path.abspath(__file__))
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)

    startup = create_startup_context(check_ipc=True, app_version=app_version)
    app = startup.app
    loader = _DesktopLoader(app, restore_session=not startup.is_solid_viewer)
    launched = False
    cancelled = False
    app._startup_loader = loader
    app._startup_context = startup

    def cancel_loading():
        nonlocal cancelled
        # Intentional handoff/error cleanup detaches the splash before closing
        # it. A user close still owns it, including during deferred GUI setup.
        if not launched or startup.splash is not None:
            cancelled = True
            startup.cancelled = True
            loader.requestInterruption()
            app.quit()

    def imports_finished():
        nonlocal launched
        if launched or cancelled:
            return
        launched = True
        if loader.error is not None:
            startup.report_error(loader.error)
            return
        if loader.module is None:
            startup.report_error("Desktop initialization did not complete.")
            return
        startup.auth_manager = loader.auth_manager
        startup.session_restored = loader.session_restored
        version = getattr(loader.module, "APP_VERSION", "")
        if version:
            startup.set_version(version)
        try:
            # Widgets, icon fonts, styling and OpenGL contexts stay on the GUI
            # thread. Session file/network I/O has finished in the worker.
            result = loader.module.main(startup=startup, run_event_loop=False)
        except Exception as exc:
            startup.report_error(str(exc))
            return
        if result is not None:
            startup.close_splash()
            app.exit(result)

    loader.step_started.connect(startup.begin_step)
    loader.step_finished.connect(startup.finish_step)
    loader.version_loaded.connect(startup.set_version)
    loader.finished.connect(imports_finished)
    if startup.splash is not None:
        startup.splash.closed.connect(cancel_loading)
    app.aboutToQuit.connect(startup.close_splash)
    loader.start(QThread.Priority.LowPriority)
    try:
        return app.exec()
    finally:
        # Closing during an import must not destroy a live QThread/QApplication.
        loader.requestInterruption()
        loader.wait()
        startup.close_splash()
        app._startup_loader = None
        app._startup_context = None
