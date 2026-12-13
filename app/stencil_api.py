"""Quilting stencils from the editor's selected shapes.

Stateless like /api/export: the editor posts the paths it wants stencils for,
so nothing depends on the upload still being on the server. Preview returns
the stencils and the line the machine will sew; export returns a 3MF for the
slicer or a DXF of the stencil outlines.
"""

from __future__ import annotations

import os
import shutil
import tempfile

import numpy as np
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from dxfconv import Config, dxfout, stencil, threemf

from .editing import WORKDIR, Path

router = APIRouter(prefix="/api/stencil", tags=["stencil"])

MAX_PATHS = 100
MAX_POINTS = 20_000
"""Per request. The tree on a Letter-size template is about 900 points."""


class StencilRequest(BaseModel):
    paths: list[Path]
    offset_mm: float = Field(6.35, ge=0, le=50)
    """0: the stencil is the shape itself, to trace round and sew by hand."""
    kind: str = Field("both", pattern="^(outside|inside|both)$")
    border_mm: float = Field(25.4, ge=2, le=100)
    thickness_mm: float = Field(6.35, ge=0.5, le=50)
    filename: str = "stencil"
    choices: list[str] | None = None
    """Export only: per shape, in preview order, "outside", "inside" or "none"."""


def _build(req: StencilRequest):
    if len(req.paths) > MAX_PATHS:
        raise HTTPException(413, f"Select at most {MAX_PATHS} shapes at a time.")
    if sum(len(p.points) for p in req.paths) > MAX_POINTS:
        raise HTTPException(413, "Those shapes are too detailed for one stencil request.")
    shapes, skipped = stencil.shapes_from_paths(
        [(np.asarray(p.points, dtype=float), p.closed) for p in req.paths])
    if req.choices is not None:
        # Same paths in, same shapes out, in the same order as the preview.
        if len(req.choices) != len(shapes) or any(
                c not in ("outside", "inside", "none") for c in req.choices):
            raise HTTPException(409, "The shapes changed since the preview — preview again.")
    results = []
    for n, shape in enumerate(shapes):
        kinds = ([req.choices[n]] if req.choices is not None
                 else ["outside", "inside"] if req.kind == "both" else [req.kind])
        made = {}
        if "outside" in kinds:
            made["outside"] = stencil.outside(shape.polygon, req.offset_mm)
        if "inside" in kinds:
            made["inside"] = stencil.inside(shape.polygon, req.offset_mm, req.border_mm)
        results.append((shape, made))
    return results, skipped


@router.post("/preview")
def preview(req: StencilRequest):
    results, skipped = _build(req)
    shapes = []
    for n, (shape, made) in enumerate(results, 1):
        x0, y0, x1, y1 = shape.polygon.bounds
        entry = {"number": n, "paths": shape.paths,
                 "width_mm": round(x1 - x0, 2), "height_mm": round(y1 - y0, 2),
                 "shape": stencil.rings(shape.polygon)}
        for kind, st in made.items():
            entry[kind] = {
                "ok": st.ok,
                "solid": stencil.rings(st.solid),
                "sewn": stencil.rings(st.sewn),
                "max_off_mm": None if st.max_off_mm is None else round(st.max_off_mm, 2),
                "pieces": st.pieces,
                "summary": stencil.describe(st),
                "notes": st.notes,
            }
        # Closest to the shape, but a stencil in pieces (the machine can't
        # follow it in one pass) only wins when there's nothing else.
        ok = [k for k, st in made.items() if st.ok]
        entry["best"] = (min(ok, key=lambda k: (made[k].pieces > 1, made[k].max_off_mm))
                         if ok else None)
        shapes.append(entry)
    return {"shapes": shapes,
            "skipped": [{"path": s.path, "reason": s.reason} for s in skipped]}


@router.post("/export/{fmt}")
def export(fmt: str, req: StencilRequest):
    if fmt not in ("3mf", "dxf"):
        raise HTTPException(404, "Export as 3mf or dxf.")
    results, _ = _build(req)
    made = [(n, kind, st) for n, (_, m) in enumerate(results, 1)
            for kind, st in m.items() if st.ok]
    if not made:
        raise HTTPException(400, "No stencil to export: select closed shapes, and check the "
                                 "preview for shapes too small for this offset.")
    # ASCII only: the 3MF's header is Latin-1, and a name it can't carry is a 500.
    safe = "".join(c for c in req.filename if c.isascii() and (c.isalnum() or c in "-_")) or "stencil"

    if fmt == "3mf":
        parts = [threemf.extrude(stencil.polygons(st.solid), req.thickness_mm,
                                 f"Shape {n} - {kind}")
                 for n, kind, st in made]
        data = threemf.write_3mf(threemf.arrange(parts))
        return Response(data, media_type="model/3mf",
                        headers={"Content-Disposition": f'attachment; filename="{safe}.3mf"'})

    # Laid out like the 3MF: inside plates overlap where they lie on the page,
    # and a cut from overlapping outlines spoils both plates.
    paths, meta = [], []
    shifts = threemf.layout([st.solid.bounds for _, _, st in made])
    for (n, kind, st), (dx, dy) in zip(made, shifts):
        for ring in stencil.rings(st.solid):
            paths.append((np.asarray(ring[:-1], dtype=float) + [dx, dy], True))
            meta.append({"layer": f"STENCIL_{kind.upper()}", "color": None, "kind": "poly"})
    os.makedirs(WORKDIR, exist_ok=True)
    out_dir = tempfile.mkdtemp(prefix="stencil-", dir=WORKDIR)
    try:
        out = os.path.join(out_dir, "stencil.dxf")
        dxfout.write_dxf(paths, out, Config(), meta)
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise
    return FileResponse(out, media_type="application/dxf", filename=f"{safe}.dxf",
                        background=BackgroundTask(shutil.rmtree, out_dir, True))
