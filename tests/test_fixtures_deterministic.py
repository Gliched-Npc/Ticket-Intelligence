"""Every fixture builder gives the same bytes on every call.

Each builder is called once, the clock is moved forward across a 2-second
boundary (zip timestamps have 2-second resolution), and it is called again.
The bytes must be identical. EICAR stays in memory.
"""

from __future__ import annotations

import time

import pytest

import make_fixtures as F

BUILDERS = {
    "pdf_bytes": lambda: F.pdf_bytes("determinism"),
    "docx_bytes": lambda: F.docx_bytes("determinism"),
    "zip_bytes": F.zip_bytes,
    "gzip_bytes": F.gzip_bytes,
    "unknown_binary": F.unknown_binary,
    "three_messages_eml": F.three_messages_eml,
    "octet_stream_pdf_eml": F.octet_stream_pdf_eml,
    "unsupported_and_archive_eml": F.unsupported_and_archive_eml,
    "amber_lanes_eml": F.amber_lanes_eml,
    "quoted_no_attachment_eml": F.quoted_no_attachment_eml,
    "duplicate_pdf_eml": F.duplicate_pdf_eml,
    "eicar_eml": F.eicar_eml,
    "synthetic_ticket_eml": F.synthetic_ticket_eml,
    "hostile_ticket_eml": F.hostile_ticket_eml,
    "injection_ticket_eml": F.injection_ticket_eml,
    "scanned_ticket_eml": F.scanned_ticket_eml,
    "jailbreak_ticket_eml": F.jailbreak_ticket_eml,
    "ferry_ticket_eml": F.ferry_ticket_eml,
    "canal_ticket_eml": F.canal_ticket_eml,
    "chart_png_bytes": F.chart_png_bytes,
}


def test_every_builder_is_listed():
    public = {n for n in dir(F) if not n.startswith("_") and n.endswith(("_bytes", "_eml", "_binary"))
              and callable(getattr(F, n))}
    assert public == set(BUILDERS)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_builder_is_deterministic_across_a_2s_boundary(name, monkeypatch):
    first = BUILDERS[name]()
    real_time, real_localtime = time.time, time.localtime
    # Land just before an even second, then jump 2.5 s: any timestamp taken
    # from the clock must change between the two calls.
    offset = (2 - real_time() % 2) - 0.25 + 2.5
    monkeypatch.setattr(time, "time", lambda: real_time() + offset)
    monkeypatch.setattr(time, "localtime",
                        lambda secs=None: real_localtime(real_time() + offset if secs is None else secs))
    second = BUILDERS[name]()
    assert first == second


def test_clock_shift_really_changes_a_clock_stamped_zip(monkeypatch):
    # Guard for the test above: the same shift DOES change a zip entry that
    # takes its time from the clock, so the determinism test can detect it.
    import io
    import zipfile

    def stamped() -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x.txt", "x")
        return buf.getvalue()
    first = stamped()
    real_time = time.time
    offset = (2 - real_time() % 2) - 0.25 + 2.5
    monkeypatch.setattr(time, "time", lambda: real_time() + offset)
    assert stamped() != first
