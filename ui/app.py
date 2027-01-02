"""Ticket intelligence dashboard (Task 6): a small local Streamlit app over the
pipeline's run packs and database receipts, with .eml upload.

Run (from the project root):
    ui/.venv/Scripts/streamlit run ui/app.py --server.address 127.0.0.1

Rules kept here: nothing renders unless bound to 127.0.0.1; untrusted text (email,
documents, model output) is shown only with st.text / st.dataframe, never as
markdown or HTML; labels are fixed strings or validated ids; every value comes
through the whitelists in core.py; no download of raw email bytes; no paths.
"""

from __future__ import annotations

import base64
import io
import os
import re
import sys
import time

import numpy as np
import streamlit as st
from PIL import Image, ImageChops, ImageDraw

UI_DIR = os.path.dirname(os.path.abspath(__file__))
if UI_DIR not in sys.path:
    sys.path.insert(0, UI_DIR)

import core as C  # noqa: E402
import upload_check as UC  # noqa: E402

PAGES = ("Upload", "Runs", "Run view", "Ask", "Inside", "Security board")
QID_RE = re.compile(r"^Q\d{1,4}$")
CITE_RE = re.compile(r"^[CM]\d{1,5}$")
LANE_BOX = {"GREEN": ("success", "GREEN"), "AMBER": ("warning", "AMBER"), "RED": ("error", "RED"),
            "NEEDS_ATTENTION": ("error", "NEEDS_ATTENTION")}
STATUS_BADGE = {"answered": ("green", ":material/check_circle:", "Answered"),
                "partly": ("orange", ":material/error:", "Partly answered"),
                "abstain": ("gray", ":material/do_not_disturb_on:", "Abstained")}
LANE_TILE = {"GREEN": (":green[:material/verified_user:] Green", "Passed the security gate; read normally."),
             "AMBER": (":orange[:material/warning:] Amber", "Not sure: read, with flags on every answer that cites it."),
             "RED": (":red[:material/block:] Red", "Unsafe: never read."),
             "NEEDS_ATTENTION": (":red[:material/report:] Attention", "The gate could not decide; nothing is read.")}
NAV = {"Upload": ":material/upload_file: Upload", "Runs": ":material/list_alt: Runs",
       "Run view": ":material/description: Run view", "Ask": ":material/forum: Ask",
       "Inside": ":material/view_column: Inside the PDF", "Security board": ":material/shield: Security"}
_EVENT_LABELS = {
    "gate: reused a GREEN ticket": "Reused verified ticket (GREEN)",
    "gate: scan, intake, lanes": "Security scan & email intake",
    "gate: GREEN": "Security check passed (GREEN)",
    "run folder created": "Run folder created",
    "extraction: OCR controller started": "Document OCR extraction started",
    "build: chunks, embeddings, storage, checks": "Indexing document chunks & embeddings",
    "build: done": "Indexing complete",
    "answering: charts checked": "Charts checked",
    "answering: one repair call": "Retrying answer formatting",
    "pack written": "Results saved",
    "stopped: answering could not finish": "Stopped: answering could not finish",
    "ask: loading": "Loading ticket",
    "ask: answering": "Finding evidence & answering",
    "ask: writing": "Saving answer",
    "ask: done": "Done",
}
_EVENT_PATTERNS = (
    (re.compile(r"^answering: call 1 done \((\d+) questions, (\d+) instructions\)$"),
     "Question extraction done ({0} questions, {1} instructions)"),
    (re.compile(r"^extraction: OCR stage (.+)$"), "Document OCR stage: {0}"),
    (re.compile(r"^extraction: route (.+)$"), "Document text source: {0}"),
    (re.compile(r"^ask: (.+)$"), "Ask: {0}"),
)


def _friendly_event(event: str) -> str:
    if event in _EVENT_LABELS:
        return _EVENT_LABELS[event]
    for rx, fmt in _EVENT_PATTERNS:
        m = rx.match(event)
        if m:
            return fmt.format(*m.groups())
    return event


# --- access ---------------------------------------------------------------------

def _box(kind: str, text: str) -> None:
    """Fixed-string message boxes only."""
    {"success": st.success, "warning": st.warning, "error": st.error, "info": st.info}[kind](text)


def require_local() -> None:
    """Only this computer can reach the dashboard: it refuses any address but 127.0.0.1."""
    if st.get_option("server.address") != "127.0.0.1":
        st.error("Refusing to run: the server must be bound to 127.0.0.1 (server.address).")
        st.stop()


# --- small renderers -------------------------------------------------------------

def lane_badge(lane) -> None:
    kind, text = LANE_BOX[lane] if lane in LANE_BOX else ("error", "UNKNOWN lane")
    _box(kind, f"Lane: {text}")


def status_badge(status) -> None:
    """Fixed label and icon per status, so it never relies on colour alone."""
    color, icon, text = STATUS_BADGE[status] if status in STATUS_BADGE else ("red", ":material/help:", "Unknown status")
    st.badge(text, icon=icon, color=color)


def delivery_badge(delivery) -> None:
    if delivery == "database":
        st.badge("Database: exact table value", icon=":material/database:", color="blue")
    else:
        st.badge("Database: stored text (RAG)", icon=":material/manage_search:", color="gray")


def _count(d, key) -> int:
    return d[key] if isinstance(d, dict) and key in d and isinstance(d[key], int) else 0


def text_lines(title: str, items: list, empty: str = "none") -> None:
    st.caption(title)
    if not items:
        st.text(empty)
    for i in items:
        st.text(f"- {i}")


def table(rows, empty: str = C.NO_RECEIPT) -> None:
    if rows:
        cells = [{k: ("" if x is None else str(x)) for k, x in r.items()} for r in rows]
        st.dataframe(cells, hide_index=True, width="stretch")
    else:
        st.text(empty)


