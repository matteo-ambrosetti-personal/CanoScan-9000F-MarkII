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


BLANK_SPREAD = 0.1  # log10 brightness spread (10th to 90th percentile) below which a frame holds no picture


def _brightest(region: np.ndarray, with_rgb: bool = False):
    """Level of the brightest light in a region, and whether it is the bare lamp.

    The lamp through the glass is about neutral; the clear base of a colour
    negative is strongly orange (red several times blue), so a window filled
    end to end with colour film shows no lamp at all.
    """
    f = as_float_rgb(region)
    lum = f @ LUMA
    top = float(np.percentile(lum, 99.5))
    rgb = np.median(f[lum >= 0.9 * top], axis=0) if f.ndim == 3 else np.ones(3)
    is_lamp = bool(rgb[0] <= 1.8 * max(float(rgb[2]), 1e-6))
    return (top, is_lamp, rgb) if with_rgb else (top, is_lamp)


def lamp_rgb(windows: list[Rect], img: np.ndarray, area: Rect, dpi: float) -> Optional[np.ndarray]:
    """Colour of the bare lamp, from the brightest window that shows some glass (None: none does)."""
    best = None
    for w in windows:
        region = crop_mm(img, area, dpi, w)
        if region.size:
            top, is_lamp, rgb = _brightest(region, with_rgb=True)
            if is_lamp and (best is None or top > best[0]):
                best = (top, rgb.astype(np.float32))
    return None if best is None else best[1]


def lamp_level(windows: list[Rect], img: np.ndarray, area: Rect, dpi: float) -> Optional[float]:
    """How bright the bare lamp is, from the windows that show some glass (None: none does).

    A window filled end to end with film has no bare lamp in it; its own
    brightest part is the clear film between frames, which must not be taken
    for the lamp (every gap between two frames would look like a cut).
    """
    levels = []
    for w in windows:
        region = crop_mm(img, area, dpi, w)
        if region.size:
            top, is_lamp = _brightest(region)
            if is_lamp:
                levels.append(top)
    return max(levels) if levels else None


def _plastic_level(window: Rect, img: np.ndarray, area: Rect, dpi: float, vertical: bool) -> Optional[float]:
    """Light through the holder plastic, measured just outside the window's long sides."""
    if vertical:
        sides = [Rect(x=window.x - 3.0, y=window.y, w=2.0, h=window.h),
                 Rect(x=window.x + window.w + 1.0, y=window.y, w=2.0, h=window.h)]
    else:
        sides = [Rect(x=window.x, y=window.y - 3.0, w=window.w, h=2.0),
                 Rect(x=window.x, y=window.y + window.h + 1.0, w=window.w, h=2.0)]
    vals = [as_float_rgb(r) @ LUMA for r in (crop_mm(img, area, dpi, s) for s in sides) if r.size]
    if not vals:
        return None
    return float(np.median(np.concatenate([v.ravel() for v in vals])))


