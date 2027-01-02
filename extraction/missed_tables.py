"""Tables the layout model took for loose text: rows of a name and two or more numbers that stand in the same columns."""
import re, statistics

VALUE = re.compile(r"[(\-\u2212\u2013]?\s?[£$€]?\s?\d[\d,]*(?:\.\d+)?\s?(?:%|bn|m|k)?\)?[\u2070\u00b9\u00b2\u00b3\u2074-\u2079]*|[-\u2212\u2013\u2014\u4e00]")
ROWS = 3             # fewer rows are as likely two figures of a picture


def _cells(line):
    """The values of a line that holds nothing else, each with its box; [] for any other line."""
    for words in ([w for w in line["words"] if w["text"].strip()] if "words" in line and line["words"] else [], [line]):
        if words and all(VALUE.fullmatch(w["text"].strip()) for w in words):
            return [(w["text"].strip(), w["box"]) for w in words]
    return []


def find(lines, taken):
    """[[x0, y0, x1, y1]] of such tables outside the boxes already taken (tables, charts and pictures)."""
    def free(b):
        x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        return b[2] - b[0] > 0 and not any(t[0] <= x <= t[2] and t[1] <= y <= t[3] for t in taken)
    lines = [l for l in lines if "sideways" not in l and l["text"].strip() and free(l["box"])]
    values = [(l, c) for l in lines for c in [_cells(l)] if c]
    if len(values) < ROWS:
        return []
    high = statistics.median(l["box"][3] - l["box"][1] for l, _ in values)
    mid = lambda b: (b[1] + b[3]) / 2
    rows = []
    for l, cells in sorted(values, key=lambda v: mid(v[0]["box"])):
        if rows and mid(l["box"]) - rows[-1]["y"] < 0.5 * high:
            rows[-1]["cells"] += cells
        else:
            rows.append({"y": mid(l["box"]), "cells": list(cells)})
    for r in rows:
        r["cells"].sort(key=lambda c: c[1][0])
        r["names"] = [l["box"] for l in lines if abs(mid(l["box"]) - r["y"]) < 0.6 * high and l["box"][2] <= r["cells"][0][1][0]
                      and any(ch.isalpha() for ch in l["text"]) and not _cells(l)]
    rows = [r for r in rows if len(r["cells"]) > 1 and r["names"]]

    def same_columns(a, b):
        ends = [[c[1][2] for c in r["cells"]] for r in (a, b)]
        few, many = sorted(ends, key=len)
        return all(any(abs(x - y) <= high for y in many) for x in few)
    groups = []
    for r in rows:
        if groups and r["y"] - groups[-1][-1]["y"] <= 3 * high and same_columns(groups[-1][-1], r):
            groups[-1].append(r)
        else:
            groups.append([r])
    out = []
    for g in (g for g in groups if len(g) >= ROWS):
        boxes = [b for r in g for b in r["names"] + [c[1] for c in r["cells"]]]
        x0, y0, x1, y1 = (f(b[k] for b in boxes) for k, f in enumerate((min, min, max, max)))
        left = min(c[1][0] for r in g for c in r["cells"])
        for _ in range(2):               # the lines of its heading: words over the columns, and what stands beside them
            top = [l["box"] for l in lines if 0 < y0 - mid(l["box"]) <= 1.5 * high]
            if not any(b[2] > left and b[0] > x0 + 0.3 * (left - x0) for b in top) or any(b[2] - b[0] > 0.7 * (x1 - x0) for b in top):
                break
            y0 = min(b[1] for b in top)
        out.append([float(v) for v in (x0 - 4, y0 - 2, x1 + 4, y1 + 2)])
    return out


HELD = ("table", "chart", "image", "header_image", "footer_image", "seal", "figure")


def regions(lines, layout):
    """The same as layout regions, for the page's own list."""
    held = [r["coordinate"] for r in layout if r["label"] in HELD]
    return [{"label": "table", "score": 0.0, "coordinate": b, "found_by": "rows of numbers"} for b in find(lines, held)]
