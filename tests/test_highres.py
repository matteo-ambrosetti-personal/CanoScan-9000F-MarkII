"""0.6: 9600 dpi, delivered bit depth, bounded memory, disk space, learned scan speed."""
import time
import tracemalloc

import numpy as np
import pytest

from negascan import calibration, quality, store
from negascan.jobs import Capture, Workspace
from negascan.models import ProcessingParams, Rect
from negascan.processing.analysis import resolve
from negascan.processing.pipeline import downsample, render
from negascan.processing.resample import resample
from negascan.processing.stack import PassAverager, align_and_average
from negascan.scanner.base import ScanRequest, ScannerError
from negascan.scanner.mock import MockBackend


def wait(client, job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.05)
    raise TimeoutError(job_id)


def test_simulator_offers_9600_and_reports_48_bit():
    m = MockBackend(delay=0)
    caps = m.capabilities("mock:x")
    assert max(caps.resolutions) == 9600 and caps.max_optical_dpi == 9600
    r = m.scan(ScanRequest(device="mock:x", area=Rect(x=130, y=40, w=3, h=2), dpi=9600))
    assert r.image.dtype == np.uint16 and r.image.shape[:2] == (756, 1134)
    assert r.notes["bits"] == 16  # 16 bits per channel = 48-bit colour

    capped = MockBackend(delay=0, max_dpi=4800)
    assert max(capped.capabilities("mock:x").resolutions) == 4800
    with pytest.raises(ScannerError):
        capped.scan(ScanRequest(device="mock:x", area=Rect(x=130, y=40, w=3, h=2), dpi=9600))


def test_streaming_average_matches_list_average():
    rng = np.random.default_rng(3)
    base = rng.uniform(0.2, 0.8, (300, 400, 3)).astype(np.float32)
    passes = [(np.clip(base + rng.normal(0, 0.02, base.shape), 0, 1) * 65535).astype(np.uint16) for _ in range(3)]
    ref, ref_shifts = align_and_average(passes)
    avg = PassAverager()
    for p in passes:
        avg.add(p)
    out = avg.result()
    assert out.dtype == np.uint16 and out.shape == ref.shape
    assert np.abs(out.astype(int) - ref.astype(int)).max() <= 1
    assert len(avg.shifts) == 3


def test_chunked_helpers_match_and_stay_small():
    rng = np.random.default_rng(4)
    img = rng.integers(0, 65535, (1203, 1601, 3), dtype=np.uint16)
    # resample by 2 equals a plain block mean
    plain = img[:1202, :1600].astype(np.float32).reshape(601, 2, 800, 2, 3).mean(axis=(1, 3))
    assert np.abs(resample(img, 9600, 4800).astype(np.float32) - plain).max() <= 0.5
    d = downsample(img, 400)
    f = int(np.ceil(1601 / 400))
    hh, ww = (1203 // f) * f, (1601 // f) * f
    plain_d = img[:hh, :ww].astype(np.float32).reshape(hh // f, f, ww // f, f, 3).mean(axis=(1, 3))
    assert np.abs(d.astype(np.float32) - plain_d).max() <= 0.5

    # calibration applied in place: memory does not grow with the image
    gains = np.ones((1601, 3), np.float32)

    def cal_peak(rows):
        raw = rng.integers(0, 65535, (rows, 1601, 3), dtype=np.uint16)
        tracemalloc.start()
        calibration.apply(raw, Rect(x=0, y=0, w=1601 / (4800 / 25.4), h=10), 4800, (gains, 0.0, 4800), inplace=True)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return peak, raw.nbytes

    p1, b1 = cal_peak(1000)
    p2, b2 = cal_peak(4000)
    assert p2 - p1 < 0.1 * (b2 - b1), (p1, p2)


def test_render_16bit_memory_is_bounded():
    rng = np.random.default_rng(5)
    p = ProcessingParams()

    def render_peak(rows):
        raw = (rng.uniform(0.1, 0.6, (rows, 2000, 3)) * 65535).astype(np.uint16)
        res = resolve(raw, p)
        tracemalloc.start()
        out = render(raw, p, res, out_dtype=np.uint16, dpi=4800)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert out.dtype == np.uint16 and out.shape == raw.shape
        return peak, raw.nbytes

    p1, b1 = render_peak(1500)
    p2, b2 = render_peak(4500)
    # Growing the image only grows the uint16 output (1x), never full float copies.
    assert p2 - p1 < 1.3 * (b2 - b1), ((p2 - p1) / (b2 - b1))


def test_frame_cache_is_bounded():
    ws = Workspace()
    ws.FRAME_CACHE_BYTES = 3 * 600 * 600 * 6
    for i in range(5):
        ws.add_frame(f"f{i}", Capture(np.zeros((600, 600, 3), np.uint16), Rect(x=0, y=0, w=1, h=1), 600, bits=16))
        time.sleep(0.002)
    assert list(ws.frames) == ["f2", "f3", "f4"]
    assert ws.bits_for("f4") == 16


def test_learned_scan_rate(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path))
    assert store.scan_rates() == {}
    store.record_scan_rate(9600, 1.0)
    store.record_scan_rate(9600, 2.0)
    assert store.scan_rates()["9600"] == pytest.approx(1.4)
    e = quality.estimate(36, 24, 9600, 9600, 1, "tiff16", rates=store.scan_rates())
    assert e["scan_time_measured"] and e["scan_seconds"] == round(36 * 24 * 1.4 + 8)


def test_ultra_export_and_disk_space(client, tmp_path, monkeypatch):
    dev = client.get("/api/devices").json()["devices"][0]["id"]
    assert 9600 in client.get("/api/capabilities", params={"device": dev}).json()["resolutions"]
    est = client.post("/api/quality/estimate", json={"w_mm": 36, "h_mm": 24, "scan_dpi": 9600, "dpi": 9600, "passes": 1, "format": "tiff16"}).json()
    assert est["pixels"] == [13606, 9071] and "ram_gb" in est

    out = tmp_path / "out"
    rect = {"x": 130, "y": 40, "w": 4, "h": 3}
    frame = {"id": "u1", "label": "u", "strip": 1, "index": 1, "rect": rect, "params": {}, "quality": "ultra",
             "dpi": 9600, "scan_dpi": 9600, "format": "tiff16"}
    body = {"device": dev, "dpi": 2400, "format": "tiff16", "output_dir": str(out), "roll": "r", "frames": [frame]}
    fin = wait(client, client.post("/api/jobs", json=body).json()["id"])
    assert fin["status"] == "done", fin
    it = fin["items"][0]
    assert it["dpi"] == 9600 and it["bits"] == 16
    import tifffile

    with tifffile.TiffFile(it["files"][0]) as t:
        img = t.asarray()
        xres = t.pages[0].tags["XResolution"].value
    assert img.dtype == np.uint16 and img.shape[:2] == (1134, 1512) and xres[0] / xres[1] == 9600

    # Max: 9600 averaged down to 4800
    fmax = {**frame, "id": "m1", "quality": "max", "dpi": 4800, "scan_dpi": 9600}
    fin = wait(client, client.post("/api/jobs", json={**body, "frames": [fmax]}).json()["id"])
    assert fin["status"] == "done" and fin["items"][0]["dpi"] == 4800 and fin["items"][0]["scan_dpi"] == 9600

    # Not enough disk space: refused before scanning
    import shutil
    from collections import namedtuple

    du = namedtuple("du", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: du(10**9, 10**9, 1000))
    fin = wait(client, client.post("/api/jobs", json={**body, "frames": [frame]}).json()["id"])
    assert fin["status"] == "error" and "Not enough free space" in fin["error"]
