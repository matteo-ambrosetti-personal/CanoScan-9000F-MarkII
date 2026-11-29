import time
import pytest

import numpy as np
import tifffile


def wait(client, job_id, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.05)
    raise TimeoutError(job_id)


def test_full_workflow(client, tmp_path):
    dev = client.get("/api/devices").json()["devices"][0]["id"]
    caps = client.get("/api/capabilities", params={"device": dev}).json()
    assert caps["film_source"] == "Transparency Unit"

    job = client.post("/api/preview", json={"device": dev, "dpi": 150}).json()
    assert wait(client, job["id"])["status"] == "done"
    ov = client.get("/api/overview").json()
    assert ov["available"] and ov["dpi"] == 150
    assert client.get("/api/overview.jpg").headers["content-type"] == "image/jpeg"

    rects = [{"x": 127.5, "y": 30 + 38 * i, "w": 24, "h": 36} for i in range(6)]
    params = {"film_type": "bw_negative", "output": "bw", "rotate": 90}
    a = client.post("/api/analyze", json={"rect": rects[1], "params": params, "strip_rects": rects}).json()
    assert a["base_source"] == "gaps" and len(a["levels_low"]) == 3
    r = client.post("/api/render", json={"rect": rects[1], "params": {**params, **a}}).json()
    assert r["image"].startswith("data:image/jpeg") and r["width"] > r["height"]
    assert len(r["histogram"]["l"]) == 64

    snap = client.post("/api/snap", json={"rects": [{**rc, "y": rc["y"] + 1.2} for rc in rects]}).json()
    assert abs(snap["rects"][2]["y"] - rects[2]["y"]) < 0.3

    fp = client.post("/api/frame-preview", json={"device": dev, "frame_id": "f2", "rect": rects[1], "dpi": 600}).json()
    assert wait(client, fp["id"])["status"] == "done"
    r2 = client.post("/api/render", json={"rect": rects[1], "params": params, "frame_id": "f2"}).json()
    assert r2["source"] == "frame" and r2["source_dpi"] == 600

    out = tmp_path / "out"
    frames = [
        {"id": f"f{i}", "label": f"S1-{i + 1:02d}", "strip": 1, "index": i + 1, "rect": rects[i], "params": params}
        for i in range(2)
    ]
    body = {"device": dev, "dpi": 600, "format": "tiff16", "save_raw": True, "output_dir": str(out), "roll": "test", "frames": frames}
    job = client.post("/api/jobs", json=body).json()
    fin = wait(client, job["id"])
    assert fin["status"] == "done", fin
    assert all(it["status"] == "done" for it in fin["items"])
    tif = out / "test_1-01.tif"
    assert tif.exists() and (out / "test_1-01_raw.tif").exists()
    assert not list(out.glob("*.json")) and not (out / "settings").exists()  # sidecars are opt-in
    with tifffile.TiffFile(tif) as t:
        img = t.asarray()
        xres = t.pages[0].tags["XResolution"].value
    assert img.dtype == np.uint16 and img.ndim == 2  # B&W stored as one channel
    assert img.shape == (567, 850)  # 36 x 24 mm at 600 dpi, rotated 90 degrees
    assert xres[0] / xres[1] == 600
    assert client.get(f"/api/jobs/{job['id']}/thumb/f0").status_code == 200

    jpg = client.post("/api/jobs", json={**body, "format": "jpeg", "save_raw": False, "frames": frames[:1]}).json()
    assert wait(client, jpg["id"])["status"] == "done"
    assert (out / "test_1-01.jpg").exists()


def test_cancel(client, tmp_path):
    client.app.state.backend.backends[0].delay = 0.5
    dev = "mock:canoscan9000f"
    frames = [
        {"id": f"f{i}", "label": f"S1-{i}", "rect": {"x": 67.5, "y": 26, "w": 24, "h": 36}, "params": {}}
        for i in range(5)
    ]
    job = client.post("/api/jobs", json={"device": dev, "dpi": 300, "output_dir": str(tmp_path), "frames": frames}).json()
    time.sleep(0.2)
    client.post(f"/api/jobs/{job['id']}/cancel")
    assert wait(client, job["id"])["status"] == "cancelled"


