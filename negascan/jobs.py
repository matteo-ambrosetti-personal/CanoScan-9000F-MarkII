"""Workspace state (preview images) and the background scan queue."""
from __future__ import annotations

import atexit
import io
import shutil
import tempfile
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from . import __version__, calibration, export
from .models import CalibrateRequest, FramePreviewRequest, HolderSetupRequest, PreviewRequest, Rect, ScanJobRequest
from .processing.analysis import crop_mm, resolve
from .processing.pipeline import downsample, render
from .processing.resample import resample
from .processing.definition import channel_offsets, register_in_place, shift_sharp
from .processing.stack import PassAverager
from .scanner import ScanCancelled, ScannerIOError, ScanRequest, ScanResult


@dataclass
class Capture:
    image: np.ndarray  # uint16 raw scanner data
    area: Rect
    dpi: int
    device: str = ""
    source: Optional[str] = None
    stamp: float = field(default_factory=time.time)
    bits: Optional[int] = None  # bits per channel the scanner delivered (16 = 48-bit colour)


def fit_area(res: ScanResult) -> ScanResult:
    """Make the scan's area match the pixels the scanner really delivered.

    Some devices return fewer lines or columns than requested (the 9000F's film
    unit, for one, stops short of the full platen height). Mapping that image
    onto the requested area would stretch it, and frames marked on the preview
    would then be scanned from the wrong place.
    """
    h, w = res.image.shape[:2]
    s = res.dpi / 25.4
    real_w, real_h = w / s, h / s
    a = res.area
    if abs(real_w - a.w) * s > 2 or abs(real_h - a.h) * s > 2:
        res.notes = {
            **res.notes,
            "requested_mm": [round(a.w, 2), round(a.h, 2)],
            "delivered_mm": [round(real_w, 2), round(real_h, 2)],
        }
        res.area = Rect(x=a.x, y=a.y, w=real_w, h=real_h)
    return res


def saved_windows(holder_id: str, film_area: Optional[Rect] = None) -> list[Rect]:
    """The holder's saved film windows, without openings that an older version
    took for windows (such as the bare glass beside the 35mm holder)."""
    from . import store
    from .processing.analysis import holder_windows

    wins = [Rect(**w) for w in store.holder_profiles().get(holder_id or "", {}).get("windows") or []]
    return holder_windows(wins, holder_id or "", film_area)


def holder_lamp(holder_id: str, windows: list[Rect], ov: "Capture") -> Optional[float]:
    """Bare lamp level for finding frames: from the preview's windows, or as measured at holder setup."""
    from . import planner, store

    seen = planner.lamp_level(windows, ov.image, ov.area, ov.dpi)
    saved = store.holder_profiles().get(holder_id or "", {}).get("lamp")
    vals = [float(v) for v in (seen, saved) if v]
    return max(vals) if vals else None


def film_area(caps, source: Optional[str]) -> Optional[Rect]:
    return next((s.area_mm for s in caps.sources if s.name == source), None)


def auto_windows(holder_id: str, image: np.ndarray, area: Rect, dpi: float, unit: Optional[Rect]) -> Optional[list[Rect]]:
    """Find the holder's film windows in a preview of the whole film unit and keep them.

    No setting up: the first preview finds the slits (film is far brighter
    than the holder's plastic, even with film in it) and later full previews
    refine them. Windows the user set up by hand are left alone. Returns the
    windows saved, or None.
    """
    from . import store
    from .processing.analysis import detect_windows, holder_windows, match_slits

    if not holder_id or unit is None or area.w < unit.w - 5 or area.h < 0.8 * unit.h:
        return None  # not a preview of the whole film unit
    prof = store.holder_profiles().get(holder_id) or {}
    if prof.get("windows") and not prof.get("auto"):
        return None
    found = holder_windows(detect_windows(image, area, dpi), holder_id, area)
    if not found or (holder_id == "35mm" and len(found) != 2):
        return None
    old = [Rect(**w) for w in prof.get("windows") or []]
    if len(old) == len(found):
        # Keep the longest seen: very dense film can hide part of a slit in one preview but not the next.
        merged = []
        for o, f in zip(old, found):
            i = o.intersect(f)
            if i is not None and i.w * i.h >= 0.5 * min(o.w * o.h, f.w * f.h):
                x0, y0 = min(o.x, f.x), min(o.y, f.y)
                merged.append(Rect(x=x0, y=y0, w=max(o.x + o.w, f.x + f.w) - x0, h=max(o.y + o.h, f.y + f.h) - y0))
            else:
                merged.append(f)
        found = match_slits(merged) if holder_id == "35mm" else merged
    found = [Rect(x=round(w.x, 1), y=round(w.y, 1), w=round(w.w, 1), h=round(w.h, 1)) for w in found]
    if [w.model_dump() for w in found] != prof.get("windows"):
        store.save_holder_profile(holder_id, {"windows": [w.model_dump() for w in found], "auto": True})
    return found


class Workspace:
    """Holds the overview preview and per-frame high resolution previews."""

    def __init__(self):
        self.lock = threading.RLock()
        self.overview: Optional[Capture] = None
        self.frames: dict[str, Capture] = {}
        self.last_scan: Optional[tuple] = None  # (raw sample, rect, dpi, full shape) of the last exported frame

    FRAME_CACHE_BYTES = 2 * 2**30  # rescans kept for the Adjust page (a 9600 dpi frame is 740 MB)

    def add_frame(self, frame_id: str, cap: Capture):
        with self.lock:
            self.frames.pop(frame_id, None)
            self.frames[frame_id] = cap
            while len(self.frames) > 1 and sum(c.image.nbytes for c in self.frames.values()) > self.FRAME_CACHE_BYTES:
                oldest = min(self.frames, key=lambda k: self.frames[k].stamp)
                del self.frames[oldest]

    def bits_for(self, frame_id: Optional[str] = None) -> Optional[int]:
        with self.lock:
            cap = self.frames.get(frame_id) if frame_id else self.overview
            return cap.bits if cap else None

    def keep_last_scan(self, raw: np.ndarray, rect: Rect, dpi: int):
        """A small sample of the last exported raw scan, for diagnostics."""
        from .processing.analysis import stride_sample

        self.last_scan = (stride_sample(raw, 1500), rect, dpi, list(raw.shape))

    def set_overview(self, cap: Capture):
        with self.lock:
            self.overview = cap
            self.frames.clear()

    def source_for(self, rect: Rect, frame_id: Optional[str] = None) -> Optional[tuple[np.ndarray, int, str]]:
        """Best available raw pixels for ``rect``: a frame preview that covers it, else the overview crop."""
        got = self.source_region(rect, frame_id)
        return None if got is None else got[:3]

    def source_region(self, rect: Rect, frame_id: Optional[str] = None, must_contain: Optional[Rect] = None):
        """(pixels, dpi, kind, covered rect) for ``rect``, clipped to what was scanned.

        A frame preview is used when it covers ``must_contain`` (default: all
        of ``rect``); a rescan with a margin then serves the frame itself and
        as much of the margin as it holds.
        """
        must = must_contain or rect
        with self.lock:
            fc = self.frames.get(frame_id) if frame_id else None
            if fc is not None and fc.area.contains(must):
                a = fc.area
                if abs(a.x - rect.x) < 0.05 and abs(a.y - rect.y) < 0.05 and abs(a.w - rect.w) < 0.05 and abs(a.h - rect.h) < 0.05:
                    return fc.image, fc.dpi, "frame", a
                cov = rect.intersect(a)
                if cov is not None:
                    region = crop_mm(fc.image, a, fc.dpi, cov)
                    if region.shape[0] >= 2 and region.shape[1] >= 2:
                        return region, fc.dpi, "frame", cov
            if self.overview is None:
                return None
            ov = self.overview
            cov = rect.intersect(ov.area)
            if cov is None:
                return None
            region = crop_mm(ov.image, ov.area, ov.dpi, cov)
            if region.shape[0] < 2 or region.shape[1] < 2:
                return None
            return region, ov.dpi, "overview", cov


