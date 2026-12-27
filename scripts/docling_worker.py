"""Table reader for PDF pages with real text. Runs in its own venv (work/.venv-docling), once per PDF.

    python -I docling_worker.py --pdf in.pdf --out tables.json --model-dir DIR --expect JSON [--again-pages 3,7]

Standard Docling: layout model + TableFormer (accurate) on the PDF's own text, no OCR, no network.
Every pinned model file is hashed first; any difference stops the worker.
Output: {"version", "tables": {"<page>": [{"bbox", "n_rows", "n_cols", "caption", "cells"}]}};
boxes are points from the top left of the page as displayed.
With --again-pages only those pages are read, twice, and every table has a "view": "padding" (white space around
its picture) and "parts" (a tall table in pieces). TableFormer squeezes a table into 448 x 448 pixels, so rows of a
tall one can touch; these pictures give them another chance.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import json
import os
import sys


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


PADDING = 0.10       # white margin, as a share of the table's longer side
PART_LINES = 10      # a table with more printed lines is read in parts of about this many


def _read_padded(read, page: dict, box: list) -> dict:
    import numpy as np
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    m, img = int(PADDING * max(x1 - x0, y1 - y0)), page["image"]
    white = np.full((img.shape[0] + 2 * m, img.shape[1] + 2 * m, img.shape[2]), 255, img.dtype)
    white[m + y0:m + y1, m + x0:m + x1] = img[y0:y1, x0:x1]
    tokens = copy.deepcopy(page["tokens"])
    for t in tokens:
        for side in "lrtb":
            t["bbox"][side] += m
    out = read({**page, "image": white, "tokens": tokens, "width": white.shape[1], "height": white.shape[0]},
               [x0, y0, x1 + 2 * m, y1 + 2 * m])
    for c in out["tf_responses"]:
        for b in [c["bbox"], *(t["bbox"] for t in c["text_cell_bboxes"] if "bbox" in t)] if "text_cell_bboxes" in c else [c["bbox"]]:
            for side in "lrtb":
                if side in b:
                    b[side] -= m
    return out


def _read_in_parts(read, page: dict, box: list) -> dict:
    """The parts one under the other; the whole table when it is short or the parts differ in their columns."""
    def whole() -> dict:
        return read({**page, "tokens": copy.deepcopy(page["tokens"])}, list(box))
    lines: list[list[float]] = []
    for t, b in sorted(tuple(sorted((w["bbox"]["t"], w["bbox"]["b"]))) for w in page["tokens"]):
        if lines and t < lines[-1][1] - 0.3 * (b - t):
            lines[-1][1] = max(lines[-1][1], b)
        else:
            lines.append([t, b])
    n = -(-len(lines) // PART_LINES)
    if n < 2:
        return whole()
    first = [int(i * len(lines) / n) for i in range(1, n)]
    edges = [box[1], *((lines[k - 1][1] + lines[k][0]) / 2 for k in first), box[3]]
    parts = []
    for top, bottom in zip(edges, edges[1:]):
        tokens = [copy.deepcopy(w) for w in page["tokens"] if top <= (w["bbox"]["t"] + w["bbox"]["b"]) / 2 <= bottom]
        parts.append(read({**page, "tokens": tokens}, [box[0], top, box[2], bottom]))
    if len({p["predict_details"]["num_cols"] for p in parts}) > 1:
        return whole()
    cells, row = [], 0
    for i, p in enumerate(parts):
        for c in p["tf_responses"]:
            c["start_row_offset_idx"] += row
            c["end_row_offset_idx"] += row
            c["column_header"] = c["column_header"] and i == 0
            cells.append(c)
        row += p["predict_details"]["num_rows"]
    return {"tf_responses": cells, "predict_details": {**parts[0]["predict_details"], "num_rows": row}}


VIEWS = {"padding": _read_padded, "parts": _read_in_parts}


def _use_views() -> dict:
    """Make TableFormer read each table through VIEWS[state["view"]].
    shortcut: wraps a method of docling-ibm-models, there is no option for it; check it when that package is updated
    (if it breaks, the worker fails and the caller keeps the first reading)."""
    import torch
    from docling_ibm_models.tableformer.data_management.tf_predictor import TFPredictor
    state, original = {"view": ""}, TFPredictor.multi_table_predict

    def predict(self, page, boxes, *a, **k):
        def read(pg, box):
            with torch.no_grad():
                r = original(self, pg, [box], *a, **k)[0]
            keep = {q: r["predict_details"][q] for q in ("num_cols", "num_rows", "prediction")}
            torch.cuda.empty_cache()          # many small reads otherwise fill the GPU
            return {"tf_responses": r["tf_responses"], "predict_details": keep}
        return [VIEWS[state["view"]](read, page, box) for box in boxes]
    TFPredictor.multi_table_predict = predict
    return state


def main() -> int:
    ap = argparse.ArgumentParser()
    for a in ("--pdf", "--out", "--model-dir", "--expect"):
        ap.add_argument(a, required=True)
    ap.add_argument("--again-pages", default="")
    args = ap.parse_args()
    for name, want in json.loads(args.expect).items():
        if sha256_file(os.path.join(args.model_dir, name)) != want:
            print(f"model file differs from its pin: {name}", file=sys.stderr)
            return 4

    from docling.datamodel.base_models import ConversionStatus, InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
    from docling.document_converter import DocumentConverter, PdfFormatOption

    o = PdfPipelineOptions(do_ocr=False, do_table_structure=True, artifacts_path=args.model_dir,
                           enable_remote_services=False, allow_external_plugins=False)
    o.table_structure_options.mode = TableFormerMode.ACCURATE
    conv = DocumentConverter(allowed_formats=[InputFormat.PDF],
                             format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=o)})
    tables: dict[int, list] = {}

    def add(res, **more) -> bool:
        if res.status != ConversionStatus.SUCCESS:  # a partial read would look like pages without tables
            print(f"conversion {res.status}: {[e.error_message for e in res.errors][:3]}", file=sys.stderr)
            return False
        doc = res.document
        for t in doc.tables:
            if not t.prov or not t.data.table_cells:
                continue
            page = t.prov[0].page_no
            b = t.prov[0].bbox.to_top_left_origin(doc.pages[page].size.height)
            tables.setdefault(page, []).append({**more,
                "bbox": [b.l, b.t, b.r, b.b], "n_rows": t.data.num_rows, "n_cols": t.data.num_cols,
                "caption": t.caption_text(doc) or None,
                "cells": [{"r0": c.start_row_offset_idx, "r1": c.end_row_offset_idx,
                           "c0": c.start_col_offset_idx, "c1": c.end_col_offset_idx,
                           "text": c.text, "header": c.column_header,
                           "box": [c.bbox.l, c.bbox.t, c.bbox.r, c.bbox.b] if c.bbox else None} for c in t.data.table_cells]})
        return True

    if args.again_pages:
        state = _use_views()
        for state["view"] in VIEWS:
            for p in map(int, args.again_pages.split(",")):
                if not add(conv.convert(args.pdf, page_range=(p, p)), view=state["view"]):
                    return 5
    elif not add(conv.convert(args.pdf)):
        return 5
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"version": importlib.metadata.version("docling"), "tables": tables}, fh, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
