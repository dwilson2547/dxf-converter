"""Tests for the scan -> DXF pipeline.

The synthetic cases matter most: they are drawn at a known size in millimetres,
so scale accuracy is measured against ground truth rather than asserted.
"""

import os
import sys

import numpy as np
import cv2
import ezdxf
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dxfconv import Config, convert          # noqa: E402
from dxfconv import vectorize                # noqa: E402


DPI = 300.0
PX_PER_MM = DPI / 25.4
SAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "samples")


def mm(v):
    return int(round(v * PX_PER_MM))


def write_scan(tmp_path, draw, name="scan.png", size_mm=(120, 120)):
    """Render a white page, let `draw` put ink on it, save at 300 DPI."""
    h, w = mm(size_mm[1]), mm(size_mm[0])
    img = np.full((h, w), 255, np.uint8)
    draw(img)
    path = str(tmp_path / name)
    Image.fromarray(img).save(path, dpi=(DPI, DPI))
    return path


# --- scale fidelity -------------------------------------------------------

def test_square_comes_back_at_its_real_size(tmp_path):
    """A 50 mm square traced with a 0.5 mm pen must measure 50 mm."""
    side = 50.0

    def draw(img):
        cv2.rectangle(img, (mm(20), mm(20)), (mm(20 + side), mm(20 + side)),
                      0, mm(0.5))

    src = write_scan(tmp_path, draw)
    out = str(tmp_path / "square.dxf")
    r = convert(src, out, Config(mode="centerline"))

    ext = r["extents_mm"]
    # Centreline of a stroke that straddles the nominal edge -> nominal size.
    assert ext["width_mm"] == pytest.approx(side, abs=0.3)
    assert ext["height_mm"] == pytest.approx(side, abs=0.3)


def test_outline_brackets_the_true_edge(tmp_path):
    """Why outline is the default.

    Outline returns both sides of the stroke, so the true edge is one of the
    two contours rather than something half a stroke-width away from the only
    contour you got. Tracing rides the pen against the object, so the inner
    contour is the part you measure against.
    """
    side, pen = 50.0, 0.6

    def draw(img):
        cv2.rectangle(img, (mm(20), mm(20)), (mm(20 + side), mm(20 + side)),
                      0, mm(pen))

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "o.dxf"), Config(mode="outline"))

    assert r["paths"] == 2, "outer and inner side of the stroke"
    outer = r["extents_mm"]["width_mm"]
    assert outer == pytest.approx(side + pen, abs=0.3)

    doc = ezdxf.readfile(str(tmp_path / "o.dxf"))
    widths = []
    for e in doc.modelspace().query("LWPOLYLINE"):
        xs = [p[0] for p in e.get_points("xy")]
        widths.append(max(xs) - min(xs))
    inner = min(widths)
    assert inner == pytest.approx(side - pen, abs=0.3)


def test_scale_is_independent_of_scan_dpi(tmp_path):
    """The same drawing scanned at 600 DPI must yield the same millimetres."""
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))

    src300 = write_scan(tmp_path, draw, "c300.png")

    img = np.array(Image.open(src300))
    big = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    src600 = str(tmp_path / "c600.png")
    Image.fromarray(big).save(src600, dpi=(600, 600))

    a = convert(src300, str(tmp_path / "a.dxf"), Config())["extents_mm"]
    b = convert(src600, str(tmp_path / "b.dxf"), Config())["extents_mm"]

    assert b["width_mm"] == pytest.approx(a["width_mm"], abs=0.3)
    assert b["height_mm"] == pytest.approx(a["height_mm"], abs=0.3)
    assert a["width_mm"] == pytest.approx(60.0, abs=0.5)


