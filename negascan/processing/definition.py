"""Definition: getting more real detail out of the film unit.

The 9000F Mark II records 4800 or 9600 dpi, but every point of the film
reaches the sensor as a soft spot (the lens, the moving carriage and the
film not lying exactly in focus): its point spread function, PSF. On this
scanner that spot is several 4800 dpi pixels wide, which is why it resolves
far less than it records. Three things here bring detail back:

* **Exact shifts.** Passes are lined up with a Lanczos-3 (windowed sinc)
  shift. Bilinear shifting, used before, softens every pass it moves by a
  fraction of a pixel.
* **Colour registration.** The sensor's red, green and blue lines don't
  fall on exactly the same spot of film; red and blue are moved onto green.
* **Deconvolution.** Richardson-Lucy, with a Gaussian PSF measured on a
  sharp edge of the film (:func:`edge_sigma`). It is done in linear raw at
  scan resolution, before the scan is resampled, where blur is a plain
  convolution of the light.

Exports use the first two (stack.PassAverager and jobs). Deconvolution is
kept as a tool: in a blind test on real film (Dec 2026) it brought the grain
up too much, and exact shifts + colour registration + Sharpen 0.8 looked best.
All sizes of the PSF are given in micrometres of film, so one measurement
serves every resolution.
"""
from __future__ import annotations

import math

import numpy as np

UM_PER_INCH = 25400.0


def px_of_um(um: float, dpi: float) -> float:
    return um * dpi / UM_PER_INCH


# --- Shifting ---------------------------------------------------------------

def _lanczos_taps(frac: float, a: int = 3) -> np.ndarray:
    """Weights for samples at offsets -a+1 .. a, for a point ``frac`` (0..1) past sample 0."""
    k = np.arange(-a + 1, a + 1, dtype=np.float64)
    t = k - frac
    w = np.sinc(t) * np.sinc(t / a)
    w[np.abs(t) >= a] = 0.0
    return (w / w.sum()).astype(np.float32)


def _shift_axis(a: np.ndarray, d: float, axis: int, taps: int = 3) -> np.ndarray:
    """Shift a float array by ``d`` pixels along ``axis`` (content moves towards +d), edges repeated."""
    i = int(math.floor(d))
    f = d - i
    n = a.shape[axis]
    pad = abs(i) + taps + 1
    widths = [(0, 0)] * a.ndim
    widths[axis] = (pad, pad)
    p = np.pad(a, widths, mode="edge")
    # out[x] samples ``a`` at x - d = x - i - f.
    if f < 1e-6:
        sl = [slice(None)] * a.ndim
        sl[axis] = slice(pad - i, pad - i + n)
        return p[tuple(sl)].astype(np.float32)
    # That point lies (1 - f) past sample x - i - 1.
    w = _lanczos_taps(1.0 - f, taps)
    out = np.zeros_like(a, dtype=np.float32)
    base = pad - i - 1
    for j, k in enumerate(range(-taps + 1, taps + 1)):
        sl = [slice(None)] * a.ndim
        sl[axis] = slice(base + k, base + k + n)
        out += w[j] * p[tuple(sl)]
    return out


def shift_sharp(img: np.ndarray, dy: float, dx: float) -> np.ndarray:
    """Like :func:`stack.shift_image` (same sign convention), with Lanczos-3 instead of bilinear."""
    f = img.astype(np.float32)
    if abs(dy) > 1e-6:
        f = _shift_axis(f, dy, 0)
    if abs(dx) > 1e-6:
        f = _shift_axis(f, dx, 1)
    return f


# --- Colour registration ----------------------------------------------------

