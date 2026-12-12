"""Recompute table rebuild / unit / escalation from saved stage-1 OCR (words.json +
stage1.json layout) without running any model. Prints a summary; writes nothing.
Usage: python -I rebuild_offline.py RUN_DIR PAGE [PAGE ...]"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import tables_rebuild as T

sys.stdout.reconfigure(encoding="utf-8")
run = pathlib.Path(sys.argv[1])
for p in map(int, sys.argv[2:]):
    s1 = C.read_json(C.page_dir(run, p) / "stage1.json"); w = C.read_json(C.page_dir(run, p) / "words.json")
    import numpy as np
    from PIL import Image
    gray = np.asarray(Image.open(C.page_dir(run, p) / "page150_upright.png").convert("L"))
    for t in s1["tables"]:
        tb = T.rebuild(t["box_upright_150"], w["lines"], t["stage1_table_model_html"], gray)
        dec = T.escalation(tb, C.LOW_CONF)
        print(f"== p{p} t{t['table_id']}: header leaf {tb.get('header_leaf_value_columns')} | x-cols {tb.get('value_columns_from_x')} | "
              f"table model {tb.get('table_model_columns')} | arithmetic {tb['arithmetic']['status']} {tb['arithmetic']['n_pass']}/{tb['arithmetic']['n_counted']}")
        print("   col headers:", tb.get("column_header_labels"))
        print("   spanning:", tb.get("header_spanning_labels"), "| headers w/o data:", tb.get("header_columns_without_data"),
              "| data cols w/o header:", tb.get("data_columns_without_header"), "| glued split:", tb.get("glued_numbers_split"), "| dash-only cols:", tb.get("dash_only_columns"), "| companions:", len(tb.get("companion_values_attached", [])))
        for r in tb.get("rows", []):
            cells = " | ".join(((c["raw"] or "<" + c["kinds"][0] + ">") if c else "·") for c in r["reading_by_x"])
            print(f"   {'!!' if r.get('flag') else '  '} r{r['row']:>2} {r['label'][:38]:<38} [{r['n_value_cells']}] {cells}")
        print("   DECISION:", dec["decision"])
        for ru in dec["rules"]:
            if ru["triggered"]:
                print("     ", ru["rule"], str(ru["detail"])[:240])
