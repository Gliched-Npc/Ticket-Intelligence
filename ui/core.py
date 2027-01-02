"""Dashboard helpers with no Streamlit import: settings and token check, safe
paths, run listing, whitelisted views of a pack, the upload vault and pipeline
jobs. Everything shown by the dashboard passes through a whitelist here; no
absolute path, database detail, prompt or key is ever returned for display.
"""

from __future__ import annotations

import datetime as dt
import glob
import hashlib
import json
import os
import re
import subprocess
import time
import uuid

UI_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(UI_DIR)
if os.name == "nt":
    PIPELINE_PY = os.path.join(PROJECT_ROOT, ".venv", "Scripts", "python.exe")
else:
    PIPELINE_PY = os.path.join(PROJECT_ROOT, ".venv", "bin", "python")
ANSWER_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "answer_ticket.py")
BACKEND_SCRIPT = os.path.join(UI_DIR, "backend.py")

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
RUN_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
PENDING_RE = re.compile(r"^_pending_[0-9a-f]{12}_[A-Za-z0-9_]{1,40}$")
# one email of a batch intake (scripts/ingest_batch.py): batch:<batch id>:<its number in the batch>
BATCH_RE = re.compile(r"^batch:(\d{8}T\d{6}Z-[0-9a-f]{6}):(\d{3,6})$")
BATCH_STORED = ("stored", "reprocessed")
IMAGE_RE = re.compile(r"^[0-9a-f]{8}_p\d{3,5}\.png$")
QUALITY_CROP_RE = re.compile(r"^[0-9a-f]{16}_\d{1,2}\.png$")
ISSUE_TYPES = ("conflict", "arithmetic", "calculation", "unit", "date", "broken_reference", "missing", "ambiguous")
ISSUE_CLASSES = ("source_inconsistency", "extraction_error", "uncertain", "unchecked")
ISSUE_SOURCES = ("text", "table", "figure", "chart_reading", "email")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
JOB_RE = re.compile(r"^[0-9a-f]{32}$")
LEGACY = "legacy"
PROVIDERS = ("fake", "gemini", "ollama", "offline")
EMBEDDERS = ("worker", "hash")
DEV_PROVIDERS = ("fake",)
DEV_EMBEDDERS = ("hash",)
DEFAULTS_PATH = os.path.join(UI_DIR, "defaults.json")
LLM_CONFIG = os.path.join(PROJECT_ROOT, "config", "llm.json")
GEMINI_PROFILES = ("testing", "live", "live_alt", "live_helium")
FREE_TIER_NOTE = "Free tier: about 20 calls a day on this model. Use Advanced to pick Flash-Lite for testing."
GEMINI_KEY_MISSING = ("GEMINI_API_KEY is not set (environment or .env): Gemini cannot run, and nothing "
                      "falls back to another provider. Set the key, or pick another provider under Advanced.")
_PROVIDER_LABELS = {"gemini": "Gemini", "ollama": "Ollama (small tickets only)", "offline": "Offline (our own server)", "fake": "fake (UI_DEV only)"}
STATUSES = ("answered", "partly", "abstain")
NO_RECEIPT = "no receipt recorded"
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
PNG_SIG = b"\x89PNG\r\n\x1a\n"
DEFAULT_DEMO_TICKET = "592db799-d251-47b1-b3d1-6d2cc904fbd4"


class UnsafePath(Exception):
    """A requested run, image or job is not a valid id inside its folder."""


# --- settings -----------------------------------------------------------------

def _env_file_value(key: str) -> str | None:
    """One key from the project's .env (never logged, never returned for display)."""
    path = os.path.join(PROJECT_ROOT, ".env")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    return None


def env(key: str, default: str | None = None) -> str | None:
    if key in os.environ:
        return os.environ[key]
    return default


def out_root() -> str:
    return os.path.abspath(env("UI_OUT_ROOT") or os.path.join(PROJECT_ROOT, "out"))


def vault_root() -> str:
    return os.path.abspath(env("UI_VAULT") or os.path.join(UI_DIR, "vault"))


def ui_user() -> str:
    u = env("UI_USER") or "answer-cli"
    if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", u):
        raise ValueError("UI_USER must be 1-64 characters of A-Z a-z 0-9 _ . -")
    return u


def ui_database() -> str | None:
    d = env("UI_DATABASE")
    if d and not re.match(r"^[a-z_][a-z0-9_]{0,62}$", d):
        raise ValueError("UI_DATABASE is not a plain database name")
    return d or None


def max_eml_bytes() -> int:
    return int(env("UI_MAX_EML_MB") or "60") * 1024 * 1024


def demo_ticket() -> str:
    t = env("UI_DEMO_TICKET") or DEFAULT_DEMO_TICKET
    return t if UUID_RE.match(t) else DEFAULT_DEMO_TICKET


def dev_mode() -> bool:
    return env("UI_DEV") == "1"


def provider_options() -> tuple:
    """Gemini, our own server and Ollama; the test provider only with UI_DEV=1."""
    return ("gemini", "offline", "ollama") + (DEV_PROVIDERS if dev_mode() else ())


def embedder_options() -> tuple:
    return ("worker",) + (DEV_EMBEDDERS if dev_mode() else ())


def provider_label(p: str) -> str:
    return _PROVIDER_LABELS[p] if p in _PROVIDER_LABELS else p


def gemini_models() -> dict:
    """Gemini model -> the CLI profile that starts with it, from config/llm.json."""
    cfg = load_json(LLM_CONFIG)
    profiles = _f(cfg, "profiles", {})
    out = {}
    for prof in GEMINI_PROFILES:
        chain = _f(_f(profiles, prof, {}), "chain", [])
        if chain and isinstance(chain[0], str) and chain[0].startswith("gemini-") and chain[0] not in out:
            out[chain[0]] = prof
    return out


def flash_lite_model() -> str:
    """The first model of the 'testing' profile (Flash-Lite)."""
    for m, prof in gemini_models().items():
        if prof == "testing":
            return m
    raise ValueError("config/llm.json has no Gemini testing profile")


def load_defaults() -> dict:
    """Preselected provider, model, embedder and chart reading, from ui/defaults.json."""
    d = load_json(DEFAULTS_PATH)
    if not isinstance(d, dict):
        raise ValueError("ui/defaults.json is missing or not an object")
    out = {k: d[k] for k in ("provider", "model", "embedder") if k in d}
    if "read_charts" in d:
        out["read_charts"] = d["read_charts"] is True
    return out


def offline_problem() -> str | None:
    """Why the offline model cannot be used yet; None when its address is set."""
    cfg = load_json(LLM_CONFIG)
    model = cfg["models"][cfg["profiles"]["offline"]["chain"][0]]
    return None if model["base_url"].strip() else (
        "The offline server is not set up yet: its address (base_url) is empty in config/llm.json. Nothing was sent anywhere.")


def gemini_key_present() -> bool:
    v = os.environ["GEMINI_API_KEY"] if "GEMINI_API_KEY" in os.environ else _env_file_value("GEMINI_API_KEY")
    return bool(v)


def now() -> float:
    return time.time()


def child_env() -> dict:
    """Environment for pipeline subprocesses: UTF-8, and without the UI token."""
    e = dict(os.environ)
    if "UI_TOKEN" in e:
        del e["UI_TOKEN"]
    e["PYTHONUTF8"] = "1"
    e["PYTHONIOENCODING"] = "utf-8"
    return e


# --- text scrubbing ------------------------------------------------------------

