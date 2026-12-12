# Photo → DXF → finished 3D print

**Date:** 2026-12-12 · **Status:** step 1 shipped in 3.2.0; steps 2–3 not started

The goal is a workflow his parents can run on their own: upload a photo or scan, convert it,
turn it into a 3D-printable part, set colours and size, and download a finished file. There are
two uses. His dad makes **signs** (multi-colour prints); his mom makes **quilting stencils**.
Everyone slices in Bambu Studio (P1S), and his parents already set colours and supports there
themselves, so the output is a 3MF they finish in the slicer, not G-code.

## 1. Quilt stencils (3.2.0)
Needle offset (needle to edge of foot, 1/4 in default), outside and/or inside stencil per shape,
preview of the line the machine will sew, 3MF of the stencils. See the README's *Quilt
stencils* section and `dxfconv/stencil.py`.

Possible next steps, once she has used it: a sewn-line DXF layer for reference, a handle or label
embossed on the plate, per-shape thickness.

## 2. Signs
- **Sharp features**: photo mode's lettering squaring and true circles already exist; check that
  they survive into the solid.
- **Colour groups**: select paths and group them (e.g. all the letters as one "text" group), then
  set the colour and the height above the base for the whole group at once. Photo mode's
  per-ink layers seed the groups.
- **Few, distinct colours**: merge colours within a tolerance, so letters that scan as slightly
  different blacks become one colour, and keep a sign to **8 colours at most** (his dad's limit
  per print). Say so when a photo needs more.
- **3MF for colour**: a base plate plus one part per group, named after its colour, so each part
  can be given its filament in the slicer. Bambu Studio 2.09 reads standard 3MF colours
  (`basematerials` `displaycolor`, `m:colorgroup`) from a 3MF it did not write and maps them to
  filaments on import (source read 2026-12-12: `Plater.cpp` `standard_3mf_to_textured_meshes`,
  `bbs_3mf.cpp` `MaterialColorResources`; 2.04 does not). So write each group's colour as a
  standard 3MF colour rather than Bambu project settings, and check it on a real import.
- **The import notice is expected**: Bambu Studio says "The 3mf is not from Bambu Lab, load
  geometry data (and color data) only" for any 3MF whose `Application` metadata does not start
  with `BambuStudio-`. Ours carries only geometry (and later colours), so nothing is lost. Don't
  stamp the file as Bambu Studio's to silence it.
- **Scale**: *Largest dimension* already rescales; the sign needs base size and margin too.

## 3. Guided flow
Upload → "sign" or "quilt stencil" → a few questions → download, built on 1 and 2. Last, once
the pieces are proven by hand.
