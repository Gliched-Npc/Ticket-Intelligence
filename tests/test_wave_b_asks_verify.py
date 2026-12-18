"""Wave B (worker 3): per-page hybrid routing in answer_ticket, atomic asks for
compound questions (answer), and unreported-conflict tightening (verify).
Synthetic, domain-agnostic fixtures; positive and negative cases."""

from __future__ import annotations

import importlib.util
import os

import pytest

from ticketgate import answer as A
from ticketgate import verify as V

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --- 3. unreported conflicts (ticketgate/verify.py) -----------------------------------

def _chunk(cid, text, *, kind="paragraph", meta=None, page=2):
    return {"chunk_id": cid, "kind": kind, "text": text, "meta": meta or {}, "quality_class": "text_layer",
            "page_physical": page, "page_printed": str(page), "part_id": "p1", "text_sha256": "x" + cid}


def _pack(chunks, questions=None):
    thread = [{"id": "M1", "chunk_id": "m1", "message_ref": "r1", "from": "a@example.test",
               "date_as_written": "Mon, 1 Jan 2031", "position": 1, "source": "top",
               "message_id_header": "<a@example.test>", "text": "Q1. What is the total?", "text_sha256": "xm1"}]
    qs = questions or [{"qid": "Q1", "message": "M1", "position": 1, "quote": "Q1. What is the total?"}]
    ch = {c["chunk_id"]: c for c in chunks}
    pack = A.Pack(thread=thread, questions=qs, instructions=[], ranked={q["qid"]: list(ch) for q in qs}, chunks=ch)
    return pack, pack.fit(10 ** 9, lambda s: len(s.split()))


def _ans(**kw):
    a = {"qid": "Q1", "status": "answered", "answer": "", "citations": [], "calculations": [],
         "instructions_applied": [], "quality_notes": [], "missing_evidence": [], "asks": [], "conflicts": []}
    a.update(kw)
    return a


def _claim(citation, quote, text="", value=""):
    return {"text": text, "citation": citation, "quote": quote, "value": value,
            "value_type": "number" if value else "none", "row_label": "", "column_header": "",
            "period": "", "sender": "", "date_as_written": ""}


SRC = "Operating profit in 2031 was £1,200m."


def _run(other_text):
    pack, prompt = _pack([_chunk("c1", SRC), _chunk("c2", other_text)])
    cl = _claim("C1", "Operating profit in 2031 was £1,200m", text="Operating profit was £1,200m.", value="1,200")
    (out,) = V.verify_answers({"answers": [_ans(answer="Operating profit was £1,200m.", citations=["C1"],
                                                asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    return out, [f for f in out["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)]


def test_confirmed_unreported_conflict_downgrades_and_asks_for_repair():
    out, hits = _run("Operating profit in 2031: £1.5bn")
    assert len(hits) == 1 and hits[0].endswith(V.CONFIRMED_CONFLICT), out["flags"]
    assert out["status"] == "partly"
    assert V.FLAG_CONFIRMED_CONFLICT_DOWNGRADE in out["flags"]
    assert "unreported_conflict" in {rc["category"] for rc in out["repair_candidates"]}


def test_possible_conflict_without_a_shared_period_is_flag_only():
    out, hits = _run("Summary: operating profit was £1.5bn.")
    assert len(hits) == 1 and not hits[0].endswith(V.CONFIRMED_CONFLICT), out["flags"]
    assert out["status"] == "answered"
    assert "unreported_conflict" not in {rc["category"] for rc in out["repair_candidates"]}


@pytest.mark.parametrize("other", [
    "Operating profit in 2031 was £1.2bn.",                              # same amount, other scale
    "Operating profit in 2031 was £1,200,400k.",                         # thousands round to the millions
    "Operating profit in 2031 rose from £0.9bn to £1.5bn.",              # explicit change
    "Operating profit in 2031 was £1.5bn compared with £1.2bn.",         # explicit comparison
    "Operating profit in 2031 was £1.5bn versus the prior year.",
    "Adjusted operating profit in 2031 was £1.5bn.",                     # different basis
    "Operating profit in 2031 (IFRS basis) was £1.5bn.",                 # different standard
    "Operating profit in 2031 was 1.5 tonnes.",                          # different dimension
])
def test_no_unreported_conflict_across_scales_comparisons_or_bases(other):
    out, hits = _run(other)
    assert hits == [], out["flags"]
    assert out["status"] == "answered"


def test_unitless_values_a_thousand_apart_are_not_a_conflict():
    assert V._same_scaled_value(V.Decimal("5.2"), None, "", V.Decimal("5200"), None, "") == (False, False)
    assert V._same_scaled_value(V.Decimal("5.2"), None, "", V.Decimal("6.1"), None, "") == (True, False)


def test_rounding_counts_in_both_directions():
    gbp_m, gbp_k = V.unit_scale("£m"), V.unit_scale("£000")
    (tok_m,) = V.numbers_in("5.2")
    (tok_k,) = V.numbers_in("5,187")
    # 5.2 (millions) is 5,187 (thousands) rounded: one amount, either way round
    assert V._same_scaled_value(V.Decimal("5.2"), gbp_m, "", V.Decimal("5187"), gbp_k, "", tok_k, tok_m) == (True, True)
    assert V._same_scaled_value(V.Decimal("5187"), gbp_k, "", V.Decimal("5.2"), gbp_m, "", tok_m, tok_k) == (True, True)
    (tok_k2,) = V.numbers_in("4,900")
    assert V._same_scaled_value(V.Decimal("5.2"), gbp_m, "", V.Decimal("4900"), gbp_k, "", tok_k2, tok_m) == (True, False)


@pytest.mark.parametrize("a_ctx,b_ctx,expect", [
    ("revenue was 10", "revenue was 12", False),
    ("revenue was 10", "revenue rose from 8 to 12", True),
    ("revenue was 10", "revenue was 12 vs 10", True),
    ("revenue was 10", "revenue was 12 last year", True),
    ("adjusted revenue was 10", "revenue was 12", True),
    ("revenue on a cash basis was 10", "revenue on an accruals basis was 12", True),
    ("statutory revenue was 10", "statutory revenue was 12", False),
])
def test_not_comparable_contexts(a_ctx, b_ctx, expect):
    assert V._not_comparable(a_ctx, b_ctx) is expect
