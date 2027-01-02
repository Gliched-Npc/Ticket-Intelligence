"""Frozen runs: a region holding two tables is split, a table over a page break is joined. Made-up data."""

from collections import Counter
from types import SimpleNamespace

from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate import facts as F
from ticketgate import quality as Q
from ticketgate import verify as V

COLS = ["At 31 May 2031", "At 31 May 2030"]
TOP = [("Gizmo shares", "633", "608"), ("Gizmo bonds held", "469", "592")]


def _reading(rows, cols, name="stage1"):
    r = D.Reading(name=name, reader="r", provenance=D.PROV_STAGE1, columns=list(cols), label_header="In £m",
                  headers_complete=all(cols), arithmetic="",
                  rows=[D.Row(label=x[0], cells=[D.Cell(v, *D.parse_number(v)) for v in x[1:]]) for x in rows])
    r.arithmetic = D.check_total_rows(r)
    return r


def _text(page, n, text, y, label="text"):
    return D.Block(block_id=f"p{page}-x{n}", kind=D.KIND_PARAGRAPH, label=label, bbox=[10, y, 90, y + 5], order=0, text=text,
                   text_norm=text, provenance=D.PROV_OCR)


def _doc(*pages):
    """Each page: (title, columns, rows, text above, text below)."""
    out = []
    for p, (title, cols, rows, above, below) in enumerate(pages, 1):
        t = D.TableData(table_key=f"p{p:04d}-t0", title=title, unit="£m", unit_raw="£m", unit_source="", primary="stage1",
                        readings={"stage1": _reading(rows, cols)}, selected="stage1", alternate=None,
                        quality_class=D.Q_STAGE1_ONLY)
        b = D.Block(block_id=f"p{p}-t", kind=D.KIND_TABLE, label="table", bbox=[10, 20, 90, 80], order=0, text="", text_norm="",
                    provenance=D.PROV_STAGE1, table=t)
        blocks = [*([_text(p, 1, above, 10)] if above else []), b, *([_text(p, 2, below, 85)] if below else []),
                  _text(p, 3, f"{p}", 94, "number"), _text(p, 4, "7 A note about gizmos.", 88, "footnote")]
        out.append(D.Page(physical=p, printed=str(p - 1), printed_source=None, route="SCANNED", route_reason="", coord_space="",
                          size=[100, 100], blocks=blocks))
    d = D.Document(document_key="d" * 64, source_sha256="d" * 64, adapter="frozen_run", adapter_version="", n_pages=len(out),
                   pages=out, binding={})
    A._link_continuations(d.pages)
    A._join_over_pages(d)
    return d


def _page(rows, title=None, cols=COLS, above=None, below=None):
    return title, cols, rows, above, below


def _tables(d):
    return [b.table for _, b in d.blocks() if b.table]


def _chunks(d):
    emb = SimpleNamespace(count_tokens=lambda t: [1] * len(t))
    return [c.to_dict() for c in C.document_chunks("t", "p", "d" * 64, d, emb)[0]]


def _joined(d):
    return [c for c in _chunks(d) if "joined_from" in c["meta"]]


LOW = [("Gizmo cash", "31", "40"), ("Total gizmos", "1,133", "1,240")]


def test_joined_when_the_total_is_the_sum_of_both_pages():
    d = _doc(_page(TOP, "Gizmo risk"), _page(LOW))
    a, b = _tables(d)
    assert b.continuation_of == a.table_key and b.joined.startswith("total checked in 2 of 2")
    assert b.readings["stage1"].arithmetic == "PASS"
    (j,) = _joined(d)
    assert "page 1 (printed 0)" in j["text"] and "page 2 (printed 1)" in j["text"]
    assert all(f"{r[0]}: {r[1]} | {r[2]}" in j["text"] for r in TOP + LOW)
    cs = _chunks(d)                              # the parts and their rows stay, each on its own page
    assert Counter((c["kind"], c["page_physical"]) for c in cs if c["kind"].startswith("table")) == {
        ("table", 1): 2, ("table", 2): 1, ("table_row", 1): 2, ("table_row", 2): 2}


