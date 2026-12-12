"""Scan and gate: per-part scans, lanes, quarantine, quoted messages."""

from __future__ import annotations

import hashlib

import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FAKE_VERSION, FakeClamd
from ticketgate import lanes as L
from ticketgate import pipeline as P
from ticketgate import quoted as Q
from ticketgate import scan as S
from ticketgate.clamd import VERDICT_CLEAN, VERDICT_INFECTED, VERDICT_NOT_ADMITTED, build_eicar
from ticketgate.pdf_screen import screen_pdf


@pytest.fixture
def clamd():
    srv = FakeClamd("detect")
    yield srv
    srv.close()


def _session(srv) -> S.ScannerSession:
    sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=10.0,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE, git_commit="test").start()
    assert sess.trusted, sess.problems
    return sess


class Spy:
    """Wraps the PDF screen and records every byte string it is given."""

    def __init__(self) -> None:
        self.seen: list[bytes] = []

    def __call__(self, data: bytes, name: str, **kw) -> dict:
        self.seen.append(bytes(data))
        return screen_pdf(data, name, **kw)


FAST_RETRY = P.RetryPolicy(max_attempts=3, deadline_s=60.0, delay_s=0.0)
FAKE_VERSION_2 = "ClamAV 0.0.0-fake/2/Fri Jan  2 00:00:00 2026"


def _run(raw: bytes, srv, spy=None) -> P.TicketResult:
    return P.process_email(raw, session=_session(srv), submitted_by="alice",
                           pdf_screen=spy or Spy(), pdfid_deadline_s=60, parse_deadline_s=60,
                           retry=FAST_RETRY)


def _files(res: P.TicketResult) -> dict:
    return {p.filename: p for p in res.intake.leaves() if p.filename}


# --- 19: three messages, three attachments, scanned separately ------------------

def test_three_attachments_scanned_separately_and_released(clamd):
    raw = F.three_messages_eml()
    res = _run(raw, clamd)
    assert res.status == P.STATUS_DECIDED and res.ticket_lane == L.GREEN
    assert res.door_receipt["verdict"] == VERDICT_CLEAN
    assert res.door_receipt["sha256"] == hashlib.sha256(raw).hexdigest()
    files = _files(res)
    assert set(files) == {"brief.docx", "statement_a.pdf", "statement_b.pdf"}
    receipts = {n: res.receipts[p.part_id] for n, p in files.items()}
    assert len({r["receipt_id"] for r in receipts.values()}) == 3
    for name, p in files.items():
        r = receipts[name]
        assert r["verdict"] == VERDICT_CLEAN and r["sha256"] == p.sha256
        assert r["message_ref"] == p.message_ref
        assert res.part_lanes[p.part_id] == (L.GREEN, [])
    # the scanner received exactly each attachment's bytes, separately
    for payload in (F.DOCX, F.PDF_A, F.PDF_B):
        assert payload in clamd.scanned
    assert all(r["identical"] for r in res.recovery)
    msgs = {m.message_ref: m.header_message_id for m in res.intake.messages}
    assert msgs[files["statement_b.pdf"].message_ref] == "<m3@example.test>"


# --- 22: quoted message without attachment bytes ---------------------------------

def test_quoted_message_attachment_not_present(clamd):
    res = _run(F.quoted_no_attachment_eml(), clamd)
    quoted = [m for m in res.intake.messages if m.source == "quoted_text"]
    assert len(quoted) == 1
    q = quoted[0]
    assert q.header_from == "Dave Example <dave@example.test>"
    assert q.header_date == "Monday, 7 December 2026 09:14"      # as written, not parsed
    assert q.parent_message_ref == res.intake.messages[0].message_ref
    assert {(m.mentioned_name, m.status, tuple(m.same_name_part_ids)) for m in res.mentions} == {
        ("invoice_march.pdf", "not_present", ()), ("summary.xlsx", "not_present", ())}
    assert len(res.intake.leaves()) == 1                          # nothing invented


def test_quoted_finder_handles_prefixes_and_html():
    text = ("> -----Original Message-----\n> From: A <a@x.test>\n> Date: 1 Dec 2026\n"
            "> Subject: s\n> Attachment: one.pdf\n")
    got = Q.find_quoted(text)
    assert len(got) == 1 and got[0].attachment_names == ["one.pdf"]
    html = "<p>hi</p><div><b>From:</b> B &lt;b@x.test&gt;<br><b>Sent:</b> 2 Dec 2026<br>" \
           "<b>Attachments:</b> a.pdf; b.docx</div>"
    got = Q.find_quoted(Q.html_to_text(html))
    assert got[0].from_raw == "B <b@x.test>" and got[0].attachment_names == ["a.pdf", "b.docx"]
    assert Q.find_quoted("From: someone but no date line\nhello") == []


