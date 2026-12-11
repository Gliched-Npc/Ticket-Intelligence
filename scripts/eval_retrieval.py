#!/usr/bin/env python3
"""Evaluate retrieval against a gold file of independently chosen evidence.

The gold file names the document (pdf_sha256) and email (email_sha256) it
was written for; the script refuses a ticket that does not hold both.
Metrics over questions that have expected evidence:
  hit@5 / hit@10   at least one expected item in the top 5 / 10 hits
  recall@5 / @10   share of expected items found in the top 5 / 10 hits
  MRR              1 / rank of the first expected item (0 if none in top k)
Questions with no expected evidence are scored separately: correct only if
the retriever returns "no evidence found".
Email context (always returned) is not counted; only ranked hits count.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ticketgate import db  # noqa: E402
from ticketgate import docmodel as D  # noqa: E402
from ticketgate import ragstore as R  # noqa: E402
from ticketgate import retrieve as RT  # noqa: E402
from ticketgate.embedding import HashEmbedder, WorkerEmbedder  # noqa: E402


def _norm(s: str | None) -> str:
    return D.clean_text(s or "").lower()


def matches(hit: dict, item: dict, chunks: dict) -> bool:
    if item["type"] == "email":
        if hit["kind"] != "email_message":
            return False
        c = chunks[hit["chunk_id"]]
        return c["meta"]["thread_position"] == item["thread_position"]
    if hit["page_physical"] != item["page"]:
        return False
    if "kinds" in item and hit["kind"] not in item["kinds"]:
        return False
    if "row_any" in item:
        label = _norm(hit["row_label"])
        if hit["kind"] == "table":
            label = _norm(hit["text"])        # whole-table chunk: any row label in its text
        if not any(_norm(x) in label for x in item["row_any"]):
            return False
    if "text_any" in item:
        text = _norm(hit["text"])
        if not any(_norm(x) in text for x in item["text_any"]):
            return False
    return True


def score(question: dict, result: dict, chunks: dict) -> dict:
    hits = result["hits"]
    exp = question["expected"]
    first_rank = None
    found_at = []
    for item in exp:
        r = None
        for i, h in enumerate(hits):
            if matches(h, item, chunks):
                r = i + 1
                break
        found_at.append(r)
        if r is not None and (first_rank is None or r < first_rank):
            first_rank = r
    n = len(exp)
    return {"found_at": found_at, "first_rank": first_rank,
            "hit@5": first_rank is not None and first_rank <= 5,
            "hit@10": first_rank is not None and first_rank <= 10,
            "recall@5": sum(1 for r in found_at if r is not None and r <= 5) / n if n else None,
            "recall@10": sum(1 for r in found_at if r is not None and r <= 10) / n if n else None,
            "rr": 1.0 / first_rank if first_rank else 0.0}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gold", required=True)
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--database", default=None)
    ap.add_argument("--embedder", choices=["worker", "hash"], default="worker")
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--out", default=None, help="JSON report path")
    args = ap.parse_args()

    with open(args.gold, encoding="utf-8") as fh:
        gold = json.load(fh)
    s = db.settings()
    conn = db.connect(s, database=args.database or s["database"], role="worker")
    emb = WorkerEmbedder() if args.embedder == "worker" else HashEmbedder()
    try:
        tk = conn.execute("SELECT email_sha256 FROM tg.tickets WHERE ticket_id = %s",
                          (R._u(args.ticket),)).fetchone()
        if tk is None or tk[0] != gold["email_sha256"]:
            raise SystemExit("gold file was written for another email")
        docs = conn.execute("SELECT part_sha256 FROM tg.read_documents(%s, %s)",
                            (args.user, R._u(args.ticket))).fetchall()
        if gold["document"]["pdf_sha256"] not in {d[0] for d in docs}:
            raise SystemExit("gold file was written for another document")
        rt = RT.Retriever(conn, args.user, args.ticket, emb, RT.RetrievalConfig(k=args.k))
        chunks = rt.chunks()
        rows = []
        for q in gold["questions"]:
            res = rt.retrieve(q["question"])
            sc = score(q, res, chunks) if q["expected"] else None
            rows.append({"id": q["id"], "tags": q["tags"], "status": res["status"],
                         "rounds": res["rounds"], "score": sc,
                         "expected": q["expected"],
                         "top": [RT.describe_hit(h) for h in res["hits"][:10]],
                         "top_pages": [h["page_physical"] for h in res["hits"][:10]],
                         "below_threshold": [RT.describe_hit(h) for h in
                                             (res["candidates_below_threshold"][:5]
                                              if "candidates_below_threshold" in res else [])],
                         "n_email_context": len(res["email_context"])})
        ans = [r for r in rows if r["score"] is not None]
        neg = [r for r in rows if r["score"] is None]
        n = len(ans)
        metrics = {
            "questions": len(rows), "answerable": n, "no_answer": len(neg),
            "hit@5": sum(r["score"]["hit@5"] for r in ans) / n if n else None,
            "hit@10": sum(r["score"]["hit@10"] for r in ans) / n if n else None,
            "recall@5": sum(r["score"]["recall@5"] for r in ans) / n if n else None,
            "recall@10": sum(r["score"]["recall@10"] for r in ans) / n if n else None,
            "MRR": sum(r["score"]["rr"] for r in ans) / n if n else None,
            "no_answer_correct": sum(1 for r in neg if r["status"] == RT.STATUS_NONE),
            "extra_rounds_used": sum(1 for r in rows if len(r["rounds"]) > 1),
            "failed_at_10": [r["id"] for r in ans if not r["score"]["hit@10"]],
            "partial_at_10": [r["id"] for r in ans if r["score"]["hit@10"] and r["score"]["recall@10"] < 1.0],
        }
        email9 = [r for r in ans if r["id"].startswith("Q")]
        if email9:
            metrics["email_questions"] = {
                "n": len(email9),
                "hit@5": sum(r["score"]["hit@5"] for r in email9) / len(email9),
                "hit@10": sum(r["score"]["hit@10"] for r in email9) / len(email9),
                "recall@10": sum(r["score"]["recall@10"] for r in email9) / len(email9),
                "MRR": sum(r["score"]["rr"] for r in email9) / len(email9)}
        report = {"when": dt.datetime.now(dt.timezone.utc).isoformat(), "gold": args.gold,
                  "ticket": args.ticket, "build_id": rt.build_id, "config": vars(rt.config),
                  "embedder": emb.info()["device"] if args.embedder == "worker" else "hash (test)",
                  "metrics": metrics, "questions": rows}
        out = args.out or os.path.join(PROJECT_ROOT, "work", "eval",
                                       f"retrieval_{args.ticket[:8]}_{dt.datetime.now():%Y%m%dT%H%M%S}.json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=1, default=str)
        print(json.dumps(metrics, indent=1))
        for r in rows:
            sc = r["score"]
            print(f"{r['id']:<4} {r['status']:<18} rounds={len(r['rounds'])} "
                  + (f"first_rank={sc['first_rank']} recall@10={sc['recall@10']:.2f} found_at={sc['found_at']}"
                     if sc else "no-answer question") + f" top_pages={r['top_pages']}")
        print("report:", os.path.relpath(out, PROJECT_ROOT))
        return 0
    finally:
        emb.close()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
