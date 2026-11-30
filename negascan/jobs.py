"""Workspace state (preview images) and the background scan queue."""
from __future__ import annotations

import io
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from . import __version__, calibration, export
from .models import CalibrateRequest, FramePreviewRequest, HolderSetupRequest, PreviewRequest, Rect, ScanJobRequest
from .processing.analysis import crop_mm, resolve
from .processing.pipeline import downsample, render
from .processing.resample import resample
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
        }


def _jpeg(img8: np.ndarray, quality: int = 85) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(img8).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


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
        self._thread = threading.Thread(target=self._worker, daemon=True, name="negascan-jobs")
        self._thread.start()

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
              purpose: str = "scan", calibrate: bool = True):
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
        return res

    def _acquire(self, job: Job, device: str, area: Rect, dpi: int, passes: int, color: bool, depth: int,
                 source: Optional[str], prog, calibrate: bool = True):
        """Scan ``passes`` times and average the aligned passes (less random noise)."""
        passes = max(1, min(8, int(passes or 1)))
        avg = PassAverager() if passes > 1 else None
        res = None
        for k in range(passes):
            if job.cancel.is_set():
                raise ScanCancelled()

            def pprog(x, k=k):
                prog((k + x) / passes)

            r = self._scan(job, device, area, dpi, color, depth, source, pprog, calibrate=calibrate)
            if avg is None:
                return r
            avg.add(r.image)
            r.image = None  # keep only the running sum
            res = res or r
        res.image = avg.result()
        res.notes = {**res.notes, "passes": passes, "pass_shifts_px": avg.shifts}
        return res

    # -- job types -----------------------------------------------------
    def preview(self, req: PreviewRequest) -> Job:
        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            area = req.area or next((s.area_mm for s in caps.sources if s.name == source), caps.sources[0].area_mm)
            self._update(job, message=f"Previewing at {req.dpi} dpi")
            res = self._scan(job, req.device, area, req.dpi, True, 16, source, lambda p: self._update(job, progress=p))
            self.ws.set_overview(Capture(res.image, res.area, res.dpi, req.device, source, bits=res.notes.get("bits")))
            self._update(job, result={"area": res.area.model_dump(), "dpi": res.dpi, "shape": list(res.image.shape), "notes": res.notes})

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
        from . import planner, store
        from .holders import HOLDERS
        from .processing.pipeline import LUMA, as_float_rgb

        ov = self.ws.overview
        if ov is None:
            raise RuntimeError("Load a strip of film in the holder and press Preview first.")
        windows = list(req.windows) or [Rect(**w) for w in store.holder_profiles().get(req.holder_id or "", {}).get("windows", [])]
        if not windows:
            raise RuntimeError("Set up the holder first, so NegaScan knows where its film windows are.")
        if req.film_type == "slide":
            raise RuntimeError("Slides have no clear film between frames: calibrate with negatives in the holder.")
        h = next((x for x in HOLDERS if x["id"] == req.holder_id), HOLDERS[0])
        bands = []
        for w in windows:
            pieces = planner.find_frames(w, ov.image, ov.area, ov.dpi, h["frame_w"], h["frame_h"], h["pitch"], True)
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
        caps = self.backend.capabilities(req.device)
        source = req.source or caps.film_source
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
        dpis = sorted(set(int(d) for d in req.dpis if d > 0))
        caps = self.backend.capabilities(req.device)
        source = req.source or caps.film_source
        done = []
        for i, dpi in enumerate(dpis):
            self._update(job, message=f"Calibrating at {dpi} dpi ({i + 1}/{len(dpis)})",
                         progress=p0 + (p1 - p0) * i / len(dpis))

            def prog(x, i=i):
                self._update(job, progress=p0 + (p1 - p0) * (i + x) / len(dpis))

            area = self.calibration_strip(req, dpi)
            res = self._scan(job, req.device, area, dpi, True, 16, source, prog, purpose="calibration")
            gains, info = calibration.build_gains(res.image)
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
            profile = store.holder_profiles().get(req.holder_id, {})
            windows = [Rect(**w) for w in profile.get("windows") or []]
            share = 0.25 if req.calibrate_dpis else 1.0
            if req.find_windows:
                self._update(job, message="Looking for the holder's windows")
                area = next((s.area_mm for s in caps.sources if s.name == source), caps.sources[0].area_mm)
                res = self._scan(job, req.device, area, 75, True, 16, source,
                                 lambda p: self._update(job, progress=share * p), purpose="holder_setup", calibrate=False)
                found = holder_windows(detect_windows(res.image, res.area, res.dpi), req.holder_id)
                if not found:
                    raise RuntimeError(
                        "No holder windows found. Put the empty film holder in, take the white cover out of the "
                        "lid and close the lid."
                    )
                windows = found
                store.save_holder_profile(req.holder_id, {"windows": [w.model_dump() for w in windows]})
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
            for i, fr in enumerate(req.frames):
                if job.cancel.is_set():
                    break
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
                fmt = fr.format or req.format
                depth = fr.depth or req.depth
                if fmt == "tiff16":
                    depth = 16

                def prog(x, i=i):
                    self._update(job, progress=(i + 0.85 * x) / n)

                try:
                    res = self._acquire(job, req.device, fr.rect, scan_dpi, passes, color, 16, source, prog,
                                        calibrate=req.use_calibration)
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
                    resolved = resolve(ref[0] if ref else res.image, p)
                    levels_source = "preview" if ref else "final scan"
                    out16 = render(res.image, p, resolved, out_dtype=np.uint16, dpi=res.dpi)
                    mean = float(downsample(out16, 256).mean()) / 65535
                    if (mean < 0.02 or mean > 0.98) and ref is not None:
                        # The preview-based levels don't fit this scan (frame moved,
                        # preview too coarse...): measure on the scan itself.
                        retry = resolve(res.image, p.model_copy(update={"levels_low": None, "levels_high": None}))
                        out_retry = render(res.image, p, retry, out_dtype=np.uint16, dpi=res.dpi)
                        mean_retry = float(downsample(out_retry, 256).mean()) / 65535
                        if abs(mean_retry - 0.5) < abs(mean - 0.5):
                            resolved, out16, levels_source = retry, out_retry, "final-scan fallback"
                    self.ws.keep_last_scan(res.image, fr.rect, res.dpi)
                    if depth == 8:
                        out16 = (out16 >> 8).astype(np.uint16) * 257
                    name = export.format_name(
                        fr.name or req.filename_template,
                        roll=req.roll,
                        strip=fr.strip,
                        segment=fr.segment or fr.strip,
                        frame=fr.index,
                        frame_no=fr.frame_no or f"{fr.index:02d}",
                        quality=fr.quality or "",
                        n=i + 1,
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
                            "passes": passes,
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
                    item["files"] = [str(f) for f in files]
                    item["size"] = [int(out16.shape[1]), int(out16.shape[0])]
                    item["dpi"] = res.dpi
                    item["scan_dpi"] = res.notes.get("scanned_dpi", res.dpi)
                    item["bits"] = res.notes.get("bits")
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
            self._update(job, message=f"{done} saved to {out_dir}" + (f", {failed} failed" if failed else ""),
                         result={"output_dir": str(out_dir), "saved": done, "failed": failed})

        return self._submit("scan", run, items)
