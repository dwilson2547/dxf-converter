# A faded spot in a printed outline lost the shape's inside and outside edges (3.2.0)

**Date:** 2026-12-12 · **Fixed in:** 3.3.0

## Symptom
Converting the printed quilt template with default settings, the tree outline came back as one
long thin loop running round both edges of its printed line. There was no separate inside and
outside edge, so the stencil step had no shape to use. Zoomed in at the right side of the tree,
below the holly berries, the line stops and restarts at a pale spot in the ink.

## Cause
The ink is faded across about 0.3 mm of the line, at pixel (2383, 1383) on the 300 DPI page.
After background flattening, the pale spot falls on the paper side of the Otsu threshold. That
breaks the line. With the line open, the paper inside the tree connects to the paper outside it,
and tracing gives one contour round the stroke.

The earlier write-up ([2026_12_12_template_near_edge_dropped_as_border.md](2026_12_12_template_near_edge_dropped_as_border.md))
put this break at the sharp tips. That was wrong. The tips are not involved: this is the only
break in the tree's line.

*Close gaps* 0.3 joined it, but it was off by default and its documentation didn't point at this
case. It is also a closing over the whole page. On this page it merged 59 other paths (lettering,
dashes), and it filled the tree's inner tip, cutting the inside edge from 216.6 to 215.1 mm tall.

## Not obvious: how far a closing reaches
A closing with a disc of radius r does not bridge every gap narrower than 2r. Between two flat
line ends of width w, the bridge survives the erosion only while the gap g ≤ 2·√(r·w − w²/4),
roughly 2·√(r·w). With 0.4 mm lines and a 1 mm closing, that is about 0.85 mm. A 1.6 mm break
still didn't join with a 2.6 mm kernel (measured). To bridge a gap regardless of line width, the
proposal has to come from the line ends themselves.

## Fix
`preprocess.mend_breaks`, on by default (`mend_breaks_mm` = 1.0, clamped to 3), runs after the
border and speck filters. Line ends come from the skeleton after peeling 0.5 mm off every tip
(whiskers and the fork a square end skeletonises into go), each with the direction of the last
1 mm of line. Joins are proposed in two ways:
- a closing of that size, which also covers a line ending just short of another;
- a stroke between two ends: straight across when each points within 30° of the other, or
  through the point where their directions meet (crossing at more than 15°) when a corner
  faded. The paper it crosses, counting the specks dropped just before as ink, must be at most
  the setting. It is drawn as wide as the thinner line.

A proposed join is kept only if all of these hold:
- it lies straight ahead (within 30°) of a line's tip, within the gap. This is what keeps shapes
  that nearly touch apart, since no line ends there, and the side-by-side tips of a narrow neck;
- it splits paper that was one 4-connected region into two pieces of at least 20 mm² each;
- that loop needs at most 3 joins (a dashed line needs one per dash);
- the join is no bigger than 2 kernels plus twice the widest line near it (half-widths capped
  at the gap). Without this, crowded proposals run together into one blob that counts as a
  single join.

A final pass confirms that each split still happens with only the kept joins in place.

The first version (f59c007) had no tip rule. A self-review found it would weld shapes that nearly
touch: probed, a diamond 0.5 mm inside a square got 4 joins and a star inside a circle got 3–5.
It also sized the join limit from the median line width over the whole page, so a 3 mm line
broken on a diagonal among thin lines wasn't mended, and dropped specks made a break with ink
left in it look wider than it was. The rework fixed all three; each has a test that fails on the
first version. Lines over about 3 mm wide still aren't mended (their ends fork into branches
longer than the peel). The first version didn't mend those either.

On this page, settings from 0.5 to 3 mm all join exactly one break, the tree's. With the defaults
the page gives 231 paths. The tree comes back as 210.2 × 220.9 mm outside and 209.6 × 216.6 mm
inside, and the stencil step pairs the two edges into one shape. The repo's own sample scan
(`samples/cl_35_profile.png`) gets no joins at any setting.

The size guard was found by trying 3 mm on this page: around the dashed "Templates" oval and
its lettering, the proposed joins formed one web that closed the oval. The regression test uses
two staggered dashed rings, and it fails without the guard.
