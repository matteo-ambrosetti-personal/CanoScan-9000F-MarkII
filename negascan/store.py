"""Save and load sessions (full plan + settings + preview) and holder layouts."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Optional

import numpy as np

from .models import Rect

NAME_RE = re.compile(r"^[\w\- .]{1,80}$")


def home() -> Path:
    return Path(os.environ.get("NEGASCAN_HOME", Path.home() / "NegaScan")).expanduser()


def default_output_dir() -> str:
    pics = Path.home() / "Pictures"
    return str((pics if pics.exists() else Path.home()) / "NegaScan")


def _dir(kind: str) -> Path:
    d = home() / kind
    d.mkdir(parents=True, exist_ok=True)
    return d


def check_name(name: str) -> str:
    name = name.strip()
    if not NAME_RE.match(name) or name.startswith("."):
        raise ValueError("Names may contain letters, digits, spaces, '-', '_' and '.' (max 80 characters).")
    return name


def list_items(kind: str) -> list[dict]:
    d = _dir(kind)
    out = []
    for p in sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        out.append({"name": p.stem, "modified": p.stat().st_mtime})
    return out


def save(kind: str, name: str, data: dict) -> None:
    name = check_name(name)
    (_dir(kind) / f"{name}.json").write_text(json.dumps(data, indent=1))


def load(kind: str, name: str) -> dict:
    name = check_name(name)
    p = _dir(kind) / f"{name}.json"
    if not p.exists():
        raise FileNotFoundError(name)
    return json.loads(p.read_text())


def delete(kind: str, name: str) -> None:
    name = check_name(name)
    for p in (_dir(kind) / f"{name}.json", _dir(kind) / f"{name}.preview.tif"):
        if p.exists():
            p.unlink()


def save_preview(name: str, image: np.ndarray, area: Rect, dpi: int) -> None:
    import tifffile

    name = check_name(name)
    tifffile.imwrite(
        _dir("sessions") / f"{name}.preview.tif",
        image,
        compression="zlib",
        metadata={"area": json.dumps(area.model_dump()), "dpi": dpi},
    )


def load_preview(name: str) -> Optional[tuple[np.ndarray, Rect, int]]:
    import tifffile

    name = check_name(name)
    p = _dir("sessions") / f"{name}.preview.tif"
    if not p.exists():
        return None
    with tifffile.TiffFile(p) as tf:
        img = tf.asarray()
        meta = tf.shaped_metadata[0] if tf.shaped_metadata else {}
    area = Rect(**json.loads(meta["area"])) if "area" in meta else Rect(x=0, y=0, w=216, h=297)
    return img, area, int(meta.get("dpi", 150))


# -- holder profiles: useful area and preview orientation per holder ---------
def holders_file() -> Path:
    home().mkdir(parents=True, exist_ok=True)
    return home() / "holders.json"


PREF_KEYS = {
    "preset", "preview_dpi", "frame_preview_dpi", "scan_dpi", "passes", "dpi", "format", "depth",
    "output_dir", "filename_template", "jpeg_quality", "save_raw", "save_sidecar", "use_calibration",
    "holder_id", "film_type",
}


def prefs_file() -> Path:
    return home() / "prefs.json"


def prefs() -> dict:
    """Settings remembered between launches (export folder, name pattern, quality...)."""
    try:
        data = json.loads(prefs_file().read_text())
        return {k: v for k, v in data.items() if k in PREF_KEYS} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(data: dict) -> dict:
    keep = {k: v for k, v in data.items() if k in PREF_KEYS and isinstance(v, (str, int, float, bool))}
    home().mkdir(parents=True, exist_ok=True)
    prefs_file().write_text(json.dumps(keep, indent=1))
    return keep


def holder_profiles() -> dict:
    p = holders_file()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def save_holder_profile(holder_id: str, data: dict) -> dict:
    if not NAME_RE.match(holder_id):
        raise ValueError("bad holder id")
    profiles = holder_profiles()
    cur = profiles.get(holder_id, {})
    area = data.get("area", cur.get("area"))
    if area is not None:
        area = Rect(**area).model_dump()
    rotation = int(data.get("rotation", cur.get("rotation", 0))) % 360
    if rotation not in (0, 90, 180, 270):
        raise ValueError("rotation must be 0, 90, 180 or 270")
    profiles[holder_id] = {"area": area, "rotation": rotation}
    holders_file().write_text(json.dumps(profiles, indent=1))
    return profiles[holder_id]
