"""Rebuild tables from OCR word boxes; dash rules; arithmetic annotation;
escalation rules. Pure Python (stdlib only).

Token rules (step 4). Every token keeps its raw text; nothing is turned into 0.
  dash_empty       a standalone dash ("-", "–", "—", "−") or "nil": an EMPTY cell, value None
  printed_minus    a dash attached directly to digits ("-4"): value -4
  bracket_negative "(1,234)": value -1234
  number           "1,234", "1.1", "12%": value as printed
  range            "195-200" (not summable), value None
  range_bracketed  "(160-165)", value None
  number_bracketed "5(3)", "-(1)" (two numbers, not summable), value None
  year             "2024-25", "2025": header text, never a value
  text             anything else
A dash and digits are "attached" only when the OCR word boxes have no space
between them (the recogniser emits explicit space segments).

Table rebuild (step 3), per table region found by the layout model:
  rows      value tokens grouped by vertical centre (ROW_TOL x median height);
            label lines attach to the nearest value row (LABEL_ATTACH), else they
            form text-only (section) rows
  stacked   a value row within STACK_GAP heights of a fuller row whose values fall
            only in that row's empty columns is a second line of the same cells
            (e.g. "130-135" above and "(160-165)" below a row's centre line)
  columns   right-edge clusters (COL_TOL) of the numeric / range tokens of the body
  header    header words mapped onto the value columns: a word over one column is
            that column's header, over >= 2 a spanning header, over none a header
            column with no data. Leaf count = columns with header text + those.
  glued     "(18,665)11,536" (no space) is split into two tokens and flagged
  check     every body row's cell count (label + value cells) must equal the
            header's leaf-column count (label + value leaves); otherwise the row is
            flagged and BOTH readings are kept: by x-position and by order.
"""
import html as _html, re

DASHES = "-\u2013\u2014\u2212\u4e00\uff0d"  # incl. CJK one-stroke and fullwidth dash: PP-OCRv5 (multilingual) reads some dashes as these
NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
RX = {
    "dash_empty": re.compile(rf"^[{DASHES}_]$|^nil$", re.I),
    "year": re.compile(rf"^(?:19|20)\d\d(?:[{DASHES}/]\d{{2,4}})?$"),
    "printed_minus": re.compile(rf"^[{DASHES}]({NUM})%?$"),
    "bracket_negative": re.compile(rf"^\(({NUM})\)%?$"),
    "number": re.compile(rf"^(?!£0+$)£?({NUM})%?$"),              # "£000" is a unit
    "range": re.compile(rf"^({NUM})[{DASHES}]({NUM})$"),
    "range_bracketed": re.compile(rf"^\(({NUM})[{DASHES}]({NUM})\)$"),
    "number_bracketed": re.compile(rf"^(?:\d{{1,3}}|[{DASHES}])\((?:\d{{1,3}}|[{DASHES}])\)$"),   # this year (last year): "5(3)", "-(1)"
}
VALUE_KINDS = {"dash_empty", "printed_minus", "bracket_negative", "number", "range", "range_bracketed", "number_bracketed"}
NUMERIC_KINDS = {"printed_minus", "bracket_negative", "number"}
ROW_TOL = 0.5        # value tokens within 0.5 x median token height share a row
STACK_GAP = 0.8      # a stacked second line sits < 0.8 line heights from its row centre
COL_TOL = 0.8        # right edges within 0.8 x height form one column
LABEL_ATTACH = 1.2   # a label line within 1.2 heights of a value row belongs to it


def classify(text: str):
    t = re.sub(r"(?<=[\d)%])[⁰¹²³⁴⁵⁶⁷⁸⁹]+$", "", text.strip())     # the mark of a footnote is no part of the value
    for kind in ("dash_empty", "year", "printed_minus", "bracket_negative", "number", "range", "range_bracketed", "number_bracketed"):
        m = RX[kind].match(t)
        if m:
            if kind in NUMERIC_KINDS:
                s = m.group(1).replace(",", "")
                v = float(s)
                dec = len(s.split(".")[1]) if "." in s else 0
                return kind, (-v if kind != "number" else v), dec
            return kind, None, 0
    return "text", None, 0


# ---------------------------------------------------------------- tokens
def line_tokens(line):
    """Split one OCR line into tokens using its word boxes (space segments separate tokens)."""
    words = line.get("words") or []
    toks, cur, box = [], "", None
    def flush():
        nonlocal cur, box
        if cur.strip():
            k, v, d = classify(cur)
            toks.append({"text": cur.strip(), "box": box, "kind": k, "value": v, "dec": d,
                         "score": line["score"], "line_id": line["id"]})
        cur, box = "", None
    if words:
        for w in words:
            if not w["text"].strip():
                flush(); continue
            if w["text"][0].isspace():   # a segment like " 34": the space separates tokens
                flush()
            cur += w["text"].strip()
            b = w["box"]
            box = b if box is None else [min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3])]
            if w["text"][-1].isspace():  # a segment like "- ": the dash stands alone
                flush()
        flush()
    else:  # fallback: no word boxes -> split on spaces, x shared out by character count
        x0, y0, x1, y1 = line["box"]; text = line["text"]; n = max(1, len(text)); pos = 0
        for part in re.split(r"(\s+)", text):
            if part.strip():
                a = x0 + (x1 - x0) * pos / n; b = x0 + (x1 - x0) * (pos + len(part)) / n
                k, v, d = classify(part)
                toks.append({"text": part, "box": [a, y0, b, y1], "kind": k, "value": v, "dec": d,
                             "score": line["score"], "line_id": line["id"], "box_source": "proportional_split"})
            pos += len(part)
    return toks


