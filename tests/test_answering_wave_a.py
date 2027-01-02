"""Unit tests for Wave A fixes across llm.py, answer.py, answering.py, charts.py, and answer_ticket.py."""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import sys
import types as py_types
import uuid
from contextlib import contextmanager

import pytest

from ticketgate import answer as A
from ticketgate import answering
from ticketgate import charts as CH
from ticketgate import docmodel as D
from ticketgate import llm as L
from ticketgate import ragstore as R


# ---------------------------------------------------------------------------
# In-memory fake DB connection supporting tg.llm_calls / tg.chart_readings / tg.read_chunks
# ---------------------------------------------------------------------------

class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    def __init__(self, chunks: dict[str, dict] | None = None):
        self.llm_rows: list[dict] = []
        self.chart_rows: list[dict] = []
        self.chunks = chunks or {}

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql: str, params=()):
        if "INSERT INTO tg.llm_calls" in sql:
            (cid, tid, user, purpose, provider, model, prm, req, psha, sysp, prompt,
             schema, resp, rsha, counted, tin, tout, tthink, lat, attempt, sent,
             outcome, fb, fbr, replay_of, err) = params
            self.llm_rows.append({
                "call_id": str(cid), "ticket_id": str(tid), "created_by": user,
                "created_at": dt.datetime.now(dt.timezone.utc),
                "purpose": purpose, "provider": provider, "model": model,
                "params": prm.obj if hasattr(prm, "obj") else prm,
                "request_sha256": req, "prompt_sha256": psha,
                "response": resp, "response_sha256": rsha,
                "tokens_counted": counted, "tokens_in": tin, "tokens_out": tout,
                "tokens_thinking": tthink, "latency_ms": lat, "attempt": attempt,
                "sent": bool(sent), "outcome": outcome, "fallback": bool(fb),
                "fallback_reason": fbr, "replay_of": str(replay_of) if replay_of else None,
                "error": err,
            })
            return _Cursor([])
        if "tg.find_llm_replay" in sql:
            _, _, req = params
            for r in self.llm_rows:
                if r["request_sha256"] == req and r["outcome"] == "ok":
                    return _Cursor([(r["call_id"], r["response"], r["tokens_in"],
                                     r["tokens_out"], r["tokens_thinking"])])
            return _Cursor([])
        if "tg.llm_calls_sent_since" in sql:
            model, since = params
            n = sum(1 for r in self.llm_rows
                    if r["model"] == model and r["sent"] and r["created_at"] >= since)
            return _Cursor([(n,)])
        if "tg.read_llm_calls" in sql:
            if "WHERE prompt_sha256" in sql:
                _, _, h, model, provider = params
                for r in self.llm_rows:
                    if (r["prompt_sha256"] == h and r["model"] == model
                            and r["provider"] == provider and r["outcome"] == "ok"
                            and r["tokens_counted"] is not None):
                        return _Cursor([(r["tokens_counted"],)])
                return _Cursor([])
            return _Cursor([])
        if "INSERT INTO tg.chart_readings" in sql:
            (rid, tid, bid, scid, cid, user, isha, label, text, tsha, reading) = params
            self.chart_rows.append({
                "reading_id": str(rid), "build_id": str(bid),
                "source_chunk_id": str(scid), "call_id": str(cid),
                "created_at": dt.datetime.now(dt.timezone.utc),
                "image_sha256": isha, "label": label, "text": text,
                "text_sha256": tsha, "reading": reading.obj if hasattr(reading, "obj") else reading,
            })
            return _Cursor([])
        if "tg.read_chart_readings" in sql:
            _, _, bid = params
            rows = []
            for r in self.chart_rows:
                if r["build_id"] == str(bid):
                    rows.append((r["reading_id"], r["build_id"], r["source_chunk_id"],
                                 r["call_id"], r["created_at"], r["image_sha256"],
                                 r["label"], r["text"], r["text_sha256"], r["reading"]))
            return _Cursor(rows)
        if "tg.chart_calls_sent" in sql:
            n = sum(1 for r in self.llm_rows if r["purpose"] == "chart_read" and r["sent"])
            return _Cursor([(n,)])
        if "tg.read_chunks" in sql:
            ids = params[3]
            want = {str(x) for x in ids} if ids is not None else None
            rows = []
            for cid, c in self.chunks.items():
                if want is not None and cid not in want:
                    continue
                rows.append(tuple(c[col] if col in c else None for col in R.CHUNK_COLS))
            return _Cursor(rows)
        raise AssertionError(f"unexpected SQL in FakeConn: {sql}")


def _cfg(**models):
    cfg = copy.deepcopy(L.load_config())
    cfg["models"].update(models)
    cfg["profiles"]["t"] = {"chain": list(models)}
    return cfg


def _simple(prompt="TASK: probe\nhello"):
    def make(budget, count, spec):
        n = count(prompt)
        if n > budget:
            return None, {"reason": "over budget", "tokens_counted": n}
        return prompt, {"tokens_counted": n, "chunk_ids": []}
    return make


