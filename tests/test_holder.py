"""0.7: holder windows, holder setup (windows + calibration), find frames, render margin, view default."""
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from negascan import store
from negascan.app import _inner_box, create_app
from negascan.jobs import Capture, Workspace
from negascan.models import ProcessingParams, Rect
from negascan.processing.analysis import detect_windows
from negascan.scanner import MultiBackend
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


@pytest.mark.parametrize("holder,count", [("35mm", 2), ("120", 1), ("slides", 4)])
def test_detect_windows_on_empty_holder(holder, count):
    m = MockBackend(holder=holder, delay=0, pass_noise=0.01, column_pattern=0.015)
    r = m.scan(ScanRequest(device="mock:x", area=Rect(x=0, y=0, w=216, h=297), dpi=75, purpose="holder_setup"))
    wins = detect_windows(r.image, r.area, r.dpi)
    assert len(wins) == count, wins
    if holder == "35mm":
        for w, x in zip(wins, (55, 115)):
            assert abs(w.x - x) < 1.2 and abs(w.y - 15) < 1.2 and abs(w.w - 49) < 1.2 and abs(w.h - 250) < 1.5


def test_holder_profile_defaults_and_migration(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path))
    (tmp_path).mkdir(exist_ok=True)
    # 0.6 profile: rotation 0 written implicitly with the area.
    (tmp_path / "holders.json").write_text('{"35mm": {"area": {"x": 1, "y": 2, "w": 3, "h": 4}, "rotation": 0}}')
    p = store.holder_profiles()["35mm"]
    assert p["rotation"] == 270 and not p["rotation_set"] and p["windows"] == []
    p = store.save_holder_profile("35mm", {"windows": [{"x": 55, "y": 15, "w": 49, "h": 250}]})
    assert p["rotation"] == 270 and len(p["windows"]) == 1
    p = store.save_holder_profile("35mm", {"rotation": 0})
    assert p["rotation"] == 0 and p["rotation_set"]
    assert store.holder_profiles()["35mm"]["rotation"] == 0
    assert store.holder_profiles()["35mm"]["windows"][0]["x"] == 55