def text_layer_lines(words, scale, first_id=0):
    """Text-layer words ({"text", "box_pt"}, in the text layer's order) as OCR-style lines
    ({"id", "text", "score", "box", "words", "source"}) in pixels at `scale` px per pt.
    A new line starts when the next word is not on the same baseline (centre moves more
    than half a height), runs backwards, or leaves a gap wider than 1.5 heights (a column
    gap). Later words carry a leading space segment, as OCR words do."""
    lines, cur = [], []
    def flush():
        if cur:
            box = [min(w[1][0] for w in cur), min(w[1][1] for w in cur),
                   max(w[1][2] for w in cur), max(w[1][3] for w in cur)]
            lines.append({"id": first_id + len(lines), "text": " ".join(w[0] for w in cur), "score": 1.0,
                          "box": box, "source": "text_layer",
                          "words": [{"text": (" " if k else "") + t, "box": b} for k, (t, b) in enumerate(cur)]})
            cur.clear()
    for w in words:
        b = [v * scale for v in w["box_pt"]]
        if cur:
            p = cur[-1][1]
            h = max(p[3] - p[1], b[3] - b[1], 1e-6)
            if abs((p[1] + p[3]) / 2 - (b[1] + b[3]) / 2) > 0.5 * h or b[0] < p[0] or b[0] - p[2] > 1.5 * h:
                flush()
        cur.append((w["text"], b))
    flush()
    return lines


def _join_dashes(toks, h):
    """A dash a mere word space away from the words on both its sides ("£10,000 - £25,000", "funding - drawn down") is
    punctuation, not an empty cell: the three become one token."""
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        while i + 2 < len(toks) and toks[i + 1]["kind"] == "dash_empty" and "dash_empty" not in (t["kind"], toks[i + 2]["kind"]) \
                and toks[i + 1]["box"][0] - t["box"][2] <= 0.6 * h and toks[i + 2]["box"][0] - toks[i + 1]["box"][2] <= 0.6 * h:
            a, b = t["box"], toks[i + 2]["box"]
            text = f'{t["text"]} {toks[i + 1]["text"]} {toks[i + 2]["text"]}'
            k, v, d = classify(text)
            t = dict(t, text=text, kind=k, value=v, dec=d, box=[a[0], min(a[1], b[1]), b[2], max(a[3], b[3])])
            i += 2
        out.append(t); i += 1
    return out


def inside(box, region, slack=4):
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return region[0] - slack <= cx <= region[2] + slack and region[1] - slack <= cy <= region[3] + slack


def in_reading_order(toks):
    """The words of one row name: line by line; a line letter or number standing left of all other lines comes first."""
    yc = lambda t: (t["box"][1] + t["box"][3]) / 2
    lines = {}
    for t in toks:
        lines.setdefault(t["line_id"], []).append(t)
    lines = [sorted(ts, key=lambda t: t["box"][0]) for ts in lines.values()]
    first = [ts for ts in lines if len(lines) > 1 and all(ts[-1]["box"][2] <= o[0]["box"][0] for o in lines if o is not ts)]
    lines = [ts for ts in lines if ts not in first]
    rows = []                       # pieces of one printed line, read as lines of their own
    for ts in sorted(lines, key=lambda ts: _median([yc(t) for t in ts])):
        tall = _median([t["box"][3] - t["box"][1] for t in ts])
        if rows and _median([yc(t) for t in ts]) - _median([yc(t) for t in rows[-1]]) < 0.3 * tall:
            rows[-1] = sorted(rows[-1] + ts, key=lambda t: t["box"][0])
        else:
            rows.append(ts)
    return [t for ts in first + rows for t in ts]


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0


# ---------------------------------------------------------------- rebuild
def _split_glued(tok):
    """'(18,665)11,536' -> two tokens (boxes shared out by character count), flagged."""
    t = tok["text"]
    parts = [m for m in re.finditer(rf"\(({NUM})\)|[{DASHES}]?({NUM})", t)]
    if len(parts) < 2 or "".join(m.group(0) for m in parts) != t:
        return [tok]
    x0, y0, x1, y1 = tok["box"]; n = len(t); out = []
    for m in parts:
        k, v, d = classify(m.group(0))
        out.append(dict(tok, text=m.group(0), kind=k, value=v, dec=d, split_glued=True,
                        box=[x0 + (x1 - x0) * m.start() / n, y0, x0 + (x1 - x0) * m.end() / n, y1]))
    return out


def head_rules(gray, box, bottom):
    """[[x0, y, x1]] of the short level lines printed between the headings of a table: the line under a heading shows which
    columns it stands over. Lines as wide as the table say nothing. bottom: where the values begin."""
    import numpy as np
    x0, y0, x1, y1 = int(box[0]), int(box[1]), int(box[2]), int(min(bottom, box[3]))
    part = gray[y0:y1, x0:x1].astype(int)
    if part.shape[0] < 8 or part.shape[1] < 100:
        return []
    ink = part < np.percentile(part, 90, axis=1, keepdims=True) - 50
    ink[1:-1] |= ink[:-2] | ink[2:]              # a line a little askew
    out = []
    for y in range(len(ink)):
        at = np.flatnonzero(np.diff(np.concatenate([[0], ink[y].view(np.int8), [0]])))
        for a, b in zip(at[::2], at[1::2]):
            if b - a < 50 or b - a > 0.9 * (x1 - x0):
                continue
            same = next((r for r in out if y - r[3] <= 2 and min(b, r[2]) > max(a, r[0])), None)
            if same:
                same[0], same[2], same[3] = min(a, same[0]), max(b, same[2]), y
            else:
                out.append([a, y, b, y])
    return [[int(a + x0), int((t + u) / 2 + y0), int(b + x0)] for a, t, b, u in out if u - t <= 8]


