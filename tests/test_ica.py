"""The scanner's own macOS driver (Image Capture) backend, tested without a Mac.

A small fake helper stands in for ``ica_helper``: it answers ``list``/``caps``
and writes a gamma-encoded TIFF with an ICC profile for ``scan``, the way
Canon's driver does through ImageCaptureCore.
"""
import json
import struct
import sys
import textwrap
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from negascan import store
from negascan.app import create_app
from negascan.models import Rect
from negascan.processing.exposure import apply_gain, gain_to_reference
from negascan.scanner import MultiBackend, ScanCancelled, ScanRequest
from negascan.scanner.ica import ImageCaptureBackend, caps_from, icc_luts, linearize
from negascan.scanner.mock import MockBackend


def _icc(curves: dict) -> bytes:
    """A minimal ICC profile holding only the given TRC tags (b'kTRC' -> tag bytes)."""
    header = bytearray(128)
    n = len(curves)
    table = bytearray(struct.pack(">I", n))
    data = bytearray()
    off = 128 + 4 + 12 * n
    for sig, body in curves.items():
        table += sig + struct.pack(">II", off + len(data), len(body))
        data += body
        while len(data) % 4:
            data += b"\0"
    prof = header + table + data
    prof[0:4] = struct.pack(">I", len(prof))
    return bytes(prof)


def _curv_gamma(g: float) -> bytes:
    return b"curv" + b"\0" * 4 + struct.pack(">I", 1) + struct.pack(">H", int(round(g * 256)))


def _curv_table(vals) -> bytes:
    return b"curv" + b"\0" * 4 + struct.pack(">I", len(vals)) + b"".join(struct.pack(">H", v) for v in vals)


def _para_srgb() -> bytes:
    p = [2.4, 1 / 1.055, 0.055 / 1.055, 1 / 12.92, 0.04045]
    return b"para" + b"\0" * 4 + struct.pack(">H", 3) + b"\0\0" + b"".join(struct.pack(">i", int(round(v * 65536))) for v in p)


def test_icc_gamma_curve_is_undone():
    luts = icc_luts(_icc({b"kTRC": _curv_gamma(2.2)}), 1)
    x = np.array([0, 16384, 32768, 65535], dtype=np.uint16)
    g = round(2.2 * 256) / 256  # the profile stores the exponent as u8.8
    want = np.round((x / 65535.0) ** g * 65535)
    assert np.all(np.abs(linearize(x, luts).astype(int) - want) <= 2)


def test_icc_table_and_parametric_curves():
    lut = icc_luts(_icc({b"kTRC": _curv_table([0, 1000, 65535])}), 1)[0]
    assert lut[0] == 0 and lut[65535] == 65535 and abs(int(lut[32768]) - 1000) < 40
    rgb = icc_luts(_icc({b"rTRC": _para_srgb(), b"gTRC": _para_srgb(), b"bTRC": _para_srgb()}), 3)
    v = 0.5
    srgb = ((v + 0.055) / 1.055) ** 2.4
    assert abs(rgb[1][32768] / 65535 - srgb) < 0.003
    assert icc_luts(b"", 1) is None and len(icc_luts(_icc({b"kTRC": _curv_gamma(2.2)}), 3)) == 3


UNITS = {
    "device": "CanoScan 9000F Mark II",
    "units": [
        {"type": 0, "name": "flatbed", "width_mm": 216.0, "height_mm": 297.0, "resolutions": [300, 600, 1200, 2400, 4800],
         "max_resolution": 4800, "bit_depths": [8, 16], "features": []},
        {"type": 1, "name": "transparency", "width_mm": 70.5, "height_mm": 241.7,
         "resolutions": [300, 600, 1200, 2400, 4800, 9600], "max_resolution": 9600, "bit_depths": [8, 16],
         "features": [{"internal": "usm", "name": "Unsharp mask", "type": 2, "value": False}]},
    ],
}


def test_caps_from_helper_answer():
    caps = caps_from("ica:CanoScan 9000F Mark II", UNITS)
    assert caps.film_source == "Transparency"
    film = next(s for s in caps.sources if s.is_film)
    assert (film.area_mm.w, film.area_mm.h) == (70.5, 241.7)
    assert caps.resolutions[-1] == 9600 and caps.max_optical_dpi == 9600 and caps.depth_option == [8, 16]


