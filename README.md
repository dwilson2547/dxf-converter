# dxf-converter

Turns a scanned pen tracing into a clean, to-scale DXF that Onshape imports without complaint.

Traced an object onto paper, scanned it, and now the online converter hands you a file full of
speckle that jams the import. This does the conversion locally, keeps the real-world scale, and
emits geometry entities and nothing else.

## Web UI

```
./run.sh          # http://127.0.0.1:8077
```

Drop a scan in (PNG, JPEG, TIFF, BMP, WebP, or a PDF — its first page) and you get the detected
geometry over the faded scan. From there:

- **Click** a path to select it, **Del** to remove it. The sidebar lists every path sorted
  shortest-first, so leftover dirt sorts to the top where you can delete it in one click.
- **Shift+drag** boxes-selects paths (a path is only caught when it fits entirely inside the box,
  so brushing past a long curve doesn't sweep it up with the dirt).
- **Drag a point** to move it, **Ctrl+click** a line to add one there (keep the button down to drag it; Alt+click works too), **Del** with a point selected
  removes just that point.
- **Ctrl+Z** / **Ctrl+Shift+Z** undo and redo.
- The **Removed** toggle boxes what the filters threw out, so you can see what it discarded
  instead of taking its word for it.

Adjust the detection settings and hit **Re-detect** to run the pipeline again. With hand edits
it asks first, and **Undo** brings the previous paths back.

### Quilt stencils

A stencil the sewing-machine foot rides against, so the needle sews the drawn shape. Select the
shapes (outline mode gives both edges of a printed line; select both, the stencil follows the
middle of the line), set the **needle offset** (needle to the edge of the foot; 1/4 in by
default, inches or mm) and **Preview**. An offset of **0** makes both stencils the shape itself,
along the middle of the drawn line: for tracing it onto the fabric and sewing by hand when the
foot can't follow the shape.

- **Outside** — a solid the foot rides around: the shape shrunk by the offset.
- **Inside** — a window in a plate (with a border round it) that the foot rides inside: the shape
  grown by the offset.

A round foot can't follow every corner: outside, points come back rounded and parts narrower than
twice the offset are lost; inside, notches come back rounded. So the preview draws each stencil
(orange) and the line the machine will actually sew (pink dashes), says how far that line strays
from the shape, and picks the closer stencil per shape; change it or leave a shape out. **Download
3MF** gives one named, closed solid per stencil at the chosen thickness, laid out apart, for
Bambu Studio (or any slicer); **Download DXF** gives the outlines. Bambu Studio says the file is
"not from Bambu Lab" and loads geometry only: expected, there is nothing else in it. If a selected
shape is skipped as "not enclosing anything", its line has a break that *Mend breaks* didn't join:
raise *Mend breaks* (under Advanced) and Re-detect.

### Signs in colour

A flat multi-colour sign from what's on the canvas, for a printer with several filaments (an AMS
on a Bambu P1S: at most 8 colours a print). Each layer is a colour: photo mode gives one per ink
(pick the inks to get the right ones), and *OUTLINE* is the silhouette. The sign is everything the
visible paths enclose; whatever no colour covers is the **base** colour, which starts as the
photo's biggest non-ink colour (the cream of an enamel badge). Hide a layer to leave it out: hide
*OUTLINE* to drop a rim. **Preview** fills each colour's region on the canvas and lists them with
a swatch to change the colour.

- **Flush** — colours inlaid into the base, one flat face. A backing of **0** is a flat mosaic,
  every piece the same thickness.
- **Raised** — colours stand up by the colour layer from a backing in the base colour.

**Merge similar colours** (CIE ΔE, 12 by default) prints near shades as one filament, so letters
that came out a few percent apart don't each take a colour; a colour close to the base joins it.
Setting two swatches to the same colour merges them too. The count turns orange past 8. Pieces
standing apart from the rest are listed, and tiny ones circled on the canvas: usually specks to
select and delete. **Download 3MF** gives one object made of parts, one per colour, each carrying
its colour (`m:colorgroup`): Bambu Studio asks which filament each colour gets, and the parts stay
in place.

### Accounts and saved scans

Anyone can upload, edit and download without an account. When the server has a database, image
storage and an authentik OIDC client configured (see *Cluster deploy*), the top bar offers
**Sign in**, which goes through authentik (Google) in a popup so an open edit isn't lost; there
are no local passwords. Your first sign-in creates your account. Signed in:

