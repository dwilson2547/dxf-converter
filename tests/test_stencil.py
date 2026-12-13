"""Quilting stencils: geometry against shapes whose answer is known exactly.

A round foot offsets by a disc, so for a circle both stencils sew it exactly,
for a square an outside stencil rounds each corner by r(sqrt2 - 1), and so on.
The 3MF side is checked as a mesh (closed, right volume) and as a package.
"""

import io
import math
import os
import sys
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import ezdxf
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import Point, Polygon, box

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dxfconv import stencil, threemf                 # noqa: E402
from app.main import app                             # noqa: E402

R = 6.35                                             # a 1/4 in foot


def ring(geom):
    return np.asarray(geom.exterior.coords)[:-1]


def circle(radius, cx=100, cy=100):
    return Point(cx, cy).buffer(radius, quad_segs=64)


# --- the two stencils -----------------------------------------------------

def test_circle_sews_true_both_ways():
    shape = circle(30)
    out = stencil.outside(shape, R)
    ins = stencil.inside(shape, R, border=25.4)

    assert out.ok and ins.ok
    assert out.max_off_mm < 0.1 and ins.max_off_mm < 0.1
    # The outside stencil is the circle less the offset; the window, more.
    assert out.solid.area == pytest.approx(math.pi * (30 - R) ** 2, rel=0.01)
    assert ins.edge.area == pytest.approx(math.pi * (30 + R) ** 2, rel=0.01)


def test_square_outside_rounds_corners_inside_keeps_them():
    shape = box(0, 0, 50, 50)
    out = stencil.outside(shape, R)
    ins = stencil.inside(shape, R, border=25.4)

    # The foot pivots round the stencil's corner: the needle cuts the
    # square's corner by r*sqrt2 - r.
    assert out.max_off_mm == pytest.approx(R * (math.sqrt(2) - 1), abs=0.05)
    assert out.solid.bounds == pytest.approx((R, R, 50 - R, 50 - R), abs=1e-6)
    # Inside, the window's corners are rounded but the needle reaches the
    # square's corners exactly.
    assert ins.max_off_mm < 0.05


def test_inside_cannot_enter_a_slot_narrower_than_the_foot():
    # A 60 x 40 block with a 6 mm slot cut 25 mm into it from the top.
    shape = box(0, 0, 60, 40).difference(box(27, 15, 33, 40))
    ins = stencil.inside(shape, R, border=25.4)
    out = stencil.outside(shape, R)

    # The slot is skipped: the sewn outline runs across its mouth, dipping
    # under 1 mm where the window rounds over the slot's two top corners.
    slot = box(27, 15, 33, 40)
    assert ins.sewn.intersection(slot).area > 0.97 * slot.area
    # Off by is the distance to the nearest stitch: from the slot's bottom
    # that's the block's bottom edge, 15 mm away.
    assert ins.max_off_mm == pytest.approx(15, abs=0.1)
    assert not ins.edge.interiors                         # no loose islands
    # Outside the slot is fine: the foot rides into it from the stencil side.
    assert out.ok


def test_too_narrow_for_an_outside_stencil():
    out = stencil.outside(box(0, 0, 100, 10), R)        # 10 mm < 2 x 6.35

    assert not out.ok
    assert "Too narrow" in stencil.describe(out)


def test_narrow_neck_splits_the_outside_stencil():
    dumbbell = box(0, 0, 40, 40).union(box(40, 17.5, 80, 22.5)).union(box(80, 0, 120, 40))
    out = stencil.outside(dumbbell, R)

    assert out.pieces == 2
    assert "Splits into 2 pieces" in out.notes[0]


def test_inside_plate_is_a_ring_of_the_border_width():
    ins = stencil.inside(circle(30), R, border=20)

    assert len(ins.solid.interiors) == 1
    outer = math.pi * (30 + R + 20) ** 2
    window = math.pi * (30 + R) ** 2
    assert ins.solid.area == pytest.approx(outer - window, rel=0.01)


