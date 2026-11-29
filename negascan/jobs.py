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

from . import __version__, export
from .models import FramePreviewRequest, PreviewRequest, Rect, ScanJobRequest
from .processing.analysis import crop_mm, resolve
from .processing.pipeline import downsample, render
from .scanner import ScanCancelled, ScanRequest, ScanResult


@dataclass
class Capture:
    image: np.ndarray  # uint16 raw scanner data
    area: Rect
    dpi: int
    device: str = ""
    source: Optional[str] = None
    stamp: float = field(default_factory=time.time)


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
        self.last_scan: Optional[tuple] = None  # (raw, rect, dpi) of the last exported frame

    def set_overview(self, cap: Capture):
        with self.lock:
            self.overview = cap
            self.frames.clear()

    def source_for(self, rect: Rect, frame_id: Optional[str] = None) -> Optional[tuple[np.ndarray, int, str]]:
        """Best available raw pixels for ``rect``: a matching frame preview, else the overview crop."""
        with self.lock:
            if frame_id and frame_id in self.frames:
                fc = self.frames[frame_id]
                a = fc.area
                if abs(a.x - rect.x) < 0.05 and abs(a.y - rect.y) < 0.05 and abs(a.w - rect.w) < 0.05 and abs(a.h - rect.h) < 0.05:
                    return fc.image, fc.dpi, "frame"
            if self.overview is None:
                return None
            ov = self.overview
            region = crop_mm(ov.image, ov.area, ov.dpi, rect)
            if region.shape[0] < 2 or region.shape[1] < 2:
                return None
            return region, ov.dpi, "overview"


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

    def _scan(self, job: Job, device: str, area: Rect, dpi: int, color: bool, depth: int, source: Optional[str], prog):
        with self._scanner_lock:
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
                )
            )
        return fit_area(res)

    # -- job types -----------------------------------------------------
    def preview(self, req: PreviewRequest) -> Job:
        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            area = req.area or next((s.area_mm for s in caps.sources if s.name == source), caps.sources[0].area_mm)
            self._update(job, message=f"Previewing at {req.dpi} dpi")
            res = self._scan(job, req.device, area, req.dpi, True, 16, source, lambda p: self._update(job, progress=p))
            self.ws.set_overview(Capture(res.image, res.area, res.dpi, req.device, source))
            self._update(job, result={"area": res.area.model_dump(), "dpi": res.dpi, "shape": list(res.image.shape), "notes": res.notes})

        return self._submit("preview", run)

    def frame_preview(self, req: FramePreviewRequest) -> Job:
        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            self._update(job, message=f"Frame preview at {req.dpi} dpi")
            res = self._scan(
                job, req.device, req.rect, req.dpi, req.color, 16, source, lambda p: self._update(job, progress=p)
            )
            with self.ws.lock:
                self.ws.frames[req.frame_id] = Capture(res.image, req.rect, res.dpi, req.device, source)
            self._update(job, result={"frame_id": req.frame_id, "dpi": res.dpi})

        return self._submit("frame_preview", run)

    def scan(self, req: ScanJobRequest) -> Job:
        items = [{"frame_id": f.id, "label": f.label, "status": "queued", "files": [], "error": None} for f in req.frames]
        out_dir = Path(req.output_dir).expanduser()

        def run(job: Job):
            caps = self.backend.capabilities(req.device)
            source = req.source or caps.film_source
            out_dir.mkdir(parents=True, exist_ok=True)
            n = len(req.frames)
            for i, fr in enumerate(req.frames):
                if job.cancel.is_set():
                    break
                item = job.items[i]
                item["status"] = "scanning"
                self._update(job, message=f"Scanning {fr.label} ({i + 1}/{n})", progress=i / n)
                p = fr.params
                color = not (p.film_type == "bw_negative")
                dpi = fr.dpi or req.dpi
                fmt = fr.format or req.format
                depth = fr.depth or req.depth
                if fmt == "tiff16":
                    depth = 16

                def prog(x, i=i):
                    self._update(job, progress=(i + 0.85 * x) / n)

                try:
                    res = self._scan(job, req.device, fr.rect, dpi, color, depth, source, prog)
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
                    self.ws.last_scan = (res.image, fr.rect, res.dpi)
                    if depth == 8:
                        out16 = (out16 >> 8).astype(np.uint16) * 257
                    name = export.format_name(
                        fr.name or req.filename_template,
                        roll=req.roll,
                        strip=fr.strip,
                        frame=fr.index,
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
                    item["status"] = "done"
                except ScanCancelled:
                    item["status"] = "cancelled"
                    raise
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
