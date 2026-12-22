"""Colour photo -> layered geometry.

Scan mode assumes dark ink on white paper. A photo of a printed emblem breaks
that: the "ink" is several colours, the substrate is shiny and shaded, and in
grayscale red paint and a gold rim are the same mid-tone. So photo mode works
in colour:

  1. Find the object (find_object): by colour on a plain backdrop, by GrabCut
     on a busy one.
  2. Find its colours, as many as it has (_colours), and decide which are ink.
     Picked colours (eyedropper / --ink) win. Otherwise the biggest colour is
     the substrate, and so is any other covering a third of the object (a metal
     rim) unless it is black.
     With a set number of colours, the whole photo is clustered into that many
     instead, and the one owning the image border is the background.
  3. Assign every pixel of an upsampled copy to its nearest palette colour.
     Upsampling first gives smooth contours from a low-resolution photo. Then
     correct pixels that are ink mixed with substrate: blurred edges (unblend)
     and ink washed out by a reflection (recover_glare).
  4. Clean each ink mask: drop specks; drop "halo" slivers — the blended
     fringe along the edge of another colour, which nearest-colour assignment
     inevitably hands to some third colour; and drop low-contrast blobs, where
     shading on a metal rim merely drifted close to an ink colour. Real ink
     stands out from what is right around it; a highlight does not.
  5. Where a shape touches a ring (a letter running into a border), cut it free
     so the ring stays a clean circle.
  6. Trace, then regularise: circles become true circles, and with `square`
     on, lettering gets straight edges, square corners and shared baselines.

The object's silhouette is always emitted too, as layer OUTLINE.
Tolerances here are in source pixels: photo defects (blur, JPEG blocks) are
pixel-scale whatever size the object is.
"""

from __future__ import annotations

import numpy as np
import cv2
from PIL import Image

from . import shapes
from .preprocess import load_gray

TARGET_PX = 3000          # upsample until the long side is about this
PALETTE_PX = 1200         # colour clustering works on a copy this size
SUBSTRATE_FRACTION = 0.30
HALO_PX = 2.0
HALO_FRACTION = 0.5
MIN_AREA_PX = 30.0        # specks, in source px^2
CARVE_PX = 1.5            # gap cut between a ring and what touches it
ATTACHED_PX = 5.0         # how far something attached to a ring reaches from it
CIRCLE_TOL_PX = 0.9
SMOOTH_PX = 2.5           # half-window of corner-preserving smoothing
SIMPLIFY_PX = 0.5
CORNER_SPAN_PX = 3.0
CORNER_SPAN_LETTER_PX = 1.5
SQUARE_TOL_DEG = 20.0
SQUARE_SHIFT_PX = 1.0
RECTILINEAR_FRACTION = 0.7  # outline share on H/V edges to count as lettering
INK_BIAS = 1.2           # see assign()
MIN_CONTRAST = 18.0       # Lab distance an ink blob must stand out from its surroundings
SQUARE_CORNER_PX = 7.0
SQUARE_SIMPLIFY_PX = 1.5
SHARE_LINE_PX = 1.2
# finding the object
PLAIN_DIST = 12.0         # Lab distance still counted as "the background colour"
PLAIN_SHARE = 0.8         # share of the border that must match for a plain background
CUT_PX = 700              # GrabCut works on a copy this size
# automatic palette
AUTO_K = 14               # over-cluster to this many, then merge
AUTO_MERGE = 30.0         # Lab distance under which two clusters are one colour
AUTO_MIN_SHARE = 0.012    # colours covering less of the object are noise
AUTO_MAX = 7
FALLBACK_K = 4            # colours to look for when no object was found
DARK_L = 64.0             # 0-255: black print is ink however much there is of it
# glare
GLARE_MIN, GLARE_MAX = 0.25, 0.85   # how washed out (0 ink .. 1 substrate) to look at
GLARE_OFF = 16.0          # Lab distance off the ink-substrate line
GLARE_CORE_PX = 1.25      # wider than an edge's blur
SMALL_BLOB_PX = 300.0     # source px^2: see drop_off_colour
OFF_COLOUR = 45.0         # Lab distance off the ink-substrate line; a small mark's
                          # own blur reaches 39
FINE_PX = 10.0            # lettering lower than this can't be traced
FINE_SOLIDITY = 0.8       # lettering fills less of its hull; a dot or hole more
NIB_DEG = 45.0            # see round_off
NIB_HEIGHT = 0.2          # of the radius
NIB_PX = 2.0


# --- colour -------------------------------------------------------------------

def _lab(bgr: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)


def hex_to_lab(h: str) -> np.ndarray:
    h = h.strip().lstrip("#")
    if len(h) != 6:
        raise ValueError(f"bad colour {h!r}; use #rrggbb")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return _lab(np.array([[[b, g, r]]], np.uint8))[0, 0]


def lab_to_hex(lab: np.ndarray) -> str:
    px = np.clip(np.round(lab), 0, 255).astype(np.uint8).reshape(1, 1, 3)
    b, g, r = cv2.cvtColor(px, cv2.COLOR_LAB2BGR)[0, 0]
    return f"#{r:02x}{g:02x}{b:02x}"


def load_color(path: str) -> np.ndarray:
    with Image.open(path) as im:
        return cv2.cvtColor(np.array(im.convert("RGB")), cv2.COLOR_RGB2BGR)


