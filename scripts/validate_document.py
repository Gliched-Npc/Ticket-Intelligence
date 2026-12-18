#!/usr/bin/env python3
"""Document data-quality validation of one ticket (Task 8).

    python scripts/validate_document.py --ticket <uuid> --user <user>
        [--database tickets] [--build <uuid>] [--out-dir DIR] [--no-store] [--reread]

Reads the ticket's latest sealed build (or --build), runs every check of
ticketgate.quality over its chunks and chart readings, stores one append-only
run with its issues (migration 012) and writes quality_issues.json to
--out-dir. Stored values are never changed: an issue only points at them.
--reread reads both spots of every conflict, failed total or broken
reference again (PDF text layer and the local PaddleOCR-VL worker, as the
pipeline does) to tell a source inconsistency from an extraction error.
Exit 0 whether or not issues were found; non-zero only when the run failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ticketgate import db  # noqa: E402
from ticketgate import quality_store as QS  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--database", default=None)
    ap.add_argument("--build", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--no-store", action="store_true", help="check and report only; write no rows")
    ap.add_argument("--reread", action="store_true", help="re-read the evidence spots (text layer, OCR worker)")
    args = ap.parse_args()
    s = db.settings()
    database = args.database or s["database"]
    read = db.connect(s, database=database, role="worker")
    app = db.connect(s, database=database, role="app")
    try:
        reread = crops = None
        if args.reread:
            import importlib.util
            from ticketgate import ragstore as R
            from ticketgate import reread as RR
            from ticketgate import store
            spec = importlib.util.spec_from_file_location("answer_ticket", os.path.join(PROJECT_ROOT, "scripts",
                                                                                        "answer_ticket.py"))
            AT = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(AT)
            tk = R.load_ticket(app, args.user, args.ticket)
            runs_by_sha = AT.frozen_runs()
            runs = {p.part_id: runs_by_sha[p.sha256] for p in tk["parts"] if p.sha256 in runs_by_sha}

            def pdf_bytes(part_id):
                rel = tk["part_release"]
                return store.fetch_released_part(read, args.user, args.ticket, part_id) \
                    if part_id in rel and rel[part_id] is not None else None
            dpi = QS.coord_dpi(read, args.user, args.ticket)
            pages = RR.FrozenOcrPages(runs)
            reread = QS.make_reread([
                ("text_layer", QS.text_layer_reader(pdf_bytes, dpi, pages.orientation_for)),
                ("paddleocr_vl", QS.ocr_reader(pdf_bytes, dpi, RR.WorkerReader(PROJECT_ROOT, log=print), pages))])
            crops = QS.crop_writer(pdf_bytes, dpi, pages)
        res = QS.run(read, app, args.user, args.ticket, args.build, out_dir=args.out_dir,
                     store_rows=not args.no_store, reread=reread, crops=crops)
    finally:
        read.close()
        app.close()
    print(json.dumps({"ticket": args.ticket, "build_id": res["build_id"],
                      "validation_id": res["validation_id"] if "validation_id" in res else None,
                      "n_facts": res["n_facts"], "counts": res["counts"], "classes": res["classes"],
                      "seconds": res["seconds"]}, indent=1))
    for i in res["issues"]:
        why = f" ({i['class_reason']})" if "class_reason" in i else ""
        print(f"- [{i['type']}/{i['class']}] {i['summary']}{why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
