"""The dashboard rendered through Streamlit's AppTest: loopback-only, inert
untrusted text, RED tickets, and one end-to-end run (upload -> Fake answers ->
run view -> ask box) against a separate test database.

Run with ui/.venv (the end-to-end test also needs Postgres, clamd and the
pipeline's .venv; it is marked clamd):

    ui/.venv/Scripts/python -m pytest tests/test_ui_app.py
    CLAMD_TESTS=1 ui/.venv/Scripts/python -m pytest tests/test_ui_app.py
"""

from __future__ import annotations

import base64
import json
import os
import struct
import subprocess
import sys
import zlib

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "ui")
if UI not in sys.path:
    sys.path.insert(0, UI)

# Streamlit lives in ui/.venv only: under the pipeline's .venv this module is skipped, not an error.
st = pytest.importorskip("streamlit", reason="streamlit is not installed here; run the UI tests with ui/.venv")

import core as C  # noqa: E402
from streamlit import config as st_config  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = os.path.join(UI, "app.py")
TICKET = "11111111-2222-4333-8444-555555555555"
OTHER = "22222222-2222-4333-8444-555555555555"
RUN = "20261212T120000Z-abc123"
CHUNK = "aaaaaaaa-2222-4333-8444-555555555555"
MSG_CHUNK = "bbbbbbbb-2222-4333-8444-555555555555"
PAYLOAD = "<script>alert('xss')</script><img src=x onerror=alert(1)> ![t](http://example.invalid/t.png)"
TEST_DB = "tickets_ui_test"


