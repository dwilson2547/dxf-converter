# Workflow Analysis — dxf-converter (v3.4.0)
**Date:** 2026-12-14
**Verdict:** FAILS BASELINE

## Summary

The tool's backend is rich and well-engineered (pen-scan & photo-mode detection, PDF rendering,
break mending, quilt stencil generation with 3MF/DXF export, multi-colour sign generation with
Bambu Studio coloured 3MF, and OIDC-backed saved scans/versions), but the web UI (`app/static/`)
has outgrown its original single-purpose CAD layout. Every feature added since v1 — saved
versions, layer toggles, path cleanup, detection tuning, quilt stencils, colour signs, and DXF
export — is stacked into one 330px-wide scrolling sidebar of 9 sections with CAD-centric
jargon (`lwpolyline`, `otsu`, `flatten_mm`, `prune_spur_mm`, `border_margin_mm`). For a
non-CAD user (such as a parent making a quilt stencil or colour sign, or scaling a part to
size), there is no goal-oriented entry point, no unit toggle outside the stencil panel, and no
way to scale a circular shape by outer diameter or an arbitrary shape by picking two points and
entering the distance between them.

## Baseline Checklist Results

| Item | Result | Note |
|---|---|---|
| Searchable dropdowns for every foreign-key field | **Pass** | Version compare picker and library search/sort are labelled lists; inks use image eyedropper. |
| Inline validation errors | **Pass** | Errors render inline in `dropErr`, `detectErr`, `stencilErr`, `signErr`, `exportErr`, `versionsErr`, `libraryErr`. |
| Immediate list refresh after mutation | **Pass** | Path list, layer counts, stats, and library refresh immediately on edit/undo/save/delete. |
| Confirmation before destructive actions | **Pass** | Re-detect with hand edits, scan delete, version delete, and account delete all confirm first. |
| Empty states | **Pass** | Path list, hidden-layers state, library, and versions have explicit empty-state messages. |
| Loading states | **Pass** | `#busy` overlay pauses editing during detection and scan loading. |
| All backend fields exposed | **Fail** | Scaling only exposes `fit_mm` (largest bounding-box dimension in mm); no UI for scaling by circle outer diameter or two-point measured distance, and no unit choice (in/mm) for scaling or results. |
| Dark mode by default | **Pass** | Dark theme by default. |

## Entity + Relationship Coverage

| Entity | Fields | In UI today | Missing from UI |
|---|---|---|---|
| Upload (anonymous) | `id`, `file`, `suggested_source`, `pdf_pages` | create (drop/choose), discard | — |
| Path | `points`, `closed`, `layer`, `color`, `kind` | read, select, box-select, delete, move/insert/delete point | — |
| Scale / Dimensions | `fit_mm`, `scale`, `page` (`width_mm`, `height_mm`) | `fit_mm` ("Largest dimension (mm)") | Outer-diameter scaling for circular shapes; two-point distance scaling for arbitrary shapes; inch/mm display & input toggle |
| Detection `Settings` | 20 fields (`source`, `mode`, `threshold`, `mend_breaks_mm`, `inks`, etc.) | All 20 exposed | Always visible even when user just wants to make a stencil or sign; no simplified preset/progressive disclosure for non-CAD users |
| Quilt Stencil (`StencilRequest`) | `paths`, `offset_mm`, `kind`, `border_mm`, `thickness_mm`, `filename`, `choices` | Exposed in `#stencilPanel` | Selection workflow requires knowing `Shift+drag` and scrolling past 5 other sections; no auto-select/click-to-pick-shape guide |
| Colour Sign (`SignRequest`) | `paths`, `base_color`, `colors`, `merge_de`, `backing_mm`, `layer_mm`, `style`, `filename` | Exposed in `#signPanel` | Layer visibility is in a separate `#layersSection` far above `#signPanel`; no integrated colour/layer workflow |
| Export (`ExportRequest`) | `paths`, `origin`, `entity`, `layer`, `scale`, `filename` | Exposed in Export section | `scale` is implicit; CAD jargon (`lwpolyline`, `spline`, `bbox`) is front-and-center for non-CAD users |
| Scan & Version | `name`, `image`, `thumb`, `versions`, `label`, `note`, `parent_number` | Home library, Versions panel, Compare | — |
| User & Admin | OIDC user, `is_admin`, scan/version counts | Top-bar menu, Account dialog, Admin view | — |

| Relationship | Established | Browsable | Removable | Needs raw ID? |
|---|---|---|---|---|
| User → Scans | Save from editor | Home library grid | Delete scan | No |
| Scan → Versions | Save version | Versions list | Delete version (not last) | No |
| Version ↔ Version (compare) | Compare button | Overlay + delta table | Stop button | No |
| Selected Paths → Quilt Stencil | Select on canvas / list | Stencil preview list | Deselect / clear | No |
| Visible Layers → Colour Sign | Layer checkboxes | Sign preview swatches | Hide layer | No |

