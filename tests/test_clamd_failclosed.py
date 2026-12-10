"""Fail-closed behaviour of the clamd client and scanner sessions.

Uses the fake clamd in tests/fakeclamd.py. No real scanner is used except
in the opt-in `clamd` tests.
"""

from __future__ import annotations

import socket
import time

import pytest

from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FAKE_VERSION, FakeClamd
from ticketgate import scan as S
from ticketgate.clamd import (
    VERDICT_CLEAN,
    VERDICT_INFECTED,
    VERDICT_NOT_ADMITTED,
    build_eicar,
    clamd_scan_bytes,
    interpret_reply,
)


@pytest.fixture
def fake():
    servers: list[FakeClamd] = []

    def make(behaviour: str = "detect", **kw) -> FakeClamd:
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


def session(port: int, **kw) -> S.ScannerSession:
    args = dict(host="127.0.0.1", port=port, deadline_s=10.0,
                settings_provider=lambda: FAKE_SETTINGS, image_provider=lambda: FAKE_IMAGE,
                git_commit="test")
    args.update(kw)
    return S.ScannerSession(**args).start()


PAYLOAD = b"%PDF-1.4\n" + b"A" * (8 * 1024 * 1024)   # 8 MB synthetic, never written to disk


def test_fake_clean_is_admitted(fake):
    s = fake("ok")
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 10)
    assert (r.verdict, r.admitted) == (VERDICT_CLEAN, True)


# --- the five fail-closed cases from Task 2 -----------------------------------

def test_unreachable_scanner_not_admitted():
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", _free_port(), 5)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)


def test_timeout_waiting_for_verdict_not_admitted(fake):
    s = fake("never_reply")
    t0 = time.monotonic()
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 1.0)
    assert (r.verdict, r.admitted, r.deadline_hit) == (VERDICT_NOT_ADMITTED, False, True)
    assert time.monotonic() - t0 < 5


def test_timeout_while_sending_not_admitted(fake):
    s = fake("no_read")
    big = b"\0" * (64 * 1024 * 1024)
    r = clamd_scan_bytes(big, "127.0.0.1", s.port, 1.0)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)
    assert r.bytes_sent < len(big)


def test_stream_size_limit_not_admitted(fake):
    s = fake("size_limit", size_limit=2 * 1024 * 1024)
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 10)
    assert (r.verdict, r.admitted) == (VERDICT_NOT_ADMITTED, False)


def test_max_file_size_alert_not_admitted(fake):
    s = fake("limit_found")
    r = clamd_scan_bytes(PAYLOAD, "127.0.0.1", s.port, 10)
    assert (r.verdict, r.admitted, r.limit_alert) == (VERDICT_NOT_ADMITTED, False, True)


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


# --- scanner trust (session) ----------------------------------------------------

def test_trusted_session_records_canary_settings_and_image(fake):
    s = fake("detect")
    sess = session(s.port)
    assert sess.trusted, sess.problems
    assert sess.canary["verdict"] == VERDICT_INFECTED
    assert s.scanned[0] == build_eicar()           # canary over the same host/port
    d = sess.describe()
    assert d["loaded_settings"]["clamconf"]["AlertExceedsMax"] == "yes"
    assert d["clamd_image"]["repo_digests"]


def test_canary_not_detected_means_untrusted(fake):
    s = fake("ok")                                   # never detects anything
    sess = session(s.port)
    assert not sess.trusted
    rc = sess.scan(b"hello", ticket_id="t", message_ref=None, part_id=None, target_kind="email")
    assert rc["verdict"] == VERDICT_NOT_ADMITTED and rc["reason_codes"] == [S.R_SESSION]
    assert rc["transient"] is True
    assert s.scanned == [build_eicar()]              # the payload was never sent


@pytest.mark.parametrize("host,ok", [
    ("127.0.0.1", True), ("::1", True), ("localhost", True), ("clamav", True),
    ("10.0.0.5", False), ("scanner.example.com", False), ("0.0.0.0", False),
])
def test_host_allow_list(host, ok):
    assert S.host_allowed(host) is ok


def test_non_loopback_host_refused_unless_explicitly_allowed(fake):
    sess = S.ScannerSession(host="10.0.0.5", port=1, deadline_s=10,
                            settings_provider=lambda: FAKE_SETTINGS,
                            image_provider=lambda: FAKE_IMAGE).start()
    assert not sess.trusted and "not loopback" in sess.problems[0]
    assert S.host_allowed("10.0.0.5", ("10.0.0.5",))


@pytest.mark.parametrize("deadline", [0, -1, S.MAX_SCAN_DEADLINE_SECONDS + 1, 1e9])
def test_deadline_must_be_within_maximum(fake, deadline):
    s = fake("detect")
    assert not session(s.port, deadline_s=deadline).trusted


@pytest.mark.parametrize("change", [
    {"AlertExceedsMax": "no"},
    {"StreamMaxLength": "26214400"},
    {"MaxScanSize": "104857600", "MaxFileSize": "209715200"},
])
def test_weak_loaded_settings_mean_untrusted(fake, change):
    s = fake("detect")
    weak = {"clamconf": {**FAKE_SETTINGS["clamconf"], **change},
            "startup_log": {}}
    sess = session(s.port, settings_provider=lambda: weak)
    assert not sess.trusted