@st.cache_data(ttl=300, show_spinner=False, max_entries=64)
def fetch_texts(ticket: str, build: str, ids: tuple, user: str, db: str) -> dict:
    if not ids:
        return {"texts": {}}
    return C.backend(["texts", "--ticket", ticket, "--build", build or "", "--ids", ",".join(ids)])


def render_gate(gv) -> None:
    if gv is None:
        st.text("Gate: " + C.NO_RECEIPT + " in this run folder (the ticket was reused; "
                "its receipts are in the database).")
        return
    lane_badge(gv["lane"])
    st.text(f"Door scan verdict: {gv['door_verdict']}")
    st.text("Door scan reason codes: " + (", ".join(gv["door_reason_codes"]) or "none"))
    st.text("Ticket reason codes: " + (", ".join(gv["ticket_codes"]) or "none"))
    if gv["restricted"]:
        st.caption("This ticket is not GREEN: only the verdict and reason codes are shown; no content.")
        return
    s = gv["session"]
    st.text(f"Scanner: {s['engine']} {s['engine_version']}, signatures {s['signature_db_version']} "
            f"({s['signature_date']}); session trusted: {s['trusted']}; canary: {s['canary_verdict']}")
    d = gv["door"]
    st.text(f"Whole email: {d['size']} bytes, {d['duration_ms']} ms, attempt {d['attempt']}, sha256 {d['sha256']}")
    st.text(f"Scans recorded: {gv['n_scans']}; parts recovered byte-identical: "
            f"{gv['recovery']['n_identical']} of {gv['recovery']['n_parts']}")
    table(gv["parts"], "no part receipts")


# --- job panel (upload and ask) ---------------------------------------------------------

def _running_line(job: dict) -> str:
    """The parameters the job was started with, from its record (never the widgets)."""
    m = job["model"] if "model" in job else job["provider"]
    if job["kind"] == "answer":
        return (f"Running: file {job['file_name'] if 'file_name' in job else job['sha'][:12]}, "
                f"provider {job['provider']}, model {m}, embedder {job['embedder']}")
    return f"Running: ticket {job['ticket']}, provider {job['provider']}, model {m}, embedder {job['embedder']}"


def _stop_controls(job_key: str, job: dict) -> None:
    confirm = job_key + "_confirm_stop"
    if confirm not in st.session_state or not st.session_state[confirm]:
        if st.button("Stop job", key="stop_job"):
            st.session_state[confirm] = True
            st.rerun(scope="fragment")
        return
    st.warning("Stop this job? Only its own process and the processes it started are ended.")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Confirm stop", key="stop_confirm"):
            st.session_state[confirm] = False
            try:
                C.stop_job(job)
            except ValueError as exc:
                st.error(C.scrub(str(exc)))
                return
            st.rerun(scope="fragment")
    with c2:
        if st.button("Keep running", key="stop_cancel"):
            st.session_state[confirm] = False
            st.rerun(scope="fragment")


def job_panel(job_key: str) -> None:
    @st.fragment(run_every=2.0)
    def _panel():
        job = C.current_job(st.session_state[job_key])
        log = C.job_log(job)
        prog = C.parse_progress(log)
        rc = C.job_returncode(job)
        cancelled = "status" in job and job["status"] == "cancelled"
        if rc is not None and "finished_at" not in job:
            job = C.finish_job(job, rc)
        running = rc is None and not cancelled
        if running:
            st.text(_running_line(job))
        st.text(f"Elapsed: {C.job_elapsed(job):.0f} s"
                + ("" if running else " (cancelled)" if cancelled else " (finished)"))
        table([{"Seconds elapsed": e["at_s"], "Step": _friendly_event(e["event"])}
               for e in prog["events"]], "Waiting for the first stage...")
        if "attempts" in job and len(job["attempts"]) > 1:
            st.caption("Attempts (model per attempt)")
            table([{"attempt": n + 1, "model": x["model"] if "model" in x else "?"}
                   for n, x in enumerate(job["attempts"])])
        if running:
            st.caption("Running; this panel refreshes every 2 s.")
            if job["kind"] == "answer":
                _stop_controls(job_key, job)
            return
        st.session_state[job_key + "_done"] = True
        if cancelled:
            _box("warning", "Cancelled by user.")
            st.text(f"stopped at: {job['stopped_stage'] if 'stopped_stage' in job else 'unknown stage'}")
            st.text(f"stop record: {job['stop_record'] if 'stop_record' in job else 'not written'}")
            return
        if job["kind"] == "answer":
            fin = C.final_result(log)
            if fin is not None:
                _box("success", "Finished: answers written.")
                st.session_state["last_result"] = fin
                d = C.resolve_run(fin["ticket"], fin["run"])
                v = C.pack_view(d)
                st.subheader("Gate outcome")
                render_gate(v["gate"])
                st.subheader("Stage timings (seconds, from the run record)")
                table([{"Stage": k, "Seconds": x} for k, x in v["stage_seconds"].items()])
                if st.button("Open this run", key="open_finished"):
                    _goto(fin["ticket"], fin["run"])
                return
            pend = C.pending_gate_for(job["sha"], job["started"])
            if pend is not None:
                g = C.load_json(os.path.join(C.out_root(), pend, "gate.json"))
                gv = C.gate_view(g)
                st.subheader("Gate outcome")
                render_gate(gv)
            transient = C.transient_error(log) if job["provider"] == "gemini" else None
            if transient is not None:
                _box("error", f"Stopped: {transient}.")
                if "retried_by" in job:
                    st.text("Already retried on Flash-Lite (see the newer job).")
                elif st.button("Retry on Flash-Lite", key="retry_flash_lite"):
                    try:
                        st.session_state[job_key] = C.retry_job(job)
                    except ValueError as exc:
                        st.error(C.scrub(str(exc)))
                        return
                    st.rerun(scope="app")
            elif prog["failure"]:
                _box("error", "Stopped.")
                st.text(prog["failure"])
            else:
                _box("error", "The pipeline ended without answers.")
                st.text(f"exit code {rc}" if rc != -999 else "the dashboard was restarted while the job ran")
        else:
            res = None
            for ln in reversed(log.splitlines()):
                if ln.startswith("UIJSON:"):
                    try:
                        import json
                        res = json.loads(ln[len("UIJSON:"):])
                    except ValueError:
                        res = None
                    break
            if res is None:
                _box("error", "The question was not answered: the run ended without a result.")
                st.text(C.transient_error(log) or prog["failure"] or
                        (f"exit code {rc}" if rc != -999 else "the dashboard was restarted while the job ran"))
            # the result is drawn by the page, outside this fragment: redraw the page once when it arrives
            changed = ("ask_result" not in st.session_state) or st.session_state["ask_result"] != res
            st.session_state["ask_result"] = res
            if changed and res is not None:
                st.rerun(scope="app")
    _panel()


