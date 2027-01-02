"""The offline mode: a model on a server of our own, tried against a small web server on this PC.

What must hold: the same pipeline as for the API, every setting from config/llm.json, and nothing ever sent to an API."""

from __future__ import annotations

import copy
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_answering_wave_a import FakeConn, _email_chunk, _mk_chunk, _simple
from ticketgate import answer as A
from ticketgate import answering
from ticketgate import llm as L

TID = str(uuid.uuid4())
OK = {"choices": [{"message": {"content": '{"n": 1}'}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 11, "completion_tokens": 3, "completion_tokens_details": {"reasoning_tokens": 2}}}


def _say(text, finish="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}], "usage": {}}


@pytest.fixture
def server():
    """replies: one item per chat call, (status, body) or a body or a function of the request; the last one repeats."""
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body, headers=()):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            srv.seen.append(("GET", self.path, dict(self.headers), None))
            self._send(200, {"data": [{"id": m} for m in srv.models]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            srv.seen.append(("POST", self.path, dict(self.headers), body))
            item = srv.replies.pop(0) if len(srv.replies) > 1 else srv.replies[0]
            item = item(body) if callable(item) else item
            status, out, *rest = item if isinstance(item, tuple) else (200, item)
            self._send(status, out, *rest)

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.seen, srv.replies, srv.models = [], [OK], ["the-model"]
    srv.url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _cfg(url, **settings):
    cfg = copy.deepcopy(L.load_config())
    key = cfg["profiles"]["offline"]["chain"][0]
    cfg["models"][key].update({"model_id": "the-model", "base_url": url, **settings})
    cfg["retry"] = dict(cfg["retry"], backoff_seconds=[0], max_wait_seconds=0)
    return cfg


def _client(cfg, conn=None, profile="offline", **kw):
    return L.LLMClient(conn or FakeConn(), user_id="u", ticket_id=TID, profile=profile, config=cfg, sleep=lambda s: None, **kw)


def _call(client):
    return client.call("probe", "sys", {"type": "object"}, _simple())


def _chats(srv):
    return [x for x in srv.seen if x[0] == "POST"]


# --- the call and its settings ---------------------------------------------------------------------------

def test_a_call_carries_the_settings_and_is_recorded(server, monkeypatch):
    monkeypatch.setenv("TEST_SERVER_KEY", "server-key-123456")
    conn = FakeConn()
    r = _call(_client(_cfg(server.url, api_key_env="TEST_SERVER_KEY", max_output_tokens=77, thinking=False), conn))
    assert (r.text, r.provider, r.model, r.tokens_in, r.tokens_out, r.tokens_thinking) == ('{"n": 1}', "server", "the-model", 11, 3, 2)
    _, path, headers, body = _chats(server)[0]
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer server-key-123456"
    assert body["model"] == "the-model" and body["max_tokens"] == 77 and body["temperature"] == 0 and body["stream"] is False
    assert body["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "TASK: probe\nhello"}]
    assert body["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "server-key-123456" not in json.dumps(conn.llm_rows, default=str)
    assert conn.llm_rows[-1]["provider"] == "server" and conn.llm_rows[-1]["outcome"] == "ok"


def test_the_server_key_never_goes_into_a_prompt(server, monkeypatch):
    monkeypatch.setenv("TEST_SERVER_KEY", "hello")                 # the prompt says hello
    with pytest.raises(L.LLMError, match="API key"):
        _call(_client(_cfg(server.url, api_key_env="TEST_SERVER_KEY")))
    assert not server.seen


def test_thinking_is_left_to_the_server_when_it_is_not_set(server):
    cfg = _cfg(server.url)
    del cfg["models"][cfg["profiles"]["offline"]["chain"][0]]["thinking"]
    _call(_client(cfg))
    assert "chat_template_kwargs" not in _chats(server)[0][3]


def test_a_model_the_server_does_not_have_is_named(server):
    server.models = ["another-model"]
    with pytest.raises(L.AllModelsFailed, match="the-model.*another-model"):
        _call(_client(_cfg(server.url)))
    assert not _chats(server)


@pytest.mark.parametrize("budget", [20_000, 20])                # also when the prompt is near its limit
def test_no_address_yet_is_said_plainly(budget):
    with pytest.raises(L.AllModelsFailed, match="no server address"):
        _call(_client(_cfg("", prompt_token_budget=budget)))


def test_settings_that_do_not_fit_the_context_are_refused(server):
    with pytest.raises(L.LLMError, match="context"):
        _client(_cfg(server.url, context_tokens=10_000, prompt_token_budget=8_000, max_output_tokens=4_000))


def test_no_daily_limit_offline(server):
    conn = FakeConn()
    for _ in range(3):
        _call(_client(_cfg(server.url, daily_cap=None), conn, force=True))
    assert len(_chats(server)) == 3


# --- what a server can send back ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    '<think>First {"n": 9}, no.</think>\n{"n": 1}', 'First I look {at it}.\n</think>\n\n{"n": 1}', '{"n": 1}'])
def test_thinking_text_before_the_reply_is_removed(server, text):
    server.replies = [_say(text)]
    assert json.loads(_call(_client(_cfg(server.url))).text) == {"n": 1}


def test_a_reply_that_speaks_of_the_tag_is_left_alone(server):
    server.replies = [_say('{"n": "a </think> b"}')]
    assert json.loads(_call(_client(_cfg(server.url))).text) == {"n": "a </think> b"}


@pytest.mark.parametrize("bad", [_say(""), _say(None), _say("<think>I go on and on", "length")])
def test_an_empty_reply_is_asked_again_once_then_an_error(server, bad):
    server.replies = [bad, OK]
    assert _call(_client(_cfg(server.url))).text == '{"n": 1}'
    server.replies, server.seen = [bad], []
    with pytest.raises(L.AllModelsFailed, match="empty response"):
        _call(_client(_cfg(server.url)))
    assert len(_chats(server)) == 2


def test_a_cut_off_reply_is_known_as_cut_off(server):
    server.replies = [_say('{"n": ', "length")]
    assert _call(_client(_cfg(server.url))).cut_off is True
    server.replies = [OK]
    assert _call(_client(_cfg(server.url))).cut_off is False


@pytest.mark.parametrize("status,tries", [(503, 2), (500, 2), (429, 2), (401, 1), (400, 1), (404, 1)])
def test_busy_is_tried_again_and_refused_is_not(server, status, tries):
    server.replies = [(status, {"error": "x"})]
    with pytest.raises(L.AllModelsFailed, match=str(status)):
        _call(_client(_cfg(server.url, max_retries=1)))
    assert len(_chats(server)) == tries


def test_a_page_that_is_not_json_is_an_error(server):
    server.replies = [(200, b"<html>login</html>")]
    with pytest.raises(L.AllModelsFailed, match="not JSON"):
        _call(_client(_cfg(server.url)))


def test_a_slow_server_is_given_up_after_its_time_limit(server):
    wait = threading.Event()
    server.replies = [lambda body: wait.wait(5) and OK or OK]
    with pytest.raises(L.AllModelsFailed, match="timed out"):
        _call(_client(_cfg(server.url, timeout_seconds=0.3, max_retries=0)))
    wait.set()


# --- nothing leaves for an API ------------------------------------------------------------------------------

@pytest.fixture
def no_api(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("an API was reached for in offline mode")
    monkeypatch.setattr(L, "GeminiProvider", refuse)


@pytest.mark.parametrize("profile", ["offline", "ollama"])
def test_an_offline_profile_with_an_api_model_is_refused(profile, no_api):
    cfg = _cfg("http://127.0.0.1:1/v1")
    cfg["profiles"][profile]["chain"].append("gemini-3.5-flash-lite")
    with pytest.raises(L.LLMError, match="offline"):
        _client(cfg, profile=profile)


@pytest.mark.parametrize("name", ["qwen3.8:27b-cloud", "qwen3.8:cloud"])
def test_a_cloud_model_behind_a_local_address_is_refused(name):
    with pytest.raises(L.LLMError, match="cloud"):
        _client(_cfg("http://127.0.0.1:1/v1", model_id=name))


def test_a_failing_server_never_falls_over_to_an_api(server, no_api):
    server.replies = [(503, {})]
    with pytest.raises(L.AllModelsFailed):
        _call(_client(_cfg(server.url)))


def test_an_api_may_fall_over_to_offline(server):
    """Switching by itself stays possible in this direction: only the order in the config changes."""
    class Down:
        def secrets(self):
            return []

        def generate(self, *a, **k):
            raise L.TransientError("HTTP 503")
    cfg = _cfg(server.url)
    cfg["profiles"]["both"] = {"chain": ["gemini-3.5-flash-lite", cfg["profiles"]["offline"]["chain"][0]]}
    r = _call(_client(cfg, profile="both", providers={"gemini": Down()}))
    assert r.provider == "server" and r.fallback


@pytest.mark.parametrize("url,settings,problem", [
    ("https://api.openai.com/v1", {}, "own_hosts"), ("https://8.8.8.8/v1", {}, "own_hosts"),
    ("http://10.0.0.5:8000/v1", {}, "not encrypted"), ("http://gpu.example.test/v1", {"own_hosts": ["gpu.example.test"]}, "not encrypted"),
    ("https://user:pw@10.0.0.5/v1", {}, "password"), ("ftp://10.0.0.5/v1", {}, "http"),
    ("https://10.0.0.5/v1", {}, None), ("http://localhost:8000/v1", {}, None), ("http://127.0.0.1:8000/v1", {}, None),
    ("http://10.0.0.5:8000/v1", {"private_network": True}, None),
    ("https://gpu.example.test/v1", {"own_hosts": ["gpu.example.test"]}, None)])
def test_only_an_address_of_our_own_is_accepted(url, settings, problem):
    spec = L.ModelSpec("k", "server", "m", {"base_url": url, **settings})
    if problem is None:
        assert L.own_address(spec) == url
    else:
        with pytest.raises(L.ProviderError, match=problem):
            L.own_address(spec)


def test_a_redirect_and_a_proxy_are_not_followed(server, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "")
    assert _call(_client(_cfg(server.url))).text == '{"n": 1}'
    server.replies = [(302, {}, [("Location", server.url + "/elsewhere")])]
    with pytest.raises(L.AllModelsFailed, match="302"):
        _call(_client(_cfg(server.url)))
    assert not [x for x in server.seen if "elsewhere" in x[1]]


def test_the_shipped_config_keeps_the_offline_promise():
    cfg = L.load_config()
    for name in ("offline", "ollama"):
        assert cfg["profiles"][name]["offline"] is True
        assert {cfg["models"][k]["provider"] for k in cfg["profiles"][name]["chain"]} <= L.OWN_PROVIDERS
    assert not [k for k in cfg["models"] if "api_key" in cfg["models"][k]]           # only the name of the variable


# --- the same pipeline, with the model's own limits ------------------------------------------------------------

def _ask_two(server, **settings):
    email = _email_chunk(str(uuid.uuid4()), 0, "Q1. What is revenue?\nQ2. What is cost?")
    c1, c2 = _mk_chunk(str(uuid.uuid4()), "Revenue was 500."), _mk_chunk(str(uuid.uuid4()), "Cost was 120.", page=2)
    chunks = {c["chunk_id"]: c for c in (email, c1, c2)}
    conn = FakeConn(chunks)

    class Ret:
        build_id = c1["build_id"]

        def chunks(self):
            return chunks

        def retrieve(self, query, *, include_email=True):
            c = c1 if "revenue" in query else c2
            return {"hits": [{"rank": 1, "chunk_id": c["chunk_id"], "kind": "paragraph", "page_physical": 1, "scores": {"rrf": 1.0}}],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}
    facts = {"Q1": ("C1", "Revenue was 500.", "500"), "Q2": ("C2", "Cost was 120.", "120")}
    prompts = []

    def reply(body):
        prompt = body["messages"][1]["content"]
        prompts.append(prompt)
        purpose = prompt.split("\n")[0]
        if purpose == "TASK: extract":
            return _say(json.dumps({"instructions": [], "questions": [
                {"qid": q, "message": "M1", "position": i, "quote": f"{q}. {t}",
                 "asks": [{"ask_id": "A1", "quote": t, "ask": t, "kind": "deliverable"}]}
                for i, (q, t) in enumerate((("Q1", "What is revenue?"), ("Q2", "What is cost?")), 1)]}))
        if purpose not in ("TASK: answer", "TASK: answer_repair_verify"):
            return _say("{}")
        out = []
        for q in A.parse_data_block(prompt)["questions"]:
            cid, text, value = facts[q["qid"]]
            quote = text if "repair" in purpose else "not in the source"
            claim = dict(dict.fromkeys(A.CLAIM_FIELDS, ""), text=text, citation=cid, quote=quote, value=value, value_type="number")
            out.append({"qid": q["qid"], "status": "answered", "answer": text, "citations": [cid], "calculations": [],
                        "instructions_applied": [], "quality_notes": [], "missing_evidence": [], "conflicts": [],
                        "asks": [{"ask_id": "A1", "status": "supported", "claims": [claim]}]})
        return _say(json.dumps({"answers": out}))
    server.replies = [reply]
    res = answering.run(conn=conn, user_id="u", ticket_id=TID, retriever=Ret(), client=_client(_cfg(server.url, **settings), conn),
                        log=lambda *_: None)
    return res, prompts


def test_several_wrong_answers_are_corrected_one_by_one(server):
    res, prompts = _ask_two(server, questions_per_call=1)
    assert [a["status"] for a in res["answers"]] == ["answered", "answered"], [a["flags"] for a in res["answers"]]
    assert sum(p.startswith("TASK: answer_repair_verify") for p in prompts) == 2
    assert all(len(A.parse_data_block(p)["questions"]) == 1 for p in prompts if p.startswith("TASK: answer"))


def test_a_model_that_takes_more_gets_them_together(server):
    _, prompts = _ask_two(server, questions_per_call=3)
    assert sum(p.startswith("TASK: answer_repair_verify") for p in prompts) == 1


def test_the_main_offline_model_is_not_told_it_is_a_fallback(server):
    res, prompts = _ask_two(server)
    assert not any("fallback" in p.lower() for p in prompts)
    assert res["answer_model"]["provider"] == "server" and res["answer_model"]["fallback"] is False


def test_an_answer_cut_off_twice_says_so():
    ok_ext = {"instructions": [], "questions": [{"qid": "Q1", "message": "M1", "position": 1, "quote": "What is revenue?",
              "asks": [{"ask_id": "A1", "quote": "What is revenue?", "ask": "revenue", "kind": "deliverable"}]}]}
    email, c1 = _email_chunk(str(uuid.uuid4()), 0, "What is revenue?"), _mk_chunk(str(uuid.uuid4()), "Revenue was 500.")
    chunks = {c["chunk_id"]: c for c in (email, c1)}

    class Ret:
        build_id = c1["build_id"]

        def chunks(self):
            return chunks

        def retrieve(self, query, *, include_email=True):
            return {"hits": [{"rank": 1, "chunk_id": c1["chunk_id"], "kind": "paragraph", "page_physical": 1, "scores": {"rrf": 1.0}}],
                    "top_weak": False, "rounds": [{"round": 0}], "rerank": None, "timings_ms": {}}

    class Cut(L.FakeProvider):
        def generate(self, spec, system, prompt, *a, **k):
            text, finish = (json.dumps(ok_ext), "stop") if prompt.startswith("TASK: extract") else ('{"answers": [', "length")
            return {"text": text, "tokens_in": 1, "tokens_out": 1, "tokens_thinking": None, "finish": finish}
    cfg = copy.deepcopy(L.load_config())
    client = L.LLMClient(FakeConn(chunks), user_id="u", ticket_id=TID, profile="fake", config=cfg, providers={"fake": Cut()}, force=True)
    res = answering.run(conn=client.conn, user_id="u", ticket_id=TID, retriever=Ret(), client=client, log=lambda *_: None)
    (a,) = res["answers"]
    assert a["status"] == "abstain" and any("cut off" in f for f in a["flags"]), a["flags"]


def test_the_database_accepts_calls_of_our_own_server(super_conn):
    (rule,) = super_conn.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'tg.llm_calls'::regclass "
                                 "AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%ollama%'").fetchone()
    assert all(f"'{p}'" in rule for p in ("gemini", "ollama", "server", "fake"))
