"""Row names of frozen-run tables against the printed words (ticketgate/row_names.py), on made-up pages."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate import row_names as N


def _ln(text, x0, x1, y, h=20):
    return {"text": text, "score": 0.99, "box": [float(x0), y - h / 2, float(x1), y + h / 2]}


def _cells(raws):
    return [None if r is None else {"raw": r, **dict(zip(("kinds", "value"), D.parse_number(r) if r else (["unread_mark"], None)))}
            for r in raws]


def _table(rows1, ranges, columns, lines, rows2=(), matrix=None, header_rows=1):
    """rows1: (y, label, raw values); a raw value "" is a mark the reader could not read."""
    t = {"table_id": 0, "title": None, "unit": {"unit": None, "raw": None, "source": None},
         "decision": {"decision": "d", "triggered": []},
         "stage1": {"reader": "s1", "arithmetic": {"status": "NOT_CHECKABLE"},
                    "rows": [{"label": n, "y": y, "reading_by_x": _cells(v), "unread_marks": {
                        str(k): {} for k, x in enumerate(v) if x == ""}} for y, n, v in rows1]},
         "stage2": {"reader": "s2", "rows": [{"label": r[0], "reading_by_x": _cells(r[1:])} for r in rows2],
                    "arithmetic": {"status": "NOT_CHECKABLE"}, "unresolved": not rows2, "row_check": [],
                    "header_rows": header_rows}}
    return A.FrozenRunAdapter("unused")._table(
        1, t, {"rebuild": {"column_x_ranges": [list(r) for r in ranges], "column_header_labels": columns, "label_header": ""}},
        {"class": "unresolved: both fail", "selected": None}, None, {"rule": "r"}, lines, matrix)


def _rows(t, name="stage1"):
    return [(r.label, *[c.raw for c in r.cells]) for r in t.readings[name].rows]


# -- a hospital: list dashes before the names look like a column ---------------------

WARD = [("Beds at start", "120", "110"), ("- moved in", "14", "9"), ("- closed", "(6)", "(2)"), ("Beds at end", "128", "117")]


def _ward(rows2=()):
    lines = [_ln("Number of beds", 100, 260, 100), _ln("2031", 400, 440, 100), _ln("2030", 500, 540, 100)]
    rows = []
    for i, (name, a, b) in enumerate(WARD):
        y = 140 + 40 * i
        lines += [_ln(name, 100, 300, y), _ln(a, 400, 440, y), _ln(b, 500, 540, y)]
        rows.append((y, "", ["-" if name[0] == "-" else "", a, b]))
    lines.append(_ln("Day beds are not counted", 100, 330, 200))       # printed between two rows
    return _table(rows, [(102, 130), (400, 440), (500, 540)], ["Number of beds", "2031", "2030"], lines, rows2)


def test_names_taken_for_marks_go_back_to_their_rows():
    r = (t := _ward()).readings["stage1"]
    assert _rows(t) == WARD and r.columns == ["2031", "2030"] and r.label_header == "Number of beds"
    assert not any("unread_marks" in x.flags for x in r.rows)
    assert "printed beside no single row, not placed: Day beds are not counted" in r.flags
    assert t.quality_class == D.Q_FAILED                                # names alone prove nothing about the values


def test_an_empty_second_reading_is_never_shown_first():
    t = _ward()
    assert t.primary == "stage1" and t.alternate is None and "stage2: read again, no table came back" in t.flags
    assert _ward([("Beds at start", "120", "110")]).primary == "stage2"


# -- a shipping firm: coloured cells, a berth named once for several rows ------------

ROWS = [("12", "North quay", "Cranes", "30", "20"), ("12", "North quay", "Tugs", "(5)", "(4)"), ("15", "Dry dock", "Cranes", "8", "9")]
MATRIX = {"key": [], "bbox": [600, 120, 900, 260], "rows": [{"row": list(r), "cells": [["Q1", "Hired"]]} for r in ROWS]}


def _quay(matrix=MATRIX, total=("33", "25"), sums=(("Cranes (Note 7)", "38", "29"), ("Tugs (Note 9)", "(5)", "(4)"))):
    lines = [_ln("Berth", 20, 70, 100), _ln("Place", 110, 170, 100), _ln("Plant", 220, 280, 100),
             _ln("Cost 2031", 400, 440, 100), _ln("Cost 2030", 500, 540, 100),
             _ln("12", 30, 50, 160), _ln("North quay", 100, 190, 160), _ln("15", 30, 50, 220), _ln("Dry dock", 100, 190, 220)]
    rows = []
    for y, (name, a, b), left in [(140, ROWS[0][2:], ["12", "", ""]), (180, ROWS[1][2:], [None, "", ""]), (220, ROWS[2][2:], ["15", "", ""]),
                                  *((260 + 40 * i, s, [None, None, ""]) for i, s in enumerate([*sums, ("Total", *total)]))]:
        lines += [_ln(name, 220, 330 if "Note" in name else 280, y), _ln(a, 400, 440, y), _ln(b, 500, 540, y)]
        rows.append((y, "", [*left, a, b]))
    return _table(rows, [(30, 50), (110, 180), (225, 275), (400, 440), (500, 540)], ["", "", "", "Cost 2031", "Cost 2030"], lines, (), matrix)


def test_the_colour_reading_names_rows_that_share_a_name_and_confirms_the_table():
    t = _quay()
    assert _rows(t)[:3] == [(" / ".join(r[:3]), *r[3:]) for r in ROWS]
    assert [r[0] for r in _rows(t)[3:]] == ["Cranes (Note 7)", "Tugs (Note 9)", "Total"]
    assert t.readings["stage1"].label_header == "Berth / Place / Plant"
    assert (t.selected, t.quality_class) == ("stage1", D.Q_STAGE1_SELECTED)
    assert any("in 3 rows; the other 3 rows have no coloured cells and one reading only" in f for f in t.flags)


def test_a_printed_total_that_does_not_fit_is_named():
    t = _quay(total=("33", "26.9"))
    assert "total row 'Total' does not add up under 'Cost 2030'" in t.flags and not any("2031" in f for f in t.flags)


def test_a_colour_reading_with_another_value_confirms_nothing():
    other = {**MATRIX, "rows": [*MATRIX["rows"][:2], {"row": ["15", "Dry dock", "Cranes", "8", "90"], "cells": []}]}
    for m in (None, other):
        t = _quay(matrix=m)
        assert t.quality_class == D.Q_FAILED and not any("agrees" in f for f in t.flags)
    t = _quay(matrix=None)               # without it a shared name is not guessed; the number the reader had in the row stays
    assert [r[0] for r in _rows(t)[:3]] == ["12 / Cranes", "Tugs", "15 / Dry dock / Cranes"]
    assert any(f.endswith("not placed: 12; North quay") for f in t.readings["stage1"].flags)


def test_a_table_with_names_or_with_real_first_values_is_left_alone():
    lines = [_ln("Ferry", 100, 150, 140), _ln("7", 200, 220, 140), _ln("new", 300, 340, 140), _ln("9", 400, 420, 140),
             _ln("Barge", 100, 150, 180), _ln("8", 200, 220, 180), _ln("old", 300, 340, 180), _ln("6", 400, 420, 180)]
    named = [{"label": n, "y": y, "reading_by_x": _cells(["7", "", "9"])} for n, y in (("Ferry", 140), ("Barge", 180))]
    assert N.place_names(named, [(200, 220), (300, 340), (400, 420)], lines) is None
    bare = [{"label": "", "y": y, "reading_by_x": _cells(v)} for y, v in ((140, ["7", "9"]), (180, ["8", "6"]))]
    assert N.place_names(bare, [(200, 220), (400, 420)], lines) is None      # no words run across a column


# -- names shifted against their numbers -----------------------------------------------

STAFF = [("Nurses", "40", "38"), ("Doctors", "12", "11"), ("Porters", "9", "7"), ("Cooks", "5", "4")]


def _flags(names, rows=STAFF, printed=None):
    lines = [l for i, (_, a, b) in enumerate(rows) for l in (_ln(a, 400, 440, 140 + 40 * i), _ln(b, 500, 540, 140 + 40 * i))]
    lines += printed or [_ln(r[0], 100, 200, 140 + 40 * i) for i, r in enumerate(rows)]
    return N.names_elsewhere([{"label": n, "reading_by_x": _cells(r[1:])} for n, r in zip(names, rows)], lines)


def test_names_read_one_row_off_are_flagged():
    (a, *more) = _flags(["Doctors", "Porters", "Cooks", "Nurses"])
    assert "'Doctors' is printed beside the values of the row read as 'Porters'" in a and len(more) == 3


@pytest.mark.parametrize("names, printed", [
    ([r[0] for r in STAFF], None),
    (["Clinical", "", "Porters", "Cooks"], [_ln("Clinical", 100, 200, 160)]),              # one name between its two rows
    (["Clinical", "", "", "Cooks"], [_ln("Clinical", 100, 200, 180), _ln("Cooks", 100, 200, 260)]),   # on the middle one of three
    (["Nurses", "Doctors", "Night porters", "Cooks"], [_ln("Night", 100, 200, 210), _ln("porters", 100, 200, 230)]),   # on two lines
])
def test_right_names_are_not_flagged(names, printed):
    assert _flags(names, printed=printed) == []


def test_no_verdict_when_a_value_is_not_in_the_print():
    rows = [*STAFF[:3], ("Cooks", "5", "41")]
    lines = [_ln(r[0], 100, 200, 140 + 40 * i) for i, r in enumerate(STAFF)] + [
        _ln(x, 400 + 100 * k, 440 + 100 * k, 140 + 40 * i) for i, r in enumerate(STAFF) for k, x in enumerate(r[1:])]
    assert N.names_elsewhere([{"label": n, "reading_by_x": _cells(r[1:])}
                              for n, r in zip(["Doctors", "Porters", "Cooks", "Nurses"], rows)], lines) == []


def test_the_points_of_a_list_are_no_column_names():
    t = _table([], [], [], [], [("Members", "Areas of focus"), ("• Secretary", "• Planning"), ("• Directors", "• Pay"), ("• Clerks", None)])
    assert t.readings["stage2"].columns == ["Areas of focus"]
    assert _rows(t, "stage2") == [("• Secretary", "• Planning"), ("• Directors", "• Pay"), ("• Clerks", None)]


def test_a_row_name_that_lost_a_letter_is_the_printed_one():
    row = lambda name: {"label": name, "reading_by_x": []}
    line = lambda text, sure=True: {"text": text, "score": 0.99, "box": [0, 0, 9, 9], **({"spelled": True} if sure else {})}
    rows = [row("UK Investments Limited"), row("UK Government Investments Limited")]
    page = [line("IUK Investments Limited"), line("UK Government"), line("Investments Limited")]
    got, flags = N.as_printed(rows, page)
    assert [r["label"] for r in got] == ["IUK Investments Limited", "UK Government Investments Limited"] and len(flags) == 1
    assert N.as_printed(rows, [line("IUK Investments Limited", False)] + page[1:]) == (rows, [])          # its letters are not confirmed
    assert N.as_printed([row("Note 11")], [line("Note 12")]) == ([row("Note 11")], [])                  # a number is no slip
    assert N.as_printed([row("Bond A"), row("Bond B")], [line("Bond A"), line("Bond B")])[1] == []


def test_column_names_below_the_title_row_of_a_table_are_column_names():
    t = _table([], [], [], [], [("Liabilities", None, None), ("Description", "In the estimate", "In the accounts"), ("Guarantee", "Yes", "Yes"), ("Indemnity", "Yes", "No")])
    assert t.readings["stage2"].columns == ["In the estimate", "In the accounts"]
    assert _rows(t, "stage2") == [("Liabilities", None, None), ("Guarantee", "Yes", "Yes"), ("Indemnity", "Yes", "No")]
    t = _table([], [], [], [], [("Group A", None, None), ("Guarantee", "Yes", "No"), ("Indemnity", "Yes", "No")])
    assert _rows(t, "stage2")[0][0] == "Group A"


def test_a_diagram_drawn_as_a_table_keeps_every_line_as_printed():
    levels = [("Board led", "Main Committee", "Main Committee"), ("Staff led", "Working Group", None), ("Working level", "Group A", "Group B")]
    r = (t := _table([], [], [], [], levels, header_rows=0)).readings["stage2"]
    assert D.AS_LINES in r.flags and r.columns == [None, None] and _rows(t, "stage2") == levels
    for rows, n in ((levels, 1), ([("Item", "Cost", "Cost"), ("Rail", "5", "6"), ("Road", "7", "8")], 0),
                    ([("Member", "Role", "Term"), ("Ann", "Chair", "Open"), ("Bob", "Clerk", "Open")], 0)):
        r = _table([], [], [], [], rows, header_rows=n).readings["stage2"]
        assert D.AS_LINES not in r.flags and r.columns == list(rows[0][1:])


def test_every_lone_dash_has_one_sign_and_a_text_with_a_dash_stays():
    c = lambda raw, *kinds: {"raw": raw, "kinds": list(kinds), "value": None}
    row = {"label": "Rail", "blank": [4], "reading_by_x": [c("一", "dash_empty"), c("", "dash_mark"), c("Chair – until 2031", "text", "dash_empty", "text", "year"), c("nil", "dash_empty"), None, None]}
    r = A._row(row, 6, stage=2)
    assert [x.raw for x in r.cells] == ["-", "-", "Chair – until 2031", "nil", None, None]
    assert [C._cell_text(x) for x in r.cells[4:]] == ["[blank on the page]", "[no value read]"]


def test_plain_slips():
    assert A._plain_slips("IIl-health, HM Revenue& Customs") == "Ill-health, HM Revenue & Customs"
    assert A._plain_slips("Tonnes CO{2} e") == "Tonnes CO2e" and A._plain_slips(r"travel\(^{3,4}\)") == "travel³,⁴"
    assert A._plain_slips("schemes⁵⁹,£7.7m; (the Fund).The fee; NWF⁹³are") == "schemes⁵⁹, £7.7m; (the Fund). The fee; NWF⁹³ are"
    assert A._plain_slips("10 m² of roof, CO²e, £5,£6, f(x).y") == "10 m² of roof, CO²e, £5,£6, f(x).y"
    assert A._plain_slips(". Fees rose") == "• Fees rose" and A._plain_slips(".5 of it. Fees") == ".5 of it. Fees"
    assert A._plain_slips("World War II led R&D in Part III") == "World War II led R&D in Part III"


def _block(kind, text, x, y, label="text", h=20):
    n = text.count("\n") + 1
    return D.Block(block_id=f"b{x}-{y}", kind=kind, label=label, bbox=[x, y, x + 200, y + h * n], order=0, text=text, text_norm=text, provenance=D.PROV_OCR, words=[])


def test_a_heading_cut_after_a_joining_word_gets_its_second_line():
    head, body = _block(D.KIND_HEADING, "Hiring and", 100, 100, "paragraph_title"), _block(D.KIND_PARAGRAPH, "We hired nine people.\nAll of them stayed.", 100, 160)
    got = A._whole_headings([head, _block(D.KIND_PARAGRAPH, "Growing the team", 100, 122), body])
    assert [(b.kind, b.text) for b in got] == [(D.KIND_HEADING, "Hiring and\nGrowing the team"), (body.kind, body.text)]
    same = [head, body]                                        # sentences are no second line
    assert A._whole_headings(same) == same


def test_numbered_names_printed_alike_are_all_headings_and_a_plain_list_is_not():
    text = lambda x: _block(D.KIND_PARAGRAPH, "She has led the office\nsince the spring of 2030.", x, 200)
    one, two, three = (_block(D.KIND_PARAGRAPH, f"{n}. {who}\nOffice head", 300 * n, 100) for n, who in ((1, "Ann Lee"), (2, "Bo Dahl"), (3, "Cy Fox")))
    kinds = lambda bs: [b.kind == D.KIND_HEADING for b in A._whole_headings(bs)]
    assert kinds([one, text(300), replace(two, kind=D.KIND_HEADING, label="paragraph_title"), text(600), three, text(900)]) == [True, False] * 3
    assert kinds([one, text(300), two, text(600), three, text(900)]) == [True, False] * 3
    assert kinds([one, text(300), two, text(600)]) == [False] * 4               # two alone may be anything
    assert kinds([one, two, three, text(900)]) == [False] * 4                    # a list


def test_a_line_put_right_has_its_words_put_right_too():
    line = {"text": "IIl-health (the Fund).The fee", "box": [0, 0, 9, 9], "words": [{"text": w, "box": [0, 0, 9, 9]} for w in ("IIl-health", " ", "(the", " ", "Fund).The", " ", "fee")]}
    got = A._without_slips(line)
    assert all(w["text"] in got["text"] for w in got["words"]) and got["text"] == "Ill-health (the Fund). The fee"
    assert line["words"][0]["text"] == "IIl-health"


# -- group headings, a title in the header, all columns of a colour reading ------------

def test_headings_beside_and_above_runs_of_rows():
    t = _quay()
    lines = [_ln("Fleet totals", 100, 200, 300), _ln("Not in the books", 20, 330, 420),
             *(x for y, n, v in ((460, "Tugs (Note 20)", "7"), (500, "Nets (Note 21)", "9")) for x in (_ln(n, 220, 330, y), _ln(v, 400, 440, y)))]
    ys, own = [140, 180, 220, 260, 300, 340, 460, 500], [None] * 3 + [[_ln("x", 220, 330, y)] for y in (260, 300, 340, 460, 500)]
    got = N._group_rows(ys, own, lines[:2], 10)
    assert {i: l["text"] for i, l in got.items()} == {3: "Fleet totals", 4: "Fleet totals", 5: "Fleet totals",
                                                      6: "Not in the books", 7: "Not in the books"}
    assert N._group_rows(ys, own, [_ln("Fleet totals", 100, 200, 280), lines[1]], 10).keys() == {6, 7}      # not in the middle of its rows
    assert t.title is None


def test_the_rows_of_a_wrong_total_stay_open_and_the_others_do_not():
    t = _quay(total=("33", "26.9"))
    r = t.readings["stage1"]
    assert (t.selected, t.quality_class) == ("stage1", D.Q_STAGE1_SELECTED) and D.TOTAL_OFF in t.flags
    assert [D.IN_FAILED_SUM in x.flags for x in r.rows] == [False] * 3 + [True] * 3


YEARS = {"key": [], "bbox": [400, 150, 700, 300], "rows": [
    {"row": ["Tugs", "5"], "cells": [["2031", "Hired"], ["2032", "Hired"]]},
    {"row": ["Cranes", "8"], "cells": [["2031", "Owned"], ["2032", "Owned"], ["2033", "Owned"], ["2040", "Owned"]]}]}


def _heads(*names, over=True):
    return [_ln("Expected use of the plant", 400, 620, 70)] * over + [_ln(n, 400 + 40 * i, 430 + 40 * i, 110) for i, n in enumerate(names)]


def test_every_printed_column_is_known_with_the_years_an_arrow_stands_for():
    got = N.matrix_columns(YEARS, _heads("2031", "2032", "2033", "2034", "→", "2040"))
    assert got == {"columns": [{"name": "2031"}, {"name": "2032"}, {"name": "2033"}, {"name": "2034"}, {"name": "2040", "since": "2035"}],
                   "over": "Expected use of the plant"}
    m = {**YEARS, **got}
    assert C.matrix_says(m, m["rows"][0]) == "Expected use of the plant: 2031 to 2032 = Hired; blank (no colour): 2033 to 2040"
    assert C.matrix_says(m, m["rows"][1]) == "Expected use of the plant: 2031 to 2033, 2035 to 2040 = Owned; blank (no colour): 2034"
    assert C.matrix_says(YEARS, m["rows"][0]) is None


def test_nothing_is_said_of_blanks_when_a_heading_was_not_read():
    lines = _heads("2031", "2032", "2033", "2034", "2035", "2036", "2040")
    assert N.matrix_columns(YEARS, lines) is not None
    assert N.matrix_columns(YEARS, [l for l in lines if l["text"] != "2035"]) is None        # a gap in the row of headings
    assert N.matrix_columns(YEARS, [l for l in lines if l["text"] != "2032"]) is None        # a coloured column without its heading
    assert N.matrix_columns(YEARS, _heads("2031", "2032", "2033", "→", "Later", "2040")) is None
