"""Multi-colour signs: colour regions, merging, solids and the coloured 3MF.

Shapes with known areas: a 100 x 60 plate (photo mode's OUTLINE), a red ring,
a blue block with a square counter, so every region's area is exact. The 3MF
is checked for what Bambu Studio 2.08.02 needs to give each part its own
filament: one object made of parts, each part pointing into an m:colorgroup.
"""

import io
import os
import sys
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import Point, box

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dxfconv import sign, threemf                    # noqa: E402
from app.main import app                             # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_photo import CREAM, badge                  # noqa: E402
from test_stencil import is_closed, signed_volume    # noqa: E402

RED, BLUE, WHITE = "#cc2020", "#2040c0", "#ffffff"


def ring(geom):
    return np.asarray(geom.exterior.coords)[:-1]


def path(geom, layer, color=None, closed=True):
    return (ring(geom), closed, layer, color)


def circle(r, cx, cy):
    return Point(cx, cy).buffer(r, quad_segs=64)


PLATE = box(0, 0, 100, 60)
RING_OUT, RING_IN = circle(20, 30, 30), circle(16, 30, 30)
BLOCK, COUNTER = box(60, 20, 80, 40), box(66, 26, 74, 34)


def plate_paths():
    return [path(PLATE, "OUTLINE", "#8a8f98"),
            path(RING_OUT, "INK1", RED), path(RING_IN, "INK1", RED),
            path(BLOCK, "INK2", BLUE), path(COUNTER, "INK2", BLUE)]


# --- regions ----------------------------------------------------------------

def test_layers_fill_even_odd_and_the_rest_is_base():
    s = sign.build(plate_paths(), WHITE)

    assert [g.color for g in s.groups] == [RED, BLUE]          # largest first
    red, blue = s.groups
    assert red.area == pytest.approx(RING_OUT.area - RING_IN.area, rel=1e-6)    # a band
    assert blue.area == pytest.approx(BLOCK.area - COUNTER.area, rel=1e-6)      # counter open
    assert s.base.area == pytest.approx(PLATE.area - red.area - blue.area, rel=1e-6)
    assert s.base.contains(COUNTER.centroid) and s.base.contains(RING_OUT.centroid)
    assert s.outline.area == pytest.approx(PLATE.area)
    assert s.colours == 3 and s.apart == [] and s.skipped == []


def test_without_an_outline_the_sign_is_what_the_paths_enclose():
    s = sign.build(plate_paths()[1:], WHITE)

    assert s.outline.area == pytest.approx(RING_OUT.area + BLOCK.area, rel=1e-6)
    assert len(s.apart) == 1 and s.apart[0].area == pytest.approx(BLOCK.area)
    assert s.base.area == pytest.approx(RING_IN.area + COUNTER.area, rel=1e-6)


def test_near_shades_print_as_one_filament_and_near_base_joins_the_base():
    paths = [path(PLATE, "OUTLINE"),
             path(box(5, 5, 25, 25), "A", "#151515"),        # letters in three
             path(box(30, 5, 45, 20), "B", "#1c1c1c"),       # near-identical blacks
             path(box(50, 5, 60, 15), "C", "#101418"),
             path(box(70, 5, 90, 25), "D", "#f6f6f2"),       # all but the base white
             path(box(5, 35, 25, 55), "E", RED)]
    s = sign.build(paths, WHITE)

    assert len(s.groups) == 2 and s.colours == 3
    black = next(g for g in s.groups if g.color == "#151515")    # the biggest's colour
    assert sorted(black.layers) == ["A", "B", "C"]
    assert black.area == pytest.approx(400 + 225 + 100)
    assert s.base_layers == ["D"]
    assert s.base.area == pytest.approx(PLATE.area - 725 - 400)

    apart = sign.build(paths, WHITE, merge_de=0)
    assert len(apart.groups) == 5 and apart.colours == 6


def test_a_colour_close_to_the_base_still_cuts_through_the_colour_around_it():
    """White letters on a red field, the field filled under them (photo mode
    fills an ink's holes that hold another ink): the letters print white."""
    letters = box(10, 10, 20, 20)
    paths = [path(box(0, 0, 50, 50), "INK1", RED), path(letters, "INK2", "#f8f8f8")]
    s = sign.build(paths, WHITE)

    (red,) = s.groups
    assert red.area == pytest.approx(2500 - 100)
    assert s.base_layers == ["INK2"]
    assert s.base.area == pytest.approx(100) and s.base.contains(letters.centroid)


def test_a_path_colour_we_cannot_read_prints_in_the_default_colour():
    s = sign.build([path(PLATE, "OUTLINE"), path(BLOCK, "INK1", "red")], WHITE)
    assert [g.color for g in s.groups] == [sign.DEFAULT_COLOUR]


def test_colour_override_can_merge_two_layers():
    s = sign.build(plate_paths(), WHITE, colors={"INK2": RED})
    assert len(s.groups) == 1 and sorted(s.groups[0].layers) == ["INK1", "INK2"]


