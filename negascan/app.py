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

from . import __version__, calibration, export, planner, quality, store
from .holders import HOLDERS
from .jobs import Capture, JobManager, Workspace
from .models import (
    AnalyzeRequest,
    CalibrateRequest,
    HolderSetupRequest,
    FindFramesRequest,
    EstimateRequest,
    NoiseCheckRequest,
    FilenameRequest,
    FramePreviewRequest,
    PreviewRequest,
    ProcessingParams,
    Rect,
    RenderRequest,
    ScanJobRequest,
    SnapRequest,
)
from .processing.analysis import (
    VALID_MAX,
    VALID_MIN,
    crop_mm,
    detect_windows,
    holder_windows,
    film_base_from_gaps,
    median_color,
    plausible_base,
    resolve,
    stride_sample,
)
from .processing.pipeline import LUMA, Resolved, as_float_rgb, downsample, histogram, render, to_working
from .processing import noise
from .scanner import ScannerError

WEB_DIR = Path(__file__).parent / "web"


def _jpeg(img8: np.ndarray, quality: int = 88) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(img8).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def overview_resolved(img: np.ndarray, params: ProcessingParams) -> Resolved:
    """Levels for displaying the whole holder.

    Holder plastic (darkest) and direct light (brightest) are left out using
    thresholds taken from the image itself, so a dark real scan displays too.
    """
    f = as_float_rgb(stride_sample(img, 1200))
    lum = f @ LUMA
    valid = (f.min(axis=-1) > VALID_MIN) & (f.max(axis=-1) < VALID_MAX)
    if valid.sum() < 100:
        valid = np.ones_like(lum, dtype=bool)
    lo_t, hi_t = np.percentile(lum[valid], [15, 97])
    mask = valid & (lum > lo_t) & (lum < hi_t)
    if mask.sum() < 100:
        mask = valid
    work = to_working(f, params, None)[mask]
    if params.film_type == "color_negative":
        lo = np.percentile(work, 1, axis=0)
        hi = np.percentile(work, 99.5, axis=0)
    else:
        lo = np.full(3, np.percentile(work.mean(axis=1), 1))
        hi = np.full(3, np.percentile(work.mean(axis=1), 99.5))
    return Resolved(None, lo.astype(np.float32), np.maximum(hi, lo + 1e-3).astype(np.float32))


