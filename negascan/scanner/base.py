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


@dataclass
class ScanResult:
    """Scanner output: uint16 array, H x W x 3 (colour) or H x W (gray)."""

    image: np.ndarray
    dpi: int
    area: Rect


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
