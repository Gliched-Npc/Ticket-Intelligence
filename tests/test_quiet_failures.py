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


@pytest.mark.parametrize("text,status", [
    ("The total is (£920m).", "answered"), ("The total is (920).", "answered"), ("The total is (£920 million).", "answered"),
    ("The total is £920m.", "partly"), ("The total (£920m at year end) is given.", "partly")])
def test_a_minus_in_brackets_with_its_unit_is_a_minus(text, status):
    pack, prompt = _pack([_chunk("c1", "Costs (900) and (20), together (920)")])
    calc = _calc("sum", _op("item", "(900)"), _op("item", "(20)"), result="(920)")
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=["C1"], calculations=[calc]))
    assert a["status"] == status and (V.FLAG_WRONG_SUM in a["flags"]) == (status == "partly"), a["flags"]


def test_a_difference_taken_the_other_way_round_is_not_a_wrong_sum():
    pack, prompt = _pack([_chunk("c1", "Costs 900 and 920")])
    calc = _calc("difference", _op("a", "900"), _op("b", "920"), result="20")
    (a,) = _verify(pack, prompt, _ans(answer="The difference is 20.", citations=["C1"], calculations=[calc]))
    assert V.FLAG_WRONG_SUM not in a["flags"] and a["status"] == "answered", a["flags"]


# --- a rule only the model says it followed -------------------------------------------------------------

def test_a_rule_python_cannot_check_is_named():
    q = {"qid": "Q1", "message": "M1", "position": 1, "quote": "Q1. What is the total? Write it formally.",
         "asks": [{"ask_id": "A1", "quote": "What is the total?", "ask": "the total", "kind": "deliverable"},
                  {"ask_id": "A2", "quote": "Write it formally.", "ask": "write it formally", "kind": "constraint"}]}
    pack, prompt = _pack([_chunk("c1", COSTS)], questions=[q])
    asks = _asks(_claim("C1", COSTS)) + [{"ask_id": "A2", "status": "supported", "claims": []}]
    (a,) = _verify(pack, prompt, _ans(answer="Costs were 900 in 2031. It is given formally.", citations=["C1"], asks=asks))
    assert a["status"] == "answered", a["flags"]
    assert f"{V.FLAG_RULE_NOT_CHECKED}: write it formally" in a["flags"]


# --- the size limit counts the whole prompt ---------------------------------------------------------------

def _long_pack():
    return _pack([_chunk(f"c{i}", f"Part {i} " + "word " * 200) for i in range(1, 7)])[0]


def _words(s: str) -> int:
    return len(s.split())


def test_the_note_of_a_correction_counts_towards_the_limit():
    plain, _ = answering._answer_prompt_fn(_long_pack(), None)(10 ** 6, _words, L.ModelSpec("k", "fake", "m", {}))
    budget = _words(plain) + 10
    pack = _long_pack()
    prompt, meta = answering._answer_prompt_fn(pack, "fix " * 300)(budget, _words, L.ModelSpec("k", "fake", "m", {}))
    assert _words(prompt) == meta["tokens_counted"] <= budget
    assert meta["reduced"] == ["Q1"] and prompt.count("fix") >= 300      # evidence made room, and that is recorded


def test_a_note_that_cannot_fit_is_refused():
    prompt, meta = answering._answer_prompt_fn(_long_pack(), "fix " * 10 ** 4)(
        9000, _words, L.ModelSpec("k", "fake", "m", {}))
    assert prompt is None and "exceeds the budget" in meta["reason"]


