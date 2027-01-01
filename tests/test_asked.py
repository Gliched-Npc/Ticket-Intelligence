"""The question a user typed is always the one answered, whatever the first
model call returns; an email's own request is never passed over in silence.
Made-up hospital and shipping threads, fake model replies, no database."""

from __future__ import annotations

import json
import uuid

import pytest

from test_answering_wave_a import FakeConn, _cfg, _email_chunk, _mk_chunk
from ticketgate import answer as A
from ticketgate import answering
from ticketgate import asked as K
from ticketgate import llm as L

HOSPITAL = ("Hi,\n\nPlease use the trust-only figures.\n\nQ1. How many beds were open in 2031?\n"
            "Q2. State the agency staff cost for 2031.\nQ3. What was the average length of stay?")
EMAIL_QS = [("Q1", "How many beds were open in 2031?"), ("Q2", "State the agency staff cost for 2031."),
            ("Q3", "What was the average length of stay?")]
TYPED = "How many vessels were in dry dock, and which port handled them?"


def _q(qid, msg, quote, asks=None, names=()):
    return {"qid": qid, "message": msg, "position": 1, "quote": quote, "names": list(names),
            "asks": [{"ask_id": f"A{i}", "quote": k, "ask": k, "kind": "deliverable"}
                     for i, k in enumerate(asks or [quote], 1)]}


def _reply(*questions, instructions=()):
    return json.dumps({"questions": list(questions), "instructions": list(instructions)})


def _email(msg="M2"):
    return [_q(qid, msg, quote) for qid, quote in EMAIL_QS]


SCOPE = {"kind": "instruction", "message": "M2", "quote": "Please use the trust-only figures.",
         "applies_to": ["Q1", "Q2", "Q3"], "amends": []}


def _run(texts, replies, typed=True, **kw):
    """answering.run with scripted first-call replies; every answer is the fake's."""
    chunks = [_email_chunk(str(uuid.uuid4()), i, t) for i, t in enumerate(texts)]
    if typed:
        chunks[0]["meta"]["source"] = "dashboard"
    para = _mk_chunk(str(uuid.uuid4()), "Vessels in dry dock: 14. Beds open in 2031: 420. Agency staff cost 2031: 9.")
    conn = FakeConn({c["chunk_id"]: c for c in [*chunks, para]})

    class Ret:
        build_id = para["build_id"]

        def chunks(self):
            return conn.chunks

        def retrieve(self, q):
            return {"hits": [{"rank": 1, "chunk_id": para["chunk_id"], "kind": "paragraph", "page_physical": 1,
                              "scores": {"rrf": 1.0}}],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}

    left, seen = list(replies), []

    def respond(purpose, system, prompt, schema):
        if purpose.startswith("extract"):
            return left.pop(0)
        seen.append((purpose, A.parse_data_block(prompt)))
        return A.fake_responder(purpose, system, prompt, schema)

    cfg = _cfg(fk={"provider": "fake", "model_id": "fk-asked", "daily_cap": 100, "prompt_token_budget": 100000})
    tid = str(uuid.uuid4())
    client = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                         providers={"fake": L.FakeProvider(responder=respond)}, force=True)
    res = answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=Ret(), client=client, log=lambda *_: None, **kw)
    assert left == [], "an expected first call was not made"
    return res, seen


def _quotes(res):
    return [q["quote"] for q in res["extraction"]["questions"]]


# --- a typed question: in run() ---------------------------------------------------

