# Detection log

Why detection works the way it does: what prompted each change, what was measured, what was tried
and dropped. **Read this before tuning detection, and add an entry (newest first) with every change
to it.** What shipped is in [`CHANGELOG.md`](../CHANGELOG.md); how the current pipeline works is in
the [README](../README.md#photo-mode) and the docstrings in `dxfconv/photo.py` and
`dxfconv/preprocess.py`.

Entries up to 3.3.0 were written on 2026-12-22 from the commits, changelog and issue write-ups.
Those rarely say what was tried and dropped, so a missing "Tried" there means not recorded.

## Reference images

Re-run the ones for the mode you changed; a fix for one image can break another.

| Image | Mode | Hard part | Expected (defaults) | Where |
|---|---|---|---|---|
| Texaco 1, 592×517 | photo | wood and striped cloth behind it, shadow at the rim | 14 paths: outline 1, black 10, red 2, green 1 (3.6.0) | Saved scan "texaco 1" on the live site |
| Texaco 2, 554×554 | photo | reflection across the lettering, tiny legal text | 21 paths: outline 1, black 16, red 3, green 1 (3.6.0) | Saved scan "texaco 2" on the live site |
| Seeburg badge | photo | gold rim the same tone as thin gold sparkles | ⚠ not re-run on 3.6.0; only the synthetic badge in `tests/test_photo.py` was | Not in the repo |
| Quilt template, 300 DPI PDF | scan | outline 1.9 mm from the page edge, faded break in its line | 231 paths, one mended break (3.3.0) | Not in the repo |
| `samples/cl_35_profile.png` | scan | 4 scanner edge stripes | stripes dropped, no mended breaks (3.3.0) | In the repo |

Path counts only show that something changed. Look at the `--preview` image as well.

## 3.6.0 — 2026-12-22 — photo: automatic object and colours

**Prompt.** Both Texaco signs needed redrawing by hand. Texaco 1 gave 26 paths with wood and cloth
traced and no green. Texaco 2 gave 30, with green lumped into black, the T, E and ring broken by
glare, and a ragged outline.

**Causes and changes**

| Cause | Change |
|---|---|
| A fixed 4 colours: the backdrop used some up, and green merged with black | `find_object`, then `auto_palette`: over-cluster to 14, merge shades. `colors` defaults to 0 (auto); 2–8 keeps the old palette |
| A busy backdrop has no single border colour | GrabCut, then `_peel` (backdrop left on the edge, by colour) and `round_off` (by shape) |
| Glare moves black through greys that are nearer to green | `unblend` and `recover_glare`: go by the ink–substrate line a pixel lies on, not the nearest colour |
| Existing bug: `carve_rings` cut a crescent off a slightly oval O | It now skips a shape with nothing reaching `ATTACHED_PX` (5) from the ring |

**Tried and dropped**
- `GLARE_MAX` 0.78: cut the top of Texaco 2's T again. Back to 0.85.
- `OFF_COLOUR` 25: removed the real red triangle inside Texaco 2's A, which sits 38.6 off its line
  because of its own blur. The brass grommet the rule is for sits at 55.9. Now 45, so the margin is
  only about 6 on one side and 11 on the other.
- Offering a washed-out pixel to every ink: green claimed parts of black's glare. Each pixel is now
  offered only to the ink whose line it lies nearest.
- Dropping fine print by stroke width: replaced by lettering height (`FINE_PX` 10).
- Trimming the rim by angular width alone (`NIB_DEG` 20, then 30): now 45° plus a height limit
  (`NIB_HEIGHT` 0.2 of the radius). Shadow nibs on Texaco 1 stand up to about 26 px off a 186 px
  circle; the bracket stands off by 90–144 px.

**Known limits.** The tip of Texaco 1's bracket is clipped. Lettering under about 10 px high is
dropped, including Texaco 1's "REG. T.M.". The dots in Texaco 2's "REG. T.M." are lost.
The thresholds were tuned on two signs only.

**Cost.** 12 MP photo: 8.3 s, 1.06 GB peak, against 5.4 s, 0.74 GB with 4 colours (pod limit 3 GiB).

## 3.3.0 — 2026-12-12 — scan: mend faded breaks

**Prompt.** A faded spot of about 0.3 mm in a template's outline merged its inside and outside edges.

**Change.** `mend_breaks` joins a break only straight ahead of a line's tip and only where that closes
a loop.

**Tried and dropped.** *Close gaps* on by default: it merged 59 other paths on the same page. The first
version, without the line-tip rule, welded shapes that nearly touch.
Full write-up: [issue](issues/2026_12_12_faded_break_lost_both_edges.md).

## 3.1.0 — 2026-12-12 — scan: keep drawings near the page edge

**Prompt.** The biggest shape on a template vanished: its outline came within 1.9 mm of the edge, and
the border rule dropped anything reaching into the 3 mm band.

**Change.** A shape in the band is dropped only if it comes within 1 mm of the scan's edge, stays
within three margins of it, or has at least half its ink in the band.

**Tried and dropped.** Requiring exact edge contact: it let through stripes that start just inside.
Full write-up: [issue](issues/2026_12_12_template_near_edge_dropped_as_border.md).

## 2.0.1 — 2026-10-02 — photo: speed on large-area inks

**Prompt.** Picking the metal rim's colour on the Seeburg badge took 87 s on the cluster.

**Change.** `fill_foreign_holes` measures each shape once, not once per hole: 1.4 s locally, same output.

## 1.0.1 — 2026-10-02 — photo: memory

**Prompt.** The pod was OOM-killed at 1 GiB.

**Change.** Colours are clustered on a copy at most 1200 px long, and full-size float64/int64
temporaries are gone. A 1 MP photo went from about 780 to 470 MB. Keep new steps free of full-size
multi-channel temporaries. Write-up: [issue](issues/2026_10_02_photo_mode_oom.md).

## 1.0.0 — 2026-10-01 — photo mode

**Prompt.** Grayscale thresholding fails on a colour emblem: red paint and a gold rim are the same
mid-tone, and glare hides the rim's edge.

**Change.** Separate colours in Lab, then clean each ink of specks, halo slivers and low-contrast
shading. Shapes are classified (circle, lettering, freeform) before they are smoothed. Squaring picks
its straight edges on a coarse outline, so tapers don't turn into stairs.

## 0.1.0 — 2026-09-25 — scan mode

Grayscale threshold after background flattening, rejection of specks and edge stripes, then outline
or centreline tracing. Outline is the default because the pen rides against the object, so the inner
edge is the true boundary (checked against calipers, per `dxfconv/config.py`).
