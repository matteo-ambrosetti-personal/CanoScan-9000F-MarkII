"""Automatic film base detection and auto levels."""
from __future__ import annotations

from typing import Optional

import numpy as np

from ..models import ProcessingParams, Rect
from .pipeline import Resolved, as_float_rgb, crop_inset, downsample, to_working

LOW_PCT = 0.5
HIGH_PCT = 99.5
BORDER_PCT = 4.0  # ignore this much of each side when measuring a frame
LEVELS_DPI = 150  # levels are read at this scale (the default preview's), whatever the scan's resolution


def crop_mm(img: np.ndarray, img_area: Rect, dpi: float, rect: Rect) -> np.ndarray:
    """Crop ``rect`` (mm) out of an image covering ``img_area`` at ``dpi``."""
    x0, y0, x1, y1 = rect.to_px(dpi, img_area.x, img_area.y)
    h, w = img.shape[:2]
    x0, x1 = max(0, min(w, x0)), max(0, min(w, x1))
    y0, y1 = max(0, min(h, y0)), max(0, min(h, y1))
    return img[y0:y1, x0:x1]


def median_color(region: np.ndarray) -> Optional[np.ndarray]:
    if region.size == 0:
        return None
    f = as_float_rgb(downsample(region, 400))
    return np.median(f.reshape(-1, 3), axis=0).astype(np.float32)


def gap_rects(rects: list[Rect]) -> list[Rect]:
    """Rectangles of unexposed film between consecutive frames of a strip."""
    gaps = []
    for a, b in zip(rects, rects[1:]):
        vertical = abs(b.cy - a.cy) >= abs(b.cx - a.cx)
        if vertical:
            top, bottom = (a, b) if a.cy < b.cy else (b, a)
            g0, g1 = top.y + top.h, bottom.y
            if g1 - g0 < 0.4:
                continue
            pad = (g1 - g0) * 0.2
            cx, cw = (a.cx + b.cx) / 2, min(a.w, b.w) * 0.6
            gaps.append(Rect(x=cx - cw / 2, y=g0 + pad, w=cw, h=g1 - g0 - 2 * pad))
        else:
            left, right = (a, b) if a.cx < b.cx else (b, a)
            g0, g1 = left.x + left.w, right.x
            if g1 - g0 < 0.4:
                continue
            pad = (g1 - g0) * 0.2
            cy, ch = (a.cy + b.cy) / 2, min(a.h, b.h) * 0.6
            gaps.append(Rect(x=g0 + pad, y=cy - ch / 2, w=g1 - g0 - 2 * pad, h=ch))
    return gaps


def film_base_from_gaps(img: np.ndarray, img_area: Rect, dpi: float, rects: list[Rect]) -> Optional[np.ndarray]:
    samples = []
    for g in gap_rects(rects):
        region = crop_mm(img, img_area, dpi, g)
        if region.size:
            f = as_float_rgb(region).reshape(-1, 3)
            samples.append(f)
    if not samples:
        return None
    allpx = np.concatenate(samples)
    lum = allpx.mean(axis=1)
    # Drop direct light (sprocket holes, holder window) and holder plastic.
    keep = (lum < np.percentile(lum, 90)) & (lum > np.percentile(lum, 10))
    if keep.sum() < 10:
        keep = slice(None)
    return np.median(allpx[keep], axis=0).astype(np.float32)


def frame_interior(img: np.ndarray, params: ProcessingParams) -> np.ndarray:
    img = crop_inset(img, params.crop_inset)
    return crop_inset(img, BORDER_PCT)


PLASTIC_MARGIN = 0.3  # density above the middle of the picture's densest part that marks holder plastic
PLASTIC_DENSITY = 2.3  # and denser than this (vs the lamp): a bright sky at a frame's edge is not plastic
MAX_TRIM = 0.2  # never trim more than this much of a side


