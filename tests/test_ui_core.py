"""Dashboard helpers (ui/core.py): token, safe paths, whitelists, progress.
Fast; no database, no subprocess. Run with ui/.venv:

    ui/.venv/Scripts/python -m pytest tests/test_ui_core.py tests/test_ui_app.py
"""

from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "ui")
if UI not in sys.path:
    sys.path.insert(0, UI)

import core as C  # noqa: E402

TICKET = "11111111-2222-4333-8444-555555555555"
RUN = "20261212T120000Z-abc123"


@pytest.fixture
def roots(tmp_path, monkeypatch):
    out, vault = tmp_path / "out", tmp_path / "vault"
    out.mkdir()
    vault.mkdir()
    monkeypatch.setenv("UI_OUT_ROOT", str(out))
    monkeypatch.setenv("UI_VAULT", str(vault))
    return out, vault


def test_ui_source_has_no_dict_get():
    needle = "." + "get("
    files = [os.path.join(UI, f) for f in os.listdir(UI) if f.endswith(".py")]
    files += [os.path.join(ROOT, "tests", f) for f in os.listdir(os.path.join(ROOT, "tests"))
              if f.startswith("test_ui_") and f.endswith(".py")]
    assert len(files) >= 5
    hits = []
    for f in files:
        with open(f, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if needle in line:
                    hits.append(f"{os.path.basename(f)}:{n}")
    assert hits == []


def test_ui_source_never_allows_html():
    for f in os.listdir(UI):
        if f.endswith(".py"):
            with open(os.path.join(UI, f), encoding="utf-8") as fh:
                src = fh.read()
            assert "unsafe_allow_html" not in src
            assert "st.html(" not in src and "components.html" not in src and "st.markdown(" not in src


def test_ui_files_have_lf_endings():
    for f in ["app.py", "core.py", "backend.py", "requirements.txt", os.path.join(".streamlit", "config.toml")]:
        with open(os.path.join(UI, f), "rb") as fh:
            assert b"\r\n" not in fh.read(), f


def test_child_processes_never_get_the_ui_token(monkeypatch):
    monkeypatch.setenv("UI_TOKEN", "x" * 20)
    e = C.child_env()
    assert "UI_TOKEN" not in e and e["PYTHONUTF8"] == "1"


@pytest.mark.parametrize("ticket,run", [
    (TICKET, "../../etc"), (TICKET, "..\\..\\Windows"), (TICKET, "C:\\Windows"), ("..", RUN),
    ("../" + TICKET, RUN), (TICKET, RUN + "/.."), ("_pending_../../x", "_pending_../../x"),
    (TICKET, "/etc/passwd"), (TICKET, ""), (None, RUN), (TICKET, 5)])
def test_run_traversal_is_refused(roots, ticket, run):
    out, _ = roots
    (out / TICKET / RUN).mkdir(parents=True)
    with pytest.raises(C.UnsafePath):
        C.resolve_run(ticket, run)


def test_valid_run_resolves_inside_out_root(roots):
    out, _ = roots
    (out / TICKET / RUN).mkdir(parents=True)
    assert os.path.realpath(C.resolve_run(TICKET, RUN)) == os.path.realpath(out / TICKET / RUN)


@pytest.mark.parametrize("image_id", ["../../.env", "..\\..\\.env", "../answers.json", "/etc/passwd",
                                      "C:\\Windows\\win.ini", "pages/abcdef01_p001.png",
                                      "abcdef01_p001.png/../../x.png", "abcdef01_p001.PNG", "", None])
def test_page_image_traversal_is_refused(tmp_path, image_id):
    run = tmp_path / "run"
    (run / "pages").mkdir(parents=True)
    (run / "pages" / "abcdef01_p001.png").write_bytes(C.PNG_SIG + b"x")
    (tmp_path / ".env").write_text("SECRET=1")
    with pytest.raises(C.UnsafePath):
        C.page_image_bytes(str(run), image_id)


def test_page_image_by_id_and_png_only(tmp_path):
    run = tmp_path / "run"
    (run / "pages").mkdir(parents=True)
    (run / "pages" / "abcdef01_p001.png").write_bytes(C.PNG_SIG + b"x")
    (run / "pages" / "abcdef01_p002.png").write_bytes(b"<html>not a png")
    assert C.page_image_bytes(str(run), "abcdef01_p001.png").startswith(C.PNG_SIG)
    with pytest.raises(C.UnsafePath):
        C.page_image_bytes(str(run), "abcdef01_p002.png")
    assert C.image_id_from("pages/abcdef01_p001.png") == "abcdef01_p001.png"
    assert C.image_id_from("work/extract_run/pages/p018/page150_upright.png") is None
    assert C.image_id_from("pages/../abcdef01_p001.png") is None


def test_scrub_removes_paths_and_keys():
    s = C.scrub(r"see C:\Data Science\x\out\t\gate.log and work\index_runs\abc and /home/u/x "
                "key AIzaSyA1234567890abcdefghijklmnop GEMINI_API_KEY=zzz")
    for bad in ("C:\\", "Data Science", "index_runs", "/home/u", "AIzaSy", "zzz"):
        assert bad not in s


def _pack_with_paths() -> dict:
    return {"ticket_id": TICKET, "run_id": RUN, "generated_at": "2026-12-12T12:00:00+00:00",
            "build_id": "99999999-2222-4333-8444-555555555555",
            "email": {"path": "C:\\Users\\someone\\mail.eml", "sha256": "a" * 64, "bytes": 10,
                      "sha256_after_run": "a" * 64},
            "answers": [], "status_counts": {"answered": 0}, "thread": [], "calls": [],
            "disclosure": {"profile": "fake", "chunk_ids_sent": ["x"], "bytes_sent": 1},
            "conservation": {"build_run_dir": "work\\index_runs\\t", "chunks": {"n_chunks": 1, "documents": {}},
                             "frozen_verify": {"C:\\Data\\work\\extract_run": {"verified_files": 3}}},
            "frozen_runs": {"work\\extract_runs\\abc": {"verify": {"verified_files": 7}}},
            "extraction_routes": {"p1": {"filename": "a.pdf", "route": "frozen run", "run": "work\\extract_runs\\abc"}},
            "reproduce": [".venv/Scripts/python -I scripts/answer_ticket.py --eml \"C:\\x\\mail.eml\""],
            "run_record": {"packages": {"x": "1"}}, "prompt_sha256": "b" * 64,
            "limitations": ["see work\\extract_run\\pages for details"]}


def test_pack_view_never_returns_paths(tmp_path):
    (tmp_path / "answers.json").write_text(json.dumps(_pack_with_paths()), encoding="utf-8")
    v = C.pack_view(str(tmp_path))
    blob = json.dumps(v)
    for bad in ("C:\\\\", "Users", "index_runs", "extract_run", "mail.eml", "reproduce", "packages",
                "run_record", "chunk_ids_sent"):
        assert bad not in blob, bad
    assert v["frozen"] == [{"verified_files": 7}]


def test_red_gate_view_is_verdict_and_codes_only():
    g = {"ticket_id": TICKET, "ticket_lane": "RED", "ticket_codes": ["DOOR_INFECTED_UNEXPLAINED"],
         "door_receipt": {"verdict": "INFECTED", "reason_codes": ["SIGNATURE"], "signature": "Evil.Sig",
                          "sha256": "c" * 64},
         "receipts": {"p": {"verdict": "CLEAN", "filename": "secret_plan.pdf"}},
         "sessions": [{"scanner": {"engine": "ClamAV"}}]}
    v = C.gate_view(g)
    assert v["restricted"] is True
    assert set(v) == {"ticket_id", "lane", "ticket_codes", "door_verdict", "door_reason_codes", "restricted"}
    assert "secret_plan" not in json.dumps(v) and "Evil.Sig" not in json.dumps(v)
    v2 = C.gate_view(dict(g, ticket_lane="NEEDS_ATTENTION"))
    assert v2["restricted"] is True
    v3 = C.gate_view(dict(g, ticket_lane="SOMETHING_NEW"))
    assert v3["restricted"] is True                     # unknown lane: fail closed


def test_stage_receipts_say_no_receipt_explicitly(tmp_path):
    (tmp_path / "answers.json").write_text(json.dumps(_pack_with_paths()), encoding="utf-8")
    rows = C.stage_receipts(C.pack_view(str(tmp_path)))
    stages = [r["stage"] for r in rows]
    assert stages == ["email intake", "security gate", "document profiling", "parsing", "extraction (OCR)",
                      "reconstruction", "chunking", "embedding", "storage", "indexing", "retrieval", "answering"]
    by = {r["stage"]: r["receipt"] for r in rows}
    assert by["reconstruction"].startswith(C.NO_RECEIPT)
    assert by["retrieval"] == C.NO_RECEIPT and by["answering"] == C.NO_RECEIPT
    assert by["email intake"].startswith(C.NO_RECEIPT)   # no gate.json in this folder
    assert all(r["receipt"] for r in rows)               # never blank


def test_progress_shows_known_events_only():
    log = "\n".join([
        "[10:00:00] gate: scan, intake, lanes",
        "[10:00:05] gate: ticket 11111111-2222-4333-8444-555555555555 GREEN",
        "[10:00:05] pack directory: out\\1111\\20261212T100005Z-abcdef",
        "[10:00:06] extraction: secret_name.pdf: native text layer",
        "[10:00:06] build: model, chunks, embeddings, storage, checks",
        "[10:00:20] build 99999999-2222-4333-8444-555555555555",
        "[10:00:21] extraction: 2 questions, 1 instructions, 0 items dropped",
        "[10:00:30] something unexpected C:\\secret\\path",
        "[10:00:31] pack: out\\x (answers.json); latest -> 20261212T100005Z-abcdef",
        "{", ' "ticket": "11111111-2222-4333-8444-555555555555",', ' "run_id": "20261212T100005Z-abcdef"', "}"])
    p = C.parse_progress(log)
    labels = [e["event"] for e in p["events"]]
    assert labels[0] == "gate: scan, intake, lanes" and "pack written" in labels
    assert "answering: call 1 done (2 questions, 1 instructions)" in labels
    blob = json.dumps(p)
    assert "secret" not in blob and "C:" not in blob and "out\\\\" not in blob
    assert p["events"][-1]["at_s"] == 31
    assert C.final_result("\n" + log) == {"ticket": TICKET, "run": "20261212T100005Z-abcdef"}


def test_gate_stop_is_reported_from_the_log():
    p = C.parse_progress("[10:00:00] gate: scan, intake, lanes\nSystemExit: ticket "
                         + TICKET + " lane RED: nothing is released; stop\n")
    assert p["failure"] == "gate: RED, nothing released"


def test_vault_stores_by_hash_and_enforces_the_size_limit(roots, monkeypatch):
    _, vault = roots
    sha = C.save_eml(b"From: a@example.test\r\n\r\nhi\r\n")
    assert (vault / "emails" / f"{sha}.eml").read_bytes() == b"From: a@example.test\r\n\r\nhi\r\n"
    assert C.save_eml(b"From: a@example.test\r\n\r\nhi\r\n") == sha        # same bytes: same file
    monkeypatch.setenv("UI_MAX_EML_MB", "0")
    with pytest.raises(ValueError):
        C.save_eml(b"x")
    with pytest.raises(ValueError):
        C.save_eml(b"")


def test_runs_list_marks_latest_and_reads_pending_gates(roots):
    out, _ = roots
    for r in ("20261212T100000Z-aaaaaa", RUN):
        (out / TICKET / r).mkdir(parents=True)
        (out / TICKET / r / "answers.json").write_text(json.dumps(
            {"status_counts": {"answered": 1}, "answer_model": {"provider": "fake"}}), encoding="utf-8")
    (out / TICKET / "LATEST").write_text(RUN)
    pend = out / ("_pending_" + "d" * 12 + "_x1")
    pend.mkdir()
    (pend / "gate.json").write_text(json.dumps({"ticket_id": TICKET.replace("1", "7"), "ticket_lane": "RED"}))
    runs = C.list_runs()
    latest = [r["run"] for r in runs if r["latest_of_ticket"] and r["ticket"] == TICKET]
    assert latest == [RUN]
    red = [r for r in runs if r["run"].startswith("_pending_")]
    assert red and red[0]["status"] == "gate RED"
    assert sum(1 for r in runs if r["newest"]) == 1


def test_pack_view_says_which_path_answered(tmp_path):
    pack = _pack_with_paths()
    a = {"qid": "Q1", "question": "q", "question_message": "M1", "status": "answered", "answer": "x",
         "citations": [], "calculations": [], "flags": []}
    pack["answers"] = [dict(a, delivery="database"), dict(a, qid="Q2"), dict(a, qid="Q3", delivery="nonsense")]
    pack["delivery_counts"] = {"database": 1, "rag": 2}
    (tmp_path / "answers.json").write_text(json.dumps(pack), encoding="utf-8")
    v = C.pack_view(str(tmp_path))
    assert [x["delivery"] for x in v["answers"]] == ["database", "rag", "rag"]   # older packs: rag
    assert v["delivery_counts"] == {"database": 1, "rag": 2}
    assert [x["more_detail"] for x in v["answers"]] == [None] * 3
    pack["answers"][0]["more_detail"] = {"answer": "x, of which y", "pages": [3, "bad"]}
    (tmp_path / "answers.json").write_text(json.dumps(pack), encoding="utf-8")
    assert C.pack_view(str(tmp_path))["answers"][0]["more_detail"] == {"answer": "x, of which y", "pages": [3]}


# --- batch intake emails (scripts/ingest_batch.py) ------------------------------------------

BATCH = "20261219T090000Z-abc123"
FAILED = "22222222-2222-4333-8444-555555555555"


def write_batch(out, user="answer-cli"):
    b = out / "_batch" / BATCH
    (b / "001-stored_report").mkdir(parents=True)
    (b / "002-broken").mkdir()
    (b / "001-stored_report" / "quality_issues.json").write_text(
        json.dumps({"n_facts": 2, "seconds": 0.1, "issues": []}), encoding="utf-8")
    emails = [{"file": "stored_report.eml", "status": "stored", "ticket": TICKET, "issues": {"arithmetic": 2}},
              {"file": "broken.eml", "status": "failed", "ticket": FAILED, "stage": "extraction",
               "reason": "RuntimeError: C:\\Users\\x\\secret.pdf broke"},
              {"file": "copy.eml", "status": "skipped", "ticket": TICKET}]
    (b / "summary.json").write_text(json.dumps({"batch_id": BATCH, "user": user, "emails": emails}),
                                    encoding="utf-8")
    return b


def test_batch_emails_are_listed_and_asked(roots):
    out, _ = roots
    write_batch(out)
    rows = {r["run"]: r for r in C.list_runs()}
    stored, failed = rows[f"batch:{BATCH}:001"], rows[f"batch:{BATCH}:002"]
    assert stored["ticket"] == TICKET and stored["openable"]
    assert stored["status"] == "batch: stored, no answers yet; document issues: arithmetic 2"
    assert not failed["openable"] and "failed at extraction" in failed["not_open_reason"]
    assert "secret" not in failed["not_open_reason"]              # paths are scrubbed
    assert f"batch:{BATCH}:003" not in rows                       # a skipped copy has no row
    assert C.ask_tickets() == [TICKET]                            # a failed email cannot be asked


def test_batch_email_resolves_only_from_its_summary(roots):
    out, _ = roots
    b = write_batch(out)
    assert C.resolve_run(TICKET, f"batch:{BATCH}:001") == str(b / "001-stored_report")
    for ticket, key in ((FAILED, f"batch:{BATCH}:001"),            # summary names another ticket there
                        (TICKET, f"batch:{BATCH}:009"),            # no such email
                        (TICKET, f"batch:{BATCH}:0"), (TICKET, f"batch:{BATCH}:001/../.."),
                        (TICKET, "batch:../x:001"), ("x", f"batch:{BATCH}:001")):
        with pytest.raises(C.UnsafePath):
            C.resolve_run(ticket, key)


def test_another_users_batch_is_not_shown(roots):
    out, _ = roots
    write_batch(out, user="someone-else")
    assert not [r for r in C.list_runs() if r["run"].startswith("batch:")]
    assert C.ask_tickets() == []
    with pytest.raises(C.UnsafePath):
        C.resolve_run(TICKET, f"batch:{BATCH}:001")


def test_reports_are_named_on_the_ask_page(roots):
    out, _ = roots
    write_batch(out)
    assert C.ticket_names()[TICKET] == "stored_report"


def test_an_unconfirmed_answer_is_not_called_a_leak():
    assert "could not be confirmed" in C.withheld_text({"flags": ["no claim could be verified"]})
    assert "leak guard" in C.withheld_text({"flags": ["output withheld: it contained internal system details (x)"]})


def test_a_single_upload_is_named_by_its_file(roots):
    jobs = os.path.join(C.vault_root(), "jobs")
    os.makedirs(jobs, exist_ok=True)
    jid = "ab" * 16
    with open(os.path.join(jobs, jid + ".json"), "w", encoding="utf-8") as fh:
        json.dump({"job_id": jid, "kind": "answer", "file_name": "gizmo_2031.eml"}, fh)
    with open(os.path.join(jobs, jid + ".log"), "w", encoding="utf-8") as fh:
        fh.write(f"[10:00:00] pack: out/{TICKET}/20310101T000000Z-abcdef\n[10:00:00] gate: ticket {TICKET} GREEN\n")
    assert C.ticket_names()[TICKET] == "gizmo_2031"


def test_a_long_question_is_passed_on_whole(roots, monkeypatch):
    sent = []
    monkeypatch.setattr(C, "_start", lambda kind, cmd, meta: sent.append(cmd))
    q = "Q1. What is the total? " + "Please use the restated figures. " * 100
    C.start_ask_job("3c18607a-df4b-40b9-89f5-c71be47c76ed", q, "fake", "hash")
    assert sent[0][sent[0].index("--question") + 1] == q.strip()
    C.start_ask_job("3c18607a-df4b-40b9-89f5-c71be47c76ed", q, "fake", "hash", fresh=True)
    assert ["--fresh" in cmd for cmd in sent] == [False, True]           # a stored reply is only passed over when asked to
    with pytest.raises(ValueError, match="empty"):
        C.start_ask_job("3c18607a-df4b-40b9-89f5-c71be47c76ed", "  ", "fake", "hash")


def test_a_full_answer_still_says_that_evidence_was_dropped():
    (line,) = C.worth_knowing(["document issue: x", "reduced evidence"])
    assert "not sent to the model" in line
    rule = "a rule in the question was not checked by Python, only the model says it was followed: be brief"
    assert C.worth_knowing([rule]) == [rule] and C._NOT_A_REASON.search(rule)
    assert C.worth_knowing(["fallback model, reduced evidence", "units"]) == []


# --- offline: our own server ------------------------------------------------------------------------------

def _llm_config(tmp_path, monkeypatch, base_url):
    cfg = json.load(open(C.LLM_CONFIG, encoding="utf-8"))
    cfg["models"][cfg["profiles"]["offline"]["chain"][0]]["base_url"] = base_url
    p = tmp_path / "llm.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(C, "LLM_CONFIG", str(p))


def test_offline_without_an_address_starts_nothing(tmp_path, monkeypatch):
    _llm_config(tmp_path, monkeypatch, "")
    with pytest.raises(ValueError, match="not set up yet"):
        C._check_provider("offline", "worker", None)
    _llm_config(tmp_path, monkeypatch, "http://127.0.0.1:1/v1")
    assert C._check_provider("offline", "worker", None) is None


@pytest.mark.parametrize("m,text", [
    (("gemini", "g-1", False, False), "Answered by g-1 (API)"), (("server", "q-1", False, False), "Answered by q-1 (our own server)"),
    (("ollama", "o-1", True, False), "Answered by o-1 (our own machine), a fallback: the first model failed"),
    (("gemini", "g-1", False, True), "Answered by g-1 (API), from a stored reply"),
    (("database", "stored table cells", False, False), "Answered from the stored tables"),
    ((None, None, None, None), "Answered by an unknown model")])
def test_the_model_that_answered_is_named(m, text):
    assert C.answered_by(dict(zip(("provider", "model", "fallback", "replayed"), m))) == text