def _open(ticket: str, run: str, kind: str = "out") -> None:
    """Callback (runs before the page radio is drawn)."""
    st.session_state["sel"] = {"ticket": ticket, "run": run, "kind": kind}
    st.session_state["page"] = "Run view"


def _goto(ticket: str, run: str, kind: str = "out") -> None:
    """From inside a fragment: queue the switch, applied by main() before the radio."""
    st.session_state["goto"] = {"ticket": ticket, "run": run, "kind": kind}
    st.rerun(scope="app")


def _pref_select(label: str, options, prefix: str, name: str, default, **kw):
    """A selectbox whose choice survives page switches: the widget key is
    w_<prefix>_<name>, the kept value pref_<prefix>_<name>."""
    options = list(options)
    wkey, pkey = f"w_{prefix}_{name}", f"pref_{prefix}_{name}"
    if pkey not in st.session_state or st.session_state[pkey] not in options:
        st.session_state[pkey] = default if default in options else options[0]
    if wkey not in st.session_state or st.session_state[wkey] not in options:
        st.session_state[wkey] = st.session_state[pkey]
    v = st.selectbox(label, options, key=wkey, **kw)
    st.session_state[pkey] = v
    return v


def _advanced(prefix: str, embedder_help: str, with_charts: bool = False) -> tuple[str, str | None, str]:
    """Provider, model and embedder inside a closed 'Advanced' expander; defaults
    from ui/defaults.json. with_charts: also the chart-reading switch (its value
    in st.session_state[prefix + "_read_charts"])."""
    d = C.load_defaults()
    with st.expander("Advanced", expanded=False):
        provider = _pref_select("Model provider", C.provider_options(), prefix, "provider",
                                d["provider"] if "provider" in d else None, format_func=C.provider_label)
        model = None
        if provider == "gemini":
            model = _pref_select("Gemini model", list(C.gemini_models()), prefix, "model",
                                 d["model"] if "model" in d else None)
        embedder = _pref_select("Embedder", C.embedder_options(), prefix, "embedder",
                                d["embedder"] if "embedder" in d else None, help=embedder_help)
        if with_charts:
            st.checkbox("Read charts with the Gemini vision model", key=f"{prefix}_read_charts",
                        value=d["read_charts"] if "read_charts" in d else False, disabled=provider != "gemini",
                        help="A chart in a question's top 3 evidence, or one the question names (\"Figure 2\"), "
                             "is sent as an image to Gemini; at most 5 per ticket. The reading is labelled "
                             "approximate, model-read. Off: charts are used only as the OCR words found in them.")
    if provider == "gemini":
        st.caption(C.FREE_TIER_NOTE)
    return provider, model, embedder


def _key_ok(provider: str) -> bool:
    if provider == "gemini" and not C.gemini_key_present():
        st.error(C.GEMINI_KEY_MISSING)
        return False
    if provider == "offline" and C.offline_problem():
        st.error(C.offline_problem())
        return False
    return True


# --- pages ---------------------------------------------------------------------------------

def page_upload() -> None:
    st.header(":material/upload_file: Upload a ticket")
    st.caption("Drop an .eml file. It goes through the security gate, document reading and indexing, then the questions in the email are answered.")
    if st.session_state["demo"]:
        st.info("Demo mode is read-only. Leave demo mode to upload.")
        return
    limit = C.max_eml_bytes()
    up = st.file_uploader(f"Email file (.eml, at most {limit // (1024 * 1024)} MB)", type=["eml"], key="eml")
    provider, model, embedder = _advanced("up", "worker: bge-m3 on the GPU", with_charts=True)
    read_charts = bool(st.session_state["up_read_charts"]) if "up_read_charts" in st.session_state else False
    key_ok = _key_ok(provider)
    job = C.current_job(st.session_state["job"]) if "job" in st.session_state else None
    if up is None and job is not None and job["kind"] == "answer":
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(job["started"]))
        size = f"{job['size']} bytes" if "size" in job and job["size"] is not None else "size not recorded"
        name = job["file_name"] if "file_name" in job else job["sha"][:12]
        st.text(f"Last upload: {name}, {size}, started {when}")
    running = job is not None and C.job_returncode(job) is None \
        and not ("status" in job and job["status"] == "cancelled")
    def start(sha: str, name: str, size: int) -> bool:
        try:
            st.session_state["job"] = C.start_answer_job(sha, provider, embedder, model=model,
                                                         file_name=name, size=size, read_charts=read_charts)
            return True
        except ValueError as exc:
            st.error(C.scrub(str(exc)))
            return False

    if st.button("Start", key="up_start", type="primary", icon=":material/play_arrow:",
                 disabled=up is None or running or not key_ok):
        data = up.getvalue()
        try:
            sha = C.save_eml(data)
            found = C.check_upload(sha, C.email_message_id(data))
        except ValueError as exc:
            st.error(C.scrub(str(exc)))
            return
        st.session_state["upload_check"] = {"sha": sha, "name": up.name, "size": len(data), "found": found}
        if "error" in found or not found["same_bytes"]:
            if not start(sha, up.name, len(data)):
                return
        else:
            st.toast("This email was already uploaded.")
    chk = st.session_state["upload_check"] if "upload_check" in st.session_state else None
    if chk is not None and up is not None and chk["name"] == up.name and chk["size"] == up.size:
        UC.upload_check_messages(chk, running, start)
    if "job" in st.session_state:
        st.subheader("Progress")
        job_panel("job")