FAKE = textwrap.dedent('''
    import json, os, signal, struct, sys, time
    import numpy as np, tifffile
    args = sys.argv[1:]
    cmd = args[0]
    opts = {args[i][2:]: (args[i + 1] if i + 1 < len(args) and not args[i + 1].startswith("--") else True)
            for i in range(1, len(args)) if args[i].startswith("--")}
    log = os.environ.get("FAKE_ICA_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(args) + "\\n")
    if cmd == "list":
        print(json.dumps({"devices": [{"name": "CanoScan 9000F Mark II", "uuid": "x"}]}))
        sys.exit(0)
    if cmd == "caps":
        print(json.dumps(UNITS))
        sys.exit(0)
    stop = []
    signal.signal(signal.SIGINT, lambda *a: stop.append(1))
    slow = float(os.environ.get("FAKE_ICA_SLOW", "0"))
    for p in (10, 50, 90):
        print(f"Progress: {p}.0%", file=sys.stderr, flush=True)
        t = time.time() + slow
        while time.time() < t:
            if stop:
                print("cancelled", file=sys.stderr); sys.exit(130)
            time.sleep(0.02)
    dpi = int(opts["dpi"]); w = int(round(float(opts["w"]) / 25.4 * dpi)); h = int(round(float(opts["h"]) / 25.4 * dpi))
    lin = np.linspace(0.05, 0.8, w)[None, :].repeat(h, 0)
    gain = float(os.environ.get("FAKE_ICA_GAIN", "1"))
    enc = np.clip(lin * gain, 0, 1) ** (1 / 2.2)
    img = (enc * 65535 + 0.5).astype(np.uint16)
    if "color" in opts:
        img = np.stack([img] * 3, -1)
    icc = bytes.fromhex(os.environ["FAKE_ICA_ICC"])
    path = os.path.join(opts["out"], "scan.tiff")
    tifffile.imwrite(path, img, resolution=(dpi, dpi), resolutionunit="INCH", extratags=[(34675, 7, len(icc), icc, True)])
    print(json.dumps({"file": path}))
''')


@pytest.fixture
def fake_helper(tmp_path, monkeypatch):
    script = tmp_path / "fake_ica.py"
    script.write_text("UNITS = " + repr(UNITS) + "\n" + FAKE)
    monkeypatch.setenv("FAKE_ICA_ICC", _icc({b"kTRC": _curv_gamma(2.2)}).hex())
    monkeypatch.setenv("FAKE_ICA_LOG", str(tmp_path / "calls.log"))
    return [sys.executable, str(script)]


def test_scan_through_helper_is_linear(fake_helper, tmp_path):
    be = ImageCaptureBackend(fake_helper)
    devs = be.list_devices()
    assert devs[0].id == "ica:CanoScan 9000F Mark II" and devs[0].vendor == "Canon"
    seen = []
    res = be.scan(ScanRequest(device=devs[0].id, area=Rect(x=10, y=20, w=24, h=36), dpi=300, color=True,
                              progress=seen.append))
    assert res.image.dtype == np.uint16 and res.image.shape == (425, 283, 3) and res.dpi == 300
    row = res.image[0, :, 1] / 65535.0
    assert abs(row[0] - 0.05) < 0.003 and abs(row[-1] - 0.8) < 0.005  # gamma undone
    assert res.notes["bits"] == 16 and res.notes["linearized"] and res.notes["auto_exposure"]
    assert seen[0] == pytest.approx(0.1) and seen[-1] == 1.0
    calls = [json.loads(ln) for ln in (tmp_path / "calls.log").read_text().splitlines()]
    scan = next(c for c in calls if c[0] == "scan")
    assert scan[scan.index("--unit") + 1] == "transparency" and scan[scan.index("--device") + 1] == "CanoScan 9000F Mark II"


def test_scan_area_is_clamped_to_the_film_unit(fake_helper):
    be = ImageCaptureBackend(fake_helper)
    res = be.scan(ScanRequest(device="ica:CanoScan 9000F Mark II", area=Rect(x=60, y=230, w=24, h=36), dpi=150,
                              color=False))
    assert res.area.x + res.area.w <= 70.5 + 1e-6 and res.area.y + res.area.h <= 241.7 + 1e-6
    assert res.image.ndim == 2


def test_cancel_stops_the_helper(fake_helper, monkeypatch):
    monkeypatch.setenv("FAKE_ICA_SLOW", "5")
    be = ImageCaptureBackend(fake_helper)
    be.capabilities("ica:CanoScan 9000F Mark II")
    req = ScanRequest(device="ica:CanoScan 9000F Mark II", area=Rect(x=10, y=20, w=24, h=36), dpi=150)
    threading.Timer(0.5, req.cancel.set).start()
    t0 = time.time()
    with pytest.raises(ScanCancelled):
        be.scan(req)
    assert time.time() - t0 < 5


def test_routing_and_sane_fallback(fake_helper):
    class Sane(MockBackend):
        name = "sane"

        def list_devices(self):
            from negascan.models import Device
            return [Device(id="pixma:04A9190D", backend="sane")]

    ica = ImageCaptureBackend(fake_helper)
    sane = Sane(delay=0)
    sane.fallback = True
    mock = MockBackend(delay=0)
    multi = MultiBackend([ica, sane, mock])
    ids = [d.id for d in multi.list_devices()]
    assert ids[0].startswith("ica:") and "pixma:04A9190D" not in ids  # SANE only when the driver finds nothing
    assert multi._for("ica:CanoScan 9000F Mark II") is ica and store.coordinate_space() == "ica"
    assert multi._for("pixma:04A9190D") is sane and store.coordinate_space() == ""
    assert multi._for("mock:canoscan9000f") is mock