## Navigation Inventory

- Top bar: Brand (`#brand` → Home), Account menu (`Sign in` / user menu → `Account`, `Admin`, `Sign out`).
- Home view: Drop zone (upload) + Library grid (when signed in).
- Editor view: Stage (toolbar + SVG canvas + status bar) + single 330px right sidebar containing 9 stacked sections (`Result`, `Versions`, `Layers`, `Paths`, `Detection`, `Quilt stencil`, `Sign in colour`, `Export`, `Keys`).
- **Gap:** In the Editor view, there is no mode/goal switcher. All three workflows (CAD DXF, Quilt Stencil, Colour Sign) compete for space in one long scrolling column.

## Workflow Coverage by Persona

### Maker / Parent (Quilt stencils, colour signs, simple scaling to CAD)

| Workflow | Status | Notes |
|---|---|---|
| Upload a scan, PDF, or photo | ✅ | Drag-drop or file picker works; auto-detects scan vs photo. |
| Choose what I'm making (CAD part / Quilt stencil / Colour sign) | ❌ | No goal selector; user lands in a 9-section CAD sidebar and must scroll past `Paths`, `Detection`, `Advanced` sliders to find `Quilt stencil` or `Sign in colour`. |
| Scale a circular object by its outer diameter (in inches or mm) | ❌ | Only `Largest dimension (mm)` exists; no outer-diameter mode, no inch input, and non-circular bounding boxes/noise skew `maxExtent()`. |
| Scale any shape by picking two points and entering the real distance | ❌ | Not implemented. User must manually calculate `fit_mm = current_largest * (real_dist / measured_dist)`. |
| Clean up obvious dust/specks without CAD jargon | ⚠️ | Works via click + `Del`, but `Paths` list and `Shift+drag` instructions are buried among technical controls. |
| Make a quilt stencil (preview + download 3MF/DXF) | ⚠️ | Backend works well, but `#stencilPanel` is section 6 of 9 in the sidebar; user must know to select shapes first, and `Export` filename is in section 8. |
| Make a colour sign (preview + adjust colours + download 3MF) | ⚠️ | Backend works well, but `#signPanel` is section 7 of 9, while hiding layers is in section 3 (`#layersSection`) and picking inks is in section 5 (`#photoOpts`). |
| Export scaled result to CAD (DXF) | ⚠️ | Works, but `Origin`, `Entity` (`lwpolyline`/`spline`), and `Layer name` are exposed without plain-language defaults. |

### CAD Designer (Daniel — precision tracings & badge photos)

| Workflow | Status | Notes |
|---|---|---|
| Convert pen tracing to to-scale DXF | ✅ | Works end-to-end with `outline`/`centerline`, `mend_breaks_mm`, `Removed` overlay. |
| Convert badge photo with ink eyedropper & square lettering | ✅ | Works end-to-end. |
| Edit vertices (move, Ctrl+click add, Del delete, undo/redo) | ✅ | Works end-to-end. |
| Adjust detection parameters & Re-detect safely | ✅ | Confirms before discarding hand edits; undoable. |
| Scale by exact largest dimension, diameter, or two-point calibration | ⚠️ | Largest dimension works; diameter and two-point calibration missing. |

### Account Holder & Admin

| Workflow | Status | Notes |
|---|---|---|
| Sign in via OIDC popup without losing unsaved edits | ✅ | Works. |
| Save scan, save version, compare versions, library search/sort | ✅ | Works. |
| Admin user/content management | ✅ | Works. |

## Anti-Pattern Audit Results

| Anti-pattern | Where | Severity |
|---|---|---|
| Form dump / un-scoped sidebar | Editor right panel: 9 sections (Result, Versions, Layers, Paths, Detection, Quilt stencil, Sign in colour, Export, Keys) stacked in one 330px scroll column | **P0** |
| Missing scaling workflows | No outer-diameter scaling for circles and no two-point distance calibration tool; mm-only scaling input | **P0** |
| Cross-section dependency | Sign in colour (`#signPanel`) depends on `#layersSection` (section 3) and `#photoOpts` ink picker (section 5), separated by hundreds of pixels of scrolling | **P1** |
| Jargon before intent | Non-CAD users see `lwpolyline`, `otsu`, `flatten_mm`, `prune_spur_mm`, `simplify_mm` before seeing simple output choices | **P1** |
| Filename coupling | Stencil and Sign downloads pull their filename from `#expName` inside the `Export` section (section 8) | **P2** |

## Prioritized Gap List

