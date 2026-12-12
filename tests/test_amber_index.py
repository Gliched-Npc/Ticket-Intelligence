"""Task 7 end to end in the test database: an AMBER ("not sure") attachment is
indexed with its flags, a RED ("don't touch") one is not, and the database
refuses an AMBER chunk stored without its flags.

The email goes through the real intake and gate (fake clamd), then
scripts/build_index.py runs as a subprocess with the hash embedder.
"""

from __future__ import annotations

import uuid

import numpy as np
import psycopg
import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
from ticketgate import chunking as C
from ticketgate import db
from ticketgate import pipeline as P
from ticketgate import ragstore as R
from ticketgate import scan as S
from ticketgate import store
from ticketgate import verify as V

from conftest import TEST_DATABASE
from test_rag_db import _build


@pytest.fixture(scope="module")
def amber(pg, tmp_path_factory):
    app = db.connect(pg, database=TEST_DATABASE, role="app")
    srv = FakeClamd("detect")
    try:
        sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=10,
                                settings_provider=lambda: FAKE_SETTINGS,
                                image_provider=lambda: FAKE_IMAGE, git_commit="test").start()
        raw = F.amber_lanes_eml()
        res = P.process_email(raw, session=sess, submitted_by="alice",
                              pdfid_deadline_s=60, parse_deadline_s=60)
        store.persist(app, raw, res, run_record={"test": True})
    finally:
        srv.close()
    # A failed build is recorded, not raised: it must show as a FAILED test
    # (e.g. the database refusing AMBER chunks without flags), not a setup error.
    try:
        report, build_error = _build(res.ticket_id, "alice", tmp_path_factory.mktemp("amber_runs")), None
    except AssertionError as e:
        report, build_error = None, str(e)
    files = {p.filename: p.part_id for p in res.intake.leaves()}
    yield {"res": res, "report": report, "build_error": build_error, "files": files, "app": app}
    app.close()


def _chunks(conn, t):
    return R.read_chunks(conn, "alice", t)


def test_index_build_succeeds(amber):
    assert amber["build_error"] is None, amber["build_error"]


def test_amber_parts_are_indexed_with_their_flags(amber, worker_conn):
    assert amber["build_error"] is None, amber["build_error"]
    t, f = amber["res"].ticket_id, amber["files"]
    rows = _chunks(worker_conn, t)
    js = [r for r in rows if str(r["part_id"]) == f["risk_note.pdf"]]
    mis = [r for r in rows if str(r["part_id"]) == f["statement.png"]]
    assert js and mis
    assert any(F.AMBER_PDF_TEXT in r["text"] for r in js)          # the text was read
    for r in js:
        assert {"amber:PDF_ACTIVE_CONTENT", "amber:PDF_TOKENS_OUTSIDE_STREAMS"} <= set(r["quality_flags"])
    for r in mis:
        assert "amber:TYPE_MISMATCH" in r["quality_flags"]
    assert amber["report"]["amber_parts"] == {
        f["risk_note.pdf"]: ["PDF_ACTIVE_CONTENT", "PDF_TOKENS_OUTSIDE_STREAMS"],
        f["statement.png"]: ["TYPE_MISMATCH"]}


def test_red_parts_are_not_indexed(amber, worker_conn):
    assert amber["build_error"] is None, amber["build_error"]
    t, f = amber["res"].ticket_id, amber["files"]
    parts = {str(r["part_id"]) for r in _chunks(worker_conn, t)}
    assert f["tool.exe"] not in parts and f["bundle.zip"] not in parts


def test_green_chunks_carry_no_amber_flag(amber, worker_conn):
    assert amber["build_error"] is None, amber["build_error"]
    t, f = amber["res"].ticket_id, amber["files"]
    amber_parts = {f["risk_note.pdf"], f["statement.png"]}
    for r in _chunks(worker_conn, t):
        if str(r["part_id"]) not in amber_parts:
            assert not [x for x in r["quality_flags"] if x.startswith("amber:")], r["kind"]


def _one_chunk(amber, part_name: str, flags: list[str]) -> C.Chunk:
    res, f = amber["res"], amber["files"]
    p = next(x for x in res.intake.leaves() if x.part_id == f[part_name])
    c = C._mk(res.ticket_id, p.part_id, p.sha256, f"test:{uuid.uuid4()}", kind=C.K_ATTACHMENT,
              text="smuggled", provenance="email", message_ref=p.message_ref, flags=flags,
              meta={})
    c.token_count = 1
    return c