# --- shapes from editor paths ---------------------------------------------

def test_two_edges_of_a_line_make_one_shape_along_its_middle():
    """Outline mode gives both edges of a printed line; 0.3 mm apart here."""
    outer = box(10, 10, 60, 60)
    inner = box(10.3, 10.3, 59.7, 59.7)
    shapes, skipped = stencil.shapes_from_paths([(ring(outer), True), (ring(inner), True)])

    assert not skipped
    assert len(shapes) == 1
    assert sorted(shapes[0].paths) == [0, 1]
    x0, y0, x1, y1 = shapes[0].polygon.bounds
    assert x1 - x0 == pytest.approx(49.7, abs=0.02)


def test_sharp_tips_still_pair_the_two_edges():
    """At an acute point the inner edge stops mm short of the outer one."""
    tip = Polygon([(0, 0), (100, 4), (0, 8)])          # about 4.6 degrees
    inner = tip.buffer(-0.3, join_style="mitre", mitre_limit=1000)
    shapes, _ = stencil.shapes_from_paths([(ring(tip), True), (ring(inner), True)])

    assert len(shapes) == 1


def test_a_real_hole_stays_a_separate_shape():
    outer = box(0, 0, 50, 50)
    hole = box(15, 15, 35, 35)
    shapes, _ = stencil.shapes_from_paths([(ring(outer), True), (ring(hole), True)])

    assert len(shapes) == 2


def test_two_close_drawn_circles_stay_two_shapes():
    """Four outlines (two edges each); a shape pairs with one inner edge only."""
    edges = [circle(30.15), circle(29.85), circle(28.65), circle(28.35)]
    shapes, _ = stencil.shapes_from_paths([(ring(c), True) for c in edges])

    radii = sorted(math.sqrt(s.polygon.area / math.pi) for s in shapes)
    assert radii == pytest.approx([28.5, 30.0], abs=0.05)


def test_open_and_unenclosing_paths_are_skipped():
    """An unclosed printed line traces as one thin loop round both edges."""
    sliver = Polygon([(0, 0), (100, 0), (100, 0.3), (0, 0.3)])
    open_line = np.array([[0, 0], [50, 50], [100, 0]])
    shapes, skipped = stencil.shapes_from_paths([(ring(sliver), True), (open_line, False)])

    assert not shapes
    assert sorted((s.path, s.reason) for s in skipped) == [(0, "thin"), (1, "open")]


# --- 3MF ------------------------------------------------------------------

def signed_volume(part):
    v, t = part.vertices, part.triangles
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6)


def is_closed(part):
    edges = {}
    for tri in part.triangles:
        for i in range(3):
            e = (int(tri[i]), int(tri[(i + 1) % 3]))
            edges[e] = edges.get(e, 0) + 1
    # Every directed edge appears once and its reverse once: closed, oriented.
    return all(n == 1 and edges.get((b, a)) == 1 for (a, b), n in edges.items())


def test_extruded_ring_is_closed_with_the_right_volume():
    ins = stencil.inside(circle(30), R, border=20)
    part = threemf.extrude(stencil.polygons(ins.solid), 6.35, "ring")

    assert is_closed(part)
    assert signed_volume(part) == pytest.approx(ins.solid.area * 6.35, rel=0.001)


