"""The second reader's grid held against the printed numbers. The reader names rows and columns well but can write a row
one column to the left when a cell is empty, and stage 1's own column count is no judge of it: stage 1 may be the wrong one.
Each value is looked up on its printed line; the column it stands in is where most rows have that column's values.

place(rows, lines) -> {"rows", "moved", "wrong", "located", "added"}: rows with values put back under their own column, the
rows that were changed, those whose values stand under other columns and could not be put back, the share of values found,
the numbers it left out in a column it has ("filled"), and the headings the reader left out although the same heading stands again in that line ("Level 1 | Level 2 | Level 1 | Level 2").
A row found on the page gets its height there ("y"). With the page image, open cells between two found numbers become dashes
when as many dashes are drawn there as cells are open ("dashes"), and are known to be blank when nothing is drawn (row["blank"]).
"""
import re
import statistics
import unicodedata

import tables_rebuild as T


def _norm(s):
    s = "".join(s.split()).lower().rstrip("%").lstrip("£")
    return "".join("-" if c in T.DASHES else c for c in s)


def _parts(t):
    """A token OCR read as one although a space stands in it ("- (171,930)"): its numbers, boxes shared out by letters."""
    x0, y0, x1, y1 = t["box"]
    one = (x1 - x0) / max(1, len(t["text"]))
    out = []
    for m in re.finditer(r"\S+", t["text"]):
        k, v, d = T.classify(m.group())
        out.append(dict(t, text=m.group(), kind=k, value=v, dec=d, box=[x0 + one * m.start(), y0, x0 + one * m.end(), y1]))
    return [q for p in out for q in (T._split_glued(p) if p["kind"] == "text" else [p])]


def _printed(lines):
    """The number tokens of the region as printed lines, top to bottom, each left to right."""
    def values(l):
        """A number with words after it is part of a name: "between 2 and 3 years"."""
        ts = T.line_tokens(l)
        last = max((n for n, t in enumerate(ts) if re.search(r"[^\W\d_]{2}", t["text"])), default=-1)
        return ts[last + 1:]
    toks = [q for l in lines for t in values(l) for q in _parts(t)
            if q["kind"] in T.VALUE_KINDS - {"dash_empty"}]       # OCR misses many dashes: they say nothing about places
    if not toks:
        return []
    h = statistics.median(t["box"][3] - t["box"][1] for t in toks)
    out = []
    for t in sorted(toks, key=lambda t: t["box"][1] + t["box"][3]):
        if out and (t["box"][1] + t["box"][3] - out[-1][-1]["box"][1] - out[-1][-1]["box"][3]) / 2 <= 0.35 * h:
            out[-1].append(t)
        else:
            out.append([t])
    return [sorted(x, key=lambda t: t["box"][0]) for x in out]


def _match(want, line):
    """[(column, token)]: the longest run of the row's values that this printed line has in the same order."""
    n, m = len(want), len(line)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best[i][j] = best[i + 1][j + 1] + 1 if want[i][1] == _norm(line[j]["text"]) else max(best[i + 1][j], best[i][j + 1])
    out, i, j = [], 0, 0
    while i < n and j < m:
        if want[i][1] == _norm(line[j]["text"]) and best[i][j] == best[i + 1][j + 1] + 1:
            out.append((want[i][0], line[j])); i += 1; j += 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def _values(row):
    """(column, first value as text) of the row's value cells; a dash is none."""
    return [(j, _norm(c["raw"].split()[0])) for j, c in enumerate(row["reading_by_x"])
            if c is not None and c["raw"].strip() and all(k in T.VALUE_KINDS for k in c["kinds"]) and c["kinds"][0] != "dash_empty"]


def _blocks(rows):
    """A region can hold several tables one under the other, each with its own columns: cut at a blank row and where the
    first row is printed again."""
    def text(r):
        return [r["label"]] + [c["raw"] if c is not None else "" for c in r["reading_by_x"]]
    out, first = [[]], text(rows[0]) if rows else []
    for i, r in enumerate(rows):
        if i and (not any(text(r)) or text(r) == first):
            out.append([])
        out[-1].append(i)
    return out


