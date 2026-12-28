"""Headings over several columns, and column names carried to the next page (ticketgate/group_heads.py). Made-up tables."""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import docling_tables as DT
from ticketgate import docmodel as D
from ticketgate import group_heads as H


def _cells(raws):
    return [None if r is None else dict(zip(("raw", "kinds", "value"), (r, (["year"] if r.isdigit() and len(r) == 4 else []) + D.parse_number(r)[0], D.parse_number(r)[1]))) for r in raws]


def _line(text, x0, x1, y):
    return {"text": text, "score": 0.99, "box": [x0, y - 5, x1, y + 5]}


def _table(heads, names, rows, lines=(), ranges=(), stage1=None):
    """heads, names: the two header rows as stage 2 read them; stage1: (column names, rows of raw values)."""
    t = {"table_id": 0, "title": None, "unit": {"unit": None, "raw": None, "source": None},
         "decision": {"decision": "d", "triggered": []},
         "stage1": {"reader": "s1", "arithmetic": {"status": "NOT_CHECKABLE"},
                    "rows": [{"label": n, "y": 60 + 20 * i, "reading_by_x": _cells(v)} for i, (n, v) in enumerate(stage1[1])]
                    if stage1 else None},
         "stage2": {"reader": "s2", "rows": [{"label": "", "reading_by_x": _cells(heads)}, {"label": "", "reading_by_x": _cells(names)},
                                             *[{"label": n, "reading_by_x": _cells(v)} for n, v in rows]],
                    "arithmetic": {"status": "NOT_CHECKABLE"}, "unresolved": False, "row_check": []}}
    rb = {"column_x_ranges": [list(r) for r in ranges], "column_header_labels": stage1[0] if stage1 else [], "label_header": None}
    return A.FrozenRunAdapter("unused")._table(1, t, {"rebuild": rb}, {"class": "stage 2 selected", "selected": "stage2"},
                                               None, {"rule": "r"}, list(lines))


BEDS = ["Number", "Share", "Number", "Share"]
WARDS = [("Ash ward", ["12", "40%", "15", "45%"]), ("Elm ward", ["18", "60%", "19", "55%"])]
RIGHT = ["2031 Number", "2031 Share", "2030 Number", "2030 Share"]
X = [(100, 130), (170, 200), (240, 270), (310, 340)]


def _drawn(names, heads, rows, xs=X):
    """heads: (text, middle)."""
    out = [_line(t, m - 10, m + 10, 10) for t, m in heads] + [_line(t, *x, 30) for t, x in zip(names, xs)]
    for i, (n, values) in enumerate(rows):
        out += [_line(n, 0, 60, 60 + 20 * i), *[_line(v, x[1] - 20, x[1], 60 + 20 * i) for v, x in zip(values, xs)]]
    return out


@pytest.mark.parametrize("read", [
    [None, None, "2031", "2030"], [None, "2031", None, "2030"], ["2031", None, None, "2030"], ["2031", "2031", "2031", "2030"],
    ["2031", None, "2030", None]])
@pytest.mark.parametrize("known", ["columns", "print", "nothing"])
def test_each_year_goes_over_its_own_block_of_names(read, known):
    lines = _drawn(BEDS, [("2031", 150), ("2030", 290)], WARDS) if known != "nothing" else []
    r = _table(read, BEDS, WARDS, lines, X if known == "columns" else ()).readings["stage2"]
    assert r.columns == RIGHT and r.headers_complete


def test_a_last_column_is_only_named_after_a_heading_printed_over_it():
    names, rows = [*BEDS, "Change"], [(n, [*v, "3"]) for n, v in WARDS]
    xs = [*X, (380, 410)]
    for middle, last in ((290, "Change"), (325, "2030 Change")):
        t = _table(["2031", None, "2030", None, None], names, rows, _drawn(names, [("2031", 150), ("2030", middle)], rows, xs), xs)
        assert t.readings["stage2"].columns == [*RIGHT, last]
    t = _table(["2031", None, "2030", None, None], names, rows)          # nothing known of the print
    assert t.readings["stage2"].columns == [*RIGHT, "Change"] and any("not certain" in f for f in t.flags)