def test_clamconf_disagreeing_with_running_clamd_is_untrusted(fake):
    s = fake("detect")
    drift = {"clamconf": dict(FAKE_SETTINGS["clamconf"]),
             "startup_log": {**FAKE_SETTINGS["startup_log"], "MaxFileSize": "104857600"}}
    sess = session(s.port, settings_provider=lambda: drift)
    assert not sess.trusted and any("running clamd logged" in p for p in sess.problems)


def test_settings_unavailable_is_untrusted(fake):
    s = fake("detect")

    def broken():
        raise RuntimeError("docker not reachable")
    assert not session(s.port, settings_provider=broken).trusted


# --- receipts -------------------------------------------------------------------

def _scan(sess, data=PAYLOAD):
    return sess.scan(data, ticket_id="t1", message_ref="m1", part_id="p1", target_kind="part")


def test_clean_receipt_has_required_fields_and_no_paths(fake):
    s = fake("detect")
    rc = _scan(session(s.port))
    assert rc["verdict"] == VERDICT_CLEAN and rc["reason_codes"] == []
    for key in ("receipt_id", "ticket_id", "message_ref", "git_commit", "clamd_image",
                "loaded_settings", "reason_codes", "reason_count", "reason_detail_truncated"):
        assert key in rc
    assert not any(k in rc for k in ("path", "object"))
    assert "\\" not in repr(rc) and "/tmp" not in repr(rc)


def test_deadline_receipt_is_transient(fake):
    s = fake("detect")
    sess = session(s.port)
    s.behaviour = "never_reply"
    sess.deadline_s = 1.0
    rc = _scan(sess)
    assert rc["verdict"] == VERDICT_NOT_ADMITTED and S.R_DEADLINE in rc["reason_codes"]
    assert rc["transient"] is True


def test_limit_alert_receipt_is_final(fake):
    s = fake("detect")
    sess = session(s.port)
    s.behaviour = "limit_found"
    rc = _scan(sess)
    assert rc["reason_codes"][0] == S.R_LIMIT and rc["transient"] is False


def test_size_over_loaded_stream_limit_is_not_sent(fake):
    s = fake("detect")
    sess = session(s.port)
    assert sess.trusted
    # Pretend clamd loaded a 1 KiB stream limit (avoids allocating 200 MB in a test).
    sess.loaded_settings = {"clamconf": {**FAKE_SETTINGS["clamconf"], "StreamMaxLength": "1024"},
                            "startup_log": FAKE_SETTINGS["startup_log"]}
    sent_before = len(s.scanned)
    rc = _scan(sess, b"\0" * 2048)
    assert rc["reason_codes"] == [S.R_SIZE_OVER_STREAM_LIMIT] and rc["bytes_sent"] == 0
    assert rc["transient"] is False
    assert len(s.scanned) == sent_before


def test_signature_change_mid_scan_not_admitted(fake):
    s = fake("detect", versions=[FAKE_VERSION, "ClamAV 0.0.0-fake/2/Fri Jan  2 00:00:00 2026"])
    sess = session(s.port)                 # start() reads the version once
    rc = _scan(sess)
    assert rc["verdict"] == VERDICT_NOT_ADMITTED and S.R_VERSION_CHANGED in rc["reason_codes"]


def test_unrecognised_reply_receipt(fake):
    s = fake("detect")
    sess = session(s.port)
    s.behaviour = "garbage"
    rc = _scan(sess)
    assert rc["reason_codes"][0] == S.R_UNRECOGNISED and rc["transient"] is False


def test_parse_clamconf_and_startup_log():
    conf = S.parse_clamconf('Config file: clamd.conf\n----\nStreamMaxLength = "209715200"\n'
                            'AlertExceedsMax = "yes"\nMaxScanTime disabled\n'
                            'Config file: freshclam.conf\nStreamMaxLength = "1"\n')
    assert conf == {"StreamMaxLength": "209715200", "AlertExceedsMax": "yes", "MaxScanTime": "disabled"}
    log = ("x -> Limits: Global time limit set to 1 milliseconds.\nclamd started\n"
           "y -> Limits: Global time limit set to 300000 milliseconds.\n"
           "y -> Limits: Global size limit set to 524288000 bytes.\n"
           "y -> Limits: File size limit set to 209715200 bytes.\n"
           "y -> Heuristic alerting enabled for scans that exceed set maximums.\nclamd started\n")
    got = S.parse_startup_limits(log)
    assert got["MaxScanTime"] == "300000" and got["MaxFileSize"] == "209715200"
    assert got["AlertExceedsMax"] == "yes"


# --- opt-in: the real clamd (tiny in-memory payloads only) -----------------------

@pytest.mark.clamd
def test_real_clamd_session_is_trusted():
    sess = S.ScannerSession(host="127.0.0.1", port=3310, deadline_s=60).start()
    assert sess.trusted, sess.problems
    assert sess.loaded_settings["startup_log"]["MaxFileSize"] == sess.loaded_settings["clamconf"]["MaxFileSize"]
