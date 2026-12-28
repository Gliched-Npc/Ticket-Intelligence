"""What colours, boxes and drawn lines mean on a page image. Geometry only: no model, nothing sent anywhere.
Runs in .venv-paddle (needs OpenCV), called by stage1_worker with the upright page and its OCR lines. Six layouts:
  colour_matrix  coloured empty table cells, matched to a colour key printed on the page
  timeline       events hanging on one vertical line of labels: which label each event belongs to
  blocks         a chart of touching coloured blocks whose size follows the printed value
  diagram        boxes joined by drawn lines: which box is above, beside or leads to which
  values         bubbles, tiles or rings with a value each, and the name of each value (figure_values)
  colour_table   a table whose cells hold a text and a colour of the key (colour_table)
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


def _names(bs, lines):
    """The words inside each box in reading order: by word, since one OCR line can run over two boxes."""
    held = {}
    for l in lines:
        for w in l["words"] if "words" in l and l["words"] else [l]:
            cx, cy = (w["box"][0] + w["box"][2]) / 2, (w["box"][1] + w["box"][3]) / 2
            inside = [i for i, b in enumerate(bs) if b["x0"] <= cx <= b["x1"] and b["y0"] <= cy <= b["y1"]]
            if inside:
                held.setdefault(min(inside, key=lambda i: _area(bs[i])), {}).setdefault(id(l), []).append(w)
    out = {}
    for i, parts in held.items():
        rows = []
        for ws in sorted(parts.values(), key=lambda ws: ws[0]["box"][1] + ws[0]["box"][3]):
            y0, y1 = ws[0]["box"][1], ws[0]["box"][3]
            if rows and _overlap(y0, y1, rows[-1][0], rows[-1][1]):
                rows[-1][2].append(ws)
            else:
                rows.append((y0, y1, [ws]))
        out[i] = " ".join(" ".join("".join(w["text"] for w in ws) for _, _, r in rows
                                   for ws in sorted(r, key=lambda ws: ws[0]["box"][0])).split())
    return {i: t for i, t in out.items() if any(ch.isalnum() for ch in t)}


def _grow(img, b):
    """Box b with its outline when that is a thick one: out to where the colour of the surroundings begins."""
    H, W = img.shape[:2]
    if b["x0"] < 16 or b["y0"] < 16 or b["x1"] > W - 16 or b["y1"] > H - 16:
        return b

    def around(d):
        x0, y0, x1, y1 = b["x0"], b["y0"], b["x1"], b["y1"]
        return np.concatenate([img[y0 - d, x0:x1], img[y1 + d - 1, x0:x1], img[y0:y1, x0 - d], img[y0:y1, x1 + d - 1]]).astype(int)
    far, d = around(14), 14
    while d > 1 and (np.abs(around(d - 1) - far).max(axis=1) <= SAME).mean() > 0.75:
        d -= 1
    k = d - 4 if 7 <= d < 14 else 0
    return dict(b, x0=b["x0"] - k, y0=b["y0"] - k, x1=b["x1"] + k, y1=b["y1"] + k)


def _frames(img, nodes):
    """Framed areas that hold boxes: [(outline, bbox)]. Thin gaps (a drawn line that runs into the frame) are closed first."""
    g = cv2.morphologyEx(img, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).max(axis=2)
    _, lab, st, _ = cv2.connectedComponentsWithStats((g < EDGE).astype(np.uint8), connectivity=4)
    H, W = g.shape
    out = []
    for i in range(1, len(st)):
        x, y, w, h = (int(v) for v in st[i][:4])
        if w < 60 or h < 40 or w * h > 0.9 * W * H or not any(
                x <= b["x0"] and y <= b["y0"] and x + w >= b["x1"] and y + h >= b["y1"] and _area(b) < 0.8 * w * h for b in nodes):
            continue
        m = np.pad((lab[y:y + h, x:x + w] == i).astype(np.uint8), 9)
        cs, _ = cv2.findContours(cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)), cv2.RETR_EXTERNAL,
                                 cv2.CHAIN_APPROX_SIMPLE, offset=(x - 9, y - 9))
        c = max(cs, key=cv2.contourArea)
        box = {"x0": x, "y0": y, "x1": x + w, "y1": y + h}
        # drawn lines and the boxes on them can close a loop: more than one box on the outline is no frame
        hull = cv2.convexHull(c)                     # two drawn lines can cut a piece out of the area
        if cv2.contourArea(c) >= 0.6 * w * h and cv2.contourArea(hull) >= 0.85 * (w - 1) * (h - 1) and sum(_sits_on(b, box) for b in nodes) < 2:
            out.append((hull, box))
    return out


def _sits_on(b, f):
    """Box b stands outside against an edge of f."""
    x = min(b["x1"], f["x1"]) > max(b["x0"], f["x0"])
    y = min(b["y1"], f["y1"]) > max(b["y0"], f["y0"])
    return x and min(abs(b["y1"] - f["y0"]), abs(b["y0"] - f["y1"])) <= PAD or \
        y and min(abs(b["x1"] - f["x0"]), abs(b["x0"] - f["x1"])) <= PAD


def _arrow(ink, b, side, at):
    """True when the line widens into a filled or open arrowhead that points at this side of the box."""
    y0, y1, x0, x1 = {"top": (b["y0"] - 30, b["y0"] - 3, at - 14, at + 15), "bottom": (b["y1"] + 3, b["y1"] + 30, at - 14, at + 15),
                      "left": (at - 14, at + 15, b["x0"] - 30, b["x0"] - 3), "right": (at - 14, at + 15, b["x1"] + 3, b["x1"] + 30)}[side]
    if min(y0, x0) < 0 or y1 > ink.shape[0] or x1 > ink.shape[1]:
        return False
    c = ink[y0:y1, x0:x1]
    c = {"top": c[::-1], "bottom": c, "left": c.T[::-1], "right": c.T}[side]     # row 0 is next to the box
    wide = [int(np.ptp(np.flatnonzero(r))) + 1 if r.any() else 0 for r in c]
    wide = wide[max([i + 1 for i, v in enumerate(wide[:8]) if v > 26], default=0):]       # without the box's own outline
    for k in range(3, min(21, len(wide) - 3)):       # wider and wider away from the box, then at once a thin line
        line = min((w for w in wide[k + 1:] if w), default=0)
        if line and wide[k] == max(wide[:k + 4]) and wide[k] >= max(2 * line, line + 4) \
                and min(wide[k + 1:k + 4]) <= max(line + 2, 0.5 * wide[k]):
            return min(wide[:3]) <= 0.6 * wide[k] and wide[k - 2] >= 0.4 * wide[k]
    return False


def _where(x, y, shape):
    v = ("upper", "middle", "lower")[min(2, int(3 * y / shape[0]))]
    h = ("left", "centre", "right")[min(2, int(3 * x / shape[1]))]
    return f"{v} {h} of the page"


def _nets(img, lines, nodes, frames):
    """Drawn lines left when boxes, frames and text are taken away: (ink, [net]); a net is connected ink with the boxes
    it touches {box index: {side: place}}, its loose ends, whether lines cross in it, whether it is dashed, its middle."""
    ink = (cv2.absdiff(img, cv2.medianBlur(img, 31)).max(axis=2) > 40).astype(np.uint8)
    solid = np.zeros_like(ink)
    for b in nodes:
        solid[max(0, b["y0"] - PAD):b["y1"] + PAD, max(0, b["x0"] - PAD):b["x1"] + PAD] = 1
    for l in lines:
        x0, y0, x1, y1 = (max(0, int(v)) for v in l["box"])
        ink[y0:y1, x0:x1] = 0
    raw = ink.copy()
    ring = np.zeros_like(ink)
    cv2.drawContours(ring, [c for c, _ in frames], -1, 1, 2 * PAD + 1)
    ink[ring > 0] = 0
    ink[solid > 0] = 0
    lost = np.zeros_like(ink)
    for k in (np.ones((17, 1), np.uint8), np.ones((1, 17), np.uint8)):    # a line goes on straight through a frame's edge
        lost |= cv2.morphologyEx(ink | solid, cv2.MORPH_CLOSE, k) & (1 - cv2.morphologyEx(solid, cv2.MORPH_CLOSE, k))
    ink |= lost & (ring > 0) & (1 - solid)
    dash = np.zeros_like(ink)
    for k in (np.ones((9, 1), np.uint8), np.ones((1, 9), np.uint8)):      # the gaps of a dashed line
        dash |= cv2.morphologyEx(ink, cv2.MORPH_CLOSE, k) & (1 - ink) & (1 - solid)
    ink |= dash
    thick = cv2.distanceTransform(raw, cv2.DIST_L2, 3)
    _, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    touch = {}
    for j, b in enumerate(nodes):
        x0, y0, x1, y1 = b["x0"], b["y0"], b["x1"], b["y1"]
        for side, a, o, down in (("top", lab[max(0, y0 - PAD - 3):max(0, y0 - PAD), x0:x1], x0, 0),
                                 ("bottom", lab[y1 + PAD:y1 + PAD + 3, x0:x1], x0, 0),
                                 ("left", lab[y0:y1, max(0, x0 - PAD - 3):max(0, x0 - PAD)], y0, 1),
                                 ("right", lab[y0:y1, x1 + PAD:x1 + PAD + 3], y0, 1)):
            for i in np.unique(a[a > 0]):
                touch.setdefault(int(i), {}).setdefault(j, {})[side] = o + int(np.mean(np.nonzero(a == i)[1 - down]))
    out = []
    for i, boxes in touch.items():
        x, y, w, h = (int(v) for v in st[i][:4])
        if max(w, h) < 4:
            continue
        m = np.pad((lab[y:y + h, x:x + w] == i).astype(np.uint8), 1)
        sk = (cv2.ximgproc.thinning(m * 255) > 0).astype(np.uint8)
        ps = np.argwhere(sk) + (y - 1, x - 1)
        if np.median(thick[ps[:, 0], ps[:, 1]]) > 4:                      # the gap between two areas, not a line
            continue
        near = cv2.filter2D(sk, -1, np.ones((3, 3), np.uint8), borderType=cv2.BORDER_CONSTANT) * sk - sk
        at = [(p, nodes[j]["y0"] if s == "top" else nodes[j]["y1"]) if s in ("top", "bottom") else
              (nodes[j]["x0"] if s == "left" else nodes[j]["x1"], p) for j, ss in boxes.items() for s, p in ss.items()]

        def away(ps):                                # not the head or square where the line meets a box
            return [(int(px) + x - 1, int(py) + y - 1) for py, px in ps
                    if all(max(abs(px + x - 1 - ax), abs(py + y - 1 - ay)) > 24 for ax, ay in at)]
        free = away(np.argwhere(near == 1))
        cross = False
        for px, py in away(np.argwhere(near >= 3)):
            cy, cx = py - y + 1, px - x + 1
            c = sk[max(0, cy - 7):cy + 8, max(0, cx - 7):cx + 8].copy()
            c[max(0, min(cy, 7) - 4):min(cy, 7) + 5, max(0, min(cx, 7) - 4):min(cx, 7) + 5] = 0
            cross |= cv2.connectedComponents(c, connectivity=8)[0] > 4
        out.append({"boxes": boxes, "free": free, "cross": cross, "mid": (x + w / 2, y + h / 2), "behind": [],
                    "box": [x, y, x + w, y + h],
                    "dashed": cv2.connectedComponents((1 - dash[y:y + h, x:x + w]) & m[1:-1, 1:-1])[0] > 3})
    return raw, out


def _words_on_lines(nets, lines, nodes):
    """Words that stand on or right beside one drawn line: [(text, net)]. A line cut in two by its own words ("Yes") is
    joined again in `nets`."""
    texts = []                                       # loose text, lines right under each other as one
    for l in sorted(lines, key=lambda l: l["box"][1]):
        x0, y0, x1, y1 = l["box"]
        if not any(ch.isalnum() for ch in l["text"]) or any(b["x0"] < x1 and b["x1"] > x0 and b["y0"] < y1 and b["y1"] > y0 for b in nodes):
            continue
        over = [t for t in texts if min(t[1][2], x1) > max(t[1][0], x0) and abs(y0 - t[1][3]) <= 0.6 * (y1 - y0)]
        if over:
            t, b = over[0][0], over[0][1]
            over[0][:2] = [f"{t} {l['text'].strip()}", [min(b[0], x0), b[1], max(b[2], x1), y1]]
        else:
            texts.append([l["text"].strip(), [x0, y0, x1, y1], y1 - y0])
    for t, (x0, y0, x1, y1), h in texts:             # an end on each side of the words, in one straight line
        ends = [(n, *n["free"][0]) for n in nets if len(n["free"]) == 1]
        for lo, hi, a, mid in ((x0, x1, 1, (y0, y1)), (y0, y1, 2, (x0, x1))):
            one, two = ([e for e in ends if abs(e[a] - edge) <= h / 2 and mid[0] <= e[3 - a] <= mid[1]] for edge in (lo, hi))
            if len(one) == len(two) == 1 and one[0][0] is not two[0][0] and abs(one[0][3 - a] - two[0][3 - a]) <= 3 \
                    and not set(one[0][0]["boxes"]) & set(two[0][0]["boxes"]):
                m, n = one[0][0], two[0][0]
                nets[:] = [k for k in nets if k is not m and k is not n] + [
                    dict(m, boxes={**m["boxes"], **n["boxes"]}, free=[], cross=m["cross"] or n["cross"], dashed=m["dashed"] or n["dashed"],
                         box=[f(m["box"][q], n["box"][q]) for q, f in enumerate((min, min, max, max))])]
                break
    found = []
    for t, b, h in texts:
        near = []
        for n in nets:                               # beside a straight line and within its length
            (x0, y0, x1, y1), w = n["box"], 2 * PAD + 2
            along, across = (0, 1) if y1 - y0 <= w else (1, 0) if x1 - x0 <= w else (None, None)
            if along is not None and b[along] >= n["box"][along] - PAD and b[along + 2] <= n["box"][along + 2] + PAD \
                    and max(b[across] - n["box"][across + 2], n["box"][across] - b[across + 2]) <= h / 2:
                near.append(n)
        if len(near) == 1:
            found.append((t, near[0]))
    return [(t, n) for t, n in found if sum(m is n for _, m in found) == 1]


def _line_key(img, lines):
    """{dashed: meaning} from a key that shows a dashed and a solid line, one under the other and equally long, each
    with its words at the right. Empty when there is no such pair, or more than one."""
    ink = (cv2.absdiff(img, cv2.medianBlur(img, 31)).max(axis=2) > 40).astype(np.uint8)
    ink &= 1 - cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((15, 1), np.uint8))       # not the frame around the key
    whole = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, 9), np.uint8))
    st = cv2.connectedComponentsWithStats(whole, connectivity=8)[2]
    rows = []
    for x, y, w, h, _ in st[1:]:
        if h > 5 or w < 25:
            continue
        for l in lines:
            x0, y0, x1, y1 = l["box"]
            if 0 <= x0 - x - w <= 1.5 * (y1 - y0) and abs(y + h / 2 - (y0 + y1) / 2) <= (y1 - y0) / 4 and w <= 6 * (y1 - y0) \
                    and sum(ch.isalpha() for ch in l["text"]) >= 3:
                parts = cv2.connectedComponents(ink[y:y + h, x:x + w], connectivity=8)[0] - 1
                rows.append((int(x), int(x + w), parts >= 3, l["text"].strip()))
    dashed, solid = ([r for r in rows if r[2] == d] for d in (True, False))
    if len(dashed) != 1 or len(solid) != 1 or max(abs(dashed[0][k] - solid[0][k]) for k in (0, 1)) > 8:
        return {}
    return {True: dashed[0][3], False: solid[0][3]}


def _tree(net, nodes):
    """The one box all others of this net hang on, or None: one line that splits, from the box above to those below
    (or the other way round, or sideways)."""
    sides = {j: next(iter(s)) for j, s in net["boxes"].items()}
    for one, many in (("bottom", "top"), ("top", "bottom"), ("right", "left"), ("left", "right")):
        root = [j for j, s in sides.items() if s == one]
        if len(root) == 1 and all(s == many for j, s in sides.items() if j != root[0]):
            return root[0]
    root = [j for j, s in sides.items() if s == "bottom"]
    if len(root) == 1 and not net["cross"] and all(nodes[j]["y0"] >= nodes[root[0]]["y1"] for j in sides if j != root[0]):
        return root[0]                               # boxes hung sideways on a line that comes down
    return None


def diagram(img, bs, lines):
    """Boxes joined by drawn lines (organisation charts, simple flows). Links [from, to, kind, how it is drawn]:
    'arrow' from leads to to; 'above' from stands above to; 'beside' no direction (arrows at both ends give none). A line that does not clearly join
    boxes is listed as unclear, never read as a link. shortcut: slanted dashed lines and block arrows are not
    followed, they end as unclear or as a box without a line; follow them when a real chart needs it."""
    text = _names(bs, lines)
    if len(text) < 2:
        return None
    nodes = [dict(bs[i], text=t) for i, t in text.items()]
    nodes = [_grow(img, b) for b in nodes if not any(o is not b and o["x0"] >= b["x0"] and o["x1"] <= b["x1"] and o["y0"] >= b["y0"]
                                         and o["y1"] <= b["y1"] for o in nodes)]
    frames = _frames(img, nodes)
    raw, nets = _nets(img, lines, nodes, frames)
    said = _words_on_lines(nets, lines, nodes)
    style = _line_key(img, lines)
    title = {j: f for j, b in enumerate(nodes) for _, f in frames if _sits_on(b, f) and b["y0"] < f["y0"]}
    unclear = []

    def doubt(net, why):
        unclear.append({"where": _where(*net["mid"], img.shape), "boxes": sorted(net["boxes"]), "why": why})
    for t in title:                                  # a line that runs on behind the title of a framed area
        up, down = ([n for n in nets if t in n["boxes"] and s in n["boxes"][t]] for s in ("top", "bottom"))
        if not up or not down:
            continue
        nets = [n for n in nets if n not in up and n not in down]
        a, b = up[0], down[0]
        if len(up) == len(down) == 1 and a is not b and abs(a["boxes"][t]["top"] - b["boxes"][t]["bottom"]) <= 3:
            nets.append({"boxes": {j: s for n in (a, b) for j, s in n["boxes"].items() if j != t}, "free": a["free"] + b["free"],
                         "cross": a["cross"] or b["cross"], "dashed": a["dashed"] or b["dashed"], "mid": a["mid"], "box": a["box"],
                         "behind": [t] + a["behind"] + b["behind"]})
        else:
            for n in up + down:
                doubt(n, "passes behind another box")
    links, both = [], set()
    for n in nets:
        js = list(n["boxes"])
        if any(len(s) != 1 for s in n["boxes"].values()):
            doubt(n, "touches a box on more than one side")
            continue
        if n["free"]:
            doubt(n, "has an end that reaches no box")
            continue
        root = min(js, key=lambda j: (nodes[j]["y0"], nodes[j]["x0"])) if len(js) == 2 else _tree(n, nodes)
        if root is None or len(js) < 2:
            doubt(n, "crosses or joins other lines" if len(js) > 2 else "is broken off or could not be followed")
            continue
        head = {j: _arrow(raw, nodes[j], *next(iter(s.items()))) for j, s in n["boxes"].items()}
        for j in js:
            if j == root:
                continue
            a, b = sorted((root, j), key=lambda k: nodes[k]["y0"])
            upright = nodes[a]["y1"] <= nodes[b]["y0"] and ("bottom" in n["boxes"][a] or "top" in n["boxes"][b])
            if head[root] != head[j]:
                links.append((j, root, "arrow", n) if head[root] else (root, j, "arrow", n))
            elif upright:
                links.append((a, b, "above", n))
            else:
                links.append((*sorted((a, b), key=lambda k: nodes[k]["x0"]), "beside", n))
            if head[root] and head[j]:
                both.add(links[-1][:2])
    # The grid of a chart or a picture, no diagram: numbers joined to numbers, more loose lines than links, three lines
    # between the same two boxes, or lines that run on behind the boxes and end loose on both sides.
    opposite = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
    through = sum(any(opposite[s] in m["boxes"][j] and abs(m["boxes"][j][opposite[s]] - at) <= 2
                      for *_, m in links if j in m["boxes"])
                  for n in nets if n["free"] for j, ss in n["boxes"].items() for s, at in ss.items())
    pairs = [x[:2] for x in links]
    if not links or sum(len(n["free"]) > 0 for n in nets) > len(links) or through > 1 or max(map(pairs.count, pairs)) > 2 \
            or any(sum(ch.isalpha() for ch in nodes[a]["text"] + nodes[b]["text"]) < 3 for a, b in pairs):
        return None
    on = {j for a, b, *_ in links for j in (a, b)}
    # the diagram also holds the boxes without a link: those in a row with a linked box and as high, or in between
    row = [b for b in nodes if any(_overlap(b["y0"], b["y1"], nodes[j]["y0"], nodes[j]["y1"]) and
                                   0.7 < (b["y1"] - b["y0"]) / (nodes[j]["y1"] - nodes[j]["y0"]) < 1.4 for j in on)]
    near = [f for _, f in frames if any(_holds(f, nodes[j]) for j in on)] + [
        dict(zip(("x0", "y0", "x1", "y1"), _extent(row)))]
    part = on | {j for j, b in enumerate(nodes) if any(_holds(f, b) for f in near)}
    unclear = [u for u in unclear if part & set(u["boxes"])]
    part |= {j for u in unclear for j in u["boxes"]}
    for j in part - on:                              # a title may also stand right on the boxes it names
        if j not in title and any(_sits_on(nodes[j], nodes[o]) and nodes[j]["y0"] < nodes[o]["y0"] for o in on):
            title[j] = None
    titles = {j for j in title if j not in on}

    def place(j):
        return round(nodes[j]["y0"] / 10), nodes[j]["x0"]
    alone = sorted(part - on - titles - {j for u in unclear for j in u["boxes"]}, key=place)

    def area(j):
        fs = [t for t, f in title.items() if t != j and (_holds(f, nodes[j]) if f else j in on and _sits_on(nodes[t], nodes[j]))]
        return min(fs, key=lambda t: _area(title[t] or nodes[t])) if fs else None
    name = {j: b["text"] for j, b in enumerate(nodes)}

    def told_apart(j):
        """Boxes with one name: each is told apart by a box it is linked to, else by where it stands."""
        ls = [(a, b, k) for a, b, k, _ in links if j in (a, b)]
        for a, b, k in sorted(ls, key=lambda l: (l[1] != j or l[2] == "beside", l[2] != "beside")):
            o = a if b == j else b
            if name[o] != name[j]:
                how = {"beside": "beside", "above": "below" if b == j else "above", "arrow": "after" if b == j else "leading to"}
                return f"{name[j]} (the box {how[k]} {name[o]})"
        return f"{name[j]} (the box at the {_where((nodes[j]['x0'] + nodes[j]['x1']) / 2, nodes[j]['y0'], img.shape)})"
    label = {}
    for j in sorted(part, key=place):
        t = told_apart(j) if sum(name[o] == name[j] for o in part) > 1 else name[j]
        label[j] = t if t not in label.values() else f"{t}, box {sum(v.startswith(t) for v in label.values()) + 1}"
    areas = {}
    for j in label:
        if area(j) is not None and j not in titles:
            areas.setdefault(name[area(j)], []).append(label[j])
    order = {j: i for i, j in enumerate(label)}
    seen = []
    for a, b, k, n in sorted(links, key=lambda l: (order[l[0]], order[l[1]])):
        drawn = [f"the line passes behind {name[t]}" for t in n["behind"]]
        if style:
            drawn.append(f'{"dashed" if n["dashed"] else "solid"} line, in the key: {style[n["dashed"]]}')
        elif n["dashed"]:
            drawn.append("dashed line")
        drawn += [f"the words '{t}' stand at the line" for t, m in said if m is n] + ["arrows at both ends"] * ((a, b) in both)
        if [label[a], label[b], k, drawn] not in seen:
            seen.append([label[a], label[b], k, drawn])
    return {"links": seen,
            "unclear": [dict(u, boxes=[label[j] for j in u["boxes"]]) for u in unclear],
            "no_link": [label[j] for j in alone], "areas": areas, "bbox": _extent([nodes[j] for j in part])}


def _holds(f, b):
    return f["x0"] <= b["x0"] and f["y0"] <= b["y0"] and f["x1"] >= b["x1"] and f["y1"] >= b["y1"]


def read(img, lines):
    """img: RGB array of the upright page; lines: its OCR lines. Only the layouts that were found."""
    bs = find_boxes(img, lines)
    found = {"colour_matrix": colour_matrix(bs, lines), "timeline": timeline(img, bs, lines), "blocks": blocks(bs)}
    import colour_table                  # it uses the helpers above
    if not found["colour_matrix"] and lines:                             # a key of swatches smaller than any cell
        found["colour_matrix"] = colour_matrix(bs + colour_table.swatches(img, bs, lines), lines)
    found["colour_table"] = colour_table.table(img, bs, lines)
    if not any(found.values()):
        found["diagram"] = diagram(img, bs, lines)
    if not any(found.values()):
        import figure_values             # it uses the helpers above
        found["values"] = figure_values.values(img, bs, lines)
    return {k: v for k, v in found.items() if v}