- **Save** in the editor stores the image and your current geometry as a scan; **Save version**
  adds a numbered version (label, note) — nothing is overwritten.
- **Home** lists your scans with thumbnails, filter and sort; open one to carry on where you left
  off, rename or delete it.
- The **Versions** panel loads, labels or deletes versions, and **Compare** overlays another
  version (dashed, flip with **B**) with a table of what changed.
- **Account** (your name, top right) signs out everywhere or deletes your account. Admin is the
  authentik group `dxf-converter-admins`, synced at each sign-in (sessions last 7 days, so a
  removal takes effect at the latest then, or at once via **Admin → Sign out**). Admins get
  **Admin**: users with their saved content, sign a user out, delete content or users.

Without a database the tool works exactly as before: upload, edit, download, nothing kept.

## CLI

```
python3 -m dxfconv.cli samples/cl_35_profile.png -o out/profile.dxf --preview
```

```
  scan      300 DPI  (image metadata)
  ink       4 regions kept, 4 border artifacts, 4 specks dropped
  traced    6 segments -> 6 paths (6 closed)
            0 spurs pruned, 0 below min length
  vertices  354
  size      67.84 x 102.49 mm
```

A PDF works the same way (`python3 -m dxfconv.cli scan0047.pdf --preview`): its first page is
used, and the CLI says how many pages there were.

Always look at the preview PNG before opening CAD: the scan sits faded underneath, extracted
vectors are green, and anything thrown away is boxed in red. If it discarded something you
wanted, that is where you see it.

## What it does differently

**Real millimetres.** Scan DPI comes from the image metadata, so a 300 DPI scan converts at
25.4/300 mm per pixel and the part lands in Onshape at roughly its true size. Every setting below
is specified in millimetres, so the same values work whether you scan at 300 or 600.

**PDFs keep their scale too.** A scanner PDF is one image on a page whose size is the paper size.
The first page is rendered at the scan's own resolution (snapped to 150/200/300/400/600 DPI; 300
for a PDF without a scan in it) into a PNG that records that DPI, so a PDF converts at the same
size as the image inside it. Pages over 60 MP render at a lower DPI, still to scale.

**Both stroke edges, by default.** A traced line is a pen stroke about 0.5 mm wide. Tracing rides
the pen tip against the object, so the *inner* edge of that stroke is the true boundary — which is
why `--mode outline` is the default and measures accurately against calipers.

`--mode centerline` instead takes the line down the middle of each stroke. It is tidier — one curve
per stroke rather than two, crossings rejoined into continuous paths, loops closed — but that
centreline sits about half a stroke-width outside the true edge, a consistent oversize in one
direction. Use it when you want clean topology and will correct the scale, or when the drawing is
lines rather than a traced outline.

**Two kinds of scanner dirt, two rules.** Dust specks are small, so an area threshold catches them.
Edge stripes — the dark band down the margin where the lid doesn't seal — are *long and thin*, so
they sail straight through any size filter. Those need `--border-margin-mm`: of the shapes reaching
into that band, any that comes within 1 mm of the scan's edge, stays within three margins of it, or
has most of its ink inside the band goes. A drawing that only swings into the band (a template
printed close to the paper's edge) does none of those and stays. Anything that survives both still has to clear `--min-length-mm` of actual traced length.

**Faded spots are mended, near misses are not.** Ink fades in places on a printed template, and a
break a fraction of a millimetre wide turns a ring into one thin loop round its line, with no
inside or outside edge. A closing would bridge it, but it would also bridge every dash, letter and
pair of shapes that nearly touch. A break is where a line *ends*, so a join has to start straight
ahead of a line's tip, touching it: across to another end that points back at it, through the
corner where two ends' directions meet (a faded corner), or on to the ink the end points at (a
line that faded short of the one it met). Up to `--mend-breaks-mm` of line may be missing, and
specks of ink left in the faded spot count as ink. A join is kept only if it splits paper that
was one region into two pieces of at least 20 mm² each, with at most three joins per loop and no
join bigger than a gap and a line width or two. Shapes that nearly touch have no line ends there,
so they stay apart; so do the two sides of a narrow neck, whose tips end side by side. Thick
lines work too (checked to 6 mm): a square end's direction is read from the line behind it. The
editor and the CLI preview circle each join in amber.

