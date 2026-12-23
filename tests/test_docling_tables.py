"""Docling's tables in the document model: headers, labels, the number check, and
where the words of a page go. Made-up names and values."""

from __future__ import annotations

import pytest

from test_native_scaled_text import _scaled_pdf
from ticketgate import adapters as A
from ticketgate import docling_tables as DT
from ticketgate import docmodel as D


def _table(grid, header_rows=1, spans=()):
    """grid of texts; spans: (row, c0, c1) merged cells."""
    cells = []
    for r, row in enumerate(grid):
        for c, t in enumerate(row):
            span = next((s for s in spans if s[0] == r and s[1] <= c < s[2]), None)
            if span and c != span[1]:
                continue
            cells.append({"r0": r, "r1": r + 1, "c0": c, "c1": span[2] if span else c + 1, "text": t,
                          "header": r < header_rows and bool(t) and c > 0})
    return {"bbox": [60, 100, 560, 300], "n_rows": len(grid), "n_cols": len(grid[0]), "caption": None, "cells": cells}


def _read(grid, header_rows=1, spans=(), words=None):
    t = _table(grid, header_rows, spans)
    return DT.to_reading(t, set(" ".join(x for row in grid for x in row).split()) if words is None else words, "docling x")


def test_two_level_header():
    r = _read([["", "2031", "", "2030", ""], ["", "Gross", "Net", "Gross", "Net"],
               ["Depots", "5", "4", "3", "2"]], header_rows=2, spans=[(0, 1, 3), (0, 3, 5)])
    assert r.columns == ["2031 Gross", "2031 Net", "2030 Gross", "2030 Net"] and r.headers_complete


def test_unit_row_joins_header():
    r = _read([["Line", "Outturn", "Estimate"], ["", "£'000", "£'000"], ["Depots", "5", "4"]])
    assert r.columns == ["Outturn £'000", "Estimate £'000"]
    assert r.label_header == "Line" and [x.label for x in r.rows] == ["Depots"]


def test_unmarked_header_row_is_found():
    r = _read([["Cost", "Q2 2032", "Q2 2031"], ["Fuel", "18", "16"], ["Crew", "23", "22"]], header_rows=0)
    assert r.columns == ["Q2 2032", "Q2 2031"] and len(r.rows) == 2


def test_name_and_value_pairs_have_no_header():
    r = _read([["Name", "Gizmo Ltd"], ["Depots", "12"], ["Staff", "340"]], header_rows=0)
    assert r.columns == [None] and [x.label for x in r.rows] == ["Name", "Depots", "Staff"]


def test_blank_header_is_unknown():
    r = _read([["", "2031", "", "2030"], ["Depots", "5", "7", "4"]])
    assert r.columns == ["2031", None, "2030"] and not r.headers_complete


def test_space_thousands():
    assert _read([["", "2031", "2030"], ["Depots", "16 999", "(4 207)"]]).rows[0].cells[0].value == 16999


@pytest.mark.parametrize("glued", ["8,8926,836", "1,399705", "0.470.47"])
def test_glued_number_is_not_a_value(glued):
    r = _read([["", "2031", "2030"], ["Depots", glued, "6,836"]],
              words={"8,892", "6,836", "1,399", "705", "0.47"})
    cell = r.rows[0].cells[0]
    assert (cell.raw, cell.value, cell.kinds) == (None, None, ["unverified"])
    assert r.rows[0].flags == [f"unverified_cell: 2031: {glued}"]
    assert r.rows[0].cells[1].value == 6836


def test_two_numbers_in_one_cell_are_no_value():
    cell = _read([["", "2031", "2030"], ["Depots", "8,892 6,836", "5"]]).rows[0].cells[0]
    assert cell.value is None


