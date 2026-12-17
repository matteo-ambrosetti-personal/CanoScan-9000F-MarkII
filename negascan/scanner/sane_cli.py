"""SANE backend driven through the `scanimage` command line tool.

Using the CLI instead of compiled Python bindings keeps installation simple
on macOS (``brew install sane-backends``) and Linux. Device options are
discovered at runtime from ``scanimage -A`` so differences between SANE
versions (mode names, source names, resolution lists) are handled without
hard coding them.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..models import Capabilities, Device, Rect, SourceInfo
from .base import ScanCancelled, ScanRequest, ScanResult, ScannerError, ScannerIOError, fix_byte_order, to_uint16

STANDARD_DPI = [75, 100, 150, 200, 300, 400, 600, 800, 1200, 1600, 2400, 3200, 4800, 9600]
_OPT_RE = re.compile(r"^\s+(-{1,2}[A-Za-z][\w-]*)(\[=\((.*?)\)\])?\s*(.*?)\s*\[([^\[\]]*)\]\s*$")
_NUM_UNIT_RE = re.compile(r"^(-?[\d.]+)\s*(dpi|mm|%|pel|us|bit)?$")


@dataclass
class SaneOption:
    name: str
    values: Optional[list[str]] = None
    range: Optional[tuple[float, float, Optional[float]]] = None
    unit: str = ""
    default: str = ""
    inactive: bool = False
    raw: str = ""

    def as_dict(self) -> dict:
        return {
            "values": self.values,
            "range": list(self.range) if self.range else None,
            "unit": self.unit,
            "default": self.default,
            "inactive": self.inactive,
        }


def _split_unit(token: str) -> tuple[str, str]:
    m = _NUM_UNIT_RE.match(token.strip())
    if m:
        return m.group(1), m.group(2) or ""
    return token, ""


def parse_options(text: str) -> dict[str, SaneOption]:
    """Parse the output of ``scanimage -A`` into options keyed by flag (e.g. ``--mode``, ``-l``)."""
    opts: dict[str, SaneOption] = {}
    for line in text.splitlines():
        m = _OPT_RE.match(line)
        if not m:
            continue
        name, _, bool_vals, spec, default = m.groups()
        opt = SaneOption(name=name, default=default.strip(), raw=line.strip())
        opt.inactive = opt.default == "inactive"
        if bool_vals is not None:
            opt.values = [v for v in bool_vals.split("|") if v and v != "auto"]
            opts[name] = opt
            continue
        spec = re.sub(r"\(in steps of [^)]*\)", "", spec).strip()
        m_steps = re.search(r"\(in steps of ([\d.]+)\)", m.group(4))
        parts = [p for p in spec.split("|") if p and p != "auto"]
        if len(parts) == 1 and ".." in parts[0]:
            lo, hi = parts[0].split("..", 1)
            lo_v, _ = _split_unit(lo)
            hi_v, unit = _split_unit(hi)
            try:
                opt.range = (float(lo_v), float(hi_v), float(m_steps.group(1)) if m_steps else None)
                opt.unit = unit
            except ValueError:
                opt.values = parts
        else:
            if parts:
                last_v, unit = _split_unit(parts[-1])
                if unit:
                    parts[-1] = last_v
                    opt.unit = unit
            opt.values = parts
        if opt.unit and not opt.inactive:
            opt.default = _split_unit(opt.default)[0]
        opts[name] = opt
    return opts


_FILM_RE = re.compile(r"transparen|tpu|film|slide", re.I)
_BAD_MODE_RE = re.compile(r"negative|infra|lineart|halftone|binary", re.I)


def pick_modes(modes: list[str]) -> dict[str, Optional[str]]:
    good = [m for m in modes if not _BAD_MODE_RE.search(m)]

    def find(pred):
        return next((m for m in good if pred(m.lower())), None)

    return {
        "color16": find(lambda m: ("48" in m or "16" in m) and ("col" in m or "rgb" in m)),
        "gray16": find(lambda m: "16" in m and ("gray" in m or "grey" in m)),
        "color8": find(lambda m: m in ("color", "colour", "rgb") or ("col" in m and "48" not in m and "16" not in m)),
        "gray8": find(lambda m: m in ("gray", "grey") or (("gray" in m or "grey" in m) and "16" not in m)),
    }


def resolutions_from(opt: Optional[SaneOption]) -> list[int]:
    if opt is None:
        return [75, 150, 300, 600, 1200, 2400, 4800]
    if opt.values:
        out = []
        for v in opt.values:
            try:
                out.append(int(float(v)))
            except ValueError:
                pass
        return sorted(set(out))
    if opt.range:
        lo, hi, _ = opt.range
        return [d for d in STANDARD_DPI if lo <= d <= hi] or [int(lo), int(hi)]
    return []


def area_from(opts: dict[str, SaneOption]) -> Rect:
    def hi(name: str, fallback: float) -> float:
        o = opts.get(name)
        return o.range[1] if o and o.range else fallback

    w = hi("-x", hi("-l", 216.0))
    h = hi("-y", hi("-t", 297.0))
    return Rect(x=0, y=0, w=w, h=h)


def bundled_sane_dir() -> Optional[str]:
    """SANE shipped inside the packaged app (see packaging/macos), if any."""
    import sys

    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    for root in (os.path.join(base, "sane"), os.path.join(base, "..", "Resources", "sane")):
        if os.path.exists(os.path.join(root, "bin", "scanimage")):
            return os.path.abspath(root)
    return None


def source_sane_dirs() -> list[str]:
    """SANE that NegaScan run from its source folder can use: the copy the app build
    takes (build/sane in the checkout), then the one inside an installed NegaScan.app."""
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    roots = [os.path.join(repo, "build", "sane")]
    for apps in ("/Applications", os.path.expanduser("~/Applications")):
        roots.append(os.path.join(apps, "NegaScan.app", "Contents", "Resources", "sane"))
    return [os.path.abspath(r) for r in roots if os.path.exists(os.path.join(r, "bin", "scanimage"))]


def find_scanimage() -> Optional[str]:
    env = os.environ.get("NEGASCAN_SCANIMAGE")
    if env:
        return env
    bundled = bundled_sane_dir()
    for root in ([bundled] if bundled else source_sane_dirs()[:1]):
        # Point SANE at the configuration that ships with it.
        conf = os.path.join(root, "etc", "sane.d")
        if os.path.isdir(conf):
            os.environ.setdefault("SANE_CONFIG_DIR", conf)
        return os.path.join(root, "bin", "scanimage")
    p = shutil.which("scanimage")
    if p:
        return p
    for cand in ("/opt/homebrew/bin/scanimage", "/usr/local/bin/scanimage", "/usr/bin/scanimage"):
        if os.path.exists(cand):
            return cand
    return None


@dataclass
class _DeviceInfo:
    caps: Capabilities
    geometry_unit: str = "mm"
    extra_args: list[str] = field(default_factory=list)


class SaneCliBackend:
    name = "sane"

    def __init__(self, scanimage: Optional[str] = None):
        self.exe = scanimage or find_scanimage()
        self._cache: dict[str, _DeviceInfo] = {}

    def _require(self) -> str:
        if not self.exe:
            raise ScannerError(
                "scanimage was not found. On macOS install SANE with 'brew install sane-backends' "
                "(Linux: 'sudo apt install sane-utils'), or set NEGASCAN_SCANIMAGE to its path."
            )
        return self.exe

    def _run(self, args: list[str], timeout: float = 60) -> str:
        exe = self._require()
        try:
            res = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise ScannerError(f"scanimage timed out: {' '.join(args)}") from e
        if res.returncode != 0:
            raise ScannerError((res.stderr or res.stdout).strip() or f"scanimage failed ({res.returncode})")
        return res.stdout

    def list_devices(self) -> list[Device]:
        out = self._run(["-f", "%d\t%v\t%m\t%t%n"], timeout=60)
        devices = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 4 and parts[0]:
                devices.append(Device(id=parts[0], vendor=parts[1], model=parts[2], type=parts[3], backend="sane"))
        return devices

    def option_text(self, device: str, source: Optional[str] = None) -> str:
        args = ["-d", device]
        if source:
            args += ["--source", source]
        return self._run([*args, "-A"], timeout=60)

    def capabilities(self, device: str) -> Capabilities:
        if device in self._cache:
            return self._cache[device].caps
        base_opts = parse_options(self.option_text(device))
        src_opt = base_opts.get("--source")
        source_names = src_opt.values if src_opt and src_opt.values else []
        film = next((s for s in source_names if _FILM_RE.search(s)), None)
        sources = []
        film_opts = base_opts
        for s in source_names:
            if s == film:
                film_opts = parse_options(self.option_text(device, s))
                sources.append(SourceInfo(name=s, area_mm=area_from(film_opts), is_film=True))
            else:
                sources.append(SourceInfo(name=s, area_mm=area_from(base_opts), is_film=False))
        if not sources:
            sources.append(SourceInfo(name="", area_mm=area_from(base_opts), is_film=False))
        mode_opt = film_opts.get("--mode")
        modes = mode_opt.values if mode_opt and mode_opt.values else []
        picked = pick_modes(modes)
        depth_opt = film_opts.get("--depth")
        depths = [int(float(v)) for v in (depth_opt.values or [])] if depth_opt and depth_opt.values else []
        res = resolutions_from(film_opts.get("--resolution"))
        caps = Capabilities(
            device=device,
            sources=sources,
            film_source=film,
            modes=modes,
            color_mode=picked["color16"] or picked["color8"],
            gray_mode=picked["gray16"] or picked["gray8"],
            color_mode_8=picked["color8"],
            gray_mode_8=picked["gray8"],
            depth_option=depths,
            resolutions=res,
            max_optical_dpi=max(res) if res else 4800,
            raw_options={k: v.as_dict() for k, v in film_opts.items()},
        )
        unit = film_opts["-l"].unit if "-l" in film_opts else "mm"
        self._cache[device] = _DeviceInfo(caps=caps, geometry_unit=unit or "mm")
        return caps

    def _stop(self, proc: subprocess.Popen) -> None:
        """Stop a running scan the way Ctrl+C does, so the driver cancels it properly.

        scanimage cancels on the first SIGINT and lets the scanner bring its
        carriage back; killing it in the middle of a USB transfer leaves the
        9000F confused (the next scans fail with I/O errors). So wait for it.
        """
        try:
            proc.send_signal(signal.SIGINT)
            proc.wait(90)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
        finally:
            self._settle_until = time.time() + self.SETTLE_AFTER_STOP

    def build_command(self, req: ScanRequest, caps: Capabilities, unit: str = "mm") -> list[str]:
        exe = self._require()
        source = req.source or caps.film_source
        args = [exe, "-d", req.device]
        if source:
            args += ["--source", source]
        mode = None
        depth_arg: Optional[int] = None
        if req.color:
            if req.depth == 16 and caps.color_mode and caps.color_mode != caps.color_mode_8:
                mode = caps.color_mode
            else:
                mode = caps.color_mode_8 or caps.color_mode
        else:
            if req.depth == 16 and caps.gray_mode and caps.gray_mode != caps.gray_mode_8:
                mode = caps.gray_mode
            else:
                mode = caps.gray_mode_8 or caps.gray_mode
        if caps.depth_option:
            depth_arg = req.depth if req.depth in caps.depth_option else max(caps.depth_option)
        if mode:
            args += ["--mode", mode]
        if depth_arg:
            args += ["--depth", str(depth_arg)]
        args += ["--resolution", str(req.dpi)]
        src_area = next((s.area_mm for s in caps.sources if s.name == source), None)
        a = req.area
        if src_area:
            x0 = max(0.0, min(a.x, src_area.w))
            y0 = max(0.0, min(a.y, src_area.h))
            x1 = max(x0, min(a.x + a.w, src_area.w))
            y1 = max(y0, min(a.y + a.h, src_area.h))
        else:
            x0, y0, x1, y1 = a.x, a.y, a.x + a.w, a.y + a.h
        conv = (lambda v: v * req.dpi / 25.4) if unit == "pel" else (lambda v: v)
        args += [
            "-l", f"{conv(x0):.3f}",
            "-t", f"{conv(y0):.3f}",
            "-x", f"{conv(x1 - x0):.3f}",
            "-y", f"{conv(y1 - y0):.3f}",
            "--format=tiff",
            "-p",
        ]
        return args

    # After a stopped or failed scan the 9000F needs a moment (the carriage
    # goes back, the lamp settles) before it accepts the next one.
    SETTLE_AFTER_STOP = 8.0
    IO_RETRY_WAITS = (5.0, 15.0)

    def _wait(self, req: ScanRequest, seconds: float) -> None:
        if seconds > 0 and req.cancel.wait(seconds):
            raise ScanCancelled()

    def scan(self, req: ScanRequest) -> ScanResult:
        caps = self.capabilities(req.device)
        info = self._cache[req.device]
        self._wait(req, getattr(self, "_settle_until", 0.0) - time.time())
        for attempt in range(len(self.IO_RETRY_WAITS) + 1):
            try:
                return self._scan_once(req, caps, info)
            except ScannerIOError as e:
                self._settle_until = time.time() + self.SETTLE_AFTER_STOP
                if attempt >= len(self.IO_RETRY_WAITS) or req.cancel.is_set():
                    raise ScannerIOError(
                        "The scanner is not responding (device I/O error), even after waiting and trying again. "
                        "This usually follows a scan that was stopped: wait until the scanner is quiet, or switch "
                        f"it off and on again, then retry. (scanimage: {e})"
                    ) from e
                self._wait(req, self.IO_RETRY_WAITS[attempt])
        raise AssertionError("unreachable")

    def _scan_once(self, req: ScanRequest, caps: Capabilities, info: "_DeviceInfo") -> ScanResult:
        import tifffile

        cmd = self.build_command(req, caps, info.geometry_unit)
        fd, path = tempfile.mkstemp(suffix=".tif", prefix="negascan_")
        os.close(fd)
        stderr_tail: list[str] = []
        try:
            with open(path, "wb") as out:
                proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.PIPE)

                def read_progress():
                    buf = b""
                    assert proc.stderr is not None
                    while True:
                        ch = proc.stderr.read(1)
                        if not ch:
                            break
                        if ch in (b"\r", b"\n"):
                            line = buf.decode(errors="replace").strip()
                            buf = b""
                            if not line:
                                continue
                            m = re.search(r"Progress:\s*([\d.]+)%", line)
                            if m and req.progress:
                                req.progress(min(0.99, float(m.group(1)) / 100))
                            else:
                                stderr_tail.append(line)
                                del stderr_tail[:-20]
                        else:
                            buf += ch

                t = threading.Thread(target=read_progress, daemon=True)
                t.start()
                while proc.poll() is None:
                    if req.cancel.wait(0.2):
                        self._stop(proc)
                        raise ScanCancelled()
                t.join(2)
            if proc.returncode != 0:
                tail = " | ".join(stderr_tail[-5:])
                if IO_ERROR_RE.search(tail):
                    raise ScannerIOError(tail)
                if re.search(r"cancel", tail, re.I) and not req.cancel.is_set():
                    raise ScannerError(
                        "The scanner stopped the film scan. It does this when the film holder is not in place: "
                        "put the holder in (empty for calibration), take the white cover out of the lid, close the "
                        f"lid and try again. (scanimage: {tail})"
                    )
                raise ScannerError("scanimage failed: " + tail)
            with tifffile.TiffFile(path) as tf:
                img = tf.asarray()
                dpi_x, dpi_y = _tiff_dpi(tf.pages[0], req.dpi)
                bps = tf.pages[0].bitspersample
                bits = int(bps[0] if isinstance(bps, tuple) else bps)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if img.ndim == 3 and img.shape[0] in (3, 4) and img.shape[-1] not in (3, 4):
            img = np.moveaxis(img, 0, -1)
        if img.ndim == 3 and img.shape[-1] == 4:
            img = img[..., :3]
        if req.progress:
            req.progress(1.0)
        img, swapped = fix_byte_order(to_uint16(img))
        # Bits per channel the scanner really delivered (16 = 48-bit colour).
        notes: dict = {"bits": bits, "mode": cmd[cmd.index("--mode") + 1] if "--mode" in cmd else None}
        if swapped:
            notes["byte_swapped"] = True
        if abs(dpi_y - dpi_x) > 0.5:
            # Non-square pixels: resample rows so x and y share one resolution.
            img = _resample_rows(img, dpi_y, dpi_x)
            notes["dpi_xy"] = [dpi_x, dpi_y]
        # Report the area the scanner was actually asked for (clamped to its limits);
        # the job manager then fits it to the pixels really delivered.
        a = req.area
        src_area = next((s.area_mm for s in caps.sources if s.name == (req.source or caps.film_source)), None)
        if src_area:
            x0, y0 = max(0.0, min(a.x, src_area.w)), max(0.0, min(a.y, src_area.h))
            a = Rect(x=x0, y=y0, w=max(0.1, min(a.x + a.w, src_area.w) - x0), h=max(0.1, min(a.y + a.h, src_area.h) - y0))
        return ScanResult(image=img, dpi=int(round(dpi_x)), area=a, notes=notes)


IO_ERROR_RE = re.compile(r"Error during device I/O|Device busy|device is busy", re.I)


def _tiff_dpi(page, requested: int) -> tuple[float, float]:
    """Resolution from the TIFF tags written by scanimage, else the requested one."""

    def tag(name: str) -> float | None:
        t = page.tags.get(name)
        if t is None:
            return None
        v = t.value
        try:
            val = v[0] / v[1] if isinstance(v, tuple) else float(v)
        except (TypeError, ZeroDivisionError, IndexError):
            return None
        unit = page.tags.get("ResolutionUnit")
        if unit is not None and int(unit.value) == 3:  # centimetres
            val *= 2.54
        return val if requested / 10 <= val <= requested * 10 else None

    x = tag("XResolution") or float(requested)
    y = tag("YResolution") or x
    return x, y


def _resample_rows(img: np.ndarray, dpi_from: float, dpi_to: float) -> np.ndarray:
    h = img.shape[0]
    new_h = max(1, int(round(h * dpi_to / dpi_from)))
    pos = np.linspace(0, h - 1, new_h)
    i0 = np.floor(pos).astype(int)
    i1 = np.minimum(i0 + 1, h - 1)
    t = (pos - i0).reshape((-1,) + (1,) * (img.ndim - 1)).astype(np.float32)
    out = img[i0].astype(np.float32) * (1 - t) + img[i1].astype(np.float32) * t
    return (out + 0.5).astype(img.dtype)


def doctor() -> str:
    """Human readable report of the SANE setup, for troubleshooting."""
    lines = []
    exe = find_scanimage()
    lines.append(f"scanimage: {exe or 'NOT FOUND'}")
    if not exe:
        lines.append("Install SANE: macOS 'brew install sane-backends', Debian/Ubuntu 'sudo apt install sane-utils'.")
        return "\n".join(lines)
    try:
        lines.append(subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20).stdout.strip())
    except Exception as e:  # noqa: BLE001
        lines.append(f"version check failed: {e}")
    be = SaneCliBackend(exe)
    try:
        devices = be.list_devices()
    except ScannerError as e:
        lines.append(f"device listing failed: {e}")
        return "\n".join(lines)
    if not devices:
        lines.append(
            "No scanners found. Check the USB cable and power, quit Image Capture / Canon IJ Scan Utility, "
            "then run 'scanimage -L'."
        )
    for d in devices:
        lines.append(f"\nDevice: {d.id}  ({d.vendor} {d.model}, {d.type})")
        try:
            caps = be.capabilities(d.id)
            lines.append(f"  sources: {[s.name for s in caps.sources]}")
            lines.append(f"  film source: {caps.film_source}")
            for s in caps.sources:
                lines.append(f"    {s.name}: {s.area_mm.w:.1f} x {s.area_mm.h:.1f} mm")
            lines.append(f"  modes: {caps.modes}")
            lines.append(f"  colour mode used: {caps.color_mode}, gray mode used: {caps.gray_mode}")
            lines.append(f"  resolutions: {caps.resolutions}")
            if caps.film_source:
                lines.append("\n  scanimage -A with film source:")
                lines.append(be.option_text(d.id, caps.film_source))
        except ScannerError as e:
            lines.append(f"  option query failed: {e}")
    return "\n".join(lines)
