"""Negative / slide conversion pipeline.

Stages:
  1. working domain: negatives -> optical density relative to the film base
     (``-log10(T / base)``), slides -> linear transmission;
  2. per-channel black/white points (removes the orange mask and casts);
  3. back to linear light, exposure, white balance, saturation, B&W mix;
  4. sRGB encoding, output levels, brightness, gamma, contrast curve;
  5. sharpening and geometry (crop inset, rotation, flips).

The same code renders interactive previews (on a downsampled image) and the
final high-resolution scans, so what you see is what you export.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..models import ProcessingParams

LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
DENSITY_RANGE = 2.4  # log10 exposure range mapped to the output (about 8 stops)
CHUNK_ROWS = 512
CHUNK_PIXELS = 3_000_000  # per strip: a 9600 dpi frame is 13600 px wide, so ~220 rows


@dataclass
class Resolved:
    """Analysis values locked for a frame (film base and per-channel levels)."""

    film_base: Optional[np.ndarray]
    low: np.ndarray
    high: np.ndarray

    def as_dict(self) -> dict:
        return {
            "film_base": None if self.film_base is None else [round(float(v), 6) for v in self.film_base],
            "levels_low": [round(float(v), 5) for v in self.low],
            "levels_high": [round(float(v), 5) for v in self.high],
        }


def as_float_rgb(raw: np.ndarray) -> np.ndarray:
    img = raw.astype(np.float32)
    if raw.dtype == np.uint16:
        img *= 1.0 / 65535.0
    elif raw.dtype == np.uint8:
        img *= 1.0 / 255.0
    if img.ndim == 2:
        img = np.repeat(img[..., None], 3, -1)
    return img


def to_working(img: np.ndarray, params: ProcessingParams, film_base: Optional[np.ndarray]) -> np.ndarray:
    """Map float RGB scanner data to the working domain (see module doc)."""
    if params.film_type == "slide":
        return img
    eps = 1.0 / 65535  # one 16-bit step: density never exceeds ~4.8
    if params.film_type == "bw_negative":
        lum = img @ LUMA
        b = float(film_base @ LUMA) if film_base is not None else 1.0
        d = -np.log10(np.maximum(lum, eps) / max(b, eps))
        return np.repeat(d[..., None], 3, -1)
    base = film_base if film_base is not None else np.ones(3, dtype=np.float32)
    return -np.log10(np.maximum(img, eps) / np.maximum(base, eps).astype(np.float32))


def downsample(img: np.ndarray, max_px: int) -> np.ndarray:
    """Block-average downsampling so the longest side is <= max_px."""
    h, w = img.shape[:2]
    f = int(np.ceil(max(h, w) / max_px)) if max_px > 0 else 1
    if f <= 1:
        return img
    hh, ww = (h // f) * f, (w // f) * f
    if hh == 0 or ww == 0:
        return img
    out = np.empty((hh // f, ww // f) + img.shape[2:], np.float32)
    band = f * max(1, 512 // f)  # strips of rows: no full float copy of a large scan
    for y0 in range(0, hh, band):
        v = img[y0 : min(hh, y0 + band), :ww].astype(np.float32)
        out[y0 // f : y0 // f + v.shape[0] // f] = v.reshape((v.shape[0] // f, f, ww // f, f) + v.shape[2:]).mean(axis=(1, 3))
    if np.issubdtype(img.dtype, np.integer):
        out = (out + 0.5).astype(img.dtype)
    return out


def _srgb_encode(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055).astype(np.float32)


def _srgb_decode(v: np.ndarray) -> np.ndarray:
    v = np.clip(v, 0, 1)
    return np.where(v <= 0.04045, v / 12.92, np.power((v + 0.055) / 1.055, 2.4)).astype(np.float32)


# Canon's own driver (what Image Capture saves for a negative, B/W, with no
# correction): the output value at each position between the frame's black
# and white points (auto levels: 0 = the lightest 0.5 % of the negative, 1 =
# the densest 0.5 %, read at analysis.LEVELS_DPI). Measured on three B/W
# frames scanned by both apps at 2400 dpi (Dec 2026), with levels from the
# preview and from the scan itself: all six agree within 0.05. Canon keeps a
# little room above the white point, and clips at 0.989.
NATURAL_POS = np.array([-0.3, -0.1, 0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.25])
NATURAL_OUT = np.array([0.0, 0.032, 0.059, 0.095, 0.154, 0.238, 0.340, 0.449, 0.558, 0.663, 0.755, 0.847, 0.908,
                        0.974, 0.988, 1.0])


def _monotone_lut(xs: np.ndarray, ys: np.ndarray, n: int = 4097) -> tuple[np.ndarray, np.ndarray]:
    """A smooth curve through the points that never turns back (Fritsch-Carlson), sampled n times."""
    h = np.diff(xs)
    d = np.diff(ys) / h
    m = np.empty_like(ys)
    m[0], m[-1] = d[0], d[-1]
    m[1:-1] = np.where(d[:-1] * d[1:] > 0, 2 / (1 / np.where(d[:-1] == 0, 1, d[:-1]) + 1 / np.where(d[1:] == 0, 1, d[1:])), 0)
    gx = np.linspace(xs[0], xs[-1], n)
    k = np.clip(np.searchsorted(xs, gx, side="right") - 1, 0, len(h) - 1)
    t = (gx - xs[k]) / h[k]
    h00, h10, h01, h11 = 2 * t**3 - 3 * t**2 + 1, t**3 - 2 * t**2 + t, -2 * t**3 + 3 * t**2, t**3 - t**2
    gy = h00 * ys[k] + h10 * h[k] * m[k] + h01 * ys[k + 1] + h11 * h[k] * m[k + 1]
    return gx, np.clip(np.maximum.accumulate(gy), 0, 1)


_NAT_X, _NAT_Y = _monotone_lut(NATURAL_POS, NATURAL_OUT)


def natural_curve(pos: np.ndarray) -> np.ndarray:
    """Canon's tone curve (display-encoded output) at positions between the frame's levels."""
    return np.interp(pos, _NAT_X, _NAT_Y).astype(np.float32)


def _box_blur(v: np.ndarray, r: int, axis: int) -> np.ndarray:
    if r <= 0:
        return v
    pad = [(0, 0)] * v.ndim
    pad[axis] = (r, r)
    p = np.pad(v, pad, mode="edge")
    n = v.shape[axis]
    acc = np.zeros_like(v)
    for k in range(2 * r + 1):
        acc += np.take(p, np.arange(k, k + n), axis=axis)
    return acc / (2 * r + 1)


def _blur(v: np.ndarray, r: int = 1) -> np.ndarray:
    for _ in range(3):
        v = _box_blur(_box_blur(v, r, 0), r, 1)
    return v


def _tone(work: np.ndarray, params: ProcessingParams, res: Resolved) -> np.ndarray:
    """Working domain -> display-encoded output (float 0..1)."""
    span = np.maximum(res.high - res.low, 1e-4)
    pos = (work - res.low) / span
    if params.film_type == "slide":
        lin = np.clip(pos, 0, None)
    elif params.tone == "natural":
        lin = _srgb_decode(natural_curve(pos))
    else:
        floor = 10.0 ** (-DENSITY_RANGE)
        lin = (np.power(10.0, (np.clip(pos, -0.2, 1.5) - 1.0) * DENSITY_RANGE) - floor) / (1 - floor)
        lin = np.clip(lin, 0, None).astype(np.float32)
    if params.exposure:
        lin = lin * float(2.0 ** params.exposure)
    if params.temperature or params.tint:
        wb = np.array(
            [1 + 0.25 * params.temperature, 1 - 0.18 * params.tint, 1 - 0.25 * params.temperature],
            dtype=np.float32,
        )
        lin = lin * (wb / float(wb @ LUMA))
    lum = lin @ LUMA
    if params.output == "bw" or params.film_type == "bw_negative":
        lin = np.repeat(lum[..., None], 3, -1)
    elif params.saturation != 1.0:
        lin = lum[..., None] + (lin - lum[..., None]) * params.saturation
    v = _srgb_encode(lin)
    if params.black != 0.0 or params.white != 1.0:
        v = (v - params.black) / max(params.white - params.black, 1e-3)
    v = np.clip(v, 0, 1)
    if params.brightness:
        v = np.power(v, float(2.0 ** (-params.brightness)))
    if params.gamma != 1.0:
        v = np.power(v, 1.0 / max(params.gamma, 0.05))
    if params.contrast:
        a = float(2.0 ** (params.contrast * 1.5))
        va = np.power(v, a)
        v = va / (va + np.power(1 - v, a) + 1e-12)
    if params.shadows:
        # Lift (or deepen) the dark tones; black and white stay put.
        v = np.clip(v + params.shadows * 0.6 * v * (1 - v) ** 2, 0, 1)
    if params.highlights:
        # Positive recovers detail in bright areas by pulling them down a little.
        v = np.clip(v - params.highlights * 0.6 * v ** 2 * (1 - v), 0, 1)
    return v.astype(np.float32)


def crop_inset(img: np.ndarray, inset_pct: float) -> np.ndarray:
    if inset_pct <= 0:
        return img
    h, w = img.shape[:2]
    dy, dx = int(h * inset_pct / 100), int(w * inset_pct / 100)
    if h - 2 * dy < 2 or w - 2 * dx < 2:
        return img
    return img[dy : h - dy, dx : w - dx]


def apply_geometry(img: np.ndarray, params: ProcessingParams) -> np.ndarray:
    k = (params.rotate // 90) % 4
    if k:
        img = np.rot90(img, k=-k)  # clockwise
    if params.flip_h:
        img = img[:, ::-1]
    if params.flip_v:
        img = img[::-1]
    return np.ascontiguousarray(img)


def despeckle(v: np.ndarray, threshold: float = 0.06) -> np.ndarray:
    """Remove isolated dots: a pixel brighter than all 8 neighbours (or darker
    than all of them) by more than ``threshold`` takes their median. Real edges
    always have neighbours on both sides, so they are left alone."""
    h, w = v.shape[:2]
    if h < 3 or w < 3:
        return v
    p = np.pad(v, ((1, 1), (1, 1), (0, 0)), mode="edge")
    out = np.empty_like(v)
    step = 128
    for y0 in range(0, h, step):
        y1 = min(h, y0 + step)
        n = y1 - y0
        centre = v[y0:y1]
        nb = np.stack([p[y0 + 1 + dy : y0 + 1 + dy + n, 1 + dx : 1 + dx + w]
                       for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx])
        nmax, nmin = nb.max(axis=0), nb.min(axis=0)
        spot = ((centre - nmax) > threshold) | ((nmin - centre) > threshold)
        if spot.any():
            med = np.median(nb, axis=0)
            out[y0:y1] = np.where(spot, med, centre)
        else:
            out[y0:y1] = centre
    return out


def noise_radii(params: ProcessingParams, dpi: Optional[float]) -> tuple[int, int]:
    """Blur radii (pixels) for chroma and luma noise reduction, scaled to the
    resolution so the effect is the same on the film whatever the dpi."""
    if not dpi:
        return 0, 0
    scale = dpi / 2400.0
    rc = int(round(params.denoise_chroma * 8 * scale)) if params.denoise_chroma > 0 else 0
    rl = int(round(params.denoise_luma * 3 * scale)) if params.denoise_luma > 0 else 0
    return rc, rl


def denoise(v: np.ndarray, params: ProcessingParams, rc: int, rl: int) -> np.ndarray:
    """Colour noise reduction: smooth the colour difference channels and keep
    luminance (detail) untouched; optional light luminance smoothing."""
    if rc <= 0 and rl <= 0:
        return v
    y = v @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    cb = v[..., 2] - y
    cr = v[..., 0] - y
    if rc > 0:
        cb = _blur(cb, rc)
        cr = _blur(cr, rc)
    if rl > 0:
        y = y + params.denoise_luma * (_blur(y, rl) - y)
    r = y + cr
    b = y + cb
    g = (y - 0.299 * r - 0.114 * b) / 0.587
    return np.clip(np.stack([r, g, b], axis=-1), 0, 1).astype(np.float32)


def render(
    raw: np.ndarray, params: ProcessingParams, res: Resolved, out_dtype=np.float32, dpi: Optional[float] = None
) -> np.ndarray:
    """Full pipeline on a (cropped) raw image. Processes in row chunks to bound memory.

    ``dpi`` is the resolution of ``raw``; it scales noise reduction (skipped when unknown).
    """
    raw = crop_inset(raw, params.crop_inset)
    h, w = raw.shape[:2]
    out = np.empty((h, w, 3), dtype=out_dtype)
    rc, rl = noise_radii(params, dpi)
    margin = (8 if params.sharpen > 0 else 0) + 3 * max(rc, rl) + (2 if params.despeckle else 0)
    rows = max(32, min(CHUNK_ROWS, CHUNK_PIXELS // max(1, w)))
    for y0 in range(0, h, rows):
        y1 = min(h, y0 + rows)
        a0, a1 = max(0, y0 - margin), min(h, y1 + margin)
        chunk = as_float_rgb(raw[a0:a1])
        v = _tone(to_working(chunk, params, res.film_base), params, res)
        if params.despeckle:
            v = despeckle(v)
        v = denoise(v, params, rc, rl)
        if params.output == "bw" or params.film_type == "bw_negative":
            v = np.repeat((v @ LUMA)[..., None], 3, -1)
        if params.sharpen > 0:
            v = np.clip(v + params.sharpen * (v - _blur(v, 1)), 0, 1)
        v = v[y0 - a0 : y0 - a0 + (y1 - y0)]
        if out_dtype == np.uint16:
            out[y0:y1] = (v * 65535 + 0.5).astype(np.uint16)
        elif out_dtype == np.uint8:
            out[y0:y1] = (v * 255 + 0.5).astype(np.uint8)
        else:
            out[y0:y1] = v
    return apply_geometry(out, params)


def histogram(img: np.ndarray, bins: int = 64) -> dict:
    """Histogram of a rendered 8-bit or float image (r, g, b, luminance)."""
    v = img.astype(np.float32)
    if img.dtype == np.uint8:
        v /= 255.0
    elif img.dtype == np.uint16:
        v /= 65535.0
    sub = v[:: max(1, v.shape[0] // 400), :: max(1, v.shape[1] // 400)]
    out = {}
    for i, k in enumerate("rgb"):
        out[k] = np.histogram(sub[..., i], bins=bins, range=(0, 1))[0].tolist()
    out["l"] = np.histogram(sub @ LUMA, bins=bins, range=(0, 1))[0].tolist()
    return out
