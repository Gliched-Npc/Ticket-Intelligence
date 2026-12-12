"""Persistence and the release gate.

Every query that returns ticket data takes a user id and checks
tg.ticket_access for that user and ticket. Later stages read part bytes
only through fetch_released_part(), which goes through the database
function tg.fetch_released_source() (lane and access checked there) and
then verifies the recovered bytes against the stored hash.

Lanes are decided by the system only (migration 011 refuses every human
lane decision). There is no function here, and no database path, that
changes a RED lane. A part is released when it is GREEN, or AMBER with
"not sure" codes only (read with flags); see ticketgate.lanes.
"""

from __future__ import annotations

import hashlib
import uuid

import psycopg
from psycopg.types.json import Jsonb

from ticketgate import intake as I
from ticketgate import lanes as L
from ticketgate.pipeline import TicketResult

SYSTEM_ACTOR = "system:ticketgate"


class NotReleased(Exception):
    """The gate refused to release a part."""


def _require_own_transaction(conn: psycopg.Connection) -> None:
    """Refuse to run inside a caller's open transaction (it would become a savepoint)."""
    if not conn.autocommit or conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise RuntimeError("store functions need an autocommit connection with no open transaction")


def _u(value: str | None) -> uuid.UUID | None:
    return None if value is None else uuid.UUID(str(value))


def persist(conn: psycopg.Connection, raw: bytes, result: TicketResult,
            run_record: dict | None = None) -> None:
    """Store one processed email in a single transaction: every scanner
    session used, every scan attempt, screens, lanes and the run record."""
    _require_own_transaction(conn)
    t = _u(result.ticket_id)
    with conn.transaction():
        conn.execute("INSERT INTO tg.tickets (ticket_id, submitted_by, email_sha256, email_size) "
                     "VALUES (%s, %s, %s, %s)",
                     (t, result.submitted_by, result.email_sha256, result.email_size))
        conn.execute("INSERT INTO tg.raw_emails (ticket_id, sha256, bytes) VALUES (%s, %s, %s)",
                     (t, result.email_sha256, raw))
        conn.execute("INSERT INTO tg.ticket_access (ticket_id, user_id, can_review, granted_by) "
                     "VALUES (%s, %s, false, %s)", (t, result.submitted_by, SYSTEM_ACTOR))

        if result.intake is not None:
            _insert_messages_and_parts(conn, t, result)

        for session in result.sessions:
            d = session.describe()
            conn.execute(
                "INSERT INTO tg.scan_sessions (ticket_id, session_id, started_at, trusted, problems, "
                "clamd_host, clamd_port, deadline_seconds, scanner, loaded_settings, "
                "loaded_settings_sha256, clamd_image, canary, git_commit) "
                "VALUES (%s,%s,%s,%s,%s::text[],%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (t, _u(d["session_id"]), d["started_at"], d["trusted"], d["problems"],
                 d["clamd_host"], d["clamd_port"], d["deadline_seconds"], _j(d["scanner"]),
                 _j(d["loaded_settings"]), d["loaded_settings_sha256"], _j(d["clamd_image"]),
                 _j(d["canary"]), d["git_commit"]))

        for rc in result.scan_history:          # in scan order: originals before duplicates
            _insert_receipt(conn, t, rc)

        screen_ids: dict[str, uuid.UUID] = {}
        for part_id, screen in result.screens.items():
            screen_ids[part_id] = _insert_screen(conn, t, part_id, result.receipts[part_id], screen)

        conn.execute(
            "INSERT INTO tg.lane_decisions (ticket_id, target_kind, decision, actor_kind, "
            "decided_by, reason_codes, basis_receipt_id) "
            "VALUES (%s, 'ticket', %s, 'system', %s, %s::text[], %s)",
            (t, result.ticket_lane, SYSTEM_ACTOR, result.ticket_codes,
             _u(result.door_receipt["receipt_id"])))
        for part_id, (lane, codes) in result.part_lanes.items():
            conn.execute(
                "INSERT INTO tg.lane_decisions (ticket_id, target_kind, part_id, decision, "
                "actor_kind, decided_by, reason_codes, basis_receipt_id, basis_screen_id) "
                "VALUES (%s, 'part', %s, %s, 'system', %s, %s::text[], %s, %s)",
                (t, _u(part_id), lane, SYSTEM_ACTOR, codes,
                 _u(result.receipts[part_id]["receipt_id"]),
                 screen_ids[part_id] if part_id in screen_ids else None))

        if run_record is not None:
            conn.execute("INSERT INTO tg.run_records (run_id, ticket_id, record) VALUES (%s, %s, %s)",
                         (uuid.uuid4(), t, Jsonb(dict(run_record, gate_rules=L.GATE_RULES))))


def _j(value):
    return None if value is None else Jsonb(value)


