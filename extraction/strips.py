"""A time line whose labels stand on one strip: one long box, a row of touching cells, or a bare line with the labels beside
it. An event hangs on the strip by a drawn line and belongs to the label that this line meets, never to the whole strip.
A line that meets the strip between two labels is said to do so and is given to neither."""
import re
import numpy as np
import visual_read as V

_MONTH = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
          r"nov(?:ember)?|dec(?:ember)?")
_YEAR = r"(?:19|20)\d\d(?:\s?[/-]\s?\d\d(?:\d\d)?)?"
PERIOD = re.compile(rf"\b(?:(?:{_MONTH})\b\.?(?:\s+(?:{_YEAR}|['\u2019]?\d\d)\b)?|(?:[QH][1-4]|FY\s?\d\d(?:\d\d)?)\b(?:\s+{_YEAR})?|"
                    r"(?:week|day|month|year|phase|stage|sprint|quarter|step)\s+\d+\b|"
                    rf"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b|{_YEAR}\b)", re.I)


def _labels(l):
    """[(label, box or None)] when a line of text holds nothing but names of periods, else []. None: the place of the word is
    not known."""
    ws = [w for w in l["words"] if w["text"].strip()] if "words" in l and l["words"] else []
    text, at = "", []
    for w in ws or [l]:
        text += " " if text else ""
        at.append((len(text), len(text) + len(w["text"].strip()), w["box"]))
        text += w["text"].strip()
    found = list(PERIOD.finditer(text))
    if not found or any(ch.isalnum() for ch in PERIOD.sub("", text)):
        return []
    out = []
    for m in found:
        bs = [b for a, z, b in at if a < m.end() and z > m.start()]
        alone = len(found) == 1 or all(sum(a < o.end() and z > o.start() for o in found) == 1
                                       for a, z, _ in at if a < m.end() and z > m.start())
        out.append((m.group().strip(), [min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)] if alone else None,
                    l["box"]))
    return out


def _groups(lines, b):
    """Any other words of a long box as labels: three or more, all in one row or all in one column, each apart from the next
    by more than one and a half times the height of the text, which no space between two words of a name is."""
    inside = [w for l in lines for w in (l["words"] if "words" in l and l["words"] else [l]) if w["text"].strip()
              and b["x0"] <= (w["box"][0] + w["box"][2]) / 2 <= b["x1"] and b["y0"] <= (w["box"][1] + w["box"][3]) / 2 <= b["y1"]]
    if len(inside) < 3:
        return []
    high = float(np.median([w["box"][3] - w["box"][1] for w in inside]))
    a = 0 if b["x1"] - b["x0"] >= b["y1"] - b["y0"] else 1
    out = []
    for w in sorted(inside, key=lambda w: w["box"][a]):
        if out and w["box"][a] - out[-1][1][a + 2] <= 1.5 * high:
            o = out[-1][1]
            out[-1] = (out[-1][0] + " " + w["text"].strip(), [f(p, q) for f, p, q in zip((min, min, max, max), o, w["box"])], None)
        else:
            out.append((w["text"].strip(), list(w["box"]), None))
    if any(x[3 - a] - x[1 - a] > 1.6 * high for _, x, _ in out) and a == 0 or len(out) < 3:
        return []                                    # more than one row of text: no strip of labels
    return [(t, x, x) for t, x, _ in out]


