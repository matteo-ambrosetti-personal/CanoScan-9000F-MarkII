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
# Each scanner backend measures positions from its own origin: SANE from the
# corner of the whole platen, the macOS driver from the corner of the film
# unit's lit area. Profiles (film windows) are kept per coordinate space so
# switching backends never applies one's windows to the other.
_SPACE = ""


def set_coordinate_space(name: str) -> None:
    global _SPACE
    _SPACE = name if name and NAME_RE.match(name) else ""


def coordinate_space() -> str:
    return _SPACE


def holders_file() -> Path:
    home().mkdir(parents=True, exist_ok=True)
    return home() / (f"holders-{_SPACE}.json" if _SPACE else "holders.json")


PREF_KEYS = {
    "preset", "preview_dpi", "frame_preview_dpi", "scan_dpi", "passes", "dpi", "format", "depth",
    "output_dir", "filename_template", "jpeg_quality", "save_raw", "save_sidecar", "use_calibration",
    "holder_id", "film_type", "presets_version", "adjust_margin", "noise", "noise_target", "max_passes",
    "map_pos", "map_rot", "map_flip_lr", "map_flip_fb", "map_version", "names_version", "number_reverse",
}


def prefs_file() -> Path:
    return home() / "prefs.json"


def prefs() -> dict:
    """Settings remembered between launches (export folder, name pattern, quality...)."""
    try:
        data = json.loads(prefs_file().read_text())
        out = {k: v for k, v in data.items() if k in PREF_KEYS} if isinstance(data, dict) else {}
        from .export import DEFAULT_TEMPLATE, OLD_TEMPLATES

        if out.get("filename_template") in OLD_TEMPLATES:
            out["filename_template"] = DEFAULT_TEMPLATE  # an earlier default, not the user's own pattern
        return out
    except (OSError, ValueError):
        return {}


def save_prefs(data: dict) -> dict:
    keep = {k: v for k, v in data.items() if k in PREF_KEYS and isinstance(v, (str, int, float, bool))}
    home().mkdir(parents=True, exist_ok=True)
    prefs_file().write_text(json.dumps(keep, indent=1))
    return keep


def rates_file() -> Path:
    return home() / "scan_rates.json"


def scan_rates() -> dict:
    """Measured scan time on this scanner: seconds per square millimetre per pass, by dpi."""
    try:
        data = json.loads(rates_file().read_text())
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def record_scan_rate(dpi: int, seconds_per_mm2: float) -> dict:
    """Blend a new timing into the stored rate for that resolution (recent scans weigh more)."""
    rates = scan_rates()
    key = str(int(dpi))
    old = rates.get(key)
    rates[key] = round(seconds_per_mm2 if old is None else 0.6 * old + 0.4 * seconds_per_mm2, 6)
    home().mkdir(parents=True, exist_ok=True)
    rates_file().write_text(json.dumps(rates, indent=1))
    return rates


def noise_file() -> Path:
    return home() / "pass_noise.json"


def pass_noise() -> Optional[float]:
    """Random noise of one pass measured on recent scans (relative, at 2400 ppi, noisiest colour)."""
    try:
        v = json.loads(noise_file().read_text()).get("single_pass")
        return float(v) if v else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def record_pass_noise(value: float) -> None:
    """Blend a new measurement in (recent scans weigh more): it sets how many passes the estimate expects."""
    old = pass_noise()
    new = value if old is None else 0.6 * old + 0.4 * value
    home().mkdir(parents=True, exist_ok=True)
    noise_file().write_text(json.dumps({"single_pass": round(new, 5)}, indent=1))


DEFAULT_ROTATION = 270  # strips run across the screen, the start of the strip on the left


def _profile_out(p: dict) -> dict:
    """A holder profile with defaults: windows, and the horizontal view unless the user turned it."""
    out = {"area": p.get("area"), "windows": p.get("windows") or [], "rotation_set": bool(p.get("rotation_set")),
           "auto": bool(p.get("auto"))}  # auto: windows found in a preview, not set up by hand
    if p.get("lamp"):
        out["lamp"] = float(p["lamp"])  # bare lamp level through the empty holder (set up)
    out["rotation"] = int(p.get("rotation", DEFAULT_ROTATION)) % 360 if out["rotation_set"] else DEFAULT_ROTATION
    return out


def holder_profiles() -> dict:
    p = holders_file()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    return {k: _profile_out(v) for k, v in data.items() if isinstance(v, dict)}


def save_holder_profile(holder_id: str, data: dict) -> dict:
    """Update a holder's profile. Only the fields given change."""
    if not NAME_RE.match(holder_id):
        raise ValueError("bad holder id")
    profiles = holder_profiles()
    cur = profiles.get(holder_id) or _profile_out({})
    area = data.get("area", cur.get("area"))
    if area is not None:
        area = Rect(**area).model_dump()
    windows = data.get("windows", cur.get("windows")) or []
    windows = [Rect(**w).model_dump() for w in windows]
    if "rotation" in data:
        rotation = int(data["rotation"]) % 360
        if rotation not in (0, 90, 180, 270):
            raise ValueError("rotation must be 0, 90, 180 or 270")
        rotation_set = True
    else:
        rotation, rotation_set = cur["rotation"], cur["rotation_set"]
    profiles[holder_id] = {"area": area, "windows": windows, "rotation": rotation, "rotation_set": rotation_set}
    # Windows found in a preview stay "auto" (each full preview may refine them); any other change of
    # the windows (holder setup, Detect, Draw, typing) makes them the user's own.
    if "windows" in data:
        profiles[holder_id]["auto"] = bool(data.get("auto"))
    elif cur.get("auto"):
        profiles[holder_id]["auto"] = True
    lamp = data.get("lamp", cur.get("lamp"))
    if lamp:
        profiles[holder_id]["lamp"] = round(float(lamp), 4)
    holders_file().write_text(json.dumps(profiles, indent=1))
    return profiles[holder_id]
