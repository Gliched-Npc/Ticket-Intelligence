"""Read-only audit of a finished run (writes only RUN/audit/*.json and, with --select,
RUN/selected_readings.json). Never changes a page output.

  python -I audit.py RUN_DIR [--select]

diffs     : numbers present in only one reading (stage 1 x-position vs stage 2 VL), per table,
            classified: dash_vs_digit, misread_digit, merged_numbers, shifted_column, missing_number, other
select    : selected reading per table (see RULE below); both readings are only referenced
dense     : number-dense pages with no table record
"""
import difflib, json, pathlib, re, sys
from collections import Counter
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import tables_rebuild as T

COUNT_TEXT_CELLS = False  # --count-text-cells: the pre-fix run's counting (numbers inside text cells too)
RULE = ("A reading passes when it has body rows, no row whose values are miscounted or misplaced, its arithmetic status is not FAIL "
        "and no value stands in its column names (NOT_CHECKABLE is not a failure, but a reading with no rows has nothing checked and does not pass). "
        "Exactly one passes -> that reading is selected. Both pass or both fail -> 'unresolved', both kept. "
        "Tables not sent to stage 2 have one reading: 'stage 1 only (rules passed)'. Nothing is overwritten.")


def num_tokens(cell):
    """numbers of a cell; a cell containing words is header / label text, so it has no values
    (same rule as stage 1's header fragments: a word followed or preceded by a number)."""
    if not cell or (not COUNT_TEXT_CELLS and re.search(r"[A-Za-z]{2,}", cell["raw"])):
        return []
    return [x for x in cell["raw"].split() if T.classify(x)[0] in T.NUMERIC_KINDS]


def is_dash(cell):
    if not cell:
        return False
    return any(k in ("dash_empty", "dash_mark") for k in cell["kinds"]) and not num_tokens(cell)


def s2_value_cells(row):
    """stage-2 cells after the leading label-like text cells (a line letter, a name)."""
    cells = row["reading_by_x"]; k = 0
    while k < len(cells) and cells[k] and not any(x in T.VALUE_KINDS for x in cells[k]["kinds"]):
        k += 1
    lab = " ".join([row["label"]] + [c["raw"] for c in cells[:k] if c])
    vals = cells[k:]
    while vals and vals[-1] is None:
        vals = vals[:-1]
    return lab, vals


def norm(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())


def align_rows(r1, r2):
    """monotone greedy alignment of stage-1 rows to stage-2 rows by label similarity."""
    pairs, j0 = {}, 0
    labs2 = [s2_value_cells(r) for r in r2]
    for i, r in enumerate(r1):
        if not r.get("n_value_cells"):
            continue
        best, bj = 0.0, None
        for j in range(j0, len(r2)):
            a, b = norm(r["label"]), norm(labs2[j][0])
            sc = difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0
            if sc > best:
                best, bj = sc, j
        if bj is not None and best >= 0.6:
            pairs[i] = bj; j0 = bj + 1
    return pairs, labs2


def digits(x):
    return re.sub(r"\D", "", x)


def classify_diff(x, side, pos, row_a, row_b):
    """x: a number only in reading `side`, at column pos of row_a; row_b: aligned row of the other
    reading (list of cells) or None."""
    if row_b is None:
        return "missing_number", "row not found in the other reading"
    other = row_b[pos] if pos < len(row_b) else None
    if is_dash(other):
        return "dash_vs_digit", f"other reading has a dash at the same column"
    on = num_tokens(other)
    # merged: x is two numbers of the other reading glued, or the other reading glued x with a neighbour
    nb = [t for c in row_b[max(0, pos - 1):pos + 2] for t in num_tokens(c)]
    for i in range(len(nb)):
        for j in range(len(nb)):
            if i != j and digits(nb[i]) + digits(nb[j]) == digits(x):
                return "merged_numbers", f"{x} = {nb[i]} + {nb[j]} glued"
    if len(on) >= 2 or (on and digits(x) in digits(on[0]) and digits(x) != digits(on[0]) and len(digits(x)) >= 2):
        return "merged_numbers", f"other reading's cell {other['raw']!r}"
    # shifted: x appears in the other reading's row at a neighbouring column
    for d in (-1, 1, -2, 2):
        c = row_b[pos + d] if 0 <= pos + d < len(row_b) else None
        if x in num_tokens(c):
            return "shifted_column", f"other reading has {x} {abs(d)} column(s) {'left' if d < 0 else 'right'}"
    if on:
        y = on[0]
        if difflib.SequenceMatcher(None, digits(x), digits(y)).ratio() >= 0.5 or len(digits(x)) == len(digits(y)):
            return "misread_digit", f"other reading has {y}"
        return "other", f"other reading has {y}"
    if other is None:
        return "missing_number", "other reading has an empty cell"
    return "other", f"other reading has {other['raw']!r}"


