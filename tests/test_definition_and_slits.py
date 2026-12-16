"""0.9.2: definition tools (exact shifts, colour registration, blur measurement, deconvolution),
file names, and two rolls in the holder (a film per slit)."""
import io
import json
import re
import time

import numpy as np
from PIL import Image

from negascan import export
from negascan.processing.definition import (
    channel_offsets, deconvolve, edge_sigma, gauss_blur, register_channels, richardson_lucy, shift_sharp,
)
from negascan.processing.stack import shift_image

DEV = "mock:canoscan9000f"


def _bandlimited(n=192, cut=0.3, seed=1):
    rng = np.random.default_rng(seed)
    f = np.fft.fft2(rng.normal(size=(n, n)))
    fy, fx = np.fft.fftfreq(n)[:, None], np.fft.fftfreq(n)[None, :]
    f *= np.hypot(fy, fx) < cut
    return f, fy, fx


def test_lanczos_shift_is_far_closer_to_exact_than_bilinear():
    f, fy, fx = _bandlimited()
    img = np.fft.ifft2(f).real.astype(np.float32)
    for dy, dx in [(0.3, -1.7), (2.5, 0.5), (-0.25, 0.75)]:
        exact = np.fft.ifft2(f * np.exp(-2j * np.pi * (fy * dy + fx * dx))).real
        c = slice(16, -16)
        err_l = np.abs(shift_sharp(img, dy, dx) - exact)[c, c].mean()
        err_b = np.abs(shift_image(img, dy, dx) - exact)[c, c].mean()
        assert err_l < err_b / 5, (dy, dx, err_l, err_b)
    # Whole pixels move exactly.
    assert np.array_equal(shift_sharp(img, 2, -3)[10:-10, 10:-10], img[8:-12, 13:-7])


def test_colour_channels_are_registered_onto_green():
    f, fy, fx = _bandlimited(256, 0.25, seed=3)
    g = np.fft.ifft2(f).real.astype(np.float32)
    g = (g - g.min()) / (g.max() - g.min()) * 40000 + 8000
    red = shift_sharp(g, 0.6, -0.3)  # the red line lands a little off
    img = np.stack([red, g, g], -1).astype(np.uint16)
    off = channel_offsets(img)
    assert abs(off[0][0] + 0.6) < 0.1 and abs(off[0][1] - 0.3) < 0.1 and off[1] == (0.0, 0.0)
    fixed = register_channels(img, off)
    c = slice(12, -12)
    assert np.abs(fixed[c, c, 0] - g[c, c]).mean() < 0.2 * np.abs(red[c, c] - g[c, c]).mean()


def test_passes_are_lined_up_exactly():
    """Each pass moved by a fraction of a pixel comes back to within ~0.02 px, and the
    average stays as sharp as one pass (bilinear shifting softened it)."""
    from negascan.processing.stack import PassAverager

    f, fy, fx = _bandlimited(384, 0.25, seed=5)
    g = np.fft.ifft2(f).real
    g = (g - g.min()) / (g.max() - g.min())

    def moved(dy, dx):  # the picture moved by (dy, dx): an exact, band-limited shift
        m = np.fft.ifft2(np.fft.fft2(g) * np.exp(-2j * np.pi * (fy * dy + fx * dx))).real
        return np.repeat((np.clip(m, 0, 1) * 40000 + 8000)[..., None], 3, -1).astype(np.uint16)

    truth = [(0.0, 0.0), (0.37, -1.62), (1.5, 0.5), (-0.8, 2.25)]
    avg = PassAverager()
    for d in truth:
        avg.add(moved(*d))
    for (dy, dx), (sy, sx) in zip(truth, avg.shifts):
        assert abs(sy + dy) < 0.03 and abs(sx + dx) < 0.03, (dy, dx, sy, sx)
    out = avg.result().astype(np.float32)
    first = moved(0, 0).astype(np.float32)
    bilinear = np.mean([shift_image(moved(*d).astype(np.float32), *sh) for d, sh in zip(truth, avg.shifts)], 0)
    c = slice(12, -12)
    err, err_bilinear = np.abs(out[c, c] - first[c, c]).mean(), np.abs(bilinear[c, c] - first[c, c]).mean()
    assert err < 0.4 * err_bilinear, (err, err_bilinear)  # the passes add up on the same spot, unsoftened


def test_colour_offset_is_measured_where_the_detail_is():
    """A plain sky in the middle says nothing about where the colours lie: the busiest part is used."""
    rng = np.random.default_rng(6)
    g = np.full((512, 512), 20000.0, np.float32) + rng.normal(0, 30, (512, 512)).astype(np.float32)
    f, _, _ = _bandlimited(128, 0.25, seed=7)
    d = np.fft.ifft2(f).real
    g[320:448, 320:448] += (d / np.abs(d).max() * 15000).astype(np.float32)  # detail in one corner only
    red = shift_sharp(g, 0.6, -0.3)
    img = np.clip(np.stack([red, g, g], -1), 0, 65535).astype(np.uint16)
    off = channel_offsets(img, size=128)
    assert abs(off[0][0] + 0.6) < 0.1 and abs(off[0][1] - 0.3) < 0.1, off
    from negascan.processing.definition import register_in_place
    fixed = img.copy()
    assert register_in_place(fixed, off) and fixed.dtype == np.uint16
    win = (slice(330, 438), slice(330, 438))
    assert np.abs(fixed[win][..., 0].astype(float) - g[win]).mean() < 0.25 * np.abs(red[win] - g[win]).mean()