def test_where_colours_overlap_the_smaller_one_wins():
    paths = [path(box(0, 0, 50, 50), "FIELD", BLUE), path(box(10, 10, 20, 20), "DOT", RED)]
    s = sign.build(paths, WHITE)

    field = next(g for g in s.groups if g.color == BLUE)
    dot = next(g for g in s.groups if g.color == RED)
    assert dot.area == pytest.approx(100)
    assert field.area == pytest.approx(2500 - 100)
    assert s.base.is_empty


def test_open_paths_are_skipped():
    s = sign.build([path(PLATE, "OUTLINE"), (ring(BLOCK), False, "INK1", RED)], WHITE)
    assert s.skipped == [(1, "open")] and s.groups == []


def test_colour_distance_is_cie_lab():
    assert sign.delta_e("#ffffff", "#000000") == pytest.approx(100, abs=0.1)
    assert sign.delta_e("#808080", "#808080") == 0
    with pytest.raises(ValueError):
        sign.norm_hex("red")


# --- solids -------------------------------------------------------------------

def by_name(parts):
    return {p.name: p for p in parts}


def test_flush_sign_has_a_flat_face_and_tiles_exactly():
    s = sign.build(plate_paths(), WHITE)
    parts = by_name(sign.solids(s, backing_mm=2.0, layer_mm=0.6, raised=False))

    assert set(parts) == {"Base", "Colour 1", "Colour 2"}
    for p in parts.values():
        assert is_closed(p)
        assert p.vertices[:, 2].max() == pytest.approx(2.6)       # one flat face
    assert signed_volume(parts["Base"]) == pytest.approx(
        PLATE.area * 2.0 + s.base.area * 0.6, rel=1e-4)
    assert signed_volume(parts["Colour 1"]) == pytest.approx(s.groups[0].area * 0.6, rel=1e-4)
    assert parts["Colour 1"].vertices[:, 2].min() == pytest.approx(2.0)
    total = sum(signed_volume(p) for p in parts.values())
    assert total == pytest.approx(PLATE.area * 2.6, rel=1e-4)      # nothing overlaps


def test_raised_colours_stand_on_the_backing():
    s = sign.build(plate_paths(), WHITE)
    parts = by_name(sign.solids(s, backing_mm=3.0, layer_mm=1.0, raised=True))

    assert signed_volume(parts["Base"]) == pytest.approx(PLATE.area * 3.0, rel=1e-4)
    assert parts["Base"].vertices[:, 2].max() == pytest.approx(3.0)
    assert parts["Colour 2"].vertices[:, 2].min() == pytest.approx(3.0)
    assert parts["Colour 2"].vertices[:, 2].max() == pytest.approx(4.0)


def test_no_backing_is_a_flat_mosaic_and_raised_needs_one():
    s = sign.build(plate_paths(), WHITE)
    parts = sign.solids(s, backing_mm=0.0, layer_mm=0.8, raised=False)

    for p in parts:
        assert p.vertices[:, 2].min() == pytest.approx(0)
        assert p.vertices[:, 2].max() == pytest.approx(0.8)
    assert sum(signed_volume(p) for p in parts) == pytest.approx(PLATE.area * 0.8, rel=1e-4)
    with pytest.raises(ValueError):
        sign.solids(s, backing_mm=0.0, layer_mm=0.8, raised=True)


# --- coloured 3MF -------------------------------------------------------------

C3 = "{%s}" % threemf.CORE_NS
M3 = "{%s}" % threemf.MATERIAL_NS


def read_model(data):
    text = zipfile.ZipFile(io.BytesIO(data)).read("3D/3dmodel.model").decode()
    return text, ET.fromstring(text)


def test_coloured_3mf_is_one_object_of_parts_each_pointing_at_its_colour():
    s = sign.build(plate_paths(), WHITE)
    data = threemf.write_colored_3mf(sign.solids(s, 2.0, 0.6, False), "Plate")
    text, root = read_model(data)

    # Bambu Studio matches these tag names literally, prefix included.
    assert "<m:colorgroup " in text and "<m:color " in text
    res = root.find(C3 + "resources")
    (group,) = res.findall(M3 + "colorgroup")
    colours = [c.get("color") for c in group.findall(M3 + "color")]
    assert colours == ["#FFFFFF", RED.upper(), BLUE.upper()]

    objs = {o.get("id"): o for o in res.findall(C3 + "object")}
    (item,) = root.find(C3 + "build").findall(C3 + "item")
    whole = objs[item.get("objectid")]
    assert whole.get("name") == "Plate" and whole.find(C3 + "mesh") is None
    comps = [objs[c.get("objectid")] for c in whole.find(C3 + "components")]
    named = {o.get("name"): colours[int(o.get("pindex"))] for o in comps}
    assert named == {"Base": "#FFFFFF", "Colour 1": RED.upper(), "Colour 2": BLUE.upper()}
    assert all(o.get("pid") == group.get("id") and o.find(C3 + "mesh") is not None
               for o in comps)


