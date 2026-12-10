"""Generic intake: MIME walk, records, magic bytes, duplicates, recovery."""

from __future__ import annotations

import hashlib
from email.message import EmailMessage
from email.policy import SMTP

import pytest

import make_fixtures as F
from ticketgate import intake as I
from ticketgate import magic


def _by_name(intake: I.Intake) -> dict[str, I.PartRecord]:
    return {p.filename: p for p in intake.leaves() if p.filename}


# --- 19: three messages in one file -------------------------------------------

def test_three_messages_found_and_linked():
    raw = F.three_messages_eml()
    intake, blobs = I.split(raw)
    assert intake.email_sha256 == hashlib.sha256(raw).hexdigest()
    assert [m.header_message_id for m in intake.messages] == \
        ["<m1@example.test>", "<m2@example.test>", "<m3@example.test>"]
    assert [m.depth for m in intake.messages] == [0, 1, 2]
    m1, m2, m3 = intake.messages
    assert m2.parent_message_ref == m1.message_ref and m3.parent_message_ref == m2.message_ref
    assert m2.via_part_id is not None and intake.part(m2.via_part_id).declared_type == "message/rfc822"
    # dates kept exactly as written, including the original time zones
    assert [m.header_date for m in intake.messages] == [
        "Thu, 03 Dec 2026 10:15:00 -0500", "Wed, 02 Dec 2026 09:30:00 +0100",
        "Tue, 01 Dec 2026 08:00:00 +0000"]

    files = _by_name(intake)
    assert set(files) == {"brief.docx", "statement_a.pdf", "statement_b.pdf"}
    assert files["brief.docx"].message_ref == m1.message_ref
    assert files["statement_a.pdf"].message_ref == m2.message_ref
    assert files["statement_b.pdf"].message_ref == m3.message_ref
    assert files["brief.docx"].detected_family == magic.FAMILY_WORD
    assert files["statement_a.pdf"].sha256 != files["statement_b.pdf"].sha256
    assert files["statement_a.pdf"].sha256 == hashlib.sha256(F.PDF_A).hexdigest()
    assert files["statement_b.pdf"].sha256 == hashlib.sha256(F.PDF_B).hexdigest()
    assert files["brief.docx"].sha256 == hashlib.sha256(F.DOCX).hexdigest()
    # every part, containers included, has a record with a parent and position
    assert all(p.parent_part_id is not None for p in intake.parts if p.part_path != "0")
    assert {p.kind for p in intake.parts} == {"leaf", "container"}


def test_byte_identical_recovery_from_stored_bytes():
    raw = F.three_messages_eml()
    intake, blobs = I.split(raw)
    stored = bytes(raw)                         # what the database keeps
    rec = I.verify_recovery(stored, intake)
    assert len(rec) == len(intake.leaves()) and all(r["identical"] for r in rec)
    for p in intake.leaves():
        assert I.recover_leaf(stored, p.part_path) == blobs[p.part_id]


def test_recovery_refuses_other_email_and_container_paths():
    raw = F.three_messages_eml()
    intake, _ = I.split(raw)
    with pytest.raises(ValueError):
        I.verify_recovery(raw + b"x", intake)
    with pytest.raises(ValueError):
        I.recover_leaf(raw, "0")                # multipart container
    with pytest.raises(ValueError):
        I.recover_leaf(raw, "0.99")


def test_ids_are_reproducible():
    raw = F.three_messages_eml()
    a, _ = I.split(raw)
    b, _ = I.split(raw)
    assert [p.part_id for p in a.parts] == [p.part_id for p in b.parts]


def test_input_bytes_untouched():
    raw = F.three_messages_eml()
    copy = bytes(raw)
    I.split(raw)
    assert raw == copy


# --- 20: type from magic bytes, not label or name ------------------------------

def test_pdf_as_octet_stream_without_extension_detected():
    intake, _ = I.split(F.octet_stream_pdf_eml())
    p = _by_name(intake)["scan_0001"]
    assert p.declared_type == "application/octet-stream"
    assert (p.detected_type, p.detected_family, p.supported) == ("application/pdf", "pdf", True)
    assert I.FLAG_MISMATCH not in p.flags      # generic label is not a mismatch


def test_lying_label_is_flagged_mismatch():
    m = EmailMessage(policy=SMTP)
    m["From"], m["Subject"] = "x@example.test", "png?"
    m.set_content("see attachment")
    m.add_attachment(F.PDF_A, maintype="image", subtype="png", filename="photo.png")
    intake, _ = I.split(m.as_bytes())
    p = _by_name(intake)["photo.png"]
    assert p.detected_family == "pdf" and I.FLAG_MISMATCH in p.flags