def test_3mf_package_lists_each_part_by_name():
    parts = threemf.arrange([
        threemf.extrude(stencil.polygons(box(10, 10, 20, 20)), 5, "Shape 1 - outside"),
        threemf.extrude(stencil.polygons(box(30, 10, 40, 20)), 5, "Shape 2 - inside"),
    ])
    data = threemf.write_3mf(parts)

    z = zipfile.ZipFile(io.BytesIO(data))
    assert {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"} <= set(z.namelist())
    ns = {"m": threemf.CORE_NS}
    root = ET.fromstring(z.read("3D/3dmodel.model"))
    assert root.get("unit") == "millimeter"
    names = [o.get("name") for o in root.findall("m:resources/m:object", ns)]
    assert names == ["Shape 1 - outside", "Shape 2 - inside"]
    assert len(root.findall("m:build/m:item", ns)) == 2
    lo = np.min([p.vertices.min(axis=0) for p in parts], axis=0)
    assert lo == pytest.approx([0, 0, 0])


def test_arranged_parts_never_overlap():
    """Stencils from one page overlap where they lie (inside plates are wider
    than their shapes); in the file they sit apart, in rows."""
    plates = [stencil.inside(circle(30, cx, 100), R, border=25.4).solid
              for cx in (100, 140, 180, 220, 260)]          # overlapping on the page
    parts = threemf.arrange([threemf.extrude(stencil.polygons(p), 5, f"p{i}")
                             for i, p in enumerate(plates)])

    boxes = [(*p.vertices[:, :2].min(axis=0), *p.vertices[:, :2].max(axis=0)) for p in parts]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
    assert [p.name for p in parts] == [f"p{i}" for i in range(5)]   # file order kept
    assert max(b[2] for b in boxes) <= 250 + 1e-6 or len(parts) == 1


# --- API ------------------------------------------------------------------

@pytest.fixture
def client():
    return TestClient(app)


def as_path(geom):
    return {"points": ring(geom).tolist(), "closed": True}


def test_preview_reports_each_shape_and_the_better_stencil(client):
    star_ish = box(0, 0, 50, 50)                       # corners: inside sews true
    res = client.post("/api/stencil/preview",
                      json={"paths": [as_path(star_ish)], "offset_mm": R})
    assert res.status_code == 200, res.text
    shape = res.json()["shapes"][0]

    assert shape["best"] == "inside"
    assert shape["inside"]["max_off_mm"] < 0.05
    assert shape["outside"]["max_off_mm"] == pytest.approx(2.63, abs=0.05)
    assert shape["inside"]["solid"] and shape["inside"]["sewn"]


def test_export_follows_the_choices(client):
    body = {"paths": [as_path(box(0, 0, 50, 50)), as_path(circle(20, 120, 25))],
            "offset_mm": R, "thickness_mm": 5}
    shapes = client.post("/api/stencil/preview", json=body).json()["shapes"]
    assert len(shapes) == 2

    res = client.post("/api/stencil/export/3mf", json={**body, "choices": ["inside", "none"]})
    assert res.status_code == 200, res.text
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(res.content)).read("3D/3dmodel.model"))
    names = [o.get("name") for o in root.iter(f"{{{threemf.CORE_NS}}}object")]
    assert names == ["Shape 1 - inside"]

    res = client.post("/api/stencil/export/dxf", json={**body, "choices": ["outside", "inside"]})
    assert res.status_code == 200
    doc = ezdxf.read(io.StringIO(res.content.decode()))
    layers = {e.dxf.layer for e in doc.modelspace()}
    assert layers == {"STENCIL_OUTSIDE", "STENCIL_INSIDE"}


def test_a_stencil_in_pieces_is_not_the_default(client):
    """Outside splits at the neck but strays less than inside, which can't
    get into the 2 mm gap between the blocks; inside is still the default."""
    shape = box(0, 0, 40, 40).union(box(40, 17.5, 42, 22.5)).union(box(42, 0, 82, 40))
    res = client.post("/api/stencil/preview", json={"paths": [as_path(shape)], "offset_mm": R})
    entry = res.json()["shapes"][0]

    assert entry["outside"]["pieces"] == 2
    assert entry["outside"]["max_off_mm"] < entry["inside"]["max_off_mm"]
    assert entry["best"] == "inside"


