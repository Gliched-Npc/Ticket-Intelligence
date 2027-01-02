"""An answer that states a minus amount as if it were a plus one. Made-up data. Brackets are also how a report
prints costs, debts and income to be taken off, so every refused shape has ordinary wordings that must pass."""

from __future__ import annotations

import pytest

from test_answering import _ans, _asks, _claim, _pack, _verify
from test_claim_checks import _run, _table
from ticketgate import answering
from ticketgate import verify as V

COLS = ["2031", "2030"]
CLUB = _table([("Assets less debts", ["(5,310)", "(4,900)"]), ("Surplus/(deficit) for the year", ["(410)", "220"]),
               ("Bank loans", ["(700)", "(650)"]), ("Ticket income", ["(48)", "(47)"]), ("Visitors, change on last year", ["-56%", "-12%"]),
               ("Pitch repairs", ["(23)", "331"]), ("Transfers to reserves", ["(69)", "(70)"]), ("Members", ["900", "870"])],
              COLS, "£m", "Sports club accounts")


def _said(text, row, raw, column="2031"):
    return _run(CLUB, _claim("C1", raw, f"The cell reads {raw}.", raw, row, column), text)


def _lost(a):
    return [f for f in a["flags"] if f.startswith(V.WRONG_SIGN)]


@pytest.mark.parametrize("text, row, raw", [
    ("Yes, the club had net assets of £5,310m in 2031.", "Assets less debts", "(5,310)"),
    ("The club had net assets of £5.31bn in 2031.", "Assets less debts", "(5,310)"),            # said in another size
    ("Assets less debts were £5,310m.", "Assets less debts", "(5,310)"),
    ("Total reserves stood at £5,310m.", "Assets less debts", "(5,310)"),
    ("The surplus for the year was £410m.", "Surplus/(deficit) for the year", "(410)"),
    ("The result for the year was £410m.", "Surplus/(deficit) for the year", "(410)"),          # the year before is a plus
    ("Pitch repairs were £23m.", "Pitch repairs", "(23)"),
    ("Visitors changed by 56%.", "Visitors, change on last year", "-56%"),                      # a minus is never a layout
    ("Loans fell. Net assets were £5,310m.", "Assets less debts", "(5,310)"),                    # the word is about something else
    ("Income was £48m, debts were £700m, and assets less debts were £5,310m.", "Assets less debts", "(5,310)"),
    ("There were £700m of debts and net assets of £5,310m.", "Assets less debts", "(5,310)"),
    ("Debts were £700m and pitch repairs were £23m.", "Pitch repairs", "(23)"),                  # named by its row
    ("Assets less debts were £5,310m. Income (£48m) minus debts (£700m) gives £5,310m.", "Assets less debts", "(5,310)"),
])
def test_a_minus_said_as_a_plus_is_flagged_and_sent_back(text, row, raw):
    a, r = _said(text, row, raw)
    assert r["verified"] and _lost(a) and a["status"] == "partly", a["flags"]
    assert raw in a["answer"].split(text)[0]                                                     # said before the wrong text
    assert any(V.WRONG_SIGN in p for p in answering._actionable_verify_problems(a))              # the repair call is told


@pytest.mark.parametrize("text, row, raw", [
    ("Net assets were £(5,310)m.", "Assets less debts", "(5,310)"),
    ("Net assets were -£5,310m.", "Assets less debts", "(5,310)"),
    ("Net assets were minus £5,310m.", "Assets less debts", "(5,310)"),
    ("No. The club had net liabilities of £5,310m.", "Assets less debts", "(5,310)"),
    ("It is not £5,310m of net assets. It is £(5,310)m.", "Assets less debts", "(5,310)"),
    ("The deficit for the year was £410m.", "Surplus/(deficit) for the year", "(410)"),
    ("Bank loans were £700m.", "Bank loans", "(700)"),
    ("Ticket income was £48m.", "Ticket income", "(48)"),
    ("Transfers to reserves were £69m.", "Transfers to reserves", "(69)"),
    ("Visitors fell by 56%.", "Visitors, change on last year", "-56%"),
    ("There were 900 members.", "Members", "900"),
    # the word that says it stands in another part of the sentence, and the amount's own part has no name
    ("The deficit was £390m in the year before, and rose to £410m.", "Surplus/(deficit) for the year", "(410)"),
    ("The deficit was £390m, against £410m for the year.", "Surplus/(deficit) for the year", "(410)"),
    ("Debts were £700m and assets less debts were £5,310m, a negative amount.", "Assets less debts", "(5,310)"),
    ("Income was £48m and net assets were £5,310m (negative), with 900 members.", "Assets less debts", "(5,310)"),
    ("Net assets of the league were £900m and bank loans were £700m.", "Bank loans", "(700)"),    # "net assets" is another amount
])
def test_ordinary_wordings_of_a_minus_pass(text, row, raw):
    a, r = _said(text, row, raw)
    assert r["verified"] and not _lost(a), a["flags"]


