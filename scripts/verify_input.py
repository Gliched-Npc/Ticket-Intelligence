#!/usr/bin/env python3
"""Verify a test email and its PDF attachment against clamd, pdfid and pypdf.

Steps:
  1. SHA-256 (and size) of the .eml must match the expected value.
  2. Extract the PDF attachment in memory with the standard `email` library
     and check its size and SHA-256.
  3. Send an EICAR test string, built in memory, to clamd and confirm detection.
  4. Stream the extracted PDF to clamd: verdict, scanner version, limit alerts.
  5. Door scan: stream the whole .eml to clamd under one overall deadline
     and print a receipt (duration, scanner version, signature date, limits).
  6. Two-step active-content screen of the PDF (ticketgate.pdf_screen):
     pdfid raw tokens, then a pypdf parse of every object. GREEN or AMBER,
     with object paths for parsed hits and evidence for a GREEN result.

The .eml is opened read-only and nothing is written to disk.

Fail closed: a scanner that is unreachable, times out, misses the deadline,
reports an error or a limit alert, or answers something unrecognised gives
NOT_ADMITTED, never CLEAN.

Configuration (process environment first, then .env, then default):
  SCAN_DEADLINE_SECONDS       door scan deadline         (default 600)
  PDFID_DEADLINE_SECONDS      pdfid step deadline        (default 300)
  PDF_PARSE_DEADLINE_SECONDS  pypdf structural deadline  (default 120)

Exit code 0 only if every check passes. An AMBER lane is a routing outcome,
not a failed check.
"""

from __future__ import annotations

import argparse
import email
import email.policy
import hashlib
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)  # our own package; works under python -I

from ticketgate.clamd import (  # noqa: E402
    CHUNK,
    VERDICT_INFECTED,
    ScanResult,
    build_eicar,
    clamd_scan_bytes,
    clamd_version,
)
from ticketgate.config import load_dotenv, parse_deadline, resolve_setting  # noqa: E402
from ticketgate.door import door_scan, read_declared_limits  # noqa: E402
from ticketgate.pdf_screen import (  # noqa: E402
    DEFAULT_PARSE_DEADLINE_SECONDS,
    DEFAULT_PDFID_DEADLINE_SECONDS,
    SCREEN_KEYWORDS,
    screen_pdf,
)

DEFAULT_SCAN_DEADLINE_SECONDS = 600.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def sha256_file(path: str) -> tuple[int, str]:
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:  # read-only
        while True:
            block = fh.read(CHUNK)
            if not block:
                break
            size += len(block)
            h.update(block)
    return size, h.hexdigest()


def extract_pdfs(path: str) -> list[tuple[str, bytes]]:
    """Return (filename, decoded bytes) for every PDF part in the message."""
    with open(path, "rb") as fh:  # read-only
        msg = email.message_from_binary_file(fh, policy=email.policy.default)
    found = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename() or ""
        ctype = part.get_content_type()
        if ctype == "application/pdf" or filename.lower().endswith(".pdf"):
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            found.append((filename, payload))
    return found

class Report:
    def __init__(self) -> None:
        self.failures = 0

    def check(self, label: str, ok: bool, detail: str = "") -> bool:
        status = "PASS" if ok else "FAIL"
        if not ok:
            self.failures += 1
        print(f"  [{status}] {label}" + (f": {detail}" if detail else ""))
        return ok


