"""Database: persistence, per-user access, the release gate, append-only lanes.

Runs against the separate test database (conftest.TEST_DATABASE), as the
limited roles tg_app and tg_worker. The superuser connection is used only
to prove that the triggers hold even for it.
"""

from __future__ import annotations

import hashlib
import uuid

import psycopg
import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
from ticketgate import lanes as L
from ticketgate import pipeline as P
from ticketgate import runrecord
from ticketgate import scan as S
from ticketgate import store
from ticketgate.clamd import build_eicar


@pytest.fixture(scope="module")
def clamd():
    srv = FakeClamd("detect")
    yield srv
    srv.close()


def _ingest(conn, raw: bytes, srv, *, user="alice", run_record=None) -> P.TicketResult:
    sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE, git_commit="test").start()
    res = P.process_email(raw, session=sess, submitted_by=user,
                          pdfid_deadline_s=60, parse_deadline_s=60)
    store.persist(conn, raw, res, run_record=run_record)
    return res


def _part(res: P.TicketResult, filename: str) -> str:
    return next(p.part_id for p in res.intake.leaves() if p.filename == filename)


def _insert_decision(conn, ticket, part, decision, actor="system", by="system:test"):
    with conn.transaction():
        conn.execute("INSERT INTO tg.lane_decisions (ticket_id, target_kind, part_id, decision, "
                     "actor_kind, decided_by) VALUES (%s, 'part', %s, %s, %s, %s)",
                     (uuid.UUID(ticket), uuid.UUID(part), decision, actor, by))


# --- roles ------------------------------------------------------------------------

def test_app_and_worker_are_limited_roles(app_conn, worker_conn):
    for conn, name in ((app_conn, "tg_app"), (worker_conn, "tg_worker")):
        user, superuser, createrole, createdb = conn.execute(
            "SELECT current_user, rolsuper, rolcreaterole, rolcreatedb FROM pg_roles "
            "WHERE rolname = current_user").fetchone()
        assert (user, superuser, createrole, createdb) == (name, False, False, False)


def test_worker_cannot_read_raw_email_bytes(worker_conn):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        worker_conn.execute("SELECT bytes FROM tg.raw_emails LIMIT 1")
    worker_conn.rollback()