def _mk_chunk(cid: str, text: str, *, kind: str = "paragraph", page: int = 1,
              part_id: str = "p1", meta: dict | None = None, quality: str = "text_layer",
              msg_ref: str | None = None) -> dict:
    bid = str(uuid.uuid4())
    return {
        "build_id": bid,
        "chunk_id": cid,
        "document_id": None if kind == "email_message" else "doc1",
        "message_ref": msg_ref,
        "part_id": None if kind == "email_message" else part_id,
        "part_sha256": None,
        "page_physical": None if kind == "email_message" else page,
        "page_printed": None if kind == "email_message" else str(page),
        "bbox": None,
        "kind": kind,
        "text": text,
        "text_norm": D.clean_text(text),
        "text_sha256": D.sha256_text(text),
        "token_count": len(text.split()),
        "quality_class": quality,
        "quality_flags": [],
        "provenance": "test",
        "meta": meta or {},
        "has_tsv": True,
        "text_search": D.search_norm(text),
    }


def _email_chunk(cid: str, pos: int, text: str, sender: str = "Alice <a@example.test>",
                 date: str = "Mon, 1 Jan 2031 09:00:00 +0000") -> dict:
    return _mk_chunk(cid, text, kind="email_message", msg_ref=f"ref-{cid}", meta={
        "thread_position": pos, "header_from": sender, "header_date_raw": date,
        "source": "mime", "header_message_id": f"<{cid}@example.test>", "own_text": text,
    })


# ---------------------------------------------------------------------------
# 1. ticketgate/llm.py
# ---------------------------------------------------------------------------

def test_gemini_provider_sets_http_timeouts_and_empty_whitespace_raises(monkeypatch):
    captured = {}

    class _FakeModels:
        def count_tokens(self, *, model, contents, config=None):
            captured["count_config"] = config
            return py_types.SimpleNamespace(total_tokens=42)

        def generate_content(self, *, model, contents, config=None):
            captured["gen_config"] = config
            return py_types.SimpleNamespace(
                usage_metadata=py_types.SimpleNamespace(
                    prompt_token_count=10, candidates_token_count=0, thoughts_token_count=0
                ),
                candidates=[py_types.SimpleNamespace(finish_reason="STOP")],
                text="   ",
            )

    class _FakeClient:
        def __init__(self, *, api_key, http_options=None):
            captured["client_http"] = http_options
            self.models = _FakeModels()

    import google.genai as genai
    monkeypatch.setattr(genai, "Client", _FakeClient)

    prov = L.GeminiProvider("secret-test-key")
    spec = L.ModelSpec(key="g", provider="gemini", model_id="gemini-test", cfg={"max_output_tokens": 100})
    assert captured["client_http"].timeout == 300_000
    assert prov.count_tokens(spec, "sys", "hi") == 42
    assert captured["count_config"].http_options.timeout == 30_000
    with pytest.raises(L.ProviderError, match="empty response"):
        prov.generate(spec, "sys", "hi", {"type": "object"}, {"temperature": 0, "candidate_count": 1, "seed": 0})
    assert captured["gen_config"].http_options.timeout == 120_000


def test_replay_checked_before_counting_fallback_chain():
    class _CountingProv:
        name = "gemini"

        def __init__(self):
            self.counts = []
            self.gens = 0

        def secrets(self):
            return []

        def count_tokens(self, spec, system, prompt):
            self.counts.append(spec.model_id)
            return 10

        def generate(self, spec, system, prompt, schema, params, images=None):
            self.gens += 1
            return {"text": '{"ok": 1}', "tokens_in": 10, "tokens_out": 2,
                    "tokens_thinking": None, "finish": "STOP"}

    conn = FakeConn()
    tid = str(uuid.uuid4())
    cfg = _cfg(
        g1={"provider": "gemini", "model_id": "gem-1", "daily_cap": 100, "prompt_token_budget": 10},
        g2={"provider": "gemini", "model_id": "gem-2", "daily_cap": 100, "prompt_token_budget": 10},
    )
    prov = _CountingProv()
    c1 = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg, providers={"gemini": prov})
    r1 = c1.call("probe", "sys", {"type": "object"}, _simple("TASK: probe\n" + "word " * 20))
    assert not r1.replayed and prov.gens == 1
    assert "gem-1" in prov.counts

    # Second run with replay: gem-1 replays immediately; gem-2 count_tokens is NEVER called
    prov2 = _CountingProv()
    c2 = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg, providers={"gemini": prov2})
    r2 = c2.call("probe", "sys", {"type": "object"}, _simple("TASK: probe\n" + "word " * 20))
    assert r2.replayed and r2.text == '{"ok": 1}'
    assert prov2.counts == [] and prov2.gens == 0

    # With force=True, primary succeeds -> fallback gem-2 count_tokens is NEVER called
    prov3 = _CountingProv()
    c3 = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                     providers={"gemini": prov3}, force=True)
    r3 = c3.call("probe", "sys", {"type": "object"}, _simple("TASK: probe\n" + "word " * 20))
    assert not r3.replayed and prov3.counts == ["gem-1"] and prov3.gens == 1


