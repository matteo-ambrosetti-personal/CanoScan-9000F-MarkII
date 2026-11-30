"""Noise check: what kind of noise a frame has, and what to do about it.

Looks at the flattest parts of the frame (sky, walls) where any variation is
noise rather than detail, and separates:
- random noise (different in every pixel; falls with oversampling and passes),
- fixed column / row patterns (the same streak down every line; removed by
  calibration),
and reports how dense the negative is there (dense areas pass little light,
so their noise is amplified most by the inversion).
"""
from __future__ import annotations

import numpy as np

from ..models import ProcessingParams
from .analysis import resolve
from .pipeline import as_float_rgb, render

CHANNELS = "rgb"


def _highpass(v: np.ndarray, axis: int | None = None) -> np.ndarray:
    """Residual after removing a 5-pixel moving average (keeps noise, not shading)."""
    k = np.ones(5, np.float32) / 5
    if axis is None:
        out = v
        for ax in (0, 1):
            out = np.apply_along_axis(lambda r: np.convolve(r, k, mode="same"), ax, out)
        return v - out
    return v - np.apply_along_axis(lambda r: np.convolve(r, k, mode="same"), axis, v)


def _pattern_ratio(hp: np.ndarray, mask: np.ndarray, axis: int) -> float:
    """How much stronger the per-line average is than random noise would give (about 1 = no pattern)."""
    n = mask.sum(axis=axis)
    total = np.where(mask, hp, 0.0).sum(axis=axis)
    keep = n >= 16
    if keep.sum() < 8:
        return 1.0
    sigma = float(np.std(hp[mask])) + 1e-9
    z = total[keep] / np.sqrt(n[keep])
    return float(np.std(z) / sigma)


def flat_tiles(lum: np.ndarray, tile: int, keep: float = 0.15) -> list[tuple[int, int]]:
    h, w = lum.shape
    scores = []
    for y in range(tile, h - 2 * tile, tile):  # skip the border
        for x in range(tile, w - 2 * tile, tile):
            t = lum[y : y + tile, x : x + tile]
            if t.min() <= 1e-4 or t.max() >= 0.995:
                continue
            gy, gx = np.gradient(t)
            scores.append((float(np.mean(np.abs(gy)) + np.mean(np.abs(gx))), y, x))
    scores.sort()
    n = max(1, int(len(scores) * keep))
    return [(y, x) for _, y, x in scores[:n]]


def check(raw: np.ndarray, params: ProcessingParams, dpi: float) -> dict:
    f = as_float_rgb(raw)
    h, w = f.shape[:2]
    lum = f.mean(axis=2)
    tile = int(max(8, min(64, min(h, w) // 12)))
    tiles = flat_tiles(lum, tile)
    if not tiles or h < 4 * tile or w < 4 * tile:
        return {"ok": False, "verdict": ["The frame is too small to analyse; scan a sharper preview first."]}

    res = resolve(raw, params)
    out = render(raw, params.model_copy(update={"rotate": 0, "flip_h": False, "flip_v": False, "crop_inset": 0}),
                 res, dpi=dpi)
    oh, ow = out.shape[:2]

    raw_stats, out_stats = {}, {}
    for c, name in enumerate(CHANNELS):
        rn, rm, on = [], [], []
        for y, x in tiles:
            t = f[y : y + tile, x : x + tile, c]
            rn.append(np.std(_highpass(t)))
            rm.append(t.mean())
            if y + tile <= oh and x + tile <= ow:
                on.append(np.std(_highpass(out[y : y + tile, x : x + tile, c])))
        mean = float(np.median(rm))
        noise = float(np.median(rn))
        raw_stats[name] = {
            "level": round(mean, 4),
            "snr": round(mean / max(noise, 1e-6), 1),
            "density": round(float(-np.log10(max(mean, 1e-5))), 2),
        }
        out_stats[name] = round(float(np.median(on)) * 255, 2) if on else None

    # Fixed patterns, measured only inside the flat tiles (edges in the
    # picture would otherwise look like streaks): average the high-passed
    # luminance down each column (or along each row). Random noise averages
    # away by sqrt(n); a pattern repeated in every line does not.
    m = 3  # stay clear of the 5-pixel filter's reach into neighbouring detail
    mask = np.zeros(lum.shape, bool)
    for y, x in tiles:
        mask[y + m : y + tile - m, x + m : x + tile - m] = True
    col_ratio = _pattern_ratio(_highpass(lum, axis=1), mask, axis=0)
    row_ratio = _pattern_ratio(_highpass(lum, axis=0), mask, axis=1)

    worst = min(raw_stats, key=lambda k: raw_stats[k]["snr"])
    verdict = []
    if col_ratio > 1.6:
        verdict.append(
            f"Fixed vertical pattern (columns {col_ratio:.1f}x stronger than random noise would give): "
            "this comes from the scanner sensor and is removed by Calibrate on the Preview page."
        )
    if row_ratio > 1.6:
        verdict.append(
            f"Fixed horizontal banding ({row_ratio:.1f}x): usually the lamp flickering or warming up; "
            "let the scanner warm up a few minutes, or scan with 2 passes."
        )
    snr = raw_stats[worst]["snr"]
    dense = raw_stats[worst]["density"]
    if snr < 40:
        verdict.append(
            f"Random sensor noise, worst in the {'red green blue'.split()[CHANNELS.index(worst)]} channel "
            f"(signal-to-noise {snr:.0f}:1 where the film is {'dense' if dense > 1 else 'thin'}, density {dense:.1f}). "
            "Inverting the negative amplifies it. Oversampling (High, Max) halves it, 2 passes (Extra) cut it further, "
            "and Colour noise reduction smooths what is left."
        )
    if not verdict:
        verdict.append("Low noise: the flat areas are clean. What remains is mostly film grain, which is part of the picture.")
    return {
        "ok": True,
        "dpi": round(dpi),
        "tiles": len(tiles),
        "raw": raw_stats,
        "output_noise_8bit": out_stats,
        "column_pattern": round(col_ratio, 2),
        "row_pattern": round(row_ratio, 2),
        "verdict": verdict,
    }