# --- 23: an INFECTED part is RED, quarantined, never read; others go through ----

def test_infected_part_red_quarantined_others_released(clamd):
    eicar = build_eicar()
    spy = Spy()
    res = _run(F.eicar_eml(), clamd, spy)
    files = _files(res)
    bad = files["eicar.com"]
    assert res.door_receipt["verdict"] == VERDICT_INFECTED
    assert res.ticket_lane == L.GREEN and L.C_DOOR_EXPLAINED in res.ticket_codes
    assert res.receipts[bad.part_id]["verdict"] == VERDICT_INFECTED
    assert res.part_lanes[bad.part_id][0] == L.RED
    # the others still go through
    assert res.part_lanes[files["clean.pdf"].part_id] == (L.GREEN, [])
    assert res.part_lanes[files["clean.docx"].part_id] == (L.GREEN, [])
    # nothing but the scanner read the infected bytes
    touched = [a for a in res.access_log if a["part_id"] == bad.part_id]
    assert [(a["purpose"], a["allowed"]) for a in touched] == [("scan", True)]
    assert all(eicar not in seen for seen in spy.seen)
    assert spy.seen == [F.PDF_A]


def test_vault_refuses_quarantined_bytes():
    from ticketgate.vault import Blocked, PartVault
    v = PartVault({"bad": b"x", "good": b"y"})
    v.take_for_scan("bad")
    v.take_for_scan("good")
    v.record_verdict("bad", VERDICT_INFECTED)
    v.record_verdict("good", VERDICT_CLEAN)
    assert not v.holds_bytes("bad")
    with pytest.raises(Blocked):
        v.read_clean("bad", "anything")
    with pytest.raises(Blocked):
        v.take_for_scan("bad")
    with pytest.raises(Blocked):
        v.record_verdict("bad", VERDICT_CLEAN)          # a verdict cannot be replaced
    assert v.read_clean("good", "test") == b"y"


def test_lanes_module_has_no_release_for_red():
    # The only lanes a reader may use; RED and REJECTED are not among them.
    assert L.RELEASABLE == {L.GREEN, L.APPROVED}
    names = {n.lower() for n in dir(L)}
    assert not any(w in n for n in names for w in ("release_red", "unquarantine", "override"))


def test_door_infected_but_no_part_explains_it_is_ticket_red(clamd):
    raw = F.three_messages_eml().replace(b"Subject: Fwd: statements",
                                         b"Subject: " + build_eicar(), 1)
    spy = Spy()
    res = _run(raw, clamd, spy)
    assert res.door_receipt["verdict"] == VERDICT_INFECTED
    assert res.ticket_lane == L.RED and L.C_DOOR_UNEXPLAINED in res.ticket_codes
    assert spy.seen == []                                  # no content was read
    assert all(lane is None for lane, _ in res.part_lanes.values()) or not res.part_lanes


def test_transient_door_failure_retried_then_needs_attention_not_split(clamd):
    sess = _session(clamd)
    clamd.behaviour = "never_reply"
    sess.deadline_s = 0.5
    res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice",
                          retry=FAST_RETRY)
    assert res.status == P.STATUS_NEEDS_ATTENTION and res.ticket_lane == L.NEEDS_ATTENTION
    assert res.intake is None and res.receipts == {}
    assert res.door_receipt["transient"] is True
    assert [r["attempt"] for r in res.scan_history] == [1, 2, 3]      # N attempts, all kept
    assert all(r["reason_codes"] == [S.R_DEADLINE] for r in res.scan_history)


def test_final_door_failure_is_ticket_red_and_not_split(clamd):
    sess = _session(clamd)
    clamd.behaviour = "limit_found"
    res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice")
    assert res.status == P.STATUS_TICKET_RED and res.ticket_lane == L.RED
    assert res.intake is None


def test_untrusted_session_scans_nothing():
    srv = FakeClamd("ok")                                  # canary will not be detected
    try:
        sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=10,
                                settings_provider=lambda: FAKE_SETTINGS,
                                image_provider=lambda: FAKE_IMAGE).start()
        res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice",
                              retry=FAST_RETRY)
        assert res.ticket_lane == L.NEEDS_ATTENTION and res.intake is None
        assert res.door_receipt["reason_codes"] == [S.R_SESSION]
        # each retry starts a new session; each new session is checked with the canary only
        assert len(res.sessions) == 3 and not any(s.trusted for s in res.sessions)
        assert srv.scanned == [build_eicar()] * 3
    finally:
        srv.close()


# --- 21 / duplicates in the pipeline -----------------------------------------