def page_runs() -> None:
    st.header(":material/list_alt: Runs")
    runs = C.list_runs()
    if not runs:
        st.info("No runs yet. Upload an .eml file to start your first one.", icon=":material/upload_file:")
        return
    rows = [{"ticket": r["ticket"], "run": r["run"], "time": r["time"], "provider": r["provider"],
             "status": r["status"],
             "latest": ("newest overall; " if r["newest"] else "") + ("latest of ticket" if r["latest_of_ticket"] else "")}
            for r in runs]
    table(rows)
    labels = [f"{r['time']}  {r['ticket']}  {r['run']}" for r in runs]
    i = st.selectbox("Open a run", range(len(runs)), format_func=lambda k: labels[k], key="runs_pick")
    if "openable" in runs[i] and not runs[i]["openable"]:
        st.text(runs[i]["not_open_reason"] or "still running")
        return
    st.button("Open run", key="runs_open", on_click=_open, args=(runs[i]["ticket"], runs[i]["run"]),
              type="primary", icon=":material/open_in_new:")


def _answers(v: dict, run_dir: str, ticket: str, only_message=None) -> None:
    answers = v["answers"]
    if only_message is not None:
        answers = [a for a in answers if a["question_message"] == only_message]
    cited = sorted({c["chunk_id"] for a in answers for c in a["citations"]
                    if isinstance(c["chunk_id"] if "chunk_id" in c else None, str)
                    and C.UUID_RE.match(c["chunk_id"])})
    texts = fetch_texts(ticket, v["build_id"] or "", tuple(cited), C.ui_user(), C.ui_database() or "")
    tmap = texts["texts"] if "texts" in texts else {}
    if not answers:
        st.info("No answers here yet.")
    else:
        st.caption(C.answered_by(v["answer_model"]))
    for n, a in enumerate(answers, 1):
        typed = None if only_message is None else f"Question {n}" if len(answers) > 1 else "Question"
        with st.container(border=True):
            _answer_card(a, run_dir, tmap, texts, typed)


def _answer_card(a: dict, run_dir: str, tmap: dict, texts: dict, name: str | None = None) -> None:
    """Question and answer first; evidence, calculations and checks one tab away."""
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.subheader(name or (a["qid"] if isinstance(a["qid"], str) and QID_RE.match(a["qid"]) else "Question"),
                     width="content")
        status_badge(a["status"])
        delivery_badge(a["delivery"])
    st.caption("Question")
    st.text(a["question"] or "")
    st.caption("Answer")
    st.text(a["answer"] or "(no answer text)")
    if a["more_detail"]:
        pages = ", ".join(str(p) for p in a["more_detail"]["pages"])
        st.caption("More detail (from RAG" + (f", page {pages})" if pages else ")"))
        st.text(a["more_detail"]["answer"])
    if a["withheld"]:
        st.warning(C.withheld_text(a))
    if a["status"] != "answered" and a["flags"]:
        text_lines("Why it isn't fully answered", a["flags"])
    elif C.worth_knowing(a["flags"]):
        text_lines("Good to know", C.worth_knowing(a["flags"]))
    conflicts = C._strs(a["conflicts"]) if a["conflicts"] else []
    n_checks = len(a["flags"]) + len(a["missing_evidence"]) + len(conflicts) + len(a["numbers_unsupported"])
    ev, calc, checks = st.tabs([f":material/format_quote: Evidence ({len(a['citations'])})",
                                f":material/calculate: Calculations ({len(a['calculations'])})",
                                f":material/rule: Checks and flags ({n_checks})"])
    with ev:
        st.caption("Database: exact table value (copied from the stored table cell, then checked against it)"
                   if a["delivery"] == "database" else "Database: stored text (RAG): the closest stored passages, answered by the model, then checked")
        st.caption("Claims and verbatim quotes")
        if a["claims"] is None:
            st.text("no claim list in this pack (written before claims were recorded)")
        else:
            table(a["claims"], "no claims")
        st.caption("Citations")
        table([{k: c[k] for k in c if k != "image_id"} for c in a["citations"]], "no citations")
        for c in a["citations"]:
            cid = c["citation"] if "citation" in c and isinstance(c["citation"], str) and CITE_RE.match(c["citation"]) \
                else "citation"
            with st.expander(f":material/image: {cid}: page image and chunk text", expanded=False):
                left, right = st.columns(2)
                with left:
                    if c["image_id"]:
                        try:
                            st.image(C.page_image_bytes(run_dir, c["image_id"]), width="stretch")
                        except C.UnsafePath:
                            st.text("page image refused or missing")
                    else:
                        st.text("no page image in this pack")
                with right:
                    ch = c["chunk_id"] if "chunk_id" in c else None
                    if isinstance(ch, str) and ch in tmap:
                        st.text(tmap[ch]["text"])
                    else:
                        st.text("chunk text not available" + (": " + texts["error"] if "error" in texts else ""))
    with calc:
        st.caption("Python result beside the model's")
        table([{k: x[k] for k in x if k not in ("operands", "problems", "conversions")}
               | {"problems": "; ".join(x["problems"]), "conversions": "; ".join(x["conversions"]),
                  "operands": "; ".join(f"{o['role'] if 'role' in o else '?'}={o['value'] if 'value' in o else '?'}"
                                        f" {o['unit'] if 'unit' in o else ''} ({o['chunk'] if 'chunk' in o else '?'})"
                                        for o in x["operands"])}
               for x in a["calculations"]], "no calculations")
    with checks:
        st.caption(f"Model's own status: {a['model_status'] if a['model_status'] in C.STATUSES else 'unknown'}")
        text_lines("Flags", a["flags"])
        text_lines("Missing evidence", a["missing_evidence"])
        st.caption("Conflicts")
        if not a["has_asks"] and a["conflicts"] is None:
            st.text("no conflict record in this pack")
        elif not conflicts:
            st.text("none")
        else:
            for x in conflicts:
                st.text(f"- {x}")
        text_lines("Numbers not found in a cited chunk", a["numbers_unsupported"])
        if a["low_confidence"]:
            st.caption("Low-confidence source readings")
            table(a["low_confidence"])


