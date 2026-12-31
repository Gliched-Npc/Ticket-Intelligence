"""Controller for an extraction run over one PDF (runs in .venv; launches the workers).

Order: page count check (pypdf and pypdfium2 must agree) -> one record per page -> router (every page) -> TEXT pages read
from the text layer -> stage 1 on every SCANNED/MIXED page (stage1_worker, .venv-paddle)
-> stage 2 in page order on escalated tables (stage2_worker, .venv) -> final statuses.
Idempotent: every step skips work whose output file exists with the current config hash,
so re-running the same command resumes where it stopped. One controller at a time (run.lock).

  python -I controller.py --run RUN_DIR --pdf PDF [--budget-hours 10] [--pages 3,5] [--stage2-all]
--pages limits OCR to a test subset (every page is still accounted for and routed).
--no-charts skips the local chart reads (stage-2 model, prompt "Chart Recognition:").
--stage2-all (test only) sends every table to stage 2 and records what the rules alone
would have done, to measure what the skip rule would have missed.
"""
import argparse, hashlib, json, os, pathlib, re, subprocess, sys, time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import page_text

HERE = pathlib.Path(__file__).parent
PY_PADDLE = C.WORK / ".venv-paddle" / "Scripts" / "python.exe"
PY_TORCH = C.WORK / ".venv" / "Scripts" / "python.exe"
MAX_WORKER_STARTS = 4
MAX_PAGE_ATTEMPTS = 2


# ---------------------------------------------------------------- router
def route_page(pdfium, page):
    W, H = page.get_size()
    chars = page_text.visible_count(page)      # not the text hidden under a scan, not a font without its code table
    drawn, curved = page_text.drawings(page)
    boxes = []
    for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE], max_depth=4):
        l, b, r, t = obj.get_bounds()
        boxes.append([max(0, l), max(0, H - t), min(W, r), min(H, H - b)])  # top-left origin, points
    G = 100; cells = set()
    for x0, y0, x1, y1 in boxes:
        for i in range(int(x0 / W * G), min(G, int(x1 / W * G) + 1)):
            for j in range(int(y0 / H * G), min(G, int(y1 / H * G) + 1)):
                cells.add((i, j))
    img_frac = len(cells) / G / G if boxes else 0.0
    import numpy as np
    g = np.asarray(page.render(scale=C.ROUTE_INK_DPI / 72, grayscale=True).to_pil())
    ink = float((g < 200).mean())
    d = {"text_layer_chars": chars, "image_objects": len(boxes), "image_area_frac": round(img_frac, 4),
         "ink_frac_36dpi": round(ink, 5), "image_boxes_px72": [[round(v, 1) for v in b] for b in boxes], "drawn_figure": drawn}
    if chars >= C.ROUTE_TEXT_MIN_CHARS:
        if img_frac >= C.ROUTE_MIXED_MIN_IMAGE_FRAC:
            return "MIXED", (f"text layer has {chars} chars (>= {C.ROUTE_TEXT_MIN_CHARS}) and embedded images cover "
                             f"{img_frac:.1%} (>= {C.ROUTE_MIXED_MIN_IMAGE_FRAC:.0%}): text layer + OCR of image regions"), d
        if drawn:
            return "MIXED", f"text layer has {chars} chars (>= {C.ROUTE_TEXT_MIN_CHARS}) and a figure may be drawn on the page", d
        return "TEXT", f"text layer has {chars} chars (>= {C.ROUTE_TEXT_MIN_CHARS}), images {img_frac:.1%}: read text layer, no OCR", d
    if ink < C.ROUTE_BLANK_MAX_INK and not boxes:
        return "BLANK", f"text layer {chars} chars, ink {ink:.4%} (< {C.ROUTE_BLANK_MAX_INK:.1%}), no images: blank, no OCR", d
    return "SCANNED", f"text layer has {chars} chars (< {C.ROUTE_TEXT_MIN_CHARS}) and the page has ink ({ink:.2%}): OCR", d


