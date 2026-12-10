"""File type detection from leading bytes only.

Looks at a fixed-size prefix and compares byte signatures. It does not parse
anything (no zip directory, no PDF objects), so it is safe to run before a
part's malware scan. The declared MIME type and the file name are ignored
here; they are compared afterwards to flag mismatches.
"""

from __future__ import annotations

from dataclasses import dataclass

HEAD = 8192  # bytes examined

FAMILY_PDF = "pdf"
FAMILY_WORD = "word"
FAMILY_SPREADSHEET = "spreadsheet"
FAMILY_PRESENTATION = "presentation"
FAMILY_ODF = "odf"
FAMILY_OOXML_OTHER = "ooxml-other"
FAMILY_OFFICE_LEGACY = "office-legacy"
FAMILY_IMAGE = "image"
FAMILY_TEXT = "text"
FAMILY_HTML = "html"
FAMILY_RTF = "rtf"
FAMILY_ARCHIVE = "archive"
FAMILY_EXECUTABLE = "executable"
FAMILY_POSTSCRIPT = "postscript"
FAMILY_EMPTY = "empty"
FAMILY_UNKNOWN = "unknown"

# Families later stages can process. Everything else is kept and flagged.
SUPPORTED_FAMILIES = frozenset({FAMILY_PDF, FAMILY_WORD, FAMILY_IMAGE, FAMILY_TEXT, FAMILY_HTML})


@dataclass(frozen=True)
class Detected:
    mime: str
    family: str

    @property
    def supported(self) -> bool:
        return self.family in SUPPORTED_FAMILIES

    @property
    def is_archive(self) -> bool:
        return self.family == FAMILY_ARCHIVE


