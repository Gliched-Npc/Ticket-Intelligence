"""Two-step PDF screen on tiny hand-built PDFs."""

from __future__ import annotations

import pytest

import pdfbuild
from ticketgate.pdf_screen import (
    LANE_AMBER,
    LANE_GREEN,
    SCREEN_KEYWORDS,
    decide_lane,
    locate_name_tokens,
    run_pdfid,
    screen_pdf,
)


def _hits(result, name):
    hits = [h for h in result["structure"]["hits"] if h["name"] == name]
    if hits:  # a parsed hit must itself be a reason for AMBER, not just ride along
        assert any(r.startswith(f"parsed {hits[0]['role']} {name}") for r in result["reasons"])
    return hits


# --- the four required cases -------------------------------------------------

def test_clean_tiny_pdf_is_green():
    r = screen_pdf(pdfbuild.clean_pdf())
    assert r["lane"] == LANE_GREEN, r["reasons"]
    assert r["reasons"] == []
    assert r["structure"]["hits"] == []
    assert all(r["pdfid"]["counts"][kw]["count"] == 0 for kw in SCREEN_KEYWORDS)
    assert r["structure"]["objects"]["xref_entries"] == 4
    assert r["structure"]["objects"]["unreadable"] == []


def test_real_open_action_is_amber():
    r = screen_pdf(pdfbuild.open_action_pdf())
    assert r["lane"] == LANE_AMBER
    assert r["pdfid"]["counts"]["/OpenAction"]["count"] == 1
    hits = _hits(r, "/OpenAction")
    assert len(hits) == 1
    h = hits[0]
    assert (h["role"], h["object"], h["key_path"]) == ("key", "1 0", "/OpenAction")
    assert h["logical_path"] == "trailer/Root"
    assert h["context"] == "catalog"