def test_parts_sharing_a_colour_share_its_entry():
    parts = [sign.Solid(n, c, np.zeros((3, 3)), np.array([[0, 1, 2]]))
             for n, c in [("a", "#112233"), ("b", "#AABBCC"), ("c", "#112233")]]
    _, root = read_model(threemf.write_colored_3mf(parts, "x"))
    res = root.find(C3 + "resources")
    assert len(res.find(M3 + "colorgroup")) == 2
    assert [o.get("pindex") for o in res.findall(C3 + "object")[:3]] == ["0", "1", "0"]


# --- API ----------------------------------------------------------------------

@pytest.fixture
def client():
    return TestClient(app)


def as_api(paths):
    return [{"points": np.asarray(p).tolist(), "closed": c, "layer": l, "color": col}
            for p, c, l, col in paths]


def test_preview_reports_colours_regions_and_specks(client):
    paths = plate_paths() + [path(box(150, 30, 150.5, 30.4), "INK1", RED)]
    res = client.post("/api/sign/preview", json={"paths": as_api(paths), "base_color": WHITE})
    assert res.status_code == 200, res.text
    d = res.json()

    assert d["colours"] == 3 and d["max_colours"] == 8
    assert [g["color"] for g in d["groups"]] == [RED, BLUE]
    assert d["base"]["color"] == WHITE and d["base"]["rings"]
    assert d["width_mm"] == pytest.approx(150.5) and d["thickness_mm"] == pytest.approx(2.6)
    (speck,) = d["apart"]
    assert speck["speck"] and speck["x_mm"] == pytest.approx(150.25)


def test_preview_counts_more_than_eight_colours(client):
    hues = ["#e6194b", "#3cb44b", "#ffe119", "#4363d8", "#f58231",
            "#911eb4", "#46f0f0", "#f032e6", "#bcf60c"]
    paths = [path(PLATE, "OUTLINE")] + [path(box(2 + 10 * i, 5, 9 + 10 * i, 12), f"L{i}", h)
                                        for i, h in enumerate(hues)]
    d = client.post("/api/sign/preview",
                    json={"paths": as_api(paths), "base_color": WHITE, "merge_de": 5}).json()
    assert d["colours"] == 10 > d["max_colours"]


def test_export_3mf_downloads_with_its_name(client):
    body = {"paths": as_api(plate_paths()), "base_color": WHITE, "filename": "plate sign!",
            "style": "raised", "backing_mm": 3, "layer_mm": 1}
    res = client.post("/api/sign/export/3mf", json=body)
    assert res.status_code == 200, res.text
    assert 'filename="platesign.3mf"' in res.headers["content-disposition"]
    _, root = read_model(res.content)
    assert len(root.find(C3 + "resources").findall(C3 + "object")) == 4      # 3 parts + whole


def test_a_name_outside_ascii_still_downloads(client):
    body = {"paths": as_api(plate_paths()), "base_color": WHITE, "filename": "Łódź 標識"}
    res = client.post("/api/sign/export/3mf", json=body)
    assert res.status_code == 200, res.text
    assert 'filename="d.3mf"' in res.headers["content-disposition"]
    bad = as_api(plate_paths()[:2]); bad[1]["color"] = "red"
    assert client.post("/api/sign/preview", json={"paths": bad, "base_color": WHITE}).status_code == 200


def test_bad_requests_are_refused(client):
    base = {"paths": as_api(plate_paths()), "base_color": WHITE}
    assert client.post("/api/sign/preview", json={**base, "base_color": "white"}).status_code == 422
    assert client.post("/api/sign/preview", json={**base, "colors": {"INK1": "#12"}}).status_code == 422
    assert client.post("/api/sign/preview", json={**base, "layer_mm": 0}).status_code == 422
    assert client.post("/api/sign/export/3mf",
                       json={**base, "style": "raised", "backing_mm": 0}).status_code == 422
    empty = {"paths": as_api([(ring(PLATE), False, "INK1", RED)]), "base_color": WHITE}
    assert client.post("/api/sign/preview", json=empty).status_code == 400


def test_photo_of_a_badge_to_a_coloured_sign(client, tmp_path):
    """The real path: a photo, photo mode with the inks picked, the sign."""
    img = badge(tmp_path)
    with open(img, "rb") as f:
        up = client.post("/api/upload", files={"file": ("badge.png", f, "image/png")}).json()
    conv = client.post(f"/api/convert/{up['id']}",
                       json={"source": "photo", "inks": ["#aa1e14", "#a0693c"]}).json()
    substrate = conv["report"]["palette"]["substrate"]
    b, g, r = CREAM
    assert sign.delta_e(substrate, f"#{r:02x}{g:02x}{b:02x}") < 10     # the cream field

    d = client.post("/api/sign/preview",
                    json={"paths": conv["paths"], "base_color": substrate}).json()
    assert d["colours"] == 3
    # The badge's gold rim is close enough to the picked brown that photo mode
    # puts it on the brown layer, so brown is the bigger area.
    assert sorted(g["layers"][0] for g in d["groups"]) == ["INK1", "INK2"]
    res = client.post("/api/sign/export/3mf",
                      json={"paths": conv["paths"], "base_color": substrate})
    assert res.status_code == 200
