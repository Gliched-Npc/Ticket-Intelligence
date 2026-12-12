"""Task 7 lane groups: AMBER = not sure (read with flags), RED = don't touch."""

from __future__ import annotations

import pytest

from ticketgate import lanes as L
from ticketgate import pdf_screen as PS

PDF_CODES = {v for k, v in vars(PS).items() if k.startswith("C_") and isinstance(v, str)}
PART_CODES = {L.C_PDF_SCREEN_MISSING, L.C_EXECUTABLE, L.C_TYPE_MISMATCH, L.C_DECODE_DEFECT,
              L.C_ARCHIVE, L.C_UNSUPPORTED, L.C_RECOVERY}


def test_every_code_is_in_exactly_one_group():
    every = PDF_CODES | PART_CODES
    assert len(PDF_CODES) == 8
    assert not (L.AMBER_CODES & L.RED_CODES)
    assert every == L.AMBER_CODES | L.RED_CODES, every ^ (L.AMBER_CODES | L.RED_CODES)


@pytest.mark.parametrize("codes,lane", [
    ([], L.GREEN),
    (["PDF_ACTIVE_CONTENT"], L.AMBER),
    (["PDF_ACTIVE_CONTENT", "PDF_TOKENS_OUTSIDE_STREAMS"], L.AMBER),
    ([L.C_TYPE_MISMATCH, L.C_DECODE_DEFECT], L.AMBER),
    (["PDF_UNREADABLE_OBJECTS", "PDF_PARSER_PROBLEMS"], L.AMBER),
    ([L.C_EXECUTABLE], L.RED),
    (["PDF_ENCRYPTED"], L.RED),
    (["PDF_ACTIVE_CONTENT", "PDF_PARSE_FAILED"], L.RED),       # one don't-touch code wins
    ([L.C_TYPE_MISMATCH, L.C_ARCHIVE], L.RED),
    (["SOMETHING_NEW"], L.RED),                                # unknown: fail closed
    (["PDF_ACTIVE_CONTENT", "SOMETHING_NEW"], L.RED),
])
def test_lane_for_codes(codes, lane):
    assert L.lane_for_codes(codes) == lane


@pytest.mark.parametrize("lane,codes,mode", [
    (L.GREEN, [], L.RELEASE_FULL),
    (L.APPROVED, [], L.RELEASE_FULL),                        # rows stored before task 7
    (L.AMBER, ["PDF_ACTIVE_CONTENT"], L.RELEASE_FLAGGED),
    (L.AMBER, [], None),                                     # AMBER without a code
    (L.AMBER, [L.C_ARCHIVE], None),                          # old AMBER archive: stays closed
    (L.AMBER, ["PDF_ACTIVE_CONTENT", L.C_UNSUPPORTED], None),
    (L.RED, [], None), (L.REJECTED, [], None), (L.NEEDS_ATTENTION, [], None), (None, [], None),
])
def test_release_mode(lane, codes, mode):
    assert L.release_mode(lane, codes) == mode


def test_amber_flags_keep_order_and_drop_repeats():
    assert L.amber_flags(["B", "A", "B"]) == ["amber:B", "amber:A"]


def test_not_read_reason_tells_no_reader_from_dont_touch():
    assert L.not_read_reason(L.RED, [L.C_UNSUPPORTED]).startswith("no reader for this file type yet")
    assert L.not_read_reason(L.RED, [L.C_UNSUPPORTED, L.C_UNSUPPORTED]).startswith("no reader")
    # anything else, even together with UNSUPPORTED_TYPE, is "don't touch" with its codes
    assert L.not_read_reason(L.RED, [L.C_EXECUTABLE, L.C_UNSUPPORTED]) == "don't touch: EXECUTABLE, UNSUPPORTED_TYPE"
    assert L.not_read_reason(L.RED, [L.C_ARCHIVE]) == "don't touch: ARCHIVE_UNSUPPORTED"
    assert L.not_read_reason(L.RED, []) == "don't touch: no code recorded"
    # found by running the board on the test database: no lane, and a scan that never finished
    assert L.not_read_reason(None, []).startswith("no lane was decided")
    assert L.not_read_reason(L.NEEDS_ATTENTION, ["SCAN_TIMEOUT"]).startswith("its scan never completed")
