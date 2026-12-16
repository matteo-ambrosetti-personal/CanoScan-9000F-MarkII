"""0.7.1: stopped scans, I/O errors, calibration that copes with clipping, calibration from the film."""
import signal
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from negascan import calibration
from negascan.app import create_app
from negascan.models import Capabilities, Rect, SourceInfo
from negascan.scanner import MultiBackend
from negascan.scanner import sane_cli
from negascan.scanner.base import ScanRequest, ScanResult, ScannerIOError
from negascan.scanner.mock import MockBackend


def wait(client, job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.05)
    raise TimeoutError(job_id)


def _sane(monkeypatch):
    be = sane_cli.SaneCliBackend("/bin/false")
    caps = Capabilities(device="d", sources=[SourceInfo(name="TPU", area_mm=Rect(x=0, y=0, w=216, h=297), is_film=True)],
                        film_source="TPU", modes=["Color"], color_mode="Color", gray_mode=None, color_mode_8="Color",
                        gray_mode_8=None, resolutions=[600], max_optical_dpi=600)
    be._cache["d"] = sane_cli._DeviceInfo(caps=caps)
    monkeypatch.setattr(be, "IO_RETRY_WAITS", (0.0, 0.0))
    monkeypatch.setattr(be, "SETTLE_AFTER_STOP", 0.0)
    return be


def test_io_error_is_retried_then_explained(monkeypatch):
    be = _sane(monkeypatch)
    calls = []
    ok = ScanResult(image=np.zeros((2, 2, 3), np.uint16), dpi=600, area=Rect(x=0, y=0, w=1, h=1))

    def once(req, caps, info):
        calls.append(1)
        if len(calls) < 2:
            raise ScannerIOError("scanimage: sane_read: Error during device I/O")
        return ok

    monkeypatch.setattr(be, "_scan_once", once)
    req = ScanRequest(device="d", area=Rect(x=0, y=0, w=1, h=1), dpi=600)
    assert be.scan(req) is ok and len(calls) == 2

    def always(req, caps, info):
        raise ScannerIOError("scanimage: sane_read: Error during device I/O")

    monkeypatch.setattr(be, "_scan_once", always)
    with pytest.raises(ScannerIOError, match="switch it off and on"):
        be.scan(req)


def test_stop_cancels_like_ctrl_c(monkeypatch):
    be = _sane(monkeypatch)

    class P:
        sent = []

        def send_signal(self, s):
            self.sent.append(s)

        def wait(self, t=None):
            return 0

    p = P()
    be._stop(p)
    assert p.sent == [signal.SIGINT]


class _IOFailing(MockBackend):
    def scan(self, req):
        if req.purpose == "scan":
            raise ScannerIOError("Error during device I/O")
        return super().scan(req)


def test_export_stops_after_repeated_io_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    with TestClient(create_app(MultiBackend([_IOFailing(delay=0)]))) as c:
        frames = [{"id": f"f{i}", "label": f"F{i}", "strip": 1, "index": i + 1,
                   "rect": {"x": 127.5, "y": 30 + 38 * i, "w": 24, "h": 36}, "params": {}} for i in range(5)]
        body = {"device": "mock:canoscan9000f", "dpi": 300, "format": "jpeg", "output_dir": str(tmp_path / "o"),
                "roll": "r", "frames": frames}
        fin = wait(c, c.post("/api/jobs", json=body).json()["id"])
        assert fin["status"] == "error" and "stopped responding" in fin["error"]
        assert [it["status"] for it in fin["items"]] == ["error", "error", "skipped", "skipped", "skipped"]


def test_build_gains_skips_a_clipped_channel():
    rng = np.random.default_rng(1)
    cols = 1 + rng.normal(0, 0.02, (1, 400, 1)).astype(np.float32)
    img = np.ones((60, 400, 3), np.float32) * np.array([0.5, 0.6, 1.2], np.float32) * cols
    raw = (np.clip(img, 0, 1) * 65535).astype(np.uint16)
    gains, info = calibration.build_gains(raw)
    assert info["channels"] == ["red", "green"] and info["clipped_channels"] == ["blue"]
    assert np.all(gains[:, 2] == 1.0) and gains[:, 0].std() > 0.01


