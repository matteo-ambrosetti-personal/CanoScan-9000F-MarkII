"""Flat-field calibration for the film unit.

SANE's pixma driver passes the film unit's raw 16-bit data through without
the shading correction Canon's own software applies, so differences between
sensor columns stay in the image as fine vertical streaks. NegaScan corrects
them itself: with the holder removed, a short strip of the bare, lit film
unit is scanned; its per-column brightness becomes a gain profile that every
later scan at that resolution is divided by.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Optional

import numpy as np

from . import store
from .models import Rect

GAIN_MIN, GAIN_MAX = 0.8, 1.25


def _dir() -> Path:
    d = store.home() / "calibration"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _key(device: str) -> str:
    return re.sub(r"[^\w]+", "_", device)


CHANNELS = ("red", "green", "blue")


def build_gains(raw: np.ndarray, trim_rows: bool = True) -> tuple[np.ndarray, dict]:
    """Per-column, per-channel gain from a scan of an evenly lit strip.

    The strip may be the lamp through the empty holder or clear film between
    two frames. Columns that are not evenly lit (holder plastic, the shaded
    edge of a slit, sprocket holes, bare lamp beside the film) get a gain of 1,
    so they are left as they are. A colour channel that the sensor clips
    (the bare lamp is often brighter than the sensor's range in film mode)
    cannot be measured and is left uncorrected; ``info`` says which.
    """
    f = raw.astype(np.float32)
    if f.ndim == 2:
        f = f[..., None]
    h = f.shape[0]
    core = f[h // 10 : h - h // 10] if trim_rows and h >= 10 else f
    top = 65535.0 if raw.dtype == np.uint16 else 1.0
    clip_frac = (core >= top * 0.995).mean(axis=0)  # (W, C)
    # Columns clipped in every colour (bare glass beside the holder, where the
    # lamp shines straight onto the sensor) say nothing about the columns and
    # must not set the reference level, or every window looks too dark.
    saturated = (clip_frac > 0.5).all(axis=1)
    # Trimmed mean per column: robust to dust on the glass, less noisy than a median.
    srt = np.sort(core, axis=0)
    n = srt.shape[0]
    cols = srt[n // 10 : max(n // 10 + 1, n - n // 10)].mean(axis=0)  # (W, C)
    lev = cols.mean(axis=1)
    usable = ~saturated
    # Lit means well above the holder plastic, compared with the brightest
    # light in the strip (clipped or not), so plastic never passes for lit.
    full = float(lev.max()) if lev.size else 0.0
    bright = usable & (lev > 0.3 * full) if full > 0 else np.zeros_like(lev, bool)
    ref = float(np.median(lev[bright])) if bright.any() else 0.0
    # Evenly lit columns only: not plastic or a shaded edge (too dark), not a
    # sprocket hole or bare lamp next to the film (much brighter).
    lit = usable & (lev > 0.8 * ref) & (lev < 1.25 * ref) if ref > 0 else np.zeros_like(lev, bool)
    gains = np.ones_like(cols)
    ok, clipped, levels = [], [], []
    nch = cols.shape[1]
    for c in range(nch):
        valid = lit & (clip_frac[:, c] < 0.002)
        name = CHANNELS[c] if nch == 3 else "grey"
        if lit.any() and clip_frac[lit, c].mean() > 0.01 or not lit.any() and saturated.any():
            clipped.append(name)
        if valid.sum() < max(8, 0.5 * lit.sum()):
            continue
        med = float(np.median(cols[valid, c]))
        gains[valid, c] = cols[valid, c] / max(med, 1e-6)
        ok.append(name)
        levels.append(med / top)
    info = {
        "level": round(float(np.mean(levels)), 4) if levels else 0.0,
        "lit_fraction": round(float(lit.mean()), 4) if lit.size else 0.0,
        "blocked_fraction": round(float(1 - lit.mean()), 4) if lit.size else 1.0,
        "clipped_fraction": round(float(clip_frac[lit].mean()), 4) if lit.any() else 0.0,
        "channels": ok,
        "clipped_channels": clipped,
        "bright_level": round(full / top, 4),
        "saturated_fraction": round(float(saturated.mean()), 4) if saturated.size else 0.0,
        "spread": round(float(np.std(gains[lit])) if lit.any() else 0.0, 5),
    }
    return np.clip(gains, GAIN_MIN, GAIN_MAX).astype(np.float32), info


def stitch(parts: list[tuple[float, np.ndarray]], dpi: int) -> tuple[float, np.ndarray]:
    """Join gains measured on separate strips (one per holder window) into one row of columns."""
    s = dpi / 25.4
    x0 = min(x for x, _ in parts)
    x1 = max(x + g.shape[0] / s for x, g in parts)
    nch = parts[0][1].shape[1]
    out = np.ones((int(round((x1 - x0) * s)) + 1, nch), np.float32)
    for x, g in parts:
        i = int(round((x - x0) * s))
        n = min(g.shape[0], out.shape[0] - i)
        out[i : i + n] = g[:n]
    return x0, out


def save(device: str, dpi: int, x0_mm: float, gains: np.ndarray, info: dict) -> Path:
    p = _dir() / f"{_key(device)}_{int(dpi)}.npz"
    np.savez_compressed(p, gains=gains, x0=x0_mm, dpi=dpi, stamp=time.time(), level=info.get("level", 0))
    return p


def status(device: str) -> list[dict]:
    out = []
    for p in sorted(_dir().glob(f"{_key(device)}_*.npz")):
        try:
            d = np.load(p)
            g = d["gains"]
            out.append({
                "dpi": int(d["dpi"]), "date": float(d["stamp"]),
                "x0": float(d["x0"]), "width_mm": round(g.shape[0] / (int(d["dpi"]) / 25.4), 1),
            })
        except Exception:  # noqa: BLE001 - a broken file is just skipped
            continue
    return sorted(out, key=lambda r: r["dpi"])


def load(device: str, dpi: int) -> Optional[tuple[np.ndarray, float, int]]:
    """Gains for this dpi, or the nearest calibrated resolution."""
    files = list(_dir().glob(f"{_key(device)}_*.npz"))
    if not files:
        return None

    def dpi_of(p: Path) -> int:
        return int(p.stem.rsplit("_", 1)[1])

    best = min(files, key=lambda p: (abs(dpi_of(p) - dpi), -dpi_of(p)))
    d = np.load(best)
    return d["gains"].astype(np.float32), float(d["x0"]), int(d["dpi"])


def apply(raw: np.ndarray, area: Rect, dpi: int, cal: tuple[np.ndarray, float, int], inplace: bool = False) -> np.ndarray:
    """Divide each column by the calibrated gain at its position on the film unit.

    Works in strips of rows (a 9600 dpi frame is 740 MB); ``inplace`` reuses
    the input's memory for a uint16 scan.
    """
    gains, x0, cdpi = cal
    w = raw.shape[1]
    s = dpi / 25.4
    xs = area.x + (np.arange(w) + 0.5) / s  # mm of each output column
    cs = cdpi / 25.4
    cxs = x0 + (np.arange(gains.shape[0]) + 0.5) / cs
    g = gains
    if cdpi != dpi:
        # A different resolution bins sensor columns differently: compare
        # like with like by smoothing the profile over one output pixel.
        k = max(1, int(round(cdpi / dpi)))
        if k > 1:
            kernel = np.ones(k, np.float32) / k
            g = np.stack([np.convolve(g[:, c], kernel, mode="same") for c in range(g.shape[1])], axis=1)
    nch = raw.shape[2] if raw.ndim == 3 else 1
    col_gain = np.ones((w, nch), np.float32)
    inside = (xs >= cxs[0]) & (xs <= cxs[-1])
    if cdpi == dpi:
        # Same resolution: column for column (nearest), so the fine pattern
        # is matched exactly rather than blurred by interpolation.
        idx = np.clip(np.round((xs - cxs[0]) * cs).astype(int), 0, gains.shape[0] - 1)
        for c in range(nch):
            col_gain[inside, c] = g[idx[inside], min(c, g.shape[1] - 1)]
    else:
        for c in range(nch):
            gc = g[:, min(c, g.shape[1] - 1)]
            col_gain[inside, c] = np.interp(xs[inside], cxs, gc)
    inv = (1.0 / col_gain).astype(np.float32)
    inv = inv[:, 0][None, :] if raw.ndim == 2 else inv[None, :, :]
    out = raw if inplace else np.empty_like(raw)
    step = 256
    for y0 in range(0, raw.shape[0], step):
        f = raw[y0 : y0 + step].astype(np.float32)
        f *= inv
        if raw.dtype == np.uint16:
            f += 0.5
            np.clip(f, 0, 65535, out=f)
        out[y0 : y0 + step] = f.astype(raw.dtype)
    return out