def _put(cells, go):
    """The row with its values in their printed columns; what stands between two values stays between them. None if that is
    not one way only."""
    ks = sorted(go)
    width = max(len(cells), max(go.values()) + 1)
    new = [None] * width
    delta = go[ks[0]] - ks[0]
    if any(go[a] >= go[b] for a, b in zip(ks, ks[1:])) or any(c is not None for c in cells[:max(0, -delta)]):
        return None
    for k in range(ks[0]):               # before the first value: names stay, dashes go along with it
        c = cells[k]
        if c is not None:
            new[k + delta if c["kinds"][0] == "dash_empty" else k] = c
    for a, b in zip(ks, ks[1:] + [None]):
        new[go[a]] = cells[a]
        between = [c for c in cells[a + 1:b] if c is not None]
        if b is not None:
            if between and b - a != go[b] - go[a] and len(between) != go[b] - go[a] - 1:
                return None
            at = range(go[a] + 1, go[b])
            if b - a == go[b] - go[a]:
                for k in range(a + 1, b):
                    new[go[a] + k - a] = cells[k]
            else:
                for k, c in zip(at, between):
                    new[k] = c
        else:
            for k in range(a + 1, len(cells)):
                if cells[k] is not None:
                    if go[a] + k - a >= width:
                        return None
                    new[go[a] + k - a] = cells[k]
    return new


def _words(text):
    return re.findall(r"[a-z]+|\d+", text.lower())


def _spots(want, ws, h):
    """Where a heading starts: (x0, x1, how many of its words stand there), read on to the right and down to the next line."""
    out = []
    for w0, b0 in ws:
        if w0 != want[0]:
            continue
        box, last, n = list(b0), b0, 1
        while n < len(want):
            nxt = next((b for w, b in ws if w == want[n] and b is not last and (
                abs(b[1] - last[1]) <= 0.5 * h and -0.5 * h <= b[0] - last[2] <= 0.9 * h
                or 0.5 * h < b[1] - last[1] <= 2 * h and min(b[2], box[2]) > max(b[0], box[0]))), None)
            if nxt is None:
                break
            box = [min(box[0], nxt[0]), box[1], max(box[2], nxt[2]), nxt[3]]
            last, n = nxt, n + 1
        out.append((box[0], box[2], n, b0[1]))
    return sorted(out)


def _left_out(rows, block, lines, h):
    """(row, column, {column: x of its heading}, heading) of a heading of this block that is printed more often than read."""
    filled = [[c for c in rows[i]["reading_by_x"] if c is not None] for i in block]
    body = next((n for n, cs in enumerate(filled) if any(all(k in T.VALUE_KINDS for k in c["kinds"]) for c in cs)), None)
    if not body:
        return None
    row = next((block[n] for n in range(body - 1, -1, -1) if len(filled[n]) > 1), block[0])
    names = [(k, _words(c["raw"])) for k, c in enumerate(rows[row]["reading_by_x"]) if c is not None and _words(c["raw"])]
    if len(names) < 2:
        return None
    read = [_words(c["raw"]) for cs in filled[:body] for c in cs]
    ws = []
    for l in lines:
        for t in T.line_tokens(l):
            x0, y0, x1, y1 = t["box"]
            one = (x1 - x0) / max(1, len(t["text"]))
            ws += [(m.group(), [x0 + one * m.start(), y0, x0 + one * m.end(), y1]) for m in re.finditer(r"[a-z]+|\d+", t["text"].lower())]
    ys = [y for y in (rows[i]["y"] for i in block if "y" in rows[i])]
    above = [rows[i]["y"] for i in range(block[0]) if "y" in rows[i]]
    if not ys:
        return None
    ws = [(w, b) for w, b in ws if (above[-1] + h / 2 if above else -1e9) < b[1] < min(ys) - 0.7 * h]
    at, x, top = {}, -1e9, None
    for k, want in names:                # the headings that were read, from left to right
        hit = next((s for s in _spots(want, ws, h) if s[0] > x and s[2] >= min(2, len(want))), None)
        if hit is None:
            return None
        at[k], x = hit, hit[0]
    extra = []
    for want in {tuple(w) for _, w in names}:
        if not any(w.isalpha() for w in want):
            continue
        spots = [s for s in _spots(want, ws, h) if s[2] == len(want)]
        if len(spots) == sum(any(tuple(r[n:n + len(want)]) == want for n in range(len(r))) for r in read) + 1:
            extra += [(s, want) for s in spots if all(abs(s[0] - a[0]) > h for a in at.values())]
    if len(extra) != 1:
        return None                      # none, or more than one: not certain where each belongs
    (x0, x1, *_), want = extra[0]
    new = next((k for k in sorted(at) if at[k][0] > x0), max(at) + 1)
    centre = {k + (k >= new): (a[0] + a[1]) / 2 for k, a in at.items()}
    centre[new] = (x0 + x1) / 2
    return row, new, centre, next(rows[row]["reading_by_x"][k] for k, w in names if tuple(w) == want)