def detect(data: bytes) -> Detected:
    head = data[:HEAD]
    if not head:
        return Detected("application/x-empty", FAMILY_EMPTY)

    # PDF: the header may follow up to 1024 bytes of junk.
    if b"%PDF-" in head[:1024]:
        return Detected("application/pdf", FAMILY_PDF)

    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return _zip_like(head)

    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return Detected("application/x-ole-storage", FAMILY_OFFICE_LEGACY)
    if head[:2] == b"\x1f\x8b":
        return Detected("application/gzip", FAMILY_ARCHIVE)
    if head[:3] == b"BZh":
        return Detected("application/x-bzip2", FAMILY_ARCHIVE)
    if head[:6] == b"\xfd7zXZ\x00":
        return Detected("application/x-xz", FAMILY_ARCHIVE)
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return Detected("application/x-7z-compressed", FAMILY_ARCHIVE)
    if head[:7] == b"Rar!\x1a\x07\x00" or head[:8] == b"Rar!\x1a\x07\x01\x00":
        return Detected("application/vnd.rar", FAMILY_ARCHIVE)
    if head[:4] == b"MSCF":
        return Detected("application/vnd.ms-cab-compressed", FAMILY_ARCHIVE)
    if len(head) >= 262 and head[257:262] == b"ustar":
        return Detected("application/x-tar", FAMILY_ARCHIVE)

    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return Detected("image/png", FAMILY_IMAGE)
    if head[:3] == b"\xff\xd8\xff":
        return Detected("image/jpeg", FAMILY_IMAGE)
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return Detected("image/gif", FAMILY_IMAGE)
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return Detected("image/tiff", FAMILY_IMAGE)
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return Detected("image/webp", FAMILY_IMAGE)

    if head[:2] == b"MZ":
        return Detected("application/x-msdownload", FAMILY_EXECUTABLE)
    if head[:4] == b"\x7fELF":
        return Detected("application/x-executable", FAMILY_EXECUTABLE)
    if head[:4] in (b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        return Detected("application/x-mach-binary", FAMILY_EXECUTABLE)

    if head[:5] == b"{\\rtf":
        return Detected("application/rtf", FAMILY_RTF)
    if head[:4] == b"%!PS":
        return Detected("application/postscript", FAMILY_POSTSCRIPT)

    if b"\x00" not in head and _decodes_as_text(head, complete=len(data) <= HEAD):
        stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if stripped.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
            return Detected("text/html", FAMILY_HTML)
        return Detected("text/plain", FAMILY_TEXT)

    return Detected("application/octet-stream", FAMILY_UNKNOWN)


def _zip_like(head: bytes) -> Detected:
    # OpenDocument puts an uncompressed "mimetype" entry first, by design.
    if head[30:38] == b"mimetype" and b"application/vnd.oasis.opendocument" in head[:200]:
        return Detected("application/vnd.oasis.opendocument", FAMILY_ODF)
    # OOXML: member names are stored in plain text in local file headers.
    if b"[Content_Types].xml" in head:
        if b"word/" in head:
            return Detected("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            FAMILY_WORD)
        if b"xl/" in head:
            return Detected("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            FAMILY_SPREADSHEET)
        if b"ppt/" in head:
            return Detected("application/vnd.openxmlformats-officedocument.presentationml.presentation",
                            FAMILY_PRESENTATION)
        return Detected("application/vnd.openxmlformats-package", FAMILY_OOXML_OTHER)
    return Detected("application/zip", FAMILY_ARCHIVE)


def _decodes_as_text(head: bytes, complete: bool) -> bool:
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        # A multi-byte character cut off by the prefix boundary is fine.
        if not complete and exc.start >= len(head) - 3:
            return True
    # Legacy 8-bit text: mostly printable bytes, no control characters.
    controls = sum(1 for b in head if b < 32 and b not in (9, 10, 12, 13))
    return controls == 0


# Declared MIME type -> family, used only to flag a mismatch.
_DECLARED = {
    "application/pdf": FAMILY_PDF,
    "application/x-pdf": FAMILY_PDF,
    "application/msword": FAMILY_OFFICE_LEGACY,
    "application/vnd.ms-excel": FAMILY_OFFICE_LEGACY,
    "application/vnd.ms-powerpoint": FAMILY_OFFICE_LEGACY,
    "application/vnd.ms-outlook": FAMILY_OFFICE_LEGACY,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": FAMILY_WORD,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": FAMILY_SPREADSHEET,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": FAMILY_PRESENTATION,
    "application/zip": FAMILY_ARCHIVE,
    "application/x-zip-compressed": FAMILY_ARCHIVE,
    "application/gzip": FAMILY_ARCHIVE,
    "application/x-gzip": FAMILY_ARCHIVE,
    "application/x-7z-compressed": FAMILY_ARCHIVE,
    "application/vnd.rar": FAMILY_ARCHIVE,
    "application/x-rar-compressed": FAMILY_ARCHIVE,
    "application/x-tar": FAMILY_ARCHIVE,
    "image/png": FAMILY_IMAGE,
    "image/jpeg": FAMILY_IMAGE,
    "image/gif": FAMILY_IMAGE,
    "image/tiff": FAMILY_IMAGE,
    "image/webp": FAMILY_IMAGE,
    "text/plain": FAMILY_TEXT,
    "text/html": FAMILY_HTML,
    "application/rtf": FAMILY_RTF,
    "text/rtf": FAMILY_RTF,
    "application/x-msdownload": FAMILY_EXECUTABLE,
    "application/x-dosexec": FAMILY_EXECUTABLE,
}


def declared_family(content_type: str) -> str | None:
    """Family implied by a declared type, or None if it says nothing specific."""
    ct = (content_type or "").lower().strip()
    if ct in _DECLARED:
        return _DECLARED[ct]
    return None


def is_mismatch(content_type: str, detected: Detected) -> bool:
    """True when the label names a specific type and the bytes are something else.

    Generic labels (application/octet-stream, unknown types) never mismatch.
    Text labels on empty parts are not a mismatch.
    """
    fam = declared_family(content_type)
    if fam is None or detected.family == FAMILY_EMPTY:
        return False
    if fam == FAMILY_TEXT and detected.family == FAMILY_HTML:
        return False
    if fam == FAMILY_HTML and detected.family == FAMILY_TEXT:
        return False  # HTML fragments without <html> look like plain text
    return fam != detected.family