@dataclass
class Job:
    id: str
    kind: str
    status: str = "queued"  # queued | running | done | error | cancelled
    progress: float = 0.0
    message: str = ""
    error: Optional[str] = None
    items: list[dict] = field(default_factory=list)
    result: dict = field(default_factory=dict)
    created: float = field(default_factory=time.time)
    version: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)
    thumbs: dict[str, bytes] = field(default_factory=dict)
    pass_crops: dict[str, bytes] = field(default_factory=dict)  # "frame_id/n": 100% crop after n passes
    # Passes kept on disk, so any part of the frame can be shown after any number of passes:
    # frame item id -> {dir, shifts, dpi, area, rect, out_dpi, params, levels, bytes}.
    pass_store: dict[str, dict] = field(default_factory=dict)
    spot_cache: "OrderedDict[tuple, bytes]" = field(default_factory=OrderedDict)
    pause: threading.Event = field(default_factory=threading.Event)  # hold before the next pass or frame
    stop_after: threading.Event = field(default_factory=threading.Event)  # finish the frame being scanned, then stop

    def public(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "progress": round(self.progress, 4),
            "message": self.message,
            "error": self.error,
            "items": self.items,
            "result": self.result,
            "version": self.version,
            "paused": self.pause.is_set(),
            "stopping": self.stop_after.is_set(),
        }


def _jpeg(img8: np.ndarray, quality: int = 85) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(img8).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


PASS_DIR_PREFIX = "negascan-passes-"
PASS_KEEP_MAX = 16 * 2**30  # at most this much disk for the passes of one export


def crop_jpeg(raw: np.ndarray, raw_dpi: float, out_dpi: float, params, levels) -> bytes:
    """A small raw crop rendered like the saved file (at the saved resolution, without the crop inset)."""
    if raw_dpi != out_dpi:
        raw = resample(raw, raw_dpi, out_dpi)
    pc = params.model_copy(update={"crop_inset": 0.0})
    out = render(raw, pc, levels, out_dtype=np.uint16, dpi=out_dpi)
    if max(out.shape[:2]) > 1200:
        out = downsample(out, 1200)
    return _jpeg((out >> 8).astype(np.uint8), 90)


def spot_raw(st: dict, n: int, fx: float, fy: float) -> np.ndarray:
    """The average of the first ``n`` kept passes over a 3 mm square of the frame.

    ``fx``/``fy``: the square's centre as a fraction of the frame (scanner
    orientation). Each pass is read from disk around the square only and
    lined up exactly as when it was added to the average.
    """
    s = st["dpi"] / 25.4
    rect, area = st["rect"], st["area"]
    shifts = st["shifts"][:n]
    margin = 4 + int(np.ceil(max(max(abs(a), abs(b)) for a, b in shifts)))
    first = np.load(st["dir"] / "1.npy", mmap_mode="r")
    h, w = first.shape[:2]
    size = max(8, min(int(round(3.0 * s)), h - 2 * margin, w - 2 * margin))
    half = size / 2
    # Centre inside the frame, then the square (and its margin) inside the scan.
    fx, fy = min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy))
    lo_x, hi_x = (rect.x - area.x) * s + half, (rect.x + rect.w - area.x) * s - half
    lo_y, hi_y = (rect.y - area.y) * s + half, (rect.y + rect.h - area.y) * s - half
    cx = min(max((rect.x + fx * rect.w - area.x) * s, lo_x), max(lo_x, hi_x))
    cy = min(max((rect.y + fy * rect.h - area.y) * s, lo_y), max(lo_y, hi_y))
    x0 = int(min(max(margin, round(cx - half)), w - margin - size))
    y0 = int(min(max(margin, round(cy - half)), h - margin - size))
    acc = None
    for k in range(1, n + 1):
        arr = first if k == 1 else np.load(st["dir"] / f"{k}.npy", mmap_mode="r")
        reg = np.asarray(arr[y0 - margin : y0 + size + margin, x0 - margin : x0 + size + margin], dtype=np.float32)
        dy, dx = shifts[k - 1]
        if dy or dx:
            reg = shift_sharp(reg, dy, dx)
        part = reg[margin : margin + size, margin : margin + size]
        acc = part if acc is None else acc + part
    return np.clip(acc / n + 0.5, 0, 65535).astype(np.uint16)


