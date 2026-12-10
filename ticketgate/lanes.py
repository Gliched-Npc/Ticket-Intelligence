"""Lane rules: GREEN, AMBER, RED, or no decision yet (None).

RED is final. AMBER needs a logged human APPROVED or REJECTED (see
ticketgate.store.review). None means the item is still blocked, for
example after a transient scanner failure; a later scan may decide it.
"""

from __future__ import annotations

from ticketgate import intake as I
from ticketgate import magic
from ticketgate.clamd import VERDICT_CLEAN, VERDICT_INFECTED

GREEN = "GREEN"
AMBER = "AMBER"
RED = "RED"
APPROVED = "APPROVED"
REJECTED = "REJECTED"

# Lanes a later stage may read (APPROVED = AMBER approved by a reviewer).
RELEASABLE = frozenset({GREEN, APPROVED})

C_PDF_SCREEN_MISSING = "PDF_SCREEN_MISSING"
C_EXECUTABLE = "EXECUTABLE"
C_TYPE_MISMATCH = "TYPE_MISMATCH"
C_DECODE_DEFECT = "DECODE_DEFECT"
C_ARCHIVE = "ARCHIVE_UNSUPPORTED"
C_UNSUPPORTED = "UNSUPPORTED_TYPE"
C_RECOVERY = "RECOVERY_MISMATCH"
C_DOOR_EXPLAINED = "DOOR_INFECTED_EXPLAINED_BY_PARTS"
C_DOOR_UNEXPLAINED = "DOOR_INFECTED_UNEXPLAINED"


def decide_part(part: I.PartRecord, receipt: dict, screen: dict | None,
                recovered_ok: bool) -> tuple[str | None, list[str]]:
    if receipt["verdict"] == VERDICT_INFECTED:
        return RED, list(receipt["reason_codes"])
    if receipt["verdict"] != VERDICT_CLEAN:
        if receipt["transient"]:
            return None, list(receipt["reason_codes"])
        return RED, list(receipt["reason_codes"])

    codes: list[str] = []
    if not recovered_ok:
        codes.append(C_RECOVERY)
    if part.detected_family == magic.FAMILY_PDF:
        if screen is None:
            codes.append(C_PDF_SCREEN_MISSING)
        elif screen["lane"] != GREEN:
            codes += list(screen["reason_codes"])
    if I.FLAG_EXECUTABLE in part.flags:
        codes.append(C_EXECUTABLE)
    if I.FLAG_MISMATCH in part.flags:
        codes.append(C_TYPE_MISMATCH)
    if I.FLAG_DECODE_DEFECT in part.flags:
        codes.append(C_DECODE_DEFECT)
    if I.FLAG_ARCHIVE in part.flags:
        codes.append(C_ARCHIVE)        # opaque: contents never opened by us
    elif I.FLAG_UNSUPPORTED in part.flags and I.FLAG_EMPTY not in part.flags:
        codes.append(C_UNSUPPORTED)
    return (AMBER if codes else GREEN), codes


def decide_ticket(door: dict, part_receipts: list[dict]) -> tuple[str | None, list[str]]:
    """The container's lane. Per-part lanes still apply when it is GREEN."""
    if door["verdict"] == VERDICT_CLEAN:
        return GREEN, []
    if door["verdict"] == VERDICT_INFECTED:
        if any(r["verdict"] == VERDICT_INFECTED for r in part_receipts):
            return GREEN, [C_DOOR_EXPLAINED]
        return RED, list(door["reason_codes"]) + [C_DOOR_UNEXPLAINED]
    if door["transient"]:
        return None, list(door["reason_codes"])
    return RED, list(door["reason_codes"])
