"""Screen the PDFs attached to the real test email(s).

These tests do not hard-code anything about a particular document. They
check that the screen ran and that its result agrees with its own rules.
The .eml files are opened read-only and nothing is written to disk.
"""

from __future__ import annotations

import email
import email.policy

import pytest

from ticketgate.pdf_screen import (
    LANE_AMBER,
    LANE_GREEN,
    SCREEN_KEYWORDS,
    screen_pdf,
    structural_check,
)


def _pdf_parts(path: str) -> list[tuple[str, bytes]]:
    with open(path, "rb") as fh:
        msg = email.message_from_binary_file(fh, policy=email.policy.default)
    out = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        fname = part.get_filename() or ""
        if part.get_content_type() == "application/pdf" or fname.lower().endswith(".pdf"):
            payload = part.get_payload(decode=True)
            if payload:
                out.append((fname, payload))
    return out


@pytest.fixture(scope="module")
def real_pdfs(real_emails):
    pdfs = [p for eml in real_emails for p in _pdf_parts(eml)]
    if not pdfs:
        pytest.skip("no PDF attachments in the test emails")
    return pdfs


def _print_structure(name: str, s: dict) -> None:
    print(f"\n[{name}] pypdf {s['tool_version']}: ok={s['ok']} error={s['error']} "
          f"encrypted={s['encrypted']} duration={s['duration_seconds']}s")
    print(f"  objects: {s['objects']['xref_entries']} xref, "
          f"{s['objects']['object_stream_entries']} in object streams, "
          f"{s['objects']['orphans']} orphans, {s['objects']['parsed']} parsed, "
          f"{len(s['objects']['unreadable'])} unreadable; streams located "
          f"{s['streams_located']}, not located {len(s['streams_not_located'])}")
    print(f"  parser messages: {s['parser_message_count']} {s['parser_messages'][:5]}")
    print(f"  parsed hits: {len(s['hits'])}")
    for h in s["hits"]:
        print(f"    {h['role']} {h['name']} obj {h['object']} {h['key_path']} "
              f"({h['context']}, {h['logical_path'] or h['source']})")
    print(f"  raw token counts: {s['token_counts']}; outside streams: {s['tokens_outside_streams']}")
    for t in s["tokens"]:
        print(f"    {t['name']} @ {t['offset']} hex={t['hex']} in stream of "
              f"{t['inside_stream_of']} ({t['stream_filter']})")


def test_real_pdf_structural_check(real_pdfs):
    """pypdf walk and token evidence only (fast). No pdfid, no ClamAV."""
    for name, data in real_pdfs:
        s = structural_check(data)
        _print_structure(name, s)
        assert s["error"] is None or s["ok"] is False
        if s["ok"]:
            assert set(s["token_counts"]) == set(SCREEN_KEYWORDS)
            for t in s["tokens"]:
                assert "inside_stream_of" in t
            for h in s["hits"]:
                assert h["object"] and h["key_path"]


@pytest.mark.slow
def test_real_pdf_full_screen(real_pdfs):
    """pdfid + pypdf in isolated processes, lane decision (CPU-heavy: pdfid)."""
    for name, data in real_pdfs:
        r = screen_pdf(data, name or "attachment.pdf")
        p, s = r["pdfid"], r["structure"]
        print(f"\n[{name}] lane={r['lane']} reasons={r['reasons']}")
        print(f"  pdfid counts: { {k: v['count'] for k, v in p['counts'].items()} }")
        _print_structure(name, s)
        assert r["lane"] in (LANE_GREEN, LANE_AMBER)
        if r["lane"] == LANE_GREEN:
            assert s["hits"] == [] and s["parser_message_count"] == 0
            assert s["tokens_outside_streams"] == 0
            for kw in SCREEN_KEYWORDS:
                assert p["counts"][kw]["count"] == s["token_counts"][kw]
        else:
            assert r["reasons"]