def test_joined_without_a_total_says_so():
    d = _doc(_page(TOP, "Gizmo risk"), _page(LOW[:1]))
    assert _tables(d)[1].joined.startswith("total not checked")
    assert "total not checked" in _joined(d)[0]["text"]


def test_not_joined_when_the_total_is_wrong():
    d = _doc(_page(TOP, "Gizmo risk"), _page([LOW[0], ("Total gizmos", "1,150", "1,240")]))
    t = _tables(d)[1]
    assert t.continuation_of is None and not _joined(d)
    assert any("does not equal the rows of both" in f for f in t.flags)


def test_other_tables_with_the_same_headings_are_not_joined():
    other = [("Widget cash", "3", "4"), ("Widget rent", "5", "6")]
    summed = other + [("Total widgets", "8", "10")]
    for first, second in [
            (_page(TOP), _page(other, title="Widget risk")),                # a title of its own
            (_page(TOP), _page(other, above="Widgets are held for sale.")),     # text between
            (_page(TOP, below="Gizmos end here."), _page(other)),
            (_page(TOP), _page(summed)),                                    # its total is its own
            (_page(TOP + [("Total", "1,102", "1,200")]), _page(other)),     # the first is finished
            (_page(TOP), _page(other, cols=["At 31 May 2031", "At 31 May 2029"]))]:
        d = _doc(first, second)
        assert not _tables(d)[1].joined and not _joined(d)


def test_text_between_leaves_no_hint():
    assert _tables(_doc(_page(TOP), _page(LOW[:1], above="Widgets are held.")))[1].continuation_of is None


def test_three_pages_are_one_table():
    d = _doc(_page(TOP, "Gizmo risk"), _page([("Gizmo loans", "7", "8")]),
             _page([("Gizmo cash", "31", "40"), ("Total", "1,140", "1,248")]))
    assert all(t.joined.startswith("total checked") for t in _tables(d)[1:])
    (j,) = _joined(d)
    assert j["meta"]["joined_from"] == ["p0001-t0", "p0002-t0", "p0003-t0"]


def test_a_later_total_that_leaves_the_first_page_out_undoes_that_join():
    d = _doc(_page(TOP, "Gizmo risk"), _page([("Widget loans", "7", "8")]),
             _page([("Widget cash", "31", "40"), ("Total", "38", "48")]))
    _, b, c = _tables(d)
    assert b.continuation_of is None and any("leaves its rows out" in f for f in b.flags)
    assert c.continuation_of == "p0002-t0" and _joined(d)[0]["meta"]["joined_from"] == ["p0002-t0", "p0003-t0"]


def test_column_names_are_completed_from_the_other_page():
    full = ["2031 Pay", "2030 Pay"]
    d = _doc(_page(TOP, "Gizmo pay", cols=["Pay", "2030 Pay"]), _page(LOW[:1], cols=full))
    assert not _tables(d)[1].joined              # the year is nowhere in the first heading: not the same
    d = _doc(_page(TOP, "Gizmo pay", cols=["Pay", "2030 Pay"]), _page(LOW[:1], cols=full))
    a = _tables(d)[0]
    a.readings["stage1"].label_header = "2031 In £m"
    A._join_over_pages(d)
    assert _tables(d)[1].joined and a.readings["stage1"].columns == full


# -- who uses the joined table ---------------------------------------------------

def _claim(cid, row, col, value):
    return {"citation": cid, "row_label": row, "column_header": col, "period": "", "value": value, "text": value, "quote": ""}


