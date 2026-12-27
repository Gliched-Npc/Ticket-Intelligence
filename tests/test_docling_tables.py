"""Docling's tables in the document model: headers, labels, the number check, and
where the words of a page go. Made-up names and values."""

from __future__ import annotations

import importlib

import pytest

import make_fixtures as F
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


@pytest.mark.parametrize("text", ["8,892 6,836", "6,752 -", "- (3,034)", "£'000 2,724", "£000 2,724", "0.47 0.47"])
def test_two_cells_read_as_one_are_no_value(text):
    r = _read([["", "2031", "2030"], ["Depots", text, "5"], ["Roads", "7", "9"]])
    assert (r.rows[0].cells[0].raw, r.rows[0].cells[0].kinds) == (None, ["unverified"])
    assert r.rows[0].cells[1].value == 5 and r.rows[1].flags == []


@pytest.mark.parametrize("text", ["£0 - £25,000", "10-15 (20-25)", "16 999", "(10 277 )", "5 %", "£ 300", "< £10", "1.1 *", "-"])
def test_ranges_and_spaced_numbers_are_one_cell(text):
    r = _read([["", "2031", "2030"], ["Depots", text, "5"], ["Roads", "7", "9"]])
    assert r.rows[0].cells[0].raw == text and r.rows[0].flags == []


def test_two_rows_read_as_one_give_no_values():
    r = _read([["", "2031", "2030", "2029"], ["North South", "5 7", "6 8", "9"], ["East", "1", "2", "3"]])
    assert [c.raw for c in r.rows[0].cells] == [None] * 3 and len(r.rows[0].flags) == 3
    assert [c.value for c in r.rows[1].cells] == [1, 2, 3]


def test_units_stuck_to_two_values_do_not_drop_the_row():
    r = _read([["", "2031", "2030", "2029"], ["North", "£000 5", "£000 6", "9"], ["East", "1", "2", "3"]])
    assert [c.raw for c in r.rows[0].cells] == [None, None, "9"]


def test_unlabelled_subtotals_are_counted_once():
    grid = [["", "2031", "2030"], ["Fees", "5", "4"], ["Sales", "3", "2"], ["", "8", "6"], ["Loans", "2", "1"],
            ["Deposits", "-", "3"], ["", "2", "4"], ["Total", "10", "10"]]
    assert _read(grid).arithmetic == "PASS"
    assert _read(grid[:-1] + [["Total", "11", "10"]]).arithmetic == "FAIL"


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


# --- which reader a build uses -----------------------------------------------------

@pytest.fixture
def bi():
    return importlib.import_module("scripts.build_index")


def test_docling_used_is_reported(bi, monkeypatch):
    seen = []
    monkeypatch.setattr(bi.DT, "read_tables", lambda pdf, n: seen.append(n) or ("docling x", {1: [_boxed()]}))
    doc, reader = bi.text_document(_scaled_pdf(LINES))
    (t,) = [b.table for _, b in doc.blocks() if b.table]
    assert (reader, seen) == ("docling x", [1]) and t.readings[t.primary].reader == "docling x"
    assert doc.binding["table_reader"] == "docling x"


def test_docling_failure_falls_back(bi, monkeypatch, capsys):
    def fail(pdf, n):
        raise DT.DoclingError("no result within 1s")
    monkeypatch.setattr(bi.DT, "read_tables", fail)
    pdf = _scaled_pdf(LINES)
    doc, reader = bi.text_document(pdf)
    assert reader == "spacing rules: no result within 1s" and "Docling not used" in capsys.readouterr().err
    assert doc.model_sha256() == A.NativeTextAdapter().build(pdf).model_sha256()


def test_fully_scanned_pdf_skips_docling(bi, monkeypatch):
    monkeypatch.setattr(bi.DT, "read_tables", lambda *a: pytest.fail("called"))
    assert bi.text_document(F.ferry_scan_pdf())[1].startswith("none")


# --- rows read as one ----------------------------------------------------------------

def _read_lines(grid, lines, **kw):
    return DT.to_reading(_table(grid), {w for ln in lines for w in ln.split()}, "docling x", [ln.split() for ln in lines], **kw)


MERGED = [["", "2031", "2030"], ["Tools", "4", "3"], ["Fuel", "9", "7"], ["Roads Crew", "6 1", "2"], ["Rent", "5", "8"]]
PRINTED = ["2031 2030", "Tools 4 3", "Fuel 9 7", "Roads 6 2", "Crew 1 8", "Rent 5 5"]


def test_merged_row_holds_back_the_whole_row_and_rows_off_their_line():
    r = _read_lines(MERGED, PRINTED)
    assert DT.has_merged_rows(r)
    got = {x.label: [c.value for c in x.cells] for x in r.rows}
    # '2' is printed beside Roads, but the label holds two rows; Rent's 8 is printed beside Crew
    assert got == {"Tools": [4, 3], "Fuel": [9, 7], "Roads Crew": [None, None], "Rent": [None, None]}