def png_bytes() -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * 4 for _ in range(4))
    return (C.PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.fixture
def env(tmp_path, monkeypatch):
    out, vault = tmp_path / "out", tmp_path / "vault"
    out.mkdir()
    vault.mkdir()
    monkeypatch.setenv("UI_OUT_ROOT", str(out))
    monkeypatch.setenv("UI_VAULT", str(vault))
    st_config.set_option("server.address", "127.0.0.1")
    st.cache_data.clear()
    return out, vault


def element_types(at) -> list[str]:
    """Type names of every element and block in the rendered tree."""
    found = []

    def walk(node):
        found.append(str(node.type) if hasattr(node, "type") else type(node).__name__)
        kids = node.children if hasattr(node, "children") else {}
        for k in (kids.values() if isinstance(kids, dict) else kids):
            walk(k)
    walk(at._tree)
    return found


def rendered(at) -> dict[str, list[str]]:
    """Every value the app rendered, by element kind."""
    out: dict[str, list[str]] = {}

    def add(kind, val):
        out.setdefault(kind, []).append(str(val))
    for kind in ("text", "markdown", "caption", "code", "title", "header", "subheader", "error", "warning",
                 "info", "success", "exception", "json", "metric"):
        for e in getattr(at, kind):
            add(kind, e.value)
    for e in at.dataframe:
        add("dataframe", e.value.to_csv())
    for e in at.expander:
        add("expander", e.label)
    for e in at.selectbox:
        add("selectbox", "|".join(str(o) for o in e.options))
    for t in element_types(at):
        if t in ("html", "iframe", "unsafe_html"):
            add("html", t)
    return out


def login(at):
    """The dashboard has no token screen: it opens straight away on 127.0.0.1."""
    return at.run()


def write_pack(out, ticket=TICKET, run=RUN, question="What is the total?", answer="The total is 42.",
               thread_from="Ops <ops@example.test>"):
    d = out / ticket / run
    (d / "pages").mkdir(parents=True)
    (d / "pages" / "abcdef01_p001.png").write_bytes(png_bytes())
    doc = {"ticket_id": ticket, "run_id": run, "generated_at": "2026-12-12T12:00:00+00:00",
           "build_id": "99999999-2222-4333-8444-555555555555",
           "email": {"path": "C:\\Users\\x\\mail.eml", "sha256": "a" * 64, "bytes": 10, "sha256_after_run": "a" * 64},
           "answers": [{"qid": "Q1", "question": question, "question_message": "M1", "status": "answered",
                        "model_status": "answered", "answer": answer,
                        "citations": [{"citation": "C1", "chunk_id": CHUNK, "kind": "paragraph", "page_physical": 1,
                                       "attachment": "report.pdf", "readback": "ok",
                                       "page_image": "pages/abcdef01_p001.png"}],
                        "calculations": [{"description": "sum", "operation": "sum", "model_result": "42",
                                          "python_result": "42", "unit": "£000", "matches_model": True,
                                          "operands": [{"role": "a", "value": "40", "chunk": "C1", "unit": "£000"}],
                                          "problems": [], "conversions": []}],
                        "flags": ["flag: " + question], "missing_evidence": [], "conflicts": [],
                        "asks": [], "numbers_unsupported": [], "low_confidence_sources": []}],
           "status_counts": {"answered": 1, "partly": 0, "abstain": 0},
           "thread": [{"id": "M1", "from": thread_from, "date_as_written": "Mon, 07 Jul 2031 09:15:00 +0100",
                       "position": 1, "source": "mime", "chunk_id": MSG_CHUNK}],
           "calls": [{"purpose": "answer", "provider": "fake", "model": "fake", "tokens_in": 1, "tokens_out": 1}],
           "disclosure": {"profile": "fake", "bytes_sent": 0, "cost": 0},
           "answer_model": {"provider": "fake", "model": "fake", "fallback": False, "replayed": False},
           "schema_status": "valid", "stage_seconds": {"gate": 1.0, "total": 2.0}, "readback": {"ok": True}}
    (d / "answers.json").write_text(json.dumps(doc), encoding="utf-8")
    (d / "answers.md").write_text("# x\n\n## Models, calls and data sent\n\n- Profile `fake`\n- Bytes sent 0\n\n"
                                  "## Next\n", encoding="utf-8")
    (out / ticket / "LATEST").write_text(run)
    return d


def open_run(at, ticket, run, kind="out"):
    at.session_state["sel"] = {"ticket": ticket, "run": run, "kind": kind}
    at.session_state["page"] = "Run view"
    at.run()
    return at


# --- loopback only ----------------------------------------------------------------------

def test_not_bound_to_loopback_refuses(env):
    out, _ = env
    write_pack(out)
    st_config.set_option("server.address", "0.0.0.0")
    try:
        at = AppTest.from_file(APP, default_timeout=60).run()
        r = rendered(at)
        assert set(r) == {"error"} and len(at.radio) == 0
        assert TICKET not in json.dumps(r)
        at.session_state["sel"] = {"ticket": TICKET, "run": RUN, "kind": "out"}   # a forged selection
        at.run()
        assert TICKET not in json.dumps(rendered(at)) and len(at.dataframe) == 0
    finally:
        st_config.set_option("server.address", "127.0.0.1")


def test_opens_on_runs_without_a_token(env):
    out, _ = env
    write_pack(out)
    at = login(AppTest.from_file(APP, default_timeout=60))
    assert not at.exception and len(at.text_input) == 0
    assert at.radio(key="page").value == "Runs"
    assert TICKET in at.dataframe[0].value.to_csv()


def test_offline_without_a_server_says_so(env):
    at = login(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="page").set_value("Upload").run()
    at.selectbox(key="w_up_provider").set_value("offline").run()
    assert not at.exception and any("not set up yet" in e.value for e in at.error)


# --- untrusted text --------------------------------------------------------------------------

def test_xss_payload_in_email_and_document_text_is_inert(env, monkeypatch):
    out, _ = env
    write_pack(out, question="Total " + PAYLOAD + "?", answer="Answer " + PAYLOAD,
               thread_from="Evil " + PAYLOAD + " <evil@example.test>")

    def fake_backend(args, timeout=120.0):
        assert args[0] == "texts"
        return {"texts": {CHUNK: {"text": "document " + PAYLOAD, "kind": "paragraph", "page_physical": 1},
                          MSG_CHUNK: {"text": "email body " + PAYLOAD, "kind": "email_message",
                                      "page_physical": None}}}
    monkeypatch.setattr(C, "backend", fake_backend)
    at = open_run(login(AppTest.from_file(APP, default_timeout=60)), TICKET, RUN)
    r = rendered(at)
    assert not at.exception
    texts = "\n".join(r["text"])
    for where in ("Total ", "Answer ", "document ", "email body ", "Evil "):
        assert where + PAYLOAD in texts, where          # shown verbatim, as plain text
    for kind, vals in r.items():
        if kind in ("text", "dataframe"):
            continue
        for v in vals:
            assert "<script" not in v and "onerror" not in v and "](http" not in v, kind
    assert "html" not in r
    assert any("image" in t.lower() for t in element_types(at)), sorted(set(element_types(at)))


def test_inside_page_shows_page_extraction_chunks_and_embedding_inert(env, monkeypatch):
    chunks = [{"id": CHUNK, "kind": "table_row", "tokens": 7, "bbox": [0, 0, 2, 2], "text": "chunk " + PAYLOAD},
              {"id": MSG_CHUNK, "kind": "paragraph", "tokens": 5, "bbox": None, "text": "second"}]
    tbl = {"title": "Title " + PAYLOAD, "unit": None, "columns": [None, "2024", "2024"], "rows": [["Total", "1", None]]}
    page = {"build": RUN, "n_pdfs": 2, "n_chunks": 2, "kinds": {"table_row": 1, "paragraph": 1}, "n_pages": 1, "chunks": chunks,
            "marks": [{"text": "mark " + PAYLOAD, "boxes": [[1, 1, 3, 3]]}], "marked_pages": [1],
            "image": base64.b64encode(png_bytes()).decode(),
            "page": {"size": [8, 8], "route": "SCANNED", "printed": None,
                     "blocks": [{"kind": "paragraph", "text": "block " + PAYLOAD, "table": None},
                                {"kind": "table", "text": "", "table": tbl}]}}
    asked = []

    def fake_backend(args, timeout=120.0):
        asked.append(args)
        if args[0] == "vector":
            return {"vector": [0.5, -0.5] * 512,
                    "near": [{"similarity": 0.9, "page": None, "kind": "paragraph", "text": "near " + PAYLOAD}]}
        return page if args[args.index("--page") + 1] != "9" else {"error": "no such page"}
    monkeypatch.setattr(C, "backend", fake_backend)
    monkeypatch.setattr(C, "ask_tickets", lambda: [TICKET, OTHER])
    at = login(AppTest.from_file(APP, default_timeout=60))
    at.sidebar.radio[0].set_value("Inside").run()
    assert not at.exception
    r = rendered(at)
    assert any("contradicts itself on PDF page 1." in w for w in r["warning"])
    for where in ("chunk ", "block ", "Title ", "near ", "mark "):
        assert where + PAYLOAD in "\n".join(r["text"]), where
    assert "html" not in r and not any("<script" in v for k, vals in r.items() if k not in ("text", "dataframe") for v in vals)
    assert sum("image" in t.lower() for t in element_types(at)) >= 2          # the page and the embedding
    assert asked[-1][asked[-1].index("--ids") + 1] == CHUNK                   # nothing ticked: the first chunk
    at.selectbox(key=f"inside_pdf_{TICKET}").set_value(1).run()
    page_call = [a for a in asked if a[0] == "page"][-1]
    assert page_call[page_call.index("--pdf") + 1] == "1"
    at.number_input(key=f"inside_page_{TICKET}").set_value(9).run()
    assert not at.exception and "This page is not available." in rendered(at)["error"]
    at.selectbox(key="w_inside_ticket").set_value(OTHER).run()                # another report, back at its page 1
    page_call = [a for a in asked if a[0] == "page"][-1]
    assert not at.exception and page_call[page_call.index("--ticket") + 1] == OTHER
    assert page_call[page_call.index("--page") + 1] == "1" and page_call[page_call.index("--pdf") + 1] == "0"


def test_document_issues_tab_is_inert_and_shows_crops(env, monkeypatch):
    out, _ = env
    d = write_pack(out)
    key = "0123456789abcdef"
    (d / "quality").mkdir()
    (d / "quality" / f"{key}_0.png").write_bytes(png_bytes())
    issue = {"key": key, "type": "conflict", "class": "source_inconsistency", "summary": "Summary " + PAYLOAD,
             "class_reason": "both read the same", "match": "exact", "readings": [],
             "evidence": [{"source": "text", "raw": "0.2%", "context": "Context " + PAYLOAD,
                           "crop": f"quality/{key}_0.png", "location": {"page_physical": 18}}]}
    (d / "quality_issues.json").write_text(json.dumps({"n_facts": 3, "seconds": 1.0, "issues": [issue]}))
    monkeypatch.setattr(C, "backend", lambda args, timeout=120.0: {"texts": {}})
    at = open_run(login(AppTest.from_file(APP, default_timeout=60)), TICKET, RUN)
    r = rendered(at)
    assert not at.exception
    assert "Summary <script>alert(" in "\n".join(r["text"])  # verbatim; scrub turns the URL tail into [path]
    assert "Context <script>alert(" in "\n".join(r["dataframe"])
    assert r["warning"] == ["The document itself states both"]
    assert any("image" in t.lower() for t in element_types(at))
    for kind, vals in r.items():
        if kind not in ("text", "dataframe"):
            assert all("<script" not in v for v in vals), kind
    assert "html" not in r


# --- RED ticket ---------------------------------------------------------------------------------

def test_red_ticket_shows_verdict_only(env):
    out, _ = env
    pend = out / ("_pending_" + "e" * 12 + "_abc1")
    pend.mkdir()
    red = "77777777-2222-4333-8444-555555555555"
    (pend / "gate.json").write_text(json.dumps({
        "ticket_id": red, "ticket_lane": "RED", "ticket_codes": ["DOOR_INFECTED_UNEXPLAINED"],
        "door_receipt": {"verdict": "INFECTED", "reason_codes": ["SIGNATURE_MATCH"], "signature": "SECRETSIG",
                         "clamd_reply": "stream: SECRETSIG FOUND"},
        "receipts": {"p1": {"verdict": "INFECTED", "filename": "SECRET_invoice.pdf"}},
        "part_lanes": {"p1": ["RED", ["SECRET_CODE"]]},
        "sessions": [{"trusted": True, "scanner": {"engine": "ClamAV"}}],
        "messages": [{"from": "SECRET sender"}]}), encoding="utf-8")
    at = login(AppTest.from_file(APP, default_timeout=60))
    assert "gate RED" in at.dataframe[0].value.to_csv()
    at = open_run(at, red, pend.name)
    r = rendered(at)
    blob = json.dumps(r)
    assert "Lane: RED" in r["error"]
    assert any("INFECTED" in t for t in r["text"]) and any("SIGNATURE_MATCH" in t for t in r["text"])
    assert "SECRET" not in blob
    assert "dataframe" not in r and "expander" not in r


def test_traversal_in_a_forged_selection_is_refused(env):
    out, _ = env
    write_pack(out)
    at = login(AppTest.from_file(APP, default_timeout=60))
    for ticket, run in ((TICKET, "../../.."), ("..", RUN), (TICKET, "..\\..\\ui"), (TICKET, "C:\\Windows")):
        open_run(at, ticket, run)
        r = rendered(at)
        assert "Run refused or not found." in r["error"], run
        assert "dataframe" not in r


# --- end to end: upload -> Fake answers -> run view -> ask --------------------------------------

def _prepare_test_db() -> None:
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from ticketgate import db; s = db.settings(); "
            f"db.drop_test_database(s, '{TEST_DB}'); db.ensure_database(s, '{TEST_DB}'); "
            f"db.apply_migrations(s, '{TEST_DB}')")
    p = subprocess.run([C.PIPELINE_PY, "-I", "-c", code, ROOT], capture_output=True, text=True, timeout=300,
                       env=C.child_env())
    if p.returncode != 0:
        pytest.skip("test database unavailable")


