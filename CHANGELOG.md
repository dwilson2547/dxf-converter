# Changelog

Each release is a git tag `vX.Y.Z` and a Docker image `dwilson2547/dxf-converter:X.Y.Z`
(`:latest` points at the newest release). The cluster runs the version pinned in
`helm/dxf-converter/values.yaml` — bump `image.tag` there to roll out a release.

Why detection changed, with measurements and what was tried and dropped:
[`docs/detection-log.md`](docs/detection-log.md).

## 3.6.0 — 2026-12-22

Photo detection, tuned on two Texaco signs whose results needed redrawing by hand: one photographed
on a striped cloth against wood, one glossy with a reflection across the lettering.

### Added
- **Colours: Auto**, the new default (`--colors 0`). The number of colours comes from the object
  instead of a fixed 4, which lumped green in with black. Setting a number works as before.
- **Busy backdrops.** The object is separated from its background first (GrabCut), so wood and cloth
  no longer end up in the silhouette or use up colours. A white sign on white paper keeps a smooth edge.
- **Glare recovery.** Black washed out by a reflection is traced as black, not cut off or handed to
  another colour.
- Round shapes seen slightly from the side trace as smooth ellipses.

### Changed
- Black is an ink however much of the object it covers.
- Lettering under about 10 source pixels high is dropped: it only ever traced as blots.
- Picking an ink adds to the automatic colours, with the same cleanup.

### Fixed
- A slightly oval letter (an O) no longer has a crescent cut off its side.

Scans saved before this keep *Colours: 4*; slide it to *Auto* and Re-detect to get the new detection.

## 3.5.2 — 2026-12-18

### Changed
- **2-point scaling: pan and zoom while picking.** A point is placed when the button comes up
  without the pointer having moved; a drag pans, and the wheel zooms, so you can close in on the
  exact spot before clicking. Before, the press itself placed the point.
- **The two scale points can be moved.** They are handles, like a path's points: drag one to
  another spot (it snaps to a nearby point the same way picking does) and the measured distance
  follows, instead of re-picking both. They are drawn hollow, so the spot under them stays visible.
  They show only on **Prepare → 2 Points**, so they never cover a path's points elsewhere;
  **Clear points** or Escape removes them.

## 3.5.1 — 2026-12-17

### Fixed
- **Stencil previews stuck on "Check the offset, thickness and border sizes."** The Quilt tab
  (3.5.0) is short enough that the wheel, with nothing to scroll, moved a focused size box a whole
  inch per notch, past what the server takes. The bad size was remembered in the browser, so every
  later preview failed, on any drawing, reload or not. A remembered size out of range now goes back to its default, only sizes in range
  are remembered, and the message names the box, its value and its range.
- **The wheel no longer changes a number box**, on any tab; it scrolls. Arrow keys step stencil
  sizes by 1/8 in or 0.5 mm.

## 3.5.0 — 2026-12-15

### Changed
- **Task-focused web UI redesign.** Replaced the 9-section sidebar with focused tabs (**Prepare**,
  **CAD**, **Quilt**, **Sign**, and **Versions**), styled with `photo-dump` / `gyopart` dark and
  light theme tokens (dark default, theme toggle in the top bar).
- **Co-located controls.** Added *Select all closed* / *Clear* in **Quilt**, moved **Layers** and
  the ink eyedropper directly into **Sign**, and gave each output tab its own filename field.

### Added
- **Interactive scaling in inches or millimetres.** Added an `in` / `mm` toggle and three scaling
  modes on the **Prepare** tab: **2 Points** (pick two points on the drawing with vertex snapping
  and enter the real distance), **Outer Diameter** (for circles and closed shapes), and
  **Overall Size** (largest dimension). All scaling is undoable (`Ctrl+Z`).

## 3.4.0 — 2026-12-12

### Added
- **Signs in colour.** A *Sign in colour* panel turns the visible paths into a flat multi-colour
  sign: each layer is a colour, filled even-odd, and the rest of the shape is the base colour
  (photo mode now reports the photo's biggest non-ink colour as `palette.substrate`, the default
  base). Flush (inlaid, flat face; no backing gives a flat mosaic) or raised on a backing. Near
  shades merge into one filament (CIE ΔE, default 12), a colour near the base joins it, and the
  smaller colour wins where two overlap. The preview fills the regions on the canvas, gives each
  colour a swatch, counts the colours against the 8 an AMS print can take, and circles specks
  standing apart. `/api/sign/preview` and `/api/sign/export/3mf`.
- **Coloured 3MF.** One object made of parts, each pointing into an `m:colorgroup`, so Bambu Studio
  (read in its 2.08.02 and 2.09.02 source) gives every part its own filament and keeps the parts
  where they are; separate objects would each be dropped onto the bed.

