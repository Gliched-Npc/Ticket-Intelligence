"""What the answer tells the reader: discrepancies, parts it skips, whose figure it gives. A made-up port authority."""

from __future__ import annotations

import pytest

from test_answering import _ans, _chunk, _claim, _pack, _verify
from ticketgate import quality as QI
from ticketgate import told as T
from ticketgate import verify as V

NOTE = "page 7 (printed 6): Dock costs: 'Cranes' under 'Total' is printed as 364, but the values in its row add up to 377"
QUOTE = "State the 2031 crane cost and identify any discrepancies."


def _run(answer, *gap_claims, notes=(NOTE,), note_page=7, status="supported"):
    chunks = [_chunk("c1", "Crane costs were 364 in 2031. The auditor found no significant misstatements.", page=7),
              _chunk("c2", "Dock costs table", kind="table", page=note_page,
                     meta={"table_key": "t", "contradictions": list(notes), "quality_issues": [f"{n} [x]" for n in notes]})]
    q = [{"qid": "Q1", "message": "M1", "position": 1, "quote": QUOTE,
          "asks": [{"ask_id": "A1", "quote": "State the 2031 crane cost", "ask": "crane cost", "kind": "deliverable"},
                   {"ask_id": "A2", "quote": "identify any discrepancies", "ask": "discrepancies", "kind": "deliverable"}]}]
    pack, prompt = _pack(chunks, questions=q)
    asks = [{"ask_id": "A1", "status": "supported", "claims": [_claim("C1", "Crane costs were 364 in 2031", "Crane costs were 364.", "364")]},
            {"ask_id": "A2", "status": status, "claims": list(gap_claims) or [
                _claim("C1", "The auditor found no significant misstatements", "The auditor found no significant misstatements.")]}]
    (a,) = _verify(pack, prompt, _ans(answer=answer, citations=["C1"], asks=asks))
    return a, {k["ask_id"]: k["status"] for k in a["asks"]}


def test_no_discrepancies_is_not_accepted_when_our_check_found_one():
    a, st = _run("Crane costs were 364. There are no discrepancies.")
    assert st == {"A1": "supported", "A2": "partly"} and a["status"] == "partly"
    assert "364, but the values in its row add up to 377" in a["answer"]
    assert "unreported_discrepancy" in {c["category"] for c in a["repair_candidates"]}


def test_a_reported_discrepancy_and_a_note_on_a_page_not_used_are_fine():
    a, st = _run("Crane costs were 364. One discrepancy: the row adds up to 377, not 364.",
                 _claim("C1", "Crane costs were 364 in 2031", "Crane costs were 364.", "364"))
    assert st["A2"] == "supported" and not any(f.startswith(V.FLAG_GAP) for f in a["flags"])
    a, _ = _run("Crane costs were 364. No discrepancies were found in the pages checked.", note_page=9)
    assert not any(f.startswith(V.FLAG_GAP) for f in a["flags"]) and "This does not show" not in a["answer"]


def test_none_found_is_never_told_as_there_are_none():
    a, st = _run("Crane costs were 364. There are no discrepancies.", notes=())
    assert st["A2"] == "supported" and a["answer"].endswith("none were found in the pages checked. This does not show that there are none.")


def test_a_part_the_text_skips_is_not_supported():
    a, st = _run("Crane costs were 364.", notes=())
    assert st == {"A1": "supported", "A2": "partly"} and a["status"] == "partly"
    assert "A2 discrepancies (not dealt with in the text above)" in a["answer"]


@pytest.mark.parametrize("answer, skipped", [
    ("The harbour master left because the lease ended.", []), ("Cranes cost £1.2m.", ["A1"]),
    ("The departure followed the end of the lease for the harbour.", [])])
def test_a_claim_told_in_other_words_is_told(answer, skipped):
    claim = {"claim": {"text": "The harbour lease ended.", "value": "", "citation": "C1"}, "verified": True}
    ask = {"ask_id": "A1", "quote": "why did they go", "ask": "reason", "kind": "deliverable", "status": "supported", "claims": [claim]}
    other = dict(ask, ask_id="A2", status="partly")
    assert T.left_out([ask, other], answer, "why did they go") == skipped and T.left_out([ask], answer, "") == []


@pytest.mark.parametrize("answer, skipped", [
    ("The deadline is 8 May. Nothing is signed, so the office cannot conclude that the berth lease is approved.", []),
    ("The deadline is 8 May.", ["A2"]),
    ("The deadline is 8 May. The berth lease is for ten years.", ["A2"])])       # only words that the other part has too
def test_a_part_answered_in_the_questions_own_words_is_told(answer, skipped):
    def ask(n, quote, text):
        return {"ask_id": n, "quote": quote, "ask": quote, "kind": "deliverable", "status": "supported",
                "claims": [{"claim": {"text": text, "value": text, "citation": "C1"}, "verified": True}]}
    asks = [ask("A1", "What is the berth lease deadline", "8 May"),
            ask("A2", "can the office conclude that the berth lease is approved?", "Please do not claim that anything is settled.")]
    assert T.left_out(asks, answer, "What is the berth lease deadline, and can the office conclude that the berth lease is approved?") == skipped


def _owner(answer, question="What is the group's net pension asset, and how much is due to QPA?", ask="What is the group's net pension asset"):
    table = _chunk("c1", "Net asset: 350.7\nShort names, written out elsewhere in this document: QPA = Quay Pension Agency; SoFP = Statement",
                   kind="table", page=31, meta={"heading_chain": ["Annex C: QPA benefits"], "title": "Carried on the group SoFP"})
    k = {"ask_id": "A1", "quote": ask, "ask": ask, "kind": "deliverable", "status": "supported",
         "claims": [{"claim": {"text": "x", "value": "350.7", "citation": "C1"}, "verified": True}]}
    return T.unnamed_owner([k], answer, question, lambda c: table, {"c1": table})


def test_a_figure_of_one_body_is_not_passed_off_as_the_groups():
    assert _owner("The group's net asset is £350.7m.") == [("£350.7m", "QPA", 31)]
    assert _owner("QPA's net asset is £350.7m.") == [] and _owner("For the Quay Pension Agency it is £350.7m.") == []
    assert _owner("It is £350.7m.", question="What is the net pension asset of QPA?") == []       # one body only: no doubt whose it is
    assert _owner("It is £350.7m.", ask="how much is due to QPA") == []


def test_only_the_reports_own_contradictions_count():
    c = _chunk("c1", "x", kind="table", page=7, meta={"table_key": "t"})
    iss = [{"key": n, "type": "arithmetic", "class": cl, "summary": n, "evidence": [{"chunk_id": "c1"}]}
           for n, cl in (("real", "source_inconsistency"), ("ours", "extraction_error"))]
    import unittest.mock as M
    with M.patch.object(QI, "chunk_index", lambda i, ch: {"c1": iss}):
        assert QI.annotate_chunks({"c1": c}, iss)["c1"]["meta"]["contradictions"] == ["real"]