def page_run_view() -> None:
    st.header(":material/description: Run view")
    if "sel" not in st.session_state:
        st.info("No run selected. Open one from Runs, or open the demo run.", icon=":material/list_alt:")
        return
    sel = st.session_state["sel"]
    try:
        run_dir = C.resolve_ask(sel["ticket"], sel["run"]) if sel["kind"] == "ask" \
            else C.resolve_run(sel["ticket"], sel["run"])
    except C.UnsafePath:
        st.error("Run refused or not found.")
        return
    v = C.pack_view(run_dir)
    st.caption(f"Ticket {sel['ticket']} · run {sel['run']}" + (" · read-only demo" if st.session_state["demo"] else ""))
    gv = v["gate"]
    if gv is not None and gv["restricted"]:
        st.subheader("Gate outcome")
        render_gate(gv)
        return
    if not v["has_answers"] and C.BATCH_RE.match(sel["run"]):
        q = C.quality_view(run_dir)
        st.info("Stored by batch intake; no questions asked yet. Ask about this ticket on the Ask page: "
                "answers come from the database.", icon=":material/forum:")
        st.metric(":material/report: Document issues", "not run" if q is None else len(q["issues"]), border=True,
                  width="content")
        tabs = st.tabs([":material/report: Document issues", ":material/shield: Gate"])
        with tabs[0]:
            document_issues(run_dir)
        with tabs[1]:
            render_gate(gv)
        return
    if not v["has_answers"]:
        st.subheader("Gate outcome")
        render_gate(gv)
        if v["stopped"]:
            _box("error", "Stopped before answers.")
            st.text(f"stopped at: {v['stopped']['stopped_at']}")
            st.text(v["stopped"]["reason"])
        else:
            st.text("No answers in this run folder.")
        return
    m = v["answer_model"]
    sc, dc = v["status_counts"], v["delivery_counts"]
    q = C.quality_view(run_dir)
    with st.container(horizontal=True):
        st.metric(":material/check_circle: Answered", _count(sc, "answered"), border=True)
        st.metric(":material/error: Partly", _count(sc, "partly"), border=True)
        st.metric(":material/do_not_disturb_on: Abstained", _count(sc, "abstain"), border=True)
        st.metric(":material/database: Exact table values", _count(dc, "database"), border=True)
        st.metric(":material/report: Document issues", "not run" if q is None else len(q["issues"]), border=True)
    with st.expander(":material/info: Run details", expanded=False):
        st.text(f"Generated {v['generated_at']}; model {m['provider']} / {m['model']}"
                f"{' (fallback)' if m['fallback'] else ''}{' (replayed)' if m['replayed'] else ''}; "
                f"schema {v['schema_status']}; status counts {v['status_counts']}; "
                + (f"exact table value {_count(dc, 'database')}, stored text (RAG) {_count(dc, 'rag')}" if dc
                   else "stored text (RAG) (pack written before delivery was recorded)"))
    tabs = st.tabs([":material/question_answer: Answers", ":material/report: Document issues",
                    ":material/mail: Email thread", ":material/folder_open: Documents and conservation",
                    ":material/smart_toy: Model calls and disclosure", ":material/timer: Stages and timings",
                    ":material/shield: Gate"])
    with tabs[0]:
        _answers(v, run_dir, sel["ticket"])
    with tabs[1]:
        document_issues(run_dir)
    with tabs[2]:
        ids = tuple(sorted(m2["chunk_id"] for m2 in v["thread"]
                           if "chunk_id" in m2 and isinstance(m2["chunk_id"], str) and C.UUID_RE.match(m2["chunk_id"])))
        texts = fetch_texts(sel["ticket"], v["build_id"] or "", ids, C.ui_user(), C.ui_database() or "")
        tmap = texts["texts"] if "texts" in texts else {}
        for msg in v["thread"]:
            with st.container(border=True):
                st.caption(f"Message {msg['id'] if 'id' in msg and isinstance(msg['id'], str) and CITE_RE.match(msg['id']) else ''}"
                           f" · position {msg['position'] if 'position' in msg and isinstance(msg['position'], int) else '?'}")
                st.text(f"From: {msg['from'] if 'from' in msg else ''}")
                st.text(f"Date (as written): {msg['date_as_written'] if 'date_as_written' in msg else ''}")
                ch = msg["chunk_id"] if "chunk_id" in msg else None
                if isinstance(ch, str) and ch in tmap:
                    st.text(tmap[ch]["text"])
                else:
                    st.text("message text not available" + (": " + texts["error"] if "error" in texts else ""))
    with tabs[3]:
        cons = v["conservation"]
        st.caption("Extraction routes")
        table(v["routes"])
        if cons is None:
            st.text("Conservation: " + C.NO_RECEIPT)
        else:
            st.text(f"Build {v['build_id']}; sealed: {cons['sealed']}; chunks: {cons['n_chunks']}")
            st.caption("Documents")
            table(cons["documents"])
            st.caption("Chunk kinds and quality")
            table([{"kind": k, "chunks": n} for k, n in cons["kinds"].items()])
            table([{"quality": k, "chunks": n} for k, n in cons["quality"].items()])
            st.caption("Email conservation")
            table([cons["email"]])
            st.caption("Vectors, storage read-back and identities")
            table([cons["vectors"]])
            table([cons["readback"] | {"hash_mismatch": cons["hash_mismatch"],
                                       "hnsw_recall_at_10": cons["hnsw_recall_at_10"]}])
            table([{"stage": k, "chunks": n} for k, n in cons["stages"].items()])
        st.text(f"Email: {v['email']['bytes']} bytes, sha256 {v['email']['sha256']}, "
                f"unchanged after the run: {v['email']['unchanged_after_run']}")
    with tabs[4]:
        st.caption("Model calls")
        table(v["calls"])
        st.caption("Data sent (disclosure record)")
        table([{"field": k, "value": str(x)} for k, x in v["disclosure"].items()])
        st.caption("External-AI disclosure text from the pack")
        st.text(v["disclosure_text"] or C.NO_RECEIPT)
        st.caption("Read-back of cited chunks")
        table([v["readback"]])
        st.caption("Limitations")
        for x in v["limitations"]:
            st.text(f"- {x}")
    with tabs[5]:
        st.caption("Receipt per stage in this run folder")
        table(C.stage_receipts(v))
        st.caption("Stage timings (seconds)")
        table([{"Stage": k, "Seconds": x} for k, x in v["stage_seconds"].items()])
        st.caption("Models")
        table([{"role": k} | x for k, x in v["models"].items()])
    with tabs[6]:
        render_gate(gv)


