"""A fake clamd in a background thread, speaking the real protocol.

Behaviours:
  detect      CLEAN, unless the data contains EICAR (raw, or base64 as it
              appears inside an email part): then Eicar-Test-Signature FOUND
  ok          always CLEAN (still detects nothing; used for sanity checks)
  never_reply read everything, never answer
  no_read     accept the stream, never read it (client's sends block)
  size_limit  answer "INSTREAM size limit exceeded. ERROR" past size_limit
  limit_found Heuristics.Limits.Exceeded.MaxFileSize FOUND
  garbage     an unrecognised reply
"""

from __future__ import annotations

import base64
import socket
import struct
import threading

from ticketgate.clamd import build_eicar

FAKE_VERSION = "ClamAV 0.0.0-fake/1/Thu Jan  1 00:00:00 2026"
FAKE_SETTINGS = {
    "clamconf": {"StreamMaxLength": "209715200", "MaxFileSize": "209715200",
                 "MaxScanSize": "524288000", "MaxScanTime": "300000",
                 "AlertExceedsMax": "yes", "MaxRecursion": "17", "MaxFiles": "10000"},
    "startup_log": {"MaxScanTime": "300000", "MaxScanSize": "524288000",
                    "MaxFileSize": "209715200", "MaxRecursion": "17", "MaxFiles": "10000",
                    "AlertExceedsMax": "yes"},
}
FAKE_IMAGE = {"image_id": "sha256:" + "0" * 64, "repo_digests": ["fake/clamav@sha256:" + "0" * 64]}

_EICAR = build_eicar()
_EICAR_B64 = base64.b64encode(_EICAR)[:60]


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
    def __init__(self, behaviour: str = "detect", size_limit: int = 2 * 1024 * 1024,
                 versions: list[str] | None = None) -> None:
        self.behaviour = behaviour
        self.size_limit = size_limit
        self.versions = list(versions or [FAKE_VERSION])
        self.version_calls = 0
        self.scanned: list[bytes] = []     # every payload received, for assertions
        self.stop = threading.Event()
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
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
                    self.stop.wait(30)
                    return
                data = bytearray()
                while True:
                    (n,) = struct.unpack(">I", _recv_exact(conn, 4))
                    if n == 0:
                        break
                    data += _recv_exact(conn, n)
                    if self.behaviour == "size_limit" and len(data) > self.size_limit:
                        conn.sendall(b"INSTREAM size limit exceeded. ERROR\0")
                        return
                self.scanned.append(bytes(data))
                infected = _EICAR in data or _EICAR_B64 in data.replace(b"\r\n", b"").replace(b"\n", b"")
                if self.behaviour in ("detect", "ok"):
                    if infected and self.behaviour == "detect":
                        conn.sendall(b"stream: Eicar-Test-Signature FOUND\0")
                    else:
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