def test_archives_and_unsupported_are_red(clamd):
    # Task 7: "don't touch" (never opened, no reader) is RED, not AMBER.
    res = _run(F.unsupported_and_archive_eml(), clamd)
    files = _files(res)
    assert res.part_lanes[files["bundle.zip"].part_id] == (L.RED, [L.C_ARCHIVE])
    assert res.part_lanes[files["log.gz"].part_id] == (L.RED, [L.C_ARCHIVE])
    assert res.part_lanes[files["data.bin"].part_id] == (L.RED, [L.C_UNSUPPORTED])


def test_not_sure_is_amber_and_dont_touch_is_red(clamd):
    res = _run(F.amber_lanes_eml(), clamd)
    files = _files(res)
    assert res.part_lanes[files["risk_note.pdf"].part_id] == (
        L.AMBER, ["PDF_ACTIVE_CONTENT", "PDF_TOKENS_OUTSIDE_STREAMS"])
    assert res.part_lanes[files["statement.png"].part_id] == (L.AMBER, [L.C_TYPE_MISMATCH])
    lane, codes = res.part_lanes[files["tool.exe"].part_id]
    assert lane == L.RED and codes[0] == L.C_EXECUTABLE
    assert res.part_lanes[files["bundle.zip"].part_id] == (L.RED, [L.C_ARCHIVE])


def test_duplicate_linked_not_rescanned(clamd):
    res = _run(F.duplicate_pdf_eml(), clamd)
    files = _files(res)
    orig, dup = res.receipts[files["a.pdf"].part_id], res.receipts[files["a_copy.pdf"].part_id]
    assert dup["duplicate_of_receipt_id"] == orig["receipt_id"]
    assert S.R_DUPLICATE in dup["reason_codes"] and dup["bytes_sent"] == 0
    assert clamd.scanned.count(F.PDF_A) == 1               # scanned once, explicitly linked
    assert res.part_lanes[files["a_copy.pdf"].part_id][0] == L.GREEN


def test_pdf_with_xfa_or_submitform_is_amber(clamd):
    import pdfbuild
    catalog = (b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [] /XFA 6 0 R >> >>")
    action = b"<< /S /SubmitForm /F (https://example.test/submit) >>"
    pdf = pdfbuild.build_pdf({1: catalog, 2: pdfbuild.PAGES, 3: pdfbuild.PAGE,
                              4: pdfbuild.CONTENT, 5: action, 6: pdfbuild.stream_obj(b"<xdp/>")})
    r = screen_pdf(pdf, "form.pdf", pdfid_deadline_s=60, parse_deadline_s=60)
    assert r["lane"] == L.AMBER
    names = {h["name"] for h in r["structure"]["hits"]}
    assert {"/XFA", "/SubmitForm"} <= names
    assert r["pdfid"]["counts"]["/SubmitForm"]["count"] == 1


def test_not_admitted_part_is_red_and_never_read(clamd):
    sess = _session(clamd)
    raw = F.octet_stream_pdf_eml()
    spy = Spy()
    orig_scan = sess.scan

    def scan(data, **kw):
        if kw["target_kind"] == "part" and data == F.PDF_A:
            clamd.behaviour = "limit_found"
            try:
                return orig_scan(data, **kw)
            finally:
                clamd.behaviour = "detect"
        return orig_scan(data, **kw)
    sess.scan = scan
    res = P.process_email(raw, session=sess, submitted_by="alice", pdf_screen=spy)
    p = _files(res)["scan_0001"]
    assert res.receipts[p.part_id]["verdict"] == VERDICT_NOT_ADMITTED
    assert res.part_lanes[p.part_id][0] == L.RED
    assert spy.seen == []


# --- 4: PENDING has a limit -------------------------------------------------------

def test_retry_policy_rejects_nonsense():
    for kw in ({"max_attempts": 0}, {"deadline_s": 0}, {"delay_s": -1}):
        with pytest.raises(ValueError):
            P.RetryPolicy(**kw)


def test_pending_deadline_stops_retries_before_max_attempts(clamd):
    sess = _session(clamd)
    clamd.behaviour = "never_reply"
    sess.deadline_s = 0.5
    slept = []
    res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice",
                          retry=P.RetryPolicy(max_attempts=50, deadline_s=1.2, delay_s=0.1),
                          sleep=slept.append)
    assert res.ticket_lane == L.NEEDS_ATTENTION
    assert 2 <= len(res.scan_history) <= 3                # the deadline, not the 50, stopped it
    assert slept == [0.1] * (len(res.scan_history) - 1)


def _flaky_part_session(srv, payload: bytes, fail_times: int):
    """A session whose scans of `payload` time out the first `fail_times` times."""
    sess = _session(srv)
    sess.deadline_s = 0.5
    orig_scan = sess.scan
    count = {"n": 0}

    def scan(data, **kw):
        if kw["target_kind"] == "part" and data == payload and count["n"] < fail_times:
            count["n"] += 1
            srv.behaviour = "never_reply"
            try:
                return orig_scan(data, **kw)
            finally:
                srv.behaviour = "detect"
        return orig_scan(data, **kw)
    sess.scan = scan
    return sess


