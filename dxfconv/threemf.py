"""Flat shapes -> extruded solids -> a 3MF file for the slicer.

Each part is its own object in the file, named, so the slicer lists them
separately (Bambu Studio, PrusaSlicer and Orca all read core 3MF). Solids come
from manifold3d, so they are closed and manifold by construction: no repair
step in the slicer. Units are millimetres.

A coloured file (`write_colored_3mf`, for signs) is one object made of parts,
each part an object of its own whose colour comes from an `m:colorgroup` (3MF
Materials extension) through `pid`/`pindex`. Bambu Studio 2.08.02 reads that
from a file it didn't write: it shows the colours, lets you pick a filament for
each, and gives every part its filament (source at tag v02.08.02.61:
`bbs_3mf.cpp` matches the tags `m:colorgroup` and `m:color` literally, so the
prefix must be `m`; `ObjColorDialog.cpp` `apply_volume_filament_ids`). 2.09
reads it too. One object, so the slicer keeps the parts where they are: as
separate objects it would drop each one onto the bed.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from xml.sax.saxutils import quoteattr

import numpy as np

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>
"""

RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
MATERIAL_NS = "http://schemas.microsoft.com/3dmanufacturing/material/2015/02"


@dataclass
class Part:
    name: str
    vertices: np.ndarray        # (n, 3) float, mm
    triangles: np.ndarray       # (m, 3) int, counter-clockwise seen from outside


def extrude(polygons, height: float, name: str) -> Part:
    """Polygons (exterior CCW, holes CW; see stencil.polygons) -> a solid."""
    import manifold3d

    contours = []
    for poly in polygons:
        contours.append(np.asarray(poly.exterior.coords, dtype=float)[:-1])
        contours.extend(np.asarray(r.coords, dtype=float)[:-1] for r in poly.interiors)
    if not contours:
        raise ValueError("nothing to extrude")
    solid = manifold3d.CrossSection(contours).extrude(float(height))
    mesh = solid.to_mesh()
    return Part(name, np.asarray(mesh.vert_properties)[:, :3].astype(float),
                np.asarray(mesh.tri_verts).astype(np.int64))


def layout(boxes, gap: float = 5.0, row_width: float = 250.0) -> list[tuple[float, float]]:
    """(x0, y0, x1, y1) per item -> the (dx, dy) that lays them out side by
    side in rows from (0, 0), tallest first, none overlapping. Stencils cut
    from one page often overlap where they lie (inside plates are wider than
    their shapes). The slicer can still re-arrange them onto its plates."""
    shifts: list[tuple[float, float]] = [(0.0, 0.0)] * len(boxes)
    x = y = row_h = 0.0
    for i in sorted(range(len(boxes)), key=lambda i: -(boxes[i][3] - boxes[i][1])):
        x0, y0, x1, y1 = boxes[i]
        w, h = x1 - x0, y1 - y0
        if x > 0 and x + w > row_width:
            x, y, row_h = 0.0, y + row_h + gap, 0.0
        shifts[i] = (x - x0, y - y0)
        x += w + gap
        row_h = max(row_h, h)
    return shifts


def arrange(parts: list[Part], **kw) -> list[Part]:
    """Parts moved by `layout`, in their original order."""
    boxes = [(*p.vertices[:, :2].min(axis=0), *p.vertices[:, :2].max(axis=0)) for p in parts]
    return [Part(p.name, p.vertices + np.array([dx, dy, 0.0]), p.triangles)
            for p, (dx, dy) in zip(parts, layout(boxes, **kw))]


def write_3mf(parts: list[Part]) -> bytes:
    model = io.StringIO()
    model.write('<?xml version="1.0" encoding="UTF-8"?>\n')
    model.write(f'<model unit="millimeter" xml:lang="en-US" xmlns="{CORE_NS}">\n <resources>\n')
    for oid, part in enumerate(parts, 1):
        _write_mesh_object(model, oid, part.name, part.vertices, part.triangles)
    model.write(' </resources>\n <build>\n')
    for oid in range(1, len(parts) + 1):
        model.write(f'  <item objectid="{oid}"/>\n')
    model.write(' </build>\n</model>\n')
    return _package(model.getvalue())


def write_colored_3mf(parts, name: str) -> bytes:
    """`parts`: objects with name, color ('#rrggbb'), vertices and triangles,
    in place. Written as one object `name` made of them."""
    colours = list(dict.fromkeys(p.color.lower() for p in parts))
    model = io.StringIO()
    model.write('<?xml version="1.0" encoding="UTF-8"?>\n')
    model.write(f'<model unit="millimeter" xml:lang="en-US" xmlns="{CORE_NS}" '
                f'xmlns:m="{MATERIAL_NS}">\n <resources>\n  <m:colorgroup id="1">\n')
    for c in colours:
        model.write(f'   <m:color color="{c.upper()}"/>\n')
    model.write('  </m:colorgroup>\n')
    for oid, part in enumerate(parts, 2):
        _write_mesh_object(model, oid, part.name, part.vertices, part.triangles,
                           f' pid="1" pindex="{colours.index(part.color.lower())}"')
    whole = len(parts) + 2
    model.write(f'  <object id="{whole}" name={quoteattr(name)} type="model">\n   <components>\n')
    for oid in range(2, whole):
        model.write(f'    <component objectid="{oid}"/>\n')
    model.write('   </components>\n  </object>\n </resources>\n <build>\n'
                f'  <item objectid="{whole}"/>\n </build>\n</model>\n')
    return _package(model.getvalue())


def _write_mesh_object(model, oid, name, vertices, triangles, extra=""):
    model.write(f'  <object id="{oid}" name={quoteattr(name)} type="model"{extra}>\n'
                '   <mesh>\n    <vertices>\n')
    for x, y, z in vertices:
        model.write(f'     <vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>\n')
    model.write('    </vertices>\n    <triangles>\n')
    for a, b, c in triangles:
        model.write(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n')
    model.write('    </triangles>\n   </mesh>\n  </object>\n')


def _package(model_xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("3D/3dmodel.model", model_xml)
    return buf.getvalue()
