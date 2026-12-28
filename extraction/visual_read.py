"""What colours, boxes and drawn lines mean on a page image. Geometry only: no model, nothing sent anywhere.
Runs in .venv-paddle (needs OpenCV), called by stage1_worker with the upright page and its OCR lines. Three layouts:
  colour_matrix  coloured empty table cells, matched to a colour key printed on the page
  timeline       events hanging on one vertical line of labels: which label each event belongs to
  blocks         a chart of touching coloured blocks whose size follows the printed value
A layout that does not clearly fit is left out, never guessed."""
import colorsys, re
import cv2
import numpy as np

EDGE = 24          # a colour step above this bounds a box
SAME = 14          # two colours are the same when no channel differs by more
PAD = 6            # px around a box that belong to its outline


def find_boxes(img, lines):
    g = cv2.morphologyEx(img, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).max(axis=2)
    _, lab, st, _ = cv2.connectedComponentsWithStats((g < EDGE).astype(np.uint8), connectivity=4)
    H, W = g.shape
    w, h, a = st[:, 2], st[:, 3], st[:, 4]
    ok = (w >= 18) & (h >= 14) & (w * h <= 0.5 * W * H) & (a >= 0.4 * w * h)
    out = []
    for i in np.flatnonzero(ok):
        if i == 0:
            continue
        x, y, w, h = (int(v) for v in st[i][:4])
        m = (lab[y:y + h, x:x + w] == i).astype(np.uint8)
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if max(map(cv2.contourArea, cs)) < 0.85 * (w - 1) * (h - 1):
            continue
        rgb = tuple(int(v) for v in np.median(img[y:y + h, x:x + w][m > 0], axis=0))
        out.append({"x0": x, "y0": y, "x1": x + w, "y1": y + h, "rgb": rgb, "lines": []})
    for l in lines:                       # a line of text belongs to the smallest box around its centre
        cx, cy = (l["box"][0] + l["box"][2]) / 2, (l["box"][1] + l["box"][3]) / 2
        inside = [b for b in out if b["x0"] <= cx <= b["x1"] and b["y0"] <= cy <= b["y1"]]
        if inside:
            min(inside, key=_area)["lines"].append(l)
    for b in out:
        b["text"] = " ".join(l["text"] for l in sorted(b.pop("lines"), key=lambda l: (
            round((l["box"][1] + l["box"][3]) / 24), l["box"][0])))
    return out


def _area(b):
    return (b["x1"] - b["x0"]) * (b["y1"] - b["y0"])


def _coloured(rgb):
    return max(rgb) - min(rgb) > 25


def _near(a, b):
    return max(abs(x - y) for x, y in zip(a, b)) <= SAME


def _overlap(a0, a1, b0, b1):
    return min(a1, b1) - max(a0, b0) > 0.5 * min(a1 - a0, b1 - b0)


def _extent(bs):
    return [min(b["x0"] for b in bs), min(b["y0"] for b in bs), max(b["x1"] for b in bs), max(b["y1"] for b in bs)]


def colour_name(rgb):
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    h *= 360
    if s < 0.12:
        return "white" if v > 0.9 else "black" if v < 0.2 else "grey"
    if 10 <= h < 42 and v < 0.7:
        return "brown"
    name = next(n for top, n in ((15, "red"), (42, "orange"), (68, "yellow"), (165, "green"), (195, "teal"),
                                 (255, "blue"), (335, "purple"), (347, "pink"), (361, "red")) if h < top)
    return ("dark " if v < 0.45 else "light " if s < 0.4 else "") + name


def _key(bs, lines):
    """[(colour, meaning, swatch boxes)]: coloured empty boxes with words right beside them. None when one colour
    has two meanings: then a table's own text, or a second key, cannot be told from the key."""
    key = []
    for b in bs:
        if b["text"] or not _coloured(b["rgb"]):
            continue
        reach = max(b["x1"] - b["x0"], 40)
        right = [l for l in lines if 0 <= l["box"][0] - b["x1"] + 8 < reach
                 and _overlap(b["y0"], b["y1"], l["box"][1], l["box"][3])]
        text = min(right, key=lambda l: l["box"][0])["text"].strip() if right else ""
        if sum(ch.isalpha() for ch in text) < 3:
            continue
        same = [k for k in key if _near(k[0], b["rgb"])]
        if any(k[1] != text for k in same):
            return None
        if same:
            same[0][2].append(b)
        else:
            key.append((b["rgb"], text, [b]))
    return key