def test_scale_factor_is_applied(tmp_path):
    def draw(img):
        cv2.rectangle(img, (mm(20), mm(20)), (mm(70), mm(70)), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    full = convert(src, str(tmp_path / "a.dxf"), Config())["extents_mm"]
    half = convert(src, str(tmp_path / "b.dxf"), Config(scale=0.5))["extents_mm"]
    assert half["width_mm"] == pytest.approx(full["width_mm"] * 0.5, abs=0.05)


# --- artifact rejection ---------------------------------------------------

def test_specks_and_edge_stripes_are_rejected(tmp_path):
    """The two artifact classes a real scanner produces, together."""
    rng = np.random.default_rng(0)

    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))
        # Scanner edge stripe: long and thin, so size filters alone miss it.
        cv2.rectangle(img, (0, mm(10)), (mm(0.5), mm(90)), 0, -1)
        # Dust.
        for _ in range(200):
            y = rng.integers(0, img.shape[0])
            x = rng.integers(0, img.shape[1])
            cv2.circle(img, (int(x), int(y)), rng.integers(1, 3), 0, -1)

    src = write_scan(tmp_path, draw)
    out = str(tmp_path / "noisy.dxf")
    r = convert(src, out, Config(mode="centerline"))

    assert r["paths"] == 1, "only the circle should survive"
    assert r["preprocess"]["dropped_border"] >= 1
    assert r["extents_mm"]["width_mm"] == pytest.approx(60.0, abs=0.5)


def test_outline_near_the_page_edge_is_kept(tmp_path):
    """A printed template can run within a few mm of the paper's edge.

    Regression: a tree outline 1.9 mm from the edge of a 300 DPI scan, inside
    the 3 mm border band but not touching the scan's edge, was dropped as an
    edge stripe, losing the biggest shape on the page.
    """
    def draw(img):
        # 100 mm circle on a 120 mm page, its left edge 1.5 mm from the edge.
        cv2.circle(img, (mm(51.5), mm(60)), mm(50), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "near_edge.dxf"), Config(mode="centerline"))

    assert r["preprocess"]["dropped_border"] == 0
    assert r["paths"] == 1
    assert r["extents_mm"]["width_mm"] == pytest.approx(100.0, abs=0.5)


@pytest.mark.parametrize("stripe_mm, why", [
    ((1.0, 1.5), "1 mm in from the edge, wholly inside the band"),
    ((1.0, 7.0), "wider than the band, but confined to the edge zone"),
    ((0.5, 10.5), "10 mm wide, 0.5 mm in: a rendered PDF's white rim"),
    ((0.0, 6.0), "a dark band on the edge itself"),
])
def test_edge_stripes_that_miss_the_edge_are_still_rejected(tmp_path, stripe_mm, why):
    """Lid shadows don't always sit on the very edge, or fit in the band."""
    x0, x1 = stripe_mm

    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))
        cv2.rectangle(img, (mm(x0), mm(10)), (mm(x1), mm(90)), 0, -1)

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "stripes.dxf"), Config(mode="centerline"))

    assert r["preprocess"]["dropped_border"] == 1, why
    assert r["paths"] == 1, why
    assert r["extents_mm"]["width_mm"] == pytest.approx(60.0, abs=0.5)


def test_zero_border_margin_keeps_everything(tmp_path):
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))
        cv2.rectangle(img, (0, mm(10)), (mm(0.5), mm(90)), 0, -1)

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "no_margin.dxf"),
                Config(mode="centerline", border_margin_mm=0))

    assert r["preprocess"]["dropped_border"] == 0


def test_speck_only_page_produces_empty_dxf(tmp_path):
    """No geometry is better than junk geometry."""
    rng = np.random.default_rng(1)

    def draw(img):
        for _ in range(300):
            y = rng.integers(0, img.shape[0])
            x = rng.integers(0, img.shape[1])
            cv2.circle(img, (int(x), int(y)), 1, 0, -1)

    src = write_scan(tmp_path, draw)
    out = str(tmp_path / "empty.dxf")
    r = convert(src, out, Config())
    assert r["paths"] == 0
    assert len(ezdxf.readfile(out).modelspace()) == 0


# --- topology -------------------------------------------------------------

def test_closed_shape_stays_closed(tmp_path):
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "c.dxf"), Config(mode="centerline"))
    assert r["vectorize"]["closed"] == 1


def test_crossing_strokes_stitch_into_continuous_paths(tmp_path):
    """Two lines through one crossing -> two paths, not four fragments."""
    def draw(img):
        cv2.line(img, (mm(20), mm(60)), (mm(100), mm(60)), 0, mm(0.5))
        cv2.line(img, (mm(60), mm(20)), (mm(60), mm(100)), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "x.dxf"), Config(mode="centerline"))

    assert r["vectorize"]["segments"] >= 4, "skeleton should split at the crossing"
    assert r["paths"] == 2, "tangent pairing should rejoin them"