def print_scan(res: ScanResult) -> None:
    print(f"         verdict     : {res.verdict}")
    print(f"         admitted    : {res.admitted}")
    print(f"         clamd reply : {res.raw}")
    if res.signature:
        print(f"         signature   : {res.signature}")
    print(f"         limit alert : {'YES' if res.limit_alert else 'none'}")
    print(f"         duration    : {res.duration_s:.1f} s")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--eml", required=True, help="path to the .eml (opened read-only)")
    ap.add_argument("--eml-sha256", required=True)
    ap.add_argument("--eml-size", type=int, default=None)
    ap.add_argument("--pdf-sha256", required=True)
    ap.add_argument("--pdf-size", type=int, required=True)
    ap.add_argument("--clamd-host", default="127.0.0.1")
    ap.add_argument("--clamd-port", type=int, default=3310)
    ap.add_argument("--timeout", type=float, default=300.0,
                    help="overall deadline in seconds for the EICAR and PDF scans")
    ap.add_argument("--env-file", default=os.path.join(PROJECT_ROOT, ".env"))
    ap.add_argument("--clamd-conf", default=os.path.join(PROJECT_ROOT, "config", "clamav", "clamd.conf"))
    args = ap.parse_args()

    dotenv = load_dotenv(args.env_file)
    raw_deadline, deadline_source = resolve_setting(
        "SCAN_DEADLINE_SECONDS", dotenv, str(DEFAULT_SCAN_DEADLINE_SECONDS))
    raw_pdfid, _ = resolve_setting(
        "PDFID_DEADLINE_SECONDS", dotenv, str(DEFAULT_PDFID_DEADLINE_SECONDS))
    raw_parse, _ = resolve_setting(
        "PDF_PARSE_DEADLINE_SECONDS", dotenv, str(DEFAULT_PARSE_DEADLINE_SECONDS))
    try:
        deadline_s = parse_deadline(raw_deadline, "SCAN_DEADLINE_SECONDS")
        pdfid_s = parse_deadline(raw_pdfid, "PDFID_DEADLINE_SECONDS")
        parse_s = parse_deadline(raw_parse, "PDF_PARSE_DEADLINE_SECONDS")
    except ValueError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    rep = Report()

    # 1. Email hash ----------------------------------------------------------
    print("1. Email integrity")
    try:
        eml_size, eml_sha = sha256_file(args.eml)
    except OSError as exc:
        rep.check("read .eml", False, repr(exc))
        return 1
    print(f"         path   : {args.eml}")
    print(f"         size   : {eml_size:,} bytes")
    print(f"         sha256 : {eml_sha}")
    rep.check("SHA-256 matches expected", eml_sha == args.eml_sha256.lower())
    if args.eml_size is not None:
        rep.check("size matches expected", eml_size == args.eml_size,
                  f"{eml_size:,} vs {args.eml_size:,}")

    # 2. PDF extraction ------------------------------------------------------
    print("2. PDF attachment (extracted in memory)")
    pdfs = extract_pdfs(args.eml)
    rep.check("exactly one PDF attachment", len(pdfs) == 1, f"found {len(pdfs)}")
    pdf_bytes = b""
    pdf_name = ""
    if pdfs:
        pdf_name, pdf_bytes = pdfs[0]
        pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
        print(f"         filename : {pdf_name!r}")
        print(f"         size     : {len(pdf_bytes):,} bytes")
        print(f"         sha256   : {pdf_sha}")
        print(f"         magic    : {pdf_bytes[:8]!r}")
        rep.check("starts with %PDF-", pdf_bytes.startswith(b"%PDF-"))
        rep.check("size matches expected", len(pdf_bytes) == args.pdf_size,
                  f"{len(pdf_bytes):,} vs {args.pdf_size:,}")
        rep.check("SHA-256 matches expected", pdf_sha == args.pdf_sha256.lower())

    # Scanner version --------------------------------------------------------
    print("   Scanner")
    try:
        version = clamd_version(args.clamd_host, args.clamd_port, 30.0)
        rep.check("clamd reachable", bool(version), version)
    except OSError as exc:
        version = ""
        rep.check("clamd reachable", False, repr(exc))

    # 3. EICAR ---------------------------------------------------------------
    print("3. EICAR test (in memory)")
    eicar = clamd_scan_bytes(build_eicar(), args.clamd_host, args.clamd_port, args.timeout)
    print_scan(eicar)
    rep.check("EICAR detected", eicar.verdict == VERDICT_INFECTED and "Eicar" in eicar.signature)

    # 4. Real PDF ------------------------------------------------------------
    print("4. Extracted PDF scan")
    if pdf_bytes:
        res = clamd_scan_bytes(pdf_bytes, args.clamd_host, args.clamd_port, args.timeout)
        print(f"         scanner     : {version or 'unknown'}")
        print(f"         bytes sent  : {res.bytes_sent:,}")
        print_scan(res)
        rep.check("PDF admitted (clean, complete scan)", res.admitted, res.verdict)
    else:
        rep.check("PDF scan", False, "no PDF to scan")

    # 5. Door scan of the whole .eml ----------------------------------------
    print(f"5. Door scan (whole .eml, deadline {deadline_s:g}s from {deadline_source})")
    declared = read_declared_limits(args.clamd_conf)
    receipt = door_scan(args.eml, args.clamd_host, args.clamd_port,
                        deadline_s, deadline_source, declared)
    print("   receipt =")
    print("   " + json.dumps(receipt, indent=2).replace("\n", "\n   "))
    rep.check("door scan admitted", receipt["admitted"], receipt["verdict"])
    rep.check("receipt hash matches .eml", receipt["object"]["sha256"] == eml_sha)


    # 6. Two-step active-content screen --------------------------------------
    print(f"6. PDF active-content screen (pdfid deadline {pdfid_s:g}s, "
          f"parse deadline {parse_s:g}s)")
    if pdf_bytes:
        scr = screen_pdf(pdf_bytes, pdf_name or "attachment.pdf",
                         pdfid_deadline_s=pdfid_s, parse_deadline_s=parse_s)
        p, s = scr["pdfid"], scr["structure"]
        print(f"         pdfid       : ok={p['ok']} error={p['error']}")
        for kw in SCREEN_KEYWORDS:
            pc = p["counts"][kw]["count"] if kw in p["counts"] else "n/a"
            lc = s["token_counts"][kw] if kw in s["token_counts"] else "n/a"
            print(f"         {kw:<13}: pdfid {pc}, located {lc}")
        objs = s["objects"]
        print(f"         pypdf       : ok={s['ok']} error={s['error']} "
              f"parser messages={s['parser_message_count']}")
        if "xref_entries" in objs:
            print(f"         objects     : {objs['xref_entries']} xref, "
                  f"{objs['object_stream_entries']} in object streams, {objs['orphans']} orphans, "
                  f"{len(objs['unreadable'])} unreadable")
        print(f"         parsed hits : {len(s['hits'])}")
        for h in s["hits"]:
            print(f"           {h['role']} {h['name']} obj {h['object']} {h['key_path']} "
                  f"({h['context']}, {h['logical_path'] or h['source']})")
        print(f"         lane        : {scr['lane']}")
        for r in scr["reasons"]:
            print(f"           reason: {r}")
        if scr["green_evidence"] is not None:
            print("   green evidence =")
            print("   " + json.dumps(scr["green_evidence"], indent=2).replace("\n", "\n   "))
        rep.check("pdfid ran", p["ok"], p["error"] or "")
        rep.check("structural check ran", s["ok"], s["error"] or "")
    else:
        rep.check("PDF screen", False, "no PDF to analyse")

    print()
    print("RESULT:", "ALL CHECKS PASSED" if rep.failures == 0
          else f"{rep.failures} CHECK(S) FAILED")
    return 0 if rep.failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