_PATH_PATTERNS = [
    re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|,;)\]]*"),                 # C:\... or C:/...
    re.compile(r"\\\\[^\s\"'<>|,;)\]]+"),                            # \\server\share
    re.compile(r"(?<![\w.])/(?:home|Users|tmp|var|etc|mnt|opt|root|c|d)/[^\s\"'<>|,;)\]]*"),
    re.compile(r"(?<![\w/\\])(?:work|out|ui|test_email|config|db|scripts|ticketgate|extraction|\.venv)"
               r"[\\/][^\s\"'<>|,;)\]]*"),
]
_KEY_PATTERNS = [re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), re.compile(r"GEMINI_API_KEY\S*"),
                 re.compile(r"UI_TOKEN\S*")]


def scrub(text) -> str:
    """System text for display: paths and key material replaced. Not used to
    make text 'safe' for HTML: the dashboard never renders HTML."""
    if text is None:
        return ""
    s = str(text)
    for p in _PATH_PATTERNS:
        s = p.sub("[path]", s)
    for p in _KEY_PATTERNS:
        s = p.sub("[withheld]", s)
    return s


# --- safe paths ------------------------------------------------------------------

def _inside(base: str, path: str) -> bool:
    rb = os.path.realpath(base)
    rp = os.path.realpath(path)
    try:
        return os.path.commonpath([rb, rp]) == rb and rp != rb
    except ValueError:          # different drives
        return False


def resolve_run(ticket: str, run_key: str) -> str:
    """The folder of one run, from validated ids only."""
    root = out_root()
    if not isinstance(run_key, str) or not isinstance(ticket, str):
        raise UnsafePath("bad run reference")
    if BATCH_RE.match(run_key):
        return resolve_batch(ticket, run_key)
    if PENDING_RE.match(run_key):
        d = os.path.join(root, run_key)
    elif UUID_RE.match(ticket) and RUN_RE.match(run_key):
        d = os.path.join(root, ticket, run_key)
    elif UUID_RE.match(ticket) and run_key == LEGACY:
        d = os.path.join(root, ticket)
    else:
        raise UnsafePath("bad run reference")
    if not _inside(root, d) or os.path.islink(d) or not os.path.isdir(d):
        raise UnsafePath("run not found")
    return d


def _batch_emails(batch_id: str) -> list:
    """The emails of one batch summary, only for the dashboard's user."""
    s = load_json(os.path.join(out_root(), "_batch", batch_id, "summary.json"))
    if not isinstance(s, dict) or _f(s, "user") != ui_user() or not isinstance(_f(s, "emails"), list):
        return []
    return s["emails"]


def resolve_batch(ticket: str, run_key: str) -> str:
    """The folder of one batch email (out/_batch/<batch id>/<nnn>-<name>), from
    validated ids only; the batch summary must name this ticket at that number."""
    m = BATCH_RE.match(run_key) if isinstance(run_key, str) else None
    if m is None or not (isinstance(ticket, str) and UUID_RE.match(ticket)):
        raise UnsafePath("bad batch reference")
    bid, n = m.group(1), int(m.group(2))
    emails = _batch_emails(bid)
    if not (1 <= n <= len(emails)) or _f(emails[n - 1], "ticket") != ticket:
        raise UnsafePath("batch email not found")
    base = os.path.join(out_root(), "_batch", bid)
    found = [d for d in os.listdir(base) if d.startswith(f"{n:03d}-")] if os.path.isdir(base) else []
    d = os.path.join(base, found[0]) if len(found) == 1 else ""
    if not d or not _inside(base, d) or os.path.islink(d) or not os.path.isdir(d):
        raise UnsafePath("batch email not found")
    return d


def resolve_ask(ticket: str, run_key: str) -> str:
    root = os.path.join(vault_root(), "asks")
    if not (isinstance(ticket, str) and UUID_RE.match(ticket) and isinstance(run_key, str)
            and RUN_RE.match(run_key)):
        raise UnsafePath("bad ask reference")
    d = os.path.join(root, ticket, run_key)
    if not _inside(root, d) or os.path.islink(d) or not os.path.isdir(d):
        raise UnsafePath("ask not found")
    return d


def page_image_bytes(run_dir: str, image_id: str) -> bytes:
    """A page image by id, only from the run's own pages/ folder."""
    if not isinstance(image_id, str) or not IMAGE_RE.match(image_id):
        raise UnsafePath("bad image id")
    pages = os.path.join(run_dir, "pages")
    path = os.path.join(pages, image_id)
    if not _inside(pages, path) or os.path.islink(path) or not os.path.isfile(path):
        raise UnsafePath("image not found")
    if os.path.getsize(path) > MAX_IMAGE_BYTES:
        raise UnsafePath("image too large")
    with open(path, "rb") as fh:
        data = fh.read()
    if not data.startswith(PNG_SIG):
        raise UnsafePath("not a PNG")
    return data


def image_id_from(page_image) -> str | None:
    """'pages/<id>.png' as written in a pack -> '<id>.png', or None."""
    if not isinstance(page_image, str):
        return None
    parts = page_image.replace("\\", "/").split("/")
    if len(parts) == 2 and parts[0] == "pages" and IMAGE_RE.match(parts[1]):
        return parts[1]
    return None


def load_json(path: str):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_JSON_BYTES:
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _f(d, key, default=None):
    return d[key] if isinstance(d, dict) and key in d else default


# --- run listing -------------------------------------------------------------------