def test_a_date_at_the_end_of_another_wrapped_name_is_not_a_value():
    grid = [["", "2031", "2030"], ["Tools Fuel", "4 9", "3 7"], ["Balance at 31 March 2031 Carried Forward", "56", "52"]]
    r = _read_lines(grid, ["2031 2030", "Tools 4 3", "Fuel 9 7", "Balance at 31 March 2031 56 52", "Carried Forward",
                           "March 2030"])
    assert [[c.value for c in x.cells] for x in r.rows] == [[None, None], [56, 52]]
    # the heading above the values was read as the values: the name's own line has others
    lines = ["2031 2030", "£000 £000", "Opening balance at 1 April 56 52", "Fees 7 9"]
    assert not DT._on_its_line("Opening balance at 1 April", ["£000", "£000"], [x.split() for x in lines])
    r = _read_lines([["", "2031", "2030"], ["Opening balance at 1 April", "£000", "£000"], ["Fees", "7", "9"]], lines)
    assert [(c.raw, c.value) for c in r.rows[0].cells] == [("£000", None)] * 2


def test_names_between_the_columns_of_two_periods():
    grid = [["2030", "", "", "", ""], ["Gross", "Net", "Note", "Gross", "Net"],
            ["700", "507 Roads", "", "750", "540"], ["20", "- Trading", "4", "30", "10"],
            ["(9)", "1,191 (Surplus) on Services", "", "8", "7"], ["", "3,500 Total", "", "", "4,100"],
            ["", "Land (1,907) and Buildings", "", "", "5"]]
    t = _table(grid, header_rows=2, spans=[(0, 0, 2)])
    t["cells"] = [{**c, "header": c["r0"] < 2} for c in t["cells"]]
    r = DT.to_reading(t, set(" ".join(x for row in grid for x in row).split()), "docling x")
    assert r.columns == ["2030 Gross", "2030 Net", "Note", "Gross", "Net"]
    got = {x.label: [c.raw for c in x.cells] for x in r.rows}
    assert got["Roads"] == ["700", "507", None, "750", "540"] and got["Trading"][1] == "-"
    assert got["(Surplus) on Services"][1] == "1,191" and got["Total"][1] == "3,500"
    assert got["Land (1,907) and Buildings"][1] is None              # not clear whose value it is: flagged, not guessed
    assert any(f.startswith("unverified_cell") for f in r.rows[-1].flags)


def test_names_that_start_with_a_number_are_not_split():
    first = _read([["Bond", "2031"], ["1,200 shares", "5"], ["2,400 shares", "6"]])
    assert [x.label for x in first.rows] == ["1,200 shares", "2,400 shares"]
    years = _read([["Ref", "Holding", "Value"], ["1", "2031 bonds", "5"], ["2", "2032 bonds", "6"], ["3", "Cash", "7"]])
    assert [x.label for x in years.rows] == ["2031 bonds", "2032 bonds", "Cash"]
    sizes = _read([["2030", "Property types", "2031"], ["97", "4 bedrooms", "98"], ["65", "2 bedrooms", "66"], ["36", "Total", "35"]])
    assert [x.label for x in sizes.rows] == ["4 bedrooms", "2 bedrooms", "Total"]
    blank = _read([["2030", "", "2031"], ["97", "4 bedrooms", "98"], ["65", "2 bedrooms", "66"]])
    assert [x.label for x in blank.rows] == ["4 bedrooms", "2 bedrooms"]


def test_two_rows_joined_into_a_spaced_number_are_no_value():
    r = _read_lines([["", "2031"], ["Roads Crew", "55 966"]], ["2031", "Roads 55", "Crew 966"])
    assert r.rows[0].cells[0].raw is None
    r = _read_lines([["", "2031"], ["£1,000 fund", "625 522"]], ["2031", "£1,000 fund 625 522"])
    assert r.rows[0].cells[0].value == 625522 and r.rows[0].flags == []


def test_wrapped_text_cells_do_not_count_as_merged_rows():
    r = _read_lines([["", "What", "2031"], ["Roads", "repairs in 2030 and 2031", "7"]],
                    ["What 2031", "repairs in 2030", "Roads 7", "and 2031"])
    assert not DT.has_merged_rows(r) and r.rows[0].cells[1].value == 7


@pytest.mark.parametrize("text", ["3, 4", "18, 21-22, 31", "156,734 (-62%)"])
def test_lists_and_a_value_with_its_change_are_one_cell(text):
    r = _read([["", "Note", "2030"], ["Depots", text, "5"], ["Roads", "7", "9"]])
    assert r.rows[0].cells[0].raw == text and r.rows[0].flags == []


def test_title_across_the_table_is_not_a_column_name():
    t = _table([["Limits", "", "", ""], ["", "", "2031", "2030"], ["A:", "Depots", "5", "4"]], 2, [(0, 0, 4)])
    t["cells"][0]["header"] = True
    r = DT.to_reading(t, {"5", "4"}, "docling x")
    assert r.columns == ["2031", "2030"] and r.label_header == "Limits" and r.rows[0].label == "A: Depots"