def build_palette(bgr: np.ndarray, k: int, inks: list[str]):
    """Returns (palette_lab[N,3], ink_ids, bg_id, info)."""
    # The palette only needs a representative sample of colours, so work on a
    # copy no bigger than PALETTE_PX: a full-size 12 MP photo's filtered Lab
    # copy alone is a few hundred MB.
    h, w = bgr.shape[:2]
    k_small = min(1.0, PALETTE_PX / max(h, w))
    if k_small < 1.0:
        bgr = cv2.resize(bgr, (int(w * k_small), int(h * k_small)),
                         interpolation=cv2.INTER_AREA)
    lab = _lab(cv2.bilateralFilter(bgr, 9, 30, 9))
    flat = lab.reshape(-1, 3)
    rng = np.random.default_rng(0)
    sample = flat[rng.choice(len(flat), min(len(flat), 60000), replace=False)]
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.5)
    cv2.setRNGSeed(0)
    _, lbl, centres = cv2.kmeans(sample, int(k), None, crit, 4, cv2.KMEANS_PP_CENTERS)
    lbl = lbl.ravel()

    def nearest(px, pal):
        return np.argmin(((px[:, None, :] - pal[None, :, :]) ** 2).sum(-1), axis=1)

    border = np.vstack([lab[0], lab[-1], lab[:, 0], lab[:, -1]])
    bg_c = int(np.bincount(nearest(border, centres), minlength=len(centres)).argmax())

    if inks:
        picks = np.array([hex_to_lab(c) for c in inks], np.float32)
        # A cluster sitting on a picked colour would split that ink in two.
        others = [c for i, c in enumerate(centres)
                  if i == bg_c or np.min(np.linalg.norm(picks - c, axis=1)) > 20]
        bg_i = next(i for i, c in enumerate(others) if np.allclose(c, centres[bg_c]))
        palette = np.vstack([picks, np.array(others, np.float32)])
        ink_ids = list(range(len(picks)))
        bg_id = len(picks) + bg_i
        auto = False
    else:
        counts = np.bincount(lbl, minlength=len(centres)).astype(float)
        obj = counts.sum() - counts[bg_c]
        ink_ids = [i for i in range(len(centres))
                   if i != bg_c and obj and counts[i] / obj < SUBSTRATE_FRACTION]
        if not ink_ids:   # everything is big: take the smallest as ink
            ink_ids = [int(min((i for i in range(len(centres)) if i != bg_c),
                               key=lambda i: counts[i]))]
        palette, bg_id, auto = centres.astype(np.float32), bg_c, True

    # The biggest colour that is neither background nor ink: what the inks are
    # printed on, and a sign's base colour.
    counts = np.bincount(nearest(sample, palette), minlength=len(palette))
    rest = [i for i in range(len(palette)) if i != bg_id and i not in ink_ids]
    info = {
        "auto": auto,
        "colors": [lab_to_hex(c) for c in palette],
        "background": lab_to_hex(palette[bg_id]),
        "inks": [lab_to_hex(palette[i]) for i in ink_ids],
        "substrate": lab_to_hex(palette[max(rest, key=lambda i: counts[i])]) if rest else None,
    }
    return palette, ink_ids, bg_id, info


def find_object(bgr: np.ndarray):
    """Where the object is: (mask 0/255 at source size, background Lab or None).

    A plain backdrop is anything close to the border's colour and connected to
    the border, so a white sign on white paper keeps its faint edge. A busy one
    (wood, a tablecloth) has no single colour to compare with, so GrabCut
    separates it instead, learning the background from the image's margin.
    (None, None) when neither gives a believable object: the caller then falls
    back on the palette's border colour.
    """
    h, w = bgr.shape[:2]
    lab = _lab(cv2.GaussianBlur(bgr, (3, 3), 0))
    border = np.vstack([lab[0], lab[-1], lab[:, 0], lab[:, -1]])
    bg = np.median(border, axis=0)
    if (np.linalg.norm(border - bg, axis=1) < PLAIN_DIST).mean() >= PLAIN_SHARE:
        far = (np.linalg.norm(lab - bg, axis=2) >= PLAIN_DIST).astype(np.uint8)
        mask = _solid(far)
        return (mask, bg) if mask is not None else (None, None)

    f = min(1.0, CUT_PX / max(h, w))
    small = cv2.resize(bgr, None, fx=f, fy=f, interpolation=cv2.INTER_AREA) if f < 1 else bgr
    sh, sw = small.shape[:2]
    pad = max(2, int(0.02 * max(sh, sw)))
    gc = np.zeros((sh, sw), np.uint8)
    cv2.setRNGSeed(0)
    cv2.grabCut(small, gc, (pad, pad, sw - 2 * pad, sh - 2 * pad),
                np.zeros((1, 65)), np.zeros((1, 65)), 8, cv2.GC_INIT_WITH_RECT)
    fg = ((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)).astype(np.uint8)
    mask = _solid(fg)
    if mask is None:
        return None, None
    mask = _peel(mask, _lab(small))
    if mask is None:
        return None, None
    if f < 1:
        mask = ((cv2.resize(mask, (w, h), interpolation=cv2.INTER_LINEAR) > 127) * 255
                ).astype(np.uint8)
    return mask, None