def text_layer_words(page):
    tp = page.get_textpage(); n = tp.count_chars(); H = page.get_size()[1]
    words, cur, box = [], "", None
    shown = set(page_text.visible_chars(tp))
    for i in range(n):
        ch = tp.get_text_range(i, 1) if i in shown else " "
        if ch.isspace():
            if cur: words.append({"text": cur, "box_pt": box}); cur, box = "", None
            continue
        l, b, r, t = tp.get_charbox(i)
        bb = [l, H - t, r, H - b]
        box = bb if box is None else [min(box[0], bb[0]), min(box[1], bb[1]), max(box[2], bb[2]), max(box[3], bb[3])]
        cur += ch
    if cur: words.append({"text": cur, "box_pt": box})
    return words


def text_page_stage1(run, p, route, page):
    """TEXT / BLANK page: the same words.json + stage1.json + tables.json shape as an
    OCR page (lines from the text layer, 150-DPI pixels, no models run), so every page of
    a run is read the same way. words.json "source" is "text_layer" (reread skips it)."""
    import analyse as A, tables_rebuild as T
    if C.stage1_valid(run, p) and C.analysis_valid(run, p):
        return
    s = C.STAGE1_DPI / 72
    W, H = (round(v * s) for v in page.get_size())
    lines = T.text_layer_lines(text_layer_words(page) if route == "TEXT" else [], s)
    C.atomic_write(C.page_dir(run, p) / "words.json", {"page": p, "source": "text_layer", "image": None,
                                                       "size": [W, H], "lines": lines})
    C.atomic_write(C.page_dir(run, p) / "stage1.json", {
        "page": p, "stage1_hash": C.stage1_hash(), "finished": C.now_iso(), "source": "text_layer", "route": route,
        "orientation": {"classifier_label": None, "score": None, "applied_transpose": "none", "guard": None,
                        "note": "text-layer page: no image, not classified"},
        "size_upright_150": [W, H], "layout_regions": [], "tables": [], "charts": [],
        "printed_label": None, "printed_label_source": "not_read: text-layer page", "n_ocr_lines": len(lines),
        "model_calls": 0, "vram_peak_over_baseline_mb": None, "timings": {"total_s": 0.0}})
    A.analyse_page(run, p)


# ---------------------------------------------------------------- workers
def run_worker(run, py, script, arg_obj, tag, env_extra):
    jf = run / "queue" / f"{tag}.json"; C.atomic_write(jf, arg_obj)
    logs = run / "logs"; logs.mkdir(exist_ok=True)
    n = len(list(logs.glob(f"{tag}_*.log")))
    env = dict(os.environ, **C.OFFLINE_ENV, **env_extra)
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    with open(logs / f"{tag}_{n}.log", "w", encoding="utf-8") as lf:
        p = subprocess.Popen([str(py), "-I", str(HERE / script), str(run), str(jf)], stdout=lf, stderr=subprocess.STDOUT,
                             cwd=str(C.WORK), env=env, creationflags=flags)
        C.log_event(run, f"started {script} pid {p.pid} (log logs/{tag}_{n}.log)")
        code = p.wait()
    C.log_event(run, f"{script} pid {p.pid} exited with code {code}")
    return code


def stage1_needed(run, pages):
    out = []
    for p in pages:
        rec = C.load_record(run, p)
        if rec["route"] not in ("SCANNED", "MIXED") or rec["status"].startswith("error"):
            continue
        if not C.stage1_valid(run, p):
            out.append(p)
    return out


def numbers_in(box, lines):
    """How many lines in this box are one number each."""
    import chart_check
    return sum(chart_check.number(l["text"]) is not None and box[0] <= (l["box"][0] + l["box"][2]) / 2 <= box[2]
               and box[1] <= (l["box"][1] + l["box"][3]) / 2 <= box[3] for l in lines)