ISSUE_BOX = {"source_inconsistency": ("warning", "The document itself states both"),
             "extraction_error": ("info", "Reading error in our extraction, not in the document"),
             "uncertain": ("info", "Not confirmed by a second reading"),
             "unchecked": ("info", "Not read again")}


def document_issues(run_dir: str) -> None:
    """Task 8: issues the document checks found before answering. Values are
    shown as stored; nothing was corrected."""
    q = C.quality_view(run_dir)
    if q is None:
        st.text("No document validation in this run folder.")
        return
    st.text(f"{len(q['issues'])} issues from {q['n_facts']} stated values checked ({q['seconds']} s). "
            "Each issue points at stored values; nothing was corrected.")
    table(q["counts"], "no issues found")
    for n, i in enumerate(q["issues"]):
        with st.container(border=True):
            st.subheader(f"{n + 1}. {i['type'].replace('_', ' ')}")
            kind, label = ISSUE_BOX[i["class"]]
            _box(kind, label)
            st.text(i["summary"])
            if i["reason"]:
                st.caption("Why this class")
                st.text(i["reason"])
            st.caption("Evidence")
            table([{k: e[k] for k in ("source", "value", "page", "printed", "context")} for e in i["evidence"]])
            crops = [e for e in i["evidence"] if e["crop_id"]]
            if crops:
                cols = st.columns(len(crops))
                for col, e in zip(cols, crops):
                    with col:
                        try:
                            st.image(C.quality_crop_bytes(run_dir, e["crop_id"]), width="stretch")
                        except C.UnsafePath:
                            st.text("crop refused or missing")
                        st.caption(f"{e['source']}, page {e['page']}")
            if i["readings"]:
                st.caption("Readings (the stored value and each second reader)")
                table(i["readings"])


def _report_select(prefix: str) -> str | None:
    """The stored reports by email name (Ask and Inside pages); None when nothing is stored."""
    tickets = C.ask_tickets()
    if not tickets:
        st.text("No stored ticket yet: upload an email, or store emails with batch intake.")
        return None
    names = C.ticket_names()
    return _pref_select("Report", tickets, prefix, "ticket", None,
                        format_func=lambda t: f"{names[t]}  ({t[:8]})" if t in names else t)


def page_ask() -> None:
    st.header(":material/forum: Ask a question")
    if st.session_state["demo"]:
        st.info("Demo mode is read-only. Leave demo mode to ask.")
        return
    st.caption("The question goes through the same answer path as the email's questions: retrieval, "
               "the answering call, Python verification, the leak guard and read-back.")
    ticket = _report_select("ask")
    if ticket is None:
        return
    q = st.text_area("Question", key="ask_q",
                     help="Phrase your request as a question (ending with '?'). For several questions, start each on a "
                          "line of its own with 1., 2. and so on: each gets its own answer, so each has to make sense alone.")
    provider, model, embedder = _advanced("ask", "must match the ticket's build", with_charts=True)
    key_ok = _key_ok(provider)
    running = "ask_job" in st.session_state and C.job_returncode(st.session_state["ask_job"]) is None
    fresh = st.checkbox("Ask again fresh", key="ask_fresh",
                        help="For testing: always sends a new call to the model. Without it, a question asked before with "
                             "the same evidence gets the stored reply, which costs no call.")
    if st.button("Ask", key="ask_go", type="primary", icon=":material/send:",
                 disabled=running or not q.strip() or not key_ok):
        try:
            st.session_state["ask_job"] = C.start_ask_job(ticket, q, provider, embedder, model=model,
                                                           read_charts=bool(st.session_state["ask_read_charts"]), fresh=fresh)
            st.session_state["ask_result"] = None
        except (ValueError, OSError) as exc:     # OSError: longer than a Windows command line, about 32,000 characters
            st.error(C.scrub(str(exc)))
    if "ask_job" in st.session_state:
        job_panel("ask_job")
    res = st.session_state["ask_result"] if "ask_result" in st.session_state else None
    if isinstance(res, dict):
        if "stopped" in res:
            _box("warning", "The answer path stopped.")
            st.text(C.scrub(res["stopped"]))
        elif "error" in res:
            _box("error", "The question could not be asked.")
            st.text(C.scrub(res["error"]))
        elif "run" in res and "ticket" in res:
            try:
                d = C.resolve_ask(res["ticket"], res["run"])
            except C.UnsafePath:
                st.error("Answer refused or not found.")
                return
            ask = C.load_json(os.path.join(d, "ask.json"))
            mid = ask["message_id"] if isinstance(ask, dict) and "message_id" in ask else None
            v = C.pack_view(d)
            if not any(a["question_message"] == mid for a in v["answers"]) or mid is None:
                st.info("No question was detected in your text (try phrasing it as a question ending with '?'), "
                        "so nothing was answered.")
                return
            _answers(v, d, res["ticket"], only_message=mid)


