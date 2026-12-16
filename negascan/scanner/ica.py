"""Scanner backend using the scanner's own macOS driver (Image Capture).

On the CanoScan 9000F Mark II this is Canon's "IJScanner4" driver, which sets
the film exposure itself (the way Canon's ScanGear does) and so gives much
cleaner film scans than SANE, which always scans film at the default exposure.
Measured on the same B/W negative at 2400 dpi (Dec 2026), pixel-level noise
was 0.0059-0.0064 with this driver, 0.0098 with SANE (two passes averaged) and
0.0052 with VueScan at 4x exposure. The driver also delivers 9600 dpi.

The driver is reached through Apple's ImageCaptureCore framework, from a
separate helper process (see ``ica_helper``), the same way ``sane_cli`` runs
``scanimage``. Each scan writes a 16-bit TIFF that the driver encodes with a
gamma curve (tagged "Generic Gray Gamma 2.2" / an RGB profile); the curve in
the file's ICC profile is undone here, so the rest of NegaScan gets linear
data as from SANE.

Coordinates: millimetres from the top-left corner of the functional unit's
scan area, which on the film unit is the lit area (about 70 x 242 mm), not
the whole platen SANE reports. Holder profiles are therefore kept apart from
SANE's (see ``store.set_coordinate_space``).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
from typing import Optional

import numpy as np

from ..models import Capabilities, Device, Rect, SourceInfo
from .base import ScanCancelled, ScanRequest, ScanResult, ScannerError, to_uint16

PREFIX = "ica:"
FILM_SOURCE = "Transparency"
FLATBED_SOURCE = "Flatbed"
CANON_DRIVER = "/Library/Image Capture/Devices/Canon IJScanner4.app"


def helper_command() -> list[str]:
    """How to start the helper: the app binary itself when frozen, else this Python."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--ica-helper"]
    return [sys.executable, "-m", "negascan.scanner.ica_helper"]


def available() -> bool:
    """True on a Mac where PyObjC's ImageCaptureCore wrapper can be imported."""
    if sys.platform != "darwin":
        return False
    if getattr(sys, "frozen", False):
        return True
    import importlib.util

    return importlib.util.find_spec("ImageCaptureCore") is not None


# --- ICC tone curves -----------------------------------------------------------

def _s15(b: bytes) -> float:
    return struct.unpack(">i", b)[0] / 65536.0


def _curve_fn(icc: bytes, off: int):
    """Return f(x) mapping encoded values 0..1 to linear 0..1 for one ICC TRC tag."""
    kind = icc[off:off + 4]
    if kind == b"curv":
        n = struct.unpack(">I", icc[off + 8:off + 12])[0]
        if n == 0:
            return lambda x: x
        if n == 1:
            g = struct.unpack(">H", icc[off + 12:off + 14])[0] / 256.0
            return lambda x, g=g: np.power(x, g)
        table = np.frombuffer(icc[off + 12:off + 12 + 2 * n], dtype=">u2").astype(np.float64) / 65535.0
        grid = np.linspace(0.0, 1.0, n)
        return lambda x, t=table, gr=grid: np.interp(x, gr, t)
    if kind == b"para":
        ftype = struct.unpack(">H", icc[off + 8:off + 10])[0]
        count = {0: 1, 1: 3, 2: 4, 3: 5, 4: 7}.get(ftype)
        if count is None:
            return None
        p = [_s15(icc[off + 12 + 4 * i:off + 16 + 4 * i]) for i in range(count)]
        g = p[0]
        if ftype == 0:
            return lambda x: np.power(x, g)
        a, b = p[1], p[2]

        def pw(x):
            return np.power(np.clip(a * x + b, 0, None), g)

        if ftype == 1:
            return lambda x: np.where(x >= -b / a, pw(x), 0.0)
        if ftype == 2:
            c = p[3]
            return lambda x: np.where(x >= -b / a, pw(x) + c, c)
        if ftype == 3:
            c, d = p[3], p[4]
            return lambda x: np.where(x >= d, pw(x), c * x)
        c, d, e, f = p[3], p[4], p[5], p[6]
        return lambda x: np.where(x >= d, pw(x) + e, c * x + f)
    return None


