"""Simulated film scanner.

Renders a procedural film holder (holder plastic, light window, film
strips with sprocket holes, frame gaps and an orange mask) at any area and
resolution, so the whole application can be used and tested without the
real hardware. Images are consistent across resolutions, like a real
scanner.
"""
from __future__ import annotations

import time
import zlib
from dataclasses import dataclass

import numpy as np

from ..models import Capabilities, Device, Rect, SourceInfo
from .base import ScanCancelled, ScanRequest, ScanResult, ScannerError, to_uint16

AREA_W = 216.0
AREA_H = 297.0
HOLDER_T = 0.008  # holder plastic transmission
LIGHT = 0.96  # direct light level reaching the sensor

COLOR_BASE = np.array([0.82, 0.52, 0.30], dtype=np.float32)  # orange mask
BW_BASE = np.array([0.72, 0.72, 0.70], dtype=np.float32)


@dataclass
class _Strip:
    x: float
    y: float
    w: float
    h: float
    kind: str  # color | bw | slide
    sprockets: bool = True


@dataclass
class _Frame:
    rect: Rect
    kind: str
    seed: int


def _layout(holder: str):
    """Return (windows, strips, frames, mounts) for the simulated holder."""
    windows: list[Rect] = []
    strips: list[_Strip] = []
    frames: list[_Frame] = []
    mounts: list[Rect] = []
    if holder == "35mm":
        windows = [Rect(x=55, y=15, w=49, h=250), Rect(x=115, y=15, w=49, h=250)]
        # Strip A: colour, cut after frame 4 (the second piece sits 5mm further down).
        strips.append(_Strip(62, 20, 35, 158, "color"))
        strips.append(_Strip(62, 181, 35, 78, "color"))
        ys = [26 + i * 38 for i in range(4)] + [26 + i * 38 + 5 for i in range(4, 6)]
        for i, y in enumerate(ys):
            frames.append(_Frame(Rect(x=67.5, y=y, w=24, h=36), "color", i))
        # Strip B: black and white, one piece of 6.
        strips.append(_Strip(122, 24, 35, 234, "bw"))
        for i in range(6):
            frames.append(_Frame(Rect(x=127.5, y=30 + i * 38, w=24, h=36), "bw", 10 + i))
    elif holder == "120":
        windows = [Rect(x=35, y=15, w=73, h=230)]
        strips.append(_Strip(40, 22, 63, 190, "color", sprockets=False))
        for i in range(3):
            frames.append(_Frame(Rect(x=43.5, y=30 + i * 60, w=56, h=56), "color", 20 + i))
    elif holder == "slides":
        windows = []
        for i in range(4):
            cy = 45 + i * 52
            mounts.append(Rect(x=83, y=cy - 25, w=50, h=50))
            frames.append(_Frame(Rect(x=96, y=cy - 18, w=24, h=36), "slide", 30 + i))
    else:
        raise ValueError(f"unknown mock holder {holder!r}")
    return windows, strips, frames, mounts


def _scene(s: np.ndarray, t: np.ndarray, seed: int) -> np.ndarray:
    """Linear RGB scene radiance in 0..1 for landscape coordinates s (0..1 left to right), t (0..1 top down)."""
    rng = np.random.default_rng(seed)
    hue = rng.uniform(-0.15, 0.15, 3).astype(np.float32)
    sun_x = 0.25 + 0.5 * rng.uniform()
    horizon = 0.58 + 0.06 * np.sin(7 * s + seed) + 0.03 * np.sin(23 * s + 2 * seed)
    img = np.empty(s.shape + (3,), dtype=np.float32)
    sky = np.stack([0.25 + 0.2 * t, 0.42 + 0.15 * t, 0.85 - 0.1 * t], -1)
    ground = np.stack(
        [0.16 + 0.06 * np.sin(40 * s) ** 2, 0.28 + 0.1 * np.sin(31 * s * t), 0.08 + 0.02 * s], -1
    )
    ground *= (0.5 + 0.8 * (t - 0.5)).clip(0.3, 1.2)[..., None]
    is_sky = (t < horizon)[..., None]
    img[:] = np.where(is_sky, sky, ground)
    sun = ((s - sun_x) * 1.5) ** 2 + (t - 0.22) ** 2 < 0.07**2
    img[sun] = [1.0, 0.92, 0.7]
    # Colour patches and a grey ramp along the bottom.
    patches = [
        (0.75, 0.12, 0.10),
        (0.12, 0.55, 0.15),
        (0.10, 0.15, 0.65),
        (0.85, 0.75, 0.12),
        (0.70, 0.15, 0.60),
        (0.12, 0.60, 0.70),
    ]
    band = (t > 0.8) & (t < 0.93)
    for k, col in enumerate(patches):
        m = band & (s > 0.05 + k * 0.105) & (s < 0.14 + k * 0.105)
        img[m] = col
    ramp = band & (s > 0.7) & (s < 0.95)
    if ramp.any():
        g = ((s[ramp] - 0.7) / 0.25 * 7).astype(int) / 7.0
        img[ramp] = (0.01 + 0.89 * g ** 2.2)[:, None]
    img *= 1 + hue
    return img.clip(0.004, 1.0)


