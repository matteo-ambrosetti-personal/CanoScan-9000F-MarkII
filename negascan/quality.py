"""Quality presets and what they mean for file and print size.

Colour scans are captured and saved at 16 bits per channel: 48-bit colour.

The CanoScan 9000F Mark II's film unit goes up to 9600 dpi, but it resolves
about 1700 ppi of real detail from film (filmscanner.info test). Scanning
above that records more grain and sensor noise than picture, so the middle
presets *oversample*: they scan at a higher resolution and average down in
linear raw, which gives cleaner files rather than just bigger ones. Ultra
keeps every pixel the scanner delivers at 9600 dpi.
"""
from __future__ import annotations

import os

EFFECTIVE_PPI = 1700  # measured real resolution of the 9000F Mark II on film (filmscanner.info)

PRESETS: dict[str, dict] = {
    "low": {
        "label": "Low",
        "scan_dpi": 600, "passes": 1, "dpi": 600, "format": "jpeg", "depth": 8,
        "summary": "Quick look and sharing on screens.",
    },
    "medium": {
        "label": "Medium",
        "scan_dpi": 1200, "passes": 1, "dpi": 1200, "format": "tiff16", "depth": 16,
        "summary": "Good everyday scans and small prints.",
    },
    "high": {
        "label": "High",
        "scan_dpi": 4800, "passes": 1, "dpi": 2400, "format": "tiff16", "depth": 16,
        "summary": "Recommended. Scanned at 4800 dpi and averaged down to 2400: all the real detail, with much "
                   "less noise. Measured on the same film: sharper than Image Capture at 2400 dpi, with half its noise.",
        "recommended": True,
    },
    "extra": {
        "label": "Extra",
        "scan_dpi": 4800, "passes": 2, "dpi": 4800, "format": "tiff16", "depth": 16,
        "summary": "Two passes at 4800 dpi, aligned and averaged: large, clean archive files.",
    },
    "max": {
        "label": "Max",
        "scan_dpi": 9600, "passes": 1, "dpi": 4800, "format": "tiff16", "depth": 16,
        "summary": "Scanned at the full 9600 dpi and averaged down to 4800: the cleanest 4800 dpi file. Slow.",
    },
    "ultra": {
        "label": "Ultra",
        "scan_dpi": 9600, "passes": 1, "dpi": 9600, "format": "tiff16", "depth": 16,
        "summary": "Every pixel the scanner delivers: 9600 dpi, 48-bit colour. Very large files, slow scans.",
    },
}

ORDER = ["low", "medium", "high", "extra", "max", "ultra"]

# Noise removal: scan each frame several times and average the passes,
# measuring after each pass how much random noise is left, until it is below
# the level's goal (or the level's most passes). The goal is the noise of the
# noisiest colour relative to its light, on 2400 ppi pixels of film (see
# processing.stack.NoiseMeter): the same goal gives the same noise per area
# of film at any resolution. Film grain stays; it is part of the picture.
# On the 9000F Mark II, one pass of a colour negative measured 3.4-4.5% in
# blue (the orange mask makes it the noisiest): Light then takes 2-3 passes,
# Medium 3-6, Strong 6-11 and Max 12-16.
NOISE_LEVELS: dict[str, dict] = {
    "off": {
        "label": "Off", "target": None, "max_passes": None,
        "summary": "No noise removal passes: the quality's own passes only.",
    },
    "light": {
        "label": "Light", "target": 0.03, "max_passes": 3,
        "summary": "Scans until the noise is below 3% of the signal, up to 3 passes.",
    },
    "medium": {
        "label": "Medium", "target": 0.02, "max_passes": 6,
        "summary": "Scans until the noise is below 2%, up to 6 passes.",
    },
    "strong": {
        "label": "Strong", "target": 0.014, "max_passes": 12,
        "summary": "Scans until the noise is below 1.4%, up to 12 passes. Slow.",
    },
    "max": {
        "label": "Max", "target": 0.01, "max_passes": 16,
        "summary": "Scans until the noise is below 1%, up to 16 passes. Very slow: for your best frames.",
    },
}
NOISE_ORDER = ["off", "light", "medium", "strong", "max"]
MAX_PASSES = 16