def test_loop_crossed_by_a_line_still_closes(tmp_path):
    """The inner-triangle case from the real scan, in miniature.

    The chord cuts the circle into two arcs at two junctions; stitching has to
    put them back together as one closed loop.
    """
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(20), 0, mm(0.5))
        cv2.line(img, (mm(20), mm(50)), (mm(100), mm(50)), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "t.dxf"), Config(mode="centerline"))
    assert r["vectorize"]["closed"] >= 1, "the circle should survive as a loop"
    assert r["paths"] == 2, "circle plus chord"


# --- mending faded breaks ---------------------------------------------------

def _gap(img, angle_deg, r_mm, width_mm, center=(60, 60), depth_mm=1.0):
    """Erase the ring's line across a short arc: a spot where the ink faded.
    `depth_mm` is how far across the line the erase reaches."""
    import math
    a = math.radians(angle_deg)
    cx, cy = mm(center[0]) + mm(r_mm) * math.cos(a), mm(center[1]) + mm(r_mm) * math.sin(a)
    tx, ty = -math.sin(a), math.cos(a)            # along the line
    h = width_mm / 2 * PX_PER_MM
    nx, ny = math.cos(a) * mm(depth_mm / 2), math.sin(a) * mm(depth_mm / 2)
    pts = np.array([[cx - tx * h - nx, cy - ty * h - ny], [cx + tx * h - nx, cy + ty * h - ny],
                    [cx + tx * h + nx, cy + ty * h + ny], [cx - tx * h + nx, cy - ty * h + ny]])
    cv2.fillPoly(img, [np.round(pts).astype(np.int32)], 255)


def _ring(img, r_mm=30, center=(60, 60)):
    cv2.circle(img, (mm(center[0]), mm(center[1])), mm(r_mm), 0, mm(0.4))


def test_faded_break_in_a_ring_is_mended(tmp_path):
    """Regression: a faded spot in a printed tree outline broke its line, so
    outline mode gave one thin loop round the line instead of the inside and
    outside edges."""
    def draw(img):
        _ring(img)
        _gap(img, 30, 30, 0.4)

    src = write_scan(tmp_path, draw)
    off = convert(src, str(tmp_path / "off.dxf"), Config(mend_breaks_mm=0))
    on = convert(src, str(tmp_path / "on.dxf"), Config())

    assert off["paths"] == 1, "without mending the break makes one loop round the line"
    assert on["preprocess"]["mended"] == 1
    assert on["paths"] == 2 and on["vectorize"]["closed"] == 2, "inside and outside edges"
    mends = [r for r in on["preprocess"]["rejects"] if r["reason"] == "mended"]
    x, y, w, h = mends[0]["bbox"]
    import math
    want = (mm(60) + mm(30) * math.cos(math.radians(30)), mm(60) + mm(30) * math.sin(math.radians(30)))
    assert abs(x + w / 2 - want[0]) < mm(1) and abs(y + h / 2 - want[1]) < mm(1), "reported where it was"


def test_two_breaks_on_one_ring_are_both_mended(tmp_path):
    def draw(img):
        _ring(img)
        _gap(img, 30, 30, 0.4)
        _gap(img, 200, 30, 0.8)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "two.dxf"), Config())
    assert r["preprocess"]["mended"] == 2
    assert r["paths"] == 2


def test_break_wider_than_the_setting_is_left(tmp_path):
    def draw(img):
        _ring(img)
        _gap(img, 30, 30, 1.6)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "wide.dxf"), Config())
    assert r["preprocess"]["mended"] == 0
    r = convert(write_scan(tmp_path, draw), str(tmp_path / "wide2.dxf"),
                Config(mend_breaks_mm=2.5))
    assert r["preprocess"]["mended"] == 1


def test_dashed_ring_stays_dashed(tmp_path):
    """A dashed line is open on purpose, even with gaps narrower than the
    setting: closing it would take a bridge per dash."""
    def draw(img):
        _ring(img)
        for a in range(0, 360, 10):
            _gap(img, a, 30, 0.6)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "dash.dxf"),
                Config(mode="centerline", min_length_mm=1))
    assert r["preprocess"]["mended"] == 0
    assert r["paths"] == 36


