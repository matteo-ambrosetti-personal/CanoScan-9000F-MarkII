"""Scanner backend interface."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol

import numpy as np

from ..models import Capabilities, Device, Rect

ProgressFn = Callable[[float], None]


class ScanCancelled(Exception):
    pass


class ScannerError(Exception):
    pass


class ScannerIOError(ScannerError):
    """The scanner stopped answering (USB I/O error, busy): usually right after a stopped scan."""


@dataclass
class ScanRequest:
    device: str
    area: Rect
    dpi: int
    color: bool = True
    depth: int = 16
    source: Optional[str] = None
    progress: Optional[ProgressFn] = None
    cancel: threading.Event = field(default_factory=threading.Event)
    purpose: str = "scan"  # "scan" | "preview" | "calibration"


@dataclass
class ScanResult:
    """Scanner output: uint16 array, H x W x 3 (colour) or H x W (gray)."""

    image: np.ndarray
    dpi: int
    area: Rect
    notes: dict = field(default_factory=dict)  # e.g. {"byte_swapped": True}


class ScannerBackend(Protocol):
    name: str

    def list_devices(self) -> list[Device]: ...

    def capabilities(self, device: str) -> Capabilities: ...

    def scan(self, req: ScanRequest) -> ScanResult: ...


def to_uint16(img: np.ndarray) -> np.ndarray:
    if img.dtype == np.uint16:
        return img
    if img.dtype == np.uint8:
        return img.astype(np.uint16) * 257
    if np.issubdtype(img.dtype, np.floating):
        return (np.clip(img, 0, 1) * 65535 + 0.5).astype(np.uint16)
    return img.astype(np.uint16)


def _roughness(img: np.ndarray) -> float:
    """Mean neighbour difference relative to the spread: low for real images."""
    v = img.astype(np.float32)
    if v.ndim == 3:
        v = v.mean(axis=-1)
    d = np.abs(np.diff(v, axis=1)).mean() + np.abs(np.diff(v, axis=0)).mean()
    return float(d / (v.std() + 1e-6))


def fix_byte_order(img: np.ndarray) -> tuple[np.ndarray, bool]:
    """Detect 16-bit data delivered in the wrong byte order and fix it.

    Byte-swapped samples put the noisy low byte in the high position, which
    makes the image far rougher than a real photograph. Swap only when the
    swapped version is clearly smoother.
    """
    if img.dtype != np.uint16 or img.size < 64:
        return img, False
    h, w = img.shape[:2]
    c = img[h // 4 : h - h // 4 : max(1, h // 400), w // 4 : w - w // 4 : max(1, w // 400)]
    if c.size < 64:
        return img, False
    swapped = c.byteswap()
    if _roughness(swapped) < 0.5 * _roughness(c):
        return img.byteswap(), True
    return img, False
