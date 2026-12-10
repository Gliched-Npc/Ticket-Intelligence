"""Generic email intake: split raw .eml bytes into message and part records.

Takes raw bytes only. Never changes them. Walks every MIME part to any
depth, including nested message/rfc822. Leaf parts are transfer-decoded
(base64 / quoted-printable) and hashed; their *content* is not interpreted
here (no PDF parsing, no archive opening, no charset decoding). Type is
detected from leading bytes (ticketgate.magic), not from labels.

Part ids are derived from the email hash and the part's path in the MIME
tree, so the same email always gives the same ids, and any part can be
recovered byte-identically from the stored email with recover_leaf().
"""

from __future__ import annotations

import email
import email.header
import email.policy
import hashlib
import uuid
from dataclasses import dataclass, field
from email.message import Message

from ticketgate import magic

# A fixed namespace so ids are reproducible from (email hash, path).
_NS = uuid.UUID("6f1d2a3e-6a3b-4f7e-9a0e-2b8f6b1d7c11")

ROLE_BODY = "body"
ROLE_ATTACHMENT = "attachment"
ROLE_INLINE = "inline"
ROLE_CONTAINER = "container"

FLAG_UNSUPPORTED = "unsupported_type"
FLAG_ARCHIVE = "archive_unsupported"
FLAG_EXECUTABLE = "executable"
FLAG_MISMATCH = "type_mismatch"
FLAG_DUPLICATE = "duplicate"
FLAG_EMPTY = "empty"
FLAG_DECODE_DEFECT = "decode_defect"


@dataclass
class MessageRecord:
    message_ref: str
    parent_message_ref: str | None
    via_part_id: str | None          # message/rfc822 part holding it (MIME)
    quoted_in_part_id: str | None    # text part quoting it (quoted_text)
    source: str                      # "mime" | "quoted_text"
    thread_position: int             # document order, not time
    depth: int
    header_message_id: str | None    # raw header values, exactly as written
    header_from: str | None
    header_date: str | None
    header_subject: str | None
    header_to: str | None
    from_decoded: str | None = None
    subject_decoded: str | None = None


@dataclass
class PartRecord:
    part_id: str
    parent_part_id: str | None
    message_ref: str
    position: int                    # index among siblings
    part_path: str                   # "0", "0.1", "0.1.0", ...
    kind: str                        # "leaf" | "container"
    role: str
    declared_type: str
    disposition: str | None
    filename: str | None             # decoded, as declared (untrusted)
    transfer_encoding: str | None
    charset: str | None = None
    size: int | None = None
    sha256: str | None = None
    detected_type: str | None = None
    detected_family: str | None = None
    supported: bool | None = None
    flags: list[str] = field(default_factory=list)
    duplicate_of: str | None = None
    defects: list[str] = field(default_factory=list)


@dataclass
class Intake:
    email_sha256: str
    email_size: int
    messages: list[MessageRecord]
    parts: list[PartRecord]
    parser_defects: list[str]

    def part(self, part_id: str) -> PartRecord:
        for p in self.parts:
            if p.part_id == part_id:
                return p
        raise KeyError(part_id)

    def leaves(self) -> list[PartRecord]:
        return [p for p in self.parts if p.kind == "leaf"]

    def message(self, message_ref: str) -> MessageRecord:
        for m in self.messages:
            if m.message_ref == message_ref:
                return m
        raise KeyError(message_ref)


def _id(email_sha: str, kind: str, key: str) -> str:
    return str(uuid.uuid5(_NS, f"{email_sha}:{kind}:{key}"))


def _parse(raw: bytes) -> Message:
    # compat32 keeps header values as written (no re-folding, no rewriting).
    return email.message_from_bytes(raw, policy=email.policy.compat32)


def _header_raw(msg: Message, name: str) -> str | None:
    if name not in msg:
        return None
    value = msg[name]
    return str(value)