def test_a_corrected_answer_keeps_the_mark_that_evidence_was_dropped():
    text = "Q1. What is revenue?"
    email = _email_chunk(str(uuid.uuid4()), 0, text)
    first = _mk_chunk(str(uuid.uuid4()), "Revenue was 500.", page=1)
    more = [_mk_chunk(str(uuid.uuid4()), f"Other {i} " + "word " * 700, page=i) for i in range(2, 6)]
    chunks = {c["chunk_id"]: c for c in [email, first, *more]}
    conn = FakeConn(chunks)

    class _Ret:
        build_id = first["build_id"]

        def chunks(self):
            return chunks

        def retrieve(self, query, *, include_email=True):
            return {"hits": [{"rank": i, "chunk_id": c["chunk_id"], "kind": c["kind"], "page_physical": i,
                              "scores": {"rrf": 1.0}} for i, c in enumerate([first, *more], 1)],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}

    def answer(quote):
        claim = dict(dict.fromkeys(A.CLAIM_FIELDS, ""), text="Revenue was 500.", citation="C1", quote=quote,
                     value="500", value_type="number")
        return json.dumps({"answers": [dict(_ans(answer="Revenue was 500.", citations=["C1"]), conflicts=[],
                                            asks=[{"ask_id": "A1", "status": "supported", "claims": [claim]}])]})
    ext = json.dumps({"instructions": [], "questions": [
        {"qid": "Q1", "message": "M1", "position": 1, "quote": text,
         "asks": [{"ask_id": "A1", "quote": "What is revenue?", "ask": "revenue", "kind": "deliverable"}]}]})
    fake = L.FakeProvider(script=[ext, answer("Revenue was 500 in all."), answer("Revenue was 500.")])
    rules = len(A.RULES_ANSWER.split())
    cfg = _cfg(fk={"provider": "fake", "model_id": "fk-red", "daily_cap": 100, "prompt_token_budget": rules + 1500})
    tid = str(uuid.uuid4())
    client = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg, providers={"fake": fake}, force=True)
    res = answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=_Ret(), client=client, log=lambda *_: None)
    (a,) = res["answers"]
    assert [c["purpose"] for c in res["calls"]] == ["extract", "answer", "answer_repair_verify"]
    assert a["status"] == "answered" and V.FLAG_REDUCED in a["flags"], a["flags"]


# --- images leave only when the setting says so -------------------------------------------------------------

@pytest.mark.parametrize("setting,provider,replay,sent", [
    (False, "gemini", False, False), (True, "gemini", False, True), (True, "ollama", False, True),
    (True, "fake", False, False), (True, "gemini", True, False)])
def test_an_identifier_image_is_sent_only_when_the_setting_is_on(setting, provider, replay, sent):
    may = _answer_ticket_module().may_send_identifier_images
    assert may({"document_quality": {"gemini_tiebreaker": setting}}, provider, replay) is sent


def test_the_setting_is_off_in_the_config_and_off_when_it_is_missing():
    may = _answer_ticket_module().may_send_identifier_images
    assert may(L.load_config(), "gemini", False) is False
    assert may({}, "gemini", False) is False


# --- a stored reply is reused only for the same model settings ------------------------------------------------

def _model(**settings):
    return dict({"provider": "fake", "model_id": "fk-set", "daily_cap": 100, "prompt_token_budget": 1000}, **settings)


def _call(conn, cfg, script, **kw):
    fake = L.FakeProvider(script=list(script))
    c = L.LLMClient(conn, user_id="u", ticket_id=TID, profile="t", config=cfg, providers={"fake": fake}, **kw)
    return c.call("probe", "sys", {"type": "object"}, _simple())


TID = str(uuid.uuid4())


@pytest.mark.parametrize("change,reused", [
    ({}, True), ({"daily_cap": 5}, True), ({"display_name": "Another name"}, True), ({"num_ctx_note": "why"}, True),
    ({"max_output_tokens": 50}, False), ({"num_ctx": 9000}, False), ({"thinking": True}, False)])
def test_a_stored_reply_is_reused_only_for_the_same_settings(change, reused):
    conn = FakeConn()
    _call(conn, _cfg(fk=_model(max_output_tokens=100)), ['{"n": 1}'])
    r = _call(conn, _cfg(fk=_model(**{"max_output_tokens": 100, **change})), ['{"n": 2}'])
    assert r.replayed is reused and r.text == ('{"n": 1}' if reused else '{"n": 2}')


def test_a_reply_stored_before_settings_were_recorded_is_used_only_by_replay_only():
    conn, cfg = FakeConn(), _cfg(fk=_model(max_output_tokens=100))
    _call(conn, cfg, ['{"n": 1}'])
    row = conn.llm_rows[0]
    spec = L.ModelSpec("fk", "fake", "fk-set", cfg["models"]["fk"])
    c = L.LLMClient(conn, user_id="u", ticket_id=TID, profile="t", config=cfg)
    row["request_sha256"] = c.request_sha256(spec, "sys", "TASK: probe\nhello", {"type": "object"}, dict(c.params),
                                           settings=False)
    assert _call(conn, cfg, [], replay_only=True).text == '{"n": 1}'
    assert _call(conn, cfg, ['{"n": 2}']).text == '{"n": 2}'
