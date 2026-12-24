"""Closing this window leaves the background client running."""
import sys
import webview

if __name__ == "__main__":
    url = sys.stdin.buffer.read(512).decode("ascii")
    if not url.startswith("http://127.0.0.1:"):
        raise SystemExit("Invalid desktop entry")
    webview.create_window("Dot Conductor · 在线委派", url, width=1180, height=790, min_size=(440, 560))
    webview.start(gui="edgechromium", private_mode=True)
