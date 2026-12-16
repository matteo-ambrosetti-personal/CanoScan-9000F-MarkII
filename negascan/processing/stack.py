"""Multi-pass scanning: align several scans of the same frame and average them.

Random sensor noise falls by about sqrt(N) with N passes. The scanner's
carriage does not return to exactly the same place, so passes are aligned
first (phase correlation, then gradient least squares to ~0.01 px) and
shifted with a Lanczos-3 (windowed sinc) filter, which keeps the detail a
bilinear shift by a fraction of a pixel would soften.
"""
from __future__ import annotations

import numpy as np

from .definition import refine_shift, shift_sharp

LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def _lum(img: np.ndarray) -> np.ndarray:
    f = img.astype(np.float32)
    return f @ LUMA if f.ndim == 3 else f


def _centre(a: np.ndarray, size: int = 1024) -> np.ndarray:
    h, w = a.shape[:2]
    sh, sw = min(h, size), min(w, size)
    y0, x0 = (h - sh) // 2, (w - sw) // 2
    return a[y0 : y0 + sh, x0 : x0 + sw]


def find_shift(ref: np.ndarray, img: np.ndarray) -> tuple[float, float]:
    """(dy, dx) to apply to ``img`` so that it lines up with ``ref``."""
    a = _centre(_lum(ref))
    b = _centre(_lum(img))
    a = a - a.mean()
    b = b - b.mean()
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1])).astype(np.float32)
    fa = np.fft.fft2(a * win)
    fb = np.fft.fft2(b * win)
    cross = fa * np.conj(fb)
    cross /= np.abs(cross) + 1e-9
    corr = np.fft.ifft2(cross).real
    py, px = np.unravel_index(int(np.argmax(corr)), corr.shape)

    def sub(c_m, c_0, c_p):
        # Sub-pixel peak of a phase-correlation surface (Foroosh et al. 2002):
        # the peak is sinc-shaped, so use the ratio to the larger neighbour.
        if c_p >= c_m:
            return c_p / (c_p + c_0) if (c_p + c_0) > 1e-12 else 0.0
        return -c_m / (c_m + c_0) if (c_m + c_0) > 1e-12 else 0.0

    h, w = corr.shape
    dy = py + sub(corr[(py - 1) % h, px], corr[py, px], corr[(py + 1) % h, px])
    dx = px + sub(corr[py, (px - 1) % w], corr[py, px], corr[py, (px + 1) % w])
    if dy > h / 2:
        dy -= h
    if dx > w / 2:
        dx -= w
    return float(dy), float(dx)


def exact_shift(ref: np.ndarray, img: np.ndarray) -> tuple[float, float]:
    """Like :func:`find_shift`, made exact: phase correlation finds the shift
    to within a pixel or so (its sub-pixel peak can be ~1 px off on real
    scans), then least squares on the image gradients settles it."""
    dy, dx = find_shift(ref, img)
    if abs(dy) > 50 or abs(dx) > 50:
        return dy, dx
    ry, rx = refine_shift(_centre(_lum(ref)), _centre(_lum(img)), dy, dx)
    if abs(ry - dy) > 1.5 or abs(rx - dx) > 1.5:  # didn't settle: keep the first answer
        return dy, dx
    return ry, rx


def shift_image(img: np.ndarray, dy: float, dx: float) -> np.ndarray:
    """Shift by a fractional number of pixels (bilinear), edges repeated."""
    f = img.astype(np.float32)
    iy, ix = int(np.floor(dy)), int(np.floor(dx))
    fy, fx = dy - iy, dx - ix
    pad = ((abs(iy) + 2, abs(iy) + 2), (abs(ix) + 2, abs(ix) + 2)) + ((0, 0),) * (f.ndim - 2)
    p = np.pad(f, pad, mode="edge")
    h, w = f.shape[:2]
    oy, ox = abs(iy) + 2 - iy, abs(ix) + 2 - ix

    def at(sy, sx):
        return p[oy - sy : oy - sy + h, ox - sx : ox - sx + w]

    return (
        at(0, 0) * (1 - fy) * (1 - fx)
        + at(1, 0) * fy * (1 - fx)
        + at(0, 1) * (1 - fy) * fx
        + at(1, 1) * fy * fx
    )