def test_a_heading_that_cannot_be_placed_is_left_off_and_said():
    names = ["Adults", "Children", "Dogs", "Adults", "Dogs"]             # ferries: no equal blocks, no print to go by
    t = _table(["Summer", None, None, None, "Winter"], names, [("North pier", ["5", "6", "7", "8", "9"])])
    r = t.readings["stage2"]
    assert r.columns == names and not r.headers_complete and any("not certain" in f for f in t.flags)
    page = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason="", coord_space="", size=[500, 500])
    b = D.Block(block_id="b", kind=D.KIND_TABLE, label="table", bbox=[0, 0, 1, 1], order=0, text="", text_norm="",
                provenance=D.PROV_STAGE2, table=t)
    assert all("not certain which columns" in c.text for c in C.table_chunks("t", "p", "d" * 64, SimpleNamespace(document_key="d"), page, b))


def test_headings_that_are_right_stay():
    for heads, names in [(["Plan", None, "Actual"], ["Boys", "Girls", "Girls"]),          # two columns and one
                         (["Day", None, "Night", None], ["Total"] * 4),
                         (["Spring", "Autumn", "Change"], ["Trips", "Trips", "Trips"])]:
        t = _table(heads, names, [("Route 1", [str(i + 1) for i in range(len(names))])])
        want, left = [], None
        for h, n in zip(heads, names):
            left = h or left
            want.append(f"{left} {n}")
        assert t.readings["stage2"].columns == want and not t.flags


def test_stage1_headings_between_two_columns_are_no_columns():
    labels = ["Number", "2031", "Share", "Number", "2030", "Share"]
    xs = [X[0], (140, 160), X[1], X[2], (280, 300), X[3]]
    rows = [(n, [v[0], None, v[1], v[2], None, v[3]]) for n, v in WARDS]
    lines = _drawn(BEDS, [("2031", 150), ("2030", 290)], WARDS)
    r = _table([None, None, "2031", "2030"], BEDS, WARDS, lines, xs, (labels, rows)).readings["stage1"]
    assert r.columns == RIGHT and [[c.raw for c in x.cells] for x in r.rows] == [v for _, v in WARDS]
    # names on the same line as the others are columns whose cells are empty
    level = [_line(l["text"], l["box"][0], l["box"][2], 30) if l["box"][1] < 10 else l for l in lines]
    assert H.between(labels, xs, [{"reading_by_x": _cells(v)} for _, v in rows], level) is None


def test_no_wrong_year_on_drawn_tables():
    rnd = random.Random(7)
    for _ in range(200):
        own = rnd.choice([["Number", "Share"], ["Beds", "Staff", "Cost"], ["Home", "Away"]])
        when = rnd.choice([["2031", "2030"], ["Spring", "Summer", "Autumn"]])
        names, x, xs = own * len(when), 100, []
        for _n in names:
            w = rnd.randint(25, 60)
            xs.append((x, x + w))
            x += w + rnd.randint(15, 80)
        size, side = len(own), rnd.choice(["left", "middle", "right"])
        heads = []
        for g, t in enumerate(when):
            a, b = xs[g * size][0], xs[(g + 1) * size - 1][1]
            heads.append((t, {"left": a + 10, "middle": (a + b) / 2, "right": b - 10}[side]))
        read = [None] * len(names)
        for t, i in zip(when, sorted(rnd.sample(range(len(names)), len(when)))):     # read over any columns at all
            read[i] = t
        rows = [("Row", [str(rnd.randint(10, 99)) for _n in names])]
        r = _table(read, names, rows, _drawn(names, heads, rows, xs), xs).readings["stage2"]
        assert r.columns == [f"{t} {n}" for t in when for n in own]


