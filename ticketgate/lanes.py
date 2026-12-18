"""Lane rules: GREEN, AMBER, RED, NEEDS_ATTENTION.

Two kinds of finding (task 7, docs/7_progress.md):

  AMBER = "not sure": the part is read and used, and every chunk from it
          carries "amber:<CODE>" flags that answers show. Only codes in
          AMBER_CODES can make a part AMBER.
  RED   = "don't touch": never read. Any code in RED_CODES, and any code
          that is in neither list (fail closed), makes the part RED.

The database holds the AMBER list too (tg.amber_readable_codes, migration
011) and is the gate: an AMBER decision with a code outside that list is not
released. A test checks the two lists are equal. RED is final.
NEEDS_ATTENTION: a scan kept failing for a
reason that might have been temporary (scanner unreachable, deadline,
signature change, untrusted session) until the retry limit or the retry
deadline ran out (ticketgate.pipeline.RetryPolicy). It is never readable
and no human or system path makes it readable; only RED can follow it.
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
NEEDS_ATTENTION = "NEEDS_ATTENTION"

# Lanes a later stage may read (APPROVED = AMBER approved by a reviewer).
RELEASABLE = frozenset({GREEN, APPROVED})

# The version of the lane rules a ticket was gated under, stored in its run
# record (store.persist). Change it whenever a rule that decides a lane or a
# release changes, so that a re-uploaded email can tell "checked under the
# current rules" from "checked under older rules". Tickets stored before
# this existed have none.
GATE_RULES = "task7-012"  # 012: an empty-password PDF is screened, not PDF_ENCRYPTED

C_PDF_SCREEN_MISSING = "PDF_SCREEN_MISSING"
C_EXECUTABLE = "EXECUTABLE"
C_TYPE_MISMATCH = "TYPE_MISMATCH"
C_DECODE_DEFECT = "DECODE_DEFECT"
C_ARCHIVE = "ARCHIVE_UNSUPPORTED"
C_UNSUPPORTED = "UNSUPPORTED_TYPE"
C_RECOVERY = "RECOVERY_MISMATCH"
C_DOOR_EXPLAINED = "DOOR_INFECTED_EXPLAINED_BY_PARTS"
C_DOOR_UNEXPLAINED = "DOOR_INFECTED_UNEXPLAINED"

# "Not sure": read with flags. Text extraction never runs scripts, actions
# or macros; these codes say what the file contains or how it was labelled.
# Must equal tg.amber_readable_codes() (db/migrations/011_amber_flagged.sql).
AMBER_CODES = frozenset({
    "PDF_ACTIVE_CONTENT",          # pdf_screen.C_ACTIVE: JavaScript, actions, embedded files ...
    "PDF_TOKENS_OUTSIDE_STREAMS",  # pdf_screen.C_UNEXPLAINED
    "PDF_TOKEN_COUNT_MISMATCH",    # pdf_screen.C_RECONCILE
    "PDF_PARSER_PROBLEMS",         # pdf_screen.C_PARSER_PROBLEMS: parser worked around a defect
    "PDF_UNREADABLE_OBJECTS",      # pdf_screen.C_UNREADABLE: some objects could not be checked
    C_TYPE_MISMATCH,               # label differs from the bytes; readers go by the bytes
    C_DECODE_DEFECT,               # MIME transfer encoding had defects; text may be damaged
})

# "Don't touch": never read.
RED_CODES = frozenset({
    C_EXECUTABLE,                  # a program, by its bytes, whatever its label
    C_ARCHIVE,                     # zip/rar/7z/...: contents never opened by us
    C_UNSUPPORTED,                 # no reader for this type
    C_RECOVERY,                    # stored bytes do not re-derive to the scanned bytes
    C_PDF_SCREEN_MISSING,          # the PDF screen never ran
    "PDF_ENCRYPTED",               # pdf_screen.C_ENCRYPTED
    "PDF_PARSE_FAILED",            # pdf_screen.C_PARSE_FAILED: parser error, crash or timeout
    "PDF_PDFID_FAILED",            # pdf_screen.C_PDFID_FAILED: pdfid error, crash or timeout
})

# How a part may be read.
RELEASE_FULL = "full"          # GREEN or APPROVED
RELEASE_FLAGGED = "flagged"    # AMBER, every code in AMBER_CODES
FLAG_PREFIX = "amber:"


def release_mode(lane: str | None, codes: list[str] | tuple[str, ...]) -> str | None:
    """'full', 'flagged' or None (not read). Mirrors tg.release_mode (011)."""
    if lane in RELEASABLE:
        return RELEASE_FULL
    if lane == AMBER and codes and all(c in AMBER_CODES for c in codes):
        return RELEASE_FLAGGED
    return None


def lane_for_codes(codes: list[str]) -> str:
    """GREEN with no codes; AMBER only if every code is an AMBER code; else RED."""
    if not codes:
        return GREEN
    if all(c in AMBER_CODES for c in codes):
        return AMBER
    return RED


def not_read_reason(lane: str | None, codes: list[str] | tuple[str, ...]) -> str:
    """Why a part that is not read is not read, in words. A part whose only
    code is UNSUPPORTED_TYPE is RED because there is no reader for its type
    (for example a spreadsheet), not because anything was found in it."""
    if lane is None:
        return "no lane was decided for this part (the ticket stopped before it was gated)"
    if lane == NEEDS_ATTENTION:
        return "its scan never completed (NEEDS_ATTENTION)"
    if codes and set(codes) <= {C_UNSUPPORTED}:
        return "no reader for this file type yet; nothing suspicious was found in it"
    return "don't touch: " + (", ".join(codes) if codes else "no code recorded")


def amber_flags(codes: list[str] | tuple[str, ...]) -> list[str]:
    """The chunk flags a flagged part's chunks must carry, in code order."""
    out: list[str] = []
    for c in codes:
        f = FLAG_PREFIX + c
        if f not in out:
            out.append(f)
    return out


