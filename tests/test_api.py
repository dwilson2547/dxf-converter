"""Tests for the web layer.

Covers the round trip the editor depends on: upload, detect, edit, export —
including that edits made in the browser are what actually reach the DXF.
"""

import io
import os
import sys

import numpy as np
import cv2
import ezdxf
import pytest
from PIL import Image
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app          # noqa: E402


DPI = 300.0
PX_PER_MM = DPI / 25.4


@pytest.fixture
def client():
    return TestClient(app)


def scan_bytes(draw=None, size_mm=(120, 120)):
    def mm(v):
        return int(round(v * PX_PER_MM))

    img = np.full((mm(size_mm[1]), mm(size_mm[0])), 255, np.uint8)
    if draw is None:
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))
    else:
        draw(img, mm)
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, format="PNG", dpi=(DPI, DPI))
    return buf.getvalue()


def upload(client, data=None, name="scan.png"):
    res = client.post("/api/upload",
                      files={"file": (name, data or scan_bytes(), "image/png")})
    assert res.status_code == 200, res.text
    return res.json()["id"]


# --- upload ---------------------------------------------------------------

def test_pdf_upload_becomes_a_png_at_true_scale(client):
    """A scanner PDF is rendered at upload; the editor only ever sees a PNG."""
    buf = io.BytesIO()
    Image.open(io.BytesIO(scan_bytes())).save(buf, "PDF", resolution=DPI)
    res = client.post("/api/upload",
                      files={"file": ("scan0047.pdf", buf.getvalue(), "application/pdf")})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["name"] == "scan0047.pdf"
    assert body["pdf_pages"] == 1

    served = client.get(f"/api/scan/{body['id']}")
    assert served.headers["content-type"] == "image/png"

    conv = client.post(f"/api/convert/{body['id']}", json={}).json()
    assert conv["page"]["dpi_source"] == "image metadata"
    assert conv["page"]["width_mm"] == pytest.approx(120, abs=1)
    assert len(conv["paths"]) == 2          # both edges of the 60 mm circle


def test_pdf_upload_waits_for_the_conversion_slot(client, monkeypatch):
    """Rendering a page costs what a conversion does, so it queues the same way."""
    from app import editing
    monkeypatch.setattr(editing, "CONVERT_WAIT_S", 0.1)
    buf = io.BytesIO()
    Image.open(io.BytesIO(scan_bytes())).save(buf, "PDF", resolution=DPI)

    assert editing.CONVERT_LOCK.acquire(timeout=5)
    try:
        res = client.post("/api/upload",
                          files={"file": ("scan.pdf", buf.getvalue(), "application/pdf")})
    finally:
        editing.CONVERT_LOCK.release()
    assert res.status_code == 503


def test_image_upload_has_no_pdf_pages(client):
    res = client.post("/api/upload", files={"file": ("scan.png", scan_bytes(), "image/png")})
    assert res.json()["pdf_pages"] is None


def test_damaged_pdf_upload_says_so(client):
    res = client.post("/api/upload",
                      files={"file": ("scan.pdf", b"%PDF-1.4\nbroken", "application/pdf")})
    assert res.status_code == 400
    assert "Couldn't read" in res.json()["detail"]


def test_upload_rejects_unsupported_type(client):
    res = client.post("/api/upload",
                      files={"file": ("notes.txt", b"hello", "text/plain")})
    assert res.status_code == 400


def test_upload_rejects_empty_file(client):
    res = client.post("/api/upload",
                      files={"file": ("scan.png", b"", "image/png")})
    assert res.status_code == 400


def test_unknown_id_is_a_clean_404(client):
    assert client.get("/api/scan/deadbeef").status_code == 404
    assert client.post("/api/convert/deadbeef", json={}).status_code == 404


def test_malformed_id_is_rejected(client):
    assert client.get("/api/scan/../../etc").status_code in (400, 404)


# --- convert --------------------------------------------------------------

def test_convert_returns_geometry_and_scale(client):
    uid = upload(client)
    res = client.post(f"/api/convert/{uid}", json={"mode": "outline"})
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["page"]["dpi"] == 300.0
    assert body["page"]["dpi_source"] == "image metadata"
    assert body["page"]["width_mm"] == pytest.approx(120, abs=1)
    assert len(body["paths"]) == 2          # both edges of the stroke
    assert body["report"]["vertices"] > 0
    for path in body["paths"]:
        assert len(path["points"]) >= 3
        assert all(len(pt) == 2 for pt in path["points"])