### P0 — Workflow Blockers
1. **Goal-oriented workspace (CAD / Quilt Stencil / Colour Sign):** Replace the 9-section sidebar dump with a focused workspace mode selector (tabs/segmented control in the panel header): **Clean & Scale** (always available or step 1), plus output tabs for **CAD (DXF)**, **Quilt Stencil**, and **Colour Sign**, with **Advanced Detection** and **Versions** tucked cleanly into collapsible/dedicated drawers or tabs so parents only see what they need.
2. **Intuitive Scaling Tool (Diameter + Two-Point + Bounding Box, in `in` or `mm`):** Add a dedicated interactive **Scale** tool:
   - **By 2 points:** Click two points on the canvas (snapping to vertices or anywhere on the canvas), see the current measured distance, type the real-world distance (in `in` or `mm`), and click Apply to rescale the geometry in place (undoable, keeps edits, updates `fit_mm` for future re-detects).
   - **By outer diameter:** Select a circular path (or auto-detect the largest/selected circle, or use the outer bounding circle/extent) and enter the real-world **Outer diameter** (in `in` or `mm`) to rescale in place.
   - **By overall size:** Keep Largest dimension (in `in` or `mm`) as the quick fallback.

### P1 — High Friction
3. **Co-located Sign & Stencil controls:** When in **Colour Sign** mode, show the layer visibility/ink controls right next to the sign preview and colour swatches. When in **Quilt Stencil** mode, guide the user clearly ("Click shapes on the canvas to include them" + "Select all closed shapes" quick button) and keep the filename right above Download.
4. **Plain-language defaults & progressive disclosure:** Hide CAD-specific detection sliders (`Flatten`, `Prune spurs`, `Simplify`, `Threshold`, `Entity: lwpolyline/spline`) behind an **Advanced** toggle or **CAD** mode so parents see clear, friendly controls.
5. **Visual alignment with `photo-dump` and `gyopart`:** Adopt the exact token palette (`--bg: #121316`, `--surface: #1b1d21`, `--text: #e6e7ea`, `--muted: #9aa0a8`, `--line: #30343a`, `--accent: #5b9bff`, `--brand: #9db0cd`, `--ok: #4cc38a`, `--danger: #ff6b78`), clean top appbar (`h-13`, light/dark theme toggle), rounded-xl surface cards, crisp uppercase `.section-label` headers, and generous breathing room.

### P2 — Polish
6. **Output filename per workflow:** Each output tab (CAD DXF, Quilt Stencil, Colour Sign) should show its own editable filename right above its primary Download button, pre-filled from the uploaded file stem.
7. **Quick "Select all shapes" / "Clear selection" in Stencil mode:** Saves parents from having to learn `Shift+drag` just to stencil a whole template.

## Recommendations

1. **Rewrite `app/static/` (`index.html`, `style.css`, and modular JS)** from scratch while keeping 100% compatibility with all existing FastAPI endpoints (`/api/upload`, `/api/convert/{id}`, `/api/export`, `/api/stencil/*`, `/api/sign/*`, `/api/scans/*`, `/api/auth/*`, `/api/oidc/*`, `/api/admin/*`).
2. **Use `photo-dump` / `gyopart` design tokens and shell:** Dark mode default (`data-theme="dark"`) with a Sun/Moon theme toggle in the top appbar, clean surface cards (`border: 1px solid var(--line); background: var(--surface); border-radius: 12px`), and an uncluttered canvas-first editor.
3. **Implement the 3-mode Scaling tool in `app.js` (or `scale.js`):**
   - `scaleByFactor(k, label)` (already exists in `applyFit()`, generalize it so all 3 scaling modes use the same undoable `snapshot()` + rescale + `zoomFit()` + `fit_mm` sync).
   - **Two-point mode:** Interactive canvas tool (`S.scalingTool = '2pt'`) where two clicks place points `A` and `B` with a live dimension line and distance readout; user enters target distance + unit (`in` / `mm`) → `k = target_mm / dist(A, B)`.
   - **Outer diameter mode:** If a circle path (`kind === 'circle'`) or closed path is selected (or largest closed path), compute its outer diameter (`max(width, height)` of its bounds or circle diameter `2 * r`), show current diameter, and let user enter target outer diameter (`in` / `mm`) → `k = target_mm / current_diam_mm`.
   - **Overall size mode:** Largest dimension in `in` or `mm`.
4. **Organize the Editor right panel into clean, task-focused tabs:**
   - **Prepare** (Clean up & Scale: unit toggle `in`/`mm`, current size readout, Scale tool [2-Point / Outer Diameter / Overall Size], simple Cleanup [click/box-select + Delete, Undo/Redo, "Advanced detection" collapsible]).
   - **CAD (DXF)** (DXF export with plain-language defaults + collapsible CAD options: Origin, Entity, Layer name, Filename, Download DXF).
   - **Quilt Stencil** (Quick "Select all" / click-to-toggle shapes, Units `in`/`mm`, Needle offset, Stencil type, Thickness/Border, Preview, per-shape results, Filename, Download 3MF / DXF).
   - **Colour Sign** (Ink/Layer visibility & eyedropper right here, Style Flush/Raised, Backing & Colour layer thickness, Merge similar colours, Preview with colour swatches & 8-colour AMS counter, Filename, Download 3MF).
   - **Versions** (only shown when signed in or saved, cleanly accessible without crowding Prepare/Stencil/Sign).