def place(rows, lines, gray=None, right=None):
    """See the module text. rows: the second reader's grid; lines: the OCR lines inside the region; gray, right: the page image
    and where the table ends on it."""
    printed = _printed(lines)
    rows = [dict(r) for r in rows]
    want = [_values(r) for r in rows]
    total = sum(map(len, want))
    n, m = len(rows), len(printed)
    hits = [[_match(w, p) if w else [] for p in printed] for w in want]
    # the rows stand in the order of the printed lines: the pairing with most values found
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best[i][j] = max(best[i + 1][j], best[i][j + 1], best[i + 1][j + 1] + len(hits[i][j]) if hits[i][j] else 0)
    at, i, j = {}, 0, 0
    while i < n and j < m:
        if hits[i][j] and best[i][j] == best[i + 1][j + 1] + len(hits[i][j]):
            at[i] = (hits[i][j], printed[j]); i += 1; j += 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    found = sum(len(h) for h, _ in at.values())
    for i, (hit, _) in at.items():
        rows[i]["y"] = round(statistics.median((t["box"][1] + t["box"][3]) / 2 for _, t in hit), 1)
    out = {"rows": rows, "moved": [], "wrong": [], "added": [], "filled": [], "located": round(found / total, 3) if total else 0.0}
    h = statistics.median(t["box"][3] - t["box"][1] for x in printed for t in x) if printed else 0
    for block in _blocks(rows):
        # only rows found whole: in "4 4 5" with one number unread it is not known which one is missing
        whole = {i: at[i][0] for i in block if i in at and len(at[i][0]) == len(want[i])}
        gone = _left_out(rows, block, lines, h) if whole else None
        if gone:
            row, k, centre, name = gone
            for i in block:
                cells = rows[i]["reading_by_x"]
                rows[i]["reading_by_x"] = cells[:k] + [None] + cells[k:]
            rows[row]["reading_by_x"][k] = name
            whole = {i: [(c + (c >= k), t) for c, t in hit] for i, hit in whole.items()}
            _place_block(rows, whole, out, {i: at[i][1] for i in whole}, centre)
            out["added"].append({"row": rows[row]["row"], "column": k, "heading": name["raw"]})
        else:
            _place_block(rows, whole, out, {i: at[i][1] for i in whole})
    out["dashes"] = _open_cells(rows, {i: x[0] for i, x in at.items()}, lines, gray, right) if gray is not None else 0
    return out


def _open_cells(rows, at, lines, gray, right):
    """Sets the open cells of each row that the page shows as dashes, or as blank. Returns how many dashes were set."""
    n = 0
    for i, hit in at.items():
        r, vals = rows[i], _values(rows[i])
        if len(vals) != len(hit) or any(v != _norm(t["text"]) for (_, v), (_, t) in zip(vals, hit)):
            continue
        cells, boxes = r["reading_by_x"], [t["box"] for _, t in hit]
        y0, y1 = statistics.median(b[1] for b in boxes), statistics.median(b[3] for b in boxes)
        names = [l["box"][2] for l in lines if l["box"][1] < y1 and l["box"][3] > y0 and l["box"][2] <= boxes[0][0] and re.search(r"[^\W\d_]{2}", l["text"])]
        ends = [(-1, max(names))] if names else []
        ends += [(k, b) for (k, _), b in zip(vals, boxes)] + [(len(cells), right)]
        for (a, left), (b, r1) in zip(ends, ends[1:]):
            free = [k for k in range(a + 1, b) if cells[k] is None or cells[k]["kinds"] == ["dash_empty"]]
            none = [k for k in free if cells[k] is None]
            if not none or len(free) != b - a - 1:
                continue
            marks = _drawn(gray, left if a < 0 else left[2], r1 if b == len(cells) else r1[0], y0, y1)
            if marks is not None and len(marks) == len(free) - len(none):      # every drawn dash was read
                r["blank"] = [*(r["blank"] if "blank" in r else []), *none]
            elif marks is not None and len(marks) == len(free):
                for k in none:
                    cells[k] = {"raw": "-", "kinds": ["dash_empty"], "value": None, "dec": 0, "source": "ink"}
                    n += 1
    return n