def test_a_claim_citing_the_joined_table_is_checked_against_the_rows_of_its_parts():
    chunks = {c["chunk_id"]: c for c in _chunks(_doc(_page(TOP, "Gizmo risk"), _page(LOW)))}
    j = next(c for c in chunks.values() if "joined_from" in c["meta"])
    ctx = V._Ctx(SimpleNamespace(chunks=chunks, thread=[]), {"C1": j["chunk_id"]}, {"C1"})
    for (row, value, _), page in ((TOP[0], 1), (LOW[1], 2)):
        rec = {"problems": []}
        V._check_cell(_claim("C1", row, COLS[0], value), j, ctx, value, rec)
        assert rec["problems"] == [] and chunks[rec["cell"]["chunk_id"]]["page_physical"] == page
        rec = {"problems": []}
        V._check_page({"value": f"page {page}"}, "C1", ctx, rec)
        assert rec["problems"] == [] and rec["page"]["page_physical"] == page
    rec = {"problems": []}
    V._check_cell(_claim("C1", TOP[0][0], COLS[0], "608"), j, ctx, "608", rec)
    assert rec["problems"]
    rec = {"problems": []}
    V._check_page({"value": "page 9"}, "C1", ctx, rec)
    assert rec["problems"]
    parts = [c for c in chunks.values() if c["kind"].startswith("table") and c is not j]
    assert all(V._same_table(j, c) and V._same_table(parts[0], c) for c in parts)     # never two sources that disagree


def test_the_joined_table_is_offered_once_and_not_checked_twice():
    chunks = _chunks(_doc(_page(TOP, "Gizmo risk"), _page(LOW)))
    by_id = {c["chunk_id"]: c for c in chunks}
    (t,) = F.candidate_tables(list(by_id), by_id)
    assert [r["meta"]["row_label"] for r in t["rows"]] == [r[0] for r in TOP + LOW]
    parts = [{**c, "meta": {k: v for k, v in c["meta"].items() if k != "joined_chunk_id"}} for c in chunks
             if "joined_from" not in c["meta"]]
    assert Q.validate(chunks)["issues"] == Q.validate(parts)["issues"] == []


# -- one region, two tables ---------------------------------------------------------

def _line(y, *words):
    """words: (text, x0, x1)."""
    return [{"text": t, "score": 1.0, "box": [x0, y, x1, y + 10], "words": [
        {"text": w, "box": [x0 + i * (x1 - x0) / len(t.split()), y, x0 + (i + 1) * (x1 - x0) / len(t.split()), y + 10]}
        for i, w in enumerate(t.split())]} for t, x0, x1 in words]


def _cells(raws):
    return [None if r is None else dict(zip(("raw", "kinds", "value"), (r, *D.parse_number(r)))) for r in raws]


HEAD = ("In £m", 0, 20), ("At 31 May 2031", 40, 100), ("At 31 May 2030", 110, 170)
AT = [(40, 60), (80, 100), (110, 130), (150, 170)]
GRADES = [("AAA", "40", "40%", "20", "20%"), ("Not rated", "60", "60%", "80", "80%"), ("Total", "100", "100%", "100", "100%")]
UPPER = [("Cash", "60", "30"), ("Loans", "40", "70"), ("Total", "100", "100")]