def expected_passes(target: float | None, max_passes: int | None, passes: int = 1,
                    pass_noise: float | None = None) -> tuple[int, int, int | None]:
    """(fewest, most, expected) passes for a noise goal; expected from the noise measured on earlier scans."""
    if not target:
        p = max(1, min(MAX_PASSES, int(passes or 1)))
        return p, p, p
    hi = max(2, min(MAX_PASSES, int(max_passes or 8)))
    lo = max(2, min(hi, int(passes or 1)))
    if not pass_noise:
        return lo, hi, None
    need = int(-(-(pass_noise / target) ** 2 // 1))  # ceil
    return lo, hi, max(lo, min(hi, need))


# 0.5 had four presets and its "ultra" (4800 dpi, 2 passes) is now "extra".
PRESETS_VERSION = 2

def _cm(px: int, ppi: float) -> float:
    return round(px / ppi * 2.54, 1)


def total_ram_bytes() -> int | None:
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        return None


def guess_seconds_per_mm2(scan_dpi: int) -> float:
    """A rough guess of film-unit scan time per pass, before any real scan has been timed.

    Lines grow with the resolution and data with its square; real timings
    (learned from the scanner, see ``rates``) replace this.
    """
    return 0.004 * (scan_dpi / 1000) ** 2 + 0.0004 * (scan_dpi / 1000)


def estimate(w_mm: float, h_mm: float, scan_dpi: int, dpi: int, passes: int, fmt: str,
             rates: dict | None = None, noise_target: float | None = None, max_passes: int | None = None,
             pass_noise: float | None = None) -> dict:
    """Pixel size, file size, memory, scan time and the print sizes a frame supports.

    ``rates`` maps a scan resolution to measured seconds per square millimetre
    per pass on this scanner. With a noise goal the number of passes depends on
    the film; ``pass_noise`` (measured on earlier scans) predicts it.
    """
    lo, hi, expect = expected_passes(noise_target, max_passes, passes, pass_noise)
    passes = expect or hi
    w_px = max(1, round(w_mm / 25.4 * dpi))
    h_px = max(1, round(h_mm / 25.4 * dpi))
    mp = w_px * h_px
    bytes_per = {"tiff16": 6 * 0.75, "tiff8": 3 * 0.8, "png": 3 * 0.6, "jpeg": 3 * 0.12}.get(fmt, 6)
    area = w_mm * h_mm
    measured = None
    if rates:
        measured = rates.get(str(int(scan_dpi))) or rates.get(int(scan_dpi))
    per_mm2 = measured if measured else guess_seconds_per_mm2(scan_dpi)
    seconds = passes * (area * per_mm2 + 8)
    # Memory: the raw scan (16-bit RGB) and, with passes, a float sum of them,
    # plus the saved image; processing itself runs in strips.
    scan_px = (w_mm / 25.4 * scan_dpi) * (h_mm / 25.4 * scan_dpi)
    raw_b = scan_px * 6
    peak = raw_b * (1 if passes <= 1 else 3) + mp * 6 * 2 + 300 * 2**20
    ram = total_ram_bytes()
    detail_ppi = min(dpi, scan_dpi, EFFECTIVE_PPI)
    dw = round(w_mm / 25.4 * detail_ppi)
    dh = round(h_mm / 25.4 * detail_ppi)
    return {
        "pixels": [w_px, h_px],
        "megapixels": round(mp / 1e6, 1),
        "file_mb": round(mp * bytes_per / 1048576, 1),
        "scan_seconds": round(seconds),
        "scan_time_measured": bool(measured),
        "ram_gb": round(peak / 2**30, 1),
        "ram_warning": bool(ram and peak > 0.6 * ram),
        "machine_ram_gb": round(ram / 2**30) if ram else None,
        "print_cm_300": [_cm(w_px, 300), _cm(h_px, 300)],
        "print_cm_240": [_cm(w_px, 240), _cm(h_px, 240)],
        "detail_pixels": [dw, dh],
        "detail_print_cm_300": [_cm(dw, 300), _cm(dh, 300)],
        "oversampling": round(scan_dpi / dpi, 2) if dpi else 1,
        "noise_reduction_factor": round((max(1.0, scan_dpi / dpi) ** 2 * passes) ** 0.5, 2) if dpi else 1,
        "passes": passes,
        "passes_range": [lo, hi],
        "passes_expected": expect,
        "seconds_per_pass": round(seconds / max(1, passes)),
        "pass_noise_pct": round(pass_noise * 100, 2) if pass_noise else None,
        "noise_left_pct": round(pass_noise / passes ** 0.5 * 100, 2) if pass_noise else None,
    }


def output_bytes(w_mm: float, h_mm: float, dpi: int, fmt: str, save_raw: bool = False, scan_dpi: int | None = None) -> int:
    """Upper bound of the bytes an exported frame takes on disk (uncompressed)."""
    px = (w_mm / 25.4 * dpi) * (h_mm / 25.4 * dpi)
    b = px * {"tiff16": 6, "tiff8": 3, "png": 3, "jpeg": 1}.get(fmt, 6)
    if save_raw:
        sd = scan_dpi or dpi
        b += (w_mm / 25.4 * sd) * (h_mm / 25.4 * sd) * 6
    return int(b)
