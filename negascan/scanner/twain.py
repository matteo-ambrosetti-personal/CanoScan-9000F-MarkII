"""Windows placeholder.

On Windows the CanoScan 9000F Mark II is driven by Canon's TWAIN driver.
A TWAIN backend is not implemented yet: the app can still be used on
Windows with the simulator, or through SANE inside WSL with USB passthrough
(usbipd). Contributions welcome: implement list_devices/capabilities/scan
with ICAP_LIGHTPATH = TWLP_TRANSMISSIVE using the ``pytwain`` package.
"""
from __future__ import annotations

from ..models import Capabilities, Device
from .base import ScannerError, ScanRequest, ScanResult


class TwainBackend:
    name = "twain"

    def list_devices(self) -> list[Device]:
        return []

    def capabilities(self, device: str) -> Capabilities:
        raise ScannerError("The TWAIN backend is not implemented yet.")

    def scan(self, req: ScanRequest) -> ScanResult:
        raise ScannerError("The TWAIN backend is not implemented yet.")
