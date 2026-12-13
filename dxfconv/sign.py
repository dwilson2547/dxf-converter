"""Multi-colour signs: the editor's coloured paths -> one solid per colour.

Each layer of paths is a colour (photo mode gives a layer per ink, with the
colour it found). A layer's paths are filled even-odd, so a ring's two circles
make a band and a letter's counter stays open. The sign's shape is everything
the paths enclose (photo mode's OUTLINE silhouette included); whatever no
colour covers is the base colour.

Colours closer than `merge_de` (CIE76 distance in Lab) print as one filament,
so lettering doesn't come out as a handful of near-identical shades, and a
colour close to the base colour is printed as the base. Where two colours
overlap, the smaller one wins: detail sits on top of the field round it.

Printed face up: an optional backing in the base colour, then a colour layer in
which each colour is its own part.
- **flush**: the colour layer covers the whole sign, base colour included, so
  the face is flat (an inlay). With no backing this is a flat mosaic, every
  piece the same thickness.
- **raised**: only the colours are printed in the colour layer, standing proud
  of the backing.

Coordinates are page millimetres, Y up, as everywhere else.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

MAX_COLOURS = 8
"""Filaments in one print on his dad's printer."""

MERGE_DE = 12.0
"""Default: colours closer than this (CIE76) are one filament."""

MIN_PIECE_MM2 = 0.05
"""Slivers left by overlapping colours smaller than this are dropped."""

OUTLINE_LAYER = "OUTLINE"
"""Photo mode's silhouette: it shapes the sign but is not a colour."""

DEFAULT_COLOUR = "#202020"
"""For paths that carry no colour (a pen scan)."""


@dataclass
class Group:
    color: str                      # '#rrggbb', the filament
    layers: list[str]               # editor layers printed in it
    paths: list[int]
    region: Polygon | MultiPolygon

    @property
    def area(self) -> float:
        return float(self.region.area)


@dataclass
class Sign:
    outline: Polygon | MultiPolygon             # the whole sign
    base_color: str
    base: Polygon | MultiPolygon                # outline minus every colour
    groups: list[Group]                         # disjoint, largest first
    base_layers: list[str] = field(default_factory=list)   # merged into the base
    skipped: list[tuple[int, str]] = field(default_factory=list)

    @property
    def apart(self) -> list[Polygon]:
        """Pieces of the sign standing apart from its biggest piece, smallest
        first: lettering with no backing, or a speck left on the photo."""
        parts = sorted(polygons(self.outline), key=lambda p: p.area)
        return parts[:-1]

    @property
    def colours(self) -> int:
        return 1 + len(self.groups)


# --- colour -------------------------------------------------------------------

def norm_hex(c: str | None) -> str | None:
    if not c:
        return None
    h = c.strip().lstrip("#").lower()
    if len(h) != 6 or any(ch not in "0123456789abcdef" for ch in h):
        raise ValueError(f"bad colour {c!r}; use #rrggbb")
    return f"#{h}"


def lab(c: str) -> np.ndarray:
    """sRGB '#rrggbb' -> CIE L*a*b* (D65)."""
    h = norm_hex(c)
    rgb = np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], float) / 255
    rgb = np.where(rgb > 0.04045, ((rgb + 0.055) / 1.055) ** 2.4, rgb / 12.92)
    xyz = np.array([[0.4124, 0.3576, 0.1805],
                    [0.2126, 0.7152, 0.0722],
                    [0.0193, 0.1192, 0.9505]]) @ rgb
    xyz /= np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.array([116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])])


def delta_e(a: str, b: str) -> float:
    return float(np.linalg.norm(lab(a) - lab(b)))


# --- geometry -----------------------------------------------------------------

