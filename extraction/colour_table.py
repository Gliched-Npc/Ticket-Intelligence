"""A table whose cells hold a text and whose colour carries a meaning, with the colour key on the page (geometry only,
see visual_read). Each cell comes out with its row, its heading, its text and the meaning of its colour. A heading or
a row name that is not certain is said to be unclear, and a table whose rows or columns are not certain is not read."""
import cv2
import numpy as np
import figure_values as F
import shape_text as S
import visual_read as V

NEXT = 0.6            # lines of one text stand closer than this part of their height (as in figure_values)


def _mid(b, axis):
    return (b[axis] + b[axis + 2]) / 2


def _box(s):
    return [s["x0"], s["y0"], s["x1"], s["y1"]]


def swatches(img, bs, ps):
    """The small filled squares and discs of a key, with the boxes found already: from half the height of a line of text
    on (find_boxes leaves out what is smaller than a cell), up to three times wider than high."""
    soft = cv2.medianBlur(img, 3)                    # the noise of a scan breaks up so small an area
    ground = np.median(img.reshape(-1, 3), axis=0)
    g = cv2.morphologyEx(img, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).max(axis=2)
    unit = float(np.median([F._h(p) for p in ps]))
    out = []
    # what stands out from the page, twice as far as two readings of one colour can differ; then, on a shaded ground, even areas
    for mask in (np.abs(soft - ground).max(axis=2) > 2 * V.SAME, g < V.EDGE):
        _, lab, st, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=4)
        w, h, n = st[:, 2], st[:, 3], st[:, 4]
        # a disc fills 0.79 of its square, a small one less (its rim is lost); a triangle or diamond fills half
        for i in np.flatnonzero((h >= unit / 2 - 2) & (h <= 3 * unit) & (w >= h - 3) & (w <= 3 * h) & (n >= 0.6 * w * h)):
            x, y, a, b = (int(v) for v in st[i][:4])
            s = {"x0": x, "y0": y, "x1": x + a, "y1": y + b, "text": "",
                 "rgb": tuple(int(v) for v in np.median(img[y:y + b, x:x + a][lab[y:y + b, x:x + a] == i], axis=0))}
            if i and not any(min(o["x1"], x + a) > max(o["x0"], x) and min(o["y1"], y + b) > max(o["y0"], y) and V._area(o) <= 3 * V._area(s) for o in bs + out) \
                    and not any(min(p["box"][2], x + a) - max(p["box"][0], x) > a / 2 and min(p["box"][3], y + b) - max(p["box"][1], y) > b / 2 for p in ps):
                out.append(s)                        # not a letter or the hole of one
    return out


