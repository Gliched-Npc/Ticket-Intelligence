#!/usr/bin/env python3
"""Document data-quality validation of one ticket (Task 8).

    python scripts/validate_document.py --ticket <uuid> --user <user>
        [--database tickets] [--build <uuid>] [--out-dir DIR] [--no-store]

Reads the ticket's latest sealed build (or --build), runs every check of
ticketgate.quality over its chunks and chart readings, stores one append-only
run with its issues (migration 012) and writes quality_issues.json to
--out-dir. Stored values are never changed: an issue only points at them.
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
    args = ap.parse_args()
    s = db.settings()
    database = args.database or s["database"]
    read = db.connect(s, database=database, role="worker")
    app = db.connect(s, database=database, role="app")
    try:
        res = QS.run(read, app, args.user, args.ticket, args.build, out_dir=args.out_dir,
                     store_rows=not args.no_store)
    finally:
        read.close()
        app.close()
    print(json.dumps({"ticket": args.ticket, "build_id": res["build_id"],
                      "validation_id": res["validation_id"] if "validation_id" in res else None,
                      "n_facts": res["n_facts"], "counts": res["counts"], "classes": res["classes"],
                      "seconds": res["seconds"]}, indent=1))
    for i in res["issues"]:
        print(f"- [{i['type']}/{i['class']}] {i['summary']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
