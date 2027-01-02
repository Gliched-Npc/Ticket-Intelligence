"""Table analysis, printed-label pass and page results (runs in the controller, .venv).

analyse_page: from the cached stage-1 outputs (words.json, stage1.json, upright PNG) ->
  per table: x-position rebuild + row / column checks + dash rule + unit + arithmetic
  (annotate only) + escalation decision with every rule -> tables.json. Pure CPU, ~0.1 s.
label_pass:  printed page labels from OCR, checked against neighbouring pages' offsets;
  a missing or implausible label is inferred as physical - offset and marked "inferred".
finalise_page: result.json, every piece marked with its source (text_layer / ocr),
  stage-1 and stage-2 readings both kept, with the escalation reason.
"""
import pathlib, re, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import grid_place
import tables_rebuild as T


def analyse_page(run, p):
    s1 = C.stage1_valid(run, p)
    w = C.read_json(C.page_dir(run, p) / "words.json")
    gray = None
    if s1["tables"]:  # the page image is only needed for the ink probe inside tables (a text-layer page has none)
        import numpy as np
        from PIL import Image
        gray = np.asarray(Image.open(C.page_dir(run, p) / "page150_upright.png").convert("L"))
    tables = []
    regions = [dict(r, text=text_in(w["lines"], r["coordinate"])) for r in s1["layout_regions"]] if s1["tables"] else []
    for t in s1["tables"]:
        tb = T.rebuild(t["box_upright_150"], [l for l in w["lines"] if "sideways" not in l], t["stage1_table_model_html"], gray)
        # unit: table/section titles first, then the table's own header fragments (label header,
        # column and spanning headers), then other text just above the table
        title_like = [tuple(x) for x in t["title_texts"] if x[0] != "layout:text"]
        other = [tuple(x) for x in t["title_texts"] if x[0] == "layout:text"]
        hdr = " | ".join(x for x in [tb.get("label_header", "")] + tb.get("header_spanning_labels", [])
                         + tb.get("column_header_labels", []) if x)
        texts = title_like + [("table_header", hdr)] + T.unit_lines(w["lines"], t["box_upright_150"]) + other
        unit = T.find_unit(texts)
        dec = T.escalation(tb, C.LOW_CONF)
        ys = [r["y"] for r in tb["rows"] if r["n_value_cells"]] if "rows" in tb and tb["rows"] else []
        rules = T.head_rules(gray, t["box_upright_150"], min(ys) - 12) if ys else []
        tables.append({"head_rules": rules, "table_id": t["table_id"], "box_upright_150": t["box_upright_150"],
                       "word_extent_150": t["word_extent_150"], "layout_score": t["layout_score"],
                       "title": title_of(title_like, regions, t["box_upright_150"], w["lines"]),
                       "unit": unit, "source": "ocr", "rebuild": tb, "decision": dec})
        C.log_event(run, f"p{p} table {t['table_id']}: {dec['decision']}")
    out = {"page": p, "analysis_hash": C.analysis_hash(), "stage1_hash": s1["stage1_hash"], "finished": C.now_iso(),
           "tables": tables}
    C.atomic_write(C.page_dir(run, p) / "tables.json", out)
    return out


def text_in(lines, box):
    return " ".join(l["text"] for l in sorted((l for l in lines if T.inside(l["box"], box)), key=lambda l: (l["box"][1], l["box"][0])))


def title_of(titles, regions, box, lines=()):
    """The table's title among the headings above it, nearest first. A heading over a side column of text names that column,
    not the wider table below; a sentence that leads to the table is only taken when there is nothing better."""
    def of_a_column(text):
        for a in (r["coordinate"] for r in regions if r["label"] == "paragraph_title" and r["text"] == text):
            if any(r["label"] == "text" and a[3] - 8 <= r["coordinate"][1] and r["coordinate"][3] <= box[1] + 8
                   and r["coordinate"][2] - r["coordinate"][0] < 0.6 * (box[2] - box[0])
                   and min(r["coordinate"][2], a[2]) > max(r["coordinate"][0], a[0]) for r in regions):
                return True
        return False
    good = [t for src, t in titles if src != "layout:paragraph_title" or not of_a_column(t)]
    def sentence(t):
        return len(t.split()) > 20 or t.strip()[-1:] == ":" or t.strip()[-1:] == "." and len(t.split()) > 5           # "13. Derivatives" can come as "Derivatives 13."
    return whole_sentence(next((t for t in good if not sentence(t)), good[0] if good else None), lines, regions, box)


