from __future__ import annotations

import sys

from .base import ScanCancelled, ScannerBackend, ScannerError, ScannerIOError, ScanRequest, ScanResult  # noqa: F401
from .mock import MockBackend
from .sane_cli import SaneCliBackend


class MultiBackend:
    """Combines the real scanner backend with the simulator, routing by device id."""

    name = "multi"

    def __init__(self, backends: list):
        self.backends = backends

    def _for(self, device: str):
        for b in self.backends:
            if device.startswith("mock:") == (b.name == "mock"):
                return b
        raise ScannerError(f"no backend for device {device}")

    def list_devices(self):
        out = []
        errors = []
        for b in self.backends:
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
    return MultiBackend([SaneCliBackend(), mock])