def test_skip_remote_count_tokens_under_75_pct_and_retry_count_tokens_on_transient():
    class _FlakyCountProv:
        name = "gemini"

        def __init__(self, fail_n=0):
            self.fail_n = fail_n
            self.count_calls = 0

        def secrets(self):
            return []

        def count_tokens(self, spec, system, prompt):
            self.count_calls += 1
            if self.count_calls <= self.fail_n:
                raise L.TransientError("HTTP 503: temporary")
            return 15

        def generate(self, spec, system, prompt, schema, params, images=None):
            return {"text": '{"ok": 1}', "tokens_in": 15, "tokens_out": 2,
                    "tokens_thinking": None, "finish": "STOP"}

    conn = FakeConn()
    tid = str(uuid.uuid4())
    # Case 1: local estimate << 0.75 * 200_000 -> skips remote count_tokens
    prov1 = _FlakyCountProv()
    cfg1 = _cfg(g1={"provider": "gemini", "model_id": "gem-fast", "daily_cap": 100, "prompt_token_budget": 200_000})
    c1 = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg1,
                     providers={"gemini": prov1}, force=True)
    c1.call("probe", "sys", {"type": "object"}, _simple("TASK: probe\nhi"))
    assert prov1.count_calls == 0 and c1.disclosure_record()["count_token_requests"] == 0

    # Case 2: local estimate >= 0.75 * budget (budget=20) -> runs count_tokens inside retry loop with jitter
    slept = []
    prov2 = _FlakyCountProv(fail_n=2)
    cfg2 = _cfg(g2={"provider": "gemini", "model_id": "gem-tight", "daily_cap": 100, "prompt_token_budget": 20})
    c2 = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg2,
                     providers={"gemini": prov2}, sleep=slept.append, force=True)
    r2 = c2.call("probe", "sys", {"type": "object"}, _simple("TASK: probe\n" + "a" * 80))
    assert r2.text == '{"ok": 1}' and prov2.count_calls == 3 and len(slept) == 2
    for s, w in zip(slept, cfg2["retry"]["backoff_seconds"]):
        assert 0.5 * w <= s <= min(1.5 * w, cfg2["retry"]["max_wait_seconds"])


def test_empty_response_retried_once_and_disclosure_bytes_accounted():
    conn = FakeConn()
    tid = str(uuid.uuid4())
    cfg = _cfg(fk={"provider": "fake", "model_id": "fk-empty", "daily_cap": 5, "prompt_token_budget": 1000})
    fake = L.FakeProvider(script=[L.ProviderError("empty response (finish reason STOP)"), '{"ok": 1}'])
    slept = []
    c = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                    providers={"fake": fake}, sleep=slept.append, force=True)
    r = c.call("probe", "sys", {"type": "object"}, _simple("TASK: probe\nhi"))
    assert r.text == '{"ok": 1}' and len(fake.sent) == 2 and len(slept) == 1
    d = c.disclosure_record()
    expected_per_call = len(b"sysTASK: probe\nhi")
    assert d["calls_sent"] == 1 and d["calls_failed_attempts"] == 1
    assert d["bytes_sent"] == 2 * expected_per_call
    # Only the successful call counts against daily_cap
    assert c.sent_today(c.chain()[0]) == 1

    # Two empty responses in a row -> retried at most once, second fails cleanly
    fake2 = L.FakeProvider(script=[
        L.ProviderError("empty response (finish reason STOP)"),
        L.ProviderError("empty response (finish reason STOP)"),
    ])
    c2 = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                     providers={"fake": fake2}, sleep=lambda s: None, force=True)
    with pytest.raises(L.AllModelsFailed, match="empty response"):
        c2.call("probe", "sys", {"type": "object"}, _simple("TASK: probe\nhi"))
    assert len(fake2.sent) == 2
    assert c2.disclosure_record()["bytes_sent"] == 2 * expected_per_call


def test_transient_429_503_do_not_burn_daily_cap():
    conn = FakeConn()
    tid = str(uuid.uuid4())
    cfg = _cfg(
        fk_a={"provider": "fake", "model_id": "fk-cap-a", "daily_cap": 2, "prompt_token_budget": 1000},
        fk_b={"provider": "fake", "model_id": "fk-cap-b", "daily_cap": 2, "prompt_token_budget": 1000},
    )
    fake = L.FakeProvider(script=[
        L.RateLimited("HTTP 429", retry_after=1.0),
        L.TransientError("HTTP 503"),
        L.TransientError("HTTP 503"),
        L.TransientError("HTTP 503"),
        '{"ok": "b"}',
        '{"ok": "a2"}',
    ])
    c = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                    providers={"fake": fake}, sleep=lambda s: None, force=True)
    r1 = c.call("probe", "sys", {"type": "object"}, _simple())
    assert r1.model == "fk-cap-b" and c.sent_today(c.chain()[0]) == 0
    # Primary fk_a still has its full daily_cap=2 available!
    r2 = c.call("probe", "sys", {"type": "object"}, _simple())
    assert r2.model == "fk-cap-a" and r2.text == '{"ok": "a2"}' and c.sent_today(c.chain()[0]) == 1


# ---------------------------------------------------------------------------
# 2. ticketgate/answer.py & ticketgate/answering.py
# ---------------------------------------------------------------------------

