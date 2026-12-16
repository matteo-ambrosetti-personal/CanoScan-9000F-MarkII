import time

import numpy as np
import pytest

from negascan import calibration, quality
from negascan.models import ProcessingParams, Rect
from negascan.processing import noise
from negascan.processing.pipeline import render
from negascan.processing.analysis import resolve
from negascan.processing.resample import resample
from negascan.processing.stack import align_and_average, find_shift, shift_image
from negascan.scanner.base import ScanRequest
from negascan.scanner.mock import MockBackend


ORDER_TIFF = ["medium", "high", "extra", "max", "ultra"]


def test_presets_and_estimate():
    assert quality.ORDER == ["low", "medium", "high", "extra", "max", "ultra"]
    hi = quality.PRESETS["high"]
    assert hi["scan_dpi"] == 4800 and hi["dpi"] == 2400
    assert quality.PRESETS["extra"]["passes"] == 2 and quality.PRESETS["extra"]["dpi"] == 4800
    assert quality.PRESETS["max"]["scan_dpi"] == 9600 and quality.PRESETS["max"]["dpi"] == 4800
    assert quality.PRESETS["ultra"]["scan_dpi"] == 9600 and quality.PRESETS["ultra"]["dpi"] == 9600
    assert all(quality.PRESETS[k]["depth"] == 16 for k in ORDER_TIFF)
    u = quality.estimate(36, 24, 9600, 9600, 1, "tiff16")
    assert u["pixels"] == [13606, 9071] and u["ram_gb"] > 1.5
    assert quality.output_bytes(36, 24, 9600, "tiff16") == pytest.approx(13606 * 9071 * 6, rel=0.01)
    # A measured scan rate replaces the guess.
    guess = quality.estimate(36, 24, 4800, 2400, 1, "tiff16")
    learned = quality.estimate(36, 24, 4800, 2400, 1, "tiff16", rates={"4800": 0.5})
    assert learned["scan_time_measured"] and not guess["scan_time_measured"]
    assert learned["scan_seconds"] == round(36 * 24 * 0.5 + 8)
    e = quality.estimate(36, 24, 4800, 2400, 1, "tiff16")
    assert e["pixels"] == [3402, 2268]
    assert e["print_cm_300"] == [28.8, 19.2]
    assert e["detail_pixels"] == [2409, 1606]  # limited by the scanner's ~1700 ppi
    assert e["noise_reduction_factor"] == 2.0
    assert quality.estimate(36, 24, 4800, 4800, 2, "tiff16")["noise_reduction_factor"] == pytest.approx(1.41, abs=0.01)


def test_align_and_average_reduces_noise():
    rng = np.random.default_rng(3)
    m = MockBackend(delay=0)
    clean = m.render(Rect(x=67.5, y=64, w=24, h=36), 300, noise=False)
    passes = []
    for dy, dx in [(0, 0), (0.6, -1.3), (-1.2, 0.4), (2.0, 1.5)]:
        shifted = shift_image(clean, dy, dx)
        noisy = shifted + rng.normal(0, 0.02, clean.shape).astype(np.float32)
        passes.append((np.clip(noisy, 0, 1) * 65535).astype(np.uint16))
    dy, dx = find_shift(passes[0], passes[1])
    assert abs(dy + 0.6) < 0.2 and abs(dx - 1.3) < 0.2
    avg, shifts = align_and_average(passes)
    core = (slice(20, -20), slice(20, -20))
    err1 = np.std(passes[0][core].astype(float) / 65535 - clean[core])
    err4 = np.std(avg[core].astype(float) / 65535 - clean[core])
    assert err4 < err1 * 0.65  # ~1/sqrt(4), allowing for interpolation


def test_oversampling_halves_noise():
    rng = np.random.default_rng(4)
    flat = np.full((400, 400, 3), 0.4, np.float32) + rng.normal(0, 0.02, (400, 400, 3)).astype(np.float32)
    raw = (flat * 65535).astype(np.uint16)
    half = resample(raw, 4800, 2400)
    assert half.shape == (200, 200, 3)
    assert np.std(half / 65535) == pytest.approx(np.std(raw / 65535) / 2, rel=0.1)
    third = resample(raw, 3600, 2400)
    assert third.shape[:2] == (267, 267)


