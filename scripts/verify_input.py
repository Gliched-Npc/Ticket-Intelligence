#!/usr/bin/env python3
"""Verify a test email and its PDF attachment against clamd and pdfid.

Steps:
  1. SHA-256 (and size) of the .eml must match the expected value.
  2. Extract the PDF attachment in memory with the standard `email` library
     and check its size and SHA-256.
  3. Send an EICAR test string, built in memory, to clamd and confirm detection.
  4. Stream the extracted PDF to clamd: verdict, scanner version, limit alerts.
  5. Door scan: stream the whole .eml to clamd under one overall deadline
     and print a receipt (duration, scanner version, signature date, limits).
  6. Run pdfid on the extracted PDF (in memory) and assign a lane:
     GREEN only if /JS, /JavaScript, /OpenAction, /AA, /Launch and
     /EmbeddedFile are all zero and pdfid ran without error; else AMBER.

The .eml is opened read-only and nothing is written to disk.

Fail closed: a scanner that is unreachable, times out, misses the deadline,
reports an error or a limit alert, or answers something unrecognised gives
NOT_ADMITTED, never CLEAN.

Configuration: SCAN_DEADLINE_SECONDS (default 600) is read from the process
environment first, then from the .env file (--env-file).

Needs pdfid (see requirements.txt) for step 6; everything else is standard
library. Exit code 0 only if every check passes.
"""

from __future__ import annotations

import argparse
import datetime as dt
import email
import email.policy
import hashlib
import json
import os
import re
import socket
import struct
import sys
import time
from dataclasses import dataclass
from typing import Iterable, Iterator

CHUNK = 1024 * 1024  # bytes per INSTREAM chunk / hash read
DEFAULT_SCAN_DEADLINE_SECONDS = 600.0
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# Configuration (.env)
# ---------------------------------------------------------------------------


def load_dotenv(path: str) -> dict[str, str]:
    """Minimal KEY=VALUE parser. Missing file -> empty dict."""
    values: dict[str, str] = {}
    if not os.path.isfile(path):
        return values
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            values[key] = val
    return values


def resolve_setting(name: str, dotenv: dict[str, str], default: str) -> tuple[str, str]:
    """Return (value, source). Process env wins over .env, .env over default."""
    if name in os.environ:
        return os.environ[name], "environment"
    if name in dotenv:
        return dotenv[name], ".env"
    return default, "default"


def parse_deadline(raw: str) -> float:
    value = float(raw)
    if not (value > 0) or value != value or value == float("inf"):
        raise ValueError(f"SCAN_DEADLINE_SECONDS must be a positive finite number, got {raw!r}")
    return value


# ---------------------------------------------------------------------------
# Declared clamd limits (from the clamd.conf we mount into the container)
# ---------------------------------------------------------------------------

LIMIT_KEYS = (
    "StreamMaxLength", "MaxFileSize", "MaxScanSize", "PCREMaxFileSize",
    "MaxScanTime", "AlertExceedsMax",
)
_SIZE_RE = re.compile(r"^(\d+)([KkMm]?)$")


def _size_to_bytes(text: str) -> int | None:
    m = _SIZE_RE.match(text)
    if not m:
        return None
    mult = {"": 1, "k": 1024, "m": 1024 * 1024}[m.group(2).lower()]
    return int(m.group(1)) * mult