def test_convert_reports_rejected_artifacts_with_positions(client):
    """The editor draws these boxes, so they have to be real page coordinates."""
    def draw(img, mm):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))
        cv2.rectangle(img, (0, mm(10)), (mm(0.5), mm(90)), 0, -1)

    uid = upload(client, scan_bytes(draw))
    body = client.post(f"/api/convert/{uid}", json={}).json()

    assert body["report"]["dropped_border"] >= 1
    borders = [r for r in body["rejects"] if r["reason"] == "border"]
    assert borders
    for r in borders:
        assert 0 <= r["x_mm"] <= body["page"]["width_mm"]
        assert 0 <= r["y_mm"] <= body["page"]["height_mm"]
        assert r["w_mm"] > 0 and r["h_mm"] > 0


def test_convert_reports_mended_breaks_where_they_are(client):
    """The editor circles each join, so its position has to be the break's
    (page millimetres, y up). A ring with its line erased at the top."""
    def draw(img, mm):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.4))
        cv2.rectangle(img, (mm(59.8), mm(29)), (mm(60.2), mm(31)), 255, -1)

    uid = upload(client, scan_bytes(draw))
    body = client.post(f"/api/convert/{uid}", json={}).json()
    assert body["report"]["mended"] == 1
    assert len(body["paths"]) == 2, "inside and outside edges"
    (m,) = [r for r in body["rejects"] if r["reason"] == "mended"]
    assert m["x_mm"] + m["w_mm"] / 2 == pytest.approx(60, abs=1)
    assert m["y_mm"] + m["h_mm"] / 2 == pytest.approx(120 - 30, abs=1)

    off = client.post(f"/api/convert/{uid}", json={"mend_breaks_mm": 0}).json()
    assert off["report"]["mended"] == 0 and len(off["paths"]) == 1


def test_convert_bounds_the_morphology_sizes(client):
    """Each runs under the one conversion slot; mending's pairing grows with
    the square of its reach."""
    uid = upload(client)
    for field, value in (("mend_breaks_mm", 50), ("close_gaps_mm", 50),
                         ("flatten_mm", 500), ("mend_breaks_mm", -1)):
        res = client.post(f"/api/convert/{uid}", json={field: value})
        assert res.status_code == 422, (field, value)


def test_scan_is_served_back(client):
    uid = upload(client)
    res = client.get(f"/api/scan/{uid}")
    assert res.status_code == 200
    assert res.content[:8] == b"\x89PNG\r\n\x1a\n"


# --- export ---------------------------------------------------------------

def test_export_honours_edits(client, tmp_path):
    """Deleting a path in the editor must delete it from the DXF."""
    uid = upload(client)
    paths = client.post(f"/api/convert/{uid}", json={}).json()["paths"]
    assert len(paths) == 2

    res = client.post(f"/api/export/{uid}",
                      json={"paths": paths[:1], "origin": "bbox",
                            "entity": "lwpolyline", "scale": 1.0,
                            "filename": "edited"})
    assert res.status_code == 200
    assert "edited.dxf" in res.headers.get("content-disposition", "")

    out = tmp_path / "e.dxf"
    out.write_bytes(res.content)
    msp = ezdxf.readfile(str(out)).modelspace()
    assert len(msp.query("LWPOLYLINE")) == 1
    assert len(msp.query("POINT")) == 0


def test_export_applies_scale_and_origin(client, tmp_path):
    uid = upload(client)
    paths = client.post(f"/api/convert/{uid}", json={}).json()["paths"]

    def extents(scale):
        res = client.post(f"/api/export/{uid}",
                          json={"paths": paths, "origin": "bbox",
                                "entity": "lwpolyline", "scale": scale,
                                "filename": "s"})
        out = tmp_path / f"s{scale}.dxf"
        out.write_bytes(res.content)
        msp = ezdxf.readfile(str(out)).modelspace()
        pts = np.vstack([np.array(e.get_points("xy"))
                         for e in msp.query("LWPOLYLINE")])
        return np.ptp(pts[:, 0]), pts.min(axis=0)

    full_w, full_min = extents(1.0)
    half_w, half_min = extents(0.5)

    assert half_w == pytest.approx(full_w * 0.5, abs=0.05)
    assert full_min == pytest.approx([0, 0], abs=1e-6)   # bbox origin
    assert half_min == pytest.approx([0, 0], abs=1e-6)


def test_export_declares_millimetres(client, tmp_path):
    uid = upload(client)
    paths = client.post(f"/api/convert/{uid}", json={}).json()["paths"]
    res = client.post(f"/api/export/{uid}",
                      json={"paths": paths, "filename": "u"})
    out = tmp_path / "u.dxf"
    out.write_bytes(res.content)
    assert ezdxf.readfile(str(out)).header["$INSUNITS"] == 4


def test_export_with_nothing_to_write_is_rejected(client):
    uid = upload(client)
    res = client.post(f"/api/export/{uid}", json={"paths": []})
    assert res.status_code == 400