def _insert_messages_and_parts(conn, t, result: TicketResult) -> None:
    intake = result.intake
    for m in intake.messages:
        conn.execute(
            "INSERT INTO tg.messages (ticket_id, message_ref, parent_message_ref, via_part_id, "
            "quoted_in_part_id, source, thread_position, depth, header_message_id, header_from, "
            "header_date, header_subject, header_to, from_decoded, subject_decoded) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (t, _u(m.message_ref), _u(m.parent_message_ref), _u(m.via_part_id),
             _u(m.quoted_in_part_id), m.source, m.thread_position, m.depth,
             m.header_message_id, m.header_from, m.header_date, m.header_subject, m.header_to,
             m.from_decoded, m.subject_decoded))
    for p in intake.parts:
        conn.execute(
            "INSERT INTO tg.attachments (ticket_id, part_id, parent_part_id, message_ref, position, "
            "part_path, kind, role, declared_type, disposition, filename, charset, "
            "transfer_encoding, size, sha256, detected_type, detected_family, supported, flags, "
            "duplicate_of, defects) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::text[],%s,%s::text[])",
            (t, _u(p.part_id), _u(p.parent_part_id), _u(p.message_ref), p.position, p.part_path,
             p.kind, p.role, p.declared_type, p.disposition, p.filename, p.charset,
             p.transfer_encoding, p.size, p.sha256, p.detected_type, p.detected_family,
             p.supported, p.flags, _u(p.duplicate_of), p.defects))
    for mn in result.mentions:
        conn.execute(
            "INSERT INTO tg.attachment_mentions (ticket_id, mention_id, message_ref, mentioned_name, "
            "status, same_name_part_ids) VALUES (%s,%s,%s,%s,%s,%s::uuid[])",
            (t, _u(mn.mention_id), _u(mn.message_ref), mn.mentioned_name, mn.status,
             [_u(x) for x in mn.same_name_part_ids]))


def _insert_receipt(conn, t, rc: dict) -> None:
    conn.execute(
        "INSERT INTO tg.scan_receipts (receipt_id, ticket_id, session_id, target_kind, message_ref, "
        "part_id, sha256, size, git_commit, clamd_image, loaded_settings, loaded_settings_sha256, "
        "scanner_version, signature_db_version, signature_date, started_at, finished_at, "
        "duration_ms, bytes_sent, clamd_reply, signature, verdict, transient, reason_codes, "
        "reason_count, reason_detail, reason_detail_truncated, duplicate_of_receipt_id, attempt) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
        "%s::text[],%s,%s,%s,%s,%s)",
        (_u(rc["receipt_id"]), t, _u(rc["session_id"]), rc["target_kind"], _u(rc["message_ref"]),
         _u(rc["part_id"]), rc["sha256"], rc["size"], rc["git_commit"], _j(rc["clamd_image"]),
         _j(rc["loaded_settings"]), rc["loaded_settings_sha256"], rc["scanner_version"],
         rc["signature_db_version"], rc["signature_date"], rc["started_at"], rc["finished_at"],
         rc["duration_ms"], rc["bytes_sent"], rc["clamd_reply"], rc["signature"], rc["verdict"],
         rc["transient"], rc["reason_codes"], rc["reason_count"], Jsonb(rc["reason_detail"]),
         rc["reason_detail_truncated"], _u(rc["duplicate_of_receipt_id"]),
         rc["attempt"] if "attempt" in rc else None))


def _insert_screen(conn, t, part_id: str, receipt: dict, screen: dict) -> uuid.UUID:
    sid = uuid.uuid4()
    p, s = screen["pdfid"], screen["structure"]
    msgs_total = s["parser_message_count"]
    msgs_stored = len(s["parser_messages"])
    tok_total = s["token_count_total"] if "token_count_total" in s else len(s["tokens"])
    conn.execute(
        "INSERT INTO tg.pdf_screens (screen_id, ticket_id, part_id, receipt_id, lane, reason_codes, "
        "reasons, pdfid_version, pypdf_version, hit_count, token_count_total, tokens_stored, "
        "tokens_truncated, parser_message_count, parser_messages_stored, "
        "parser_messages_truncated, result) "
        "VALUES (%s,%s,%s,%s,%s,%s::text[],%s::text[],%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (sid, t, _u(part_id), _u(receipt["receipt_id"]), screen["lane"], screen["reason_codes"],
         screen["reasons"],
         p["tool_version"] if "tool_version" in p else None,
         s["tool_version"] if "tool_version" in s else None,
         len(s["hits"]), tok_total, len(s["tokens"]), len(s["tokens"]) < tok_total,
         msgs_total, msgs_stored, msgs_stored < msgs_total, Jsonb(screen)))
    return sid


# ---------------------------------------------------------------------------
# Per-user queries
# ---------------------------------------------------------------------------

