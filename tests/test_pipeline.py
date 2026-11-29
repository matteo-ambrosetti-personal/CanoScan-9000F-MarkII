import numpy as np

from negascan.models import ProcessingParams, Rect
from negascan.processing.analysis import film_base_from_gaps, resolve
from negascan.processing.pipeline import render
from negascan.scanner.mock import COLOR_BASE, LIGHT, MockBackend
from negascan.scanner.base import ScanRequest


def _frame(m, rect, dpi=300):
    return m.scan(ScanRequest(device="mock:x", area=rect, dpi=dpi)).image


def test_film_base_from_gaps_matches_orange_mask():
    m = MockBackend(delay=0)
    area = Rect(x=0, y=0, w=216, h=297)
    ov = m.render(area, 150)
    rects = [Rect(x=67.5, y=26 + 38 * i, w=24, h=36) for i in range(4)]
    base = film_base_from_gaps((ov * 65535).astype(np.uint16), area, 150, rects)
    assert np.allclose(base, COLOR_BASE * LIGHT, atol=0.01)


def test_colour_negative_inverts_to_scene():
    m = MockBackend(delay=0)
    rect = Rect(x=67.5, y=64, w=24, h=36)
    raw = _frame(m, rect)
    p = ProcessingParams(film_type="color_negative", rotate=90)
    out = render(raw, p, resolve(raw, p, COLOR_BASE * LIGHT), out_dtype=np.float32)
    assert out.shape[1] > out.shape[0]  # rotated to landscape
    h, w = out.shape[:2]
    sky = out[int(h * 0.1), int(w * 0.1)]
    ground = out[int(h * 0.7), int(w * 0.5)]
    assert sky[2] > sky[0] and sky.mean() > 0.5  # blue and bright
    assert ground[1] > ground[2] and ground.mean() < sky.mean()  # greenish and darker
    # Grey ramp patches come out neutral: orange mask removed.
    ramp = out[int(h * 0.86), int(w * 0.9)]
    assert np.ptp(ramp) < 0.08


def test_bw_and_slide_paths():
    m = MockBackend(delay=0)
    raw = _frame(m, Rect(x=127.5, y=68, w=24, h=36))
    p = ProcessingParams(film_type="bw_negative")
    out = render(raw, p, resolve(raw, p), out_dtype=np.uint8)
    assert np.array_equal(out[..., 0], out[..., 1])
    assert out.max() > 200 and out.min() < 40

    ms = MockBackend(holder="slides", delay=0)
    raw = _frame(ms, Rect(x=96, y=27, w=24, h=36))
    p = ProcessingParams(film_type="slide")
    out = render(raw, p, resolve(raw, p), out_dtype=np.uint8)
    assert out.mean() > 60
    sky = out[int(out.shape[0] * 0.5), int(out.shape[1] * 0.1)]  # unrotated: sky is on the left
    assert sky[2] > sky[0]


def test_adjustments_move_in_the_right_direction():
    m = MockBackend(delay=0)
    raw = _frame(m, Rect(x=67.5, y=64, w=24, h=36), dpi=150)
    base = ProcessingParams()
    res = resolve(raw, base, COLOR_BASE * LIGHT)
    ref = render(raw, base, res).mean(axis=(0, 1))
    brighter = render(raw, base.model_copy(update={"exposure": 1.0}), res).mean(axis=(0, 1))
    warmer = render(raw, base.model_copy(update={"temperature": 0.6}), res).mean(axis=(0, 1))
    grey = render(raw, base.model_copy(update={"output": "bw"}), res)
    assert brighter.mean() > ref.mean()
    assert warmer[0] - warmer[2] > ref[0] - ref[2]
    assert np.allclose(grey[..., 0], grey[..., 2])
    inset = render(raw, base.model_copy(update={"crop_inset": 10}), res)
    assert inset.shape[0] < render(raw, base, res).shape[0]


def test_chunked_render_matches_single_pass():
    from negascan.processing import pipeline

    m = MockBackend(delay=0)
    raw = _frame(m, Rect(x=67.5, y=64, w=24, h=36), dpi=600)
    p = ProcessingParams(sharpen=1.0)
    res = resolve(raw, p)
    old = pipeline.CHUNK_ROWS
    try:
        pipeline.CHUNK_ROWS = 100
        a = render(raw, p, res)
        pipeline.CHUNK_ROWS = 10_000
        b = render(raw, p, res)
    finally:
        pipeline.CHUNK_ROWS = old
    assert np.allclose(a, b, atol=1e-5)


def test_dark_scan_with_dead_columns_is_not_black():
    """Real 9000F report: a dark raw scan with zero-valued columns exported black,
    because the zeros set the white point (levels_high hit the 5.0 clamp)."""
    m = MockBackend(delay=0)
    rect = Rect(x=67.5, y=64, w=24, h=36)
    raw = _frame(m, rect).astype(np.float32) * 0.03  # very dark exposure
    raw[:, ::7] = 0  # dead / empty columns
    raw[:, -40:] = 0  # holder edge inside the frame
    raw = raw.astype(np.uint16)
    p = ProcessingParams(film_type="color_negative")
    res = resolve(raw, p)
    assert float(res.high.max()) < 4.0, res.as_dict()
    out = render(raw, p, res, out_dtype=np.float32)
    valid = out[:, : out.shape[1] - 60]
    assert 0.2 < float(valid.mean()) < 0.8


def test_implausible_film_base_is_ignored():
    m = MockBackend(delay=0)
    raw = _frame(m, Rect(x=67.5, y=64, w=24, h=36))
    p = ProcessingParams(film_base=[0.008, 0.008, 0.0087])  # holder plastic, not film
    res = resolve(raw, p)
    assert res.film_base is None
    assert 0.2 < float(render(raw, p, res).mean()) < 0.8


def test_noise_reduction_removes_colour_noise_and_dots_but_keeps_edges():
    from negascan.processing.pipeline import denoise, despeckle, noise_radii

    rng = np.random.default_rng(1)
    h, w = 120, 160
    sky = np.zeros((h, w, 3), np.float32) + np.array([0.2, 0.3, 0.6], np.float32)
    sky[:, w // 2 :] = [0.8, 0.8, 0.7]  # a hard edge
    noisy = sky + rng.normal(0, 0.03, sky.shape).astype(np.float32)
    dots = rng.integers(0, h * w, 40)
    noisy.reshape(-1, 3)[dots] = [1.0, 0.1, 0.9]  # coloured specks
    noisy = noisy.clip(0, 1)
    p = ProcessingParams(denoise_chroma=0.5)
    rc, rl = noise_radii(p, 2400)
    clean = denoise(despeckle(noisy), p, rc, rl)

    def chroma_var(img):
        y = img @ np.array([0.299, 0.587, 0.114], np.float32)
        return float(np.var(img[10:-10, 10 : w // 2 - 10, 2] - y[10:-10, 10 : w // 2 - 10]))

    assert chroma_var(clean) < chroma_var(noisy) / 3
    assert np.abs(clean.reshape(-1, 3)[dots] - [1.0, 0.1, 0.9]).max(axis=1).min() > 0.3  # dots gone
    # Luminance across the edge stays sharp: a 2-pixel transition.
    lum = clean @ np.array([0.299, 0.587, 0.114], np.float32)
    row = lum[h // 2]
    assert row[w // 2 + 1] - row[w // 2 - 2] > 0.4
