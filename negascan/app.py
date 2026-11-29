"""FastAPI application: REST API + static web UI."""
from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
from typing import Optional

import numpy as np
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, planner, store
from .holders import HOLDERS
from .jobs import Capture, JobManager, Workspace
from .models import (
    AnalyzeRequest,
    FramePreviewRequest,
    PreviewRequest,
    ProcessingParams,
    Rect,
    RenderRequest,
    ScanJobRequest,
    SnapRequest,
)
from .processing.analysis import crop_mm, film_base_from_gaps, median_color, resolve
from .processing.pipeline import LUMA, Resolved, as_float_rgb, downsample, histogram, render, to_working
from .scanner import ScannerError

WEB_DIR = Path(__file__).parent / "web"


def _jpeg(img8: np.ndarray, quality: int = 88) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(img8).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def overview_resolved(img: np.ndarray, params: ProcessingParams) -> Resolved:
    """Levels for displaying the whole holder: ignore holder plastic and direct light."""
    f = as_float_rgb(img)
    lum = f @ LUMA
    work = to_working(f, params, None)
    mask = (lum > 0.03) & (lum < 0.92)
    if mask.sum() < 100:
        mask = np.ones_like(lum, dtype=bool)
    w = work[mask]
    if params.film_type == "color_negative":
        lo = np.percentile(w, 1, axis=0)
        hi = np.percentile(w, 99.5, axis=0)
    else:
        lo = np.full(3, np.percentile(w.mean(axis=1), 1))
        hi = np.full(3, np.percentile(w.mean(axis=1), 99.5))
    return Resolved(None, lo.astype(np.float32), np.maximum(hi, lo + 1e-3).astype(np.float32))


