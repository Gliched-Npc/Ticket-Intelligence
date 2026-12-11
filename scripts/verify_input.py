#!/usr/bin/env python3
"""Run one email through the ticket gate and print what happened.

Works on any .eml: zero, one or many attachments, any type, nested
messages. The file is opened read-only; nothing is written to disk.

--eicar-selftest instead builds a small email in memory (a text body, a
text attachment and an EICAR attachment) and runs it through the same
gate against the real clamd. The EICAR bytes never touch the disk, so
--persist and --json are refused with it.

Order (fail closed at every step):
  1. Scanner session: host allow-list, deadline maximum, settings clamd
     actually loaded (clamconf + startup log), image digest, version, and an
     EICAR canary over the same host and port. Untrusted session -> nothing
     is admitted.
  2. Door scan of the whole email. Only CLEAN or INFECTED lets the MIME
     structure be split; anything else stops here (pending or RED).
  3. Every MIME part is scanned on its own. A part that is not CLEAN is never
     read again; only CLEAN parts reach the PDF screen or quoted-text parsing.
  4. Lanes: GREEN, AMBER, RED (final), NEEDS_ATTENTION (a scan failure that
     might be temporary persisted past the retry limit; never readable).
     Optional --persist stores everything through the limited tg_app role.

Configuration (process environment first, then .env, then default):
  SCAN_DEADLINE_SECONDS       per-scan deadline, at most 1800  (default 600)
  PDFID_DEADLINE_SECONDS      pdfid step deadline             (default 300)
  PDF_PARSE_DEADLINE_SECONDS  pypdf structural deadline       (default 120)
  CLAMD_HOST / CLAMD_PORT     scanner address      (default 127.0.0.1:3310)
  CLAMD_ALLOWED_HOSTS         extra allowed hosts, comma separated
  PENDING_MAX_ATTEMPTS        scans per item before NEEDS_ATTENTION (default 3)
  PENDING_DEADLINE_SECONDS    retry window per item, seconds  (default 1800)
  PENDING_RETRY_DELAY_SECONDS pause between attempts, seconds (default 5)

Exit 0 only if the ticket is GREEN and every part has a GREEN or AMBER lane.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)  # our own package; works under python -I

from ticketgate import pipeline as P  # noqa: E402
from ticketgate import runrecord  # noqa: E402
from ticketgate.config import load_dotenv, parse_deadline, resolve_setting  # noqa: E402
from ticketgate.lanes import AMBER, GREEN  # noqa: E402
from ticketgate.pdf_screen import (  # noqa: E402
    DEFAULT_PARSE_DEADLINE_SECONDS,
    DEFAULT_PDFID_DEADLINE_SECONDS,
)
from ticketgate.scan import MAX_SCAN_DEADLINE_SECONDS, ScannerSession  # noqa: E402

DEFAULT_SCAN_DEADLINE_SECONDS = 600.0


def eicar_selftest_email() -> bytes:
    """A synthetic email with one EICAR attachment, built in memory only."""
    from email.message import EmailMessage
    from ticketgate.clamd import build_eicar
    msg = EmailMessage()
    msg["From"] = "Self Test <selftest@example.test>"
    msg["To"] = "Gate <gate@example.test>"
    msg["Subject"] = "gate self-test (EICAR, in memory)"
    msg["Date"] = "Fri, 11 Dec 2026 09:00:00 +0000"
    msg["Message-ID"] = "<selftest@example.test>"
    msg.set_content("Self-test. One attachment is the EICAR test string.\n")
    msg.add_attachment(b"plain notes, nothing active\n", maintype="text", subtype="plain",
                       filename="notes.txt")
    msg.add_attachment(build_eicar(), maintype="application", subtype="octet-stream",
                       filename="eicar.com")
    return msg.as_bytes()


def _short(value, width: int = 60) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= width else text[: width - 3] + "..."


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--eml", help="path to the .eml (opened read-only)")
    src.add_argument("--eicar-selftest", action="store_true",
                     help="run an in-memory EICAR email through the gate (nothing written)")
    ap.add_argument("--expect-sha256", default=None, help="fail unless the email has this SHA-256")
    ap.add_argument("--user", default="cli", help="submitting user id (recorded, gets access)")
    ap.add_argument("--persist", action="store_true", help="store the result in Postgres as tg_app")
    ap.add_argument("--database", default=None, help="database for --persist (default POSTGRES_DB)")
    ap.add_argument("--env-file", default=os.path.join(PROJECT_ROOT, ".env"))
    ap.add_argument("--json", default=None, help="also write the full result as JSON to this path")
    args = ap.parse_args()
    if args.eicar_selftest and (args.persist or args.json):
        ap.error("--eicar-selftest keeps the EICAR bytes in memory: no --persist, no --json")

    dotenv = load_dotenv(args.env_file)
    raw_scan, scan_src = resolve_setting("SCAN_DEADLINE_SECONDS", dotenv,
                                         str(DEFAULT_SCAN_DEADLINE_SECONDS))
    raw_pdfid, _ = resolve_setting("PDFID_DEADLINE_SECONDS", dotenv,
                                   str(DEFAULT_PDFID_DEADLINE_SECONDS))
    raw_parse, _ = resolve_setting("PDF_PARSE_DEADLINE_SECONDS", dotenv,
                                   str(DEFAULT_PARSE_DEADLINE_SECONDS))
    host, _ = resolve_setting("CLAMD_HOST", dotenv, "127.0.0.1")
    raw_port, _ = resolve_setting("CLAMD_PORT", dotenv, "3310")
    raw_allowed, _ = resolve_setting("CLAMD_ALLOWED_HOSTS", dotenv, "")
    raw_attempts, _ = resolve_setting("PENDING_MAX_ATTEMPTS", dotenv, "3")
    raw_pending, _ = resolve_setting("PENDING_DEADLINE_SECONDS", dotenv, "1800")
    raw_delay, _ = resolve_setting("PENDING_RETRY_DELAY_SECONDS", dotenv, "5")
    try:
        scan_s = parse_deadline(raw_scan, "SCAN_DEADLINE_SECONDS")
        pdfid_s = parse_deadline(raw_pdfid, "PDFID_DEADLINE_SECONDS")
        parse_s = parse_deadline(raw_parse, "PDF_PARSE_DEADLINE_SECONDS")
        if scan_s > MAX_SCAN_DEADLINE_SECONDS:
            raise ValueError(f"SCAN_DEADLINE_SECONDS must be at most {MAX_SCAN_DEADLINE_SECONDS:g}")
        port = int(raw_port)
        retry = P.RetryPolicy(max_attempts=int(raw_attempts),
                              deadline_s=parse_deadline(raw_pending, "PENDING_DEADLINE_SECONDS"),
                              delay_s=float(raw_delay))
    except ValueError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    allowed = tuple(h.strip() for h in raw_allowed.split(",") if h.strip())

    if args.eicar_selftest:
        raw = eicar_selftest_email()
        print("Email (built in memory: --eicar-selftest)")
    else:
        with open(args.eml, "rb") as fh:  # read-only
            raw = fh.read()
    sha = hashlib.sha256(raw).hexdigest()
    if not args.eicar_selftest:
        print("Email")
    print(f"  size   : {len(raw):,} bytes")
    print(f"  sha256 : {sha}")
    if args.expect_sha256 is not None and sha != args.expect_sha256.lower():
        print("  [FAIL] SHA-256 differs from --expect-sha256")
        return 1

    run = runrecord.collect()
    commit = run["git"]["commit"] if "git" in run and isinstance(run["git"], dict) \
        and "commit" in run["git"] else None

    session = ScannerSession(host=host, port=port, deadline_s=scan_s,
                             allowed_hosts=allowed, git_commit=commit).start()
    d = session.describe()
    print(f"Scanner session (deadline {scan_s:g}s from {scan_src})")
    print(f"  trusted  : {d['trusted']}")
    print(f"  scanner  : {d['scanner']}")
    print(f"  image    : {d['clamd_image']}")
    print(f"  canary   : {d['canary']}")
    if d["loaded_settings"] is not None and "clamconf" in d["loaded_settings"]:
        cc = d["loaded_settings"]["clamconf"]
        for key in ("StreamMaxLength", "MaxFileSize", "MaxScanSize", "AlertExceedsMax"):
            print(f"  loaded {key:<16}: {cc[key] if key in cc else 'n/a'}")
    for prob in d["problems"]:
        print(f"  problem  : {prob}")

    res = P.process_email(raw, session=session, submitted_by=args.user,
                          pdfid_deadline_s=pdfid_s, parse_deadline_s=parse_s, retry=retry)
    door = res.door_receipt
    print(f"Door scan (whole email; retry policy {retry})")
    print(f"  verdict  : {door['verdict']}  codes={door['reason_codes']}  "
          f"{door['duration_ms']} ms  attempt {door['attempt']}  reply={door['clamd_reply']!r}")
    print(f"  sessions used: {len(res.sessions)}; scan attempts recorded: {len(res.scan_history)}")
    print(f"Ticket {res.ticket_id}")
    print(f"  status   : {res.status}")
    print(f"  lane     : {res.ticket_lane}  codes={res.ticket_codes}")

    failed = res.ticket_lane != GREEN
    if res.intake is not None:
        msg_index = {m.message_ref: i for i, m in enumerate(res.intake.messages)}
        print("Messages")
        for i, m in enumerate(res.intake.messages):
            print(f"  [{i}] pos={m.thread_position} {m.source:<11} depth={m.depth} "
                  f"id={_short(m.header_message_id, 40)}")
            print(f"       from={_short(m.header_from)}  date={m.header_date!r}")
        print("Parts (leaves)")
        for p in res.intake.leaves():
            rc = res.receipts[p.part_id]
            lane, codes = res.part_lanes[p.part_id] if p.part_id in res.part_lanes else (None, [])
            if lane not in (GREEN, AMBER):
                failed = True
            print(f"  {p.part_path:<8} msg[{msg_index[p.message_ref]}] {p.role:<10} "
                  f"{_short(p.filename, 28)!r}")
            print(f"           {p.declared_type} -> {p.detected_type}  {p.size:,} bytes  "
                  f"sha256={p.sha256[:16]}...")
            print(f"           scan={rc['verdict']} {rc['reason_codes']} attempt "
                  f"{rc['attempt'] if 'attempt' in rc else '-'}  lane={lane} {codes}  flags={p.flags}")
            if p.part_id in res.screens:
                sc = res.screens[p.part_id]
                print(f"           pdf screen={sc['lane']} {sc['reason_codes']}")
        if res.mentions:
            print("Attachments named in quoted text")
            for mn in res.mentions:
                print(f"  {mn.mentioned_name!r}: {mn.status} "
                      f"(msg[{msg_index[mn.message_ref]}], same-name parts: "
                      f"{len(mn.same_name_part_ids)})")
        same = sum(1 for r in res.recovery if r["identical"])
        print(f"Recovery from stored email bytes: {same}/{len(res.recovery)} byte-identical")
        if same != len(res.recovery):
            failed = True
        print(f"Content reads: {[(a['part_id'][:8], a['purpose']) for a in res.access_log]}")

    if args.json:
        out = {"sessions": [s.describe() for s in res.sessions], "ticket_id": res.ticket_id,
               "status": res.status, "ticket_lane": res.ticket_lane,
               "ticket_codes": res.ticket_codes, "door_receipt": door, "receipts": res.receipts,
               "scan_history": res.scan_history,
               "part_lanes": {k: list(v) for k, v in res.part_lanes.items()},
               "screens": res.screens, "recovery": res.recovery, "run_record": run}
        with open(args.json, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(out, fh, indent=2, default=str)

    if args.persist:
        from ticketgate import db, store
        s = db.settings(args.env_file)
        database = args.database or s["database"]
        with db.connect(s, database=database, role="app") as conn:
            store.persist(conn, raw, res, run)
        print(f"Stored ticket {res.ticket_id} in database {database!r} as tg_app")

    print()
    if args.eicar_selftest:
        from ticketgate.lanes import RED
        lanes = {p.filename: (res.part_lanes[p.part_id][0] if p.part_id in res.part_lanes else None)
                 for p in res.intake.leaves() if p.filename} if res.intake is not None else {}
        reads = [a for a in res.access_log
                 if res.intake is not None and a["purpose"] != "scan"
                 and any(p.filename == "eicar.com" and p.part_id == a["part_id"]
                         for p in res.intake.leaves())]
        ok = (door["verdict"] == "INFECTED" and res.ticket_lane == GREEN
              and "eicar.com" in lanes and lanes["eicar.com"] == RED
              and "notes.txt" in lanes and lanes["notes.txt"] == GREEN and not reads)
        print("SELF-TEST:", "PASS (EICAR part RED and never read; the other part GREEN)" if ok
              else f"FAIL lanes={lanes} reads={reads}")
        return 0 if ok else 1
    print("RESULT:", "NOT RELEASED (see lanes above)" if failed else "TICKET GREEN, ALL PARTS LANED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