def _drawn(gray, x0, x1, y0, y1):
    """The dashes drawn between x0 and x1 on the line y0..y1, left to right; None when something else is printed there."""
    h, m = y1 - y0, (y0 + y1) / 2
    ink = gray[max(0, int(m - 0.4 * h)):int(m + 0.4 * h) + 1, max(0, int(x0 + 0.15 * h)):max(0, int(x1 - 0.15 * h))] < 128
    if not ink.size:
        return None
    ink = ink & (ink.mean(axis=0) <= 0.8)            # a drawn upright line between two columns
    out, start, last = [], None, None
    for x in [*ink.any(axis=0).nonzero()[0].tolist(), None]:
        if start is not None and (x is None or x - last > 0.3 * h):
            ys = ink[:, start:last + 1].any(axis=1).nonzero()[0]
            if last - start + 1 > 1.5 * h or last - start + 1 < 0.2 * h or ys[-1] - ys[0] + 1 > 0.3 * h:
                return None
            out.append((start, last))
            start = None
        if x is not None:
            start, last = x if start is None else start, x
    return out


def _place_block(rows, at, out, line, headings=None):
    """line: the printed line of each row, to see what the reader left out. headings: {column: x} when the headings were found on the page, for columns that no number shows."""
    def places(some, mid):
        columns = {}
        for i in some:
            for k, t in at[i]:
                columns.setdefault(k, []).append(mid(t))
        return {k: statistics.median(v) for k, v in columns.items()}
    if not at or len(at) < 2 and headings is None:
        return
    wide = statistics.median(t["box"][2] - t["box"][0] for hit in at.values() for _, t in hit)
    last = max(k for hit in at.values() for k, _ in hit)
    # a dropped empty cell pulls a row to the left: the rows that reach the last column show the true places
    full = [i for i, hit in at.items() if hit[-1][0] == last]
    ways = [lambda t: t["box"][2], lambda t: (t["box"][0] + t["box"][2]) / 2, lambda t: t["box"][0]]
    if headings is not None:
        mid, centre = ways[1], dict(headings)
    else:                                # columns are flush right, centred or flush left: the way that is most even
        some = full if len(full) >= 2 else list(at)
        mid = min(ways, key=lambda f: sum(abs(f(t) - places(some, f)[k]) for i in some for k, t in at[i]))
        centre = places(full, mid) if len(full) >= 2 else {}
    for k, x in places(at, mid).items():
        if k not in centre and all((x < c) == (k < q) and abs(x - c) > wide / 2 for q, c in centre.items()):
            centre[k] = x
    order = sorted(centre)
    if len(order) < 2 or any(centre[a] >= centre[b] for a, b in zip(order, order[1:])):
        return                           # one column, or no left-to-right order: nothing to hold the rows against
    for i, hit in at.items():
        go = {}
        for k, t in hit:
            near = min(order, key=lambda c: abs(centre[c] - mid(t)))
            go[k] = near if near != k and abs(centre[near] - mid(t)) <= max(2 * wide if headings else wide, t["box"][2] - t["box"][0]) / 2 and (
                k not in centre or abs(centre[near] - mid(t)) < (0.6 if headings else 0.35) * abs(centre[k] - mid(t))) else k
        if all(a == b for a, b in go.items()):
            continue
        r = rows[i]
        new = _put(list(r["reading_by_x"]), go)
        if new is None:
            out["wrong"].append({"row": r["row"], "label": r["label"], "flag": "values_under_other_columns",
                                 "cells": [c["raw"] if c else "" for c in r["reading_by_x"]],
                                 "printed_under": {str(a): b for a, b in go.items()}})
            continue
        out["rows"][i]["reading_by_x"] = new
        out["moved"].append({"row": r["row"], "label": r["label"], "from_to": {str(a): b for a, b in go.items() if a != b}})
    for i, hit in at.items():            # numbers printed among the row's values that the reader left out
        cells = rows[i]["reading_by_x"]
        read = {_norm(w) for c in cells if c is not None for w in c["raw"].split()}
        for t in line[i]:
            if any(t is u for _, u in hit) or t["box"][0] < hit[0][1]["box"][0] or _norm(t["text"]) in read:
                continue
            k = min(centre, key=lambda c: abs(centre[c] - mid(t)))
            if abs(centre[k] - mid(t)) <= wide and k < len(cells) and cells[k] is None:
                cells[k] = {"raw": t["text"], "kinds": [t["kind"]], "value": t["value"], "dec": t["dec"]}
                out["filled"].append({"row": rows[i]["row"], "label": rows[i]["label"], "column": k, "value": t["text"]})
            elif not (len(_norm(t["text"])) == 1 and k < len(cells) and cells[k] is not None and cells[k]["kinds"] == ["dash_empty"]):
                # (OCR reads a dash as "1" now and then)
                out["wrong"].append({"row": rows[i]["row"], "label": rows[i]["label"], "flag": "printed_number_left_out", "value": t["text"]})


