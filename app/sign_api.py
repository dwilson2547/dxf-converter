"""Multi-colour signs from the editor's paths: a coloured 3MF.

Stateless like /api/stencil: the editor posts the visible paths (with their
layers and colours) and the settings. Preview returns each colour's region to
draw and what will merge; export returns the 3MF for Bambu Studio.
"""

from __future__ import annotations

import numpy as np
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from dxfconv import sign, threemf

from .editing import Path

router = APIRouter(prefix="/api/sign", tags=["sign"])

MAX_PATHS = 2_000
MAX_POINTS = 100_000
"""Per request. The Seeburg badge in photo mode is 18 paths, about 1,300 points."""


class SignRequest(BaseModel):
    paths: list[Path]
    base_color: str = "#ffffff"
    colors: dict[str, str] = {}
    """Layer -> '#rrggbb', overriding the colour photo mode found."""
    merge_de: float = Field(sign.MERGE_DE, ge=0, le=100)
    backing_mm: float = Field(2.0, ge=0, le=50)
    layer_mm: float = Field(0.6, ge=0.1, le=20)
    style: str = Field("flush", pattern="^(flush|raised)$")
    filename: str = "sign"

    @field_validator("base_color")
    @classmethod
    def _base(cls, v: str) -> str:
        h = sign.norm_hex(v)
        if h is None:
            raise ValueError("pick a base colour")
        return h

    @field_validator("colors")
    @classmethod
    def _colors(cls, v: dict[str, str]) -> dict[str, str]:
        return {k: sign.norm_hex(c) for k, c in v.items()}


def _build(req: SignRequest) -> sign.Sign:
    if len(req.paths) > MAX_PATHS:
        raise HTTPException(413, f"A sign takes at most {MAX_PATHS} paths.")
    if sum(len(p.points) for p in req.paths) > MAX_POINTS:
        raise HTTPException(413, "Those paths are too detailed for one sign request.")
    if req.style == "raised" and req.backing_mm <= 0:
        raise HTTPException(422, "Raised colours need a backing to stand on: set a backing "
                                 "thickness, or choose Flush.")
    s = sign.build([(np.asarray(p.points, dtype=float), p.closed, p.layer, p.color)
                    for p in req.paths], req.base_color, req.merge_de, req.colors)
    if s.outline.is_empty:
        raise HTTPException(400, "Nothing to print: no closed path encloses anything.")
    return s


@router.post("/preview")
def preview(req: SignRequest):
    s = _build(req)
    x0, y0, x1, y1 = s.outline.bounds
    main = max(sign.polygons(s.outline), key=lambda p: p.area).area
    return {
        "width_mm": round(x1 - x0, 2), "height_mm": round(y1 - y0, 2),
        "thickness_mm": round(req.backing_mm + req.layer_mm, 2),
        "colours": s.colours, "max_colours": sign.MAX_COLOURS,
        "outline": sign.rings(s.outline),
        "base": {"color": s.base_color, "layers": s.base_layers,
                 "area_mm2": round(s.base.area, 1), "rings": sign.rings(s.base)},
        "groups": [{"color": g.color, "layers": g.layers, "paths": g.paths,
                    "area_mm2": round(g.area, 1), "rings": sign.rings(g.region)}
                   for g in s.groups],
        "apart": [{"x_mm": round(p.centroid.x, 2), "y_mm": round(p.centroid.y, 2),
                   "area_mm2": round(p.area, 2), "speck": p.area < 0.01 * main}
                  for p in s.apart],
        "skipped": [{"path": i, "reason": r} for i, r in s.skipped],
    }


@router.post("/export/3mf")
def export(req: SignRequest):
    s = _build(req)
    parts = sign.solids(s, req.backing_mm, req.layer_mm, req.style == "raised")
    if not parts:
        raise HTTPException(400, "Nothing to print.")
    # ASCII only: the header is Latin-1, and a name it can't carry is a 500.
    safe = "".join(c for c in req.filename if c.isascii() and (c.isalnum() or c in "-_")) or "sign"
    data = threemf.write_colored_3mf(parts, safe)
    return Response(data, media_type="model/3mf",
                    headers={"Content-Disposition": f'attachment; filename="{safe}.3mf"'})