def _run_time(run_key: str) -> str | None:
    try:
        t = dt.datetime.strptime(run_key[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        return t.isoformat(timespec="seconds")
    except ValueError:
        return None


def _mtime_iso(path: str) -> str:
    return dt.datetime.fromtimestamp(os.path.getmtime(path), dt.timezone.utc).isoformat(timespec="seconds")


def _describe(d: str) -> tuple[str, str]:
    """(status, provider) of a run folder."""
    a = load_json(os.path.join(d, "answers.json"))
    if isinstance(a, dict):
        sc = _f(a, "status_counts", {})
        counts = ", ".join(f"{k} {sc[k]}" for k in STATUSES if k in sc)
        prov = _f(_f(a, "answer_model", {}), "provider", "unknown")
        return f"complete ({counts})", str(prov)
    s = load_json(os.path.join(d, "stopped.json"))
    if isinstance(s, dict):
        return f"stopped at {_f(s, 'stopped_at', 'unknown stage')}", str(_f(_f(s, "disclosure", {}), "profile", "unknown"))
    g = load_json(os.path.join(d, "gate.json"))
    if isinstance(g, dict):
        return f"gate {_f(g, 'ticket_lane', 'unknown')}; no answers in this folder", "n/a"
    return "no record in this folder", "n/a"


def _open_state(d: str) -> dict:
    """A run folder opens in Run view once it has a pack; otherwise the stopped
    reason, or 'still running'."""
    if os.path.isfile(os.path.join(d, "answers.json")):
        return {"openable": True, "not_open_reason": None}
    s = load_json(os.path.join(d, "stopped.json"))
    if isinstance(s, dict):
        stage = _f(s, "stage", _f(s, "stopped_at", "unknown stage"))
        return {"openable": False, "not_open_reason": scrub(f"stopped at {stage}: {_f(s, 'reason', 'no reason recorded')}")}
    return {"openable": False, "not_open_reason": "still running (no pack yet)"}


def _batch_rows(root: str) -> list[dict]:
    """One row per batch email stored or failed (a gate stop already has its own
    out/<ticket> row; a skipped copy has nothing new)."""
    base = os.path.join(root, "_batch")
    rows: list[dict] = []
    if not os.path.isdir(base) or os.path.islink(base):
        return rows
    for bid in sorted(os.listdir(base)):
        if not RUN_RE.match(bid):
            continue
        for n, e in enumerate(_batch_emails(bid), start=1):
            if not isinstance(e, dict) or not (isinstance(_f(e, "ticket"), str) and UUID_RE.match(e["ticket"])):
                continue
            st = _f(e, "status")
            if st in BATCH_STORED:
                iss = _f(e, "issues")
                if isinstance(iss, dict):
                    kinds = ", ".join(f"{k} {iss[k]}" for k in ISSUE_TYPES if isinstance(_f(iss, k), int))
                    note = f"document issues: {kinds or 'none'}"
                else:
                    note = "document check failed" if isinstance(iss, str) else "document check not run"
                rows.append({"ticket": e["ticket"], "run": f"batch:{bid}:{n:03d}", "time": _run_time(bid),
                             "provider": "n/a", "status": f"batch: {st}, no answers yet; {note}",
                             "latest_of_ticket": False, "openable": True, "not_open_reason": None})
            elif st == "failed":
                rows.append({"ticket": e["ticket"], "run": f"batch:{bid}:{n:03d}", "time": _run_time(bid),
                             "provider": "n/a", "status": f"batch: failed at {scrub(_f(e, 'stage', 'unknown stage'))}",
                             "latest_of_ticket": False, "openable": False,
                             "not_open_reason": scrub(f"failed at {_f(e, 'stage', 'unknown stage')}: "
                                                      f"{_f(e, 'reason', 'no reason recorded')}")})
    return rows


def ask_tickets() -> list[str]:
    """Tickets the Ask page offers: any with answers, or stored by a batch with a build."""
    return sorted({r["ticket"] for r in list_runs() if UUID_RE.match(r["ticket"])
                   and (r["status"].startswith("complete") or r["status"].startswith("batch: stored")
                        or r["status"].startswith("batch: reprocessed"))})


def ticket_names() -> dict[str, str]:
    """ticket -> the name of its email file, from the batch summaries and the upload jobs."""
    names: dict[str, str] = {}
    base = os.path.join(out_root(), "_batch")
    for bid in sorted(os.listdir(base)) if os.path.isdir(base) and not os.path.islink(base) else []:
        for e in _batch_emails(bid) if RUN_RE.match(bid) else []:
            if isinstance(e, dict) and isinstance(_f(e, "ticket"), str) and isinstance(_f(e, "file"), str) \
                    and e["ticket"] not in names:
                names[e["ticket"]] = os.path.splitext(os.path.basename(e["file"]))[0]
    jobs = os.path.join(vault_root(), "jobs")
    for f in sorted(os.listdir(jobs)) if os.path.isdir(jobs) else []:
        rec = load_job(f[:-5]) if f.endswith(".json") and JOB_RE.match(f[:-5]) else None
        if rec is not None and isinstance(_f(rec, "file_name"), str):
            ticket = job_run_ids(job_log(rec))[0]
            if ticket is not None and ticket not in names:
                names[ticket] = os.path.splitext(rec["file_name"])[0]
    return names


def list_runs() -> list[dict]:
    root = out_root()
    runs: list[dict] = []
    if not os.path.isdir(root):
        return runs
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        if os.path.islink(d) or not os.path.isdir(d):
            continue
        if UUID_RE.match(name):
            latest = None
            lp = os.path.join(d, "LATEST")
            if os.path.isfile(lp):
                with open(lp, encoding="utf-8") as fh:
                    v = fh.read().strip()
                latest = v if RUN_RE.match(v) else None
            for sub in sorted(os.listdir(d)):
                sd = os.path.join(d, sub)
                if RUN_RE.match(sub) and os.path.isdir(sd) and not os.path.islink(sd):
                    status, prov = _describe(sd)
                    runs.append({"ticket": name, "run": sub, "time": _run_time(sub), "provider": prov,
                                 "status": status, "latest_of_ticket": sub == latest} | _open_state(sd))
            if any(os.path.isfile(os.path.join(d, f)) for f in ("answers.json", "stopped.json", "gate.json")):
                status, prov = _describe(d)
                a = load_json(os.path.join(d, "answers.json"))
                t = _f(a, "generated_at") if isinstance(a, dict) else None
                runs.append({"ticket": name, "run": LEGACY, "time": str(t) if t else _mtime_iso(d),
                             "provider": prov, "status": status + " (flat pack, before runs per folder)",
                             "latest_of_ticket": latest is None, "openable": True, "not_open_reason": None})
        elif PENDING_RE.match(name):
            g = load_json(os.path.join(d, "gate.json"))
            tid = _f(g, "ticket_id")
            lane = _f(g, "ticket_lane")
            runs.append({"ticket": tid if isinstance(tid, str) and UUID_RE.match(tid) else "unknown",
                         "run": name, "time": _mtime_iso(d), "provider": "n/a",
                         "status": f"gate {lane}" if isinstance(lane, str) else "gate did not finish (no gate record)",
                         "latest_of_ticket": True, "openable": True, "not_open_reason": None})
    runs += _batch_rows(root)
    if runs:
        newest = max(range(len(runs)), key=lambda i: runs[i]["time"] or "")
        for i, r in enumerate(runs):
            r["newest"] = i == newest
    runs.sort(key=lambda r: r["time"] or "", reverse=True)
    return runs


# --- gate view -----------------------------------------------------------------------

def gate_view(g) -> dict | None:
    """Whitelisted gate outcome. Any lane other than GREEN gives verdict and
    reason codes only (fail closed)."""
    if not isinstance(g, dict):
        return None
    lane = _f(g, "ticket_lane")
    door = _f(g, "door_receipt", {})
    base = {"ticket_id": _f(g, "ticket_id") if isinstance(_f(g, "ticket_id"), str)
            and UUID_RE.match(_f(g, "ticket_id")) else None,
            "lane": lane if lane in ("GREEN", "RED", "NEEDS_ATTENTION", "AMBER") else "UNKNOWN",
            "ticket_codes": [str(c) for c in _f(g, "ticket_codes", []) or []],
            "door_verdict": _f(door, "verdict"),
            "door_reason_codes": [str(c) for c in _f(door, "reason_codes", []) or []]}
    if base["lane"] != "GREEN":
        base["restricted"] = True
        return base
    base["restricted"] = False
    sessions = _f(g, "sessions", []) or []
    s0 = sessions[0] if sessions else {}
    scanner = _f(s0, "scanner", {})
    base["session"] = {"trusted": _f(s0, "trusted"), "problems": [scrub(p) for p in _f(s0, "problems", []) or []],
                       "engine": _f(scanner, "engine"), "engine_version": _f(scanner, "engine_version"),
                       "signature_db_version": _f(scanner, "signature_db_version"),
                       "signature_date": _f(scanner, "signature_date"),
                       "canary_verdict": _f(_f(s0, "canary", {}), "verdict"), "n_sessions": len(sessions)}
    base["door"] = {"verdict": _f(door, "verdict"), "reason_codes": base["door_reason_codes"],
                    "duration_ms": _f(door, "duration_ms"), "attempt": _f(door, "attempt"),
                    "size": _f(door, "size"), "sha256": _f(door, "sha256")}
    lanes = _f(g, "part_lanes", {}) or {}
    screens = _f(g, "screens", {}) or {}
    parts = []
    for pid, rc in (_f(g, "receipts", {}) or {}).items():
        pl = lanes[pid] if pid in lanes else None
        parts.append({"part": str(pid)[:8], "scan": _f(rc, "verdict"),
                      "scan_codes": ", ".join(str(c) for c in _f(rc, "reason_codes", []) or []),
                      "attempt": _f(rc, "attempt"), "size": _f(rc, "size"), "duration_ms": _f(rc, "duration_ms"),
                      "lane": pl[0] if isinstance(pl, list) and pl else None,
                      "lane_codes": ", ".join(str(c) for c in pl[1]) if isinstance(pl, list) and len(pl) > 1
                      and isinstance(pl[1], list) else "",
                      "pdf_screen": _f(screens[pid], "lane") if pid in screens else None})
    base["parts"] = parts
    base["n_scans"] = len(_f(g, "scan_history", []) or [])
    rec = _f(g, "recovery", []) or []
    base["recovery"] = {"n_parts": len(rec), "n_identical": sum(1 for r in rec if _f(r, "identical") is True)}
    return base


# --- pack view ---------------------------------------------------------------------------

_CITE_KEYS = ("citation", "chunk_id", "kind", "page_physical", "page_printed", "attachment", "table", "row",
              "quality_class", "readback", "sender", "date_as_written", "message_id", "thread_position")
_CALC_KEYS = ("description", "operation", "model_result", "python_result", "unit", "rendered",
              "matches_model")
_CLAIM_KEYS = ("claim", "text", "quote", "value", "unit", "citation", "chunk", "chunk_id", "verified", "status")


def _strs(x) -> list[str]:
    if isinstance(x, list):
        return [scrub(i) if not isinstance(i, (dict, list)) else scrub(json.dumps(i, ensure_ascii=False))
                for i in x]
    if isinstance(x, str) and x.strip():
        return [scrub(x)]
    return []


def _answer_view(a: dict) -> dict:
    cites = []
    for c in _f(a, "citations", []) or []:
        if not isinstance(c, dict):
            continue
        v = {k: c[k] for k in _CITE_KEYS if k in c}
        v["image_id"] = image_id_from(_f(c, "page_image"))
        cites.append(v)
    calcs = []
    for c in _f(a, "calculations", []) or []:
        if not isinstance(c, dict):
            continue
        v = {k: c[k] for k in _CALC_KEYS if k in c}
        v["operands"] = [{k: o[k] for k in ("role", "value", "chunk", "unit") if k in o}
                         for o in _f(c, "operands", []) or [] if isinstance(o, dict)]
        v["problems"] = _strs(_f(c, "problems", []))
        v["conversions"] = _strs(_f(c, "conversions", []))
        calcs.append(v)
    claims = None
    if "asks" in a and isinstance(a["asks"], list):
        claims = []
        for k in a["asks"]:
            if not isinstance(k, dict):
                continue
            for cl in _f(k, "claims", []) or []:
                if isinstance(cl, dict):
                    row = {"ask": _f(k, "ask_id")}
                    row.update({key: cl[key] for key in _CLAIM_KEYS if key in cl})
                    row["problems"] = "; ".join(_strs(_f(cl, "problems", [])))
                    claims.append(row)
    missing = _f(a, "missing_evidence")
    if missing is None and "missing" in a:
        missing = a["missing"]
    return {"qid": _f(a, "qid"), "question": _f(a, "question"), "question_message": _f(a, "question_message"),
            "status": _f(a, "status"), "model_status": _f(a, "model_status"), "answer": _f(a, "answer"),
            "delivery": "database" if _f(a, "delivery") == "database" else "rag",
            "more_detail": _more_detail(_f(a, "more_detail")),
            "citations": cites, "calculations": calcs, "claims": claims,
            "has_asks": "asks" in a, "conflicts": _f(a, "conflicts"),
            "flags": sorted(_strs(_f(a, "flags", [])), key=lambda f: bool(_NOT_A_REASON.search(f))), "missing_evidence": _strs(missing),
            "numbers_unsupported": _strs(_f(a, "numbers_unsupported", [])),
            "numbers_rounded": _strs(_f(a, "numbers_rounded", [])),
            "low_confidence": [{k: s[k] for k in ("citation", "quality_class", "table", "row") if k in s}
                               for s in _f(a, "low_confidence_sources", []) or [] if isinstance(s, dict)],
            "instructions_applied": [{k: s[k] for k in ("message", "quote", "scope") if k in s}
                                     for s in _f(a, "instructions_applied", []) or [] if isinstance(s, dict)],
            "withheld": _f(a, "model_answer_withheld")}


# flags that only tell about the sources or the run, never why an answer is not full: shown after the reasons
_NOT_A_REASON = re.compile(r"^(?:document issue|source conflict reported|fallback model|a rule in the question was not checked)\b|added to the citations$"
                           r"|is a chart or image region|is figure text grouped")


def answered_by(m: dict) -> str:
    """The model behind a run's answers, in words."""
    if m["provider"] == "database":
        return "Answered from the stored tables"
    where = {"gemini": "API", "server": "our own server", "ollama": "our own machine"}
    return (f"Answered by {m['model'] or 'an unknown model'}" + (f" ({where[m['provider']]})" if m["provider"] in where else "")
            + (", a fallback: the first model failed" if m["fallback"] else "") + (", from a stored reply" if m["replayed"] else ""))


def worth_knowing(flags: list[str]) -> list[str]:
    """What the reader of a full answer must see without opening a tab."""
    return ["Some of the evidence found was not sent to the model, to stay within its size limit."
            if f == "reduced evidence" else f for f in flags
            if f == "reduced evidence" or f.startswith("a rule in the question was not checked")]


def _more_detail(d) -> dict | None:
    """RAG's longer answer, shown under a database answer: {"answer", "pages"}."""
    if not isinstance(d, dict) or not isinstance(_f(d, "answer"), str):
        return None
    return {"answer": d["answer"], "pages": [p for p in _f(d, "pages", []) or [] if isinstance(p, int)]}


def withheld_text(a: dict) -> str:
    """Why the model's answer is not shown: internal details in it, or nothing in it could be confirmed."""
    if any(f.startswith("output withheld") for f in a["flags"]):
        return "The model's output was withheld by the leak guard."
    return "An answer was found, but it could not be confirmed against the report, so it is not shown."


def _disclosure_text(run_dir: str) -> str | None:
    """The 'Models, calls and data sent' section of the pack's answers.md."""
    p = os.path.join(run_dir, "answers.md")
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    out, on = [], False
    for ln in lines:
        if ln.startswith("## "):
            if on:
                break
            on = ln.strip().lower().startswith("## models, calls and data sent")
            continue
        if on:
            out.append(ln)
    text = "\n".join(out).strip()
    return scrub(text.replace("`", "")) if text else None


def _conservation_view(c) -> dict | None:
    if not isinstance(c, dict) or "chunks" not in c:
        return None
    ch = c["chunks"]
    docs = []
    for pid, d in (_f(ch, "documents", {}) or {}).items():
        m = _f(_f(c, "model", {}), pid, {})
        docs.append({"part": str(pid)[:8], "adapter": _f(m, "adapter"), "pages": _f(d, "n_pages"),
                     "pages_with_chunks": _f(d, "n_pages_with_chunks"), "chunks": _f(d, "n_chunks"),
                     "words_in_text_and_tables": _f(d, "n_text_table_words"),
                     "uncovered_words": _f(d, "n_uncovered_words"), "skipped_blocks": _f(d, "n_skipped_blocks"),
                     "problems": _f(d, "n_problems"),
                     "block_kinds": ", ".join(f"{k} {v}" for k, v in (_f(m, "block_kinds", {}) or {}).items()),
                     "table_quality": ", ".join(f"{k} {v}" for k, v in (_f(m, "table_quality", {}) or {}).items())})
    em = _f(ch, "email", {})
    st = _f(c, "storage", {})
    return {"sealed": _f(c, "sealed"), "n_chunks": _f(ch, "n_chunks"), "kinds": _f(ch, "kinds", {}),
            "quality": _f(ch, "quality", {}), "documents": docs,
            "email": {k: _f(em, k) for k in ("n_messages", "n_messages_with_chunk", "n_leaf_parts",
                                              "n_leaf_parts_with_chunk", "n_released_parts_rehashed",
                                              "n_chain_breaks", "n_problems")},
            "vectors": {k: v for k, v in (_f(c, "vectors", {}) or {}).items()
                        if k in ("n", "dim", "finite", "not_unit", "bit_identical", "max_abs_diff")},
            "readback": {k: v for k, v in (_f(st, "readback", {}) or {}).items() if k.startswith("n_")},
            "stages": _f(_f(st, "identities", {}), "stages", {}),
            "hash_mismatch": _f(_f(st, "identities", {}), "n_hash_mismatch"),
            "hnsw_recall_at_10": _f(st, "hnsw_recall_at_10")}


def pack_view(run_dir: str) -> dict:
    """Everything the run view may show, whitelisted."""
    a = load_json(os.path.join(run_dir, "answers.json"))
    s = load_json(os.path.join(run_dir, "stopped.json"))
    g = load_json(os.path.join(run_dir, "gate.json"))
    v: dict = {"gate": gate_view(g), "has_answers": isinstance(a, dict), "stopped": None}
    if isinstance(s, dict):
        v["stopped"] = {"stopped_at": _f(s, "stopped_at"), "reason": scrub(_f(s, "reason"))}
    if not isinstance(a, dict):
        return v
    calls = [{k: c[k] for k in ("purpose", "provider", "model", "replayed", "fallback", "tokens_in",
                                "tokens_out", "tokens_thinking", "prompt_bytes") if k in c}
             for c in _f(a, "calls", []) or [] if isinstance(c, dict)]
    d = _f(a, "disclosure", {}) or {}
    disclosure = {k: d[k] for k in ("profile", "calls_sent", "calls_replayed", "calls_refused",
                                     "calls_failed_attempts", "bytes_sent", "images_sent", "tokens_in",
                                     "tokens_out", "tokens_thinking", "n_chunk_ids_sent", "cost", "cost_note",
                                     "free_tier_note") if k in d}
    if "models_used" in d and isinstance(d["models_used"], dict):
        disclosure["models_used"] = ", ".join(f"{k} x{n}" for k, n in d["models_used"].items())
    routes = []
    for pid, r in (_f(a, "extraction_routes", {}) or {}).items():
        routes.append({"part": str(pid)[:8], "file": _f(r, "filename"), "route": _f(r, "route"),
                       "pages": _f(r, "n_pages"),
                       "pages_needing_ocr": len(_f(r, "pages_needing_ocr", []) or [])
                       if "pages_needing_ocr" in r else None})
    frozen = _f(a, "frozen_runs", {}) or {}
    rb = _f(a, "readback", {}) or {}
    models = _f(a, "models", {}) or {}
    em = _f(a, "email", {}) or {}
    v.update({
        "ticket_id": _f(a, "ticket_id"), "run_id": _f(a, "run_id"), "generated_at": _f(a, "generated_at"),
        "build_id": _f(a, "build_id"), "status_counts": _f(a, "status_counts", {}),
        "delivery_counts": _f(a, "delivery_counts", {}),
        "schema_status": _f(a, "schema_status"),
        "answer_model": {k: _f(_f(a, "answer_model", {}), k) for k in ("provider", "model", "fallback", "replayed")},
        "email": {"sha256": _f(em, "sha256"), "bytes": _f(em, "bytes"),
                  "unchanged_after_run": _f(em, "sha256") == _f(em, "sha256_after_run")
                  if "sha256_after_run" in em else None},
        "answers": [_answer_view(x) for x in _f(a, "answers", []) or [] if isinstance(x, dict)],
        "thread": [{k: m[k] for k in ("id", "from", "date_as_written", "position", "source", "chunk_id") if k in m}
                   for m in _f(a, "thread", []) or [] if isinstance(m, dict)],
        "calls": calls, "disclosure": disclosure, "disclosure_text": _disclosure_text(run_dir),
        "conservation": _conservation_view(_f(a, "conservation")),
        "stage_seconds": {k: v2 for k, v2 in (_f(a, "stage_seconds", {}) or {}).items()
                          if isinstance(v2, (int, float))},
        "readback": {"ok": _f(rb, "ok"), "n_cited_chunks": _f(rb, "n_cited_chunks"),
                     "n_read_back": _f(rb, "n_read_back"), "n_missing": len(_f(rb, "missing", []) or []),
                     "n_hash_mismatch": len(_f(rb, "hash_mismatch", []) or [])},
        "routes": routes,
        "frozen": [{"verified_files": _f(_f(x, "verify", {}), "verified_files")} for x in frozen.values()]
        if isinstance(frozen, dict) else [],
        "models": {"embedder": {k: _f(_f(models, "embedder", {}), k) for k in ("model_id", "revision", "device")},
                   "reranker": {k: _f(_f(models, "reranker", {}), k) for k in ("model_id", "revision", "device")}},
        "retrieval": {q: {"hits": len(_f(r, "hits", []) or []), "top_weak": _f(r, "top_weak"),
                          "rerank_candidates": _f(_f(r, "rerank", {}), "candidates")}
                      for q, r in (_f(a, "retrieval", {}) or {}).items() if isinstance(r, dict)},
        "limitations": _strs(_f(a, "limitations", [])),
    })
    return v


def quality_crop_bytes(run_dir: str, crop_id: str) -> bytes:
    """A document-issue crop by id, only from the run's own quality/ folder."""
    if not isinstance(crop_id, str) or not QUALITY_CROP_RE.match(crop_id):
        raise UnsafePath("bad crop id")
    d = os.path.join(run_dir, "quality")
    path = os.path.join(d, crop_id)
    if not _inside(d, path) or os.path.islink(path) or not os.path.isfile(path):
        raise UnsafePath("crop not found")
    if os.path.getsize(path) > MAX_IMAGE_BYTES:
        raise UnsafePath("crop too large")
    with open(path, "rb") as fh:
        data = fh.read()
    if not data.startswith(PNG_SIG):
        raise UnsafePath("not a PNG")
    return data


def _crop_id(crop) -> str | None:
    if not isinstance(crop, str):
        return None
    parts = crop.replace("\\", "/").split("/")
    return parts[1] if len(parts) == 2 and parts[0] == "quality" and QUALITY_CROP_RE.match(parts[1]) else None


def quality_view(run_dir: str) -> dict | None:
    """The run's document issues (Task 8, quality_issues.json), whitelisted;
    None when the run has no validation record."""
    q = load_json(os.path.join(run_dir, "quality_issues.json"))
    if not isinstance(q, dict):
        return None
    issues = []
    for i in _f(q, "issues", []) or []:
        if not isinstance(i, dict) or _f(i, "type") not in ISSUE_TYPES or _f(i, "class") not in ISSUE_CLASSES:
            continue
        ev = []
        for e in _f(i, "evidence", []) or []:
            if not isinstance(e, dict):
                continue
            loc = _f(e, "location", {}) or {}
            ev.append({"source": _f(e, "source") if _f(e, "source") in ISSUE_SOURCES else "?",
                       "value": scrub(_f(e, "raw")) if _f(e, "raw") is not None else "",
                       "page": _f(loc, "page_physical") if isinstance(_f(loc, "page_physical"), int) else None,
                       "printed": scrub(_f(loc, "page_printed")), "context": scrub(_f(e, "context")),
                       "crop_id": _crop_id(_f(e, "crop"))})
        reads = []
        for r in _f(i, "readings", []) or []:
            if not isinstance(r, dict):
                continue
            for x in _f(r, "reads", []) or []:
                if isinstance(x, dict):
                    reads.append({"spot": _f(r, "spot"), "stored": scrub(_f(r, "stored")),
                                  "outcome": scrub(_f(r, "outcome")), "reader": scrub(_f(x, "reader")),
                                  "read": scrub(_f(x, "text") if "text" in x else "error: " + str(_f(x, "error")))})
        issues.append({"type": i["type"], "class": i["class"], "summary": scrub(_f(i, "summary")),
                       "reason": scrub(_f(i, "class_reason")), "match": scrub(_f(i, "match")),
                       "evidence": ev, "readings": reads})
    count = {}
    for i in issues:
        count[(i["type"], i["class"])] = (count[(i["type"], i["class"])] if (i["type"], i["class"]) in count else 0) + 1
    return {"n_facts": _f(q, "n_facts") if isinstance(_f(q, "n_facts"), int) else None,
            "seconds": _f(q, "seconds") if isinstance(_f(q, "seconds"), (int, float)) else None,
            "counts": [{"type": t, "class": c, "issues": n} for (t, c), n in sorted(count.items())],
            "issues": issues}


def stage_receipts(v: dict) -> list[dict]:
    """One row per pipeline stage: what this run folder records, or NO_RECEIPT."""
    g = v["gate"]
    cons = v["conservation"] if "conservation" in v else None
    ss = v["stage_seconds"] if "stage_seconds" in v else {}

    def t(*keys):
        vals = [ss[k] for k in keys if k in ss]
        return f"{sum(vals):.2f} s" if vals else "no timing recorded"

    rows = []
    if g is None:
        rows.append(("email intake", NO_RECEIPT + " in this run folder (reused ticket; receipts are in the database)", ""))
        rows.append(("security gate", NO_RECEIPT + " in this run folder (reused ticket; receipts are in the database)", t("gate")))
    elif g["restricted"]:
        rows.append(("email intake", "withheld: ticket not GREEN", ""))
        rows.append(("security gate", f"lane {g['lane']}, door scan {g['door_verdict']}", ""))
    else:
        rows.append(("email intake", f"{g['recovery']['n_identical']}/{g['recovery']['n_parts']} parts recovered byte-identical", "no timing recorded"))
        rows.append(("security gate", f"lane {g['lane']}; {g['n_scans']} scans; door {g['door']['verdict']}", t("gate")))
    routes = v["routes"] if "routes" in v else []
    rows.append(("document profiling", f"{len(routes)} PDF route(s)" if routes else NO_RECEIPT, "no timing recorded"))
    rows.append(("parsing", f"{len(cons['documents'])} document(s) modelled" if cons and cons["documents"] else NO_RECEIPT,
                 "no timing recorded"))
    fz = v["frozen"] if "frozen" in v else []
    rows.append(("extraction (OCR)", f"{len(fz)} frozen run(s) verified, files {[x['verified_files'] for x in fz]}"
                 if fz else NO_RECEIPT + " (no PDF needed OCR, or none bound)", t("extraction")))
    rows.append(("reconstruction", NO_RECEIPT + " (folded into parsing)", ""))
    rows.append(("chunking", f"{cons['n_chunks']} chunks" if cons else NO_RECEIPT, ""))
    rows.append(("embedding", f"{cons['vectors']['n']} vectors" if cons and "n" in cons["vectors"] else NO_RECEIPT, ""))
    rows.append(("storage", f"read back {cons['readback']['n_read_back']}" if cons and "n_read_back" in cons["readback"]
                 else NO_RECEIPT, t("build")))
    rows.append(("indexing", f"HNSW recall@10 {cons['hnsw_recall_at_10']}" if cons and cons["hnsw_recall_at_10"] is not None
                 else NO_RECEIPT, ""))
    rt = v["retrieval"] if "retrieval" in v else {}
    rows.append(("retrieval", f"{len(rt)} question(s)" if rt else NO_RECEIPT, t("answer_retrieval")))
    calls = v["calls"] if "calls" in v else []
    rows.append(("answering", f"{len(calls)} model call(s)" if calls else NO_RECEIPT,
                 t("answer_call1_extract", "answer_call2_answer", "answer_verify_readback")))
    return [{"stage": a, "receipt": b, "time": c} for a, b, c in rows]


# --- vault and jobs -------------------------------------------------------------------------

def save_eml(data: bytes) -> str:
    """Store upload bytes by sha256 in the vault (never overwritten); return the hash."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("empty upload")
    if len(data) > max_eml_bytes():
        raise ValueError("upload over the size limit")
    sha = hashlib.sha256(data).hexdigest()
    d = os.path.join(vault_root(), "emails")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{sha}.eml")
    if not os.path.isfile(path):
        tmp = os.path.join(d, f".{sha}.{uuid.uuid4().hex}.part")
        with open(tmp, "xb") as fh:
            fh.write(data)
        try:
            os.replace(tmp, path) if not os.path.exists(path) else os.remove(tmp)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    with open(path, "rb") as fh:
        if hashlib.sha256(fh.read()).hexdigest() != sha:
            raise ValueError("stored upload does not match its hash")
    return sha


def email_message_id(data: bytes) -> str | None:
    """The top-level Message-ID header as written, or None. Only the header
    block is parsed; the body and attachments are not read here."""
    from email.parser import BytesHeaderParser
    from email import policy
    try:
        h = BytesHeaderParser(policy=policy.compat32).parsebytes(bytes(data))
    except Exception:
        return None
    v = h["Message-ID"]
    v = " ".join(str(v).split()) if v is not None else ""
    return v[:998] if v else None


def check_upload(sha: str, message_id: str | None) -> dict:
    """Earlier tickets of this user with the same email bytes, or the same
    Message-ID with different bytes (backend `uploads`). On a backend error
    the result carries "error", and the caller says the check did not run."""
    if not SHA_RE.match(sha):
        raise ValueError("bad hash")
    return backend(["uploads", "--sha", sha, "--message-id", message_id or ""])


def _vault_eml(sha: str) -> str:
    if not SHA_RE.match(sha):
        raise UnsafePath("bad hash")
    p = os.path.join(vault_root(), "emails", f"{sha}.eml")
    if not os.path.isfile(p):
        raise UnsafePath("not in the vault")
    return p


_PROCS: dict[str, subprocess.Popen] = {}


def _jobs_dir() -> str:
    return os.path.join(vault_root(), "jobs")


def _job_path(job_id: str) -> str:
    if not isinstance(job_id, str) or not JOB_RE.match(job_id):
        raise UnsafePath("bad job id")
    return os.path.join(_jobs_dir(), f"{job_id}.json")


def save_job(job: dict) -> None:
    p = _job_path(job["job_id"])
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(job, fh)
    os.replace(tmp, p)


def load_job(job_id: str) -> dict | None:
    j = load_json(_job_path(job_id))
    return j if isinstance(j, dict) else None


def _start(kind: str, cmd: list[str], meta: dict) -> dict:
    jobs = _jobs_dir()
    os.makedirs(jobs, exist_ok=True)
    job_id = uuid.uuid4().hex
    log_path = os.path.join(jobs, f"{job_id}.log")
    if os.name == "nt":
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
    else:
        kw = {"start_new_session": True}
    with open(log_path, "xb") as logf:
        p = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             cwd=PROJECT_ROOT, env=child_env(), **kw)
    _PROCS[job_id] = p
    job = dict(meta, job_id=job_id, kind=kind, started=time.time(), pid=p.pid, status="running")
    attempts = list(meta["attempts"]) if "attempts" in meta else []
    attempts.append({"job_id": job_id, "model": _f(meta, "model"), "provider": _f(meta, "provider"),
                     "started": job["started"]})
    job["attempts"] = attempts
    with open(os.path.join(jobs, f"{job_id}.json"), "x", encoding="utf-8", newline="\n") as fh:
        json.dump(job, fh)
    return job


def _check_provider(provider: str, embedder: str, model) -> str | None:
    """Validate the choice; return the Gemini profile for the model (None otherwise)."""
    if provider not in PROVIDERS or embedder not in EMBEDDERS:
        raise ValueError("bad provider or embedder")
    if provider == "offline" and offline_problem():
        raise ValueError(offline_problem())
    if provider != "gemini":
        return None
    models = gemini_models()
    if model not in models:
        raise ValueError("unknown Gemini model (not in config/llm.json)")
    if not gemini_key_present():
        raise ValueError(GEMINI_KEY_MISSING)
    return models[model]


def start_answer_job(sha: str, provider: str, embedder: str, model: str | None = None,
                     file_name: str | None = None, size: int | None = None, attempts: list | None = None,
                     read_charts: bool = False, allow_fallback: bool = True, reuse: bool = False) -> dict:
    profile = _check_provider(provider, embedder, model)
    cmd = [PIPELINE_PY, "-I", ANSWER_SCRIPT, "--eml", _vault_eml(sha), "--provider", provider,
           "--questions", "auto", "--user", ui_user(), "--embedder", embedder, "--out-root", out_root()]
    if profile is not None:
        cmd += ["--profile", profile]
        if not allow_fallback:
            cmd += ["--no-fallback"]
    if reuse:
        cmd += ["--reuse"]
    if ui_database():
        cmd += ["--database", ui_database()]
    if read_charts and provider == "gemini":
        cmd += ["--read-charts"]                 # chart images go to the Gemini vision model
    name = os.path.basename(str(file_name))[:120] if file_name else f"{sha[:12]}.eml"
    meta = {"sha": sha, "provider": provider, "model": model if provider == "gemini" else provider,
            "embedder": embedder, "file_name": name, "size": int(size) if size is not None else None,
            "cmd_profile": profile, "no_fallback": bool(profile is not None and not allow_fallback),
            "reuse": bool(reuse), "attempts": attempts or [],
            "read_charts": bool(read_charts and provider == "gemini")}
    return _start("answer", cmd, meta)


def start_ask_job(ticket: str, question: str, provider: str, embedder: str, model: str | None = None,
                  read_charts: bool = False, fresh: bool = False) -> dict:
    if not UUID_RE.match(ticket):
        raise ValueError("bad ticket, provider or embedder")
    profile = _check_provider(provider, embedder, model)
    q = "\n".join(filter(None, (" ".join(ln.split()) for ln in str(question).splitlines())))    # lines may be numbered questions
    if not q:
        raise ValueError("the question is empty")
    cmd = [PIPELINE_PY, "-I", BACKEND_SCRIPT, "ask", "--ticket", ticket, "--question", q,
           "--provider", provider, "--embedder", embedder, "--user", ui_user(), "--vault", vault_root()]
    if profile is not None:
        cmd += ["--profile", profile]
    if read_charts and provider == "gemini":
        cmd += ["--read-charts"]                 # chart images go to the Gemini vision model
    if fresh:
        cmd += ["--fresh"]                       # a new call even when the same one is stored
    if ui_database():
        cmd += ["--database", ui_database()]
    return _start("ask", cmd, {"ticket": ticket, "provider": provider, "embedder": embedder,
                               "model": model if provider == "gemini" else provider, "cmd_profile": profile})


def retry_job(job: dict) -> dict:
    """A new answer job for the same upload on Flash-Lite (reusing any sealed build)."""
    if _f(job, "kind") != "answer":
        raise ValueError("only an upload job can be retried")
    rec = load_job(job["job_id"]) or job
    new = start_answer_job(rec["sha"], "gemini", rec["embedder"], model=flash_lite_model(),
                           file_name=_f(rec, "file_name"), size=_f(rec, "size"),
                           attempts=list(_f(rec, "attempts", [])), read_charts=bool(_f(rec, "read_charts", False)),
                           allow_fallback=True, reuse=True)
    rec["retried_by"] = new["job_id"]
    save_job(rec)
    return new


def job_log(job: dict) -> str:
    if not JOB_RE.match(_f(job, "job_id", "")):
        raise UnsafePath("bad job id")
    p = os.path.join(vault_root(), "jobs", f"{job['job_id']}.log")
    if not os.path.isfile(p):
        return ""
    with open(p, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def job_returncode(job: dict) -> int | None:
    """None while running; an int when finished; -999 if the process is unknown
    (the dashboard was restarted): treated as finished, result read from the log."""
    jid = _f(job, "job_id", "")
    if jid not in _PROCS:
        return -999
    return _PROCS[jid].poll()


def wait_job(job: dict, timeout: float) -> int | None:
    jid = job["job_id"]
    try:
        return _PROCS[jid].wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return None


def current_job(job: dict) -> dict:
    """The job's record as stored (status, end time, attempts), else the given dict."""
    try:
        rec = load_job(_f(job, "job_id", ""))
    except UnsafePath:
        rec = None
    return rec if rec is not None else job


def finish_job(job: dict, rc: int) -> dict:
    """Record the end time and status once, when the process is seen finished."""
    rec = current_job(job)
    if "finished_at" in rec:
        return rec
    end = _pack_written_at(rec) if rc == -999 else None
    if end is None and rc == -999:
        lp = os.path.join(_jobs_dir(), f"{rec['job_id']}.log")
        end = os.path.getmtime(lp) if os.path.isfile(lp) else rec["started"]
    rec["finished_at"] = end if end is not None else now()
    rec["status"] = "finished" if rc == 0 else ("unknown" if rc == -999 else "failed")
    rec["returncode"] = rc
    try:
        save_job(rec)
    except (OSError, UnsafePath):
        pass
    return rec


def _pack_written_at(job: dict) -> float | None:
    """Wall time of the 'pack written' log line (local clock, on or after the start)."""
    try:
        log = job_log(job)
    except UnsafePath:
        return None
    for ln in log.splitlines():
        m = _LINE.match(ln.strip())
        if m and m.group(4).startswith("pack: "):
            start = dt.datetime.fromtimestamp(job["started"])
            t = start.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3)), microsecond=0)
            if t.timestamp() < job["started"] - 1:
                t += dt.timedelta(days=1)
            return t.timestamp()
    return None