def _solid(fg: np.ndarray):
    """Biggest piece, thin attachments off, holes filled; None if not an object."""
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    n, lbl, st, _ = cv2.connectedComponentsWithStats(fg, 8)
    if n <= 1:
        return None
    big = (lbl == 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))).astype(np.uint8)
    cs, _ = cv2.findContours(big, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    out = np.zeros_like(big)
    cv2.drawContours(out, cs, -1, 255, -1)
    return out if (out > 0).mean() > 0.05 else None


def _peel(mask: np.ndarray, lab: np.ndarray):
    """Take off backdrop GrabCut left on the object's edge (a shadow under it).

    It is reached from outside and matches none of the object's main colours."""
    main = [c for c, share in _colours(lab, mask) if share >= 0.05]
    if not main:
        return mask
    # Hue counts more than lightness: the object's own shading shifts lightness, a cloth in
    # shadow is as dark as black enamel but not as neutral.
    weight = np.array((0.7, 1.2, 1.2), np.float32)
    d = np.min([np.linalg.norm((lab - c) * weight, axis=2) for c in main], axis=0)
    odd = ((d > 22) & (mask > 0)).astype(np.uint8)
    odd = cv2.morphologyEx(odd, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lbl = cv2.connectedComponents(odd, connectivity=4)
    edge = cv2.dilate(255 - mask, np.ones((5, 5), np.uint8)) > 0
    touching = np.unique(lbl[edge & (odd > 0)])
    return _solid(((mask > 0) & ~np.isin(lbl, touching[touching > 0])).astype(np.uint8))


def _colours(lab: np.ndarray, mask: np.ndarray) -> list:
    """The object's colours as [(lab, share)], biggest first.

    Over-cluster, then merge clusters that are shades of one colour, so the
    count comes from the photo. Only flat areas vote: the blend along an edge
    is not a colour of its own.
    """
    k3 = np.ones((3, 3), np.uint8)
    inside = cv2.erode(mask, np.ones((5, 5), np.uint8)) > 0
    grad = (cv2.dilate(lab, k3) - cv2.erode(lab, k3)).max(axis=2)
    flat = lab[inside & (grad < 14)]
    if len(flat) < 500:
        flat = lab[mask > 0]
    if len(flat) < AUTO_K:
        return []
    rng = np.random.default_rng(0)
    flat = flat[rng.choice(len(flat), min(len(flat), 60000), replace=False)]
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.5)
    cv2.setRNGSeed(0)
    _, lbl, centres = cv2.kmeans(flat, AUTO_K, None, crit, 4, cv2.KMEANS_PP_CENTERS)
    share = np.bincount(lbl.ravel(), minlength=AUTO_K) / len(flat)
    groups = [(c.astype(float), s) for c, s in zip(centres, share) if s > 0]
    while len(groups) > 1:
        # Shades of one colour differ mostly in lightness, so it counts less.
        best = min(((np.linalg.norm((a[0] - b[0]) * (0.6, 1, 1)), i, j)
                    for i, a in enumerate(groups) for j, b in enumerate(groups) if i < j))
        if best[0] >= AUTO_MERGE:
            break
        (ca, sa), (cb, sb) = groups[best[1]], groups[best[2]]
        merged = ((ca * sa + cb * sb) / (sa + sb), sa + sb)
        groups = [g for i, g in enumerate(groups) if i not in best[1:]] + [merged]
    groups.sort(key=lambda g: -g[1])
    kept = [g for g in groups if g[1] >= AUTO_MIN_SHARE][:AUTO_MAX]
    return [(c.astype(np.float32), s) for c, s in kept]


def auto_palette(bgr: np.ndarray, mask: np.ndarray, bg, inks: list[str]):
    """build_palette for an object already found: (palette, ink_ids, bg_id, info).
    The number of colours comes from the photo; picked inks replace the found
    colours they match. None when the object is all one colour."""
    f = min(1.0, PALETTE_PX / max(bgr.shape[:2]))
    if f < 1:
        bgr = cv2.resize(bgr, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
        mask = cv2.resize(mask, bgr.shape[1::-1], interpolation=cv2.INTER_NEAREST)
    lab = _lab(cv2.bilateralFilter(bgr, 9, 30, 9))
    found = _colours(lab, mask)
    if len(found) < 2:
        return None
    if bg is None:
        bg = np.median(lab[mask == 0], axis=0)
    colours = [c for c, _ in found]
    if inks:
        picks = [hex_to_lab(c) for c in inks]
        # A found colour sitting on a picked one would split that ink in two.
        rest = [c for c in colours if min(np.linalg.norm(p - c) for p in picks) > 20]
        if not rest:
            return None
        colours = picks + rest
        ink_ids, sub = list(range(len(picks))), len(picks)
    else:
        # The biggest colour is what the rest is printed on. Another big area (a
        # metal rim) is substrate too, unless it is black: that is print.
        sub = 0
        ink_ids = [i for i, (c, s) in enumerate(found)
                   if i and (s < SUBSTRATE_FRACTION or c[0] < DARK_L)
                   and np.linalg.norm(c - bg) > PLAIN_DIST] or [len(found) - 1]
    palette = np.array(colours + [bg], np.float32)
    return palette, ink_ids, len(colours), {
        "auto": not inks,
        "colors": [lab_to_hex(c) for c in palette],
        "background": lab_to_hex(bg),
        "inks": [lab_to_hex(palette[i]) for i in ink_ids],
        "substrate": lab_to_hex(palette[sub]),
    }, sub


def _along(lab, ink, sub):
    """(t, off): how far each pixel is from ink (0) to substrate (1), and its
    Lab distance from the line between them."""
    axis = sub - ink
    length = float(np.linalg.norm(axis))
    t = np.zeros(lab.shape[:2], np.float32)
    sq = np.zeros_like(t)
    for ch in range(3):         # by channel: no full-size 3-channel temporaries
        rel = lab[..., ch] - ink[ch]
        t += rel * np.float32(axis[ch] / length)
        rel *= rel
        sq += rel
    sq -= t * t
    np.maximum(sq, 0, out=sq)
    np.sqrt(sq, out=sq)
    t /= length
    return t, sq


def nearest_line(labels, lab, palette, ink_ids, sub_id: int):
    """For each pixel the ink whose ink-substrate line it lies nearest:
    (ink, t, off), and its distance off its present ink's line."""
    best_off = np.full(labels.shape, np.inf, np.float32)
    best_t = np.zeros(labels.shape, np.float32)
    best = np.zeros(labels.shape, np.uint8)
    own_off = np.full(labels.shape, np.inf, np.float32)
    for i in ink_ids:
        t, off = _along(lab, palette[i], palette[sub_id])
        # Past either end it is no blend: measure to the end instead.
        over = np.maximum(-t, t - 1)
        np.maximum(over, 0, out=over)
        over *= np.float32(np.linalg.norm(palette[sub_id] - palette[i]))
        off = np.hypot(off, over)
        mine = labels == i
        own_off[mine] = off[mine]
        better = off < best_off
        best_off[better], best_t[better], best[better] = off[better], t[better], i
    return best, best_t, best_off, own_off


def unblend(labels, ink_ids, sub_id: int, line) -> np.ndarray:
    """Undo nearest-colour's mistake on pixels that are part ink, part substrate.

    Halfway from black to white is grey, and the palette colour nearest to grey
    may well be a dark green. Such a pixel lies on the line from its own ink to
    the substrate and off every other ink's, so go by the line it lies on.
    """
    best, t, off, own_off = line
    # Another ink must fit clearly better, or noise along a dark green's edge
    # flips it to black.
    blend = np.isin(labels, ink_ids) & (off < GLARE_OFF) & np.where(
        best != labels, off < 0.5 * own_off, t > 0.5)
    out = labels.copy()
    out[blend] = np.where(t[blend] < 0.5, best[blend], sub_id)
    return out


def absorb_specks(labels, ink_ids, u: int) -> np.ndarray:
    """A speck of one ink on the edge of another is that ink's own shading (a
    dark green's edge reads as black): give it to the ink it sits against."""
    out = labels.copy()
    k = np.ones((3, 3), np.uint8)
    for i in ink_ids:
        n, lbl, st, _ = cv2.connectedComponentsWithStats((labels == i).astype(np.uint8), 8)
        for c in np.nonzero(st[1:, cv2.CC_STAT_AREA] < MIN_AREA_PX * u * u)[0] + 1:
            x, y, w, h = st[c][:4]
            win = np.s_[max(0, y - 1):y + h + 1, max(0, x - 1):x + w + 1]
            comp = lbl[win] == c
            ring = (cv2.dilate(comp.astype(np.uint8), k) > 0) & ~comp
            around = labels[win][ring]
            if not len(around):
                continue
            j = int(np.bincount(around).argmax())
            if j != i and j in ink_ids:
                out[win][comp] = j
    return out


def recover_glare(labels, palette, ink_ids, sub_id: int, sil, u: int, line) -> np.ndarray:
    """Give ink washed out by a reflection back to its ink.

    A reflection adds white, so the ink drifts toward the substrate's colour
    and past the halfway point gets assigned to it. An edge's blur does the
    same but is a pixel wide; so a washed-out area counts only where it is
    wider than that, and only when it joins ink of that colour.
    """
    best, t, off, _ = line
    r = max(1, int(round(GLARE_CORE_PX * u)))
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    out = labels.copy()
    washed = (sil > 0) & (off < GLARE_OFF) & (t > GLARE_MIN) & (t < GLARE_MAX)
    for i in ink_ids:
        axis = palette[sub_id] - palette[i]
        if np.linalg.norm(axis) < 100 or axis[0] <= 0:   # only dark ink on lighter ground
            continue
        # Pixels already assigned to the ink count too, or their speckle would
        # break a washed-out area into pieces too thin to pass.
        others = np.isin(labels, [j for j in ink_ids if j != i])
        hazy = (washed & (best == i) & ~others).astype(np.uint8)
        core = cv2.morphologyEx(hazy, cv2.MORPH_OPEN, disc)
        if not core.any():
            continue
        ink = cv2.dilate((labels == i).astype(np.uint8), disc)
        n, lbl, st, _ = cv2.connectedComponentsWithStats(core, 8)
        joined = np.unique(lbl[(ink > 0) & (core > 0)])
        joined = joined[st[joined, cv2.CC_STAT_AREA] >= MIN_AREA_PX * u * u]
        glare = np.isin(lbl, joined[joined > 0]).astype(np.uint8)
        # Opening rounded its corners off: take back the haze right beside it.
        out[(cv2.dilate(glare, disc) & hazy) > 0] = i
    return out


def drop_fine_print(m: np.ndarray, u: int, rejects: list) -> np.ndarray:
    """Remove lettering too low to trace, whether ink or knocked out of it: a
    line of legal text comes out as blots, not letters. Dots and holes are as
    small but compact, so they stay unless they sit in such a line."""
    cs, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if hier is None:
        return m
    small = {False: [], True: []}
    for i, c in enumerate(cs):
        w, h = cv2.minAreaRect(c)[1]
        if min(w, h) >= FINE_PX * u:
            continue
        hull = cv2.contourArea(cv2.convexHull(c))
        letter = max(w, h) < 4 * FINE_PX * u and cv2.contourArea(c) < FINE_SOLIDITY * hull
        small[hier[0][i][3] >= 0].append((c, letter, max(w, h)))
    out = m.copy()
    for hole, marks in small.items():
        boxes = [cv2.boundingRect(c) for c, _, _ in marks]
        gone = [letter for _, letter, _ in marks]
        if sum(gone) < 2:           # one odd mark is not a line of text
            continue
        todo = [i for i, g in enumerate(gone) if g]
        while todo:
            x, y, w, h = boxes[todo.pop()]
            for j, (x2, y2, w2, h2) in enumerate(boxes):
                gap = max(x2 - x - w, x - x2 - w2, y2 - y - h, y - y2 - h2)
                if not gone[j] and gap < 0.5 * FINE_PX * u and marks[j][2] < 4 * FINE_PX * u:
                    gone[j] = True
                    todo.append(j)
        for (c, _, _), g in zip(marks, gone):
            if g:
                cv2.drawContours(out, [c], -1, 255 if hole else 0, -1)
                rejects.append({"reason": "small", "bbox": None,
                                "area_px": int(cv2.contourArea(c) / u / u)})
    return out


def drop_off_colour(m, lab, ink, sub, u: int, rejects: list) -> np.ndarray:
    """Remove small blobs that are some other colour altogether (a brass
    grommet nearest to red): neither the ink nor a paler shade of it."""
    n, lbl, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = m.copy()
    for c in np.nonzero(st[1:, cv2.CC_STAT_AREA] < SMALL_BLOB_PX * u * u)[0] + 1:
        x, y, w, h, area = st[c]
        win = np.s_[y:y + h, x:x + w]
        comp = lbl[win] == c
        colour = np.median(lab[win][comp], axis=0)
        off = _along(colour[None, None], ink, sub)[1][0, 0]
        if off > OFF_COLOUR:
            out[win][comp] = 0
            rejects.append({"reason": "off colour", "area_px": int(area / u / u),
                            "bbox": [int(v / u) for v in (x, y, w, h)]})
    return out


def round_off(sil: np.ndarray, u: int) -> np.ndarray:
    """Trim nibs off the round part of a silhouette cut from a busy backdrop.

    A dark stripe or shadow meeting a dark rim looks exactly like the rim, so
    colour can't separate them; but where most of the edge follows a circle, a
    bump or dent that is both narrow and shallow is backdrop. A bracket or a
    hanging tab stands out further.
    """
    cs, _ = cv2.findContours(sil, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return sil
    pts = max(cs, key=cv2.contourArea)[:, 0, :].astype(float)
    cx, cy, r, _, _ = shapes.robust_circle(pts, NIB_PX * u)
    near = np.abs(np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - r) < NIB_PX * u
    if not near.any() or _coverage(pts, cx, cy, near) < 0.5:
        return sil
    yy = np.arange(sil.shape[0], dtype=np.float32)[:, None]
    xx = np.arange(sil.shape[1], dtype=np.float32)[None, :]
    rr = np.hypot(xx - np.float32(cx), yy - np.float32(cy))
    out = sil.copy()
    for wrong, value in (((sil > 0) & (rr > r + NIB_PX * u), 0),
                         ((sil == 0) & (rr < r - NIB_PX * u), 255)):
        n, lbl, st, _ = cv2.connectedComponentsWithStats(wrong.astype(np.uint8), 4)
        for c in range(1, n):
            x, y, w, h = st[c][:4]
            ys, xs = np.nonzero(lbl[y:y + h, x:x + w] == c)
            if np.abs(rr[ys + y, xs + x] - r).max() > NIB_HEIGHT * r:
                continue
            ang = np.sort(np.arctan2(ys + y - cy, xs + x - cx))
            # The widest empty stretch of angle is what the piece doesn't span.
            empty = max(np.diff(ang).max(initial=0), 2 * np.pi - (ang[-1] - ang[0]))
            if np.degrees(2 * np.pi - empty) < NIB_DEG:
                out[ys + y, xs + x] = value
    return out


def assign(lab: np.ndarray, palette: np.ndarray, ink_ids=(), bias: float = 1.0) -> np.ndarray:
    """Nearest palette colour per pixel. Ink distances are divided by `bias`,
    so a pixel that is only nearly as close to an ink still goes to it: the
    darker overlap where two strokes cross shouldn't fall to a substrate
    colour. The halo and contrast filters mop up what this over-claims."""
    best = np.full(lab.shape[:2], np.inf, np.float32)
    out = np.zeros(lab.shape[:2], np.uint8)
    d = np.empty(lab.shape[:2], np.float32)
    t = np.empty_like(d)
    for i, c in enumerate(palette):
        # Channel by channel, in place: (lab - c) ** 2 on the whole image
        # makes several full-size float temporaries per colour.
        d.fill(0)
        for ch in range(3):
            np.subtract(lab[..., ch], c[ch], out=t)
            np.multiply(t, t, out=t)
            d += t
        np.sqrt(d, out=d)
        if i in ink_ids:
            d /= bias
        better = d < best
        out[better] = i
        best[better] = d[better]
    return out


# --- masks --------------------------------------------------------------------

def silhouette(labels: np.ndarray, bg_id: int, u: int) -> np.ndarray:
    obj = (labels != bg_id).astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (4 * u + 1, 4 * u + 1))
    obj = cv2.morphologyEx(obj, cv2.MORPH_OPEN, k)
    n, lbl, st, _ = cv2.connectedComponentsWithStats(obj, 8)
    if n <= 1:
        return np.zeros_like(obj)
    big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    sil = (lbl == big).astype(np.uint8) * 255
    cs, _ = cv2.findContours(sil, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    out = np.zeros_like(sil)
    cv2.drawContours(out, cs, -1, 255, -1)        # fill holes
    return out


def clean_inks(masks: list, sil: np.ndarray, lab: np.ndarray, u: int, rejects: list):
    """Specks, halo slivers and low-contrast blobs out.

    Halo = most of the blob hugs another ink. Contrast = Lab distance between
    the blob's median colour and the median of a thin band just outside it.
    Halos are counted but not boxed in `rejects`: a sliver following a ring
    has a bounding box the size of the ring, which would mislead more than
    it shows.
    """
    ring = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (4 * u + 1, 4 * u + 1))
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    masks = [cv2.morphologyEx(m & sil, cv2.MORPH_OPEN, k) for m in masks]
    hr = int(round(HALO_PX * u))
    near = [cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                    (2 * hr + 1, 2 * hr + 1)))
            for m in masks]
    # The object's own edge counts as "another colour": a sliver of ink
    # hugging the silhouette is glare along a rim, not artwork.
    edge = cv2.dilate(255 - sil, cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                           (2 * hr + 1, 2 * hr + 1)))
    out = []
    for i, m in enumerate(masks):
        others = edge.copy()
        for j, nm in enumerate(near):
            if j != i:
                others |= nm
        n, lbl, st, _ = cv2.connectedComponentsWithStats(m, 8)
        keep = np.zeros(n, bool)
        for c in range(1, n):
            x, y, w, h, area = st[c]
            box = [int(x / u), int(y / u), max(1, int(w / u)), max(1, int(h / u))]
            if area < MIN_AREA_PX * u * u:
                # Only box specks big enough to matter; a photo has hundreds.
                rejects.append({"reason": "small",
                                "bbox": box if area >= MIN_AREA_PX * u * u / 3 else None,
                                "area_px": int(area / u / u)})
                continue
            comp = lbl[y:y + h, x:x + w] == c
            hug = (others[y:y + h, x:x + w][comp] > 0).mean()
            if hug > HALO_FRACTION:
                rejects.append({"reason": "halo", "bbox": None, "area_px": int(area / u / u)})
                continue
            pad = 3 * u
            y0, y1 = max(0, y - pad), min(m.shape[0], y + h + pad)
            x0, x1 = max(0, x - pad), min(m.shape[1], x + w + pad)
            inside = (lbl[y0:y1, x0:x1] == c).astype(np.uint8)
            band = (cv2.dilate(inside, ring) > 0) & (m[y0:y1, x0:x1] == 0)
            if band.any():
                sub = lab[y0:y1, x0:x1]
                contrast = np.linalg.norm(np.median(sub[inside > 0], axis=0)
                                          - np.median(sub[band], axis=0))
                if contrast < MIN_CONTRAST:
                    rejects.append({"reason": "low contrast", "bbox": box,
                                    "area_px": int(area / u / u)})
                    continue
            keep[c] = True
        out.append(np.where(keep[lbl], 255, 0).astype(np.uint8))
    return out