def test_select_questions_resilience_for_brief_below_note():
    thread = [
        {"id": "M1", "position": 1, "text": "Hi team, can you take a look at this? See below."},
        {"id": "M2", "position": 2, "text": "What were total operating costs in 2031?"},
    ]
    qs = [
        {"qid": "Q1", "message": "M1", "position": 1, "quote": "Hi team, can you take a look at this?"},
        {"qid": "Q2", "message": "M2", "position": 1, "quote": "What were total operating costs in 2031?"},
    ]
    kept, earlier = A.select_questions(qs, thread)
    assert [q["qid"] for q in kept] == ["Q1", "Q2"] and earlier == []

    # Out-of-order thread list with position still identifies M1 (position=1)
    kept2, earlier2 = A.select_questions(
        [{"qid": "Q1", "message": "M1", "position": 1, "quote": "What is X?"},
         {"qid": "Q2", "message": "M2", "position": 1, "quote": "Earlier Q?"}],
        [{"id": "M2", "position": 2, "text": "Earlier Q?"},
         {"id": "M1", "position": 1, "text": "Please answer:\nWhat is X?"}],
    )
    assert [q["qid"] for q in kept2] == ["Q1"] and [q["qid"] for q in earlier2] == ["Q2"]


def test_extract_repair_accepts_cleaner_merged_extraction():
    cid = str(uuid.uuid4())
    email = _email_chunk(cid, 0, "Q1. What was total expenditure in 2031?")
    para = _mk_chunk(str(uuid.uuid4()), "Total expenditure in 2031 was 900.")
    conn = FakeConn({email["chunk_id"]: email, para["chunk_id"]: para})
    tid = str(uuid.uuid4())

    class _Ret:
        build_id = para["build_id"]

        def chunks(self):
            return conn.chunks

        def retrieve(self, q):
            return {"hits": [{"rank": 1, "chunk_id": para["chunk_id"], "kind": "paragraph",
                              "page_physical": 1, "scores": {"rrf": 1.0}}],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}

    # Extract 1 returns 2 questions with an invalid duplicate qid / bad ask problem;
    # extract_repair merges/cleans into 1 clean question with 0 problems -> MUST be accepted.
    bad_ext = json.dumps({
        "questions": [
            {"qid": "Q1", "message": "M1", "position": 1, "quote": "Q1. What was total expenditure in 2031?",
             "asks": []},  # invalid empty asks -> problem
            {"qid": "Q1", "message": "M1", "position": 1, "quote": "Q1. What was total expenditure in 2031?",
             "asks": [{"ask_id": "A1", "quote": "What was total expenditure in 2031?",
                       "ask": "expenditure", "kind": "deliverable"}]},  # duplicate qid -> dropped with problem
        ],
        "instructions": [],
    })
    clean_ext = json.dumps({
        "questions": [
            {"qid": "Q1", "message": "M1", "position": 1, "quote": "Q1. What was total expenditure in 2031?",
             "asks": [{"ask_id": "A1", "quote": "What was total expenditure in 2031?",
                       "ask": "total expenditure", "kind": "deliverable"}]},
        ],
        "instructions": [],
    })
    ans = json.dumps({"answers": [{
        "qid": "Q1", "status": "answered", "answer": "Total expenditure in 2031 was 900.",
        "citations": ["C1"], "calculations": [], "instructions_applied": [], "quality_notes": [],
        "missing_evidence": [], "conflicts": [],
        "asks": [{"ask_id": "A1", "status": "supported", "claims": [{
            "text": "Total expenditure in 2031 was 900.", "citation": "C1",
            "quote": "Total expenditure in 2031 was 900.", "value": "900", "value_type": "number",
            "row_label": "", "column_header": "", "period": "", "sender": "", "date_as_written": "",
        }]}],
    }]})
    fake = L.FakeProvider(script=[bad_ext, clean_ext, ans])
    cfg = _cfg(fk={"provider": "fake", "model_id": "fk-ext", "daily_cap": 100, "prompt_token_budget": 100000})
    client = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                         providers={"fake": fake}, force=True)
    res = answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=_Ret(), client=client, log=lambda *_: None)
    assert len(res["extraction"]["questions"]) == 1
    assert res["extraction"]["questions"][0]["asks_source"] == "model"
    assert res["extraction"]["problems"] == []


def test_retriever_include_email_false_and_batch_embed_texts():
    eid = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    email = _email_chunk(eid, 0, "Q1. What is the total?")
    para = _mk_chunk(pid, "The total is 500.")
    conn = FakeConn({eid: email, pid: para})
    tid = str(uuid.uuid4())
    seen_kw = []
    seen_embed = []

    class _RetWithKw:
        build_id = para["build_id"]

        def chunks(self):
            return conn.chunks

        def embed_texts(self, texts):
            seen_embed.append(list(texts))

        def retrieve(self, query, *, include_email=True):
            seen_kw.append((query, include_email))
            return {"hits": [{"rank": 1, "chunk_id": pid, "kind": "paragraph", "page_physical": 1, "scores": {"rrf": 1.0}}],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}

    cfg = _cfg(fk={"provider": "fake", "model_id": "fk-ret", "daily_cap": 100, "prompt_token_budget": 100000})
    client = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                         providers={"fake": L.FakeProvider()}, force=True)
    answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=_RetWithKw(), client=client, log=lambda *_: None)
    assert seen_kw == [("What is the total?", False)]
    assert seen_embed == [["What is the total?"]]