def whole_sentence(title, lines, regions, box):
    """A title that is only the last line of a paragraph above the table: the whole last sentence of that paragraph, or none
    when the paragraph is a side column or its sentence goes on elsewhere."""
    for r in regions if title else ():
        c = r["coordinate"]
        inside = sorted((l for l in lines if T.inside(l["box"], c)), key=lambda l: l["box"][1]) if r["label"] == "text" else []
        if len(inside) > 1 and " ".join(inside[-1]["text"].split()) == " ".join(title.split()):
            last = re.split(r"(?<=[.!?])\s+(?=[A-Z])", " ".join(l["text"].strip() for l in inside))[-1]
            return last if last[-1] in ":." and c[2] - c[0] >= 0.6 * (box[2] - box[0]) else None
    return title


def label_pass(run, pages, n_pages):
    """Accept an OCR label when its offset (physical - printed) matches a neighbouring labelled
    page's offset (or, with no labelled neighbour, the most common offset); otherwise infer."""
    cand = {}
    for p in pages:
        rec = C.load_record(run, p)
        lab = (rec or {}).get("printed_label_ocr")
        if lab and str(lab).isdigit() and 0 < int(lab) <= n_pages:
            cand[p] = p - int(lab)
    offs = list(cand.values())
    mode = max(set(offs), key=offs.count) if offs else None
    accepted = {}
    for p, off in cand.items():
        nb = [q for q in sorted(cand) if q != p]
        before = [q for q in nb if q < p][-1:]; after = [q for q in nb if q > p][:1]
        near = [cand[q] for q in before + after]
        if (near and off in near) or (not near and off == mode):
            accepted[p] = off
    for p in pages:
        rec = C.load_record(run, p)
        if rec is None or rec.get("route") not in ("SCANNED", "MIXED") or "printed_label_ocr_source" not in rec:
            continue
        ocr_lab = rec.get("printed_label_ocr")
        if p in accepted:
            rec["printed_label"] = int(ocr_lab)
            rec["printed_label_source"] = f"ocr ({rec['printed_label_ocr_source']}); offset {accepted[p]} agrees with neighbours"
        else:
            before = [q for q in sorted(accepted) if q < p][-1:]; after = [q for q in sorted(accepted) if q > p][:1]
            nb = before + after
            why = f"OCR read {ocr_lab!r}, implausible" if ocr_lab is not None else "no printed number found by OCR"
            if nb:
                offs_nb = {accepted[q] for q in nb}
                q = min(nb, key=lambda q: abs(q - p))
                off = accepted[q]
                rec["printed_label"] = p - off
                if rec["printed_label"] <= 0:  # before page 1: an unnumbered page (e.g. a cover) has no label
                    rec["printed_label"] = None
                    rec["printed_label_source"] = (f"none: unnumbered page; inference from page(s) {nb} gives "
                                                   f"{p - off} (<= 0); {why}")
                    C.save_record(run, rec); continue
                agree = "both neighbours agree" if len(nb) == 2 and len(offs_nb) == 1 else (
                    "one-sided" if len(nb) == 1 else f"neighbours disagree {sorted(offs_nb)}, nearest used")
                rec["printed_label_source"] = (f"inferred: physical - {off} from labelled page(s) {nb} ({agree}); {why}")
            else:
                rec["printed_label"] = None
                rec["printed_label_source"] = f"unknown: {why}, and no labelled page to infer from"
        C.save_record(run, rec)