def job_elapsed(job: dict) -> float:
    """Seconds from start to the recorded end (finished-at, else the 'pack written'
    event); only a running job counts up to now."""
    rec = current_job(job)
    if "finished_at" in rec:
        return rec["finished_at"] - rec["started"]
    end = _pack_written_at(rec)
    if end is not None:
        return end - rec["started"]
    rc = job_returncode(rec)
    if rc is not None:
        return finish_job(rec, rc)["finished_at"] - rec["started"]
    return now() - rec["started"]


_TRANSIENT = [
    (re.compile(r"HTTP (500|502|503|504)\b"), "Gemini HTTP {0} (transient)"),
    (re.compile(r"HTTP 429\b|RESOURCE_EXHAUSTED|daily cap reached|[Qq]uota"), "Gemini quota or rate limit"),
]


def transient_error(log_text: str) -> str | None:
    """A fixed label for a transient Gemini error in the log (never the raw line)."""
    found = None
    for ln in log_text.splitlines():
        for rx, label in _TRANSIENT:
            m = rx.search(ln)
            if m:
                found = label.format(*m.groups())
                break
    return found


_TICKET_LINE = re.compile(r"^(?:gate: ticket|reusing ticket) ([0-9a-f-]{36})\b")
_PACKDIR_LINE = re.compile(r"^pack directory: .*?[\\/]([0-9a-f-]{36})[\\/](\d{8}T\d{6}Z-[0-9a-f]{6})\s*$")


