"""page_text.py: what counts as text on a PDF page, and which pages may hold a drawn chart."""
import os

import pytest

import pdfbuild
from ticketgate import page_text as P
from ticketgate.pdf_screen import page_routes

pytest.importorskip("pypdfium2")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
IMAGE = pdfbuild.stream_obj(b"\x00\xff\xff\x00", b"/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray /BitsPerComponent 8 ")
SAYS = b"The harbour board met nine times and agreed the budget for the coming year with all members present "


def text(words=SAYS, mode=0):
    return b"BT %d Tr /F1 9 Tf 10 180 Td (" % mode + words + b") Tj 0 -12 Td (" + words + b") Tj ET\n"


def pdf(*contents):
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 3: FONT, 4: IMAGE,
            2: b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % (10 + i) for i in range(len(contents))) + b"] /Count %d >>" % len(contents)}
    for i, c in enumerate(contents):
        objs[10 + i] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 200] /Contents %d 0 R /Resources << /Font << /F1 3 0 R >> "
                        b"/XObject << /Im1 4 0 R >> >> >>" % (50 + i))
        objs[50 + i] = pdfbuild.stream_obj(c)
    return pdfbuild.build_pdf(objs)


def routes(*contents):
    return [p["route"] for p in page_routes(pdf(*contents))["pages"]]


SCAN = b"q 600 0 0 200 0 0 cm /Im1 Do Q\n"


def test_text_hidden_under_a_scan_or_in_a_font_without_its_code_table_is_no_text():
    garbled = SAYS.translate(bytes.maketrans(b"abcdefghijklmnopqrstuvwxyz", b"bcdfghjklmnpqrstvwxzbcdfgh"))
    assert routes(SCAN + text(mode=3), SCAN + text(), SCAN + text(garbled), text()) == ["SCANNED", "MIXED", "SCANNED", "TEXT"]


def bars(heights, wide=20, rgb=b"0.1 0.4 0.8"):
    return b"".join(rgb + b" rg %d 20 %d %d re f\n" % (40 + 40 * i, wide, h) for i, h in enumerate(heights))


def test_a_page_with_a_drawn_chart_is_looked_at_and_a_shaded_table_is_not():
    pie = b"0.8 0.2 0.1 rg 300 80 m 300 120 l 322 120 340 102 340 80 c h f\n"
    rows = b"".join(b"0.9 0.95 1 rg 20 %d 400 12 re f\n" % (20 + 24 * i) for i in range(6))
    rules = b"".join(b"20 %d m 500 %d l S\n" % (20 + 15 * i, 20 + 15 * i) for i in range(8))
    assert routes(text() + bars([30, 60, 90, 45]), text() + pie, text() + rows + rules) == ["MIXED", "MIXED", "TEXT"]


def test_a_page_with_joined_boxes_is_looked_at_and_a_ruled_table_is_not():
    def box(x, y):
        return b"%d %d 90 24 re S\n" % (x, y)
    def line(*p):
        return b"%d %d m %d %d l S\n" % p
    diagram = box(200, 120) + box(100, 40) + box(300, 40) + line(245, 120, 245, 90) + line(145, 90, 345, 90) + line(145, 90, 145, 64) + line(345, 90, 345, 64)
    table = b"".join(box(100 + 90 * i, 40 + 24 * j) for i in range(3) for j in range(3))
    tiles = box(100, 40) + box(210, 40) + box(320, 40) + line(100, 20, 410, 20)
    assert routes(text() + diagram, text() + table, text() + tiles) == ["MIXED", "TEXT", "TEXT"]


def test_letters_printed_as_shapes_are_read_as_a_picture():
    letter = b"".join(b"%d 100 m %d 104 %d 108 %d 108 c h f\n" % (x, x, x + 2, x + 4) for x in range(20, 420, 5))
    assert routes(letter, b"") == ["SCANNED", "BLANK"]


def test_both_programs_have_the_same_rules():
    with open(os.path.join(ROOT, "extraction", "page_text.py"), "rb") as a, open(P.__file__, "rb") as b:
        assert a.read() == b.read()
    from ticketgate.pdf_screen import ROUTE_DRAWN_LETTERS
    assert P.ENOUGH == ROUTE_DRAWN_LETTERS