def icc_luts(icc: Optional[bytes], channels: int) -> Optional[list[np.ndarray]]:
    """Per-channel 65536-entry uint16 lookup tables that undo the profile's tone curves.

    ``None`` when there is no usable profile (the data is then taken as linear).
    """
    if not icc or len(icc) < 132:
        return None
    try:
        n = struct.unpack(">I", icc[128:132])[0]
        tags = {}
        for i in range(n):
            base = 132 + 12 * i
            sig = icc[base:base + 4]
            off, size = struct.unpack(">II", icc[base + 4:base + 12])
            tags[sig] = off
        names = [b"kTRC"] if channels == 1 else [b"rTRC", b"gTRC", b"bTRC"]
        if channels == 1 and b"kTRC" not in tags and b"gTRC" in tags:
            names = [b"gTRC"]
        if channels != 1 and b"rTRC" not in tags and b"kTRC" in tags:
            names = [b"kTRC"] * 3  # a grey profile on colour data: the same curve on every channel
        x = np.arange(65536, dtype=np.float64) / 65535.0
        luts = []
        for nm in names:
            if nm not in tags:
                return None
            fn = _curve_fn(icc, tags[nm])
            if fn is None:
                return None
            luts.append((np.clip(fn(x), 0.0, 1.0) * 65535.0 + 0.5).astype(np.uint16))
        return luts
    except (struct.error, IndexError, ValueError, ZeroDivisionError):
        return None


def linearize(img: np.ndarray, luts: Optional[list[np.ndarray]]) -> np.ndarray:
    if not luts:
        return img
    if img.ndim == 2:
        return luts[0][img]
    out = np.empty_like(img)
    for c in range(img.shape[-1]):
        out[..., c] = luts[min(c, len(luts) - 1)][img[..., c]]
    return out


# --- backend -------------------------------------------------------------------

