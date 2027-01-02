"""An answer that puts a minus on an amount its source prints as a plus. Made-up data. Brackets are also ordinary
punctuation, so they count only in an answer that writes its minus amounts in brackets."""

from __future__ import annotations

import pytest

from test_claim_checks import _run, _table
from test_answering import _claim
from ticketgate import answering
from ticketgate import verify as V

T = _table([("Loans / Receivable", ["657", "772"]), ("Loans / Payable", ["(2)", "(3)"]), ("Visitors", ["12%", "9%"]),
            ("Bank debt", ["88", "80"]), ("Decrease in stock", ["540", "610"])], ["2031", "2030"], "£m", "Harbour loans")


def _added(text, quote=None):
    a, _ = _run(T, _claim("C1", "657 | 772", "It reads 657.", "657", "Loans / Receivable", "2031"), text, quote=quote)
    assert not [f for f in a["flags"] if f.startswith(V.WRONG_SIGN)], a["flags"]
    return a, [f for f in a["flags"] if f.startswith(V.ADDED_MINUS)]


@pytest.mark.parametrize("text", [
    "We are owed £657m and owe (£2)m in 2031 ((£772m) and (£3)m in 2030).",
    "We are owed £657m and owe (£2m); in 2030 it was (£772)m.",
    "We are owed £657m, and -£772m in 2030.",
    "We are owed £657m, and £(772)m in 2030; we owe £(3)m.",
    "Visitors changed by -9% in 2030.",
])
def test_a_plus_said_as_a_minus_is_flagged_and_sent_back(text):
    a, found = _added(text)
    assert found and a["status"] == "partly" and a["answer"].startswith("Careful about plus and minus: "), a["flags"]
    assert any(V.ADDED_MINUS in p for p in answering._actionable_verify_problems(a))


@pytest.mark.parametrize("text", [
    "We are owed £657m and owe (£2)m in 2031 (£772m and (£3)m in 2030).",
    "We are owed £657m, less than the year before (£772m).",                   # an aside: no minus is written in brackets
    "We are owed £657m - £772m the year before.",                              # a dash between two amounts
    "We are owed £657m and owe £(2)m. Together: owed (£657m) plus owing (£(2)m).",   # said without brackets too
    "We owe (£2m), and (£3m) the year before.",
    "The amounts are (1) £657m owed to us and (2) (£2m) owed by us.",          # list numbers
    "The items are loans receivable (£657m) and bank debt (£88m).",             # a list; "debt" is printed as a plus
    "The parts are loans receivable (£657m) and loans payable ((£2)m).",         # the outer brackets are punctuation
    "The parts are loans receivable (657) and loans payable (-2).",
    "Stock changed by -£540m.",                                                # the source says it is a decrease
])
def test_ordinary_wordings_pass(text):
    a, found = _added(text)
    assert not found, a["flags"]


def test_a_minus_the_question_brought_in_is_not_the_answers():
    assert not _added("No, it was not -£772m but £772m.", quote="Was it -£772m in 2030?")[1]


def test_a_size_inside_the_brackets_is_still_a_minus():
    club = _table([("Assets less debts", ["(5,310)", "(4,900)"])], ["2031", "2030"], "£m", "Sports club accounts")
    a, _ = _run(club, _claim("C1", "(5,310)", "It reads (5,310).", "(5,310)", "Assets less debts", "2031"), "Net assets were (£5,310m).")
    assert not [f for f in a["flags"] if f.startswith((V.WRONG_SIGN, V.ADDED_MINUS))], a["flags"]


def test_a_word_for_minus_on_the_line_above_still_counts():
    source = {"text": "The port has a net liability for\nmedical benefits of £4.7m. It lends £30m.", "meta": {}}
    assert V.added_minus("It owes (£4.7)m and (£9)m; it has £12m.", "", [source]) == []
    assert V.added_minus("It lends -£30m.", "", [source]) != []