# -- tables of the text layer ---------------------------------------------------------

def _placed(names, heads, read):
    """heads: (text, column its middle is over); read: the names as the table reader gave them."""
    words, cells = [], [{"r0": 1, "r1": 2, "c0": 0, "c1": 1, "text": "Depots", "header": False, "box": [10, 160, 60, 168]}]
    for text, col, top in [*[(t, c, 100) for t, c in heads], *[(n, k, 120) for k, n in enumerate(names)]]:
        x = 120 + 60 * col - 2 * len(text)
        words.append(A._Seg(text, x, x + 4 * len(text), top, top + 8, 8))
    for k, name in enumerate(read):
        x = 100 + 60 * k
        cells += [{"r0": 0, "r1": 1, "c0": k + 1, "c1": k + 2, "text": name, "header": True, "box": [x, 100, x + 40, 150]},
                  {"r0": 1, "r1": 2, "c0": k + 1, "c1": k + 2, "text": str(11 + k), "header": False, "box": [x, 160, x + 40, 168]}]
    t = {"bbox": [0, 90, 600, 200], "n_rows": 2, "n_cols": len(names) + 1, "caption": None, "cells": cells}
    return DT.to_reading(t, {"Depots", *[str(11 + k) for k in range(len(names))]}, "docling x", None, words, []).columns


def test_text_layer_unit_columns_and_a_last_column():
    assert _placed(["Number", "%"] * 2, [("2031", .5), ("2030", 2.5)], ["2031 Number", "2031 %", "2031 Number", "2030 %"]) == \
        ["2031 Number", "2031 %", "2030 Number", "2030 %"]
    names, read = ["Gross", "Net", "Gross", "Net", "Change"], ["2031 Gross", "2031 Net", "2030 Gross", "2030 Net", "2030 Change"]
    assert _placed(names, [("2031", .5), ("2030", 2.5)], read) == [*read[:4], "Change"]
    assert _placed(names, [("2031", .5), ("2030", 3)], read) == read     # printed over all three


# -- column names of the page before ----------------------------------------------------

def _pages(*tables):
    """Each table: (names, rows, x-ranges, unit)."""
    pages = []
    for p, (names, rows, xs, unit) in enumerate(tables, 1):
        r = D.Reading(name="stage1", reader="r", provenance=D.PROV_STAGE1, columns=list(names), label_header=None,
                      headers_complete=all(names), arithmetic="", column_x=xs,
                      rows=[D.Row(label=x[0], cells=[D.Cell(v, *D.parse_number(v)) for v in x[1:]]) for x in rows])
        t = D.TableData(table_key=f"p{p:04d}-t0", title=None, unit=unit, unit_raw=unit, unit_source=None, primary="stage1",
                        readings={"stage1": r}, selected="stage1", alternate=None, quality_class=D.Q_STAGE1_ONLY)
        b = D.Block(block_id=f"p{p}-t", kind=D.KIND_TABLE, label="table", bbox=[10, 20, 90, 80], order=0, text="", text_norm="",
                    provenance=D.PROV_STAGE1, table=t)
        pages.append(D.Page(physical=p, printed=None, printed_source=None, route="SCANNED", route_reason="", coord_space="",
                            size=[100, 100], blocks=[b]))
    d = D.Document(document_key="d" * 64, source_sha256="d" * 64, adapter="frozen_run", adapter_version="", n_pages=len(pages),
                   pages=pages, binding={})
    A._link_continuations(d.pages)
    A._join_over_pages(d)
    return d


AT, NONE = [[30, 40], [60, 70]], [None, None]
FIRST = (["Beds", "Full"], [("Ash", "12", "40%"), ("Elm", "15", "50%")], AT, "£m")