def _dense(total):
    rows = [("Roads", "6", "2"), ("Crew", "1", "8"), ("Fuel", "9", "7"), ("Total", total, "17")]
    lines = [(72, 720, "The depots were busy in the year and the staff worked"), (300, 620, "2031"), (420, 620, "2030")]
    for i, (a, b, c) in enumerate(rows):
        lines += [(72, 600 - 20 * i, a), (300, 600 - 20 * i, b), (420, 600 - 20 * i, c)]
    grid = [["", "2031", "2030"], ["Roads Crew", "6 1", "2 8"], ["Fuel", "9", "7"], ["Total", total, "17"]]
    doc = A.NativeTextAdapter().build(_scaled_pdf(lines), ("docling x", {1: [dict(_table(grid), bbox=[70, 160, 450, 260])]}))
    (t,) = [b.table for _, b in doc.blocks() if b.table]
    return t


def test_spacing_rules_replace_a_merged_table_only_when_the_totals_add_up():
    t = _dense("16")
    r = t.readings[t.primary]
    assert [x.label for x in r.rows] == ["Roads", "Crew", "Fuel", "Total"] and "spacing rules" in t.selection_rule
    t = _dense("19")
    r = t.readings[t.primary]
    assert r.reader == "docling x" and [c.raw for c in r.rows[0].cells] == [None, None]


BANDS = ["£100 to £199 1 2", "£200 to £299 3 -", "£300 to £399 - 4", "£400 to £499 5 6", "9 12"]
GLUED = [["", "2031", "2030"], ["£100 to £199", "1", ""], ["£200 to £299", "3", "2 -"],      # the 2 slipped down a row
         ["", "-", ""], ["£300 to £399", "", "4"],                                            # one row read as two
         ["£400 to £499", "5 9", "6 12"]]                                                    # with the unnamed total


def _rows(r):
    return [(x.label, [c.raw for c in x.cells]) for x in r.rows]


def test_rows_read_as_one_are_read_again_from_their_printed_lines():
    r = _read_lines(GLUED, ["2031 2030", *BANDS], rebuild=True)
    assert _rows(r) == [("£100 to £199", ["1", "2"]), ("£200 to £299", ["3", "-"]), ("£300 to £399", ["-", "4"]),
                        ("£400 to £499", ["5", "6"]), ("", ["9", "12"])]
    assert not DT.has_merged_rows(r) and r.rows[1].cells[0].value == 3


@pytest.mark.parametrize("grid, lines", [
    (GLUED, ["2031 2030", *BANDS[:3], "£400 to £499 5 7", BANDS[4]]),                  # a value the page does not have
    (GLUED, ["2031 2030", *BANDS[:3], "£400 to £499 5 6", "note 8", BANDS[4]]),        # a line between that nobody read
    ([["", "2031", "2030"], ["Roads Crew", "6 1", "2"]], ["2031 2030", "Roads 6 2", "Crew 1"]),     # whose column is 1 in?
    ([["", "2031", "2030"], ["Fuel", "9", "7"], ["", "Direct", "Support"], ["Roads Crew", "6 1", "2 8"]],
     ["2031 2030", "Fuel 9 7", "Direct Support", "Roads 6 2", "Crew 1 8"])])           # other headings: not 2031 and 2030
def test_rows_that_do_not_match_their_lines_exactly_stay_empty(grid, lines):
    r = _read_lines(grid, lines, rebuild=True)
    assert DT.has_merged_rows(r) and [c.raw for c in r.rows[-1].cells] == [None, None]


def test_the_page_uses_the_rebuilt_rows_when_the_spacing_rules_cannot():
    rows = [("Roads", "6", "2"), ("Crew", "1", "8"), ("Fuel", "9", "7"), ("", "16", "17")]           # no row says "total"
    lines = [(72, 720, "The depots were busy in the year and the staff worked"), (300, 620, "2031"), (420, 620, "2030")]
    for i, (a, b, c) in enumerate(rows):
        lines += [(x, 600 - 20 * i, t) for x, t in ((72, a), (300, b), (420, c)) if t]
    grid = [["", "2031", "2030"], ["Roads Crew", "6 1", "2 8"], ["Fuel", "9 16", "7 17"]]
    doc = A.NativeTextAdapter().build(_scaled_pdf(lines), ("docling x", {1: [dict(_table(grid), bbox=[70, 160, 450, 260])]}))
    (t,) = [b.table for _, b in doc.blocks() if b.table]
    assert _rows(t.readings[t.primary]) == [(a, [b, c]) for a, b, c in rows] and "printed lines" in t.selection_rule


# --- a table with joined rows is read again --------------------------------------------

JOINED = [["", "2031", "2030"], ["Roads Crew", "6 1", "2"], ["Fuel", "9", "7"]]         # whose column is the 1 in?
APART = [["", "2031", "2030"], ["Roads", "6", "2"], ["Crew", "1", ""], ["Fuel", "9", "7"]]
FEWER = [["", "2031", "2030"], ["Roads", "6", "2"]]                                      # no joined row, but Fuel is gone