def test_call2_small_batch_global_labels_and_ollama_per_question_split():
    eid = str(uuid.uuid4())
    qs_text = "Q1. What is A?\nQ2. What is B?\nQ3. What is C?\nQ4. What is D?"
    email = _email_chunk(eid, 0, qs_text)
    chunks = {eid: email}
    pids = {}
    for k, val in (("A", "10"), ("B", "20"), ("C", "30"), ("D", "40")):
        cid = str(uuid.uuid4())
        chunks[cid] = _mk_chunk(cid, f"Value {k} is {val}.")
        pids[k] = cid
    conn = FakeConn(chunks)
    tid = str(uuid.uuid4())
    bid = next(iter(chunks.values()))["build_id"]

    class _Ret:
        build_id = bid

        def chunks(self):
            return conn.chunks

        def retrieve(self, query, *, include_email=True):
            for k, cid in pids.items():
                if f"What is {k}?" in query:
                    return {"hits": [{"rank": 1, "chunk_id": cid, "kind": "paragraph", "page_physical": 1, "scores": {"rrf": 1.0}}],
                            "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}
            raise AssertionError(query)

    def responder(purpose, system, prompt, schema):
        if purpose == "extract":
            return json.dumps({
                "questions": [
                    {"qid": f"Q{i}", "message": "M1", "position": i, "quote": f"Q{i}. What is {k}?",
                     "asks": [{"ask_id": "A1", "quote": f"What is {k}?", "ask": k, "kind": "deliverable"}]}
                    for i, k in enumerate(("A", "B", "C", "D"), 1)
                ],
                "instructions": [],
            })
        data = A.parse_data_block(prompt)
        ev = {e["id"]: e for e in data["evidence"]}
        out = []
        for q in data["questions"]:
            cid = q["evidence_ids_by_rank"][0]
            txt = ev[cid]["text"]
            num = txt.split()[-1].rstrip(".")
            out.append({
                "qid": q["qid"], "status": "answered", "answer": f"Value is {num}.", "citations": [cid],
                "calculations": [], "instructions_applied": [], "quality_notes": [],
                "missing_evidence": [], "conflicts": [],
                "asks": [{"ask_id": "A1", "status": "supported", "claims": [{
                    "text": f"Value is {num}.", "citation": cid, "quote": txt, "value": num,
                    "value_type": "number", "row_label": "", "column_header": "", "period": "",
                    "sender": "", "date_as_written": "",
                }]}],
            })
        return json.dumps({"answers": out})

    fake = L.FakeProvider(responder=responder)
    cfg = _cfg(fk={"provider": "fake", "model_id": "fk-batch", "daily_cap": 100, "prompt_token_budget": 100000})
    client = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                         providers={"fake": fake}, force=True)
    res = answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=_Ret(), client=client, log=lambda *_: None)
    assert res["readback"]["ok"] and [a["status"] for a in res["answers"]] == ["answered"] * 4
    # 4 questions batched into max 3 per batch -> 2 Call 2 calls: [Q1,Q2,Q3] and [Q4]
    answer_calls = [s for s in fake.sent if s["prompt"].startswith("TASK: answer")]
    assert len(answer_calls) == 2
    assert [a["citations"] for a in res["answers"]] == [["C1"], ["C2"], ["C3"], ["C4"]]
    assert res["pack"].labels == {"C1": pids["A"], "C2": pids["B"], "C3": pids["C"], "C4": pids["D"]}

    # Small budget (<= 20k, like ollama) splits 1 question per call automatically
    fake_small = L.FakeProvider(responder=responder)
    cfg_small = _cfg(fk_s={"provider": "fake", "model_id": "fk-small", "daily_cap": 100, "prompt_token_budget": 5500})
    client_small = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg_small,
                               providers={"fake": fake_small}, force=True)
    res_small = answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=_Ret(), client=client_small,
                              log=lambda *_: None)
    assert res_small["readback"]["ok"]
    assert len([s for s in fake_small.sent if s["prompt"].startswith("TASK: answer")]) == 4


