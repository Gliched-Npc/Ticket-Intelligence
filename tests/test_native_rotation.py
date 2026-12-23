"""A page shown sideways (/Rotate) is read as displayed: the same words, lines and
boxes as the same page without rotation. Made-up names and values."""

from __future__ import annotations

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import pytest

import pdfbuild
from ticketgate import adapters as A
from ticketgate import quality_store as QS

W, H = 792, 612                         # the page as displayed
ITEMS = [(72, 520, "Gizmo costs by depot"), (300, 500, "2031"), (420, 500, "2030"),
         (72, 480, "North depot"), (300, 480, "1,200"), (420, 480, "1,150"),
         (72, 460, "South depot"), (300, 460, "300"), (420, 460, "280"),
         (72, 440, "Total depots"), (300, 440, "1,500"), (420, 440, "1,430")]


def _pdf(rot: int) -> bytes:
    """ITEMS at the same place on the displayed page, whatever /Rotate is."""
    # text matrix (a b c d) and origin in the unrotated page, for a display turned clockwise by rot
    place = {0: lambda x, y: (1, 0, 0, 1, x, y), 90: lambda x, y: (0, 1, -1, 0, H - y, x),
             180: lambda x, y: (-1, 0, 0, -1, W - x, H - y), 270: lambda x, y: (0, -1, 1, 0, y, W - x)}[rot]
    ops = b"\n".join(b"BT /F1 10 Tf %g %g %g %g %g %g Tm (%s) Tj ET" % (*place(x, y), t.encode())
                     for x, y, t in ITEMS)
    box = (W, H) if rot in (0, 180) else (H, W)
    return pdfbuild.build_pdf({
        1: pdfbuild.CATALOG,
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Rotate %d /Contents 4 0 R "
           b"/Resources << /Font << /F1 5 0 R >> >> >>" % (*box, rot),
        4: pdfbuild.stream_obj(ops),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    })


def _words(rot: int):
    page = pdfium.PdfDocument(_pdf(rot))[0]
    assert page.get_size() == (W, H)
    return A.NativeTextAdapter()._words(page, page.get_textpage(), pdfium_c)


@pytest.mark.parametrize("rot", [90, 180, 270])
def test_rotated_page_gives_the_same_words(rot):
    got, want = _words(rot), _words(0)
    assert [w.text for w in got] == [w.text for w in want]
    for g, w in zip(got, want):
        assert (g.x0, g.x1, g.top, g.bottom) == pytest.approx((w.x0, w.x1, w.top, w.bottom), abs=0.5)
        assert 0 <= g.x0 < g.x1 <= W and 0 <= g.top < g.bottom <= H


@pytest.mark.parametrize("rot", [90, 180, 270])
def test_rotated_table_is_read(rot):
    def rows(r):
        doc = A.NativeTextAdapter().build(_pdf(r))
        (t,) = [b.table for p in doc.pages for b in p.blocks if b.table is not None]
        return [(row.label, [c.value for c in row.cells]) for row in t.readings["text_layer"].rows]
    assert rows(rot) == rows(0) and ("Total depots", [1500, 1430]) in rows(rot)


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_box_reread_finds_the_same_words(rot):
    pdf = _pdf(rot)
    word = next(w for w in _words(rot) if w.text == "1,430")
    job = {"key": "k", "part_id": "p", "document_id": "d", "page": 1, "bbox": [word.x0, word.top, word.x1, word.bottom]}
    out = QS.text_layer_reader(lambda _: pdf, {"d": 72})([job])
    assert out["k"]["text"].strip() == "1,430"
