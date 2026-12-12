#!/usr/bin/env python3
"""Dashboard backend: database reads, the existing logged review path, and the
ask box. Run by the dashboard with the pipeline's own interpreter (it imports
ticketgate); prints one line "UIJSON:<json>" for the dashboard to read.

    python -I ui/backend.py texts  --ticket T --build B --ids a,b,c --user U
    python -I ui/backend.py board  --user U
    python -I ui/backend.py review --ticket T --part P --decision APPROVED|REJECTED --note N --user U
    python -I ui/backend.py ask    --ticket T --question Q --provider fake --embedder hash --user U --vault V

Only existing functions are called: ragstore.read_chunks (per-user access,
sealed build), store.review (the logged human review of an AMBER part), and
answering.run + pack.write (the answer path, with its verification, leak
guard and readback) for the ask box. Nothing here writes to the database
except store.review and the LLM call record written by answering.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import uuid

UI_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(UI_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_IDS = 300
MAX_TEXT = 20000


def emit(obj) -> None:
    print("UIJSON:" + json.dumps(obj, ensure_ascii=False, default=str), flush=True)


def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def connect(args, role: str):
    from ticketgate import db
    s = db.settings()
    return db.connect(s, database=args.database or s["database"], role=role)


def cmd_texts(args) -> dict:
    from ticketgate import ragstore as R
    ids = [i for i in args.ids.split(",") if UUID_RE.match(i)][:MAX_IDS]
    if not UUID_RE.match(args.ticket) or (args.build and not UUID_RE.match(args.build)) or not ids:
        return {"error": "bad arguments"}
    conn = connect(args, "worker")
    try:
        try:
            rows = R.read_chunks(conn, args.user, args.ticket, build_id=args.build or None, ids=ids)
        except Exception:  # noqa: BLE001 - no access, no sealed build, ticket not GREEN: nothing shown
            return {"error": "chunk text not available to this user (no access, or no sealed build)"}
        out = {}
        for r in rows:
            m = r["meta"] if isinstance(r["meta"], dict) else {}
            text = m["own_text"] if r["kind"] == "email_message" and "own_text" in m else r["text"]
            out[r["chunk_id"]] = {"text": str(text)[:MAX_TEXT], "truncated": len(str(text)) > MAX_TEXT,
                                  "kind": r["kind"], "page_physical": r["page_physical"]}
        return {"texts": out}
    finally:
        conn.close()


def cmd_board(args) -> dict:
    from ticketgate import store
    conn = connect(args, "app")
    try:
        tickets = []
        rows = conn.execute(
            "SELECT t.ticket_id::text, t.created_at, tg.ticket_lane(t.ticket_id), x.can_review "
            "FROM tg.tickets t JOIN tg.ticket_access x ON x.ticket_id = t.ticket_id AND x.user_id = %s "
            "ORDER BY t.created_at DESC LIMIT 200", (args.user,)).fetchall()
        for tid, created, lane, can_review in rows:
            door = conn.execute(
                "SELECT verdict, reason_codes FROM tg.scan_receipts WHERE ticket_id = %s AND target_kind = 'email' "
                "ORDER BY started_at DESC LIMIT 1", (tid,)).fetchone()
            tcodes = conn.execute(
                "SELECT reason_codes FROM tg.lane_decisions WHERE ticket_id = %s AND target_kind = 'ticket' "
                "ORDER BY decided_at DESC LIMIT 1", (tid,)).fetchone()
            t = {"ticket": tid, "created_at": created.isoformat(timespec="seconds"), "lane": lane,
                 "door_verdict": door[0] if door else None,
                 "door_reason_codes": list(door[1]) if door and door[1] else [],
                 "ticket_codes": list(tcodes[0]) if tcodes and tcodes[0] else [],
                 "can_review": bool(can_review), "parts": None}
            if lane == "GREEN":            # part detail only for a GREEN ticket
                last = {str(r[0]): (r[1], list(r[2] or []), bool(r[3])) for r in conn.execute(
                    "SELECT DISTINCT ON (part_id) part_id, verdict, reason_codes, transient FROM tg.scan_receipts "
                    "WHERE ticket_id = %s AND target_kind = 'part' ORDER BY part_id, started_at DESC",
                    (tid,)).fetchall()}
                parts = []
                for p in store.list_parts(conn, args.user, tid):
                    if p["kind"] != "leaf":
                        continue
                    pid = str(p["part_id"])
                    sc = last[pid] if pid in last else (None, [], False)
                    parts.append({"part_id": pid, "filename": p["filename"], "type": p["detected_type"],
                                  "size": p["size"], "lane": p["lane"], "scan": sc[0], "scan_codes": sc[1],
                                  "scan_transient": sc[2]})
                t["parts"] = parts
            tickets.append(t)
        ids = [t["ticket"] for t in tickets]
        audit = []
        if ids:
            for r in conn.execute(
                    "SELECT decided_at, ticket_id::text, target_kind, part_id::text, decision, actor_kind, decided_by, "
                    "reason_codes, note FROM tg.lane_decisions WHERE ticket_id = ANY(%s::uuid[]) "
                    "ORDER BY decided_at DESC LIMIT 300", (ids,)).fetchall():
                audit.append({"at": r[0].isoformat(timespec="seconds"), "ticket": r[1], "target": r[2],
                              "part": r[3][:8] if r[3] else "", "decision": r[4], "actor": r[5], "by": r[6],
                              "reason_codes": ", ".join(r[7] or []), "note": r[8] or ""})
        return {"tickets": tickets, "audit": audit}
    finally:
        conn.close()


def cmd_review(args) -> dict:
    from ticketgate import store
    if not UUID_RE.match(args.ticket) or not UUID_RE.match(args.part) \
            or args.decision not in ("APPROVED", "REJECTED"):
        return {"refused": "bad arguments"}
    conn = connect(args, "app")
    try:
        lane = conn.execute("SELECT tg.ticket_lane(%s::uuid)", (args.ticket,)).fetchone()[0]
        if lane != "GREEN":
            return {"refused": f"ticket lane is {lane}: no review"}
        door = conn.execute(
            "SELECT verdict FROM tg.scan_receipts WHERE ticket_id = %s AND target_kind = 'email' "
            "ORDER BY started_at DESC LIMIT 1", (args.ticket,)).fetchone()
        if not door or door[0] not in ("CLEAN", "INFECTED"):
            return {"refused": "the email scan is incomplete or failed: no review"}
        sc = conn.execute(
            "SELECT verdict, transient FROM tg.scan_receipts WHERE ticket_id = %s AND part_id = %s "
            "ORDER BY started_at DESC LIMIT 1", (args.ticket, args.part)).fetchone()
        if not sc or sc[0] != "CLEAN" or sc[1]:
            return {"refused": "the part's scan is incomplete or failed: no review"}
        try:
            store.review(conn, args.user, args.ticket, args.part, args.decision, args.note or None)
        except store.ReviewRefused as exc:
            return {"refused": str(exc)}
        except Exception:  # noqa: BLE001 - the database refused (guard trigger): report, never retry
            return {"refused": "the database refused the decision"}
        return {"ok": True}
    finally:
        conn.close()


class AskRetriever:
    """The ticket's sealed-build retriever, with the asked question added to the
    thread as one more message. Retrieval, evidence and everything after are
    the unchanged answer path."""

    def __init__(self, inner, extra: dict):
        self._inner = inner
        self._extra = extra

    @property
    def build_id(self):
        return self._inner.build_id

    def chunks(self):
        d = dict(self._inner.chunks())
        positions = [c["meta"]["thread_position"] for c in d.values() if c["kind"] == "email_message"]
        self._extra["meta"]["thread_position"] = (max(positions) + 1) if positions else 0
        d[self._extra["chunk_id"]] = self._extra
        return d

    def retrieve(self, q):
        return self._inner.retrieve(q)


def cmd_ask(args) -> dict:
    from ticketgate import answering, llm as L, pack as P, ragstore as R, retrieve as RT, runrecord
    q = " ".join(args.question.split())
    if not UUID_RE.match(args.ticket) or not q or len(q) > 500 or args.provider not in ("fake", "gemini", "ollama"):
        return {"error": "bad arguments"}
    profile = {"fake": "fake", "ollama": "ollama", "gemini": "testing"}[args.provider]
    if args.provider == "gemini" and args.profile:
        if args.profile not in ("testing", "live", "live_alt"):
            return {"error": "bad arguments"}
        profile = args.profile
    conn = connect(args, "worker")
    app = connect(args, "app")
    try:
        log("ask: loading")
        tk = R.load_ticket(app, args.user, args.ticket)
        rows = R.read_chunks(conn, args.user, args.ticket)
        if not rows:
            return {"error": "no sealed build for this ticket"}
        build_id = rows[0]["build_id"]
        from ticketgate.embedding import HashEmbedder, WorkerEmbedder
        from ticketgate.rerank import HashReranker, WorkerReranker
        emb = WorkerEmbedder() if args.embedder == "worker" else HashEmbedder()
        rer = WorkerReranker() if args.embedder == "worker" else HashReranker()
        now = dt.datetime.now(dt.timezone.utc)
        cid = str(uuid.uuid4())
        extra = {"chunk_id": cid, "build_id": build_id, "kind": "email_message", "message_ref": None,
                 "part_id": None, "document_id": None, "page_physical": None, "page_printed": None,
                 "text": q, "text_sha256": hashlib.sha256(q.encode("utf-8")).hexdigest(),
                 "quality_class": None, "quality_flags": [], "provenance": "dashboard question",
                 "meta": {"thread_position": 0, "header_from": "Dashboard question (local operator)",
                          "header_date_raw": now.strftime("%a, %d %b %Y %H:%M:%S +0000"),
                          "source": "dashboard", "header_message_id": f"<{cid}@dashboard.invalid>",
                          "own_text": q}}
        client = L.LLMClient(app, user_id=args.user, ticket_id=args.ticket, profile=profile, force=False)
        released = False

        def release():
            nonlocal released
            if not released:
                for w in (emb, rer):
                    if hasattr(w, "close"):
                        w.close()
                released = True
        try:
            rt = AskRetriever(RT.Retriever(conn, args.user, args.ticket, emb, RT.RetrievalConfig(rerank=True),
                                           build_id=build_id, reranker=rer), extra)
            log("ask: answering")
            try:
                result = answering.run(conn=conn, user_id=args.user, ticket_id=args.ticket, retriever=rt,
                                       client=client, log=log, after_retrieval=release)
            except (answering.AnsweringError, L.AllModelsFailed) as exc:
                return {"stopped": client.scrub(str(exc))}
        finally:
            release()
        mid = [m["id"] for m in result["thread"] if m["chunk_id"] == cid]
        ask_root = os.path.join(os.path.abspath(args.vault), "asks", args.ticket)
        os.makedirs(ask_root, exist_ok=True)
        run_id, out_dir = P.new_run_dir(ask_root)
        meta = {"email": {"sha256": None, "bytes": None}, "build_id": build_id,
                "parts": [dict(p.__dict__) for p in tk["parts"]],
                "messages": [dict(m.__dict__) for m in tk["messages"]],
                "disclosure": client.disclosure_record(), "conservation": None,
                "stage_seconds": {f"answer_{k}": v for k, v in result["times"].items()},
                "models": {"embedder": emb.info() if hasattr(emb, "info") else None,
                           "reranker": rer.info() if hasattr(rer, "info") else None},
                "run_record": runrecord.collect(), "frozen_runs": {}, "reproduce": []}
        log("ask: writing")
        doc = P.write(out_dir, result, meta, conn=conn, user_id=args.user, ticket_id=args.ticket)
        doc["run_id"] = run_id
        with open(os.path.join(out_dir, "answers.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(out_dir, "ask.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"question": q, "message_id": mid[0] if mid else None, "ticket": args.ticket,
                       "provider": args.provider, "asked_at": now.isoformat(timespec="seconds")}, fh)
        log("ask: done")
        return {"ticket": args.ticket, "run": run_id}
    finally:
        conn.close()
        app.close()


def cmd_stop(args) -> dict:
    """A job cancelled from the dashboard: stopped.json in its run folder and
    LATEST, through the existing receipts.stop_run (unchanged)."""
    from ticketgate import receipts
    run_re = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
    if not UUID_RE.match(args.ticket) or not args.out_root or not args.stage or len(args.stage) > 200:
        return {"error": "bad arguments"}
    out_root = os.path.abspath(args.out_root)
    run = None
    if args.run:
        if not run_re.match(args.run):
            return {"error": "bad arguments"}
        run_dir = os.path.join(out_root, args.ticket, args.run)
        if not os.path.isdir(run_dir):
            return {"error": "run folder not found"}
        run = (args.run, run_dir)
    run_id, _, rec = receipts.stop_run(out_root, args.ticket, args.stage, args.reason or "cancelled by user", run=run)
    return {"ok": True, "run": run_id, "stage": rec["stage"]}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["texts", "board", "review", "ask", "stop"])
    ap.add_argument("--user", required=True)
    ap.add_argument("--database", default=None)
    ap.add_argument("--vault", default=os.path.join(UI_DIR, "vault"))
    ap.add_argument("--ticket", default="")
    ap.add_argument("--build", default="")
    ap.add_argument("--ids", default="")
    ap.add_argument("--part", default="")
    ap.add_argument("--decision", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--question", default="")
    ap.add_argument("--provider", default="fake")
    ap.add_argument("--embedder", default="worker", choices=["worker", "hash"])
    ap.add_argument("--profile", default="")
    ap.add_argument("--run", default="")
    ap.add_argument("--stage", default="")
    ap.add_argument("--reason", default="")
    ap.add_argument("--out-root", default="")
    args = ap.parse_args()
    fn = {"texts": cmd_texts, "board": cmd_board, "review": cmd_review, "ask": cmd_ask,
          "stop": cmd_stop}[args.command]
    emit(fn(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