def _tiny_ticket_eml() -> bytes:
    import make_fixtures as F
    body = ("Hi team,\n\nPlease use the attached summary for the operating cost review.\n\n"
            "What were the total operating costs in 2031?\n\n"
            "Sender note: " + PAYLOAD + "\n\nRegards,\nOps Lead\n")
    m = F._msg("Ops Lead <ops.lead@example.test>", "desk@example.test", "Operating costs",
               "Mon, 07 Jul 2031 09:15:00 +0100", "<ui-e2e-1@example.test>", body)
    m.add_attachment(F.synthetic_report_pdf(), maintype="application", subtype="pdf",
                     filename="northwind_summary.pdf")
    return F._as_bytes(m)


@pytest.mark.clamd
def test_upload_to_answer_end_to_end_with_the_fake_provider(env, monkeypatch):
    out, vault = env
    monkeypatch.setenv("UI_DATABASE", TEST_DB)
    monkeypatch.setenv("UI_USER", "ui-e2e")
    _prepare_test_db()
    sha = C.save_eml(_tiny_ticket_eml())                       # what the upload page does
    job = C.start_answer_job(sha, "fake", "hash")
    rc = C.wait_job(job, 900)
    log = C.job_log(job)
    assert rc == 0, C.parse_progress(log)
    fin = C.final_result(log)
    assert fin is not None
    labels = [e["event"] for e in C.parse_progress(log)["events"]]
    assert labels[0] == "gate: scan, intake, lanes" and "gate: GREEN" in labels and "pack written" in labels

    at = login(AppTest.from_file(APP, default_timeout=180))
    at.session_state["job"] = job
    at.session_state["page"] = "Upload"
    at.run()
    r = rendered(at)
    assert not at.exception
    assert "Finished: answers written." in r["success"] and "Lane: GREEN" in r["success"]
    assert any("gate" in d and "total" in d for d in r["dataframe"])          # stage timings

    open_run(at, fin["ticket"], fin["run"])
    r = rendered(at)
    assert not at.exception
    assert "Q1" in r["subheader"]
    badges = [s for s in r["markdown"] if "-badge[" in s and ("answered" in s.lower() or "abstained" in s.lower())]
    assert badges
    texts = "\n".join(r["text"])
    assert "Please use the attached summary" in texts           # thread text read from the database
    assert "Sender note: " + PAYLOAD in texts                    # the email body, verbatim and inert
    for kind, vals in r.items():
        if kind not in ("text", "dataframe"):
            assert all("<script" not in v for v in vals), kind
    blob = json.dumps(r)
    assert str(out) not in blob and str(vault) not in blob and ":\\\\" not in blob

    q = "What were the total operating costs in 2031?"
    ask = C.start_ask_job(fin["ticket"], q, "fake", "hash")
    assert C.wait_job(ask, 900) == 0, C.job_log(ask)[-2000:]
    at.session_state["ask_job"] = ask
    at.session_state["page"] = "Ask"
    at.run()
    r = rendered(at)
    assert not at.exception
    assert any(q == t for t in r["text"]), r["text"][:20]        # only the asked question is shown
    assert PAYLOAD not in "\n".join(r["text"])

    q2 = "What were the staff costs in 2031?"
    ask2 = C.start_ask_job(fin["ticket"], q2, "fake", "hash")
    assert C.wait_job(ask2, 900) == 0, C.job_log(ask2)[-2000:]
    events2 = [e["event"] for e in C.parse_progress(C.job_log(ask2))["events"]]
    assert any(e.startswith("answering: call 1 done (1 questions,") for e in events2), events2
    at.session_state["ask_job"] = ask2
    at.session_state["page"] = "Ask"
    at.run()
    r = rendered(at)
    assert not at.exception
    assert any(q2 == t for t in r["text"]), r["text"][:20]
    assert any("Seconds elapsed" in d and "Question extraction done" in d for d in r["dataframe"])
    assert "No question was detected" not in "\n".join(r["info"] if "info" in r else [])
    open_run(at, fin["ticket"], fin["run"])
    run_texts = "\n".join(rendered(at)["text"])
    assert q in run_texts and q2 not in run_texts               # Run view still holds only the ticket's own run


