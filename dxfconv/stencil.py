"""Quilting stencils: templates a sewing-machine foot rides against.

The foot holds the needle a fixed distance (the offset) from the stencil's
edge, so the needle traces the stencil grown or shrunk by that distance. The
foot is round, so that is an offset by a disc:

- an **outside** stencil is a solid the foot rides around. It is the shape
  shrunk by the offset, and the needle traces it grown back. Points sticking
  out come back rounded, and parts narrower than twice the offset are lost;
- an **inside** stencil is a window in a plate that the foot rides inside. The
  window is the shape grown by the offset, and the needle traces it shrunk
  back. Points stay sharp; notches cutting in come back rounded.

Neither is exact for every shape, so each result carries the line the machine
will actually sew and how far it strays from the shape (``max_off_mm``).

An offset of 0 makes both the shape itself (a solid, or a window that size), for
tracing the line onto the fabric and sewing it by hand when no foot fits.

Coordinates are page millimetres, Y up, as everywhere else.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.polygon import orient

QUAD_SEGS = 16
"""Arc segments per quarter circle in offsets (0.6 mm apart at 1/4 in)."""

TRUE_MM = 0.5
"""A sewn line within this of the shape counts as sewing true."""

LINE_WIDTH_MM = 2.0
"""Two nested outlines this far apart on average are the two edges of one
drawn line (outline mode gives both), not a shape and a hole. On average:
at a sharp tip the inner edge stops well short of the outer one (6 mm on a
printed tree's points, from a 0.3 mm line)."""

THIN_MM = 1.0
"""Area over perimeter below this: the outline runs round both edges of an
unclosed line, so it encloses nothing (a hairline break in the line)."""


@dataclass
class Shape:
    polygon: Polygon
    paths: list[int]                    # editor path indices it came from
    paired: bool = False                # already took in its line's other edge


@dataclass
class Skipped:
    path: int
    reason: str                         # "open" | "thin"


@dataclass
class Stencil:
    kind: str                           # "outside" | "inside"
    solid: Polygon | MultiPolygon | None  # what gets printed
    edge: Polygon | MultiPolygon | None   # what the foot rides against
    sewn: Polygon | MultiPolygon | None   # what the needle traces
    max_off_mm: float | None
    pieces: int
    notes: list[str] = field(default_factory=list)
    offset: float = 0.0

    @property
    def ok(self) -> bool:
        return self.solid is not None and not self.solid.is_empty


def shapes_from_paths(paths) -> tuple[list[Shape], list[Skipped]]:
    """Closed editor paths -> filled shapes to make stencils from.

    `paths` is a list of (points Nx2, closed). The two edges of one drawn line
    become one shape along the middle of the line.
    """
    polys, skipped = [], []
    for i, (pts, closed) in enumerate(paths):
        pts = np.asarray(pts, dtype=float)
        if not closed or len(pts) < 3:
            skipped.append(Skipped(i, "open"))
            continue
        poly = _filled(pts)
        if poly is None or poly.area < THIN_MM * poly.length:
            skipped.append(Skipped(i, "thin"))
            continue
        polys.append((i, poly))

    shapes: list[Shape] = []
    for i, poly in sorted(polys, key=lambda ip: -ip[1].area):
        outer = next((s for s in shapes if _other_edge(s, poly)), None)
        if outer is None:
            shapes.append(Shape(poly, [i]))
            continue
        # Middle of the line: half its width in from the outer edge.
        a = outer.polygon
        mid = a.buffer(-_line_width(a, poly) / 2, quad_segs=QUAD_SEGS)
        outer.polygon = _largest(mid) or a
        outer.paths.append(i)
        outer.paired = True
    return shapes, skipped


def outside(shape: Polygon, offset: float) -> Stencil:
    solid = shape.buffer(-offset, quad_segs=QUAD_SEGS)
    if solid.is_empty:
        return Stencil("outside", None, None, None, None, 0,
                       [f"Too narrow for an outside stencil: nothing is left after taking "
                        f"{_fmt(offset)} off every side."])
    sewn = solid.buffer(offset, quad_segs=QUAD_SEGS)
    pieces = _count(solid)
    st = Stencil("outside", solid, solid, sewn, _off(shape, sewn), pieces, offset=offset)
    if pieces > 1:
        st.notes.append(f"Splits into {pieces} pieces where the shape is narrower than "
                        f"{_fmt(2 * offset)}; the machine can't follow it in one pass.")
    return st


def inside(shape: Polygon, offset: float, border: float) -> Stencil:
    grown = shape.buffer(offset, quad_segs=QUAD_SEGS)
    # Notches narrower than twice the offset close over and leave islands the
    # foot can never reach; they would print as loose bits. Fill them.
    window = Polygon(_largest(grown).exterior)
    sewn = window.buffer(-offset, quad_segs=QUAD_SEGS)
    plate_edge = window.buffer(border, quad_segs=QUAD_SEGS)
    solid = Polygon(_largest(plate_edge).exterior, [window.exterior.coords])
    return Stencil("inside", solid, window, sewn, _off(shape, sewn), 1, offset=offset)


def describe(st: Stencil) -> str:
    """One line for the editor: does it sew true, and if not, by how much."""
    if not st.ok:
        return st.notes[0] if st.notes else "No stencil."
    if st.offset == 0:
        return ("The shape itself: trace round it." if st.kind == "outside"
                else "A window the shape's size: trace inside it.")
    if st.max_off_mm <= TRUE_MM:
        return f"Sews true (within {TRUE_MM} mm)."
    where = "points come out rounded" if st.kind == "outside" else "notches come out rounded"
    return f"{where[0].upper()}{where[1:]}: up to {st.max_off_mm:.1f} mm off the line."


def rings(geom) -> list[list[list[float]]]:
    """Every ring of a (multi)polygon as a closed list of [x, y]."""
    if geom is None or geom.is_empty:
        return []
    out = []
    for p in getattr(geom, "geoms", [geom]):
        for ring in [p.exterior, *p.interiors]:
            out.append(np.asarray(ring.coords).round(4).tolist())
    return out


def polygons(geom) -> list[Polygon]:
    """Each polygon of a (multi)polygon, exterior CCW and holes CW."""
    if geom is None or geom.is_empty:
        return []
    return [orient(p, 1.0) for p in getattr(geom, "geoms", [geom])]


# --- helpers ------------------------------------------------------------------

def _filled(pts: np.ndarray) -> Polygon | None:
    poly = Polygon(pts)
    if not poly.is_valid:
        poly = _largest(poly.buffer(0))
    if poly is None or poly.is_empty:
        return None
    return Polygon(poly.exterior)


def _other_edge(outer: Shape, poly: Polygon) -> bool:
    """A line has two edges: a shape that has its pair takes no third
    (two drawn circles close together stay two shapes)."""
    a = outer.polygon
    if outer.paired or poly.area < 0.5 * a.area or not a.contains(poly.representative_point()):
        return False
    return _line_width(a, poly) <= LINE_WIDTH_MM


def _line_width(outer: Polygon, inner: Polygon) -> float:
    """Average gap between two nested outlines: the area between them over
    their mean perimeter."""
    return (outer.area - inner.area) / ((outer.length + inner.length) / 2)


def _largest(geom) -> Polygon | None:
    if geom is None or geom.is_empty:
        return None
    parts = list(getattr(geom, "geoms", [geom]))
    parts = [p for p in parts if isinstance(p, Polygon)]
    return max(parts, key=lambda p: p.area) if parts else None


def _count(geom) -> int:
    return len(getattr(geom, "geoms", [geom])) if not geom.is_empty else 0


def _off(shape: Polygon, sewn) -> float:
    return float(shape.boundary.hausdorff_distance(sewn.boundary))


def _fmt(mm: float) -> str:
    inch = mm / 25.4
    return f"{mm:.1f} mm ({inch:.2f} in)"
