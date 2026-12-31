"""Shared, stdlib-only helpers for an extraction run (any PDF, any page count).

Imported by the controller (.venv), the stage-1 worker (.venv-paddle) and the
stage-2 worker (.venv), so it must not import anything outside the stdlib.

Layout of a run directory (default work/extract_run):
  manifest.json            run config + config hash
  pages/pNNN/record.json   one page record (accounting, route, status, labels)
  pages/pNNN/stage1.json   stage-1 model outputs (orientation, layout, table regions, timings)
  pages/pNNN/words.json    raw OCR lines + word boxes + confidences
  pages/pNNN/tables.json   table analysis: x-rebuild, checks, unit, escalation decision (cheap, recomputable)
  pages/pNNN/stage2_tK.json  stage-2 read of table K (raw model output, attempts)
  pages/pNNN/result.json   the page result: every piece marked with its source
  tables_summary.json      every table's decision and rules, across pages
  pages/pNNN/charts/       chart / image crops ("chart: not yet read")
  progress.json / progress.txt   live progress, ETA, budget warning
  events.log               one line per decision / error
  run.lock                 PID of the live controller
Every write is atomic (write temp file, then replace), so a killed process
never leaves a half-written record; a page counts as done only when its
result file exists with the current cache key. Three keys, so a change re-runs only what
it affects: stage1_hash (OCR models, DPI, worker code), analysis_hash (rebuild rules,
cheap), stage2_hash (VL read; also tied to the crop box it read).
"""
import datetime as dt, hashlib, json, os, pathlib, time

WORK = pathlib.Path(__file__).resolve().parents[1]
MODELS = WORK / "models"

# ---- generic constants (not tuned to this document) -------------------------
ROUTE_TEXT_MIN_CHARS = 100        # text layer with >= this many non-space chars counts as a real text layer
ROUTE_MIXED_MIN_IMAGE_FRAC = 0.05 # ... plus embedded images covering >= 5% of the page -> MIXED
ROUTE_BLANK_MAX_INK = 0.001       # < 0.1% dark pixels (36 DPI render, gray < 200) and no text layer -> BLANK
ROUTE_INK_DPI = 36
STAGE1_DPI = 150
STAGE2_DPI = 200
CROP_PAD_PT = 6                   # stage-2 crop padding (points)
TIGHT_PAD_PT = 2                  # retry crop: word-box extent + this padding
REGION_TOKEN_CAP = 4096           # stage-2 per-region token cap
LOW_CONF = 0.90                   # an OCR line inside a table below this score flags the table
ORIENT_MIN_SCORE = 0.60           # classifier score below this flags the page
VERTICAL_SHARE_ROTATED = 0.60     # pixel detector: >= this share of vertical text lines = sideways
STAGE2_PRIOR_SECONDS = 105.0      # ETA prior per stage-2 region until measured (benchmark mean, PaddleOCR-VL crops)
STAGE1_PRIOR_SECONDS = 6.0        # ETA prior per stage-1 page until measured
DEFAULT_BUDGET_HOURS = 10.0
GPU_BUDGET_MB = 6144
BOX_TOL_PX = 2                    # a stage-2 read is reused if its table box moved <= 2 px (150 DPI)

PINS = {
    "PP-OCRv5_server_det": "ca867c897ecbca8873081573a802ad70d499cb94",
    "PP-OCRv5_server_rec": "b26c3587fda8da3c8ec0ce357214b4d661ff1558",
    "PP-DocLayout-L": "ca760c3336d922ee63cdbff85003181222e3911c",
    "PP-LCNet_x1_0_table_cls": "2fa6323e7dab88fa883081db1460995f46af2922",
    "SLANeXt_wired": "763069fcda6a065f2171753205a32bf899a88d15",
    "SLANeXt_wireless": "1b73e05c752d2e0763b5d205846dec23122e5808",
    "RT-DETR-L_wired_table_cell_det": "e2bd53c06b3a815d86acbf5c6779dada58819cfe",
    "RT-DETR-L_wireless_table_cell_det": "25ca86356a601c877476bb0dcc5fd09153d9d64d",
    "PP-LCNet_x1_0_doc_ori": "d3b95a6dff5fe8a94f2748e12b61cb26818a0df8",
    "UVDoc": "16c3f0ea9c2f0c6a57e24160f7eeaa7574613fa3",
    "PaddlePaddle/PaddleOCR-VL": "967022274027de13da6925a6ea615ac60c298aa8",
}
OFFLINE_ENV = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
               "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True", "PYTHONIOENCODING": "utf-8"}


