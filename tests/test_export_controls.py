"""0.9.1: any area after any pass, pause / stop after this frame, matrix layout, new film in the holder."""
import io
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from negascan import planner
from negascan.jobs import spot_raw
from negascan.models import Rect
from negascan.processing.stack import PassAverager

RECT = {"x": 67.5, "y": 64, "w": 24, "h": 36}
DEV = "mock:canoscan9000f"


def wait(client, job_id, timeout=120, until=None):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if (until and until(j)) or j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.02)
    raise TimeoutError(job_id)


def _client(tmp_path, monkeypatch, backend):
    from fastapi.testclient import TestClient

    from negascan.app import create_app
    from negascan.scanner import MultiBackend

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    return TestClient(create_app(MultiBackend([backend])))


def _frames(count, **extra):
    return [{"id": f"f{i}", "label": f"F{i}", "strip": 1, "index": i, "rect": RECT, "params": {}, "frame_no": f"{i:02d}", **extra}
            for i in range(1, count + 1)]


def _job(c, out, frames, **job):
    body = {"device": DEV, "output_dir": str(out), "roll": "R1", "format": "png", "filename_template": "{roll}_{frame_no}",
            "dpi": 300, "scan_dpi": 300, "frames": frames, **job}
    return c.post("/api/jobs", json=body).json()["id"]


def _img(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), np.float32)


def test_spot_from_kept_passes_matches_the_running_average(tmp_path):
    # Three passes, the later ones moved by a fraction of a pixel; any spot rebuilt
    # from the passes on disk is the average the scan made.
    rng = np.random.default_rng(0)
    base = (rng.uniform(0.1, 0.9, (300, 400, 3)) * 65535).astype(np.uint16)
    avg = PassAverager()
    for k, shift in enumerate([(0, 0), (0.4, -1.3), (-2.2, 0.7)], start=1):
        img = np.clip(base.astype(np.float32) + rng.normal(0, 800, base.shape), 0, 65535).astype(np.uint16)
        avg.add(img, None if k == 1 else shift)
        np.save(tmp_path / f"{k}.npy", img)
    dpi = 254  # 10 px per mm: a 3 mm spot is 30 px
    st = {"dir": tmp_path, "shifts": avg.shifts, "dpi": dpi, "area": Rect(x=0, y=0, w=40, h=30),
          "rect": Rect(x=5, y=5, w=30, h=20)}
    got = spot_raw(st, 3, 0.5, 0.5)  # centre of the frame: (20, 15) mm = (200, 150) px
    want = avg.crop(135, 165, 185, 215)
    assert got.shape == want.shape == (30, 30, 3)
    assert np.abs(got.astype(int) - want.astype(int)).max() <= 2
    # Two passes only, and a spot at the frame's corner (kept inside the frame).
    two = spot_raw(st, 2, 0.0, 1.0)
    assert two.shape == (30, 30, 3)


def test_any_area_after_any_pass(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0, pass_noise=0.004)) as c:
        jid = _job(c, tmp_path / "o", _frames(1), noise_target=1e-5, max_passes=3, noise="max")
        job = wait(c, jid)
        it = job["items"][0]
        assert job["status"] == "done" and it["spot"] is True and it["crops"] == [1, 2, 3]
        centre = c.get(f"/api/jobs/{jid}/passes/f1/3.jpg").content
        same = c.get(f"/api/jobs/{jid}/passes/f1/3.jpg", params={"fx": 0.5, "fy": 0.5}).content
        corner = c.get(f"/api/jobs/{jid}/passes/f1/3.jpg", params={"fx": 0.1, "fy": 0.15}).content
        one = c.get(f"/api/jobs/{jid}/passes/f1/1.jpg", params={"fx": 0.1, "fy": 0.15}).content
        assert np.abs(_img(centre) - _img(same)).mean() < 3  # the centre, rebuilt from disk
        assert np.abs(_img(centre) - _img(corner)).mean() > 3  # another part of the picture
        assert one != corner  # 1 pass against 3
        # A later export drops these passes (only the newest keeps them on disk).
        roots = list(c.app.state.jobs._pass_roots) if hasattr(c.app.state, "jobs") else None
        jid2 = _job(c, tmp_path / "p", _frames(1), noise_target=1e-5, max_passes=2, noise="max")
        assert wait(c, jid2)["status"] == "done"
        assert c.get(f"/api/jobs/{jid}").json()["items"][0]["spot"] is False
        if roots:
            assert not any(Path(r).exists() for r in roots)


def test_pause_then_resume(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0.15)) as c:
        jid = _job(c, tmp_path / "o", _frames(2), passes=2)
        c.post(f"/api/jobs/{jid}/pause", json={"paused": True})
        j = wait(c, jid, until=lambda j: j["message"].startswith("Paused"))
        assert j["status"] == "running" and j["paused"] and j["message"].startswith("Paused after pass 1")
        time.sleep(0.4)
        assert c.get(f"/api/jobs/{jid}").json()["items"][0]["status"] == "scanning"  # held, not finished
        c.post(f"/api/jobs/{jid}/pause", json={"paused": False})
        j = wait(c, jid)
        assert j["status"] == "done" and not j["paused"] and [it["status"] for it in j["items"]] == ["done", "done"]


