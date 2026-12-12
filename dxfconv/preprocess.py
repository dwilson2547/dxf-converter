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
    small = np.zeros(n, dtype=bool)
    small[1:] = ~keep[1:] & (stats[1:, cv2.CC_STAT_AREA] < min_area)
    mask, mends = mend_breaks(mask, cfg.mend_breaks_mm, px_per_mm,
                              fragments=small[labels])
    report["mended"] = len(mends)
    report["rejects"].extend({"reason": "mended", "bbox": b} for b in mends)
    return mask, report


MEND_MAX_MM = 3.0
"""Largest break mending will look across; bounds its cost (the pairing of
line ends grows with the square of the reach)."""
MEND_MIN_ENCLOSED_MM2 = 20.0
"""A mend must close a loop round at least this much paper. Letter counters
and the slivers between shapes that nearly touch are smaller than this."""
MEND_MAX_BRIDGES = 3
"""A loop that needs more mends than this is a dashed or dotted line, drawn
open on purpose, not a solid line with a few faded spots."""
MEND_SPUR_MM = 0.5
"""Skeleton whiskers shorter than this (edge noise, the fork a square line
end skeletonises into) are peeled off before looking for line ends."""
MEND_LOOK_MM = 1.0
"""A line end's direction is taken over this much of the line behind it."""
MEND_AHEAD_COS = 0.87
"""A join must lie straight ahead of a line's tip, within 30 degrees: the
paper beside two tips that end side by side (a keyhole's neck) is not a
break. Two ends each pointing within 30 degrees of the other are joined
straight across."""
MEND_TIP_TOUCH_PX = 3
"""A join's pixels must start within this many pixels of the tip it lies
ahead of, so a line ending near someone else's near miss doesn't vouch for
it."""
MEND_CORNER_SIN = 0.26
"""Two ends that don't point at each other are joined at the point where
their directions meet if they cross at more than 15 degrees: a corner whose
point faded. Nearly parallel ends never meet within a gap."""


def mend_breaks(mask: np.ndarray, max_gap_mm: float, px_per_mm: float,
                fragments: np.ndarray | None = None):
    """Join breaks in a line where joining them closes a loop round a shape.

    Ink fades in places on a printed template, and a break of a fraction of a
    millimetre turns a ring (two edges, an inside and an outside) into one
    long thin loop round the line. A break is where a line *ends*, so joins
    start from line ends: a stroke between two ends that face each other
    across a gap of up to `max_gap_mm`, as wide as the thinner line, and a
    closing (fills breaks narrower than about the line is wide, and a line
    ending just short of another). A join is kept only if it lies straight
    ahead of a line's tip, it is no bigger than a gap and a line or two, and
    it separates paper that was one region into two pieces that are both
    large, with at most a few joins per loop. Closed shapes that nearly touch
    have no line ends there; dashes need a join each; letters enclose too
    little.

    `fragments` are the specks dropped before this: a faded spot often leaves
    dots of ink, and they count as ink when measuring the gap a join crosses.
    The gap is clamped to MEND_MAX_MM.

    Returns (mask, [bbox of each join kept, as x, y, w, h in pixels]).
    """
    max_gap_mm = min(max(max_gap_mm, 0.0), MEND_MAX_MM)
    max_gap_px = max_gap_mm * px_per_mm
    k = _odd(max_gap_px)
    if k < 3 or not mask.any():
        return mask, []
    ink = mask > 0
    # Half the line width at each ink pixel, capped so a filled blob doesn't
    # count as a very wide line.
    half = np.minimum(cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 5),
                      MEND_MAX_MM * px_per_mm / 2)
    prune = max(2, int(round(MEND_SPUR_MM * px_per_mm)))
    ends, out_dir = _line_ends(ink, half, prune,
                               max(3, int(round(MEND_LOOK_MM * px_per_mm))))
    if len(ends) == 0:
        return mask, []

    closed = cv2.morphologyEx(
        mask, cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))) > 0
    solid = ink if fragments is None else ink | fragments
    closed |= _end_strokes(solid, ends, out_dir, half, max_gap_px, prune)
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
    faced = _faced(bridges, n_bridges, _tips(ink, ends, out_dir, half, prune),
                   out_dir, max_gap_px)

    # Which large pieces of paper each faced bridge borders.
    h, w = mask.shape
    keys = []
    for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        y0, y1 = max(0, -dy), h - max(0, dy)
        x0, x1 = max(0, -dx), w - max(0, dx)
        b = bridges[y0:y1, x0:x1]
        p = after[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
        sel = (b > 0) & (p > 0)
        keys.append(b[sel].astype(np.int64) * n_after + p[sel])
    borders: dict[int, list[int]] = {}
    for key in np.unique(np.concatenate(keys)).tolist():
        bridge, piece = divmod(key, n_after)
        if faced[bridge] and area[piece] >= min_enclosed(px_per_mm):
            borders.setdefault(bridge, []).append(piece)

    # A bridge spans one gap and a line width or two. A bigger one is many
    # proposals run together (a dashed line, a busy drawing), not a break.
    for bridge in list(borders):
        x, y, bw, bh = stats[bridge, :4]
        win = (slice(max(0, y - k), y + bh + k), slice(max(0, x - k), x + bw + k))
        line = 2 * min(float(half[win].max()), max_gap_px)
        if max(bw, bh) > 2 * k + 2 * line:
            del borders[bridge]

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


def min_enclosed(px_per_mm: float) -> float:
    return MEND_MIN_ENCLOSED_MM2 * px_per_mm ** 2


_NB8 = [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)]
_WEIGHTS = np.array([[1, 2, 4], [128, 0, 8], [64, 32, 16]], np.float32)
_RING = [(-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1)]