def finalise_page(run, p, stage2_all=False):
    rec = C.load_record(run, p)
    res = {"page": p, "physical_index": p, "printed_label": rec.get("printed_label"),
           "printed_label_source": rec.get("printed_label_source"), "pdf_page_label": rec.get("pdf_page_label"),
           "route": rec.get("route"), "route_reason": rec.get("route_reason"), "sources": rec.get("sources", [])}
    tl = C.read_json(C.page_dir(run, p) / "text_layer.json")
    if tl:
        res["text_layer"] = {"source": "text_layer", "n_words": len(tl["words"]), "file": "text_layer.json"}
    s1 = C.stage1_valid(run, p)
    an = C.analysis_valid(run, p)
    missing = []
    if s1 and an:
        res["ocr"] = {"source": s1["source"] if "source" in s1 else "ocr", "file": "words.json", "n_lines": s1["n_ocr_lines"], "orientation": s1["orientation"]}
        import stage2_worker as S2
        res["charts"] = []
        words = C.read_json(C.page_dir(run, p) / "words.json")["lines"] if s1["charts"] else []
        for c in s1["charts"]:  # a local chart read, when there is a current one, rides along (approximate)
            r = S2.chart_read_valid(run, p, c)
            res["charts"].append(dict(c, local_read=None if r is None else {
                "source": "ocr", "model": r["model"], "prompt": r["prompt"], "rows": r["rows"], "raw": r["raw"],
                "flags": r["flags"], "unresolved": r["unresolved"], **checked_chart(run, p, c, r, words), "file": f"charts/region{c['region']}_read.json",
                "quality": "approximate, local model read"}))
        res["tables"] = []
        lines = C.read_json(C.page_dir(run, p) / "words.json")["lines"] if an["tables"] else []
        gray = None
        if an["tables"] and (C.page_dir(run, p) / "page150_upright.png").is_file():      # a text-layer page has none
            import numpy as np
            from PIL import Image
            gray = np.asarray(Image.open(C.page_dir(run, p) / "page150_upright.png").convert("L"))
        for t in an["tables"]:
            tb = t["rebuild"]
            entry = {"table_id": t["table_id"], "source": "ocr", "unit": t["unit"], "title": t["title"],
                     "box_upright_150": t["box_upright_150"],
                     "stage1": {"reader": "PP-OCRv5 word boxes, columns by x-position", "rows": tb.get("rows"),
                                "arithmetic": tb.get("arithmetic"),
                                "header_columns_total": tb.get("header_columns_total"),
                                "head_rules": t["head_rules"],
                                "values_in_headings": T.values_in_headings(tb["column_header_labels"] if "column_header_labels" in tb else []),
                                "columns_from_x_total": tb.get("columns_from_x_total"),
                                "table_model_columns": tb.get("table_model_columns")},
                     "decision": t["decision"]}
            if t["decision"]["stage2"] or stage2_all:
                s2 = C.stage2_valid(run, p, t)
                if s2 is None:
                    missing.append(t["table_id"])
                    entry["stage2"] = None
                else:
                    raw = (C.page_dir(run, p) / s2["attempts"][s2["final_attempt"]]["raw_file"]).read_text(encoding="utf-8")
                    here = [l for l in lines if T.inside(l["box"], t["box_upright_150"])]
                    g = grid_place.unglue(max(T.otsl_grid(raw) or [[]], key=len), here)
                    placed = grid_place.place(T.grid_reading(g), here, gray, t["box_upright_150"][2])
                    rows = placed["rows"]
                    leaf = tb.get("header_leaf_value_columns")
                    n_grid = max((len(r) for r in g), default=0)
                    head_n, s2_labels = T.grid_header_labels(rows)
                    entry["stage2"] = {
                        "reader": s2["model"] + " at %d DPI" % s2["dpi"], "source": "ocr",
                        "escalation_reason": t["decision"]["decision"],
                        "sent_by_test_mode_only": not t["decision"]["stage2"],
                        "attempts": s2["attempts"], "unresolved": s2["unresolved"],
                        "grid_rows": len(g), "grid_columns": n_grid,
                        "column_count_vs_header": f"grid {n_grid} vs header {tb['header_columns_total'] if 'header_columns_total' in tb else None}",
                        # label column + value columns on both sides; None when stage 1 read no header
                        "columns_match_header": (n_grid == tb["header_columns_total"]
                                                 if "header_columns_total" in tb and n_grid else None),
                        "header_rows": head_n, "column_labels": s2_labels,
                        # the page itself is the judge where it can be; stage 1's column count only where the numbers were not found
                        "row_check": placed["wrong"] if placed["located"] >= 0.8 else T.grid_row_check(rows[head_n:], leaf) if leaf else None,
                        "placed": {k: placed[k] for k in ("located", "moved", "added", "filled", "dashes")},
                        "arithmetic": T.arithmetic(rows, s2_labels),
                        "rows": rows, "compare_with_stage1": compare(tb.get("rows", []), rows)}
            else:
                entry["stage2"] = "skipped: stage 1 accepted, rules passed"
            res["tables"].append(entry)
    res["stage2_missing_tables"] = missing
    res["problems"] = problems(run, p, s1, res)
    C.atomic_write(C.page_dir(run, p) / "result.json", res)
    return res