def test_app_cannot_change_or_delete_history(app_conn, clamd):
    res = _ingest(app_conn, F.three_messages_eml(), clamd)
    for stmt in ("UPDATE tg.lane_decisions SET decision = 'GREEN'",
                 "DELETE FROM tg.lane_decisions",
                 "DELETE FROM tg.scan_receipts",
                 "UPDATE tg.raw_emails SET bytes = ''::bytea",
                 "TRUNCATE tg.lane_decisions"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute(stmt)
        app_conn.rollback()
    assert res.ticket_lane == L.GREEN


def test_triggers_hold_even_for_superuser(super_conn, app_conn, clamd):
    _ingest(app_conn, F.duplicate_pdf_eml(), clamd)
    for stmt in ("UPDATE tg.lane_decisions SET decision = 'GREEN'",
                 "DELETE FROM tg.lane_decisions", "TRUNCATE tg.scan_receipts CASCADE"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            super_conn.execute(stmt)
        super_conn.rollback()


# --- 19 stored: messages, parts, receipts, recovery through the gate -------------

def test_three_messages_stored_and_released_byte_identical(app_conn, worker_conn, clamd):
    raw = F.three_messages_eml()
    rr = runrecord.collect()
    res = _ingest(app_conn, raw, clamd, run_record=rr)
    t = res.ticket_id
    rows = store.list_parts(app_conn, "alice", t)
    leaves = {r["filename"]: r for r in rows if r["kind"] == "leaf" and r["filename"]}
    assert {n: leaves[n]["header_message_id"] for n in leaves} == {
        "brief.docx": "<m1@example.test>", "statement_a.pdf": "<m2@example.test>",
        "statement_b.pdf": "<m3@example.test>"}
    assert leaves["statement_b.pdf"]["header_date"] == "Tue, 01 Dec 2026 08:00:00 +0000"
    assert all(r["lane"] == "GREEN" for r in leaves.values())
    n_receipts = app_conn.execute("SELECT count(*) FROM tg.scan_receipts WHERE ticket_id = %s "
                                  "AND target_kind = 'part'", (uuid.UUID(t),)).fetchone()[0]
    assert n_receipts == len(res.intake.leaves())
    for name, payload in (("brief.docx", F.DOCX), ("statement_a.pdf", F.PDF_A),
                          ("statement_b.pdf", F.PDF_B)):
        got = store.fetch_released_part(worker_conn, "alice", t, str(leaves[name]["part_id"]))
        assert got == payload
    stored = app_conn.execute("SELECT record FROM tg.run_records WHERE ticket_id = %s",
                              (uuid.UUID(t),)).fetchone()[0]
    assert "cpu" in stored and "packages" in stored and "pypdf" in stored["packages"]


def test_receipt_columns_have_no_paths_and_full_counts(app_conn, clamd):
    res = _ingest(app_conn, F.three_messages_eml(), clamd)
    cols = [r[0] for r in app_conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'tg' AND table_name = 'scan_receipts'").fetchall()]
    assert not any("path" in c for c in cols)
    for needed in ("receipt_id", "ticket_id", "message_ref", "git_commit", "clamd_image",
                   "loaded_settings", "reason_codes", "reason_count", "reason_detail_truncated"):
        assert needed in cols
    row = app_conn.execute("SELECT token_count_total, tokens_stored, tokens_truncated, "
                           "parser_message_count, parser_messages_truncated FROM tg.pdf_screens "
                           "WHERE ticket_id = %s LIMIT 1", (uuid.UUID(res.ticket_id),)).fetchone()
    assert row is not None and row[2] is False and row[4] is False


# --- per-user access ----------------------------------------------------------------

def test_access_is_per_user_and_ticket(app_conn, worker_conn, clamd):
    res = _ingest(app_conn, F.three_messages_eml(), clamd, user="alice")
    other = _ingest(app_conn, F.duplicate_pdf_eml(), clamd, user="bob")
    assert store.list_parts(app_conn, "mallory", res.ticket_id) == []
    assert store.list_parts(app_conn, "bob", res.ticket_id) == []          # bob's own ticket only
    assert store.list_parts(app_conn, "bob", other.ticket_id) != []
    part = _part(res, "brief.docx")
    with pytest.raises(store.NotReleased, match="access denied"):
        store.fetch_released_part(worker_conn, "bob", res.ticket_id, part)
    # knowing a valid ticket id and part id is not enough
    with pytest.raises(store.NotReleased, match="access denied"):
        store.fetch_released_part(worker_conn, "mallory", res.ticket_id, part)


# --- 23 stored: RED is final, never released --------------------------------------

def test_red_part_never_released_and_cannot_be_changed(app_conn, worker_conn, super_conn, clamd):
    res = _ingest(app_conn, F.eicar_eml(), clamd)
    t = res.ticket_id
    store.grant_access(app_conn, t, "rita", can_review=True, granted_by="admin")
    bad = _part(res, "eicar.com")
    assert app_conn.execute("SELECT tg.part_lane(%s, %s)", (uuid.UUID(t), uuid.UUID(bad))).fetchone()[0] == "RED"
    with pytest.raises(store.NotReleased, match="RED"):
        store.fetch_released_part(worker_conn, "alice", t, bad)
    for decision, actor in (("GREEN", "system"), ("AMBER", "system"), ("APPROVED", "human"),
                            ("REJECTED", "human"), ("RED", "system")):
        for conn in (app_conn, super_conn):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="final"):
                _insert_decision(conn, t, bad, decision, actor, "rita")
    # the other attachments still go through
    assert store.fetch_released_part(worker_conn, "alice", t, _part(res, "clean.pdf")) == F.PDF_A
    assert store.fetch_released_part(worker_conn, "alice", t, _part(res, "clean.docx")) == F.DOCX
    # and the infected bytes are inside the stored original only, never returned
    with pytest.raises(store.NotReleased):
        store.fetch_released_part(worker_conn, "alice", t, bad)
    assert build_eicar() not in b"".join(
        bytes(r[0]) for r in app_conn.execute("SELECT result::text::bytea FROM tg.pdf_screens "
                                              "WHERE ticket_id = %s", (uuid.UUID(t),)).fetchall())


# --- task 7: AMBER read with flags, RED never, no human decisions ---------------------

def _release(conn, t, p):
    return conn.execute("SELECT tg.part_release(%s, %s)", (uuid.UUID(t), uuid.UUID(p))).fetchone()[0]


def test_amber_is_released_with_flags_and_red_is_not(app_conn, worker_conn, clamd):
    # Task 7: AMBER = not sure (read, flagged); RED = don't touch (never read).
    res = _ingest(app_conn, F.amber_lanes_eml(), clamd)
    t = res.ticket_id
    js, mis = _part(res, "risk_note.pdf"), _part(res, "statement.png")
    exe, z = _part(res, "tool.exe"), _part(res, "bundle.zip")
    for p in (js, mis):
        assert app_conn.execute("SELECT tg.part_lane(%s, %s)", (uuid.UUID(t), uuid.UUID(p))).fetchone()[0] == "AMBER"
        assert _release(worker_conn, t, p) == "flagged"
    assert store.fetch_released_part(worker_conn, "alice", t, mis) == F.PDF_B
    assert b"/JavaScript" in store.fetch_released_part(worker_conn, "alice", t, js)
    for p in (exe, z):
        assert _release(worker_conn, t, p) is None
        with pytest.raises(store.NotReleased, match="RED"):
            store.fetch_released_part(worker_conn, "alice", t, p)
    # a GREEN part is "full"
    body = next(p.part_id for p in res.intake.leaves() if p.role == "body")
    assert _release(worker_conn, t, body) == "full"


def test_amber_list_in_python_equals_the_database(app_conn):
    db_codes = app_conn.execute("SELECT tg.amber_readable_codes()").fetchone()[0]
    assert sorted(db_codes) == sorted(L.AMBER_CODES)


def test_python_release_mode_matches_the_database(app_conn, clamd):
    res = _ingest(app_conn, F.amber_lanes_eml(), clamd)
    t = res.ticket_id
    for p in res.intake.leaves():
        lane, codes = res.part_lanes[p.part_id]
        assert L.release_mode(lane, codes) == _release(app_conn, t, p.part_id), p.filename


def test_release_rule_is_the_same_in_python_and_the_database(app_conn):
    """Every (decision, codes) pair, including ones the lane guard never lets
    be stored: the SQL rule behind part_release is a second line of defence."""
    code_sets = ([[]] + [[c] for c in sorted(L.AMBER_CODES | L.RED_CODES)]
                 + [sorted(L.AMBER_CODES), [L.C_TYPE_MISMATCH, L.C_ARCHIVE],
                    ["PDF_ACTIVE_CONTENT", "SOMETHING_NEW"], ["SOMETHING_NEW"]])
    lanes = [L.GREEN, L.APPROVED, L.AMBER, L.RED, L.REJECTED, L.NEEDS_ATTENTION]
    seen = set()
    for lane in lanes:
        for codes in code_sets:
            db_mode = app_conn.execute("SELECT tg.release_mode(%s, %s::text[])", (lane, codes)).fetchone()[0]
            assert L.release_mode(lane, codes) == db_mode, (lane, codes)
            seen.add(db_mode)
    assert seen == {L.RELEASE_FULL, L.RELEASE_FLAGGED, None}
    # AMBER with any don't-touch or unknown code is never read
    for bad in ([L.C_ARCHIVE], ["PDF_ACTIVE_CONTENT", L.C_EXECUTABLE], ["SOMETHING_NEW"], []):
        assert app_conn.execute("SELECT tg.release_mode('AMBER', %s::text[])", (bad,)).fetchone()[0] is None
    assert app_conn.execute("SELECT tg.release_mode('AMBER', NULL)").fetchone()[0] is None


def test_database_refuses_every_human_decision(app_conn, super_conn, clamd):
    res = _ingest(app_conn, F.amber_lanes_eml(), clamd)
    t, js = res.ticket_id, _part(res, "risk_note.pdf")
    store.grant_access(app_conn, t, "rita", can_review=True, granted_by="admin")
    for decision in ("APPROVED", "REJECTED"):
        for conn, by in ((app_conn, "alice"), (app_conn, "rita"), (super_conn, "rita")):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="system only"):
                _insert_decision(conn, t, js, decision, actor="human", by=by)
    assert _release(app_conn, t, js) == "flagged"           # unchanged


def test_database_refuses_amber_with_a_dont_touch_code(app_conn, clamd):
    raw = F.amber_lanes_eml()
    sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    res = P.process_email(raw, session=sess, submitted_by="alice")
    z = _part(res, "bundle.zip")
    res.part_lanes[z] = (L.AMBER, [L.C_ARCHIVE])            # as if Python had mislabelled it
    with pytest.raises(psycopg.errors.CheckViolation, match="AMBER needs reason codes"):
        store.persist(app_conn, raw, res)
    res.part_lanes[z] = (L.AMBER, [])                       # AMBER with no code at all
    with pytest.raises(psycopg.errors.CheckViolation, match="AMBER needs reason codes"):
        store.persist(app_conn, raw, res)


def test_gate_needs_ticket_green_even_if_part_is_green(app_conn, worker_conn, clamd):
    # Unexplained INFECTED door: ticket RED. Even if a part somehow gets a GREEN
    # lane, the gate refuses because the ticket is not GREEN.
    raw = F.three_messages_eml().replace(b"Subject: Fwd: statements",
                                         b"Subject: " + build_eicar(), 1)
    res = _ingest(app_conn, raw, clamd)
    assert res.ticket_lane == L.RED
    pid = _part(res, "brief.docx")
    with app_conn.transaction():
        app_conn.execute("INSERT INTO tg.lane_decisions (ticket_id, target_kind, part_id, decision, "
                         "actor_kind, decided_by, basis_receipt_id) "
                         "VALUES (%s, 'part', %s, 'GREEN', 'system', 'x', %s)",
                         (uuid.UUID(res.ticket_id), uuid.UUID(pid),
                          uuid.UUID(res.receipts[pid]["receipt_id"])))
    with pytest.raises(store.NotReleased, match="ticket lane is RED"):
        store.fetch_released_part(worker_conn, "alice", res.ticket_id, pid)


def test_gate_refuses_part_without_any_lane(app_conn, worker_conn, clamd):
    raw = F.three_messages_eml()
    sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    res = P.process_email(raw, session=sess, submitted_by="alice")
    pid = _part(res, "brief.docx")
    del res.part_lanes[pid]                       # stored with no lane decision at all
    store.persist(app_conn, raw, res)
    assert res.ticket_lane == L.GREEN
    with pytest.raises(store.NotReleased, match="undecided"):
        store.fetch_released_part(worker_conn, "alice", res.ticket_id, pid)


def test_system_cannot_relax_and_humans_cannot_set_lanes(app_conn, clamd):
    res = _ingest(app_conn, F.amber_lanes_eml(), clamd)
    t, js = res.ticket_id, _part(res, "risk_note.pdf")
    store.grant_access(app_conn, t, "rita", can_review=True, granted_by="admin")
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="only tighten"):
        _insert_decision(app_conn, t, js, "GREEN")
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="system only"):
        _insert_decision(app_conn, t, js, "GREEN", actor="human", by="rita")
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_decision(app_conn, t, js, "APPROVED", actor="system")
    _insert_decision(app_conn, t, js, "RED")                # the system may tighten AMBER to RED
    with pytest.raises(store.NotReleased, match="RED"):
        store.fetch_released_part(app_conn, "alice", t, js)