def unglue(grid, lines):
    """The table model leaves out the space where a text goes on in the next line of its cell ("facesincreasing"). The page's
    own lines say where one ended: two words side by side, or the last of a line and the first of the line under it, printed as one
    word nowhere."""
    text = [(l["text"].split(), l["box"]) for l in lines if l["text"].strip()]
    known = {w for ws, _ in text for w in ws}
    side = [(v, w) for ws, _ in text for v, w in zip(ws, ws[1:])]
    for ws, a in text:
        under = [(b[1], vs) for vs, b in text if a[1] < b[1] and b[1] - a[3] < a[3] - a[1] and min(a[2], b[2]) > max(a[0], b[0])]
        if under and not ws[-1].endswith("-"):
            side.append((ws[-1], min(under, key=lambda u: u[0])[1][0]))
    side += [(v[:-1] + ",", w) for v, w in side if v[-1] == "."]          # the page reader takes a comma for a point
    pairs = {v + w: f"{v} {w}" for v, w in side if v + w not in known and re.search(r"[^\W\d_]", v + w)}
    for w in known:                                                        # the mark of a footnote, which the table model takes for a digit or leaves out
        if re.search("[⁰¹²³⁴⁵⁶⁷⁸⁹]", w):
            pairs.update({x: w for x in (re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹]", "", w), unicodedata.normalize("NFKC", w)) if x and x not in known})
    apart = {}                                                             # the same mark read as a number of its own: "Ann Lee 22"
    for w in known:
        if m := re.fullmatch("([^⁰¹²³⁴⁵⁶⁷⁸⁹]*[^\\W\\d_⁰¹²³⁴⁵⁶⁷⁸⁹][^⁰¹²³⁴⁵⁶⁷⁸⁹]*)([⁰¹²³⁴⁵⁶⁷⁸⁹]+)", w):
            v = f"{m[1]} {unicodedata.normalize('NFKC', m[2])}"
            if not any(v in " ".join(ws) for ws, _ in text):
                apart[v] = w
    plain = lambda w: re.sub(r"\\\(\^\{?(\d+)\}?\\\)", r"\1", w).replace("’", "'").replace("–", "-")
    pairs = {plain(k): v for k, v in pairs.items()}
    if apart:
        grid = [[re.sub(r"(?<!\S)(?:" + "|".join(map(re.escape, apart)) + r")(?!\S)", lambda m: apart[m[0]], c) for c in r] for r in grid]
    return [[" ".join(pairs[plain(w)] if plain(w) in pairs else w for w in re.sub(r"\s+(?=\\\(\^)", "", c).split(" ")) for c in r] for r in grid]