def refine_shift(ref: np.ndarray, img: np.ndarray, dy: float = 0.0, dx: float = 0.0, rounds: int = 6) -> tuple[float, float]:
    """Make a shift exact to ~0.01 px: least squares on the image gradients (Lucas-Kanade).

    ``(dy, dx)`` is a first guess within a pixel or so (phase correlation's
    sub-pixel peak is off by up to ~0.3 px). Each round moves ``img`` by the
    current guess and solves for what is left. Both crops are normalised, so
    two colour channels of different strength line up too.
    """
    def norm(a):
        a = a.astype(np.float64)
        return (a - a.mean()) / (a.std() + 1e-12)

    r = norm(ref)
    m = 8  # keep clear of the repeated edges a shift brings in
    for _ in range(rounds):
        mv = norm(shift_sharp(img, dy, dx))
        gy, gx = np.gradient(mv)
        gy, gx, diff = gy[m:-m, m:-m], gx[m:-m, m:-m], (r - mv)[m:-m, m:-m]
        a = np.array([[(gy * gy).sum(), (gy * gx).sum()], [(gy * gx).sum(), (gx * gx).sum()]])
        b = np.array([(gy * diff).sum(), (gx * diff).sum()])
        try:
            sy, sx = np.linalg.solve(a, b)
        except np.linalg.LinAlgError:
            break
        # mv(y) = img(y - d); moving d by e changes mv by about -e * gradient.
        sy, sx = float(np.clip(-sy, -1, 1)), float(np.clip(-sx, -1, 1))
        dy, dx = dy + sy, dx + sx
        if abs(sy) < 0.002 and abs(sx) < 0.002:
            break
    return float(dy), float(dx)


def channel_offsets(img: np.ndarray, size: int = 1024, blocks: int = 5) -> list[tuple[float, float]]:
    """(dy, dx) that moves each channel onto green (green's own is 0, 0).

    The offset comes from the sensor's colour lines, so it is the same all
    over the frame, but one patch measures it only to a few tenths of a pixel
    (more so on colour film, where each dye layer holds a different picture,
    and in the dense blue channel of a colour negative). So it is measured on
    up to ``blocks`` of the most detailed parts and the median is taken.
    """
    from .stack import find_shift

    out = []
    for c in range(3):
        if c == 1:
            out.append((0.0, 0.0))
            continue
        found = []
        for y0, x0 in _busiest(img[..., 1], size, blocks):
            win = (slice(y0, y0 + size), slice(x0, x0 + size))
            g = img[..., 1][win].astype(np.float32)
            ch = img[..., c][win].astype(np.float32)
            dy, dx = refine_shift(g, ch, *find_shift(g, ch))
            if abs(dy) <= 4 and abs(dx) <= 4:  # more is not a lens/sensor offset
                found.append((dy, dx))
        dy, dx = (float(np.median([f[0] for f in found])), float(np.median([f[1] for f in found]))) if found else (0.0, 0.0)
        out.append((round(dy, 3), round(dx, 3)))
    return out


def _busiest(a: np.ndarray, size: int, most: int = 1) -> list[tuple[int, int]]:
    """Top-left corners of up to ``most`` ``size`` squares with the most detail, of nine
    spread over ``a``; only those with at least half the detail of the best (a plain sky
    says little about where the colours lie). Squares that coincide (a small picture) count once."""
    h, w = a.shape[:2]
    sh, sw = min(h, size), min(w, size)
    seen: dict[tuple[int, int], float] = {}
    for fy in (0.5, 0.25, 0.75):
        for fx in (0.5, 0.25, 0.75):
            y0 = int(min(max(0.0, fy * h - sh / 2), h - sh))
            x0 = int(min(max(0.0, fx * w - sw / 2), w - sw))
            if (y0, x0) in seen:
                continue
            b = a[y0 : y0 + sh : 4, x0 : x0 + sw : 4].astype(np.float32)
            seen[(y0, x0)] = float(np.abs(np.diff(b, axis=0)).mean() + np.abs(np.diff(b, axis=1)).mean()) if min(b.shape) > 1 else 0.0
    ranked = sorted(seen.items(), key=lambda kv: -kv[1])
    top = ranked[0][1]
    return [at for at, d in ranked[:most] if d >= 0.5 * top]


