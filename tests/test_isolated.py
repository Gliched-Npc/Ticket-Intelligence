"""PDF parsing after release runs in an isolated worker with a deadline
(ticketgate.isolated, task 7). A timeout, crash or error becomes
IsolatedFailure, never a crash of the caller and never a silent skip."""

from __future__ import annotations

import os
import time

import pytest

import make_fixtures as F
from ticketgate import adapters as A
from ticketgate import isolated as I


def test_isolated_document_is_the_same_as_in_process():
    pdf = F.ferry_report_pdf()
    assert I.native_document(pdf).model_sha256() == A.NativeTextAdapter().build(pdf).model_sha256()


def test_scanned_page_check_runs_isolated():
    text = I.pages_needing_ocr(F.ferry_report_pdf(), 100)
    assert text["n_pages"] > 0 and text["pages_needing_ocr"] == []      # a text-layer PDF
    scan = I.pages_needing_ocr(F.ferry_scan_pdf(), 100)
    assert scan["pages_needing_ocr"] == list(range(1, scan["n_pages"] + 1))


def test_render_pages_runs_isolated(tmp_path):
    out = I.render_pages(F.ferry_report_pdf(), [1, 99], str(tmp_path), "abc", 50)
    assert list(out) == [1] and os.path.exists(out[1])          # page 99 does not exist: skipped


def test_timeout_is_a_failure():
    t0 = time.monotonic()
    with pytest.raises(I.IsolatedFailure) as e:
        I.call(time.sleep, (30,), "sleeper", timeout_s=1.0)
    assert e.value.status == "timeout" and time.monotonic() - t0 < 20


def test_crash_is_a_failure():
    with pytest.raises(I.IsolatedFailure) as e:
        I.call(os._exit, (3,), "crasher", timeout_s=30)
    assert e.value.status == "crashed" and "exit code 3" in e.value.detail


def test_unreadable_pdf_is_a_failure_not_a_crash():
    with pytest.raises(I.IsolatedFailure) as e:
        I.native_document(b"%PDF-1.4\n this is not a pdf", timeout_s=60)
    assert e.value.status == "error" and e.value.what == "text-layer extraction"


@pytest.mark.parametrize("raw,want", [(None, 600.0), ("", 600.0), ("30", 30.0), ("abc", 600.0),
                                      ("0", 600.0), ("-5", 600.0)])
def test_deadline_from_environment(monkeypatch, raw, want):
    if raw is None:
        monkeypatch.delenv(I.ENV_DEADLINE, raising=False)
    else:
        monkeypatch.setenv(I.ENV_DEADLINE, raw)
    assert I.deadline_s() == want