def test_calibration_removes_column_pattern(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path))
    m = MockBackend(delay=0, column_pattern=0.03)
    dev = "mock:x"
    # The empty holder is in place: the strip crosses both slits and the plastic around them.
    bare = m.scan(ScanRequest(device=dev, area=Rect(x=50, y=120, w=120, h=8), dpi=600, purpose="calibration"))
    gains, info = calibration.build_gains(bare.image)
    assert 0.6 < info["lit_fraction"] < 0.9 and info["level"] > 0.5
    assert gains.min() >= 0.8 and gains.max() <= 1.25
    s = 600 / 25.4
    plastic = gains[int((110 - 50) * s) : int((112 - 50) * s)]  # between the slits
    assert np.all(plastic == 1.0)
    calibration.save(dev, 600, 50, gains, info)
    assert calibration.status(dev)[0]["dpi"] == 600
    area = Rect(x=67.5, y=64, w=24, h=36)
    raw = m.scan(ScanRequest(device=dev, area=area, dpi=600)).image
    fixed = calibration.apply(raw, area, 600, calibration.load(dev, 600))
    no_pattern = MockBackend(delay=0).scan(ScanRequest(device=dev, area=area, dpi=600)).image

    def col_pattern(img):
        f = img.astype(np.float32) / 65535
        hp = f - np.apply_along_axis(lambda r: np.convolve(r, np.ones(9) / 9, mode="same"), 1, f.mean(axis=2))[..., None]
        return float(np.std(hp.mean(axis=(0, 2))[10:-10]))

    baseline = col_pattern(no_pattern)  # the scene's own vertical structure
    assert col_pattern(raw) > 3 * baseline
    assert col_pattern(fixed) < 1.3 * baseline


def test_noise_check_tells_pattern_from_random():
    rng = np.random.default_rng(5)
    h, w = 300, 300
    base = np.full((h, w, 3), [0.30, 0.18, 0.10], np.float32)
    random_noise = base + rng.normal(0, 0.01, base.shape).astype(np.float32)
    r1 = noise.check((random_noise.clip(0, 1) * 65535).astype(np.uint16), ProcessingParams(), 600)
    assert r1["ok"] and r1["column_pattern"] < 1.3 and r1["row_pattern"] < 1.3
    assert any("Random sensor noise" in v for v in r1["verdict"])
    # Picture edges (bars, a horizon) are detail, not streaks.
    scene = random_noise.copy()
    scene[:, 100:120] *= 0.4
    scene[150:, :] *= 0.6
    r3 = noise.check((scene.clip(0, 1) * 65535).astype(np.uint16), ProcessingParams(), 600)
    assert r3["column_pattern"] < 1.3 and r3["row_pattern"] < 1.3, r3
    cols = 1 + rng.normal(0, 0.03, (1, w, 1)).astype(np.float32)
    pattern = random_noise * cols
    r2 = noise.check((pattern.clip(0, 1) * 65535).astype(np.uint16), ProcessingParams(), 600)
    assert r2["column_pattern"] > 2 and any("Calibrate" in v for v in r2["verdict"])
    # Grain and lamp texture make neighbouring pixels alike: still no streaks.
    # (The old single-patch test flagged real 9000F film scans as streaky.)
    k = np.ones(4, np.float32) / 4
    blobs = rng.normal(0, 0.16, (h, w)).astype(np.float32)  # about as strong as the noise once blurred
    for ax in (0, 1):
        blobs = np.apply_along_axis(lambda r: np.convolve(r, k, mode="same"), ax, blobs)
    grainy = random_noise * (1 + blobs[..., None])
    r4 = noise.check((grainy.clip(0, 1) * 65535).astype(np.uint16), ProcessingParams(), 600)
    assert r4["column_pattern"] < 1.3 and r4["row_pattern"] < 1.3, r4
    assert not any("Calibrate" in v for v in r4["verdict"])


def test_shadows_and_highlights():
    m = MockBackend(delay=0)
    raw = m.scan(ScanRequest(device="mock:x", area=Rect(x=67.5, y=64, w=24, h=36), dpi=150)).image
    p = ProcessingParams()
    res = resolve(raw, p)
    base = render(raw, p, res)
    lifted = render(raw, p.model_copy(update={"shadows": 1.0}), res)
    calmer = render(raw, p.model_copy(update={"highlights": 1.0}), res)
    dark = base < 0.3
    bright = base > 0.7
    assert lifted[dark].mean() > base[dark].mean()
    assert calmer[bright].mean() < base[bright].mean()
