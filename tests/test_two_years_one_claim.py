"""A claim that gives one row's amount for two years while its quote holds only one of them: accepted when every number
is the cell its own words name, refused when any word could make it another cell."""

from __future__ import annotations

import pytest

from test_answering import _ans, _asks, _chunk, _claim, _pack, _verify

COLS = ("31 March 2031 Core", "31 March 2031 Group", "31 March 2030 Core (Restated)", "31 March 2030 Group (Restated)⁷")
ROWS = [("Other financial assets", ("10", "20", "30", "40")), ("Total assets", ("700", "900", "800", "1,000")),
        ("Total liabilities", ("(300)", "(450)", "(310)", "(460)")), ("Assets less liabilities", ("400", "450", "490", "540"))]


def _status(text, *, row="Total assets", value="900", column=COLS[1], quote=None):
    meta = {"table_key": "t1", "title": "", "unit_raw": "£m", "table_chunk_id": "t",
            "heading_chain": ["Financial Statements", "Assets less liabilities", "Consolidated Statement of Financial Position as at 31 March 2031"]}
    chunks = [_chunk(f"r{i}", "Table row: " + label + "\n" + "\n".join(f"{c}: {v}" for c, v in zip(COLS, vals)), kind="table_row",
                     meta=dict(meta, row_label=label, cells=[{"column": c, "raw": v} for c, v in zip(COLS, vals)]))
              for i, (label, vals) in enumerate(ROWS)]
    pack, prompt = _pack(chunks)
    label = {cid: k for k, cid in pack.labels.items()}[f"r{[r for r, _ in ROWS].index(row)}"]
    cl = _claim(label, quote or f"{column}: {value}", text=text, value=value, row_label=row, column_header=column, period="31 March 2031")
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=[label], asks=_asks(cl)))
    return a["status"], a["flags"]


@pytest.mark.parametrize("text", [
    "The exact financial-statement Group total assets are £900m for 31 March 2031 and £1,000m for 31 March 2030 (Restated).",
    "The exact financial-statement amount for Group total assets is 900 at 31 March 2031 and 1,000 at 31 March 2030.",
    "In the Consolidated Statement of Financial Position, Group total assets were £900m in 2031 and £1,000m in 2030.",
    "Group total assets were £900m in 2031 and £1,000m in 2030.",
])
def test_the_same_row_for_two_years_is_proven(text):
    status, flags = _status(text)
    assert status == "answered", flags


@pytest.mark.parametrize("text", [
    "The exact Group total assets are £1,000m for 31 March 2031 and £900m for 31 March 2030.",            # years swapped
    "The exact Group total assets are £900m for 31 March 2031 and £800m for 31 March 2030.",              # the Core column
    "The exact Group total assets are £900m for 31 March 2031 and £1,000m for 31 March 2030 Core.",
    "The exact Group total assets are £900m for 31 March 2031 and £1,001m for 31 March 2030.",
    "The exact Group total assets are £900m for 31 March 2031 and £1,000m for 30 June 2030.",
    "The exact Group total assets are £900m for 31 March 2031 and £1,000m for 31 March 2030 (not restated).",
    "The exact Group total assets are £900m for 31 March 2031 and £1,000m for 31 March 2030, before impairment.",
    "The exact Group total assets are £900m for 31 March 2031 and £1,000 billion for 31 March 2030.",
    "The exact Group total assets are £900m for 31 March 2031 and -£1,000m for 31 March 2030.",
    "The exact Group total assets are £900m and £1,000m.",                                                # no year said
    "The Group financial assets are £900m for 31 March 2031 and £1,000m for 31 March 2030.",              # part of another row's name
    "Group total assets less liabilities are £900m for 31 March 2031 and £1,000m for 31 March 2030.",     # a heading and a row
    "Group total financial position assets are £900m at 31 March 2031 and £1,000m at 31 March 2030, unaudited.",
])
def test_any_word_that_could_mean_another_cell_keeps_it_unproven(text):
    status, flags = _status(text)
    assert status != "answered", flags


def test_a_word_of_the_heading_is_explained_only_as_a_phrase():
    assert _status("Group consolidated total assets were £900m in 2031 and £1,000m in 2030.")[0] != "answered"
