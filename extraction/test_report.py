"""Summarise a test run (read-only): routing, labels, per-table decisions, stage-1 vs stage-2,
and what the skip rule would have skipped. Usage: python -I test_report.py RUN_DIR"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import tables_rebuild as T

sys.stdout.reconfigure(encoding="utf-8")
run = pathlib.Path(sys.argv[1])
man = C.read_json(run / "manifest.json")
prog = C.read_json(run / "progress.json")
recs = [C.load_record(run, p) for p in man["pages"]]
print("records:", len(recs), "| routes:", prog.get("route_counts"), "| statuses:",
      {s: sum(1 for r in recs if r["status"] == s) for s in sorted({r["status"] for r in recs})})
only = [int(x) for x in sys.argv[2].split(",")] if len(sys.argv) > 2 else man["ocr_pages"]
for p in only:
    res = C.read_json(C.page_dir(run, p) / "result.json")
    rec = C.load_record(run, p)
    print(f"\n=== physical p{p} | printed {res['printed_label']} ({res['printed_label_source']}) | status {rec['status']}")
    print(f"    orientation {res['ocr']['orientation']['classifier_label']} agree_pixel {res['ocr']['orientation']['agree_with_pixel_detector']}"
          f" | charts {[c['status'] for c in res['charts']]}")
    for t in res["tables"]:
        s1 = t["stage1"]
        s1["arithmetic"] = s1["arithmetic"] or {"status": "NO_ROWS", "n_pass": 0, "n_counted": 0}
        print(f"  t{t['table_id']} unit {t['unit']} | cols: header {s1['header_columns_total']}, x {s1['columns_from_x_total']}, table model {s1['table_model_columns']}"
              f" | s1 arithmetic {s1['arithmetic']['status']} {s1['arithmetic']['n_pass']}/{s1['arithmetic']['n_counted']}")
        print(f"     RULES -> {t['decision']['decision']}")
        for r in t["decision"]["rules"]:
            if r["triggered"]:
                print(f"        {r['rule']}: {str(r['detail'])[:200]}")
        flagged = [r for r in (s1["rows"] or []) if r.get("flag")]
        print(f"     stage-1 rows flagged: {[(r['row'], r['label'][:28]) for r in flagged]}")
        minus = [(r["label"][:25], c["raw"], c["kinds"]) for r in (s1["rows"] or []) for c in r["reading_by_x"] if c and "printed_minus" in c["kinds"]]
        if minus:
            print(f"     printed minus cells: {minus}")
        s2 = t["stage2"]
        if isinstance(s2, dict):
            print(f"     stage 2: {'TEST MODE ONLY (rules would skip)' if s2['sent_by_test_mode_only'] else 'escalated by rules'};"
                  f" unresolved {s2['unresolved']}; attempts {[(a['crop'], a['seconds'], a['output_tokens'], a['flags']) for a in s2['attempts']]}")
            print(f"     stage 2: {s2['column_count_vs_header']}; arithmetic {s2['arithmetic']['status']} {s2['arithmetic']['n_pass']}/{s2['arithmetic']['n_counted']}")
            for rc in s2["row_check"] or []:
                print(f"        s2 row flag: r{rc['row']} {rc['label'][:28]!r} {rc['filled_cells']} cells vs header {rc['header_leaf_columns']}: {rc['cells'][:5]}...")
            cmp_ = s2["compare_with_stage1"]
            print(f"     numbers: stage1 {cmp_['stage1_numeric_tokens']}, stage2 {cmp_['stage2_numeric_tokens']}, in both {cmp_['in_both']};"
                  f" only stage1 {cmp_['only_stage1']}; only stage2 {cmp_['only_stage2']}")
        else:
            print(f"     stage 2: {s2}")
print("\nprogress:", {k: prog.get(k) for k in ("start_time", "end_time", "stage1_avg_s_per_page", "stage2_avg_s_per_region",
                                             "vram_peak_over_baseline_mb", "model_calls", "warning")}, "errors", len(prog.get("errors", [])))