def find_uploads(conn: psycopg.Connection, user_id: str, email_sha256: str,
                 message_id: str | None) -> dict:
    """Earlier tickets this user can open that hold the same email.

    same_bytes: the exact same file (same sha256 of the raw bytes). This is
    a re-upload.
    same_message_id: a different file whose top message has the same
    Message-ID header. This is not a duplicate, because the content differs
    (for example the same message with another attachment). It is reported
    so the user knows.

    Each entry: ticket_id, created_at (ISO), lane, gate_rules (None if the
    ticket was stored before rule versions were recorded),
    gate_rules_current, signature_db_version of its door scan.
    """
    rows = conn.execute(
        "SELECT t.ticket_id::text, t.created_at, tg.ticket_lane(t.ticket_id), t.email_sha256, "
        "  (SELECT r.record->>'gate_rules' FROM tg.run_records r WHERE r.ticket_id = t.ticket_id "
        "   ORDER BY r.created_at DESC LIMIT 1), "
        "  (SELECT s.signature_db_version FROM tg.scan_receipts s WHERE s.ticket_id = t.ticket_id "
        "   AND s.target_kind = 'email' ORDER BY s.finished_at DESC LIMIT 1), "
        "  (SELECT m.header_message_id FROM tg.messages m WHERE m.ticket_id = t.ticket_id "
        "   AND m.thread_position = 0 LIMIT 1) "
        "FROM tg.tickets t JOIN tg.ticket_access x ON x.ticket_id = t.ticket_id AND x.user_id = %s "
        "WHERE t.email_sha256 = %s OR (%s::text IS NOT NULL AND EXISTS ("
        "  SELECT 1 FROM tg.messages m WHERE m.ticket_id = t.ticket_id AND m.thread_position = 0 "
        "  AND m.header_message_id = %s)) "
        "ORDER BY t.created_at DESC",
        (user_id, email_sha256, message_id, message_id)).fetchall()
    out = {"same_bytes": [], "same_message_id": []}
    for tid, created, lane, sha, rules, sigver, mid in rows:
        e = {"ticket_id": tid, "created_at": created.isoformat(timespec="seconds"), "lane": lane,
             "gate_rules": rules, "gate_rules_current": rules == L.GATE_RULES,
             "signature_db_version": sigver}
        if sha == email_sha256:
            out["same_bytes"].append(e)
        elif message_id is not None and mid == message_id:
            out["same_message_id"].append(e)
    return out


def grant_access(conn: psycopg.Connection, ticket_id: str, user_id: str, *,
                 can_review: bool, granted_by: str) -> None:
    _require_own_transaction(conn)
    with conn.transaction():
        conn.execute("INSERT INTO tg.ticket_access (ticket_id, user_id, can_review, granted_by) "
                     "VALUES (%s, %s, %s, %s)", (_u(ticket_id), user_id, can_review, granted_by))


def list_parts(conn: psycopg.Connection, user_id: str, ticket_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT a.part_id, a.part_path, a.kind, a.role, a.declared_type, a.detected_type, "
        "a.detected_family, a.filename, a.size, a.sha256, a.flags, a.duplicate_of, a.message_ref, "
        "m.header_message_id, m.header_from, m.header_date, m.thread_position, "
        "tg.part_lane(a.ticket_id, a.part_id) AS lane "
        "FROM tg.attachments a "
        "JOIN tg.ticket_access x ON x.ticket_id = a.ticket_id AND x.user_id = %s "
        "JOIN tg.messages m ON m.ticket_id = a.ticket_id AND m.message_ref = a.message_ref "
        "WHERE a.ticket_id = %s ORDER BY a.part_path",
        (user_id, _u(ticket_id))).fetchall()
    cols = ["part_id", "part_path", "kind", "role", "declared_type", "detected_type",
            "detected_family", "filename", "size", "sha256", "flags", "duplicate_of",
            "message_ref", "header_message_id", "header_from", "header_date",
            "thread_position", "lane"]
    return [dict(zip(cols, r)) for r in rows]


def fetch_released_part(conn: psycopg.Connection, user_id: str, ticket_id: str,
                        part_id: str) -> bytes:
    """THE gate for later stages: bytes of a GREEN or APPROVED part, hash-checked."""
    try:
        row = conn.execute("SELECT email_bytes, part_path, sha256 FROM "
                           "tg.fetch_released_source(%s, %s, %s)",
                           (user_id, _u(ticket_id), _u(part_id))).fetchone()
    except psycopg.Error as exc:
        if not conn.autocommit:
            conn.rollback()
        raise NotReleased(str(exc).splitlines()[0].strip()) from None
    if row is None:
        raise NotReleased("no source returned")
    email_bytes, part_path, sha = row
    data = I.recover_leaf(bytes(email_bytes), part_path)
    if hashlib.sha256(data).hexdigest() != sha:
        raise NotReleased("recovered bytes do not match the stored hash")
    return data
