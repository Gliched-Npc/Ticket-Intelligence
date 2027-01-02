"""An amount in another currency than its evidence states is not verified, and a flag says so. Made-up data."""

from __future__ import annotations

import pytest

from test_answering import _ans, _asks, _calc, _chunk, _claim, _op, _pack, _verify
from ticketgate import verify as V


def _row(label, cells, unit=None, cid="r1", title="Depots"):
    return _chunk(cid, "\n".join([f"Table row: {label}", f"Table: {title}", f"Unit: {unit or 'not stated'}"]
                                 + [f"{c}: {v}" for c, v in cells]), kind="table_row",
                  meta={"table_key": "t" + cid, "table_chunk_id": "T" + cid, "row_index": 0, "row_label": label,
                        "unit_raw": unit, "title": title, "cells": [{"column": c, "raw": v} for c, v in cells]})


def _one(text, value, chunk, quote=None, row="", column="", answer=None, **kw):
    pack, prompt = _pack([chunk])
    claim = _claim("C1", quote or value, text, value, row, column)
    (a,) = _verify(pack, prompt, _ans(answer=answer or text, citations=["C1"], asks=_asks(claim), **kw))
    return a, a["asks"][0]["claims"][0]


def _wrong(a, r):
    assert not r["verified"] and any(V.WRONG_CURRENCY in p for p in r["problems"]), r
    assert any(V.WRONG_CURRENCY in f for f in a["flags"]) and a["status"] != "answered", a["flags"]


def _fine(a, r):
    assert r["verified"] and a["status"] == "answered", (r["problems"], a["flags"])
    assert not any(V.WRONG_CURRENCY in f for f in a["flags"]), a["flags"]


PLAN = "The council has set aside£59 billion for new depotsover five years."


@pytest.mark.parametrize("said, wrong", [
    ("$59 billion", True), ("US$59 billion", True), ("59 billion euros", True), ("USD 59 billion", True), ("$59bn", True),
    ("£59 billion", False), ("GBP 59 billion", False), ("59 billion pounds", False), ("59 billion", False)])
@pytest.mark.parametrize("kind", ["cell", "paragraph"])
def test_free_text_states_the_currency(said, wrong, kind):
    chunk = _row("Depots", [("Plans", PLAN)]) if kind == "cell" else _chunk("p", PLAN)
    place = {"row": "Depots", "column": "Plans"} if kind == "cell" else {}
    # the model's quote repeats its own wrong sign in the cell case; the paragraph quote leaves the sign out
    quote = PLAN.replace("£", "$") if kind == "cell" and wrong else "59 billion for new depots"
    a, r = _one(f"The council has set aside {said}.", said, chunk, quote, **place)
    (_wrong if wrong else _fine)(a, r)


@pytest.mark.parametrize("unit, column", [("£m", "2031"), ("In £m", "2031"), (None, "2031 £m"), ("billion", "2031 (£ million)")])
def test_a_numeric_cell_takes_the_currency_of_its_table_or_column(unit, column):
    row = _row("Repairs", [(column, "1,250")], unit)
    for said, wrong in (("$1,250 million", True), ("£1,250 million", False), ("1,250 million pounds", False)):
        a, r = _one(f"Repairs cost {said}.", said, row, "1,250", "Repairs", column)
        (_wrong if wrong else _fine)(a, r)
        # no row and column named: the quote alone holds the digits
        pack, prompt = _pack([row])
        claim = _claim("C1", "1,250", f"Repairs cost {said}.", "1,250", value_type="text")
        (a,) = _verify(pack, prompt, _ans(answer=f"Repairs cost {said}.", citations=["C1"], asks=_asks(claim)))
        assert a["asks"][0]["claims"][0]["verified"] is not wrong, a["flags"]


def test_the_sign_in_the_cell_wins_over_the_table():
    row = _row("Repairs", [("2031", "$ 1,250")], "Thousands")
    _wrong(*_one("Repairs cost £1,250 thousand.", "1,250", row, "$ 1,250", "Repairs", "2031"))
    _fine(*_one("Repairs cost $1,250 thousand.", "1,250", row, "$ 1,250", "Repairs", "2031"))


@pytest.mark.parametrize("row", [
    _row("Repairs", [("2031", "1,250")]),                                     # no currency anywhere
    _row("US dollar loans", [("2031", "1,250")], title="Loans (£ million)"),  # in dollars, or worth that many pounds?
    _row("Repairs", [("2031 US$m", "900"), ("2031", "1,250")], "£m")])        # another column has its own unit
def test_an_unclear_currency_is_not_rejected_and_not_said_to_be_checked(row):
    a, r = _one("The amount is $1,250 million.", "1,250", row, "1,250", row["meta"]["row_label"], "2031")
    _fine(a, r)
    assert any("currency of $1,250" in n and "not checked" in n for n in r["notes"]), r["notes"]


