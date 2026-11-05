"""One-time splash presentation without persistent topmost/focus stealing."""

import ctypes
from ctypes import wintypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import splash_focus


class SplashFocusTests(unittest.TestCase):
    def splash(self, visible=True):
        return SimpleNamespace(
            isVisible=Mock(return_value=visible),
            raise_=Mock(), activateWindow=Mock(),
            winId=Mock(return_value=0x123456789),
        )

    def test_non_native_platform_uses_qt_once_and_never_touches_window_flags(self):
        for platform, backend in (("linux", "xcb"), ("win32", "offscreen")):
            with self.subTest(platform=platform, backend=backend):
                splash = self.splash()
                with patch.object(splash_focus.sys, "platform", platform), \
                     patch.object(splash_focus.QGuiApplication, "platformName", return_value=backend), \
                     patch.object(splash_focus, "_raise_native_window") as native:
                    splash_focus.present_splash_once(splash)
                    splash_focus.present_splash_once(splash)
                splash.raise_.assert_called_once_with()
                splash.activateWindow.assert_called_once_with()
                native.assert_not_called()

    def test_native_raise_preserves_large_hwnd_and_always_demotes_after_activation(self):
        user32 = Mock()
        calls = []
        user32.SetWindowPos.side_effect = lambda *args: calls.append(("position", args)) or 1
        user32.SetForegroundWindow.side_effect = lambda *args: calls.append(("foreground", args)) or 1
        with patch.object(splash_focus.ctypes, "WinDLL", return_value=user32, create=True):
            splash_focus._raise_native_window(0x123456789)

        self.assertEqual([kind for kind, _ in calls], ["position", "foreground", "position"])
        self.assertTrue(all(args[0].value == 0x123456789 for _, args in calls))
        self.assertEqual(calls[0][1][1].value, ctypes.c_void_p(-1).value)
        self.assertEqual(calls[-1][1][1].value, ctypes.c_void_p(-2).value)
        self.assertEqual(calls[0][1][2:], (0, 0, 0, 0, 0x0013))
        self.assertEqual(user32.SetWindowPos.argtypes[0], wintypes.HWND)
        self.assertEqual(user32.SetForegroundWindow.argtypes, (wintypes.HWND,))

    def test_native_activation_error_still_demotes_and_does_not_fail_startup(self):
        splash = self.splash()
        user32 = Mock()
        user32.SetForegroundWindow.side_effect = OSError("foreground request unavailable")
        with patch.object(splash_focus.sys, "platform", "win32"), \
             patch.object(splash_focus.QGuiApplication, "platformName", return_value="windows"), \
             patch.object(splash_focus.ctypes, "WinDLL", return_value=user32, create=True):
            splash_focus.present_splash_once(splash)
            splash_focus.present_splash_once(splash)

        self.assertEqual(user32.SetWindowPos.call_count, 2)
        self.assertEqual(user32.SetWindowPos.call_args.args[1].value, ctypes.c_void_p(-2).value)
        user32.SetForegroundWindow.assert_called_once()
        splash.activateWindow.assert_called_once_with()

    def test_hidden_splash_does_not_consume_initial_presentation(self):
        splash = self.splash(visible=False)
        with patch.object(splash_focus.sys, "platform", "linux"):
            splash_focus.present_splash_once(splash)
            splash.raise_.assert_not_called()
            splash.isVisible.return_value = True
            splash_focus.present_splash_once(splash)
            splash_focus.present_splash_once(splash)
        splash.raise_.assert_called_once_with()

    def test_missing_windows_api_keeps_qt_fallback_and_remains_one_shot(self):
        splash = self.splash()
        with patch.object(splash_focus.sys, "platform", "win32"), \
             patch.object(splash_focus.QGuiApplication, "platformName", return_value="windows"), \
             patch.object(splash_focus.ctypes, "WinDLL", side_effect=OSError("not available"), create=True):
            splash_focus.present_splash_once(splash)
            splash_focus.present_splash_once(splash)
        splash.raise_.assert_called_once_with()
        splash.activateWindow.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