def _region(second_head=HEAD, grades=GRADES):
    lines, rows1 = _line(0, *HEAD), []
    for i, (label, a, b) in enumerate(UPPER, 1):
        lines += _line(20 * i, (label, 0, 20), (a, *AT[1]), (b, *AT[3]))
        rows1.append({"label": label, "y": 20 * i + 5, "reading_by_x": _cells([None, a, None, b])})
    lines += _line(100, *second_head)
    for i, (label, *vals) in enumerate(grades, 1):
        lines += _line(100 + 20 * i, (label, 0, 20), *[(v, *x) for v, x in zip(vals, AT)])
        rows1.append({"label": ("In £m At " if i == 1 else "") + label, "y": 105 + 20 * i, "reading_by_x": _cells(vals)})
    # stage 2 lost the last column
    rows2 = [("In £m", *COLS, None), *[(*r, None) for r in UPPER], ("", None, None, None),
             ("In £m", *[w[0] for w in second_head[1:]], None), *[r[:4] for r in grades]]
    t = {"table_id": 0, "title": "Gizmo risk", "unit": {"unit": "£m", "raw": "£m", "source": "table_header"},
         "decision": {"decision": "d", "triggered": []},
         "stage1": {"reader": "s1", "rows": rows1, "arithmetic": {"status": "PARTIAL"}},
         "stage2": {"reader": "s2", "rows": [{"label": r[0], "reading_by_x": _cells(r[1:])} for r in rows2],
                    "arithmetic": {"status": "PARTIAL"}, "unresolved": False, "row_check": []}}
    return t, {"rebuild": {"column_x_ranges": [list(x) for x in AT], "column_header_labels": [], "label_header": None}}, lines


def _split(*a, **kw):
    t, meta, lines = _region(*a, **kw)
    parts = A._split_at_headings(t, meta, lines, [0, 0, 170, 200])
    out = []
    for n, (pt, pm, _, _) in enumerate(parts, 1):
        out.append(A.FrozenRunAdapter("unused")._table(1, pt, pm, {"class": "unresolved: both fail", "selected": None}, None,
                                                       {"rule": "r"}))
        if len(parts) > 1:
            A._choose_part_reading(out[-1], n, len(parts))
    assert sum(len(p[2]) for p in parts) == len(lines)          # every word line is in exactly one part
    return out


def _rows(t):
    return [(r.label, *[c.raw for c in r.cells]) for r in t.readings[t.primary].rows]


def test_split_where_the_headings_are_printed_again():
    up, low = _split()
    assert up.table_key == "p0001-t0" and up.readings[up.primary].columns == COLS and _rows(up) == UPPER
    assert up.quality_class == D.Q_AGREED
    assert low.table_key == "p0001-t0-2" and low.title is None and _rows(low) == GRADES
    assert low.readings[low.primary].columns == [COLS[0], COLS[0] + " (%)", COLS[1], COLS[1] + " (%)"]
    assert low.quality_class == D.Q_STAGE1_SELECTED and set(low.readings) == {"stage1", "stage2"}


def test_columns_that_do_not_add_up_are_flagged_not_trusted():
    low = _split(grades=[*GRADES[:2], ("Total", "130", "100%", "100", "100%")])[1]
    assert low.quality_class == D.Q_FAILED and any("could not be told with certainty" in f for f in low.flags)


def test_other_headings_lower_down_do_not_split():
    assert len(_split(second_head=(("In £m", 0, 20), ("Gross", 40, 100), ("Net", 110, 170)))) == 1


# -- row names and group headings against the printed positions -----------------------

def _stage2(rows, lines, ranges=()):
    """The table built from these stage-2 rows and printed lines."""
    t = {"table_id": 0, "title": None, "unit": {"unit": None, "raw": None, "source": None},
         "decision": {"decision": "d", "triggered": []}, "stage1": {"reader": "s1", "rows": None, "arithmetic": None},
         "stage2": {"reader": "s2", "rows": [{"label": r[0], "reading_by_x": _cells(r[1:])} for r in rows],
                    "arithmetic": {"status": "PARTIAL"}, "unresolved": False, "row_check": []}}
    return A.FrozenRunAdapter("unused")._table(1, t, {"rebuild": {"column_x_ranges": [list(x) for x in ranges]}},
                                               {"class": "stage 2 selected", "selected": "stage2"}, None, {"rule": "r"}, lines)


PLANT = ("Plant", "What it does", "May 2031", "May 2030")
X2, V1, V2 = (60, 150), (200, 220), (240, 260)


