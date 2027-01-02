"""The table arithmetic check leaves percentage/ratio columns out.

A total row's "Change %" is not the sum of the rows' changes, so including it
marked correct tables as failed (5d problem 2, limitations #2). Both copies of
the check are tested: the extraction code (`extraction/tables_rebuild.py`,
scanned PDFs) and the text-layer check (`ticketgate/docmodel.py`). A wrong
total in an ordinary column must still fail, and no value is ever changed.
"""

from __future__ import annotations

import copy
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extraction"))

import tables_rebuild as T  # noqa: E402

from ticketgate import docmodel as D  # noqa: E402


def _cell(text):
    if text is None:
        return None
    kind, value, dec = T.classify(text)
    return {"raw": text, "kinds": [kind], "value": value, "dec": dec, "stacked": []}


def _rows(table):
    return [{"label": label, "reading_by_x": [_cell(t) for t in cells]} for label, cells in table]


PASSENGERS = [  # label, [2031, 2032, Change %]; 10.0 + 5.0 != 6.7: the % column does not add up
    ("Route A", ["100", "110", "10.0%"]),
    ("Route B", ["200", "210", "5.0%"]),
    ("Total", ["300", "320", "6.7%"]),
]


@pytest.mark.parametrize("header", ["Change %", "% change", "Change (per cent)", "Percentage", "percent"])
def test_percentage_column_by_header_is_left_out(header):
    a = T.arithmetic(_rows(PASSENGERS), ["2031", "2032", header])
    assert a["status"] == "PASS", a
    assert a["ratio_columns_skipped"] == [2]
    assert {c["col"] for c in a["checks"]} == {0, 1}


def test_percentage_column_by_values_is_left_out_when_header_is_unknown():
    a = T.arithmetic(_rows(PASSENGERS), ["2031", "2032", None])
    assert a["status"] == "PASS" and a["ratio_columns_skipped"] == [2]


def test_before_the_fix_this_table_failed():
    """The bug, reproduced: with the % column counted, 2.5 - 1.9 != 0.6."""
    rows = _rows([(l, c[:2] + [c[2].rstrip("%")]) for l, c in PASSENGERS])   # % sign lost, header unknown
    a = T.arithmetic(rows, ["2031", "2032", None])
    assert a["status"] == "FAIL" and a["ratio_columns_skipped"] == []


def test_a_wrong_total_in_an_ordinary_column_still_fails():
    bad = copy.deepcopy(PASSENGERS)
    bad[2] = ("Total", ["300", "330", "6.7%"])                          # 110 + 210 != 330
    a = T.arithmetic(_rows(bad), ["2031", "2032", "Change %"])
    assert a["status"] == "FAIL"
    failing = [c for c in a["checks"] if not c["pass"]]
    assert [(c["col"], c["total"]) for c in failing] == [(1, 330.0)]
    assert failing[0]["annotation"]["note"] == "annotation only; printed values unchanged"


def test_a_column_with_only_some_percent_values_is_still_checked():
    mixed = [("A", ["10", "5%"]), ("B", ["20", "7"]), ("Total", ["30", "20"])]
    a = T.arithmetic(_rows(mixed), ["x", "y"])
    assert a["ratio_columns_skipped"] == [] and a["status"] == "FAIL"   # 5 + 7 != 20: a real failure


def test_row_across_total_column_ignores_a_percentage_column():
    table = [("Cost", ["100", "50", "20%", "150"]), ("Staff", ["40", "10", "5%", "50"])]
    a = T.arithmetic(_rows(table), ["Q1", "Q2", "Share %", "Total"])
    across = [c for c in a["checks"] if c["method"] == "row_across"]
    assert across and all(c["pass"] for c in across)
    assert all([r, 2] not in c["addend_cells"] for c in across for r in (0, 1))


def test_no_value_is_changed():
    rows = _rows(PASSENGERS)
    before = copy.deepcopy(rows)
    T.arithmetic(rows, ["2031", "2032", "Change %"])
    assert rows == before


# --- the text-layer copy of the check (ticketgate/docmodel.py) ---------------------

def _reading(table, columns):
    rows = [D.Row(label=l, cells=[D.Cell(raw=t, kinds=["number"], value=T.classify(t)[1]) for t in cells])
            for l, cells in table]
    return D.Reading(name="text_layer", reader="t", provenance="t", columns=columns, label_header=None,
                     headers_complete=True, rows=rows, arithmetic="NOT_CHECKABLE")


@pytest.mark.parametrize("columns", [["2031", "2032", "Change %"], ["2031", "2032", None]])
def test_text_layer_check_leaves_percentage_columns_out(columns):
    r = _reading(PASSENGERS, columns)
    assert D.ratio_columns(r) == {2}
    assert D.check_total_rows(r) == "PASS"


def test_text_layer_check_still_fails_a_wrong_total():
    bad = copy.deepcopy(PASSENGERS)
    bad[2] = ("Total", ["300", "330", "6.7%"])
    assert D.check_total_rows(_reading(bad, ["2031", "2032", "Change %"])) == "FAIL"


def test_ferry_change_percent_table_is_no_longer_failed():
    """The case where the bug was found (5d): the ferry report's passenger table
    has a 'Change %' column; every value is right, so it must not be 'failed'."""
    import make_fixtures as F
    from ticketgate import adapters as A
    doc = A.NativeTextAdapter().build(F.ferry_report_pdf())
    tables = [b.table for p in doc.pages for b in p.blocks if b.table is not None]
    pct = [t for t in tables if any("Change %" in (c or "") for r in t.readings.values() for c in r.columns)]
    assert pct, "fixture changed: no 'Change %' table"
    for t in pct:
        assert t.quality_class != "failed"
        assert all(r.arithmetic == "PASS" for r in t.readings.values())