def matrix_sheet(job: "Job", out_dir: Path, roll: str) -> Optional[Path]:
    """A contact sheet of a matrix export: the same 3 mm of film in every cell.

    Quality rises from left to right and noise removal from bottom to top, so
    the top right cell is the best of both.
    """
    items = [it for it in job.items if it.get("matrix")]
    if not items:
        return None
    from PIL import Image, ImageDraw

    from . import quality

    def q_label(k):
        return quality.PRESETS.get(k, {}).get("label", k or "")

    def n_label(k):
        return quality.NOISE_LEVELS.get(k, {}).get("label", k)

    def rank(order, k):
        return order.index(k) if k in order else len(order)

    items.sort(key=lambda it: rank(quality.ORDER, it["matrix"][0].get("quality")))
    levels = sorted({c["level"] for it in items for c in it["matrix"]}, key=lambda k: rank(quality.NOISE_ORDER, k))
    rows = levels[::-1]  # strongest noise removal on top
    cell, pad, top, left = 300, 10, 30, 130
    sheet = Image.new("RGB", (left + len(items) * (cell + pad), top + len(rows) * (cell + 44 + pad)), (22, 23, 26))
    draw = ImageDraw.Draw(sheet)
    for j, it in enumerate(items):
        draw.text((left + j * (cell + pad) + 4, 8), f"Quality: {q_label(it['matrix'][0].get('quality')) or it.get('label', '')}",
                  fill=(230, 231, 233))
    for r, name in enumerate(rows):
        draw.text((8, top + r * (cell + 44 + pad) + cell // 2), f"Noise: {n_label(name)}", fill=(230, 231, 233))
    for j, it in enumerate(items):
        for c in it["matrix"]:
            y = top + rows.index(c["level"]) * (cell + 44 + pad)
            x = left + j * (cell + pad)
            data = job.pass_crops.get(f"{it['frame_id']}/{c['passes']}")
            if data:
                im = Image.open(io.BytesIO(data)).convert("RGB").resize((cell, cell), Image.LANCZOS)
                sheet.paste(im, (x, y))
            noise = f", noise {c['noise_left'] * 100:.1f}%" if c.get("noise_left") is not None else ""
            draw.text((x + 2, y + cell + 4), f"{c['passes']} pass{'es' if c['passes'] != 1 else ''}{noise}", fill=(200, 203, 208))
            draw.text((x + 2, y + cell + 20), f"{c['seconds'] // 60} min {c['seconds'] % 60} s, {c['mb']} MB", fill=(154, 160, 168))
    label = items[0].get("label", "").split(" ")[0] or "frame"
    path = export.unique_path(out_dir / f"{export.safe_name(roll)}_{export.safe_name(label)}_matrix.jpg")
    sheet.save(path, quality=90)
    return path


def check_disk_space(req: ScanJobRequest, out_dir: Path) -> None:
    """Refuse to start an export that cannot fit, rather than stop half way through a roll."""
    import shutil

    from . import quality

    need = 0
    for fr in req.frames:
        dpi = fr.dpi or req.dpi
        scan_dpi = max(dpi, fr.scan_dpi or req.scan_dpi or dpi)
        need += quality.output_bytes(fr.rect.w, fr.rect.h, dpi, fr.format or req.format, req.save_raw, scan_dpi)
    free = shutil.disk_usage(out_dir).free
    if need * 1.1 + 200 * 2**20 > free:
        raise RuntimeError(
            f"Not enough free space in {out_dir}: these files need up to {need / 2**30:.1f} GB "
            f"and {free / 2**30:.1f} GB is free. Choose another folder or export fewer frames."
        )


class JobManager:
    def __init__(self, backend, workspace: Workspace):
        self.backend = backend
        self.ws = workspace
        self.jobs: dict[str, Job] = {}
        self._queue: list[tuple[Job, Callable[[Job], None]]] = []
        self._cv = threading.Condition()
        self._scanner_lock = threading.Lock()
        self._pass_roots: list[Path] = []
        self._clean_stale_passes()
        atexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in self._pass_roots])
        self._thread = threading.Thread(target=self._worker, daemon=True, name="negascan-jobs")
        self._thread.start()

    # -- passes kept on disk (any area of the frame, after any number of passes) ----------
    @staticmethod
    def _clean_stale_passes(max_age_s: float = 6 * 3600):
        """Pass folders left behind by an app that did not close normally."""
        now = time.time()
        for d in Path(tempfile.gettempdir()).glob(PASS_DIR_PREFIX + "*"):
            try:
                if now - d.stat().st_mtime > max_age_s:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass

    def drop_kept_passes(self, keep: Optional[Path] = None):
        """Delete the passes kept for earlier exports (only the newest export keeps its own)."""
        for d in list(self._pass_roots):
            if d != keep:
                shutil.rmtree(d, ignore_errors=True)
                self._pass_roots.remove(d)
        for j in self.jobs.values():
            for fid, st in list(j.pass_store.items()):
                if keep is None or st["dir"].parent != keep:
                    j.pass_store.pop(fid, None)
                    for it in j.items:
                        if it["frame_id"] == fid:
                            it["spot"] = False

    def _keep_dir(self, job: Job, root: Path, frame_id: str, est_bytes: float) -> Optional[Path]:
        """A folder for this frame's passes if the disk allows; the oldest frames' passes make room."""
        used = sum(st["bytes"] for st in job.pass_store.values())
        try:
            free = shutil.disk_usage(root).free
        except OSError:
            return None
        budget = min(PASS_KEEP_MAX, 0.4 * (free + used))
        if est_bytes > budget:
            return None
        for fid in list(job.pass_store):
            if used + est_bytes <= budget:
                break
            st = job.pass_store.pop(fid)
            shutil.rmtree(st["dir"], ignore_errors=True)
            used -= st["bytes"]
            for it in job.items:
                if it["frame_id"] == fid:
                    it["spot"] = False
        d = root / uuid.uuid4().hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        return d

    def spot_crop(self, job: Job, frame_id: str, n: int, fx: float, fy: float) -> Optional[bytes]:
        """A 3 mm square anywhere in the frame after ``n`` passes, rendered like the pass pictures."""
        st = job.pass_store.get(frame_id)
        if not st or not 1 <= n <= len(st["shifts"]) or "levels" not in st:
            return None
        key = (frame_id, n, round(fx, 3), round(fy, 3))
        if key in job.spot_cache:
            job.spot_cache.move_to_end(key)
            return job.spot_cache[key]
        try:
            raw = spot_raw(st, n, fx, fy)
        except (OSError, ValueError):
            return None  # the passes were deleted meanwhile
        data = crop_jpeg(raw, st["dpi"], st["out_dpi"], st["params"], st["levels"])
        job.spot_cache[key] = data
        while len(job.spot_cache) > 96:
            job.spot_cache.popitem(last=False)
        return data

    # -- pause / stop --------------------------------------------------------
    def set_paused(self, job_id: str, paused: bool) -> Optional[Job]:
        job = self.jobs.get(job_id)
        if job:
            (job.pause.set if paused else job.pause.clear)()
            self._update(job, message=("Pausing after this pass..." if paused else "Resuming..."))
        return job

    def stop_after_frame(self, job_id: str) -> Optional[Job]:
        job = self.jobs.get(job_id)
        if job:
            job.stop_after.set()
            job.pause.clear()
            self._update(job, message="Stopping after this frame...")
        return job

    def _hold(self, job: Job, where: str):
        """Wait here while the job is paused (between passes or frames; a pass under way always finishes)."""
        if not job.pause.is_set():
            return
        before = job.message
        self._update(job, message=f"Paused {where}. Press Resume to go on.")
        while job.pause.is_set() and not job.cancel.is_set():
            time.sleep(0.2)
        if job.cancel.is_set():
            raise ScanCancelled()
        self._update(job, message=before)

    # -- queue ---------------------------------------------------------
    def _submit(self, kind: str, fn: Callable[[Job], None], items: Optional[list[dict]] = None) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, items=items or [])
        with self._cv:
            self.jobs[job.id] = job
            self._queue.append((job, fn))
            self._cv.notify()
        return job

    def _worker(self):
        while True:
            with self._cv:
                while not self._queue:
                    self._cv.wait()
                job, fn = self._queue.pop(0)
            if job.cancel.is_set():
                self._update(job, status="cancelled")
                continue
            self._update(job, status="running")
            try:
                fn(job)
                if job.cancel.is_set():
                    self._update(job, status="cancelled")
                else:
                    self._update(job, status="done", progress=1.0)
            except ScanCancelled:
                self._update(job, status="cancelled", message="Cancelled")
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self._update(job, status="error", error=str(e) or e.__class__.__name__)

    def _update(self, job: Job, **kw: Any):
        for k, v in kw.items():
            setattr(job, k, v)
        job.version += 1

    def cancel(self, job_id: str) -> Optional[Job]:
        job = self.jobs.get(job_id)
        if job:
            job.cancel.set()
            self._update(job, message="Cancelling...")
        return job

    def _scan(self, job: Job, device: str, area: Rect, dpi: int, color: bool, depth: int, source: Optional[str], prog,
              purpose: str = "scan", calibrate: bool = True, match_overview: bool = True):
        with self._scanner_lock:
            t0 = time.time()  # after waiting for the scanner
            res = self.backend.scan(
                ScanRequest(
                    device=device,
                    area=area,
                    dpi=dpi,
                    color=color,
                    depth=depth,
                    source=source,
                    progress=prog,
                    cancel=job.cancel,
                    purpose=purpose,
                )
            )
        elapsed = time.time() - t0
        res = fit_area(res)
        if not res.notes.get("simulated") and purpose in ("scan", "preview") and not job.cancel.is_set():
            try:
                from . import store

                store.record_scan_rate(res.dpi, max(0.0, elapsed - 8) / max(1.0, res.area.w * res.area.h))
            except Exception:  # noqa: BLE001 - only an estimate
                pass
        if calibrate and purpose != "calibration":
            cal = calibration.load(device, res.dpi)
            if cal is not None:
                res.image = calibration.apply(res.image, res.area, res.dpi, cal, inplace=True)
                res.notes = {**res.notes, "calibration_dpi": cal[2]}
        if match_overview and purpose == "scan" and res.notes.get("auto_exposure"):
            self._match_overview(res, device, source)
        return res

    def _match_overview(self, res: ScanResult, device: str, source: Optional[str]) -> None:
        """Bring a scan from a driver that sets its own exposure to the gain of the overview.

        Film base and levels come from the overview; a frame the driver exposed
        differently would otherwise come out too light or too dark.
        """
        from .processing.exposure import apply_tone, tone_to_reference

        ov = self.ws.overview
        if ov is None or ov.image is None or ov.device != device or ov.source != source:
            return
        try:
            t = tone_to_reference(res.image, res.area, res.dpi, ov.image, ov.area, ov.dpi)
        except Exception:  # noqa: BLE001 - leave the scan as it is
            traceback.print_exc()
            return
        if t is not None:
            res.image = apply_tone(res.image, t)
            res.notes = {**res.notes, "exposure_matched": {"slope": [round(float(v), 4) for v in t[:, 0]],
                                                           "offset": [round(float(v), 4) for v in t[:, 1]]}}

    def _acquire(self, job: Job, device: str, area: Rect, dpi: int, passes: int, color: bool, depth: int,
                 source: Optional[str], prog, calibrate: bool = True, noise_target: Optional[float] = None,
                 max_passes: Optional[int] = None, save_at: Optional[list[int]] = None,
                 save_levels: Optional[list[dict]] = None,
                 on_average: Optional[Callable[[ScanResult, Any], None]] = None,
                 on_pass: Optional[Callable[[dict, PassAverager, ScanResult], None]] = None,
                 status: Optional[Callable[[str], None]] = None, keep_dir: Optional[Path] = None):
        """Scan several passes and average them, aligned (less random noise).

        Between passes nothing is done to the picture: each new pass is lined
        up with the first, its noise is measured against the others, and it is
        added to the running average.

        - ``passes``: a fixed number of passes.
        - ``noise_target``: noise removal. The noise left in the average is
          measured after each pass and scanning stops once it is below the
          goal: at least 2 passes (or ``passes``), at most ``max_passes``.
        - ``save_at``: noise comparison. Scan max(save_at) passes and hand the
          average after each of these counts to ``on_average(result, count)``.
        - ``save_levels``: matrix export. ``[{name, target, max_passes}]``; each
          level's average is handed to ``on_average(result, name)`` at the pass
          where that level would have stopped ("off": after ``passes``).
        - ``on_pass(entry, averager, first_result)``: after every pass, with the
          noise measured so far (for live charts and per-pass pictures).
        - ``keep_dir``: also write each pass there (``1.npy``, ``2.npy``...), so
          any part of the frame can be shown after any number of passes.
        """
        from . import quality
        from .processing.stack import NoiseMeter

        cap = quality.MAX_PASSES
        save_at = sorted({max(1, min(cap, int(n))) for n in (save_at or [])})
        levels = []
        for lv in save_levels or []:
            t = lv.get("target") or None
            most = max(1, int(passes or 1)) if not t else max(2, min(cap, int(lv.get("max_passes") or 8)))
            levels.append({"name": str(lv.get("name") or "off"), "target": t, "max": most})
        adaptive = bool(noise_target) and not save_at and not levels
        if save_at:
            lo = hi = save_at[-1]
        elif levels:
            lo, hi = 1, max(lv["max"] for lv in levels)
        elif adaptive:
            lo, hi, _ = quality.expected_passes(noise_target, max_passes, passes)
        else:
            lo = hi = max(1, min(cap, int(passes or 1)))
        if hi == 1 and not save_at and not levels and not on_pass:
            return self._scan(job, device, area, dpi, color, depth, source, prog, calibrate=calibrate)
        avg = PassAverager()
        meter: Optional[NoiseMeter] = None
        res = None
        planned = lo if not levels else hi
        scans = rejected = 0
        log: list[dict] = []
        pending = list(levels)

        def say(text: str):
            if status:
                status(text)

        def hand_over(tag, left):
            noise = {"passes": avg.n, "noise_left": round(left, 5) if left is not None else None, "log": list(log)}
            on_average(ScanResult(image=avg.snapshot(), dpi=res.dpi, area=res.area,
                                  notes={**res.notes, "passes": avg.n, "pass_shifts_px": list(avg.shifts),
                                         "noise": noise}), tag)

        def keep(img):
            if keep_dir is not None:
                try:
                    np.save(keep_dir / f"{avg.n}.npy", img[: avg.acc.shape[0], : avg.acc.shape[1]])
                except OSError:
                    traceback.print_exc()  # disk full: only the centre pictures then

        while avg.n < hi:
            if job.cancel.is_set():
                raise ScanCancelled()
            if avg.n:
                self._hold(job, f"after pass {avg.n}")
            k = avg.n

            def pprog(x, k=k):
                prog(min(0.999, (k + x) / max(planned, k + 1)))

            say(f"pass {k + 1}" + (f" (up to {hi})" if adaptive else f" of {hi}"))
            r = self._scan(job, device, area, dpi, color, depth, source, pprog, calibrate=calibrate)
            scans += 1
            if meter is None:
                avg.add(r.image)
                keep(r.image)
                meter = NoiseMeter(r.image, r.dpi)
                entry: dict = {"pass": 1}
            else:
                shift = avg.shift_of(r.image)
                one = meter.add(r.image, shift)
                if one is not None and len(meter.per_pass) >= 3:
                    usual = float(np.median([p.max() for p in meter.per_pass[:-1]]))
                    if float(one.max()) > 2.0 * usual and rejected < 2:
                        # Much noisier than the others: the lamp flickered or the carriage slipped.
                        meter.per_pass.pop()
                        rejected += 1
                        log.append({"pass": k + 1, "rejected": True, "noise": round(float(one.max()), 5)})
                        r.image = None
                        continue
                avg.add(r.image, shift)
                keep(r.image)
                meter.add_pass(r.image, shift, avg.n)
                entry = {"pass": avg.n, "shift_px": [round(shift[0], 2), round(shift[1], 2)]}
                if one is not None:
                    entry["pass_noise"] = [round(float(v), 5) for v in one]
            r.image = None  # keep only the running sum
            res = res or r
            model = meter.after(avg.n)
            measured = meter.measured() if avg.n >= 2 else None
            if model is not None:
                entry["noise_left"] = round(model, 5)
            if measured is not None:
                entry["measured"] = round(measured, 5)
            # Decide on what the chart shows: the noise measured in the average (the model if none).
            left = measured if measured is not None else model
            log.append(entry)
            if left is not None:
                say(f"pass {avg.n}: noise {left * 100:.1f}%" + (f", goal {noise_target * 100:.1f}%" if adaptive else ""))
            if on_pass:
                on_pass(dict(entry), avg, res)
            if save_at and avg.n in save_at and on_average:
                hand_over(avg.n, left)
            if pending:
                for lv in list(pending):
                    done = avg.n >= lv["max"] or (lv["target"] and avg.n >= 2 and left is not None and left <= lv["target"])
                    if done:
                        pending.remove(lv)
                        if on_average:
                            hand_over(lv["name"], left)
                if not pending:
                    break
            if adaptive:
                if left is None:
                    if avg.n >= lo:
                        break  # nothing flat enough to measure: the fewest passes
                    continue
                if left <= noise_target and avg.n >= lo:
                    break
                planned = max(avg.n + 1, min(hi, meter.passes_for(noise_target) or hi))
        single = meter.single_pass() if meter else None
        if single is not None:
            try:
                from . import store

                store.record_pass_noise(float(single.max()))
            except Exception:  # noqa: BLE001 - only an estimate
                pass
        final = meter.measured() if meter and avg.n >= 2 else None
        if final is None and meter and single is not None:
            final = meter.after(avg.n)
        noise = {
            "passes": avg.n, "scans": scans, "rejected": rejected, "log": log,
            "pass_noise": [round(float(v), 5) for v in single] if single is not None else None,
            "noise_left": round(final, 5) if final is not None else None,
        }
        if adaptive:
            noise["target"] = noise_target
            noise["reached"] = noise["noise_left"] is not None and noise["noise_left"] <= noise_target
        res.image = avg.result() if not (save_at or levels) else None
        res.notes = {**res.notes, "passes": avg.n, "pass_shifts_px": avg.shifts, "noise": noise}
        return res

    # -- job types -----------------------------------------------------
    def preview(self, req: PreviewRequest) -> Job:
        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            area = req.area or next((s.area_mm for s in caps.sources if s.name == source), caps.sources[0].area_mm)
            self._update(job, message=f"Previewing at {req.dpi} dpi")
            res = self._scan(job, req.device, area, req.dpi, True, 16, source, lambda p: self._update(job, progress=p),
                             match_overview=False)
            before = self.ws.overview
            self.ws.set_overview(Capture(res.image, res.area, res.dpi, req.device, source, bits=res.notes.get("bits")))
            result = {"area": res.area.model_dump(), "dpi": res.dpi, "shape": list(res.image.shape), "notes": res.notes}
            try:
                found = auto_windows(req.holder_id, res.image, res.area, res.dpi, film_area(caps, source))
                if found:
                    result["windows"] = [w.model_dump() for w in found]
            except Exception:  # noqa: BLE001 - the preview itself is fine
                traceback.print_exc()
            if before is not None and req.holder_id:
                # New film in the holder? (The app then asks whether to carry on numbering after it.)
                from . import planner

                try:
                    wins = saved_windows(req.holder_id, film_area(caps, source))
                    seen = planner.film_changed((before.image, before.area, before.dpi), (res.image, res.area, res.dpi), wins)
                    result["film_changed"] = [c["changed"] for c in seen]
                    result["film_similarity"] = [c["similarity"] for c in seen]
                except Exception:  # noqa: BLE001 - only a hint
                    traceback.print_exc()
            self._update(job, result=result)

        return self._submit("preview", run)

    def frame_preview(self, req: FramePreviewRequest) -> Job:
        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            self._update(job, message=f"Frame preview at {req.dpi} dpi" + (f", {req.passes} passes" if req.passes > 1 else ""))
            res = self._acquire(
                job, req.device, req.rect, req.dpi, req.passes, req.color, 16, source, lambda p: self._update(job, progress=p)
            )
            self.ws.add_frame(req.frame_id, Capture(res.image, req.rect, res.dpi, req.device, source, bits=res.notes.get("bits")))
            self._update(job, result={"frame_id": req.frame_id, "dpi": res.dpi, "bits": res.notes.get("bits")})

        return self._submit("frame_preview", run)

    def calibrate(self, req: CalibrateRequest) -> Job:
        """Scan a strip of the lit film unit at each resolution and store the column gains."""
        def run(job: Job):
            if req.from_film:
                self._calibrate_from_film(job, req)
            else:
                self._calibrate(job, req, 0.0, 1.0)

        return self._submit("calibrate", run)

    def _calibrate_from_film(self, job: Job, req: CalibrateRequest) -> list[dict]:
        """Calibrate on the clear film between two frames, in each holder window.

        Clear film base is even and much dimmer than the bare lamp, so it is
        not clipped. A strip a few mm tall is scanned across each window at a
        gap found on the preview; the rows of the gap itself are used.
        """
        from . import planner
        from .holders import HOLDERS
        from .processing.pipeline import LUMA, as_float_rgb

        ov = self.ws.overview
        if ov is None:
            raise RuntimeError("Load a strip of film in the holder and press Preview first.")
        caps = self.backend.capabilities(req.device)
        source = req.source or caps.film_source
        windows = list(req.windows) or saved_windows(req.holder_id or "", film_area(caps, source))
        if not windows:
            raise RuntimeError("Set up the holder first, so NegaScan knows where its film windows are.")
        if req.film_type == "slide":
            raise RuntimeError("Slides have no clear film between frames: calibrate with negatives in the holder.")
        h = next((x for x in HOLDERS if x["id"] == req.holder_id), HOLDERS[0])
        bands = []
        lamp = holder_lamp(req.holder_id or "", windows, ov)
        for w in windows:
            pieces = planner.find_frames(w, ov.image, ov.area, ov.dpi, h["frame_w"], h["frame_h"], h["pitch"], True,
                                         lamp=lamp)
            gaps = []
            for pc in pieces:
                for a, b in zip(pc, pc[1:]):
                    if w.h >= w.w:
                        gaps.append((a.y + a.h + b.y) / 2)
                    else:
                        gaps.append((a.x + a.w + b.x) / 2)
            if not gaps:
                continue
            mid = w.cy if w.h >= w.w else w.cx
            g = min(gaps, key=lambda v: abs(v - mid))
            if w.h >= w.w:
                bands.append((w, Rect(x=w.x, y=g - 2.5, w=w.w, h=5.0)))
            else:
                bands.append((w, Rect(x=g - 2.5, y=w.y, w=5.0, h=w.h)))
        if not bands:
            raise RuntimeError("No gaps between frames found in the preview. Load a strip with at least two frames.")
        dpis = sorted(set(int(d) for d in req.dpis if d > 0))
        done = []
        steps = len(dpis) * len(bands)
        k = 0
        for dpi in dpis:
            parts, infos = [], []
            for w, band in bands:
                self._update(job, message=f"Calibrating at {dpi} dpi on the film ({k + 1}/{steps})", progress=k / steps)

                def prog(x, k=k):
                    self._update(job, progress=(k + x) / steps)

                res = self._scan(job, req.device, band, dpi, True, 16, source, prog, purpose="calibration_film",
                                 calibrate=False)
                k += 1
                img = res.image
                # Rows of the gap: the brightest, even rows in the middle of the window.
                f = as_float_rgb(img)
                vertical = w.h >= w.w
                c0, c1 = (int(img.shape[1] * 0.3), int(img.shape[1] * 0.7)) if vertical else (int(img.shape[0] * 0.3), int(img.shape[0] * 0.7))
                prof = (f[:, c0:c1] @ LUMA).mean(axis=1) if vertical else (f[c0:c1] @ LUMA).mean(axis=0)
                hi, lo = float(np.percentile(prof, 95)), float(np.percentile(prof, 10))
                runs = planner._runs(prof >= lo + 0.85 * (hi - lo), bridge=2)
                if not runs or hi - lo < 1e-3:
                    raise RuntimeError("Could not find the clear film between two frames in the calibration scan.")
                r0, r1 = max(runs, key=lambda r: r[1] - r[0])
                pad = (r1 - r0) // 6
                r0, r1 = r0 + pad, r1 - pad
                if r1 - r0 < max(8, dpi / 25.4 * 0.3):
                    raise RuntimeError("The gap between frames is too narrow to calibrate on at this resolution.")
                gap = img[r0:r1] if vertical else np.swapaxes(img[:, r0:r1], 0, 1)
                gains, info = calibration.build_gains(gap, trim_rows=False)
                if not info["channels"]:
                    raise RuntimeError("The film between frames is clipped too: is there film in the holder?")
                parts.append((res.area.x if vertical else res.area.y, gains))
                infos.append(info)
            x0, gains = calibration.stitch(parts, dpi)
            info = {"level": float(np.mean([i["level"] for i in infos])), "channels": infos[0]["channels"],
                    "clipped_channels": sorted({c for i in infos for c in i["clipped_channels"]}), "from_film": True}
            calibration.save(req.device, dpi, x0, gains, info)
            done.append({"dpi": dpi, **info})
        self._update(job, result={**job.result, "calibrated": done})
        return done

    @staticmethod
    def calibration_strip(req: CalibrateRequest, dpi: int) -> Rect:
        """Where to scan: across all the holder's windows, half way down the first one."""
        h = req.h or (8.0 if dpi <= 2400 else 4.0 if dpi <= 4800 else 2.0)
        if req.windows:
            x0 = min(w.x for w in req.windows)
            x1 = max(w.x + w.w for w in req.windows)
            first = min(req.windows, key=lambda w: w.y)
            y = first.y + first.h / 2 - h / 2
            return Rect(x=x0, y=y, w=x1 - x0, h=h)
        return Rect(x=req.x, y=req.y, w=req.w, h=h)

    def _calibrate(self, job: Job, req: CalibrateRequest, p0: float, p1: float) -> list[dict]:
        from .processing.analysis import holder_windows

        dpis = sorted(set(int(d) for d in req.dpis if d > 0))
        caps = self.backend.capabilities(req.device)
        source = req.source or caps.film_source
        if req.windows:
            # Never scan across bare glass that an older setup saved as a window:
            # it is clipped white, and it would also move the strip off the slits.
            kept = holder_windows(list(req.windows), req.holder_id or "", film_area(caps, source))
            req = req.model_copy(update={"windows": kept or list(req.windows)})
        done = []
        for i, dpi in enumerate(dpis):
            self._update(job, message=f"Calibrating at {dpi} dpi ({i + 1}/{len(dpis)})",
                         progress=p0 + (p1 - p0) * i / len(dpis))

            def prog(x, i=i):
                self._update(job, progress=p0 + (p1 - p0) * (i + x) / len(dpis))

            area = self.calibration_strip(req, dpi)
            res = self._scan(job, req.device, area, dpi, True, 16, source, prog, purpose="calibration")
            gains, info = calibration.build_gains(res.image)
            # Clipped first: bare lamp everywhere also leaves no evenly lit columns.
            if not info["channels"] and info["clipped_channels"]:
                raise RuntimeError(
                    "The lamp through the empty holder is brighter than the sensor can measure (clipped in "
                    f"{', '.join(info['clipped_channels'])}), so the columns can't be compared. "
                    "Calibrate on film instead: load a strip of film, press Preview, then Calibrate from the film."
                )
            if info["lit_fraction"] < 0.05 or info["bright_level"] < 0.05:
                raise RuntimeError(
                    "No light reaches the glass. Take the white cover (document mat) out of the lid, put the "
                    "empty film holder in, close the lid and try again."
                )
            if not info["channels"]:
                raise RuntimeError(
                    "The lamp through the empty holder is brighter than the sensor can measure (clipped in "
                    f"{', '.join(info['clipped_channels']) or 'every colour'}), so the columns can't be compared. "
                    "Calibrate on film instead: load a strip of film, press Preview, then Calibrate from the film."
                )
            if info["level"] < 0.2 or info["lit_fraction"] < 0.2:
                raise RuntimeError(
                    "Too little of the film unit is lit for calibration. Put the empty film holder in (no film "
                    "in its windows), take the white cover out of the lid, close the lid and try again."
                )
            calibration.save(req.device, res.dpi, res.area.x, gains, info)
            done.append({"dpi": res.dpi, **info})
        self._update(job, result={**job.result, "calibrated": done})
        return done

    def holder_setup(self, req: HolderSetupRequest) -> Job:
        """Empty holder in place: find its windows, save them, then calibrate across them."""
        from . import store
        from .processing.analysis import detect_windows, holder_windows

        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            area = film_area(caps, source) or caps.sources[0].area_mm
            windows = saved_windows(req.holder_id, area)
            share = 0.25 if req.calibrate_dpis else 1.0
            if req.find_windows:
                self._update(job, message="Looking for the holder's windows")
                res = self._scan(job, req.device, area, 75, True, 16, source,
                                 lambda p: self._update(job, progress=share * p), purpose="holder_setup", calibrate=False)
                # res.area is what the scanner really covered (the film unit stops short of the platen).
                found = holder_windows(detect_windows(res.image, res.area, res.dpi), req.holder_id, res.area)
                if not found:
                    raise RuntimeError(
                        "No holder windows found. Put the empty film holder in, take the white cover out of the "
                        "lid and close the lid."
                    )
                windows = found
                from . import planner

                profile = {"windows": [w.model_dump() for w in windows]}
                lamp = planner.lamp_level(windows, res.image, res.area, res.dpi)
                if lamp:
                    profile["lamp"] = lamp  # finding frames needs it when film fills every window
                store.save_holder_profile(req.holder_id, profile)
                self._update(job, result={**job.result, "windows": [w.model_dump() for w in windows]})
            if req.calibrate_dpis:
                if not windows:
                    raise RuntimeError("Set the holder's windows first (Find the film windows).")
                self._calibrate(job, CalibrateRequest(device=req.device, source=source, dpis=req.calibrate_dpis,
                                                      windows=windows), share, 1.0)
            self._update(job, message="Holder set up. Put your film in the holder and press Preview.")

        return self._submit("holder_setup", run)

    def scan(self, req: ScanJobRequest) -> Job:
        items = [{"frame_id": f.id, "label": f.label, "status": "queued", "files": [], "error": None} for f in req.frames]
        out_dir = Path(req.output_dir).expanduser()

        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            out_dir.mkdir(parents=True, exist_ok=True)
            check_disk_space(req, out_dir)
            n = len(req.frames)
            io_failures = 0
            pass_root: Optional[Path] = None
            self.drop_kept_passes()  # an earlier export's passes: only the newest export keeps them
            for i, fr in enumerate(req.frames):
                if job.cancel.is_set():
                    break
                if i and job.stop_after.is_set():
                    for it in job.items[i:]:
                        it["status"] = "skipped"
                        it["error"] = "not scanned: stopped after the previous frame"
                    break
                if i:
                    self._hold(job, "before the next frame")
                if io_failures >= 2:
                    # The scanner stopped answering: don't fail every remaining frame in a row.
                    for it in job.items[i:]:
                        it["status"] = "skipped"
                        it["error"] = "not scanned: the scanner stopped responding"
                    raise RuntimeError(
                        "The scanner stopped responding (device I/O errors), so the export was stopped. Switch the "
                        "scanner off and on, wait until it is quiet, then export the remaining frames again."
                    )
                item = job.items[i]
                item["status"] = "scanning"
                self._update(job, message=f"Scanning {fr.label} ({i + 1}/{n})", progress=i / n)
                p = fr.params
                color = not (p.film_type == "bw_negative")
                dpi = fr.dpi or req.dpi
                scan_dpi = max(dpi, fr.scan_dpi or req.scan_dpi or dpi)
                passes = fr.passes or req.passes or 1
                target = req.noise_target if fr.noise_target is None else fr.noise_target
                max_passes = fr.max_passes or req.max_passes
                noise_name = (fr.noise or req.noise or "off") if target else "off"
                save_passes = sorted({int(k) for k in fr.save_passes if k > 0})
                save_levels = list(fr.save_levels or [])
                multi = passes > 1 or bool(target) or bool(save_passes) or bool(save_levels)
                started = time.time()
                fmt = fr.format or req.format
                depth = fr.depth or req.depth
                if fmt == "tiff16":
                    depth = 16

                def prog(x, i=i):
                    self._update(job, progress=(i + 0.85 * x) / n)

                def status(text, i=i, label=fr.label):
                    self._update(job, message=f"Scanning {label} ({i + 1}/{n}): {text}")

                crop_levels: dict = {}

                keep_dir: Optional[Path] = None
                if multi:
                    # Keep the passes on disk (if there is room), so any part of the frame can be looked at.
                    if save_passes:
                        most = max(save_passes)
                    elif save_levels:
                        most = max(int(lv.get("max_passes") or 8) if lv.get("target") else passes for lv in save_levels)
                    else:
                        most = (max_passes or 8) if target else passes
                    px = (fr.rect.w / 25.4 * scan_dpi) * (fr.rect.h / 25.4 * scan_dpi)
                    est = px * (3 if color else 1) * 2 * max(1, most)
                    if pass_root is None:
                        pass_root = Path(tempfile.mkdtemp(prefix=PASS_DIR_PREFIX))
                        self._pass_roots.append(pass_root)
                    keep_dir = self._keep_dir(job, pass_root, fr.id, est)

                def on_pass(entry, avg, first, fr=fr, p=p, dpi=dpi, item=job.items[i], keep_dir=keep_dir):
                    """Live noise log, and a 100% crop of the average so far (the same 3 mm of film each time)."""
                    item.setdefault("noise_log", []).append(entry)
                    try:
                        s = first.dpi / 25.4
                        size = int(round(3.0 * s))  # as spot_raw, so the centre looks the same either way
                        x0 = int(round((fr.rect.cx - first.area.x) * s - size / 2))
                        y0 = int(round((fr.rect.cy - first.area.y) * s - size / 2))
                        raw = avg.crop(y0, y0 + size, x0, x0 + size)
                        if "res" not in crop_levels:
                            ref = self.ws.source_for(fr.rect, fr.id)
                            crop_levels["res"] = resolve(ref[0] if ref else raw, p, dpi=ref[1] if ref else first.dpi)
                        job.pass_crops[f"{fr.id}/{entry['pass']}"] = crop_jpeg(raw, first.dpi, dpi, p, crop_levels["res"])
                        item["crops"] = sorted({int(k.split("/")[-1]) for k in job.pass_crops if k.startswith(f"{fr.id}/")})
                        if keep_dir is not None and (keep_dir / f"{entry['pass']}.npy").exists():
                            st = job.pass_store.setdefault(fr.id, {
                                "dir": keep_dir, "shifts": avg.shifts, "dpi": first.dpi, "area": first.area,
                                "rect": fr.rect, "out_dpi": dpi, "params": p, "levels": crop_levels["res"], "bytes": 0})
                            st["bytes"] = sum(f.stat().st_size for f in keep_dir.glob("*.npy"))
                            item["spot"] = True
                    except Exception:  # noqa: BLE001 - a missing preview crop must not stop the scan
                        traceback.print_exc()
                    self._update(job)

                def finish(res, tag=None, fr=fr, p=p, i=i, dpi=dpi, scan_dpi=scan_dpi, fmt=fmt, depth=depth,
                           noise_name=noise_name, compare=bool(save_passes), matrix=bool(save_levels), started=started):
                    """Bring one scan to the saved resolution, invert it and write its files."""
                    n_passes = res.notes.get("passes", 1)
                    if matrix:
                        noise_name = str(tag)
                    if res.image.ndim == 3 and res.image.shape[2] == 3:
                        # The sensor's red and blue lines see the film a fraction of a pixel
                        # away from green: move them onto it, at scan resolution.
                        off = channel_offsets(res.image)
                        register_in_place(res.image, off)
                        res.notes = {**res.notes, "channel_offsets_px": off}
                    if res.dpi != dpi:
                        # Oversampled: average down in linear raw, before inversion.
                        res.notes = {**res.notes, "scanned_dpi": res.dpi}
                        res.image = resample(res.image, res.dpi, dpi)
                        res.area = Rect(x=res.area.x, y=res.area.y,
                                        w=res.image.shape[1] / (dpi / 25.4), h=res.image.shape[0] / (dpi / 25.4))
                        res.dpi = dpi
                    item["status"] = "processing"
                    self._update(job)
                    # Lock levels on the same pixels the preview used, so the result matches.
                    ref = self.ws.source_for(fr.rect, fr.id)
                    resolved = resolve(ref[0] if ref else res.image, p, dpi=ref[1] if ref else res.dpi)
                    levels_source = "preview" if ref else "final scan"
                    out16 = render(res.image, p, resolved, out_dtype=np.uint16, dpi=res.dpi)
                    mean = float(downsample(out16, 256).mean()) / 65535
                    if (mean < 0.02 or mean > 0.98) and ref is not None:
                        # The preview-based levels don't fit this scan (frame moved,
                        # preview too coarse...): measure on the scan itself.
                        retry = resolve(res.image, p.model_copy(update={"levels_low": None, "levels_high": None}), dpi=res.dpi)
                        out_retry = render(res.image, p, retry, out_dtype=np.uint16, dpi=res.dpi)
                        mean_retry = float(downsample(out_retry, 256).mean()) / 65535
                        if abs(mean_retry - 0.5) < abs(mean - 0.5):
                            resolved, out16, levels_source = retry, out_retry, "final-scan fallback"
                    self.ws.keep_last_scan(res.image, fr.rect, res.dpi)
                    if depth == 8:
                        out16 = (out16 >> 8).astype(np.uint16) * 257
                    template = fr.name or req.filename_template
                    if compare and "{passes}" not in template:
                        template += "_{passes}"  # one file per pass count, side by side
                    if matrix:
                        # One file per quality and noise level, side by side.
                        template += "".join(f"_{{{k}}}" for k in ("quality", "noise") if f"{{{k}}}" not in template)
                    name = export.format_name(
                        template,
                        roll=fr.roll or req.roll,
                        strip=fr.strip,
                        segment=fr.segment or fr.strip,
                        frame=fr.index,
                        frame_no=fr.frame_no or f"{fr.index:02d}",
                        quality=fr.quality or "",
                        n=fr.n or i + 1,
                        label=fr.label,
                        dpi=res.dpi,
                        format=export.FORMAT_LABEL.get(fmt, fmt),
                        depth=depth,
                        film=export.FILM_LABEL.get(p.film_type, p.film_type),
                        color="bw" if (p.output == "bw" or p.film_type == "bw_negative") else "color",
                        width=int(out16.shape[1]),
                        height=int(out16.shape[0]),
                        wmm=round(fr.rect.w, 1),
                        hmm=round(fr.rect.h, 1),
                        passes=f"{n_passes}pass" if n_passes == 1 else f"{n_passes}passes",
                        noise=noise_name,
                    )
                    base_path = out_dir / name
                    files = [export.write_image(out16, base_path, fmt, res.dpi, req.jpeg_quality)]
                    if req.save_raw:
                        files.append(export.write_raw(res.image, files[0], res.dpi))
                    if req.save_sidecar:
                        files.append(export.write_sidecar(
                        files[0],
                        {
                            "frame": fr.label,
                            "rect_mm": fr.rect.model_dump(),
                            "dpi": res.dpi,
                            "scan_dpi": scan_dpi,
                            "passes": n_passes,
                            "noise_removal": noise_name,
                            "format": fmt,
                            "depth": depth,
                            "device": req.device,
                            "source": source,
                            "params": p.model_dump(),
                            "resolved": resolved.as_dict(),
                            "levels_source": levels_source,
                            "scanner_notes": res.notes,
                            "app_version": __version__,
                        },
                        ))
                    small = downsample(out16, 240)
                    job.thumbs[fr.id] = _jpeg((small >> 8).astype(np.uint8))
                    item["files"] = item.get("files", []) + [str(f) for f in files]
                    item["size"] = [int(out16.shape[1]), int(out16.shape[0])]
                    item["dpi"] = res.dpi
                    item["scan_dpi"] = res.notes.get("scanned_dpi", res.dpi)
                    item["bits"] = res.notes.get("bits")
                    nz = res.notes.get("noise") or {}
                    item["passes"] = n_passes
                    if nz.get("noise_left") is not None:
                        item["noise_left"] = nz["noise_left"]
                    if nz.get("target"):
                        item["noise_target"] = nz["target"]
                        item["noise_reached"] = nz.get("reached")
                    if compare:
                        item.setdefault("compare", []).append(
                            {"passes": n_passes, "noise_left": nz.get("noise_left"), "file": str(files[0])})
                        item["status"] = "scanning"
                        self._update(job)
                    if matrix:
                        item.setdefault("matrix", []).append({
                            "quality": fr.quality or "", "level": noise_name, "passes": n_passes,
                            "noise_left": nz.get("noise_left"), "file": str(files[0]),
                            "seconds": round(time.time() - started), "mb": round(files[0].stat().st_size / 2**20, 1),
                        })
                        item["status"] = "scanning"
                        self._update(job)

                try:
                    item["files"] = []
                    if target and not (save_passes or save_levels):
                        item["noise_goal"] = target
                        item["max_passes"] = max_passes
                    res = self._acquire(job, req.device, fr.rect, scan_dpi, passes, color, 16, source, prog,
                                        calibrate=req.use_calibration, noise_target=target, max_passes=max_passes,
                                        save_at=save_passes, save_levels=save_levels, on_average=finish,
                                        on_pass=on_pass if multi else None, status=status, keep_dir=keep_dir)
                    if not (save_passes or save_levels):
                        finish(res)
                    nz = res.notes.get("noise") or {}
                    item["pass_noise"] = nz.get("pass_noise")
                    if (save_passes or save_levels) and nz.get("pass_noise"):
                        # Measured over all the passes: the best figure for each saved average.
                        one = max(nz["pass_noise"])
                        for e in item.get("compare", []) + item.get("matrix", []):
                            e["noise_left"] = round(one / e["passes"] ** 0.5, 5)
                    item["status"] = "done"
                    io_failures = 0
                except ScanCancelled:
                    item["status"] = "cancelled"
                    raise
                except ScannerIOError as e:
                    io_failures += 1
                    item["status"] = "error"
                    item["error"] = str(e)
                except Exception as e:  # noqa: BLE001
                    traceback.print_exc()
                    item["status"] = "error"
                    item["error"] = str(e)
                self._update(job, progress=(i + 1) / n)
            failed = sum(1 for it in job.items if it["status"] == "error")
            done = sum(1 for it in job.items if it["status"] == "done")
            skipped = sum(1 for it in job.items if it["status"] == "skipped")
            result = {"output_dir": str(out_dir), "saved": done, "failed": failed, "skipped": skipped}
            sheet = matrix_sheet(job, out_dir, req.roll)
            if sheet:
                result["matrix_sheet"] = str(sheet)
            stopped = f"Stopped as asked: {skipped} not scanned. " if job.stop_after.is_set() and skipped else ""
            self._update(job, message=f"{stopped}{done} saved to {out_dir}" + (f", {failed} failed" if failed else ""),
                         result=result)

        return self._submit("scan", run, items)