def _plants(*rows):
    """Rows of (y, name or None, text or None, value, value); the name and the text may be lists of (line y, text)."""
    lines = _line(0, ("Plant", 0, 30), ("What it does", *X2), ("May 2031", *V1), ("May 2030", *V2))
    for y, name, text, a, b in rows:
        for part, x in ((name, (0, 50)), (text, X2)):
            for py, s in part if isinstance(part, list) else [(y, part)] if part else []:
                lines += _line(py, (s, *x))
        lines += _line(y, (a, *V1), (b, *V2))
    return lines


def test_a_name_read_one_row_too_high_goes_back_to_its_row():
    lines = _plants((20, "North mill", "Grinds.", "7", "8"), (40, None, "Total for mills", "7", "8"),
                    (72, [(66, "Gizmo"), (78, "works")], [(60, "Builds gizmos"), (72, "and widgets"), (84, "all day.")], "1,640", "240"),
                    (100, None, "Total for works", "1,640", "240"))
    t = _stage2([PLANT, ("North mill", "Grinds.", "7", "8"), ("Gizmo works", "Total for mills", "7", "8"),
                 ("", "Builds gizmos and widgets all day.", "1,640", "240"), ("", "Total for works", "1,640", "240")], lines)
    assert _rows(t) == [("North mill", "Grinds.", "7", "8"), ("Total for mills", None, "7", "8"),
                        ("Gizmo works", "Builds gizmos and widgets all day.", "1,640", "240"),
                        ("Total for works", None, "1,640", "240")]
    assert any("Gizmo works" in f for f in t.flags)


def test_a_name_whose_place_is_not_certain_is_left_off_and_said():
    rows = [PLANT, ("Gizmo works", "Total for mills", "7", "8"), ("", "Builds gizmos.", "16", "24")]
    for lines in (_plants((40, None, "Total for mills", "7", "8"), (90, [(65, "Gizmo works")], "Builds gizmos.", "16", "24")),
                  _plants((40, None, "Total for mills", "7", "8"), (90, "Gizmo works", "Builds gizmos.", "1b", "24"))):
        t = _stage2(rows, lines)
        assert _rows(t) == [("Total for mills", None, "7", "8"), ("", "Builds gizmos.", "16", "24")]
        assert any("'Gizmo works'" in f and "not certain" in f for f in t.flags)


def test_names_that_are_right_stay():
    # a name printed on the total row itself, also when it is wrapped
    rows = [PLANT, ("Gizmo works", "Total for mills", "7", "8"), ("", "Builds gizmos.", "16", "24")]
    for name in ("Gizmo works", [(34, "Gizmo"), (46, "works")]):
        t = _stage2(rows, _plants((40, name, "Total for mills", "7", "8"), (90, None, "Builds gizmos.", "16", "24")))
        assert _rows(t) == [tuple(r) for r in rows[1:]] and not t.flags
    rows[1] = ("Total works", *rows[1][1:])
    t = _stage2(rows, _plants((40, "Total works", "Total for mills", "7", "8"), (90, None, "Builds gizmos.", "16", "24")))
    assert _rows(t)[0][0] == "Total works" and not t.flags
    # one name for three rows, printed beside the middle one; a wrapped name on its own row
    rows = [PLANT, ("Gizmo works", "Builds.", "7", "8"), ("", "Paints.", "16", "24"), ("", "Packs.", "3", "4"),
            ("Old mill", "Grinds.", "5", "6")]
    t = _stage2(rows, _plants((40, None, "Builds.", "7", "8"), (60, "Gizmo works", "Paints.", "16", "24"),
                              (80, None, "Packs.", "3", "4"), (110, [(104, "Old"), (116, "mill")], "Grinds.", "5", "6")))
    assert _rows(t) == [tuple(r) for r in rows[1:]] and not t.flags


YEARS = [(100 + 50 * i, 130 + 50 * i) for i in range(6)]


