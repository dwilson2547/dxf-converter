"""What the anonymous routes and the saved-scan routes share: the request
models, running a conversion, and writing an export. One implementation, so a
saved scan converts and exports exactly as an anonymous upload does.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time

import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, Field

from dxfconv import Config, dxfout, pdf
from dxfconv.pipeline import apply_origin, extract
from dxfconv.preprocess import MEND_MAX_MM

WORKDIR = os.path.join(tempfile.gettempdir(), "dxfconv-uploads")
ALLOWED = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
"""Upload extensions. A PDF is rendered to a PNG at upload (dxfconv.pdf), so
everything past the upload only ever sees images."""
MAX_BYTES = 60 * 1024 * 1024

# One conversion at a time. A photo-mode run on a phone-sized image peaks near
# 1 GB; the editor can fire a second request (eyedropper, Re-detect) before the
# first finishes, and two at once is what got the pod OOM-killed.
CONVERT_LOCK = threading.Lock()
# A queued conversion gives up after this long rather than piling up threads
# behind a busy one; the public site would otherwise let anyone stack them.
CONVERT_WAIT_S = float(os.environ.get("CONVERT_WAIT_S") or 60)

# The temp area (an emptyDir with a 2 Gi limit in the cluster; exceeding it
# gets the pod evicted). Uploads idle longer than UPLOAD_TTL_S are removed, and
# the oldest go first when a new one would push the total past the budget.
UPLOAD_TTL_S = float(os.environ.get("UPLOAD_TTL_S") or 6 * 3600)
WORKDIR_BUDGET = int(os.environ.get("WORKDIR_BUDGET_MB") or 1536) * 1024 * 1024
_room_lock = threading.Lock()


class Settings(BaseModel):
    source: str = "scan"
    fit_mm: float | None = None
    colors: int = 0             # below 2 = auto
    inks: list[str] = []
    circles: bool = True
    square: bool = False
    upsample: int = 0
    dpi: float | None = None
    scale: float = 1.0
    # Morphology sizes are bounded: each costs time under the one conversion
    # slot, and mending's pairing grows with the square of its reach.
    flatten_mm: float = Field(3.0, ge=0, le=10)
    threshold: str = "otsu"
    threshold_value: int = 200
    close_gaps_mm: float = Field(0.0, ge=0, le=2)
    mend_breaks_mm: float = Field(1.0, ge=0, le=MEND_MAX_MM)
    border_margin_mm: float = 3.0
    min_area_mm2: float = 0.30
    min_length_mm: float = 6.0
    mode: str = "outline"
    prune_spur_mm: float = 1.5
    smooth_mm: float = 0.6
    simplify_mm: float = 0.05

    def to_config(self) -> Config:
        return Config(**self.model_dump())


class Path(BaseModel):
    points: list[list[float]]
    closed: bool = False
    layer: str | None = None
    color: str | None = None
    kind: str = "poly"          # "circle" is written as a true CIRCLE


class ExportRequest(BaseModel):
    paths: list[Path]
    origin: str = "bbox"
    entity: str = "lwpolyline"
    layer: str = "PROFILE"
    scale: float = 1.0
    filename: str = "profile"


def render_pdf(data: bytes) -> "pdf.PdfPage":
    """A PDF upload as a PNG. It takes the conversion slot: a big page costs
    about as much memory as a conversion, and the same timeout keeps renders
    from piling up threads."""
    if not CONVERT_LOCK.acquire(timeout=CONVERT_WAIT_S):
        raise HTTPException(503, "The converter is busy — try again in a minute.")
    try:
        page = pdf.render_first_page(data)
    except pdf.PdfError as exc:
        raise HTTPException(400, str(exc))
    finally:
        CONVERT_LOCK.release()
    if len(page.png) > MAX_BYTES:
        raise HTTPException(413, "That PDF page renders too large (60 MB max).")
    return page


def upload_path(upload_id: str) -> str:
    """The local file of an anonymous upload."""
    if not upload_id or not upload_id.isalnum():
        raise HTTPException(400, "Bad upload id.")
    folder = os.path.join(WORKDIR, upload_id)
    if not os.path.isdir(folder):
        raise HTTPException(404, "Upload not found — re-upload the file.")
    try:
        os.utime(folder)                # in use: keep it from expiring
    except OSError:
        pass
    for name in os.listdir(folder):
        if name.startswith("scan"):
            return os.path.join(folder, name)
    raise HTTPException(404, "Upload not found — re-upload the file.")


def _cache_dirs() -> list[tuple[float, int, str]]:
    """(mtime, bytes, path) for each anonymous upload and saved-scan cache.
    Export dirs are left alone: they live for one response."""
    out = []
    roots = [WORKDIR, os.path.join(WORKDIR, "saved")]
    for root in roots:
        try:
            names = os.listdir(root)
        except FileNotFoundError:
            continue
        for name in names:
            path = os.path.join(root, name)
            if not name.isalnum() or not os.path.isdir(path):
                continue
            size = 0
            for dirpath, _, files in os.walk(path):
                for f in files:
                    try:
                        size += os.path.getsize(os.path.join(dirpath, f))
                    except OSError:
                        pass
            try:
                out.append((os.path.getmtime(path), size, path))
            except OSError:
                pass
    return out


def make_room(nbytes: int) -> None:
    """Drop expired uploads, then the oldest, until nbytes more fit in the
    budget. 503 if it still can't fit."""
    with _room_lock:
        now = time.time()
        dirs = []
        for mtime, size, path in _cache_dirs():
            if now - mtime > UPLOAD_TTL_S:
                shutil.rmtree(path, ignore_errors=True)
            else:
                dirs.append((mtime, size, path))
        total = sum(size for _, size, _ in dirs)
        for _, size, path in sorted(dirs):
            if total + nbytes <= WORKDIR_BUDGET:
                break
            shutil.rmtree(path, ignore_errors=True)
            total -= size
        if total + nbytes > WORKDIR_BUDGET:
            raise HTTPException(503, "The server is out of room for uploads — try again later.")