def _header(bs, body):
    """The row of headings over the coloured cells: the row above them with most headings of one column each (as
    narrow as the narrowest cell, or exactly as wide as a cell below it)."""
    top, narrow = min(b["y0"] for b in body), 1.2 * min(b["x1"] - b["x0"] for b in body)
    rows = {}
    for b in bs:
        if b["text"] and b["y1"] <= top + 4 and any(
                _overlap(b["x0"], b["x1"], c["x0"], c["x1"]) and (b["x1"] - b["x0"] <= narrow or (
                    abs(b["x0"] - c["x0"]) < 8 and abs(b["x1"] - c["x1"]) < 8)) for c in body):
            rows.setdefault(round(b["y0"] / 8), []).append(b)
    return sorted(max(rows.values(), key=lambda r: (len(r), r[0]["y0"])), key=lambda b: b["x0"]) if rows else []


def colour_matrix(bs, lines):
    """Cells of a key colour, each under its headings and beside its row's text. Any cell that cannot be placed,
    any doubt about the key or the headings: no reading at all, since a part of a row reads like the whole."""
    key = _key(bs, lines)
    if not key or len(key) < 2:
        return None
    sw = [b for k in key for b in k[2]]
    body = [b for b in bs if not b["text"] and any(_near(b["rgb"], k[0]) for k in key) and not any(b is x for x in sw)]
    # the key stands apart from the cells it explains: wholly below, above, right or left of them
    if not body or not any(min(x[lo] for x in p) >= max(x[hi] for x in q) - 4 for lo, hi in (("y0", "y1"), ("x0", "x1"))
                           for p, q in ((sw, body), (body, sw))):
        return None
    head = _header(bs, body)
    if len(head) < 3:
        return None
    first, under = head[0]["x0"], max(h["y1"] for h in head)
    last = max(b["y1"] for b in body)
    # cells of a key colour that also hold a text
    body += [b for b in bs if b["text"] and any(_near(b["rgb"], k[0]) for k in key) and b["x0"] >= first - 4
             and b["y0"] >= under - 4 and b["y1"] <= last + 4]
    between = {}
    for b in bs:                          # a second row of headings lower down: two tables, one of them misread
        if b["text"] and under - 4 <= b["y0"] and b["y1"] <= last + 4 and \
                any(abs(b["x0"] - h["x0"]) < 8 and abs(b["x1"] - h["x1"]) < 8 for h in head):
            between[round(b["y0"] / 8)] = between.get(round(b["y0"] / 8), 0) + 1
    if any(n > len(head) / 2 for n in between.values()):
        return None
    rows = {}
    for b in sorted(body, key=lambda b: (b["y0"], b["x0"])):
        hit = [k[1] for k in key if _near(b["rgb"], k[0])]
        cols = [h for h in head if min(b["x1"], h["x1"]) - max(b["x0"], h["x0"]) > 0.5 * (h["x1"] - h["x0"])]
        left = sorted((c for c in bs if c["text"] and c["x1"] <= first + 4
                       and _overlap(c["y0"], c["y1"], b["y0"], b["y1"])), key=lambda c: c["x0"])
        if len(hit) != 1 or not left or sum(h["x1"] - h["x0"] for h in cols) < 0.8 * (b["x1"] - b["x0"]):
            return None
        row = rows.setdefault((left[-1]["y0"], left[-1]["x0"]), {"row": [c["text"] for c in left], "cells": []})
        row["cells"] += [[re.sub(r"^\W+|\W+$", "", h["text"]), hit[0]] for h in cols]
    if len(rows) < 2:
        return None
    return {"key": [{"colour": colour_name(k[0]), "meaning": k[1]} for k in key], "rows": list(rows.values()),
            "bbox": _extent(body)}


