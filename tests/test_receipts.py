"""Task 7: backend receipts.

R1  any stage failure writes stopped.json (stage, reason, time; no paths, no
    keys) into the run folder and updates LATEST.
R2  RED and NEEDS_ATTENTION tickets get a run folder with the gate record and
    stopped.json (EICAR canary built in memory, never written to disk).
R3  a path-scrubbed extraction summary in each run folder.
R4  a retrieval receipt per question, in the database and the run folder.

Everything is synthetic: fake clamd, the hash embedder, the Fake LLM provider,
the separate test database. No network.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import subprocess
import sys
import uuid

import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
from ticketgate import db
from ticketgate import pipeline as P
from ticketgate import receipts as RC
from ticketgate import scan as S
from ticketgate import store
from ticketgate.clamd import build_eicar

from conftest import PROJECT_ROOT, TEST_DATABASE

FAKE_KEY = "AIza" + "Sy" + "0123456789abcdefghijklmnopqrstuvw"     # key-shaped, not a key
WIN_PATH = "C:\\Users\\someone\\secret\\thing.py"
POSIX_PATH = "/home/someone/secret/thing.py"
RUN_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
FAST_RETRY = P.RetryPolicy(max_attempts=2, deadline_s=30.0, delay_s=0.0)


def _load_answer_ticket():
    spec = importlib.util.spec_from_file_location(
        "answer_ticket_t7", os.path.join(PROJECT_ROOT, "scripts", "answer_ticket.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _no_paths_or_keys(text: str, *extra: str) -> None:
    assert "AIza" not in text
    assert not re.search(r"[A-Za-z]:[\\/]", text), text
    assert "/home/" not in text and "\\\\" not in text.replace("\\\\n", "")
    for e in extra:
        assert e not in text


def _session(srv) -> S.ScannerSession:
    return S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=5.0,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE, git_commit="test").start()


# ---------------------------------------------------------------------------
# unit: the scrubber and stopped.json
# ---------------------------------------------------------------------------

def test_scrub_removes_paths_and_key_shaped_strings():
    s = RC.scrub(f"failed at {WIN_PATH} and {POSIX_PATH}; key {FAKE_KEY}; "
                 "postgresql://tg_app:hunter2@127.0.0.1:5433/tickets password=hunter2 "
                 "see work/extract_runs/abc/log; sha 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
    _no_paths_or_keys(s, "hunter2", "work/extract_runs")
    assert "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef" in s   # hashes stay


def test_write_stopped_has_stage_reason_time_and_nothing_else_sensitive(tmp_path):
    rec = RC.write_stopped(str(tmp_path), "build", f"build failed: {WIN_PATH} {FAKE_KEY}")
    on_disk = json.load(open(tmp_path / "stopped.json", encoding="utf-8"))
    assert on_disk == rec
    assert rec["stage"] == "build" and rec["stopped_at"] == "build"
    assert rec["time"].endswith("Z") and "T" in rec["time"]
    _no_paths_or_keys(json.dumps(rec), "someone")


# ---------------------------------------------------------------------------
# R2: RED and NEEDS_ATTENTION get a run folder (in-memory EICAR)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["eicar_red", "untrusted_needs_attention"])
def test_not_green_ticket_gets_a_run_folder_with_gate_record_and_stopped(tmp_path, case):
    eicar = build_eicar()
    if case == "eicar_red":
        # in memory only: EICAR in a header, so no part explains the door finding -> ticket RED
        srv, raw = FakeClamd("detect"), F.three_messages_eml().replace(
            b"Subject: Fwd: statements", b"Subject: " + eicar, 1)
    else:
        srv, raw = FakeClamd("ok"), F.three_messages_eml()        # canary not detected: untrusted session
    try:
        res = P.process_email(raw, session=_session(srv), submitted_by="alice",
                              pdfid_deadline_s=60, parse_deadline_s=60, retry=FAST_RETRY)
    finally:
        srv.close()
    want = "RED" if case == "eicar_red" else "NEEDS_ATTENTION"
    assert res.ticket_lane == want
    g = RC.gate_record(res, run_record={"test": True})
    out_root = tmp_path / "out"
    pending = out_root / "_pending_0123456789ab_x"
    pending.mkdir(parents=True)
    (pending / "gate.log").write_text("gate log\n", encoding="utf-8")
    AT = _load_answer_ticket()
    with pytest.raises(SystemExit) as ei:
        AT.gate_outcome(g, str(pending), str(out_root))
    assert f"lane {want}: nothing is released" in str(ei.value)     # the message the dashboard parses
    assert not pending.exists()
    troot = out_root / res.ticket_id
    run_id = (troot / "LATEST").read_text(encoding="utf-8").strip()
    assert RUN_RE.match(run_id)
    latest = json.load(open(troot / "latest.json", encoding="utf-8"))
    assert latest["status"] == "stopped" and latest["stage"] == "gate" and latest["run_id"] == run_id
    run = troot / run_id
    assert sorted(os.listdir(run)) == ["gate.json", "gate.log", "stopped.json"]
    gj = json.load(open(run / "gate.json", encoding="utf-8"))
    assert gj["ticket_lane"] == want and gj["ticket_id"] == res.ticket_id
    st = json.load(open(run / "stopped.json", encoding="utf-8"))
    assert st["stage"] == "gate" and want in st["reason"]
    _no_paths_or_keys(json.dumps(st))
    for f in os.listdir(run):                       # the canary bytes never reach the disk
        data = (run / f).read_bytes()
        assert eicar not in data and base64.b64encode(eicar)[:40] not in data


# ---------------------------------------------------------------------------
# R3: extraction summary, path-scrubbed
# ---------------------------------------------------------------------------

def _fake_frozen_run(d):
    d.mkdir(parents=True)
    (d / "FROZEN.json").write_text(json.dumps({
        "pdf_sha256": "ab" * 32, "n_result_files": 3, "frozen_at": "2026-12-01T00:00:00",
        "pins": {"ocr-det-model": "1" * 40, "ocr-rec-model": "2" * 40}}), encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps({"pdf": WIN_PATH, "pages_pypdf": 3}), encoding="utf-8")
    (d / "progress.json").write_text(json.dumps({
        "start_time": "2026-12-01T00:00:00", "end_time": "2026-12-01T00:10:00", "pages_total": 3,
        "ocr_pages_in_this_run": 3, "stage1_pages_done": 3, "stage1_avg_s_per_page": 2.5,
        "stage2_regions_done": 2, "stage2_avg_s_per_region": 15.0, "elapsed_h": 0.17, "model_calls": 9,
        "route_counts": {"SCANNED": 3}, "stage": "finished", "errors": [f"oops at {POSIX_PATH}"],
        "warning": f"key {FAKE_KEY}"}), encoding="utf-8")
    (d / "tables_summary.json").write_text(json.dumps([
        {"page": 1, "table_id": 0, "decision": "escalate: structure_unreadable"},
        {"page": 2, "table_id": 0, "decision": "keep"},
        {"page": 2, "table_id": 1, "decision": "escalate: arithmetic"}]), encoding="utf-8")


def test_extraction_summary_has_pages_tables_timings_models_and_no_paths(tmp_path):
    fr = tmp_path / "work" / "extract_runs" / "abcdef"
    _fake_frozen_run(fr)
    routes = {
        "p-frozen": {"filename": "scan.pdf", "sha256": "ab" * 32, "route": "frozen run", "run": str(fr)},
        "p-native": {"filename": "text.pdf", "sha256": "cd" * 32, "route": "native text layer",
                     "n_pages": 4, "pages_needing_ocr": []},
        "p-held": {"filename": "held.pdf", "route": "not released"}}
    s = RC.extraction_summary(routes, {"extraction": 1.25})
    text = json.dumps(s)
    _no_paths_or_keys(text, str(tmp_path), "someone", "extract_runs")
    assert s["stage_seconds"] == {"extraction": 1.25}
    f = s["parts"]["p-frozen"]
    assert f["route"] == "frozen run" and f["pages"] == 3 and f["frozen_result_files"] == 3
    assert f["tables"] == {"n": 3, "escalated": 2}
    assert f["timings"]["stage1_avg_s_per_page"] == 2.5 and f["timings"]["elapsed_h"] == 0.17
    assert f["timings"]["start_time"] == "2026-12-01T00:00:00"
    assert sorted(f["models"]) == ["ocr-det-model", "ocr-rec-model"]
    assert f["errors"] == 1
    n = s["parts"]["p-native"]
    assert n["pages"] == 4 and n["pages_needing_ocr"] == 0 and n["tables"] is None
    assert n["models"] == [] and "no OCR" in n["note"]
    assert s["parts"]["p-held"]["route"] == "not released" and s["parts"]["p-held"]["pages"] is None


# ---------------------------------------------------------------------------
# database: a GREEN synthetic ticket with a sealed hash-embedder build
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def green(pg, tmp_path_factory):
    app = db.connect(pg, database=TEST_DATABASE, role="app")
    srv = FakeClamd("detect")
    try:
        raw = F.synthetic_ticket_eml()
        res = P.process_email(raw, session=_session(srv), submitted_by="alice",
                              pdfid_deadline_s=60, parse_deadline_s=60)
        store.persist(app, raw, res, run_record={"test": True})
        assert res.ticket_lane == "GREEN"
    finally:
        srv.close()
        app.close()
    d = tmp_path_factory.mktemp("index_runs_t7")
    proc = subprocess.run(
        [sys.executable, "-I", os.path.join(PROJECT_ROOT, "scripts", "build_index.py"),
         "--ticket", res.ticket_id, "--user", "alice", "--database", TEST_DATABASE, "--embedder", "hash",
         "--recall-queries", "5", "--out-dir", str(d)],
        capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert proc.returncode == 0, proc.stderr[-4000:]
    eml = tmp_path_factory.mktemp("eml_t7") / "synthetic.eml"
    eml.write_bytes(raw)                                        # synthetic fixture, no canary
    return {"ticket": res.ticket_id, "user": "alice", "eml": str(eml)}


def _main(AT, monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["answer_ticket.py", *argv])
    try:
        return AT.main()
    except (SystemExit, Exception) as exc:      # the stop is recorded, then re-raised
        return exc


def _fake_gate(ticket):
    def run_gate(eml, user, database, out_dir, out_root):
        with open(os.path.join(out_dir, "gate.json"), "w", encoding="utf-8") as fh:
            json.dump({"ticket_id": ticket, "ticket_lane": "GREEN"}, fh)
        return ticket
    return run_gate


@pytest.mark.parametrize("stage", ["extraction", "build"])
def test_stage_failure_writes_stopped_and_updates_latest(green, tmp_path, monkeypatch, stage):
    AT = _load_answer_ticket()
    monkeypatch.setattr(AT, "run_gate", _fake_gate(green["ticket"]))

    def boom(*a, **k):
        raise RuntimeError(f"{stage} broke at {WIN_PATH} with {FAKE_KEY}")
    if stage == "extraction":
        monkeypatch.setattr(AT, "needs_ocr", boom)
    else:
        monkeypatch.setattr(AT, "run_build", boom)
    out_root = tmp_path / "out"
    rc = _main(AT, monkeypatch, ["--eml", green["eml"], "--provider", "fake", "--user", green["user"],
                                 "--database", TEST_DATABASE, "--embedder", "hash", "--out-root", str(out_root)])
    assert isinstance(rc, BaseException)
    troot = out_root / green["ticket"]
    run_id = (troot / "LATEST").read_text(encoding="utf-8").strip()
    latest = json.load(open(troot / "latest.json", encoding="utf-8"))
    assert latest["status"] == "stopped" and latest["stage"] == stage
    st = json.load(open(troot / run_id / "stopped.json", encoding="utf-8"))
    assert st["stage"] == stage and "broke" in st["reason"]
    _no_paths_or_keys(json.dumps(st), "someone")
    assert (troot / run_id / "gate.json").is_file()
    assert not [n for n in os.listdir(out_root) if n.startswith("_pending_")]
    if stage == "build":                                       # R3: written once extraction is done
        es = json.load(open(troot / run_id / "extraction_summary.json", encoding="utf-8"))
        assert [p["route"] for p in es["parts"].values()] == ["native text layer"]
        _no_paths_or_keys(json.dumps(es), str(tmp_path))


def test_gate_failure_before_a_ticket_writes_stopped_in_the_pending_folder(green, tmp_path, monkeypatch):
    AT = _load_answer_ticket()

    def gate_fails(eml, user, database, out_dir, out_root):
        raise SystemExit(f"gate failed (exit 2); see {out_dir}/gate.log")
    monkeypatch.setattr(AT, "run_gate", gate_fails)
    out_root = tmp_path / "out"
    rc = _main(AT, monkeypatch, ["--eml", green["eml"], "--provider", "fake", "--user", green["user"],
                                 "--database", TEST_DATABASE, "--embedder", "hash", "--out-root", str(out_root)])
    assert isinstance(rc, SystemExit)
    assert str(rc.code).startswith("gate failed (exit 2)")      # the message the dashboard parses
    pend = [n for n in os.listdir(out_root) if n.startswith("_pending_")]
    assert len(pend) == 1
    st = json.load(open(out_root / pend[0] / "stopped.json", encoding="utf-8"))
    assert st["stage"] == "gate" and st["reason"].startswith("gate failed (exit 2)")
    _no_paths_or_keys(json.dumps(st), str(tmp_path))


# ---------------------------------------------------------------------------
# R3 + R4 wired: a complete synthetic run (reuse, hash embedder, Fake model)
# ---------------------------------------------------------------------------

def test_complete_run_writes_extraction_summary_and_retrieval_receipts(green, tmp_path, monkeypatch, pg):
    AT = _load_answer_ticket()
    out_root = tmp_path / "out"
    rc = _main(AT, monkeypatch, ["--eml", green["eml"], "--provider", "fake", "--user", green["user"],
                                 "--database", TEST_DATABASE, "--embedder", "hash", "--reuse", "--force",
                                 "--out-root", str(out_root)])
    assert rc == 0
    troot = out_root / green["ticket"]
    run_id = (troot / "LATEST").read_text(encoding="utf-8").strip()
    run = troot / run_id
    es = json.load(open(run / "extraction_summary.json", encoding="utf-8"))
    assert es["parts"] and all(p["pages"] for p in es["parts"].values())
    _no_paths_or_keys(json.dumps(es), str(tmp_path))
    rr = json.load(open(run / "retrieval_receipts.json", encoding="utf-8"))
    answers = json.load(open(run / "answers.json", encoding="utf-8"))
    qids = [q["qid"] for q in answers["extraction"]["questions"]] if "extraction" in answers else None
    assert rr["run_id"] == run_id and rr["receipts"]
    if qids is not None:
        assert [r["qid"] for r in rr["receipts"]] == qids
    for r in rr["receipts"]:
        _check_receipt(r)
    _no_paths_or_keys(json.dumps(rr), str(tmp_path))
    dq = answers["document_quality"]                            # Task 8: validation ran and was stored
    assert dq["status"] == "complete" and dq["validation_id"], dq
    assert "document_issues" in answers and (run / "quality_issues.json").is_file()
    assert "## Document issues" in (run / "review.md").read_text(encoding="utf-8")
    conn = db.connect(pg, database=TEST_DATABASE, role="worker")
    try:
        rows = conn.execute("SELECT qid, run_id, receipt FROM tg.read_retrieval_receipts(%s, %s)",
                            (green["user"], uuid.UUID(green["ticket"]))).fetchall()
    finally:
        conn.close()
    mine = [r for r in rows if r[1] == run_id]
    assert [r[0] for r in mine] == [r["qid"] for r in rr["receipts"]]
    for _, _, rec in mine:
        _check_receipt(rec)


def _check_receipt(r):
    assert re.match(r"^[0-9a-f]{64}$", r["query_sha256"]) and "query" not in r
    ranks = [c["rank"] for c in r["candidates"]]
    assert ranks == list(range(1, len(ranks) + 1)) and ranks
    for c in r["candidates"]:
        assert set(c) >= {"rank", "chunk_id", "kind", "scores"} and "text" not in c
        assert "rrf" in c["scores"]
    t = r["timings_ms"]
    assert set(t) >= {"embed", "search", "total"} and all(v >= 0 for v in t.values())
    assert isinstance(r["rounds"], list) and r["rounds"]


def test_retrieval_receipts_are_append_only_and_access_checked(green, pg):
    app = db.connect(pg, database=TEST_DATABASE, role="app")
    try:
        rows = app.execute("SELECT count(*) FROM tg.read_retrieval_receipts(%s, %s)",
                           (green["user"], uuid.UUID(green["ticket"]))).fetchone()
        assert rows[0] >= 0
        with pytest.raises(Exception):
            app.execute("SELECT * FROM tg.read_retrieval_receipts(%s, %s)",
                        ("mallory", uuid.UUID(green["ticket"]))).fetchall()
        app.rollback()
        with pytest.raises(Exception):
            app.execute("UPDATE tg.retrieval_receipts SET qid = 'x'")
        app.rollback()
    finally:
        app.close()