def plastic_edges(f: np.ndarray) -> tuple[int, int, int, int]:
    """Where holder plastic along the edges of a frame sample ends: ``(y0, y1, x0, x1)``.

    A box drawn a little wider than the film takes in the holder's edge: plastic
    is far denser than any picture, so it would set the white point of a
    negative and turn the whole frame dark and flat. Canon's driver ignores it;
    so does this. ``f`` is float RGB; lines are trimmed from the outside in
    while their median density is well above the densest part of the middle,
    plus one more line where any were (the line half on the plastic).
    """
    h, w = f.shape[:2]
    if h < 8 or w < 8:
        return 0, h, 0, w
    d = -np.log10(np.maximum(f.mean(axis=-1), 1.0 / 65535))
    mid = d[h // 4: h - h // 4, w // 4: w - w // 4]
    limit = max(float(np.percentile(mid, 99.5)) + PLASTIC_MARGIN, PLASTIC_DENSITY)
    rows, cols = np.median(d, axis=1), np.median(d, axis=0)

    def cut(line: np.ndarray) -> tuple[int, int]:
        n = len(line)
        most = int(n * MAX_TRIM)
        a = 0
        while a < most and line[a] > limit:
            a += 1
        b = n
        while n - b < most and line[b - 1] > limit:
            b -= 1
        return a + (a > 0), b - (b < n)

    y0, y1 = cut(rows)
    x0, x1 = cut(cols)
    return y0, y1, x0, x1


def trim_plastic(f: np.ndarray) -> np.ndarray:
    """``f`` without the holder plastic along its edges (see :func:`plastic_edges`)."""
    y0, y1, x0, x1 = plastic_edges(f)
    return f[y0:y1, x0:x1]


VALID_MIN = 4 / 65535  # below this a pixel is "no data" (dead column, holder edge)
VALID_MAX = 0.995  # above this it is clipped / direct light


def stride_sample(img: np.ndarray, max_px: int = 800) -> np.ndarray:
    """Nearest-neighbour subsample: keeps zero / clipped pixels identifiable
    (block averaging would smear them into plausible-looking values)."""
    h, w = img.shape[:2]
    step = max(1, int(np.ceil(max(h, w) / max_px)))
    return img[::step, ::step]


def valid_mask(f: np.ndarray) -> np.ndarray:
    """Pixels that carry information: not zero, not clipped, in any channel."""
    m = (f.min(axis=-1) > VALID_MIN) & (f.max(axis=-1) < VALID_MAX)
    if m.mean() < 0.01:  # almost nothing valid: use everything rather than nothing
        return np.ones(f.shape[:-1], dtype=bool)
    return m


def plausible_base(base: Optional[np.ndarray]) -> bool:
    """A film base is clear film: it transmits a fair amount of light."""
    if base is None:
        return False
    lum = float(np.asarray(base, np.float32) @ np.array([0.2126, 0.7152, 0.0722], np.float32))
    return 0.02 <= lum <= 0.99


def levels_sample(raw_frame: np.ndarray, params: ProcessingParams, dpi: Optional[float] = None) -> np.ndarray:
    """The pixels auto levels are measured on, as float RGB.

    With ``dpi`` the frame is first averaged down to ``LEVELS_DPI``: a finer
    scan has more extreme single pixels (grain, sensor noise), so the same
    frame would otherwise get a wider black-to-white range from a 4800 dpi
    scan than from the 600 dpi preview, and look different once exported.
    """
    inner = frame_interior(raw_frame, params)
    if params.film_type != "slide":
        # Cut the plastic off at (close to) full resolution, before any averaging
        # can blend its edge into the film.
        h, w = inner.shape[:2]
        probe = stride_sample(inner, 1600)
        y0, y1, x0, x1 = plastic_edges(as_float_rgb(probe))
        sy, sx = h / probe.shape[0], w / probe.shape[1]
        inner = inner[int(np.ceil(y0 * sy)): int(y1 * sy), int(np.ceil(x0 * sx)): int(x1 * sx)]
    if dpi:
        k = max(1, int(round(float(dpi) / LEVELS_DPI)))
        h, w = inner.shape[:2]
        if k > 1 and min(h, w) >= 4 * k:
            inner = downsample(inner, int(np.ceil(max(h, w) / k)))
    return as_float_rgb(stride_sample(inner, 800))


def resolve(
    raw_frame: np.ndarray, params: ProcessingParams, film_base: Optional[np.ndarray] = None,
    dpi: Optional[float] = None,
) -> Resolved:
    """Lock film base and levels for a frame; values given in params win over automatic ones.

    Percentiles are taken over valid pixels only, so a few zero columns or
    clipped holes cannot set the white or black point (which used to turn
    whole exports black). ``dpi``: the frame's resolution (see ``levels_sample``).
    """
    base = np.array(params.film_base, dtype=np.float32) if params.film_base else film_base
    if base is not None and (params.film_type == "slide" or not plausible_base(base)):
        base = None
    have_low = params.levels_low is not None and len(params.levels_low) == 3
    have_high = params.levels_high is not None and len(params.levels_high) == 3
    if have_low and have_high:
        return Resolved(base, np.array(params.levels_low, np.float32), np.array(params.levels_high, np.float32))
    f = levels_sample(raw_frame, params, dpi)
    mask = valid_mask(f)
    work = to_working(f, params, base)[mask].reshape(-1, 3)
    if params.film_type == "slide" or params.film_type == "bw_negative":
        lum = work.mean(axis=1)
        lo = np.full(3, np.percentile(lum, LOW_PCT), np.float32)
        hi = np.full(3, np.percentile(lum, HIGH_PCT), np.float32)
    else:
        lo = np.percentile(work, LOW_PCT, axis=0).astype(np.float32)
        hi = np.percentile(work, HIGH_PCT, axis=0).astype(np.float32)
        if base is not None:
            # A measured film base is the true black point (density 0); keep a
            # margin for base fog.
            lo = np.maximum(0.0, lo * 0.5).astype(np.float32)
    if have_low:
        lo = np.array(params.levels_low, np.float32)
    if have_high:
        hi = np.array(params.levels_high, np.float32)
    elif params.channel_balance and len(params.channel_balance) == 3 and params.film_type == "color_negative":
        # A film profile fixes how far red and blue spread compared with green,
        # so a picture full of sky or foliage doesn't shift the colours.
        b = np.maximum(np.array(params.channel_balance, np.float32), 0.05)
        hi = (lo + b * (hi[1] - lo[1])).astype(np.float32)
    hi = np.maximum(hi, lo + 1e-3)
    return Resolved(base, lo, hi)


def _runs(mask: np.ndarray, bridge: int = 0) -> list[tuple[int, int]]:
    """(start, end) index runs of True, joining runs separated by <= ``bridge`` False values."""
    runs: list[list[int]] = []
    i, n = 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            if runs and i - runs[-1][1] <= bridge:
                runs[-1][1] = j
            else:
                runs.append([i, j])
            i = j
        else:
            i += 1
    return [(a, b) for a, b in runs]


def detect_windows(img: np.ndarray, area: Rect, dpi: float, min_mm: float = 15.0) -> list[Rect]:
    """Openings of the film holder in a preview of the whole film unit.

    Holder plastic is opaque; an opening shows the lamp (best: an empty
    holder) or film with its sprocket holes and frame gaps. Columns that are
    mostly open form bands (one per slit); each band is split along its
    length where plastic crosses it (the separate slots of the slide holder).
    """
    f = as_float_rgb(stride_sample(img, 1200))
    s = dpi / 25.4 * f.shape[1] / img.shape[1]  # pixels per mm of the sample
    lum = f @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    b = max(1, int(round(1.0 * s)))  # 1 mm blocks, averaged so sensor noise doesn't count
    hh, ww = (lum.shape[0] // b) * b, (lum.shape[1] // b) * b
    if hh == 0 or ww == 0:
        return []
    bl = lum[:hh, :ww].reshape(hh // b, b, ww // b, b).mean(axis=(1, 3))
    top = float(np.percentile(bl, 99.5)) or 1.0
    dark = max(0.0, float(np.percentile(bl, 2)))  # holder plastic (or the sensor's black level)
    blocks = bl > max(3 * dark, dark + 0.02 * top, 0.01)  # brighter than plastic
    mm = b / s  # block size in mm
    col_frac = blocks.mean(axis=0)
    bands = _runs(col_frac > 0.15, bridge=int(round(1.0 / mm)))
    out: list[Rect] = []
    for c0, c1 in bands:
        if (c1 - c0) * mm < min_mm:
            continue
        rows = blocks[:, c0:c1].mean(axis=1) > 0.5
        for r0, r1 in _runs(rows, bridge=int(round(2.0 / mm))):
            if (r1 - r0) * mm < min_mm:
                continue
            # Tighten the columns to this run.
            cols = blocks[r0:r1, c0:c1].mean(axis=0) > 0.5
            cr = _runs(cols, bridge=int(round(1.0 / mm)))
            if not cr:
                continue
            a0, a1 = c0 + cr[0][0], c0 + cr[-1][1]
            out.append(Rect(
                x=round(area.x + a0 * mm, 1), y=round(area.y + r0 * mm, 1),
                w=round((a1 - a0) * mm, 1), h=round((r1 - r0) * mm, 1),
            ))
    out.sort(key=lambda r: (round(r.x / 10), r.y))
    return out


def _beside_holder(w: Rect, area: Rect, tol: float = 1.0) -> bool:
    """An opening that reaches two or more edges of the film unit: bare glass, not a holder window."""
    sides = (w.x <= area.x + tol, w.y <= area.y + tol,
             w.x + w.w >= area.x + area.w - tol, w.y + w.h >= area.y + area.h - tol)
    return sum(sides) >= 2


def holder_windows(windows: list[Rect], holder_id: str, area: Optional[Rect] = None) -> list[Rect]:
    """Keep the openings that belong to the holder.

    With ``area`` (the whole film unit), an opening that runs to its edges is
    the bare glass beside the holder, not a window: the holder's plastic
    surrounds every real window. The lamp there is often brighter than the
    sensor's range, so calibrating across it fails.

    The 35mm holder has two long film slits of the same size; anything else
    found (its small calibration slots, bare glass beside it) is dropped.
    """
    if area is not None:
        windows = [w for w in windows if not _beside_holder(w, area)]
    if holder_id == "35mm":
        slits = [w for w in windows if max(w.w, w.h) >= 3 * min(w.w, w.h)]
        if len(slits) > 2:
            # The two that match each other best (the slits are cut alike), then the larger pair.
            def mismatch(a: Rect, b: Rect) -> float:
                return abs(a.w - b.w) / max(a.w, b.w) + abs(a.h - b.h) / max(a.h, b.h)

            pairs = [(a, b) for i, a in enumerate(slits) for b in slits[i + 1:]]
            slits = list(min(pairs, key=lambda p: (round(mismatch(*p), 1), -(p[0].w * p[0].h + p[1].w * p[1].h))))
        return match_slits(sorted(slits, key=lambda w: (w.x, w.y)))
    return windows


def match_slits(slits: list[Rect]) -> list[Rect]:
    """The 35mm holder's two slits are cut alike. Very dense film can look like
    plastic and hide part of a slit, so both get the full length either shows."""
    if len(slits) != 2:
        return slits
    a, b = slits
    if a.h >= a.w and b.h >= b.w:  # side by side, running down the film unit
        y0, y1 = min(a.y, b.y), max(a.y + a.h, b.y + b.h)
        return [a.model_copy(update={"y": y0, "h": y1 - y0}), b.model_copy(update={"y": y0, "h": y1 - y0})]
    if a.w > a.h and b.w > b.h:
        x0, x1 = min(a.x, b.x), max(a.x + a.w, b.x + b.w)
        return [a.model_copy(update={"x": x0, "w": x1 - x0}), b.model_copy(update={"x": x0, "w": x1 - x0})]
    return slits
