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
