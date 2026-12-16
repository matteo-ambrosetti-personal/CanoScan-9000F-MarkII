"""Command line entry point: ``python -m negascan`` or ``negascan``."""
from __future__ import annotations

import argparse
import sys
import threading
import webbrowser


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--ica-helper"]:
        # The process that talks to the scanner's macOS driver (see scanner/ica_helper.py).
        from .scanner.ica_helper import main as helper_main

        sys.exit(helper_main(argv[1:]))
    ap = argparse.ArgumentParser(prog="negascan", description="Scan film negatives and slides from your browser.")
    sub = ap.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="start the web app (default)")
    for p in (ap, serve):
        p.add_argument("--host", default="127.0.0.1", help="interface to listen on (default 127.0.0.1)")
        p.add_argument("--port", type=int, default=8765)
        p.add_argument(
            "--backend",
            choices=["auto", "canon", "sane", "mock", "twain"],
            default="auto",
            help="scanner backend: 'canon' is the scanner's own macOS driver (the default on a Mac, cleaner "
                 "film scans), 'sane' the open source driver; the simulator is always available alongside",
        )
        p.add_argument("--mock-holder", choices=["35mm", "120", "slides"], default="35mm")
        p.add_argument("--mock-delay", type=float, default=1.0, help="simulated seconds per scan")
        p.add_argument("--mock-max-dpi", type=int, default=9600, help="highest film resolution the simulator offers")
        p.add_argument("--mock-lamp-level", type=float, default=0.8,
                       help="bare lamp level through the empty holder (above 1 the simulated sensor clips)")
        p.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    sub.add_parser("doctor", help="check the scanner setup (macOS driver and SANE) and print device options")
    args = ap.parse_args(argv)

    if args.cmd == "doctor":
        from .scanner import ica
        from .scanner.sane_cli import doctor

        if ica.available():
            print("== macOS driver (Image Capture)\n" + ica.doctor() + "\n\n== SANE")
        print(doctor())
        return

    import uvicorn

    from .app import create_app
    from .scanner import make_backend

    backend = make_backend(args.backend, args.mock_holder, args.mock_delay, mock_realism=True,
                           mock_max_dpi=args.mock_max_dpi, mock_lamp_level=args.mock_lamp_level)
    app = create_app(backend)
    url = f"http://{args.host}:{args.port}/"
    print(f"NegaScan running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
