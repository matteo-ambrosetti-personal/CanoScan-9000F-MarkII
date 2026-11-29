"""Automatic film base detection and auto levels."""
from __future__ import annotations

from typing import Optional

import numpy as np

from ..models import ProcessingParams, Rect
from .pipeline import Resolved, as_float_rgb, crop_inset, downsample, to_working

LOW_PCT = 0.2
HIGH_PCT = 99.8
BORDER_PCT = 4.0  # ignore this much of each side when measuring a frame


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


def resolve(
    raw_frame: np.ndarray, params: ProcessingParams, film_base: Optional[np.ndarray] = None
) -> Resolved:
    """Lock film base and levels for a frame; values given in params win over automatic ones."""
    base = np.array(params.film_base, dtype=np.float32) if params.film_base else film_base
    if base is not None and params.film_type == "slide":
        base = None
    have_low = params.levels_low is not None and len(params.levels_low) == 3
    have_high = params.levels_high is not None and len(params.levels_high) == 3
    if have_low and have_high:
        return Resolved(base, np.array(params.levels_low, np.float32), np.array(params.levels_high, np.float32))
    sample = downsample(frame_interior(raw_frame, params), 800)
    work = to_working(as_float_rgb(sample), params, base).reshape(-1, 3)
    if params.film_type == "slide" or params.film_type == "bw_negative":
        lum = work.mean(axis=1)
        lo = np.full(3, np.percentile(lum, LOW_PCT), np.float32)
        hi = np.full(3, np.percentile(lum, HIGH_PCT), np.float32)
    else:
        lo = np.percentile(work, LOW_PCT, axis=0).astype(np.float32)
        hi = np.percentile(work, HIGH_PCT, axis=0).astype(np.float32)
        if base is not None:
            # A measured film base is the true black point (density 0), keep a
            # small margin for base fog.
            lo = np.minimum(lo, np.maximum(0.0, lo * 0.5)).astype(np.float32)
    if have_low:
        lo = np.array(params.levels_low, np.float32)
    if have_high:
        hi = np.array(params.levels_high, np.float32)
    hi = np.maximum(hi, lo + 1e-3)
    return Resolved(base, lo, hi)
