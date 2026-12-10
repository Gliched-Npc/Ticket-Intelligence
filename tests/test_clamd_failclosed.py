"""Fail-closed behaviour of the clamd client and door scan.

A fake clamd in a background thread speaks the real protocol (zVERSION,
zINSTREAM with 4-byte big-endian chunk lengths) and acts out each failure.
No real scanner is used except in the opt-in `clamd` tests.
"""

from __future__ import annotations

import os
import socket
import struct
import threading
import time

import pytest

from ticketgate.clamd import (
    VERDICT_CLEAN,
    VERDICT_INFECTED,
    VERDICT_NOT_ADMITTED,
    build_eicar,
    clamd_scan_bytes,
    interpret_reply,
)
from ticketgate.door import door_scan, read_declared_limits

FAKE_VERSION = "ClamAV 0.0.0-fake/1/Thu Jan  1 00:00:00 2026"


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        part = conn.recv(n - len(buf))
        if not part:
            raise ConnectionError("peer closed")
        buf.extend(part)
    return bytes(buf)


def _recv_command(conn: socket.socket) -> bytes:
    buf = bytearray()
    while not buf.endswith(b"\0"):
        part = conn.recv(1)
        if not part:
            raise ConnectionError("peer closed")
        buf.extend(part)
    return bytes(buf)


class FakeClamd:
    """behaviour: ok | never_reply | no_read | size_limit | limit_found | garbage"""

    def __init__(self, behaviour: str, size_limit: int = 2 * 1024 * 1024,
                 versions: list[str] | None = None) -> None:
        self.behaviour = behaviour
        self.size_limit = size_limit
        self.versions = list(versions or [FAKE_VERSION])
        self.version_calls = 0
        self.stop = threading.Event()
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.srv.settimeout(0.2)
        self.port = self.srv.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = self.srv.accept()
            except OSError:
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _version(self) -> str:
        v = self.versions[min(self.version_calls, len(self.versions) - 1)]
        self.version_calls += 1
        return v

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            try:
                cmd = _recv_command(conn)
                if cmd == b"zVERSION\0":
                    conn.sendall(self._version().encode() + b"\0")
                    return
                if cmd != b"zINSTREAM\0":
                    return
                if self.behaviour == "no_read":
                    self.stop.wait(30)          # never read: client's sends block
                    return
                received = 0
                while True:
                    (n,) = struct.unpack(">I", _recv_exact(conn, 4))
                    if n == 0:
                        break
                    _recv_exact(conn, n)
                    received += n
                    if self.behaviour == "size_limit" and received > self.size_limit:
                        conn.sendall(b"INSTREAM size limit exceeded. ERROR\0")
                        return                   # close with unread data, like clamd
                if self.behaviour == "ok":
                    conn.sendall(b"stream: OK\0")
                elif self.behaviour == "limit_found":
                    conn.sendall(b"stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\0")
                elif self.behaviour == "garbage":
                    conn.sendall(b"weird\0")
                elif self.behaviour == "never_reply":
                    self.stop.wait(30)
            except (OSError, ConnectionError):
                return

    def close(self) -> None:
        self.stop.set()
        self.srv.close()


@pytest.fixture
def fake():
    servers: list[FakeClamd] = []

    def make(behaviour: str, **kw) -> FakeClamd:
        s = FakeClamd(behaviour, **kw)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PAYLOAD = b"%PDF-1.4\n" + b"A" * (8 * 1024 * 1024)   # 8 MB synthetic, never written to disk


# --- sanity: the fake really can say CLEAN ------------------------------------

def test_fake_clean_is_admitted(fake):
    s = fake("ok")
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 10)
    assert (r.verdict, r.admitted) == (VERDICT_CLEAN, True)
    assert r.bytes_sent == len(PAYLOAD)


# --- the five fail-closed cases from Task 2 -----------------------------------

def test_unreachable_scanner_not_admitted():
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", _free_port(), 5)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)
    assert "scanner error" in r.raw


def test_timeout_waiting_for_verdict_not_admitted(fake):
    s = fake("never_reply")
    t0 = time.monotonic()
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 1.0)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)
    assert r.deadline_hit
    assert time.monotonic() - t0 < 5


def test_timeout_while_sending_not_admitted(fake):
    s = fake("no_read")
    big = b"\0" * (64 * 1024 * 1024)   # enough to fill socket buffers
    r = clamd_scan_bytes(big, "127.0.0.1", s.port, 1.0)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)
    assert r.bytes_sent < len(big)