### Fixed
- **An export name outside ASCII broke the stencil 3MF download** (a server error; the header
  can't carry it). The name keeps its ASCII letters and digits.

## 3.3.1 — 2026-12-12

### Changed
- **Quilt stencils take a needle offset of 0.** Both stencils are then the shape itself (a solid,
  or a window that size), along the middle of the drawn line, for tracing it onto the fabric and
  sewing by hand where the foot strays too far from the line. The preview says so instead of
  "sews true". Negative offsets are still refused.

## 3.3.0 — 2026-12-12

### Fixed
- **A faded spot in a printed line lost the shape's inside and outside edges.** The ink of the
  tree outline on a real template faded at one point, breaking its line, so outline mode traced
  one thin loop round the line and the stencil step had no shape to use. *Close gaps* joined it,
  but only if you knew to set it, and it also bridges every other near miss on the page.

### Added
- **Mend breaks** (on by default, 1 mm, at most 3; `--mend-breaks-mm`, under Advanced in the
  editor). Joins a break in a line only where the join starts straight ahead of a line's tip (to
  another end, through a faded corner, or on to the line it points at) and closes a loop round at
  least 20 mm² of paper, with at most three joins per loop. Specks of ink left in the faded spot count toward the gap.
  Dashes, lettering, shapes that nearly touch and narrow necks are left as they are. The editor
  and the CLI preview circle each join in amber, and the editor counts them in the stats.
- The API refuses out-of-range Flatten (0–10 mm), Close gaps (0–2 mm) and Mend breaks (0–3 mm)
  with a 422.

## 3.2.0 — 2026-12-12

### Added
- **Quilt stencils** (editor panel, `/api/stencil/preview` and `/api/stencil/export/{3mf,dxf}`).
  From the selected shapes and a needle offset (1/4 in default, inches or mm): an outside
  stencil (shape shrunk by the offset) and/or an inside one (window grown by it, in a plate). The
  preview draws the line the machine will sew, says how far it strays from the shape, and picks
  the closer stencil per shape. The two edges of a printed line count as one shape, along its
  middle.
- **3MF export**: one named, closed solid per stencil (manifold3d), laid out in rows so none
  overlap; reads clean in lib3mf's strict mode. Needs `manifold3d`.
- `/api/stencil/` shares the per-visitor rate limit with upload and convert.

## 3.1.0 — 2026-12-12

### Added
- **PDF input**, in the web UI and the CLI. The first page is rendered at upload, at the embedded
  scan's own resolution, to a PNG that records its DPI, so it converts at the same size as the
  image inside it. Everything past the upload, saved scans included, sees only that PNG. A
  multi-page PDF says which page it used. Rendering takes the conversion slot (same wait, same
  503 when busy). Needs `pypdfium2`.

### Fixed
- **A drawing near the page edge was dropped as a scanner edge stripe.** The border rule threw
  out anything reaching within `border_margin_mm` (3 mm) of the edge, so a printed template whose
  biggest shape ran to 1.9 mm from the paper's edge lost that shape. Now a shape in the band is
  dropped only if it comes within 1 mm of the scan's edge, stays within three margins of it, or
  has most of its ink in the band
  ([issue](docs/issues/2026_12_12_template_near_edge_dropped_as_border.md)).

## 3.0.1 — 2026-10-10

### Added
- Per-visitor rate limit on upload and convert (chart `heavyRateLimit`, 12/min, burst 10), on
  top of the cluster-wide public limits in Traefik.
- A rate-limited request says so and how long to wait, instead of "upload failed" or "429".

## 3.0.0 — 2026-10-10

### Breaking
- **Sign-in is authentik (OIDC) only.** Log in, sign up, passwords, change/reset password and
  `ALLOW_SIGNUP` are gone, along with the `init-admin`, `add-user` and `set-password` commands.
  The first sign-in creates the account, or claims a pre-3.0 account with the same username
  once. Sign-in runs in a popup so an open edit survives (falls back to a full-page redirect).
- **Admin is the authentik group `dxf-converter-admins`**, synced at each sign-in; the make/remove
  admin action is gone. Sessions last 7 days (was 30) so a group change takes effect within a week.
- Needs `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` and `PUBLIC_URL`; without them the
  app runs anonymous-only.

### Added
- Public at https://dxf-converter.danwils.com (was LAN-only `dxf-converter.local`).
- **Sign out everywhere** (Account) and **Sign out** a user (Admin, and `app.admin sign-out`).
- `app.admin rename-user` and an "unclaimed" marker on pre-3.0 accounts.

### Changed
- Anonymous load is bounded: a conversion waits at most `CONVERT_WAIT_S` (60 s) for the one
  running before a 503, and uploads idle longer than `UPLOAD_TTL_S` (6 h) are removed, oldest
  first, to keep the work dir under `WORKDIR_BUDGET_MB` (1536).
- Deleting your account asks you to type your username instead of your password.

## 2.0.1 — 2026-10-02

### Fixed
- **Deleted artifacts came back on save.** A detection still running (e.g. after picking an ink)
  replaced the paths when it finished — including after edits made meanwhile, or while the Save
  dialog was open, so the save stored the fresh detection. Editing is now paused while a
  detection or version load runs (canvas, path list, Delete, Undo/Redo, Save, Pick, Re-detect),
  and a superseded detection's result is ignored.