def stage2_jobs(run, pages, force_all, charts=True):
    import stage2_worker as S2
    jobs = []
    for p in pages:
        an = C.analysis_valid(run, p)
        for t in (an or {}).get("tables", []):
            if (t["decision"]["stage2"] or force_all) and not C.stage2_valid(run, p, t):
                jobs.append({"page": p, "table_id": t["table_id"], "forced": force_all and not t["decision"]["stage2"]})
        s1 = C.stage1_valid(run, p) if charts else None
        words = C.read_json(C.page_dir(run, p) / "words.json")["lines"] if s1 and s1["charts"] else []
        for c in (s1["charts"] if s1 else []):  # chart regions: read locally by the stage-2 model
            # a picture full of numbers is a chart, whatever the layout model called it; chart_check keeps only what the page confirms
            if (c["label"] in S2.CHART_READ_LABELS or numbers_in(c["box_upright_150"], words) >= 8) and not S2.chart_read_valid(run, p, c):
                jobs.append({"page": p, "chart_region": c["region"]})
    return jobs


def route_key():
    return C._hash(("controller.py", "page_text.py"), ("ROUTE_TEXT_MIN_CHARS", "ROUTE_MIXED_MIN_IMAGE_FRAC", "ROUTE_BLANK_MAX_INK", "ROUTE_INK_DPI"))


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--budget-hours", type=float, default=C.DEFAULT_BUDGET_HOURS)
    ap.add_argument("--pages", default=None, help="test subset, e.g. 3,5,6")
    ap.add_argument("--stage2-all", action="store_true")
    ap.add_argument("--no-charts", action="store_true", help="do not read chart regions with the local stage-2 model")
    a = ap.parse_args()
    run = pathlib.Path(a.run); run.mkdir(parents=True, exist_ok=True)
    if (run / "FROZEN.json").exists():  # a frozen run is never written again
        print(f"{run} is frozen (FROZEN.json); nothing done. Use a new --run directory for a new run."); return 0
    lock = run / "run.lock"
    if lock.exists():
        try:
            pid = int(lock.read_text().split()[0])
        except ValueError:
            pid = -1
        if pid > 0 and C.pid_alive(pid):
            print(f"another controller (pid {pid}) is running on {run}; exiting"); C.log_event(run, f"refused: pid {pid} holds the lock"); return 2
    lock.write_text(f"{os.getpid()} {C.now_iso()}")
    try:
        return _main(a, run)
    finally:
        lock.unlink(missing_ok=True)


