#!/usr/bin/env python3
"""Batch intake: every .eml in a folder goes through the gate, extraction, the
index build and the document checks (Task 8) into the database. No questions,
no LLM. Answering is a later,
separate step from the stored ticket:

    python -I scripts/ingest_batch.py --folder <dir> [--user U] [--watch [--interval S]]
        [--force | --reprocess] [--embedder worker|hash] [--extract-budget-seconds S]
    python -I scripts/answer_ticket.py --eml <file> --provider ... --reuse

Each email is independent: a failure is recorded and the batch goes on. The
stages are the ones answer_ticket.py runs before answering (gate_record,
route_extraction, run_build, validate_document), so lanes are honoured the same way: a ticket that
is not GREEN stops at the gate (stop record in out/<ticket>/), RED parts are
never released or read, AMBER parts are read and their chunks carry flags.

An email already stored for this user (same sha256) is skipped: a GREEN ticket
with a sealed build, or a ticket in another lane. A GREEN ticket without a
build (an earlier batch failed after the gate) is built, not gated again.
  --force      gate again: a new ticket even if the email is stored
  --reprocess  re-extract and re-index the stored GREEN ticket (after code
               changes): its frozen run is moved to work/superseded_runs/ and
               the PDF is extracted again; a new build is sealed
  --watch      poll the folder as a queue; a file is taken once it has not
               changed for --settle seconds; Ctrl-C ends the run

Summary: out/_batch/<run-id>/summary.json and summary.md (each email: file,
lane, ticket, build, pages, status, document issues by kind, seconds),
rewritten after every email. A failed document check is recorded with its
reason and does not fail the email; the issues themselves are in
quality_issues.json in the email's folder and in the database.
"""

from __future__ import annotations