def test_green_without_clean_receipt_refused(app_conn, clamd):
    raw = F.eicar_eml()
    sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    res = P.process_email(raw, session=sess, submitted_by="alice")
    bad = _part(res, "eicar.com")
    res.part_lanes[bad] = (L.GREEN, [])               # a buggy caller trying to release it
    with pytest.raises(psycopg.errors.RaiseException, match="CLEAN receipt"):
        store.persist(app_conn, raw, res)
    app_conn.rollback()
    n = app_conn.execute("SELECT count(*) FROM tg.tickets WHERE ticket_id = %s",
                         (uuid.UUID(res.ticket_id),)).fetchone()[0]
    assert n == 0                                       # whole ticket rolled back


def test_receipt_must_match_part_bytes(app_conn, clamd):
    raw = F.duplicate_pdf_eml()
    sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    res = P.process_email(raw, session=sess, submitted_by="alice")
    pid = _part(res, "a.pdf")
    res.receipts[pid]["sha256"] = "0" * 64
    with pytest.raises(psycopg.errors.RaiseException, match="covers sha256"):
        store.persist(app_conn, raw, res)
    app_conn.rollback()


def test_store_refuses_to_run_inside_an_open_transaction(app_conn, clamd):
    raw = F.duplicate_pdf_eml()
    sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    res = P.process_email(raw, session=sess, submitted_by="alice")
    with app_conn.transaction():          # caller's transaction: persist would become a savepoint
        with pytest.raises(RuntimeError, match="no open transaction"):
            store.persist(app_conn, raw, res)


