#!/usr/bin/env python3
"""One command: raw .eml -> gate -> extraction -> chunks/embeddings/storage ->
questions -> evidence -> one answering call -> Python verification -> pack.

    python -I scripts/answer_ticket.py --eml <file> --provider <fake|gemini|ollama|offline>
        [--profile testing|live|live_alt|live_helium] --questions auto [--user U] [--reuse] [--force]

Stages:
  1. gate        scripts/verify_input.py --persist (scan, intake, lanes). Only a
                 GREEN ticket goes on. --reuse skips stages 1-3 when this user
                 already has a GREEN ticket for the same email bytes with a sealed
                 build.
  2. extraction  per released PDF part (bytes through the release gate):
                 a frozen run whose pinned PDF hash matches -> bound as is;
                 else every page has a text layer -> NativeTextAdapter (in stage 3);
                 per-page routes from the PDF screen (page_routes, when stored)
                 decide: SCANNED pages need OCR, MIXED ones for their pictures and
                 drawn charts; TEXT/BLANK pages are text pages; screens without the field
                 use the text-layer check as before;
                 else (scanned pages) -> the extraction controller (work/extract)
                 runs on it as a detached process with a time budget; its progress
                 file is polled; then audit --select and freeze; the new frozen run
                 is bound in stage 3. Over budget or failed -> stop (fail closed).
  3. build       scripts/build_index.py (model, chunks, embeddings, storage, checks)
  4. answer      ticketgate.answering.run (call 1 extract, retrieval, pack, call 2,
                 verification, readback)
  5. pack        out/<ticket>/<run-id>/answers.json, answers.md, review.md, pages/*.png;
                 a new run directory every time (never overwritten); out/<ticket>/LATEST
                 and latest.json point at the newest run

--provider fake never touches the network. --provider gemini uses the profile's
chain from config/llm.json (testing = Flash-Lite; live = Flash). The key is read
from GEMINI_API_KEY (environment or .env) and is never printed.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import glob
import hashlib
import inspect
import json
import os
import subprocess
import sys
import tempfile
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ticketgate import answering  # noqa: E402
from ticketgate import db  # noqa: E402
from ticketgate.isolated import IsolatedFailure  # noqa: E402
from ticketgate import llm as L  # noqa: E402
from ticketgate import pack as P  # noqa: E402
from ticketgate import ragstore as R  # noqa: E402
from ticketgate import receipts as RC  # noqa: E402
from ticketgate import retrieve as RT  # noqa: E402
from ticketgate import runrecord  # noqa: E402
from ticketgate import store  # noqa: E402

PY = sys.executable
EXTRACT_DIR = os.path.join(PROJECT_ROOT, "work", "extract")
EXTRACT_PY = os.path.join(PROJECT_ROOT, "work", ".venv", "Scripts", "python.exe")
RUNS_DIR = os.path.join(PROJECT_ROOT, "work", "extract_runs")
INPUTS_DIR = os.path.join(PROJECT_ROOT, "work", "extract_inputs")
TEXT_LAYER_MIN_CHARS = 100        # a page with fewer non-space characters and an image needs OCR


def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def git_commit() -> dict:
    def run(*a):
        return subprocess.run(["git", *a], cwd=PROJECT_ROOT, capture_output=True, text=True).stdout.strip()
    return {"commit": run("rev-parse", "HEAD"), "dirty": bool(run("status", "--porcelain"))}


# --- stage 1 ------------------------------------------------------------------

def find_reusable(app, conn, user: str, email_sha: str) -> str | None:
    rows = app.execute(
        "SELECT t.ticket_id::text FROM tg.tickets t JOIN tg.ticket_access x ON x.ticket_id = t.ticket_id "
        "WHERE x.user_id = %s AND t.email_sha256 = %s AND tg.ticket_lane(t.ticket_id) = 'GREEN' "
        "ORDER BY t.created_at DESC", (user, email_sha)).fetchall()
    for (tid,) in rows:
        try:
            if R.read_chunks(conn, user, tid):
                return tid
        except Exception:  # noqa: BLE001 - no sealed build or no access: not reusable
            continue
    return None


class TicketRefused(SystemExit):
    """--ticket names a ticket that cannot be reused."""


def select_ticket(app, conn, user: str, email_sha: str, ticket: str) -> str:
    """The ticket named by --ticket, if this user may reuse it for this email:
    the user has access, it is the same email, it is GREEN and has a sealed build."""
    import uuid
    try:
        tid = str(uuid.UUID(ticket))
    except ValueError:
        raise TicketRefused(f"--ticket {ticket!r} is not a ticket id") from None
    row = app.execute(
        "SELECT t.email_sha256, tg.ticket_lane(t.ticket_id) FROM tg.tickets t "
        "JOIN tg.ticket_access x ON x.ticket_id = t.ticket_id WHERE x.user_id = %s AND t.ticket_id = %s",
        (user, uuid.UUID(tid))).fetchone()
    if row is None:
        raise TicketRefused(f"--ticket {tid}: no such ticket, or user {user!r} has no access to it")
    if row[0] != email_sha:
        raise TicketRefused(f"--ticket {tid} is for a different email than --eml")
    if row[1] != "GREEN":
        raise TicketRefused(f"--ticket {tid} is not GREEN (lane {row[1]})")
    try:
        chunks = R.read_chunks(conn, user, tid)
    except Exception as exc:  # noqa: BLE001 - no sealed build or no access: refused
        raise TicketRefused(f"--ticket {tid} has no sealed build ({type(exc).__name__})") from None
    if not chunks:
        raise TicketRefused(f"--ticket {tid} has no sealed build")
    return tid


class Stopped(SystemExit):
    """A stop whose stopped.json and LATEST are already written."""


def gate_outcome(g: dict, pending_dir: str, out_root: str) -> str:
    """The ticket id if the gate released it. Otherwise the ticket still gets a
    run folder: the gate record moves there from the pending folder, with
    stopped.json, and LATEST points at it; then stop."""
    if g["ticket_lane"] == "GREEN":
        return g["ticket_id"]
    msg = f"ticket {g['ticket_id']} lane {g['ticket_lane']}: nothing is released; stop"
    os.makedirs(pending_dir, exist_ok=True)
    gpath = os.path.join(pending_dir, "gate.json")
    if not os.path.isfile(gpath):                     # the gate record always goes with the stop
        with open(gpath, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(g, fh, indent=2, default=str)
    run_id, run_dir, _ =RC.stop_run(out_root, g["ticket_id"], "gate", msg, pending_dir=pending_dir)
    log(f"stop record: {os.path.relpath(os.path.join(run_dir, 'stopped.json'), PROJECT_ROOT)}")
    raise Stopped(msg)


def run_gate(eml: str, user: str, database: str, out_dir: str, out_root: str) -> str:
    return gate_outcome(gate_record(eml, user, database, out_dir), out_dir, out_root)


def gate_record(eml: str, user: str, database: str, out_dir: str) -> dict:
    """scripts/verify_input.py --persist on one email; its gate.json and gate.log go to out_dir."""
    jpath = os.path.join(out_dir, "gate.json")
    cmd = [PY, "-I", os.path.join(PROJECT_ROOT, "scripts", "verify_input.py"), "--eml", eml,
           "--persist", "--user", user, "--database", database, "--json", jpath]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    with open(os.path.join(out_dir, "gate.log"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(p.stdout + "\n" + p.stderr)
    if not os.path.isfile(jpath):
        raise SystemExit(f"gate failed (exit {p.returncode}); see {out_dir}/gate.log")
    with open(jpath, encoding="utf-8") as fh:
        return json.load(fh)


# --- stage 2 ------------------------------------------------------------------

def frozen_runs() -> dict[str, str]:
    """pdf sha256 -> frozen run directory, for every frozen run on disk."""
    out = {}
    pats = [os.path.join(PROJECT_ROOT, "work", "extract_run*", "FROZEN.json"),
            os.path.join(RUNS_DIR, "*", "FROZEN.json")]
    for pat in pats:
        for f in sorted(glob.glob(pat)):
            try:
                sha = json.load(open(f, encoding="utf-8"))["pdf_sha256"]
            except (OSError, KeyError, ValueError):
                continue
            if sha not in out:
                out[sha] = os.path.dirname(f)
    return out


def chart_images(run_for_part: dict[str, str]):
    """chunk -> its chart image, from the frozen run of its part (part id -> run directory)."""
    def image_for_chunk(chunk):
        """The chart's crop from its frozen run, only if it hashes to the pinned value."""
        m = chunk["meta"]["chart"] if "chart" in chunk["meta"] else {}
        if chunk["part_id"] not in run_for_part or "crop" not in m or not m["crop"] \
                or "crop_sha256" not in m or not m["crop_sha256"]:
            return None
        path = os.path.join(run_for_part[chunk["part_id"]], *m["crop"].split("/"))
        if not os.path.isfile(path) or sha256_file(path) != m["crop_sha256"]:
            return None
        with open(path, "rb") as fh:
            return "image/png", fh.read()
    return image_for_chunk