def test_stream_size_limit_not_admitted(fake):
    s = fake("size_limit", size_limit=2 * 1024 * 1024)
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 10)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)
    assert r.bytes_sent < len(PAYLOAD) or "limit" in r.raw.lower()


def test_max_file_size_alert_not_admitted(fake):
    s = fake("limit_found")
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 10)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)
    assert r.limit_alert
    assert r.signature == "Heuristics.Limits.Exceeded.MaxFileSize"


def test_garbage_reply_not_admitted(fake):
    s = fake("garbage")
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 10)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)


@pytest.mark.parametrize("reply", [
    "", "stream: ok", "stream: OK extra", "OK", "stream: FOUND", "stream:  FOUND",
    "INSTREAM size limit exceeded. ERROR", "stream: Heuristics.Limits.Exceeded.MaxScanTime FOUND",
])
def test_interpret_reply_never_clean_for_odd_replies(reply):
    assert interpret_reply(reply).admitted is False


# --- door scan receipts ------------------------------------------------------

LIMITS = {"source": "test", "readable": True, "values": {}}


def _tmp_file(tmp_path, data: bytes) -> str:
    p = tmp_path / "in.eml"
    p.write_bytes(data)
    return str(p)


def test_door_scan_clean_receipt(fake, tmp_path):
    s = fake("ok")
    rc = door_scan(_tmp_file(tmp_path, PAYLOAD), "127.0.0.1", s.port, 10, "test", LIMITS)
    assert (rc["verdict"], rc["admitted"]) == (VERDICT_CLEAN, True)
    assert rc["scanner"]["raw"] == FAKE_VERSION
    assert rc["object"]["sha256"] is not None and rc["bytes_sent"] == len(PAYLOAD)


def test_door_scan_deadline_receipt(fake, tmp_path):
    s = fake("never_reply")
    rc = door_scan(_tmp_file(tmp_path, PAYLOAD), "127.0.0.1", s.port, 1.0, "test", LIMITS)
    assert (rc["verdict"], rc["admitted"], rc["deadline_hit"]) == (VERDICT_NOT_ADMITTED, False, True)


def test_door_scan_signature_change_mid_scan_not_admitted(fake, tmp_path):
    s = fake("ok", versions=[FAKE_VERSION, "ClamAV 0.0.0-fake/2/Fri Jan  2 00:00:00 2026"])
    rc = door_scan(_tmp_file(tmp_path, PAYLOAD), "127.0.0.1", s.port, 10, "test", LIMITS)
    assert rc["admitted"] is False
    assert any("version changed" in r for r in rc["reasons"])


def test_door_scan_refuses_file_over_declared_stream_limit(fake, tmp_path):
    s = fake("ok")
    limits = {"source": "test", "readable": True,
              "values": {"StreamMaxLength": {"raw": "1M", "bytes": 1024 * 1024}}}
    rc = door_scan(_tmp_file(tmp_path, PAYLOAD), "127.0.0.1", s.port, 10, "test", limits)
    assert rc["admitted"] is False and rc["bytes_sent"] == 0 and rc["limit_alert"]


def test_door_scan_unreachable_receipt(tmp_path):
    rc = door_scan(_tmp_file(tmp_path, PAYLOAD), "127.0.0.1", _free_port(), 5, "test", LIMITS)
    assert (rc["verdict"], rc["admitted"]) == (VERDICT_NOT_ADMITTED, False)


def test_declared_limits_parse_project_config():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = read_declared_limits(os.path.join(here, "config", "clamav", "clamd.conf"))
    assert d["readable"]
    for key in ("StreamMaxLength", "MaxFileSize", "MaxScanSize", "AlertExceedsMax"):
        assert key in d["values"]
    assert d["values"]["MaxScanSize"]["bytes"] >= d["values"]["MaxFileSize"]["bytes"]
    assert d["values"]["MaxScanSize"]["bytes"] >= d["values"]["StreamMaxLength"]["bytes"]


# --- opt-in: real clamd (tiny in-memory payloads only) ------------------------

@pytest.mark.clamd
def test_real_clamd_detects_eicar():
    r = clamd_scan_bytes(build_eicar(), "127.0.0.1", 3310, 30)
    assert r.verdict == VERDICT_INFECTED and "Eicar" in r.signature