def job_run_ids(log_text: str) -> tuple[str | None, str | None]:
    """(ticket, run) the job's log names, if it got that far."""
    ticket = run = None
    for ln in log_text.splitlines():
        m = _LINE.match(ln.strip())
        if not m:
            continue
        msg = m.group(4)
        mt = _TICKET_LINE.match(msg)
        if mt and UUID_RE.match(mt.group(1)):
            ticket = mt.group(1)
        mp = _PACKDIR_LINE.match(msg)
        if mp and UUID_RE.match(mp.group(1)) and RUN_RE.match(mp.group(2)):
            ticket, run = mp.group(1), mp.group(2)
    return ticket, run


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)  # type: ignore[attr-defined]
    else:
        import signal
        try:
            os.killpg(os.getpgid(int(pid)), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


def stop_job(job: dict, write_record: bool = True) -> dict:
    """Stop this job's own process and its children (the PID in the job record,
    only if this dashboard started it), then record the stop: stopped.json in the
    run folder through receipts.stop_run (ui/backend.py stop) and status
    'cancelled' in the job record."""
    jid = _f(job, "job_id", "")
    rec = current_job(job)
    if jid not in _PROCS or _PROCS[jid].pid != _f(rec, "pid"):
        raise ValueError("this job's process was not started by this dashboard; not stopped")
    proc = _PROCS[jid]
    if proc.poll() is None:
        _kill_tree(proc.pid)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
    log = job_log(rec)
    events = parse_progress(log)["events"]
    stage = events[-1]["event"] if events else "before the first stage"
    rec["status"] = "cancelled"
    rec["finished_at"] = now()
    rec["stopped_stage"] = stage
    rec["stop_reason"] = "cancelled by user"
    if write_record and _f(rec, "kind") == "answer":
        ticket, run = job_run_ids(log)
        if ticket is not None:
            args = ["stop", "--ticket", ticket, "--stage", stage, "--reason", "cancelled by user",
                    "--out-root", out_root()]
            if run is not None:
                args += ["--run", run]
            r = backend(args)
            rec["stop_record"] = "written" if "ok" in r else "not written: " + scrub(_f(r, "error", "unknown"))
            if "run" in r and isinstance(r["run"], str) and RUN_RE.match(r["run"]):
                rec["stopped_run"] = {"ticket": ticket, "run": r["run"]}
            elif run is not None:
                rec["stopped_run"] = {"ticket": ticket, "run": run}
        else:
            rec["stop_record"] = "not written: the gate had not named a ticket yet"
    save_job(rec)
    return rec


_LINE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\] (.*)$")
_EVENTS = [
    (re.compile(r"^reusing ticket"), "gate: reused a GREEN ticket"),
    (re.compile(r"^gate: scan"), "gate: scan, intake, lanes"),
    (re.compile(r"^gate: ticket \S+ GREEN$"), "gate: GREEN"),
    (re.compile(r"^pack directory"), "run folder created"),
    (re.compile(r"^extraction controller started"), "extraction: OCR controller started"),
    (re.compile(r"^extraction progress: stage (\w{1,30})$"), "extraction: OCR stage {0}"),
    (re.compile(r"^extraction: (\d{1,4}) questions, (\d{1,4}) instructions"),
     "answering: call 1 done ({0} questions, {1} instructions)"),
    (re.compile(r"^extraction: .*: (native text layer|frozen run|extraction controller|not released)$"),
     "extraction: route {0}"),
    (re.compile(r"^build: model"), "build: chunks, embeddings, storage, checks"),
    (re.compile(r"^build [0-9a-f-]{36}$"), "build: done"),
    (re.compile(r"^charts:"), "answering: charts checked"),
    (re.compile(r"^answer: schema problems"), "answering: one repair call"),
    (re.compile(r"^pack: "), "pack written"),
    (re.compile(r"^STOPPED"), "stopped: answering could not finish"),
    (re.compile(r"^ask: (\w{1,30})$"), "ask: {0}"),
]
_FAILS = [
    (re.compile(r"lane (RED|NEEDS_ATTENTION): nothing is released"), "gate: {0}, nothing released"),
    (re.compile(r"^gate failed \(exit"), "gate: failed before a verdict"),
    (re.compile(r"^extraction over its time budget"), "extraction: over its time budget (stopped)"),
    (re.compile(r"^extraction controller exit code"), "extraction: controller failed"),
    (re.compile(r"^(audit|freeze)\.py failed"), "extraction: {0} failed"),
    (re.compile(r"^build failed"), "build: failed"),
    (re.compile(r"^a scanned PDF has no frozen run"), "extraction: scanned PDF needs a run without reuse"),
]