TWO = "The loan was US$2.4bn (approximately £1.9bn) in 2031."


@pytest.mark.parametrize("said, wrong", [("$2.4bn", False), ("£1.9bn", False), ("£2.4bn", True), ("$1.9bn", True)])
def test_two_currencies_belong_to_their_own_amounts(said, wrong):
    a, r = _one(f"The loan was {said}.", said, _chunk("p", TWO), TWO)
    (_wrong if wrong else _fine)(a, r)


def test_one_number_in_two_currencies_is_right_in_both():
    chunk = _chunk("p", "It paid £5 million in Leeds and $5 million in Boston.")
    for said, wrong in (("£5 million", False), ("$5 million", False), ("€5 million", True)):
        a, r = _one(f"It paid {said}.", said, chunk, "5 million in Leeds and")
        (_wrong if wrong else _fine)(a, r)


def test_only_the_answer_text_is_wrong():
    a, r = _one("Set aside: £59 billion.", "£59 billion", _chunk("p", PLAN), PLAN, answer="They set aside $59 billion.")
    assert r["verified"] and a["status"] == "partly" and any(V.WRONG_CURRENCY in f for f in a["flags"])
    assert "$59 billion" in a["answer"]                                       # never corrected silently
    # rounded, and another amount with the same digits but another size
    a, _ = _one("Set aside: £59.3 billion.", "£59.3 billion", _chunk("p", "It set aside £59.3 billion."), answer="About $59 billion.")
    assert any(V.WRONG_CURRENCY in f for f in a["flags"])
    pack, prompt = _pack([_row("Repairs", [("2031", "5,000")], "£000"), _chunk("p", "A ticket costs $5.")])
    (a,) = _verify(pack, prompt, _ans(answer="Repairs cost £5 million.", citations=["C1", "C2"], asks=_asks(
        _claim("C1", "5,000", "Repairs cost £5 million.", "5,000", "Repairs", "2031"))))
    assert a["status"] == "answered", a["flags"]


def test_calculated_values():
    text = _chunk("p", "Depots cost £59 billion in 2031 and £20 billion in 2030.")
    claim = _claim("C1", "£59 billion in 2031 and £20 billion", "The difference is {}39 billion.", "")

    def run(sign, unit="", chunk=text):
        pack, prompt = _pack([chunk], questions=[{"qid": "Q1", "message": "M1", "position": 1, "quote": "Calculate the difference."}])
        cl = dict(claim, text=claim["text"].format(sign), value=f"{sign}39 billion", value_type="number")
        calc = _calc("difference", _op("a", "59", unit=unit), _op("b", "20", unit=unit), result="39")
        return _verify(pack, prompt, _ans(answer=cl["text"], citations=["C1"], calculations=[calc], asks=_asks(cl)))[0]
    assert not any(V.WRONG_CURRENCY in f for f in run("£")["flags"]) and run("£")["status"] == "answered", run("£")["flags"]
    bad = run("$")
    assert bad["status"] != "answered" and any(V.WRONG_CURRENCY in f for f in bad["flags"]), bad["flags"]
    # the operand's unit from the model contradicts the text; two currencies are not subtracted
    assert any(V.WRONG_CURRENCY in p for p in run("£", "$ billion")["calculations"][0]["problems"])
    assert not run("£", "£ billion")["calculations"][0]["problems"]
    mixed = run("£", chunk=_chunk("p", "Depots cost £59 billion in 2031 and $20 billion in 2030."))["calculations"][0]
    assert mixed["python_result"] is None and any("mixed" in p for p in mixed["problems"])


def test_a_reported_conflict_keeps_the_printed_currency():
    chunk = _chunk("p", "Repairs cost £59 million. The note says £60 million.")
    pack, prompt = _pack([chunk])
    for sign, ok in (("£", True), ("$", False)):
        cf = {"measure": "repairs", "value_a": f"{sign}59 million", "citation_a": "C1", "quote_a": "Repairs cost £59 million",
              "value_b": "£60 million", "citation_b": "C1", "quote_b": "The note says £60 million"}
        (a,) = _verify(pack, prompt, _ans(answer="It is £59 million or £60 million.", citations=["C1"], conflicts=[cf]))
        assert a["conflicts"][0]["verified"] is ok, a["conflicts"]


def test_a_currency_named_in_the_question_is_not_the_answers_mistake():
    pack, prompt = _pack([_chunk("p", PLAN)], questions=[{"qid": "Q1", "message": "M1", "position": 1,
                                                          "quote": "Was it $59 billion?"}])
    (a,) = _verify(pack, prompt, _ans(answer="No, not $59 billion: it is £59 billion.", citations=["C1"], asks=_asks(
        _claim("C1", PLAN, "It is £59 billion.", "£59 billion"))))
    assert a["status"] == "answered", a["flags"]
