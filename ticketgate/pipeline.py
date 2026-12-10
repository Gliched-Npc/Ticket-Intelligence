"""Intake -> scan -> screen -> lanes, for one raw email.

Order, and what may read what:
  1. Door scan of the whole email bytes.
       transient failure      -> stop; nothing split, nothing decided (retry later)
       NOT_ADMITTED otherwise -> ticket RED; nothing split
       CLEAN or INFECTED      -> continue
  2. Split the MIME container (ticketgate.intake). This is the one read of
     an INFECTED email: structure and transfer decoding only, so the
     infected part can be isolated and the others can still go through.
  3. Scan every leaf part (duplicates link to the scan of their first copy).
     A part that is not CLEAN has its bytes dropped (PartVault).
  4. Only CLEAN parts are read, and only by screening stages: the PDF screen
     and the quoted-message finder.
  5. Lanes: per part and for the ticket (ticketgate.lanes).
Later stages never read from here: they go through the database gate
(ticketgate.store.fetch_released_part).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Callable

from ticketgate import intake as I
from ticketgate import lanes as L
from ticketgate import magic
from ticketgate import quoted as Q
from ticketgate.clamd import VERDICT_CLEAN, VERDICT_INFECTED
from ticketgate.pdf_screen import screen_pdf
from ticketgate.scan import ScannerSession, duplicate_receipt
from ticketgate.vault import PartVault

STATUS_DECIDED = "decided"
STATUS_PENDING_DOOR = "pending_door_scan"
STATUS_TICKET_RED = "ticket_red"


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
    ticket_lane: str | None
    ticket_codes: list[str]
    intake: I.Intake | None = None
    receipts: dict[str, dict] = field(default_factory=dict)        # part_id -> receipt
    screens: dict[str, dict] = field(default_factory=dict)         # part_id -> pdf screen
    part_lanes: dict[str, tuple[str | None, list[str]]] = field(default_factory=dict)
    mentions: list[Mention] = field(default_factory=list)
    recovery: list[dict] = field(default_factory=list)
    access_log: list[dict] = field(default_factory=list)


def _top_message_ref(email_sha: str) -> str:
    return I._id(email_sha, "message", "mime:0")


def process_email(raw: bytes, *, session: ScannerSession, submitted_by: str,
                  ticket_id: str | None = None,
                  pdf_screen: Callable[..., dict] = screen_pdf,
                  pdfid_deadline_s: float = 300.0,
                  parse_deadline_s: float = 120.0) -> TicketResult:
    raw = bytes(raw)  # private immutable copy
    ticket_id = ticket_id or str(uuid.uuid4())
    email_sha = hashlib.sha256(raw).hexdigest()

    # 1. door scan --------------------------------------------------------
    door = session.scan(raw, ticket_id=ticket_id, message_ref=_top_message_ref(email_sha),
                        part_id=None, target_kind="email")
    res = TicketResult(ticket_id=ticket_id, submitted_by=submitted_by, email_sha256=email_sha,
                       email_size=len(raw), status=STATUS_DECIDED, door_receipt=door,
                       ticket_lane=None, ticket_codes=[])
    if door["verdict"] not in (VERDICT_CLEAN, VERDICT_INFECTED):
        lane, codes = L.decide_ticket(door, [])
        res.ticket_lane, res.ticket_codes = lane, codes
        res.status = STATUS_PENDING_DOOR if lane is None else STATUS_TICKET_RED
        return res

    # 2. split ------------------------------------------------------------
    intake, blobs = I.split(raw)
    res.intake = intake
    res.recovery = I.verify_recovery(raw, intake)
    recovered = {r["part_id"]: r["identical"] for r in res.recovery}
    vault = PartVault(blobs)
    del blobs

    # 3. scan every leaf ----------------------------------------------------
    leaves = intake.leaves()
    for p in leaves:
        if p.duplicate_of is not None:
            continue
        data = vault.take_for_scan(p.part_id)
        rc = session.scan(data, ticket_id=ticket_id, message_ref=p.message_ref,
                          part_id=p.part_id, target_kind="part")
        del data
        vault.record_verdict(p.part_id, rc["verdict"])
        res.receipts[p.part_id] = rc
    for p in leaves:
        if p.duplicate_of is None:
            continue
        orig = res.receipts[p.duplicate_of]
        res.receipts[p.part_id] = duplicate_receipt(orig, part_id=p.part_id,
                                                    message_ref=p.message_ref)
        vault.record_verdict(p.part_id, orig["verdict"])  # same bytes, same verdict

    res.ticket_lane, res.ticket_codes = L.decide_ticket(door, list(res.receipts.values()))
    if res.ticket_lane != L.GREEN:
        # Container not admitted: decide nothing that needs reading content.
        res.status = STATUS_TICKET_RED if res.ticket_lane == L.RED else STATUS_PENDING_DOOR
        for p in leaves:
            rc = res.receipts[p.part_id]
            if rc["verdict"] != VERDICT_CLEAN:
                res.part_lanes[p.part_id] = L.decide_part(p, rc, None, recovered[p.part_id])
        res.access_log = vault.access_log
        return res

    # 4. screening stages: CLEAN parts only ---------------------------------
    for p in leaves:
        if p.duplicate_of is not None or vault.verdict(p.part_id) != VERDICT_CLEAN:
            continue
        if p.detected_family == magic.FAMILY_PDF:
            data = vault.read_clean(p.part_id, "pdf_screen")
            res.screens[p.part_id] = pdf_screen(data, p.filename or "attachment.pdf",
                                                pdfid_deadline_s=pdfid_deadline_s,
                                                parse_deadline_s=parse_deadline_s)
    for p in leaves:
        if p.duplicate_of is not None and p.duplicate_of in res.screens:
            res.screens[p.part_id] = res.screens[p.duplicate_of]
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
