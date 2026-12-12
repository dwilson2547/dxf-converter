"""Scan -> clean binary ink mask.

The job here is to end up with a mask containing pen strokes and nothing else.
Everything downstream assumes the mask is already honest.
"""

from __future__ import annotations

import numpy as np
import cv2
from PIL import Image


DEFAULT_DPI = 300.0


def load_gray(path: str, dpi_override: float | None = None):
    """Return (grayscale uint8, dpi, dpi_source)."""
    with Image.open(path) as im:
        meta_dpi = im.info.get("dpi")
        im = im.convert("L")
        gray = np.array(im)

    if dpi_override:
        return gray, float(dpi_override), "override"
    if meta_dpi and meta_dpi[0] and float(meta_dpi[0]) > 1:
        # Scanners write e.g. 299.9994; round to a sane nominal value.
        d = float(meta_dpi[0])
        nominal = min((72, 96, 150, 200, 300, 400, 600, 1200),
                      key=lambda n: abs(n - d))
        if abs(nominal - d) / nominal < 0.02:
            d = float(nominal)
        return gray, d, "image metadata"
    return gray, DEFAULT_DPI, "default (no metadata)"


def _odd(n: int) -> int:
    n = max(1, int(round(n)))
    return n if n % 2 else n + 1


def flatten_background(gray: np.ndarray, kernel_px: int) -> np.ndarray:
    """Divide out the paper.

    Closing with a kernel wider than the stroke erases the ink, leaving an
    estimate of the page itself (shading, tone, the grey wash a scanner lid
    leaves behind). Dividing by it normalises the paper to white and makes a
    single global threshold safe.
    """
    k = _odd(kernel_px)
    if k < 3:
        return gray
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE,
                          cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bg = np.maximum(bg, 1)
    flat = (gray.astype(np.float32) / bg.astype(np.float32)) * 255.0
    return np.clip(flat, 0, 255).astype(np.uint8)


def binarize(gray: np.ndarray, cfg, px_per_mm: float) -> np.ndarray:
    """Ink -> 255, paper -> 0."""
    if cfg.threshold == "fixed":
        _, bw = cv2.threshold(gray, cfg.threshold_value, 255, cv2.THRESH_BINARY_INV)
    elif cfg.threshold == "adaptive":
        block = _odd(px_per_mm * 6)
        bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY_INV, block, 10)
    else:
        blur = cv2.GaussianBlur(gray, (3, 3), 0)
        _, bw = cv2.threshold(blur, 0, 255,
                              cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return bw


def clean(bw: np.ndarray, cfg, px_per_mm: float):
    """Drop border artifacts and specks. Returns (mask, report)."""
    h, w = bw.shape
    report = {"kept": 0, "dropped_border": 0, "dropped_small": 0, "rejects": []}

    if cfg.close_gaps_mm > 0:
        k = _odd(cfg.close_gaps_mm * px_per_mm)
        bw = cv2.morphologyEx(
            bw, cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))

    margin = int(round(cfg.border_margin_mm * px_per_mm))
    min_area = cfg.min_area_mm2 * px_per_mm ** 2

    n, labels, stats, _ = cv2.connectedComponentsWithStats(bw, 8)
    keep = np.zeros(n, dtype=bool)
    in_band = _ink_in_band(labels, n, margin)

    for i in range(1, n):
        x, y, cw, ch, area = stats[i, :5]
        if _is_border_artifact(x, y, cw, ch, area, in_band[i], w, h, margin,
                               px_per_mm):
            report["dropped_border"] += 1
            report["rejects"].append(
                {"reason": "border", "bbox": [int(x), int(y), int(cw), int(ch)],
                 "area_px": int(area)})
            continue
        if area < min_area:
            report["dropped_small"] += 1
            report["rejects"].append(
                {"reason": "small", "bbox": [int(x), int(y), int(cw), int(ch)],
                 "area_px": int(area)})
            continue
        keep[i] = True
        report["kept"] += 1

    mask = np.where(keep[labels], 255, 0).astype(np.uint8)
    mask, mends = mend_breaks(mask, cfg.mend_breaks_mm * px_per_mm,
                              MEND_MIN_ENCLOSED_MM2 * px_per_mm ** 2)
    report["mended"] = len(mends)
    report["rejects"].extend({"reason": "mended", "bbox": b} for b in mends)
    return mask, report