def test_verify_guided_1_shot_repair_fixes_only_failing_qid():
    eid = str(uuid.uuid4())
    email = _email_chunk(eid, 0, "Q1. What is revenue?\nQ2. What is staff cost?")
    c1 = _mk_chunk(str(uuid.uuid4()), "Revenue was 500.", page=1)
    c2 = _mk_chunk(str(uuid.uuid4()), "Table row: Staff cost\n2031: 120", kind="table_row", page=2,
                   meta={"table_key": "t1", "unit_raw": "£m", "row_label": "Staff cost",
                         "cells": [{"column": "2031", "raw": "120"}]})
    conn = FakeConn({eid: email, c1["chunk_id"]: c1, c2["chunk_id"]: c2})
    tid = str(uuid.uuid4())

    class _Ret:
        build_id = c1["build_id"]

        def chunks(self):
            return conn.chunks

        def retrieve(self, query, *, include_email=True):
            cid = c1["chunk_id"] if "revenue" in query else c2["chunk_id"]
            return {"hits": [{"rank": 1, "chunk_id": cid, "kind": conn.chunks[cid]["kind"],
                              "page_physical": 1, "scores": {"rrf": 1.0}}],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}

    ext_json = json.dumps({
        "questions": [
            {"qid": "Q1", "message": "M1", "position": 1, "quote": "Q1. What is revenue?",
             "asks": [{"ask_id": "A1", "quote": "What is revenue?", "ask": "revenue", "kind": "deliverable"}]},
            {"qid": "Q2", "message": "M1", "position": 2, "quote": "Q2. What is staff cost?",
             "asks": [{"ask_id": "A1", "quote": "What is staff cost?", "ask": "staff cost", "kind": "deliverable"}]},
        ],
        "instructions": [],
    })
    # Initial Call 2 passes Q1 cleanly, but Q2 has wrong row_label ("Operating cost" instead of "Staff cost")
    ans_bad_q2 = json.dumps({"answers": [
        {"qid": "Q1", "status": "answered", "answer": "Revenue was 500.", "citations": ["C1"],
         "calculations": [], "instructions_applied": [], "quality_notes": [],
         "missing_evidence": [], "conflicts": [],
         "asks": [{"ask_id": "A1", "status": "supported", "claims": [{
             "text": "Revenue was 500.", "citation": "C1", "quote": "Revenue was 500.",
             "value": "500", "value_type": "number", "row_label": "", "column_header": "",
             "period": "", "sender": "", "date_as_written": "",
         }]}]},
        {"qid": "Q2", "status": "answered", "answer": "Staff cost was 120.", "citations": ["C2"],
         "calculations": [], "instructions_applied": [], "quality_notes": [],
         "missing_evidence": [], "conflicts": [],
         "asks": [{"ask_id": "A1", "status": "supported", "claims": [{
             "text": "Staff cost was 120.", "citation": "C2", "quote": "2031: 120",
             "value": "120", "value_type": "number", "row_label": "Operating cost", "column_header": "2031",
             "period": "2031", "sender": "", "date_as_written": "",
         }]}]},
    ]})
    # Targeted verify repair fixes ONLY Q2!
    ans_fixed_q2 = json.dumps({"answers": [
        {"qid": "Q2", "status": "answered", "answer": "Staff cost was 120.", "citations": ["C2"],
         "calculations": [], "instructions_applied": [], "quality_notes": [],
         "missing_evidence": [], "conflicts": [],
         "asks": [{"ask_id": "A1", "status": "supported", "claims": [{
             "text": "Staff cost was 120.", "citation": "C2", "quote": "2031: 120",
             "value": "120", "value_type": "number", "row_label": "Staff cost", "column_header": "2031",
             "period": "2031", "sender": "", "date_as_written": "",
         }]}]},
    ]})
    fake = L.FakeProvider(script=[ext_json, ans_bad_q2, ans_fixed_q2])
    cfg = _cfg(fk={"provider": "fake", "model_id": "fk-vr", "daily_cap": 100, "prompt_token_budget": 100000})
    client = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                         providers={"fake": fake}, force=True)
    res = answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=_Ret(), client=client, log=lambda *_: None)
    assert [a["status"] for a in res["answers"]] == ["answered", "answered"]
    vr_prompts = [s["prompt"] for s in fake.sent if s["prompt"].startswith("TASK: answer_repair_verify")]
    assert len(vr_prompts) == 1
    vr_data = A.parse_data_block(vr_prompts[0])
    assert [q["qid"] for q in vr_data["questions"]] == ["Q2"]
    assert "does not match" in vr_prompts[0]


# ---------------------------------------------------------------------------
# 3. ticketgate/charts.py & answering.py chart coverage
# ---------------------------------------------------------------------------

