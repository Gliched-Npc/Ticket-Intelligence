"""Database-first lookup (ticketgate.facts): when a stored cell answers a
question, and when it must be left to RAG. Generic tables, no document text."""

from __future__ import annotations

from ticketgate import facts as F


def _row(cid, label, cells, *, title="Table 1: Operating costs (£000)", quality="agreed", alt=None):
    lines = [f"Table: {title} (t1), page 2", f"Quality: {quality}; reading stage1", "Unit: £000"]
    lines += [f"{c}: {v}" for c, v in cells]
    return cid, {"chunk_id": cid, "kind": "table_row", "quality_class": quality, "page_physical": 2,
                 "text": "\n".join(lines),
                 "meta": {"table_key": cid[:2], "title": title, "unit": "thousands", "unit_raw": "£000",
                          "heading_chain": [], "row_label": label, "alternate_row": alt,
                          "cells": [{"column": c, "raw": v, "value": v, "kinds": []} for c, v in cells]}}


def _q(text):
    return {"qid": "Q1", "quote": text, "asks": [{"ask_id": "A1", "quote": text, "ask": text, "kind": "deliverable"}]}


COSTS = dict([_row("t1r0", "Staff costs", [("2031", "1,200"), ("2030", "1,150")]),
              _row("t1r1", "Total", [("2031", "900"), ("2030", "920")])])


def test_value_question_finds_its_cell():
    h = F.lookup(_q("What were staff costs in 2030?"), COSTS)
    assert h["chunk_id"] == "t1r0" and h["cell"]["raw"] == "1,150" and h["line"] == "2030: 1,150"
    obj = F.answer_obj(_q("What were staff costs in 2030?"), h, "C1")
    claim = obj["asks"][0]["claims"][0]
    assert (claim["row_label"], claim["column_header"], claim["value"], claim["citation"]) == \
        ("Staff costs", "2030", "1,150", "C1")


def test_question_naming_something_the_table_does_not_goes_to_rag():
    # "revenue" is not in the cost table: its Total row is not the answer
    assert F.lookup(_q("What was the total revenue in 2031?"), COSTS) is None


def test_reasoning_or_unclear_period_goes_to_rag():
    assert F.lookup(_q("Explain why staff costs rose in 2031?"), COSTS) is None
    assert F.lookup(_q("How did staff costs change between 2030 and 2031?"), COSTS) is None
    assert F.lookup(_q("What were staff costs?"), COSTS) is None            # two years, none named
    two = _q("What were staff costs in 2031?")
    two["asks"].append({"ask_id": "A2", "quote": "x", "ask": "x", "kind": "deliverable"})
    assert F.lookup(two, COSTS) is None                                    # two things asked


def test_disputed_or_conflicting_cells_go_to_rag():
    alt = {"label": "Staff costs", "values": ["1,280", "1,150"], "columns": ["2031", "2030"]}
    disputed = dict([_row("t1r0", "Staff costs", [("2031", "1,200"), ("2030", "1,150")], alt=alt)])
    assert F.lookup(_q("What were staff costs in 2031?"), disputed) is None
    assert F.lookup(_q("What were staff costs in 2030?"), disputed)["cell"]["raw"] == "1,150"
    unresolved = dict([_row("t1r0", "Staff costs", [("2031", "1,200")], quality="unresolved")])
    assert F.lookup(_q("What were staff costs in 2031?"), unresolved) is None
    other = dict(COSTS, **dict([_row("t2r0", "Staff costs", [("2031", "1,300")])]))
    assert F.lookup(_q("What were staff costs in 2031?"), other) is None    # two tables disagree


def test_label_with_and_is_one_name():
    rows = dict([_row("t3r0", "Property, plant and equipment", [("2031", "4,500")], title="Balance sheet")])
    assert F.lookup(_q("What was property, plant and equipment in 2031?"), rows)["cell"]["raw"] == "4,500"