- **"Detecting…" seemed stuck after picking a large-area colour.** Picking a colour that covers
  a big region (a metal rim) made hole-filling re-measure the whole region for each of its
  hundreds of holes: 87 s on the cluster for the Seeburg badge. It now measures each shape once:
  1.4 s locally, identical output.
- The status bar kept the last detection's counts after edits, and stayed on "Click an ink
  colour…" after a pick that asked to confirm.

## 2.0.0 — 2026-10-02

### Added
- **Accounts.** Log in / sign up from the top bar (sign-up switchable with `ALLOW_SIGNUP`);
  bearer-token auth in the `Authorization` header (no cookies), random tokens stored hashed,
  30-day sliding expiry; argon2id passwords. An expired login mid-edit re-prompts and retries
  without touching the editor. `python3 -m app.admin init-admin [--username NAME]` creates the
  first admin with a generated password; other admin commands for users and checks.
- **Saved scans** in Postgres + S3-compatible storage (AIStor): Save from the editor, a library
  on Home (thumbnails, filter, sort, rename, delete), reopen exactly where you left off.
- **Versions:** numbered, immutable, with labels, notes and lineage; load, relabel, delete.
- **Compare:** overlay another version (dashed, flip with B, opacity) with a live table of
  paths/points/circles/size differences and a warning when scales differ.
- **Account:** change password (signs out other sessions), delete your own account.
- **Admin panel:** users with their saved content; make/remove admin, reset password (shown
  once), delete content, delete user.
- **Ctrl+click** on a line adds a point on that segment (hold to drag it).

### Changed
- Download needs only the geometry in the browser (`POST /api/export`), so a server restart
  can't trap work.
- Re-detect asks before discarding hand edits and is undoable.
- One scale control: *Largest dimension* rescales in place (undoable, edits kept); the export
  "Scale factor" is gone.
- Errors show where they happened; loading overlay; empty states; missing Detection controls
  (Fixed threshold value, photo working resolution) and the single-layer export name.
- Static files are served with `Cache-Control: no-cache`.

### Fixed
- Clicking exactly on a line did nothing (the visible line sat over the click target).

### Deploy
- New secrets `dxf-converter-db` (`DATABASE_URL`) and `dxf-converter-bucket-credentials`;
  chart `accounts.*` values. Without them (`accounts.enabled: false`) it runs anonymously as
  before.

## 1.0.1 — 2026-10-02

### Fixed
- Pod OOM-killed during photo-mode conversions (1 GiB limit). Measured peaks: ~780 MB for a 1 MP
  photo, ~870 MB for a 12 MP one, before the web server's own share and before a second overlapping
  request.
  - Colour clustering now works on a copy at most 1200 px on its long side (it only needs a
    sample), not the full-resolution image.
  - Corner-preserving smoothing finds the nearest corner by sorted search instead of a
    points × corners matrix, which blew up on long, rough silhouettes.
  - Nearest-colour assignment and ring cutting no longer allocate full-size float64/int64
    temporaries.
  - The server runs one conversion at a time, so overlapping requests (eyedropper, Re-detect)
    queue instead of stacking memory.
  - Result: ~470 MB for the 1 MP photo; ~810 MB for 12 MP.

### Changed
- Helm: memory request 256Mi → 512Mi, limit 1Gi → 3Gi.

## 1.0.0 — 2026-10-01

### Added
- **Photo mode** (`--source photo`, auto-suggested in the web UI for colourful uploads): converts a
  colour photo of a printed badge/emblem into a layered DXF, one layer per ink colour plus the
  object's `OUTLINE`.
  - Colour separation by k-means in Lab; background is the colour owning the image border; small
    colours are ink, big areas are substrate.
  - Eyedropper in the UI / `--ink '#rrggbb'` to pick inks; picks add to what auto found.
  - Cleanup of specks, halo slivers along other colours' edges, and low-contrast shading.
  - Shapes are classified before cleanup: circles become true `CIRCLE` entities, rectilinear
    shapes (lettering) can be squared up with `--square`, freeform shapes get corner-preserving
    smoothing. Shapes touching a ring are cut free so the ring still fits as a circle.
- `--fit-mm` / "Largest dimension" in the UI: scale from one real measurement (works in scan mode
  too).
- Web UI: layer panel with visibility (hidden layers are left out of the export), per-layer colours,
  circles kept as `CIRCLE` through export unless a point is edited.
- `GET /api/version`.

### Changed
- DXF output carries layers with their true colours when the conversion produced them.
- Preview PNGs of small images render at 2x so thin detail stays legible.
- Image tags are now versioned; the Helm chart pins a release instead of tracking `:latest`.

## 0.1.0 — 2026-09-25

### Added
- Scanned pen tracing → to-scale DXF: outline and centreline modes, speck and edge-stripe
  rejection, real millimetres from scan DPI.
- Web UI with path editing (select, delete, move/insert points, undo/redo) and DXF export.
- Container image and Helm chart; deployed via ArgoCD at `dxf-converter.local`.