def test_dxf_plates_are_laid_out_apart(client):
    """Inside plates of neighbouring shapes overlap on the page; not in the DXF."""
    body = {"paths": [as_path(circle(20, cx, 100)) for cx in (100, 150, 200)],
            "offset_mm": R, "kind": "inside", "border_mm": 25.4}
    res = client.post("/api/stencil/export/dxf", json=body)
    assert res.status_code == 200, res.text
    doc = ezdxf.read(io.StringIO(res.content.decode()))

    rings = [Polygon(np.asarray(e.get_points("xy"))) for e in doc.modelspace()]
    plates = sorted(rings, key=lambda r: -r.area)[:3]       # outer edges, not windows
    for i, a in enumerate(plates):
        for b in plates[i + 1:]:
            assert not a.intersects(b)


def test_export_refuses_stale_or_empty_choices(client):
    body = {"paths": [as_path(box(0, 0, 50, 50))], "offset_mm": R}

    assert client.post("/api/stencil/export/3mf",
                       json={**body, "choices": ["inside", "inside"]}).status_code == 409
    assert client.post("/api/stencil/export/3mf",
                       json={**body, "choices": ["none"]}).status_code == 400


def test_request_size_is_capped(client):
    many = np.c_[np.linspace(0, 100, 25_000), np.zeros(25_000)].tolist()
    res = client.post("/api/stencil/preview", json={"paths": [{"points": many, "closed": True}]})
    assert res.status_code == 413


def test_offset_must_be_sane(client):
    for bad in (-1, 51):
        res = client.post("/api/stencil/preview",
                          json={"paths": [as_path(box(0, 0, 50, 50))], "offset_mm": bad})
        assert res.status_code == 422, bad


def test_zero_offset_gives_the_shape_itself_to_trace():
    star = Polygon([(50 + 40 * math.cos(a) * (1 if i % 2 else 0.4),
                     50 + 40 * math.sin(a) * (1 if i % 2 else 0.4))
                    for i, a in enumerate(np.linspace(0, 2 * math.pi, 10, endpoint=False))])

    out = stencil.outside(star, 0)
    assert out.ok and out.pieces == 1
    assert out.solid.symmetric_difference(star).area < 1e-6 * star.area   # points stay sharp
    assert out.max_off_mm < 1e-6

    ins = stencil.inside(star, 0, 25.4)
    assert ins.edge.symmetric_difference(star).area < 1e-6 * star.area    # notches too
    assert ins.max_off_mm < 1e-6
    assert ins.solid.area == pytest.approx(star.buffer(25.4, quad_segs=stencil.QUAD_SEGS)
                                           .area - star.area, rel=1e-6)
    assert "trace" in stencil.describe(out) and "trace" in stencil.describe(ins)


def test_zero_offset_previews_and_exports(client):
    body = {"paths": [as_path(box(0, 0, 50, 50))], "offset_mm": 0, "thickness_mm": 3}
    res = client.post("/api/stencil/preview", json=body)
    assert res.status_code == 200, res.text
    shape = res.json()["shapes"][0]
    for kind in ("outside", "inside"):
        assert shape[kind]["ok"] and shape[kind]["max_off_mm"] == 0
        assert "trace" in shape[kind]["summary"]

    res = client.post("/api/stencil/export/dxf", json={**body, "choices": ["outside"]})
    assert res.status_code == 200
    doc = ezdxf.read(io.StringIO(res.content.decode()))
    (outline,) = [Polygon(np.asarray(e.get_points("xy"))) for e in doc.modelspace()]
    assert outline.area == pytest.approx(2500, rel=1e-6)                 # 50 x 50, as drawn
    assert client.post("/api/stencil/export/3mf",
                       json={**body, "choices": ["inside"]}).status_code == 200


def test_a_name_outside_ascii_still_downloads(client):
    body = {"paths": [as_path(box(0, 0, 50, 50))], "choices": ["outside"], "filename": "Łódź"}
    res = client.post("/api/stencil/export/3mf", json=body)
    assert res.status_code == 200, res.text
    assert 'filename="d.3mf"' in res.headers["content-disposition"]
    assert client.post("/api/stencil/export/dxf", json=body).status_code == 200