**Crossings stay continuous** (centreline mode). Skeletonising cuts every stroke where another
stroke touches it. The pieces are rejoined by pairing branches whose tangents run straight through,
so a curve crossing another comes out as one path and a loop that touches something still closes.
On the sample scan that turns 15 fragments back into the 4 pen strokes actually drawn.

One subtlety worth knowing if you touch that code: skeletonising an X-crossing does *not* produce a
4-way junction. It produces two Y-junctions joined by a connector a few pixels long, which has to be
collapsed first or nothing pairs up.

## Scale

On the sample, the raw scan and a hand-cleaned version of the same page agree to within 0.26 mm
over 102 mm — about 0.25%. Outline output has been checked in Onshape against caliper measurements
and held up.

Any remaining error comes from the tracing, not the conversion — how squarely the pen was held
against the edge. Measure the real part, divide by the reported size, and pass the ratio to
`--scale` — or, in the web UI, type the measured size into *Largest dimension*: it rescales
what's on screen without re-detecting, so hand edits are kept (and it's undoable).

## Options

| Flag | Default | What it's for |
|---|---|---|
| `--dpi` | from metadata | Override when the scanner writes nothing useful |
| `--scale` | `1.0` | Correction factor for the finished geometry |
| `--flatten-mm` | `3.0` | Divides out paper tone and scanner shading. Must exceed stroke width |
| `--threshold` | `otsu` | `otsu`, `adaptive` (uneven lighting), or `fixed` |
| `--mend-breaks-mm` | `1.0` | Joins a break up to this wide where that closes a loop round a shape. `0` disables |
| `--close-gaps-mm` | `0` | Bridges every gap this small, everywhere (a closing). Blunter than mending |
| `--border-margin-mm` | `3.0` | Rejects edge stripes: shapes in this band that touch the edge, hug it, or sit mostly in it |
| `--min-area-mm2` | `0.30` | Speck pre-filter |
| `--min-length-mm` | `6.0` | The real "lines only" rule. Raise to be more aggressive |
| `--mode` | `outline` | `outline` keeps the true edge; `centerline` gives cleaner topology |
| `--prune-spur-mm` | `1.5` | Trims skeleton whiskers (centreline mode only) |
| `--smooth-mm` | `0.6` | Removes pixel staircase and paper wobble |
| `--simplify-mm` | `0.05` | Vertex budget. Raise for a lighter sketch |
| `--entity` | `lwpolyline` | `lwpolyline` or `spline` |
| `--origin` | `bbox` | `bbox` starts geometry at (0,0); `page` keeps its place on the sheet |
| `--source` | `scan` | `scan` for pen tracings; `photo` for colour photos (see Photo mode) |
| `--fit-mm` | — | Scale so the largest dimension is this many mm. Overrides DPI |
| `--colors` | `0` (auto) | Photo: colours to separate into, background included. Auto finds the object, then as many colours as it has |
| `--ink` | auto | Photo: trace this `#rrggbb` colour; repeatable |
| `--square` | off | Photo: square up lettering |
| `--no-circles` | — | Photo: keep circular contours as polylines |
| `--upsample` | `0` (auto) | Photo: working resolution multiplier |

## Photo mode

For a colour photo of a printed object — a badge, an emblem, a sign — rather than a pen tracing.
The web UI switches to it on its own when an upload is colourful; on the CLI:

```
python3 -m dxfconv.cli badge.webp --source photo --fit-mm 76 --square \
    --ink '#a62b0b' --ink '#af733e' --preview
```

```
  photo     3x working resolution, scale 9.04 px/mm (fit to 76 mm)
  colours   background #d1cfcb, inks #a62b0b #b0733d (picked)
  cleaned   517 specks, 22 halo slivers, 20 low-contrast blobs dropped
  layer     OUTLINE  #8a8f98  1 paths
  layer     INK1     #a62b0b  11 paths
  layer     INK2     #b0733d  6 paths
  shapes    3 circles, 15 outlines, 263 vertices
```

Scan mode thresholds in grayscale, where red paint and a gold rim are the same mid-tone. Photo mode
works in colour instead:

- **The object first.** On a plain backdrop it is whatever differs from the border's colour, so a
  white sign on white paper keeps its edge; on a busy one (wood, a tablecloth) GrabCut separates
  it. Shadow left against a round rim is trimmed off by shape.