def _depots(total=None):
    rows = [("Roads", "6", "2"), ("Crew", "1", ""), ("Fuel", "9", "7")] + ([("Total", *total)] if total else [])
    lines = [(72, 720, "The depots were busy in the year and the staff worked"), (300, 620, "2031"), (420, 620, "2030")]
    lines += [(x, 600 - 20 * i, t) for i, row in enumerate(rows) for x, t in zip((72, 300, 420), row) if t]
    return _scaled_pdf(lines)


def _at(grid, **more):
    return dict(_table(grid), bbox=[70, 160, 450, 260], **more)


def _stored(pdf, table):
    (t,) = [b.table for _, b in A.NativeTextAdapter().build(pdf, ("docling x", {1: [table]})).blocks() if b.table]
    return t


def test_the_reading_with_the_fewest_joined_rows_is_used():
    t = _stored(_depots(), _at(JOINED, again=[_at(FEWER, view="padding"), _at(APART, view="parts")]))
    assert _rows(t.readings[t.primary]) == [("Roads", ["6", "2"]), ("Crew", ["1", None]), ("Fuel", ["9", "7"])]
    assert "read again (parts)" in t.selection_rule


@pytest.mark.parametrize("today, again, total", [
    (JOINED, FEWER, None),                                                               # no value more than today
    (APART, [*APART[:2], ["Crew", "", "1"], APART[3]], None),                            # nothing joined: never changed
    ([*JOINED, ["Total", "19", "9"]], [*APART, ["Total", "19", "9"]], ("19", "9"))])     # its total does not add up
def test_todays_reading_stays_when_the_other_is_not_better(today, again, total):
    pdf = _depots(total)
    alone = _stored(pdf, _at(today))
    t = _stored(pdf, _at(today, again=[_at(again, view="parts")]))
    assert t.readings[t.primary].rows == alone.readings[alone.primary].rows and "read again" not in t.selection_rule


def _reader(calls, again):
    def read(pdf, n, again_pages=()):
        calls.append(tuple(again_pages))
        return "docling x", {1: again()} if again_pages else {1: [_at(JOINED)]}
    return read


def test_only_pages_with_joined_rows_are_read_again(bi, monkeypatch):
    calls = []
    monkeypatch.setattr(bi.DT, "read_tables", _reader(calls, lambda: [_at(APART, view="parts")]))
    doc, reader = bi.text_document(_depots())
    (t,) = [b.table for _, b in doc.blocks() if b.table]
    assert calls == [(), (1,)] and reader == "docling x" and "read again (parts)" in t.selection_rule


def test_a_failed_second_reading_keeps_todays(bi, monkeypatch, capsys):
    def fail():
        raise DT.DoclingError("no result within 1s")
    monkeypatch.setattr(bi.DT, "read_tables", _reader([], fail))
    doc, reader = bi.text_document(_depots())
    (t,) = [b.table for _, b in doc.blocks() if b.table]
    assert reader == "docling x" and DT.has_merged_rows(t.readings[t.primary])
    assert "not read again (no result within 1s)" in capsys.readouterr().err


def test_another_table_on_the_page_is_not_mistaken_for_this_one():
    here, below = _at(JOINED), dict(_at(APART), bbox=[70, 400, 450, 500], view="parts")
    assert DT.with_again({1: [here]}, {1: [below]}) == {1: [dict(here, again=[])]}