def is_blank(img: np.ndarray, area: Rect, dpi: float, rect: Rect) -> bool:
    """No picture in the frame: the fogged leader, or unexposed film (even all over).

    Looks at the middle half of the frame, averaged over half-millimetre
    cells so grain and sensor noise (large on dense film) don't count as
    detail: a box that only clips the end of the last picture before the
    leader is still blank.
    """
    inner = Rect(x=rect.x + 0.25 * rect.w, y=rect.y + 0.25 * rect.h, w=0.5 * rect.w, h=0.5 * rect.h)
    region = crop_mm(img, area, dpi, inner)
    if region.size < 16:
        return False
    lq = np.log10(np.clip(as_float_rgb(region) @ LUMA, 1e-4, 1.0))
    k = max(1, int(round(0.5 * dpi / 25.4)))
    if lq.shape[0] >= 4 * k and lq.shape[1] >= 4 * k:
        lq = lq[: lq.shape[0] // k * k, : lq.shape[1] // k * k].reshape(lq.shape[0] // k, k, -1, k).mean(axis=(1, 3))
    p10, p90 = np.percentile(lq, [10, 90])
    return float(p90 - p10) < BLANK_SPREAD


def find_frames(
    window: Rect, img: np.ndarray, area: Rect, dpi: float,
    frame_w: float, frame_h: float, pitch_mm: float, bright_gap: bool = True,
    lamp: Optional[float] = None,
) -> list[list[Rect]]:
    """Frames on the film in one holder window, one list per strip piece.

    Looks along the window's long axis on its central part (away from the
    sprocket holes): the film is what is neither holder plastic nor bare
    lamp light; pieces of film are separated by bare light (a cut); frames
    sit between the gaps (clear film base on negatives, dark mount or
    unexposed film on slides). Missing gaps are filled with the format's
    pitch, and the result is refined with :func:`snap`. Frames with no
    picture (fogged leader, unexposed film) are left out.

    ``lamp``: the bare lamp's level (see :func:`lamp_level`), for a window
    that the film fills end to end.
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
    top, is_lamp = _brightest(region) if region.size else (float(p.max()), True)
    if lamp:
        bare = max(lamp, top if is_lamp else 0.0)
    elif is_lamp:
        bare = top
    else:
        bare = 2.5 * top  # only film in view, the lamp nowhere: no cut to find
    # Dense film (a bright sky on a negative, the fogged leader) passes only 1-2%
    # of the lamp, but still 3-4 times what the plastic does.
    held = _plastic_level(window, img, area, dpi, vertical)
    plastic = max(1.6 * held, held + 0.002) if held is not None else max(0.01, 0.03 * bare)
    film = (p > plastic) & (p < 0.85 * bare)
    pieces_idx = [(a, b) for a, b in _runs(film, bridge=int(round(0.5 * s))) if (b - a) / s >= 0.8 * length]
    out: list[list[Rect]] = []
    for a, b in pieces_idx:
        q = p[a:b]
        if bright_gap:
            # The clear film between frames is the brightest film there is, however
            # little of the piece it covers (a long leader leaves it under 2%). The
            # ends are left out: there the film blends into the glass beyond.
            trim = int(round(1.0 * s))
            inner = q[trim : len(q) - trim] if len(q) > 2 * trim + 8 else q
            hi, lo = float(np.percentile(inner, 99.5)), float(np.percentile(inner, 20))
            is_gap = q >= lo + 0.85 * (hi - lo)
        else:
            hi, lo = float(np.percentile(q, 98)), float(np.percentile(q, 20))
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
        rects = [r for r in rects if not is_blank(img, area, dpi, r)]
        if rects:
            out.append([Rect(x=round(r.x, 1), y=round(r.y, 1), w=r.w, h=r.h) for r in rects])
    return out


def _runs(mask: np.ndarray, bridge: int = 0) -> list[tuple[int, int]]:
    from .processing.analysis import _runs as runs

    return runs(mask, bridge)


def _window_density(img: np.ndarray, area: Rect, dpi: float, win: Rect, mm_per_px: float = 0.5) -> Optional[np.ndarray]:
    """A window's film as density on a coarse grid (0.5 mm), its ends trimmed by 1 mm."""
    from PIL import Image

    inner = Rect(x=win.x + 1, y=win.y + 1, w=max(1.0, win.w - 2), h=max(1.0, win.h - 2))
    if inner.x < area.x or inner.y < area.y or inner.x + inner.w > area.x + area.w or inner.y + inner.h > area.y + area.h:
        return None  # not (all) in this scan
    region = crop_mm(img, area, dpi, inner)
    if region.size == 0:
        return None
    f = region.astype(np.float32) / (65535.0 if region.dtype == np.uint16 else 1.0)
    lum = f @ np.array([0.2126, 0.7152, 0.0722], np.float32) if f.ndim == 3 else f
    size = (max(2, round(inner.w / mm_per_px)), max(2, round(inner.h / mm_per_px)))
    small = np.asarray(Image.fromarray(lum, mode="F").resize(size, Image.BOX), np.float32)
    return -np.log10(np.maximum(small, 1e-4))


def film_changed(before: tuple, after: tuple, windows: list[Rect], same_r: float = 0.9) -> list[dict]:
    """Does each window hold the same film as in the previous preview?

    ``before``/``after``: (image, area, dpi). The film is compared as density on
    a 0.5 mm grid, so resolution and a small shift of the carriage don't count;
    another strip of the same roll has other pictures (and gaps elsewhere).
    Returns [{"changed": bool | None, "similarity": r}] per window (None: can't tell).
    """
    out = []
    for w in windows:
        a = _window_density(*before, w)
        b = _window_density(*after, w)
        if a is None or b is None or a.shape != b.shape:
            out.append({"changed": None, "similarity": None})
            continue
        diff = float(np.mean(np.abs(a - b)))
        if a.std() < 0.03 and b.std() < 0.03:
            # Nothing in either (an empty window, or plain film): compare the levels only.
            out.append({"changed": diff > 0.1, "similarity": None})
            continue
        r = float(np.corrcoef(a.ravel(), b.ravel())[0, 1])
        out.append({"changed": bool(r < same_r or diff > 0.25), "similarity": round(r, 3)})
    return out