def _out_dir(run):
    d = run / "audit"; d.mkdir(exist_ok=True)
    return d


def diffs(run):
    rows_out, counts = [], Counter()
    for p in range(1, C.n_pages(run) + 1):
        res = C.read_json(C.page_dir(run, p) / "result.json") or {}
        for t in res.get("tables", []):
            s2 = t["stage2"]
            if not isinstance(s2, dict):
                continue
            r1, r2 = t["stage1"]["rows"] or [], s2["rows"]
            a = Counter(x for r in r1 for c in r["reading_by_x"] for x in num_tokens(c))
            b = Counter(x for r in r2 for c in r["reading_by_x"] for x in num_tokens(c))
            only1, only2 = a - b, b - a
            if not (only1 or only2):
                continue
            pairs, labs2 = align_rows(r1, r2)
            inv = {j: i for i, j in pairs.items()}
            left1, left2 = Counter(only1), Counter(only2)
            for i, r in enumerate(r1):
                rb = labs2[pairs[i]][1] if i in pairs else None
                for pos, c in enumerate(r["reading_by_x"]):
                    for x in num_tokens(c):
                        if left1[x] > 0:
                            left1[x] -= 1
                            k, why = classify_diff(x, 1, pos, r["reading_by_x"], rb)
                            counts[k] += 1
                            rows_out.append({"page": p, "table": t["table_id"], "only_in": "stage1", "number": x, "class": k,
                                             "row_label": r["label"][:50], "column": pos, "why": why})
            for j, r in enumerate(r2):
                lab, vals = labs2[j]
                ra = r1[inv[j]]["reading_by_x"] if j in inv else None
                for pos, c in enumerate(vals):
                    for x in num_tokens(c):
                        if left2[x] > 0:
                            left2[x] -= 1
                            k, why = classify_diff(x, 2, pos, vals, ra)
                            counts[k] += 1
                            rows_out.append({"page": p, "table": t["table_id"], "only_in": "stage2", "number": x, "class": k,
                                             "row_label": lab[:50], "column": pos, "why": why})
            for x, n in list(left1.items()) + list(left2.items()):  # not located in a row (header area etc.)
                for _ in range(max(0, n)):
                    counts["other"] += 1
                    rows_out.append({"page": p, "table": t["table_id"], "only_in": "?", "number": x, "class": "other",
                                     "row_label": "", "column": None, "why": "not located in a body row"})
    C.atomic_write(_out_dir(run) / "number_diffs.json", {"total": sum(counts.values()), "counts": counts, "items": rows_out})
    return counts, rows_out


def passes(row_flags, arith, has_rows=True):
    return has_rows and (not row_flags) and arith != "FAIL"