def test_stop_after_this_frame(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0.1)) as c:
        out = tmp_path / "o"
        jid = _job(c, out, _frames(3), passes=2)
        wait(c, jid, until=lambda j: j["items"][0]["status"] == "scanning")
        assert c.post(f"/api/jobs/{jid}/stop-after").json()["stopping"]
        j = wait(c, jid)
        assert j["status"] == "done" and [it["status"] for it in j["items"]] == ["done", "skipped", "skipped"]
        assert j["message"].startswith("Stopped as asked: 2 not scanned") and j["result"]["skipped"] == 2
        assert sorted(p.name for p in out.glob("*.png")) == ["R1_01.png"]  # the frame under way was finished and saved


def test_running_number_comes_from_the_app(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0)) as c:
        out = tmp_path / "o"
        j = wait(c, _job(c, out, _frames(1, n=13), filename_template="{roll}_{n}"))
        assert j["status"] == "done" and [p.name for p in out.glob("*.png")] == ["R1_13.png"]


def test_matrix_sheet_has_quality_across_and_noise_up(tmp_path, monkeypatch):
    from negascan.jobs import Job, matrix_sheet

    job = Job(id="j", kind="scan")
    crop = io.BytesIO()
    Image.new("RGB", (40, 40), (200, 50, 50)).save(crop, format="JPEG")
    for q in ("high", "low"):  # out of order on purpose
        cells = [{"quality": q, "level": lv, "passes": p, "noise_left": 0.02, "seconds": 61, "mb": 3.0}
                 for lv, p in (("max", 4), ("off", 1), ("light", 2))]
        job.items.append({"frame_id": f"a~m~{q}", "label": f"R01-S1-F01 {q}", "matrix": cells})
        for c in cells:
            job.pass_crops[f"a~m~{q}/{c['passes']}"] = crop.getvalue()
    path = matrix_sheet(job, tmp_path, "R1")
    im = Image.open(path)
    cell, pad, top, left = 300, 10, 30, 130
    assert im.size == (left + 2 * (cell + pad), top + 3 * (cell + 44 + pad))  # 2 qualities across, 3 levels down
    # The best cell (high quality, max noise removal) is top right; low/off is bottom left. All cells are filled.
    px = np.asarray(im.convert("RGB"))
    for col in range(2):
        for row in range(3):
            y = top + row * (cell + 44 + pad) + cell // 2
            x = left + col * (cell + pad) + cell // 2
            assert px[y, x, 0] > 150, (row, col)


def test_film_changed_per_window():
    rng = np.random.default_rng(5)
    area = Rect(x=0, y=0, w=60, h=40)
    dpi = 127  # 5 px per mm
    wins = [Rect(x=5, y=5, w=50, h=12), Rect(x=5, y=23, w=50, h=12)]

    def film(seed):
        r = np.random.default_rng(seed)
        img = np.full((200, 300, 3), 0.8, np.float32)
        for w in wins:
            y0, x0 = int(w.y * 5), int(w.x * 5)
            pic = r.uniform(0.05, 0.4, (int(w.h * 5) // 10 + 1, int(w.w * 5) // 10 + 1))
            img[y0 : y0 + int(w.h * 5), x0 : x0 + int(w.w * 5)] = np.kron(pic, np.ones((10, 10)))[: int(w.h * 5), : int(w.w * 5), None]
        return img

    a = film(1)
    # Same film, a little noise and a slightly different resolution's worth of blur: not changed.
    b = a * (1 + rng.normal(0, 0.01, a.shape)).astype(np.float32)
    assert [c["changed"] for c in planner.film_changed((a, area, dpi), (b, area, dpi), wins)] == [False, False]
    # New film in window 2 only.
    c2 = a.copy()
    c2[115:175] = film(2)[115:175]
    assert [c["changed"] for c in planner.film_changed((a, area, dpi), (c2, area, dpi), wins)] == [False, True]
    # A window outside the scan can't be told.
    assert planner.film_changed((a, area, dpi), (b, area, dpi), [Rect(x=50, y=5, w=30, h=10)])[0]["changed"] is None


def test_preview_says_whether_the_film_changed(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0)) as c:
        assert wait(c, c.post("/api/holder-setup", json={"device": DEV, "holder_id": "35mm"}).json()["id"])["status"] == "done"
        first = wait(c, c.post("/api/preview", json={"device": DEV, "dpi": 150, "holder_id": "35mm"}).json()["id"])
        again = wait(c, c.post("/api/preview", json={"device": DEV, "dpi": 300, "holder_id": "35mm"}).json()["id"])
        assert again["status"] == "done"
        changed = again["result"]["film_changed"]
        assert len(changed) >= 2 and not any(changed), again["result"].get("film_similarity")
        assert "film_changed" not in first["result"]  # nothing to compare the first preview with