def test_inner_box_follows_rotation_and_mirror():
    cov = Rect(x=0, y=0, w=100, h=50)
    rect = Rect(x=10, y=5, w=20, h=10)  # fractions x 0.1-0.3, y 0.1-0.3
    p = ProcessingParams
    assert _inner_box(cov, rect, p()) == [0.1, 0.1, 0.3, 0.3]
    assert _inner_box(cov, rect, p(rotate=90)) == [0.7, 0.1, 0.9, 0.3]
    assert _inner_box(cov, rect, p(rotate=180)) == [0.7, 0.7, 0.9, 0.9]
    assert _inner_box(cov, rect, p(rotate=270)) == [0.1, 0.7, 0.3, 0.9]
    assert _inner_box(cov, rect, p(flip_h=True)) == [0.7, 0.1, 0.9, 0.3]
    # the real image check: a bright square in the frame's corner lands in the box
    img = np.zeros((50, 100), np.float32)
    img[5:15, 10:30] = 1
    for rot in (0, 90, 180, 270):
        out = np.rot90(img, k=-(rot // 90))
        x0, y0, x1, y1 = _inner_box(cov, rect, p(rotate=rot))
        h, w = out.shape
        assert out[int(y0 * h) + 1 : int(y1 * h) - 1, int(x0 * w) + 1 : int(x1 * w) - 1].min() == 1


def test_source_region_uses_a_capture_that_covers_the_frame():
    ws = Workspace()
    big = Rect(x=10, y=10, w=40, h=60)
    ws.add_frame("f", Capture(np.zeros((600, 400, 3), np.uint16), big, 254))
    frame = Rect(x=15, y=20, w=24, h=36)
    img, dpi, kind, cov = ws.source_region(frame.expand(0.1), "f", must_contain=frame)
    assert kind == "frame" and dpi == 254 and big.contains(cov)
    assert ws.source_for(frame, "f")[2] == "frame"
    assert ws.source_for(Rect(x=0, y=0, w=24, h=36), "f") is None  # not covered, and no overview


@pytest.fixture
def client35(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    mock = MockBackend(delay=0, column_pattern=0.02, pass_noise=0.005)
    with TestClient(create_app(MultiBackend([mock]))) as c:
        yield c


def test_holder_setup_find_frames_and_margin_render(client35):
    c = client35
    dev = "mock:canoscan9000f"
    j = c.post("/api/holder-setup", json={"device": dev, "holder_id": "35mm", "calibrate_dpis": [600, 1200]}).json()
    fin = wait(c, j["id"])
    assert fin["status"] == "done", fin
    assert len(fin["result"]["windows"]) == 2 and [x["dpi"] for x in fin["result"]["calibrated"]] == [600, 1200]
    prof = c.get("/api/holders").json()["35mm"]
    assert len(prof["windows"]) == 2 and prof["rotation"] == 270
    assert prof["lamp"] > 0.5  # the bare lamp through the empty holder, for finding frames later
    assert [x["dpi"] for x in c.get("/api/calibration", params={"device": dev}).json()["calibrated"]] == [600, 1200]

    # Preview of the windows' bounding box, then find frames.
    wins = [Rect(**w) for w in prof["windows"]]
    x0, y0 = min(w.x for w in wins) - 2, min(w.y for w in wins) - 2
    x1, y1 = max(w.x + w.w for w in wins) + 2, max(w.y + w.h for w in wins) + 2
    j = c.post("/api/preview", json={"device": dev, "dpi": 150, "area": {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}}).json()
    assert wait(c, j["id"])["status"] == "done"
    pieces = c.post("/api/find-frames", json={"holder_id": "35mm"}).json()["pieces"]
    assert [len(p["rects"]) for p in pieces] == [4, 2, 6]
    first = pieces[2]["rects"][0]
    assert abs(first["x"] - 127.5) < 1 and abs(first["y"] - 30) < 1

    # Render with a 20% margin: the frame box is inside the image and levels come from the frame.
    rect = pieces[2]["rects"][1]
    r = c.post("/api/render", json={"rect": rect, "params": {"rotate": 90}, "margin_pct": 20}).json()
    x0, y0, x1, y1 = r["inner"]
    assert 0.1 < x0 < 0.2 and 0.8 < x1 < 0.9 and 0.1 < y0 < 0.2 and 0.8 < y1 < 0.9
    assert r["width"] > r["height"]  # rotated: landscape

    # A rescan with the margin serves the frame and its surroundings.
    big = Rect(**rect).expand(0.2)
    fp = c.post("/api/frame-preview", json={"device": dev, "frame_id": "x", "rect": big.model_dump(), "dpi": 600}).json()
    assert wait(c, fp["id"])["status"] == "done"
    r2 = c.post("/api/render", json={"rect": rect, "params": {}, "frame_id": "x", "margin_pct": 20}).json()
    assert r2["source"] == "frame" and r2["source_dpi"] == 600
    r3 = c.post("/api/render", json={"rect": rect, "params": {}, "frame_id": "x"}).json()
    assert r3["source"] == "frame"


def test_calibration_messages(client35):
    c = client35
    dev = "mock:canoscan9000f"
    # A strip entirely on holder plastic: no light.
    j = c.post("/api/calibrate", json={"device": dev, "dpis": [600], "x": 2, "w": 40, "y": 100}).json()
    fin = wait(c, j["id"])
    assert fin["status"] == "error" and "white cover" in fin["error"]


def test_scanner_cancel_message(monkeypatch, tmp_path):
    from negascan.scanner import sane_cli

    be = sane_cli.SaneCliBackend("/bin/false")

    class FakeProc:
        returncode = 1
        stderr = None

    import io
    import subprocess

    class P:
        def __init__(self, *a, **k):
            self.stderr = io.BytesIO(b"scanimage: sane_read: Operation was canceled\n")
            self.returncode = 1

        def poll(self):
            return 1

        def terminate(self):
            pass

    monkeypatch.setattr(subprocess, "Popen", P)
    from negascan.models import Capabilities, SourceInfo

    caps = Capabilities(device="d", sources=[SourceInfo(name="TPU", area_mm=Rect(x=0, y=0, w=216, h=297), is_film=True)],
                        film_source="TPU", modes=["Color"], color_mode="Color", gray_mode=None, color_mode_8="Color",
                        gray_mode_8=None, resolutions=[600], max_optical_dpi=600)
    be._cache["d"] = sane_cli._DeviceInfo(caps=caps)
    with pytest.raises(ScannerError, match="film holder is not in place"):
        be.scan(ScanRequest(device="d", area=Rect(x=0, y=0, w=10, h=10), dpi=600))


def test_35mm_holder_keeps_its_two_slits():
    from negascan.processing.analysis import holder_windows

    slits = [Rect(x=55, y=15, w=49, h=250), Rect(x=115, y=15, w=49, h=250)]
    extra = Rect(x=60, y=2, w=100, h=8)  # e.g. the calibration slots along the top
    small = Rect(x=170, y=100, w=20, h=20)
    got = holder_windows([extra, slits[1], small, slits[0]], "35mm")
    assert got == slits
    assert len(holder_windows([extra, *slits], "120-66")) == 3  # other holders: as found


# What holder setup found on a real 9000F Mark II: the two slits, plus the bare
# glass beside the holder (clipped white), which is larger than a slit.
REAL_SLITS = [Rect(x=76.2, y=21.3, w=25.4, h=227.5), Rect(x=115.8, y=21.3, w=24.4, h=227.5)]
BARE_GLASS = Rect(x=147.3, y=0.0, w=68.0, h=249.8)
FILM_UNIT = Rect(x=0, y=0, w=216.069, h=297.011)


def test_35mm_holder_drops_the_bare_glass_beside_it():
    from negascan.processing.analysis import holder_windows

    # Keeping the two largest openings kept the bare glass and lost a slit.
    assert holder_windows([*REAL_SLITS, BARE_GLASS], "35mm") == REAL_SLITS
    # Any holder: an opening that runs to the film unit's edges is not a window.
    assert holder_windows([*REAL_SLITS, BARE_GLASS], "120-66", FILM_UNIT) == REAL_SLITS
    # The film unit delivers only ~250 mm of height: a slit near that edge stays.
    delivered = Rect(x=0, y=0, w=216.069, h=250.6)
    assert holder_windows([*REAL_SLITS, BARE_GLASS], "120-66", delivered) == REAL_SLITS


def test_saved_profile_with_bare_glass_is_cleaned(tmp_path, monkeypatch):
    from negascan.jobs import saved_windows

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path))
    store.save_holder_profile("35mm", {"windows": [w.model_dump() for w in (*REAL_SLITS, BARE_GLASS)]})
    assert saved_windows("35mm") == REAL_SLITS
    assert saved_windows("35mm", FILM_UNIT) == REAL_SLITS


# Light levels measured on a real 9000F Mark II preview (300 dpi, 35mm holder, colour negatives).
PLASTIC = 0.0045
LAMP = (0.805, 0.870, 0.733)  # about neutral
BASE = (0.209, 0.143, 0.044)  # clear colour-negative film between frames: orange
LEADER = (0.0323, 0.0148, 0.0053)  # fogged leader at the end of the roll: dense and even
SLIT1 = Rect(x=76.2, y=21.3, w=25.4, h=227.5)
SLIT2 = Rect(x=115.8, y=21.3, w=25.4, h=227.5)


def real_like_preview(dpi=150):
    """Slit 1: glass, a frame, a frame cut short by the fogged leader (with a sticker on it), glass.
    Slit 2: a strip of 6 frames filling the slit end to end, no glass anywhere."""
    area = Rect(x=70, y=5, w=78, h=245)
    s = dpi / 25.4
    img = np.full((int(area.h * s), int(area.w * s), 3), PLASTIC, np.float32)
    rng = np.random.default_rng(11)

    def put(r, value):
        x0, y0, x1, y1 = r.to_px(dpi, area.x, area.y)
        img[y0:y1, x0:x1] = value(y1 - y0, x1 - x0) if callable(value) else value

    def picture(h, w):  # the negative of a scene: denser than the base, with soft detail
        blob = rng.normal(0, 1, (h, w)).astype(np.float32)
        k = np.ones(7, np.float32) / 7
        for ax in (0, 1):
            blob = np.apply_along_axis(lambda r: np.convolve(r, k, mode="same"), ax, blob)
        blob /= blob.std()
        return np.array(BASE, np.float32) * 10 ** (-(0.35 + 0.15 * blob))[..., None]

    w1, w2 = SLIT1, SLIT2
    put(w1, LAMP)
    put(Rect(x=w1.x, y=81.3, w=w1.w, h=36.0), picture)
    # A bright sky across the frame's first 12 mm: on the negative it is as dense as
    # 1.1 above the base (more than the leader). Still film, not holder plastic.
    put(Rect(x=w1.x, y=81.3, w=w1.w, h=12.0), lambda h, w: picture(h, w) * 10 ** -0.75)
    put(Rect(x=w1.x, y=117.3, w=w1.w, h=2.2), BASE)
    put(Rect(x=w1.x, y=119.5, w=w1.w, h=27.0), picture)
    put(Rect(x=w1.x, y=146.5, w=w1.w, h=87.0), LEADER)
    put(Rect(x=w1.x + 4, y=213.0, w=15.0, h=8.0), 0.004)  # a sticker on the leader
    y = w2.y
    put(w2, BASE)
    for k in range(6):
        put(Rect(x=w2.x, y=y, w=w2.w, h=min(35.8, w2.y + w2.h - y)), picture)
        y += 38.0
    return (np.clip(img, 0, 1) * 65535).astype(np.uint16), area, dpi


@pytest.mark.parametrize("known_lamp", [True, False])
def test_find_frames_on_real_film_levels(known_lamp):
    from negascan import planner

    img, area, dpi = real_like_preview()
    lamp = planner.lamp_level([SLIT1, SLIT2], img, area, dpi) if known_lamp else None
    if known_lamp:
        assert lamp == pytest.approx(0.86, abs=0.02)  # from slit 1's glass, not slit 2's film
    # Slit 2 is film from end to end: its brightest part is the film between frames,
    # not the lamp, so the gaps are not cuts (this used to give 3 pieces of 1 frame).
    pieces = planner.find_frames(SLIT2, img, area, dpi, 24, 36, 38, True, lamp=lamp)
    assert len(pieces) == 1 and len(pieces[0]) == 6, pieces
    for k, r in enumerate(pieces[0]):
        assert abs(r.y - (21.3 + 38 * k)) < 1.5, pieces
    # Slit 1: the dense sky and leader are film, not plastic; the leader holds no picture,
    # so no frames on it. The frame it cuts short is still found.
    pieces = planner.find_frames(SLIT1, img, area, dpi, 24, 36, 38, True, lamp=lamp)
    ys = [r.y for pc in pieces for r in pc]
    assert len(ys) == 2 and abs(ys[0] - 81.3) < 1.5 and abs(ys[1] - 119.5) < 1.5, pieces
