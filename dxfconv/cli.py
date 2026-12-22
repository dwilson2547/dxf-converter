"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

from .config import Config
from .pdf import PdfError, render_first_page
from .pipeline import convert


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dxfconv",
        description="Convert a scanned pen tracing, or a photo of a printed "
                    "emblem, into a clean, to-scale DXF.")
    p.add_argument("image", help="scan or photo: PNG, JPEG, TIFF, BMP, WebP, or PDF (first page)")
    p.add_argument("-o", "--out", help="output .dxf (default: alongside input)")
    p.add_argument("-p", "--preview", nargs="?", const="auto",
                   help="write an overlay PNG for eyeballing the trace")
    p.add_argument("--json", action="store_true", help="print the report as JSON")

    d = Config()
    p.add_argument("--source", choices=["scan", "photo"], default=d.source,
                   help="scan: pen lines on paper; photo: colour photo, a layer per ink")

    g = p.add_argument_group("scale")
    g.add_argument("--dpi", type=float, help="override scan DPI")
    g.add_argument("--fit-mm", type=float,
                   help="scale so the largest dimension is this many mm")
    g.add_argument("--scale", type=float, default=d.scale,
                   help="correction factor for the finished geometry")

    g = p.add_argument_group("photo mode")
    g.add_argument("--colors", type=int, default=d.colors,
                   help="colours to separate into, background included; "
                        "0 (default) finds the object and its colours by itself")
    g.add_argument("--ink", action="append", default=[], metavar="#RRGGBB",
                   help="trace this colour (repeatable); default picks automatically")
    g.add_argument("--no-circles", dest="circles", action="store_false",
                   help="don't turn circular contours into CIRCLE entities")
    g.add_argument("--square", action="store_true",
                   help="square up lettering: straight edges, square corners")
    g.add_argument("--upsample", type=int, default=d.upsample,
                   help="working resolution multiplier (0 = auto)")

    g = p.add_argument_group("ink detection")
    g.add_argument("--flatten-mm", type=float, default=d.flatten_mm)
    g.add_argument("--threshold", choices=["otsu", "adaptive", "fixed"],
                   default=d.threshold)
    g.add_argument("--threshold-value", type=int, default=d.threshold_value)
    g.add_argument("--close-gaps-mm", type=float, default=d.close_gaps_mm)
    g.add_argument("--mend-breaks-mm", type=float, default=d.mend_breaks_mm,
                   help="join a break up to this wide where it closes a loop "
                        "round a shape (0 disables)")

    g = p.add_argument_group("artifact rejection")
    g.add_argument("--border-margin-mm", type=float, default=d.border_margin_mm)
    g.add_argument("--min-area-mm2", type=float, default=d.min_area_mm2)
    g.add_argument("--min-length-mm", type=float, default=d.min_length_mm)

    g = p.add_argument_group("vectorising")
    g.add_argument("--mode", choices=["centerline", "outline"], default=d.mode)
    g.add_argument("--prune-spur-mm", type=float, default=d.prune_spur_mm)
    g.add_argument("--smooth-mm", type=float, default=d.smooth_mm)
    g.add_argument("--simplify-mm", type=float, default=d.simplify_mm)

    g = p.add_argument_group("output")
    g.add_argument("--entity", choices=["lwpolyline", "spline"], default=d.entity)
    g.add_argument("--layer", default=d.layer)
    g.add_argument("--origin", choices=["bbox", "page"], default=d.origin)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    cfg = Config(
        source=args.source,
        fit_mm=args.fit_mm,
        colors=args.colors,
        inks=args.ink,
        circles=args.circles,
        square=args.square,
        upsample=args.upsample,
        dpi=args.dpi,
        scale=args.scale,
        flatten_mm=args.flatten_mm,
        threshold=args.threshold,
        threshold_value=args.threshold_value,
        close_gaps_mm=args.close_gaps_mm,
        mend_breaks_mm=args.mend_breaks_mm,
        border_margin_mm=args.border_margin_mm,
        min_area_mm2=args.min_area_mm2,
        min_length_mm=args.min_length_mm,
        mode=args.mode,
        prune_spur_mm=args.prune_spur_mm,
        smooth_mm=args.smooth_mm,
        simplify_mm=args.simplify_mm,
        entity=args.entity,
        layer=args.layer,
        origin=args.origin,
    )

    out = args.out or os.path.splitext(args.image)[0] + ".dxf"
    prev = None
    if args.preview:
        # Sit the preview next to the DXF, not next to the input.
        prev = (os.path.splitext(out)[0] + "_preview.png"
                if args.preview == "auto" else args.preview)

    with tempfile.TemporaryDirectory() as tmp:
        image = args.image
        if args.image.lower().endswith(".pdf"):
            try:
                with open(args.image, "rb") as fh:
                    page = render_first_page(fh.read())
            except PdfError as e:
                print(f"dxfconv: {e}", file=sys.stderr)
                return 2
            image = os.path.join(tmp, "page1.png")
            with open(image, "wb") as fh:
                fh.write(page.png)
            if not args.json:
                print(f"  pdf       page 1 of {page.pages}, rendered at {page.dpi} DPI")
        report = convert(image, out, cfg, prev)

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    pre, vec, ext = report["preprocess"], report["vectorize"], report["extents_mm"]
    if report["source"] == "photo":
        pal = pre["palette"]
        print(f"  photo     {pre['upsample']}x working resolution, "
              f"scale {pre['px_per_mm']:.2f} px/mm ({report['dpi_source']})")
        print(f"  colours   background {pal['background']}, "
              f"inks {' '.join(pal['inks'])} ({'auto' if pal['auto'] else 'picked'})")
        print(f"  cleaned   {pre['dropped_small']} specks, "
              f"{pre['dropped_halo']} halo slivers, "
              f"{pre['dropped_contrast']} low-contrast blobs dropped")
        for layer in pre["layers"]:
            print(f"  layer     {layer['name']:<8} {layer['color']}  {layer['paths']} paths")
        print(f"  shapes    {vec['circles']} circles, "
              f"{vec['kept'] - vec['circles']} outlines, {report['vertices']} vertices")
        if ext:
            print(f"  size      {ext['width_mm']:.2f} x {ext['height_mm']:.2f} mm")
        print(f"  wrote     {report['dxf']}")
        if prev:
            print(f"            {prev}")
        return 0

    print(f"  scan      {report['dpi']:g} DPI  ({report['dpi_source']})")
    print(f"  ink       {pre['kept']} regions kept, "
          f"{pre['dropped_border']} border artifacts, "
          f"{pre['dropped_small']} specks dropped, "
          f"{pre['mended']} breaks mended")
    print(f"  traced    {vec['segments']} segments -> {vec['kept']} paths "
          f"({vec['closed']} closed)")
    print(f"            {vec['dropped_spur']} spurs pruned, "
          f"{vec['dropped_short']} below min length")
    print(f"  vertices  {report['vertices']}")
    if ext:
        print(f"  size      {ext['width_mm']:.2f} x {ext['height_mm']:.2f} mm")
    print(f"  wrote     {report['dxf']}")
    if prev:
        print(f"            {prev}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
