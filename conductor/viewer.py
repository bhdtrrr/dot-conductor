"""Desktop window shared by the online viewer and standalone clients."""
from inspect import signature
from pathlib import Path
import sys

APP_ID = "DotConductor.Desktop"
ICON = Path(__file__).resolve().parent / "ui" / "icon.ico"
ZOOM_STEPS = (0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0)


def _zoom_key(view, event):
    """Keep the rest of WebView2's browser accelerators disabled."""
    if not event.Control or event.Alt:
        return
    # WinForms Keys names vary in case across .NET versions.
    key = str(event.KeyCode).lower()
    current = round(view.ZoomFactor, 2)
    if key in ("oemplus", "add"):
        target = next((z for z in ZOOM_STEPS if z > current), current)
    elif key in ("oemminus", "subtract"):
        target = next((z for z in reversed(ZOOM_STEPS) if z < current), current)
    elif key in ("d0", "numpad0") and not event.Shift:
        target = 1.0
    else:
        return
    event.Handled = True
    view.ZoomFactor = target


def show_window(webview, url, title="Dot Conductor"):
    options = {"private_mode": True}
    if sys.platform == "win32":
        import ctypes
        # Give Explorer a stable taskbar group separate from other pythonw windows.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        options["gui"] = "edgechromium"
    window = webview.create_window(title, url, width=1180, height=790,
                                   min_size=(440, 560), zoomable=True)
    if sys.platform == "win32":
        native_icon = "icon" in signature(webview.start).parameters
        if native_icon:
            options["icon"] = str(ICON)
        if hasattr(window.events, "before_show"):
            def configure_window():
                if not native_icon:
                    from System.Drawing import Icon
                    window.native.Icon = Icon(str(ICON))
                window.native.webview.KeyDown += _zoom_key
            window.events.before_show += configure_window
    webview.start(**options)


if __name__ == "__main__":
    import webview

    url = sys.stdin.buffer.read(512).decode("ascii")
    if not url.startswith("http://127.0.0.1:"):
        raise SystemExit("Invalid desktop entry")
    show_window(webview, url, "Dot Conductor · 在线委派")