def fill_foreign_holes(m: np.ndarray, lab: np.ndarray, u: int) -> np.ndarray:
    """Fill holes that look more like the ink than like the shape's surroundings.

    A letter's counter shows the substrate around the letter (blurred toward
    the ink if it is narrow), so it stays a hole. Where two strokes cross, the
    darker overlap can fall to some other colour and punch a hole the artwork
    never had; it still looks like ink, so it gets filled. Only holes up to a
    quarter of their shape qualify: a ring's middle differs from its outside
    too, and that is the design.

    The shape's ink colour and surroundings colour are measured once per
    shape, and each hole only within its own bounding box. (Measuring the
    shape again for every hole made a big shape with hundreds of holes — a
    metal rim picked as an ink — take most of a minute.)
    """
    cs, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if hier is None:
        return m
    holes_of: dict[int, list] = {}
    for i, c in enumerate(cs):
        parent = hier[0][i][3]
        if parent >= 0 and cv2.contourArea(c) <= 0.25 * cv2.contourArea(cs[parent]):
            holes_of.setdefault(parent, []).append(c)
    if not holes_of:
        return m
    out = m.copy()
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * u + 1, 2 * u + 1))
    for parent, holes in holes_of.items():
        x, y, w, h = cv2.boundingRect(cs[parent])
        pad = 3 * u
        y0, y1 = max(0, y - pad), min(m.shape[0], y + h + pad)
        x0, x1 = max(0, x - pad), min(m.shape[1], x + w + pad)
        shape = np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.drawContours(shape, [cs[parent]], -1, 1, -1, offset=(-x0, -y0))
        around = (cv2.dilate(shape, k) > 0) & (shape == 0)
        ink = (m[y0:y1, x0:x1] > 0) & (shape > 0)
        if not around.any() or not ink.any():
            continue
        sub = lab[y0:y1, x0:x1]
        ink_col = np.median(sub[ink], axis=0)
        out_col = np.median(sub[around], axis=0)
        for c in holes:
            hx, hy, hw, hh = cv2.boundingRect(c)
            hole = np.zeros((hh, hw), np.uint8)
            cv2.drawContours(hole, [c], -1, 1, -1, offset=(-hx, -hy))
            if not hole.any():
                continue
            h_col = np.median(lab[hy:hy + hh, hx:hx + hw][hole > 0], axis=0)
            if np.linalg.norm(h_col - ink_col) < np.linalg.norm(h_col - out_col):
                cv2.drawContours(out, [c], -1, 255, -1)
    return out