def test_an_agreeing_text_marked_as_no_answer_is_flagged_too():
    text = "Yes, that is correct. The club had net assets of £5,310m."
    questions = [{"qid": "Q1", "message": "M1", "position": 1, "quote": "What is it?",
                  "asks": [{"ask_id": "A1", "ask": "State it", "quote": "What is it?"}]}]
    pack, prompt = _pack(CLUB, questions=questions)
    claim = _claim("C1", "(5,310)", "It reads (5,310).", "(5,310)", "Assets less debts", "2031")
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=["C1"], asks=_asks(claim), status="abstain"))
    assert a["status"] == "abstain" and _lost(a) and "(5,310)" in a["answer"], a
    assert any(V.WRONG_SIGN in p for p in answering._actionable_verify_problems(a))


@pytest.mark.parametrize("quote, answer, lost", [
    ("Is it right that the club had net assets of £5,310m?", "Yes, that is right. They were negative £5,310m.", True),
    ("Is it right that the club had net assets of £5,310m?", "The statement is correct: £(5,310)m.", True),
    ("Is it right that the club had net assets of £5,310m?", "No, they were £(5,310)m.", False),
    ("Is it right that the club had net liabilities of £5,310m?", "Yes, they were £(5,310)m.", False),
    ("Is it right that the club had net assets of £(5,310)m?", "Yes, they were £(5,310)m.", False),
])
def test_a_yes_to_a_question_that_lost_the_minus(quote, answer, lost):
    a, _ = _run(CLUB, _claim("C1", "(5,310)", "It reads (5,310).", "(5,310)", "Assets less debts", "2031"), answer, quote=quote)
    assert bool(_lost(a)) is lost and (a["status"] == "partly") is lost, a["flags"]


def test_a_cell_whose_claim_failed_another_check_still_shows_its_sign():
    good = _claim("C1", "900", "There were 900.", "900", "Members", "2031")
    bad = _claim("C1", "(5,310)", "Net assets were £5,310 thousand.", "(5,310)", "Assets less debts", "2031")
    a, _ = _run(CLUB, good, "There were 900 members and net assets of £5,310 thousand.", more=[bad])
    assert not a["asks"][0]["claims"][1]["verified"] and _lost(a), a["flags"]


def test_a_withheld_answer_tells_the_repair_call_too():
    bad = _claim("C1", "(5,310)", "Net assets were £5,310 thousand.", "(5,310)", "Assets less debts", "2031")
    a, r = _run(CLUB, bad, "Yes, net assets were £5,310 thousand.")
    assert not r["verified"] and a["status"] == "abstain" and a["answer"] == ""
    assert any(V.WRONG_SIGN in p for p in answering._actionable_verify_problems(a))


def test_only_the_same_kind_of_amount_makes_a_bracket_a_minus():
    """A note number and a column of another kind are no plus amounts of this row; "x/(y)" names the brackets."""
    t = _table([("Ferry line", ["13", "70", "(35)", "35", "(9)"]), ("Harbour works", ["12", "50", "(20)", "30", "4"])],
               ["Note", "2031 Income", "2031 Costs", "2031 Net", "2031 Gain/(loss)"], "£m", "Ferry accounts")
    for text, raw, column, lost in (("The ferry line's costs were £35m.", "(35)", "2031 Costs", False),
                                    ("The ferry line made a gain of £9m.", "(9)", "2031 Gain/(loss)", True),
                                    ("The ferry line made a loss of £9m.", "(9)", "2031 Gain/(loss)", False)):
        a, r = _run(t, _claim("C1", raw, f"The cell reads {raw}.", raw, "Ferry line", column), text)
        assert r["verified"] and bool(_lost(a)) is lost, (text, a["flags"])


def test_a_plus_said_elsewhere_in_the_evidence_is_no_lost_minus():
    both = _table([("Owed to the bank", ["(80)", "12"]), ("Lent by the bank", ["80", "15"])], COLS, "£m", "Loans")
    a, _ = _run(both, _claim("C1", "(80)", "It is (80).", "(80)", "Owed to the bank", "2031"), "The bank lent £80m.",
                more=[_claim("C1", "80", "The bank lent 80.", "80", "Lent by the bank", "2031")])
    assert not _lost(a), a["flags"]


def test_the_part_about_an_amount_is_found_in_its_own_sentence():
    """A sentence in brackets is not joined to the one before it here, or the part is cut at the wrong place."""
    text = "Quay made a profit of £118m. (2030: a loss of £117m)."
    said = [n for n in V.numbers_in(V.mask_non_quantities(text)[0]) if n["value"] is not None]
    assert [V._own_part(text, n, said) for n in (said[0], said[-1])] == ["Quay made a profit of £118m.", "£117m)."]