MEND_MIN_ENCLOSED_MM2 = 20.0
"""A mend must close a loop round at least this much paper. Letter counters
and the slivers between shapes that nearly touch are smaller than this."""
MEND_MAX_BRIDGES = 3
"""A loop that needs more mends than this is a dashed or dotted line, drawn
open on purpose, not a solid line with a few faded spots."""


def mend_breaks(mask: np.ndarray, max_gap_px: float, min_enclosed_px: float):
    """Join breaks in a line where joining them closes a loop round a shape.

    Ink fades in places on a printed template, and a break of a fraction of a
    millimetre turns a ring (two edges, an inside and an outside) into one
    long thin loop round the line. Bridges are proposed two ways: a closing
    (fills breaks narrower than about the line is wide, and a line ending
    just short of another), and a stroke between line ends that face each
    other across a gap of up to `max_gap_px`, as wide as the line. Neither
    is trusted: a bridge is kept only when it separates paper that was one
    region into two pieces that are both large, using at most a few bridges
    per loop. Bridges between dashes, between letters and between shapes
    that nearly touch close nothing large, or need many bridges, and are
    left out.

    Returns (mask, [bbox of each bridge kept, as x, y, w, h in pixels]).
    """
    k = _odd(max_gap_px)
    if k < 3 or not mask.any():
        return mask, []
    ink = mask > 0
    closed = cv2.morphologyEx(
        mask, cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))) > 0
    ends, stroke_px = _end_bridges(ink, max_gap_px)
    closed |= ends
    added = closed & ~ink
    if not added.any():
        return mask, []

    # Paper is 4-connected where ink is 8-connected, so a diagonal touch of
    # ink seals paper the same way it joins ink.
    n_before, before = cv2.connectedComponents((~ink).astype(np.uint8), connectivity=4)
    n_after, after = cv2.connectedComponents((~closed).astype(np.uint8), connectivity=4)
    n_bridges, bridges, stats, _ = cv2.connectedComponentsWithStats(
        added.astype(np.uint8), connectivity=8)
    area = np.bincount(after.ravel(), minlength=n_after)
    parent = np.zeros(n_after, dtype=np.int64)
    parent[after.ravel()] = before.ravel()

    # Which large pieces of paper each bridge borders.
    h, w = mask.shape
    keys = []
    for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        y0, y1 = max(0, -dy), h - max(0, dy)
        x0, x1 = max(0, -dx), w - max(0, dx)
        b = bridges[y0:y1, x0:x1]
        p = after[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
        sel = (b > 0) & (p > 0)
        keys.append(b[sel].astype(np.int64) * n_after + p[sel])
    # A bridge spans one gap and one line width. A bigger one is many
    # proposals run together (a dashed line, a busy drawing), not a break.
    span = 2 * k + 2 * stroke_px
    too_big = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) > span
    borders: dict[int, list[int]] = {}
    for key in np.unique(np.concatenate(keys)).tolist():
        bridge, piece = divmod(key, n_after)
        if area[piece] >= min_enclosed_px and not too_big[bridge]:
            borders.setdefault(bridge, []).append(piece)

    # A bridge that borders two large pieces of what was one region splits
    # it. Count the bridges each split needs.
    splits: dict[tuple[int, int], list[int]] = {}
    for bridge, pieces in borders.items():
        for i, a in enumerate(pieces):
            for c in pieces[i + 1:]:
                if parent[a] == parent[c]:
                    splits.setdefault((a, c), []).append(bridge)
    splits = {s: bs for s, bs in splits.items() if len(bs) <= MEND_MAX_BRIDGES}

    # With only the kept bridges in place (the other proposals gone), check
    # each split still happens; drop the ones that don't until all hold.
    where = _any_pixel(after, n_after)
    while splits:
        keep = sorted({b for bs in splits.values() for b in bs})
        mended = ink | np.isin(bridges, keep)
        _, final = cv2.connectedComponents((~mended).astype(np.uint8), connectivity=4)
        held = {sp: bs for sp, bs in splits.items()
                if final.flat[where[sp[0]]] != final.flat[where[sp[1]]]}
        if len(held) == len(splits):
            boxes = [[int(v) for v in stats[b, :4]] for b in keep]
            return np.where(mended, 255, 0).astype(np.uint8), boxes
        splits = held
    return mask, []


