"""Run-folder receipts (Task 7): stop records, gate records, extraction
summaries and retrieval receipts.

Everything written here is scrubbed: no file-system paths and nothing shaped
like a key, password or connection string. Hashes (hex) are kept: they are
the receipts.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import uuid

from ticketgate import pack as P

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH_MARK = "[path]"
KEY_MARK = "[withheld]"

_PATH_PATTERNS = [
    re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|,;)\]]*"),                       # C:\... or C:/...
    re.compile(r"\\\\[^\s\"'<>|,;)\]]+"),                                  # \\server\share
    re.compile(r"(?<![\w.:/])/(?:home|Users|tmp|var|etc|mnt|opt|root|srv|private|c|d)/[^\s\"'<>|,;)\]]*"),
    re.compile(r"(?<![\w/\\])(?:work|out|ui|test_email|config|db|scripts|ticketgate|extraction|tests|"
               r"\.venv|_pending_\w+)[\\/][^\s\"'<>|,;)\]]*"),
]
_KEY_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),                                # Google API key shape
    re.compile(r"\bsk-[0-9A-Za-z_\-]{16,}"),
    re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s/:@]*:[^\s/@]*@\S*", re.IGNORECASE),   # URL with credentials
    re.compile(r"(?i)\b[\w\-]*(?:password|passwd|pwd|secret|token|api[_\-]?key)[\w\-]*\s*[=:]\s*\S+"),
    re.compile(r"\b(?:GEMINI_API_KEY|UI_TOKEN|POSTGRES_PASSWORD|TG_APP_PASSWORD|TG_WORKER_PASSWORD)\S*"),
]


def scrub(text) -> str:
    """Text with paths and key-shaped strings replaced."""
    if text is None:
        return ""
    s = str(text)
    for p in _KEY_PATTERNS:
        s = p.sub(KEY_MARK, s)
    for p in _PATH_PATTERNS:
        s = p.sub(PATH_MARK, s)
    return s


def scrub_obj(obj):
    """scrub() applied to every string (keys included) of a JSON-like value."""
    if isinstance(obj, dict):
        return {scrub(k): scrub_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_obj(v) for v in obj]
    if isinstance(obj, str):
        return scrub(obj)
    return obj


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


# --- R1 / R2: stop records ---------------------------------------------------------

def write_stopped(run_dir: str, stage: str, reason: str, *, extra: dict | None = None) -> dict:
    """stopped.json: stage, reason, time (UTC). 'stopped_at' repeats the stage
    for readers written before Task 7. extra is scrubbed too."""
    rec = {"stage": stage, "stopped_at": stage, "reason": scrub(reason), "time": now_iso()}
    if extra:
        for k, v in scrub_obj(extra).items():
            if k not in rec:
                rec[k] = v
    _write_json(os.path.join(run_dir, "stopped.json"), rec)
    return rec


def stop_run(out_root: str, ticket: str, stage: str, reason: str, *, pending_dir: str | None = None,
             run: tuple[str, str] | None = None, extra: dict | None = None) -> tuple[str, str, dict]:
    """Record a stop for a ticket: in its run folder (a new one unless run is
    given), with what the pending folder held (the gate record), and point
    out/<ticket>/LATEST at it. Returns (run_id, run_dir, stopped record)."""
    ticket_root = os.path.join(out_root, ticket)
    run_id, run_dir = run if run is not None else P.new_run_dir(ticket_root)
    if pending_dir is not None and os.path.isdir(pending_dir):
        for f in os.listdir(pending_dir):
            os.replace(os.path.join(pending_dir, f), os.path.join(run_dir, f))
        os.rmdir(pending_dir)
    rec = write_stopped(run_dir, stage, reason, extra=extra)
    P.set_latest(ticket_root, run_id, {"status": "stopped", "stage": stage, "reason": rec["reason"],
                                       "time": rec["time"]})
    return run_id, run_dir, rec


def gate_record(res, run_record: dict) -> dict:
    """The gate's JSON record of a pipeline result (scripts/verify_input.py --json)."""
    return {"sessions": [s.describe() for s in res.sessions], "ticket_id": res.ticket_id,
            "status": res.status, "ticket_lane": res.ticket_lane,
            "ticket_codes": res.ticket_codes, "door_receipt": res.door_receipt, "receipts": res.receipts,
            "scan_history": res.scan_history,
            "part_lanes": {k: list(v) for k, v in res.part_lanes.items()},
            "screens": res.screens, "recovery": res.recovery, "run_record": run_record}


# --- R3: extraction summary -------------------------------------------------------

_PROGRESS_TIMINGS = ("start_time", "end_time", "elapsed_h", "stage1_pages_done", "stage1_avg_s_per_page",
                     "stage1_avg_is_prior", "stage2_regions_done", "stage2_avg_s_per_region",
                     "stage2_avg_is_prior", "model_calls", "budget_hours", "vram_peak_over_baseline_mb")