def rebuild(table_box, lines, pred_html=None, gray=None):
    """gray: optional upright 150-DPI greyscale page (numpy uint8) for the empty-slot ink probe."""
    tlines = [l for l in lines if inside(l["box"], table_box)]
    toks = []
    tx0, tw = table_box[0], table_box[2] - table_box[0]
    for l in tlines:
        lt = []
        for t in line_tokens(l):
            lt.extend(_split_glued(t) if t["kind"] == "text" else [t])
        # header fragment: a number that directly follows a word in the value area ("Standard 4",
        # "Note 7") belongs to that phrase, not to a data cell. Raw text kept; kind becomes text.
        # Also "Within 1 year", "30 June 2030" (number then word, in the value area) and
        # "Phase 1 results" (number between two words, anywhere).
        lh = (l["box"][3] - l["box"][1]) or 10
        lt = _join_dashes(lt, lh)
        word = lambda t: t is not None and t["kind"] == "text" and re.search(r"[A-Za-z]{2,}", t["text"])
        close = lambda a, b: b["box"][0] - a["box"][2] <= 1.0 * lh
        for i, b in enumerate(lt):
            if b["kind"] not in VALUE_KINDS or b["kind"] == "dash_empty":
                continue
            prev = lt[i - 1] if i > 0 else None
            nxt = lt[i + 1] if i + 1 < len(lt) else None
            after_word = word(prev) and close(prev, b)
            before_word = word(nxt) and close(b, nxt)
            in_value_area = b["box"][0] >= tx0 + 0.3 * tw
            if (after_word and prev["box"][0] >= tx0 + 0.3 * tw) or (before_word and in_value_area) or (after_word and before_word):
                lt[i] = dict(b, kind="text", value=None, header_fragment=True)
        toks.extend(lt)
    for t in toks:  # dash-like glyphs: the raw glyph is kept; note how it was read
        if t["kind"] == "dash_empty" and t["text"] != "-":
            t["glyph_note"] = f"raw glyph {t['text']!r} (U+{ord(t['text'][0]):04X}) read as a standalone dash"
    out = {"n_lines": len(tlines), "n_tokens": len(toks), "flags": [],
           "glued_numbers_split": [t["text"] for t in toks if t.get("split_glued")],
           "header_fragment_numbers": [t["text"] for t in toks if t.get("header_fragment")]}
    if not toks:
        out["flags"].append("no_tokens")
        return out
    h = _median([t["box"][3] - t["box"][1] for t in toks]) or 10
    out["median_token_h"] = h
    yc = lambda t: (t["box"][1] + t["box"][3]) / 2
    xc = lambda t: (t["box"][0] + t["box"][2]) / 2
    # companion values: a bracketed range right next to a range on the same line belongs to the same
    # cell (e.g. "130-135 (160-165)" = value with its full-year equivalent). Keep the raw text of both.
    comp = []
    for t in toks:
        if t["kind"] != "range_bracketed":
            continue
        def ovx(p):
            return min(p["box"][2], t["box"][2]) - max(p["box"][0], t["box"][0])
        left = [p for p in toks if p["kind"] == "range" and p is not t and (
                (abs(yc(p) - yc(t)) <= ROW_TOL * h and 0 <= t["box"][0] - p["box"][2] <= 1.5 * h)      # beside it
                or (0 < yc(t) - yc(p) <= 1.2 * h and t["box"][1] - p["box"][3] <= 0.3 * h              # directly under it
                    and ovx(p) >= 0.5 * min(t["box"][2] - t["box"][0], p["box"][2] - p["box"][0])))]
        if left:
            p = max(left, key=lambda p: p["box"][2])
            p["text"] = p["text"] + " " + t["text"]; p["companion"] = t["text"]  # box kept: columns use the main value
            comp.append(t)
    toks = [t for t in toks if not any(t is c for c in comp)]
    out["companion_values_attached"] = [c["text"] for c in comp]
    vals = [t for t in toks if t["kind"] in VALUE_KINDS]
    anchors = [t for t in vals if t["kind"] != "dash_empty"]
    # 1. value rows (anchored by value tokens)
    vrows = []
    for t in sorted(vals, key=yc):
        if vrows and abs(yc(t) - _median([yc(x) for x in vrows[-1]])) <= ROW_TOL * h:
            vrows[-1].append(t)
        else:
            vrows.append([t])
    filled = [sum(x["kind"] != "dash_empty" for x in r) for r in vrows]
    # body starts at the first row with >= 2 values; a one-value-column table (>= 2 such rows) at its first value row
    need = 2 if any(n >= 2 for n in filled) else (1 if sum(n >= 1 for n in filled) >= 2 else 2)
    first = next((i for i, n in enumerate(filled) if n >= need), None)
    if first is None:
        out["flags"].append("no_body_rows")
        return out
    body_top = min(x["box"][1] for x in vrows[first])
    # 2. columns: right-edge clusters of numeric/range tokens in the body
    body_anchors = sorted((t for t in anchors if t["box"][1] >= body_top - 2), key=lambda t: t["box"][2])
    cl = []
    for t in body_anchors:
        if cl and t["box"][2] - _median([x["box"][2] for x in cl[-1]]) <= COL_TOL * h:
            cl[-1].append(t)
        else:
            cl.append([t])
    cols = [[min(x["box"][0] for x in c), max(x["box"][2] for x in c)] for c in cl]
    # columns printed only as dashes: dash clusters in the body that overlap no value column
    dl = []
    for t in sorted((t for t in vals if t["kind"] == "dash_empty" and t["box"][1] >= body_top - 2), key=xc):
        if any(min(t["box"][2], c[1]) - max(t["box"][0], c[0]) > -0.3 * h for c in cols):
            continue
        if dl and xc(t) - _median([xc(x) for x in dl[-1]]) <= COL_TOL * h:
            dl[-1].append(t)
        else:
            dl.append([t])
    dash_cols = [[min(x["box"][0] for x in c), max(x["box"][2] for x in c)] for c in dl if len(c) >= 2]
    out["dash_only_columns"] = len(dash_cols)
    cols = sorted(cols + dash_cols)
    label_right = cols[0][0]
    def col_of(t):
        ov = [min(t["box"][2], c[1]) - max(t["box"][0], c[0]) for c in cols]
        j = max(range(len(cols)), key=lambda j: ov[j])
        if ov[j] > 0:
            return j
        return min(range(len(cols)), key=lambda j: min(abs(xc(t) - cols[j][0]), abs(xc(t) - cols[j][1])))
    # 3. stacked values: a row within STACK_GAP*h of a fuller row, filling only its empty columns
    body = [r for r in vrows if min(x["box"][1] for x in r) >= body_top - 2]
    rows = [{"own": r, "vals": list(r), "yc": _median([yc(x) for x in r]), "stacked": []} for r in body]
    merged = set()
    dash_row = lambda r: all(x["kind"] == "dash_empty" for x in r["own"])
    for i, r in enumerate(rows):
        if dash_row(r):  # a row printed as dashes is a row of empty cells, never a second line of another row
            continue
        nb = [j for j in (i - 1, i + 1) if 0 <= j < len(rows) and j not in merged and not dash_row(rows[j])
              and len(rows[j]["own"]) > len(r["own"])
              and abs(rows[j]["yc"] - r["yc"]) <= STACK_GAP * h]
        for j in sorted(nb, key=lambda j: -len(rows[j]["own"])):
            taken = {col_of(x) for x in rows[j]["own"]}
            if all(col_of(x) not in taken for x in r["own"]):
                rows[j]["stacked"].extend(r["own"]); merged.add(i); break
    rows = [r for i, r in enumerate(rows) if i not in merged]
    # 4. label lines attach to the nearest value row, else become section (text-only) rows
    labels = [t for t in toks if t["kind"] not in VALUE_KINDS and t["box"][1] >= body_top - h and xc(t) < label_right]
    def attach():
        text_rows = []
        for r in rows:
            r.pop("label_toks", None)
        for t in labels:
            best = min(rows, key=lambda r: abs(r["yc"] - yc(t)))
            if abs(best["yc"] - yc(t)) <= LABEL_ATTACH * h:
                best.setdefault("label_toks", []).append(t)
            elif text_rows and abs(text_rows[-1]["yc"] - yc(t)) <= ROW_TOL * h:
                text_rows[-1]["label_toks"].append(t)
            else:
                text_rows.append({"yc": yc(t), "label_toks": [t], "own": [], "vals": [], "stacked": []})
        return text_rows
    text_rows = attach()
    # a name without values may have a dash drawn in every column that OCR read nothing of: then it is a row
    dashed = [y for y in (_dashes_at(gray, cols, r["yc"], h) for r in text_rows if gray is not None) if y is not None]
    dashed = [y for i, y in enumerate(dashed) if not any(abs(y - o) <= ROW_TOL * h for o in dashed[:i])]      # found from both lines of a name
    if dashed:
        rows += [{"own": [], "vals": [], "yc": y, "stacked": [], "dashed": True} for y in dashed]
        rows.sort(key=lambda r: r["yc"])
        text_rows = attach()
    allrows = sorted(rows + text_rows, key=lambda r: r["yc"])
    # 5. header leaf columns: header words mapped onto the value columns
    # header words -> phrases (same OCR line, gap <= 1 height), so "As stated" / "under Standard 4" map as
    # units. A phrase ending left of the first value column is label-column header text.
    zone = [t for t in toks if t["box"][3] <= body_top + 2]
    phrases = []
    for t in sorted(zone, key=lambda t: (t["line_id"], t["box"][0])):
        q = phrases[-1] if phrases else None
        if q and q["line_id"] == t["line_id"] and t["box"][0] - q["box"][2] <= 1.0 * h:
            q["text"] += " " + t["text"]; q["toks"].append(t)
            q["box"] = [q["box"][0], min(q["box"][1], t["box"][1]), t["box"][2], max(q["box"][3], t["box"][3])]
        else:
            phrases.append({"text": t["text"], "box": list(t["box"]), "line_id": t["line_id"], "toks": [t]})
    label_phr = [q for q in phrases if q["box"][2] <= label_right]
    phrases = [q for q in phrases if q["box"][2] > label_right]
    def map_head():
        col_head = [[] for _ in cols]; spanning, span_cols, orphans = [], [], []
        def hits(t):
            ov = [max(0, min(t["box"][2], c[1]) - max(t["box"][0], c[0])) for c in cols]
            return [j for j, o in enumerate(ov) if o > 0.3 * min(t["box"][2] - t["box"][0], cols[j][1] - cols[j][0])]
        units = []
        for q in phrases:  # a phrase over >= 2 columns is an OCR line run across cells: map its words
            if len(hits(q)) < 2 or len(q["toks"]) < 2:
                units.append(q); continue
            ts = q["toks"]
            for k, t in enumerate(ts):          # a word over no column goes with the word next to it, it is no heading of its own
                near = [(max(a["box"][0], t["box"][0]) - min(a["box"][2], t["box"][2]), hits(a)) for a in ts[max(k - 1, 0):k + 2] if a is not t]
                near = [(gap, j) for gap, j in near if gap <= 0.5 * h and len(j) == 1]
                units.append(dict(t, over=min(near)[1]) if near and not hits(t) else t)
        for t in sorted(units, key=lambda t: (t["box"][1], t["box"][0])):
            hit = t["over"] if "over" in t else hits(t)
            if len(hit) >= 2:
                spanning.append(t["text"]); span_cols.append((t["text"], hit))
            elif len(hit) == 1:
                col_head[hit[0]].append(t["text"])
            else:
                orphans.append(t)
        orph = []
        for t in sorted(orphans, key=lambda t: t["box"][0]):
            if orph and t["box"][0] <= orph[-1][1]:
                orph[-1][1] = max(orph[-1][1], t["box"][2]); orph[-1][2].append(t["text"])
            else:
                orph.append([t["box"][0], t["box"][2], [t["text"]]])
        return col_head, spanning, orph, span_cols
    col_head, spanning, orph, span_cols = map_head()
    # a header with no data under it, lying between value columns, is a column whose cells OCR did not
    # read (often all dashes): give it a slot so the ink probe can look at its cells
    inner = [o for o in orph if cols[0][0] < (o[0] + o[1]) / 2 < cols[-1][1]]
    out["header_only_columns"] = [" ".join(o[2]) for o in inner]
    if inner:
        cols = sorted(cols + [[o[0], o[1]] for o in inner])
        col_head, spanning, orph, span_cols = map_head()
    col_labels = super_header_labels([" ".join(x) for x in col_head], span_cols)
    n_leaf = sum(1 for x in col_head if x) + len(orph)
    out.update({"header_leaf_value_columns": n_leaf, "header_columns_total": n_leaf + 1,
                "column_header_labels": col_labels, "header_spanning_labels": spanning,
                "header_columns_without_data": [" ".join(o[2]) for o in orph],
                "data_columns_without_header": [j for j, x in enumerate(col_head) if not x],
                "label_header": " ".join(q["text"] for q in sorted(label_phr, key=lambda q: (q["box"][1], q["box"][0]))),
                "value_columns_from_x": len(cols), "columns_from_x_total": len(cols) + 1,
                "column_x_ranges": [[round(a), round(b)] for a, b in cols]})
    # 6. readings + cell-count check
    rows_out = []
    for i, r in enumerate(allrows):
        label = " ".join(t["text"] for t in in_reading_order(r["label_toks"] if "label_toks" in r else []))
        by_x = [[] for _ in cols]
        for t in r["vals"]:
            by_x[col_of(t)].append(t)
        for t in r["stacked"]:
            by_x[col_of(t)].append(dict(t, stacked=True))
        def cell(ts):
            if not ts:
                return None
            main = [t for t in ts if not t.get("stacked")]
            return {"raw": " ".join(t["text"] for t in ts), "kinds": [t["kind"] for t in ts],
                    "value": main[0]["value"] if len(main) == 1 else None, "dec": ts[0]["dec"],
                    "stacked": [t["text"] for t in ts if t.get("stacked")],
                    **({"glyph_note": "; ".join(t["glyph_note"] for t in ts if t.get("glyph_note"))}
                       if any(t.get("glyph_note") for t in ts) else {})}
        # empty slots: look at the printed ink (OCR often drops a lone dash). Never invents a value.
        marks = {}
        if gray is not None and (r["vals"] or "dashed" in r):
            for j, c in enumerate(by_x):
                if not c:
                    m = ink_probe(gray, cols, j, r["yc"], h)
                    if m["mark"] != "none":
                        marks[j] = m
        n_cells = len(r["vals"]) + len(marks)
        row = {"row": i, "label": label, "y": round(r["yc"]), "n_value_cells": n_cells,
               "cells_total": n_cells + 1 if n_cells else None,
               "reading_by_x": [cell(c) for c in by_x],
               "collisions_by_x": [j for j, c in enumerate(by_x) if len([t for t in c if not t.get("stacked")]) > 1],
               "unread_marks": {str(j): m for j, m in marks.items()}}
        for j, m in marks.items():
            row["reading_by_x"][j] = {"raw": "", "kinds": [m["mark"]], "value": None, "dec": 0, "stacked": [],
                                      "source": "ink_probe", "ink_box": m["box"]}
        if n_cells and n_cells != n_leaf:
            row["flag"] = "cell_count_mismatch"
            row["expected_cells_total"] = n_leaf + 1
            row["reading_by_order"] = [{"raw": t["text"], "kind": t["kind"], "value": t["value"]}
                                       for t in sorted(r["vals"], key=lambda t: t["box"][0])]
        rows_out.append(row)
    out["rows"] = rows_out
    # informational: OCR lines that ran across >= 2 value cells (word boxes separate them)
    out["multi_value_lines"] = [l["text"] for l in tlines
                                if sum(t["kind"] in VALUE_KINDS - {"dash_empty"} for t in line_tokens(l)) >= 2]
    # merged-number pattern: digits in the value area that do not parse as one value, plus glued splits
    out["unparsed_value_tokens"] = [t["text"] for t in toks if t["kind"] == "text" and re.search(r"\d", t["text"])
                                    and xc(t) >= label_right - 0.5 * h and t["box"][1] >= body_top - 2]
    # confidence: OCR line scores of the tokens that carry the body values
    body_vals = [t for r in rows for t in r["vals"] + r["stacked"] if t["kind"] != "dash_empty"]
    dash_scores = [t["score"] for r in rows for t in r["vals"] + r["stacked"] if t["kind"] == "dash_empty"]
    out["standalone_dash_min_score"] = round(min(dash_scores), 4) if dash_scores else None  # info: no value rides on it
    out["min_line_score"] = round(min((t["score"] for t in body_vals), default=1.0), 4)
    seen = {}
    for t in body_vals:
        if t["score"] < 0.9:
            seen.setdefault(t["line_id"], [t["text"], round(t["score"], 4)])
    out["low_score_value_tokens"] = list(seen.values())[:20]
    out["unread_marks_total"] = sum(1 for r in rows_out for m in r["unread_marks"].values() if m["mark"] == "unread_mark")
    if pred_html:
        g = html_grid(pred_html)
        out["table_model_columns"] = max((len(r) for r in g), default=0)
        out["table_model_rows"] = len(g)
        out["table_model_merged_cells"] = [c for r in g for c in r
                                           if sum(classify(x)[0] in NUMERIC_KINDS | {"range"} for x in c.split()) >= 2]
    out["arithmetic"] = arithmetic(rows_out, col_labels)
    return out