def decide_part(part: I.PartRecord, receipt: dict, screen: dict | None,
                recovered_ok: bool) -> tuple[str, list[str]]:
    """Lane for a part from its FINAL receipt (retries already used up)."""
    if receipt["verdict"] == VERDICT_INFECTED:
        return RED, list(receipt["reason_codes"])
    if receipt["verdict"] != VERDICT_CLEAN:
        if receipt["transient"]:
            return NEEDS_ATTENTION, list(receipt["reason_codes"])
        return RED, list(receipt["reason_codes"])

    codes: list[str] = []
    if I.FLAG_EXECUTABLE in part.flags:
        codes.append(C_EXECUTABLE)
    if not recovered_ok:
        codes.append(C_RECOVERY)
    if part.detected_family == magic.FAMILY_PDF:
        if screen is None:
            codes.append(C_PDF_SCREEN_MISSING)
        elif screen["lane"] != GREEN:
            codes += list(screen["reason_codes"])
    if I.FLAG_MISMATCH in part.flags:
        codes.append(C_TYPE_MISMATCH)
    if I.FLAG_DECODE_DEFECT in part.flags:
        codes.append(C_DECODE_DEFECT)
    if I.FLAG_ARCHIVE in part.flags:
        codes.append(C_ARCHIVE)        # opaque: contents never opened by us
    elif I.FLAG_UNSUPPORTED in part.flags and I.FLAG_EMPTY not in part.flags:
        codes.append(C_UNSUPPORTED)
    return lane_for_codes(codes), codes


def decide_ticket(door: dict, part_receipts: list[dict]) -> tuple[str, list[str]]:
    """The container's lane. Per-part lanes still apply when it is GREEN."""
    if door["verdict"] == VERDICT_CLEAN:
        return GREEN, []
    if door["verdict"] == VERDICT_INFECTED:
        if any(r["verdict"] == VERDICT_INFECTED for r in part_receipts):
            return GREEN, [C_DOOR_EXPLAINED]
        return RED, list(door["reason_codes"]) + [C_DOOR_UNEXPLAINED]
    if door["transient"]:
        return NEEDS_ATTENTION, list(door["reason_codes"])
    return RED, list(door["reason_codes"])