class ImageCaptureBackend:
    name = "ica"
    prefix = PREFIX
    space = "ica"  # holder profiles in this backend's own coordinates

    # Opening the driver's session can take a while (the lamp warms up).
    LIST_TIMEOUT = 40
    CAPS_TIMEOUT = 120

    def __init__(self, command: Optional[list[str]] = None):
        self.cmd = command or helper_command()
        self._caps: dict[str, Capabilities] = {}
        self._units: dict[str, dict] = {}

    def _run(self, args: list[str], timeout: float) -> dict:
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        try:
            res = subprocess.run([*self.cmd, *args], capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired as e:
            raise ScannerError(f"the scanner driver did not answer ({args[0]})") from e
        except OSError as e:
            raise ScannerError(f"could not start the scanner helper: {e}") from e
        if res.returncode != 0:
            raise ScannerError(_last_error(res.stderr) or f"scanner helper failed ({res.returncode})")
        try:
            return json.loads(res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError) as e:
            raise ScannerError("the scanner helper gave no answer") from e

    def list_devices(self) -> list[Device]:
        data = self._run(["list"], self.LIST_TIMEOUT)
        out = []
        for d in data.get("devices", []):
            name = d.get("name") or "Scanner"
            vendor = "Canon" if name.lower().startswith("canoscan") else ""
            out.append(Device(id=PREFIX + name, vendor=vendor, model=name, type="scanner (its own macOS driver)",
                              backend="ica"))
        return out

    def capabilities(self, device: str) -> Capabilities:
        if device in self._caps:
            return self._caps[device]
        data = self._run(["caps", "--device", _name(device)], self.CAPS_TIMEOUT)
        caps = caps_from(device, data)
        self._caps[device] = caps
        self._units[device] = {u["name"]: u for u in data.get("units", [])}
        return caps

    def scan(self, req: ScanRequest) -> ScanResult:
        import tifffile

        caps = self.capabilities(req.device)
        source = req.source or caps.film_source or FLATBED_SOURCE
        unit = "transparency" if source == FILM_SOURCE else "flatbed"
        src_area = next((s.area_mm for s in caps.sources if s.name == source), None)
        a = req.area
        if src_area:
            x0, y0 = max(0.0, min(a.x, src_area.w)), max(0.0, min(a.y, src_area.h))
            x1, y1 = max(x0, min(a.x + a.w, src_area.w)), max(y0, min(a.y + a.h, src_area.h))
            a = Rect(x=x0, y=y0, w=max(0.1, x1 - x0), h=max(0.1, y1 - y0))
        depth = 16 if req.depth >= 16 else 8
        tmp = tempfile.mkdtemp(prefix="negascan_ica_")
        args = ["scan", "--device", _name(req.device), "--unit", unit, "--dpi", str(int(req.dpi)),
                "--x", f"{a.x:.3f}", "--y", f"{a.y:.3f}", "--w", f"{a.w:.3f}", "--h", f"{a.h:.3f}",
                "--depth", str(depth), "--out", tmp, "--name", "scan"]
        if req.color:
            args.append("--color")
        tail: list[str] = []
        try:
            proc = subprocess.Popen([*self.cmd, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env={**os.environ, "PYTHONUNBUFFERED": "1"})

            def read_err():
                assert proc.stderr is not None
                for raw in iter(proc.stderr.readline, b""):
                    line = raw.decode(errors="replace").strip()
                    m = re.search(r"Progress:\s*([\d.]+)%", line)
                    if m and req.progress:
                        req.progress(min(0.99, float(m.group(1)) / 100))
                    elif line:
                        tail.append(line)
                        del tail[:-20]

            t = threading.Thread(target=read_err, daemon=True)
            t.start()
            while proc.poll() is None:
                if req.cancel.wait(0.2):
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(60)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise ScanCancelled()
            out = proc.stdout.read().decode(errors="replace") if proc.stdout else ""
            t.join(2)
            if proc.returncode == 130:
                raise ScanCancelled()
            if proc.returncode != 0:
                raise ScannerError("scan failed: " + (_last_error("\n".join(tail)) or f"exit {proc.returncode}"))
            try:
                path = json.loads(out.strip().splitlines()[-1])["file"]
            except (ValueError, IndexError, KeyError) as e:
                raise ScannerError("the scanner helper did not say where the scan is") from e
            with tifffile.TiffFile(path) as tf:
                page = tf.pages[0]
                img = page.asarray()
                bps = page.bitspersample
                bits = int(bps[0] if isinstance(bps, tuple) else bps)
                icc_tag = page.tags.get(34675)
                icc = bytes(icc_tag.value) if icc_tag is not None else None
                dpi_tag = page.tags.get("XResolution")
                dpi = req.dpi
                if dpi_tag is not None:
                    v = dpi_tag.value
                    try:
                        dpi = int(round(v[0] / v[1])) if isinstance(v, tuple) else int(round(float(v)))
                    except (TypeError, ZeroDivisionError):
                        dpi = req.dpi
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if img.ndim == 3 and img.shape[0] in (3, 4) and img.shape[-1] not in (3, 4):
            img = np.moveaxis(img, 0, -1)
        if img.ndim == 3 and img.shape[-1] == 4:
            img = img[..., :3]
        img = to_uint16(img)
        channels = 1 if img.ndim == 2 else img.shape[-1]
        luts = icc_luts(icc, channels)
        img = linearize(img, luts)
        if req.color and img.ndim == 2:
            img = np.repeat(img[..., None], 3, axis=-1)
        if req.progress:
            req.progress(1.0)
        notes = {
            "bits": bits,
            "mode": ("Color" if req.color else "Gray") + f" {bits}-bit",
            "driver": "macOS Image Capture",
            "linearized": bool(luts),
            # The driver picks the exposure itself: scans of different areas may
            # differ in gain, so the job manager matches them to the preview.
            "auto_exposure": source == FILM_SOURCE,
        }
        if not dpi or dpi < req.dpi / 10 or dpi > req.dpi * 10:
            dpi = req.dpi
        return ScanResult(image=img, dpi=int(dpi), area=a, notes=notes)


def _name(device: str) -> str:
    return device[len(PREFIX):] if device.startswith(PREFIX) else device


def _last_error(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip() and not ln.startswith("Progress:")]
    errs = [ln[len("error: "):] for ln in lines if ln.startswith("error: ")]
    return (errs or lines or [""])[-1]


def caps_from(device: str, data: dict) -> Capabilities:
    """Turn the helper's description of the functional units into NegaScan's Capabilities."""
    units = data.get("units", [])
    sources: list[SourceInfo] = []
    film = None
    film_unit = None
    for u in units:
        area = Rect(x=0, y=0, w=max(0.1, float(u.get("width_mm") or 0.1)), h=max(0.1, float(u.get("height_mm") or 0.1)))
        if u.get("name") == "flatbed":
            sources.append(SourceInfo(name=FLATBED_SOURCE, area_mm=area, is_film=False))
        elif u.get("name") in ("transparency", "negative_transparency") and film is None:
            film = FILM_SOURCE
            film_unit = u
            sources.append(SourceInfo(name=FILM_SOURCE, area_mm=area, is_film=True))
    ref = film_unit or (units[0] if units else {})
    res = sorted({int(r) for r in ref.get("resolutions", []) if r})
    top = int(ref.get("max_resolution") or (max(res) if res else 4800))
    if top and top not in res and top in (4800, 9600):
        res.append(top)
    depths = [int(b) for b in ref.get("bit_depths", []) if int(b) in (8, 16)] or [8, 16]
    return Capabilities(
        device=device,
        sources=sources or [SourceInfo(name=FLATBED_SOURCE, area_mm=Rect(x=0, y=0, w=216, h=297), is_film=False)],
        film_source=film,
        modes=["Color", "Gray"],
        color_mode="Color",
        gray_mode="Gray",
        color_mode_8="Color",
        gray_mode_8="Gray",
        depth_option=depths,
        resolutions=sorted(set(res)) or [300, 600, 1200, 2400, 4800, 9600],
        max_optical_dpi=max(res) if res else 9600,
        raw_options={"units": units, "driver": "macOS Image Capture"},
    )


def doctor() -> str:
    """Human readable report of the Image Capture route, for troubleshooting."""
    lines = [f"Image Capture route available: {available()}",
             f"Canon driver installed: {os.path.exists(CANON_DRIVER)}"]
    if not available():
        return "\n".join(lines)
    be = ImageCaptureBackend()
    try:
        devs = be.list_devices()
    except ScannerError as e:
        lines.append(f"device listing failed: {e}")
        return "\n".join(lines)
    if not devs:
        lines.append("No scanner found through Image Capture.")
    for d in devs:
        lines.append(f"\nDevice: {d.id}")
        try:
            caps = be.capabilities(d.id)
            for s in caps.sources:
                lines.append(f"  {s.name}: {s.area_mm.w:.1f} x {s.area_mm.h:.1f} mm{' (film)' if s.is_film else ''}")
            lines.append(f"  resolutions: {caps.resolutions}")
            lines.append(f"  bit depths: {caps.depth_option}")
            for u in caps.raw_options.get("units", []):
                for f in u.get("features", []):
                    lines.append(f"  [{u['name']}] option {f.get('internal')!r} ({f.get('name')}): "
                                 f"{f.get('labels') or f.get('value', f.get('current'))}")
        except ScannerError as e:
            lines.append(f"  capability query failed: {e}")
    return "\n".join(lines)
