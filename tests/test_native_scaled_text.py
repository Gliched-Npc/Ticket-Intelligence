"""Text-layer tables in PDFs that draw text at font size 1 and scale the text
matrix (common in typeset annual reports): the reader must use the size as
drawn, or every word space looks like a column gap and the cells shift.
Also: a space as the thousands separator ("135 373") is one number.
"""

from __future__ import annotations

import pytest

import pdfbuild
from ticketgate import adapters as A
from ticketgate import docmodel as D


def _scaled_pdf(lines: list[tuple[float, float, str]]) -> bytes:
    """One page; each (x, y, text) drawn with '1 Tf' and a 10x text matrix."""
    ops = b"\n".join(b"BT /F1 1 Tf 10 0 0 10 %g %g Tm (%s) Tj ET" % (x, y, t.encode("cp1252"))
                     for x, y, t in lines)
    return pdfbuild.build_pdf({
        1: pdfbuild.CATALOG,
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
           b"/Resources << /Font << /F1 5 0 R >> >> >>",
        4: pdfbuild.stream_obj(ops),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    })


ROWS = [("Not later than one year", "12 074", "18 736"),
        ("Later than one year and not later than 5 years", "50 520", "77 249"),
        ("Later than 5 years", "72 779", "144 649"),
        ("Total committed", "135 373", "240 634")]


def _table():
    lines = [(72, 700, "Commitments under the contract"), (300, 680, "2024"), (400, 680, "2023")]
    lines += [(x, 660 - 16 * i, t) for i, row in enumerate(ROWS) for x, t in zip((72, 300, 400), row)]
    doc = A.NativeTextAdapter().build(_scaled_pdf(lines))
    tables = [b.table for p in doc.pages for b in p.blocks if b.table is not None]
    assert len(tables) == 1
    return tables[0].readings["text_layer"]


def test_scaled_text_keeps_labels_and_numbers_in_their_cells():
    r = _table()
    assert len(r.columns) == 2
    assert [row.label for row in r.rows] == [row[0] for row in ROWS]
    assert [[c.value for c in row.cells] for row in r.rows] == \
        [[12074, 18736], [50520, 77249], [72779, 144649], [135373, 240634]]
    assert r.arithmetic != "FAIL"            # 12,074 + 50,520 + 72,779 = 135,373


@pytest.mark.parametrize("raw,value", [("135 373", 135373), ("(10 277 )", -10277), ("1 094", 1094),
                                       ("12 345 678", 12345678), ("1,200", 1200), ("(300)", -300)])
def test_space_as_thousands_separator_is_one_number(raw, value):
    kinds, v = D.parse_number(raw)
    assert "number" in kinds and v == value


@pytest.mark.parametrize("raw", ["2024 2023", "14 4", "3 8", "12 3456", "31 March 2024"])
def test_two_numbers_or_bad_groups_are_not_joined(raw):
    assert D.parse_number(raw) == (["text"], None)