def _coverage(pts, cx, cy, inl) -> float:
    ang = np.arctan2(pts[inl, 1] - cy, pts[inl, 0] - cx)
    return np.unique(((ang + np.pi) / (2 * np.pi) * 36).astype(int) % 36).size / 36


def carve_rings(m: np.ndarray, u: int) -> np.ndarray:
    """Cut shapes free of a ring they touch, so the ring traces as a circle."""
    cs, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if hier is None:
        return m
    m = m.copy()
    yy = xx = None      # float32 open grids: broadcasting, not two full int64 images
    for i, c in enumerate(cs):
        pts = c[:, 0, :].astype(float)
        if len(pts) < 60:
            continue
        cx, cy, r, frac, _ = shapes.robust_circle(pts, CIRCLE_TOL_PX * u)
        if r < 10 * u or not (0.5 <= frac < 0.97):
            continue
        out_by = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - r
        # Nothing is attached to a shape that is just not quite round (an oval
        # O): cutting it would only shave a crescent off.
        reach = -out_by.min() if hier[0][i][3] >= 0 else out_by.max()
        if reach < ATTACHED_PX * u:
            continue
        res = np.abs(out_by) < CIRCLE_TOL_PX * u
        if _coverage(pts, cx, cy, res) < 0.75:
            continue
        if yy is None:
            yy = np.arange(m.shape[0], dtype=np.float32)[:, None]
            xx = np.arange(m.shape[1], dtype=np.float32)[None, :]
        rr = np.hypot(xx - np.float32(cx), yy - np.float32(cy))
        gap = CARVE_PX * u
        if hier[0][i][3] >= 0:      # a hole: attachments sit inside it
            m[(rr > r - gap) & (rr < r - 0.5 * u)] = 0
        else:                       # an outer edge: attachments sit outside
            m[(rr > r + 0.5 * u) & (rr < r + gap)] = 0
    return m


