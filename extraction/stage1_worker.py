"""Stage 1 worker (.venv-paddle). For each SCANNED / MIXED page not yet done:
render at 150 DPI (pypdfium2) -> shared orientation classifier (PP-LCNet_x1_0_doc_ori,
pinned; label N -> rotate N deg counter-clockwise, as in the benchmark) cross-checked
with the pixel detector -> PP-OCRv5 server det+rec with word boxes -> PP-DocLayout-L
layout + table recognition v2 (fed the same OCR result, so the page is read once)
-> table regions (layout box, table-model HTML, title texts above) -> chart crops.
The table analysis (x-rebuild, checks, unit, escalation) runs afterwards in analyse.py,
so changing a rule never re-runs OCR.
Usage: python -I stage1_worker.py RUN_DIR PAGES_JSON
"""
import json, os, pathlib, re, sys, time, traceback

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import missed_charts
import missed_tables
import read_again
import tables_rebuild as T
import unread

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
M = C.MODELS / "paddle_classic"
CHART_LABELS = {"chart", "image", "header_image", "footer_image", "seal", "figure"}
TITLE_LABELS = {"table_title", "paragraph_title", "doc_title", "figure_title", "chart_title", "text"}


def build_models():
    from paddleocr import TableRecognitionPipelineV2, DocImgOrientationClassification
    from paddlex.inference import load_pipeline_config
    d = lambda n: str(M / n)
    cfg = load_pipeline_config("table_recognition_v2")
    cfg["SubModules"]["TableOrientationClassify"]["model_dir"] = d("PP-LCNet_x1_0_doc_ori")
    kw = dict(
        layout_detection_model_name="PP-DocLayout-L", layout_detection_model_dir=d("PP-DocLayout-L"),
        table_classification_model_name="PP-LCNet_x1_0_table_cls", table_classification_model_dir=d("PP-LCNet_x1_0_table_cls"),
        wired_table_structure_recognition_model_name="SLANeXt_wired", wired_table_structure_recognition_model_dir=d("SLANeXt_wired"),
        wireless_table_structure_recognition_model_name="SLANeXt_wireless", wireless_table_structure_recognition_model_dir=d("SLANeXt_wireless"),
        wired_table_cells_detection_model_name="RT-DETR-L_wired_table_cell_det", wired_table_cells_detection_model_dir=d("RT-DETR-L_wired_table_cell_det"),
        wireless_table_cells_detection_model_name="RT-DETR-L_wireless_table_cell_det", wireless_table_cells_detection_model_dir=d("RT-DETR-L_wireless_table_cell_det"),
        doc_orientation_classify_model_name="PP-LCNet_x1_0_doc_ori", doc_orientation_classify_model_dir=d("PP-LCNet_x1_0_doc_ori"),
        doc_unwarping_model_name="UVDoc", doc_unwarping_model_dir=d("UVDoc"),
        text_detection_model_name="PP-OCRv5_server_det", text_detection_model_dir=d("PP-OCRv5_server_det"),
        text_recognition_model_name="PP-OCRv5_server_rec", text_recognition_model_dir=d("PP-OCRv5_server_rec"),
        paddlex_config=cfg)
    try:  # predict() never uses the page-level orientation / unwarping sub-pipeline: do not load it
        pipe = TableRecognitionPipelineV2(use_doc_orientation_classify=False, use_doc_unwarping=False, **kw)
    except TypeError:  # a paddleocr without these constructor options
        pipe = TableRecognitionPipelineV2(**kw)
    clf = DocImgOrientationClassification(model_name="PP-LCNet_x1_0_doc_ori", model_dir=d("PP-LCNet_x1_0_doc_ori"))
    return pipe, clf