@st.cache_data(ttl=300, show_spinner=False, max_entries=32)
def fetch_inside(args: tuple, user: str, db: str) -> dict:
    return C.backend(list(args))


def _boxed(png: str, size: list, chunks: list, picked: int, marks: list) -> Image.Image:
    """The page image with every chunk's box in grey, the picked one in red, and contradictions in yellow."""
    im = Image.open(io.BytesIO(base64.b64decode(png))).convert("RGB")
    k = im.width / size[0]
    boxes = [[b[0] * k - 4, b[1] * k - 4, b[2] * k + 4, b[3] * k + 4] for m in marks for b in m["boxes"]]
    pen = Image.new("RGB", im.size, "white")
    for b in boxes:
        ImageDraw.Draw(pen).rectangle(b, fill=(255, 230, 60))
    im = ImageChops.multiply(im, pen)
    draw = ImageDraw.Draw(im)
    for b in boxes:                                  # the edge shows on dark print too
        draw.rectangle(b, outline=(255, 140, 0), width=3)
    for i, c in sorted(enumerate(chunks), key=lambda x: x[0] == picked):
        if c["bbox"]:
            draw.rectangle([v * k for v in c["bbox"]], outline="red" if i == picked else "gray",
                           width=4 if i == picked else 1)
    return im


def _strip(vec: list) -> np.ndarray:
    """1,024 numbers as 32 x 32 squares: blue below zero, red above, white near it."""
    a = np.array(vec).reshape(32, -1)
    a = a / (np.percentile(np.abs(a), 98) or 1)
    fade = 1 - np.clip(np.abs(a), 0, 1)
    rgb = np.stack([np.where(a > 0, 1, fade), fade, np.where(a < 0, 1, fade)], axis=-1)
    return (rgb * 255).astype(np.uint8).repeat(10, axis=0).repeat(10, axis=1)


def page_inside() -> None:
    st.header(":material/view_column: Inside the PDF")
    st.caption("View only: one page as it is, as it was read, as it was cut, and as numbers.")
    ticket = _report_select("inside")
    if ticket is None:
        return
    n = st.number_input("PDF page (0 shows the email itself)", min_value=0, value=1, key=f"inside_page_{ticket}")
    pdf_key = f"inside_pdf_{ticket}"
    pdf_no = st.session_state[pdf_key] if pdf_key in st.session_state else 0
    with st.spinner("Loading the page"):
        d = fetch_inside(("page", "--ticket", ticket, "--page", str(n), "--pdf", str(pdf_no)), C.ui_user(),
                         C.ui_database() or "")
    if "error" in d:
        st.error("This page is not available.")
        st.text(C.scrub(d["error"]))
        return
    if d["n_pdfs"] > 1:
        st.selectbox("PDF", range(d["n_pdfs"]), key=pdf_key, format_func=lambda i: f"PDF {i + 1} of {d['n_pdfs']}")
    st.text(f"{d['n_pages']} pages, {d['n_chunks']} chunks, one embedding each: "
            + ", ".join(f"{v} {k}" for k, v in sorted(d["kinds"].items(), key=lambda x: -x[1])))
    if d["marked_pages"]:
        st.warning("The report contradicts itself on PDF page " + ", ".join(str(int(p)) for p in d["marked_pages"])
                   + ". The numbers are highlighted in yellow there.")
    for m in d["marks"]:
        st.text("Contradiction: " + m["text"])
    pdf, read, cut, emb = st.columns([3, 3, 3, 2])
    chunks, page = d["chunks"], d["page"]
    with cut:
        st.subheader(f"3. Chunks ({len(chunks)})")
        picked = None
        if chunks:
            ev = st.dataframe([{"#": i + 1, "kind": c["kind"], "tokens": c["tokens"], "text": c["text"]}
                               for i, c in enumerate(chunks)], hide_index=True, width="stretch", height=380,
                              on_select="rerun", selection_mode="single-row", key=f"inside_chunks_{ticket}_{pdf_no}_{n}")
            picked = ev.selection.rows[0] if ev.selection.rows else 0
            st.caption(f"Chunk {picked + 1}, full text (tick another row to change it)")
            with st.container(height=400):
                st.text(chunks[picked]["text"])
        else:
            st.text("No chunks on this page.")
    with pdf:
        st.subheader("1. PDF page")
        if page is None:
            st.text("The email has no page image.")
        elif d["image"] is None:
            st.warning("The page image could not be made; the stored text is still shown.")
        else:
            st.image(_boxed(d["image"], page["size"], chunks, picked, d["marks"]), width="stretch")
            st.caption("Red: the picked chunk (for a table row, its whole table). Grey: the other chunks."
                       + " Yellow: numbers that contradict each other." * bool(d["marks"]))
    with read:
        st.subheader("2. Extracted")
        with st.container(height=820):
            if page is None:
                st.text("The email text goes straight into chunks.")
            for b in page["blocks"] if page else []:
                st.caption(b["kind"])
                t = b["table"]
                if t is None:
                    st.text(b["text"] or "(no text)")
                    continue
                st.text(" | ".join(x for x in (t["title"], t["unit"]) if x))
                heads = [f"{i}. {h or ''}" for i, h in enumerate(t["columns"])]     # names can repeat or be missing
                table([dict(zip(heads, r)) for r in t["rows"]], "no rows")
    with emb:
        st.subheader("4. Embedding")
        if picked is None:
            return
        e = fetch_inside(("vector", "--ticket", ticket, "--build", d["build"], "--ids", chunks[picked]["id"]),
                         C.ui_user(), C.ui_database() or "")
        if "error" in e:
            st.error("The embedding is not available.")
            return
        with st.container(height=820):
            st.image(_strip(e["vector"]), width="stretch")
            st.caption(f"Chunk {picked + 1} as {len(e['vector'])} numbers: red above zero, blue below.")
            with st.expander("The numbers"):
                st.text(", ".join(f"{x:.4f}" for x in e["vector"]))
            st.caption("Closest chunks in the whole email (1.0 = identical)")
            for x in e["near"]:
                with st.container(border=True):
                    st.caption(f"{x['similarity']:.3f}, " + (f"page {x['page']}" if x["page"] else "email") + f", {x['kind']}")
                    st.text(x["text"])


