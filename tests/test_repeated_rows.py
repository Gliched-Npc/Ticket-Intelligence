"""One row printed in two tables that do not agree: a made-up harbour pension scheme."""

from __future__ import annotations

import pytest

from ticketgate import quality as Q
from ticketgate import told as T

COLS = ["2031 Funded", "2031 Other", "2031 Total"]
ROW = ("Net scheme asset/(Liability)", ["364.3", "(13.6)", "350.7"])


def _table(tid, page, rows, columns=COLS, title="Carried on the group statement", unit="£m"):
    base = {"document_id": "d", "part_id": "p", "page_physical": page, "page_printed": str(page), "bbox": [0, 0, 9, 9],
            "quality_class": "text_layer", "quality_flags": [], "provenance": "x"}
    meta = {"table_key": tid, "unit_raw": unit, "title": title, "heading_chain": ["Annex"]}
    out = [dict(base, chunk_id=tid, kind="table", text=title, meta=meta)]
    for n, (label, raws) in enumerate(rows):
        cells = [{"column": c, "raw": r, "kinds": ["number"], "value": float(r.strip("()%").replace(",", "")) * (-1 if "(" in r else 1)}
                 for c, r in zip(columns, raws)]
        out.append(dict(base, chunk_id=f"{tid}r{n}", kind="table_row", text=label,
                        meta=dict(meta, table_chunk_id=tid, row_index=n, row_label=label, cells=cells)))
    return out


def _found(*rows, first=(ROW,), **kw):
    return Q.repeated_row_issues(_table("p0031-t0", 31, first) + _table("p0033-t0", 33, rows, **kw))


def test_another_total_and_a_lost_minus_are_one_finding():
    (i,) = _found(("Net scheme assets", ["246.1", "118.2", "13.6", "364.3"]), columns=["2031 North", "2031 South", "2031 Unfunded", "2031 Total"],
                  title="Obligations Carried on the group statement")
    assert "'2031 Total' is 350.7 on page 31 and 364.3 on page 33" in i["summary"]
    assert "(13.6) has a minus on page 31, not on page 33" in i["summary"]
    assert T._two_amounts(i["summary"]) == T._numbers("350.7 and 364.3")
    two = "'Net' is printed in two tables that do not agree: '2031' is 5.7 on page 1 and 6.3 on page 2; '2030' is 3.1 on page 1 and 4.5 on page 2"
    assert T._two_amounts(two) == T._numbers("5.7 6.3 3.1 4.5")
    assert T._two_amounts("'Net' is printed in two tables that do not agree: (13.6) has a minus on page 1, not on page 2") == T._numbers("13.6")


@pytest.mark.parametrize("rows, kw", [
    ([ROW], {}),                                                                           # the same row again
    ([("Net scheme assets", ["(364.3)", "13.6", "(350.7)"])], {}),                         # every sign the other way round
    ([("Net scheme assets", ["364.3", "(13.6)", "350.8"])], {"unit": "%"}),                # another unit
    ([("Net scheme assets", ["364.3", "(13.6)", "364.3"])], {"title": "Movements in plan cash"}),      # another table
    ([("Net scheme assets", ["364.3", "(13.6)", "364.3"])], {"columns": ["2030 Funded", "2030 Other", "2030 Total"]}),
    ([("Net scheme assets", ["500.1", "(20.2)", "479.9"])], {}),                           # nothing shared: maybe another thing
    ([("Net scheme assets", ["364.3", "-0", "364.3"]), ("Interest", ["0", "(13.6)", "(13.6)"]),
      ("After interest", ["364.3", "(13.6)", "350.7"])], {}),                              # the same total, split up differently
])
def test_no_false_alarm(rows, kw):
    assert _found(*rows, **kw) == []


def test_the_second_read_has_to_see_the_same_minus():
    assert Q._same_sign("(13.6) (904.8)", "(13.6)") and Q._same_sign("13.6", "13.6") and not Q._same_sign("(13.6)", "13.6")
    assert not Q._same_sign("113.6", "13.6") and Q._spot_outcome([{"reader": "r", "text": "(13.6)"}], "13.6", True) == "differs"


def test_both_tables_carry_the_note():
    chunks = _table("p0031-t0", 31, [ROW]) + _table("p0033-t0", 33, [("Net scheme assets", ["364.3", "(13.6)", "364.3"])])
    (i,) = Q.repeated_row_issues(chunks)
    assert {"p0031-t0", "p0033-t0"} <= set(Q.chunk_index([i], {c["chunk_id"]: c for c in chunks}))
