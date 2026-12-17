"""0.11: Canon's driver by default, with nothing to set up.

The first preview finds the holder's slits, frames are found in them, the
exposure of each frame scan is matched to the preview as a line in density,
levels read the same at any resolution, holder plastic in a frame box is
ignored, and the default tone follows Canon's own curve.
"""
import numpy as np
from fastapi.testclient import TestClient

from negascan import store
from negascan.app import create_app
from negascan.models import ProcessingParams, Rect
from negascan.planner import is_blank
from negascan.processing.analysis import match_slits, resolve
from negascan.processing.exposure import apply_tone, tone_to_reference
from negascan.processing.pipeline import NATURAL_OUT, NATURAL_POS, natural_curve, render
from negascan.scanner import MultiBackend
from negascan.scanner.mock import MockBackend
from tests.test_api import wait

BW = ProcessingParams(film_type="bw_negative", output="bw")


def _film(seed=1, h=320, w=480, block=8):
    """Smooth patches of film density (0.6-1.7), as a linear uint16 scan."""
    rng = np.random.default_rng(seed)
    d = rng.uniform(0.6, 1.7, (h // block, w // block)).repeat(block, 0).repeat(block, 1)
    return d, (65535 * 10.0 ** -d).astype(np.uint16)


def _mm(px, dpi):
    return px / dpi * 25.4


def test_exposure_is_matched_as_a_line_in_density():
    """Canon's driver exposes a frame scan differently from the whole-area preview: not just
    a gain (measured: d_frame = 0.87 d_preview - 0.37). The match undoes both parts."""
    d, ov = _film()
    ov = ov[::4, ::4]  # the preview, at 600 dpi
    scan = (65535 * 10.0 ** -(0.87 * d - 0.37)).astype(np.uint16)  # the frame scan, at 2400 dpi
    area = Rect(x=0, y=0, w=_mm(d.shape[1], 2400), h=_mm(d.shape[0], 2400))
    t = tone_to_reference(scan, area, 2400, ov, area, 600)
    assert t is not None
    assert abs(t[0, 0] - 1 / 0.87) < 0.02 and abs(t[0, 1] - 0.37 / 0.87) < 0.02
    fixed = apply_tone(scan, t)
    back = -np.log10(np.maximum(fixed.astype(np.float64), 1) / 65535)
    assert np.abs(back - d).max() < 0.01
    assert tone_to_reference(fixed, area, 2400, ov, area, 600) is None  # nothing left to do


def test_grey_scan_is_matched_to_the_preview_luminance():
    """A B/W frame is scanned in grey, the preview in colour: compare with the preview's luminance."""
    d, grey = _film(2)
    rgb = np.stack([grey * 1.0, grey * 0.8, grey * 0.5], axis=-1)  # a warm cast, like the lamp through film
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722])
    rgb = (rgb * (grey / np.maximum(lum, 1))[..., None]).astype(np.uint16)[::4, ::4]
    area = Rect(x=0, y=0, w=_mm(d.shape[1], 2400), h=_mm(d.shape[0], 2400))
    assert tone_to_reference(grey, area, 2400, rgb, area, 600) is None


def test_holder_plastic_in_a_frame_box_does_not_set_the_white_point():
    d, img = _film(3, h=1920, w=1280, block=64)  # 13.5 x 20 mm at 2400 dpi
    plastic = np.full((img.shape[0], 120), int(65535 * 10 ** -2.95), np.uint16)  # 1.3 mm of holder each side
    wide = np.concatenate([plastic, img, plastic], axis=1)
    clean = resolve(img, BW, dpi=2400)
    for dpi, im in ((2400, wide), (600, wide[::4, ::4])):
        r = resolve(im, BW, dpi=dpi)
        assert abs(float(r.high[0]) - float(clean.high[0])) < 0.03, dpi
        assert abs(float(r.low[0]) - float(clean.low[0])) < 0.03, dpi


def test_levels_read_the_same_from_the_preview_and_the_scan():
    """Grain and noise make single pixels of a fine scan more extreme; levels are read at one scale."""
    rng = np.random.default_rng(4)
    d, _ = _film(4, h=640, w=960, block=16)
    noisy = d + rng.normal(0, 0.08, d.shape)
    scan = (65535 * 10.0 ** -noisy).astype(np.uint16)  # 2400 dpi
    preview = scan.reshape(160, 4, 240, 4).astype(np.float64).mean(axis=(1, 3)).astype(np.uint16)  # 600 dpi
    a, b = resolve(scan, BW, dpi=2400), resolve(preview, BW, dpi=600)
    assert abs(float(a.high[0]) - float(b.high[0])) < 0.03
    assert abs(float(a.low[0]) - float(b.low[0])) < 0.03


