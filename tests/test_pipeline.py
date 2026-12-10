"""Scan and gate: per-part scans, lanes, quarantine, quoted messages."""

from __future__ import annotations

import hashlib

import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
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


def _run(raw: bytes, srv, spy=None) -> P.TicketResult:
    return P.process_email(raw, session=_session(srv), submitted_by="alice",
                           pdf_screen=spy or Spy(), pdfid_deadline_s=60, parse_deadline_s=60)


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


def test_transient_door_failure_stops_before_split(clamd):
    sess = _session(clamd)
    clamd.behaviour = "never_reply"
    sess.deadline_s = 1.0
    res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice")
    assert res.status == P.STATUS_PENDING_DOOR and res.ticket_lane is None
    assert res.intake is None and res.receipts == {}
    assert res.door_receipt["transient"] is True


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
        res = P.process_email(F.three_messages_eml(), session=sess, submitted_by="alice")
        assert res.ticket_lane is None and res.intake is None
        assert res.door_receipt["reason_codes"] == [S.R_SESSION]
        assert srv.scanned == [build_eicar()]              # only the canary was sent
    finally:
        srv.close()


# --- 21 / duplicates in the pipeline -----------------------------------------

def test_archives_and_unsupported_are_amber(clamd):
    res = _run(F.unsupported_and_archive_eml(), clamd)
    files = _files(res)
    assert res.part_lanes[files["bundle.zip"].part_id] == (L.AMBER, [L.C_ARCHIVE])
    assert res.part_lanes[files["log.gz"].part_id] == (L.AMBER, [L.C_ARCHIVE])
    assert res.part_lanes[files["data.bin"].part_id] == (L.AMBER, [L.C_UNSUPPORTED])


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