def test_sessions_roundtrip(client):
    dev = "mock:canoscan9000f"
    wait(client, client.post("/api/preview", json={"device": dev, "dpi": 75}).json()["id"])
    data = {"version": 1, "roll": "r1", "strips": [{"id": "s1", "count": 2}]}
    assert client.put("/api/sessions/My roll 1", json=data).json()["ok"]
    assert [i["name"] for i in client.get("/api/sessions").json()["items"]] == ["My roll 1"]
    client.app.state.workspace.overview = None
    loaded = client.get("/api/sessions/My roll 1").json()
    assert loaded["roll"] == "r1" and loaded["preview_restored"]
    assert client.get("/api/overview").json()["dpi"] == 75
    assert client.put("/api/layouts/bad*name", json={}).status_code == 400
    assert client.get("/api/sessions/nope").status_code == 404


def test_diagnostics_bundle(client, tmp_path, monkeypatch):
    import zipfile

    monkeypatch.setenv("HOME", str(tmp_path))
    wait(client, client.post("/api/preview", json={"device": "mock:canoscan9000f", "dpi": 75}).json()["id"])
    path = client.post("/api/diagnostics").json()["path"]
    names = zipfile.ZipFile(path).namelist()
    assert {"info.json", "doctor.txt", "overview_raw.tif"} <= set(names)


def test_preview_fits_short_scans(tmp_path, monkeypatch):
    """Real 9000F report: the film unit delivers fewer lines than the full
    platen height; the preview was stretched to 297 mm, so frames marked on it
    were scanned about 1.2x further down than intended."""
    from fastapi.testclient import TestClient

    from negascan.app import create_app
    from negascan.models import Rect
    from negascan.processing.analysis import crop_mm
    from negascan.scanner import MultiBackend
    from negascan.scanner.mock import MockBackend

    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    mock = MockBackend(delay=0, tpu_height=250)
    with TestClient(create_app(MultiBackend([mock]))) as c:
        job = c.post("/api/preview", json={"device": "mock:canoscan9000f", "dpi": 150}).json()
        fin = wait(c, job["id"])
        assert fin["result"]["notes"]["delivered_mm"][1] == pytest.approx(250, abs=0.3)
        ov = c.get("/api/overview").json()
        assert ov["area"]["h"] == pytest.approx(250, abs=0.3)
        # A frame marked on the preview maps to the same film as a direct scan of it.
        ws = c.app.state.workspace
        rect = Rect(x=127.5, y=182, w=24, h=36)
        from_preview = crop_mm(ws.overview.image, ws.overview.area, ws.overview.dpi, rect).astype(float)
        direct = (mock.render(rect, 150, noise=False) * 65535)
        h = min(len(from_preview), len(direct))
        w = min(from_preview.shape[1], direct.shape[1])
        diff = np.abs(from_preview[:h, :w] - direct[:h, :w]).mean() / 65535
        assert diff < 0.02, diff


def test_per_frame_export_settings_names_and_sidecars(client, tmp_path):
    dev = "mock:canoscan9000f"
    wait(client, client.post("/api/preview", json={"device": dev, "dpi": 75}).json()["id"])
    rect = {"x": 67.5, "y": 64, "w": 24, "h": 36}
    frames = [
        {"id": "a", "label": "S1-01", "strip": 1, "index": 1, "rect": rect, "params": {"rotate": 90}},
        {"id": "b", "label": "S1-02", "strip": 1, "index": 2, "rect": rect, "params": {},
         "dpi": 300, "format": "png", "name": "{roll}-{frame:02d}_{dpi}dpi_{width}x{height}_{film}_{color}"},
    ]
    out = tmp_path / "o"
    body = {"device": dev, "dpi": 600, "format": "jpeg", "output_dir": str(out), "roll": "r",
            "filename_template": "{roll}_{label}_{dpi}", "frames": frames, "save_sidecar": True}
    fin = wait(client, client.post("/api/jobs", json=body).json()["id"])
    assert fin["status"] == "done", fin
    assert (out / "r_S1-01_600.jpg").exists()
    assert (out / "r-02_300dpi_283x425_C41_color.png").exists()
    assert (out / "settings" / "r_S1-01_600.json").exists()
    from PIL import Image
    assert Image.open(out / "r_S1-01_600.jpg").size == (850, 567)
    r = client.post("/api/filename", json={"template": "{roll}_{nope}", "fields": {"roll": "x", "strip": 1, "frame": 2}}).json()
    assert r["ok"] is False and r["name"] == "x_1-02"
