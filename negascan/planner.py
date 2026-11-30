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


def find_frames(
    window: Rect, img: np.ndarray, area: Rect, dpi: float,
    frame_w: float, frame_h: float, pitch_mm: float, bright_gap: bool = True,
) -> list[list[Rect]]:
    """Frames on the film in one holder window, one list per strip piece.

    Looks along the window's long axis on its central part (away from the
    sprocket holes): the film is what is neither holder plastic nor bare
    lamp light; pieces of film are separated by bare light (a cut); frames
    sit between the gaps (clear film base on negatives, dark mount or
    unexposed film on slides). Missing gaps are filled with the format's
    pitch, and the result is refined with :func:`snap`.
    """
    vertical = window.h >= window.w
    across = window.w if vertical else window.h
    core = 0.4 * across
    if vertical:
        band = Rect(x=window.cx - core / 2, y=window.y, w=core, h=window.h)
        fw, fh = min(frame_w, window.w), frame_h
        origin = window.y
    else:
        band = Rect(x=window.x, y=window.cy - core / 2, w=window.w, h=core)
        fw, fh = frame_w, min(frame_h, window.h)
        origin = window.x
    length = fh if vertical else fw  # frame length along the strip
    p = _profile(img, area, dpi, band, vertical)
    if p.size < 8:
        return []
    s = p.size / (window.h if vertical else window.w)  # samples per mm
    region = crop_mm(img, area, dpi, window)
    bare = float(np.percentile(as_float_rgb(region) @ LUMA, 99.5)) if region.size else float(p.max())
    plastic = max(0.01, 0.03 * bare)
    film = (p > plastic) & (p < 0.85 * bare)
    pieces_idx = [(a, b) for a, b in _runs(film, bridge=int(round(0.5 * s))) if (b - a) / s >= 0.8 * length]
    out: list[list[Rect]] = []
    for a, b in pieces_idx:
        q = p[a:b]
        hi, lo = float(np.percentile(q, 98)), float(np.percentile(q, 20))
        if bright_gap:
            is_gap = q >= lo + 0.85 * (hi - lo)
        else:
            is_gap = q <= hi - 0.85 * (hi - lo)
        gaps = [(g0, g1) for g0, g1 in _runs(is_gap, bridge=int(round(0.3 * s)))
                if 0.3 * s <= g1 - g0 <= 5 * s]
        # Boundaries of the picture intervals, in mm from the window start.
        bounds = [(a / s, a / s)] + [((a + g0) / s, (a + g1) / s) for g0, g1 in gaps] + [(b / s, b / s)]
        rects: list[Rect] = []
        for (_, prev_end), (next_start, _) in zip(bounds, bounds[1:]):
            span = next_start - prev_end
            if span < 0.75 * length:
                continue  # leader, or a partial frame at the end of the film
            n = max(1, int(round((span + (pitch_mm - length)) / pitch_mm)))
            if n == 1 and span > 1.25 * length:
                n = 2
            step = span / n
            for k in range(n):
                c = origin + prev_end + step * (k + 0.5)
                if vertical:
                    rects.append(Rect(x=window.cx - fw / 2, y=c - fh / 2, w=fw, h=fh))
                else:
                    rects.append(Rect(x=c - fw / 2, y=window.cy - fh / 2, w=fw, h=fh))
        if len(rects) >= 2:
            rects = snap(rects, img, area, dpi, bright_gap=bright_gap)
        if rects:
            out.append([Rect(x=round(r.x, 1), y=round(r.y, 1), w=r.w, h=r.h) for r in rects])
    return out


def _runs(mask: np.ndarray, bridge: int = 0) -> list[tuple[int, int]]:
    from .processing.analysis import _runs as runs

    return runs(mask, bridge)