# --- tracing ------------------------------------------------------------------

def corner_preserving_smooth(p: np.ndarray, h_max: int, s: int) -> np.ndarray:
    """Moving average whose window never reaches across a corner."""
    n = len(p)
    if n < 4 * s + 3 or h_max < 1:
        return p
    a = p - np.roll(p, s, axis=0)
    b = np.roll(p, -s, axis=0) - p
    cos = (a * b).sum(1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1) + 1e-9)
    corner = cos < np.cos(np.radians(40))
    idx = np.arange(n)
    if corner.any():
        # Distance (in contour steps, wrapping) to the nearest corner, via a
        # sorted search rather than an n x corners matrix.
        cidx = idx[corner]
        ext = np.concatenate([cidx - n, cidx, cidx + n])
        pos = np.searchsorted(ext, idx)
        d = np.minimum(np.abs(ext[pos] - idx), np.abs(idx - ext[pos - 1]))
    else:
        d = np.full(n, n)
    h = np.clip(d - 1, 0, h_max).astype(int)
    ext = np.vstack([p, p, p])
    csum = np.vstack([np.zeros((1, 2)), np.cumsum(ext, axis=0)])
    i = idx + n
    return (csum[i + h + 1] - csum[i - h]) / (2 * h + 1)[:, None]