- **One layer per ink.** The object's colours are clustered in Lab and shades of one colour merged,
  so the number of colours comes from the photo (*Colours: Auto*; set a number to cluster the whole
  photo into that many instead, without the object step's colour cleanup). The biggest colour is
  the substrate, and so is any other big area (a metal rim) unless it is black. When a thin detail shares a colour
  cluster with a big area (sparkles the same tone as a gold rim), **pick** its colour: the
  eyedropper in the UI, `--ink '#rrggbb'` (repeatable) on the CLI. Picks add to what auto found.
- **Glare is undone.** A reflection pushes black toward white, through greys nearer to some other
  colour. Such pixels lie on the line from their ink to the substrate, so they go back to that ink
  where the washed-out area is wider than an edge's blur and joins ink of that colour.
- **Fine print is dropped**: lettering under about 10 source pixels high traces as blots. Use a
  higher-resolution photo to keep it.
- **Three cleanup rules** per ink: specks; *halo slivers* — the blended fringe along another
  colour's edge (or the object's own edge) that nearest-colour assignment hands to some third
  colour; and *low-contrast blobs* — shading on a shiny rim that drifted close to an ink colour but
  doesn't stand out from what's right around it.
- **Shapes are classified before they're cleaned up.** Each contour is a *circle* (written as a
  true `CIRCLE`), *rectilinear* (lettering: at least 70% of its outline on horizontal/vertical
  edges), or *freeform* (a swoosh, a tapered sparkle). A shape that runs into a ring is cut free
  first, so the ring still fits as a circle.
- **`--square`** applies to rectilinear shapes only: edges snapped exactly straight, bevelled
  corners made square, counters made rectangles, and cap line/baseline/slit lines shared across
  letters. The decision which edges are straight is made on a coarse outline, so a tapered stroke
  stays a taper instead of turning into stairs. Freeform shapes get corner-preserving smoothing.
- **Scale from one measurement.** A photo has no DPI. Measure the real object's largest dimension
  (a badge's diameter) and pass `--fit-mm`, or enter it in the UI. It works in scan mode too.
- The object's silhouette is emitted as layer `OUTLINE`. In the UI, untick a layer to hide it and
  leave it out of the DXF; dragging a point on a circle turns it back into a polyline.

Tolerances in photo mode are in source pixels (`dxfconv/photo.py` constants), since what they remove
— blur, JPEG blocking — is pixel-scale whatever the object's size.

Known limits: a letter fused to a freeform shape (an initial joined to a swash) is classified with
the swash and is smoothed, not squared. Single-pixel jogs can survive on letters from a
low-resolution photo.

Before tuning detection, read [`docs/detection-log.md`](docs/detection-log.md): why each rule and
threshold is what it is, what was tried and dropped, and the images to re-check.

## If a scan gives you trouble

- **Strokes broken into pieces** — faint pencil or a drying pen. Try `--close-gaps-mm 0.3`, or
  `--threshold adaptive` if one part of the page scanned lighter than the rest.
- **Dirt survived** — raise `--min-length-mm`. If it's near the page edge, raise
  `--border-margin-mm`.
- **Real geometry vanished** — it was probably shorter than `--min-length-mm`; lower it. The red
  boxes in the preview tell you which rule fired.
- **A shape comes out as one loop round both edges of its line** (outline mode) — the line has a
  break (a faded spot), so it never encloses anything. *Mend breaks* joins breaks up to 1 mm by
  default; a wider one needs `--mend-breaks-mm` raised (*Mend breaks* under Advanced, up to 2 mm
  there). If it still won't join, the join failed a safety rule (it closed less than 20 mm², or
  the loop needed more than three joins): `--close-gaps-mm` forces it.
- **Sketch too heavy in Onshape** — raise `--simplify-mm` to 0.1–0.2.

## Tests

```
python3 -m pytest tests/ -q
```

The synthetic cases are drawn at known sizes in millimetres, so scale accuracy is measured against
ground truth rather than asserted. They cover both artifact classes, crossing topology, the two
modes' differing relationship to the true edge, the DXF hygiene Onshape actually cares about (no
stray `POINT` entities, mm units declared), and the web round trip including that editor deletions
reach the exported file.