import argparse
from collections import Counter
import glob
import json
import os
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (PROJECT_ROOT, os.path.join(PROJECT_ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import answer_ticket as AT  # noqa: E402
from ticketgate import db  # noqa: E402
from ticketgate import pack as P  # noqa: E402
from ticketgate import ragstore as R  # noqa: E402
from ticketgate import receipts as RC  # noqa: E402

log = AT.log


def stored_tickets(app, user: str, email_sha: str) -> list[tuple[str, str]]:
    """(ticket id, lane) of every ticket this user has for these email bytes, newest first."""
    return [(r[0], r[1]) for r in app.execute(
        "SELECT t.ticket_id::text, tg.ticket_lane(t.ticket_id) FROM tg.tickets t "
        "JOIN tg.ticket_access x ON x.ticket_id = t.ticket_id "
        "WHERE x.user_id = %s AND t.email_sha256 = %s ORDER BY t.created_at DESC", (user, email_sha)).fetchall()]


def pages_of(build_rep: dict | None) -> int | None:
    if build_rep is None or "m2_model" not in build_rep:
        return None
    return sum(v["n_pages"] for v in build_rep["m2_model"].values() if "n_pages" in v and v["n_pages"])


def ingest_one(eml: str, email_dir: str, args, s: dict, database: str) -> dict:
    """One email into the database. Never raises for an email-level failure (only Ctrl-C)."""
    t0 = time.perf_counter()
    rec: dict = {"file": os.path.basename(eml), "sha256": None, "status": None, "lane": None,
                 "ticket": None, "build_id": None, "pages": None, "seconds": None}
    stage = "read"
    conn = app = None
    try:
        rec["sha256"] = email_sha = AT.sha256_file(eml)
        stage = "lookup"
        conn = db.connect(s, database=database, role="worker")
        app = db.connect(s, database=database, role="app")
        stored = [] if args.force else stored_tickets(app, args.user, email_sha)
        green = [t for t, lane in stored if lane == "GREEN"]
        built = AT.find_reusable(app, conn, args.user, email_sha) if green else None
        ticket, note = None, None
        if args.reprocess:
            if not green:
                rec.update(status="skipped", lane=stored[0][1] if stored else None,
                           ticket=stored[0][0] if stored else None,
                           note="not stored as a GREEN ticket; nothing to reprocess")
                return rec
            ticket = built or green[0]
        elif built:
            rec.update(status="skipped", lane="GREEN", ticket=built, note="already stored with a sealed build")
            return rec
        elif green:
            ticket, note = green[0], "stored without a build; built now (not gated again)"
        elif stored:
            rec.update(status="skipped", lane=stored[0][1], ticket=stored[0][0], note="already stored")
            return rec
        os.makedirs(email_dir, exist_ok=True)
        if ticket is None:
            stage = "gate"
            g = AT.gate_record(eml, args.user, database, email_dir)
            rec.update(ticket=g["ticket_id"], lane=g["ticket_lane"])
            if "part_lanes" in g:
                rec["part_lanes"] = sorted(v[0] for v in g["part_lanes"].values() if v)
            ticket = AT.gate_outcome(g, email_dir, args.out_root)    # raises Stopped unless GREEN
        rec.update(ticket=ticket, lane="GREEN")
        stage = "extraction"
        tk = R.load_ticket(app, args.user, ticket)
        routes, frozen = AT.route_extraction(conn, args.user, ticket, tk, False, args.extract_budget_seconds,
                                             fresh=args.reprocess)
        RC.write_extraction_summary(email_dir, routes, {})
        stage = "build"
        rec["build_id"], build_rep = AT.run_build(ticket, args.user, database, frozen, args.embedder)
        rec.update(status="reprocessed" if args.reprocess else "stored", pages=pages_of(build_rep), note=note)
        # document checks (Task 8), stored with the build so later answers carry them; a failed
        # check is recorded, never a failed email (as in answer_ticket)
        stage = "validation"
        q = AT.validate_document(conn, app, args.user, ticket, rec["build_id"], email_dir, tk["part_release"],
                                 {pid: os.path.join(PROJECT_ROOT, r["run"]) for pid, r in routes.items() if "run" in r})
        rec["issues"] = q["counts"] if q["status"] == "complete" else f"check failed: {RC.scrub(q['reason'])}"
        return rec
    except AT.Stopped as exc:
        rec.update(status="stopped", stage="gate", reason=RC.scrub(str(exc.code)))
        return rec
    except (SystemExit, Exception) as exc:  # noqa: BLE001 - one email's failure never stops the batch
        reason = str(exc.code) if isinstance(exc, SystemExit) else f"{type(exc).__name__}: {exc}"
        rec.update(status="failed", stage=stage, reason=RC.scrub(reason))
        os.makedirs(email_dir, exist_ok=True)
        RC.write_stopped(email_dir, stage, reason)
        return rec
    finally:
        for c in (conn, app):
            if c is not None:
                c.close()
        rec["seconds"] = round(time.perf_counter() - t0, 3)
        log(f"{rec['file']}: {rec['status']} lane={rec['lane']} ticket={rec['ticket']} "
            f"pages={rec['pages']} {rec['seconds']} s" + (f" ({rec['reason']})" if "reason" in rec else ""))


def write_summary(batch_dir: str, head: dict, emails: list[dict]) -> dict:
    counts = dict(Counter(e["status"] for e in emails))
    doc = dict(head, counts=counts, emails=emails)
    with open(os.path.join(batch_dir, "summary.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=1, default=str)
    lines = [f"# Batch {head['batch_id']}", "", f"Mode: {head['mode']}. Counts: "
             + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), "",
             "| File | Lane | Ticket | Pages | Status | Document issues | Seconds | Note |",
             "|---|---|---|---|---|---|---|---|"]
    for e in emails:
        note = e["reason"] if "reason" in e else (e["note"] if "note" in e and e["note"] else "")
        issues = "" if "issues" not in e else e["issues"] if isinstance(e["issues"], str) else \
            (", ".join(f"{k} {v}" for k, v in sorted(e["issues"].items())) or "none")
        lines.append(f"| {e['file']} | {e['lane'] or ''} | {e['ticket'] or ''} | "
                     f"{'' if e['pages'] is None else e['pages']} | {e['status']} | {issues.replace('|', '/')} | "
                     f"{e['seconds']} | {note.replace('|', '/')} |")
    with open(os.path.join(batch_dir, "summary.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--folder", required=True)
    ap.add_argument("--user", default="answer-cli")
    ap.add_argument("--database", default=None)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="gate and store again even if the email is stored")
    mode.add_argument("--reprocess", action="store_true", help="re-extract and re-index stored GREEN tickets")
    ap.add_argument("--watch", action="store_true", help="poll the folder as a queue until Ctrl-C")
    ap.add_argument("--interval", type=float, default=30.0, help="--watch: seconds between polls")
    ap.add_argument("--settle", type=float, default=5.0, help="--watch: a file unchanged this long is taken")
    ap.add_argument("--embedder", choices=["worker", "hash"], default="worker")
    ap.add_argument("--extract-budget-seconds", type=float, default=3 * 3600)
    ap.add_argument("--out-root", default=os.path.join(PROJECT_ROOT, "out"))
    args = ap.parse_args(argv)
    if not os.path.isdir(args.folder):
        ap.error(f"--folder {args.folder!r} is not a folder")
    s = db.settings()
    database = args.database or s["database"]
    batch_id, batch_dir = P.new_run_dir(os.path.join(args.out_root, "_batch"))
    head = {"batch_id": batch_id, "folder": os.path.abspath(args.folder), "user": args.user,
            "mode": "reprocess" if args.reprocess else ("force" if args.force else "ingest"),
            "watch": args.watch, "started": RC.now_iso(), "finished": None}
    log(f"batch {batch_id}: {head['mode']} {args.folder}; summary in {os.path.relpath(batch_dir, PROJECT_ROOT)}")
    emails: list[dict] = []
    seen: set[tuple[str, float, int]] = set()
    try:
        while True:
            for f in sorted(glob.glob(os.path.join(args.folder, "*.eml"))):
                st = os.stat(f)
                key = (os.path.abspath(f), st.st_mtime, st.st_size)
                if key in seen:
                    continue
                if args.watch and time.time() - st.st_mtime < args.settle:
                    continue                    # maybe still being copied in; taken on a later poll
                seen.add(key)
                email_dir = os.path.join(batch_dir, f"{len(emails) + 1:03d}-{os.path.splitext(os.path.basename(f))[0][:40]}")
                emails.append(ingest_one(f, email_dir, args, s, database))
                write_summary(batch_dir, head, emails)
            if not args.watch:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        log("stopped by Ctrl-C")
    head["finished"] = RC.now_iso()
    doc = write_summary(batch_dir, head, emails)
    log(f"batch {batch_id}: {doc['counts']}")
    print(json.dumps({"batch_id": batch_id, "counts": doc["counts"],
                      "summary": os.path.relpath(os.path.join(batch_dir, "summary.md"), PROJECT_ROOT)}, indent=1))
    return 1 if "failed" in doc["counts"] else 0


if __name__ == "__main__":
    sys.exit(main())
