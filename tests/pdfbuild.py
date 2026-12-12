"""Build tiny PDFs byte by byte for tests (no PDF library involved)."""

from __future__ import annotations

import zlib

HEADER = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"


def stream_obj(data: bytes, extra: bytes = b"") -> bytes:
    return (b"<< /Length %d " % len(data)) + extra + b">>\nstream\n" + data + b"\nendstream"


def build_pdf(objects: dict[int, bytes], root: int = 1, before_xref: bytes = b"",
              trailer_extra: bytes = b"") -> bytes:
    """Classic xref table. objects: {object number: body between 'obj' and 'endobj'}."""
    out = bytearray(HEADER)
    offsets: dict[int, int] = {}
    for num in sorted(objects):
        offsets[num] = len(out)
        out += b"%d 0 obj\n" % num + objects[num] + b"\nendobj\n"
    out += before_xref
    xref_at = len(out)
    size = max(objects) + 1
    out += b"xref\n0 %d\n" % size
    out += b"0000000000 65535 f \n"
    for num in range(1, size):
        if num in offsets:
            out += b"%010d 00000 n \n" % offsets[num]
        else:
            out += b"0000000000 65535 f \n"
    out += b"trailer\n<< /Size %d /Root %d 0 R " % (size, root) + trailer_extra
    out += b">>\nstartxref\n%d\n%%%%EOF\n" % xref_at
    return bytes(out)


def build_pdf_with_objstm(plain: dict[int, bytes], packed: dict[int, bytes], root: int = 1) -> bytes:
    """Objects in `packed` go into one FlateDecode object stream; uses an xref stream."""
    out = bytearray(HEADER)
    offsets: dict[int, int] = {}
    for num in sorted(plain):
        offsets[num] = len(out)
        out += b"%d 0 obj\n" % num + plain[num] + b"\nendobj\n"

    nums = sorted(packed)
    body = b""
    index = b""
    for num in nums:
        index += b"%d %d " % (num, len(body))
        body += packed[num] + b"\n"
    raw = index + body
    comp = zlib.compress(raw)
    stm_num = max(list(plain) + nums) + 1
    offsets[stm_num] = len(out)
    out += b"%d 0 obj\n" % stm_num + stream_obj(
        comp, b"/Type /ObjStm /N %d /First %d /Filter /FlateDecode " % (len(nums), len(index))
    ) + b"\nendobj\n"

    xref_num = stm_num + 1
    size = xref_num + 1
    xref_at = len(out)
    offsets[xref_num] = xref_at
    rows = b""
    for num in range(size):
        if num in offsets:
            rows += b"\x01" + offsets[num].to_bytes(4, "big") + b"\x00\x00"
        elif num in packed:
            rows += b"\x02" + stm_num.to_bytes(4, "big") + nums.index(num).to_bytes(2, "big")
        else:
            rows += b"\x00" + (0).to_bytes(4, "big") + b"\xff\xff"
    out += b"%d 0 obj\n" % xref_num + stream_obj(
        rows, b"/Type /XRef /Size %d /W [1 4 2] /Root %d 0 R " % (size, root)
    ) + b"\nendobj\n"
    out += b"startxref\n%d\n%%%%EOF\n" % xref_at
    return bytes(out)


CATALOG = b"<< /Type /Catalog /Pages 2 0 R >>"
PAGES = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
PAGE = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R >>"
CONTENT = stream_obj(b"BT ET")


def clean_pdf() -> bytes:
    return build_pdf({1: CATALOG, 2: PAGES, 3: PAGE, 4: CONTENT})


def open_action_pdf() -> bytes:
    """Catalog with a real (harmless) /OpenAction: go to page 1, fit."""
    catalog = b"<< /Type /Catalog /Pages 2 0 R /OpenAction [3 0 R /Fit] >>"
    return build_pdf({1: catalog, 2: PAGES, 3: PAGE, 4: CONTENT})


def catalog_with(open_action: bytes, extra: bytes = b"") -> bytes:
    return b"<< /Type /Catalog /Pages 2 0 R /OpenAction " + open_action + b" " + extra + b">>"


def open_action_variant_pdf(open_action: bytes, extra_objects: dict[int, bytes] | None = None,
                            catalog_extra: bytes = b"") -> bytes:
    """Clean one-page PDF whose catalog has the given /OpenAction value."""
    objects = {1: catalog_with(open_action, catalog_extra), 2: PAGES, 3: PAGE, 4: CONTENT}
    objects.update(extra_objects or {})
    return build_pdf(objects)


def libreoffice_style_pdf() -> bytes:
    """What LibreOffice/Word exports write: open at page 1, /XYZ with nulls and zoom 0."""
    return open_action_variant_pdf(b"[3 0 R /XYZ null null 0]")


def objstm_open_action_pdf(open_action: bytes) -> bytes:
    """Catalog (with the given /OpenAction) packed in a compressed object stream."""
    return build_pdf_with_objstm({2: PAGES, 3: PAGE, 4: CONTENT}, {1: catalog_with(open_action)})


def open_action_on_page_pdf() -> bytes:
    """/OpenAction as a key of a page dictionary (not the catalog)."""
    page = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R "
            b"/OpenAction [3 0 R /Fit] >>")
    return build_pdf({1: CATALOG, 2: PAGES, 3: page, 4: CONTENT})


def decoy_tokens_pdf() -> bytes:
    """Names only inside stream bytes: pdfid counts them, nothing parsed has them."""
    content = stream_obj(b"BT ET\n% decoy bytes: /JS /AA /OpenAction /Launch\n")
    return build_pdf({1: CATALOG, 2: PAGES, 3: PAGE, 4: content})


def hex_obfuscated_pdf() -> bytes:
    """/OpenAction spelled with a #41 hex escape (decodes to 'A')."""
    catalog = b"<< /Type /Catalog /Pages 2 0 R /Open#41ction [3 0 R /Fit] >>"
    return build_pdf({1: catalog, 2: PAGES, 3: PAGE, 4: CONTENT})


def orphan_pdf() -> bytes:
    """An object the xref does not list, with an /AA key (e.g. a leftover revision)."""
    orphan = b"9 0 obj\n<< /AA << /O << /S /GoTo /D [3 0 R /Fit] >> >> >>\nendobj\n"
    return build_pdf({1: CATALOG, 2: PAGES, 3: PAGE, 4: CONTENT}, before_xref=orphan)


def annotation_aa_pdf() -> bytes:
    """Page annotation with an /AA (additional actions) dictionary."""
    page = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R "
            b"/Annots [5 0 R] >>")
    annot = (b"<< /Type /Annot /Subtype /Link /Rect [0 0 10 10] "
             b"/AA << /E << /S /GoTo /D [3 0 R /Fit] >> >> >>")
    return build_pdf({1: CATALOG, 2: PAGES, 3: page, 4: CONTENT, 5: annot})


def encrypted_pdf() -> bytes:
    """Trailer declares standard-handler encryption (RC4 40-bit, empty user password)."""
    enc = (b"/Encrypt << /Filter /Standard /V 1 /R 2 /O <" + b"00" * 32 + b"> /U <" + b"00" * 32
           + b"> /P -4 >> /ID [<" + b"11" * 16 + b"> <" + b"11" * 16 + b">] ")
    return build_pdf({1: CATALOG, 2: PAGES, 3: PAGE, 4: CONTENT}, trailer_extra=enc)