def test_text_above_and_below_a_table_stays_apart():
    # two headings with only the table between them were one heading block
    ad = A.NativeTextAdapter()
    words = [A._Seg(t, x, x + 40, y, y + size, size, line=i) for i, (t, x, y, size) in enumerate(
        [("Costs", 72, 170, 16), ("Income", 72, 300, 16)] + [(f"w{k}", 72 + 60 * (k % 3), 400 + 12 * (k // 3), 10)
                                                             for k in range(9)])]
    table = dict(_table(GRID), bbox=[70, 190, 450, 295])
    out = ad._page_blocks(1, words, [], 612, [table], "docling x")
    assert [b.text for b in out if b.kind == D.KIND_HEADING] == ["Costs", "Income"]


# --- tables over two pages -------------------------------------------------------------

def _pages(*tables, heads=None):
    pages = []
    for i, (title, cols, rows) in enumerate(tables, 1):
        r = _read([["", *cols], *rows])
        t = D.TableData(table_key=f"p{i:04d}-t001", title=title, unit=None, unit_raw=None, unit_source=None,
                        readings={"text_layer": r}, selected="text_layer", primary="text_layer", alternate=None,
                        quality_class=D.Q_STAGE1_ONLY, selection_rule="")
        b = D.Block(block_id=f"b{i}", kind=D.KIND_TABLE, label="", bbox=[0, 0, 1, 1], order=0, text="", text_norm="",
                    provenance=D.PROV_TEXT_LAYER, table=t)
        pages.append(D.Page(physical=i, printed=None, printed_source=None, route="TEXT_LAYER", route_reason="",
                            coord_space="pt_top_left", size=[1, 1], blocks=[b]))
    A._link_continuations(pages, same_headers=True)
    A._recheck_continued(pages)
    return [p.blocks[0].table for p in pages]


def test_total_of_a_table_that_continues_is_checked_with_both_parts():
    cols, first = ["2031", "2030"], [["North", "50", "40"], ["South", "30", "20"]]
    ok = _pages(("Costs", cols, first), (None, cols, [["East", "2", "1"], ["West", "3", "4"], ["Total", "85", "65"]]))[1]
    assert ok.continuation_of == "p0001-t001" and ok.readings["text_layer"].arithmetic == "PASS"
    bad = _pages(("Costs", cols, first), (None, cols, [["East", "2", "1"], ["West", "3", "4"], ["Total", "95", "65"]]))[1]
    assert bad.readings["text_layer"].arithmetic == "FAIL" and bad.quality_class == D.Q_FAILED


def test_other_columns_are_not_a_continuation():
    rows = [["East", "2", "1"], ["West", "3", "4"]]
    assert _pages(("Costs", ["Gross 2031", "Net 2031"], rows), (None, ["Staff", "Depots"], rows))[1].continuation_of is None


# -- which columns a period heading covers -------------------------------------

def _placed(names, heads, docling, values=None, fills=(), label="Depots"):
    """One value column every 60 pt from x=100, names on line 2 and values below. heads: (text, column its middle
    is over, line); docling: the header text Docling gave each column; '|' in a name starts a new line."""
    n, words, cells = len(names), [], []
    values = values or [str(11 + k) for k in range(n)]

    def put(text, mid, top):
        x = mid - 4 * len(text) / 2
        for t in text.split():
            words.append(A._Seg(t, x, x + 4 * len(t), top, top + 8, 8))
            x += 4 * len(t) + 2
    for text, col, line in heads:
        put(text, 100 + 60 * col + 20, 100 + 10 * line)
    for k, name in enumerate(names):
        for i, part in enumerate(name.split("|")):
            put(part, 100 + 60 * k + 20, 120 + 10 * i)
    first = 1 if label else 0        # no label: the table starts with a value column
    if label:
        cells.append({"r0": 1, "r1": 2, "c0": 0, "c1": 1, "text": label, "header": False, "box": [10, 160, 60, 168]})
    for k in range(n):
        x = 100 + 60 * k
        cells.append({"r0": 0, "r1": 1, "c0": k + first, "c1": k + first + 1, "text": docling[k], "header": True,
                      "box": [x, 100, x + 40, 150]})
        if values[k]:
            cells.append({"r0": 1, "r1": 2, "c0": k + first, "c1": k + first + 1, "text": values[k], "header": False,
                          "box": [x, 160, x + 40, 168]})
    t = {"bbox": [0, 90, 600, 200], "n_rows": 2, "n_cols": n + first, "caption": None, "cells": cells}
    return DT.to_reading(t, {label, *values}, "docling x", None, words, list(fills))


def test_heading_stretched_over_one_column_too_many():
    r = _placed(["Gross", "Net", "Gross", "Net"], [("2031", 1, 0), ("2030", 3, 0)],
                ["2031 Gross", "2031 Net", "2031 Gross", "2030 Net"])
    assert r.columns == ["2031 Gross", "2031 Net", "2030 Gross", "2030 Net"] and r.headers_complete


def test_heading_given_to_one_column_only():
    r = _placed(["Staff", "Others", "Total", "Total"], [("2031", 1, 0), ("2030", 3, 1)],
                ["Staff", "2031 Others", "Total", "2030 Total"])
    assert r.columns == ["2031 Staff", "2031 Others", "2031 Total", "2030 Total"]


def test_shading_settles_what_the_names_do_not():
    args = (["Total", "Staff", "Others", "Total"], [("2031", 0, 0), ("2030", 3, 0)],
            ["2031 Total", "Staff", "Others", "2030 Total"])
    r = _placed(*args, fills=[(0, 90, 270, 200, (240, 250, 250)), (270, 90, 600, 200, (220, 240, 245))])
    assert r.columns == ["2031 Total", "2031 Staff", "2031 Others", "2030 Total"]
    r = _placed(*args)          # nothing on the page tells: no guess, and a warning
    assert r.columns == ["2031 Total", "Staff", "Others", "2030 Total"]
    assert not r.headers_complete and r.flags[0].startswith("unclear_heading")


def test_one_heading_needs_shading_over_all_columns():
    args = (["Rail", "Roads", "Total"], [("2031", 2, 0)], ["Rail", "Roads", "2031 Total"])
    assert _placed(*args, fills=[(0, 90, 600, 112, (150, 200, 180))]).columns == ["2031 Rail", "2031 Roads", "2031 Total"]
    white = _placed(*args, fills=[(0, 90, 600, 200, (255, 255, 255))])
    assert white.columns == ["Rail", "Roads", "2031 Total"] and white.flags


def test_a_column_in_the_middle_of_a_group_belongs_to_it():
    r = _placed(["Gross", "Fees", "Net", "Gross", "Net"], [("2031", 2, 0), ("2030", 4, 0)],
                ["Gross", "Fees", "2031 Net", "Gross", "2030 Net"], values=["5", "none", "4", "3", ""])
    assert r.columns == ["2031 Gross", "2031 Fees", "2031 Net", "2030 Gross", "2030 Net"]


@pytest.mark.parametrize("names,heads,docling", [
    # the year is the whole name; the change column has none
    (["£'000", "£'000", "Change|%"], [("2031", 0, 0), ("2030", 1, 0)], ["2031 £'000", "2030 £'000", "Change %"]),
    # a note column
    (["Note", "Gross", "Net"], [("2031", 1, 0), ("2030", 2, 0)], ["Note", "2031 Gross", "2030 Net"]),
    # one name has a year of its own on its only line
    (["Baseline", "2032 Target", "Actual"], [("2031", 0, 0)], ["2031 Baseline", "2032 Target", "Actual"]),
    # dates at several heights belong to the names under them
    (["Exits", "Exits", "Other", "Other"], [("2031", 0, 1), ("2030", 1, 1), ("2031", 2, 0), ("2030", 3, 0)],
     ["2031 Exits", "2030 Exits", "2031 Other", "2030 Other"]),
])
def test_headers_that_are_right_stay(names, heads, docling):
    assert _placed(names, heads, docling, fills=[(0, 90, 600, 112, (150, 200, 180))]).columns == docling


def test_a_year_inside_a_name_is_no_heading():
    r = _placed(["Staff", "1994|Section", "Staff", "1994|Section"], [("31 March 2031", 1, 0), ("31 March 2030", 3, 0)],
                ["31 March 2031 Staff", "31 March 2031 1994 Section", "31 March 2031 Staff", "31 March 2030 1994 Section"])
    assert r.columns == ["31 March 2031 Staff", "31 March 2031 1994 Section",
                         "31 March 2030 Staff", "31 March 2030 1994 Section"]


def test_row_names_in_the_first_column_get_no_year():
    r = _placed(["Share|of time", "Staff", "Staff"], [("2031", 1, 0), ("2030", 2, 0)],
                ["Share of time", "2031 Staff", "2030 Staff"], values=["50%", "4", "3"], label="")
    assert r.columns == ["Share of time", "2031 Staff", "2030 Staff"]


def test_curly_quotes_and_control_characters_do_not_hold_back_a_row():
    grid = [["Line", "2031", "2030"], ["Directors' fees\x08", "12", "11"], ["Roads Crew", "5 6", "7 8"]]
    lines = ["Line 2031 2030", "Directors’ fees 12 11", "Roads 5 7", "Crew 6 8"]
    r = _read_lines(grid, lines)
    assert DT.has_merged_rows(r)
    assert [c.value for c in r.rows[0].cells] == [12, 11]
    assert [c.value for c in r.rows[1].cells] == [None, None]


# -- column names against the page: a warning, never a change ----------------------

def _checked(names, heads, docling, **more):
    r = _placed(names, heads, docling, **more)
    return r.columns, [f for f in r.flags if f.startswith("heading_check")], r.headers_complete


def test_a_name_from_the_next_column_is_reported():
    cols, flags, complete = _checked(["Rail", "Bonus|Payments", "Pension"], [], ["Rail", "Bonus", "Payments Pension"])
    assert cols == ["Rail", "Bonus", "Payments Pension"] and not complete
    assert flags == ["heading_check: 'Payments' is printed over the column 'Bonus' but is not in its name"]


def test_a_group_name_on_too_few_columns_is_reported():
    band = [(100, 95, 260, 112, (150, 200, 180))]
    args = (["Voted", "Other", "Total", "Prior"], [("Estimate", 1, 0)])
    cols, flags, _ = _checked(*args, ["Voted", "Estimate Other", "Total", "Prior"], fills=band)
    assert cols == ["Voted", "Estimate Other", "Total", "Prior"]
    assert flags == ["heading_check: 'Estimate' does not name 'Voted', 'Total'"]
    right = ["Estimate Voted", "Estimate Other", "Estimate Total", "Prior"]
    assert _checked(*args, right, fills=band) == (right, [], True)
    assert _checked(*args, ["Voted", "Estimate Other", "Total", "Prior"])[1] == []    # no shading or line: nothing to go by


def test_a_value_or_one_name_twice_is_reported():
    assert _checked(["£m", "£m|Net"], [], ["2031 £m 390,462", "2030 Net"])[1][0].startswith("heading_check: a value inside")
    assert _checked(["Voted", "Voted"], [], ["Voted", "Voted"])[1] == ["heading_check: several columns are named 'voted'"]


@pytest.mark.parametrize("names,docling", [
    (["Rail Infra-|structure", "Roads"], ["Rail Infra- structure", "Roads"]),       # a word broken over two lines
    (["<12 months", ">12 months"], ["<12 months", ">12 months"]),
    (["Limit|£100,000", "Used"], ["Limit £100,000", "Used"]),                          # an amount with its currency sign
])
def test_names_as_printed_are_not_reported(names, docling):
    assert _checked(names, [], docling) == (docling, [], True)


# --- a title bar inside the table, above the headings ------------------------------

def _bar(first, spans, header):
    grid = [first, header, ["Depots", "5", "4", "9"], ["Roads", "7", "9", "16"]]
    t = _table(grid, 0, spans)
    for c in t["cells"]:
        c["header"] = c["r0"] == 1 and c["c0"] > 0 and bool(c["text"])
    return DT.to_reading(t, set("5 4 9 7 16".split()), "docling x")


@pytest.mark.parametrize("first, spans", [
    (["Table 9 Gizmo costs", "", "", ""], [(0, 0, 4)]),
    (["Table 9 Gizmo costs", "", "", ""], []),
    (["Table 9", "Gizmo costs", "", ""], [(0, 1, 4)])])
def test_headings_under_a_title_bar_are_kept(first, spans):
    r = _bar(first, spans, ["", "2031", "2030", "Total"])
    assert r.columns == ["2031", "2030", "Total"] and r.label_header == "Table 9 Gizmo costs"
    assert [x.label for x in r.rows] == ["Depots", "Roads"]


def test_a_title_bar_over_two_columns_is_not_the_value_columns_name():
    t = _table([["Table 9 Gizmo costs", ""], ["", "2031"], ["Depots", "5"]], 0, [(0, 0, 2)])
    t["cells"][-3]["header"] = True
    r = DT.to_reading(t, {"5"}, "docling x")
    assert r.columns == ["2031"] and r.label_header == "Table 9 Gizmo costs"


def test_values_marked_as_headings_under_a_line_stay_values():
    r = _bar(["Yearly report", "", "", ""], [(0, 0, 4)], ["Tools", "5", "7", "9"])
    assert r.columns == [None, None, None] and [c.value for c in r.rows[1].cells] == [5, 7, 9]


def test_a_text_row_above_marked_cells_is_not_a_title_bar():
    r = _bar(["Tools", "old", "new", ""], [], ["", "2031", "2030", "Total"])
    assert r.rows[0].label == "Tools"


def test_headings_printed_again_lower_down_are_warned():
    grid = [["At 31 March 2031", "Lower end", "Upper end"], ["Depots", "5", "4"],
            ["At 31 March 2030", "Lower end", "Upper end"], ["Depots", "7", "9"]]
    r = DT.to_reading(_table(grid), {"5", "4", "7", "9"}, "docling x")
    assert not r.headers_complete and "printed again" in r.flags[0]
    assert [c.value for c in r.rows[-1].cells] == [7, 9] and r.columns == ["Lower end", "Upper end"]
    r = DT.to_reading(_table(grid[:2] + [["Roads", "-", "-"]]), {"5", "4"}, "docling x")
    assert r.headers_complete and r.flags == []
    units = [["", "2031 £m", "2030 £m"], ["Depots", "5", "4"], ["", "£m", "£m"], ["Roads", "7", "9"]]
    assert _read(units).headers_complete


# --- row names in the second column, under a group name printed once ------------------

def _grouped(grid, spans, header_rows=1):
    """spans: (row, rows) of the group cells in the first column."""
    t = _table(grid, header_rows)
    for r, n in spans:
        next(c for c in t["cells"] if c["r0"] == r and c["c0"] == 0)["r1"] = r + n
    t["cells"] = [c for c in t["cells"] if c["c0"] or not any(r < c["r0"] < r + n for r, n in spans)]
    return t


def test_row_names_beside_a_group_name():
    t = _grouped([["Depots", "Item", "2031", "2030"], ["Cost", "Opening", "5", "4"], ["", "Additions", "1", "2"],
                  ["", "Total cost", "6", "6"], ["Value", "Closing", "7", "9"], ["", "Opening", "3", "8"],
                  ["All depots", "", "2", "1"]], [(1, 3), (4, 2)])
    r = DT.to_reading(t, set("5 4 1 2 6 7 9 3 8".split()), "docling x")
    assert r.columns == ["2031", "2030"] and r.label_header == "Depots Item" and r.arithmetic == "PASS"
    assert [x.label for x in r.rows] == ["Cost", "Opening", "Additions", "Total cost", "Value", "Closing", "Opening", "All depots"]
    assert all(c.raw is None for i in (0, 4) for c in r.rows[i].cells) and [c.value for c in r.rows[6].cells] == [3, 8]


def test_words_in_the_second_column_stay_values():
    people = [["Name", "Company", "Position"], ["A Smith", "Depots Ltd", "Chair"], ["", "Roads Ltd", "Member"], ["", "Fuel Ltd", "Member"]]
    r = DT.to_reading(_grouped(people, [(1, 3)]), set(), "docling x")         # no numbers: nothing to name
    assert r.columns == ["Company", "Position"]
    share = [["Holding", "Sector", "2031"], ["Depots plc", "Roads", "5"], ["Fuel plc", "Energy", "4"], ["Crew plc", "Staff", "7"]]
    assert _read(share, words={"5", "4", "7"}).rows[0].cells[0].raw == "Roads"          # no group over several rows


def test_a_total_right_under_its_group_name_is_not_a_sum_of_the_rows_above():
    grid = [["Energy", "", "2031"], ["Use", "Total use", "9"], ["", "Gas", "4"], ["", "Power", "5"],
            ["Cost", "Total cost", "30"], ["", "Gas", "10"], ["", "Power", "20"]]
    words = set("9 4 5 30 10 20".split())
    assert DT.to_reading(_grouped(grid, [(1, 3), (4, 3)]), words, "docling x").arithmetic == "NOT_CHECKABLE"
    # an ordinary row whose numbers were not read is no group name: the total still fails
    unread = [["Energy", "2031"], ["Gas", "10"], ["Oil", "20"], ["Power", "7"], ["Total", "37"]]
    assert _read(unread, words=set("10 20 37".split())).arithmetic == "FAIL"


# --- the headings printed again lower down: two tables read as one -------------------

def _with_boxes(grid, header_rows=1):
    t = _table(grid, header_rows)
    for c in t["cells"]:
        c["box"] = [100.0 * c["c0"], 20.0 * c["r0"], 100.0 * c["c1"] - 10, 20.0 * c["r1"] - 5]
    return {**t, "bbox": [0.0, 0.0, 100.0 * t["n_cols"], 20.0 * t["n_rows"]]}


def _parts(grid, header_rows=1):
    return [DT.to_reading(p, set(" ".join(x for row in grid for x in row).split()), "docling x")
            for p in DT.split_repeated(_with_boxes(grid, header_rows))]


def test_a_second_set_of_headings_starts_a_second_table():
    grid = [["2031", "Stock", "Loans"], ["Opening", "5", "4"], ["Closing", "6", "7"],
            ["2030", "Stock", "Loans"], ["", "£'000", "£'000"], ["Opening", "3", "2"], ["Closing", "8", "9"]]
    up, low = _parts(grid)
    assert (up.label_header, up.columns, [r.label for r in up.rows]) == ("2031", ["Stock", "Loans"], ["Opening", "Closing"])
    assert (low.label_header, low.columns) == ("2030", ["Stock £'000", "Loans £'000"])
    assert [[c.value for c in r.cells] for r in low.rows] == [[3, 2], [8, 9]] and not up.flags and not low.flags


def test_the_name_of_the_second_table_may_be_on_the_row_above_its_headings():
    grid = [["", "2031/32", "2030/31"], ["Rent", "5", "4"], ["Note 4 Other income", "", ""], ["", "2031/32", "2030/31"], ["Fees", "1", "2"]]
    up, low = _parts(grid)
    assert [r.label for r in up.rows] == ["Rent"] and low.label_header == "Note 4 Other income"
    assert low.columns == ["2031/32", "2030/31"] and [r.label for r in low.rows] == ["Fees"]


def test_no_split_without_a_printed_name_or_with_values_in_the_row():
    nameless = [["", "Stock", "Loans"], ["Opening", "5", "4"], ["", "Stock", "Loans"], ["Opening", "3", "2"]]
    got = _parts(nameless)
    assert len(got) == 1 and any("printed again" in f for f in got[0].flags)              # it keeps its warning
    values = [["Item", "Type A", "Type B", "2031"], ["Depot", "A", "B", "5"], ["Crew", "Type A", "Type B", "7"]]
    assert len(_parts(values)) == 1


def test_a_unit_read_together_with_the_first_value_is_no_heading_row():
    grid = [["", "2031/32", "2030/31"], ["Rent", "5", "4"], ["Note 4 Other income", "", ""], ["", "2031/32", "2030/31"],
            ["Fees", "£000 6,452", "£000 5,965"], ["Grants", "1", "2"]]
    low = _parts(grid)[1]
    assert low.columns == ["2031/32", "2030/31"] and [r.label for r in low.rows] == ["Fees", "Grants"]


# --- a unit printed on its own line above the table -------------------------------------

@pytest.mark.parametrize("line, unit", [
    ("(In Thousands)", "thousands"), ("Amounts in £'000", "£000"), ("(in millions of dollars)", "millions"),
    ("(in millions, except per share amounts)", "millions"), ("£000", "£000"),
    ("Costs rose by £4 million in 2031", None), ("Thousands of visitors came", None), ("%", None), ("Depots", None)])
def test_a_line_that_states_only_a_unit(line, unit):
    assert D.unit_line(line)[0] == unit


def _above(text, gap=20.0, between=False):
    ad = A.NativeTextAdapter()
    lines = [("Statement of Costs", 100), ("For the years 2031 and 2030", 112), (text, 124)]
    words = [A._Seg(t, 200, 380, y, y + 10, 10, line=i) for i, (t, y) in enumerate(lines)]
    top = 134 + gap
    if between:
        words.append(A._Seg("Costs are unaudited", 200, 380, top - 14, top - 4, 10, line=9))
    out = ad._page_blocks(1, words, [], 612, [dict(_table(GRID), bbox=[70, top, 450, top + 60])], "docling x")
    return next(b.table for b in out if b.table)


def test_the_last_title_line_gives_the_unit():
    t = _above("(In Thousands)")
    assert (t.unit, t.unit_raw, t.unit_source) == ("thousands", "Thousands", "line_above")
    assert _above("Costs rose by £4 million").unit is None
    assert _above("(In Thousands)", gap=200.0).unit is None                    # too far away: not this table's
    assert _above("(In Thousands)", gap=40.0, between=True).unit is None       # another line is nearer
