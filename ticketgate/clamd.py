"""clamd client: INSTREAM over TCP with "z" (null-terminated) commands.

Fail closed: only a reply of exactly "stream: OK" is CLEAN. Refused,
unreachable, timeout, deadline, dropped connection, limit alert or any
unrecognised reply is NOT_ADMITTED.
"""

from __future__ import annotations

import socket
import struct
import time
from dataclasses import dataclass
from typing import Iterable

CHUNK = 1024 * 1024  # bytes per INSTREAM chunk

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

