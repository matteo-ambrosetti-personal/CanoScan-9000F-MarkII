"""Desktop entry point: NegaScan as a Mac app with its own window.

Starts the local server on a free port in a background thread and shows the
interface in a native window (WKWebView through pywebview). Closing the
window quits the app. Used by the packaged NegaScan.app; it also works from
source with ``python -m negascan.desktop`` once pywebview is installed.
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until_up(url: str, timeout: float = 20.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url + "api/config", timeout=1):
                return True
        except OSError:
            time.sleep(0.1)
    return False


class Bridge:
    """Functions the web page can call as ``window.pywebview.api.*``."""

    window = None

    def pick_folder(self, start: str = "") -> str | None:
        import webview

        start_dir = os.path.expanduser(start) if start else str(Path.home())
        if not os.path.isdir(start_dir):
            start_dir = str(Path.home())
        res = self.window.create_file_dialog(webview.FOLDER_DIALOG, directory=start_dir)
        if not res:
            return None
        return res[0] if isinstance(res, (list, tuple)) else str(res)

    def reveal(self, path: str) -> bool:
        p = os.path.expanduser(path)
        if not os.path.exists(p):
            return False
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", p] if os.path.isfile(p) else ["open", p])
        elif sys.platform.startswith("win"):
            os.startfile(p)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", p if os.path.isdir(p) else os.path.dirname(p)])
        return True


def _serve(app, port: int):
    import uvicorn

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True, name="negascan-server")
    t.start()
    return server


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--ica-helper"]:
        # The app binary started again as the process that talks to the
        # scanner's macOS driver (see scanner/ica_helper.py): no window.
        from .scanner.ica_helper import main as helper_main

        sys.exit(helper_main(argv[1:]))
    ap = argparse.ArgumentParser(prog="NegaScan")
    ap.add_argument("--backend", choices=["auto", "canon", "sane", "mock"], default="auto",
                    help="auto: the scanner's own macOS driver, SANE if it finds no scanner")
    ap.add_argument("--port", type=int, default=0, help="0 picks a free port")
    ap.add_argument("--headless", action="store_true", help="serve only, no window (for testing)")
    ap.add_argument("--doctor", action="store_true", help="print the scanner setup report and exit")
    # macOS passes -psn_* when launched from Finder on old systems; ignore unknown flags.
    args, _ = ap.parse_known_args(argv)

    if args.doctor:
        from .scanner import ica
        from .scanner.sane_cli import doctor

        if ica.available():
            print("== macOS driver (Image Capture)\n" + ica.doctor() + "\n\n== SANE")
        print(doctor())
        return

    from .app import create_app
    from .scanner import make_backend

    port = args.port or _free_port()
    url = f"http://127.0.0.1:{port}/"
    server = _serve(create_app(make_backend(args.backend, mock_realism=True)), port)
    if not _wait_until_up(url):
        print("NegaScan: the local server did not start", file=sys.stderr)
        sys.exit(1)

    if args.headless:
        print(f"NegaScan serving at {url}", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return

    import webview

    bridge = Bridge()
    window = webview.create_window(
        "NegaScan",
        url,
        js_api=bridge,
        width=1440,
        height=920,
        min_size=(980, 640),
        background_color="#16171a",
        text_select=False,
    )
    bridge.window = window
    webview.start(private_mode=False)
    # Window closed: stop the server and leave.
    server.should_exit = True
    os._exit(0)


if __name__ == "__main__":
    main()