def test_holder_setup_clipped_lamp_then_calibrate_from_film(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    mock = MockBackend(delay=0, column_pattern=0.03, lamp_level=1.3)
    dev = "mock:canoscan9000f"
    with TestClient(create_app(MultiBackend([mock]))) as c:
        fin = wait(c, c.post("/api/holder-setup", json={"device": dev, "holder_id": "35mm", "calibrate_dpis": [600]}).json()["id"])
        assert fin["status"] == "error" and "Calibrate from the film" in fin["error"]
        wins = c.get("/api/holders").json()["35mm"]["windows"]
        assert len(wins) == 2  # the windows were kept

        j = c.post("/api/preview", json={"device": dev, "dpi": 150}).json()
        assert wait(c, j["id"])["status"] == "done"
        fin = wait(c, c.post("/api/calibrate", json={"device": dev, "dpis": [600], "from_film": True,
                                                    "holder_id": "35mm"}).json()["id"])
        assert fin["status"] == "done", fin
        cal = fin["result"]["calibrated"][0]
        assert cal["dpi"] == 600 and cal["channels"] == ["red", "green", "blue"] and cal["from_film"]

    # The column pattern is gone from a frame scanned afterwards.
    loaded = calibration.load(dev, 600)
    area = Rect(x=127.5, y=68, w=24, h=36)
    raw = mock.scan(ScanRequest(device=dev, area=area, dpi=600)).image
    fixed = calibration.apply(raw, area, 600, loaded)
    clean = MockBackend(delay=0).scan(ScanRequest(device=dev, area=area, dpi=600)).image

    def col_pattern(img):
        f = img.astype(np.float32) / 65535
        hp = f - np.apply_along_axis(lambda r: np.convolve(r, np.ones(9) / 9, mode="same"), 1, f.mean(axis=2))[..., None]
        return float(np.std(hp.mean(axis=(0, 2))[10:-10]))

    base = col_pattern(clean)
    assert col_pattern(raw) > 3 * base
    assert col_pattern(fixed) < 1.4 * base


def test_calibration_strip_across_bare_glass_uses_the_slits():
    """Levels measured on a real 9000F Mark II at 300 dpi: an empty 35mm slit
    reads about (0.80, 0.87, 0.73) of full scale, the holder plastic 0.03, and
    the bare glass beside the holder is clipped white. A strip across all three
    used to take the clipped glass as the reference and fail ("brighter than the
    sensor can measure"); the slits are what must be measured."""
    rng = np.random.default_rng(3)
    s = 600 / 25.4
    widths = [(25.4, "slit"), (14.4, "plastic"), (24.4, "slit"), (7.1, "plastic"), (68.0, "glass")]
    cols = []
    for mm, kind in widths:
        n = int(round(mm * s))
        if kind == "slit":
            cols.append(np.tile([0.80, 0.87, 0.73], (n, 1)) * (1 + rng.normal(0, 0.01, (n, 1))))
        elif kind == "plastic":
            cols.append(np.full((n, 3), 0.027))
        else:
            cols.append(np.full((n, 3), 1.2))
    row = np.concatenate(cols)
    img = row[None] * (1 + rng.normal(0, 0.002, (60, row.shape[0], 3)))
    raw = (np.clip(img, 0, 1) * 65535).astype(np.uint16)
    gains, info = calibration.build_gains(raw)
    assert info["channels"] == ["red", "green", "blue"] and info["clipped_channels"] == [], info
    assert 0.75 < info["level"] < 0.85 and info["lit_fraction"] > 0.2
    slit1 = slice(int(2 * s), int(23 * s))
    assert gains[slit1, 0].std() > 0.005  # the slit's columns are measured
    glass = slice(int((25.4 + 14.4 + 24.4 + 7.1 + 2) * s), None)
    assert np.all(gains[glass] == 1.0)  # the glass is left alone