def needs_ocr(data: bytes) -> dict:
    """Pages with too little text and an image. Parsed in an isolated worker
    with a deadline (ticketgate.isolated); raises isolated.IsolatedFailure."""
    from ticketgate import isolated
    return isolated.pages_needing_ocr(data, TEXT_LAYER_MIN_CHARS)


PAGE_ROUTES = ("TEXT", "MIXED", "SCANNED", "BLANK")


def screen_page_routes(conn, user: str, ticket: str, part_id: str) -> dict | None:
    """The per-page routes the PDF screen stored for this part (result ->
    'page_routes'), or None for screens written before the field existed or
    whose routing failed."""
    import uuid
    row = conn.execute(
        "SELECT s.result -> 'page_routes' FROM tg.pdf_screens s "
        "JOIN tg.ticket_access x ON x.ticket_id = s.ticket_id AND x.user_id = %s "
        "WHERE s.ticket_id = %s AND s.part_id = %s ORDER BY s.created_at DESC LIMIT 1",
        (user, uuid.UUID(ticket), uuid.UUID(part_id))).fetchone()
    return row[0] if row is not None else None


def hybrid_pages(info: dict, page_routes) -> dict:
    """Which pages need OCR. A valid page_routes from the screen ({"n_pages",
    "pages": [{"page", "route"}, ...], ...}, one known route per page) decides
    per page: SCANNED pages need OCR, and MIXED ones for their pictures and drawn
    charts; TEXT and BLANK pages are read from the text layer. Anything else (absent, None, other page count, unknown
    route): the text-layer check's own pages_needing_ocr, exactly as before."""
    n = info["n_pages"]
    if not (isinstance(page_routes, dict) and "n_pages" in page_routes and page_routes["n_pages"] == n
            and "pages" in page_routes and isinstance(page_routes["pages"], list)):
        return info
    by_page = {}
    for pg in page_routes["pages"]:
        if not (isinstance(pg, dict) and "page" in pg and "route" in pg and pg["route"] in PAGE_ROUTES):
            return info
        by_page[pg["page"]] = pg["route"]
    if sorted(by_page) != list(range(1, n + 1)):
        return info
    routes = [by_page[i] for i in range(1, n + 1)]
    ocr = [i for i in range(1, n + 1) if by_page[i] in ("SCANNED", "MIXED")]
    return dict(info, pages_needing_ocr=ocr, page_routes=routes,
                text_pages=[i for i in range(1, n + 1) if i not in ocr])