def super_header_labels(col_labels, span_cols):
    """Repeated child labels (each group has "Q1 | Q2 | Total") get the spanning
    headers above them, top first ("GroupA Q1"). Unique labels are left as read.
    span_cols: (text, [column indexes it covers]) in top-to-bottom order."""
    keys = [" ".join((x or "").casefold().split()) for x in col_labels]
    out = list(col_labels)
    for j, lab in enumerate(col_labels):
        if keys[j] and keys.count(keys[j]) > 1:
            sup = [txt for txt, hit in span_cols if j in hit]
            if sup:
                out[j] = " ".join(sup + [lab])
    return out


def _dashes_at(gray, cols, y, h):
    """The height of a row of drawn dashes at this name or within a line of it (the name may have two lines), else None."""
    def drawn(at):
        return [m["box"] for m in (ink_probe(gray, cols, j, at, h) for j in range(len(cols))) if m["mark"] == "dash_mark"]
    for d in (0, 0.5 * h, -0.5 * h):
        for _ in range(2):                           # again at the height that was found: nothing else may stand beside the dashes
            at = drawn(y + d)
            if len(at) < 2 or len(at) < 0.8 * len(cols) or max(b[1] for b in at) - min(b[1] for b in at) > 0.3 * h:
                break
            y, d = _median([(b[1] + b[3]) / 2 for b in at]), 0
        else:
            return y
    return None