def select(run, write):
    out, cls = [], Counter()
    for p in range(1, C.n_pages(run) + 1):
        res = C.read_json(C.page_dir(run, p) / "result.json") or {}
        for t in res.get("tables", []):
            s1f = [r["row"] for r in (t["stage1"]["rows"] or []) if r.get("flag")]
            a1 = t["stage1"]["arithmetic"]["status"] if t["stage1"]["arithmetic"] else "NOT_CHECKABLE"
            e = {"page": p, "printed_label": res["printed_label"], "table_id": t["table_id"],
                 "stage1": {"ref": f"pages/p{p:03d}/result.json tables[{t['table_id']}].stage1",
                            "row_flags": len(s1f), "arithmetic": a1,
                            "passes": passes(s1f, a1, bool(t["stage1"]["rows"])) and not t["stage1"]["values_in_headings"]}}
            s2 = t["stage2"]
            if not isinstance(s2, dict):
                e["selected"] = "stage1"; e["class"] = "stage 1 only (rules passed, no stage-2 read)"
            else:
                a2 = s2["arithmetic"]["status"]; f2 = s2["row_check"] or []
                e["stage2"] = {"ref": f"pages/p{p:03d}/result.json tables[{t['table_id']}].stage2",
                               "row_flags": len(f2), "arithmetic": a2, "passes": passes(f2, a2, bool(s2["rows"])),
                               "read_unresolved": s2["unresolved"]}
                p1, p2 = e["stage1"]["passes"], e["stage2"]["passes"]
                same = not s2["compare_with_stage1"]["only_stage1"] and not s2["compare_with_stage1"]["only_stage2"]
                if p1 and not p2:
                    e["selected"], e["class"] = "stage1", "stage 1 selected (only it passes)"
                elif p2 and not p1:
                    e["selected"], e["class"] = "stage2", "stage 2 selected (only it passes)"
                else:
                    e["selected"] = None
                    e["class"] = "unresolved: both pass" if p1 else "unresolved: both fail"
                e["numbers_identical"] = same
            cls[e["class"]] += 1
            out.append(e)
    if write:
        C.atomic_write(run / "selected_readings.json", {"rule": RULE, "counts": cls, "tables": out})
    return cls, out


def dense(run):
    """Number-dense areas outside every table the layout model found (a page with
    one table can hold a second, missed one), per page."""
    out = []
    for p in range(1, C.n_pages(run) + 1):
        res = C.read_json(C.page_dir(run, p) / "result.json") or {}
        boxes = [t["box_upright_150"] for t in (res["tables"] if "tables" in res else [])]
        w = C.read_json(C.page_dir(run, p) / "words.json") or {"lines": []}
        toks = [t for l in w["lines"] if not any(T.inside(l["box"], b) for b in boxes)
                for t in T.line_tokens(l)]
        nums = [t for t in toks if t["kind"] in T.NUMERIC_KINDS or t["kind"] == "range"]
        if not nums:
            continue
        h = T._median([t["box"][3] - t["box"][1] for t in nums]) or 10
        rows = []
        for t in sorted(nums, key=lambda t: (t["box"][1] + t["box"][3]) / 2):
            y = (t["box"][1] + t["box"][3]) / 2
            if rows and abs(y - rows[-1][0]) <= 0.5 * h:
                rows[-1][1].append(t)
            else:
                rows.append([y, [t]])
        multi = [r for r in rows if len(r[1]) >= 2]
        # right edges shared by >= 3 multi-number rows = aligned columns
        edges = Counter(round(t["box"][2] / h) for r in multi for t in r[1])
        aligned_cols = sum(1 for v in edges.values() if v >= 3)
        share = len(nums) / max(1, len(toks))
        if len(nums) >= 15 and len(multi) >= 4 and aligned_cols >= 2:
            out.append({"page": p, "tables_on_page": len(boxes), "printed_label": res["printed_label"] if "printed_label" in res else None, "numeric_tokens": len(nums),
                        "numeric_share": round(share, 2), "rows_with_2plus_numbers": len(multi),
                        "aligned_columns": aligned_cols,
                        "layout_labels": Counter(b["label"] for b in (C.read_json(C.page_dir(run, p) / "stage1.json") or {}).get("layout_regions", [])),
                        "sample": [" ".join(t["text"] for t in r[1]) for r in multi[:3]]})
    C.atomic_write(_out_dir(run) / "dense_pages_without_tables.json", out)
    return out


def main(argv):
    global COUNT_TEXT_CELLS
    sys.stdout.reconfigure(encoding="utf-8")
    run = pathlib.Path(argv[1])
    COUNT_TEXT_CELLS = "--count-text-cells" in argv
    c, items = diffs(run)
    print("NUMBER DIFFS total", sum(c.values()), dict(c))
    for k in c:
        ex = [i for i in items if i["class"] == k][:5]
        print(f"  {k}:")
        for i in ex:
            print(f"     p{i['page']} t{i['table']} only in {i['only_in']}: {i['number']!r} row {i['row_label'][:35]!r} col {i['column']} - {i['why']}")
    cls, _ = select(run, "--select" in argv)
    print("SELECTED", dict(cls))
    d = dense(run)
    print("DENSE pages without tables:", len(d))
    for x in d:
        print("  ", x)


if __name__ == "__main__":
    main(sys.argv)