def _strips(img, bs, lines):
    """[(the strip as a box, its labels in order, 0 along x or 1 along y)]."""
    out = []
    boxes = [b for b in bs if max(b["x1"] - b["x0"], b["y1"] - b["y0"]) >= 3 * min(b["x1"] - b["x0"], b["y1"] - b["y0"])]
    marks = [m for l in lines for m in _labels(l)]

    def within(m, b):
        x = m[1] or m[2]
        return b["x0"] <= (x[0] + x[2]) / 2 <= b["x1"] and b["y0"] <= (x[1] + x[3]) / 2 <= b["y1"]
    for b in boxes:                                  # one box that holds them all
        got = [m for m in marks if within(m, b)] or _groups(lines, b)
        if len(got) >= 3:
            out.append((b, got, 0 if b["x1"] - b["x0"] >= b["y1"] - b["y0"] else 1, None))
    free = [m for m in marks if m[1] and not any(within(m, b) for b, *_ in out)]
    for a in (0, 1):
        rows = []
        for m in sorted(free, key=lambda m: m[1][1 - a]):          # in one row, or one column
            row = next((r for r in rows if V._overlap(r[0][1][1 - a], r[0][1][3 - a], m[1][1 - a], m[1][3 - a])), None)
            if row:
                row.append(m)
            else:
                rows.append([m])
        for got in rows:
            if len(got) < 3:
                continue
            cells = [min((b for b in bs if within(m, b)), key=V._area, default=None) for m in got]
            lo, hi = (f(m[1][k] for m in got) for f, k in ((min, a), (max, a + 2)))
            if all(cells):                           # cells that touch each other
                cells = sorted({id(c): c for c in cells}.values(), key=lambda c: c["xy"[a] + "0"])
                if all(n["xy"[a] + "0"] - c["xy"[a] + "1"] <= 2 * V.PAD for c, n in zip(cells, cells[1:])):
                    e = V._extent(cells)
                    # two labels in one cell: only the printed names tell where a label is
                    out.append(({"x0": e[0], "y0": e[1], "x1": e[2], "y1": e[3]}, got, a, cells if len(cells) == len(got) else None))
            elif not any(cells):
                line = _axis(img, got, a, lo, hi)
                if line:
                    out.append((line, got, a, None))
    return out


def _axis(img, got, a, lo, hi):
    """The straight line drawn along labels that stand in the open: beside them, no further away than two and a half lines of
    text, and as long as they reach."""
    import cv2
    high = float(np.median([m[1][3] - m[1][1] for m in got]))
    near, far = min(m[1][1 - a] for m in got) - 2.5 * high, max(m[1][3 - a] for m in got) + 2.5 * high
    p, q, r, s = (int(max(0, v)) for v in (near, far, lo, hi))
    c = img[p:q, r:s] if a == 0 else img[r:s, p:q].transpose(1, 0, 2)
    ink = (np.abs(c.astype(np.int16) - np.median(img[::4, ::4].reshape(-1, 3), axis=0)).max(axis=2) > 40).astype(np.uint8)
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, 9), np.uint8))
    rows = np.flatnonzero(ink.mean(axis=1) >= 0.9)
    if not len(rows) or np.ptp(rows) > high:
        return None                                  # none, or more than one
    u, v = p + int(rows[0]), p + int(rows[-1]) + 1
    return {"x0": r, "y0": u, "x1": s, "y1": v} if a == 0 else {"x0": u, "y0": r, "x1": v, "y1": s}


def _loose(lines, taken):
    """Text that stands in no box, lines right under each other as one: an event need not be framed."""
    out = []
    for l in sorted(lines, key=lambda l: l["box"][1]):
        x0, y0, x1, y1 = l["box"]
        if sum(ch.isalpha() for ch in l["text"]) < 3 or any(b["x0"] < x1 and b["x1"] > x0 and b["y0"] < y1 and b["y1"] > y0 for b in taken):
            continue
        over = [t for t in out if min(t["x1"], x1) > max(t["x0"], x0) and abs(y0 - t["y1"]) <= 0.8 * (y1 - y0)]
        if over:
            t = over[0]
            t.update(x0=min(t["x0"], x0), x1=max(t["x1"], x1), y1=y1, text=f"{t['text']} {l['text'].strip()}")
        else:
            out.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1, "text": l["text"].strip()})
    return [dict(t, **{k: int(t[k]) for k in ("x0", "y0", "x1", "y1")}) for t in out]


def _place(at, labels, a, cells):
    """(label, None) or (None, where) for a line that meets the strip at `at`."""
    names = [t for t, *_ in labels]
    if any(x is None for _, x, _ in labels):
        return None, f"on the strip from {names[0]} to {names[-1]}, the place of the single labels is not known"
    if cells:
        hit = [k for k, c in enumerate(cells) if c["xy"[a] + "0"] + V.PAD <= at <= c["xy"[a] + "1"] - V.PAD]
    else:                                            # on the printed name, or closer to it than half a letter's height
        hit = [k for k, (_, x, _) in enumerate(labels) if x[a] - (x[3] - x[1]) / 4 <= at <= x[a + 2] + (x[3] - x[1]) / 4]
    if len(hit) == 1:
        return names[hit[0]], None
    before = [t for t, x, _ in labels if (x[a] + x[a + 2]) / 2 <= at]
    after = [t for t, x, _ in labels if (x[a] + x[a + 2]) / 2 > at]
    return None, f"between {before[-1]} and {after[0]}" if before and after else f"before {after[0]}" if after else f"after {before[-1]}"


