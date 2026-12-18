"""Wave B gate + extraction fixes, on synthetic, domain-agnostic inputs.

PDFs are built in the test (pypdf writer or tests/pdfbuild.py bytes); tables
are synthetic OCR lines with word boxes. Nothing here comes from a real file.
"""

from __future__ import annotations

import io
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extraction"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pdfbuild  # noqa: E402


# --- encryption: an empty user password opens the file, anything else stays RED ---

def _encrypted(user_password: str, algorithm: str = "AES-256") -> bytes:
    pypdf = pytest.importorskip("pypdf")
    w = pypdf.PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.encrypt(user_password=user_password, owner_password="owner-pass", algorithm=algorithm)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@pytest.mark.parametrize("algorithm", ["RC4-128", "AES-128", "AES-256"])
def test_empty_password_pdf_is_screened_not_encrypted_red(algorithm):
    pytest.importorskip("pdfid")
    from ticketgate import lanes as L
    from ticketgate.pdf_screen import C_ENCRYPTED, screen_pdf
    r = screen_pdf(_encrypted("", algorithm))
    assert r["structure"]["encrypted"] is True and r["structure"]["empty_password"] is True
    assert C_ENCRYPTED not in r["reason_codes"]
    assert L.lane_for_codes(r["reason_codes"]) != L.RED


def test_real_password_pdf_stays_red():
    pytest.importorskip("pdfid")
    from ticketgate import lanes as L
    from ticketgate.pdf_screen import C_ENCRYPTED, screen_pdf
    r = screen_pdf(_encrypted("a-real-password"))
    assert r["structure"]["empty_password"] is False
    assert C_ENCRYPTED in r["reason_codes"]
    assert L.lane_for_codes(r["reason_codes"]) == L.RED


def test_decide_lane_encrypted_only_when_not_opened():
    from ticketgate.pdf_screen import C_ENCRYPTED, SCREEN_KEYWORDS, decide_lane_coded
    pdfid = {"ok": True, "error": None,
             "counts": {kw: {"count": 0, "hexcode_count": 0} for kw in SCREEN_KEYWORDS}}
    base = {"ok": True, "error": None, "encrypted": True, "parser_messages": [],
            "parser_message_count": 0, "objects": {"unreadable": []}, "hits": [],
            "token_counts": {kw: 0 for kw in SCREEN_KEYWORDS}, "tokens_outside_streams": 0}
    assert C_ENCRYPTED in decide_lane_coded(pdfid, dict(base))[1]          # old results: no key
    assert C_ENCRYPTED in decide_lane_coded(pdfid, dict(base, empty_password=False))[1]
    assert decide_lane_coded(pdfid, dict(base, empty_password=True))[1] == []


# --- per-page routing: one scanned page does not make the whole file "scanned" ---

_FONT = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
_IMAGE = pdfbuild.stream_obj(b"\x00\xff\xff\x00", b"/Type /XObject /Subtype /Image /Width 2 /Height 2 "
                                                 b"/ColorSpace /DeviceGray /BitsPerComponent 8 ")
_TEXT_OPS = b"BT /F1 9 Tf 10 180 Td (" + b"lorem ipsum dolor " * 8 + b") Tj ET\n"
_FULL_IMAGE_OPS = b"q 200 0 0 200 0 0 cm /Im1 Do Q\n"
_HALF_IMAGE_OPS = b"q 100 0 0 100 0 0 cm /Im1 Do Q\n"


def mixed_pdf() -> bytes:
    """Page 1 text only, page 2 a full-page image (a scan), page 3 text plus a
    large image, page 4 empty."""
    contents = [_TEXT_OPS, _FULL_IMAGE_OPS, _TEXT_OPS + _HALF_IMAGE_OPS, b""]
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [10 0 R 11 0 R 12 0 R 13 0 R] /Count 4 >>",
            3: _FONT, 4: _IMAGE}
    for k, ops in enumerate(contents):
        objs[10 + k] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents %d 0 R "
                        b"/Resources << /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R >> >> >>" % (20 + k))
        objs[20 + k] = pdfbuild.stream_obj(ops)
    return pdfbuild.build_pdf(objs)


def test_page_route_rule():
    from ticketgate.pdf_screen import page_route
    assert page_route(500, 0, 0.0) == "TEXT"
    assert page_route(500, 1, 0.01) == "TEXT"       # a small logo does not need OCR
    assert page_route(500, 1, 0.30) == "MIXED"
    assert page_route(3, 1, 1.0) == "SCANNED"
    assert page_route(12, 0, 0.0) == "TEXT"         # a short text page: read its text layer
    assert page_route(0, 0, 0.0) == "BLANK"


def test_route_thresholds_match_the_extraction_router():
    import common as C
    from ticketgate import pdf_screen as S
    assert S.ROUTE_TEXT_MIN_CHARS == C.ROUTE_TEXT_MIN_CHARS
    assert S.ROUTE_MIXED_MIN_IMAGE_FRAC == C.ROUTE_MIXED_MIN_IMAGE_FRAC


def test_mixed_digital_and_scanned_pdf_is_routed_per_page():
    pytest.importorskip("pypdfium2")
    from ticketgate.pdf_screen import page_routes
    r = page_routes(mixed_pdf())
    assert [p["route"] for p in r["pages"]] == ["TEXT", "SCANNED", "MIXED", "BLANK"]
    assert r["n_pages"] == 4 and r["ocr_pages"] == [2, 3] and r["scanned_pages"] == [2]


def test_screen_result_carries_page_routes():
    pytest.importorskip("pypdfium2")
    pytest.importorskip("pdfid")
    pytest.importorskip("pypdf")
    from ticketgate.pdf_screen import screen_pdf
    r = screen_pdf(mixed_pdf())
    assert r["lane"] == "GREEN", r["reasons"]
    assert r["page_routes"]["scanned_pages"] == [2] and r["page_routes_error"] is None


def test_red_file_is_not_routed():
    pytest.importorskip("pdfid")
    from ticketgate.pdf_screen import screen_pdf
    r = screen_pdf(_encrypted("a-real-password"))
    assert r["page_routes"] is None and "not readable" in r["page_routes_error"]
