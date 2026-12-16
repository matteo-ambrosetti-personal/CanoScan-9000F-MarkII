"""Matching a scan's exposure to the overview preview.

Scanner drivers that set the exposure themselves (the macOS Image Capture
driver of the 9000F Mark II, see scanner/ica.py) may give a frame scan a
different gain than the overview it was planned on. NegaScan takes film base
and levels from the overview, so a frame scanned brighter or darker would
come out too light or too dark. The gain is a plain multiplication of the
linear data, so it can be measured where the frame and the overview overlap
and divided out. This only rescales: the cleaner signal of a higher exposure
is kept.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from ..models import Rect


def _block_mean(img: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return img.astype(np.float32)
    h, w = img.shape[0] // k * k, img.shape[1] // k * k
    v = img[:h, :w].astype(np.float32)
    if v.ndim == 2:
        return v.reshape(h // k, k, w // k, k).mean(axis=(1, 3))
    return v.reshape(h // k, k, w // k, k, v.shape[2]).mean(axis=(1, 3))


def gain_to_reference(img: np.ndarray, area: Rect, dpi: float, ref: np.ndarray, ref_area: Rect, ref_dpi: float,
                      min_pixels: int = 300, tolerance: float = 0.02) -> Optional[np.ndarray]:
    """Per-channel factors that bring ``img`` to the gain of ``ref`` (linear uint16 scans).

    ``None`` when the two barely overlap, when there is too little usable
    signal, or when the gains already agree within ``tolerance``.
    """
    inter = area.intersect(ref_area)
    if inter is None or ref_dpi <= 0 or dpi <= 0:
        return None
    k = max(1, int(round(dpi / ref_dpi)))
    s_img, s_ref = dpi / 25.4, ref_dpi / 25.4
    # The overlap in each image's own pixels.
    ix0, iy0 = int(round((inter.x - area.x) * s_img)), int(round((inter.y - area.y) * s_img))
    ix1, iy1 = int(round((inter.x + inter.w - area.x) * s_img)), int(round((inter.y + inter.h - area.y) * s_img))
    rx0, ry0 = int(round((inter.x - ref_area.x) * s_ref)), int(round((inter.y - ref_area.y) * s_ref))
    a = _block_mean(img[max(0, iy0):iy1, max(0, ix0):ix1], k)
    b = ref[max(0, ry0):, max(0, rx0):].astype(np.float32)
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    if h * w < min_pixels:
        return None
    a, b = a[:h, :w], b[:h, :w]
    if a.ndim == 2:
        a = a[..., None]
    if b.ndim == 2:
        b = b[..., None]
    ch = min(a.shape[2], b.shape[2])
    # A pixel or two of misregistration between the two scans does not matter
    # on smooth areas: use those only, and the median of the ratios.
    gains = []
    for c in range(ch):
        x, y = a[..., c], b[..., c]
        gy = np.abs(np.diff(y, axis=0, prepend=y[:1])) + np.abs(np.diff(y, axis=1, prepend=y[:, :1]))
        ok = (x > 0.01 * 65535) & (x < 0.97 * 65535) & (y > 0.01 * 65535) & (y < 0.97 * 65535)
        if ok.sum() < min_pixels:
            return None
        smooth = ok & (gy <= np.percentile(gy[ok], 50))
        use = smooth if smooth.sum() >= min_pixels else ok
        gains.append(float(np.median(y[use] / x[use])))
    g = np.array(gains, dtype=np.float32)
    if not np.all(np.isfinite(g)) or np.any(g <= 0.05) or np.any(g >= 20):
        return None
    if np.all(np.abs(g - 1.0) <= tolerance):
        return None
    if img.ndim == 3 and g.size == 1:
        g = np.repeat(g, img.shape[2])
    return g


def apply_gain(img: np.ndarray, gains: np.ndarray) -> np.ndarray:
    """Multiply a uint16 image by per-channel ``gains`` (in strips, to spare memory)."""
    out = np.empty_like(img)
    step = max(1, 2_000_000 // max(1, img.shape[1]))
    g = gains.astype(np.float32) if img.ndim == 3 else np.float32(gains.flat[0])
    for y in range(0, img.shape[0], step):
        part = img[y:y + step].astype(np.float32) * g
        out[y:y + step] = np.clip(part + 0.5, 0, 65535).astype(np.uint16)
    return out