def _tip_table() -> np.ndarray:
    """For each 8-neighbour pattern: is the centre pixel the tip of a line?

    One neighbour, or two that touch each other (the corner of a staircase
    in an 8-connected skeleton, where a plain neighbour count says 2).
    """
    table = np.zeros(256, dtype=bool)
    for code in range(256):
        on = [_RING[i] for i in range(8) if code >> i & 1]
        if len(on) == 1:
            table[code] = True
        elif len(on) == 2:
            (a, b), (c, d) = on
            table[code] = max(abs(a - c), abs(b - d)) == 1
    return table


_TIPS = _tip_table()


def _touching(pixels) -> bool:
    """Whether a few skeleton pixels are all next to one another (one line
    seen at a staircase corner, not two branches)."""
    return all(max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= 1
               for i, a in enumerate(pixels) for b in pixels[i + 1:])


def _line_ends(ink: np.ndarray, half: np.ndarray, prune: int, look: int):
    """Line ends of the ink's skeleton, and the direction each one points.

    Tips are peeled off `prune` times first, which removes whiskers and pulls
    every real end back by up to `prune` pixels. A thick line's square end
    skeletonises into a fork (two branches out to its corners, about a line
    width long): two ends whose branches meet at one junction that close are
    one end, at the junction, pointing along the line. Closed lines have no
    ends. Returns ((n, 2) x, y and (n, 2) unit vectors pointing out of the
    line).
    """
    from skimage.morphology import skeletonize

    sk = skeletonize(ink).astype(np.uint8)
    for _ in range(prune + 1):
        code = cv2.filter2D(sk, cv2.CV_32F, _WEIGHTS,
                            borderType=cv2.BORDER_CONSTANT).astype(np.int32)
        tip = (sk == 1) & (_TIPS[code] | (code == 0))
        if _ == prune:
            break
        sk[tip] = 0
    ys, xs = np.nonzero(tip & (code > 0))
    h, w = sk.shape
    pts, dirs, forks = [], [], []
    for y, x in zip(ys.tolist(), xs.tolist()):
        seen, trail, junction = {(y, x)}, [(y, x)], None
        cy, cx, wide = y, x, 0.0
        # Walk back for the direction: `look` plus two half-widths, so a thick
        # line's direction comes from past the arm its square end left; and on
        # while the branch is short enough to be one arm of a fork.
        while (len(trail) <= look + 2 * wide
               or len(trail) <= 1.5 * half[cy, cx] + 2):
            step = [(cy + dy, cx + dx) for dy, dx in _NB8
                    if 0 <= cy + dy < h and 0 <= cx + dx < w
                    and sk[cy + dy, cx + dx] and (cy + dy, cx + dx) not in seen]
            if not step:
                break
            if len(trail) > 1 and len(step) > 1 and not _touching(step):
                junction = (cy, cx)     # the line behind ends here
                break
            cy, cx = step[0]            # orthogonal neighbours come first
            seen.add((cy, cx))
            trail.append((cy, cx))
            wide = max(wide, float(half[cy, cx]))
        ay, ax = trail[min(int(look + 2 * wide), len(trail) - 1)]
        v = np.array([x - ax, y - ay], dtype=np.float64)
        n = np.hypot(*v)
        if n >= 2:
            pts.append((x, y))
            dirs.append(v / n)
            short = junction is not None and len(trail) - 1 <= 1.5 * half[junction] + 2
            forks.append(junction if short else None)

    arms = [i for i, j in enumerate(forks) if j is not None]
    merged = set()
    for k, a in enumerate(arms):
        for b in arms[k + 1:]:
            ja, jb = forks[a], forks[b]
            if a in merged or b in merged or max(abs(ja[0] - jb[0]), abs(ja[1] - jb[1])) > 2:
                continue
            d = dirs[a] + dirs[b]
            n = np.hypot(*d)
            if n < 0.5:                 # arms pointing apart: not one end
                continue
            pts.append((ja[1], ja[0]))
            dirs.append(d / n)
            merged |= {a, b}
    keep = [i for i in range(len(pts)) if i not in merged]
    if not keep:
        return np.zeros((0, 2)), np.zeros((0, 2))
    return (np.array([pts[i] for i in keep], dtype=np.float64),
            np.array([dirs[i] for i in keep]))


