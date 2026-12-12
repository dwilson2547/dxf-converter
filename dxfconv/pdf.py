"""PDF page -> PNG with its true DPI recorded.

Scanners save to PDF as often as to JPEG, and the page is then one embedded
image. The page is rendered rather than the image pulled out, so any PDF works
(vector drawings, several images, rotated pages), and it is rendered at the
embedded scan's own resolution so its pixels map close to 1:1. The PDF's page
size is the paper size, so the DPI written into the PNG keeps the drawing at
its true scale either way.

Only the first page is used; the caller is told how many there were.
"""

from __future__ import annotations

import io
import threading
from dataclasses import dataclass

DEFAULT_DPI = 300
RENDER_DPIS = (150, 200, 300, 400, 600)
"""Render resolutions. load_gray snaps a DPI within 2 % of a nominal value to
it, so rendering at one exactly keeps the recorded scale honest."""

MAX_PIXELS = 60_000_000
"""Rendered page budget (A2 at 300 DPI is 35 MP). Bigger pages render at a
lower resolution, which still records the true scale."""

SCAN_COVERAGE = 0.5
"""An embedded image this share of the page or more is taken to be the scan."""

# PDFium is not thread-safe; uploads render in a worker thread.
_LOCK = threading.Lock()


class PdfError(ValueError):
    """The PDF can't be turned into an image; the message is for the user."""


@dataclass
class PdfPage:
    png: bytes
    dpi: int
    pages: int
    width_px: int
    height_px: int


def is_pdf(data: bytes) -> bool:
    return b"%PDF-" in data[:1024]


def render_first_page(data: bytes) -> PdfPage:
    import pypdfium2 as pdfium

    with _LOCK:
        try:
            doc = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            raise PdfError("Couldn't read that PDF (damaged or password-protected?)") from e
        try:
            pages = len(doc)
            if pages == 0:
                raise PdfError("That PDF has no pages.")
            page = doc[0]
            w_pt, h_pt = page.get_size()
            dpi = _fit_budget(_scan_dpi(page, w_pt * h_pt), w_pt, h_pt)
            bitmap = page.render(scale=dpi / 72)
            image = bitmap.to_pil().convert("RGB")
        except pdfium.PdfiumError as e:
            raise PdfError("Couldn't render the first page of that PDF.") from e
        finally:
            doc.close()

    buf = io.BytesIO()
    image.save(buf, "PNG", dpi=(dpi, dpi))
    return PdfPage(png=buf.getvalue(), dpi=dpi, pages=pages,
                   width_px=image.width, height_px=image.height)


def _scan_dpi(page, page_area_pt2: float) -> int:
    """The embedded scan's resolution, snapped to a render DPI; else 300."""
    import pypdfium2.raw as pdfium_c

    best_area, best_dpi = 0.0, None
    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=3):
        left, bottom, right, top = obj.get_bounds()
        area = (right - left) * (top - bottom)
        if area > best_area:
            best_area, best_dpi = area, obj.get_metadata().horizontal_dpi
    if not best_dpi or best_area < SCAN_COVERAGE * page_area_pt2:
        return DEFAULT_DPI
    return min(RENDER_DPIS, key=lambda d: abs(d - best_dpi))


def _fit_budget(dpi: int, w_pt: float, h_pt: float) -> int:
    for d in sorted((d for d in RENDER_DPIS if d <= dpi), reverse=True):
        if (w_pt / 72 * d) * (h_pt / 72 * d) <= MAX_PIXELS:
            return d
    # Only a page several metres across gets here; 72 DPI is still to scale.
    if (w_pt / 72 * 72) * (h_pt / 72 * 72) <= MAX_PIXELS:
        return 72
    raise PdfError("That PDF page is too large to convert.")