def test_leading_number_column_keeps_label():
    r = _read([["Rank", "Company", "Country", "Value"], ["51", "Gizmo", "Japan", "8,214"],
               ["52", "Widget", "UK", "7,100"]])
    assert [x.label for x in r.rows] == ["Gizmo", "Widget"] and r.label_header == "Company"
    assert r.columns == ["Rank", "Country", "Value"]
    assert [c.raw for c in r.rows[0].cells] == ["51", "Japan", "8,214"]


def test_second_label_column_joins_only_without_a_header():
    r = _read([["", "", "2031", "2030"], ["U:", "Funding of depots", "5", "4"], ["V:", "Roads", "3", "2"]])
    assert [x.label for x in r.rows] == ["U: Funding of depots", "V: Roads"] and r.columns == ["2031", "2030"]


def test_years_down_the_side_are_labels():
    r = _read([["Year", "Depots", "Staff"], ["2030", "5", "40"], ["2031", "6", "44"]])
    assert [x.label for x in r.rows] == ["2030", "2031"] and r.columns == ["Depots", "Staff"]


def test_table_without_labels():
    r = _read([["2030", "2031"], ["43%", "48%"]])
    assert r.columns == ["2030", "2031"] and r.rows[0].label == "" and r.rows[0].cells[1].value == 48


def test_wrong_total_fails():
    ok = [["", "2031", "2030"], ["North", "5", "4"], ["South", "3", "2"], ["Total", "8", "6"]]
    assert _read(ok).arithmetic == "PASS"
    assert _read(ok[:3] + [["Total", "9", "6"]]).arithmetic == "FAIL"


# --- on the page -------------------------------------------------------------------

LINES = [(72, 720, "The depots were busy in the year and the staff worked"), (72, 640, "Table 9: Gizmo costs"),
         (300, 620, "2031"), (420, 620, "2030"), (72, 600, "North depot"), (300, 600, "1,200"), (420, 600, "1,150"),
         (72, 580, "South depot"), (300, 580, "300"), (420, 580, "280"),
         (72, 500, "Costs rose by 4 per cent because fuel was dearer")]
GRID = [["", "2031", "2030"], ["North depot", "1,200", "1,150"], ["South depot", "300", "280"]]


def _page(tables):
    return A.NativeTextAdapter().build(_scaled_pdf(LINES), ("docling x", {1: tables}) if tables is not None else None)


def _boxed():
    return dict(_table(GRID), bbox=[70, 160, 450, 216])       # y from the top of a 792 pt page


def test_words_go_to_one_place():
    doc = _page([_boxed()])
    blocks = doc.pages[0].blocks
    (tb,) = [b for b in blocks if b.table is not None]
    assert sorted(w for b in blocks for w in b.words) == sorted(" ".join(t for _, _, t in LINES).split())
    assert "1,200" in tb.words and "Costs" not in tb.words
    assert [b.kind == D.KIND_TABLE for b in blocks] == [False, False, True, False]        # reading order kept
    r = tb.table.readings[tb.table.primary]
    assert r.reader == "docling x" and [x.label for x in r.rows] == ["North depot", "South depot"]
    assert tb.table.title == "Table 9: Gizmo costs"


def test_spacing_rules_are_off_when_docling_read_the_pdf():
    assert not any(b.table for b in _page([]).pages[0].blocks)
    assert any(b.table for b in _page(None).pages[0].blocks)


def test_without_tables_nothing_changes():
    pdf = _scaled_pdf(LINES)
    assert A.NativeTextAdapter().build(pdf).model_sha256() == A.NativeTextAdapter().build(pdf, None).model_sha256()


def test_title_inside_the_header_cell_is_kept():
    grid = [["Table 9: Gizmo costs (£000) Item", "2031", "2030"]] + GRID[1:]
    t = dict(_table(grid), bbox=[70, 140, 450, 216])
    table = next(b.table for b in _page([t]).pages[0].blocks if b.table)
    assert table.title == "Table 9: Gizmo costs (£000) Item" and table.unit_raw == "£000"
