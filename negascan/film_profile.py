"""Film profiles: what a film stock looks like to the scanner.

Measured once per stock on the Calibration page, from three areas picked on a
preview: bare glass (the lamp), the clear film between two frames (the film
base: a colour negative's orange mask) and pictures on the film. Saved by
name (e.g. "Kodak Portra 400"), a profile gives every frame of that stock the
same film base and the same colour balance between red, green and blue, so
colours invert the same way on every roll instead of being guessed frame by
frame from what happens to be in the picture.

The base is kept relative to the lamp, so a profile still fits when the lamp
is a little brighter or dimmer on another day.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from .models import ProcessingParams, Rect
from .processing.analysis import crop_mm, plausible_base, resolve
from .processing.pipeline import LUMA, as_float_rgb


class ProfileError(ValueError):
    """The picked areas can't be what they should be (said in words for the user)."""


def _area(img: np.ndarray, area: Rect, dpi: float, rect: Rect, what: str) -> tuple[np.ndarray, np.ndarray]:
    region = crop_mm(img, area, dpi, rect)
    if region.ndim < 3 or region.shape[0] * region.shape[1] < 9:
        raise ProfileError(f"The {what} box is outside the preview or too small: drag a bigger box.")
    f = as_float_rgb(region).reshape(-1, 3)
    return np.median(f, axis=0).astype(np.float32), region


def _lum(rgb: np.ndarray) -> float:
    return float(np.asarray(rgb, np.float32) @ LUMA)


def _clear_film(region: np.ndarray, lamp: np.ndarray) -> np.ndarray:
    """The film base in a box drawn over the gap between two frames.

    The gap is the clearest film there is, but only a millimetre or two wide:
    a box drawn by hand also catches the frames' edges. Use its brightest part,
    leaving out anything as bright as bare glass (a sprocket hole, a cut).
    """
    f = as_float_rgb(region).reshape(-1, 3)
    lum = f @ LUMA
    film = lum < 0.9 * _lum(lamp)
    if film.sum() < 9:
        return np.median(f, axis=0).astype(np.float32)  # all bare glass: the check below says so
    f, lum = f[film], lum[film]
    return np.median(f[lum >= np.percentile(lum, 70)], axis=0).astype(np.float32)


def measure(img: np.ndarray, area: Rect, dpi: float, film: Rect, bare: Rect, gap: Rect,
            film_type: str = "color_negative") -> dict:
    """Lamp, film base and colour balance from the three picked areas of a preview."""
    if film_type == "slide":
        raise ProfileError("Film profiles are for negatives: slides have no film base to measure.")
    lamp, _ = _area(img, area, dpi, bare, "no film")
    _, gap_region = _area(img, area, dpi, gap, "gap")
    base = _clear_film(gap_region, lamp)
    _, pictures = _area(img, area, dpi, film, "film")
    if _lum(lamp) < 0.2:
        raise ProfileError("The no-film box is too dark for bare glass: pick an empty part of a slit, "
                           "or the glass beside the holder.")
    if lamp[0] > 1.8 * max(float(lamp[2]), 1e-6):
        raise ProfileError("The no-film box is orange, like film: pick bare glass, with no film over it.")
    if _lum(base) >= 0.95 * _lum(lamp):
        raise ProfileError("The gap box is as bright as the bare glass: pick the clear film between two frames.")
    if not plausible_base(base):
        raise ProfileError("The gap box is too dark to be clear film: is it on the holder plastic?")
    if _lum(np.median(as_float_rgb(pictures).reshape(-1, 3), axis=0)) >= _lum(base):
        raise ProfileError("The film box is brighter than the gap: on a negative the pictures are denser "
                           "than the clear film. Pick the pictures, and the gap between two frames.")
    base_rel = base / np.maximum(lamp, 1e-6)
    res = resolve(pictures, ProcessingParams(film_type=film_type, film_base=[float(v) for v in base]), dpi=dpi)
    lo, hi = res.low, res.high
    span = np.maximum(hi - lo, 1e-3)
    out = {
        "film_type": film_type,
        "lamp": _round(lamp),
        "base": _round(base),
        "base_rel": _round(base_rel),
        "base_density": _round(-np.log10(np.maximum(base_rel, 1e-6))),
        "levels_low": _round(lo),
        "levels_high": _round(hi),
        # How far each colour's densities spread compared with green's: the
        # stock's colour balance, independent of any one picture's exposure.
        "channel_balance": _round(span / span[1]) if film_type == "color_negative" else None,
        "dpi": round(float(dpi)),
    }
    return out


def params_for(profile: dict, name: str, lamp_now: Optional[np.ndarray] = None) -> dict:
    """Frame settings from a saved profile: its base scaled to today's lamp, and its colour balance."""
    base_rel = np.array(profile["base_rel"], np.float32)
    lamp = np.asarray(lamp_now, np.float32) if lamp_now is not None else np.array(profile["lamp"], np.float32)
    return {
        "film_profile": name,
        "film_type": profile.get("film_type", "color_negative"),
        "film_base": _round(base_rel * lamp),
        "channel_balance": profile.get("channel_balance"),
        "lamp_source": "preview" if lamp_now is not None else "profile",
    }


def _round(v) -> list[float]:
    return [round(float(x), 5) for x in np.asarray(v).ravel()]