def register_in_place(img: np.ndarray, offsets: list[tuple[float, float]], min_px: float = 0.08) -> bool:
    """:func:`register_channels` one channel at a time, into ``img`` itself (no full float copy:
    a 9600 dpi frame is several GB as floats). True if a channel moved."""
    moved = False
    for c, (dy, dx) in enumerate(offsets):
        if abs(dy) >= min_px or abs(dx) >= min_px:
            ch = shift_sharp(img[..., c], dy, dx)
            if np.issubdtype(img.dtype, np.integer):
                info = np.iinfo(img.dtype)
                ch += 0.5
                np.clip(ch, info.min, info.max, out=ch)
            img[..., c] = ch
            moved = True
    return moved


def register_channels(img: np.ndarray, offsets: list[tuple[float, float]], min_px: float = 0.08) -> np.ndarray:
    out = img.astype(np.float32, copy=True)
    for c, (dy, dx) in enumerate(offsets):
        if abs(dy) >= min_px or abs(dx) >= min_px:
            out[..., c] = shift_sharp(img[..., c], dy, dx)
    return out


# --- Blur and deconvolution -------------------------------------------------

def gaussian_taps(sigma: float) -> np.ndarray:
    r = max(1, int(math.ceil(3.5 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / max(sigma, 1e-3)) ** 2)
    return (k / k.sum()).astype(np.float32)


def _conv_axis(a: np.ndarray, k: np.ndarray, axis: int) -> np.ndarray:
    r = len(k) // 2
    widths = [(0, 0)] * a.ndim
    widths[axis] = (r, r)
    p = np.pad(a, widths, mode="reflect")
    n = a.shape[axis]
    out = np.zeros_like(a, dtype=np.float32)
    for j in range(len(k)):
        sl = [slice(None)] * a.ndim
        sl[axis] = slice(j, j + n)
        out += k[j] * p[tuple(sl)]
    return out


def gauss_blur(a: np.ndarray, sy: float, sx: float) -> np.ndarray:
    out = a.astype(np.float32)
    if sy > 0.05:
        out = _conv_axis(out, gaussian_taps(sy), 0)
    if sx > 0.05:
        out = _conv_axis(out, gaussian_taps(sx), 1)
    return out


def richardson_lucy(a: np.ndarray, sy: float, sx: float, iterations: int = 10) -> np.ndarray:
    """Richardson-Lucy deconvolution of a non-negative float image (2-D or H x W x C) by a Gaussian."""
    obs = np.maximum(a.astype(np.float32), 0.0)
    eps = 1e-6
    est = obs.copy()
    for _ in range(max(0, int(iterations))):
        conv = gauss_blur(est, sy, sx)
        est *= gauss_blur(obs / np.maximum(conv, eps), sy, sx)
    return est


def deconvolve(img: np.ndarray, sigma_um: tuple[float, float], dpi: float, iterations: int = 10,
               rows: int = 384) -> np.ndarray:
    """Undo a Gaussian blur of ``sigma_um`` (along y, along x; micrometres of film) on raw scanner data.

    Works in row strips with a margin, so a 9600 dpi frame never needs more
    than a few strips of float memory. Returns the input dtype.
    """
    sy, sx = px_of_um(sigma_um[0], dpi), px_of_um(sigma_um[1], dpi)
    if iterations <= 0 or max(sy, sx) < 0.3:
        return img
    scale = 65535.0 if img.dtype == np.uint16 else 1.0
    h = img.shape[0]
    margin = int(math.ceil(3.5 * max(sy, sx))) * 6 + 8
    out = np.empty(img.shape, np.float32 if img.dtype != np.uint16 else np.uint16)
    for y0 in range(0, h, rows):
        y1 = min(h, y0 + rows)
        a0, a1 = max(0, y0 - margin), min(h, y1 + margin)
        part = img[a0:a1].astype(np.float32) / scale
        d = richardson_lucy(part, sy, sx, iterations)[y0 - a0 : y0 - a0 + (y1 - y0)]
        if img.dtype == np.uint16:
            out[y0:y1] = np.clip(d * 65535.0 + 0.5, 0, 65535).astype(np.uint16)
        else:
            out[y0:y1] = d
    return out


# --- Measuring the blur -----------------------------------------------------

def _erf(x: np.ndarray) -> np.ndarray:
    # Abramowitz-Stegun 7.1.26 (|error| < 1.5e-7): numpy has no erf.
    s = np.sign(x)
    x = np.abs(x)
    t = 1.0 / (1.0 + 0.3275911 * x)
    y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-x * x)
    return s * y


