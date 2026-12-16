from __future__ import annotations

import sys

from .base import ScanCancelled, ScannerBackend, ScannerError, ScannerIOError, ScanRequest, ScanResult  # noqa: F401
from .mock import MockBackend
from .sane_cli import SaneCliBackend


class MultiBackend:
    """Combines the real scanner backend(s) with the simulator, routing by device id.

    A backend with a ``prefix`` (``ica:`` for the macOS driver, ``mock:`` for
    the simulator) gets the devices whose id starts with it; SANE gets the rest.
    A backend marked ``fallback`` is only listed when the backends before it
    found no scanner (SANE behind the macOS driver).
    """

    name = "multi"

    def __init__(self, backends: list):
        self.backends = backends

    def _for(self, device: str):
        b = next((b for b in self.backends if getattr(b, "prefix", None) and device.startswith(b.prefix)), None)
        if b is None and device.startswith("mock:"):
            b = next((b for b in self.backends if b.name == "mock"), None)
        if b is None:
            b = next((b for b in self.backends if b.name not in ("mock",) and not getattr(b, "prefix", None)), None)
        if b is None:
            raise ScannerError(f"no backend for device {device}")
        _use_space(b)
        return b

    def list_devices(self):
        out = []
        errors = []
        for b in self.backends:
            if getattr(b, "fallback", False) and any(d.backend != "mock" for d in out):
                continue
            try:
                out.extend(b.list_devices())
            except ScannerError as e:
                errors.append(f"{b.name}: {e}")
        self.last_errors = errors
        return out

    def capabilities(self, device: str):
        return self._for(device).capabilities(device)

    def scan(self, req: ScanRequest):
        return self._for(req.device).scan(req)


def _use_space(backend) -> None:
    """Holder profiles are measured in the backend's own coordinates: keep them apart."""
    from .. import store

    store.set_coordinate_space(getattr(backend, "space", ""))


def make_backend(kind: str = "auto", mock_holder: str = "35mm", mock_delay: float = 1.0, mock_realism: bool = False,
                 mock_max_dpi: int = 9600, mock_lamp_level: float = 0.8):
    mock = MockBackend(
        lamp_level=mock_lamp_level,
        holder=mock_holder,
        delay=mock_delay,
        max_dpi=mock_max_dpi,
        pass_noise=0.01 if mock_realism else 0.0,
        column_pattern=0.015 if mock_realism else 0.0,
    )
    if kind == "mock":
        return MultiBackend([mock])
    if kind == "twain" or (kind == "auto" and sys.platform.startswith("win")):
        from .twain import TwainBackend

        return MultiBackend([TwainBackend(), mock])
    if kind in ("canon", "ica") or (kind == "auto" and sys.platform == "darwin"):
        from . import ica

        if kind in ("canon", "ica") or ica.available():
            # The scanner's own macOS driver: it sets the film exposure, so film
            # scans are much cleaner than SANE's (see scanner/ica.py). SANE stays
            # as a fallback when the driver finds no scanner.
            be = ica.ImageCaptureBackend()
            backends = [be] if kind in ("canon", "ica") else [be, _fallback(SaneCliBackend())]
            _use_space(be)
            return MultiBackend([*backends, mock])
    return MultiBackend([SaneCliBackend(), mock])


def _fallback(backend):
    backend.fallback = True
    return backend
