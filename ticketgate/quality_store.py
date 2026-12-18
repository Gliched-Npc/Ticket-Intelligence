"""Storage and reading of document-quality runs (Task 8). The checks
themselves are pure functions in ticketgate.quality; this module only reads
a ticket's chunks and chart readings and writes the append-only rows of
migration 012."""

from __future__ import annotations

import json
import os
import time
import uuid

from ticketgate import quality as Q
from ticketgate import ragstore as R

CHECKS_VERSION = "task8-v1"


def chart_pairs(conn, user_id: str, ticket_id: str, build_id: str, chunks: list[dict]) -> list[tuple[dict, dict]]:
    """(chart chunk, latest stored reading) for every chart read in this build."""
    by_id = {c["chunk_id"]: c for c in chunks}
    rows = conn.execute("SELECT source_chunk_id, reading FROM tg.read_chart_readings(%s, %s, %s)",
                        (user_id, uuid.UUID(ticket_id), uuid.UUID(build_id))).fetchall()
    out, seen = [], set()
    for src, reading in rows:                       # newest per source chunk first
        sid = str(src)
        if sid in seen or sid not in by_id or not isinstance(reading, dict):
            continue
        seen.add(sid)
        out.append((by_id[sid], reading))
    return out


def store(app_conn, user_id: str, ticket_id: str, build_id: str, result: dict) -> str:
    """One quality run and its issues, in one transaction. Returns the run id."""
    vid = uuid.uuid4()
    with app_conn.transaction():
        app_conn.execute(
            "INSERT INTO tg.quality_runs (validation_id, ticket_id, build_id, created_by, checks_version, "
            "n_facts, n_issues, record) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (vid, uuid.UUID(ticket_id), uuid.UUID(build_id), user_id, CHECKS_VERSION, result["n_facts"],
             len(result["issues"]), json.dumps({"counts": result["counts"], "classes": result["classes"],
                                                "reread": result["reread"] if "reread" in result else None,
                                                "seconds": result["seconds"]}, default=str)))
        for i in result["issues"]:
            app_conn.execute(
                "INSERT INTO tg.quality_issues (issue_id, validation_id, ticket_id, build_id, issue_type, "
                "issue_class, issue_key, chunk_ids, pages, summary, issue) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (uuid.uuid4(), vid, uuid.UUID(ticket_id), uuid.UUID(build_id), i["type"], i["class"], i["key"],
                 [uuid.UUID(c) for c in i["chunk_ids"]], i["pages"], i["summary"][:2000],
                 json.dumps(i, default=str)))
    return str(vid)


def read_latest(conn, user_id: str, ticket_id: str) -> dict | None:
    """The latest run of a ticket and its issues, or None when never validated."""
    runs = conn.execute("SELECT validation_id, build_id, created_at, checks_version, n_facts, n_issues, record "
                        "FROM tg.read_quality_runs(%s, %s)", (user_id, uuid.UUID(ticket_id))).fetchall()
    if not runs:
        return None
    vid, bid, created, ver, nf, ni, rec = runs[-1]
    rows = conn.execute("SELECT issue FROM tg.read_quality_issues(%s, %s, %s)",
                        (user_id, uuid.UUID(ticket_id), vid)).fetchall()
    return {"validation_id": str(vid), "build_id": str(bid), "created_at": str(created), "checks_version": ver,
            "n_facts": nf, "n_issues": ni, "record": rec, "issues": [r[0] for r in rows]}


def _classes(issues: list[dict]) -> dict:
    out: dict = {}
    for i in issues:
        out[i["class"]] = (out[i["class"]] if i["class"] in out else 0) + 1
    return out


def run(read_conn, app_conn, user_id: str, ticket_id: str, build_id: str | None = None, *,
        out_dir: str | None = None, reread=None, similar=None, store_rows: bool = True) -> dict:
    """Validate a ticket's sealed build: read its chunks (and chart readings),
    run every check, optionally re-read the evidence (reread: callable(issues,
    chunks) -> receipt dict, which sets each issue's class), store a run and
    write quality_issues.json to out_dir. Returns the result."""
    t0 = time.perf_counter()
    chunks = R.read_chunks(read_conn, user_id, ticket_id, build_id=build_id)
    if not chunks:
        raise RuntimeError("no chunks to validate")
    build_id = chunks[0]["build_id"]
    pairs = chart_pairs(read_conn, user_id, ticket_id, build_id, chunks)
    res = Q.validate(chunks, pairs, similar=similar)
    if reread is not None:
        res["reread"] = reread(res["issues"], chunks)
    res["classes"] = _classes(res["issues"])
    res["seconds"] = round(time.perf_counter() - t0, 3)
    res["build_id"] = build_id
    if store_rows:
        res["validation_id"] = store(app_conn, user_id, ticket_id, build_id, res)
    if out_dir is not None:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "quality_issues.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({k: v for k, v in res.items()}, fh, ensure_ascii=False, indent=1, default=str)
    return res