def test_crowded_dashes_are_not_one_big_join(tmp_path):
    """Regression (found on the real template at a wide setting, round its
    dashed "Templates" oval and lettering): proposed joins between crowded
    dashes ran together into one blob, which then counted as a single join
    and closed the shape. Here, two staggered dashed rings 1 mm apart."""
    def draw(img):
        for r, off in ((10, 0), (11, 7.5)):
            _ring(img, r_mm=r)
            for a in np.arange(off, 360 + off, 15):
                _gap(img, a, r, 1.0)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "crowd.dxf"),
                Config(mend_breaks_mm=2.0, min_length_mm=0.5))
    assert r["preprocess"]["mended"] == 0


def test_small_nearly_closed_shape_is_left_alone(tmp_path):
    """A letter-sized C: closing it would enclose less than the minimum."""
    def draw(img):
        _ring(img, r_mm=2)
        _gap(img, 0, 2, 0.4)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "c.dxf"),
                Config(min_length_mm=1))
    assert r["preprocess"]["mended"] == 0


def test_shapes_that_nearly_touch_stay_apart(tmp_path):
    """Two rings 0.4 mm apart: a bridge would join them but close nothing."""
    def draw(img):
        _ring(img, r_mm=20, center=(35, 60))
        _ring(img, r_mm=20, center=(75.8, 60))

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "near.dxf"), Config())
    assert r["preprocess"]["mended"] == 0
    assert r["paths"] == 4, "two rings, each with an inside and outside edge"


def test_circle_nearly_inscribed_in_a_square_stays_apart(tmp_path):
    """Two closed shapes nearly touching in four places: each join would
    split two large corner pockets, but neither shape has a line end there."""
    def draw(img):
        cv2.rectangle(img, (mm(40), mm(40)), (mm(80), mm(80)), 0, mm(0.4))
        cv2.circle(img, (mm(60), mm(60)), mm(19.3), 0, mm(0.4))     # 0.3 mm apart

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "inscribed.dxf"), Config())
    assert r["preprocess"]["mended"] == 0
    assert r["paths"] == 4, "square and circle, each with two edges"


def test_corners_that_nearly_touch_a_line_stay_apart(tmp_path):
    """A diamond whose corners come 0.5 mm from a square's sides: a short
    join at each corner would split off a large pocket, but no line ends
    there, so it is a near miss, not a break."""
    def draw(img):
        cv2.rectangle(img, (mm(40), mm(40)), (mm(80), mm(80)), 0, mm(0.4))
        r = 20 - 0.4 - 0.5
        pts = np.array([[mm(60 + r), mm(60)], [mm(60), mm(60 + r)],
                        [mm(60 - r), mm(60)], [mm(60), mm(60 - r)]], np.int32)
        cv2.polylines(img, [pts], True, 0, mm(0.4))

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "diamond.dxf"), Config())
    assert r["preprocess"]["mended"] == 0
    assert r["paths"] == 4


def test_keyhole_neck_stays_open(tmp_path):
    """Two line ends side by side (a neck 0.7 mm wide, 3 mm long) point the
    same way; the paper between them is beside their tips, not ahead."""
    import math
    def draw(img):
        half = (0.7 + 0.4) / 2
        a = math.degrees(math.asin(half / 6))
        cv2.ellipse(img, (mm(60), mm(60)), (mm(6), mm(6)), -90, a, 360 - a, 0, mm(0.4))
        y0 = 60 - 6 * math.cos(math.radians(a))
        for sx in (-1, 1):
            cv2.line(img, (mm(60 + sx * half), mm(y0)), (mm(60 + sx * half), mm(y0 - 3)),
                     0, mm(0.4))

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "keyhole.dxf"), Config())
    assert r["preprocess"]["mended"] == 0
    assert r["paths"] == 1


def test_faded_corner_is_mended(tmp_path):
    """Ink gone at a square's corner: the two ends point at the missing
    corner, not at each other, and are joined through it (about 0.9 mm of
    line missing, round the corner)."""
    def draw(img):
        cv2.rectangle(img, (mm(40), mm(40)), (mm(80), mm(80)), 0, mm(0.4))
        cv2.circle(img, (mm(40), mm(40)), mm(0.45), 255, -1)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "corner.dxf"), Config())
    assert r["preprocess"]["mended"] == 1
    assert r["paths"] == 2


