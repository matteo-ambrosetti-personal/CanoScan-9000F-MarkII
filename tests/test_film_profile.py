"""0.9: film profiles (Calibration page): lamp, film base and colour balance of a film stock."""
import time

import numpy as np
import pytest

from negascan import film_profile
from negascan.models import ProcessingParams, Rect
from negascan.processing.analysis import resolve
from negascan.scanner.mock import COLOR_BASE, MockBackend

DEV = "mock:canoscan9000f"
# On the simulated 35mm holder: bare glass beside strip A inside window 1, the gap
# between its first two frames, and a frame.
BARE = {"x": 56, "y": 60, "w": 4, "h": 60}
GAP = {"x": 72, "y": 62.3, "w": 14, "h": 1.2}
FILM = {"x": 70, "y": 66, "w": 18, "h": 30}


def wait(client, job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.05)
    raise TimeoutError(job_id)


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from negascan.app import create_app
    from negascan.scanner import MultiBackend

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    with TestClient(create_app(MultiBackend([MockBackend(delay=0)]))) as c:
        yield c


def test_measure_save_and_use_a_film_profile(client):
    c = client
    assert c.post("/api/film-profile/measure", json={"film": FILM, "bare": BARE, "gap": GAP}).status_code == 409
    j = c.post("/api/holder-setup", json={"device": DEV, "holder_id": "35mm"}).json()
    assert wait(c, j["id"])["status"] == "done"
    assert wait(c, c.post("/api/preview", json={"device": DEV, "dpi": 300}).json()["id"])["status"] == "done"
    m = c.post("/api/film-profile/measure", json={"film": FILM, "bare": BARE, "gap": GAP}).json()
    # The simulator's orange mask, relative to its lamp.
    assert m["base_rel"] == pytest.approx(list(COLOR_BASE), abs=0.02)
    assert m["base_density"][2] > m["base_density"][0] > 0  # blue densest: the orange mask
    assert m["channel_balance"][1] == 1.0 and all(0.2 < b < 5 for b in m["channel_balance"])
    assert c.put("/api/films/Mock 200", json={**m, "name": "Mock 200"}).json()["ok"]
    assert [i["name"] for i in c.get("/api/films").json()["items"]] == ["Mock 200"]
    p = c.get("/api/film-params/Mock 200", params={"holder_id": "35mm"}).json()
    assert p["film_profile"] == "Mock 200" and p["lamp_source"] == "preview"
    assert p["film_base"] == pytest.approx(m["base"], rel=0.03)  # same lamp now as when measured
    # Frames using it render with the profile's base (render accepts the new fields).
    rect = {"x": 67.5, "y": 64, "w": 24, "h": 36}
    r = c.post("/api/render", json={"rect": rect, "params": {"film_base": p["film_base"], "channel_balance": p["channel_balance"],
                                                              "film_profile": "Mock 200"}}).json()
    assert r["resolved"]["film_base"] == pytest.approx(p["film_base"], abs=1e-4)
    assert c.delete("/api/films/Mock 200").json()["ok"]
    assert c.get("/api/films").json()["items"] == []


def test_wrong_picks_are_refused_in_words(client):
    c = client
    assert wait(c, c.post("/api/preview", json={"device": DEV, "dpi": 300}).json()["id"])["status"] == "done"

    def err(**picks):
        r = c.post("/api/film-profile/measure", json={"film": FILM, "bare": BARE, "gap": GAP, **picks})
        assert r.status_code == 400, r.json()
        return r.json()["detail"]

    assert "orange" in err(bare=GAP)  # "no film" on film
    assert "as bright as the bare glass" in err(gap=BARE)
    assert "denser" in err(film=GAP, gap=FILM)
    assert "too small" in err(film={"x": 500, "y": 500, "w": 2, "h": 2})
    assert "slides" in err(film_type="slide")


def test_channel_balance_keeps_the_stock_colours():
    # A picture whose blue happens to spread less (say, little sky): auto levels
    # stretch blue to fill the range; the stock's balance keeps it where the film puts it.
    rng = np.random.default_rng(2)
    base = np.array([0.6, 0.4, 0.2], np.float32)
    dens = np.stack([rng.uniform(0.1, 1.0, (80, 80)), rng.uniform(0.1, 1.0, (80, 80)), rng.uniform(0.1, 0.5, (80, 80))], -1)
    img = (base * 10 ** -dens).astype(np.float32)
    raw = (img * 65535).astype(np.uint16)
    auto = resolve(raw, ProcessingParams(film_base=base.tolist()))
    kept = resolve(raw, ProcessingParams(film_base=base.tolist(), channel_balance=[1.0, 1.0, 1.0]))
    span_auto = auto.high - auto.low
    span_kept = kept.high - kept.low
    assert span_auto[2] < 0.7 * span_auto[1]  # auto: blue stretched on its own
    assert span_kept[2] == pytest.approx(span_kept[1], rel=0.01)  # profile: same spread as green


def test_params_for_scales_the_base_to_todays_lamp():
    prof = {"base_rel": [0.5, 0.3, 0.1], "lamp": [0.8, 0.8, 0.8], "channel_balance": [0.9, 1.0, 1.2], "film_type": "color_negative"}
    p = film_profile.params_for(prof, "X", np.array([0.9, 0.9, 0.9]))
    assert p["film_base"] == pytest.approx([0.45, 0.27, 0.09]) and p["lamp_source"] == "preview"
    p = film_profile.params_for(prof, "X", None)
    assert p["film_base"] == pytest.approx([0.4, 0.24, 0.08]) and p["lamp_source"] == "profile"


def test_measure_on_synthetic_levels():
    area = Rect(x=0, y=0, w=40, h=20)
    dpi = 254  # 10 px per mm
    img = np.zeros((200, 400, 3), np.float32)
    img[:, :100] = [0.8, 0.82, 0.79]  # glass
    img[:, 100:120] = [0.2, 0.14, 0.045]  # film base (like the 9000F's colour negatives)
    rng = np.random.default_rng(1)
    img[:, 120:] = np.array([0.2, 0.14, 0.045]) * 10 ** -rng.uniform(0.2, 0.9, (200, 280, 3))
    raw = (img * 65535).astype(np.uint16)
    m = film_profile.measure(raw, area, dpi, film=Rect(x=14, y=2, w=24, h=16), bare=Rect(x=2, y=2, w=6, h=16),
                             gap=Rect(x=10.5, y=2, w=1, h=16))
    assert m["base_rel"] == pytest.approx([0.25, 0.171, 0.057], abs=0.005)
    # A hand-drawn gap box is wider than the gap: it also covers picture or glass.
    for gap in (Rect(x=10.2, y=2, w=3.3, h=16), Rect(x=9.0, y=2, w=2.5, h=16)):
        m2 = film_profile.measure(raw, area, dpi, film=Rect(x=14, y=2, w=24, h=16), bare=Rect(x=2, y=2, w=6, h=16), gap=gap)
        assert m2["base_rel"] == pytest.approx(m["base_rel"], abs=0.005), gap