def _end_strokes(solid, ends, out_dir, half, max_gap_px: float, prune: int):
    """Strokes across no more than `max_gap_px` of paper: between two line
    ends, straight across where they point at each other or through the
    point where their directions meet where a corner faded; and from an end
    to the ink it points at.

    An end sits up to half a line width plus the peeled-off whisker inside
    the ink, so candidates are found within twice the gap (ink fragments may
    stand in a faded spot) plus both of those; then the paper along the
    stroke, where `solid` is false, is measured. Each stroke is drawn as wide
    as the thinner of the two lines.
    """
    from scipy.spatial import cKDTree

    out = np.zeros(solid.shape, dtype=np.uint8)
    h, w = solid.shape
    hw = half[ends[:, 1].astype(int), ends[:, 0].astype(int)]
    reach = 2 * max_gap_px + 2 * prune + 1

    def paper(a, b):
        n = int(np.hypot(*(b - a))) + 2
        along = np.round(a + np.outer(np.linspace(0.0, 1.0, n), b - a)).astype(int)
        inside = ((along[:, 0] >= 0) & (along[:, 0] < w)
                  & (along[:, 1] >= 0) & (along[:, 1] < h))
        if not inside.all():
            return np.inf
        return np.count_nonzero(~solid[along[:, 1], along[:, 0]]) * np.hypot(*(b - a)) / (n - 1)

    for i, j in cKDTree(ends).query_pairs(reach + 2 * float(hw.max())):
        v = ends[j] - ends[i]
        d = float(np.hypot(*v))
        if d == 0 or d > reach + hw[i] + hw[j]:
            continue
        v /= d
        width = max(1, int(round(2 * min(hw[i], hw[j]))))
        if out_dir[i] @ v >= MEND_AHEAD_COS and out_dir[j] @ -v >= MEND_AHEAD_COS:
            path = [ends[i], ends[j]]
        else:
            # Each end points ahead at the same spot: a corner whose point faded.
            den = out_dir[i][0] * out_dir[j][1] - out_dir[i][1] * out_dir[j][0]
            if abs(den) < MEND_CORNER_SIN:
                continue
            ti = ((ends[j] - ends[i])[0] * out_dir[j][1]
                  - (ends[j] - ends[i])[1] * out_dir[j][0]) / den
            tj = ((ends[j] - ends[i])[0] * out_dir[i][1]
                  - (ends[j] - ends[i])[1] * out_dir[i][0]) / den
            if ti <= 0 or tj <= 0:
                continue
            path = [ends[i], ends[i] + ti * out_dir[i], ends[j]]
        if sum(paper(a, b) for a, b in zip(path, path[1:])) > max_gap_px + 1:
            continue
        pts = [tuple(int(round(c)) for c in p) for p in path]
        for a, b in zip(pts, pts[1:]):
            cv2.line(out, a, b, 1, width)

    # An end that points at other ink within the gap: a line whose end faded
    # short of the line it met (whatever is left on the far side).
    for (x, y), d, hwi in zip(ends, out_dir, hw):
        left_ink, gap = False, 0
        for step in range(1, int(hwi) + prune + int(max_gap_px) + 4):
            px, py = int(round(x + d[0] * step)), int(round(y + d[1] * step))
            if not (0 <= px < w and 0 <= py < h):
                break
            if not solid[py, px]:
                left_ink, gap = True, gap + 1
                if gap > max_gap_px + 1:
                    break
            elif left_ink:
                cv2.line(out, (int(x), int(y)), (px, py), 1, max(1, int(round(2 * hwi))))
                break
    return out > 0


def _tips(ink, ends, out_dir, half, prune: int) -> np.ndarray:
    """Where each line stops: from its end on the peeled skeleton, out along
    its direction to the last ink pixel."""
    h, w = ink.shape
    tips = ends.copy()
    for n, ((x, y), d) in enumerate(zip(ends, out_dir)):
        for step in range(1, int(np.ceil(half[int(y), int(x)])) + prune + 3):
            px, py = int(round(x + d[0] * step)), int(round(y + d[1] * step))
            if not (0 <= px < w and 0 <= py < h and ink[py, px]):
                break
            tips[n] = (px, py)
    return tips


def _faced(bridges, n_bridges, tips, out_dir, max_gap_px: float) -> np.ndarray:
    """Which bridges start straight ahead of a line's tip, touching it."""
    faced = np.zeros(n_bridges, dtype=bool)
    h, w = bridges.shape
    r = MEND_TIP_TOUCH_PX
    for (x, y), d in zip(tips.astype(int), out_dir):
        y0, y1, x0, x1 = max(0, y - r), min(h, y + r + 1), max(0, x - r), min(w, x + r + 1)
        win = bridges[y0:y1, x0:x1]
        if not win.any():
            continue
        yy, xx = np.mgrid[y0:y1, x0:x1]
        vx, vy = xx - x, yy - y
        dist = np.hypot(vx, vy)
        ahead = (vx * d[0] + vy * d[1]) >= MEND_AHEAD_COS * dist
        faced[win[(win > 0) & (dist <= r) & ahead]] = True
    faced[0] = False
    return faced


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