def test_natural_tone_follows_canons_curve():
    assert ProcessingParams().tone == "natural"
    assert np.abs(natural_curve(NATURAL_POS) - NATURAL_OUT).max() < 1e-4
    x = np.linspace(-1, 2, 3001)
    assert np.all(np.diff(natural_curve(x)) >= -1e-9)
    # A frame rendered with neutral sliders lands on the curve: the middle of the
    # levels is Canon's middle grey.
    span = np.linspace(0.6, 1.7, 23)
    raw = np.tile((65535 * 10.0 ** -span).astype(np.uint16), (40, 1))
    p = BW.model_copy(update={"levels_low": [0.6] * 3, "levels_high": [1.7] * 3, "sharpen": 0, "denoise_chroma": 0,
                              "despeckle": False})
    out = render(raw, p, resolve(raw, p))
    mid = np.atleast_1d(out[20, 11].astype(np.float64))[0]
    scale = {np.dtype(np.uint16): 65535, np.dtype(np.uint8): 255}.get(out.dtype, 1)
    assert abs(mid / scale - float(natural_curve(np.array([0.5]))[0])) < 0.02
    old = render(raw, p.model_copy(update={"tone": "print"}), resolve(raw, p))
    assert not np.array_equal(old, out)


def test_side_by_side_slits_share_their_length():
    """Very dense film can hide the end of one slit on a preview: both slits of the 35mm holder are as long."""
    a, b = match_slits([Rect(x=2.1, y=11.6, w=25.3, h=113), Rect(x=42.2, y=10.6, w=24.3, h=227)])
    assert (a.y, a.h) == (10.6, 227) and (b.y, b.h) == (10.6, 227)
    assert (a.x, a.w) == (2.1, 25.3)


def test_fogged_leader_after_the_last_frame_is_not_a_frame():
    rng = np.random.default_rng(5)
    dpi = 600
    h, w = int(36 / 25.4 * dpi), int(24 / 25.4 * dpi)
    d = np.full((h, w), 2.25) + rng.normal(0, 0.05, (h, w))  # leader: dense, grainy, no picture
    d[: h // 8] = rng.uniform(1.0, 1.8, (h // 8 // 12 + 1, w // 12 + 1)).repeat(12, 0).repeat(12, 1)[: h // 8, :w]
    img = (65535 * 10.0 ** -d).astype(np.uint16)
    area = Rect(x=0, y=0, w=24, h=36)
    assert is_blank(img, area, dpi, area)
    _, pic = _film(6, h=h, w=w, block=12)
    assert not is_blank(pic, area, dpi, area)


def test_first_preview_finds_the_slits_and_keeps_them(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    app = create_app(MultiBackend([MockBackend(delay=0)]))
    with TestClient(app) as c:
        dev = c.get("/api/devices").json()["devices"][0]["id"]
        assert not (c.get("/api/holders").json().get("35mm") or {}).get("windows")
        j = wait(c, c.post("/api/preview", json={"device": dev, "dpi": 150, "holder_id": "35mm"}).json()["id"])
        assert j["status"] == "done"
        wins = j["result"]["windows"]
        assert len(wins) == 2
        prof = c.get("/api/holders").json()["35mm"]
        assert prof["auto"] and prof["windows"] == wins
        found = c.post("/api/find-frames", json={"holder_id": "35mm", "film_type": "color_negative"})
        assert found.status_code == 200 and found.json()["pieces"]

        # Windows set up by hand are never replaced.
        mine = [{"x": w["x"] + 1, "y": w["y"], "w": w["w"] - 2, "h": w["h"]} for w in wins]
        c.put("/api/holders/35mm", json={"windows": mine})
        assert not c.get("/api/holders").json()["35mm"]["auto"]
        j = wait(c, c.post("/api/preview", json={"device": dev, "dpi": 150, "holder_id": "35mm"}).json()["id"])
        assert "windows" not in j["result"]
        assert c.get("/api/holders").json()["35mm"]["windows"] == mine
    store.set_coordinate_space("")