def test_edge_sigma_measures_a_known_blur_and_deconvolution_sharpens():
    rng = np.random.default_rng(2)
    yy, xx = np.mgrid[0:200, 0:150]
    edge = (0.1 + 0.7 * (yy > 100 + 0.05 * xx)).astype(np.float32)  # slanted, like a real film edge
    blurred = gauss_blur(edge, 1.6, 1.6) + rng.normal(0, 0.004, edge.shape).astype(np.float32)
    m = edge_sigma(blurred, axis=0)
    assert abs(m["sigma_px"] - 1.6) < 0.1 and m["lines"] > 100
    sharper = richardson_lucy(np.clip(blurred, 0, None), 1.6, 1.6, 15)
    assert edge_sigma(sharper, axis=0)["sigma_px"] < 0.75 * m["sigma_px"]


def test_deconvolution_in_strips_has_no_seams():
    rng = np.random.default_rng(4)
    img = gauss_blur(rng.uniform(0.05, 0.9, (700, 160, 3)).astype(np.float32), 2, 2)
    whole = richardson_lucy(img, 2, 2, 8)
    um = 2 * 25400 / 4800  # 2 px at 4800 dpi
    strips = deconvolve(img, (um, um), 4800, 8, rows=128)
    assert np.abs(strips - whole).max() < 1e-4
    raw = (img * 65535).astype(np.uint16)
    out = deconvolve(raw, (um, um), 4800, 8, rows=128)
    assert out.dtype == np.uint16 and out.shape == raw.shape


def test_default_file_name_and_datetime_field():
    name, ok = export.format_name_checked(export.DEFAULT_TEMPLATE, roll="01", frame_no="05", dpi=2400, passes="9passes")
    assert ok and re.fullmatch(r"R01-F05_2400dpi_9passes_\d\d-\d\d-\d\d-\d\d-\d\d", name), name
    assert time.strftime("%y-%m-%d") in name


def test_old_default_name_pattern_is_replaced_in_saved_settings(tmp_path, monkeypatch):
    from negascan import store

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path))
    (tmp_path / "prefs.json").write_text(json.dumps({"filename_template": "{roll}_{segment}-{frame_no}", "dpi": 2400}))
    assert store.prefs()["filename_template"] == export.DEFAULT_TEMPLATE
    (tmp_path / "prefs.json").write_text(json.dumps({"filename_template": "mine_{n}"}))
    assert store.prefs()["filename_template"] == "mine_{n}"  # the user's own pattern stays


def test_each_frame_can_carry_its_own_roll(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from negascan.app import create_app
    from negascan.scanner import MultiBackend
    from negascan.scanner.mock import MockBackend

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    rect = {"x": 67.5, "y": 64, "w": 24, "h": 36}
    frames = [{"id": "a", "label": "R01-F01", "strip": 1, "index": 1, "rect": rect, "params": {}, "frame_no": "01", "roll": "01"},
              {"id": "b", "label": "R2520-F01", "strip": 1, "index": 1, "rect": rect, "params": {"film_type": "bw_negative"},
               "frame_no": "01", "roll": "2520"}]
    with TestClient(create_app(MultiBackend([MockBackend(delay=0)]))) as c:
        out = tmp_path / "o"
        body = {"device": DEV, "output_dir": str(out), "roll": "01", "format": "png", "dpi": 300, "frames": frames,
                "filename_template": "R{roll}-F{frame_no}"}
        jid = c.post("/api/jobs", json=body).json()["id"]
        for _ in range(600):
            j = c.get(f"/api/jobs/{jid}").json()
            if j["status"] in ("done", "error"):
                break
            time.sleep(0.02)
        assert j["status"] == "done", j
        assert sorted(p.name for p in out.glob("*.png")) == ["R01-F01.png", "R2520-F01.png"]


def test_preview_positive_and_frame_finding_per_slit(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from negascan.app import create_app
    from negascan.scanner import MultiBackend
    from negascan.scanner.mock import MockBackend

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    with TestClient(create_app(MultiBackend([MockBackend(delay=0)]))) as c:
        def wait(jid):
            for _ in range(1000):
                j = c.get(f"/api/jobs/{jid}").json()
                if j["status"] in ("done", "error"):
                    return j
                time.sleep(0.02)
        assert wait(c.post("/api/holder-setup", json={"device": DEV, "holder_id": "35mm"}).json()["id"])["status"] == "done"
        assert wait(c.post("/api/preview", json={"device": DEV, "dpi": 150, "holder_id": "35mm"}).json()["id"])["status"] == "done"
        wins = c.get("/api/holders").json()["35mm"]["windows"]
        assert len(wins) >= 2

        def img(**q):
            r = c.get("/api/overview.jpg", params=q)
            assert r.status_code == 200, r.text
            return np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"), np.float32)

        colour = img(mode="color_negative")
        mixed = img(mode="color_negative", modes="color_negative,bw_negative", holder_id="35mm")
        assert colour.shape == mixed.shape
        ov = c.get("/api/overview").json()
        area = ov["area"]
        s = colour.shape[1] / area["w"]
        w2 = wins[1]
        y0, y1 = int((w2["y"] - area["y"]) * s) + 4, int((w2["y"] + w2["h"] - area["y"]) * s) - 4
        x0, x1 = int((w2["x"] - area["x"]) * s) + 4, int((w2["x"] + w2["w"] - area["x"]) * s) - 4
        part = mixed[y0:y1, x0:x1]
        assert np.abs(part[..., 0] - part[..., 2]).max() <= 6  # slit 2 shown as B&W (grey, up to JPEG noise)
        assert np.abs(part - colour[y0:y1, x0:x1]).mean() > 1  # not as it was shown as colour
        found = c.post("/api/find-frames", json={"holder_id": "35mm", "film_types": ["color_negative", "bw_negative"]}).json()
        assert {p["window"] for p in found["pieces"]} >= {0, 1}