def run_controller(data: bytes, sha: str, budget_s: float, poll_s: float = 10.0) -> str:
    os.makedirs(INPUTS_DIR, exist_ok=True)
    os.makedirs(RUNS_DIR, exist_ok=True)
    pdf_path = os.path.join(INPUTS_DIR, f"{sha}.pdf")
    if not os.path.isfile(pdf_path) or sha256_file(pdf_path) != sha:
        with open(pdf_path, "wb") as fh:
            fh.write(data)
    if sha256_file(pdf_path) != sha:
        raise SystemExit("written PDF does not match its hash")
    run_dir = os.path.join(RUNS_DIR, sha[:16])
    os.makedirs(run_dir, exist_ok=True)
    logf = open(os.path.join(run_dir, "controller_stdout.log"), "a", encoding="utf-8")
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    cmd = [EXTRACT_PY, "-I", os.path.join(EXTRACT_DIR, "controller.py"), "--run", run_dir, "--pdf", pdf_path,
           "--budget-hours", f"{budget_s / 3600:.4f}"]
    log(f"extraction controller started (detached) on {run_dir}, budget {budget_s:.0f} s")
    proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, creationflags=flags, cwd=EXTRACT_DIR)
    deadline = time.monotonic() + budget_s
    last = None
    while proc.poll() is None:
        if time.monotonic() > deadline:
            proc.kill()
            raise SystemExit(f"extraction over its time budget ({budget_s:.0f} s); stopped (fail closed)")
        time.sleep(poll_s)
        prog = os.path.join(run_dir, "progress.json")
        if os.path.isfile(prog):
            try:
                pj = json.load(open(prog, encoding="utf-8"))
                line = f"stage {pj['stage'] if 'stage' in pj else '?'}"
                if line != last:
                    log(f"extraction progress: {line}")
                    last = line
            except (OSError, ValueError):
                pass
    logf.close()
    if proc.returncode != 0:
        raise SystemExit(f"extraction controller exit code {proc.returncode}; see {run_dir}")
    for step in (["audit.py", run_dir, "--select"], ["freeze.py", run_dir]):
        p = subprocess.run([EXTRACT_PY, "-I", os.path.join(EXTRACT_DIR, step[0]), *step[1:]],
                           capture_output=True, text=True, encoding="utf-8", cwd=EXTRACT_DIR)
        with open(os.path.join(run_dir, f"{step[0]}.log"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(p.stdout + "\n" + p.stderr)
        if p.returncode != 0:
            raise SystemExit(f"{step[0]} failed (exit {p.returncode}); see {run_dir}")
    return run_dir


SUPERSEDED_DIR = os.path.join(PROJECT_ROOT, "work", "superseded_runs")


def supersede_run(run_dir: str) -> str:
    """Move a frozen run out of the lookup (never deleted), so the PDF is extracted again."""
    if os.path.dirname(os.path.abspath(run_dir)) != os.path.abspath(RUNS_DIR):
        raise SystemExit(f"frozen run {os.path.relpath(run_dir, PROJECT_ROOT)} is outside work/extract_runs; "
                         "move it aside by hand to extract again")
    os.makedirs(SUPERSEDED_DIR, exist_ok=True)
    dest = os.path.join(SUPERSEDED_DIR, f"{os.path.basename(run_dir)}-{dt.datetime.now():%Y%m%dT%H%M%S}")
    os.replace(run_dir, dest)
    log(f"extraction: frozen run moved to {os.path.relpath(dest, PROJECT_ROOT)}")
    return dest


def route_extraction(conn, user: str, ticket: str, tk: dict, reused: bool, budget_s: float,
                     fresh: bool = False) -> tuple[dict, list[str]]:
    """Stage 2 for every released PDF part: (routes per part id, frozen run dirs to bind).
    fresh: a matching frozen run is superseded and the PDF extracted again (batch --reprocess)."""
    routes: dict = {}
    frozen_bound: list[str] = []
    known = frozen_runs()
    for p in tk["parts"]:
        if p.kind != "leaf" or p.detected_family != "pdf" or p.duplicate_of is not None:
            continue
        if tk["part_release"][p.part_id] is None:
            routes[p.part_id] = {"filename": p.filename, "route": "not released"}
            continue
        data = store.fetch_released_part(conn, user, ticket, p.part_id)
        sha = hashlib.sha256(data).hexdigest()
        if sha in known and fresh:
            supersede_run(known.pop(sha))
        if sha in known:
            routes[p.part_id] = {"filename": p.filename, "sha256": sha, "route": "frozen run",
                                 "run": os.path.relpath(known[sha], PROJECT_ROOT)}
            frozen_bound.append(known[sha])
            continue
        try:
            info = hybrid_pages(needs_ocr(data), screen_page_routes(conn, user, ticket, p.part_id))
        except IsolatedFailure as e:
            # not read here; build_index records the part as not read with its own reason
            routes[p.part_id] = {"filename": p.filename, "sha256": sha, "route": f"not read: {e}"}
            continue
        if not info["pages_needing_ocr"]:
            routes[p.part_id] = {"filename": p.filename, "sha256": sha, "route": "native text layer", **info}
            continue
        routes[p.part_id] = {"filename": p.filename, "sha256": sha, "route": "extraction controller", **info}
        if reused:
            raise SystemExit("a scanned PDF has no frozen run, but the build is being reused; run without --reuse")
        d = run_controller(data, sha, budget_s)
        routes[p.part_id]["run"] = os.path.relpath(d, PROJECT_ROOT)
        frozen_bound.append(d)
    for r in routes.values():
        per_page = (f" (per page: {len(r['pages_needing_ocr'])} scanned pages OCR, "
                    f"{len(r['text_pages'])} text pages from the text layer)") if "text_pages" in r else ""
        log(f"extraction: {r['filename']}: {r['route']}{per_page}")
    return routes, frozen_bound


# --- stage 3 ------------------------------------------------------------------

def run_build(ticket: str, user: str, database: str, frozen: list[str], embedder: str) -> tuple[str, dict]:
    cmd = [PY, "-I", os.path.join(PROJECT_ROOT, "scripts", "build_index.py"), "--ticket", ticket,
           "--user", user, "--database", database, "--embedder", embedder]
    for d in frozen:
        cmd += ["--frozen-run", d]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise SystemExit(f"build failed (exit {p.returncode}):\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}")
    i = p.stdout.rindex('{\n "build_id"')
    out = json.loads(p.stdout[i:])
    rep = json.load(open(os.path.join(PROJECT_ROOT, out["run_dir"], "report.json"), encoding="utf-8"))
    for reader in rep["table_reader"].values() if "table_reader" in rep else []:
        if reader.startswith("spacing rules"):
            log(f"WARNING tables: Docling was not used, the older, less accurate reader was ({reader[15:]})")
    for why in rep["text_layer_pages"].values() if "text_layer_pages" in rep else []:
        log(f"WARNING tables: the PDF's own text and tables were not read, only the scanned-page reading is stored ({why})")
    return out["build_id"], rep


def build_report_for(ticket: str, build_id: str) -> dict | None:
    for f in sorted(glob.glob(os.path.join(PROJECT_ROOT, "work", "index_runs", f"{ticket[:8]}-*", "report.json"))):
        rep = json.load(open(f, encoding="utf-8"))
        if "m6_store" in rep and rep["m6_store"]["build_id"] == build_id:
            return rep
    return None


def may_send_identifier_images(cfg: dict, provider: str, replay_only: bool) -> bool:
    """Crops of a page leave only when config/llm.json switches it on."""
    q = cfg["document_quality"] if "document_quality" in cfg else {}
    return provider != "fake" and not replay_only and "gemini_tiebreaker" in q and q["gemini_tiebreaker"] is True


def conservation_summary(rep: dict | None) -> dict:
    if rep is None:
        return {"note": "build report not found on disk; the seal in tg.build_seals holds the record"}
    m3 = rep["m3_chunks"]
    return {"build_run_dir": rep["run_dir"], "sealed": rep["sealed"] if "sealed" in rep else None,
            "model": {pid: {k: v[k] for k in v if k in ("adapter", "n_pages", "source_words", "block_words",
                                                       "problems", "block_kinds", "table_quality")}
                      for pid, v in rep["m2_model"].items()},
            "chunks": {"n_chunks": m3["n_chunks"], "kinds": m3["chunk_kinds"],
                       "quality": m3["chunk_quality_classes"],
                       "documents": {pid: {k: d[k] for k in d if k.startswith("n_") or k in ("uncovered", "words")}
                                     for pid, d in m3["documents"].items()},
                       "email": m3["email"]},
            "vectors": {k: rep["m5_embed"][k] for k in ("n", "dim", "finite", "not_unit", "bit_identical",
                                                       "max_abs_diff") if k in rep["m5_embed"]},
            "storage": {"readback": rep["m6_store"]["readback"], "identities": rep["m6_store"]["identities"],
                        "hnsw_recall_at_10": rep["m6_store"]["hnsw_recall_at_10"]["recall_mean"]},
            "table_reader": rep["table_reader"] if "table_reader" in rep else None,
            "frozen_verify": rep["frozen_verify"] if "frozen_verify" in rep else None}


class LazyWorker:
    """Starts the wrapped worker on first use; release() records its info and
    stats and stops it, so the GPU is free for a local LLM in call 2."""

    def __init__(self, factory):
        self._factory = factory
        self._obj = None
        self.final = None

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if self._obj is None:
            self._obj = self._factory()
        return getattr(self._obj, name)

    def warm(self) -> None:
        if self._obj is None:
            self._obj = self._factory()

    def release(self) -> None:
        if self._obj is None:
            return
        o = self._obj
        self.final = {"info": o.info(), "stats": o.stats(),
                      "truncated": o.truncated if hasattr(o, "truncated") else None}
        o.close()
        self._obj = None

    def summary(self) -> dict | None:
        if self._obj is not None:
            self.release()
        return self.final


# --- main ---------------------------------------------------------------------

def validate_document(conn, app, user: str, ticket: str, build_id: str, out_dir: str,
                      part_release: dict | None = None, runs: dict | None = None) -> dict:
    """Task 8 document checks over the stored build. Both spots of every
    conflict, failed total or broken reference are read again (PDF text layer
    and the local OCR worker) to tell a source inconsistency from an
    extraction error. A failure is recorded (status 'failed' with its
    reason), never a stop: answering goes on."""
    from ticketgate import quality_store as QS
    from ticketgate import reread as RR
    try:
        def pdf_bytes(part_id):
            if part_release is not None and part_id in part_release and part_release[part_id] is not None:
                return store.fetch_released_part(conn, user, ticket, part_id)
            return None
        dpi = QS.coord_dpi(conn, user, ticket)
        pages = RR.FrozenOcrPages(runs or {})
        readers = [("text_layer", QS.text_layer_reader(pdf_bytes, dpi, pages.orientation_for)),
                   ("paddleocr_vl", QS.ocr_reader(pdf_bytes, dpi, RR.WorkerReader(PROJECT_ROOT, log=log), pages))]
        res = QS.run(conn, app, user, ticket, build_id, out_dir=out_dir, reread=QS.make_reread(readers),
                     crops=QS.crop_writer(pdf_bytes, dpi, pages))
    except Exception as exc:      # recorded and shown; the run goes on
        log(f"document validation FAILED: {type(exc).__name__}: {exc}")
        return {"status": "failed", "reason": f"{type(exc).__name__}: {exc}", "issues": []}
    log(f"document validation: {len(res['issues'])} issues {res['counts']} in {res['seconds']}s")
    res["status"] = "complete"
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--eml", required=True)
    ap.add_argument("--provider", required=True, choices=["fake", "gemini", "ollama", "offline"])
    ap.add_argument("--profile", default=None, help="gemini: testing (default) | live | live_alt | live_helium")
    ap.add_argument("--questions", default="auto", choices=["auto"])
    ap.add_argument("--user", default="answer-cli")
    ap.add_argument("--database", default=None)
    ap.add_argument("--reuse", action="store_true", help="reuse a GREEN ticket with a sealed build")
    ap.add_argument("--ticket", default=None,
                    help="with --reuse: reuse this ticket (refused if it has no sealed build, is for another "
                         "email or the user has no access) instead of the newest GREEN one for the email")
    ap.add_argument("--force", action="store_true", help="send even if an identical call is recorded")
    ap.add_argument("--embedder", choices=["worker", "hash"], default="worker")
    ap.add_argument("--no-rerank", action="store_true")
    ap.add_argument("--earlier-questions", choices=["skip", "answer"], default="skip",
                    help="skip (default): questions of earlier messages are answered only if the latest message "
                         "asks none or points to them; answer: every question of the thread (packs made before "
                         "13 Dec 2026, to replay them)")
    ap.add_argument("--retrieval", choices=["question+asks", "question"], default="question+asks",
                    help="question+asks (default): also search with each ask of a multi-part question, and add "
                         "the footnotes of retrieved tables; question: the whole question only (packs made "
                         "before 13 Dec 2026, to replay them)")
    ap.add_argument("--database-step", choices=["pick", "exact"], default="pick",
                    help="pick (default): the model names the stored table cell that answers a question and the "
                         "number is copied from the database; exact: only questions worded like the table (packs "
                         "made before 24 Dec 2026, to replay them)")
    ap.add_argument("--replay-only", action="store_true",
                    help="no network and no API key: token counts and answers only from recorded calls; "
                         "a call with no record stops the run (needs --reuse)")
    ap.add_argument("--no-fallback", action="store_true",
                    help="use only the profile's first model: if it fails, stop and report (no fallback model)")
    ap.add_argument("--read-charts", action="store_true",
                    help="send the chart that is a question's top evidence to a vision model (off by default; "
                         "capped per ticket in config/llm.json)")
    ap.add_argument("--evidence-k", type=int, default=None, help="default: the model's setting in config/llm.json, else 8")
    ap.add_argument("--extract-budget-seconds", type=float, default=3 * 3600)
    ap.add_argument("--out-root", default=os.path.join(PROJECT_ROOT, "out"))
    args = ap.parse_args()
    if args.ticket and not args.reuse:
        ap.error("--ticket needs --reuse")
    if args.replay_only and (args.force or not args.reuse):
        ap.error("--replay-only needs --reuse and excludes --force")
    profile = args.provider if args.provider != "gemini" else (args.profile or "testing")
    if args.provider == "gemini" and profile not in ("testing", "live", "live_alt", "live_helium"):
        ap.error("--profile must be testing, live, live_alt or live_helium for gemini")

    t_start = time.perf_counter()
    stage_s: dict[str, float] = {}
    s = db.settings()
    database = args.database or s["database"]
    eml = os.path.abspath(args.eml)
    email_sha = sha256_file(eml)
    email_size = os.path.getsize(eml)
    os.makedirs(args.out_root, exist_ok=True)
    tmp_out = tempfile.mkdtemp(prefix=f"_pending_{email_sha[:12]}_", dir=args.out_root)
    conn = db.connect(s, database=database, role="worker")
    app = db.connect(s, database=database, role="app")
    frozen_bound: list[str] = []
    stage, ticket, run = "gate", None, None        # run: (run_id, out_dir) once the ticket is known
    try:
        # 1. gate
        t0 = time.perf_counter()
        if args.reuse and args.ticket:
            ticket = select_ticket(app, conn, args.user, email_sha, args.ticket)
        else:
            ticket = find_reusable(app, conn, args.user, email_sha) if args.reuse else None
        reused = ticket is not None
        if reused:
            log(f"reusing ticket {ticket} (GREEN, sealed build)")
        else:
            log("gate: scan, intake, lanes")
            ticket = run_gate(eml, args.user, database, tmp_out, args.out_root)
            log(f"gate: ticket {ticket} GREEN")
        stage_s["gate"] = round(time.perf_counter() - t0, 3)
        ticket_root = os.path.join(args.out_root, ticket)
        run_id, out_dir = P.new_run_dir(ticket_root)       # never an earlier run's directory
        run = (run_id, out_dir)
        log(f"pack directory: {os.path.relpath(out_dir, PROJECT_ROOT)}")
        for f in os.listdir(tmp_out):
            os.replace(os.path.join(tmp_out, f), os.path.join(out_dir, f))
        os.rmdir(tmp_out)
        tk = R.load_ticket(app, args.user, ticket)
        # 2. extraction routing
        stage = "extraction"
        t0 = time.perf_counter()
        routes, frozen_bound = route_extraction(conn, args.user, ticket, tk, reused, args.extract_budget_seconds)
        stage_s["extraction"] = round(time.perf_counter() - t0, 3)
        RC.write_extraction_summary(out_dir, routes, stage_s)
        # 3. build
        stage = "build"
        t0 = time.perf_counter()
        if reused:
            build_id = R.read_chunks(conn, args.user, ticket)[0]["build_id"]
            build_rep = build_report_for(ticket, build_id)
        else:
            log("build: model, chunks, embeddings, storage, checks")
            build_id, build_rep = run_build(ticket, args.user, database, frozen_bound, args.embedder)
        log(f"build {build_id}")
        stage_s["build"] = round(time.perf_counter() - t0, 3)
        # document validation (Task 8): once per build, whatever is asked; never stops the run
        quality = validate_document(conn, app, args.user, ticket, build_id, out_dir, tk["part_release"],
                                    {pid: os.path.join(PROJECT_ROOT, r["run"]) for pid, r in routes.items() if "run" in r})
        stage_s["validation"] = quality["seconds"] if "seconds" in quality else None
        # 4. answer
        stage = "answering"
        t0 = time.perf_counter()
        from ticketgate.embedding import HashEmbedder, WorkerEmbedder
        from ticketgate.rerank import HashReranker, WorkerReranker
        emb = LazyWorker(WorkerEmbedder if args.embedder == "worker" else HashEmbedder)
        rer = None
        if not args.no_rerank:
            rer = LazyWorker(WorkerReranker if args.embedder == "worker" else HashReranker)

        def release_workers():
            emb.release()
            if rer is not None:
                rer.release()
        if args.embedder == "worker":
            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [pool.submit(emb.warm)]
                if rer is not None:
                    futs.append(pool.submit(rer.warm))
                for fut in futs:
                    fut.result()
        client = L.LLMClient(app, user_id=args.user, ticket_id=ticket, profile=profile, force=args.force,
                             no_fallback=args.no_fallback, replay_only=args.replay_only)
        try:
            rt = RT.Retriever(conn, args.user, ticket, emb, RT.RetrievalConfig(rerank=rer is not None),
                              build_id=build_id, reranker=rer)
            reader = None
            if args.read_charts:
                from ticketgate import charts as CH
                run_for_part = {pid: os.path.join(PROJECT_ROOT, r["run"]) for pid, r in routes.items() if "run" in r}
                reader = CH.ChartReader(app_conn=app, read_conn=conn, user_id=args.user, ticket_id=ticket,
                                        build_id=build_id, client=client, image_for_chunk=chart_images(run_for_part),
                                        max_calls=int(client.cfg["chart_reading"]["max_calls_per_ticket"]),
                                        log=log)
            try:
                result = answering.run(conn=conn, user_id=args.user, ticket_id=ticket, retriever=rt,
                                       client=client, evidence_k=args.evidence_k, log=log,
                                       after_retrieval=release_workers, chart_reader=reader,
                                       earlier_questions=args.earlier_questions,
                                       retrieval_mode=args.retrieval, quality_issues=quality["issues"],
                                       database_step=args.database_step)
            except (answering.AnsweringError, L.AllModelsFailed) as exc:
                _, _, stop = RC.stop_run(args.out_root, ticket, "answering", client.scrub(str(exc)), run=run,
                                         extra={"ticket": ticket, "build_id": build_id,
                                                "disclosure": client.disclosure_record(),
                                                "stage_seconds": stage_s})
                log(f"STOPPED (no answers written): {stop['reason']}")
                log(f"record: {os.path.relpath(os.path.join(out_dir, 'stopped.json'), PROJECT_ROOT)}")
                return 3
            es = emb.summary()
            rs = rer.summary() if rer is not None else None
            models = {"embedder": es["info"] if es else None, "reranker": rs["info"] if rs else None,
                      "embedder_stats": es["stats"] if es else None,
                      "reranker_stats": rs["stats"] if rs else None,
                      "reranker_truncated_pairs": rs["truncated"] if rs else None,
                      "llm": [{"key": sp.key, **sp.cfg} for sp in client.chain()]}
        finally:
            release_workers()
        stage_s.update({f"answer_{k}": v for k, v in result["times"].items()})
        stage_s["answer"] = round(time.perf_counter() - t0, 3)
        # identifier re-read: OCR identifiers in answers read again by a second local reader
        stage = "reread"
        t0 = time.perf_counter()
        from ticketgate import reread as RR
        rr_runs = {pid: os.path.join(PROJECT_ROOT, r["run"]) for pid, r in routes.items() if "run" in r}
        pdf_cache: dict[str, bytes | None] = {}

        def pdf_bytes_for(part_id: str) -> bytes | None:
            if part_id not in pdf_cache:
                if part_id in tk["part_release"] and tk["part_release"][part_id] is not None:
                    pdf_cache[part_id] = store.fetch_released_part(conn, args.user, ticket, part_id)
                else:
                    pdf_cache[part_id] = None
            return pdf_cache[part_id]

        def tiebreak_vision(info: dict) -> dict | None:
            img_bytes = None
            for bk in ("image_bytes", "crop_bytes", "png_bytes"):
                if bk in info and info[bk]:
                    img_bytes = info[bk]
                    break
            if not img_bytes and "image" in info and isinstance(info["image"], str) and os.path.isfile(info["image"]):
                with open(info["image"], "rb") as fh:
                    img_bytes = fh.read()
            if not img_bytes:
                return None
            schema = {
                "type": "object",
                "properties": {"reading": {"type": "string"}, "notes": {"type": "string"}},
                "required": ["reading", "notes"],
            }
            system = ("You read one cropped line image containing an identifier. Output only one JSON object "
                      "matching the schema with the exact characters visible in the image.")
            prompt_data = {k: info[k] for k in ("identifier_kind", "kind", "identifier", "reading_a", "reading_b")
                           if k in info}
            prompt = "TASK: reread_tiebreak\n" + json.dumps(prompt_data, ensure_ascii=False)
            try:
                res = client.call(
                    "reread_tiebreak", system, schema,
                    lambda b, c, s: (prompt, {"tokens_counted": c(prompt), "chunk_ids": [], "image_bytes": len(img_bytes)}),
                    images=[("image/png", img_bytes)], require="vision",
                )
                from ticketgate import answer as A
                obj = A.parse_json(res.text)
                if not A.schema_errors(obj, schema):
                    return {"text": obj["reading"], "model": res.model, "notes": obj["notes"], "call_id": res.call_id}
            except (L.LLMError, ValueError, json.JSONDecodeError):
                return None
            return None

        rr_pages_params = inspect.signature(RR.FrozenOcrPages.__init__).parameters
        if "pdf_bytes_fn" in rr_pages_params:
            rr_pages = RR.FrozenOcrPages(rr_runs, pdf_bytes_fn=pdf_bytes_for)
        else:
            rr_pages = RR.FrozenOcrPages(rr_runs)
        rr_reader = RR.WorkerReader(PROJECT_ROOT, log=log)
        rr_apply_params = inspect.signature(RR.apply).parameters
        rr_kwargs: dict = {}
        if "pdf_bytes_fn" in rr_apply_params:
            rr_kwargs["pdf_bytes_fn"] = pdf_bytes_for
        if may_send_identifier_images(client.cfg, args.provider, args.replay_only):
            for tb_name in ("tiebreaker_fn", "tiebreaker", "third_reader"):
                if tb_name in rr_apply_params:
                    rr_kwargs[tb_name] = tiebreak_vision
                    break
        rr_recs = RR.apply(result["answers"], rr_pages, rr_reader, **rr_kwargs)
        RR.write_receipts(out_dir, rr_recs)
        stage_s["identifier_reread"] = round(time.perf_counter() - t0, 3)
        log(f"identifier re-read: {[(r['qid'], r['identifier'], r['outcome']) for r in rr_recs]}")
        # retrieval receipts: one per question, to the run folder and the database
        stage = "receipts"
        recs = RC.retrieval_receipts(result)
        RC.write_retrieval_receipts(out_dir, run_id, build_id, recs)
        RC.store_retrieval_receipts(app, args.user, ticket, build_id, run_id, recs)
        # 5. pack
        stage = "pack"
        t0 = time.perf_counter()
        frozen_info = {}
        frozen_images = {}
        run_part = {os.path.normcase(os.path.abspath(os.path.join(PROJECT_ROOT, r["run"]))): pid
                    for pid, r in routes.items() if "run" in r}
        for d in frozen_bound:
            fz = os.path.join(d, "FROZEN.json")
            from ticketgate.adapters import FrozenRunAdapter
            frozen_info[os.path.relpath(d, PROJECT_ROOT)] = {"FROZEN.json_sha256": sha256_file(fz),
                                                            "verify": FrozenRunAdapter(d).verify()}
            pid = run_part[os.path.normcase(os.path.abspath(d))]
            for img in glob.glob(os.path.join(d, "pages", "p*", "page150_upright.png")):
                pg = int(os.path.basename(os.path.dirname(img))[1:])
                frozen_images[P.frozen_image_key(pid, pg)] = os.path.relpath(img, PROJECT_ROOT).replace(os.sep, "/")
        rec = runrecord.collect()
        rec["git"] = git_commit()
        try:
            import google.genai
            rec["google_genai"] = google.genai.__version__
        except ImportError:
            rec["google_genai"] = None
        disclosure = client.disclosure_record()
        stage_s["total"] = round(time.perf_counter() - t_start, 3)
        cmd_line = (f".venv/Scripts/python -I scripts/answer_ticket.py --eml \"{args.eml}\" --provider "
                    f"{args.provider}" + (f" --profile {profile}" if args.provider == "gemini" else "")
                    + f" --questions auto --user {args.user}"
                    + (" --no-fallback" if args.no_fallback else "")
                    + f" --earlier-questions {args.earlier_questions} --retrieval {args.retrieval}"
                    + f" --database-step {args.database_step}"
                    + (" --read-charts" if args.read_charts else ""))
        meta = {
            "run_id": run_id,
            "chart_reading": result["chart_reading"],
            "email": {"path": args.eml, "sha256": email_sha, "bytes": email_size,
                      "sha256_after_run": sha256_file(eml)},
            "build_id": build_id, "parts": [dict(p.__dict__) for p in tk["parts"]],
            "messages": [dict(m.__dict__) for m in tk["messages"]], "disclosure": disclosure,
            "conservation": conservation_summary(build_rep), "stage_seconds": stage_s,
            "document_quality": {k: quality[k] for k in ("status", "reason", "validation_id", "n_facts", "counts",
                                                         "classes") if k in quality},
            "models": models, "run_record": rec, "frozen_runs": frozen_info,
            "frozen_page_images": frozen_images, "extraction_routes": routes,
            "reproduce": [
                "docker compose up -d",
                ".venv/Scripts/python -I scripts/db_migrate.py",
                cmd_line,
                cmd_line + " --reuse            # answers again from the stored build; identical calls replay",
                cmd_line + " --reuse --force    # sends again even if an identical call is recorded",
                cmd_line + f" --reuse --ticket {ticket} --replay-only    # this ticket, recorded calls only, "
                           "no network"]}
        doc = P.write(out_dir, result, meta, conn=conn, user_id=args.user, ticket_id=ticket)
        stage_s["pack"] = round(time.perf_counter() - t0, 3)
        stage_s["total"] = round(time.perf_counter() - t_start, 3)
        if "run_id" not in doc or "chart_reading" not in doc or "extraction_routes" not in doc:
            doc["run_id"] = run_id
            doc["chart_reading"] = result["chart_reading"]
            doc["extraction_routes"] = routes
            doc["stage_seconds"] = stage_s
            with open(os.path.join(out_dir, "answers.json"), "w", encoding="utf-8", newline="\n") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=1, default=str)
        RC.write_extraction_summary(out_dir, routes, stage_s)
        P.set_latest(ticket_root, run_id, {"status": "complete", "generated_at": doc["generated_at"],
                                           "status_counts": doc["status_counts"]})
        log(f"pack: {os.path.relpath(out_dir, PROJECT_ROOT)} (answers.json, answers.md, review.md); "
            f"latest -> {run_id}")
        print(json.dumps({"ticket": ticket, "build_id": build_id, "status_counts": doc["status_counts"],
                          "answer_model": doc["answer_model"], "calls_sent": disclosure["calls_sent"],
                          "calls_replayed": disclosure["calls_replayed"], "readback_ok": doc["readback"]["ok"],
                          "run_id": run_id, "out": os.path.relpath(out_dir, PROJECT_ROOT)}, indent=1))
        return 0
    except Stopped:
        raise
    except (SystemExit, Exception) as exc:
        # any other stage failure: stopped.json (stage, reason, time) and LATEST
        reason = str(exc.code) if isinstance(exc, SystemExit) else f"{type(exc).__name__}: {exc}"
        if ticket is not None:
            _, d, _ = RC.stop_run(args.out_root, ticket, stage, reason, run=run,
                                  pending_dir=tmp_out if run is None else None,
                                  extra={"stage_seconds": stage_s})
        elif os.path.isdir(tmp_out):
            d = tmp_out                          # no ticket yet: no LATEST to point; the record stays here
            RC.write_stopped(tmp_out, stage, reason, extra={"stage_seconds": stage_s})
        else:
            raise
        log(f"STOPPED at {stage}: {os.path.relpath(os.path.join(d, 'stopped.json'), PROJECT_ROOT)}")
        raise
    finally:
        conn.close()
        app.close()


if __name__ == "__main__":
    sys.exit(main())