def test_part_pending_becomes_needs_attention_never_read_others_go_through(clamd):
    spy = Spy()
    sess = _flaky_part_session(clamd, F.PDF_A, fail_times=99)
    res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice",
                          pdf_screen=spy, retry=FAST_RETRY)
    files = _files(res)
    stuck = files["statement_a.pdf"]
    assert res.ticket_lane == L.GREEN
    assert res.part_lanes[stuck.part_id] == (L.NEEDS_ATTENTION, [S.R_DEADLINE])
    attempts = [r for r in res.scan_history if r["part_id"] == stuck.part_id]
    assert [r["attempt"] for r in attempts] == [1, 2, 3]
    assert F.PDF_A not in spy.seen                        # never read
    reads = [(a["purpose"], a["allowed"]) for a in res.access_log if a["part_id"] == stuck.part_id]
    assert reads == [("scan", True)] * 3
    assert L.NEEDS_ATTENTION not in L.RELEASABLE
    assert res.part_lanes[files["statement_b.pdf"].part_id] == (L.GREEN, [])
    assert res.part_lanes[files["brief.docx"].part_id] == (L.GREEN, [])


def test_part_that_recovers_on_retry_is_decided_normally(clamd):
    sess = _flaky_part_session(clamd, F.PDF_A, fail_times=1)
    res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice",
                          retry=FAST_RETRY)
    pid = _files(res)["statement_a.pdf"].part_id
    assert [r["verdict"] for r in res.scan_history if r["part_id"] == pid] == \
        [VERDICT_NOT_ADMITTED, VERDICT_CLEAN]
    assert res.receipts[pid]["verdict"] == VERDICT_CLEAN and res.receipts[pid]["attempt"] == 2
    assert res.part_lanes[pid] == (L.GREEN, [])


def test_lanes_never_pass_a_transient_failure():
    part = P.I.PartRecord(part_id="p", parent_part_id=None, message_ref="m", position=0,
                          part_path="0", kind="leaf", role="attachment",
                          declared_type="application/pdf", disposition=None, filename="x.pdf",
                          transfer_encoding=None)
    transient = {"verdict": VERDICT_NOT_ADMITTED, "transient": True, "reason_codes": [S.R_DEADLINE]}
    assert L.decide_part(part, transient, None, True)[0] == L.NEEDS_ATTENTION
    assert L.decide_ticket(transient, [])[0] == L.NEEDS_ATTENTION


# --- 5: duplicate verdicts expire ---------------------------------------------------

def test_duplicate_rescanned_when_signature_database_changes(clamd):
    sess = _session(clamd)
    orig_scan = sess.scan

    def scan(data, **kw):
        rc = orig_scan(data, **kw)
        if kw["target_kind"] == "part" and data == F.PDF_A:
            clamd.versions = [FAKE_VERSION_2]              # signatures update after the original
        return rc
    sess.scan = scan
    try:
        res = P.process_email(F.duplicate_pdf_eml(), session=sess, submitted_by="alice",
                              retry=FAST_RETRY)
    finally:
        clamd.versions = [FAKE_VERSION]
    files = _files(res)
    orig, dup = res.receipts[files["a.pdf"].part_id], res.receipts[files["a_copy.pdf"].part_id]
    assert orig["signature_db_version"] == "1" and dup["signature_db_version"] == "2"
    assert dup["duplicate_of_receipt_id"] is None and S.R_DUPLICATE not in dup["reason_codes"]
    assert dup["session_id"] != orig["session_id"] and len(res.sessions) == 2
    assert dup["verdict"] == VERDICT_CLEAN and dup["bytes_sent"] == len(F.PDF_A)
    assert clamd.scanned.count(F.PDF_A) >= 2               # scanned again, not inherited
    assert res.part_lanes[files["a_copy.pdf"].part_id][0] == L.GREEN


def test_may_inherit_only_same_session_and_version(clamd):
    sess = _session(clamd)
    rc = sess.scan(F.PDF_A, ticket_id="t", message_ref=None, part_id="p", target_kind="part")
    assert S.may_inherit(rc, sess) == (True, "")
    other = _session(clamd)
    assert S.may_inherit(rc, other)[0] is False                       # another session
    stale = dict(rc, signature_db_version="0")
    assert S.may_inherit(stale, sess)[0] is False                     # other signature version
    clamd.versions = [FAKE_VERSION_2]
    try:
        assert S.may_inherit(rc, sess)[0] is False                    # clamd moved on
    finally:
        clamd.versions = [FAKE_VERSION]
