"""Synthetic test emails, built in memory with the standard library.

Run as a script to write the non-EICAR fixtures to tests/fixtures/out/
(gitignored) for inspection:

    python tests/fixtures/make_fixtures.py

The EICAR fixture is only ever built in memory: it is never written to disk.
All names, addresses and dates are invented.

Every builder is deterministic (tests/test_fixtures_deterministic.py): zip
entries carry a fixed timestamp, gzip has mtime 0, Date headers are fixed
strings, and MIME boundaries are fixed instead of random.
"""

from __future__ import annotations

import gzip
import io
import os
import sys
import zipfile
from email.message import EmailMessage
from email.policy import SMTP

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.dirname(os.path.dirname(HERE))]

import pdfbuild  # noqa: E402
from ticketgate.clamd import build_eicar  # noqa: E402

# ---------------------------------------------------------------------------
# Attachment payloads
# ---------------------------------------------------------------------------

FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)    # zip's earliest date; never the clock


def _zip_entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def pdf_bytes(text: str) -> bytes:
    content = pdfbuild.stream_obj(b"BT /F1 12 Tf 20 100 Td (" + text.encode("ascii") + b") Tj ET")
    page = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>")
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    return pdfbuild.build_pdf({1: pdfbuild.CATALOG, 2: pdfbuild.PAGES, 3: page, 4: content, 5: font})


def docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(_zip_entry("[Content_Types].xml"),
                   '<?xml version="1.0" encoding="UTF-8"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/'
                   'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr(_zip_entry("_rels/.rels"),
                   '<?xml version="1.0" encoding="UTF-8"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
                   '2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr(_zip_entry("word/document.xml"),
                   '<?xml version="1.0" encoding="UTF-8"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    return buf.getvalue()


def zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(_zip_entry("notes.txt"), "synthetic archive member\n")
    return buf.getvalue()


def gzip_bytes() -> bytes:
    return gzip.compress(b"synthetic gzip payload\n", mtime=0)


def unknown_binary() -> bytes:
    # Deterministic bytes with no known signature.
    return bytes((i * 73 + 41) % 256 for i in range(2048))


# ---------------------------------------------------------------------------
# Emails
# ---------------------------------------------------------------------------

def _msg(frm: str, to: str, subject: str, date: str, msgid: str, body: str) -> EmailMessage:
    m = EmailMessage(policy=SMTP)
    m["From"] = frm
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = date
    m["Message-ID"] = msgid
    m.set_content(body)
    return m


def _as_bytes(m: EmailMessage) -> bytes:
    """Serialise with fixed MIME boundaries (the library picks random ones)."""
    for n, part in enumerate(m.walk()):
        if part.is_multipart():
            part.set_boundary(f"=_fixture_boundary_{n}")
    return m.as_bytes()


DOCX = docx_bytes("Synthetic project brief for the test suite.")
PDF_A = pdf_bytes("Synthetic statement A")
PDF_B = pdf_bytes("Synthetic statement B, different content")


def three_messages_eml() -> bytes:
    """Top message (Word) forwards message 2 (PDF A), which forwards message 3 (PDF B)."""
    m3 = _msg("Carol Example <carol@example.test>", "bob@example.test", "Statement B",
              "Tue, 01 Dec 2026 08:00:00 +0000", "<m3@example.test>", "Statement B attached.")
    m3.add_attachment(PDF_B, maintype="application", subtype="pdf", filename="statement_b.pdf")
    m2 = _msg("Bob Example <bob@example.test>", "alice@example.test", "Fwd: Statement B",
              "Wed, 02 Dec 2026 09:30:00 +0100", "<m2@example.test>", "Statement A, and B forwarded.")
    m2.add_attachment(PDF_A, maintype="application", subtype="pdf", filename="statement_a.pdf")
    m2.add_attachment(m3)
    m1 = _msg("Alice Example <alice@example.test>", "desk@example.test", "Fwd: statements",
              "Thu, 03 Dec 2026 10:15:00 -0500", "<m1@example.test>", "Brief attached, statements forwarded.")
    m1.add_attachment(DOCX, maintype="application",
                      subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
                      filename="brief.docx")
    m1.add_attachment(m2)
    return _as_bytes(m1)


def octet_stream_pdf_eml() -> bytes:
    m = _msg("Scanner <scanner@example.test>", "desk@example.test", "Scan",
             "Fri, 04 Dec 2026 11:00:00 +0000", "<scan1@example.test>", "Scanned document.")
    m.add_attachment(PDF_A, maintype="application", subtype="octet-stream", filename="scan_0001")
    return _as_bytes(m)


def unsupported_and_archive_eml() -> bytes:
    m = _msg("Ops <ops@example.test>", "desk@example.test", "Files",
             "Sat, 05 Dec 2026 12:00:00 +0000", "<files1@example.test>", "Files attached.")
    m.add_attachment(zip_bytes(), maintype="application", subtype="zip", filename="bundle.zip")
    m.add_attachment(gzip_bytes(), maintype="application", subtype="gzip", filename="log.gz")
    m.add_attachment(unknown_binary(), maintype="application", subtype="octet-stream",
                     filename="data.bin")
    return _as_bytes(m)


QUOTED_BODY = """Please see below.

-----Original Message-----
From: Dave Example <dave@example.test>
Sent: Monday, 7 December 2026 09:14
To: Alice Example <alice@example.test>
Subject: March invoice
Attachments: invoice_march.pdf; summary.xlsx

Invoice and summary attached.
"""


def quoted_no_attachment_eml() -> bytes:
    m = _msg("Alice Example <alice@example.test>", "desk@example.test", "RE: March invoice",
             "Tue, 08 Dec 2026 10:00:00 +0000", "<reply1@example.test>", QUOTED_BODY)
    return _as_bytes(m)


def duplicate_pdf_eml() -> bytes:
    m = _msg("Eve Example <eve@example.test>", "desk@example.test", "Twice",
             "Wed, 09 Dec 2026 10:00:00 +0000", "<dup1@example.test>", "Same file twice.")
    m.add_attachment(PDF_A, maintype="application", subtype="pdf", filename="a.pdf")
    m.add_attachment(PDF_A, maintype="application", subtype="pdf", filename="a_copy.pdf")
    return _as_bytes(m)


def eicar_eml() -> bytes:
    """IN MEMORY ONLY. A clean PDF, an EICAR test file, and a Word file."""
    m = _msg("Mallory Example <mallory@example.test>", "desk@example.test", "Mixed",
             "Thu, 10 Dec 2026 10:00:00 +0000", "<eicar1@example.test>", "Three files.")
    m.add_attachment(PDF_A, maintype="application", subtype="pdf", filename="clean.pdf")
    m.add_attachment(build_eicar(), maintype="application", subtype="octet-stream",
                     filename="eicar.com")
    m.add_attachment(DOCX, maintype="application",
                     subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
                     filename="clean.docx")
    return _as_bytes(m)


WRITABLE = {
    "three_messages.eml": three_messages_eml,
    "octet_stream_pdf.eml": octet_stream_pdf_eml,
    "unsupported_and_archive.eml": unsupported_and_archive_eml,
    "quoted_no_attachment.eml": quoted_no_attachment_eml,
    "duplicate_pdf.eml": duplicate_pdf_eml,
}


if __name__ == "__main__":
    out = os.path.join(HERE, "out")
    os.makedirs(out, exist_ok=True)
    for name, fn in WRITABLE.items():
        with open(os.path.join(out, name), "wb") as fh:
            fh.write(fn())
        print("wrote", os.path.join("tests", "fixtures", "out", name))