def several(text):
    """True for the text of a strip: three or more names of periods and nothing else."""
    return len(PERIOD.findall(text)) >= 3 and not any(ch.isalnum() for ch in PERIOD.sub("", text))


def strip(img, bs, lines):
    """{"labels": [{label, events}], "unclear": [[event, where its line meets the strip]], "bbox"} or None."""
    for box, labels, a, cells in _strips(img, bs, lines):
        if any(x is None for _, x, _ in labels):
            labels = sorted(labels, key=lambda m: m[2][a])
        else:
            labels = sorted(labels, key=lambda m: m[1][a])
        names = [m[0] for m in labels]
        labels = [(t if names.count(t) == 1 else f"{t} ({names[:k].count(t) + 1} of {names.count(t)})", x, y) for k, (t, x, y) in enumerate(labels)]
        text = V._names(bs, lines)
        own = [m[2] for m in labels]
        nodes = [dict(bs[i], text=t) for i, t in text.items() if not _meet(bs[i], box)]
        nodes = [b for b in nodes if not any(o is not b and V._holds(b, o) for o in nodes)]
        rest = [l for l in lines if not any(V._overlap(l["box"][0], l["box"][2], x[0], x[2]) and V._overlap(l["box"][1], l["box"][3], x[1], x[3]) for x in own)]
        nodes = [dict(box, text="")] + nodes + _loose(rest, nodes + [box])
        _, nets = V._nets(img, lines, nodes, [])
        side = ("top", "bottom") if a == 0 else ("left", "right")
        sure, unclear, seen, open_ends, placed = {}, [], [], 0, 0
        for n in nets:
            if 0 not in n["boxes"]:
                continue
            events = [nodes[j] for j in n["boxes"] if j]
            at = [p for s, p in n["boxes"][0].items() if s in side]
            if not events:
                open_ends += 1                       # a tick, or a line of a grid
                continue
            # the ink of the line where it reaches the strip: two places are two lines that join
            edge = {"top": box["y0"], "bottom": box["y1"], "left": box["x0"], "right": box["x1"]}
            feet = [n["at"][np.abs(n["at"][:, a] - edge[s]) <= V.PAD + 4, 1 - a] for s in n["boxes"][0]]
            split = len(at) != 1 or len(n["boxes"][0]) != 1 or any(len(f) and np.ptp(f) > 2 * V.PAD for f in feet)
            label, where = (None, "at more than one place") if split else (None, "where it crosses or leaves other lines") \
                if n["cross"] or n["free"] else _place(at[0], labels, a, cells)
            placed += not split and not n["cross"] and not n["free"]
            for e in events:
                seen.append(e)
                if label:
                    sure.setdefault(label, []).append(e)
                else:
                    unclear.append([e["text"], where])
        twice = [e for e in seen if sum(e is o for o in seen) > 1]
        for e in {id(e): e for e in twice}.values():             # two lines from one event: which one counts is not known
            hit = [t for t in sure if any(e is o for o in sure[t])]
            for t in hit:
                sure[t] = [o for o in sure[t] if o is not e]
            unclear = [u for u in unclear if u[0] != e["text"]] + [[e["text"], "at more than one place"]]
        events = [e for es in sure.values() for e in es]
        if not placed or open_ends > len(seen):      # the grid or the curves of a chart
            continue
        return {"labels": [{"label": t, "events": [e["text"] for e in es], "boxes": [V._box(e) for e in es]}
                           for t, *_ in labels if t in sure and (es := sorted(sure[t], key=lambda e: (e["y0"], e["x0"])))],
                "unclear": unclear, "bbox": V._extent(seen + [box])}
    return None


def _meet(b, f):
    return min(b["x1"], f["x1"]) > max(b["x0"], f["x0"]) and min(b["y1"], f["y1"]) > max(b["y0"], f["y0"])