def test_truncated_pdf_is_amber():
    data = pdfbuild.clean_pdf()
    r = screen_pdf(data[: len(data) // 2])
    assert r["lane"] == LANE_AMBER
    assert r["reasons"]


# --- proven-absent: GREEN with evidence --------------------------------------

def test_names_only_in_stream_bytes_are_green_with_evidence():
    r = screen_pdf(pdfbuild.decoy_tokens_pdf())
    for kw in ("/JS", "/AA", "/OpenAction", "/Launch"):
        assert r["pdfid"]["counts"][kw]["count"] == 1
    assert r["structure"]["hits"] == []
    assert r["lane"] == LANE_GREEN, r["reasons"]
    ev = r["green_evidence"]
    assert ev is not None
    assert len(ev["tokens"]) == 4
    assert all(t["inside_stream_of"] == "4 0" for t in ev["tokens"])


# --- other ways active content can be present --------------------------------

def test_hex_obfuscated_key_is_amber():
    r = screen_pdf(pdfbuild.hex_obfuscated_pdf())
    assert r["pdfid"]["counts"]["/OpenAction"]["hexcode_count"] == 1
    assert r["lane"] == LANE_AMBER
    assert len(_hits(r, "/OpenAction")) == 1


def test_key_hidden_in_compressed_object_stream_is_amber():
    r = screen_pdf(pdfbuild.objstm_hidden_pdf())
    # pdfid cannot see inside the compressed object stream ...
    assert r["pdfid"]["counts"]["/OpenAction"]["count"] == 0
    # ... the parsed check can.
    assert r["lane"] == LANE_AMBER
    hits = _hits(r, "/OpenAction")
    assert len(hits) == 1 and hits[0]["source"].startswith("objstm")


def test_orphan_object_not_in_xref_is_parsed_and_amber():
    r = screen_pdf(pdfbuild.orphan_pdf())
    assert r["structure"]["objects"]["orphans"] == 1
    hits = _hits(r, "/AA")
    assert len(hits) == 1 and hits[0]["source"].startswith("orphan@")
    assert hits[0]["context"] == "unreferenced"
    assert r["lane"] == LANE_AMBER


def test_annotation_additional_action_reports_object_path():
    r = screen_pdf(pdfbuild.annotation_aa_pdf())
    assert r["lane"] == LANE_AMBER
    hits = _hits(r, "/AA")
    assert len(hits) == 1
    assert hits[0]["context"] == "annotation"
    assert hits[0]["logical_path"] == "trailer/Root/Pages/Kids[0]/Annots[0]"


def test_encrypted_pdf_is_amber():
    r = screen_pdf(pdfbuild.encrypted_pdf())
    assert r["lane"] == LANE_AMBER
    assert any("encrypt" in reason.lower() for reason in r["reasons"])


def test_parser_timeout_is_amber():
    r = screen_pdf(pdfbuild.clean_pdf(), parse_deadline_s=0.001)
    assert r["lane"] == LANE_AMBER
    assert any("timeout" in reason for reason in r["reasons"])


def test_pdfid_timeout_is_amber():
    r = screen_pdf(pdfbuild.clean_pdf(), pdfid_deadline_s=0.001)
    assert r["lane"] == LANE_AMBER
    assert any("pdfid failed: timeout" in reason for reason in r["reasons"])


def test_not_a_pdf_is_amber():
    r = screen_pdf(b"this is not a pdf at all\n")
    assert r["lane"] == LANE_AMBER


# --- locator agrees with pdfid, including its tokenizer quirks ---------------

@pytest.mark.parametrize("payload", [
    b"/JS /JSX /js //AA /AA1 a/AA",
    b"/J#53 /#4A#53 /Open#41ction /Launch#20 /JavaScript",
    b"/X#JS /AA#zz /AA#4 /EmbeddedFile /EmbeddedFiles",
    b"/OpenAction/OpenAction/JS(/JS)<</AA/AA>>",
])
def test_locator_matches_pdfid_counts(payload):
    data = b"%PDF-1.7\n" + payload + b"\n%%EOF\n"
    p = run_pdfid(data, "t.pdf")
    assert p["ok"], p["error"]
    tokens = locate_name_tokens(data)
    for kw in SCREEN_KEYWORDS:
        assert sum(1 for t in tokens if t["name"] == kw) == p["counts"][kw]["count"], kw


# --- decision table ------------------------------------------------------------

def _ok_pdfid(counts=None):
    c = {kw: {"count": 0, "hexcode_count": 0} for kw in SCREEN_KEYWORDS}
    for k, v in (counts or {}).items():
        c[k]["count"] = v
    return {"ok": True, "error": None, "counts": c}


def _ok_struct(**over):
    s = {"ok": True, "error": None, "encrypted": False, "parser_messages": [],
         "parser_message_count": 0, "objects": {"unreadable": []}, "hits": [],
         "token_counts": {kw: 0 for kw in SCREEN_KEYWORDS}, "tokens_outside_streams": 0}
    s.update(over)
    return s


def test_decide_green_when_everything_clean():
    assert decide_lane(_ok_pdfid(), _ok_struct()) == (LANE_GREEN, [])


@pytest.mark.parametrize("pdfid_res,struct_res", [
    ({"ok": False, "error": "x", "counts": {}}, _ok_struct()),
    (_ok_pdfid(), _ok_struct(ok=False, error="boom")),
    (_ok_pdfid(), _ok_struct(parser_message_count=1, parser_messages=["WARNING x"])),
    (_ok_pdfid(), _ok_struct(objects={"unreadable": [{"object": "7 0"}]})),
    (_ok_pdfid(), _ok_struct(encrypted=True)),
    (_ok_pdfid({"/JS": 1}), _ok_struct()),                       # count mismatch
    (_ok_pdfid({"/JS": 1}), _ok_struct(token_counts={**{kw: 0 for kw in SCREEN_KEYWORDS}, "/JS": 1},
                                       tokens_outside_streams=1)),  # unexplained token
])
def test_decide_amber_cases(pdfid_res, struct_res):
    lane, reasons = decide_lane(pdfid_res, struct_res)
    assert lane == LANE_AMBER and reasons


# --- isolation: a dying worker is noticed at once, not at the deadline -------

def _die_hard():
    import os
    os._exit(3)


def test_crashed_worker_reported_immediately():
    import time
    from ticketgate.pdf_screen import run_isolated
    t0 = time.monotonic()
    status, payload = run_isolated(_die_hard, (), 60.0)
    assert status == "crashed", payload
    assert time.monotonic() - t0 < 15