def build(paths, base_color: str, merge_de: float = MERGE_DE,
          colors: dict[str, str] | None = None) -> Sign:
    """`paths`: (points Nx2, closed, layer, color) per editor path.
    `colors` overrides a layer's colour (the editor's swatches)."""
    base_color = norm_hex(base_color)
    colors = {k: norm_hex(v) for k, v in (colors or {}).items()}
    skipped: list[tuple[int, str]] = []
    fills: list[Polygon] = []                      # every path, filled: the outline
    layers: dict[str, dict] = {}
    for i, (pts, closed, layer, color) in enumerate(paths):
        pts = np.asarray(pts, dtype=float)
        if not closed or len(pts) < 3:
            skipped.append((i, "open"))
            continue
        poly = _filled(pts)
        if poly is None:
            skipped.append((i, "empty"))
            continue
        fills.append(poly)
        layer = layer or "PROFILE"
        if layer == OUTLINE_LAYER:
            continue
        entry = layers.setdefault(layer, {"color": None, "polys": [], "paths": []})
        entry["color"] = entry["color"] or _path_colour(color)
        entry["polys"].append(poly)
        entry["paths"].append(i)

    outline = _clean(unary_union(fills)) if fills else Polygon()

    # Even-odd within a layer: each path flips inside and outside.
    found = []
    for name, e in layers.items():
        region = Polygon()
        for p in sorted(e["polys"], key=lambda p: -p.area):
            region = region.symmetric_difference(p)
        region = _clean(region.intersection(outline))
        if not region.is_empty:
            found.append(Group(colors.get(name) or e["color"] or DEFAULT_COLOUR,
                               [name], list(e["paths"]), region))

    # One filament per colour: largest first, so a group takes the colour of
    # the biggest area it joins. The base colour is fixed: a layer close to it
    # keeps its region, as base, so it still cuts through a colour around it.
    found.sort(key=lambda g: -g.area)
    groups: list[Group] = []
    as_base: list[Group] = []
    for g in found:
        if delta_e(g.color, base_color) < merge_de:
            as_base.append(g)
            continue
        into = next((m for m in groups if delta_e(g.color, m.color) < merge_de), None)
        if into is None:
            groups.append(g)
        else:
            into.layers += g.layers
            into.paths += g.paths
            into.region = _clean(unary_union([into.region, g.region]))

    # Disjoint: the smaller colour wins where two overlap, base included.
    taken = Polygon()
    for g in sorted(groups + as_base, key=lambda g: g.area):
        g.region = _clean(g.region.difference(taken))
        taken = unary_union([taken, g.region])
    groups = [g for g in groups if not g.region.is_empty]
    groups.sort(key=lambda g: -g.area)
    coloured = unary_union([g.region for g in groups]) if groups else Polygon()
    base = _clean(outline.difference(coloured))
    base_layers = [name for g in as_base for name in g.layers]
    return Sign(outline, base_color, base, groups, base_layers, skipped)


def _path_colour(c: str | None) -> str | None:
    """A path's own colour, or None when it has none we can read: it is then
    printed in DEFAULT_COLOUR, which the editor's swatch can change."""
    try:
        return norm_hex(c)
    except ValueError:
        return None


@dataclass
class Solid:
    name: str
    color: str
    vertices: np.ndarray
    triangles: np.ndarray


def solids(sign: Sign, backing_mm: float, layer_mm: float, raised: bool) -> list[Solid]:
    """The parts to print, each one colour, in place (they fit together)."""
    import manifold3d

    if raised and backing_mm <= 0:
        raise ValueError("Raised colours need a backing to stand on.")
    if layer_mm <= 0:
        raise ValueError("The colour layer needs a thickness.")

    def prism(geom, z0: float, height: float):
        contours = []
        for p in polygons(geom):
            contours.append(np.asarray(p.exterior.coords, dtype=float)[:-1])
            contours.extend(np.asarray(r.coords, dtype=float)[:-1] for r in p.interiors)
        if not contours:
            return None
        m = manifold3d.CrossSection(contours).extrude(float(height))
        return m.translate([0.0, 0.0, float(z0)]) if z0 else m

    out: list[Solid] = []

    def add(name, color, m):
        if m is None or m.is_empty():
            return
        mesh = m.to_mesh()
        out.append(Solid(name, color, np.asarray(mesh.vert_properties)[:, :3].astype(float),
                         np.asarray(mesh.tri_verts).astype(np.int64)))

    base_parts = []
    if backing_mm > 0:
        base_parts.append(prism(sign.outline, 0.0, backing_mm))
    if not raised:
        base_parts.append(prism(sign.base, backing_mm, layer_mm))
    base_parts = [m for m in base_parts if m is not None]
    if base_parts:
        base = base_parts[0]
        for m in base_parts[1:]:
            base = base + m
        add("Base", sign.base_color, base)
    for n, g in enumerate(sign.groups, 1):
        add(f"Colour {n}", g.color, prism(g.region, backing_mm, layer_mm))
    return out


def polygons(geom) -> list[Polygon]:
    """Each polygon of a (multi)polygon, exterior CCW and holes CW."""
    if geom is None or geom.is_empty:
        return []
    return [orient(p, 1.0) for p in getattr(geom, "geoms", [geom]) if isinstance(p, Polygon)]


def rings(geom) -> list[list[list[float]]]:
    """Every ring of a (multi)polygon as a closed list of [x, y]."""
    out = []
    for p in polygons(geom):
        for ring in [p.exterior, *p.interiors]:
            out.append(np.asarray(ring.coords).round(4).tolist())
    return out


# --- helpers ------------------------------------------------------------------

def _filled(pts: np.ndarray) -> Polygon | None:
    poly = Polygon(pts)
    if not poly.is_valid:
        fixed = poly.buffer(0)
        parts = [p for p in getattr(fixed, "geoms", [fixed]) if isinstance(p, Polygon)]
        poly = max(parts, key=lambda p: p.area) if parts else None
    if poly is None or poly.is_empty or poly.area <= 0:
        return None
    return Polygon(poly.exterior)


def _clean(geom):
    """Polygons only, no slivers."""
    if geom is None or geom.is_empty:
        return Polygon()
    parts = [p for p in getattr(geom, "geoms", [geom])
             if isinstance(p, (Polygon, MultiPolygon))]
    flat = [q for p in parts for q in getattr(p, "geoms", [p])]
    keep = [p for p in flat if p.area >= MIN_PIECE_MM2]
    if not keep:
        return Polygon()
    return keep[0] if len(keep) == 1 else MultiPolygon(keep)