def parse_progress(log_text: str) -> dict:
    """Known stage events (label and seconds since the first one) and a known
    failure, from the job log. Unknown lines are never shown."""
    events, first = [], None
    failure = None
    for ln in log_text.splitlines():
        m = _LINE.match(ln.strip())
        if m:
            secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            if first is None:
                first = secs
            msg = m.group(4)
            for rx, label in _EVENTS:
                mm = rx.match(msg)
                if mm:
                    events.append({"at_s": (secs - first) % 86400, "event": label.format(*mm.groups())})
                    break
            continue
        s = ln.strip()
        if s.startswith("SystemExit:"):
            s = s[len("SystemExit:"):].strip()
        for rx, label in _FAILS:
            mm = rx.search(s)
            if mm:
                failure = label.format(*mm.groups())
    return {"events": events, "failure": failure}


def final_result(log_text: str) -> dict | None:
    """The JSON summary the pipeline prints last: ticket and run id only."""
    i = log_text.rfind("\n{\n")
    if i < 0:
        return None
    try:
        obj = json.loads(log_text[i:].strip())
    except ValueError:
        return None
    t, r = _f(obj, "ticket"), _f(obj, "run_id")
    if isinstance(t, str) and UUID_RE.match(t) and isinstance(r, str) and RUN_RE.match(r):
        return {"ticket": t, "run": r}
    return None