# --- "Of which" rows are part of the row above, not addends (task 7 review fixes) -----

SPEND = [  # the real page-31 layout: Pay, its "of which" line, Non-Pay, total
    ("Spend: Pay", ["202", "393"]),
    ("Of which for Chair", ["9", "74"]),
    ("Non-Pay", ["1", "2"]),
    ("Total spend:", ["203", "395"]),
]


@pytest.mark.parametrize("sub", ["Of which for Chair", "of which: staff", "Of whom contractors",
                                 "Including agency staff", "Includes VAT", "incl. bonuses"])
def test_of_which_rows_are_not_addends(sub):
    rows = copy.deepcopy(SPEND)
    rows[1] = (sub, rows[1][1])
    a = T.arithmetic(_rows(rows), ["Q3", "Q4"])
    assert a["status"] == "PASS", a
    assert all([1, c] not in [x[:2] for x in chk["addend_cells"]] for chk in a["checks"] for c in (0, 1))


def test_a_merged_label_that_ends_in_of_which_still_counts():
    """'Non-Pay Of which for Chair' is the Non-Pay row with its sub-line merged in;
    its numbers are Non-Pay's and must stay in the sum."""
    rows = [("Spend: Pay", ["202"]), ("Non-Pay Of which for Chair", ["1"]), ("Total spend:", ["203"])]
    assert T.arithmetic(_rows(rows), ["Q3"])["status"] == "PASS"


def test_a_wrong_total_still_fails_with_of_which_rows_present():
    rows = copy.deepcopy(SPEND)
    rows[3] = ("Total spend:", ["213", "395"])                      # 202 + 1 != 213
    a = T.arithmetic(_rows(rows), ["Q3", "Q4"])
    assert a["status"] == "FAIL" and [(c["col"], c["total"]) for c in a["checks"] if not c["pass"]] == [(0, 213.0)]


def test_text_layer_check_skips_of_which_rows():
    assert D.check_total_rows(_reading(SPEND, ["Q3", "Q4"])) == "PASS"
    bad = copy.deepcopy(SPEND)
    bad[3] = ("Total spend:", ["213", "385"])
    assert D.check_total_rows(_reading(bad, ["Q3", "Q4"])) == "FAIL"


# --- nested headers go to the structure reader, not guessed from positions ----------

def _tb(labels, spanning=()):
    return {"rows": [], "header_columns_total": len(labels) + 1, "table_model_columns": None,
            "columns_from_x_total": len(labels) + 1, "arithmetic": {"status": "PASS", "n_pass": 1, "n_counted": 1},
            "min_line_score": 0.99, "unread_marks_total": 0, "glued_numbers_split": [], "unparsed_value_tokens": [],
            "column_header_labels": list(labels), "header_spanning_labels": list(spanning)}


def test_a_flat_header_triggers_no_rule_but_is_read_again():
    e = T.escalation(_tb(["2031-32", "2030-31"]), 0.5)
    assert e["stage2"] is True and "header_hierarchy" not in e["triggered"]


@pytest.mark.parametrize("labels,spanning", [
    (["Voted", "Non-Voted", "Total", "Voted", "Non-Voted", "Total"], []),   # leaves repeat under two groups
    (["Departmental Group", "departmental  group"], []),                   # same label, spacing/case aside
    (["Voted", "Total"], ["Outturn"]),                                     # a header over two columns
])
def test_nested_headers_go_to_stage_2(labels, spanning):
    e = T.escalation(_tb(labels, spanning), 0.5)
    assert e["stage2"] is True and e["triggered"] == ["header_hierarchy"], e


def test_near_allows_rounding_by_one_only_for_large_amounts():
    assert D.near(1249, 1250) and not D.near(1248, 1250)
    assert D.near(10.4, 10) and not D.near(11, 10)


def test_percent_rows_and_side_by_side_totals():
    def cell(raw):
        kinds, v = D.parse_number(raw) if raw else ([], None)
        return D.Cell(raw=raw, value=v, kinds=kinds)
    def rd(cols, rows):
        return D.Reading(name="text_layer", reader="t", provenance="", columns=cols, label_header=None,
                         headers_complete=True, arithmetic="", rows=[D.Row(label=a, cells=[cell(x) for x in b]) for a, b in rows])
    rates = rd(["2031"], [("Staff", ["400"]), ("Average allowance (%)", ["12%"]), ("Rent", ["200"]), ("Total cost", ["600"])])
    assert D.check_total_rows(rates) == "PASS"
    side = rd(["2031", "2031"], [("Staff", ["400", ""]), ("Rent", ["200", ""]), ("Total cost", ["", "600"])])
    assert D.check_total_rows(side) == "PASS"
    wrong = rd(["2031", "2031"], [("Staff", ["400", ""]), ("Rent", ["200", ""]), ("Total cost", ["", "650"])])
    assert D.check_total_rows(wrong) == "FAIL"


def test_items_followed_by_the_same_items_added_up_by_group_agree_with_the_total():
    """Ferries and barges by port, then all ferries and all barges, then the total: the rows above are twice the total."""
    rows = [("North ferries", ["30", "20"]), ("North barges", ["(5)", "(4)"]), ("South ferries", ["8", "9"]),
            ("All ferries", ["38", "29"]), ("All barges", ["(5)", "(4)"]), ("Total", ["33", "25"])]
    assert D.check_total_rows(_reading(rows, ["2031", "2030"])) == "PASS"
    assert D.check_total_rows(_reading([*rows[:4], ("All barges", ["(5)", "(9)"]), rows[5]], ["2031", "2030"])) == "FAIL"
