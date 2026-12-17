"""Matching a scan's exposure to the overview preview.

Scanner drivers that set the exposure themselves (the macOS Image Capture
driver of the 9000F Mark II, see scanner/ica.py) give a frame scan a
different exposure than the overview it was planned on. NegaScan takes film
base and levels from the overview, so a frame scanned brighter or darker
would come out too light or too dark.

Canon's driver does more than change the gain: measured on the same frame
(Dec 2026), a scan of one frame relates to a scan of the whole film unit by
``d_frame = 0.87 * d_whole - 0.37`` in density, the same in colour and grey
and at every resolution. So the match is a straight line in density (a gain
and a power in linear terms), measured where the frame and the overview
overlap. It only remaps values: the cleaner signal of the frame scan is kept.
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
    got = _pair(img, area, dpi, ref, ref_area, ref_dpi)
    if got is None:
        return None
    a, b = got
    if a.shape[0] * a.shape[1] < min_pixels:
        return None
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


def _pair(img: np.ndarray, area: Rect, dpi: float, ref: np.ndarray, ref_area: Rect, ref_dpi: float):
    """The overlap of ``img`` and ``ref`` at ``ref``'s resolution, as float arrays (h, w, channels)."""
    inter = area.intersect(ref_area)
    if inter is None or ref_dpi <= 0 or dpi <= 0:
        return None
    k = max(1, int(round(dpi / ref_dpi)))
    s_img, s_ref = dpi / 25.4, ref_dpi / 25.4
    ix0, iy0 = int(round((inter.x - area.x) * s_img)), int(round((inter.y - area.y) * s_img))
    ix1, iy1 = int(round((inter.x + inter.w - area.x) * s_img)), int(round((inter.y + inter.h - area.y) * s_img))
    rx0, ry0 = int(round((inter.x - ref_area.x) * s_ref)), int(round((inter.y - ref_area.y) * s_ref))
    a = _block_mean(img[max(0, iy0):iy1, max(0, ix0):ix1], k)
    b = ref[max(0, ry0):, max(0, rx0):].astype(np.float32)
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    a, b = a[:h, :w], b[:h, :w]
    if a.ndim == 2:
        a = a[..., None]
    if b.ndim == 2:
        b = b[..., None]
    if a.shape[2] == 1 and b.shape[2] == 3:
        # A grey scan (B/W film) against the colour overview: compare with its luminance,
        # as the B/W pipeline sees it, not with its red channel.
        b = (b @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32))[..., None]
    return a, b


def tone_to_reference(img: np.ndarray, area: Rect, dpi: float, ref: np.ndarray, ref_area: Rect, ref_dpi: float,
                      min_pixels: int = 300) -> Optional[np.ndarray]:
    """Per channel ``(slope, offset)`` with ``d_ref = slope * d_img + offset`` (densities of linear uint16 scans).

    Fitted on smooth areas of the overlap (a pixel of misregistration doesn't
    matter there), through the median of each density band so every tone
    counts alike. With too narrow a range of tones only the offset (a gain)
    is measured. ``None`` when there is too little to measure or nothing to do.
    """
    got = _pair(img, area, dpi, ref, ref_area, ref_dpi)
    if got is None:
        return None
    a, b = got
    if a.shape[0] * a.shape[1] < min_pixels:
        return None
    lo, hi = 0.003 * 65535, 0.97 * 65535  # below: holder plastic and the sensor's floor
    out = []
    for c in range(min(a.shape[2], b.shape[2])):
        x, y = a[..., c], b[..., c]
        gy = np.abs(np.diff(y, axis=0, prepend=y[:1])) + np.abs(np.diff(y, axis=1, prepend=y[:, :1]))
        ok = (x > lo) & (x < hi) & (y > lo) & (y < hi)
        if ok.sum() < min_pixels:
            return None
        smooth = ok & (gy <= np.percentile(gy[ok], 50))
        use = smooth if smooth.sum() >= min_pixels else ok
        dx = -np.log10(x[use] / 65535.0)
        dy = -np.log10(y[use] / 65535.0)
        q = np.quantile(dx, np.linspace(0.02, 0.98, 17))
        xs, ys = [], []
        for q0, q1 in zip(q[:-1], q[1:]):
            m = (dx >= q0) & (dx < q1)
            if m.sum() >= 20:
                xs.append(float(np.median(dx[m])))
                ys.append(float(np.median(dy[m])))
        if len(xs) < 3:
            return None
        xs, ys = np.array(xs), np.array(ys)
        if xs[-1] - xs[0] >= 0.3:
            slope, offset = np.polyfit(xs, ys, 1)
            if not 0.6 <= slope <= 1.6:
                slope, offset = 1.0, float(np.median(ys - xs))
        else:
            slope, offset = 1.0, float(np.median(ys - xs))
        out.append((float(slope), float(offset)))
    t = np.array(out, dtype=np.float64)
    if not np.all(np.isfinite(t)):
        return None
    if np.all(np.abs(t[:, 0] - 1.0) <= 0.01) and np.all(np.abs(t[:, 1]) <= 0.009):
        return None  # already within 2 %
    if img.ndim == 3 and t.shape[0] == 1:
        t = np.repeat(t, img.shape[2], axis=0)
    return t


def apply_tone(img: np.ndarray, t: np.ndarray) -> np.ndarray:
    """Remap a linear uint16 image channel by channel: density d becomes ``slope * d + offset``."""
    x = np.arange(65536, dtype=np.float64)
    d = -np.log10(np.maximum(x, 0.5) / 65535.0)
    luts = []
    for slope, offset in t:
        y = 65535.0 * np.power(10.0, -(slope * d + offset))
        lut = np.clip(y + 0.5, 0, 65535).astype(np.uint16)
        lut[0] = 0
        luts.append(lut)
    if img.ndim == 2:
        return luts[0][img]
    out = np.empty_like(img)
    for c in range(img.shape[2]):
        out[..., c] = luts[min(c, len(luts) - 1)][img[..., c]]
    return out