def problems(run, p, s1, res):
    """What went wrong while this page was read, in words for the page's own warnings; the log alone is read by nobody."""
    out = []
    if not s1 or s1.get("source") == "text_layer":
        return out
    visual = C.read_json(C.page_dir(run, p) / "visual.json") or {}
    if visual.get("failed"):
        out.append("the reading of colours, diagrams and drawn charts failed: what only they say is not read")
    lost = visual.get("unread") or []
    W, H = s1["size_upright_150"] if lost else (1, 1)
    spots = [f"{('top', 'middle', 'bottom')[min(2, int(3 * (b[1] + b[3]) / 2 / H))]} {('left', 'centre', 'right')[min(2, int(3 * (b[0] + b[2]) / 2 / W))]}"
             for b in lost]
    if spots:
        out.append(f"print in {len(spots)} place{'s' if len(spots) > 1 else ''} is not read ({', '.join(dict.fromkeys(spots))})")
    letters = C.read_json(run / "letter_shapes.json") or {}
    if letters.get("stage1_hash") != C.stage1_hash():
        out.append("the letters could not be checked against their drawn shapes: that step failed")
    for c in res.get("charts", []):
        if c["local_read"] and "check_failed" in c["local_read"]:
            out.append(f"the check of the chart in region {c['region']} failed: its values could not be checked")
    return out


def checked_chart(run, p, chart, read, lines):
    """{"checked": the local chart read as far as the page itself confirms it (chart_check), else None}. Never costs the page."""
    if read["unresolved"]:
        return {"checked": None}
    try:
        import numpy as np
        from PIL import Image
        import chart_check
        img = np.asarray(Image.open(C.page_dir(run, p) / "page150_upright.png").convert("RGB"))
        return {"checked": chart_check.check(read["rows"], chart["box_upright_150"], lines, img)}
    except Exception as e:
        C.log_event(run, f"p{p} chart {chart['region']} not checked {type(e).__name__}: {e}")
        return {"checked": None, "check_failed": True}


def compare(s1_rows, s2_rows):
    from collections import Counter
    a = Counter(x.split(":", 1)[1] for x in T.numeric_multiset(s1_rows))
    b = Counter(x.split(":", 1)[1] for x in T.numeric_multiset(s2_rows))
    return {"stage1_numeric_tokens": sum(a.values()), "stage2_numeric_tokens": sum(b.values()),
            "in_both": sum((a & b).values()), "only_stage1": sorted((a - b).elements())[:60],
            "only_stage2": sorted((b - a).elements())[:60]}
