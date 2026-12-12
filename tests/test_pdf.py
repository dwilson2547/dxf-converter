"""PDF input: the first page becomes a PNG whose DPI keeps the true scale.

Scanner PDFs wrap one image; the tests build them with Pillow at a known
resolution and measure the converted geometry against the size it was drawn
at, the same ground truth the image tests use.
"""

import io
import os
import sys

import numpy as np
import cv2
import ezdxf
from ezdxf import bbox
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dxfconv import Config, convert                    # noqa: E402
from dxfconv import cli, pdf                           # noqa: E402


def page_image(dpi, size_mm=(120, 120), draw=None):
    """A white page at `dpi` with a 60 mm circle traced in 0.5 mm pen."""
    def mm(v):
        return int(round(v * dpi / 25.4))

    img = np.full((mm(size_mm[1]), mm(size_mm[0])), 255, np.uint8)
    if draw is None:
        cv2.circle(img, (mm(60), mm(60)), mm(30), 0, mm(0.5))
    else:
        draw(img, mm)
    return Image.fromarray(img)


def scanner_pdf(dpi=300, pages=None):
    """What a scanner saves: each page one image, filling the page."""
    pages = pages or [page_image(dpi)]
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", resolution=dpi, save_all=True, append_images=pages[1:])
    return buf.getvalue()


def vector_pdf(content: bytes, media_box="0 0 612 792") -> bytes:
    """A one-page PDF drawn with path operators, no image in it."""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [" + media_box.encode()
        + b"] /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
              % (len(objs) + 1, xref))
    return out.getvalue()


def write(tmp_path, data, name="page.pdf"):
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def convert_png(tmp_path, png: bytes):
    src = write(tmp_path, png, "page.png")
    return convert(src, str(tmp_path / "out.dxf"), Config(mode="centerline"))


# --- resolution and scale -------------------------------------------------

@pytest.mark.parametrize("dpi", [200, 300, 600])
def test_scanner_pdf_renders_at_the_scan_resolution(dpi):
    page = pdf.render_first_page(scanner_pdf(dpi))

    assert page.dpi == dpi
    assert page.pages == 1
    # 120 mm page at the scan's own resolution: pixels map 1:1.
    assert page.width_px == pytest.approx(120 / 25.4 * dpi, abs=2)
    with Image.open(io.BytesIO(page.png)) as im:
        assert im.format == "PNG"
        assert im.info["dpi"][0] == pytest.approx(dpi, abs=0.01)


def test_scanner_pdf_converts_at_true_size(tmp_path):
    """The 60 mm circle measures 60 mm after the round trip through PDF."""
    r = convert_png(tmp_path, pdf.render_first_page(scanner_pdf(300)).png)

    assert r["dpi_source"] == "image metadata"
    assert r["paths"] == 1
    assert r["extents_mm"]["width_mm"] == pytest.approx(60.0, abs=0.5)


def test_vector_pdf_renders_at_300_and_keeps_scale(tmp_path):
    """No embedded scan: the page size alone sets the scale."""
    # A 2-inch square (144 pt) stroked 1.4 pt wide.
    data = vector_pdf(b"q 1.4 w 100 100 144 144 re S Q")
    page = pdf.render_first_page(data)
    assert page.dpi == pdf.DEFAULT_DPI

    r = convert_png(tmp_path, page.png)
    assert r["paths"] == 1
    assert r["extents_mm"]["width_mm"] == pytest.approx(50.8, abs=0.5)


def test_only_the_first_page_is_used(tmp_path):
    """Page count is reported; page 2 (a 100 mm square) is not traced."""
    def square(img, mm):
        cv2.rectangle(img, (mm(10), mm(10)), (mm(110), mm(110)), 0, mm(0.5))

    data = scanner_pdf(300, [page_image(300), page_image(300, draw=square)])
    page = pdf.render_first_page(data)
    assert page.pages == 2

    r = convert_png(tmp_path, page.png)
    assert r["extents_mm"]["width_mm"] == pytest.approx(60.0, abs=0.5)


def test_large_pages_drop_to_a_resolution_that_fits():
    """A 30-inch page at 600 DPI would be 324 MP; it renders at 200 instead."""
    side = 30 * 72
    assert pdf._fit_budget(600, side, side) == 200
    assert pdf._fit_budget(300, 612, 792) == 300


def test_absurd_page_is_refused():
    with pytest.raises(pdf.PdfError):
        pdf._fit_budget(300, 14400, 14400)           # 200 in square, PDF's max


def test_damaged_pdf_is_a_clean_error():
    with pytest.raises(pdf.PdfError, match="Couldn't read"):
        pdf.render_first_page(b"%PDF-1.4\nthis is not a pdf")


def test_is_pdf():
    assert pdf.is_pdf(scanner_pdf())
    assert not pdf.is_pdf(b"\x89PNG\r\n\x1a\n")


# --- CLI ------------------------------------------------------------------

def test_cli_takes_a_pdf(tmp_path, capsys):
    src = write(tmp_path, scanner_pdf(300))
    out = str(tmp_path / "page.dxf")

    assert cli.main([src, "-o", out, "--mode", "centerline"]) == 0
    assert "page 1 of 1, rendered at 300 DPI" in capsys.readouterr().out
    box = bbox.extents(ezdxf.readfile(out).modelspace())
    assert box.size.x == pytest.approx(60.0, abs=0.5)


def test_cli_reports_an_unreadable_pdf(tmp_path, capsys):
    src = write(tmp_path, b"%PDF-1.4\nbroken")

    assert cli.main([src, "-o", str(tmp_path / "x.dxf")]) == 2
    assert "Couldn't read" in capsys.readouterr().err