def edge_profile(region: np.ndarray, axis: int, bin_px: float = 0.25, half: int = 24):
    """Supersampled edge profile across a straight-ish edge that runs perpendicular to ``axis``.

    ``region`` is a 2-D float image with one edge in it. Each line across the
    edge is located on its own (sub-pixel 50% crossing), so a slanted or
    slightly ragged edge still gives a clean profile. Returns
    (offsets in px, mean values, per-line edge positions).
    """
    a = region if axis == 0 else region.T  # lines run along axis 0 now
    a = a.astype(np.float64)
    n, m = a.shape
    pos = []
    xs, vs = [], []
    k = np.ones(3) / 3
    for j in range(m):
        line = a[:, j]
        sm = np.convolve(line, k, mode="same")
        g = np.abs(np.diff(sm[1:-1]))
        i = int(np.argmax(g)) + 1
        lo_i, hi_i = max(0, i - half), min(n, i + half + 1)
        if i - half < 0 or i + half + 1 > n:
            continue
        left = np.median(line[lo_i : lo_i + half // 2])
        right = np.median(line[hi_i - half // 2 : hi_i])
        if abs(right - left) < 1e-4:
            continue
        mid = 0.5 * (left + right)
        seg = sm[lo_i:hi_i] - mid
        cross = np.where(np.sign(seg[:-1]) != np.sign(seg[1:]))[0]
        if not len(cross):
            continue
        c = cross[np.argmin(np.abs(cross + lo_i - i))]
        t = c + seg[c] / (seg[c] - seg[c + 1]) + lo_i
        pos.append(t)
        norm = (line[lo_i:hi_i] - left) / (right - left)
        xs.append(np.arange(lo_i, hi_i) - t)
        vs.append(norm)
    if not xs:
        return None
    x = np.concatenate(xs)
    v = np.concatenate(vs)
    bins = np.arange(-half, half + bin_px, bin_px)
    idx = np.digitize(x, bins)
    bx, bv = [], []
    for b in range(1, len(bins)):
        sel = idx == b
        if sel.sum() >= 3:
            bx.append(bins[b - 1] + bin_px / 2)
            bv.append(np.median(v[sel]))
    return np.array(bx), np.array(bv), np.array(pos)


def edge_sigma(region: np.ndarray, axis: int) -> dict | None:
    """Gaussian blur (sigma, px) that best explains an edge in ``region`` (least squares on the edge profile)."""
    prof = edge_profile(region, axis)
    if prof is None:
        return None
    x, v, pos = prof
    best = None
    for s in np.arange(0.3, 12.0, 0.02):
        for t0 in np.arange(-0.6, 0.61, 0.05):
            model = 0.5 * (1 + _erf((x - t0) / (math.sqrt(2) * s)))
            A = np.stack([model, np.ones_like(model)], 1)
            coef, *_ = np.linalg.lstsq(A, v, rcond=None)
            err = float(((A @ coef - v) ** 2).sum())
            if best is None or err < best[0]:
                best = (err, float(s), float(t0))
    err, s, t0 = best
    # 10-90% rise, measured on the profile itself (no model).
    def at(level):
        i = np.where(v >= level)[0]
        return float(x[i[0]]) if len(i) else float("nan")
    return {"sigma_px": round(s, 3), "rise_10_90_px": round(at(0.9) - at(0.1), 3), "lines": int(len(pos)),
            "rms": round(math.sqrt(err / len(v)), 4), "edge_tilt_px": round(float(pos.max() - pos.min()), 2)}