@pytest.mark.parametrize("replies, asks", [
    ([_reply(*_email())], ["How many vessels were in dry dock", "which port handled them?"]),             # omitted
    ([_reply(_q("Q9", "M1", "How many ships were docked?"), *_email())],                                  # bad quote
     ["How many vessels were in dry dock", "which port handled them?"]),
    ([_reply(_q("Q1", "M1", "How many vessels were in dry dock"), _q("Q2", "M1", "which port handled them?"))],  # split
     ["How many vessels were in dry dock", "which port handled them?"]),
    ([_reply(_q("Q9", "M2", TYPED), *_email())], ["How many vessels were in dry dock", "which port handled them?"]),
    ([_reply()], ["How many vessels were in dry dock", "which port handled them?"]),                      # nothing
    (["{}"], ["How many vessels were in dry dock", "which port handled them?"]),                          # wrong shape
    (["no json", "still no json"], ["How many vessels were in dry dock", "which port handled them?"]),
    (["no json", _reply(*_email())], ["How many vessels were in dry dock", "which port handled them?"]),
])
def test_the_typed_question_is_the_one_answered_whatever_the_model_lists(replies, asks):
    res, seen = _run([TYPED, HOSPITAL], replies)            # _run also proves that no other extraction call is made
    assert _quotes(res) == [TYPED] and len(res["answers"]) == 1
    assert [k["quote"] for k in res["extraction"]["questions"][0]["asks"]] == asks
    asked = [d["questions"] for p, d in seen if p == "answer"]
    assert [[q["text"] for q in qs] for qs in asked] == [[TYPED]]


def test_the_models_split_names_and_label_of_the_typed_question_are_kept():
    res, _ = _run([TYPED, HOSPITAL], [_reply(
        *_email(), _q("Q10", "M1", TYPED, ["How many vessels were in dry dock", "which port handled them?"], ["Ships docked"]))])
    (q,) = res["extraction"]["questions"]
    assert (q["qid"], q["quote"], q["names"], q["asks_source"]) == ("Q10", TYPED, ["Ships docked"], "model")
    assert [q["qid"] for q in res["extraction"]["earlier_questions"]] == ["Q1", "Q2", "Q3"]


def test_the_emails_scope_still_reaches_the_answer_to_an_omitted_typed_question():
    """An instruction for every email question governs the typed one; one for a single question does not. A
    message id that is not one is replaced by the only message holding the quote."""
    one = dict(SCOPE, quote="State the agency staff cost for 2031.", applies_to=["Q2"])
    res, seen = _run([TYPED, HOSPITAL], [_reply(*_email(), instructions=[dict(SCOPE, message=SCOPE["quote"]), one])])
    qid = res["extraction"]["questions"][0]["qid"]
    assert [(k["message"], k["applies_to"]) for k in res["extraction"]["instructions"]] == \
        [("M2", ["Q1", "Q2", "Q3", qid]), ("M2", ["Q2"])] and res["extraction"]["dropped"] == []
    assert SCOPE["quote"] in json.dumps(seen[-1][1]["instructions_found_in_thread"])
    assert "agency staff" not in json.dumps(seen[-1][1]["instructions_found_in_thread"])


def test_a_quote_found_in_two_messages_does_not_pick_one():
    ids = {"M1": {"text": "Use net figures."}, "M2": {"text": "Use net figures."}}
    assert A._message_of({"message": "?", "quote": "Use net figures."}, ids) == "?"


def test_a_typed_text_with_several_questions_loses_none():
    text = "What was the fuel cost in 2031? How many crew were employed?"
    a, b = "What was the fuel cost in 2031?", "How many crew were employed?"
    assert _quotes(_run([text, HOSPITAL], [_reply(_q("Q1", "M1", a), _q("Q2", "M1", b))])[0]) == [a, b]
    res, _ = _run([text, HOSPITAL], [_reply(_q("Q1", "M1", a))])                         # the second was left out
    assert _quotes(res) == [text]
    assert [k["quote"] for k in res["extraction"]["questions"][0]["asks"]] == [a, b]


def test_numbered_lines_are_separate_questions_and_nothing_else_is():
    a, b = "Report the fuel cost in 2031. Explain the change ?", "How many crew were employed?"
    assert K.numbered_items(f"1.{a}\n2.{b}") == [(1, a), (2, b)]                        # no space after the dot
    assert K.typed_text(f" 1) Report the fuel cost in 2031.\n  Explain the  change ?\n\n2) {b}") == f"1. {a}\n2. {b}"
    for one in (f"1. {a} 2. {b}", f"Look at the crew:\n1. {a}\n2. {b}", f"Q10. {a}\n{b}", f"1. {a}\n{b}",
                f"1. {a}\n2.5m was spent. Why?", f"{a}\n{b}", f"1. {a}\n2. Thanks"):
        assert K.numbered_items(one) == [] and K.typed_text(one) == " ".join(one.split())