def suggest_film_area(img: np.ndarray, area: Rect, dpi: float, margin_mm: float = 3.0) -> Rect:
    """Bounding box of the film in a full preview: not holder plastic (dark),
    not bare lamp light (brightest), with a small margin."""
    f = as_float_rgb(stride_sample(img, 900))
    s = dpi / 25.4 * f.shape[1] / img.shape[1]
    lum = f @ LUMA
    top = float(np.percentile(lum, 99.9)) or 1.0
    n = lum / top
    film = (n > 0.02) & (n < 0.85)
    # 2 mm blocks, at least half film.
    b = max(1, int(round(2 * s)))
    hh, ww = (film.shape[0] // b) * b, (film.shape[1] // b) * b
    blocks = film[:hh, :ww].reshape(hh // b, b, ww // b, b).mean(axis=(1, 3)) > 0.5
    ys, xs = np.nonzero(blocks)
    if len(ys) == 0:
        return area
    x0 = area.x + xs.min() * b / s - margin_mm
    x1 = area.x + (xs.max() + 1) * b / s + margin_mm
    y0 = area.y + ys.min() * b / s - margin_mm
    y1 = area.y + (ys.max() + 1) * b / s + margin_mm
    x0, y0 = max(area.x, x0), max(area.y, y0)
    x1, y1 = min(area.x + area.w, x1), min(area.y + area.h, y1)
    return Rect(x=round(x0, 1), y=round(y0, 1), w=round(x1 - x0, 1), h=round(y1 - y0, 1))


def _inner_box(cov: Rect, rect: Rect, params: ProcessingParams) -> list[float]:
    """Where ``rect`` sits in the rendered image of ``cov``: [x0, y0, x1, y1] as fractions,
    after the frame's rotation and mirroring (the same steps as ``apply_geometry``)."""
    x0, x1 = (rect.x - cov.x) / cov.w, (rect.x + rect.w - cov.x) / cov.w
    y0, y1 = (rect.y - cov.y) / cov.h, (rect.y + rect.h - cov.y) / cov.h
    for _ in range((params.rotate // 90) % 4):
        # 90 degrees clockwise: (x, y) -> (1 - y, x)
        x0, y0, x1, y1 = 1 - y1, x0, 1 - y0, x1
    if params.flip_h:
        x0, x1 = 1 - x1, 1 - x0
    if params.flip_v:
        y0, y1 = 1 - y1, 1 - y0
    return [round(max(0.0, v), 5) if i % 2 == 0 else round(min(1.0, v), 5) for i, v in enumerate((x0, y0, x1, y1))]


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
            "presets": quality.PRESETS,
            "preset_order": quality.ORDER,
            "presets_version": quality.PRESETS_VERSION,
            "effective_ppi": quality.EFFECTIVE_PPI,
            "name_fields": export.FIELDS,
        }

    @app.post("/api/quality/estimate")
    def quality_estimate(req: EstimateRequest):
        return quality.estimate(req.w_mm, req.h_mm, req.scan_dpi, req.dpi, req.passes, req.format,
                                rates=store.scan_rates())

    # -- holders: useful area and orientation -----------------------------
    @app.get("/api/prefs")
    def get_prefs():
        return store.prefs()

    @app.put("/api/prefs")
    def put_prefs(data: dict = Body(...)):
        return store.save_prefs(data)

    @app.get("/api/holders")
    def holder_profiles():
        return store.holder_profiles()

    @app.put("/api/holders/{holder_id}")
    def put_holder(holder_id: str, data: dict = Body(...)):
        try:
            return store.save_holder_profile(holder_id, data)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/preview/suggest-area")
    def suggest_area():
        ov = ws.overview
        if ov is None:
            raise HTTPException(409, "Run a full preview first")
        return suggest_film_area(ov.image, ov.area, ov.dpi).model_dump()

    @app.get("/api/preview/detect-windows")
    def detect_windows_ep(holder_id: str = ""):
        """The holder's openings in the last preview (best with an empty holder)."""
        ov = ws.overview
        if ov is None:
            raise HTTPException(409, "Run a preview first")
        found = holder_windows(detect_windows(ov.image, ov.area, ov.dpi), holder_id)
        return {"windows": [w.model_dump() for w in found]}

    # -- calibration ------------------------------------------------------
    @app.post("/api/calibrate")
    def calibrate(req: CalibrateRequest):
        return jobs.calibrate(req).public()

    @app.post("/api/holder-setup")
    def holder_setup(req: HolderSetupRequest):
        return jobs.holder_setup(req).public()

    @app.get("/api/calibration")
    def calibration_status(device: str):
        return {"calibrated": calibration.status(device)}

    # -- noise check -------------------------------------------------------
    @app.post("/api/noise-check")
    def noise_check(req: NoiseCheckRequest):
        raw, dpi, kind = _source(req.rect, req.frame_id)
        out = noise.check(raw, req.params, dpi)
        out["source"] = kind
        return out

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
        inner = None
        if req.margin_pct > 0:
            # The frame with some of its surroundings, for fine-tuning the crop.
            got = ws.source_region(req.rect.expand(req.margin_pct / 100), req.frame_id, must_contain=req.rect)
            if got is None:
                raise HTTPException(409, "Run a preview scan first")
            raw, dpi, kind, cov = got
            # Levels from the frame itself, not the holder or gaps around it.
            frame_px = crop_mm(raw, cov, dpi, req.rect)
            resolved = resolve(frame_px if frame_px.size else raw, req.params)
            params = req.params.model_copy(update={"crop_inset": 0})
            inner = _inner_box(cov, req.rect, params)
        else:
            raw, dpi, kind = _source(req.rect, req.frame_id)
            resolved = resolve(raw, req.params)
            params = req.params
            cov = req.rect
        small = downsample(raw, req.max_px)
        eff_dpi = dpi * small.shape[1] / max(1, raw.shape[1])  # resolution of the downsampled image
        img8 = render(small, params, resolved, out_dtype=np.uint8, dpi=eff_dpi)
        out = {
            "covered": cov.model_dump(),
            "inner": inner,
            "image": "data:image/jpeg;base64," + base64.b64encode(_jpeg(img8)).decode(),
            "width": int(img8.shape[1]),
            "height": int(img8.shape[0]),
            "source": kind,
            "source_dpi": dpi,
            "source_bits": ws.bits_for(req.frame_id if kind == "frame" else None),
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
        if base is not None and not plausible_base(base):
            # Too dark or too bright to be clear film (e.g. the box landed on holder plastic).
            base, base_source = None, "rejected"
            params = params.model_copy(update={"film_base": None})
        if base is not None:
            params = params.model_copy(update={"film_base": [float(v) for v in base]})
        raw, _, _ = _source(req.rect, req.frame_id)
        resolved = resolve(raw, params)
        return {**resolved.as_dict(), "base_source": base_source}

    @app.post("/api/find-frames")
    def find_frames(req: FindFramesRequest):
        """Frames in each of the holder's windows, as strip pieces (one segment each)."""
        ov = ws.overview
        if ov is None:
            raise HTTPException(409, "Run a preview first")
        windows = req.windows or [Rect(**w) for w in store.holder_profiles().get(req.holder_id, {}).get("windows", [])]
        if not windows:
            raise HTTPException(400, "This holder has no windows yet: set it up on the Preview page")
        h = next((x for x in HOLDERS if x["id"] == req.holder_id), HOLDERS[0])
        pieces = []
        for i, w in enumerate(windows):
            if req.holder_id == "slides" or req.film_type == "slide" and w.h < 1.6 * h["frame_h"]:
                # A slide slot holds one picture, centred in it.
                fw, fh = min(h["frame_w"], w.w), min(h["frame_h"], w.h)
                found = [[Rect(x=round(w.cx - fw / 2, 1), y=round(w.cy - fh / 2, 1), w=fw, h=fh)]]
            else:
                found = planner.find_frames(w, ov.image, ov.area, ov.dpi, h["frame_w"], h["frame_h"], h["pitch"],
                                            bright_gap=req.film_type != "slide")
            pieces += [{"window": i, "rects": [r.model_dump() for r in pc]} for pc in found]
        return {"pieces": pieces}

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

    @app.post("/api/filename")
    def filename(req: FilenameRequest):
        """Preview a file name template with the values a frame would get."""
        name, ok = export.format_name_checked(req.template, **req.fields)
        return {"name": name, "ok": ok, "fields": export.FIELDS}

    # -- diagnostics ----------------------------------------------------
    @app.post("/api/diagnostics")
    def diagnostics():
        """Bundle what is needed to debug a scanner problem into a zip on the Desktop."""
        import datetime as dt
        import platform
        import zipfile

        import tifffile

        from .scanner.sane_cli import doctor

        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        desktop = Path.home() / "Desktop"
        folder = desktop if desktop.is_dir() else Path.home()
        path = folder / f"NegaScan-diagnostics-{stamp}.zip"

        def tif_bytes(img: np.ndarray) -> bytes:
            buf = io.BytesIO()
            tifffile.imwrite(buf, img, compression="zlib")
            return buf.getvalue()

        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            info = {
                "app_version": __version__,
                "python": platform.python_version(),
                "platform": platform.platform(),
                "machine": platform.machine(),
                "scan_rates_s_per_mm2": store.scan_rates(),
            }
            ov = ws.overview
            if ov is not None:
                img = ov.image
                info["overview"] = {
                    "dpi": ov.dpi,
                    "bits_per_channel": ov.bits,
                    "area": ov.area.model_dump(),
                    "shape": list(img.shape),
                    "dtype": str(img.dtype),
                    "min": int(img.min()),
                    "max": int(img.max()),
                    "percentiles": [float(v) for v in np.percentile(stride_sample(img, 600), [1, 50, 99])],
                }
                z.writestr("overview_raw.tif", tif_bytes(stride_sample(img, 600)))
            if ws.last_scan is not None:
                sample, rect, dpi, shape = ws.last_scan
                info["last_scan"] = {"rect_mm": rect.model_dump(), "dpi": dpi, "shape": shape}
                z.writestr("last_scan_raw.tif", tif_bytes(sample))
            sidecars = []
            for job in sorted(jobs.jobs.values(), key=lambda j: -j.created)[:3]:
                for it in job.items:
                    sidecars += [f for f in it.get("files", []) if f.endswith(".json")]
            for f in sidecars[:20]:
                try:
                    z.write(f, f"sidecars/{Path(f).name}")
                except OSError:
                    pass
            try:
                report = doctor()
            except Exception as e:  # noqa: BLE001
                report = f"doctor failed: {e}"
            z.writestr("doctor.txt", report)
            z.writestr("info.json", json.dumps(info, indent=2))
        return {"path": str(path)}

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