def test_charts_read_all_evidence_and_same_page_plus_ocr_context_and_repair():
    png = b"\x89PNG\r\n\x1a\nfake-chart-bytes"
    png_sha = hashlib.sha256(png).hexdigest()
    eid = str(uuid.uuid4())
    p1_para = str(uuid.uuid4())
    ch_rank5 = str(uuid.uuid4())
    ch_same_page = str(uuid.uuid4())
    other_1 = str(uuid.uuid4())
    other_2 = str(uuid.uuid4())
    other_3 = str(uuid.uuid4())
    email = _email_chunk(eid, 0, "Q1. What values are in the charts?")
    chunks = {
        eid: email,
        p1_para: _mk_chunk(p1_para, "Page 1 commentary explains regional growth.", page=1),
        other_1: _mk_chunk(other_1, "Context paragraph one.", page=2),
        other_2: _mk_chunk(other_2, "Context paragraph two.", page=2),
        other_3: _mk_chunk(other_3, "Context paragraph three.", page=2),
        ch_rank5: _mk_chunk(ch_rank5, "OCR words: North 42 South 58", kind="chart", page=3,
                            meta={"heading_chain": ["Charts"], "chart": {"caption": "Figure 5", "crop_sha256": png_sha}}),
        ch_same_page: _mk_chunk(ch_same_page, "OCR words: West 99", kind="chart", page=1,
                                meta={"heading_chain": ["Overview"], "chart": {"caption": "Figure 1", "crop_sha256": png_sha}}),
    }
    conn = FakeConn(chunks)
    tid = str(uuid.uuid4())
    bid = chunks[p1_para]["build_id"]

    class _Ret:
        build_id = bid

        def chunks(self):
            return conn.chunks

        def retrieve(self, query, *, include_email=True):
            # p1_para is rank 1 (same page as ch_same_page), ch_rank5 is rank 5 (> old TOP_N=3!)
            ordered = [p1_para, other_1, other_2, other_3, ch_rank5]
            return {"hits": [{"rank": i + 1, "chunk_id": cid, "kind": conn.chunks[cid]["kind"],
                              "page_physical": conn.chunks[cid]["page_physical"], "scores": {"rrf": 1.0}}
                             for i, cid in enumerate(ordered)],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}

    chart_calls = []

    def responder(purpose, system, prompt, schema):
        if purpose == "extract":
            return json.dumps({
                "questions": [{"qid": "Q1", "message": "M1", "position": 1,
                               "quote": "Q1. What values are in the charts?",
                               "asks": [{"ask_id": "A1", "quote": "What values are in the charts?",
                                         "ask": "chart values", "kind": "deliverable"}]}],
                "instructions": [],
            })
        if purpose == "chart_read":
            chart_calls.append(prompt)
            if len(chart_calls) == 1:
                # Invalid schema first time -> tests 1-shot chart_read_repair!
                return '{"legible": true}'
            return json.dumps({"legible": "yes", "title": "Chart", "values": [
                {"label": "North", "value": "42", "unit": "", "how": "printed label"}], "notes": ""})
        if purpose == "chart_read_repair":
            return json.dumps({"legible": "yes", "title": "Chart 1", "values": [
                {"label": "West", "value": "99", "unit": "", "how": "printed label"}], "notes": ""})
        data = A.parse_data_block(prompt)
        ev = {e["id"]: e for e in data["evidence"]}
        rd_id = next(k for k, e in ev.items() if e["kind"] == CH.KIND)
        line = next(x for x in ev[rd_id]["text"].split("\n") if ":" in x and "approximate" in x).strip()
        num = "99" if "99" in line else "42"
        return json.dumps({"answers": [{
            "qid": "Q1", "status": "answered", "answer": f"Value is {num}.", "citations": [rd_id],
            "calculations": [], "instructions_applied": [], "quality_notes": [],
            "missing_evidence": [], "conflicts": [],
            "asks": [{"ask_id": "A1", "status": "supported", "claims": [{
                "text": f"Value is {num}.", "citation": rd_id, "quote": line, "value": num,
                "value_type": "number", "row_label": "", "column_header": "", "period": "",
                "sender": "", "date_as_written": "",
            }]}],
        }]})

    fake = L.FakeProvider(responder=responder)
    cfg = _cfg(fk_v={"provider": "fake", "model_id": "fk-vis", "daily_cap": 100,
                     "prompt_token_budget": 100000, "vision": True})
    client = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                         providers={"fake": fake}, force=True)
    reader = CH.ChartReader(app_conn=conn, read_conn=conn, user_id="u", ticket_id=tid, build_id=bid,
                            client=client, image_for_chunk=lambda c: ("image/png", png),
                            max_calls=5, log=lambda *_: None)
    res = answering.run(conn=conn, user_id="u", ticket_id=tid, retriever=_Ret(), client=client,
                        evidence_k=8, chart_reader=reader, log=lambda *_: None)
    # Both ch_rank5 and same-page ch_same_page were read!
    assert len(res["retrieval"]["Q1"]["chart_readings"]) == 2
    assert ch_same_page in res["retrieval"]["Q1"]["same_page_charts_added"]
    # Prompt carried OCR words + surrounding page context + questions
    assert any("OCR words: North 42 South 58" in p for p in chart_calls)
    assert any("Page 1 commentary explains regional growth." in p for p in chart_calls)
    assert any("Q1. What values are in the charts?" in p for p in chart_calls)
    # chart_reading is ranked BEFORE its source chart in pack.kept
    ev_order = res["pack"].kept["Q1"]
    assert ev_order.index(res["retrieval"]["Q1"]["chart_readings"][0]) < ev_order.index(ch_rank5)
    # max_calls counts stored tg.chart_readings (2), and replay bypasses cap!
    assert reader.calls_sent() == 2
    rd_cap0 = CH.ChartReader(app_conn=conn, read_conn=conn, user_id="u", ticket_id=tid, build_id=bid,
                             client=L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                                                providers={"fake": L.FakeProvider()}, force=False),
                             image_for_chunk=lambda c: ("image/png", png), max_calls=0, log=lambda *_: None)
    # Existing stored reading is reused even with max_calls=0
    assert rd_cap0.read(chunks[ch_rank5]) is not None
    # New unread chart with recorded replay in llm_calls also bypasses max_calls=0!
    new_ch = _mk_chunk(str(uuid.uuid4()), "OCR words: West 99", kind="chart", page=1,
                       meta={"heading_chain": ["Overview"], "chart": {"caption": "Figure 1", "crop_sha256": png_sha}})
    assert rd_cap0.read(
        new_ch,
        page_context=["Page 1 commentary explains regional growth."],
        questions=["Q1. What values are in the charts?"],
    ) is not None