def test_each_numbered_question_is_answered_on_its_own_whatever_the_model_lists():
    a, b = "Report the fuel cost in 2031. Explain the change ?", "How many crew were employed?"
    text = f"1. {a}\n2. {b}"
    for reply in (_reply(*_email()), _reply(*_email(), _q("Q4", "M1", a), _q("Q5", "M1", b)),
                  _reply(*_email(), _q("Q4", "M1", a)), _reply(*_email(), _q("Q4", "M1", text))):
        res, seen = _run([text, HOSPITAL], [reply])
        assert _quotes(res) == [a, b] and [x["question"]["quote"] for x in res["answers"]] == [a, b]
        assert len({q["qid"] for q in res["extraction"]["questions"]} | {"Q1", "Q2", "Q3"}) == 5
        assert [[q["text"] for q in d["questions"]] for p, d in seen if p == "answer"] in ([[a], [b]], [[a, b]])
    # the email's scope reaches the one the model left out too
    res, _ = _run([text, HOSPITAL], [_reply(*_email(), _q("Q4", "M1", a), instructions=[dict(SCOPE, applies_to=["Q1", "Q2", "Q3", "Q4"])])])
    assert set(res["extraction"]["instructions"][0]["applies_to"]) >= {q["qid"] for q in res["extraction"]["questions"]}


# --- a typed text that points at the email ------------------------------------------

def test_typed_pointers_answer_the_emails_questions():
    pseudo = _q("Q9", "M1", "Answer the questions below")
    res, _ = _run(["Answer the questions below", HOSPITAL], [_reply(pseudo, *_email())])
    assert _quotes(res) == [q for _, q in EMAIL_QS]
    res, _ = _run(["Answer Q3 from the email", HOSPITAL], [_reply(*_email())])
    assert _quotes(res) == [EMAIL_QS[2][1]] and len(res["extraction"]["earlier_questions"]) == 2
    res, _ = _run(["Answer Q2 from the email and tell me the fuel cost", HOSPITAL], [_reply(*_email())])
    assert _quotes(res) == ["tell me the fuel cost", EMAIL_QS[1][1]]


def test_a_named_question_the_model_left_out_is_asked_for_again_then_said():
    short, full = _reply(*_email()[:2]), _reply(*_email())
    assert _quotes(_run(["Answer question 3 in the email", HOSPITAL], [short, full])[0]) == [EMAIL_QS[2][1]]
    with pytest.raises(answering.AnsweringError, match="question 3 of the email"):
        _run(["Answer question 3 in the email", HOSPITAL], [short, short])
    res, _ = _run(["Answer questions 2 and 3 in the email", HOSPITAL], [short, short])
    assert _quotes(res) == [EMAIL_QS[1][1]] and res["extraction"]["unlisted_requests"] == ["question 3 of the email"]
    assert any(f.startswith(answering.FLAG_UNLISTED) for f in res["answers"][0]["flags"])


