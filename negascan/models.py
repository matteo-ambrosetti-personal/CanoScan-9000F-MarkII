"""Shared data models.

All geometry is in millimetres measured from the top-left corner of the
scanner's scan area, so a plan maps to any preview or final resolution.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

FilmType = Literal["color_negative", "bw_negative", "slide"]
OutputColor = Literal["color", "bw"]
ExportFormat = Literal["tiff16", "tiff8", "jpeg", "png"]


class Rect(BaseModel):
    x: float
    y: float
    w: float = Field(gt=0)
    h: float = Field(gt=0)

    def to_px(self, dpi: float, origin_x: float = 0.0, origin_y: float = 0.0):
        """Return (x0, y0, x1, y1) pixel bounds in an image whose top-left is at origin (mm)."""
        s = dpi / 25.4
        x0 = int(round((self.x - origin_x) * s))
        y0 = int(round((self.y - origin_y) * s))
        x1 = int(round((self.x + self.w - origin_x) * s))
        y1 = int(round((self.y + self.h - origin_y) * s))
        return x0, y0, x1, y1

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    def contains(self, other: "Rect", tol: float = 0.05) -> bool:
        return (other.x >= self.x - tol and other.y >= self.y - tol
                and other.x + other.w <= self.x + self.w + tol and other.y + other.h <= self.y + self.h + tol)

    def intersect(self, other: "Rect") -> Optional["Rect"]:
        x0, y0 = max(self.x, other.x), max(self.y, other.y)
        x1, y1 = min(self.x + self.w, other.x + other.w), min(self.y + self.h, other.y + other.h)
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            return None
        return Rect(x=x0, y=y0, w=x1 - x0, h=y1 - y0)

    def expand(self, frac: float) -> "Rect":
        dx, dy = self.w * frac, self.h * frac
        return Rect(x=self.x - dx, y=self.y - dy, w=self.w + 2 * dx, h=self.h + 2 * dy)

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


class ProcessingParams(BaseModel):
    film_type: FilmType = "color_negative"
    output: OutputColor = "color"
    # Film base colour (unexposed film), linear scanner values 0..1 per channel.
    film_base: Optional[list[float]] = None
    # Per-channel black / white points in the working domain
    # (density for negatives, gamma encoded value for slides). None = auto.
    levels_low: Optional[list[float]] = None
    levels_high: Optional[list[float]] = None
    exposure: float = 0.0  # EV, -3..3
    brightness: float = 0.0  # -1..1 (midtones)
    contrast: float = 0.0  # -1..1
    gamma: float = 1.0  # 0.2..3
    black: float = 0.0  # 0..0.5 output black point
    white: float = 1.0  # 0.5..1 output white point
    temperature: float = 0.0  # -1 (cool) .. 1 (warm)
    tint: float = 0.0  # -1 (green) .. 1 (magenta)
    saturation: float = 1.0  # 0..2
    sharpen: float = 0.0  # 0..2
    rotate: int = 0  # 0, 90, 180, 270 (clockwise)
    flip_h: bool = False
    flip_v: bool = False
    crop_inset: float = 0.0  # percent trimmed from every side, 0..20
    denoise_chroma: float = 0.5  # 0..1 colour noise reduction
    denoise_luma: float = 0.0  # 0..1 luminance smoothing
    despeckle: bool = True  # remove isolated bright/dark/coloured dots
    shadows: float = 0.0  # -1..1 lift (or deepen) dark tones
    highlights: float = 0.0  # -1..1 recover (or brighten) light tones
    # Film profile (Calibration page): each colour's density spread relative to
    # green, fixed for the stock instead of guessed from each picture.
    channel_balance: Optional[list[float]] = None
    film_profile: Optional[str] = None  # the profile's name, for display
    # How negatives are turned into tones: "natural" follows Canon's own driver
    # (what Image Capture saves); "print" is NegaScan's older, punchier curve.
    tone: Literal["natural", "print"] = "natural"


class Device(BaseModel):
    id: str
    vendor: str = ""
    model: str = ""
    type: str = ""
    backend: str = ""


class SourceInfo(BaseModel):
    name: str
    area_mm: Rect
    is_film: bool = False


class Capabilities(BaseModel):
    device: str
    sources: list[SourceInfo]
    film_source: Optional[str] = None
    modes: list[str]
    color_mode: Optional[str] = None  # best colour mode (16 bit if available)
    gray_mode: Optional[str] = None
    color_mode_8: Optional[str] = None
    gray_mode_8: Optional[str] = None
    depth_option: list[int] = []  # values of a separate --depth option, if any
    resolutions: list[int]
    max_optical_dpi: int = 4800
    raw_options: dict = {}


class PreviewRequest(BaseModel):
    device: str
    source: Optional[str] = None
    dpi: int = 150
    area: Optional[Rect] = None
    holder_id: Optional[str] = None  # to tell, window by window, whether the film was changed since the last preview


class FramePreviewRequest(BaseModel):
    device: str
    source: Optional[str] = None
    frame_id: str
    rect: Rect
    dpi: int = 600
    passes: int = 1
    color: bool = True


class RenderRequest(BaseModel):
    rect: Rect
    params: ProcessingParams
    frame_id: Optional[str] = None
    max_px: int = 1200
    histogram: bool = True
    margin_pct: float = 0.0  # also show this much around the frame (per side, % of its size)


class AnalyzeRequest(BaseModel):
    rect: Rect
    params: ProcessingParams
    frame_id: Optional[str] = None
    base_rect: Optional[Rect] = None  # user picked film base region
    strip_rects: Optional[list[Rect]] = None  # all frames of the strip, for gap sampling


class SnapRequest(BaseModel):
    rects: list[Rect]
    search_mm: float = 4.0


class FindFramesRequest(BaseModel):
    holder_id: str
    film_type: str = "color_negative"
    film_types: list[str] = []  # per window, when the slits hold different film (default: film_type)
    windows: list[Rect] = []  # default: the holder profile's windows


class FrameJob(BaseModel):
    id: str
    label: str
    strip: int = 1
    index: int = 1  # 1 based frame number within the strip
    rect: Rect
    params: ProcessingParams
    # Per-frame export overrides (None = use the job's settings).
    dpi: Optional[int] = None  # saved resolution
    scan_dpi: Optional[int] = None  # resolution the scanner reads (>= dpi to oversample)
    passes: Optional[int] = None  # scans averaged together
    noise_target: Optional[float] = None  # keep scanning passes until the noise is below this (0 = off)
    max_passes: Optional[int] = None
    noise: Optional[str] = None  # noise removal level name, for {noise} in file names
    # Noise comparison: scan max(save_passes) passes and save the average after each of these counts.
    save_passes: list[int] = []
    # Matrix export: one file per noise removal level ([{name, target, max_passes}]), from one run of passes.
    save_levels: list[dict] = []
    format: Optional[ExportFormat] = None
    depth: Optional[Literal[8, 16]] = None
    name: Optional[str] = None  # file name template for this frame
    quality: Optional[str] = None  # preset name, for {quality} in file names
    segment: Optional[int] = None
    frame_no: Optional[str] = None  # printed frame number, e.g. "12A"
    n: Optional[int] = None  # running number of the frame in the roll ({n})
    roll: Optional[str] = None  # the frame's roll, when the holder has film from two rolls (default: the job's)


class ScanJobRequest(BaseModel):
    device: str
    source: Optional[str] = None
    dpi: int = 2400
    depth: Literal[8, 16] = 16
    format: ExportFormat = "tiff16"
    save_raw: bool = False
    save_sidecar: bool = False  # settings .json in <output>/settings/
    scan_dpi: Optional[int] = None  # default: same as dpi
    passes: int = 1
    noise_target: Optional[float] = None  # noise removal goal (see quality.NOISE_LEVELS); None/0 = off
    max_passes: int = 8
    noise: str = "off"
    use_calibration: bool = True
    jpeg_quality: int = 95
    output_dir: str
    roll: str = "roll"
    filename_template: str = "R{roll}-F{frame_no}_{dpi}dpi_{passes}_{datetime}"
    frames: list[FrameJob]


class FilenameRequest(BaseModel):
    template: str
    fields: dict = {}


class CalibrateRequest(BaseModel):
    device: str
    source: Optional[str] = None
    dpis: list[int] = [1200, 2400, 4800]
    x: float = 0.0  # mm, start of the strip to calibrate
    w: float = 216.0  # mm
    y: float = 20.0
    h: Optional[float] = None  # strip height; by default shorter at high resolutions
    windows: list[Rect] = []  # the holder's openings: the strip is placed across them
    from_film: bool = False  # measure on the clear film between two frames (film loaded, preview done)
    holder_id: Optional[str] = None
    film_type: str = "color_negative"


class HolderSetupRequest(BaseModel):
    """Once per holder, with the empty holder in place: find its windows, then calibrate."""
    device: str
    holder_id: str
    source: Optional[str] = None
    find_windows: bool = True
    calibrate_dpis: list[int] = []


class FilmProfileMeasureRequest(BaseModel):
    film: Rect  # pictures on the film
    bare: Rect  # no film: bare glass
    gap: Rect  # clear film between two frames
    film_type: str = "color_negative"


class NoiseCheckRequest(BaseModel):
    rect: Rect
    params: ProcessingParams
    frame_id: Optional[str] = None


class EstimateRequest(BaseModel):
    w_mm: float = 36.0
    h_mm: float = 24.0
    scan_dpi: int
    dpi: int
    passes: int = 1
    format: str = "tiff16"
    noise_target: Optional[float] = None
    max_passes: Optional[int] = None
