"""Noise removal: scan passes until the measured noise is below a goal, and noise comparison exports."""
import json
import time

import numpy as np
import pytest

from negascan import quality
from negascan.processing.stack import NoiseMeter, PassAverager

RECT = {"x": 67.5, "y": 64, "w": 24, "h": 36}
DEV = "mock:canoscan9000f"


def wait(client, job_id, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.05)
    raise TimeoutError(job_id)


def scene(h, w, seed=1):
    """A smooth picture with the light levels of a colour negative (dense blue)."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    lum = 0.5 + 0.3 * np.sin(x / w * 5 + rng.uniform(0, 6)) * np.cos(y / h * 3)
    return (lum[..., None] * np.array([0.25, 0.15, 0.05], np.float32)).astype(np.float32)


def two_passes(base, rel, seed):
    rng = np.random.default_rng(seed)
    return [base * (1 + rng.normal(0, rel, base.shape)).astype(np.float32) for _ in range(2)]


def test_noise_meter_gives_the_same_figure_at_any_resolution():
    # One piece of film with the same noise per area: a 4800 dpi pixel covers a
    # quarter of a 2400 dpi pixel, so it is twice as noisy; a 1200 dpi pixel half as noisy.
    for dpi, per_pixel in [(1200, 0.01), (2400, 0.02), (4800, 0.04), (9600, 0.08)]:
        size = int(900 * dpi / 2400)
        a, b = two_passes(scene(size, size), per_pixel, seed=dpi)
        m = NoiseMeter(a, dpi)
        got = m.add(b, (0.0, 0.0))
        assert got is not None and len(m.patches) >= 20
        assert got == pytest.approx([0.02] * 3, rel=0.12), (dpi, got)
        assert m.after(4) == pytest.approx(0.01, rel=0.12)
        assert m.passes_for(0.01) in (4, 5)  # 2% / 1% = 2, squared, rounded up


def test_noise_meter_ignores_the_picture_and_a_moved_pass():
    rng = np.random.default_rng(4)
    texture = rng.normal(0, 1, (800, 800)).astype(np.float32)
    k = np.ones(6, np.float32) / 6
    for ax in (0, 1):  # soft detail, like a picture, for the passes to be lined up on
        texture = np.apply_along_axis(lambda r: np.convolve(r, k, mode="same"), ax, texture)
    base = scene(800, 800) * (1 + texture[..., None])
    a, b = two_passes(base, 0.03, seed=3)
    # The carriage stops 3 lines lower and 2 columns to the left on the second pass.
    moved = np.roll(b, (3, -2), axis=(0, 1))
    avg = PassAverager()
    avg.add((a.clip(0, 1) * 65535).astype(np.uint16))
    m = NoiseMeter((a.clip(0, 1) * 65535).astype(np.uint16), 2400)
    shift = avg.shift_of((moved.clip(0, 1) * 65535).astype(np.uint16))
    assert shift == pytest.approx((-3, 2), abs=0.3)
    got = m.add((moved.clip(0, 1) * 65535).astype(np.uint16), shift)
    assert got.max() == pytest.approx(0.03, rel=0.15)


def test_expected_passes_and_estimate():
    # The 9000F's colour negatives: about 3.4% noise per pass in blue.
    assert quality.expected_passes(0.017, 6, 1, 0.034) == (2, 6, 4)
    assert quality.expected_passes(0.017, 6, 1, None) == (2, 6, None)
    assert quality.expected_passes(0.001, 6, 1, 0.034) == (2, 6, 6)  # capped
    assert quality.expected_passes(None, None, 3) == (3, 3, 3)  # off: the quality's passes
    e = quality.estimate(36, 24, 4800, 4800, 1, "tiff16", noise_target=0.017, max_passes=6, pass_noise=0.034)
    assert e["passes"] == 4 and e["passes_range"] == [2, 6] and e["noise_left_pct"] == pytest.approx(1.7)
    assert e["noise_reduction_factor"] == 2.0
    assert list(quality.NOISE_LEVELS) == quality.NOISE_ORDER
    goals = [quality.NOISE_LEVELS[k]["target"] for k in quality.NOISE_ORDER[1:]]
    assert goals == sorted(goals, reverse=True)  # each level asks for less noise


def _client(tmp_path, monkeypatch, backend):
    from fastapi.testclient import TestClient

    from negascan.app import create_app
    from negascan.scanner import MultiBackend

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    return TestClient(create_app(MultiBackend([backend])))


def _export(c, out, frame, **job):
    body = {"device": DEV, "output_dir": str(out), "roll": "R1", "save_sidecar": True, "format": "tiff16",
            "filename_template": "{roll}_{frame_no}", "dpi": 600, "frames": [
                {"id": "a", "label": "F1", "strip": 1, "index": 1, "rect": RECT, "params": {}, "frame_no": "01", **frame}],
            **job}
    return wait(c, c.post("/api/jobs", json=body).json()["id"])


def test_noise_removal_scans_until_the_goal(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0, pass_noise=0.004)) as c:
        cfg = c.get("/api/config").json()
        assert cfg["noise_order"][0] == "off" and cfg["max_passes"] == quality.MAX_PASSES
        # An easy goal: two passes are enough (the fewest that can measure noise).
        job = _export(c, tmp_path / "easy", {}, noise_target=0.5, max_passes=8, noise="light")
        it = job["items"][0]
        assert job["status"] == "done" and it["passes"] == 2 and it["noise_reached"], it
        # One pass's noise, measured: a goal half of it needs 4 passes.
        single = max(it["pass_noise"])
        job = _export(c, tmp_path / "mid", {}, noise_target=single / 2 * 1.05, max_passes=8, noise="medium",
                      filename_template="{roll}_{frame_no}_{noise}")
        it = job["items"][0]
        assert job["status"] == "done" and it["noise_reached"] and 3 <= it["passes"] <= 6, it
        side = json.loads((tmp_path / "mid" / "settings" / "R1_01_medium.json").read_text())
        log = side["scanner_notes"]["noise"]["log"]
        assert side["passes"] == it["passes"] and side["noise_removal"] == "medium"
        used = [e.get("measured", e.get("noise_left")) for e in log]  # what the stop rule (and the chart) uses
        assert used[-1] <= side["scanner_notes"]["noise"]["target"] < used[-2]
        # An impossible goal stops at the most passes allowed, and says so.
        job = _export(c, tmp_path / "hard", {}, noise_target=1e-5, max_passes=3)
        it = job["items"][0]
        assert it["passes"] == 3 and it["noise_reached"] is False
        # The estimate now expects passes from the noise just measured.
        est = c.post("/api/quality/estimate", json={"scan_dpi": 600, "dpi": 600, "noise_target": single / 2,
                                                    "max_passes": 8}).json()
        assert est["pass_noise_pct"] is not None and 3 <= est["passes"] <= 6


def test_a_bad_pass_is_dropped(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    class Flicker(MockBackend):
        """The lamp flickers on the fourth scan: that pass is far noisier than the rest."""

        def __init__(self, **kw):
            super().__init__(**kw)
            self.calls = 0

        def scan(self, req):
            r = super().scan(req)
            if req.purpose == "scan":
                self.calls += 1
                if self.calls == 4:
                    noisy = r.image.astype(np.float32) * (1 + np.random.default_rng(9).normal(0, 0.3, r.image.shape))
                    r.image = np.clip(noisy, 0, 65535).astype(np.uint16)
            return r

    with _client(tmp_path, monkeypatch, Flicker(delay=0, pass_noise=0.004)) as c:
        job = _export(c, tmp_path / "o", {}, noise_target=1e-5, max_passes=5)
        side = json.loads((tmp_path / "o" / "settings" / "R1_01.json").read_text())
        nz = side["scanner_notes"]["noise"]
        assert job["items"][0]["passes"] == 5 and nz["scans"] == 6 and nz["rejected"] == 1
        assert any(e.get("rejected") and e["pass"] == 4 for e in nz["log"])


def test_noise_comparison_saves_one_file_per_pass_count(tmp_path, monkeypatch):
    import tifffile

    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0, pass_noise=0.004)) as c:
        out = tmp_path / "cmp"
        job = _export(c, out, {"save_passes": [4, 1, 2], "dpi": 600, "scan_dpi": 600})
        it = job["items"][0]
        assert job["status"] == "done", job
        names = sorted(p.name for p in out.glob("*.tif"))
        assert names == ["R1_01_1pass.tif", "R1_01_2passes.tif", "R1_01_4passes.tif"]
        cmp = {e["passes"]: e["noise_left"] for e in it["compare"]}
        assert sorted(cmp) == [1, 2, 4]
        assert cmp[1] == pytest.approx(2 * cmp[4], rel=0.01) and cmp[2] == pytest.approx(cmp[1] / 2 ** 0.5, rel=0.01)
        # The saved pictures really are cleaner. This measure also counts the simulated
        # picture's own fine texture, which passes don't remove, so 4 passes give about
        # 0.75x (not 0.5x) of 1 pass here. (Bilinear alignment once gave 0.65x: it found
        # ~0.3 px shifts on passes that hadn't moved and blurred them, which looked like less grain.)
        def grain(path):
            img = tifffile.imread(path).astype(np.float32) / 65535
            core = img[100:-100, 100:-100]
            return float(np.std(np.diff(core, axis=1)))

        g1, g2, g4 = (grain(out / n) for n in names)
        assert g4 < g2 < g1 and g4 < 0.8 * g1
        side = json.loads((out / "settings" / "R1_01_4passes.json").read_text())
        # The mock's carriage doesn't move between passes: the alignment must say so.
        assert all(abs(v) < 0.05 for s in side["scanner_notes"]["pass_shifts_px"] for v in s)
        side = json.loads((out / "settings" / "R1_01_2passes.json").read_text())
        assert side["passes"] == 2


def test_odd_even_measure_follows_the_real_noise():
    # The picture's own texture is the same in every pass and must not count: the
    # odd/even measure follows the true random noise of the average, pass by pass.
    rng = np.random.default_rng(12)
    base = scene(600, 600) * (1 + 0.05 * np.sin(np.arange(600) / 9))[None, :, None]
    m = NoiseMeter(base * (1 + rng.normal(0, 0.03, base.shape)).astype(np.float32), 2400)
    for n in range(2, 9):
        img = base * (1 + rng.normal(0, 0.03, base.shape)).astype(np.float32)
        m.add(img, (0.0, 0.0))
        m.add_pass(img, (0.0, 0.0), n)
        assert m.measured() == pytest.approx(0.03 / np.sqrt(n), rel=0.1), n


def test_noise_log_and_pictures_after_each_pass(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    with _client(tmp_path, monkeypatch, MockBackend(delay=0, pass_noise=0.004)) as c:
        job = _export(c, tmp_path / "o", {}, noise_target=1e-5, max_passes=4, noise="max")
        it = job["items"][0]
        log = [e for e in it["noise_log"] if not e.get("rejected")]
        assert [e["pass"] for e in log] == [1, 2, 3, 4] and "measured" not in log[0]
        measured = [e["measured"] for e in log[1:]]
        assert measured == sorted(measured, reverse=True)  # falls pass by pass
        assert measured[-1] == pytest.approx(measured[0] / np.sqrt(2), rel=0.25)  # 4 vs 2 passes
        assert it["noise_goal"] == 1e-5 and it["max_passes"] == 4 and it["crops"] == [1, 2, 3, 4]
        r = c.get(f"/api/jobs/{job['id']}/passes/a/3.jpg")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
        assert c.get(f"/api/jobs/{job['id']}/passes/a/9.jpg").status_code == 404
        # A single pass has nothing to compare: no log, no extra work.
        one = _export(c, tmp_path / "p", {})["items"][0]
        assert "noise_log" not in one and one["passes"] == 1


def test_matrix_saves_each_quality_at_each_noise_level(tmp_path, monkeypatch):
    from negascan.scanner.mock import MockBackend

    levels = [{"name": "off", "target": None}, {"name": "light", "target": 5.0, "max_passes": 3},  # met at 2 passes
              {"name": "max", "target": 1e-5, "max_passes": 4}]
    with _client(tmp_path, monkeypatch, MockBackend(delay=0, pass_noise=0.004)) as c:
        out = tmp_path / "m"
        body = {"device": DEV, "output_dir": str(out), "roll": "R1", "format": "png", "filename_template": "{roll}_{frame_no}",
                "dpi": 300, "frames": [
                    {"id": f"a~m~{q}", "label": f"F1 {q}", "strip": 1, "index": 1, "rect": RECT, "params": {}, "frame_no": "01",
                     "dpi": d, "scan_dpi": d, "passes": 1, "noise_target": 0, "quality": q, "save_levels": levels, "format": "png"}
                    for q, d in (("low", 300), ("medium", 600))]}
        job = wait(c, c.post("/api/jobs", json=body).json()["id"])
        assert job["status"] == "done", job
        names = sorted(p.name for p in out.glob("*.png"))
        assert names == [f"R1_01_{q}_{n}.png" for q in ("low", "medium") for n in ("light", "max", "off")]
        for it in job["items"]:
            cells = {m["level"]: m for m in it["matrix"]}
            assert cells["off"]["passes"] == 1 and cells["light"]["passes"] == 2 and cells["max"]["passes"] == 4
            assert cells["off"]["noise_left"] > cells["light"]["noise_left"] > cells["max"]["noise_left"]
        sheet = job["result"]["matrix_sheet"]
        assert sheet.endswith("_matrix.jpg") and (out / sheet.split("/")[-1]).stat().st_size > 10_000