def test_verify_repair_skips_leak_and_intentional_abstain():
    assert answering._actionable_verify_problems({
        "status": "abstain", "model_status": "abstain",
        "flags": [], "numbers_unsupported": ["99"], "calculations": [],
        "asks": [], "conflicts": [],
    }) == []
    assert answering._actionable_verify_problems({
        "status": "abstain", "model_status": "answered",
        "flags": ["output withheld: it contained internal system details (database) in: answer: answer withheld, abstain"],
        "numbers_unsupported": ["99"], "calculations": [],
        "asks": [], "conflicts": [],
    }) == []


def test_a_correction_must_not_bring_a_wrong_amount_of_its_own():
    V = answering.V

    def a(answer, flags=(), unsupported=(), results=(), status="partly"):
        return {"status": status, "model_status": status, "answer": answer, "flags": list(flags), "asks": [], "conflicts": [],
                "numbers_unsupported": list(unsupported),
                "calculations": [{"description": "c", "problems": [], "matches_model": ok, "model_result": "1", "python_result": "2"}
                                 for ok in results], "repair_candidates": ["quote missing"] * 9 if not flags and not unsupported else []}
    first = a("Beds rose to 420, a change of (35).")
    sign = f"{V.WRONG_SIGN}: the answer states 35 but \"Change\" is printed as (35)"
    owner = f"{V.FLAG_OWNER}: 420 is from a section about NTH (page 4)"
    assert answering._takes_repair(first, a("Beds rose to 420."))
    assert not answering._takes_repair(first, a("Beds rose to 430.", unsupported=["430"]))
    assert not answering._takes_repair(first, a("Beds rose to 420, a change of 35.", [sign]))     # the minus is lost now
    assert not answering._takes_repair(first, a("Beds rose to 420.", results=[False]))
    assert answering._takes_repair(first, a("Beds rose to 420, a change of (35).", [owner]))      # said before, only seen now
    assert answering._takes_repair(a("It is 430.", unsupported=["430", "9"]), a("It is 430.", unsupported=["430"]))
    assert not answering._takes_repair(first, dict(a("", unsupported=["9"]), status="abstain", model_status="partly"))


def test_lazy_worker_warm_initializes_once():
    import importlib.util
    import os
    spec = importlib.util.spec_from_file_location(
        "answer_ticket_wave_a",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "answer_ticket.py"),
    )
    at = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(at)
    calls = []

    class _Dummy:
        def __init__(self):
            calls.append("init")

        def info(self):
            return {"ok": True}

        def stats(self):
            return {}

        def close(self):
            calls.append("close")

    lw = at.LazyWorker(_Dummy)
    assert calls == []
    lw.warm()
    lw.warm()
    assert calls == ["init"]
    lw.release()
    assert calls == ["init", "close"]


def test_daily_quota_429_fast_skips_exhausted_model_on_subsequent_calls():
    conn = FakeConn()
    tid = str(uuid.uuid4())
    cfg = _cfg(
        fk_a={"provider": "fake", "model_id": "fk-day-a", "daily_cap": 10, "prompt_token_budget": 1000},
        fk_b={"provider": "fake", "model_id": "fk-day-b", "daily_cap": 10, "prompt_token_budget": 1000},
    )
    fake = L.FakeProvider(script=[
        L.RateLimited("HTTP 429: You exceeded your current quota, please check your plan"),
        '{"ok": "b1"}',
        '{"ok": "b2"}',
    ])
    c = L.LLMClient(conn, user_id="u", ticket_id=tid, profile="t", config=cfg,
                    providers={"fake": fake}, sleep=lambda s: None, force=True)
    r1 = c.call("probe", "sys", {"type": "object"}, _simple())
    assert r1.model == "fk-day-b" and len(fake.sent) == 2
    r2 = c.call("probe", "sys", {"type": "object"}, _simple())
    # Skipped fk-day-a immediately without re-calling or sleeping
    assert r2.model == "fk-day-b" and len(fake.sent) == 3


def test_a_limit_per_minute_is_waited_out_and_the_model_is_kept():
    # the provider's text for a limit per minute starts like the one for a used-up day
    cfg = _cfg(fk_a={"provider": "fake", "model_id": "fk-min-a", "daily_cap": 10, "prompt_token_budget": 1000},
               fk_b={"provider": "fake", "model_id": "fk-min-b", "daily_cap": 10, "prompt_token_budget": 1000})
    fake = L.FakeProvider(script=[
        L.RateLimited("HTTP 429: You exceeded your current quota ... requests per minute limit exceeded", 27.0),
        '{"ok": "a"}'])
    waits = []
    c = L.LLMClient(FakeConn(), user_id="u", ticket_id=str(uuid.uuid4()), profile="t", config=cfg,
                    providers={"fake": fake}, sleep=waits.append, force=True)
    assert c.call("probe", "sys", {"type": "object"}, _simple()).model == "fk-min-a"
    assert waits and max(waits) >= 27