def orientation_decision(label, score, vshare):
    """(rotation to apply, agrees with the pixel detector, guard text or None).

    The pixel detector only tells sideways (90/270) from not sideways (0/180).
    90/270: applied unless the score is low AND the detector disagrees.
    180: the detector cannot confirm it, so a low-score 180 is never applied,
    and a 180 on a page the detector sees as sideways is contradicted."""
    sideways = vshare >= C.VERTICAL_SHARE_ROTATED
    agree = (label in (90, 270)) == sideways
    low = score < C.ORIENT_MIN_SCORE
    if label == 0:
        return 0, agree, None
    if label == 180 and (low or not agree):
        why = ("the pixel detector cannot confirm 180" if low and agree else
               f"the pixel detector sees sideways text (vertical share {vshare})")
        return 0, agree, f"not rotated: classifier 180 deg at score {score:.2f}; {why}"
    if low and not agree:
        return 0, agree, (f"not rotated: classifier {label} deg at score {score:.2f} < {C.ORIENT_MIN_SCORE} and the "
                          f"pixel detector disagrees (vertical share {vshare})")
    return label, agree, None


def estimate_skew(ink, max_deg=5.0, step=0.25, min_gain=0.02):
    """Small skew of text lines in degrees (positive: lines fall to the right, image y down),
    by the sharpest row projection over sheared ink. ink: 2-D bool array. 0.0 when the
    best angle does not beat level by min_gain (no clear lines, or already level)."""
    import numpy as np
    ys, xs = np.nonzero(ink)
    if len(xs) < 50:
        return 0.0
    k = max(1, len(xs) // 200_000)              # subsample big pages
    ys, xs = ys[::k].astype(float), xs[::k].astype(float)
    xs -= xs.mean()
    def sharp(a):
        rows = np.round(ys - xs * np.tan(np.radians(a))).astype(int)
        h = np.bincount(rows - rows.min())
        return float((h.astype(float) ** 2).sum())
    angles = np.arange(-max_deg, max_deg + step / 2, step)
    scores = [sharp(a) for a in angles]
    best = int(np.argmax(scores))
    level = sharp(0.0)
    if scores[best] <= level * (1 + min_gain):
        return 0.0
    return round(float(angles[best]), 2)


def merge_text_layer(ocr_lines, regions, text_layer):
    """MIXED page, one words.json: the text-layer lines, and inside the image regions the OCR
    lines where the PDF has no text of its own (each line keeps "source"), top to bottom."""
    tl = T.text_layer_lines(text_layer["words"] if text_layer else [], C.STAGE1_DPI / 72,
                            first_id=max([l["id"] for l in ocr_lines], default=-1) + 1)
    def printed(l):                          # the middle of a text-layer word stands in it
        b = l["box"]
        return any(b[0] <= (w["box"][0] + w["box"][2]) / 2 <= b[2] and b[1] <= (w["box"][1] + w["box"][3]) / 2 <= b[3] for t in tl for w in t["words"] if w["text"].strip())
    ocr = [dict(l, source="ocr") for l in ocr_lines if any(T.inside(l["box"], r) for r in regions) and not printed(l)]
    return sorted(ocr + tl, key=lambda l: (l["box"][1], l["box"][0]))


def pixel_vertical_share(page):
    import numpy as np, pixfeat
    gray = np.asarray(page.render(scale=pixfeat.FEAT_DPI / 72, grayscale=True, no_smoothpath=True,
                                  no_smoothtext=True, no_smoothimage=True).to_pil())
    bw = pixfeat.binarize(gray)
    gmask = pixfeat.glyph_mask_and_boxes(bw)[0]
    return round(pixfeat.orientation_score(gmask)[2], 4)


def lines_from_ocr(ocr):
    lines = []
    words = ocr.get("text_word") or []
    wboxes = ocr.get("text_word_boxes") or []
    for i, (t, s, b) in enumerate(zip(ocr["rec_texts"], ocr["rec_scores"], ocr["rec_boxes"])):
        ws = []
        if i < len(words) and i < len(wboxes):
            ws = [{"text": w, "box": [float(x) for x in bb]} for w, bb in zip(words[i], wboxes[i])]
        lines.append({"id": i, "text": t, "score": round(float(s), 4), "box": [float(x) for x in b], "words": ws})
    return lines


def read_sideways(pipe, up, lines):
    """Text printed sideways (a unit along the side of a table, the years under a chart) comes out as a tall box with
    nonsense in it. Those boxes are cut out, turned both ways and read again, all on one sheet per way; a clearly better
    reading replaces the text and is marked "sideways". Returns the number of model calls."""
    from PIL import Image
    import numpy as np
    def tall(l):
        return l["box"][3] - l["box"][1] > 1.25 * (l["box"][2] - l["box"][0])
    flat = [l["box"][3] - l["box"][1] for l in lines if not tall(l)]
    high = float(np.median(flat)) if flat else 0
    todo = [l for l in lines if tall(l) and l["box"][3] - l["box"][1] > 1.5 * high]
    if not todo:
        return 0
    # a short one ("km", "No") is told from an upright letter by standing in one column with a long one
    short = [l for l in lines if tall(l) and not any(l is t for t in todo) and any(
        abs(l["box"][0] + l["box"][2] - t["box"][0] - t["box"][2]) < t["box"][2] - t["box"][0] for t in todo)]
    todo = todo + short
    ways = []
    for turn in (Image.Transpose.ROTATE_270, Image.Transpose.ROTATE_90):       # most are read from below upwards
        cuts = [up.crop([int(l["box"][0]) - 3, int(l["box"][1]) - 6, int(l["box"][2]) + 4, int(l["box"][3]) + 7]).transpose(turn) for l in todo]
        cuts = [c.resize((2 * c.width, 2 * c.height)) for c in cuts]
        sheet = Image.new("RGB", (max(c.width for c in cuts) + 80, sum(c.height + 40 for c in cuts) + 40), "white")
        tops, y = [], 40
        for c in cuts:
            sheet.paste(c, (40, y)); tops.append((y, y + c.height)); y += c.height + 40
        got = lines_from_ocr(list(pipe.paddlex_pipeline.general_ocr_pipeline.predict(
            np.asarray(sheet)[:, :, ::-1].copy(), return_word_box=True, use_doc_orientation_classify=False, use_doc_unwarping=False,
            use_textline_orientation=False))[0])
        best = {}
        for n, (a, b) in enumerate(tops):
            mine = sorted((g for g in got if a - 10 <= (g["box"][1] + g["box"][3]) / 2 <= b + 10), key=lambda g: g["box"][0])
            if mine:
                text, score = " ".join(g["text"].strip() for g in mine), min(g["score"] for g in mine)
                if "{" not in text:              # a small 2 is read as "2}"
                    text = re.sub(r"\s*\}\s*", "", text)
                best[n] = (text, score)
        ways.append(best)
    best = max(ways, key=lambda w: sum(score for _, score in w.values()))      # one way for the page: upside down, "000" still reads well
    for n, l in enumerate(todo):
        if n in best and best[n][1] >= 0.75 and (best[n][1] > l["score"] or any(l is s for s in short) and len(re.findall(r"[^\W\d_]", best[n][0])) > 1):
            l.update(text=best[n][0], score=best[n][1], words=[{"text": best[n][0], "box": l["box"]}], sideways=True)
    return 2


def read_swallowed(pipe, up, lines):
    """The word finder sometimes takes a whole chart or picture for one giant word and loses the words in it. Such a box is
    cut out and read again on its own, enlarged; what is found there that no other line has is added, the giant dropped."""
    import numpy as np
    if not lines:
        return 0
    high, calls = float(np.median([l["box"][3] - l["box"][1] for l in lines])), 0
    for big in [l for l in lines if l["score"] < 0.8 and min(l["box"][3] - l["box"][1], l["box"][2] - l["box"][0]) > 4 * high]:
        x, y = max(0, int(big["box"][0]) - 10), max(0, int(big["box"][1]) - 10)
        cut = up.crop([x, y, int(big["box"][2]) + 10, int(big["box"][3]) + 10])
        got = lines_from_ocr(list(pipe.paddlex_pipeline.general_ocr_pipeline.predict(
            np.asarray(cut.resize((2 * cut.width, 2 * cut.height)))[:, :, ::-1].copy(), return_word_box=True, use_doc_orientation_classify=False,
            use_doc_unwarping=False, use_textline_orientation=False))[0]); calls += 1
        def back(b):
            return [b[0] / 2 + x, b[1] / 2 + y, b[2] / 2 + x, b[3] / 2 + y]
        others = [l for l in lines if l is not big]
        new = [dict(g, box=back(g["box"]), words=[dict(w, box=back(w["box"])) for w in g["words"]]) for g in got
               if g["score"] >= 0.8 and g["text"].strip() and g["box"][3] - g["box"][1] < 8 * high]
        new = [g for g in new if not any(T.inside([*g["box"]], o["box"], slack=4) or T.inside([*o["box"]], g["box"], slack=4) for o in others)]
        if new or big["score"] < 0.5:
            lines[:] = others + new
    for i, l in enumerate(lines):
        l["id"] = i
    return calls


def read_small_print(pipe, up, lines):
    """Several lines close together read badly, such as a photographed book page: too small for the reader. The part of the page
    they stand in is read again at double size, and taken only when it is read clearly better and no text is lost."""
    import numpy as np
    bad = [l for l in lines if l["score"] < 0.9 and len(l["text"]) > 8 and "sideways" not in l]
    if len(bad) < 5:
        return 0
    f = (min, min, max, max)
    box = [f[k](l["box"][k] for l in bad) for k in range(4)]
    old = [l for l in lines if T.inside([*l["box"]], box, slack=4)]
    x, y = max(0, int(box[0]) - 40), max(0, int(box[1]) - 40)
    cut = up.crop([x, y, min(up.width, int(box[2]) + 40), min(up.height, int(box[3]) + 40)])
    got = lines_from_ocr(list(pipe.paddlex_pipeline.general_ocr_pipeline.predict(
        np.asarray(cut.resize((2 * cut.width, 2 * cut.height)))[:, :, ::-1].copy(), return_word_box=True, use_doc_orientation_classify=False,
        use_doc_unwarping=False, use_textline_orientation=False))[0])

    def back(b):
        return [b[0] / 2 + x, b[1] / 2 + y, b[2] / 2 + x, b[3] / 2 + y]
    new = [dict(g, box=back(g["box"]), words=[dict(w, box=back(w["box"])) for w in g["words"]]) for g in got if g["text"].strip()]
    rest = [l for l in lines if not any(l is o for o in old)]
    new = [g for g in new if not any(T.inside(g["box"], [*o["box"]], slack=4) or T.inside([*o["box"]], g["box"], slack=4) for o in rest)]

    def size(ls):
        return sum(len(l["text"].replace(" ", "")) for l in ls)

    def sure(ls):
        return sum(l["score"] * len(l["text"]) for l in ls) / max(sum(len(l["text"]) for l in ls), 1)
    if size(new) >= 0.95 * size(old) and sure(new) > sure(old) + 0.03:
        lines[:] = rest + new
        for i, l in enumerate(lines):
            l["id"] = i
    return 1


def text_in(lines, box):
    return " ".join(l["text"] for l in sorted((l for l in lines if T.inside(l["box"], box)), key=lambda l: (l["box"][1], l["box"][0])))


def page_label(lines, layout, H):
    nums = [b for b in layout if b["label"] == "number"]
    for b in nums:
        t = text_in(lines, b["coordinate"]).strip()
        if t.isdigit():
            return t, "ocr_layout_number_region"
    for l in lines:  # numeric line in the top/bottom 8% margin
        cy = (l["box"][1] + l["box"][3]) / 2
        if l["text"].strip().isdigit() and (cy < 0.08 * H or cy > 0.92 * H):
            return l["text"].strip(), "ocr_margin_numeric_line"
    return None, "not_found"


def table_entries(layout, lines, H, tres):
    """The table regions of a page from top to bottom, each with the table model's reading and the texts that may be its title."""
    tables = []
    tboxes = sorted([b for b in layout if b["label"] == "table"], key=lambda b: (b["coordinate"][1], b["coordinate"][0]))
    for k, b in enumerate(tboxes):
        box = b["coordinate"]
        pred = None
        for tr in tres:  # the table model result whose cells overlap this layout box most
            cb = tr.get("cell_box_list") or []
            n = sum(1 for c in cb if T.inside(c, box, slack=8))
            if cb and n >= 0.5 * len(cb):
                pred = tr.get("pred_html"); break
        # title-like regions just above the table (for the unit), nearest first
        above = sorted([x for x in layout if x["label"] in TITLE_LABELS and x["coordinate"][3] <= box[1] + 4
                        and box[1] - x["coordinate"][3] < 0.2 * H and not any(       # the title of a table further up is not this one's
                            x["coordinate"][3] <= o["coordinate"][1] and o["coordinate"][3] <= box[1] + 4 for o in tboxes)], key=lambda x: box[1] - x["coordinate"][3])
        texts = [(f"layout:{x['label']}", text_in(lines, x["coordinate"])) for x in above[:3]]
        if not any(x[0] != "layout:text" for x in texts):    # a short line right above, which the layout model took for nothing
            near = [l for l in lines if 0 <= box[1] - l["box"][3] + 8 <= 2 * (l["box"][3] - l["box"][1]) and abs(l["box"][0] - box[0]) < 40
                    and len(l["text"].split()) <= 12 and l["text"].strip()[-1:] not in (".", "") and any(ch.isalpha() for ch in l["text"])]
            if near:
                texts.append(("line_above", max(near, key=lambda l: l["box"][3])["text"]))
        word_ext = None
        tl = [l for l in lines if T.inside(l["box"], box)]
        if tl:
            word_ext = [min(l["box"][0] for l in tl), min(l["box"][1] for l in tl), max(l["box"][2] for l in tl), max(l["box"][3] for l in tl)]
        tables.append({"table_id": k, "box_upright_150": box, "layout_score": b["score"], "word_extent_150": word_ext,
                       "title_texts": texts, "stage1_table_model_html": pred})
    return tables


def process(page_no, run, pdf, pipe, clf, vs, base):
    from PIL import Image
    t_all = time.perf_counter(); tm = {}; calls = 0
    pdir = C.page_dir(run, page_no); pdir.mkdir(parents=True, exist_ok=True)
    rec = C.load_record(run, page_no)
    page = pdf[page_no - 1]
    t = time.perf_counter()
    img = page.render(scale=C.STAGE1_DPI / 72).to_pil().convert("RGB")
    raw_png = pdir / "page150_raw.png"; img.save(raw_png)
    tm["render_s"] = round(time.perf_counter() - t, 3)
    t0 = vs.now()
    # orientation (shared method)
    t = time.perf_counter()
    j = list(clf.predict(str(raw_png)))[0].json["res"]; calls += 1
    label, score = int(j["label_names"][0]), float(j["scores"][0])
    vshare = pixel_vertical_share(page)
    applied, agree, guard = orientation_decision(label, score, vshare)
    fix = {0: None, 90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_270}[applied]
    up = img.transpose(fix) if fix is not None else img
    up_png = pdir / "page150_upright.png"; up.save(up_png); raw_png.unlink()
    orient = {"classifier_label": label, "score": round(score, 4), "applied_transpose": fix.name if fix is not None else "none",
              "pixel_vertical_share": vshare, "agree_with_pixel_detector": agree, "low_score": score < C.ORIENT_MIN_SCORE,
              "guard": guard}
    # skew is measured and recorded, not applied: line boxes must stay in the frame other readers
    # re-render from the PDF (rotation by the transpose only); a page skewed >= 0.5 deg is flagged
    import numpy as np
    skew = estimate_skew(np.asarray(up.convert("L"))[::2, ::2] < 128)
    orient["skew_deg"] = skew
    orient["skew_flag"] = abs(skew) >= 0.5
    tm["orientation_s"] = round(time.perf_counter() - t, 3)
    W, H = up.size
    regions = None
    if rec["route"] == "MIXED":  # OCR only the embedded image regions (router boxes are in PDF points, unrotated)
        regions = [[r[0] * C.STAGE1_DPI / 72, r[1] * C.STAGE1_DPI / 72, r[2] * C.STAGE1_DPI / 72, r[3] * C.STAGE1_DPI / 72]
                   for r in rec["route_detail"]["image_boxes_px72"]]
    # OCR with word boxes
    t = time.perf_counter()
    ocr = list(pipe.paddlex_pipeline.general_ocr_pipeline.predict(
        str(up_png), return_word_box=True, use_doc_orientation_classify=False, use_doc_unwarping=False,
        use_textline_orientation=False))[0]; calls += 1
    lines = lines_from_ocr(ocr)
    calls += read_swallowed(pipe, up, lines)
    calls += read_sideways(pipe, up, lines)
    calls += read_small_print(pipe, up, lines)
    tm["ocr_s"] = round(time.perf_counter() - t, 3)
    # layout + table structure, fed the same OCR
    t = time.perf_counter()
    tab = list(pipe.predict(str(up_png), use_ocr_model=False, overall_ocr_res=ocr, use_doc_orientation_classify=False,
                            use_doc_unwarping=False, use_table_orientation_classify=False))[0]; calls += 1
    tj = tab.json["res"]
    tm["layout_table_s"] = round(time.perf_counter() - t, 3)
    layout = [{"label": b["label"], "score": round(float(b["score"]), 4), "coordinate": [float(x) for x in b["coordinate"]]}
              for b in tj["layout_det_res"]["boxes"]]
    t = time.perf_counter()
    sharp = page.render(scale=read_again.AGAIN_DPI / 72).to_pil().convert("RGB")
    sharp = np.asarray(sharp.transpose(fix) if fix is not None else sharp)[:, :, ::-1]
    calls += read_again.read_again(pipe.paddlex_pipeline.general_ocr_pipeline.text_rec_model, np.asarray(up)[:, :, ::-1], sharp, read_again.AGAIN_DPI / C.STAGE1_DPI, lines,
                                   keep=[b["coordinate"] for b in layout if b["label"] == "table"])
    tm["read_again_s"] = round(time.perf_counter() - t, 3)
    if regions is not None and fix is None:
        lines = merge_text_layer(lines, regions, C.read_json(pdir / "text_layer.json"))
    layout += missed_tables.regions(lines, layout)
    layout += missed_charts.regions(np.asarray(up), lines, layout)
    # tables
    t = time.perf_counter()
    tables = table_entries(layout, lines, H, tj.get("table_res_list") or [])
    tm["table_regions_s"] = round(time.perf_counter() - t, 3)
    # charts / images: crop + status, values not read
    charts = []
    for k, b in enumerate(x for x in layout if x["label"] in CHART_LABELS):
        c = [int(v) for v in b["coordinate"]]
        f = pdir / "charts" / f"region{k}_{b['label']}.png"; f.parent.mkdir(exist_ok=True)
        up.crop(c).save(f)
        charts.append({"region": k, "label": b["label"], "box_upright_150": c, "crop": str(f.relative_to(run)),
                       "status": "chart: not yet read"})
    plabel, lsrc = page_label(lines, layout, H)
    t1 = vs.now(); pk = vs.peak(t0, t1)
    C.atomic_write(pdir / "words.json", {"page": page_no, "source": "ocr", "image": "page150_upright.png",
                                         "size": [W, H], "lines": lines})
    # colours, timeline lines and block charts: an extra reading, so a failure here never costs the page
    t = time.perf_counter()
    try:
        import visual_read               # needs OpenCV, which only this venv has
        visual = visual_read.read(np.asarray(up), lines, [c["box_upright_150"] for c in charts])
        failed = None
    except Exception as e:
        visual, failed = {}, f"{type(e).__name__}: {e}"
        C.log_event(run, f"p{page_no} visual reading failed {type(e).__name__}: {e}")
    C.atomic_write(pdir / "visual.json", {"page": page_no, "stage1_hash": C.stage1_hash(), "found": visual, "failed": failed,
                                          "unread": unread.areas(np.asarray(up.convert("L")), lines, [c["box_upright_150"] for c in charts])})
    tm["visual_s"] = round(time.perf_counter() - t, 3)
    s1 = {"page": page_no, "stage1_hash": C.stage1_hash(), "finished": C.now_iso(), "source": "ocr",
          "route": rec["route"], "orientation": orient, "size_upright_150": [W, H],
          "layout_regions": layout, "tables": tables, "charts": charts,
          "printed_label": plabel, "printed_label_source": lsrc, "n_ocr_lines": len(lines),
          "model_calls": calls, "vram_peak_over_baseline_mb": (pk["peak_mb"] - base) if pk["peak_mb"] else None,
          "timings": dict(tm, total_s=round(time.perf_counter() - t_all, 3))}
    C.atomic_write(pdir / "stage1.json", s1)
    rec.update({"printed_label_ocr": plabel, "printed_label_ocr_source": lsrc, "status": "stage1_done",
                "stage1_tables": len(tables)})
    C.save_record(run, rec)
    return s1


def main():
    run = pathlib.Path(sys.argv[1]); pages = json.loads(pathlib.Path(sys.argv[2]).read_text())
    import pypdfium2 as pdfium
    from vram import VramSampler
    man = C.read_json(run / "manifest.json")
    if man.get("stage1_hash") != C.stage1_hash():  # code edited on disk since the controller started: do not mix versions
        C.log_event(run, f"stage1_worker.py refused to start: stage1_hash {C.stage1_hash()} != manifest {man.get('stage1_hash')} (code changed mid-run)")
        sys.exit(5)
    todo = [p for p in pages if not C.stage1_valid(run, p)]
    if not todo:  # every queued page is already done: no model load, no VRAM baseline wait
        C.log_event(run, f"stage1 worker pid {os.getpid()}: nothing to do"); return
    pdf = pdfium.PdfDocument(man["pdf"])
    vs = VramSampler(); time.sleep(1.0); base = vs.measure_baseline(2.0)["baseline_mb"]
    pipe, clf = build_models()
    C.log_event(run, f"stage1 worker pid {os.getpid()} loaded models; {len(pages)} pages queued")
    for p in pages:
        s1 = C.read_json(C.page_dir(run, p) / "stage1.json")
        if C.stage1_valid(run, p):
            continue
        rec = C.load_record(run, p)
        rec["stage1_attempts"] = rec.get("stage1_attempts", 0) + 1
        rec["status"] = "stage1_running"; C.save_record(run, rec)
        try:
            s1 = process(p, run, pdf, pipe, clf, vs, base)
            C.log_event(run, f"p{p} stage1 done {s1['timings']['total_s']} s, {len(s1['tables'])} tables")
        except Exception as e:
            rec = C.load_record(run, p)
            rec["status"] = f"error: stage1 {type(e).__name__}: {e}"[:400]
            rec["stage1_traceback"] = traceback.format_exc()[-2000:]
            C.save_record(run, rec)
            C.log_event(run, f"p{p} stage1 ERROR {type(e).__name__}: {e}")
        C.update_progress(run)
    vs.close()


if __name__ == "__main__":
    main()