@pytest.mark.parametrize("text, want", [
    ("Answer the questions below", ([], [])),
    ("please answer all questions", ([], [])),
    ("Can you answer the questions in the email using group figures?", ([], [])),
    ("Give me the answers to the questions asked in the forwarded message.", ([], [])),
    ("Reply to the email below.", ([], [])),
    ("see below", ([], [])),
    ("Answer Q3", ([3], [])),
    ("Q3 from the email?", ([3], [])),
    ("Please answer questions 2, 4 and 6 to 8 from the email", ([2, 4, 6, 7, 8], [])),
    ("Answer the questions in the email. Also, what was the fuel cost?", ([], ["what was the fuel cost?"])),
    # the typed text asks its own question
    ("What was Q3 revenue?", None),
    ("Answer Q3 revenue growth", None),
    ("What was the total in Q3 2031 and Q4 2031?", None),
    ("How did costs change from this year to the previous year?", None),
    ("What does the note below the balance sheet say?", None),
    ("Answer the questions below: 1. How many beds were open? 2. What was the fuel cost?", None),
    ("Answer this question: how many crew were employed?", None),
    ("Which points did the auditor raise in the letter?", None),
    ("Review the fuel cost and explain the change", None),
    ("Check the email thread for the approval date", None),
    ("Who answers the questions of passengers on board?", None),
    ("Beds open", None),
])
def test_what_points_at_the_email_and_what_does_not(text, want):
    assert K.pointer(text) == want


def test_a_question_number_is_the_printed_one_or_else_the_nth():
    thread = [{"id": "M1", "position": 1, "text": "Answer Q2"},
              {"id": "M2", "position": 2, "text": "2. Fuel cost?\n3. Crew size?"},
              {"id": "M3", "position": 3, "text": "Any news? How many beds?"}]
    qs = [_q("A", "M2", "Crew size?"), _q("B", "M2", "Fuel cost?"), _q("C", "M3", "How many beds?"), _q("D", "M3", "Any news?")]
    assert K.numbered(qs, thread, 2)["qid"] == "B" and K.numbered(qs, thread, 1) is None
    assert K.numbered(qs[2:], thread, 2)["qid"] == "C" and K.numbered(qs[2:], thread, 3) is None


# --- an ordinary email ---------------------------------------------------------------

LATEST = "Thanks for the draft. How many vessels were in dry dock?"


def test_a_latest_message_that_asks_is_not_passed_over():
    old = [_q("Q1", "M2", EMAIL_QS[0][1])]
    asked = _q("Q2", "M1", "How many vessels were in dry dock?")
    res, _ = _run([LATEST, HOSPITAL], [_reply(*old), _reply(asked, *old)], typed=False)
    assert _quotes(res) == ["How many vessels were in dry dock?"] and res["extraction"]["unlisted_requests"] == []
    res, _ = _run([LATEST, HOSPITAL], [_reply(*old), _reply(*old)], typed=False)          # left out twice: said
    assert _quotes(res) == [EMAIL_QS[0][1]]
    assert res["extraction"]["unlisted_requests"] == ["How many vessels were in dry dock?"]
    assert any("How many vessels" in f and f.startswith(answering.FLAG_UNLISTED) for f in res["answers"][0]["flags"])


def test_a_numbered_request_left_out_is_asked_for_again():
    res, _ = _run([HOSPITAL], [_reply(*_email("M1")[:2]), _reply(*_email("M1"))], typed=False)
    assert _quotes(res) == [q for _, q in EMAIL_QS]


@pytest.mark.parametrize("latest", [
    "Please use the 2031 figures.", "Can you take a look at this? See below.", "Please answer the questions below.",
    "Approved. 1. Fleet report is attached. 2. The dock list follows.",
])
def test_a_latest_message_that_asks_nothing_of_its_own_costs_no_extra_call(latest):
    res, _ = _run([latest, HOSPITAL], [_reply(*_email())], typed=False)
    assert _quotes(res) == [q for _, q in EMAIL_QS] and res["extraction"]["unlisted_requests"] == []


def test_replaying_an_older_run_makes_no_new_check():
    res, _ = _run([LATEST, HOSPITAL], [_reply(*_email())], typed=False, earlier_questions="answer")
    assert res["extraction"]["unlisted_requests"] == []


@pytest.mark.parametrize("text", ["Review the points raised in the ward inspection section",
                                  "Answer the questions in the appendix", "Check the items in table 4"])
def test_a_place_in_the_document_is_not_the_email(text):
    assert K.pointer(text) is None
    assert K.pointer("Answer the questions below in millions") == ([], [])
