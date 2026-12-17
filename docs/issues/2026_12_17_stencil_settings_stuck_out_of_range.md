# Every stencil preview failed with "Check the offset, thickness and border sizes." (3.5.0)

**Date:** 2026-12-17 · **Fixed in:** unreleased (after 3.5.0)

## Symptom
In the Quilt tab, Preview Stencil on a saved scan answered "Check the offset, thickness and border
sizes." with settings the user had not knowingly changed. The production log shows five
`POST /api/stencil/preview` in a row answered 422, with the page reloaded and the scan reopened
between the third and the fourth. Stencils had worked in 3.4.0.

## Cause
Reproduced on 3.5.0 with the same message:
- The size boxes were `step="any"`, so one wheel notch over a focused box, or one arrow key,
  moves it by a whole unit. In inches, two notches take the thickness from 0.25 to 2.25 in
  (57 mm; the server takes at most 50), and three take the border from 1 to 4 in (101.6 mm, at
  most 100).
- The 3.5.0 redesign exposed this. Chromium steps a focused number box only when the wheel has
  nothing to scroll. 3.4.0's one long sidebar scrolled about 2000 px, so the wheel always
  scrolled it. The Quilt tab scrolls 48 px in an 800 px window and not at all in a 1000 px one
  (measured on both versions, same gesture: 3.4.0 kept 0.25, 3.5.0 went to 2.25).
- The browser's own check only looked for values above zero, then wrote the settings to
  localStorage (`dxfconv.stencil`) *before* posting them. A size the server refuses was therefore
  remembered, and failed every later preview, on any drawing, across reloads.
- The message was the same for any request that didn't validate, and named neither the box nor
  the limit.

⚠ unverified: which box was out of range in the user's browser. That the stored settings were at
fault is by elimination: the failing scan had just been reloaded, and a saved version's paths pass
the same `Path` model on the way in as in the stencil request (`tests/test_scans.py` covers it).

The arrow keys, the check and the order of saving were the same in 3.4.0, so a typed or
arrow-stepped size could already get stuck there.

## Fix
- `stencil.js`: `ST_LIMITS` mirrors `StencilRequest` in `app/stencil_api.py`; change both together.
  `stLoad` puts a stored value out of range back at its default, which also clears browsers already
  stuck. Settings are stored only once they are in range. The message names the box, its value and
  its range in the units shown. Arrow keys step 1/8 in or 0.5 mm.
- `ui.js`: the wheel lets go of a focused number box, on every tab.
- A 422 now shows the part of the request the server refused.