def _hash(files, keys) -> str:
    vals = {k: globals()[k] for k in keys}
    code = b"".join((pathlib.Path(__file__).parent / f).read_bytes() for f in files)
    return hashlib.sha256(json.dumps(vals, sort_keys=True, default=str).encode() + code).hexdigest()[:16]


def stage1_hash() -> str:
    return _hash(("stage1_worker.py", "pixfeat.py", "visual_read.py", "figure_values.py", "shape_text.py", "colour_table.py", "label_areas.py", "unread.py", "line_trace.py", "strips.py", "read_again.py", "letter_shapes.py", "signs.py", "missed_tables.py", "missed_charts.py"), ("STAGE1_DPI", "ORIENT_MIN_SCORE", "VERTICAL_SHARE_ROTATED", "PINS"))


def analysis_hash() -> str:
    return _hash(("tables_rebuild.py", "analyse.py", "chart_check.py", "grid_place.py"), ("LOW_CONF",))


def stage2_hash() -> str:
    return _hash(("stage2_worker.py",), ("STAGE2_DPI", "CROP_PAD_PT", "TIGHT_PAD_PT", "REGION_TOKEN_CAP", "PINS"))


def n_pages(run) -> int:
    """The run's page count, as recorded by the controller from the PDF itself
    (pypdf and pypdfium2 must agree). Never a constant."""
    man = read_json(pathlib.Path(run) / "manifest.json")
    if not man or "pages_pypdfium2" not in man:
        raise RuntimeError(f"{run}: manifest.json has no page count; run the controller first")
    return int(man["pages_pypdfium2"])


def config_hash() -> str:
    return hashlib.sha256((stage1_hash() + analysis_hash() + stage2_hash()).encode()).hexdigest()[:16]


def stage1_valid(run, p):
    s1 = read_json(page_dir(run, p) / "stage1.json")
    return s1 if s1 and s1.get("stage1_hash") == stage1_hash() else None


def analysis_valid(run, p):
    a = read_json(page_dir(run, p) / "tables.json")
    s1 = stage1_valid(run, p)
    return a if a and s1 and a.get("analysis_hash") == analysis_hash() and a.get("stage1_hash") == s1["stage1_hash"] else None


def stage2_valid(run, p, t):
    """t: the table entry from tables.json. The read must match the code and the crop it was made from."""
    s2 = read_json(page_dir(run, p) / f"stage2_t{t['table_id']}.json")
    def same(a, b):  # boxes equal within BOX_TOL_PX (150 DPI): float jitter between GPU runs is not a change
        if a is None or b is None:
            return a is b
        return all(abs(x - y) <= BOX_TOL_PX for x, y in zip(a, b))
    if s2 and s2.get("stage2_hash") == stage2_hash() and same(s2.get("box_upright_150"), t["box_upright_150"]) \
            and same(s2.get("word_extent_150"), t.get("word_extent_150")):
        return s2
    return None


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def atomic_write(path: pathlib.Path, obj, text=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    data = obj if text else json.dumps(obj, indent=1, default=str, ensure_ascii=False)
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: pathlib.Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def page_dir(run: pathlib.Path, p: int) -> pathlib.Path:
    return run / "pages" / f"p{p:03d}"


def log_event(run: pathlib.Path, msg: str):
    run.mkdir(parents=True, exist_ok=True)
    with open(run / "events.log", "a", encoding="utf-8") as f:
        f.write(f"{now_iso()} {msg}\n")


def load_record(run, p):
    return read_json(page_dir(run, p) / "record.json")


def save_record(run, rec):
    atomic_write(page_dir(run, rec["physical_index"]) / "record.json", rec)


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0); return True
    except OSError:
        return False


