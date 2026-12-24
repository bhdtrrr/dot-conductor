"""Desktop window checks without starting a GUI."""
from struct import unpack_from
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from conductor import viewer


class ViewerTests(TestCase):
    def test_icon_contains_title_and_taskbar_sizes(self):
        data = viewer.ICON.read_bytes()
        reserved, kind, count = unpack_from("<HHH", data)
        self.assertEqual((reserved, kind), (0, 1))
        sizes = set()
        for index in range(count):
            w, h, bits, length, offset = unpack_from("<BB4xHII", data, 6 + 16 * index)
            self.assertEqual(w, h)
            self.assertEqual(bits, 32)
            self.assertLessEqual(offset + length, len(data))
            self.assertEqual(data[offset:offset+8], b"\x89PNG\r\n\x1a\n")
            size = w or 256
            self.assertEqual(unpack_from(">II", data, offset+16), (size, size))
            sizes.add(size)
        self.assertTrue({16, 20, 24, 32, 40, 48, 64, 256} <= sizes)

    def test_windows_branding_and_zoom_registration(self):
        shell = Mock()
        window = MagicMock()
        before_show = window.events.before_show
        key_down = window.native.webview.KeyDown

        def create(*args, **kwargs):
            shell.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with(viewer.APP_ID)
            self.assertTrue(kwargs["zoomable"])
            return window

        def start(*, gui, private_mode, icon):
            self.assertEqual(gui, "edgechromium")
            self.assertTrue(private_mode)
            self.assertEqual(icon, str(viewer.ICON))

        with patch.object(viewer.sys, "platform", "win32"), patch(
            "ctypes.windll", SimpleNamespace(shell32=shell), create=True
        ):
            viewer.show_window(SimpleNamespace(create_window=create, start=start), "http://127.0.0.1:1/")
        configure = before_show.__iadd__.call_args.args[0]
        configure()
        key_down.__iadd__.assert_called_once_with(viewer._zoom_key)

    def test_ctrl_zoom_top_row_and_keypad(self):
        view = SimpleNamespace(ZoomFactor=1.0)
        for key, expected in [("Oemplus", 1.1), ("Add", 1.25), ("OemMinus", 1.1),
                              ("D0", 1.0), ("Subtract", 0.9), ("NumPad0", 1.0)]:
            with self.subTest(key=key):
                event = SimpleNamespace(Control=True, Alt=False, Shift=key == "Oemplus",
                                        KeyCode=key, Handled=False)
                viewer._zoom_key(view, event)
                self.assertTrue(event.Handled)
                self.assertEqual(view.ZoomFactor, expected)

    def test_zoom_limits_and_unrelated_keys(self):
        for key, zoom in [("OemMinus", 0.5), ("Add", 2.0)]:
            view = SimpleNamespace(ZoomFactor=zoom)
            viewer._zoom_key(view, SimpleNamespace(Control=True, Alt=False, KeyCode=key))
            self.assertEqual(view.ZoomFactor, zoom)
        for ctrl, alt, key in [(False, False, "Oemplus"), (True, True, "Subtract"), (True, False, "C")]:
            event = SimpleNamespace(Control=ctrl, Alt=alt, KeyCode=key, Handled=False)
            view = SimpleNamespace(ZoomFactor=1.25)
            viewer._zoom_key(view, event)
            self.assertFalse(event.Handled)
            self.assertEqual(view.ZoomFactor, 1.25)

    def test_other_platforms_keep_their_native_backend(self):
        view = Mock()
        with patch.object(viewer.sys, "platform", "linux"):
            viewer.show_window(view, "http://127.0.0.1:1/")
        self.assertTrue(view.create_window.call_args.kwargs["zoomable"])
        view.start.assert_called_once_with(private_mode=True)