def test_names_and_unit_are_carried_to_the_next_pages_and_said():
    d = _pages(FIRST, (NONE, [("Oak", "9", "30%")], [[31, 40], [61, 70]], None), (NONE, [("Fir", "8", "20%")], AT, None))
    for b in [b for _, b in d.blocks()][1:]:
        t, r = b.table, b.table.readings["stage1"]
        assert r.columns == ["Beds", "Full"] and t.unit == "£m" and t.names_from == 1
        assert not t.joined and not r.headers_complete and len(r.rows) == 1
    chunks = C.document_chunks("t", "p", "d" * 64, d, SimpleNamespace(count_tokens=lambda t: [1] * len(t)))[0]
    later = [c.text for c in chunks if c.page_physical > 1]
    assert later and all("carried over from page 1" in x for x in later)
    assert not any("carried over" in c.text for c in chunks if c.page_physical == 1)


@pytest.mark.parametrize("second", [
    (NONE, [("Oak", "9", "30%")], [[45, 55], [75, 85]], None),           # other places
    (NONE, [("Oak", "9", "30%")], None, None),                           # places not known
    (NONE, [("Oak", "30%", "9")], AT, None),                             # other kinds of values
    (NONE, [("Oak", "9", "30%")], AT, "£bn"),                            # another unit
    (NONE, [("Oak", "9", "3"), ("Fir", "1", "2"), ("Total", "10", "5")], AT, None),     # complete in itself
    ([None], [("Oak", "9")], AT[:1], None),                              # another number of columns
])
def test_names_are_not_carried_when_something_speaks_against_it(second):
    t = [b.table for _, b in _pages(FIRST, second).blocks()][1]
    assert not any(t.readings["stage1"].columns) and t.names_from is None and t.unit == second[3]


def test_nothing_is_carried_from_a_finished_or_unclear_table():
    low = (NONE, [("Oak", "9", "30%")], AT, None)
    done = (FIRST[0], [*FIRST[1], ("Total", "27", "90%")], AT, "£m")
    for first in (done, (["Beds", "Beds"], FIRST[1], AT, "£m"), (["Beds", None], FIRST[1], AT, "£m")):
        assert not any([b.table for _, b in _pages(first, low).blocks()][1].readings["stage1"].columns)


def test_a_wrapped_name_of_one_column_does_not_stop_the_headings_beside_it():
    names, rows = ["Gross", "Net", "Total", "Total", "Moves", None], [(n, ["1", "2", "3", "4", "5", "6"]) for n, _ in WARDS]
    xs = [(100 + 70 * i, 130 + 70 * i) for i in range(6)]
    lines = [x for x in _drawn(names[:5], [("Spent", 185), ("Plan", 360)], rows, xs)] + [_line("Beds", *xs[5], 0), _line("left", *xs[5], 30)]
    r = _table(["Spent", None, None, None, "Plan", "Beds left"], names, rows, lines, xs).readings["stage2"]
    assert r.columns == ["Spent Gross", "Spent Net", "Spent Total", "Plan Total", "Plan Moves", "Beds left"] and r.headers_complete


def test_names_read_in_part_are_completed_from_the_page_before():
    whole = ["Crew Paid", "Crew Left", "Boats Paid", "Boats Left"]
    at = [[30 * k, 30 * k + 20] for k in range(4)]
    first = (whole, [("Ash", "5", "6", "7", "8"), ("Total", "5", "6", "7", "8")], at, "£m")
    row = [("Oak", "1", "2", "3", "4")]
    for part, want in ((["Paid", "Left", "Boats Paid", "Left"], whole), (["Paid", "Left", "Paid", "Sold"], None),
                       (["Left", "Paid", "Left", "Paid"], None)):
        t = [b.table for _, b in _pages(first, (part, row, [[x + 12, y + 12] for x, y in at], None)).blocks()][1]
        t = t.readings["stage1"]
        assert t.columns == (want or part) and any("read only in part" in f for f in t.flags) == bool(want)
