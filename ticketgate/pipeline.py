"""Intake -> scan -> screen -> lanes, for one raw email.

Order, and what may read what:
  1. Door scan of the whole email bytes.
       failure that may be temporary -> retried (RetryPolicy); still failing
                                        -> ticket NEEDS_ATTENTION, nothing split
       NOT_ADMITTED otherwise        -> ticket RED; nothing split
       CLEAN or INFECTED             -> continue
  2. Split the MIME container (ticketgate.intake). This is the one read of
     an INFECTED email: structure and transfer decoding only, so the
     infected part can be isolated and the others can still go through.
  3. Scan every leaf part, with the same retries. A duplicate reuses the
     verdict of its first copy only within the same scanner session and
     signature database version; otherwise it is scanned again. A part that
     is not CLEAN has its bytes dropped (PartVault).
  4. Only CLEAN parts are read, and only by screening stages: the PDF screen
     and the quoted-message finder. Only if the ticket is GREEN.
  5. Lanes: per part and for the ticket (ticketgate.lanes).
Every scan attempt keeps its receipt (scan_history), and every scanner
session used is kept (sessions). Later stages never read from here: they go
through the database gate (ticketgate.store.fetch_released_part).
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from ticketgate import intake as I
from ticketgate import lanes as L
from ticketgate import magic
from ticketgate import quoted as Q
from ticketgate.clamd import VERDICT_CLEAN, VERDICT_INFECTED
from ticketgate.pdf_screen import screen_pdf
from ticketgate.scan import (R_SESSION, R_VERSION_CHANGED, ScannerSession, duplicate_receipt,
                             may_inherit)
from ticketgate.vault import PartVault

STATUS_DECIDED = "decided"
STATUS_NEEDS_ATTENTION = "needs_attention"
STATUS_TICKET_RED = "ticket_red"

# A failure with one of these codes is retried in a NEW scanner session.
_RENEW_SESSION_ON = frozenset({R_VERSION_CHANGED, R_SESSION})


@dataclass(frozen=True)
class RetryPolicy:
    """How long an item may stay PENDING (transient scan failures) before it
    becomes NEEDS_ATTENTION. Both limits apply per item; whichever comes first."""
    max_attempts: int = 3        # PENDING_MAX_ATTEMPTS: scans per item, first one included
    deadline_s: float = 1800.0   # PENDING_DEADLINE_SECONDS: from the item's first attempt
    delay_s: float = 5.0         # PENDING_RETRY_DELAY_SECONDS: pause between attempts

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if not (self.deadline_s > 0) or not (self.delay_s >= 0):
            raise ValueError("deadline_s must be > 0 and delay_s >= 0")


@dataclass
class Mention:
    mention_id: str
    message_ref: str                 # the quoted message that lists the name
    mentioned_name: str
    status: str                      # "not_present"
    same_name_part_ids: list[str]    # candidates only, never linked


@dataclass
class TicketResult:
    ticket_id: str
    submitted_by: str
    email_sha256: str
    email_size: int
    status: str
    door_receipt: dict
    ticket_lane: str
    ticket_codes: list[str]
    sessions: list[ScannerSession] = field(default_factory=list)
    scan_history: list[dict] = field(default_factory=list)          # every attempt, in order
    intake: I.Intake | None = None
    receipts: dict[str, dict] = field(default_factory=dict)        # part_id -> final receipt
    screens: dict[str, dict] = field(default_factory=dict)         # part_id -> pdf screen
    part_lanes: dict[str, tuple[str, list[str]]] = field(default_factory=dict)
    mentions: list[Mention] = field(default_factory=list)
    recovery: list[dict] = field(default_factory=list)
    access_log: list[dict] = field(default_factory=list)


def _top_message_ref(email_sha: str) -> str:
    return I._id(email_sha, "message", "mime:0")


class _Scanner:
    """Scans with retries; records every attempt and every session used."""

    def __init__(self, session: ScannerSession, retry: RetryPolicy,
                 sleep: Callable[[float], None]) -> None:
        self.sessions = [session]
        self.history: list[dict] = []
        self.retry = retry
        self.sleep = sleep

    @property
    def session(self) -> ScannerSession:
        return self.sessions[-1]

    def scan(self, read: Callable[[], bytes], **kw) -> dict:
        first = time.monotonic()
        attempt = 0
        while True:
            attempt += 1
            data = read()
            rc = self.session.scan(data, **kw)
            del data
            rc["attempt"] = attempt
            self.history.append(rc)
            if not rc["transient"]:
                return rc
            elapsed = time.monotonic() - first
            if attempt >= self.retry.max_attempts or elapsed + self.retry.delay_s >= self.retry.deadline_s:
                return rc                      # PENDING ran out -> NEEDS_ATTENTION
            self.sleep(self.retry.delay_s)
            if any(c in _RENEW_SESSION_ON for c in rc["reason_codes"]):
                self.sessions.append(self.session.renew())


def process_email(raw: bytes, *, session: ScannerSession, submitted_by: str,
                  ticket_id: str | None = None,
                  pdf_screen: Callable[..., dict] = screen_pdf,
                  pdfid_deadline_s: float = 300.0,
                  parse_deadline_s: float = 120.0,
                  retry: RetryPolicy = RetryPolicy(),
                  sleep: Callable[[float], None] = time.sleep) -> TicketResult:
    raw = bytes(raw)  # private immutable copy
    ticket_id = ticket_id or str(uuid.uuid4())
    email_sha = hashlib.sha256(raw).hexdigest()
    sc = _Scanner(session, retry, sleep)

    # 1. door scan --------------------------------------------------------
    door = sc.scan(lambda: raw, ticket_id=ticket_id, message_ref=_top_message_ref(email_sha),
                   part_id=None, target_kind="email")
    res = TicketResult(ticket_id=ticket_id, submitted_by=submitted_by, email_sha256=email_sha,
                       email_size=len(raw), status=STATUS_DECIDED, door_receipt=door,
                       ticket_lane=L.RED, ticket_codes=[], sessions=sc.sessions,
                       scan_history=sc.history)
    if door["verdict"] not in (VERDICT_CLEAN, VERDICT_INFECTED):
        res.ticket_lane, res.ticket_codes = L.decide_ticket(door, [])
        res.status = STATUS_NEEDS_ATTENTION if res.ticket_lane == L.NEEDS_ATTENTION \
            else STATUS_TICKET_RED
        return res

    # 2. split ------------------------------------------------------------
    intake, blobs = I.split(raw)
    res.intake = intake
    res.recovery = I.verify_recovery(raw, intake)
    recovered = {r["part_id"]: r["identical"] for r in res.recovery}
    vault = PartVault(blobs)
    del blobs

    def scan_part(p: I.PartRecord) -> dict:
        rc = sc.scan(lambda: vault.take_for_scan(p.part_id), ticket_id=ticket_id,
                     message_ref=p.message_ref, part_id=p.part_id, target_kind="part")
        vault.record_verdict(p.part_id, rc["verdict"])
        return rc

    # 3. scan every leaf ----------------------------------------------------
    leaves = intake.leaves()
    for p in leaves:
        if p.duplicate_of is None:
            res.receipts[p.part_id] = scan_part(p)
    for p in leaves:
        if p.duplicate_of is None:
            continue
        orig = res.receipts[p.duplicate_of]
        ok, _why = may_inherit(orig, sc.session)
        if ok:
            rc = duplicate_receipt(orig, part_id=p.part_id, message_ref=p.message_ref)
            sc.history.append(rc)
            vault.record_verdict(p.part_id, orig["verdict"])   # same bytes, same verdict
            res.receipts[p.part_id] = rc
        else:
            res.receipts[p.part_id] = scan_part(p)              # stale: scan again

    res.ticket_lane, res.ticket_codes = L.decide_ticket(door, list(res.receipts.values()))
    if res.ticket_lane != L.GREEN:
        # Container not admitted: decide nothing that needs reading content.
        res.status = STATUS_TICKET_RED if res.ticket_lane == L.RED else STATUS_NEEDS_ATTENTION
        for p in leaves:
            rc = res.receipts[p.part_id]
            if rc["verdict"] != VERDICT_CLEAN:
                res.part_lanes[p.part_id] = L.decide_part(p, rc, None, recovered[p.part_id])
        res.access_log = vault.access_log
        return res

    # 4. screening stages: CLEAN parts only ---------------------------------
    screened_by_sha: dict[str, dict] = {}
    for p in leaves:
        if vault.verdict(p.part_id) != VERDICT_CLEAN:
            continue
        if p.detected_family == magic.FAMILY_PDF:
            if p.sha256 in screened_by_sha:              # same bytes: same screen result
                res.screens[p.part_id] = screened_by_sha[p.sha256]
                continue
            data = vault.read_clean(p.part_id, "pdf_screen")
            res.screens[p.part_id] = pdf_screen(data, p.filename or "attachment.pdf",
                                                pdfid_deadline_s=pdfid_deadline_s,
                                                parse_deadline_s=parse_deadline_s)
            screened_by_sha[p.sha256] = res.screens[p.part_id]
    _find_quoted_messages(res, intake, vault)

    # 5. lanes -------------------------------------------------------------
    for p in leaves:
        screen = res.screens[p.part_id] if p.part_id in res.screens else None
        res.part_lanes[p.part_id] = L.decide_part(p, res.receipts[p.part_id], screen,
                                                  recovered[p.part_id])
    res.access_log = vault.access_log
    return res


def _text_parts_to_read(intake: I.Intake) -> list[I.PartRecord]:
    """Body text parts; in multipart/alternative prefer text/plain over text/html."""
    out = []
    for p in intake.leaves():
        if p.role != I.ROLE_BODY or p.duplicate_of is not None:
            continue
        if p.detected_family not in (magic.FAMILY_TEXT, magic.FAMILY_HTML):
            continue
        parent = intake.part(p.parent_part_id) if p.parent_part_id else None
        if p.declared_type == "text/html" and parent is not None \
                and parent.declared_type == "multipart/alternative":
            siblings = [q for q in intake.parts if q.parent_part_id == parent.part_id]
            if any(q.declared_type == "text/plain" for q in siblings):
                continue
        out.append(p)
    return out


def _find_quoted_messages(res: TicketResult, intake: I.Intake, vault: PartVault) -> None:
    by_name: dict[str, list[str]] = {}
    for q in intake.leaves():
        if q.filename:
            key = q.filename.strip().lower()
            if key not in by_name:
                by_name[key] = []
            by_name[key].append(q.part_id)
    for p in _text_parts_to_read(intake):
        if vault.verdict(p.part_id) != VERDICT_CLEAN:
            continue
        text = Q.decode_text(vault.read_clean(p.part_id, "quoted_text"), p.charset)
        if p.declared_type == "text/html" or p.detected_family == magic.FAMILY_HTML:
            text = Q.html_to_text(text)
        for n, qm in enumerate(Q.find_quoted(text)):
            parent_msg = intake.message(p.message_ref)
            ref = I._id(intake.email_sha256, "message", f"quoted:{p.part_path}:{n}")
            intake.messages.append(I.MessageRecord(
                message_ref=ref, parent_message_ref=parent_msg.message_ref, via_part_id=None,
                quoted_in_part_id=p.part_id, source="quoted_text",
                thread_position=len(intake.messages), depth=parent_msg.depth + 1,
                header_message_id=None, header_from=qm.from_raw, header_date=qm.date_raw,
                header_subject=qm.subject_raw, header_to=qm.to_raw,
                from_decoded=qm.from_raw, subject_decoded=qm.subject_raw))
            for k, name in enumerate(qm.attachment_names):
                key = name.strip().lower()
                res.mentions.append(Mention(
                    mention_id=I._id(intake.email_sha256, "mention", f"{ref}:{k}"),
                    message_ref=ref, mentioned_name=name, status="not_present",
                    same_name_part_ids=list(by_name[key]) if key in by_name else []))
