"""Resample raw scans to another resolution by area averaging.

Averaging in linear raw (before the negative is inverted) is what makes
oversampling worthwhile: each output pixel is the mean of several sensor
readings, so random noise drops by the ratio of resolutions.
"""
from __future__ import annotations

import numpy as np
from PIL import Image


def resample(img: np.ndarray, from_dpi: float, to_dpi: float) -> np.ndarray:
    if not to_dpi or abs(from_dpi - to_dpi) < 0.5:
        return img
    h, w = img.shape[:2]
    nw = max(1, int(round(w * to_dpi / from_dpi)))
    nh = max(1, int(round(h * to_dpi / from_dpi)))
    ratio = from_dpi / to_dpi
    if abs(ratio - round(ratio)) < 1e-6 and ratio >= 1:
        k = int(round(ratio))
        hh, ww = (h // k) * k, (w // k) * k
        out = np.empty((hh // k, ww // k) + img.shape[2:], np.float32)
        band = k * max(1, 256 // k)  # rows per strip, a multiple of k (bounded memory)
        for y0 in range(0, hh, band):
            v = img[y0 : min(hh, y0 + band), :ww].astype(np.float32)
            out[y0 // k : y0 // k + v.shape[0] // k] = v.reshape((v.shape[0] // k, k, ww // k, k) + v.shape[2:]).mean(axis=(1, 3))
    else:
        chans = [img] if img.ndim == 2 else [img[..., c] for c in range(img.shape[2])]
        res = []
        for c in chans:
            pil = Image.fromarray(c.astype(np.float32), mode="F")
            method = Image.BOX if ratio > 1 else Image.BICUBIC
            res.append(np.asarray(pil.resize((nw, nh), method), dtype=np.float32))
        out = res[0] if img.ndim == 2 else np.stack(res, axis=-1)
    if img.dtype == np.uint16:
        return np.clip(out + 0.5, 0, 65535).astype(np.uint16)
    return out.astype(img.dtype)
