"""Write processed scans to disk."""
from __future__ import annotations

import datetime as _dt
import json
import re
from pathlib import Path

import numpy as np

SAFE_RE = re.compile(r"[^\w\-. ]+")


def safe_name(s: str) -> str:
    s = SAFE_RE.sub("_", s).strip(" .")
    return s or "scan"


def format_name(template: str, **fields) -> str:
    fields.setdefault("date", _dt.date.today().isoformat())
    try:
        name = template.format(**fields)
    except (KeyError, IndexError, ValueError):
        name = "{roll}_{strip}-{frame:02d}".format(**fields)
    return safe_name(name)


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        p = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not p.exists():
            return p
        i += 1


def _is_gray(img: np.ndarray) -> bool:
    if img.ndim == 2:
        return True
    sub = img[:: max(1, img.shape[0] // 64), :: max(1, img.shape[1] // 64)]
    return bool(np.array_equal(sub[..., 0], sub[..., 1]) and np.array_equal(sub[..., 1], sub[..., 2]))


def write_image(img16: np.ndarray, path: Path, fmt: str, dpi: int, jpeg_quality: int = 95) -> Path:
    """Write a uint16 RGB image. Grayscale content is stored as a single channel."""
    import tifffile
    from PIL import Image

    gray = _is_gray(img16)
    data = img16[..., 0] if (gray and img16.ndim == 3) else img16
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "tiff16":
        path = unique_path(path.with_suffix(".tif"))
        tifffile.imwrite(
            path,
            data,
            photometric="minisblack" if gray else "rgb",
            resolution=(dpi, dpi),
            resolutionunit="INCH",
            compression="zlib",
            software="NegaScan",
        )
        return path
    data8 = (data >> 8).astype(np.uint8)
    if fmt == "tiff8":
        path = unique_path(path.with_suffix(".tif"))
        tifffile.imwrite(
            path,
            data8,
            photometric="minisblack" if gray else "rgb",
            resolution=(dpi, dpi),
            resolutionunit="INCH",
            compression="zlib",
            software="NegaScan",
        )
        return path
    im = Image.fromarray(data8, mode="L" if gray else "RGB")
    if fmt == "jpeg":
        path = unique_path(path.with_suffix(".jpg"))
        im.save(path, quality=int(jpeg_quality), dpi=(dpi, dpi), subsampling=0)
    else:
        path = unique_path(path.with_suffix(".png"))
        im.save(path, dpi=(dpi, dpi), optimize=False)
    return path


def write_raw(raw16: np.ndarray, path: Path, dpi: int) -> Path:
    """Unprocessed scanner data (linear, not inverted), for editing elsewhere."""
    import tifffile

    path = unique_path(path.with_name(path.stem + "_raw.tif"))
    path.parent.mkdir(parents=True, exist_ok=True)
    tifffile.imwrite(
        path,
        raw16,
        photometric="minisblack" if raw16.ndim == 2 else "rgb",
        resolution=(dpi, dpi),
        resolutionunit="INCH",
        compression="zlib",
        software="NegaScan",
    )
    return path


def write_sidecar(path: Path, data: dict) -> Path:
    p = path.with_suffix(".json")
    p.write_text(json.dumps(data, indent=2))
    return p