@pytest.mark.parametrize("data,mime,family", [
    (b"%PDF-1.7\n", "application/pdf", "pdf"),
    (b"junk" * 10 + b"%PDF-1.4", "application/pdf", "pdf"),
    (b"\x89PNG\r\n\x1a\n" + b"\0" * 8, "image/png", "image"),
    (b"\xff\xd8\xff\xe0" + b"\0" * 8, "image/jpeg", "image"),
    (b"II*\x00" + b"\0" * 8, "image/tiff", "image"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 8, "application/x-ole-storage", "office-legacy"),
    (b"\x1f\x8b\x08\x00", "application/gzip", "archive"),
    (b"7z\xbc\xaf\x27\x1c\x00\x04", "application/x-7z-compressed", "archive"),
    (b"Rar!\x1a\x07\x00", "application/vnd.rar", "archive"),
    (b"MZ\x90\x00" + b"\0" * 8, "application/x-msdownload", "executable"),
    (b"\x7fELF\x02\x01", "application/x-executable", "executable"),
    (b"{\\rtf1\\ansi", "application/rtf", "rtf"),
    (b"<!DOCTYPE html><html></html>", "text/html", "html"),
    (b"plain words\n", "text/plain", "text"),
    (b"", "application/x-empty", "empty"),
    (bytes(range(256)), "application/octet-stream", "unknown"),
])
def test_magic_signatures(data, mime, family):
    d = magic.detect(data)
    assert (d.mime, d.family) == (mime, family)


def test_magic_docx_and_plain_zip():
    assert magic.detect(F.DOCX).family == magic.FAMILY_WORD
    assert magic.detect(F.zip_bytes()).family == magic.FAMILY_ARCHIVE


# --- 21: unsupported types and archives are recorded and flagged ---------------

def test_unsupported_and_archives_recorded_and_flagged():
    intake, blobs = I.split(F.unsupported_and_archive_eml())
    files = _by_name(intake)
    assert set(files) == {"bundle.zip", "log.gz", "data.bin"}
    for name in ("bundle.zip", "log.gz"):
        assert files[name].detected_family == "archive"
        assert I.FLAG_ARCHIVE in files[name].flags and I.FLAG_UNSUPPORTED in files[name].flags
        assert files[name].part_id in blobs        # kept, as an opaque blob
    assert files["data.bin"].flags == [I.FLAG_UNSUPPORTED]
    assert all(p.sha256 and p.size for p in files.values())


# --- duplicates ------------------------------------------------------------------

def test_duplicates_recorded_and_linked():
    intake, _ = I.split(F.duplicate_pdf_eml())
    files = _by_name(intake)
    assert files["a_copy.pdf"].duplicate_of == files["a.pdf"].part_id
    assert I.FLAG_DUPLICATE in files["a_copy.pdf"].flags
    assert files["a.pdf"].duplicate_of is None


# --- zero attachments, deep nesting, inline parts --------------------------------

def test_plain_email_without_attachments():
    m = EmailMessage(policy=SMTP)
    m["From"], m["Date"], m["Message-ID"] = "x@example.test", "Mon, 7 Dec 2026 1:02:03 +0000", "<p@x>"
    m.set_content("just text")
    intake, _ = I.split(m.as_bytes())
    assert len(intake.messages) == 1 and len(intake.parts) == 1
    assert intake.parts[0].role == I.ROLE_BODY and intake.parts[0].kind == "leaf"


def test_deep_nesting_and_inline_parts():
    inner = EmailMessage(policy=SMTP)
    inner["From"], inner["Message-ID"] = "d0@example.test", "<d0@x>"
    inner.set_content("innermost")
    inner.add_attachment(F.PDF_B, maintype="application", subtype="pdf", filename="deep.pdf")
    for level in range(1, 5):
        outer = EmailMessage(policy=SMTP)
        outer["From"], outer["Message-ID"] = f"d{level}@example.test", f"<d{level}@x>"
        outer.set_content(f"level {level}")
        outer.add_attachment(inner)
        inner = outer
    inner.add_attachment(b"\x89PNG\r\n\x1a\n" + b"\0" * 32, maintype="image", subtype="png",
                         disposition="inline", filename="logo.png")
    intake, _ = I.split(inner.as_bytes())
    assert len(intake.messages) == 5 and max(m.depth for m in intake.messages) == 4
    deep = _by_name(intake)["deep.pdf"]
    assert intake.message(deep.message_ref).header_message_id == "<d0@x>"
    logo = _by_name(intake)["logo.png"]
    assert logo.role == I.ROLE_INLINE and logo.detected_family == "image"


def test_raw_headers_kept_as_written():
    raw = (b"From: =?utf-8?q?J=C3=BCrgen?= <j@example.test>\r\n"
           b"Date: Tue,  8 Dec 2026 10:00:00 +0100 (CET)\r\n"
           b"Message-ID: <odd id@example.test>\r\n"
           b"Subject: test\r\n\r\nbody\r\n")
    intake, _ = I.split(raw)
    m = intake.messages[0]
    assert m.header_date == "Tue,  8 Dec 2026 10:00:00 +0100 (CET)"
    assert m.header_from == "=?utf-8?q?J=C3=BCrgen?= <j@example.test>"
    assert m.from_decoded == "Jürgen <j@example.test>"