def _outline(pts: np.ndarray, u: int, span_px: float):
    """Smooth + simplify a raw pixel contour (fine outline)."""
    sm = corner_preserving_smooth(pts, int(round(SMOOTH_PX * u)),
                                  max(2, int(round(span_px * u))))
    return sm, cv2.approxPolyDP(sm.astype(np.float32).reshape(-1, 1, 2),
                                SIMPLIFY_PX * u, True)[:, 0, :].astype(float)


def axis_fraction(coarse: np.ndarray, u: int) -> float:
    """Share of a coarse outline's perimeter on near-horizontal/vertical edges."""
    n = len(coarse)
    if n < 3:
        return 0.0
    kinds = shapes._kinds(coarse, SQUARE_TOL_DEG, SQUARE_SHIFT_PX * u)
    lengths = np.hypot(*(np.roll(coarse, -1, axis=0) - coarse).T)
    total = lengths.sum()
    return float(lengths[[k is not None for k in kinds]].sum() / total) if total else 0.0


def classify(c, u: int, cfg, rough: bool):
    """Decide what a shape is before deciding how to clean it up.

    circle      -> a true circle
    rectilinear -> lettering-style: mostly horizontal/vertical edges
    freeform    -> everything else (a swoosh, a tapered star, a silhouette)
    """
    pts = c[:, 0, :].astype(float)
    if cfg.circles and len(pts) >= 60:
        # A silhouette edge is rougher (glare, shadow, a bevelled rim) than
        # printed ink, so it qualifies as a circle on looser terms.
        tol, need, max_rms = (2.0, 0.85, 1.0) if rough else (CIRCLE_TOL_PX, 0.97, 0.6)
        cx, cy, r, frac, rms = shapes.robust_circle(pts, tol * u)
        if r >= 8 * u and frac >= need and rms <= max_rms * u:
            return "circle", (cx, cy, r)
    if cfg.circles and len(pts) >= 60:
        # A round sign seen slightly from the side. Emitted as a polyline.
        e = shapes.fit_ellipse(pts, (2.0 if rough else 1.2) * u)
        if e is not None:
            return "ellipse", e
    if cfg.square and not rough:
        sm, _ = _outline(pts, u, CORNER_SPAN_LETTER_PX)
        coarse = cv2.approxPolyDP(sm.astype(np.float32).reshape(-1, 1, 2),
                                  SQUARE_SIMPLIFY_PX * u, True)[:, 0, :].astype(float)
        if axis_fraction(coarse, u) >= RECTILINEAR_FRACTION:
            return "rectilinear", coarse
    return "freeform", None


def trace_layer(m: np.ndarray, u: int, cfg, rough: bool = False) -> list:
    """Mask -> [(points_xy_up, kind)] where kind is 'circle' or 'poly'.

    Each shape is classified first (see classify) and cleaned up by the
    rules for its class, rather than one set of rules for the whole layer.
    """
    cs, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if hier is None:
        return []
    classes = {}

    def cls(i):
        if i not in classes:
            classes[i] = classify(cs[i], u, cfg, rough)
        return classes[i]

    out, squared = [], []
    for i, c in enumerate(cs):
        if cv2.contourArea(c) < MIN_AREA_PX * u * u * 0.5:
            continue
        pts = c[:, 0, :].astype(float)
        parent = hier[0][i][3]
        kind, info = cls(i)

        if kind == "circle":
            out.append((shapes.circle_points(*info), "circle"))
            continue

        if kind == "ellipse":
            out.append((shapes.ellipse_points(*info), "poly"))
            continue

        # A counter inside a letter is part of the letter: it follows the
        # letter's class, whatever its own outline looks like.
        letter = kind == "rectilinear" or (parent >= 0 and cls(parent)[0] == "rectilinear")
        if letter and parent >= 0 and shapes.is_boxy(pts, 0.7):
            out.append((shapes.box(pts), "poly"))
            squared.append(len(out) - 1)
            continue

        # Corners are judged over a span: short for lettering, whose corners
        # are close together and must stay crisp; long for everything else,
        # so a one-pixel stair-step on a thin line isn't mistaken for one.
        sm, ap = _outline(pts, u, CORNER_SPAN_LETTER_PX if letter else CORNER_SPAN_PX)
        if len(ap) < 3:
            continue
        if letter:
            coarse = info if kind == "rectilinear" else cv2.approxPolyDP(
                sm.astype(np.float32).reshape(-1, 1, 2),
                SQUARE_SIMPLIFY_PX * u, True)[:, 0, :].astype(float)
            ap = shapes.snap_guided(ap, coarse, SQUARE_TOL_DEG, SQUARE_SHIFT_PX * u,
                                    (SQUARE_SIMPLIFY_PX + SIMPLIFY_PX) * u)
            ap = shapes.square_corners(ap, SQUARE_CORNER_PX * u)
            squared.append(len(out))
        out.append((ap, "poly"))

    if squared:
        lined = shapes.share_lines([out[i][0] for i in squared], SHARE_LINE_PX * u)
        for i, p in zip(squared, lined):
            out[i] = (p, "poly")
    return out


