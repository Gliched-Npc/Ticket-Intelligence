"""Read-only: sample 10 tables (5 most numeric, 5 most text-heavy among tables with body rows,
spread over the document) and show every stage-1 row-check flag next to the aligned stage-2 row,
so each flag can be judged real or noise. Writes RUN/audit/rowcheck_sample.json and crops.
  python -I rowcheck_sample.py RUN_DIR CROP_DIR"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import tables_rebuild as T
from audit import align_rows, num_tokens

sys.stdout.reconfigure(encoding="utf-8")
run = pathlib.Path(sys.argv[1]); crops = pathlib.Path(sys.argv[2]); crops.mkdir(parents=True, exist_ok=True)
cands = []
for p in range(1, C.n_pages(run) + 1):
    res = C.read_json(C.page_dir(run, p) / "result.json") or {}
    for t in res.get("tables", []):
        rows = t["stage1"]["rows"] or []
        body = [r for r in rows if r.get("n_value_cells")]
        if len(body) < 3:
            continue
        an = C.read_json(C.page_dir(run, p) / "tables.json")["tables"][t["table_id"]]["rebuild"]
        ntok = an["n_tokens"]; nval = sum(r["n_value_cells"] for r in body)
        cands.append({"page": p, "t": t, "numeric_share": nval / max(1, ntok), "n_body": len(body),
                      "flags": sum(1 for r in rows if r.get("flag"))})
cands.sort(key=lambda c: c["numeric_share"])
def spread(xs, k):
    if len(xs) <= k:
        return xs
    step = len(xs) / k
    return [xs[int(i * step)] for i in range(k)]
half = len(cands) // 2
sample = spread(cands[:half], 5) + spread(cands[half:], 5)
out = []
from PIL import Image
for c in sample:
    p, t = c["page"], c["t"]
    s2 = t["stage2"] if isinstance(t["stage2"], dict) else None
    r1 = t["stage1"]["rows"]
    pairs, labs2 = align_rows(r1, s2["rows"]) if s2 else ({}, [])
    fl = []
    for i, r in enumerate(r1):
        if not r.get("flag"):
            continue
        s2row = labs2[pairs[i]] if i in pairs else None
        n1 = [x for cell in r["reading_by_x"] for x in num_tokens(cell)]
        n2 = [x for cell in (s2row[1] if s2row else []) for x in num_tokens(cell)]
        fl.append({"row": r["row"], "label": r["label"][:45], "cells": r["cells_total"], "expected": r["expected_cells_total"],
                   "stage1": [cell["raw"] if cell else "" for cell in r["reading_by_x"]],
                   "stage2": [cell["raw"] if cell else "" for cell in s2row[1]] if s2row else None,
                   "numbers_equal_stage2": (sorted(n1) == sorted(n2)) if s2row else None})
    tb = C.read_json(C.page_dir(run, p) / "tables.json")["tables"][t["table_id"]]
    rb = tb["rebuild"]
    box = [int(v) for v in tb["box_upright_150"]]
    Image.open(C.page_dir(run, p) / "page150_upright.png").crop(box).save(crops / f"p{p:03d}_t{t['table_id']}.png")
    e = {"page": p, "table": t["table_id"], "kind": "numeric" if c["numeric_share"] >= cands[half]["numeric_share"] else "text-heavy",
         "numeric_share": round(c["numeric_share"], 2), "body_rows": c["n_body"], "flagged_rows": len(fl),
         "header_leaf": rb.get("header_leaf_value_columns"), "x_columns": rb.get("value_columns_from_x"),
         "column_headers": rb.get("column_header_labels"), "label_header": rb.get("label_header"),
         "stage2_row_flags": len(s2["row_check"] or []) if s2 else None, "flags": fl}
    out.append(e)
    print(f"\n== p{p} t{t['table_id']} {e['kind']} share {e['numeric_share']} | body rows {c['n_body']} | flagged {len(fl)} | "
          f"header leaf {e['header_leaf']} vs x-cols {e['x_columns']} | s2 row flags {e['stage2_row_flags']}")
    print("   headers:", e["column_headers"])
    for f in fl[:4]:
        print(f"   r{f['row']} {f['label']!r} {f['cells']} vs {f['expected']} | s1 {f['stage1']} | s2 {f['stage2']} | numbers equal: {f['numbers_equal_stage2']}")
C.atomic_write(run / "audit" / "rowcheck_sample.json", out)
