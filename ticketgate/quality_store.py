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
        out_dir: str | None = None, reread=None, similar=None, store_rows: bool = True, crops=None) -> dict:
    """Validate a ticket's sealed build: read its chunks (and chart readings),
    run every check, optionally re-read the evidence (reread: callable(issues,
    chunks) -> receipt dict, which sets each issue's class), store a run and
    write quality_issues.json to out_dir (crops: callable(issues, out_dir)
    that saves page crops of the evidence spots next to it). Returns the result."""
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
        if crops is not None:
            crops(res["issues"], out_dir)
        with open(os.path.join(out_dir, "quality_issues.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({k: v for k, v in res.items()}, fh, ensure_ascii=False, indent=1, default=str)
    return res


# ---------------------------------------------------------------------------
# Re-read readers (step 5): the PDF text layer and the local OCR worker
# ---------------------------------------------------------------------------

READ_DPI = 300
PAD = 6


def coord_dpi(conn, user_id: str, ticket_id: str) -> dict:
    """document_id -> the DPI its boxes are in (72: PDF points for the native
    text adapter; 150: upright page images of a frozen extraction run)."""
    rows = conn.execute("SELECT document_id, adapter FROM tg.read_documents(%s, %s)",
                        (user_id, uuid.UUID(ticket_id))).fetchall()
    return {str(d): (72 if a == "native_text" else 150) for d, a in rows}


def text_layer_reader(pdf_bytes_fn, dpi: dict, rotation_fn=None):
    """Reads the words inside each box from the PDF's own text layer."""
    from ticketgate import reread as RR
    from ticketgate.adapters import pdf_box

    def read(jobs: list[dict]) -> dict:
        import pypdfium2 as pdfium
        out, docs = {}, {}
        try:
            for j in jobs:
                if j["part_id"] not in docs:
                    data = pdf_bytes_fn(j["part_id"])
                    docs[j["part_id"]] = pdfium.PdfDocument(data) if data else None
                doc = docs[j["part_id"]]
                if doc is None or not (1 <= j["page"] <= len(doc)) or j["document_id"] not in dpi:
                    out[j["key"]] = {"error": "no PDF for this part"}
                    continue
                if rotation_fn is not None and RR._transpose_code(rotation_fn(j["part_id"], j["page"])) != 0:
                    out[j["key"]] = {"error": "rotated page: text layer not mapped"}
                    continue
                page = doc[j["page"] - 1]
                s = 72 / dpi[j["document_id"]]
                x0, y0, x1, y1 = (float(v) * s for v in j["bbox"])
                tp = page.get_textpage()
                left, bottom, right, top = pdf_box(page, x0, y0, x1, y1)
                text = tp.get_text_bounded(left=left - 2, bottom=bottom - 2, right=right + 2, top=top + 2)
                tp.close()
                # 72: a document read from its own text layer, not from OCR of a scan
                out[j["key"]] = {"text": text, "exact": dpi[j["document_id"]] == 72} if text and text.strip() \
                    else {"error": "no text layer here"}
        finally:
            for d in docs.values():
                if d is not None:
                    d.close()
        return out
    return read


def _line_box(lines, j) -> tuple[list | None, bool]:
    """The OCR line inside the job's box that holds the stored value, and whether it is surely that one: the
    only line with the value, or the only one beside its table row's name."""
    x0, y0, x1, y1 = j["bbox"]
    want = j["line"] or j["raw"]
    inside = [ln for ln in lines or [] if x0 - 2 <= (ln["box"][0] + ln["box"][2]) / 2 <= x1 + 2
              and y0 - 2 <= (ln["box"][1] + ln["box"][3]) / 2 <= y1 + 2]
    hits = [ln["box"] for ln in inside if Q._has_value(ln["text"], want)]
    if len(hits) > 1 and "label" in j and j["label"]:
        name = Q.V.norm_label(j["label"])
        rows = [ln["box"] for ln in inside if name and Q.V.norm_label(ln["text"]).startswith(name)]
        beside = [b for b in hits if len(rows) == 1 and rows[0][1] <= (b[1] + b[3]) / 2 <= rows[0][3]]
        hits = beside if len(beside) == 1 else hits
    return (hits[0] if hits else None), len(hits) == 1


def ocr_reader(pdf_bytes_fn, dpi: dict, worker, pages=None):
    """Renders a 300 DPI crop of the value's OCR line (or the whole box) from
    the PDF and reads it with the local OCR worker (reread.WorkerReader)."""
    from ticketgate import reread as RR

    def read(jobs: list[dict]) -> dict:
        out, wjobs, cache, sure = {}, [], {}, {}
        for j in jobs:
            if j["part_id"] not in cache:
                cache[j["part_id"]] = pdf_bytes_fn(j["part_id"])
            data = cache[j["part_id"]]
            if data is None or j["document_id"] not in dpi:
                out[j["key"]] = {"error": "no PDF for this part"}
                continue
            box = j["bbox"]
            rot = None
            if pages is not None:
                lb, only = _line_box(pages.lines_for(j["part_id"], j["page"]), j)
                box = lb if lb is not None else box
                if only:
                    sure[j["key"]] = [float(v) for v in lb]
                rot = pages.orientation_for(j["part_id"], j["page"]) if hasattr(pages, "orientation_for") else None
            b64 = RR._render_pdf_crop_b64(data, int(j["page"]), box, PAD, dpi[j["document_id"]], READ_DPI, rot)
            if b64 is None:
                out[j["key"]] = {"error": "crop could not be rendered"}
                continue
            wjobs.append({"key": j["key"], "crop_png_b64": b64, "box": box, "pad_px": PAD, "scale": 1.0})
        if wjobs:
            res = worker(wjobs)
            for wj in wjobs:
                r = res[wj["key"]] if wj["key"] in res else {"error": "no result"}
                out[wj["key"]] = {"text": r["text"]} if "text" in r else {"error": r["error"] if "error" in r else "?"}
        for key, box in sure.items():
            if key in out:
                out[key]["box"] = box
        return out
    return read


def make_reread(readers: list):
    """The reread callable quality_store.run takes: re-read and classify."""
    def reread(issues: list[dict], chunks: list[dict]) -> dict:
        return Q.run_reread(issues, readers)
    return reread


CROP_DPI = 150
CROP_PAD = 40


def crop_writer(pdf_bytes_fn, dpi: dict, pages=None):
    """Saves a page crop around every evidence spot as quality/<key>_<n>.png
    in the run folder and names it on the evidence ('crop'). A spot that
    cannot be rendered gets no crop."""
    import base64
    from ticketgate import reread as RR

    def write(issues: list[dict], out_dir: str) -> None:
        d = os.path.join(out_dir, "quality")
        cache: dict = {}
        for i in issues:
            for k, e in enumerate(i["evidence"]):
                loc = e["location"] if "location" in e else None
                if loc is None or not loc["bbox"] or loc["page_physical"] is None or loc["document_id"] not in dpi:
                    continue
                if loc["part_id"] not in cache:
                    cache[loc["part_id"]] = pdf_bytes_fn(loc["part_id"])
                data = cache[loc["part_id"]]
                if data is None:
                    continue
                rot = pages.orientation_for(loc["part_id"], loc["page_physical"]) if pages is not None else None
                b64 = RR._render_pdf_crop_b64(data, int(loc["page_physical"]), loc["bbox"], CROP_PAD,
                                              dpi[loc["document_id"]], CROP_DPI, rot)
                if b64 is None:
                    continue
                os.makedirs(d, exist_ok=True)
                name = f"{i['key']}_{k}.png"
                with open(os.path.join(d, name), "wb") as fh:
                    fh.write(base64.b64decode(b64))
                e["crop"] = f"quality/{name}"
    return write
