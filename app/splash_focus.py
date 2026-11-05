"""Present the startup splash once, then respect normal window switching."""

import ctypes
from ctypes import wintypes
import sys

from PyQt6.QtGui import QGuiApplication


def _raise_native_window(window_id):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowPos.argtypes = (
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    )
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.SetForegroundWindow.restype = wintypes.BOOL

    hwnd = wintypes.HWND(window_id)
    # A one-time topmost transition raises a newly launched splash even when
    # Qt's ordinary activation request leaves it behind the launching app.
    # Immediately demote it so clicking another application works normally.
    flags = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE
    try:
        user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags)
        # Windows can reject foreground activation; do not fight that policy
        # with retries, synthetic input, or changes to system focus settings.
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, flags)


def present_splash_once(splash):
    """Call after the first show; later shows never steal focus again."""
    if not splash.isVisible() or getattr(splash, "_launch_focus_requested", False):
        return
    splash._launch_focus_requested = True
    splash.raise_()
    splash.activateWindow()
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return
    try:
        _raise_native_window(int(splash.winId()))
    except (AttributeError, OSError, TypeError, ValueError):
        # Qt's ordinary raise/activation above is the fallback if native APIs
        # are unavailable. Splash presentation must never prevent startup.
        pass