def ink_probe(gray, cols, j, yc, h):
    """Ink in an empty cell slot (column j's x-range, row band yc +/- 0.4h), clipped away from the
    neighbouring columns. mark: none | dash_mark (short flat stroke: read as an empty cell, value kept None)
    | unread_mark (other print: something OCR did not read; flagged)."""
    x0 = cols[j][0] - 0.3 * h if j == 0 else max(cols[j][0] - 0.3 * h, (cols[j - 1][1] + cols[j][0]) / 2)
    x1 = cols[j][1] + 0.3 * h if j == len(cols) - 1 else min(cols[j][1] + 0.3 * h, (cols[j][1] + cols[j + 1][0]) / 2)
    y0, y1 = yc - 0.4 * h, yc + 0.4 * h
    H, W = gray.shape[:2]
    a, b, c, d = max(0, int(x0)), min(W, int(x1) + 1), max(0, int(y0)), min(H, int(y1) + 1)
    if b <= a or d <= c:
        return {"mark": "none", "box": None}
    ink = gray[c:d, a:b] < 128
    ink[:, ink.mean(axis=0) > 0.8] = False   # table rules: full-height vertical lines
    ink[ink.mean(axis=1) > 0.9, :] = False   # and full-width horizontal lines
    ys, xs = ink.nonzero()
    if len(xs) < 3:
        return {"mark": "none", "box": None}
    w, hh = int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)
    box = [a + int(xs.min()), c + int(ys.min()), a + int(xs.max()) + 1, c + int(ys.max()) + 1]
    if hh <= 0.3 * h and w >= 0.9 * (b - a):
        return {"mark": "none", "box": box, "note": "rule line"}
    if hh <= 0.3 * h and w <= 1.5 * h:
        return {"mark": "dash_mark", "box": box}
    return {"mark": "unread_mark", "box": box}