def pending_gate_for(sha: str, since: float) -> str | None:
    """The out/_pending_* folder this job's gate left behind (a ticket that is
    not GREEN never gets a run folder)."""
    if not SHA_RE.match(sha):
        return None
    best = None
    for d in glob.glob(os.path.join(out_root(), f"_pending_{sha[:12]}_*")):
        name = os.path.basename(d)
        if PENDING_RE.match(name) and os.path.getmtime(d) >= since - 5 \
                and os.path.isfile(os.path.join(d, "gate.json")):
            if best is None or os.path.getmtime(d) > os.path.getmtime(os.path.join(out_root(), best)):
                best = name
    return best


# --- backend calls (database reads only; lanes are set by the system) ------------------------------

def backend(args: list[str], timeout: float = 120.0) -> dict:
    """Run ui/backend.py with the pipeline's interpreter; retried once. Returns
    its JSON result, or {'error': ...} with a fixed message (stderr is never shown)."""
    cmd = [PIPELINE_PY, "-I", BACKEND_SCRIPT, *args, "--user", ui_user(), "--vault", vault_root()]
    if ui_database():
        cmd += ["--database", ui_database()]
    last = "backend unavailable"
    for _ in range(2):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout, cwd=PROJECT_ROOT, env=child_env(),
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except subprocess.TimeoutExpired:
            last = "backend timed out"
            continue
        for ln in reversed(p.stdout.splitlines()):
            if ln.startswith("UIJSON:"):
                try:
                    return json.loads(ln[len("UIJSON:"):])
                except ValueError:
                    break
        last = f"backend failed (exit {p.returncode})"
    return {"error": last}