def _grouped(first, *groups, boxes):
    """Six year columns; groups: the header row as read, boxes: where each heading is printed."""
    years = [f"May {2030 + i}" for i in range(6)]
    lines = _line(0, *boxes) + _line(20, ("In £m", 0, 30), *[(y, *x) for y, x in zip(years, YEARS)])
    lines += _line(40, ("Cash", 0, 30), *[(str(i + 1), x[1] - 8, x[1]) for i, x in enumerate(YEARS)])
    return _stage2([("In £m", *groups), ("", *years), ("Cash", *"123456")], lines, YEARS)


def test_a_group_heading_read_over_one_column_too_many_is_put_right():
    t = _grouped("", "Spent", None, None, None, "Plan", None, boxes=[("Spent", 200, 230), ("Plan", 352, 378)])
    assert t.readings["stage2"].columns == [*[f"Spent May {y}" for y in range(2030, 2035)], "Plan May 2035"]
    assert any("group heading" in f for f in t.flags)


def test_a_group_heading_that_fits_no_division_is_left_off():
    t = _grouped("", "Spent", None, None, None, "Plan", None, boxes=[("Spent", 200, 230), ("Plan", 282, 308)])
    names = t.readings["stage2"].columns
    assert names[0] == "May 2030" and names[2] == "Spent May 2032" and names[5] == "May 2035"
    assert any("not certain" in f for f in t.flags)


def test_group_headings_read_right_stay():
    want = [*[f"Spent May {y}" for y in range(2030, 2033)], *[f"Plan May {y}" for y in range(2033, 2036)]]
    for boxes in ([("Spent", 150, 180), ("Plan", 302, 328)],            # printed in the middle
                  [("Spent", 85, 115), ("Plan", 235, 261)],             # at the left edge
                  [("Spent", 200, 230), ("Plan", 354, 380)],            # at the right edge
                  [("Spnt", 200, 230), ("Plan", 352, 378)]):            # one not found in the print: nothing to go by
        t = _grouped("", "Spent", None, None, "Plan", None, None, boxes=boxes)
        assert t.readings["stage2"].columns == want and not t.flags


def test_the_same_group_headings_over_two_years_are_each_checked_in_their_own_place():
    x = [(100 + 50 * i, 130 + 50 * i) for i in range(10)]
    leaf = ["Red", "Blue", "Red", "Blue", "All"] * 2
    lines = _line(0, ("May 2031", 170, 230), ("May 2030", 420, 480))
    lines += _line(20, ("Home", 125, 155), ("Away", 225, 255), ("Home", 375, 405), ("Away", 475, 505))
    lines += _line(40, *[(w, *b) for w, b in zip(leaf, x)]) + _line(60, ("Cash", 0, 30), *[(str(i), *b) for i, b in enumerate(x)])
    up, n = [None] * 4, None
    t = _stage2([("", "May 2031", *up, "May 2030", *up), ("", "Home", n, "Away", n, "All", "Home", n, "Away", n, n),
                 ("", *leaf[:4], n, *leaf), ("Cash", *"0123456789")], lines, x)
    new, old = [[f"May {y} {g}" for g in ("Home Red", "Home Blue", "Away Red", "Away Blue", "All")] for y in (2031, 2030)]
    assert t.readings["stage2"].columns == new + old          # read as "Away All" for the second year


def test_a_note_of_the_table_itself_is_not_text_between():
    def joined(mark, note, label="no_layout_region"):
        cols = [COLS[0] + mark, COLS[1]]
        d = _doc(_page(TOP, "Gizmo risk", cols=cols, below=note), _page(LOW, cols=cols))
        next(b for b in d.pages[0].blocks if b.text == note).label = label
        for t in _tables(d):
            t.continuation_of = t.joined = None
        A._join_over_pages(d)
        return bool(_tables(d)[1].joined)
    assert joined("^17", "17 At the prices of 2031.") and joined("¹⁷", "17 At the prices of 2031.")
    assert joined(" £m^17", "17 At the prices of 2031.")
    assert not joined("^17", "18 At the prices of 2031.")         # another note, or no mark in the table
    assert not joined("", "17 At the prices of 2031.") and not joined("^17", "Gizmos end here.")
    assert not joined(" m^2", "2 Widgets") and not joined(" m²", "2 Widgets")       # a unit
    assert not joined("^17", "17 Widgets", label="paragraph_title")