def test_ink_left_in_a_faded_spot_counts_toward_the_gap(tmp_path):
    """A 1.4 mm break with a dot of ink in the middle (too small to keep on
    its own) has 0.9 mm of paper, within the default; without the dot it
    would be too wide."""
    def draw(img):
        _ring(img)
        _gap(img, 0, 30, 1.4)
        cv2.rectangle(img, (mm(89.8), mm(59.75)), (mm(90.2), mm(60.25)), 0, -1)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "dot.dxf"), Config())
    assert r["preprocess"]["mended"] == 1
    assert r["paths"] == 2


def test_narrow_slot_is_not_sealed(tmp_path):
    """A U with legs 0.6 mm apart: its two ends sit side by side, not facing,
    and sealing it would cut off a 24 mm2 slot."""
    def u(img):
        cv2.line(img, (mm(40), mm(30)), (mm(40), mm(70)), 0, mm(0.4))
        cv2.line(img, (mm(41), mm(30)), (mm(41), mm(70)), 0, mm(0.4))
        cv2.ellipse(img, (mm(40.5), mm(70)), (mm(0.5), mm(0.5)), 0, 0, 180, 0, mm(0.4))

    r = convert(write_scan(tmp_path, u), str(tmp_path / "slot.dxf"), Config())
    assert r["preprocess"]["mended"] == 0
    assert r["paths"] == 1, "one outline round the U, slot open"


def test_break_in_a_thick_line_among_thin_ones(tmp_path):
    """How big a join may be comes from the line at the break, not from the
    lines elsewhere on the page (here thin open strokes)."""
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(3))
        _gap(img, 45, 30, 0.8, depth_mm=4)
        for i in range(12):                     # clear of the ring
            y = mm(10 + 8 * i)
            cv2.line(img, (mm(98), y), (mm(112), y), 0, mm(0.3))

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "thick.dxf"), Config())
    assert r["preprocess"]["mended"] == 1
    assert r["paths"] == 2 + 12


def test_break_in_a_4mm_line_is_mended(tmp_path):
    """A thick line's square end skeletonises into a fork whose arms point at
    its corners; its direction has to come from the line behind them."""
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(4))
        _gap(img, 0, 30, 0.8, depth_mm=5)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "four.dxf"), Config())
    assert r["preprocess"]["mended"] == 1


def test_break_next_to_a_junction_is_mended(tmp_path):
    """A divider broken 0.8 mm wide, 0.6 mm below the line it hangs from:
    the stub left at the top is too short to say which way it points, but
    the end below points straight at it."""
    def draw(img):
        cv2.rectangle(img, (mm(30), mm(30)), (mm(90), mm(90)), 0, mm(0.4))
        cv2.line(img, (mm(60), mm(30)), (mm(60), mm(90)), 0, mm(0.4))
        cv2.rectangle(img, (mm(59), mm(30.6)), (mm(61), mm(31.4)), 255, -1)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "tee.dxf"), Config())
    assert r["preprocess"]["mended"] == 1


def test_line_ending_near_a_near_miss_does_not_vouch_for_it(tmp_path):
    """Ticks outside a square point at it, ending 0.6 mm short, level with
    two of the spots where a diamond inside nearly touches it. A join has to
    start at a line's own tip, so the near misses stay apart."""
    def draw(img):
        cv2.rectangle(img, (mm(40), mm(40)), (mm(80), mm(80)), 0, mm(0.4))
        r = 20 - 0.4 - 0.5
        pts = np.array([[mm(60 + r), mm(60)], [mm(60), mm(60 + r)],
                        [mm(60 - r), mm(60)], [mm(60), mm(60 - r)]], np.int32)
        cv2.polylines(img, [pts], True, 0, mm(0.4))
        cv2.line(img, (mm(80.8), mm(60)), (mm(86), mm(60)), 0, mm(0.4))
        cv2.line(img, (mm(39.2), mm(60)), (mm(34), mm(60)), 0, mm(0.4))

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "ticks.dxf"), Config())
    assert r["preprocess"]["mended"] == 0