def read_declared_limits(conf_path: str) -> dict:
    """Parse limit settings from clamd.conf.

    These are the values we *declare*. clamd does not report its effective
    limits over the socket, so this is not proof of what clamd loaded; the
    clamd startup log is (see README).
    """
    out: dict = {"source": conf_path, "readable": False, "values": {}}
    try:
        with open(conf_path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError as exc:
        out["error"] = repr(exc)
        return out
    out["readable"] = True
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or parts[0] not in LIMIT_KEYS:
            continue
        key, val = parts[0], parts[1].strip()
        entry: dict = {"raw": val}
        if key in ("StreamMaxLength", "MaxFileSize", "MaxScanSize", "PCREMaxFileSize"):
            entry["bytes"] = _size_to_bytes(val)
        elif key == "MaxScanTime":
            entry["milliseconds"] = int(val) if val.isdigit() else None
        out["values"][key] = entry
    return out


# ---------------------------------------------------------------------------
# clamd client (INSTREAM over TCP, null-terminated "z" commands)
# ---------------------------------------------------------------------------

VERDICT_CLEAN = "CLEAN"
VERDICT_INFECTED = "INFECTED"
VERDICT_NOT_ADMITTED = "NOT_ADMITTED"  # scanner error / limit / deadline / unknown

LIMIT_ALERT_PREFIX = "Heuristics.Limits.Exceeded"


@dataclass
class ScanResult:
    verdict: str          # one of the VERDICT_* constants
    admitted: bool        # True only for a clean, complete scan
    raw: str              # raw clamd reply (or error description)
    signature: str = ""   # detection name, if any
    limit_alert: bool = False
    bytes_sent: int = 0
    duration_s: float = 0.0
    deadline_hit: bool = False


class DeadlineExceeded(Exception):
    pass


class _Deadline:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.start = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.start

    def remaining(self) -> float:
        left = self.seconds - self.elapsed()
        if left <= 0:
            raise DeadlineExceeded(f"overall deadline of {self.seconds:g}s exceeded")
        return left


def _recv_reply(sock: socket.socket, deadline: _Deadline | None = None) -> str:
    buf = bytearray()
    while True:
        if deadline is not None:
            sock.settimeout(deadline.remaining())
        part = sock.recv(4096)
        if not part:
            break
        buf.extend(part)
        if buf.endswith(b"\0"):
            break
    return buf.rstrip(b"\0").decode("utf-8", errors="replace").strip()


def clamd_version(host: str, port: int, timeout: float) -> str:
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall(b"zVERSION\0")
        return _recv_reply(sock)


def parse_clamd_version(raw: str) -> dict:
    """'ClamAV 1.4.7/28207/Thu Dec 10 06:26:00 2026' -> parts."""
    out = {"raw": raw, "engine": None, "engine_version": None,
           "signature_db_version": None, "signature_date": None}
    pieces = raw.split("/", 2)
    if pieces and pieces[0].startswith("ClamAV "):
        out["engine"] = "ClamAV"
        out["engine_version"] = pieces[0][len("ClamAV "):].strip()
    if len(pieces) == 3:
        out["signature_db_version"] = pieces[1].strip()
        out["signature_date"] = pieces[2].strip()
    return out


def clamd_scan_chunks(chunks: Iterable[bytes], host: str, port: int,
                      deadline_s: float) -> ScanResult:
    """Stream chunks to clamd with INSTREAM under one overall deadline.

    Every socket operation (connect, each send, each receive) gets only the
    time left before the deadline. Any failure gives NOT_ADMITTED.
    """
    dl = _Deadline(deadline_s)
    sent = 0

    def fail(msg: str, reason: str = "", deadline_hit: bool = False) -> ScanResult:
        res = interpret_reply(reason) if reason else ScanResult(VERDICT_NOT_ADMITTED, False, "")
        res.verdict, res.admitted = VERDICT_NOT_ADMITTED, False
        res.raw = msg + (f"; clamd said: {reason}" if reason else "")
        res.bytes_sent, res.duration_s, res.deadline_hit = sent, dl.elapsed(), deadline_hit
        return res

    try:
        sock = socket.create_connection((host, port), timeout=dl.remaining())
    except DeadlineExceeded as exc:
        return fail(f"scanner error: {exc}", deadline_hit=True)
    except OSError as exc:  # refused, unreachable, connect timeout
        hit = isinstance(exc, TimeoutError) and dl.elapsed() >= dl.seconds - 0.05
        return fail(f"scanner error: {exc!r}", deadline_hit=hit)

    with sock:
        try:
            sock.settimeout(dl.remaining())
            sock.sendall(b"zINSTREAM\0")
            for chunk in chunks:
                for off in range(0, len(chunk), CHUNK):
                    piece = chunk[off:off + CHUNK]
                    sock.settimeout(dl.remaining())
                    sock.sendall(struct.pack(">I", len(piece)))
                    sock.sendall(piece)
                    sent += len(piece)
            sock.settimeout(dl.remaining())
            sock.sendall(struct.pack(">I", 0))
            reply = _recv_reply(sock, dl)
        except DeadlineExceeded as exc:
            return fail(f"scanner error: {exc}", deadline_hit=True)
        except OSError as send_exc:  # includes socket.timeout
            # Socket timeouts are set to the time remaining, so a timeout at
            # or past the deadline is the deadline, not a scanner fault.
            if isinstance(send_exc, TimeoutError) and dl.elapsed() >= dl.seconds - 0.05:
                return fail(f"scanner error: overall deadline of {dl.seconds:g}s exceeded "
                            f"({send_exc!r})", deadline_hit=True)
            # clamd may have rejected the stream (e.g. StreamMaxLength) and
            # closed early; try briefly to read its reason. Either way: not admitted.
            reason = ""
            try:
                sock.settimeout(min(2.0, max(0.1, dl.seconds - dl.elapsed())))
                reason = _recv_reply(sock)
            except OSError:
                pass
            return fail(f"scanner error: {send_exc!r}", reason)

    res = interpret_reply(reply)
    res.bytes_sent, res.duration_s = sent, dl.elapsed()
    return res


def clamd_scan_bytes(data: bytes, host: str, port: int, timeout: float) -> ScanResult:
    return clamd_scan_chunks([memoryview(data)], host, port, timeout)


def interpret_reply(reply: str) -> ScanResult:
    """Map a clamd INSTREAM reply to a verdict. Unknown replies fail closed."""
    if reply == "stream: OK":
        return ScanResult(VERDICT_CLEAN, True, reply)
    if reply.startswith("stream: ") and reply.endswith(" FOUND"):
        sig = reply[len("stream: "):-len(" FOUND")].strip()
        is_limit = sig.startswith(LIMIT_ALERT_PREFIX)
        verdict = VERDICT_NOT_ADMITTED if is_limit else VERDICT_INFECTED
        return ScanResult(verdict, False, reply, signature=sig, limit_alert=is_limit)
    # "INSTREAM size limit exceeded. ERROR", empty reply, anything else.
    return ScanResult(VERDICT_NOT_ADMITTED, False, reply or "empty reply from scanner",
                      limit_alert="limit" in reply.lower())


# ---------------------------------------------------------------------------
# Door scan: whole .eml, with receipt
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def door_scan(path: str, host: str, port: int, deadline_s: float,
              deadline_source: str, declared_limits: dict) -> dict:
    """Stream the file at `path` to clamd and return a receipt dict.

    The SHA-256 in the receipt is computed over exactly the bytes sent.
    """
    receipt: dict = {
        "kind": "door_scan",
        "object": {"path": path, "size_bytes": None, "sha256": None},
        "scanner": None,
        "limits": {
            "deadline_seconds": deadline_s,
            "deadline_source": deadline_source,
            "clamd_declared": declared_limits,
        },
        "started_at_utc": _utc_now(),
        "finished_at_utc": None,
        "duration_seconds": None,
        "bytes_sent": 0,
        "clamd_reply": None,
        "signature": None,
        "limit_alert": False,
        "deadline_hit": False,
        "verdict": VERDICT_NOT_ADMITTED,
        "admitted": False,
        "reasons": [],
    }
    reasons = receipt["reasons"]

    try:
        size = os.path.getsize(path)
        receipt["object"]["size_bytes"] = size
    except OSError as exc:
        reasons.append(f"cannot stat input: {exc!r}")
        receipt["finished_at_utc"] = _utc_now()
        return receipt

    # Scanner identity first: without it the receipt cannot say what scanned.
    try:
        receipt["scanner"] = parse_clamd_version(clamd_version(host, port, min(30.0, deadline_s)))
    except OSError as exc:
        reasons.append(f"scanner version unavailable: {exc!r}")
        receipt["finished_at_utc"] = _utc_now()
        return receipt

    # Refuse up front if the file is larger than the declared stream limit.
    values = declared_limits["values"] if "values" in declared_limits else {}
    if "StreamMaxLength" in values and values["StreamMaxLength"]["bytes"] is not None:
        if size > values["StreamMaxLength"]["bytes"]:
            receipt["limit_alert"] = True
            reasons.append(f"size {size} exceeds declared StreamMaxLength "
                           f"{values['StreamMaxLength']['bytes']}; not sent")
            receipt["finished_at_utc"] = _utc_now()
            return receipt

    hasher = hashlib.sha256()

    def chunks() -> Iterator[bytes]:
        with open(path, "rb") as fh:  # read-only
            while True:
                block = fh.read(CHUNK)
                if not block:
                    return
                hasher.update(block)
                yield block

    res = clamd_scan_chunks(chunks(), host, port, deadline_s)

    receipt["finished_at_utc"] = _utc_now()
    receipt["duration_seconds"] = round(res.duration_s, 3)
    receipt["bytes_sent"] = res.bytes_sent
    receipt["clamd_reply"] = res.raw
    receipt["signature"] = res.signature or None
    receipt["limit_alert"] = res.limit_alert
    receipt["deadline_hit"] = res.deadline_hit
    if res.bytes_sent == size:
        receipt["object"]["sha256"] = hasher.hexdigest()
    else:
        reasons.append(f"only {res.bytes_sent} of {size} bytes sent")

    # Signature DB must not change between identity check and verdict.
    try:
        after = parse_clamd_version(clamd_version(host, port, 30.0))
        if after["raw"] != receipt["scanner"]["raw"]:
            reasons.append(f"scanner version changed during scan: now {after['raw']}")
    except OSError as exc:
        reasons.append(f"scanner version re-check failed: {exc!r}")

    if res.verdict == VERDICT_INFECTED:
        reasons.append(f"malware detected: {res.signature}")
    elif res.limit_alert:
        reasons.append(f"limit alert: {res.signature or res.raw}")
    elif res.deadline_hit:
        reasons.append("deadline exceeded")
    elif not res.admitted:
        reasons.append(f"scanner did not return a clean verdict: {res.raw}")

    if res.admitted and not reasons:
        receipt["verdict"] = VERDICT_CLEAN
        receipt["admitted"] = True
    else:
        receipt["verdict"] = VERDICT_INFECTED if res.verdict == VERDICT_INFECTED else VERDICT_NOT_ADMITTED
        receipt["admitted"] = False
    return receipt


# ---------------------------------------------------------------------------
# pdfid lane
# ---------------------------------------------------------------------------

LANE_GREEN = "GREEN"
LANE_AMBER = "AMBER"
LANE_KEYWORDS = ("/JS", "/JavaScript", "/OpenAction", "/AA", "/Launch", "/EmbeddedFile")
INFO_KEYWORDS = ("/Page", "/Encrypt", "/ObjStm", "/AcroForm", "/XFA", "/RichMedia",
                 "/JBIG2Decode", "obj", "stream")


def pdfid_lane(pdf_bytes: bytes, name: str) -> dict:
    """Run pdfid in memory. GREEN only if it ran cleanly and all lane keywords are 0."""
    result: dict = {"tool": "pdfid", "tool_version": None, "package_version": None,
                    "ok": False, "error": None, "is_pdf": None, "header": None,
                    "lane_keywords": {}, "info_keywords": {}, "lane": LANE_AMBER,
                    "reasons": []}
    try:
        from importlib.metadata import version as pkg_version
        import pdfid.pdfid as pdfid_mod
    except ImportError as exc:
        result["error"] = f"pdfid not installed: {exc!r}"
        result["reasons"].append("pdfid unavailable; lane cannot be GREEN")
        return result
    result["tool_version"] = pdfid_mod.__version__
    result["package_version"] = pkg_version("pdfid")

    try:
        xml_doc = pdfid_mod.PDFiD(name, filebuffer=pdf_bytes)
    except Exception as exc:  # pdfid is third-party; any crash fails closed
        result["error"] = repr(exc)
        result["reasons"].append("pdfid crashed; lane cannot be GREEN")
        return result

    root = xml_doc.documentElement
    if root.getAttribute("ErrorOccured") != "False":
        result["error"] = root.getAttribute("ErrorMessage") or "pdfid reported an error"
        result["reasons"].append("pdfid reported an error; lane cannot be GREEN")
        return result
    result["is_pdf"] = root.getAttribute("IsPDF") == "True"
    result["header"] = root.getAttribute("Header")

    counts: dict[str, dict[str, int]] = {}
    for node in xml_doc.getElementsByTagName("Keyword"):
        counts[node.getAttribute("Name")] = {
            "count": int(node.getAttribute("Count")),
            "hexcode_count": int(node.getAttribute("HexcodeCount")),
        }

    for kw in LANE_KEYWORDS:
        if kw not in counts:
            result["reasons"].append(f"pdfid did not report {kw}; lane cannot be GREEN")
            result["lane_keywords"][kw] = None
            continue
        result["lane_keywords"][kw] = counts[kw]
        if counts[kw]["count"] != 0:
            result["reasons"].append(f"{kw} count {counts[kw]['count']}")
    for kw in INFO_KEYWORDS:
        if kw in counts:
            result["info_keywords"][kw] = counts[kw]

    if not result["is_pdf"]:
        result["reasons"].append("pdfid did not recognise a PDF header")

    result["ok"] = True
    result["lane"] = LANE_GREEN if not result["reasons"] else LANE_AMBER
    return result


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


def build_eicar() -> bytes:
    # Assembled at runtime so the full signature never appears in this source
    # file (or anywhere on disk) and host antivirus leaves the script alone.
    parts = [
        "X5O!P%@AP[4\\PZX54(P^)7CC)7}$",
        "EICAR-STANDARD-",
        "ANTIVIRUS-TEST-",
        "FILE!$H+H*",
    ]
    return "".join(parts).encode("ascii")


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
    try:
        deadline_s = parse_deadline(raw_deadline)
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

    # 6. pdfid lane ----------------------------------------------------------
    print("6. pdfid on extracted PDF (in memory)")
    if pdf_bytes:
        lane = pdfid_lane(pdf_bytes, pdf_name or "attachment.pdf")
        print(f"         pdfid       : {lane['tool_version']} (package {lane['package_version']})")
        if lane["error"]:
            print(f"         error       : {lane['error']}")
        print(f"         header      : {lane['header']}")
        for kw in LANE_KEYWORDS:
            c = lane["lane_keywords"][kw] if kw in lane["lane_keywords"] else None
            shown = "n/a" if c is None else f"{c['count']}" + (
                f" ({c['hexcode_count']} hex-obfuscated)" if c["hexcode_count"] else "")
            print(f"         {kw:<13}: {shown}")
        print("         info        : " + ", ".join(
            f"{k} {v['count']}" for k, v in lane["info_keywords"].items()))
        print(f"         lane        : {lane['lane']}"
              + (f"  ({'; '.join(lane['reasons'])})" if lane["reasons"] else ""))
        rep.check("pdfid ran without error", lane["ok"], lane["error"] or "")
        # An AMBER lane is a routing outcome, not a failed check.
    else:
        rep.check("pdfid", False, "no PDF to analyse")

    print()
    print("RESULT:", "ALL CHECKS PASSED" if rep.failures == 0
          else f"{rep.failures} CHECK(S) FAILED")
    return 0 if rep.failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