# -- notes on both parts, and numbers of the region that stand in no row ----------------

def _table_texts(d):
    return [c["text"] for c in _chunks(d) if c["kind"] == "table"]


def test_a_pair_that_may_belong_together_says_so_on_both_parts():
    d = _doc(_page(TOP, "Gizmo risk"), _page(LOW[:1], cols=["At 31 May 2031", "At 31 May 2029"]))
    up, low = _table_texts(d)
    assert "Possibly continued by p0002-t0" in up and "Possibly continues table p0001-t0" in low
    # no headings read, one column less, the same edges
    three = [(*r, "1") for r in TOP]
    d = _doc(_page(three, "Gizmo risk", cols=[*COLS, "Change"]), _page(LOW[:1], cols=[None, None]))
    assert [("Possibly continue" in x) for x in _table_texts(d)] == [True, True]
    # a total that fits neither: one misread digit would do that
    d = _doc(_page(TOP, "Gizmo risk"), _page([LOW[0], ("Total gizmos", "1,150", "1,240")]))
    up, low = _table_texts(d)
    assert "Possibly continued by p0002-t0" in up and "Not joined with p0001-t0" in low


def test_pairs_that_do_not_belong_together_have_no_note():
    for first, second in [(_page(TOP), _page(LOW[:1], above="Widgets are held for sale.", cols=[None])),
                          (_page(TOP), _page([("Widget cash", "3", "4")], title="Widget risk")),
                          (_page([(*r, "1", "2") for r in TOP], cols=[*COLS, "x", "y"]), _page([("Widgets", "3")], cols=[None]))]:
        assert not any("continue" in x or "Not joined" in x for x in _table_texts(_doc(first, second)))


def test_a_number_that_is_only_part_of_another_number_is_still_listed():
    d = _doc(_page(TOP, "Gizmo risk"))
    b = next(b for p in d.pages for b in p.blocks if b.table is not None)
    b.words = ["Gizmo", "7", TOP[0][1]]
    b.table.readings["stage1"].rows[0].label = "Gizmo 147"
    (x,) = _table_texts(d)
    assert "(not placed in rows): 7" in x.split("\n")[-1] and TOP[0][1] not in x.split("\n")[-1]


# --- what a table is called in its chunks -------------------------------------------------------

def _rows_and_tables(d):
    return [c for c in _chunks(d) if c["kind"].startswith("table")]


def test_both_parts_of_a_joined_table_say_its_name_and_where_it_goes_on():
    d = _doc(_page(TOP, "Gizmo risk"), _page(LOW))
    cs = _rows_and_tables(d)
    assert not any("untitled" in c["text"] for c in cs)
    assert all("Table: Gizmo risk (continued from page 1 (printed 0))" in c["text"] for c in cs if c["page_physical"] == 2)
    up = next(c for c in cs if c["kind"] == "table" and c["meta"]["table_key"] == "p0001-t0")
    assert "Continues on page 2 (printed 1), table p0002-t0: the rows here are not the whole table" in up["text"]
    assert [b.title for b in _tables(d)] == ["Gizmo risk", None]          # the printed title stays what it is


