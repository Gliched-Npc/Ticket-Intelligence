"""Table reader for PDF pages with real text. Runs in its own venv (work/.venv-docling), once per PDF.

    python -I docling_worker.py --pdf in.pdf --out tables.json --model-dir DIR --expect JSON

Standard Docling: layout model + TableFormer (accurate) on the PDF's own text, no OCR, no network.
Every pinned model file is hashed first; any difference stops the worker.
Output: {"version", "tables": {"<page>": [{"bbox", "n_rows", "n_cols", "caption", "cells"}]}};
boxes are points from the top left of the page as displayed.
"""

from __future__ import annotations

import argparse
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


def main() -> int:
    ap = argparse.ArgumentParser()
    for a in ("--pdf", "--out", "--model-dir", "--expect"):
        ap.add_argument(a, required=True)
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
    res = conv.convert(args.pdf)
    if res.status != ConversionStatus.SUCCESS:      # a partial read would look like pages without tables
        print(f"conversion {res.status}: {[e.error_message for e in res.errors][:3]}", file=sys.stderr)
        return 5
    doc = res.document
    tables: dict[int, list] = {}
    for t in doc.tables:
        if not t.prov or not t.data.table_cells:
            continue
        page = t.prov[0].page_no
        b = t.prov[0].bbox.to_top_left_origin(doc.pages[page].size.height)
        tables.setdefault(page, []).append({
            "bbox": [b.l, b.t, b.r, b.b], "n_rows": t.data.num_rows, "n_cols": t.data.num_cols,
            "caption": t.caption_text(doc) or None,
            "cells": [{"r0": c.start_row_offset_idx, "r1": c.end_row_offset_idx,
                       "c0": c.start_col_offset_idx, "c1": c.end_col_offset_idx,
                       "text": c.text, "header": c.column_header,
                       "box": [c.bbox.l, c.bbox.t, c.bbox.r, c.bbox.b] if c.bbox else None} for c in t.data.table_cells]})
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"version": importlib.metadata.version("docling"), "tables": tables}, fh, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
