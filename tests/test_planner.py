import numpy as np
import pytest

from negascan import planner
from negascan.models import Rect
from negascan.scanner.mock import MockBackend


def test_interpolate_even_spacing_and_endpoints():
    first = Rect(x=67.5, y=26, w=24, h=36)
    last = Rect(x=67.5, y=26 + 5 * 38, w=24, h=36)
    rects = planner.interpolate(first, last, 6)
    assert len(rects) == 6
    assert rects[0].y == pytest.approx(26)
    assert rects[-1].y == pytest.approx(216)
    ys = [r.y for r in rects]
    assert np.allclose(np.diff(ys), 38)
    assert all(r.w == 24 and r.h == 36 for r in rects)
    assert planner.pitch(first, last, 6) == pytest.approx(38)


def test_interpolate_diagonal_and_single():
    first = Rect(x=0, y=0, w=10, h=10)
    last = Rect(x=30, y=3, w=10, h=10)
    rects = planner.interpolate(first, last, 4)
    assert [round(r.x, 6) for r in rects] == [0, 10, 20, 30]
    assert [round(r.y, 6) for r in rects] == [0, 1, 2, 3]
    assert len(planner.interpolate(first, last, 1)) == 1


def test_split_keeps_frames():
    rects = planner.interpolate(Rect(x=0, y=0, w=24, h=36), Rect(x=0, y=190, w=24, h=36), 6)
    a, b = planner.split(rects, 4)
    assert len(a) == 4 and len(b) == 2
    assert b[0].y == rects[4].y
    with pytest.raises(ValueError):
        planner.split(rects, 0)


def test_snap_finds_real_frames_on_simulated_film():
    m = MockBackend(delay=0)
    area = Rect(x=0, y=0, w=216, h=297)
    img = m.render(area, 300, noise=False)
    # B&W strip: real frames at y = 30 + 38 i. Start from a plan that is off by about 1.5 mm.
    first = Rect(x=127.5, y=31.5, w=24, h=36)
    last = Rect(x=127.5, y=30 + 5 * 38 - 1.2, w=24, h=36)
    snapped = planner.snap(planner.interpolate(first, last, 6), img, area, 300)
    for i, r in enumerate(snapped):
        assert r.y == pytest.approx(30 + 38 * i, abs=0.25)