def _main(a, run):
    import pypdf, pypdfium2 as pdfium
    import analyse as A
    h = C.config_hash(); rk = route_key()
    pdf_path = pathlib.Path(a.pdf)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    n_pypdf = len(pypdf.PdfReader(str(pdf_path)).pages)
    pdf = pdfium.PdfDocument(str(pdf_path)); n_pdfium = len(pdf)
    if n_pypdf != n_pdfium or n_pdfium < 1:
        C.log_event(run, f"STOP: page count pypdf {n_pypdf}, pypdfium2 {n_pdfium} (must agree and be >= 1)")
        print("page count mismatch; stopped"); return 3
    pages = list(range(1, n_pdfium + 1))
    subset = [int(x) for x in a.pages.split(",")] if a.pages else pages
    man = C.read_json(run / "manifest.json", {}) or {}
    hist = man.get("config_hash_history", [])
    if h not in hist: hist.append(h)
    man.update({"pdf": str(pdf_path), "pdf_sha256": sha, "pages_pypdf": n_pypdf, "pages_pypdfium2": n_pdfium,
                "pages": pages, "ocr_pages": subset, "test_subset": bool(a.pages), "stage2_all_test_mode": a.stage2_all,
                "config_hash": h, "config_hash_history": hist, "stage1_hash": C.stage1_hash(),
                "analysis_hash": C.analysis_hash(), "stage2_hash": C.stage2_hash(), "route_key": rk, "budget_hours": a.budget_hours,
                "pins": C.PINS, "constants": {k: v for k, v in vars(C).items() if k.isupper() and isinstance(v, (int, float))},
                "started": man.get("started") or C.now_iso(), "last_resume": C.now_iso()})
    C.atomic_write(run / "manifest.json", man)
    prog = C.read_json(run / "progress.json", {}) or {}
    if prog.get("end_time"):  # a resumed run: keep the original start, clear the end
        prog.pop("end_time", None); C.atomic_write(run / "progress.json", prog)
    C.log_event(run, f"controller pid {os.getpid()} start; config {h}; pages {len(pages)}; OCR subset {len(subset)}")
    # 1. accounting + 0. router (every page, never dropped)
    labels = pypdf.PdfReader(str(pdf_path)).page_labels
    has_pl = "/PageLabels" in pypdf.PdfReader(str(pdf_path)).trailer["/Root"]
    for p in pages:
        rec = C.load_record(run, p) or {"physical_index": p}
        if rec.get("route_config") != rk:
            try:
                route, reason, d = route_page(pdfium, pdf[p - 1])
                rec.update({"route": route, "route_reason": reason, "route_detail": d, "route_config": rk})
            except Exception as e:
                rec.update({"route": "ERROR", "route_reason": f"router failed: {type(e).__name__}: {e}", "status": f"error: router {e}"})
            rec["pdf_page_label"] = labels[p - 1] if has_pl else None
            rec.setdefault("printed_label", None); rec.setdefault("printed_label_source", "pending_ocr")
            if rec.get("route") == "BLANK":
                rec["status"] = "blank"; rec["sources"] = []
            elif rec.get("route") == "TEXT":
                C.atomic_write(C.page_dir(run, p) / "text_layer.json",
                               {"page": p, "source": "text_layer", "words": text_layer_words(pdf[p - 1])})
                rec["status"] = "done_text_layer"; rec["sources"] = ["text_layer"]
            elif rec.get("route") in ("SCANNED", "MIXED"):
                if rec.get("route") == "MIXED":
                    C.atomic_write(C.page_dir(run, p) / "text_layer.json",
                                   {"page": p, "source": "text_layer", "words": text_layer_words(pdf[p - 1])})
                rec["sources"] = ["text_layer", "ocr"] if rec["route"] == "MIXED" else ["ocr"]
                rec["status"] = "pending_stage1" if p in subset else "routed; not in OCR subset (test run)"
            C.save_record(run, rec)
            C.log_event(run, f"p{p} route {rec['route']}: {rec['route_reason']}")
    counts = {}
    for p in pages:
        r = C.load_record(run, p)["route"]; counts[r] = counts.get(r, 0) + 1
    C.update_progress(run, {"route_counts": counts, "stage": "stage1"})
    C.log_event(run, f"route counts {counts}")
    # 2. stage 1 (all pages first). Pages left as errors by an earlier run get one more try per start.
    for p in subset:
        rec = C.load_record(run, p)
        if rec["status"].startswith("error: stage1") or rec["status"] == "stage1_running":
            rec.setdefault("error_history", []).append(rec["status"]); rec["stage1_attempts"] = 0
            rec["status"] = "pending_stage1"; C.save_record(run, rec)
    starts = 0
    while (todo := stage1_needed(run, subset)) and starts < MAX_WORKER_STARTS:
        for p in todo:  # pages a worker died on twice become errors (recorded, not dropped)
            rec = C.load_record(run, p)
            if rec.get("status") == "stage1_running" and rec.get("stage1_attempts", 0) >= MAX_PAGE_ATTEMPTS:
                rec["status"] = f"error: stage1 worker died {rec['stage1_attempts']} times on this page"
                C.save_record(run, rec); C.log_event(run, f"p{p} {rec['status']}")
        todo = stage1_needed(run, subset)
        if not todo:
            break
        starts += 1
        code = run_worker(run, PY_PADDLE, "stage1_worker.py", todo, "stage1",
                          {"FLAGS_gpu_memory_limit_mb": str(C.GPU_BUDGET_MB - 544)})
        if code == 5:
            print("code changed since start; stopped"); return 5
        C.update_progress(run)
    for p in stage1_needed(run, subset):
        rec = C.load_record(run, p); rec["status"] = f"error: stage1 not completed after {starts} worker starts"; C.save_record(run, rec)
    # 2a. a PDF whose letters are drawn: every line spelled from its letters' outlines (CPU, needs all pages to learn from)
    done = C.read_json(run / "letter_shapes.json")
    if starts or not done or done["stage1_hash"] != C.stage1_hash():
        if run_worker(run, PY_PADDLE, "letter_shapes.py", [], "letters", {}):
            C.log_event(run, "WARNING letter shapes: not used, the pages stay as the page reader read them")
    # 2a2. the signs on the events of a time line, by a key that may stand on another page (CPU, needs all pages)
    done = C.read_json(run / "signs.json")
    if starts or not done or done["stage1_hash"] != C.stage1_hash():
        if run_worker(run, PY_PADDLE, "signs.py", [], "signs", {}):
            C.log_event(run, "WARNING signs: not used, the events of time lines are stored without them")
    # 2b. table analysis (CPU, recomputed only when the rules change) + printed labels
    for p in subset:
        if C.stage1_valid(run, p) and not C.analysis_valid(run, p):
            try:
                A.analyse_page(run, p)
            except Exception as e:
                rec = C.load_record(run, p); rec["status"] = f"error: table analysis {type(e).__name__}: {e}"[:400]
                C.save_record(run, rec); C.log_event(run, f"p{p} {rec['status']}")
    A.label_pass(run, subset, n_pdfium)
    if C.config_hash() != h:
        C.log_event(run, "STOP: code changed on disk since this controller started; re-run the same command to resume")
        print("code changed since start; stopped"); return 5
    # 3. stage 2 in page order
    C.update_progress(run, {"stage": "stage2"})
    starts = 0
    while (jobs := stage2_jobs(run, subset, a.stage2_all, not a.no_charts)) and starts < MAX_WORKER_STARTS:
        starts += 1
        if run_worker(run, PY_TORCH, "stage2_worker.py", jobs, "stage2", {}) == 5:
            print("code changed since start; stopped"); return 5
        C.update_progress(run)
    if C.config_hash() != h:
        C.log_event(run, "STOP: code changed on disk since this controller started; re-run the same command to resume")
        print("code changed since start; stopped"); return 5
    # 4. page results + final statuses + table summary
    summary = []
    for p in subset:
        rec = C.load_record(run, p)
        if rec["status"].startswith("error") or not (C.stage1_valid(run, p) and C.analysis_valid(run, p)):
            continue
        res = A.finalise_page(run, p, a.stage2_all)
        rec["status"] = "done" if not res["stage2_missing_tables"] else f"error: stage2 missing for tables {res['stage2_missing_tables']}"
        C.save_record(run, rec)
        for t in res["tables"]:
            s2 = t["stage2"]
            summary.append({"page": p, "printed_label": res["printed_label"], "table_id": t["table_id"], "unit": t["unit"],
                            "decision": t["decision"]["decision"], "rules": t["decision"]["rules"],
                            "stage2": s2 if isinstance(s2, str) or s2 is None else {
                                "sent_by_test_mode_only": s2["sent_by_test_mode_only"], "unresolved": s2["unresolved"],
                                "row_check_flags": len(s2["row_check"] or []), "arithmetic": s2["arithmetic"]["status"],
                                "compare_with_stage1": s2["compare_with_stage1"]}})
    for p in pages:  # text-layer and blank pages get a result too (never dropped), in the same files as OCR pages
        rec = C.load_record(run, p)
        if rec.get("route") in ("TEXT", "BLANK"):
            text_page_stage1(run, p, rec["route"], pdf[p - 1])
            A.finalise_page(run, p)
    C.atomic_write(run / "tables_summary.json", summary)
    left = [p for p in subset if C.load_record(run, p)["status"] not in ("done", "done_text_layer", "blank")]
    if left:
        C.update_progress(run, {"stage": f"incomplete: {len(left)} OCR pages not done (see errors); re-run to resume"})
        C.log_event(run, f"controller stopped incomplete: pages not done {left[:30]}")
        return 1
    C.update_progress(run, {"stage": "finished", "end_time": C.now_iso()})
    C.log_event(run, "controller finished")
    return 0


if __name__ == "__main__":
    sys.exit(main())
