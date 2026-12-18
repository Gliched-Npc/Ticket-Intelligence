"""Task 8 step 4: migration 012 (append-only quality runs and issues),
quality_store.run and scripts/validate_document.py, on a synthetic GREEN
ticket with a sealed hash-embedder build in the separate test database."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid

import psycopg
import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
from ticketgate import db
from ticketgate import pipeline as P
from ticketgate import quality_store as QS
from ticketgate import ragstore as R
from ticketgate import scan as S
from ticketgate import store

from conftest import PROJECT_ROOT, TEST_DATABASE


@pytest.fixture(scope="module")
def ticket(pg, tmp_path_factory):
    app = db.connect(pg, database=TEST_DATABASE, role="app")
    srv = FakeClamd("detect")
    try:
        raw = F.synthetic_ticket_eml()
        sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=5.0,
                                settings_provider=lambda: FAKE_SETTINGS, image_provider=lambda: FAKE_IMAGE,
                                git_commit="test").start()
        res = P.process_email(raw, session=sess, submitted_by="alice", pdfid_deadline_s=60, parse_deadline_s=60)
        store.persist(app, raw, res, run_record={"test": True})
        assert res.ticket_lane == "GREEN"
    finally:
        srv.close()
        app.close()
    d = tmp_path_factory.mktemp("index_runs_q")
    proc = subprocess.run(
        [sys.executable, "-I", os.path.join(PROJECT_ROOT, "scripts", "build_index.py"),
         "--ticket", res.ticket_id, "--user", "alice", "--database", TEST_DATABASE, "--embedder", "hash",
         "--recall-queries", "5", "--out-dir", str(d)],
        capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert proc.returncode == 0, proc.stderr[-4000:]
    return {"ticket": res.ticket_id, "user": "alice"}


def _conns(pg):
    return db.connect(pg, database=TEST_DATABASE, role="worker"), db.connect(pg, database=TEST_DATABASE, role="app")


def _fake_issue(chunk_id: str) -> dict:
    return {"type": "conflict", "class": "unchecked", "summary": "page 1: a test issue", "key": "0123456789abcdef",
            "chunk_ids": [chunk_id], "pages": [1], "evidence": [{"raw": "1"}], "match": "exact", "details": {},
            "readings": []}


def test_run_stores_a_run_and_a_rerun_adds_a_new_one(ticket, pg, tmp_path):
    read, app = _conns(pg)
    try:
        r1 = QS.run(read, app, ticket["user"], ticket["ticket"], out_dir=str(tmp_path))
        r2 = QS.run(read, app, ticket["user"], ticket["ticket"])
        assert r1["validation_id"] != r2["validation_id"]
        runs = read.execute("SELECT validation_id FROM tg.read_quality_runs(%s, %s)",
                            (ticket["user"], uuid.UUID(ticket["ticket"]))).fetchall()
        assert [str(x[0]) for x in runs][-2:] == [r1["validation_id"], r2["validation_id"]]
        latest = QS.read_latest(read, ticket["user"], ticket["ticket"])
        assert latest["validation_id"] == r2["validation_id"] and latest["n_facts"] == r2["n_facts"]
        saved = json.load(open(tmp_path / "quality_issues.json", encoding="utf-8"))
        assert saved["validation_id"] == r1["validation_id"] and "counts" in saved
    finally:
        read.close()
        app.close()


def test_issues_are_stored_and_read_back_by_the_latest_run(ticket, pg):
    read, app = _conns(pg)
    try:
        cid = R.read_chunks(read, ticket["user"], ticket["ticket"])[0]["chunk_id"]
        build = R.read_chunks(read, ticket["user"], ticket["ticket"])[0]["build_id"]
        res = {"n_facts": 3, "issues": [_fake_issue(cid)], "counts": {"conflict": 1},
               "classes": {"unchecked": 1}, "seconds": 0.1}
        vid = QS.store(app, ticket["user"], ticket["ticket"], build, res)
        latest = QS.read_latest(read, ticket["user"], ticket["ticket"])
        assert latest["validation_id"] == vid and [i["key"] for i in latest["issues"]] == ["0123456789abcdef"]
    finally:
        read.close()
        app.close()


def test_rows_are_append_only_and_access_checked(ticket, pg):
    read, app = _conns(pg)
    try:
        QS.run(read, app, ticket["user"], ticket["ticket"])
        for sql in ("UPDATE tg.quality_runs SET n_facts = 0", "DELETE FROM tg.quality_runs",
                    "UPDATE tg.quality_issues SET summary = 'x'", "DELETE FROM tg.quality_issues"):
            with pytest.raises(psycopg.Error):
                app.execute(sql)
            app.rollback()
        with pytest.raises(psycopg.Error):
            read.execute("SELECT * FROM tg.read_quality_runs(%s, %s)", ("mallory", uuid.UUID(ticket["ticket"])))
        read.rollback()
        with pytest.raises(psycopg.Error):
            read.execute("SELECT * FROM tg.quality_runs")
        read.rollback()
    finally:
        read.close()
        app.close()


def test_an_issue_cannot_point_outside_its_build(ticket, pg):
    read, app = _conns(pg)
    try:
        build = R.read_chunks(read, ticket["user"], ticket["ticket"])[0]["build_id"]
        res = {"n_facts": 0, "issues": [_fake_issue(str(uuid.uuid4()))], "counts": {}, "classes": {}, "seconds": 0}
        with pytest.raises(psycopg.Error):
            QS.store(app, ticket["user"], ticket["ticket"], build, res)
        app.rollback()
        with pytest.raises(psycopg.Error):        # a build that is not this ticket's
            QS.store(app, ticket["user"], ticket["ticket"], str(uuid.uuid4()), dict(res, issues=[]))
        app.rollback()
    finally:
        read.close()
        app.close()


def test_validate_document_script(ticket, tmp_path):
    proc = subprocess.run(
        [sys.executable, "-I", os.path.join(PROJECT_ROOT, "scripts", "validate_document.py"), "--ticket",
         ticket["ticket"], "--user", ticket["user"], "--database", TEST_DATABASE, "--out-dir", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout[:proc.stdout.index("\n}") + 2])
    assert out["validation_id"] and out["n_facts"] >= 0 and (tmp_path / "quality_issues.json").is_file()