def create_app(backend) -> FastAPI:
    app = FastAPI(title="NegaScan", version=__version__)
    ws = Workspace()
    jobs = JobManager(backend, ws)
    app.state.workspace = ws
    app.state.jobs = jobs
    app.state.backend = backend
    overview_cache: dict = {}

    def scanner_call(fn, *a):
        try:
            return fn(*a)
        except ScannerError as e:
            raise HTTPException(502, str(e)) from e

    # -- configuration / devices --------------------------------------
    @app.get("/api/config")
    def config():
        return {
            "version": __version__,
            "holders": HOLDERS,
            "default_output_dir": store.default_output_dir(),
            "home": str(store.home()),
        }

    @app.get("/api/devices")
    def devices():
        devs = backend.list_devices()
        return {"devices": [d.model_dump() for d in devs], "errors": getattr(backend, "last_errors", [])}

    @app.get("/api/capabilities")
    def capabilities(device: str):
        return scanner_call(backend.capabilities, device).model_dump()

    # -- preview --------------------------------------------------------
    @app.post("/api/preview")
    def preview(req: PreviewRequest):
        return jobs.preview(req).public()

    @app.post("/api/frame-preview")
    def frame_preview(req: FramePreviewRequest):
        return jobs.frame_preview(req).public()

    @app.get("/api/overview")
    def overview_meta():
        ov = ws.overview
        if ov is None:
            return {"available": False}
        return {
            "available": True,
            "area": ov.area.model_dump(),
            "dpi": ov.dpi,
            "width": int(ov.image.shape[1]),
            "height": int(ov.image.shape[0]),
            "stamp": ov.stamp,
        }

    @app.get("/api/overview.jpg")
    def overview_image(
        mode: str = Query("color_negative", pattern="^(color_negative|bw_negative|slide|raw)$"),
        max_px: int = Query(2400, ge=200, le=8000),
    ):
        ov = ws.overview
        if ov is None:
            raise HTTPException(404, "No preview yet")
        key = (ov.stamp, mode, max_px)
        if key not in overview_cache:
            small = downsample(ov.image, max_px)
            if mode == "raw":
                f = as_float_rgb(small)
                img8 = (np.clip(f, 0, 1) ** (1 / 2.2) * 255 + 0.5).astype(np.uint8)
            else:
                params = ProcessingParams(film_type=mode)  # type: ignore[arg-type]
                img8 = render(small, params, overview_resolved(small, params), out_dtype=np.uint8)
            overview_cache.clear()
            overview_cache[key] = _jpeg(img8)
        return Response(overview_cache[key], media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # -- rendering / analysis -------------------------------------------
    def _source(rect: Rect, frame_id: Optional[str]):
        src = ws.source_for(rect, frame_id)
        if src is None:
            raise HTTPException(409, "Run a preview scan first")
        return src

    @app.post("/api/render")
    def render_frame(req: RenderRequest):
        raw, dpi, kind = _source(req.rect, req.frame_id)
        resolved = resolve(raw, req.params)
        small = downsample(raw, req.max_px)
        img8 = render(small, req.params, resolved, out_dtype=np.uint8)
        out = {
            "image": "data:image/jpeg;base64," + base64.b64encode(_jpeg(img8)).decode(),
            "width": int(img8.shape[1]),
            "height": int(img8.shape[0]),
            "source": kind,
            "source_dpi": dpi,
            "resolved": resolved.as_dict(),
        }
        if req.histogram:
            out["histogram"] = histogram(img8)
        return out

    @app.post("/api/analyze")
    def analyze(req: AnalyzeRequest):
        """Measure film base (picked region or gaps between frames) and auto levels."""
        params = req.params.model_copy(update={"levels_low": None, "levels_high": None})
        base = None
        base_source = None
        ov = ws.overview
        if req.base_rect is not None and ov is not None:
            base = median_color(crop_mm(ov.image, ov.area, ov.dpi, req.base_rect))
            base_source = "picked"
        elif req.strip_rects and ov is not None and params.film_type != "slide":
            base = film_base_from_gaps(ov.image, ov.area, ov.dpi, req.strip_rects)
            base_source = "gaps" if base is not None else None
        if base is None and params.film_base and params.film_type != "slide":
            base = np.array(params.film_base, np.float32)
            base_source = "kept"
        if base is not None:
            params = params.model_copy(update={"film_base": [float(v) for v in base]})
        raw, _, _ = _source(req.rect, req.frame_id)
        resolved = resolve(raw, params)
        return {**resolved.as_dict(), "base_source": base_source}

    @app.post("/api/snap")
    def snap(req: SnapRequest, film_type: str = "color_negative"):
        ov = ws.overview
        if ov is None:
            raise HTTPException(409, "Run a preview scan first")
        rects = planner.snap(req.rects, ov.image, ov.area, ov.dpi, req.search_mm, bright_gap=film_type != "slide")
        return {"rects": [r.model_dump() for r in rects]}

    # -- scan jobs ------------------------------------------------------
    @app.post("/api/jobs")
    def create_job(req: ScanJobRequest):
        if not req.frames:
            raise HTTPException(400, "No frames selected")
        return jobs.scan(req).public()

    @app.get("/api/jobs")
    def list_jobs():
        return {"jobs": [j.public() for j in sorted(jobs.jobs.values(), key=lambda j: -j.created)][:30]}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = jobs.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "No such job")
        return job.public()

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        job = jobs.cancel(job_id)
        if not job:
            raise HTTPException(404, "No such job")
        return job.public()

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str):
        job = jobs.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "No such job")

        async def stream():
            last = -1
            while True:
                if job.version != last:
                    last = job.version
                    yield f"data: {json.dumps(job.public())}\n\n"
                    if job.status in ("done", "error", "cancelled"):
                        break
                await asyncio.sleep(0.25)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/api/jobs/{job_id}/thumb/{frame_id}")
    def job_thumb(job_id: str, frame_id: str):
        job = jobs.jobs.get(job_id)
        if not job or frame_id not in job.thumbs:
            raise HTTPException(404, "No thumbnail")
        return Response(job.thumbs[frame_id], media_type="image/jpeg")

    # -- sessions & layouts ---------------------------------------------
    def _store_call(fn, *a):
        try:
            return fn(*a)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except FileNotFoundError as e:
            raise HTTPException(404, f"Not found: {e}") from e

    for kind in ("sessions", "layouts"):

        def make(kind=kind):
            @app.get(f"/api/{kind}", name=f"list_{kind}")
            def list_(kind=kind):
                return {"items": store.list_items(kind)}

            @app.get(f"/api/{kind}/{{name}}", name=f"get_{kind}")
            def get_(name: str, kind=kind):
                data = _store_call(store.load, kind, name)
                if kind == "sessions":
                    pv = _store_call(store.load_preview, name)
                    if pv is not None:
                        img, area, dpi = pv
                        ws.set_overview(Capture(img, area, dpi))
                        data["preview_restored"] = True
                return data

            @app.put(f"/api/{kind}/{{name}}", name=f"put_{kind}")
            def put_(name: str, data: dict = Body(...), kind=kind):
                _store_call(store.save, kind, name, data)
                if kind == "sessions" and ws.overview is not None:
                    ov = ws.overview
                    _store_call(store.save_preview, name, ov.image, ov.area, ov.dpi)
                return {"ok": True}

            @app.delete(f"/api/{kind}/{{name}}", name=f"delete_{kind}")
            def delete_(name: str, kind=kind):
                _store_call(store.delete, kind, name)
                return {"ok": True}

        make()

    # -- static UI ------------------------------------------------------
    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/", StaticFiles(directory=WEB_DIR), name="web")
    return app