# ---------------------------------------------------------------- arithmetic (annotate only)
def _close(total, parts, dec):
    unit = 10 ** (-dec)
    tol = max(1.0, 0.5 * len(parts)) * unit
    s = sum(parts)
    return abs(s - total) <= tol + 1e-9, s


RATIO_HEADER = re.compile(r"%|\bper\s*cent\b|\bpercent(?:age)?\b", re.I)
# A row that breaks down the row above ("Of which: item costs") is part of
# that row, not another addend of the total.
SUB_ROW = re.compile(r"^\W*(?:(?:of\s+which|of\s+whom|including|includes)\b|incl\.)", re.I)


def ratio_columns(rows, col_labels):
    """Columns holding percentages or ratios: their header says so, or every
    printed value in them ends in "%". Such values do not add up (a total
    row's "Change %" is not the sum of the rows' changes), so they are never
    a total or an addend in the arithmetic check."""
    ncol = max([len(r["reading_by_x"]) for r in rows] + [len(col_labels)], default=0)
    out = set()
    for j in range(ncol):
        if j < len(col_labels) and RATIO_HEADER.search(col_labels[j] or ""):
            out.add(j)
            continue
        raws = [(r["reading_by_x"][j]["raw"] or "").strip() for r in rows
                if j < len(r["reading_by_x"]) and r["reading_by_x"][j] and r["reading_by_x"][j]["value"] is not None]
        if raws and all(x.endswith("%") for x in raws):
            out.add(j)
    return out


def arithmetic(rows, col_labels):
    """rows: list of {"label", "reading_by_x": [cell|None]}. Never changes a value.
    Percentage/ratio columns are left out (`ratio_columns`)."""
    ratio = ratio_columns(rows, col_labels)
    vals = [[(c["value"], c["dec"]) if c and c["value"] is not None and j not in ratio else None
             for j, c in enumerate(r["reading_by_x"])] for r in rows]
    has_num = [any(v is not None for v in vr) for vr in vals]
    is_total = [bool(re.search(r"\btotal", r["label"] or "", re.I)) for r in rows]
    is_sub = [bool(SUB_ROW.search(r["label"] or "")) for r in rows]
    ncol = max((len(v) for v in vals), default=0)
    checks = []
    inner = {}  # (row, col) of a total explained by earlier totals -> every total row inside it
    for i in range(len(rows)):
        if not is_total[i]:
            continue
        for j in range(ncol):
            tot = vals[i][j] if j < len(vals[i]) else None
            if tot is None:
                continue
            cands = []
            block, k = [], i - 1
            while k >= 0 and not is_total[k] and has_num[k]:
                if vals[k][j] is not None and not is_sub[k]:
                    block.append((k, vals[k][j]))
                k -= 1
            if len(block) >= 2:
                cands.append(("block", block))
            # earlier totals, newest first; a subtotal already summed into a later
            # total above this row is inside it and is not counted again
            prev, skip = [], set()
            for k in range(i - 1, -1, -1):
                if is_total[k] and vals[k][j] is not None and k not in skip:
                    prev.append((k, vals[k][j]))
                    skip |= inner[(k, j)] if (k, j) in inner else set()
            for n in (2, 3):
                if len(prev) >= n:
                    cands.append((f"prev{n}_totals", prev[:n]))
            if not cands:
                continue
            res = []
            for name, parts in cands:
                dec = max([tot[1]] + [p[1][1] for p in parts])
                ok, s = _close(tot[0], [p[1][0] for p in parts], dec)
                res.append((name, ok, s, parts))
            good = next((x for x in res if x[1]), None)
            best = good or min(res, key=lambda x: abs(x[2] - tot[0]))
            if good and good[0].startswith("prev"):
                inner[(i, j)] = set()
                for k, _ in good[3]:
                    inner[(i, j)] |= {k} | (inner[(k, j)] if (k, j) in inner else set())
            checks.append({"dir": "row", "row": i, "col": j, "label": rows[i]["label"][:60], "total": tot[0],
                           "sum": round(best[2], 6), "method": best[0], "pass": bool(good),
                           "addend_cells": [[k, j] for k, _ in best[3]]})
    tcols = [j for j, l in enumerate(col_labels) if re.search(r"\btotal", l or "", re.I)]
    notecols = {j for j, l in enumerate(col_labels) if re.search(r"\bnotes?\b", l or "", re.I)}
    for j in tcols:
        start = max([t for t in tcols if t < j], default=-1) + 1
        for i in range(len(rows)):
            tot = vals[i][j] if j < len(vals[i]) else None
            if tot is None:
                continue
            pc = [c for c in range(start, j) if c not in notecols and c not in tcols and vals[i][c] is not None]
            if len(pc) < 2:
                continue
            dec = max([tot[1]] + [vals[i][c][1] for c in pc])
            ok, s = _close(tot[0], [vals[i][c][0] for c in pc], dec)
            checks.append({"dir": "col", "row": i, "col": j, "label": rows[i]["label"][:60], "total": tot[0],
                           "sum": round(s, 6), "method": "row_across", "pass": bool(ok),
                           "addend_cells": [[i, c] for c in pc]})
    for c in checks:
        peers = [d for d in checks if d is not c and d["dir"] == c["dir"]
                 and (d["row"] == c["row"] if c["dir"] == "row" else d["col"] == c["col"])]
        c["structure_confirmed"] = c["pass"] or any(d["pass"] and d["method"] == c["method"] and d["total"] != 0 for d in peers)
        c["status"] = "PASS" if c["pass"] else ("FAIL" if c["structure_confirmed"] else "UNKNOWN_STRUCTURE")
        if c["status"] == "FAIL":
            c["annotation"] = {"printed_total": c["total"], "sum_of_addends": c["sum"],
                               "candidate_total": c["sum"], "note": "annotation only; printed values unchanged"}
    counted = [c for c in checks if c["status"] != "UNKNOWN_STRUCTURE"]
    unknown = len(checks) - len(counted)
    status = ("NOT_CHECKABLE" if not counted else "FAIL" if not all(c["pass"] for c in counted)
              else "PARTIAL" if unknown else "PASS")  # PARTIAL: counted checks pass, some structure unknown
    return {"status": status, "n_counted": len(counted), "n_pass": sum(c["pass"] for c in counted),
            "n_unknown_structure": len(checks) - len(counted), "checks": checks,
            "ratio_columns_skipped": sorted(ratio)}


