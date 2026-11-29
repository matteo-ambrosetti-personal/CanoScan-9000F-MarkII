"""Frame planning: interpolate frames between the first and last frame of a
strip, split strips where the film was cut, and snap frames to the gaps
visible in the preview.

The browser runs the same interpolation interactively (web/js/planner.js);
this module is the reference used by the API and tests.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from .models import Rect
from .processing.analysis import crop_mm
from .processing.pipeline import LUMA, as_float_rgb


def interpolate(first: Rect, last: Rect, count: int) -> list[Rect]:
    """Evenly spaced frames from ``first`` to ``last`` (inclusive), all the size of ``first``."""
    if count < 1:
        return []
    if count == 1:
        return [first.model_copy()]
    out = []
    for i in range(count):
        t = i / (count - 1)
        cx = first.cx + (last.cx - first.cx) * t
        cy = first.cy + (last.cy - first.cy) * t
        out.append(Rect(x=cx - first.w / 2, y=cy - first.h / 2, w=first.w, h=first.h))
    return out


def pitch(first: Rect, last: Rect, count: int) -> float:
    if count < 2:
        return 0.0
    return float(np.hypot(last.cx - first.cx, last.cy - first.cy) / (count - 1))


def split(rects: list[Rect], at: int) -> tuple[list[Rect], list[Rect]]:
    """Split a strip so frame ``at`` (0 based) starts a new strip."""
    if not 0 < at < len(rects):
        raise ValueError("split index must be inside the strip")
    return rects[:at], rects[at:]


def _profile(img: np.ndarray, area: Rect, dpi: float, band: Rect, vertical: bool) -> np.ndarray:
    region = crop_mm(img, area, dpi, band)
    if region.size == 0:
        return np.zeros(0)
    lum = as_float_rgb(region) @ LUMA
    return lum.mean(axis=1 if vertical else 0)


def _gap_run(p: np.ndarray, expected_idx: float, bright_gap: bool) -> Optional[tuple[int, int]]:
    """Index range of the gap (bright run for negatives, dark run for slides) nearest ``expected_idx``."""
    if p.size < 3:
        return None
    if not bright_gap:
        p = -p
    lo, hi = float(p.min()), float(p.max())
    if hi - lo < 1e-3:
        return None
    above = p >= hi - 0.2 * (hi - lo)
    runs = []
    start = None
    for i, v in enumerate(above):
        if v and start is None:
            start = i
        if not v and start is not None:
            runs.append((start, i - 1))
            start = None
    if start is not None:
        runs.append((start, len(p) - 1))
    if not runs:
        return None
    return min(runs, key=lambda r: abs((r[0] + r[1]) / 2 - expected_idx))


def snap(
    rects: list[Rect], img: np.ndarray, area: Rect, dpi: float, search_mm: float = 4.0, bright_gap: bool = True
) -> list[Rect]:
    """Move frames along the strip axis so they sit between the detected gaps.

    ``bright_gap`` is True for negatives (clear film base between frames) and
    False for slides (opaque mounts). Frame sizes are kept.
    """
    if len(rects) < 2:
        return [r.model_copy() for r in rects]
    vertical = abs(rects[-1].cy - rects[0].cy) >= abs(rects[-1].cx - rects[0].cx)
    s = dpi / 25.4
    # Measured gaps between frame i and i+1, as (start, end) along the axis in mm.
    gaps: list[Optional[tuple[float, float]]] = []
    for a, b in zip(rects, rects[1:]):
        if vertical:
            g = (a.y + a.h + b.y) / 2
            w = min(a.w, b.w) * 0.6
            band = Rect(x=(a.cx + b.cx) / 2 - w / 2, y=g - search_mm, w=w, h=2 * search_mm)
            origin = band.y
        else:
            g = (a.x + a.w + b.x) / 2
            h = min(a.h, b.h) * 0.6
            band = Rect(x=g - search_mm, y=(a.cy + b.cy) / 2 - h / 2, w=2 * search_mm, h=h)
            origin = band.x
        p = _profile(img, area, dpi, band, vertical)
        run = _gap_run(p, p.size / 2, bright_gap)
        if run is None or run[0] == 0 or run[1] == p.size - 1:  # no gap, or not fully inside the window
            gaps.append(None)
        else:
            gaps.append((origin + run[0] / s, origin + (run[1] + 1) / s))
    out = []
    for i, r in enumerate(rects):
        size = r.h if vertical else r.w
        before = gaps[i - 1] if i > 0 else None
        after = gaps[i] if i < len(gaps) else None
        if before and after:
            c = (before[1] + after[0]) / 2
        elif after:
            c = after[0] - size / 2
        elif before:
            c = before[1] + size / 2
        else:
            c = r.cy if vertical else r.cx
        if vertical:
            out.append(Rect(x=r.x, y=c - r.h / 2, w=r.w, h=r.h))
        else:
            out.append(Rect(x=c - r.w / 2, y=r.y, w=r.w, h=r.h))
    return out