# --- duplicate uploads (task 7 review fixes) -------------------------------------------

def _upload_check_app(ui_dir: str, chk: dict, running: bool):
    import sys as _sys
    if ui_dir not in _sys.path:
        _sys.path.insert(0, ui_dir)
    import streamlit as _st
    import upload_check as _UC
    started = []

    def start(sha, name, size):
        started.append(sha)
        _st.session_state["started"] = list(started)
        return True
    _UC.upload_check_messages(chk, running, start)


def _entry(tid, current=True):
    return {"ticket_id": tid, "created_at": "2026-12-13T01:00:00+00:00", "lane": "GREEN",
            "gate_rules": "task7-011" if current else None, "gate_rules_current": current,
            "signature_db_version": "28208"}


def _check(found):
    return {"sha": "a" * 64, "name": "x.eml", "size": 10, "found": found}


def test_exact_same_email_says_already_uploaded_and_does_not_start():
    at = AppTest.from_function(_upload_check_app, kwargs={"ui_dir": UI, "running": False, "chk": _check(
        {"same_bytes": [_entry("t-1")], "same_message_id": []})})
    at.run()
    r = rendered(at)
    assert not at.exception
    (w,) = r["warning"]
    assert "already uploaded: ticket t-1" in w and "same SHA-256" in w and "current security rules" in w
    assert "started" not in at.session_state                     # nothing ran by itself
    at.button(key="up_again").click().run()                      # only an explicit second click starts it
    assert at.session_state["started"] == ["a" * 64]