# ---------------------------------------------------------------- grids (stage-1 HTML, stage-2 OTSL)
def html_grid(text):
    g = []
    for r in re.findall(r"<tr.*?</tr>", text or "", flags=re.S | re.I):
        row = []
        for m in re.finditer(r"<t([dh])([^>]*)>(.*?)</t\1>", r, flags=re.S | re.I):
            txt = _html.unescape(re.sub(r"</?[a-z][^>]*>", " ", m.group(3), flags=re.I)).strip()
            span = re.search(r'colspan\s*=\s*"?(\d+)', m.group(2))
            row.append(txt); row.extend([""] * ((int(span.group(1)) if span else 1) - 1))
        g.append(row)
    return g


def otsl_grid(text):
    blocks = re.findall(r"<otsl>(.*?)(?:</otsl>|$)", text or "", flags=re.S)
    if not blocks and re.search(r"<(?:fcel|ecel|ched)>.*<nl>", text or "", flags=re.S):
        blocks = [text]
    grids = []
    for t in blocks:
        t = re.sub(r"<loc_\d+>", "", t)
        g, row = [], []
        for m in re.finditer(r"<(fcel|ecel|lcel|ucel|xcel|ched|rhed|srow|nl)>((?:(?!</?[a-z_]+>).)*)", t, flags=re.S):      # "<5%" is text, no tag
            tag, txt = m.group(1), m.group(2).strip()
            if tag == "nl":
                if row: g.append(row)
                row = []
            else:
                row.append(txt if tag in ("fcel", "ched", "rhed", "srow") else "")
        if row: g.append(row)
        grids.append(g)
    return grids


def grid_reading(g):
    """A stage-2 grid as rows of classified cells (first column = label). Cell text with
    several space-separated tokens keeps every token."""
    rows = []
    for i, r in enumerate(g):
        label = r[0] if r else ""
        cells = []
        for c in r[1:]:
            toks = c.split()
            ks = [classify(x) for x in toks]
            single = len(toks) == 1
            cells.append({"raw": c, "kinds": [k for k, _, _ in ks], "value": ks[0][1] if single and ks else None,
                          "dec": ks[0][2] if single and ks else 0} if c.strip() else None)
        rows.append({"row": i, "label": label, "reading_by_x": cells})
    return rows


def grid_header_labels(rows):
    """Stage-2 header: the leading grid rows whose filled cells are all words or
    periods (no values). Returns (number of header rows, one label per value
    column). An empty cell right of a filled one in a header row that does not
    fill every column is the spanned part of that cell, so a group label is
    carried over its children ("GroupA Q1", "GroupA Q2")."""
    width = max((len(r["reading_by_x"]) for r in rows), default=0)
    head_n = 0
    for r in rows:
        cells = [c for c in r["reading_by_x"] if c is not None]
        if not cells or any(all(k in VALUE_KINDS for k in c["kinds"]) for c in cells):    # "Level 1" is a name
            break
        head_n += 1
    if head_n == len(rows):       # nothing but text: no header/body split to make
        head_n = 0
    filled = [[j for j, c in enumerate(r["reading_by_x"]) if c is not None] for r in rows]
    if head_n > 1 and len(filled[head_n - 1]) == 1 and filled[head_n - 1] in filled[head_n:]:
        head_n -= 1                # one lone text, as further down again: the first section title, not a heading
    labels = [""] * width
    head = [list(r["reading_by_x"]) + [None] * (width - len(r["reading_by_x"])) for r in rows[:head_n]]
    body_w = max((j + 1 for r in rows[head_n:] for j, c in enumerate(r["reading_by_x"]) if c is not None), default=0)
    if head and body_w:
        head = fit_header_to_body(head, body_w)
    starts = set()                    # columns where a row above starts a cell
    for cells in head:
        spans = sum(1 for c in cells if c is not None) < len(cells)
        left = None
        for j, c in enumerate(cells):
            if c is None and j in starts:
                left = None               # a span never crosses a group boundary above
            text = c["raw"] if c is not None else (left if spans else None)
            if text:
                labels[j] = (labels[j] + " " + text).strip()
            left = text if c is not None else left
        starts |= {j for j, c in enumerate(cells) if c is not None}
    return head_n, labels


def fit_header_to_body(head, body_w):
    """Header rows (equal-length cell lists, None = empty) wider than every body row
    carry phantom columns: a column whose every header cell is empty or repeats its left
    neighbour's text (a group span read too wide, a leaf label read twice) cannot be told
    from the column before it, so the leftmost such column is removed until the header
    fits, moving later group labels back over their data; columns no body row fills are cut.
    Same rule as ticketgate.adapters._fit_header_to_body (separate venv, no shared import)."""
    def txt(c):
        return " ".join(c["raw"].casefold().split()) if c is not None and c["raw"] else None
    head = [list(r) for r in head]
    while len(head[0]) > body_w:
        j = next((j for j in range(1, len(head[0]))
                  if all(txt(r[j]) is None or txt(r[j]) == txt(r[j - 1]) for r in head)), None)
        if j is None:
            break
        for r in head:
            del r[j]
    return [r[:body_w] for r in head]