def test_holder_profiles_are_kept_per_coordinate_space(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path))
    try:
        store.save_holder_profile("35mm", {"windows": [{"x": 76, "y": 21, "w": 25, "h": 227}]})
        store.set_coordinate_space("ica")
        assert store.holder_profiles() == {}
        store.save_holder_profile("35mm", {"windows": [{"x": 3, "y": 12, "w": 25, "h": 225}]})
        assert (tmp_path / "holders-ica.json").exists()
        store.set_coordinate_space("")
        assert store.holder_profiles()["35mm"]["windows"][0]["x"] == 76
    finally:
        store.set_coordinate_space("")


def test_gain_is_matched_to_the_overview():
    rng = np.random.default_rng(1)
    base = rng.uniform(0.1, 0.6, (40, 60)).repeat(8, 0).repeat(8, 1)  # smooth patches at 2400 dpi
    scan = (np.clip(base * 1.6, 0, 1) * 65535).astype(np.uint16)
    ov = (base[::8, ::8] * 65535).astype(np.uint16)  # the same film at 300 dpi, normal gain
    area = Rect(x=0, y=0, w=60 * 8 / 2400 * 25.4, h=40 * 8 / 2400 * 25.4)
    g = gain_to_reference(scan, area, 2400, ov, area, 300)
    assert g is not None and abs(float(g[0]) - 1 / 1.6) < 0.01
    fixed = apply_gain(scan, g)
    assert abs(fixed.mean() / (base.mean() * 65535) - 1) < 0.01
    assert gain_to_reference(fixed, area, 2400, ov, area, 300) is None  # already matched


def test_frame_scans_follow_the_overview_gain(tmp_path, monkeypatch):
    """A driver that exposes frames brighter than the overview: frames are brought back to the overview's gain."""
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))

    class AutoExposure(MockBackend):
        def scan(self, req):
            r = super().scan(req)
            r.notes = {**r.notes, "auto_exposure": True}
            if req.area.w < 100:  # a frame, not the whole film unit
                r.image = np.clip(r.image.astype(np.float32) * 1.5, 0, 65535).astype(np.uint16)
            return r

    from tests.test_api import wait

    app = create_app(MultiBackend([AutoExposure(delay=0, lamp_level=0.4)]))
    with TestClient(app) as c:
        dev = c.get("/api/devices").json()["devices"][0]["id"]
        assert wait(c, c.post("/api/preview", json={"device": dev, "dpi": 150}).json()["id"])["status"] == "done"
        rect = {"x": 127.5, "y": 68, "w": 24, "h": 36}
        fp = c.post("/api/frame-preview", json={"device": dev, "frame_id": "f1", "rect": rect, "dpi": 300}).json()
        assert wait(c, fp["id"])["status"] == "done"
        ws = app.state.workspace
        frame, ov = ws.frames["f1"], ws.overview
        from negascan.processing.analysis import crop_mm

        r = Rect(**rect)
        a = frame.image.astype(np.float32).mean()
        b = crop_mm(ov.image, ov.area, ov.dpi, r).astype(np.float32).mean()
        assert abs(a / b - 1) < 0.05


def test_driver_callbacks_match_apples_protocol():
    """PyObjC 13 checks each callback against Apple's own declaration (a BOOL is 'B' on Apple
    silicon); a hand-written signature that differs stopped Canon's driver from loading at all."""
    pytest.importorskip("ImageCaptureCore")
    from negascan.scanner import ica_helper

    ns = ica_helper._objc()
    browser = ns["BrowserDelegate"].alloc().init()
    browser.deviceBrowser_didAddDevice_moreComing_(None, "a scanner", False)
    assert browser.devices == ["a scanner"] and browser.enumerated


def test_source_folder_finds_negascans_own_sane(tmp_path, monkeypatch):
    """Run from the source folder (not the built app), NegaScan uses the SANE copy the build
    takes, or the installed app's, with its configuration, before looking on the PATH."""
    from negascan.scanner import sane_cli

    root = tmp_path / "sane"
    (root / "bin").mkdir(parents=True)
    (root / "etc" / "sane.d").mkdir(parents=True)
    (root / "bin" / "scanimage").write_text("")
    monkeypatch.delenv("NEGASCAN_SCANIMAGE", raising=False)
    monkeypatch.delenv("SANE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(sane_cli, "source_sane_dirs", lambda: [str(root)])
    assert sane_cli.find_scanimage() == str(root / "bin" / "scanimage")
    import os
    assert os.environ["SANE_CONFIG_DIR"] == str(root / "etc" / "sane.d")
    monkeypatch.setenv("NEGASCAN_SCANIMAGE", "/somewhere/scanimage")  # an explicit choice still wins
    assert sane_cli.find_scanimage() == "/somewhere/scanimage"
