from pathlib import Path

from negascan.models import Rect
from negascan.scanner.base import ScanRequest
from negascan.scanner.sane_cli import SaneCliBackend, _DeviceInfo, parse_options, pick_modes, resolutions_from, area_from
from negascan.models import Capabilities, SourceInfo

FIX = (Path(__file__).parent / "fixtures" / "pixma_9000f_tpu.txt").read_text()


def test_parse_options():
    opts = parse_options(FIX)
    assert opts["--source"].values == ["Flatbed", "Transparency Unit"]
    assert "48 bits color" in opts["--mode"].values
    assert opts["--resolution"].unit == "dpi"
    assert resolutions_from(opts["--resolution"]) == [75, 150, 300, 600, 1200, 2400, 4800, 9600]
    assert opts["-l"].range[1] == 216.069
    assert opts["--threshold"].inactive
    a = area_from(opts)
    assert (a.w, a.h) == (216.069, 297.011)
    assert opts["--button-controlled"].values == ["yes", "no"]


def test_pick_modes_avoids_hardware_negative_modes():
    modes = parse_options(FIX)["--mode"].values
    m = pick_modes(modes)
    assert m == {"color16": "48 bits color", "gray16": "16 bits gray", "color8": "Color", "gray8": "Gray"}
    # Generic SANE drivers that use --depth instead of mode names.
    assert pick_modes(["Lineart", "Gray", "Color"])["color16"] is None


def test_build_command():
    be = SaneCliBackend(scanimage="/usr/bin/scanimage")
    caps = Capabilities(
        device="pixma:04A9190D",
        sources=[SourceInfo(name="Transparency Unit", area_mm=Rect(x=0, y=0, w=216, h=297), is_film=True)],
        film_source="Transparency Unit",
        modes=["Color", "Gray", "48 bits color", "16 bits gray"],
        color_mode="48 bits color",
        gray_mode="16 bits gray",
        color_mode_8="Color",
        gray_mode_8="Gray",
        resolutions=[300, 2400],
    )
    req = ScanRequest(device="pixma:04A9190D", area=Rect(x=67.5, y=26, w=24, h=36), dpi=2400)
    cmd = be.build_command(req, caps)
    assert cmd[:5] == ["/usr/bin/scanimage", "-d", "pixma:04A9190D", "--source", "Transparency Unit"]
    assert cmd[cmd.index("--mode") + 1] == "48 bits color"
    assert cmd[cmd.index("-l") + 1] == "67.500"
    assert cmd[cmd.index("-y") + 1] == "36.000"
    assert "--format=tiff" in cmd
    req8 = ScanRequest(device="pixma:04A9190D", area=Rect(x=210, y=0, w=24, h=36), dpi=300, depth=8, color=False)
    cmd8 = be.build_command(req8, caps)
    assert cmd8[cmd8.index("--mode") + 1] == "Gray"
    assert cmd8[cmd8.index("-x") + 1] == "6.000"  # clamped to the scan area


def test_byte_order_fix_detects_swapped_scans_only():
    import numpy as np

    from negascan.scanner.base import fix_byte_order
    from negascan.scanner.mock import MockBackend

    m = MockBackend(delay=0)
    img = m.scan(ScanRequest(device="mock:x", area=Rect(x=60, y=20, w=40, h=60), dpi=300)).image
    same, swapped = fix_byte_order(img)
    assert not swapped and same is img
    fixed, swapped = fix_byte_order(img.byteswap())
    assert swapped and np.array_equal(fixed, img)
    dark = (img // 40).astype(np.uint16)  # dark but correct data stays untouched
    assert fix_byte_order(dark)[1] is False