def _load(path: str):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _frozen_part(run_dir: str) -> dict:
    fz = _load(os.path.join(run_dir, "FROZEN.json"))
    prog = _load(os.path.join(run_dir, "progress.json"))
    tabs = _load(os.path.join(run_dir, "tables_summary.json"))
    man = _load(os.path.join(run_dir, "manifest.json"))
    out: dict = {"pages": None, "frozen_result_files": None, "tables": None, "timings": None,
                 "models": [], "errors": None, "stage": None}
    if isinstance(fz, dict):
        out["frozen_result_files"] = fz["n_result_files"] if "n_result_files" in fz else None
        out["models"] = sorted(fz["pins"]) if "pins" in fz and isinstance(fz["pins"], dict) else []
        out["frozen_at"] = fz["frozen_at"] if "frozen_at" in fz else None
    if isinstance(prog, dict):
        out["pages"] = prog["pages_total"] if "pages_total" in prog else None
        out["ocr_pages"] = prog["ocr_pages_in_this_run"] if "ocr_pages_in_this_run" in prog else None
        out["routes"] = prog["route_counts"] if "route_counts" in prog else None
        out["timings"] = {k: prog[k] for k in _PROGRESS_TIMINGS if k in prog}
        out["errors"] = len(prog["errors"]) if "errors" in prog and isinstance(prog["errors"], list) else None
        out["stage"] = prog["stage"] if "stage" in prog else None
    if out["pages"] is None and isinstance(man, dict) and "pages_pypdf" in man:
        out["pages"] = man["pages_pypdf"]
    if isinstance(tabs, list):
        esc = sum(1 for t in tabs if isinstance(t, dict) and "decision" in t
                  and str(t["decision"]).startswith("escalate"))
        out["tables"] = {"n": len(tabs), "escalated": esc}
    return out


def extraction_summary(routes: dict, stage_seconds: dict) -> dict:
    """Per released PDF part: route, pages, tables, timings and model names.
    Frozen runs are read from disk; no path, file name or log line is copied."""
    parts = {}
    for pid, r in routes.items():
        e: dict = {"route": r["route"], "sha256": r["sha256"] if "sha256" in r else None}
        if "run" in r:
            d = r["run"] if os.path.isabs(r["run"]) else os.path.join(PROJECT_ROOT, r["run"])
            e.update(_frozen_part(d))
        elif r["route"] == "native text layer":
            e.update({"pages": r["n_pages"] if "n_pages" in r else None,
                      "pages_needing_ocr": len(r["pages_needing_ocr"]) if "pages_needing_ocr" in r else None,
                      "tables": None, "timings": None, "models": [],
                      "note": "text layer read in the build stage; no OCR, no table detection model"})
        else:
            e.update({"pages": None, "tables": None, "timings": None, "models": []})
        parts[pid] = e
    return scrub_obj({"generated_at": now_iso(), "stage_seconds": dict(stage_seconds), "parts": parts})


def write_extraction_summary(run_dir: str, routes: dict, stage_seconds: dict) -> dict:
    s = extraction_summary(routes, stage_seconds)
    _write_json(os.path.join(run_dir, "extraction_summary.json"), s)
    return s


# --- R4: retrieval receipts -------------------------------------------------------

def retrieval_receipts(result: dict) -> list[dict]:
    """One receipt per question from ticketgate.answering.run()'s result: the
    candidate ranks and scores, the rounds and the timings. The question text
    is kept as a hash; chunk text is never copied."""
    qtext = {q["qid"]: q["quote"] for q in result["extraction"]["questions"]}
    out = []
    for q in result["extraction"]["questions"]:
        qid = q["qid"]
        if qid not in result["retrieval"]:
            continue
        r = result["retrieval"][qid]
        out.append({
            "qid": qid,
            "query_sha256": hashlib.sha256(qtext[qid].encode("utf-8")).hexdigest(),
            "top_weak": r["top_weak"], "rerank": r["rerank"],
            "rounds": r["round_log"] if "round_log" in r else [],
            "candidates": [{"rank": h["rank"], "chunk_id": h["chunk_id"], "kind": h["kind"],
                            "page_physical": h["page_physical"], "scores": h["scores"]} for h in r["hits"]],
            "timings_ms": r["timings_ms"] if "timings_ms" in r else {}})
    return scrub_obj(out)


def store_retrieval_receipts(app_conn, user_id: str, ticket_id: str, build_id: str, run_id: str,
                             receipts: list[dict]) -> int:
    """Insert one append-only row per receipt (tg.retrieval_receipts)."""
    with app_conn.transaction():
        for r in receipts:
            app_conn.execute(
                "INSERT INTO tg.retrieval_receipts (receipt_id, ticket_id, build_id, run_id, qid, created_by, "
                "query_sha256, receipt) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (uuid.uuid4(), uuid.UUID(ticket_id), uuid.UUID(build_id), run_id, r["qid"], user_id,
                 r["query_sha256"], json.dumps(r, default=str)))
    return len(receipts)


def write_retrieval_receipts(run_dir: str, run_id: str, build_id: str, receipts: list[dict]) -> None:
    _write_json(os.path.join(run_dir, "retrieval_receipts.json"),
                {"run_id": run_id, "build_id": build_id, "generated_at": now_iso(), "receipts": receipts})
