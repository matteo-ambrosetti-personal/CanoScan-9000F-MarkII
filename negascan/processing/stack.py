"""Multi-pass scanning: align several scans of the same frame and average them.

Random sensor noise falls by about sqrt(N) with N passes. The scanner's
carriage does not return to exactly the same place, so passes are aligned
first (phase correlation with sub-pixel refinement) and shifted with
bilinear interpolation.
"""
from __future__ import annotations

import numpy as np

LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def _lum(img: np.ndarray) -> np.ndarray:
    f = img.astype(np.float32)
    return f @ LUMA if f.ndim == 3 else f


def _centre(a: np.ndarray, size: int = 1024) -> np.ndarray:
    h, w = a.shape[:2]
    sh, sw = min(h, size), min(w, size)
    y0, x0 = (h - sh) // 2, (w - sw) // 2
    return a[y0 : y0 + sh, x0 : x0 + sw]


def find_shift(ref: np.ndarray, img: np.ndarray) -> tuple[float, float]:
    """(dy, dx) to apply to ``img`` so that it lines up with ``ref``."""
    a = _centre(_lum(ref))
    b = _centre(_lum(img))
    a = a - a.mean()
    b = b - b.mean()
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1])).astype(np.float32)
    fa = np.fft.fft2(a * win)
    fb = np.fft.fft2(b * win)
    cross = fa * np.conj(fb)
    cross /= np.abs(cross) + 1e-9
    corr = np.fft.ifft2(cross).real
    py, px = np.unravel_index(int(np.argmax(corr)), corr.shape)

    def sub(c_m, c_0, c_p):
        # Sub-pixel peak of a phase-correlation surface (Foroosh et al. 2002):
        # the peak is sinc-shaped, so use the ratio to the larger neighbour.
        if c_p >= c_m:
            return c_p / (c_p + c_0) if (c_p + c_0) > 1e-12 else 0.0
        return -c_m / (c_m + c_0) if (c_m + c_0) > 1e-12 else 0.0

    h, w = corr.shape
    dy = py + sub(corr[(py - 1) % h, px], corr[py, px], corr[(py + 1) % h, px])
    dx = px + sub(corr[py, (px - 1) % w], corr[py, px], corr[py, (px + 1) % w])
    if dy > h / 2:
        dy -= h
    if dx > w / 2:
        dx -= w
    return float(dy), float(dx)


def shift_image(img: np.ndarray, dy: float, dx: float) -> np.ndarray:
    """Shift by a fractional number of pixels (bilinear), edges repeated."""
    f = img.astype(np.float32)
    iy, ix = int(np.floor(dy)), int(np.floor(dx))
    fy, fx = dy - iy, dx - ix
    pad = ((abs(iy) + 2, abs(iy) + 2), (abs(ix) + 2, abs(ix) + 2)) + ((0, 0),) * (f.ndim - 2)
    p = np.pad(f, pad, mode="edge")
    h, w = f.shape[:2]
    oy, ox = abs(iy) + 2 - iy, abs(ix) + 2 - ix

    def at(sy, sx):
        return p[oy - sy : oy - sy + h, ox - sx : ox - sx + w]

    return (
        at(0, 0) * (1 - fy) * (1 - fx)
        + at(1, 0) * fy * (1 - fx)
        + at(0, 1) * (1 - fy) * fx
        + at(1, 1) * fy * fx
    )


def align_and_average(images: list[np.ndarray]) -> tuple[np.ndarray, list[tuple[float, float]]]:
    """Average several scans of the same area after aligning them to the first."""
    if len(images) == 1:
        return images[0], [(0.0, 0.0)]
    ref = images[0]
    h = min(i.shape[0] for i in images)
    w = min(i.shape[1] for i in images)
    acc = ref[:h, :w].astype(np.float32)
    shifts = [(0.0, 0.0)]
    for img in images[1:]:
        img = img[:h, :w]
        dy, dx = find_shift(ref[:h, :w], img)
        if abs(dy) > 50 or abs(dx) > 50:  # not the same picture: don't smear it in
            dy, dx = 0.0, 0.0
        shifts.append((round(dy, 3), round(dx, 3)))
        acc += shift_image(img, dy, dx)
    acc /= len(images)
    out = np.clip(acc + 0.5, 0, 65535).astype(np.uint16) if ref.dtype == np.uint16 else acc
    return out, shifts
