"""Mistakes that used to pass without a word: each must now show in the answer's status, its flags or the call record."""

from __future__ import annotations

import json
import uuid

import pytest

from test_answering import _ans, _answer_ticket_module, _asks, _calc, _chunk, _claim, _op, _pack, _verify
from test_answering_wave_a import FakeConn, _cfg, _email_chunk, _mk_chunk, _simple
from ticketgate import answer as A
from ticketgate import answering
from ticketgate import llm as L
from ticketgate import verify as V

COSTS = "Total operating costs were 900 in 2031."


# --- an answer with a number or a sum our checks doubt is not "answered" ------------------------------

def test_a_number_in_no_source_makes_the_answer_partly():
    pack, prompt = _pack([_chunk("c1", COSTS)])
    (a,) = _verify(pack, prompt, _ans(answer="Costs were 900 in 2031, of which 777 was overtime.", citations=["C1"]))
    assert a["numbers_unsupported"] == ["777"]
    assert a["status"] == "partly" and V.FLAG_UNSOURCED in a["flags"]


@pytest.mark.parametrize("text", ["Costs were 900 in 2031.", "Costs were about 0.9 thousand in 2031.",
                                  "Costs were 900 in 2031 (page 14, note 7)."])
def test_a_number_that_is_in_the_source_keeps_the_answer(text):
    pack, prompt = _pack([_chunk("c1", COSTS + " That is 0.9 thousand.")])
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=["C1"]))
    assert a["status"] == "answered" and V.FLAG_UNSOURCED not in a["flags"], a["flags"]


@pytest.mark.parametrize("result,text,status", [
    ("1,820", "Together they are 1,820.", "answered"),
    ("920", "Together they are 920.", "partly"),          # 920 is in the source, so only the sum shows the mistake
])
def test_a_sum_python_disagrees_with_makes_the_answer_partly(result, text, status):
    pack, prompt = _pack([_chunk("c1", "Costs 900 and 920")])
    calc = _calc("sum", _op("item", "900"), _op("item", "920"), result=result)
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=["C1"], calculations=[calc]))
    assert a["status"] == status and (V.FLAG_WRONG_SUM in a["flags"]) == (status == "partly"), a["flags"]


def test_a_percentage_with_the_wrong_direction_makes_the_answer_partly():
    pack, prompt = _pack([_chunk("c1", "Costs 900 and 1,000")])
    calc = _calc("percentage_change", _op("new", "900"), _op("old", "1,000"), result="-10")
    (a,) = _verify(pack, prompt, _ans(answer="Costs rose by 10%.", citations=["C1"], calculations=[calc]))
    assert a["status"] == "partly" and V.FLAG_WRONG_SUM in a["flags"], a["flags"]
    (a,) = _verify(pack, prompt, _ans(answer="Costs fell by 10%.", citations=["C1"], calculations=[calc]))
    assert a["status"] == "answered", a["flags"]


def test_a_difference_taken_the_other_way_round_is_not_a_wrong_sum():
    pack, prompt = _pack([_chunk("c1", "Costs 900 and 920")])
    calc = _calc("difference", _op("a", "900"), _op("b", "920"), result="20")
    (a,) = _verify(pack, prompt, _ans(answer="The difference is 20.", citations=["C1"], calculations=[calc]))
    assert V.FLAG_WRONG_SUM not in a["flags"] and a["status"] == "answered", a["flags"]