def _key(img, shapes, ps):
    """[(colour, meaning, box)]: swatches of one size in one row or column, each with its own colour and its own words
    right beside it; else coloured labels that hold their meaning. None when there is no such group, or two of them."""
    def groups(cands):
        out = []
        for axis in (0, 1):
            left = list(range(len(cands)))
            while left:
                a = cands[left[0]][2]
                g = [k for k in left if abs(cands[k][2][axis] - a[axis]) <= 6 and abs(cands[k][2][axis + 2] - a[axis + 2]) <= 6
                     and (axis or abs(cands[k][2][3] - cands[k][2][1] - a[3] + a[1]) <= 6)]
                left = [k for k in left if k not in g]
                g = [cands[k] for k in g]
                if len(g) > 1 and sum(V._coloured(c) for c, *_ in g) > 1:
                    out.append(g)
        return out
    beside, chips = [], []
    for s in shapes:
        inside = [p for p in ps if s["x0"] <= _mid(p["box"], 0) <= s["x1"] and s["y0"] <= _mid(p["box"], 1) <= s["y1"]]
        words = " ".join(p["text"] for p in inside)
        if inside:
            if V._coloured(s["rgb"]) and sum(ch.isalpha() for ch in words) >= 3 and not any(ch.isdigit() for ch in words):
                chips.append((s["rgb"], words, _box(s)))
            continue
        right = [p for p in ps if -8 <= p["box"][0] - s["x1"] < max(s["x1"] - s["x0"], 40) and V._overlap(s["y0"], s["y1"], p["box"][1], p["box"][3])]
        if right:
            p = min(right, key=lambda p: p["box"][0])
            if sum(ch.isalpha() for ch in p["text"]) >= 3:
                beside.append((s["rgb"], p, _box(s)))
    first = [p for _, p, _ in beside]
    said = []
    for rgb, p, box in beside:                       # a meaning can go on under its first line
        text, last = p["text"], p["box"]
        for q in sorted(ps, key=lambda q: q["box"][1]):
            if not any(q is f for f in first) and abs(q["box"][0] - p["box"][0]) <= NEXT * F._h(p) and 0 < q["box"][3] - last[3] \
                    and q["box"][1] - last[3] <= NEXT * F._h(p) and not any(s["x0"] <= _mid(q["box"], 0) <= s["x1"] and s["y0"] <= _mid(q["box"], 1) <= s["y1"] for s in shapes):
                here, under = S.colour_at(img, [box[0], q["box"][1], box[2], q["box"][3]]), S.colour_at(img, [box[0], box[3] + 2, box[2], box[3] + 5])
                if here and under and not V._near(here, under):       # None: beyond the edge of the page
                    return None                      # another swatch stands beside this line, one that was not found
                text, last = text + " " + q["text"], q["box"]
        said.append((rgb, text, box))
    for cands in (said, chips):
        gs = [g for g in groups(cands) if all(a is b or not V._near(a[0], b[0]) and a[1] != b[1] for a in g for b in g)]
        if gs:
            return gs[0] if len(gs) == 1 else None
    return None


def _merge(spans):
    """Intervals that overlap, as one each."""
    out = []
    for a, b in sorted(spans):
        if out and a < out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _bands(cells):
    """The rows: the heights of the cells that hold no smaller row. None when a cell lies across two of them."""
    spans = []
    for c in cells:
        a = c["box"]
        if not any(abs(a[1] - s[0]) <= 6 and abs(a[3] - s[1]) <= 6 for s in spans):
            spans.append((a[1], a[3]))
    spans = [s for s in spans if sum(o is not s and o[0] >= s[0] - 6 and o[1] <= s[1] + 6 for o in spans) < 2]
    spans.sort()
    return spans if all(a[1] <= b[0] + 6 for a, b in zip(spans, spans[1:])) else None


def _rows(rows, ps, cols, first):
    """The rows with a coloured cell and the rows between, below and above them that have none: a text in at least half
    of the columns and one left of them, no farther away than the other rows are from each other."""
    def at(a, b):
        """The texts of the columns between two heights, as lines [top, bottom, texts]."""
        mine = [p for p in ps if a < _mid(p["box"], 1) < b and any(x <= _mid(p["box"], 0) <= z for x, z in cols)]
        return [[y0, y1, [p for p in mine if y0 <= _mid(p["box"], 1) <= y1]] for y0, y1 in _merge([(p["box"][1], p["box"][3]) for p in mine])]

    def full(l):
        return 2 * sum(any(x <= _mid(p["box"], 0) <= z for p in l[2]) for x, z in cols) >= len(cols)

    def row(l):
        return full(l) and any(p["box"][2] <= first + 6 and l[0] - NEXT * (l[1] - l[0]) <= _mid(p["box"], 1) <= l[1] + NEXT * (l[1] - l[0]) for p in ps)
    step = 1.5 * max(sum(b) / 2 - sum(a) / 2 for a, b in zip(rows, rows[1:]))
    out = list(rows)
    for a, b in zip(rows, rows[1:]):
        out += [(l[0], l[1]) for l in at(a[1], b[0]) if row(l)]
    for l in at(rows[-1][1], 1e6):
        if l[0] + l[1] - sum(max(out)) > 2 * step or not row(l):
            break
        out.append((l[0], l[1]))
    up = at(-1, rows[0][0])[::-1]
    for l, above in zip(up, up[1:]):                 # values under a line of headings are a row, not a part of the heading
        plain = sum(F._is_value(p["text"]) or sum(ch.isalpha() for ch in p["text"]) < 3 and not any(ch.isdigit() for ch in p["text"]) for p in l[2])
        if sum(min(out)) - l[0] - l[1] > 2 * step or not row(l) or 2 * plain <= len(l[2]) or not full(above):
            break
        out.append((l[0], l[1]))
    return sorted(out)


