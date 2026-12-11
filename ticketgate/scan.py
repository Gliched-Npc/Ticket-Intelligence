"""Scanner sessions and scan receipts.

A ScannerSession is trusted only after all of these pass, in order:
  1. the clamd host is loopback, the compose service name, or explicitly
     allowed; the deadline is positive and at most MAX_SCAN_DEADLINE_SECONDS;
  2. the settings clamd loaded are known (clamconf output, cross-checked with
     the limits clamd logged at startup) and meet the minimums;
  3. the EICAR canary, sent over the same host and port, is detected.
An untrusted session scans nothing: every receipt it issues is NOT_ADMITTED
with reason SESSION_NOT_TRUSTED.

Receipts carry no local file paths. Objects are identified by SHA-256 and
by ticket / message / part ids.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import re
import subprocess
import uuid
from dataclasses import dataclass, field
from typing import Callable

from ticketgate.clamd import (
    VERDICT_CLEAN,
    VERDICT_INFECTED,
    VERDICT_NOT_ADMITTED,
    build_eicar,
    clamd_scan_bytes,
    clamd_version,
    parse_clamd_version,
)

MAX_SCAN_DEADLINE_SECONDS = 1800.0
COMPOSE_SERVICE_HOSTS = frozenset({"clamav"})
COMPOSE_PROJECT = "ticket-intelligence"
COMPOSE_SERVICE = "clamav"

# Minimums the loaded settings must meet (bytes / ms).
REQUIRED_SETTINGS = {
    "AlertExceedsMax": "yes",
}
MIN_SIZE_SETTINGS = {
    "StreamMaxLength": 100 * 1024 * 1024,
    "MaxFileSize": 100 * 1024 * 1024,
    "MaxScanSize": 100 * 1024 * 1024,
}

# --- structured reason codes ---------------------------------------------------
R_MALWARE = "MALWARE_FOUND"
R_LIMIT = "LIMIT_EXCEEDED"
R_SIZE_OVER_STREAM_LIMIT = "SIZE_OVER_STREAM_LIMIT"
R_UNRECOGNISED = "UNRECOGNISED_REPLY"
R_UNREACHABLE = "SCANNER_UNREACHABLE"
R_DEADLINE = "SCAN_DEADLINE_EXCEEDED"
R_CONNECTION = "SCANNER_CONNECTION_ERROR"
R_VERSION_CHANGED = "SCANNER_VERSION_CHANGED"
R_SESSION = "SESSION_NOT_TRUSTED"
R_DUPLICATE = "DUPLICATE_OF_SCANNED_PART"

# Outcomes that a later scan might change: no lane is decided, item stays blocked.
TRANSIENT_REASONS = frozenset({R_UNREACHABLE, R_DEADLINE, R_CONNECTION, R_VERSION_CHANGED, R_SESSION})

MAX_DETAIL_CHARS = 500


def _utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


# ---------------------------------------------------------------------------
# Loaded settings and image digest (docker)
# ---------------------------------------------------------------------------

def _run(cmd: list[str], timeout: float = 30.0) -> str:
    out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=True)
    return out.stdout.decode("utf-8", errors="replace")


def _container_id() -> str:
    cid = _run(["docker", "ps", "-q",
                "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}",
                "--filter", f"label=com.docker.compose.service={COMPOSE_SERVICE}"]).strip()
    if not cid or "\n" in cid:
        raise RuntimeError(f"expected one running clamav container, got {cid!r}")
    return cid


_CLAMCONF_LINE = re.compile(r'^(\w+) = "(.*)"$')
_CLAMCONF_DISABLED = re.compile(r"^(\w+) disabled$")
_LOG_LIMITS = [
    (re.compile(r"Limits: Global time limit set to (\d+) milliseconds"), "MaxScanTime"),
    (re.compile(r"Limits: Global size limit set to (\d+) bytes"), "MaxScanSize"),
    (re.compile(r"Limits: File size limit set to (\d+) bytes"), "MaxFileSize"),
    (re.compile(r"Limits: Recursion level limit set to (\d+)"), "MaxRecursion"),
    (re.compile(r"Limits: Files limit set to (\d+)"), "MaxFiles"),
    (re.compile(r"Limits: PCREMaxFileSize limit set to (\d+)"), "PCREMaxFileSize"),
]


def parse_clamconf(text: str) -> dict[str, str]:
    """clamd.conf section of `clamconf` output -> {key: value}."""
    out: dict[str, str] = {}
    section = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Config file:"):
            section = line == "Config file: clamd.conf"
            continue
        if not section or not line:
            continue
        m = _CLAMCONF_LINE.match(line)
        if m:
            out[m.group(1)] = m.group(2)
            continue
        m = _CLAMCONF_DISABLED.match(line)
        if m:
            out[m.group(1)] = "disabled"
    return out


def parse_startup_limits(log_text: str) -> dict[str, str]:
    """Limits from the LAST clamd startup in its log."""
    start = log_text.rfind("Limits: Global time limit set to")
    if start < 0:
        return {}
    tail = log_text[start:]
    end = tail.find("clamd started")
    block = tail if end < 0 else tail[:end]
    out: dict[str, str] = {}
    for rx, key in _LOG_LIMITS:
        m = rx.search(block)
        if m:
            out[key] = m.group(1)
    out["AlertExceedsMax"] = "yes" if "Heuristic alerting enabled for scans that exceed set maximums" in block else "no"
    return out


def docker_loaded_settings() -> dict:
    cid = _container_id()
    conf = parse_clamconf(_run(["docker", "exec", cid, "clamconf"]))
    logs = subprocess.run(["docker", "logs", cid], capture_output=True, timeout=30, check=True)
    startup = parse_startup_limits((logs.stdout + logs.stderr).decode("utf-8", errors="replace"))
    return {"clamconf": conf, "startup_log": startup}


def docker_image_digest() -> dict:
    cid = _container_id()
    image_id = _run(["docker", "inspect", "--format", "{{.Image}}", cid]).strip()
    repo = json.loads(_run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image_id]))
    return {"image_id": image_id, "repo_digests": repo}


def check_loaded_settings(loaded: dict) -> list[str]:
    """Problems with the loaded settings; empty list means acceptable."""
    problems: list[str] = []
    if "clamconf" not in loaded or not loaded["clamconf"]:
        return ["clamconf output missing"]
    conf = loaded["clamconf"]
    for key, want in REQUIRED_SETTINGS.items():
        if key not in conf or conf[key] != want:
            problems.append(f"{key} must be {want!r}, loaded {conf[key] if key in conf else None!r}")
    for key, minimum in MIN_SIZE_SETTINGS.items():
        if key not in conf or not conf[key].isdigit() or int(conf[key]) < minimum:
            problems.append(f"{key} must be >= {minimum}, loaded {conf[key] if key in conf else None!r}")
    if "MaxScanSize" in conf and conf["MaxScanSize"].isdigit():
        for key in ("StreamMaxLength", "MaxFileSize"):
            if key in conf and conf[key].isdigit() and int(conf["MaxScanSize"]) < int(conf[key]):
                problems.append(f"MaxScanSize must be >= {key}")
    # The daemon's own startup log must agree with clamconf where both report.
    if "startup_log" in loaded:
        log = loaded["startup_log"]
        if not log:
            problems.append("no clamd startup limits found in its log")
        for key, val in log.items():
            if key in conf and conf[key] != val:
                problems.append(f"{key}: clamconf says {conf[key]!r}, running clamd logged {val!r} "
                                "(config changed since clamd started?)")
    return problems


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------

def host_allowed(host: str, extra_allowed: tuple[str, ...] = ()) -> bool:
    if host in extra_allowed or host in COMPOSE_SERVICE_HOSTS:
        return True
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass
class ScannerSession:
    host: str
    port: int
    deadline_s: float
    allowed_hosts: tuple[str, ...] = ()
    settings_provider: Callable[[], dict] = docker_loaded_settings
    image_provider: Callable[[], dict] = docker_image_digest
    git_commit: str | None = None
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    started_at: str | None = None
    trusted: bool = False
    problems: list[str] = field(default_factory=list)
    scanner: dict | None = None
    loaded_settings: dict | None = None
    loaded_settings_sha256: str | None = None
    image: dict | None = None
    canary: dict | None = None

    def start(self) -> "ScannerSession":
        self.started_at = _utc()
        self.problems = []
        if not host_allowed(self.host, self.allowed_hosts):
            self.problems.append(f"clamd host {self.host!r} is not loopback, the compose service "
                                 "or explicitly allowed")
        if not (0 < self.deadline_s <= MAX_SCAN_DEADLINE_SECONDS):
            self.problems.append(f"scan deadline {self.deadline_s} outside (0, {MAX_SCAN_DEADLINE_SECONDS}]")
        if self.problems:
            return self
        try:
            self.loaded_settings = self.settings_provider()
            self.loaded_settings_sha256 = hashlib.sha256(
                json.dumps(self.loaded_settings, sort_keys=True).encode()).hexdigest()
            self.problems += check_loaded_settings(self.loaded_settings)
        except Exception as exc:
            self.problems.append(f"loaded settings unavailable: {exc!r}")
        try:
            self.image = self.image_provider()
        except Exception as exc:
            self.problems.append(f"clamd image digest unavailable: {exc!r}")
        try:
            self.scanner = parse_clamd_version(clamd_version(self.host, self.port, 30.0))
        except OSError as exc:
            self.problems.append(f"clamd version unavailable: {exc!r}")
            return self
        canary = clamd_scan_bytes(build_eicar(), self.host, self.port, 30.0)
        self.canary = {"verdict": canary.verdict, "signature": canary.signature, "reply": canary.raw}
        if not (canary.verdict == VERDICT_INFECTED and "Eicar" in canary.signature):
            self.problems.append(f"EICAR canary not detected: {canary.raw}")
        self.trusted = not self.problems
        return self

    def describe(self) -> dict:
        return {
            "session_id": self.session_id, "started_at": self.started_at, "trusted": self.trusted,
            "problems": list(self.problems), "clamd_host": self.host, "clamd_port": self.port,
            "deadline_seconds": self.deadline_s, "scanner": self.scanner,
            "loaded_settings": self.loaded_settings,
            "loaded_settings_sha256": self.loaded_settings_sha256,
            "clamd_image": self.image, "canary": self.canary, "git_commit": self.git_commit,
        }

    def renew(self) -> "ScannerSession":
        """A new session with the same configuration: new id, new checks, new canary."""
        return ScannerSession(host=self.host, port=self.port, deadline_s=self.deadline_s,
                              allowed_hosts=self.allowed_hosts,
                              settings_provider=self.settings_provider,
                              image_provider=self.image_provider,
                              git_commit=self.git_commit).start()

    def current_signature_version(self) -> str | None:
        """Signature database version clamd reports now; None if it cannot be read."""
        try:
            return parse_clamd_version(clamd_version(self.host, self.port, 30.0))["signature_db_version"]
        except OSError:
            return None

    # -----------------------------------------------------------------------

    def _stream_limit(self) -> int | None:
        if self.loaded_settings and "clamconf" in self.loaded_settings:
            conf = self.loaded_settings["clamconf"]
            if "StreamMaxLength" in conf and conf["StreamMaxLength"].isdigit():
                return int(conf["StreamMaxLength"])
        return None

    def scan(self, data: bytes, *, ticket_id: str, message_ref: str | None,
             part_id: str | None, target_kind: str) -> dict:
        """Scan bytes and return a receipt dict. Never raises for scan failures."""
        rc = new_receipt(self, ticket_id=ticket_id, message_ref=message_ref, part_id=part_id,
                         target_kind=target_kind, data=data)
        if not self.trusted:
            return finish(rc, VERDICT_NOT_ADMITTED, [R_SESSION], {R_SESSION: "; ".join(self.problems)})
        limit = self._stream_limit()
        if limit is not None and len(data) > limit:
            return finish(rc, VERDICT_NOT_ADMITTED, [R_SIZE_OVER_STREAM_LIMIT],
                          {R_SIZE_OVER_STREAM_LIMIT: f"{len(data)} > {limit}"})
        res = clamd_scan_bytes(data, self.host, self.port, self.deadline_s)
        rc["duration_ms"] = int(res.duration_s * 1000)
        rc["bytes_sent"] = res.bytes_sent
        rc["clamd_reply"] = _clip(res.raw)
        rc["signature"] = res.signature or None
        codes: list[str] = []
        detail: dict[str, str] = {}
        if res.verdict == VERDICT_INFECTED:
            codes.append(R_MALWARE)
        elif res.limit_alert:
            codes.append(R_LIMIT)
            detail[R_LIMIT] = res.signature or res.raw
        elif res.deadline_hit:
            codes.append(R_DEADLINE)
        elif res.raw.startswith("scanner error") and res.bytes_sent == 0 and "refused" in res.raw.lower():
            codes.append(R_UNREACHABLE)
        elif res.raw.startswith("scanner error"):
            codes.append(R_CONNECTION)
        elif not res.admitted:
            codes.append(R_UNRECOGNISED)
        try:
            now = parse_clamd_version(clamd_version(self.host, self.port, 30.0))
            if self.scanner is None or now["raw"] != self.scanner["raw"]:
                codes.append(R_VERSION_CHANGED)
                detail[R_VERSION_CHANGED] = now["raw"]
        except OSError as exc:
            codes.append(R_VERSION_CHANGED)
            detail[R_VERSION_CHANGED] = f"re-check failed: {exc!r}"
        if res.verdict == VERDICT_CLEAN and not codes:
            return finish(rc, VERDICT_CLEAN, [], {})
        # A detection stands even if the signature database changed afterwards.
        verdict = VERDICT_INFECTED if res.verdict == VERDICT_INFECTED else VERDICT_NOT_ADMITTED
        return finish(rc, verdict, codes, detail)


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= MAX_DETAIL_CHARS else text[:MAX_DETAIL_CHARS]


def new_receipt(session: ScannerSession, *, ticket_id: str, message_ref: str | None,
                part_id: str | None, target_kind: str, data: bytes) -> dict:
    scanner = session.scanner or {}
    return {
        "receipt_id": str(uuid.uuid4()),
        "ticket_id": ticket_id,
        "message_ref": message_ref,
        "part_id": part_id,
        "target_kind": target_kind,               # "email" | "part"
        "session_id": session.session_id,
        "git_commit": session.git_commit,
        "clamd_image": session.image,
        "loaded_settings": session.loaded_settings,
        "loaded_settings_sha256": session.loaded_settings_sha256,
        "scanner_version": scanner["raw"] if "raw" in scanner else None,
        "signature_db_version": scanner["signature_db_version"] if "signature_db_version" in scanner else None,
        "signature_date": scanner["signature_date"] if "signature_date" in scanner else None,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "started_at": _utc(),
        "finished_at": None,
        "duration_ms": 0,
        "bytes_sent": 0,
        "clamd_reply": None,
        "signature": None,
        "verdict": VERDICT_NOT_ADMITTED,
        "transient": False,
        "reason_codes": [],
        "reason_count": 0,
        "reason_detail": {},
        "reason_detail_truncated": False,
        "duplicate_of_receipt_id": None,
    }


def finish(rc: dict, verdict: str, codes: list[str], detail: dict[str, str]) -> dict:
    rc["finished_at"] = _utc()
    rc["verdict"] = verdict
    rc["reason_codes"] = list(codes)
    rc["reason_count"] = len(codes)
    truncated = False
    clipped = {}
    for k, v in detail.items():
        s = str(v)
        if len(s) > MAX_DETAIL_CHARS:
            s, truncated = s[:MAX_DETAIL_CHARS], True
        clipped[k] = s
    rc["reason_detail"] = clipped
    rc["reason_detail_truncated"] = truncated
    rc["transient"] = verdict == VERDICT_NOT_ADMITTED and bool(codes) and \
        all(c in TRANSIENT_REASONS for c in codes)
    return rc


def may_inherit(original: dict, session: ScannerSession) -> tuple[bool, str]:
    """May a duplicate part reuse `original`'s verdict instead of a new scan?

    Only within the same scanner session, and only while clamd still reports
    the signature database version the original was scanned with. Anything
    else (other session, changed or unreadable version) means: rescan.
    """
    if original["session_id"] != session.session_id:
        return False, "original was scanned in another session"
    if not session.trusted:
        return False, "session is not trusted"
    now = session.current_signature_version()
    if now is None or original["signature_db_version"] is None:
        return False, "signature database version unknown"
    if now != original["signature_db_version"]:
        return False, f"signature database changed ({original['signature_db_version']} -> {now})"
    return True, ""


def duplicate_receipt(original: dict, *, part_id: str, message_ref: str | None) -> dict:
    """An explicit receipt for a duplicate part, linked to the scan of its first copy."""
    rc = dict(original)
    rc["receipt_id"] = str(uuid.uuid4())
    rc["part_id"] = part_id
    rc["message_ref"] = message_ref
    rc["duplicate_of_receipt_id"] = original["receipt_id"]
    rc["reason_codes"] = list(original["reason_codes"]) + [R_DUPLICATE]
    rc["reason_count"] = len(rc["reason_codes"])
    rc["duration_ms"] = 0
    rc["bytes_sent"] = 0
    rc["started_at"] = rc["finished_at"] = _utc()
    return rc