def test_an_untitled_table_is_named_by_the_sentence_that_introduces_it():
    def name(text, title=None):
        (c, *_) = [c for c in _rows_and_tables(_doc(_page(TOP, title, above=text))) if c["kind"] == "table"]
        return c["text"].split("\n")[0]
    assert name("Gizmos are held. The table below shows gizmos by kind. It leaves widgets out.") == \
        "Table: The table below shows gizmos by kind. It leaves widgets out."
    assert name("Gizmos are held. Two kinds have been found:") == "Table: Two kinds have been found:"
    assert name("Gizmos are held for sale.") == "Table: untitled"
    assert name("The table above shows widgets.") == "Table: untitled"
    assert name("The table below shows gizmos.", title="Gizmo risk") == "Table: Gizmo risk"
    assert name("The table below " + "shows gizmos and " * 60 + "more.") == "Table: untitled"


def test_an_untitled_table_right_under_another_says_so_and_no_more():
    def names(rows, title="Gizmo risk"):
        d = _doc(_page(TOP + [("Total gizmos", "1,102", "1,200")], title))
        b = next(b for _, b in d.blocks() if b.table)
        t = D.TableData(table_key="p0001-t0-2", title=None, unit="£m", unit_raw="£m", unit_source="", primary="stage1",
                        readings={"stage1": _reading(rows, COLS)}, selected="stage1", alternate=None, quality_class=D.Q_STAGE1_ONLY)
        d.pages[0].blocks.insert(1, D.Block(block_id="p1-u", kind=D.KIND_TABLE, label="table", bbox=[10, 80, 90, 84], order=0, text="",
                                            text_norm="", provenance=D.PROV_STAGE1, table=t))
        return C.table_names(d)[0]["p0001-t0-2"]
    assert names([("AAA", "1,000", "1,100"), ("B", "102", "100"), ("Total gizmos", "1,102", "1,200")]) == \
        'untitled, printed directly below the table "Gizmo risk" and with the same total (Total gizmos: 1,102)'
    assert names([("Widgets", "3", "4")]) == 'untitled, printed directly below the table "Gizmo risk"'
    assert names([("Widgets", "3", "4")], title=None) == "untitled"


def test_a_row_says_which_columns_are_printed_as_a_dash():
    (_, row, other) = _rows_and_tables(_doc(_page([("Gizmo cash", "31", "–"), ("Gizmo rent", "3", "4")], "Gizmo risk")))
    assert row["text"].endswith("Printed as a dash, no amount: At 31 May 2030") and "dash" not in other["text"]


def test_two_readings_with_the_same_values_are_not_called_different():
    def text(rows, quality=D.Q_AGREED):
        d = _doc(_page(TOP, "Gizmo risk"))
        (t,) = _tables(d)
        t.readings["stage2"], t.selected, t.alternate, t.quality_class = _reading(rows, COLS, "stage2"), None, "stage2", quality
        return next(c["text"] for c in _rows_and_tables(d) if c["kind"] == "table")
    assert "both readings hold the same values" in text(TOP)
    for t in (text([TOP[0], ("Gizmo bonds held", "469", "529")]), text(TOP[:1]), text(TOP, D.Q_UNRESOLVED)):
        assert "readings disagree or both fail" in t


def test_a_dash_read_as_the_chinese_one_is_a_dash_unless_the_table_is_chinese():
    line = lambda *w: [{"text": " ".join(w)}]
    assert A._table_words(line("Gizmos", "\u4e00", "31")) == ["Gizmos", "-", "31"]
    assert A._table_words(line("\u5229\u6da6", "\u4e00", "31")) == ["\u5229\u6da6", "\u4e00", "31"]


def test_a_table_by_credit_rating_says_what_its_rows_are():
    def said(*labels):
        rows = [(x, "3", "4") for x in labels]
        return ["Breakdown by credit rating" in c["text"] for c in _rows_and_tables(_doc(_page(rows)))]
    assert all(said("AAA", "AA+", "A", "BBB and below", "Not rated"))
    assert all(said("Aaa", "Aa1", "Baa2", "Caa or lower"))
    for other in (("A", "B", "C", "D"), ("AAA", "Batteries", "B", "C"), ("Gizmos", "Widgets")):       # answers, battery sizes, things
        assert not any(said(*other))