def _lines(ps):
    """Texts of one cell in reading order."""
    rows = []
    for p in sorted(ps, key=lambda p: _mid(p["box"], 1)):
        if rows and V._overlap(p["box"][1], p["box"][3], rows[-1][0]["box"][1], rows[-1][0]["box"][3]):
            rows[-1].append(p)
        else:
            rows.append([p])
    return " ".join(p["text"] for r in rows for p in sorted(r, key=lambda p: p["box"][0]))


def table(img, bs, lines):
    ps = F._pieces(lines, bs, signs=True)
    if not ps:
        return None
    shapes = [dict(b, round=False) for b in bs] + [s for s in F._shapes(img, [], ps)
                                                 if not any(V._holds(b, s) and V._near(b["rgb"], s["rgb"]) for b in bs)]
    key = _key(img, shapes + swatches(img, shapes, ps), ps)
    if not key:
        return None
    unit = float(np.median([F._h(p) for p in ps]))
    ground = S.colour_at(img, [0, 0, img.shape[1], img.shape[0]])

    def means(rgb):
        """The meaning of a colour: the nearest one of the key, within the noise of a scan, when every other is twice as far."""
        if rgb is None:
            return []
        d = sorted((max(abs(a - b) for a, b in zip(k[0], rgb)), k[1]) for k in key)
        return [d[0][1]] if d[0][0] <= 2 * V.SAME and d[1][0] >= 2 * d[0][0] else []
    keyed = [k[2] for k in key]
    cells = [dict(box=_box(s), hit=means(s["rgb"]), ps=[p for p in ps if s["x0"] <= _mid(p["box"], 0) <= s["x1"] and s["y0"] <= _mid(p["box"], 1) <= s["y1"]])
             for s in shapes if means(s["rgb"]) and _box(s) not in keyed]
    got = _grid(img, bs, ps, key, means, ground, cells)
    if got is None:                                  # neighbours of one colour with no line between them: the texts are the cells
        cells = [dict(box=p["box"], hit=means(S.colour_at(img, p["box"])), ps=[p]) for p in ps
                 if not any(V._overlap(k[1], k[3], p["box"][1], p["box"][3]) and k[0] - 4 <= _mid(p["box"], 0) <= k[2] + 4 for k in keyed)]
        cells = [c for c in cells if c["hit"]]
        tops = _merge([(c["box"][1], c["box"][3]) for c in cells])
        # the lines of one text follow each other in up to about 1.4 times the height of a line: closer than 1.5, no rows
        if all(sum(b) - sum(a) >= 3 * unit for a, b in zip(tops, tops[1:])):
            for c in cells:                          # one height for all cells of a row
                c["box"] = [c["box"][0], *next([a, c["box"][2], b] for a, b in tops if a <= _mid(c["box"], 1) <= b)]
            got = _grid(img, bs, ps, key, means, ground, cells)
    return got