def test_export_filename_is_sanitised(client):
    uid = upload(client)
    paths = client.post(f"/api/convert/{uid}", json={}).json()["paths"]
    res = client.post(f"/api/export/{uid}",
                      json={"paths": paths, "filename": "../../etc/passwd"})
    assert res.status_code == 200
    disposition = res.headers.get("content-disposition", "")
    assert "/" not in disposition.split("filename=")[-1]


# --- lifecycle ------------------------------------------------------------

def test_discard_removes_the_upload(client):
    uid = upload(client)
    assert client.delete(f"/api/upload/{uid}").status_code == 200
    assert client.get(f"/api/scan/{uid}").status_code == 404


# --- photo mode -----------------------------------------------------------

def photo_bytes():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import tempfile
    import pathlib
    from test_photo import badge
    with tempfile.TemporaryDirectory() as d:
        return pathlib.Path(badge(pathlib.Path(d))).read_bytes()


def test_upload_suggests_photo_mode_for_a_colour_image(client):
    res = client.post("/api/upload", files={"file": ("b.png", photo_bytes(), "image/png")})
    assert res.json()["suggested_source"] == "photo"
    res = client.post("/api/upload", files={"file": ("s.png", scan_bytes(), "image/png")})
    assert res.json()["suggested_source"] == "scan"


def test_photo_convert_returns_layers_and_circles(client):
    uid = upload(client, photo_bytes(), "b.png")
    data = client.post(f"/api/convert/{uid}",
                       json={"source": "photo", "fit_mm": 76}).json()
    assert data["report"]["source"] == "photo"
    assert {p["layer"] for p in data["paths"]} == {"OUTLINE", "INK1"}
    assert sum(p["kind"] == "circle" for p in data["paths"]) == 3
    assert data["report"]["palette"]["inks"]


def test_photo_export_keeps_layers_and_circles(client, tmp_path):
    """What the editor sends back must come out as the same layers, with
    circles still CIRCLE entities after the origin shift."""
    uid = upload(client, photo_bytes(), "b.png")
    paths = client.post(f"/api/convert/{uid}",
                        json={"source": "photo", "fit_mm": 76}).json()["paths"]
    res = client.post(f"/api/export/{uid}", json={"paths": paths, "origin": "bbox"})
    out = tmp_path / "p.dxf"
    out.write_bytes(res.content)
    doc = ezdxf.readfile(str(out))
    circles = doc.modelspace().query("CIRCLE")
    assert len(circles) == 3
    outer = max(circles, key=lambda e: e.dxf.radius)
    assert outer.dxf.radius == pytest.approx(38.0, abs=0.1)
    assert outer.dxf.center[0] == pytest.approx(38.0, abs=0.1)     # bbox origin
    assert {e.dxf.layer for e in doc.modelspace()} == {"OUTLINE", "INK1"}


def test_edited_circle_exports_as_a_polyline(client, tmp_path):
    uid = upload(client, photo_bytes(), "b.png")
    paths = client.post(f"/api/convert/{uid}", json={"source": "photo"}).json()["paths"]
    for p in paths:
        p["kind"] = "poly"            # what the editor does on a point drag
    res = client.post(f"/api/export/{uid}", json={"paths": paths})
    out = tmp_path / "p.dxf"
    out.write_bytes(res.content)
    assert not ezdxf.readfile(str(out)).modelspace().query("CIRCLE")


def test_version_is_reported(client):
    from dxfconv import __version__
    assert client.get("/api/version").json() == {"version": __version__}


# --- stateless export ---------------------------------------------------------

def test_export_needs_no_upload(client, tmp_path):
    """A restart that drops the upload must not stop anyone downloading the
    geometry still in their editor."""
    paths = [{"points": [[0, 0], [10, 0], [10, 10]], "closed": True}]
    res = client.post("/api/export", json={"paths": paths, "filename": "part"})
    assert res.status_code == 200
    assert "part.dxf" in res.headers["content-disposition"]
    out = tmp_path / "x.dxf"
    out.write_bytes(res.content)
    assert len(ezdxf.readfile(str(out)).modelspace().query("LWPOLYLINE")) == 1


def test_old_export_route_works_after_the_upload_is_gone(client):
    paths = [{"points": [[0, 0], [10, 0]], "closed": False}]
    res = client.post("/api/export/0123456789abcdef", json={"paths": paths})
    assert res.status_code == 200


def test_export_leaves_no_temp_files(client):
    from app.editing import WORKDIR
    before = set(os.listdir(WORKDIR)) if os.path.isdir(WORKDIR) else set()
    client.post("/api/export", json={"paths": [{"points": [[0, 0], [1, 1]]}]})
    after = set(os.listdir(WORKDIR))
    assert not [d for d in after - before if d.startswith("export-")]


def test_static_files_are_revalidated_and_api_is_untouched(client):
    assert client.get("/app.js").headers["cache-control"] == "no-cache"
    assert client.get("/").headers["cache-control"] == "no-cache"
    assert "cache-control" not in client.get("/api/version").headers