def test_same_email_under_older_rules_says_so():
    at = AppTest.from_function(_upload_check_app, kwargs={"ui_dir": UI, "running": False, "chk": _check(
        {"same_bytes": [_entry("t-old", current=False), _entry("t-older", current=False)],
         "same_message_id": []})})
    at.run()
    (w,) = rendered(at)["warning"]
    assert "ticket t-old" in w and "and 1 earlier time(s)" in w and "older security rules" in w


def test_same_message_id_with_other_content_is_a_new_ticket_with_a_note():
    at = AppTest.from_function(_upload_check_app, kwargs={"ui_dir": UI, "running": False, "chk": _check(
        {"same_bytes": [], "same_message_id": [_entry("t-pdf")]})})
    at.run()
    r = rendered(at)
    assert "warning" not in r and "up_again" not in [b.key for b in at.button]
    (i,) = r["info"]
    assert "same Message-ID" in i and "t-pdf" in i and "new ticket" in i


def test_failed_duplicate_check_is_said_out_loud():
    at = AppTest.from_function(_upload_check_app, kwargs={"ui_dir": UI, "running": False,
                                                          "chk": _check({"error": "backend timed out"})})
    at.run()
    (w,) = rendered(at)["warning"]
    assert "Could not check" in w and "backend timed out" in w