class PassAverager:
    """Average passes one at a time, so only the running sum is kept in memory.

    The first pass is the reference; later passes are aligned to a central
    crop of it and added channel by channel (a 9600 dpi 35mm frame is
    740 MB per pass, so no list of passes and no full float copy per pass).
    """

    def __init__(self):
        self.acc: np.ndarray | None = None
        self.ref_crop: np.ndarray | None = None
        self.n = 0
        self.dtype = np.uint16
        self.shifts: list[tuple[float, float]] = []

    def shift_of(self, img: np.ndarray) -> tuple[float, float]:
        """(dy, dx) that lines ``img`` up with the first pass."""
        assert self.acc is not None and self.ref_crop is not None
        h = min(self.acc.shape[0], img.shape[0])
        w = min(self.acc.shape[1], img.shape[1])
        dy, dx = _shift_to(self.ref_crop, img[:h, :w], h, w)
        if abs(dy) > 50 or abs(dx) > 50:  # not the same picture: don't smear it in
            return 0.0, 0.0
        return dy, dx

    def add(self, img: np.ndarray, shift: tuple[float, float] | None = None) -> None:
        if self.acc is None:
            self.dtype = img.dtype
            self.acc = img.astype(np.float32)
            self.ref_crop = _lum(_centre(img)).copy()
            self.shifts.append((0.0, 0.0))
            self.n = 1
            return
        dy, dx = shift if shift is not None else self.shift_of(img)
        h = min(self.acc.shape[0], img.shape[0])
        w = min(self.acc.shape[1], img.shape[1])
        if h < self.acc.shape[0] or w < self.acc.shape[1]:
            self.acc = np.ascontiguousarray(self.acc[:h, :w])
        img = img[:h, :w]
        self.shifts.append((round(dy, 3), round(dx, 3)))
        if img.ndim == 2:
            self.acc += shift_sharp(img, dy, dx)
        else:
            for c in range(img.shape[2]):
                self.acc[..., c] += shift_sharp(img[..., c], dy, dx)
        self.n += 1

    def crop(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """A part of the average so far (uint16), e.g. to show how it changes pass by pass."""
        assert self.acc is not None
        h, w = self.acc.shape[:2]
        y0, y1, x0, x1 = max(0, y0), min(h, y1), max(0, x0), min(w, x1)
        part = self.acc[y0:y1, x0:x1] / self.n
        return np.clip(part + 0.5, 0, 65535).astype(np.uint16) if self.dtype == np.uint16 else part

    def snapshot(self) -> np.ndarray:
        """The average so far, keeping the sum for more passes."""
        assert self.acc is not None
        if self.dtype != np.uint16:
            return self.acc / self.n
        out = np.empty(self.acc.shape, np.uint16)
        if self.acc.ndim == 2:
            out[...] = np.clip(self.acc / self.n + 0.5, 0, 65535)
            return out
        for c in range(self.acc.shape[2]):  # one channel at a time: less memory
            out[..., c] = np.clip(self.acc[..., c] / self.n + 0.5, 0, 65535)
        return out

    def result(self) -> np.ndarray:
        assert self.acc is not None
        acc = self.acc
        acc /= self.n
        if self.dtype == np.uint16:
            acc += 0.5
            np.clip(acc, 0, 65535, out=acc)
            out = acc.astype(np.uint16)
        else:
            out = acc
        self.acc = None
        return out


REF_PPI = 2400  # noise is measured on pixels of this size on the film, whatever the scan resolution


class NoiseMeter:
    """Random noise of each pass, from how passes of the same frame differ.

    The picture, the film grain and any fixed sensor pattern are the same in
    every pass, so two aligned passes differ only by random noise (sqrt(2)
    times one pass's). That is measured in flat patches spread over the frame,
    relative to the light there (what inverting the negative amplifies), in the
    noisiest colour.

    Resolution independent: the difference is averaged into 2400 ppi pixels
    first (or, below 2400 dpi, scaled as if it were), so a figure means the same
    noise per area of film at 1200, 4800 or 9600 dpi.
    """

    def __init__(self, first: np.ndarray, dpi: float, patch_ref_px: int = 32, grid: int = 14):
        self.dpi = float(dpi)
        self.block = max(1, int(round(self.dpi / REF_PPI)))  # scan pixels per 2400 ppi pixel (each way)
        self.scale = self.block * REF_PPI / self.dpi  # > 1 below 2400 dpi: bigger pixels hide noise
        self.size = patch_ref_px * self.block  # patch size in scan pixels
        f = first if first.ndim == 3 else first[..., None]
        h, w = f.shape[:2]
        n = self.size
        my, mx = int(h * 0.08), int(w * 0.08)  # stay clear of the frame edge and holder
        ys = np.linspace(my, max(my, h - my - n), grid).astype(int)
        xs = np.linspace(mx, max(mx, w - mx - n), grid).astype(int)
        self.top = 65535.0 if f.dtype == np.uint16 else 1.0
        cand = []
        for y in sorted(set(ys.tolist())):
            for x in sorted(set(xs.tolist())):
                t = f[y : y + n, x : x + n].astype(np.float32) / self.top
                if t.shape[:2] != (n, n) or t.min() <= 2e-4 or t.max() >= 0.995:
                    continue  # clipped or no light: no noise to measure
                lum = self._blocks(t).mean(axis=2)
                gy, gx = np.gradient(lum)
                cand.append((float(np.mean(np.abs(gy)) + np.mean(np.abs(gx))) / (float(lum.mean()) + 1e-6), y, x, t))
        cand.sort(key=lambda c: c[0])
        keep = cand[: max(4, len(cand) // 2)]  # the flatter half: little picture to leak in if a pass moves
        self.patches = [(y, x, t) for _, y, x, t in keep]
        self.per_pass: list[np.ndarray] = []  # one pass's relative noise per channel, from each later pass
        # Sums of the odd and of the even passes on each patch: their difference
        # measures the noise left in the average at every pass count.
        self.halves = [[t.copy(), np.zeros_like(t)] for _, _, t in self.patches]
        self.counts = [[1, 0] for _ in self.patches]

    def _blocks(self, t: np.ndarray) -> np.ndarray:
        b = self.block
        if b == 1:
            return t
        h, w = (t.shape[0] // b) * b, (t.shape[1] // b) * b
        return t[:h, :w].reshape(h // b, b, w // b, b, -1).mean(axis=(1, 3))

    def _tile(self, f: np.ndarray, y: int, x: int, shift: tuple[float, float]) -> np.ndarray | None:
        """This pass's pixels that land on the patch at (y, x) of the first pass (None: off the scan)."""
        n = self.size
        y2, x2 = y - int(round(shift[0])), x - int(round(shift[1]))
        if y2 < 0 or x2 < 0 or y2 + n > f.shape[0] or x2 + n > f.shape[1]:
            return None
        return f[y2 : y2 + n, x2 : x2 + n].astype(np.float32) / self.top

    def add_pass(self, img: np.ndarray, shift: tuple[float, float], number: int) -> None:
        """Add pass ``number`` (1 is the first) to the odd or even sums."""
        f = img if img.ndim == 3 else img[..., None]
        half = (number - 1) % 2
        for i, (y, x, _) in enumerate(self.patches):
            t = self._tile(f, y, x, shift)
            if t is not None:
                self.halves[i][half] += t
                self.counts[i][half] += 1

    def measured(self) -> float | None:
        """Noise left in the average of all passes added so far, measured (noisiest channel).

        The odd and the even passes are averaged separately: their averages
        differ only by random noise, by sqrt(1/n_odd + 1/n_even) times one
        pass's, so one pass's noise and then the average's follow from it.
        Unlike :meth:`after`, nothing here assumes the noise falls as 1/sqrt(n).
        """
        vals = []
        for (_, _, ref), (so, se), (co, ce) in zip(self.patches, self.halves, self.counts):
            if co == 0 or ce == 0:
                continue
            d = self._blocks(so / co - se / ce)
            d -= d.mean(axis=(0, 1))
            level = self._blocks(ref).mean(axis=(0, 1))
            one = d.std(axis=(0, 1)) / np.sqrt(1.0 / co + 1.0 / ce)
            vals.append(one / np.maximum(level, 1e-4) * self.scale / np.sqrt(co + ce))
        if len(vals) < 3:
            return None
        return float(np.median(np.array(vals), axis=0).max())

    def measure(self, img: np.ndarray, shift: tuple[float, float]) -> np.ndarray | None:
        """One pass's relative noise per channel, from this pass against the first (None: nothing to measure)."""
        f = img if img.ndim == 3 else img[..., None]
        rel = []
        for y, x, ref in self.patches:
            t = self._tile(f, y, x, shift)
            if t is None:
                continue
            d = self._blocks(t - ref)
            d -= d.mean(axis=(0, 1))  # the lamp may be a touch brighter or dimmer this pass
            level = self._blocks(ref).mean(axis=(0, 1))
            rel.append(d.std(axis=(0, 1)) / np.sqrt(2) / np.maximum(level, 1e-4) * self.scale)
        if len(rel) < 3:
            return None
        return np.median(np.array(rel), axis=0)

    def add(self, img: np.ndarray, shift: tuple[float, float]) -> np.ndarray | None:
        r = self.measure(img, shift)
        if r is not None:
            self.per_pass.append(r)
        return r

    def single_pass(self) -> np.ndarray | None:
        """Best estimate of one pass's relative noise per channel (None before the second pass)."""
        if not self.per_pass:
            return None
        return np.sqrt(np.mean(np.square(self.per_pass), axis=0))

    def after(self, passes: int) -> float | None:
        """Noise left in the average of ``passes`` passes, in the noisiest channel."""
        s = self.single_pass()
        return None if s is None else float(s.max()) / float(np.sqrt(max(1, passes)))

    def passes_for(self, target: float) -> int | None:
        """Passes needed to bring the noisiest channel down to ``target``."""
        s = self.single_pass()
        return None if s is None else max(1, int(np.ceil((float(s.max()) / target) ** 2)))


def _shift_to(ref_crop: np.ndarray, img: np.ndarray, h: int, w: int) -> tuple[float, float]:
    """Shift of ``img`` against the reference's central crop (same crop window)."""
    size = ref_crop.shape
    # The reference crop was taken from the first pass's full size; take the
    # same window from this pass (sizes may differ by a line or two).
    sh, sw = size
    y0, x0 = max(0, (h - sh) // 2), max(0, (w - sw) // 2)
    crop = img[y0 : y0 + sh, x0 : x0 + sw]
    if crop.shape[:2] != size:
        crop = img[:sh, :sw]
    a = ref_crop[: crop.shape[0], : crop.shape[1]]
    return exact_shift(a, crop)


def align_and_average(images: list[np.ndarray]) -> tuple[np.ndarray, list[tuple[float, float]]]:
    """Average several scans of the same area after aligning them to the first."""
    if len(images) == 1:
        return images[0], [(0.0, 0.0)]
    ref = images[0]
    h = min(i.shape[0] for i in images)
    w = min(i.shape[1] for i in images)
    acc = ref[:h, :w].astype(np.float32)
    shifts = [(0.0, 0.0)]
    for img in images[1:]:
        img = img[:h, :w]
        dy, dx = exact_shift(ref[:h, :w], img)
        if abs(dy) > 50 or abs(dx) > 50:  # not the same picture: don't smear it in
            dy, dx = 0.0, 0.0
        shifts.append((round(dy, 3), round(dx, 3)))
        acc += shift_sharp(img, dy, dx)
    acc /= len(images)
    out = np.clip(acc + 0.5, 0, 65535).astype(np.uint16) if ref.dtype == np.uint16 else acc
    return out, shifts