def numeric_multiset(rows):
    out = []
    for r in rows:
        for c in r["reading_by_x"]:
            if c:
                for x in c["raw"].split():
                    k, v, _ = classify(x)
                    if k in NUMERIC_KINDS:
                        out.append(f"{k}:{x}")
    return out


# ---------------------------------------------------------------- unit + escalation
UNIT_RX = re.compile(r"\(fm\)|£\s*['’]\s*m\b|£\s*['’]?\s*[0o]{3}['’]?s?|£\s*thousands?|£\s*m(?:illion)?\b|£\s*bn|£\s*billion", re.I)


def unit_lines(lines, box):
    """[(source, text)] of the lines in a table that say nothing but its unit ("In £ bn"), when they all say the same: a table
    printed inside a box of text has its heading in the middle of that box. One with values above it, or printed sideways, is
    the unit of some rows only."""
    here = [l for l in lines if inside(l["box"], box)]
    first = min((l["box"][1] for l in here if classify(l["text"])[0] in NUMERIC_KINDS), default=box[3])
    said = [l["text"].strip() for l in here if "sideways" not in l and l["box"][1] < first + 5 and
            re.fullmatch(rf"(?:(?:all )?(?:figures|amounts|values) )?(?:are )?(?:in )?\(?(?:{UNIT_RX.pattern})\)?", l["text"].strip(), re.I)]
    return [("unit_line", said[0])] if said and len({find_unit([("", t)])["unit"] for t in said}) == 1 else []


def find_unit(texts):
    for src, t in texts:
        m = UNIT_RX.search(t or "")
        if m:
            raw = re.sub(r"[oO](?=[0oO]*['’]?s?$)", "0", m.group(0)) if re.search(r"[0oO]{3}['’]?s?$", m.group(0)) else m.group(0)
            raw = "(£m)" if raw.lower() == "(fm)" else raw           # misread signs: "£o00", "(fm)"; the words as read stay in "text"
            norm = ("£000" if re.search(r"0{3}|thousand", raw, re.I) else
                    "£m" if re.search(r"m", raw, re.I) and not re.search(r"bn|billion", raw, re.I) else "£bn")
            return {"unit": norm, "raw": raw, "source": src, "text": t[:160]}
    return {"unit": None, "raw": None, "source": None, "text": None}


def escalation(tb, low_conf):
    rules = []
    def rule(name, hit, detail):
        rules.append({"rule": name, "triggered": bool(hit), "detail": detail})
    if "rows" not in tb:
        rule("structure_unreadable", True, tb.get("flags"))
    else:
        bad = [r for r in tb["rows"] if r.get("flag") == "cell_count_mismatch"]
        rule("cell_count_mismatch", bad, [f"row {r['row']} '{r['label'][:40]}': {r['cells_total']} cells vs header {r['expected_cells_total']}" for r in bad])
        hdr = tb["header_columns_total"]
        tm = tb.get("table_model_columns")
        mism = []
        if tm is not None and tm != hdr:
            mism.append(f"header {hdr} vs table model {tm}")
        if tb["columns_from_x_total"] != hdr:
            mism.append(f"header {hdr} vs word-box x-columns {tb['columns_from_x_total']}")
        rule("column_count_mismatch", mism, mism)
        rule("arithmetic_fail", tb["arithmetic"]["status"] == "FAIL",
             f"{tb['arithmetic']['status']} {tb['arithmetic']['n_pass']}/{tb['arithmetic']['n_counted']}")
        um = tb.get("unread_marks_total", 0)
        rule("low_confidence", tb["min_line_score"] < low_conf or um,
             f"min value-line OCR score {tb['min_line_score']}; printed marks in empty slots not read by OCR: {um}")
        mp = tb["glued_numbers_split"] + tb["unparsed_value_tokens"]
        rule("merged_number_pattern", mp, mp[:8])
        # Nested headers ("Group" over A / B / Total): word positions
        # alone cannot say which leaf columns a group header covers, so such a
        # table goes to the structure reader (stage 2) instead of being guessed.
        labs = [" ".join(x.casefold().split()) for x in tb["column_header_labels"] if x and x.strip()]
        dup = sorted({x for x in labs if labs.count(x) > 1})
        span = tb["header_spanning_labels"] if "header_spanning_labels" in tb else []
        rule("header_hierarchy", span or dup, {"spanning": span[:6], "repeated_column_labels": dup[:6]})
    hit = [r["rule"] for r in rules if r["triggered"]]
    # every table is read twice: the rules above see broken counts, not a heading or a name that was read wrongly
    return {"stage2": True, "rules": rules, "triggered": hit,
            "decision": ("escalate: " + ", ".join(hit)) if hit else "stage 1 rules passed, read again to compare"}


def values_in_headings(labels):
    """Column names that hold values: the first rows were taken for the heading. A plain number can be part of a name."""
    def value(w):
        k = classify(w)[0]
        return k in VALUE_KINDS and (k not in ("number", "dash_empty") or "," in w)
    return [x for x in labels if x and any(value(w) for w in x.split())]



def grid_row_check(rows, header_leaf):
    """Stage-2 grid rows: a body row (>= 2 value cells) whose value-cell count (numbers, ranges,
    dashes; label-like text cells such as a line letter or name are not counted) differs from the
    stage-1 header's leaf value-column count is flagged; nothing is moved or dropped.
    Empty grid cells (<ecel>) are empty value slots: a sparse row is flagged only
    when its values plus empty slots cannot fill the header's columns."""
    out = []
    for r in rows:
        cells = r["reading_by_x"]
        nval = sum(1 for c in cells if c and all(k in VALUE_KINDS for k in c["kinds"]))
        slots = nval + sum(1 for c in cells if c is None)
        if nval >= 2 and (nval > header_leaf or slots < header_leaf):
            out.append({"row": r["row"], "label": r["label"], "filled_cells": nval, "header_leaf_columns": header_leaf,
                        "flag": "cell_count_mismatch", "cells": [c["raw"] if c else "" for c in cells]})
    return out