def _grid(img, bs, ps, key, means, ground, cells):
    keyed = [k[2] for k in key]
    unit = float(np.median([F._h(p) for p in ps]))
    if len(cells) < 4 or 2 * sum(bool(c["ps"]) for c in cells) < len(cells) or any(len(c["hit"]) != 1 for c in cells):
        return None                                  # cells without a text are colour_matrix's
    body = [f(c["box"][q] for c in cells) for q, f in enumerate((min, min, max, max))]
    kb = [f(b[q] for b in keyed) for q, f in enumerate((min, min, max, max))]
    if not any(p[a] >= q[a + 2] - 4 for a in (0, 1) for p, q in ((kb, body), (body, kb))):
        return None                                  # the key stands apart from the cells it explains
    rows = _bands(cells)
    cols = _merge([(p["box"][0], p["box"][2]) for c in cells for p in c["ps"]])
    if rows is None or len(rows) < 2 or len(cols) < 2:
        return None
    rows = _rows(rows, ps, cols, min(cols[0][0], body[0]))
    # two rows of one colour without a line between them look like one high cell: texts on two heights in every column
    low = min(b - a for a, b in rows)
    for a, b in list(rows):
        if b - a > 1.6 * low:                        # a row for two lines of text is up to about half higher
            tall = [[p for p in ps if x0 <= _mid(p["box"], 0) <= x1 and a <= _mid(p["box"], 1) <= b] for x0, x1 in cols]
            if all(len(t) > 1 for t in tall):
                return None
    edge = [rows[0][0] - max(unit / 2, (rows[1][0] - rows[0][1]) / 2)] + [(a[1] + b[0]) / 2 for a, b in zip(rows, rows[1:])] \
        + [rows[-1][1] + max(unit / 2, (rows[-1][0] - rows[-2][1]) / 2)]

    def row_of(p):
        return next((i for i in range(len(rows)) if edge[i] <= _mid(p["box"], 1) < edge[i + 1]), None)
    inner = [p for p in ps if row_of(p) is not None]
    # headings: the texts right above the first row, down to the first gap, one over each column
    up, title, top = [], [], edge[0]
    over = [p for p in ps if p["box"][3] <= rows[0][0] + 4 and p["box"][0] < body[2]]
    for p in sorted(over, key=lambda p: -p["box"][3]):
        if top - p["box"][3] > 1.5 * unit:
            break
        (up if p["box"][2] > min(cols[0][0], body[0]) else title).append(p)      # left of the columns: a title of the rows or names
        top = min(top, p["box"][1])
    # columns without a key colour count where they have a heading of their own
    more = [s for s in _merge([(p["box"][0], p["box"][2]) for p in inner]) if not any(s[0] < c[1] and s[1] > c[0] for c in cols)]
    more = [s for s in more if s[0] > cols[0][0] and any(s[0] < p["box"][2] and s[1] > p["box"][0] for p in up)]
    cols = sorted(cols + more)
    wide = [[min([c["box"][0] for c in cells if c["box"][0] <= (x0 + x1) / 2 <= c["box"][2]] + [x0]),
             max([c["box"][2] for c in cells if c["box"][0] <= (x0 + x1) / 2 <= c["box"][2]] + [x1])] for x0, x1 in cols]
    if any(a[1] > b[0] + 6 for a, b in zip(wide, wide[1:])):
        return None                                  # a cell across two columns
    heads = [[] for _ in cols]
    for p in up:
        at = [k for k, (x0, x1) in enumerate(wide) if min(x1, p["box"][2]) - max(x0, p["box"][0]) > 0.25 * min(x1 - x0, p["box"][2] - p["box"][0])]
        if len(at) == 1:
            heads[at[0]].append(p)
    if sum(bool(h) for h in heads) < 2 or 4 * sum(bool(h) for h in heads) < 3 * len(heads):
        return None                                  # bars or tiles beside each other are no table
    said = [_lines(h) for h in heads]
    group = any(sum(min(x1, p["box"][2]) - max(x0, p["box"][0]) > 0.25 * (x1 - x0) for x0, x1 in wide) > 1 for p in up)
    name = [f"column {k + 1} from the left (heading not read)" if not h else
            f"{h} (column {k + 1} from the left)" if group or said.count(h) > 1 else h for k, h in enumerate(said)]
    # names: columns of words left of the first column that have a text in every row; a drawn cell can stand for several rows
    first = min(wide[0][0], body[0])
    left = [p for p in inner if p["box"][2] <= first + 6]
    boxes = [b for b in bs if b["x1"] <= first + 6]
    names, loose, unclear = [[] for _ in rows], [p["text"] for p in title[::-1]], set()
    for x0, x1 in _merge([(p["box"][0], p["box"][2]) for p in left]):
        part = [p for p in left if x0 <= _mid(p["box"], 0) <= x1]
        given = [[] for _ in rows]
        for p in part:
            own = [b for b in boxes if b["x0"] <= _mid(p["box"], 0) <= b["x1"] and b["y0"] <= _mid(p["box"], 1) <= b["y1"]]
            b = min(own, key=V._area) if own else None
            at = [i for i, (a, z) in enumerate(rows) if b and b["y0"] <= (a + z) / 2 <= b["y1"]]
            for i in at if 0 < len(at) < len(rows) else [row_of(p)]:
                given[i].append(p)
        if not all(given):
            loose += [p["text"] for p in part]       # it stands for more than one row, or is a heading between them
            unclear |= {i for i, g in enumerate(given) if g}
            continue
        for i, g in enumerate(given):
            if not any(p in g for k, o in enumerate(given) if k != i for p in o):
                a = [f(p["box"][q] for p in g) for q, f in ((1, min), (3, max))]
                mid = [_mid(p["box"], 1) for p in inner if row_of(p) == i and any(x <= _mid(p["box"], 0) <= z for x, z in cols)] or [sum(rows[i]) / 2]
                # one name of a row is centred on its values or starts beside them; else a line of it belongs elsewhere
                if min(abs((a[0] + a[1]) / 2 - sum(rows[i]) / 2), *(abs(_mid(g0["box"], 1) - m) for m in mid for g0 in [min(g, key=lambda p: p["box"][1])])) > 0.6 * unit \
                        or any(q["box"][1] - p["box"][3] > NEXT * unit for p, q in zip(sorted(g, key=lambda p: p["box"][1]), sorted(g, key=lambda p: p["box"][1])[1:])):
                    unclear.add(i)
            names[i].append(_lines(g))
    if not all(names):
        return None
    out = []
    for i, (a, z) in enumerate(rows):
        got = []
        for k, (x0, x1) in enumerate(wide):
            mine = [p for p in inner if row_of(p) == i and x0 <= _mid(p["box"], 0) <= x1]
            c = [c for c in cells if min(c["box"][2], x1) - max(c["box"][0], x0) > 0.5 * (x1 - x0) and c["box"][1] <= (a + z) / 2 <= c["box"][3]]
            if len(c) > 1:
                return None
            rgb = S.colour_at(img, mine[0]["box"] if mine else [(x0 + x1) / 2 - 4, (a + z) / 2 - 4, (x0 + x1) / 2 + 4, (a + z) / 2 + 4])
            hit = c[0]["hit"] if c else means(rgb) if rgb else []
            meaning = hit[0] if len(hit) == 1 else "no colour" if rgb is None or V._near(rgb, ground) else "a colour not found in the key"
            got.append([name[k], _lines(mine), meaning])
        out.append({"row": names[i], "cells": got, "unclear": i in unclear})
    if len({tuple(r["row"]) for r in out}) < len(out):
        for i, r in enumerate(out):                  # nothing but the place tells two rows of one name apart
            r["row"] = r["row"] + [f"row {i + 1} from the top"]
    return {"key": [{"colour": V.colour_name(c), "meaning": t} for c, t, _ in key], "rows": out, "loose": loose,
            "above": [p["text"] for p in sorted(up, key=lambda p: (p["box"][1], p["box"][0])) if not any(p is q for h in heads for q in h)],
            "bbox": [float(f([v] + [p["box"][q] for p in inner + up])) for q, (f, v) in enumerate(zip((min, min, max, max), body))]}