def _insert(amber, chunk):
    return R.insert_build(amber["app"], user_id="alice", ticket_id=amber["res"].ticket_id,
                          documents=[], chunks=[chunk], vectors=np.zeros((1, 1024), dtype=np.float32),
                          embed_model="test", embed_revision="test", record={"test": True})


def test_database_refuses_amber_chunk_without_flags(amber):
    with pytest.raises(psycopg.errors.CheckViolation, match="must carry its flags"):
        _insert(amber, _one_chunk(amber, "risk_note.pdf", []))
    with pytest.raises(psycopg.errors.CheckViolation, match="must carry its flags"):
        _insert(amber, _one_chunk(amber, "risk_note.pdf", ["amber:PDF_ACTIVE_CONTENT"]))  # one missing
    _insert(amber, _one_chunk(amber, "risk_note.pdf",
                              ["amber:PDF_ACTIVE_CONTENT", "amber:PDF_TOKENS_OUTSIDE_STREAMS"]))


def test_database_refuses_chunk_of_red_part(amber):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="not released"):
        _insert(amber, _one_chunk(amber, "bundle.zip", []))


def test_readback_reports_amber_citations(amber, worker_conn):
    assert amber["build_error"] is None, amber["build_error"]
    t, f = amber["res"].ticket_id, amber["files"]
    rows = _chunks(worker_conn, t)
    js = next(r for r in rows if str(r["part_id"]) == f["risk_note.pdf"])
    green = next(r for r in rows if not [x for x in r["quality_flags"] if x.startswith("amber:")])

    class _Pack:
        thread: list = []
        chunks = {r["chunk_id"]: {"kind": r["kind"], "text_sha256": r["text_sha256"]} for r in (js, green)}
        labels = {"E1": js["chunk_id"], "E2": green["chunk_id"]}
    answers = [{"citations": ["E1", "E2"], "flags": []}]
    rb = V.readback(worker_conn, "alice", t, str(js["build_id"]), _Pack(), answers)
    assert rb["ok"], rb
    d = {c["citation"]: c for c in answers[0]["citation_details"]}
    assert d["E1"]["amber"] == ["PDF_ACTIVE_CONTENT", "PDF_TOKENS_OUTSIDE_STREAMS"]
    assert d["E2"]["amber"] == []
    assert answers[0]["flags"] == ["E1 is from an AMBER attachment (not sure, check it): "
                                   "PDF_ACTIVE_CONTENT, PDF_TOKENS_OUTSIDE_STREAMS"]


def test_a_pdf_whose_isolated_extraction_fails_is_recorded_not_read(pg, tmp_path, monkeypatch, worker_conn):
    """The extraction worker gets a deadline it cannot meet: the PDF parts are
    recorded as not read, with the reason; the build itself still succeeds."""
    app = db.connect(pg, database=TEST_DATABASE, role="app")
    srv = FakeClamd("detect")
    try:
        sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=10,
                                settings_provider=lambda: FAKE_SETTINGS,
                                image_provider=lambda: FAKE_IMAGE, git_commit="test").start()
        raw = F.amber_lanes_eml()
        res = P.process_email(raw, session=sess, submitted_by="alice", pdfid_deadline_s=60, parse_deadline_s=60)
        store.persist(app, raw, res, run_record={"test": True})
    finally:
        srv.close()
        app.close()
    monkeypatch.setenv("PDF_EXTRACT_DEADLINE_SECONDS", "0.001")
    _build(res.ticket_id, "alice", tmp_path / "runs")
    files = {p.filename: p.part_id for p in res.intake.leaves()}
    rows = _chunks(worker_conn, res.ticket_id)
    for name in ("risk_note.pdf", "statement.png"):            # both are PDFs by their bytes
        mine = [r for r in rows if str(r["part_id"]) == files[name]]
        assert len(mine) == 1 and mine[0]["kind"] == C.K_ATTACHMENT, name
        assert "not read: text-layer extraction: timeout" in mine[0]["text"], mine[0]["text"]
        assert F.AMBER_PDF_TEXT not in mine[0]["text"]