def _decode_header(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return str(email.header.make_header(email.header.decode_header(value)))
    except Exception:  # undecodable: keep as written
        return value


def _filename(part: Message) -> str | None:
    try:
        name = part.get_filename()
    except Exception:
        return None
    return _decode_header(name) if name else None


def _disposition(part: Message) -> str | None:
    try:
        return part.get_content_disposition()
    except Exception:
        return None


def _children(node: Message) -> list[Message]:
    payload = node.get_payload()
    return payload if isinstance(payload, list) else []


def split(raw: bytes) -> tuple[Intake, dict[str, bytes]]:
    """Return the records and a {part_id: decoded bytes} map for leaf parts.

    The caller must not interpret the bytes before the part's scan is CLEAN;
    pass them to ticketgate.vault.PartVault, which enforces that.
    """
    email_sha = hashlib.sha256(raw).hexdigest()
    root = _parse(raw)
    messages: list[MessageRecord] = []
    parts: list[PartRecord] = []
    blobs: dict[str, bytes] = {}

    def add_message(msg: Message, parent_ref: str | None, via_part: str | None,
                    depth: int) -> str:
        ref = _id(email_sha, "message", f"mime:{len(messages)}")
        frm = _header_raw(msg, "From")
        subj = _header_raw(msg, "Subject")
        messages.append(MessageRecord(
            message_ref=ref, parent_message_ref=parent_ref, via_part_id=via_part,
            quoted_in_part_id=None, source="mime", thread_position=len(messages),
            depth=depth, header_message_id=_header_raw(msg, "Message-ID"),
            header_from=frm, header_date=_header_raw(msg, "Date"),
            header_subject=subj, header_to=_header_raw(msg, "To"),
            from_decoded=_decode_header(frm), subject_decoded=_decode_header(subj)))
        return ref

    def visit(node: Message, path: str, position: int, parent_part: str | None,
              message_ref: str, depth: int) -> None:
        part_id = _id(email_sha, "part", path)
        ctype = node.get_content_type()
        defects = [type(d).__name__ for d in node.defects]
        rec = PartRecord(
            part_id=part_id, parent_part_id=parent_part, message_ref=message_ref,
            position=position, part_path=path, kind="container", role=ROLE_CONTAINER,
            declared_type=ctype, disposition=_disposition(node), filename=_filename(node),
            transfer_encoding=_header_raw(node, "Content-Transfer-Encoding"),
            charset=node.get_content_charset(), defects=defects)
        parts.append(rec)

        if ctype == "message/rfc822" or (node.is_multipart() and ctype.startswith("message/")):
            for i, inner in enumerate(_children(node)):
                inner_ref = add_message(inner, message_ref, part_id, depth + 1)
                visit(inner, f"{path}.{i}", i, part_id, inner_ref, depth + 1)
            return
        if node.is_multipart():
            for i, child in enumerate(_children(node)):
                visit(child, f"{path}.{i}", i, part_id, message_ref, depth)
            return

        # Leaf: transfer-decode only.
        rec.kind = "leaf"
        data = node.get_payload(decode=True)
        if data is None:
            data = b""
        blobs[part_id] = data
        rec.size = len(data)
        rec.sha256 = hashlib.sha256(data).hexdigest()
        det = magic.detect(data)
        rec.detected_type, rec.detected_family, rec.supported = det.mime, det.family, det.supported
        rec.role = _role(rec)
        if det.family == magic.FAMILY_EMPTY:
            rec.flags.append(FLAG_EMPTY)
        if det.is_archive:
            rec.flags.append(FLAG_ARCHIVE)
        if not det.supported:
            rec.flags.append(FLAG_UNSUPPORTED)
        if det.family == magic.FAMILY_EXECUTABLE:
            rec.flags.append(FLAG_EXECUTABLE)
        if magic.is_mismatch(ctype, det):
            rec.flags.append(FLAG_MISMATCH)
        if defects:
            rec.flags.append(FLAG_DECODE_DEFECT)

    top_ref = add_message(root, None, None, 0)
    visit(root, "0", 0, None, top_ref, 0)

    # Duplicates by content hash: link to the first occurrence.
    first: dict[str, str] = {}
    for p in parts:
        if p.kind != "leaf" or not p.size:
            continue
        if p.sha256 in first:
            p.duplicate_of = first[p.sha256]
            p.flags.append(FLAG_DUPLICATE)
        else:
            first[p.sha256] = p.part_id

    intake = Intake(email_sha256=email_sha, email_size=len(raw), messages=messages,
                    parts=parts, parser_defects=[type(d).__name__ for d in root.defects])
    return intake, blobs


def _role(rec: PartRecord) -> str:
    if rec.disposition == "attachment":
        return ROLE_ATTACHMENT
    if rec.declared_type in ("text/plain", "text/html") and not rec.filename:
        return ROLE_BODY
    if rec.disposition == "inline":
        return ROLE_INLINE
    return ROLE_ATTACHMENT


def recover_leaf(raw: bytes, part_path: str) -> bytes:
    """Extract one leaf part from the stored email bytes by its MIME path."""
    steps = part_path.split(".")
    if not steps or steps[0] != "0":
        raise ValueError(f"bad part path {part_path!r}")
    node = _parse(raw)
    for step in steps[1:]:
        kids = _children(node)
        idx = int(step)
        if idx >= len(kids):
            raise ValueError(f"part path {part_path!r} not in this email")
        node = kids[idx]
    if node.is_multipart():
        raise ValueError(f"part path {part_path!r} is a container")
    data = node.get_payload(decode=True)
    return b"" if data is None else data


def verify_recovery(raw: bytes, intake: Intake) -> list[dict]:
    """Recover every leaf from the stored bytes and compare with its stored hash."""
    if hashlib.sha256(raw).hexdigest() != intake.email_sha256:
        raise ValueError("stored email bytes do not match the intake hash")
    out = []
    for p in intake.leaves():
        data = recover_leaf(raw, p.part_path)
        got = hashlib.sha256(data).hexdigest()
        out.append({"part_id": p.part_id, "part_path": p.part_path,
                    "stored_sha256": p.sha256, "recovered_sha256": got,
                    "size": len(data), "identical": got == p.sha256})
    return out
