# Biggest shape on a printed template dropped as a border artifact (3.0.1)

**Date:** 2026-12-12 · **Fixed in:** 3.1.0

## Symptom
A scanned printed template (Letter, 300 DPI: a large tree outline plus small star, leaf and berry
shapes) converted with every small shape and none of the tree, the largest shape on the page. The
report showed 2 border artifacts; the *Removed* view boxed almost the whole page in red.

## Cause
`preprocess.clean` dropped any connected ink region whose bounding box reached into the
`border_margin_mm` band (default 3 mm = 35 px at 300 DPI). The rule was written for scanner edge
stripes, which sit on the edge. The tree's outline came to 22 px (1.9 mm) of the paper's left edge.
That outline is one connected region spanning the page, so the whole tree went.

Measured on the regions the old rule dropped:

| Scan | Region | Ink inside the band | Touches the scan's edge |
|---|---|---|---|
| `samples/cl_35_profile.png` | 4 edge stripes | 100 % | yes |
| the template | tree outline, 210 × 221 mm | 1.3 % | no (22 px away) |
| the template | 15 px speck | 100 % | no (1 px away) |

## Fix
A region reaching into the band is a border artifact only if (`_is_border_artifact`):
- it comes within 1 mm of the scan's edge. Thresholding can leave a stripe a pixel short, and a
  rendered PDF has a white rim where the scan stops short of the page (6 px, 0.5 mm, on the
  right side of this one);
- it stays within three margins (9 mm) of an edge: a shadow wider than the band;
- or at least half its ink is inside the band.

The sample still drops its 4 stripes; the template keeps the tree (1.9 mm away, spans the page,
1.3 % in band) and drops only the speck. Regression tests: a 100 mm circle 1.5 mm from the edge is
kept; stripes 1–1.5 mm, 1–7 mm, 0.5–10.5 mm and 0–6 mm from the edge are all dropped. The
self-review of the first version (edge contact had to be exact, no zone rule) found the 1–7 mm and
0.5–10.5 mm cases.

## Also seen on this scan
In outline mode the tree came back as one loop running round both edges of its printed line: the
line has a break, so it never encloses an inside. *Close gaps* 0.3 mm gives inner and outer edges
as separate paths. (Corrected later: the break is one faded spot in the line, not the sharp tips,
and 3.3.0 mends it by default; see
[2026_12_12_faded_break_lost_both_edges.md](2026_12_12_faded_break_lost_both_edges.md).)

## Check next time
When a big shape vanishes, open *Removed*: a red box around most of the page means the border
rule fired. Probe a scan's border-touching regions (ink in band, edge contact) before tuning the
rule further.
