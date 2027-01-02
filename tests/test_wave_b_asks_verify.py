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


# --- 1. per-page hybrid routing (scripts/answer_ticket.py) ---------------------------

def _at():
    spec = importlib.util.spec_from_file_location(
        "answer_ticket_wave_b", os.path.join(PROJECT_ROOT, "scripts", "answer_ticket.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _screen_routes(routes):
    """A hand-built pdf_screen result['page_routes'] of the screen's shape."""
    pages = [{"page": i, "route": r, "text_chars": 0, "image_objects": 0, "image_area_frac": 0.0}
             for i, r in enumerate(routes, 1)]
    return {"n_pages": len(routes), "pages": pages,
            "ocr_pages": [p["page"] for p in pages if p["route"] in ("SCANNED", "MIXED")],
            "scanned_pages": [p["page"] for p in pages if p["route"] == "SCANNED"]}


def test_one_scanned_cover_page_is_the_only_ocr_page():
    AT = _at()
    info = {"n_pages": 5, "pages_needing_ocr": [1]}
    out = AT.hybrid_pages(info, _screen_routes(["SCANNED", "TEXT", "MIXED", "TEXT", "BLANK"]))
    assert out["pages_needing_ocr"] == [1, 3]                 # the pictures of the mixed page are read, too
    assert out["text_pages"] == [2, 4, 5]
    assert out["page_routes"] == ["SCANNED", "TEXT", "MIXED", "TEXT", "BLANK"]


def test_all_text_page_routes_mean_no_ocr():
    AT = _at()
    out = AT.hybrid_pages({"n_pages": 3, "pages_needing_ocr": []}, _screen_routes(["TEXT", "TEXT", "BLANK"]))
    assert out["pages_needing_ocr"] == [] and out["text_pages"] == [1, 2, 3]


def _bad_routes():
    unknown = _screen_routes(["TEXT", "SCANNED", "TEXT"])
    unknown["pages"][2]["route"] = "UNKNOWN"
    gap = _screen_routes(["TEXT", "SCANNED", "TEXT"])
    gap["pages"][2]["page"] = 7
    return [None,                                            # old screens, RED, or routing failed
            ["TEXT", "SCANNED", "TEXT"],                     # not the screen's shape
            _screen_routes(["TEXT", "SCANNED"]),             # other page count
            unknown,                                         # unknown route
            gap,                                             # pages not 1..n
            {"n_pages": 3}]                                  # no pages list


@pytest.mark.parametrize("i", range(len(_bad_routes())))
def test_invalid_or_absent_page_routes_keep_the_old_behaviour(i):
    AT = _at()
    info = {"n_pages": 3, "pages_needing_ocr": [2, 3]}
    assert AT.hybrid_pages(info, _bad_routes()[i]) is info


# --- 2. compound questions become one ask per clause (ticketgate/answer.py) ----------

@pytest.mark.parametrize("text,parts", [
    ("What is the operating margin for 2031, and which segment contributed most?",
     ["What is the operating margin for 2031", "which segment contributed most?"]),
    ("What was the headcount at year end? How did it change over the year?",
     ["What was the headcount at year end?", "How did it change over the year?"]),
    ("State the total spend for 2031 and explain the main variance.",
     ["State the total spend for 2031", "explain the main variance."]),
    ("Give the closing balance; also confirm whether it was audited.",
     ["Give the closing balance", "confirm whether it was audited."]),
    ("What is the unit cost, and is it within the agreed range?",
     ["What is the unit cost", "is it within the agreed range?"]),
])
def test_compound_questions_split_into_clauses(text, parts):
    assert A.split_clauses(text) == parts
    for p in parts:
        assert p in text                               # verbatim pieces


@pytest.mark.parametrize("text", [
    "What is the profit and loss for 2031?",          # one name joined by "and"
    "What were revenue and costs in 2031?",
    "Which assets and liabilities changed in 2031?",
    "What is the total cost, which includes tax?",     # relative clause, not a second question
    "What is the total for 2031? Use the audited figures only.",   # a constraint, not a second ask
    "Q1. What is the total?",
    "Report total costs for 2031. Preserve the unit and keep signs correct.",
])
def test_single_asks_are_not_split(text):
    assert A.split_clauses(text) == [text]


def _thread(text):
    return [{"id": "M1", "text": text}]


def test_extraction_splits_a_compound_ask_and_renumbers():
    q = "Q1. What is the operating margin for 2031, and which segment contributed most?"
    obj = {"questions": [{"qid": "Q1", "message": "M1", "position": 1, "quote": q,
                          "asks": [{"ask_id": "A1", "quote": q, "ask": "margin and segment", "kind": "deliverable"},
                                   {"ask_id": "A2", "quote": "for 2031", "ask": "use 2031", "kind": "constraint"}]}],
           "instructions": []}
    ext = A.validate_extraction(obj, _thread(q))
    asks = ext.questions[0]["asks"]
    assert [k["ask_id"] for k in asks] == ["A1", "A2", "A3"]
    assert [k["kind"] for k in asks] == ["deliverable", "deliverable", "constraint"]
    assert asks[0]["quote"] == "Q1. What is the operating margin for 2031"
    assert asks[1]["quote"] == "which segment contributed most?"
    assert "split a compound ask" in ext.questions[0]["asks_source"]
    assert ext.problems == []


def test_extraction_keeps_model_asks_that_are_already_atomic():
    q = "What is the operating margin for 2031, and which segment contributed most?"
    asks = [{"ask_id": "A1", "quote": "What is the operating margin for 2031", "ask": "margin", "kind": "deliverable"},
            {"ask_id": "A2", "quote": "which segment contributed most?", "ask": "segment", "kind": "deliverable"}]
    obj = {"questions": [{"qid": "Q1", "message": "M1", "position": 1, "quote": q, "asks": asks}],
           "instructions": []}
    ext = A.validate_extraction(obj, _thread(q))
    assert [(k["ask_id"], k["quote"]) for k in ext.questions[0]["asks"]] == [(k["ask_id"], k["quote"]) for k in asks]
    assert ext.questions[0]["asks_source"] == "model"


def test_python_fallback_whole_question_is_split_too():
    q = "What is the unit cost, and is it within the agreed range?"
    obj = {"questions": [{"qid": "Q1", "message": "M1", "position": 1, "quote": q, "asks": []}], "instructions": []}
    ext = A.validate_extraction(obj, _thread(q))
    assert len(ext.questions[0]["asks"]) == 2
    assert ext.questions[0]["asks_source"].startswith("python fallback")


def test_prompt_states_the_atomic_ask_rule():
    assert "one deliverable ask per clause" in A.RULES_EXTRACT


def test_partial_answer_of_a_split_question_is_not_answered():
    q = "What is the operating margin for 2031, and which segment contributed most?"
    asks = A.split_compound_asks(A.whole_question_ask(q))
    pack, prompt = _pack([_chunk("c1", "The operating margin for 2031 was 12%.")],
                         questions=[{"qid": "Q1", "message": "M1", "position": 1, "quote": q, "asks": asks}])
    cl = _claim("C1", "The operating margin for 2031 was 12%", text="The margin was 12%.", value="12%")
    ans = _ans(answer="The operating margin for 2031 was 12%.", citations=["C1"],
               asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]},
                     {"ask_id": "A2", "status": "not_supported", "claims": []}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "partly"
    assert [k["ask_id"] for k in out["unsupported_asks"]] == ["A2"]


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


# --- request listed only as an instruction (zero questions) --------------------

_REQ_TEXT = ("Hi,\n\nPlease prepare a short overview of the cooling system. Include the main parts "
             "and how they fit together.\n\nUse the attached manual only.\nReply by Friday.\n\nThanks")
_REQ = "Please prepare a short overview of the cooling system. Include the main parts and how they fit together."


def _ins(quote, kind="instruction"):
    return {"kind": kind, "message": "M1", "quote": quote, "applies_to": ["ALL"], "amends": []}


def test_request_listed_as_instruction_becomes_the_question():
    obj = {"questions": [], "instructions": [_ins(_REQ), _ins("Use the attached manual only.", "constraint"),
                                             _ins("Reply by Friday.", "deadline")]}
    ext = A.validate_extraction(obj, _thread(_REQ_TEXT))
    assert ext.problems == []
    assert [q["quote"] for q in ext.questions] == [_REQ]
    q = ext.questions[0]
    assert (q["qid"], q["message"], q["position"]) == ("Q1", "M1", 1)
    assert q["asks_source"].startswith("python fallback: no question extracted")
    assert any(k["kind"] == "deliverable" for k in q["asks"])
    # the promoted request is no longer an instruction; the real constraints stay
    assert [k["quote"] for k in ext.instructions] == ["Use the attached manual only.", "Reply by Friday."]


@pytest.mark.parametrize("quote", [
    "Could you please summarise the test results for the second batch?",
    "Kindly provide the inspection dates for each site.",
    "We need you to explain the change in the reorder level.",
])
def test_polite_request_forms_are_promoted(quote):
    obj = {"questions": [], "instructions": [_ins(quote)]}
    ext = A.validate_extraction(obj, _thread("Hello. " + quote + " Thanks."))
    assert [q["quote"] for q in ext.questions] == [quote]


@pytest.mark.parametrize("quote,kind", [
    ("Use the attached manual only.", "constraint"),
    ("Reply by Friday.", "deadline"),
    ("Please prepare it by Friday.", "deadline"),
    ("Please keep the units as printed.", "instruction"),
    ("Do not round the figures.", "instruction"),
    ("Figures are in thousands unless stated.", "condition"),
])
def test_constraints_and_deadlines_are_never_promoted(quote, kind):
    obj = {"questions": [], "instructions": [_ins(quote, kind)]}
    ext = A.validate_extraction(obj, _thread("Note. " + quote))
    assert ext.questions == []
    assert "no valid question" in ext.problems


def test_fallback_does_nothing_when_a_question_exists():
    text = "What is the pump rating? Please prepare a short overview of the cooling system."
    q = "What is the pump rating?"
    obj = {"questions": [{"qid": "Q1", "message": "M1", "position": 1, "quote": q,
                          "asks": [{"ask_id": "A1", "quote": q, "ask": "rating", "kind": "deliverable"}]}],
           "instructions": [_ins("Please prepare a short overview of the cooling system.")]}
    ext = A.validate_extraction(obj, _thread(text))
    assert [x["quote"] for x in ext.questions] == [q]
    assert ext.questions[0]["asks_source"] == "model"
    assert len(ext.instructions) == 1


def test_promoted_request_must_be_verbatim():
    obj = {"questions": [], "instructions": [_ins("Please prepare a long report on pumps.")]}
    ext = A.validate_extraction(obj, _thread(_REQ_TEXT))
    assert ext.questions == []


def test_ask_kind_follows_the_verb_not_the_model_label():
    from ticketgate import answer as A
    assert A.ask_kind({"ask": "distinguish X from Y", "quote": "Distinguish X from Y", "kind": "constraint"}) == "deliverable"
    assert A.ask_kind({"ask": "keep signs", "quote": "Keep the signs correct", "kind": "constraint"}) == "constraint"
    assert A.ask_kind({"ask": "do not compare", "quote": "Do not compare across years", "kind": "constraint"}) == "constraint"


def test_a_value_on_a_two_year_line_belongs_to_the_year_written_before_it():
    """'in 2031 (£1.2bn, 2030 £1.5bn)': £1.5bn is the 2030 figure, not a 2031 conflict."""
    out, hits = _run("Operating profit in 2031 (£1.2bn, 2030 £1.5bn)")
    assert hits == [], out["flags"]
    out, hits = _run("Operating profit in 2030 (£0.9bn, 2031 £1.5bn)")
    assert len(hits) == 1, out["flags"]


def test_a_chart_caption_does_not_name_every_value_on_the_chart():
    cap = {"chart": {"caption": "Operating profit and other indicators 2031"}}
    pack, prompt = _pack([_chunk("c1", SRC), _chunk("c2", "Staff turnover 2031 4.5\nSite count 2031 17", kind="chart", meta=cap)])
    cl = _claim("C1", "Operating profit in 2031 was £1,200m", text="Operating profit was £1,200m.", value="1,200")
    (out,) = V.verify_answers({"answers": [_ans(answer="Operating profit was £1,200m.", citations=["C1"],
                                                asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    assert not [f for f in out["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)], out["flags"]


def test_a_conflict_is_confirmed_only_when_both_values_are_named_alike():
    """The measure named in another sentence than the value: possible, never confirmed."""
    pack, prompt = _pack([_chunk("c1", "Operating profit was reviewed by the board at its spring meeting. In 2031 the figure was £1,200m."),
                          _chunk("c2", "Operating profit in 2031: £1.5bn")])
    cl = _claim("C1", "Operating profit was reviewed by the board at its spring meeting. In 2031 the figure was £1,200m",
                text="Operating profit was £1,200m in 2031.", value="1,200")
    (out,) = V.verify_answers({"answers": [_ans(answer="Operating profit was £1,200m in 2031.", citations=["C1"],
                                                asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    hits = [f for f in out["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)]
    assert hits and not any(h.endswith(V.CONFIRMED_CONFLICT) for h in hits), out["flags"]
    assert out["status"] == "answered"


def test_each_part_is_searched_in_full_and_presentation_parts_are_not():
    from ticketgate import answering
    whole = "Compare the fleet costs of Alder Trust for 2031; identify any gaps and give page references."
    asks = [{"ask_id": "A1", "quote": "Compare the fleet costs of Alder Trust for 2031", "ask": "compare",
             "search": "Compare the fleet costs  of Alder Trust for 2031", "kind": "deliverable"},
            {"ask_id": "A2", "quote": "identify any gaps", "ask": "identify gaps",
             "search": "What gaps are there in the fleet costs of Alder Trust for 2031?", "kind": "deliverable"},
            {"ask_id": "A3", "quote": "give page references", "ask": "give pages", "search": "", "kind": "deliverable"}]
    got, errs = A.validate_asks(asks, whole)
    assert not errs and [k["ask_id"] for k in got] == ["A1", "A2", "A3"]          # every part is still answered
    queries = {k["ask_id"]: xs for k, xs in answering.ask_queries({"quote": whole, "asks": got})}
    assert queries == {"A1": ["Compare the fleet costs of Alder Trust for 2031"],
                       "A2": ["What gaps are there in the fleet costs of Alder Trust for 2031?", "identify any gaps"]}
    # a reply without the full wording: the part's own words, as before
    got, errs = A.validate_asks([{x: v for x, v in k.items() if x != "search"} for k in asks], whole)
    assert not errs and [xs for _, xs in answering.ask_queries({"quote": whole, "asks": got})] == [[k["quote"]] for k in asks]


def test_a_part_split_by_python_keeps_the_full_wording():
    k = {"ask_id": "A1", "quote": "State the cost; explain the change", "ask": "x", "search": "Alder Trust cost 2031", "kind": "deliverable"}
    assert [x["search"] for x in A.split_compound_asks([k])] == ["Alder Trust cost 2031"] * 2


def test_a_broad_question_gets_more_per_part_and_added_tables_are_never_cut(monkeypatch):
    import uuid

    import test_asked as TA
    from test_answering_wave_a import FakeConn, _mk_chunk
    from ticketgate import answering
    pool = [_mk_chunk(str(uuid.uuid4()), f"Depot paragraph {i}.") for i in range(60)]
    monkeypatch.setattr(TA, "FakeConn", lambda chunks: FakeConn({**chunks, **{c["chunk_id"]: c for c in pool}}))
    seen = {}

    def search(_, query):                # ten hits of its own per search, the last one a table added whole
        first = seen.setdefault(query, 10 * len(seen))
        return {"hits": [{"rank": i, "chunk_id": c["chunk_id"], "kind": "paragraph", "page_physical": 1,
                          "scores": {"rrf": 1.0, **({"expanded": "parent_table"} if i == 10 else {})}}
                         for i, c in enumerate(pool[first:first + 10], 1)],
                "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}
    monkeypatch.setattr(answering, "_retrieve", search)

    def sent(n_parts):
        seen.clear()
        parts = [f"State the cost of depot {i} now" for i in range(n_parts)]
        text = "; ".join(parts) + "?"
        res, _ = TA._run([text], [TA._reply(TA._q("Q1", "M1", text, parts))])
        r = res["retrieval"]["Q1"]
        return len(r["asks"]), len(r["evidence"]) - len(r["text_beside_added"]), len(r["tables_added"])

    assert sent(1) == (0, 8 + 1, 1)                  # one part: the best 8, and the table that came 10th
    assert sent(2) == (2, 8 + 2 * 3 + 3, 3)
    assert sent(4) == (4, 8 + 4 * 5 + 5, 5)          # a broad question: 5 per part


def test_the_text_beside_the_evidence_comes_too_up_to_a_limit():
    from ticketgate import answering

    def c(page, kind="paragraph", text="The scheme holds these assets for the members of the harbour club."):
        return {"part_id": "p", "page_physical": page, "kind": kind, "text": text}
    chunks = {"a": c(1), "b": c(1), "c": c(1), "short": c(1, text="Page 1"), "head": c(1, "heading"),
              "t": c(2, "table"), "u": c(2), "x": c(3), "y": c(3), "z": c(4)}
    assert answering.text_beside(["a", "b", "x", "t"], 8, chunks) == ["c", "u"]
    assert answering.text_beside(["a", "b", "x", "t"], 2, chunks) == ["c"]          # a table far down the list brings nothing
    many = {str(i): c(1, text="x" * 5000) for i in range(6)}
    assert len(answering.text_beside(["0", "1"], 8, many)) == 2


def test_the_other_tables_of_a_page_found_twice_come_too():
    from ticketgate import answering
    def c(kind, page, part="p1"): return {"kind": kind, "page_physical": page, "part_id": part}
    chunks = {"a": c("table", 7), "b": c("table_row", 7), "other": c("table", 7), "text": c("paragraph", 7),
              "once": c("table_row", 8), "not8": c("table", 8), "file2": c("table", 7, "p2"), "mail": c("email_message", None, None)}
    assert answering.other_tables(["a", "b", "once", "mail"], chunks) == ["other"]