def page_board() -> None:
    st.header(":material/shield: Security")
    b = C.backend(["board"])
    if "error" in b:
        st.error("Board not available.")
        st.text(C.scrub(b["error"]))
        return
    tickets = b["tickets"]
    cols = st.columns(4, border=True)
    groups = {"GREEN": [t for t in tickets if t["lane"] == "GREEN"],
              "AMBER": [t for t in tickets if t["lane"] == "GREEN" and t["parts"]
                        and any(p["lane"] == "AMBER" for p in t["parts"])],
              "RED": [t for t in tickets if t["lane"] == "RED"],
              "NEEDS_ATTENTION": [t for t in tickets if t["lane"] not in ("GREEN", "RED")]}
    for col, lane in zip(cols, ("GREEN", "AMBER", "RED", "NEEDS_ATTENTION")):
        with col:
            st.metric(LANE_TILE[lane][0], len(groups[lane]), help=LANE_TILE[lane][1])
            for t in groups[lane]:
                st.text(f"{t['ticket'][:8]}  {t['created_at']}")
                if lane in ("RED", "NEEDS_ATTENTION"):
                    st.text(f"  door: {t['door_verdict']}; codes: {', '.join(t['door_reason_codes'] + t['ticket_codes']) or 'none'}")
    st.subheader("Flagged attachments")
    st.caption("Lanes are decided by the system only. AMBER = not sure: the attachment is read and every "
               "answer that cites it shows these codes. RED = don't touch: never read.")
    any_flagged = False
    for t in tickets:
        if t["lane"] != "GREEN" or not t["parts"]:
            continue
        for p in t["parts"]:
            if p["lane"] not in ("AMBER", "RED"):
                continue
            any_flagged = True
            lane_badge(p["lane"])
            st.text(f"Ticket {t['ticket']} · part {p['part_id'][:8]} · {p['type']} · {p['size']} bytes")
            st.text(f"File name: {p['filename'] or ''}")
            codes = p["lane_codes"] if "lane_codes" in p else []
            st.text(f"Codes: {', '.join(codes) or 'none'}")
            st.text(f"Scan: {p['scan']}{' (transient)' if p['scan_transient'] else ''}; "
                    f"scan codes: {', '.join(p['scan_codes']) or 'none'}")
            release = p["release"] if "release" in p else None
            st.caption("Read, with flags on every answer that cites it." if release == "flagged"
                       else "Read." if release == "full"
                       else "Not read: " + (p["not_read_reason"] if "not_read_reason" in p
                                            else "reason not given by this backend") + ".")
    if not any_flagged:
        st.text("none")
    st.subheader("Audit log (lane decisions)")
    table(b["audit"], "no decisions")


# --- main ------------------------------------------------------------------------------------

def main() -> None:
    st.set_page_config(page_title="Ticket intelligence", page_icon=":material/mark_email_read:", layout="wide")
    require_local()
    for k, default in (("demo", False), ("page", "Runs")):
        if k not in st.session_state:
            st.session_state[k] = default
    if "goto" in st.session_state:
        g = st.session_state["goto"]
        del st.session_state["goto"]
        _open(g["ticket"], g["run"], g["kind"])
    with st.sidebar:
        st.title(":material/mark_email_read: Ticket intelligence")
        st.caption("Email and attachment answers with evidence. Runs on this computer only.")
        st.radio("Go to", PAGES, key="page", format_func=lambda p: NAV[p], label_visibility="collapsed")
        st.divider()
        if st.session_state["demo"]:
            st.info("Demo mode (read-only)")
            if st.button("Leave demo mode", key="demo_off"):
                st.session_state["demo"] = False
                if "sel" in st.session_state:
                    del st.session_state["sel"]
                st.rerun()
        else:
            st.button("Open the demo run", key="demo_on", on_click=_demo, icon=":material/play_circle:",
                      help="Read-only view of the real ticket run.", width="stretch")
    {"Upload": page_upload, "Runs": page_runs, "Run view": page_run_view, "Ask": page_ask, "Inside": page_inside,
     "Security board": page_board}[st.session_state["page"]]()


def _demo() -> None:
    t = C.demo_ticket()
    runs = [r for r in C.list_runs() if r["ticket"] == t and r["latest_of_ticket"]]
    st.session_state["demo"] = True
    if runs:
        _open(t, runs[0]["run"])
    else:
        st.session_state["page"] = "Run view"
        if "sel" in st.session_state:
            del st.session_state["sel"]


main()
