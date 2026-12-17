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


def _line_pattern(hp: np.ndarray, tiles: list[tuple[int, int]], tile: int, m: int, axis: int) -> float:
    """How much stronger the average along each line is than random noise would give
    (about 1 = no pattern). ``axis=0``: columns (vertical streaks); ``axis=1``: rows (banding).

    Only structure that repeats in flat areas far apart along the same lines
    counts, as a streak from the sensor runs down the whole frame. Grain, the
    lamp's texture and the scanner's own smoothing make neighbouring pixels
    alike, so averaging down a column inside one patch does not cancel them,
    and a test on single patches mistakes them for streaks.
    """
    groups: dict[int, list[tuple[int, np.ndarray, float]]] = {}
    for y, x in tiles:
        t = hp[y + m : y + tile - m, x + m : x + tile - m]
        prof = t.mean(axis=axis)
        key, pos = (x, y) if axis == 0 else (y, x)
        groups.setdefault(key, []).append((pos, prof - prof.mean(), float(np.var(t))))
    prods, var = [], []
    for g in groups.values():
        for i, (pa, a, va) in enumerate(g):
            var.append(va)
            prods += [float(np.mean(a * b)) for pb, b, _ in g[i + 1:] if abs(pa - pb) >= 2 * tile]
    if len(prods) < 3 or not var:
        return 1.0  # too few flat areas along the same lines to tell
    pattern = max(0.0, float(np.mean(prods)))  # power of what repeats along the lines
    return float(np.sqrt(1 + (tile - 2 * m) * pattern / (float(np.mean(var)) + 1e-12)))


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

    res = resolve(raw, params, dpi=dpi)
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

    # Fixed patterns, measured only inside flat tiles (edges in the picture
    # would otherwise look like streaks): average the high-passed luminance
    # down each column (or along each row) of a tile, and compare tiles far
    # apart on the same columns (rows). A pattern repeated in every line
    # agrees between them; noise and grain do not.
    m = 3  # stay clear of the 5-pixel filter's reach into neighbouring detail
    line_tiles = flat_tiles(lum, tile, keep=0.3)
    col_ratio = _line_pattern(_highpass(lum, axis=1), line_tiles, tile, m, axis=0)
    row_ratio = _line_pattern(_highpass(lum, axis=0), line_tiles, tile, m, axis=1)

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
