# Photo → DXF → finished 3D print

**Date:** 2026-12-12 · **Status:** step 1 shipped in 3.2.0 (mending 3.3.0, offset 0 for tracing 3.3.1); step 2 slice 1 shipped in 3.4.0 (2026-12-12); step 3 not started. **Resume** (paused 2026-12-12, back Tuesday 2026-12-15): *Next* under step 2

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

**Slice 1 (3.4.0, 2026-12-12):** the editor's *Sign in colour* panel. Each layer is a colour
(photo mode's per-ink layers), filled even-odd; the rest of the shape is the base colour, which
starts as the photo's biggest non-ink colour (`palette.substrate`). Near shades merge (CIE ΔE,
12), a colour near the base joins it, the smaller colour wins an overlap, the count is checked
against 8, and specks standing apart are circled. Flush (no backing: a flat mosaic, the way his
October Seeburg print was built), or raised on a backing. The 3MF is one object of parts, each
pointing into an `m:colorgroup`. Test case: his Seeburg emblem photo. He opened the prod-made
Seeburg sign 3MF in his Bambu Studio 2.8.2 and said "that works very well" (2026-12-12). Code:
`dxfconv/sign.py`, `app/sign_api.py`, `app/static/sign.js`, `threemf.write_colored_3mf`.

**Next**, in this order unless he says otherwise:
1. **Groups by selection**: select paths (all the letters) and give them one colour, instead of
   only one colour per layer. Photo mode's ink layers stay the starting groups.
2. **Height per group**: e.g. raised letters on a flush field.
3. **Base size and margin** (see *Scale* below).
4. Check that sharp features survive into the solid (below).

Not checked yet: his parents' newer Bambu Studio importing a sign (read in the 2.09.02 source
only), and a sign with more than 3 colours on a real print.

- **Sharp features**: photo mode's lettering squaring and true circles already exist; check that
  they survive into the solid.
- **Colour groups**: select paths and group them (e.g. all the letters as one "text" group), then
  set the colour and the height above the base for the whole group at once. Photo mode's
  per-ink layers seed the groups.
- **Few, distinct colours**: merge colours within a tolerance, so letters that scan as slightly
  different blacks become one colour, and keep a sign to **8 colours at most** (his dad's limit
  per print). Say so when a photo needs more.
- **3MF for colour**: a base plate plus one part per group, named after its colour, so each part
  can be given its filament in the slicer. Write each group's colour as an `m:colorgroup`
  colour (3MF Materials extension), not Bambu project settings: it is what both versions in use
  read. He runs Bambu Studio 2.8.2; his parents are probably on something newer (his guess).
  From the source (read 2026-12-12):
  - **2.08.02** (tag v02.08.02.61, `bbs_3mf.cpp`, `Plater.cpp`) reads `m:colorgroup` from a 3MF it
    did not write. An object whose `pid`/`pindex` points at a colour gets a filament slot of its
    own per distinct colour, with no dialog. If every triangle carries a colour, it opens the
    colour-to-filament dialog it uses for OBJ files instead. It does not read `basematerials`.
  - **2.09** (v02.09.01.70) also reads `basematerials` `displaycolor` (`MaterialColorResources`,
    `standard_3mf_to_textured_meshes`).
  - **2.04** reads neither.

  Checked on a real import in 2.8.2 (his word, 2026-12-12).
- **The import notice is expected**: Bambu Studio says "The 3mf is not from Bambu Lab, load
  geometry data (and color data) only" for any 3MF whose `Application` metadata does not start
  with `BambuStudio-`. Ours carries only geometry (and later colours), so nothing is lost. Don't
  stamp the file as Bambu Studio's to silence it.
- **Scale**: *Largest dimension* already rescales; the sign needs base size and margin too.

## 3. Guided flow
Upload → "sign" or "quilt stencil" → a few questions → download, built on 1 and 2. Last, once
the pieces are proven by hand.

This is also where the editor gets friendly enough to hand over. Today everything sits in one
sidebar, and he had trouble finding the stencil options in it (2026-12-12). His parents shouldn't
get the tool until that is fixed. He has put it after the stencil and sign work, not dropped it.