class MockBackend:
    name = "mock"

    def __init__(
        self,
        holder: str = "35mm",
        delay: float = 1.0,
        tpu_height: float | None = None,
        pass_noise: float = 0.0,
        column_pattern: float = 0.0,
        max_dpi: int = 9600,
        lamp_level: float = 0.8,
    ):
        self.holder = holder
        # The film unit's top resolution (9600 like the real 9000F Mark II;
        # lower values simulate a driver that offers less).
        self.max_dpi = max_dpi
        # Bare lamp through the empty holder (above 1.0 the sensor clips, like the real one can).
        self.lamp_level = lamp_level
        self.delay = delay
        # Realism knobs (the app turns them on, tests set them explicitly):
        # random noise that differs on every pass, and a fixed per-column gain
        # like the uncalibrated CCD of the real scanner.
        self.pass_noise = pass_noise
        self.column_pattern = column_pattern
        # Simulate a scanner that stops short of the requested height (like the
        # 9000F's film unit): lines below this y (mm) are not delivered.
        self.tpu_height = tpu_height
        self._layout = _layout(holder)

    def list_devices(self) -> list[Device]:
        return [
            Device(
                id="mock:canoscan9000f",
                vendor="Simulator",
                model=f"CanoScan 9000F Mark II (simulated, {self.holder} holder)",
                type="film scanner",
                backend="mock",
            )
        ]

    def capabilities(self, device: str) -> Capabilities:
        area = Rect(x=0, y=0, w=AREA_W, h=AREA_H)
        return Capabilities(
            device=device,
            sources=[
                SourceInfo(name="Flatbed", area_mm=area, is_film=False),
                SourceInfo(name="Transparency Unit", area_mm=area, is_film=True),
            ],
            film_source="Transparency Unit",
            modes=["Color", "Gray", "48 bits color", "16 bits gray"],
            color_mode="48 bits color",
            gray_mode="16 bits gray",
            color_mode_8="Color",
            gray_mode_8="Gray",
            resolutions=[d for d in (75, 150, 300, 600, 1200, 2400, 4800, 9600) if d <= self.max_dpi],
            max_optical_dpi=self.max_dpi,
        )

    # -- rendering -----------------------------------------------------
    def column_gains(self, area: Rect, dpi: int, w: int) -> np.ndarray:
        """Fixed gain per sensor column (absolute position at this dpi)."""
        s = dpi / 25.4
        start = int(round(area.x * s))
        rng = np.random.default_rng(1000 + dpi)
        full = 1 + rng.normal(0, self.column_pattern, (int(AREA_W * s) + 2, 3)).astype(np.float32)
        idx = np.clip(np.arange(start, start + w), 0, full.shape[0] - 1)
        return full[idx]

    def render(self, area: Rect, dpi: int, color: bool = True, noise: bool = True, bare: bool = False,
               empty: bool = False) -> np.ndarray:
        """``bare``: the film unit with nothing on it; ``empty``: the holder in place, no film."""
        s = dpi / 25.4
        w = max(1, int(round(area.w * s)))
        h = max(1, int(round(area.h * s)))
        xs = (area.x + (np.arange(w, dtype=np.float32) + 0.5) / s).astype(np.float32)
        ys = (area.y + (np.arange(h, dtype=np.float32) + 0.5) / s).astype(np.float32)
        img = np.full((h, w, 3), 0.8 if bare else HOLDER_T, dtype=np.float32)
        windows, strips, frames, mounts = ([], [], [], []) if bare else self._layout
        if empty:
            # Empty holder: lit openings (the slide slots for the slide holder), no film.
            openings = list(windows) + [Rect(x=f.rect.x - 1, y=f.rect.y - 1, w=f.rect.w + 2, h=f.rect.h + 2)
                                        for f in frames if f.kind == "slide"]
            windows, strips, frames, mounts = openings, [], [], []

        def sl(r_x0, r_y0, r_x1, r_y1):
            cx = slice(int(np.searchsorted(xs, r_x0)), int(np.searchsorted(xs, r_x1)))
            cy = slice(int(np.searchsorted(ys, r_y0)), int(np.searchsorted(ys, r_y1)))
            return cy, cx

        for win in windows:
            img[sl(win.x, win.y, win.x + win.w, win.y + win.h)] = self.lamp_level if empty else LIGHT
        for m in mounts:
            img[sl(m.x, m.y, m.x + m.w, m.y + m.h)] = 0.02
        for st in strips:
            base = COLOR_BASE if st.kind == "color" else BW_BASE
            img[sl(st.x, st.y, st.x + st.w, st.y + st.h)] = base * LIGHT
            if st.sprockets:
                for hx in (st.x + 1.2, st.x + st.w - 3.2):
                    y = st.y + 1.0
                    while y + 2.8 < st.y + st.h:
                        img[sl(hx, y, hx + 2.0, y + 2.8)] = LIGHT
                        y += 4.75
        for fr in frames:
            r = fr.rect
            cy, cx = sl(r.x, r.y, r.x + r.w, r.y + r.h)
            if cy.stop <= cy.start or cx.stop <= cx.start:
                continue
            u = (xs[cx] - r.x) / r.w
            v = (ys[cy] - r.y) / r.h
            U, V = np.meshgrid(u, v)
            if r.h >= r.w:  # portrait in the holder: landscape scene rotated
                scene = _scene(1 - V, U, fr.seed)
            else:
                scene = _scene(U, V, fr.seed)
            if fr.kind == "slide":
                img[cy, cx] = scene * 0.9 * LIGHT
                continue
            if fr.kind == "bw":
                lum = scene @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
                scene = np.repeat(lum[..., None], 3, -1)
                base = BW_BASE
                slope = np.array([0.45, 0.45, 0.45], dtype=np.float32)
            else:
                base = COLOR_BASE
                slope = np.array([0.42, 0.45, 0.50], dtype=np.float32)
            density = (slope * (np.log10(scene) + 2.4)).clip(0, None)
            img[cy, cx] = base * LIGHT * 10.0 ** (-density)
        if noise:
            seed = zlib.crc32(f"{area.x:.2f},{area.y:.2f},{dpi}".encode())
            rng = np.random.default_rng(seed)
            img *= 1 + rng.normal(0, 0.006, img.shape).astype(np.float32)
        if self.pass_noise:
            img += np.random.default_rng().normal(0, self.pass_noise, img.shape).astype(np.float32)
        if self.column_pattern:
            img *= self.column_gains(area, dpi, w)[None, :, :]
        img = img.clip(0, 1)
        if not color:
            img = img @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        return img

    def scan(self, req: ScanRequest) -> ScanResult:
        if req.dpi <= 0 or req.dpi > self.max_dpi:
            raise ScannerError(f"invalid resolution {req.dpi} (this scanner goes up to {self.max_dpi} dpi)")
        steps = 10
        for i in range(steps):
            if req.cancel.is_set():
                raise ScanCancelled()
            if req.progress:
                req.progress(i / steps)
            if self.delay:
                time.sleep(self.delay / steps)
        area = req.area
        if self.tpu_height is not None and area.y + area.h > self.tpu_height:
            area = Rect(x=area.x, y=area.y, w=area.w, h=max(0.5, self.tpu_height - area.y))
        img = self.render(area, req.dpi, color=req.color, empty=req.purpose in ("calibration", "holder_setup"))
        out = to_uint16(img)
        if req.depth == 8:
            out = (out >> 8).astype(np.uint16) * 257
        if req.progress:
            req.progress(1.0)
        return ScanResult(image=out, dpi=req.dpi, area=req.area,
                          notes={"bits": 8 if req.depth == 8 else 16, "simulated": True})