# --- entry point --------------------------------------------------------------

def extract(path: str, cfg):
    """Returns (gray, paths_px[(row,col) arrays, closed], meta, dpi, report)."""
    gray, dpi, dpi_source = load_gray(path, cfg.dpi)
    bgr = load_color(path)
    h, w = bgr.shape[:2]
    u = cfg.upsample or int(np.clip(round(TARGET_PX / max(h, w)), 1, 4))

    # Automatic: find the object, then its colours. A set number of colours
    # clusters the whole photo into that many instead.
    obj, bg = find_object(bgr)
    found = None
    if obj is not None and cfg.colors < 2:
        found = auto_palette(bgr, obj, bg, cfg.inks)
    if found:
        *found, sub_id = found
    palette, ink_ids, bg_id, info = found or build_palette(
        bgr, cfg.colors if cfg.colors >= 2 else FALLBACK_K, cfg.inks)
    up = cv2.resize(bgr, None, fx=u, fy=u, interpolation=cv2.INTER_CUBIC) if u > 1 else bgr
    lab = _lab(cv2.GaussianBlur(up, (5, 5), 0))
    labels = assign(lab, palette, ink_ids, 1.0 if info['auto'] else INK_BIAS)
    if obj is None:
        sil = silhouette(labels, bg_id, u)
    else:
        sil = cv2.resize(obj, labels.shape[::-1], interpolation=cv2.INTER_CUBIC)
        sil = ((cv2.GaussianBlur(sil, (0, 0), 1.2 * u) > 127) * 255).astype(np.uint8)
        if bg is None and cfg.circles:
            sil = round_off(sil, u)
    if found:
        line = nearest_line(labels, lab, palette, ink_ids, sub_id)
        labels = unblend(labels, ink_ids, sub_id, line)
        labels = absorb_specks(labels, ink_ids, u)
        labels = recover_glare(labels, palette, ink_ids, sub_id, sil, u, line)
        del line

    rejects: list = []
    masks = clean_inks([((labels == i) * 255).astype(np.uint8) for i in ink_ids],
                       sil, lab, u, rejects)
    masks = [fill_foreign_holes(m, lab, u) for m in masks]
    if found:
        masks = [drop_off_colour(m, lab, palette[i], palette[sub_id], u, rejects)
                 for i, m in zip(ink_ids, masks)]
        masks = [drop_fine_print(m, u, rejects) for m in masks]
    if cfg.circles:
        masks = [carve_rings(m, u) for m in masks]

    layers = [("OUTLINE", info["background"], sil, False)]
    layers += [(f"INK{n + 1}", info["inks"][n], m, True) for n, m in enumerate(masks)]

    paths_px, meta = [], []
    layer_report = []
    for name, color, m, is_ink in layers:
        if not is_ink:
            # The silhouette's outer edge only; its inside is the inks' business.
            cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            m = np.zeros_like(m)
            if cs:
                cv2.drawContours(m, [max(cs, key=cv2.contourArea)], -1, 255, -1)
            color = "#8a8f98"
        traced = trace_layer(m, u, cfg, rough=not is_ink)
        for pts, kind in traced:
            rc = np.column_stack([pts[:, 1], pts[:, 0]]) / u
            paths_px.append((rc, True))
            meta.append({"layer": name, "color": color, "kind": kind})
        layer_report.append({"name": name, "color": color, "paths": len(traced)})

    n_circles = sum(1 for m_ in meta if m_["kind"] == "circle")
    pre = {
        "kept": len(paths_px),
        "dropped_border": 0,
        "dropped_small": sum(1 for r in rejects if r["reason"] == "small"),
        "dropped_halo": sum(1 for r in rejects if r["reason"] == "halo"),
        "dropped_contrast": sum(1 for r in rejects if r["reason"] in ("low contrast", "off colour")),
        "rejects": [r for r in rejects if r["bbox"]],
        "ink_fraction": float(sum((m > 0).mean() for m in masks)),
        "dpi": dpi,
        "dpi_source": dpi_source,
        "px_per_mm": cfg.px_per_mm(dpi),
        "upsample": u,
        "palette": info,
        "layers": layer_report,
    }
    vec = {
        "segments": len(paths_px), "stitched": len(paths_px),
        "collapsed_junctions": 0, "dropped_short": 0, "dropped_spur": 0,
        "kept": len(paths_px), "closed": len(paths_px), "circles": n_circles,
        "vertices": int(sum(len(p) if m_["kind"] != "circle" else 1
                            for (p, _), m_ in zip(paths_px, meta))),
    }
    return gray, paths_px, meta, dpi, {"preprocess": pre, "vectorize": vec}
