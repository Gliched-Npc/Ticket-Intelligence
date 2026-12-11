"""In-memory holder of decoded part bytes that enforces "scan first".

Every read is logged. Bytes can be taken for scanning until a verdict is
recorded (a retried scan takes them again). After the verdict:
  * CLEAN: read_clean() returns the bytes (for screening stages only;
    later stages read through the database gate, ticketgate.store);
  * anything else: the bytes are dropped from memory at once and every
    later read raises Blocked. Nothing can bring them back.
"""

from __future__ import annotations

from ticketgate.clamd import VERDICT_CLEAN


class Blocked(Exception):
    """A read was refused because the part is not scanned CLEAN."""


class PartVault:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self._blobs: dict[str, bytes] = dict(blobs)
        self._verdict: dict[str, str] = {}
        self._scanned_out: set[str] = set()
        self.access_log: list[dict] = []

    def _log(self, part_id: str, purpose: str, allowed: bool, why: str = "") -> None:
        self.access_log.append({"part_id": part_id, "purpose": purpose,
                                "allowed": allowed, "why": why})

    def take_for_scan(self, part_id: str) -> bytes:
        if part_id in self._verdict:
            self._log(part_id, "scan", False, "verdict already recorded")
            raise Blocked(f"{part_id}: already has a verdict")
        if part_id not in self._blobs:
            self._log(part_id, "scan", False, "unknown part")
            raise Blocked(f"{part_id}: unknown part")
        self._scanned_out.add(part_id)
        self._log(part_id, "scan", True)
        return self._blobs[part_id]

    def record_verdict(self, part_id: str, verdict: str) -> None:
        if part_id in self._verdict:
            raise Blocked(f"{part_id}: verdict already recorded")
        self._verdict[part_id] = verdict
        if verdict != VERDICT_CLEAN and part_id in self._blobs:
            del self._blobs[part_id]          # quarantine: drop the bytes

    def verdict(self, part_id: str) -> str | None:
        return self._verdict[part_id] if part_id in self._verdict else None

    def read_clean(self, part_id: str, purpose: str) -> bytes:
        if part_id not in self._verdict:
            self._log(part_id, purpose, False, "not scanned")
            raise Blocked(f"{part_id}: not scanned yet")
        if self._verdict[part_id] != VERDICT_CLEAN:
            self._log(part_id, purpose, False, f"verdict {self._verdict[part_id]}")
            raise Blocked(f"{part_id}: verdict {self._verdict[part_id]}, quarantined")
        self._log(part_id, purpose, True)
        return self._blobs[part_id]

    def holds_bytes(self, part_id: str) -> bool:
        return part_id in self._blobs