# --- 4: NEEDS_ATTENTION is stored, never released, never reviewable ------------------

def _ingest_with(conn, raw: bytes, sess, *, user="alice") -> P.TicketResult:
    from test_pipeline import FAST_RETRY
    res = P.process_email(raw, session=sess, submitted_by=user, retry=FAST_RETRY)
    store.persist(conn, raw, res)
    return res


def test_needs_attention_part_never_released_or_reviewed(app_conn, worker_conn, super_conn, clamd):
    from test_pipeline import _flaky_part_session
    res = _ingest_with(app_conn, F.three_messages_eml(),
                       _flaky_part_session(clamd, F.PDF_A, fail_times=99))
    t, stuck = res.ticket_id, _part(res, "statement_a.pdf")
    tid, pid = uuid.UUID(t), uuid.UUID(stuck)
    assert app_conn.execute("SELECT tg.part_lane(%s, %s)", (tid, pid)).fetchone()[0] == "NEEDS_ATTENTION"
    attempts = app_conn.execute("SELECT attempt, verdict, transient FROM tg.scan_receipts "
                                "WHERE ticket_id = %s AND part_id = %s ORDER BY attempt",
                                (tid, pid)).fetchall()
    assert attempts == [(1, "NOT_ADMITTED", True), (2, "NOT_ADMITTED", True), (3, "NOT_ADMITTED", True)]
    with pytest.raises(store.NotReleased, match="NEEDS_ATTENTION"):
        store.fetch_released_part(worker_conn, "alice", t, stuck)
    store.grant_access(app_conn, t, "rita", can_review=True, granted_by="admin")
    for decision, actor in (("GREEN", "system"), ("AMBER", "system"), ("NEEDS_ATTENTION", "system"),
                            ("APPROVED", "human"), ("REJECTED", "human")):
        for conn in (app_conn, super_conn):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="NEEDS_ATTENTION"):
                _insert_decision(conn, t, stuck, decision, actor, "rita")
    _insert_decision(app_conn, t, stuck, "RED")             # it may only tighten to RED
    assert store.fetch_released_part(worker_conn, "alice", t, _part(res, "statement_b.pdf")) == F.PDF_B