def test_cli_preview_circles_a_mend_instead_of_boxing_it(tmp_path):
    from dxfconv import preview
    def draw(img):
        _ring(img)
        _gap(img, 0, 30, 0.4)

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "p.dxf"), Config(), preview_path=str(tmp_path / "p.png"))
    assert r["preprocess"]["mended"] == 1
    img = cv2.imread(str(tmp_path / "p.png"))
    red = np.all(img == preview.REJECTED_BGR, axis=2)
    amber = np.all(img == preview.MENDED_BGR, axis=2)
    assert not red.any(), "nothing was thrown away"
    assert amber.any()


def test_open_line_with_a_break_stays_broken(tmp_path):
    def draw(img):
        cv2.line(img, (mm(20), mm(60)), (mm(100), mm(60)), 0, mm(0.4))
        cv2.rectangle(img, (mm(60), mm(55)), (mm(60.4), mm(65)), 255, -1)

    r = convert(write_scan(tmp_path, draw), str(tmp_path / "line.dxf"),
                Config(mode="centerline"))
    assert r["preprocess"]["mended"] == 0
    assert r["paths"] == 2


# --- DXF hygiene: the actual Onshape requirement --------------------------

def test_dxf_contains_only_geometry_on_one_layer(tmp_path):
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    out = str(tmp_path / "clean.dxf")
    convert(src, out, Config())

    msp = ezdxf.readfile(out).modelspace()
    assert len(msp.query("POINT")) == 0, "stray points are what break the import"
    assert len(msp.query("INSERT")) == 0
    assert {e.dxftype() for e in msp} == {"LWPOLYLINE"}
    assert {e.dxf.layer for e in msp} == {"PROFILE"}


def test_dxf_declares_millimetres(tmp_path):
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(20), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    out = str(tmp_path / "u.dxf")
    convert(src, out, Config())
    doc = ezdxf.readfile(out)
    assert doc.header["$INSUNITS"] == 4
    assert doc.header["$MEASUREMENT"] == 1


def test_spline_output_is_readable(tmp_path):
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    out = str(tmp_path / "s.dxf")
    convert(src, out, Config(entity="spline"))
    assert len(ezdxf.readfile(out).modelspace().query("SPLINE")) >= 1


# --- helpers --------------------------------------------------------------

def test_resample_and_smooth_preserve_endpoints():
    pts = np.array([[0.0, 0.0], [0.0, 10.0], [0.0, 20.0]])
    out = vectorize.smooth(vectorize.resample(pts, 1.0), 5, closed=False)
    assert out[0] == pytest.approx(pts[0])
    assert out[-1] == pytest.approx(pts[-1])


def test_dpi_read_from_metadata(tmp_path):
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(20), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "d.dxf"), Config())
    assert r["dpi"] == 300.0
    assert r["dpi_source"] == "image metadata"


def test_dpi_override_wins(tmp_path):
    def draw(img):
        cv2.circle(img, (mm(60), mm(60)), mm(20), 0, mm(0.5))

    src = write_scan(tmp_path, draw)
    r = convert(src, str(tmp_path / "d.dxf"), Config(dpi=150))
    assert r["dpi"] == 150.0
    # Half the DPI, so the same pixels describe twice the millimetres.
    assert r["extents_mm"]["width_mm"] == pytest.approx(80.0, abs=1.0)


# --- the real scan --------------------------------------------------------

@pytest.mark.skipif(not os.path.exists(os.path.join(SAMPLES, "cl_35_profile.png")),
                    reason="sample scan not present")
def test_real_scan_matches_hand_cleaned_version(tmp_path):
    """The dirty original must yield the same geometry as the Paint cleanup."""
    cfg = Config(mode="centerline")
    raw = convert(os.path.join(SAMPLES, "cl_35_profile.png"),
                  str(tmp_path / "raw.dxf"), cfg)
    cleaned = convert(os.path.join(SAMPLES, "cl_35_profile_cleaned.png"),
                      str(tmp_path / "cleaned.dxf"), cfg)

    assert raw["paths"] == cleaned["paths"] == 4
    assert raw["vectorize"]["closed"] == 1
    assert raw["preprocess"]["dropped_border"] >= 1

    for key in ("width_mm", "height_mm"):
        assert raw["extents_mm"][key] == pytest.approx(
            cleaned["extents_mm"][key], abs=0.5)
