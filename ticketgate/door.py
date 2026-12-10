"""Door scan: stream a whole inbound file to clamd and produce a receipt."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
from typing import Iterator

from ticketgate.clamd import (
    CHUNK,
    VERDICT_CLEAN,
    VERDICT_INFECTED,
    VERDICT_NOT_ADMITTED,
    clamd_scan_chunks,
    clamd_version,
    parse_clamd_version,
)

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