The storage tests (accounts, tokens, object storage) need a Postgres and an S3 server: they start
a throwaway `postgres:17` container (or use `DXF_TEST_DATABASE_URL`) and moto's in-process S3
server, and skip if neither is available. Install the test extras with
`pip install -r requirements-dev.txt`. To also check the real bucket, set `DXF_TEST_S3_ENDPOINT`,
`_BUCKET`, `_ACCESS_KEY` and `_SECRET_KEY`; that test writes only under a random `_tests/` prefix
and removes it.

## Cluster deploy

Runs publicly at https://dxf-converter.danwils.com via ArgoCD
(`infra/cluster-config/argocd/dxf-converter.yaml`, chart `helm/dxf-converter/`, namespace
`dxf-converter`). The chart pins a release: `image.tag` in `helm/dxf-converter/values.yaml`.

Releasing `X.Y.Z` (see [`CHANGELOG.md`](CHANGELOG.md)):

```
# 1. bump __version__ in dxfconv/__init__.py, version/appVersion in Chart.yaml,
#    add a CHANGELOG entry (and one in docs/detection-log.md if detection changed)
# 2. build and push the release tag and :latest
docker build -t dwilson2547/dxf-converter:X.Y.Z -t dwilson2547/dxf-converter:latest .
docker push dwilson2547/dxf-converter:X.Y.Z && docker push dwilson2547/dxf-converter:latest
# 3. pin it, tag the repo, push — Argo rolls it out
#    (set image.tag: "X.Y.Z" in values.yaml, commit)
git tag -a vX.Y.Z -m "X.Y.Z" && git push && git push --tags
```

Accounts and saved scans need three secrets in the `dxf-converter` namespace, applied by hand
(templates in `infra/cluster-config/example-secrets/dxf-converter/secret.yml`):
`dxf-converter-db` (`DATABASE_URL` for the `dxfconv` database on the cluster postgres),
`dxf-converter-bucket-credentials` (`S3_ACCESS_KEY`, `S3_SECRET_KEY`) and `dxf-converter-oidc`
(`client_secret`, the same value as `authentik-dxf-converter-oidc` in the `authentik` namespace,
which the blueprint `infra/cluster-config/authentik/blueprints/dxf-converter.yaml` reads). The
endpoint, bucket and OIDC issuer/client/group are chart values. Tables are created on first start.
Admins are whoever is in the authentik group `dxf-converter-admins`.

Without `OIDC_ISSUER`/`OIDC_CLIENT_ID`/`OIDC_CLIENT_SECRET`/`PUBLIC_URL` the Sign in button is
hidden and the app is anonymous-only (local runs). Other knobs: `TOKEN_TTL_DAYS` (7),
`CONVERT_WAIT_S` (60, then 503 while another conversion runs), `UPLOAD_TTL_S` (6 h idle before
an upload is cleaned up) and `WORKDIR_BUDGET_MB` (1536, under the 2 Gi `emptyDir`).
Upload and convert are also rate-limited per visitor at the ingress (`heavyRateLimit` in the
chart), on top of the cluster-wide public limits (cluster-config
`docs/public_edge_protection.md`).

Pre-3.0 password accounts are claimed by the first authentik sign-in with the same username
(authentik's `preferred_username`, lowercased). Rename one first if the names differ:

```
kubectl -n dxf-converter exec deploy/dxf-converter -- python3 -m app.admin list-users
kubectl -n dxf-converter exec deploy/dxf-converter -- python3 -m app.admin rename-user OLD NEW
kubectl -n dxf-converter exec deploy/dxf-converter -- python3 -m app.admin check
```

Argo polls every few minutes; to roll out now:
`kubectl -n argocd annotate app dxf-converter argocd.argoproj.io/refresh=hard --overwrite`.
Check what's running with `curl https://dxf-converter.danwils.com/api/version`.

## Status

3.6.0: automatic colours, busy backdrops and glare in photo mode; 3.4.0: signs in colour (coloured 3MF); 3.3.1: stencil offset 0 for tracing; 3.3.0: faded breaks mended; quilt stencils (3MF); PDF input; public, with authentik sign-in and per-visitor limits; saved scans with versions and
compare, admin panel; scan and photo modes; 232 tests passing (plus one opt-in test against the real bucket).
Where it's heading (signs, a guided flow): [`docs/plans/2026-12-12-print-workflow.md`](docs/plans/2026-12-12-print-workflow.md).

Nothing persists across a restart — uploads live in a temp directory (an `emptyDir` in the
cluster) keyed by id. That pins the deployment to one replica; a restart just means re-uploading
the scan.
