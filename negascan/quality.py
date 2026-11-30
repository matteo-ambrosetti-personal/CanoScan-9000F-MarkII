"""Quality presets and what they mean for file and print size.

The CanoScan 9000F Mark II resolves about 1700 ppi of real detail from film
(filmscanner.info test), far below its nominal 9600 dpi. Scanning above that
mostly records sensor noise and grain, so the higher presets *oversample*:
they scan at 4800 dpi and average down (and Ultra averages two passes),
which gives cleaner files rather than just bigger ones.
"""
from __future__ import annotations

EFFECTIVE_PPI = 1700  # measured real resolution of the 9000F Mark II on film

PRESETS: dict[str, dict] = {
    "low": {
        "label": "Low", "preview_dpi": 75, "frame_preview_dpi": 300,
        "scan_dpi": 600, "passes": 1, "dpi": 600, "format": "jpeg", "depth": 8,
        "summary": "Quick look and sharing on screens.",
    },
    "medium": {
        "label": "Medium", "preview_dpi": 150, "frame_preview_dpi": 600,
        "scan_dpi": 1200, "passes": 1, "dpi": 1200, "format": "tiff16", "depth": 16,
        "summary": "Good everyday scans and small prints.",
    },
    "high": {
        "label": "High", "preview_dpi": 150, "frame_preview_dpi": 1200,
        "scan_dpi": 4800, "passes": 1, "dpi": 2400, "format": "tiff16", "depth": 16,
        "summary": "Scanned at 4800 dpi and averaged down to 2400: all the detail the scanner sees, with much less noise.",
    },
    "ultra": {
        "label": "Ultra", "preview_dpi": 300, "frame_preview_dpi": 2400,
        "scan_dpi": 4800, "passes": 2, "dpi": 4800, "format": "tiff16", "depth": 16,
        "summary": "Two passes at 4800 dpi averaged: the cleanest, largest archive files. Slow.",
    },
}

ORDER = ["low", "medium", "high", "ultra"]


def _cm(px: int, ppi: float) -> float:
    return round(px / ppi * 2.54, 1)


def estimate(w_mm: float, h_mm: float, scan_dpi: int, dpi: int, passes: int, fmt: str) -> dict:
    """Pixel size, file size, scan time and the print sizes a frame supports."""
    w_px = max(1, round(w_mm / 25.4 * dpi))
    h_px = max(1, round(h_mm / 25.4 * dpi))
    mp = w_px * h_px
    bytes_per = {"tiff16": 6 * 0.75, "tiff8": 3 * 0.8, "png": 3 * 0.6, "jpeg": 3 * 0.12}.get(fmt, 6)
    # Rough timing measured on a 9000F Mark II (film unit): about 0.0045 ms per
    # dpi per square millimetre, plus lamp and positioning per pass.
    seconds = passes * (w_mm * h_mm * 0.0000045 * scan_dpi + 8)
    detail_ppi = min(dpi, scan_dpi, EFFECTIVE_PPI)
    dw = round(w_mm / 25.4 * detail_ppi)
    dh = round(h_mm / 25.4 * detail_ppi)
    return {
        "pixels": [w_px, h_px],
        "megapixels": round(mp / 1e6, 1),
        "file_mb": round(mp * bytes_per / 1048576, 1),
        "scan_seconds": round(seconds),
        "print_cm_300": [_cm(w_px, 300), _cm(h_px, 300)],
        "print_cm_240": [_cm(w_px, 240), _cm(h_px, 240)],
        "detail_pixels": [dw, dh],
        "detail_print_cm_300": [_cm(dw, 300), _cm(dh, 300)],
        "oversampling": round(scan_dpi / dpi, 2) if dpi else 1,
        "noise_reduction_factor": round((max(1.0, scan_dpi / dpi) ** 2 * passes) ** 0.5, 2) if dpi else 1,
    }