def test_needs_attention_needs_a_transient_receipt(app_conn, clamd):
    # Unexplained INFECTED door: ticket RED, CLEAN parts get no lane, so a
    # part here has no decision yet and only the receipt rule can refuse.
    raw = F.three_messages_eml().replace(b"Subject: Fwd: statements",
                                         b"Subject: " + build_eicar(), 1)
    res = _ingest(app_conn, raw, clamd)
    assert res.ticket_lane == L.RED
    pid = _part(res, "brief.docx")
    assert pid not in res.part_lanes
    with pytest.raises(psycopg.errors.RaiseException, match="transient NOT_ADMITTED"):
        with app_conn.transaction():
            app_conn.execute("INSERT INTO tg.lane_decisions (ticket_id, target_kind, part_id, decision, "
                             "actor_kind, decided_by, basis_receipt_id) "
                             "VALUES (%s, 'part', %s, 'NEEDS_ATTENTION', 'system', 'x', %s)",
                             (uuid.UUID(res.ticket_id), uuid.UUID(pid),
                              uuid.UUID(res.receipts[pid]["receipt_id"])))


def test_needs_attention_ticket_stored(app_conn, worker_conn, clamd):
    sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=0.5,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    clamd.behaviour = "never_reply"
    try:
        res = _ingest_with(app_conn, F.three_messages_eml(), sess)
    finally:
        clamd.behaviour = "detect"
    tid = uuid.UUID(res.ticket_id)
    assert app_conn.execute("SELECT tg.ticket_lane(%s)", (tid,)).fetchone()[0] == "NEEDS_ATTENTION"
    assert app_conn.execute("SELECT count(*) FROM tg.scan_receipts WHERE ticket_id = %s",
                            (tid,)).fetchone()[0] == 3
    assert app_conn.execute("SELECT count(*) FROM tg.attachments WHERE ticket_id = %s",
                            (tid,)).fetchone()[0] == 0           # never split


# --- 5: duplicate verdicts expire (database rule) -------------------------------------

def test_duplicate_receipt_must_share_session_and_signature_version(app_conn, clamd):
    for tamper in ("session", "version"):
        raw = F.duplicate_pdf_eml()
        sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=10,
                                settings_provider=lambda: FAKE_SETTINGS,
                                image_provider=lambda: FAKE_IMAGE).start()
        res = P.process_email(raw, session=sess, submitted_by="alice")
        dup = res.receipts[_part(res, "a_copy.pdf")]
        assert dup["duplicate_of_receipt_id"] is not None
        if tamper == "session":
            other = sess.renew()
            res.sessions.append(other)
            dup["session_id"] = other.session_id
        else:
            dup["signature_db_version"] = "999"
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="same scanner session"):
            store.persist(app_conn, raw, res)


