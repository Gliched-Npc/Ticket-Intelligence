"""A table row and its colour bar each say the whole of it; short names and brackets are explained. Made-up data."""
from test_figure_headings import WORDS, _b, _chunks, _page
from ticketgate import chunking as C
from ticketgate import docmodel as D


def _table(rows):
    r = D.Reading("stage1", "s1", D.PROV_STAGE1, ["Cost 2031", "Cost 2030"], "Berth / Plant", True,
                  [D.Row(n, [D.Cell(raw=v, value=float(v), kinds=["number"]) for v in vals], flags) for n, vals, flags in rows], "PASS")
    b = _b(5, D.KIND_TABLE, "Tugs 5 4", [50, 100, 900, 600], "table")
    b.table = D.TableData("p1-t0", "Harbour plant", "£m", "£m", "table_header", {"stage1": r}, "stage1", "stage1", None, D.Q_STAGE1_SELECTED)
    return b


VISUAL = {"colour_matrix": {"key": [{"colour": "yellow", "meaning": "HRB asset"}], "bbox": [400, 150, 850, 400], "over": "Expected use",
                            "columns": [{"name": "2031"}, {"name": "2032"}, {"name": "2040", "since": "2033"}],
                            "rows": [{"row": ["12", "Tugs", "5", "4"], "cells": [["2031", "HRB asset"], ["2032", "HRB asset"]]}]}}


def _got():
    say = _b(1, D.KIND_PARAGRAPH, "Plant of the Harbour Repair Board (HRB) is used for years.", [50, 20, 900, 44])
    return _chunks(_page(1, say, _table([("12 / Tugs", ["5", "4"], []), ("Spares", ["7", "6"], [D.UNDER + "Stores", D.IN_FAILED_SUM])]), visual=VISUAL))


def test_the_row_and_its_colour_bar_say_the_same_whole():
    got = _got()
    row = next(c for c in got if c.kind == C.K_TABLE_ROW and "Tugs" in c.text)
    assert "Cost 2031: 5\nCost 2030: 4\nExpected use: 2031 to 2032 = HRB asset; blank (no colour): 2033 to 2040 (" in row.text
    assert row.text.endswith("; HRB = Harbour Repair Board)")
    bar = next(c for c in got if c.kind == C.K_FIGURE_TEXT)
    assert "Table: Harbour plant\n" in bar.text and "\nBerth: 12; Plant: Tugs; Cost 2031: 5; Cost 2030: 4\n" in bar.text
    assert "\nExpected use: 2031 to 2032 = HRB asset; blank (no colour): 2033 to 2040\n" in bar.text
    assert bar.text.endswith("Short names: HRB = Harbour Repair Board")


def test_a_row_says_its_heading_and_that_its_total_is_off():
    got = _got()
    row = next(c for c in got if c.kind == C.K_TABLE_ROW and "Spares" in c.text)
    assert "Under the heading: Stores\n" in row.text and "Expected use" not in row.text
    assert row.quality_class == D.Q_UNRESOLVED and D.IN_FAILED_SUM in row.text
    assert "Under the heading Stores:\nSpares: 7 | 6" in next(c for c in got if c.kind == C.K_TABLE).text


def test_the_whole_table_says_each_rows_period():
    whole = next(c for c in _got() if c.kind == C.K_TABLE).text
    assert "12 / Tugs: 5 | 4 | Expected use: 2031 to 2032 = HRB asset; blank (no colour): 2033 to 2040\n" in whole
    assert "\nSpares: 7 | 6\n" in whole


def test_a_short_name_with_two_meanings_is_not_spelled_out():
    page = _page(1, *(_b(i, D.KIND_PARAGRAPH, t, [50, 20 + 40 * i, 900, 44 + 40 * i]) for i, t in enumerate(
        ["Harbour Repair Board (HRB)", "Hull Rust Bureau (HRB)", "held at Fair Value Through Trade or Loss (FVTTL)", "Fair Value Through Trade and Loss (FVTTL)",
         "Fair Value Through Trade or Loss (FVTTL)", "the ferries (OK)"])))
    doc = D.Document("k", "s", "a", "v", 1, [page], {})
    assert C.long_names(doc, "HRB, FVTTL and OK") == ["FVTTL = Fair Value Through Trade or Loss"]


def test_a_bracket_behind_a_value_is_explained_by_the_printed_total():
    def said(*says):
        v = {"values": {"items": [{"name": "Boats", "value": "7.0 (3.5)", "how": "printed together", "key": None}], "unsure": [], "says": list(says),
                        "bbox": [100, 500, 700, 900]}}
        return next(c.text for c in _chunks(_page(1, _b(1, D.KIND_CHART, WORDS, [100, 500, 700, 900], "image"), visual=v)) if c.kind == C.K_FIGURE_TEXT)
    assert 'A value in brackets behind another one is that of 2030-31, not a minus: the figure prints its total as "(2030-31 £30.2bn)".' in said("(2030-31 £30.2bn)")
    assert "in brackets behind" not in said("(£bn)")