def timeline(img, bs, lines):
    """Labels on one vertical line, events joined to that line from the side: an event belongs to the last label
    above the point where it joins."""
    tb = [b for b in bs if b["text"]]
    bg = np.median(img.reshape(-1, 3), axis=0)
    ink = (np.abs(img.astype(np.int16) - bg).max(axis=2) > 60).astype(np.uint8)
    for l in lines:
        x0, y0, x1, y1 = (max(0, int(v)) for v in l["box"])
        ink[y0:y1, x0:x1] = 0
    out = []
    for b in tb:
        x0, y0, x1, y1 = max(0, b["x0"] - PAD), max(0, b["y0"] - PAD), b["x1"] + PAD, b["y1"] + PAD
        ink[y0:y1, x0:x1] = 0
        out.append((x0, y0, x1, y1, b))
    _, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    labels, parents = {}, {}
    for i in np.flatnonzero(np.maximum(st[:, 2], st[:, 3]) >= 10):
        if i == 0:
            continue
        cx0, cy0, cx1, cy1 = st[i][0] - 3, st[i][1] - 3, st[i][0] + st[i][2] + 3, st[i][1] + st[i][3] + 3
        above, side = [], []
        for x0, y0, x1, y1, b in out:
            if x1 < cx0 or x0 > cx1 or y1 < cy0 or y0 > cy1:
                continue
            if (lab[y1:y1 + 3, x0:x1] == i).any():
                above.append(b)
            elif (lab[max(0, y0 - 3):y0, x0:x1] == i).any():
                continue                             # the next label down the line
            elif (lab[y0:y1, x1:x1 + 3] == i).any() or (lab[y0:y1, max(0, x0 - 3):x0] == i).any():
                side.append(b)
        if len(above) == 1 and side:
            labels[id(above[0])] = above[0]
            for b in side:
                parents.setdefault(id(b), (b, []))[1].append(above[0])
    spine = [(b["x0"] + b["x1"]) / 2 for b in labels.values()]
    if len(labels) < 3 or max(spine) - min(spine) > 0.02 * img.shape[1] or any(len(p) != 1 for _, p in parents.values()) \
            or any(k in labels for k in parents):
        return None
    ev = sorted((b for b, _ in parents.values()), key=lambda b: b["y0"])
    return {"labels": [{"label": m["text"], "events": [b["text"] for b in ev if parents[id(b)][1][0] is m]}
                       for m in sorted(labels.values(), key=lambda b: b["y0"])],
            "bbox": _extent(ev + list(labels.values()))}


_VALUE = re.compile(r"([£$€]?)(\d[\d,]*(?:\.\d+)?)\s*(bn|m|k|%)?$")
_SCALE = {"bn": 1e9, "m": 1e6, "k": 1e3}


def blocks(bs):
    """Touching coloured blocks, each a name and an amount with its unit, the areas in step with the amounts.
    One block that does not read that way (a negative, a range, no unit): not this kind of chart, or not all of it."""
    gap = 2 * PAD

    def touch(a, b):
        return a is not b and a["x0"] - gap <= b["x1"] and b["x0"] - gap <= a["x1"] \
            and a["y0"] - gap <= b["y1"] and b["y0"] - gap <= a["y1"]
    c = [b for b in bs if b["text"] and _coloured(b["rgb"])]
    c = [b for b in c if any(touch(b, o) for o in c)]
    if len(c) < 3 or len({b["rgb"] for b in c}) < 3:
        return None
    out = []
    for b in c:
        m = _VALUE.search(b["text"])
        name = b["text"][:m.start()].strip() if m else ""
        if not name or len(b["text"]) > 40 or name[-1] in "-\u2013\u2212(~<>" or not (m[1] or m[3]):
            return None
        n = float(m[2].replace(",", "")) * (_SCALE[m[3]] if m[3] in _SCALE else 1)
        out.append((n, _area(b), (m[1], m[3] == "%"), {"name": name, "value": m.group().strip(), "colour": colour_name(b["rgb"])}))
    if len({u for _, _, u, _ in out}) > 1 or min(n for n, *_ in out) <= 0:
        return None
    per = sorted(a / n for n, a, *_ in out)
    if per[-1] > 3 * per[len(per) // 2] or per[0] < per[len(per) // 2] / 3:
        return None
    return {"items": [o[3] for o in sorted(out, key=lambda o: -o[0])], "bbox": _extent(c)}


def read(img, lines):
    """img: RGB array of the upright page; lines: its OCR lines. Only the layouts that were found."""
    bs = find_boxes(img, lines)
    found = {"colour_matrix": colour_matrix(bs, lines), "timeline": timeline(img, bs, lines), "blocks": blocks(bs)}
    return {k: v for k, v in found.items() if v}