def convert_file(src: str, settings: Settings) -> dict:
    """Run the pipeline on a local image and shape the editor's response."""
    if not CONVERT_LOCK.acquire(timeout=CONVERT_WAIT_S):
        raise HTTPException(503, "The converter is busy — try again in a minute.")
    try:
        paths_mm, _, _, page, report = extract(src, settings.to_config())
    except Exception as exc:                       # noqa: BLE001
        raise HTTPException(422, f"Conversion failed: {exc}") from exc
    finally:
        CONVERT_LOCK.release()

    rejects = [r for r in report["preprocess"].get("rejects", [])]
    px_per_mm = report["preprocess"]["px_per_mm"] / settings.scale

    pre, meta = report["preprocess"], report["meta"]
    return {
        "page": page,
        "paths": [{"points": np.asarray(p).round(4).tolist(), "closed": bool(c),
                   "layer": m["layer"], "color": m["color"], "kind": m["kind"]}
                  for (p, c), m in zip(paths_mm, meta)],
        "report": {
            "source": report["source"],
            "layers": pre.get("layers"),
            "palette": pre.get("palette"),
            "dropped_halo": pre.get("dropped_halo", 0),
            "dropped_contrast": pre.get("dropped_contrast", 0),
            "circles": report["vectorize"].get("circles", 0),
            "dpi": report["dpi"],
            "dpi_source": report["dpi_source"],
            "kept": report["preprocess"]["kept"],
            "dropped_border": report["preprocess"]["dropped_border"],
            "dropped_small": report["preprocess"]["dropped_small"],
            "mended": report["preprocess"].get("mended", 0),
            "dropped_short": report["vectorize"]["dropped_short"],
            "dropped_spur": report["vectorize"]["dropped_spur"],
            "paths": len(paths_mm),
            "vertices": report["vectorize"]["vertices"],
        },
        # Boxes for the artifacts the filters threw out, in page millimetres,
        # so the editor can show what it removed rather than just claiming it.
        "rejects": [{
            "reason": r["reason"],
            "x_mm": r["bbox"][0] / px_per_mm,
            "y_mm": page["height_mm"] - (r["bbox"][1] + r["bbox"][3]) / px_per_mm,
            "w_mm": r["bbox"][2] / px_per_mm,
            "h_mm": r["bbox"][3] / px_per_mm,
        } for r in rejects],
    }


def export_response(req: ExportRequest):
    """Write the DXF into a fresh temp dir and send it; the dir is removed
    once the response has gone out. Needs nothing but the posted paths, so a
    server restart can't stop anyone downloading what's in their editor."""
    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask
    os.makedirs(WORKDIR, exist_ok=True)
    out_dir = tempfile.mkdtemp(prefix="export-", dir=WORKDIR)
    try:
        out, name = write_export(req, out_dir)
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise
    return FileResponse(out, media_type="application/dxf", filename=name,
                        background=BackgroundTask(shutil.rmtree, out_dir, True))


def write_export(req: ExportRequest, out_dir: str) -> tuple[str, str]:
    """Write the DXF for an export request. Returns (path, download name)."""
    keep = [p for p in req.paths if len(p.points) >= 2]
    paths = [(np.asarray(p.points, dtype=float) * req.scale, p.closed) for p in keep]
    if not paths:
        raise HTTPException(400, "Nothing to export.")
    meta = [{"layer": p.layer or req.layer, "color": p.color, "kind": p.kind}
            for p in keep]

    paths = apply_origin(paths, req.origin)

    cfg = Config(entity=req.entity, layer=req.layer, origin=req.origin)
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "out.dxf")
    dxfout.write_dxf(paths, out, cfg, meta)

    safe = "".join(c for c in req.filename if c.isalnum() or c in "-_") or "profile"
    return out, f"{safe}.dxf"