def test_message_id_is_read_from_the_headers_only():
    raw = (b"From: a@example.test\r\nMessage-ID:  <abc@example.test>\r\nSubject: s\r\n\r\n"
           b"Message-ID: <in-body@example.test>\r\n")
    assert C.email_message_id(raw) == "<abc@example.test>"
    assert C.email_message_id(b"From: a@example.test\r\n\r\nbody") is None
    with pytest.raises(ValueError):
        C.check_upload("not-a-hash", None)


# --- batch intake email -----------------------------------------------------------------------

def test_batch_email_opens_with_its_document_issues(env):
    out, _ = env
    bid = "20261219T090000Z-abc123"
    d = out / "_batch" / bid / "001-report"
    d.mkdir(parents=True)
    issue = {"key": "0123456789abcdef", "type": "arithmetic", "class": "uncertain", "summary": "Total " + PAYLOAD,
             "class_reason": "re-read differs", "match": "exact", "readings": [],
             "evidence": [{"source": "table", "raw": "135", "context": "row Total", "location": {"page_physical": 9}}]}
    (d / "quality_issues.json").write_text(json.dumps({"n_facts": 5, "seconds": 0.2, "issues": [issue]}))
    (out / "_batch" / bid / "summary.json").write_text(json.dumps(
        {"batch_id": bid, "user": "answer-cli",
         "emails": [{"file": "report.eml", "status": "stored", "ticket": TICKET, "issues": {"arithmetic": 1}}]}))
    at = login(AppTest.from_file(APP, default_timeout=60))
    assert "batch: stored, no answers yet; document issues: arithmetic 1" in at.dataframe[0].value.to_csv()
    at = open_run(at, TICKET, f"batch:{bid}:001")
    r = rendered(at)
    assert not at.exception
    assert any("Stored by batch intake" in v for v in r["info"])
    assert "Total <script>alert(" in "\n".join(r["text"])          # untrusted text only through st.text
    assert "html" not in r
    at.session_state["page"] = "Ask"
    at.run()
    assert TICKET[:8] in "|".join(rendered(at)["selectbox"])