def test_rescanned_duplicate_with_two_sessions_is_stored(app_conn, worker_conn, clamd):
    from test_pipeline import FAKE_VERSION_2
    from fakeclamd import FAKE_VERSION
    sess = S.ScannerSession(host="127.0.0.1", port=clamd.port, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    orig_scan = sess.scan

    def scan(data, **kw):
        rc = orig_scan(data, **kw)
        if kw["target_kind"] == "part" and data == F.PDF_A:
            clamd.versions = [FAKE_VERSION_2]
        return rc
    sess.scan = scan
    try:
        res = _ingest_with(app_conn, F.duplicate_pdf_eml(), sess)
    finally:
        clamd.versions = [FAKE_VERSION]
    tid = uuid.UUID(res.ticket_id)
    assert app_conn.execute("SELECT count(*) FROM tg.scan_sessions WHERE ticket_id = %s",
                            (tid,)).fetchone()[0] == 2
    assert store.fetch_released_part(worker_conn, "alice", res.ticket_id,
                                     _part(res, "a_copy.pdf")) == F.PDF_A


# --- duplicate uploads (store.find_uploads, task 7 review fixes) ---------------------

def _same_message(msgid: str, attachment: bytes, name: str) -> bytes:
    m = F._msg("Ops <ops@example.test>", "Desk <desk@example.test>", "Route review", "Mon, 1 Jan 2031 09:00:00 +0000",
               msgid, "Please see the attached file.")
    m.add_attachment(attachment, maintype="application", subtype="pdf", filename=name)
    return F._as_bytes(m)


def test_find_uploads_same_bytes_and_same_message_id(app_conn, clamd):
    user = f"dup-{uuid.uuid4().hex[:8]}"
    msgid = f"<dup-{uuid.uuid4().hex}@example.test>"
    pdf_mail = _same_message(msgid, F.PDF_A, "review.pdf")
    other = _same_message(msgid, F.PDF_B, "review.pdf")             # same message, another attachment
    sha = hashlib.sha256(pdf_mail).hexdigest()
    assert store.find_uploads(app_conn, user, sha, msgid) == {"same_bytes": [], "same_message_id": []}

    first = _ingest(app_conn, pdf_mail, clamd, user=user, run_record={"test": True})
    found = store.find_uploads(app_conn, user, sha, msgid)
    assert [e["ticket_id"] for e in found["same_bytes"]] == [first.ticket_id] and found["same_message_id"] == []
    e = found["same_bytes"][0]
    assert e["lane"] == "GREEN" and e["gate_rules"] == L.GATE_RULES and e["gate_rules_current"] is True
    assert e["signature_db_version"] is not None

    # the other variant: same Message-ID, different bytes -> not a duplicate, reported separately
    other_sha = hashlib.sha256(other).hexdigest()
    found = store.find_uploads(app_conn, user, other_sha, msgid)
    assert found["same_bytes"] == [] and [x["ticket_id"] for x in found["same_message_id"]] == [first.ticket_id]
    # without a Message-ID only the bytes count
    assert store.find_uploads(app_conn, user, other_sha, None) == {"same_bytes": [], "same_message_id": []}
    # another user never sees this user's tickets
    assert store.find_uploads(app_conn, "someone-else", sha, msgid) == {"same_bytes": [], "same_message_id": []}


def test_ticket_stored_without_rules_version_counts_as_older_rules(app_conn, clamd):
    user = f"dup-{uuid.uuid4().hex[:8]}"
    mail = _same_message(f"<old-{uuid.uuid4().hex}@example.test>", F.PDF_A, "old.pdf")
    _ingest(app_conn, mail, clamd, user=user)                        # no run record: as before rule versions
    (e,) = store.find_uploads(app_conn, user, hashlib.sha256(mail).hexdigest(), None)["same_bytes"]
    assert e["gate_rules"] is None and e["gate_rules_current"] is False


def test_run_record_carries_the_rules_version(app_conn, clamd):
    res = _ingest(app_conn, _same_message(f"<rr-{uuid.uuid4().hex}@example.test>", F.PDF_A, "r.pdf"), clamd,
                  user=f"dup-{uuid.uuid4().hex[:8]}", run_record={"x": 1})
    rec = app_conn.execute("SELECT record FROM tg.run_records WHERE ticket_id = %s",
                           (uuid.UUID(res.ticket_id),)).fetchone()[0]
    assert rec == {"x": 1, "gate_rules": L.GATE_RULES}