def _end_bridges(ink: np.ndarray, max_gap_px: float):
    """Strokes joining pairs of line ends up to `max_gap_px` apart.

    The skeleton stops about half a line width short of where the ink does,
    so the reach between two ends is the gap plus both half widths. Each
    bridge is drawn as wide as the thinner of the two lines. Returns the
    strokes and the typical line width at the ends, in pixels.
    """
    from scipy.spatial import cKDTree
    from skimage.morphology import skeletonize

    out = np.zeros(ink.shape, dtype=np.uint8)
    sk = skeletonize(ink).astype(np.uint8)
    neighbours = cv2.filter2D(sk, -1, np.ones((3, 3), np.float32),
                              borderType=cv2.BORDER_CONSTANT) - sk
    ys, xs = np.nonzero((sk == 1) & (neighbours == 1))
    if len(xs) < 2:
        return out > 0, 0.0
    half = cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 5)[ys, xs]
    pts = np.stack([xs, ys], axis=1).astype(np.float64)
    for i, j in cKDTree(pts).query_pairs(max_gap_px + 2 * float(half.max()) + 1):
        if np.hypot(*(pts[i] - pts[j])) <= max_gap_px + half[i] + half[j] + 1:
            width = max(1, int(round(2 * min(half[i], half[j]))))
            cv2.line(out, (int(xs[i]), int(ys[i])), (int(xs[j]), int(ys[j])), 1, width)
    return out > 0, 2 * float(np.median(half))


def _any_pixel(labels: np.ndarray, n: int) -> np.ndarray:
    """Flat index of a pixel of each label (whichever write lands last)."""
    flat = labels.ravel()
    out = np.full(n, -1, dtype=np.int64)
    out[flat] = np.arange(flat.size)
    return out


BORDER_INK_FRACTION = 0.5
"""Dropped when at least this share of a shape's ink lies inside the band."""
BORDER_ZONE_MARGINS = 3
"""Dropped when the shape never gets further from an edge than this many
border margins: a shadow wider than the band but confined to the edge."""
EDGE_TOUCH_MM = 1.0
"""Within this of the scan's edge counts as touching it. Thresholding can
leave a stripe a pixel short, and a rendered PDF has a white rim where the
embedded scan stops short of the page (about 0.5 mm on a real one)."""


def _ink_in_band(labels: np.ndarray, n: int, margin: int) -> np.ndarray:
    """Pixels of each component that lie within `margin` of the page edge."""
    if margin <= 0:
        return np.zeros(n, dtype=np.int64)
    band = np.zeros(labels.shape, dtype=bool)
    band[:margin] = band[-margin:] = True
    band[:, :margin] = band[:, -margin:] = True
    return np.bincount(labels[band], minlength=n)


def _is_border_artifact(x, y, cw, ch, area, ink_in_band, w, h, margin,
                        px_per_mm) -> bool:
    """Scanner edge stripes live along the page edge; drawings only visit it.

    Of the shapes reaching into the band, a stripe or shadow touches the
    scan's edge, stays in a strip a few margins wide along it, or has most of
    its ink in the band. A large outline that merely swings within a few mm of
    the edge (a template printed close to the paper's edge) does none of
    these, so it is kept.
    """
    if margin <= 0 or not (x < margin or y < margin or
                           x + cw > w - margin or y + ch > h - margin):
        return False
    gap = min(x, y, w - (x + cw), h - (y + ch))
    if gap < max(1.0, EDGE_TOUCH_MM * px_per_mm):
        return True
    zone = BORDER_ZONE_MARGINS * margin
    if x + cw <= zone or y + ch <= zone or x >= w - zone or y >= h - zone:
        return True
    return ink_in_band >= BORDER_INK_FRACTION * area


def build_mask(path: str, cfg):
    """Full front half of the pipeline."""
    gray, dpi, dpi_source = load_gray(path, cfg.dpi)
    px_per_mm = cfg.px_per_mm(dpi)

    flat = flatten_background(gray, cfg.flatten_mm * px_per_mm) \
        if cfg.flatten_mm > 0 else gray
    bw = binarize(flat, cfg, px_per_mm)

    ink_fraction = float((bw > 0).mean())
    mask, report = clean(bw, cfg, px_per_mm)
    report["ink_fraction"] = round(ink_fraction, 4)
    report["dpi"] = dpi
    report["dpi_source"] = dpi_source
    report["px_per_mm"] = px_per_mm

    return gray, mask, dpi, report