# ---------------------------------------------------------------- progress
def update_progress(run: pathlib.Path, extra: dict | None = None):
    """Recompute progress.json / progress.txt from the page files (cheap: one small JSON per page)."""
    man = read_json(run / "manifest.json", {})
    prog = read_json(run / "progress.json", {}) or {}
    pages = man.get("pages", [])
    s1_secs, s2_secs, vram, calls, errors = [], [], [], 0, []
    s1_done = s2_regions_done = s2_regions_pending = escalated = 0
    ocr_pages = set(man.get("ocr_pages", pages))
    stage1_needed = 0
    for p in pages:
        rec = load_record(run, p) or {}
        if rec.get("route") in ("SCANNED", "MIXED") and p in ocr_pages:
            stage1_needed += 1
        s1 = stage1_valid(run, p)
        if s1:
            s1_done += 1
            s1_secs.append(s1["timings"]["total_s"])
            vram.append(s1.get("vram_peak_over_baseline_mb") or 0)
            calls += s1.get("model_calls", 0)
            an = analysis_valid(run, p)
            for t in (an or {}).get("tables", []):
                if t["decision"]["stage2"] or man.get("stage2_all_test_mode"):
                    escalated += 1
                    s2 = stage2_valid(run, p, t)
                    if s2:
                        s2_regions_done += 1
                        s2_secs.append(s2["seconds_total"])
                        vram.append(s2.get("vram_peak_over_baseline_mb") or 0)
                        calls += s2.get("model_calls", 0)
                    else:
                        s2_regions_pending += 1
        if rec.get("status", "").startswith("error"):
            errors.append({"page": p, "status": rec["status"]})
    s1_avg = sum(s1_secs) / len(s1_secs) if s1_secs else STAGE1_PRIOR_SECONDS
    s2_avg = sum(s2_secs) / len(s2_secs) if s2_secs else STAGE2_PRIOR_SECONDS
    s1_left = max(0, stage1_needed - s1_done)
    esc_rate = escalated / s1_done if s1_done else None
    s2_left = s2_regions_pending + (esc_rate or 0) * s1_left
    remaining = s1_left * s1_avg + s2_left * s2_avg
    budget_h = man.get("budget_hours", DEFAULT_BUDGET_HOURS)
    start = prog.get("start_time") or now_iso()
    elapsed = (dt.datetime.now() - dt.datetime.fromisoformat(start)).total_seconds()
    est_total_h = (elapsed + remaining) / 3600
    prog.update({
        "start_time": start, "updated": now_iso(), "config_hash": man.get("config_hash"),
        "pages_total": len(pages), "ocr_pages_in_this_run": len(ocr_pages), "stage1_pages_needed": stage1_needed, "stage1_pages_done": s1_done,
        "stage1_avg_s_per_page": round(s1_avg, 2), "stage1_avg_is_prior": not s1_secs,
        "tables_escalated_so_far": escalated, "stage2_regions_done": s2_regions_done,
        "stage2_regions_pending": s2_regions_pending, "stage2_avg_s_per_region": round(s2_avg, 1),
        "stage2_avg_is_prior": not s2_secs, "escalations_per_stage1_page": round(esc_rate, 3) if esc_rate is not None else None,
        "elapsed_h": round(elapsed / 3600, 3), "estimated_remaining_h": round(remaining / 3600, 2),
        "estimated_total_h": round(est_total_h, 2),
        "estimated_finish": (dt.datetime.now() + dt.timedelta(seconds=remaining)).isoformat(timespec="minutes"),
        "budget_hours": budget_h, "vram_peak_over_baseline_mb": max(vram) if vram else None,
        "model_calls": calls, "errors": errors,
    })
    prog["warning"] = (f"WARNING: estimated total {est_total_h:.1f} h exceeds the {budget_h:g} h budget; "
                       "continuing (no page is skipped)") if est_total_h > budget_h else None
    if extra:
        prog.update(extra)
    atomic_write(run / "progress.json", prog)
    lines = [f"{k}: {v}" for k, v in prog.items() if k != "errors"]
    lines.append(f"errors: {len(errors)}" + "".join(f"\n  p{e['page']}: {e['status']}" for e in errors))
    if prog["warning"]:
        lines.insert(0, prog["warning"]); lines.insert(1, "")
    atomic_write(run / "progress.txt", "\n".join(lines) + "\n", text=True)
    return prog
