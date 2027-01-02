"""Values of an infographic and the names they belong to: bubbles, tiles and rings (geometry only, see visual_read).
A reader links a value to a name when both stand in one shape, when a drawn line joins them, when every value of the
figure has its own name on the same side, or when the colour key names each shape. What stands in one shape is sure by
itself, and so is a name that is clearly the only one beside its shape or has its colour (shape_text). Every other way
must hold for ALL values of the figure. A value or name without a sure partner is listed with its place."""
import re
import cv2
import numpy as np
import shape_text as S
import visual_read as V

_NUM = r"[(+\-\u2212]?\s?[£$€]?\s?\d[\d,]*(?:\.\d+)?\s?(?:%|bn|m|k|million|billion)?\)?"
_VALUE = re.compile(rf"{_NUM}(?:\s*\(\s?{_NUM}\))?", re.I)          # 7.0, £3m, 12%, 7.0 (3.5)
_YEAR = re.compile(r"(?:19|20)\d\d")
_MONEY = r"(?:[£$€]\s?['\u2019]?(?:000s?|bn|m|k|billion|million|thousand)|(?:EUR|GBP|USD)\b)"
_PERIOD = r"\b(?:19|20)\d\d(?:\s?[-/\u2013]\s?\d{2,4})?\b"
# what a figure says about its numbers: a unit in brackets or after "in", what a bracket means, a bracket with an amount and its year
_SAYS = re.compile(rf"\((?:in\s)?(?:{_MONEY}|%|[a-z]+s)\)|\b(?:in|all figures)\s(?:{_MONEY}|thousands|millions|billions|per ?cent|%)"
                   rf"|\b(?:brackets?|parenthes[ei]s)\b|{_MONEY}\W|\((?:{_PERIOD}[\s:=]+[£$€]?\d[^()]*|[£$€\-]*\d[\d,.]*\s?(?:%|bn|m|k)?[\s,]+(?:in\s)?{_PERIOD})\)", re.I)


def _is_value(t):
    return bool(_VALUE.fullmatch(t.strip())) and not _YEAR.fullmatch(t.strip())


def _h(p):
    return p["box"][3] - p["box"][1]


def _pieces(lines, shapes=(), signs=False):
    """The OCR lines, cut where the gap between two words is wider than a line is high (two columns read as one line)
    and where the words go on in another shape. signs: a dash or another sign alone is a text too."""
    def home(w):
        x, y = (w["box"][0] + w["box"][2]) / 2, (w["box"][1] + w["box"][3]) / 2
        return min((V._area(s), k) for k, s in [(-1, dict(x0=-1e6, y0=-1e6, x1=1e6, y1=1e6)), *enumerate(shapes)]
                   if s["x0"] <= x <= s["x1"] and s["y0"] <= y <= s["y1"])[1]
    out = []
    for l in lines:
        runs = []
        for w in (w for w in (l["words"] if "words" in l and l["words"] else []) if w["text"].strip()):
            if runs and w["box"][0] - runs[-1][-1]["box"][2] <= _h(l) and home(w) == home(runs[-1][-1]):
                runs[-1].append(w)
            else:
                runs.append([w])
        cut = [{"text": " ".join(w["text"].strip() for w in r), "box": [r[0]["box"][0], l["box"][1], r[-1]["box"][2], l["box"][3]]}
               for r in runs] if len(runs) > 1 else [{"text": l["text"].strip(), "box": list(l["box"])}]
        out += [p for p in cut if any(ch.isalnum() for ch in p["text"]) or signs and p["text"]]
    return out


def _clusters(ps):
    """Lines that stand right under each other, as one text each."""
    out = []
    for p in sorted(ps, key=lambda p: (p["box"][1], p["box"][0])):
        for c in out:
            b, h = c["box"], max(c["h"], _h(p))
            # a line without tall letters ("care") has a lower box: its top is taken where the other line's would be
            if min(b[2], p["box"][2]) > max(b[0], p["box"][0]) and abs(p["box"][3] - h - b[3]) <= 0.6 * h and _aligned(b, p["box"], 0.6 * _h(p)) \
                    and S.same_ink(c["ink"], p["ink"]):
                c["text"], c["h"] = c["text"] + " " + p["text"], h
                c["box"] = [min(b[0], p["box"][0]), b[1], max(b[2], p["box"][2]), max(b[3], p["box"][3])]
                break
        else:
            out.append({"text": p["text"], "box": list(p["box"]), "ink": p["ink"], "h": _h(p)})
    return out


def _aligned(a, b, tol, axis=0):
    """Same centre, same start or same end along the axis."""
    d0, d1 = a[axis] - b[axis], a[axis + 2] - b[axis + 2]
    return min(abs(d0 + d1) / 2, abs(d0), abs(d1)) <= tol


def _shapes(img, bs, pieces):
    """Discs and rings, and tiles of one size that stand apart: [{x0, y0, x1, y1, rgb, round}], the outermost of each."""
    g = cv2.morphologyEx(img, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).max(axis=2)
    _, lab, st, _ = cv2.connectedComponentsWithStats((g < V.EDGE).astype(np.uint8), connectivity=4)
    out = []
    for i in np.flatnonzero((st[:, 2] >= 10) & (np.abs(st[:, 2] - st[:, 3]) <= np.maximum(2, 0.08 * st[:, 2]))
                            & (st[:, 2] <= 0.6 * img.shape[1])):
        if i == 0:
            continue
        x, y, w, h = (int(v) for v in st[i][:4])
        m = (lab[y:y + h, x:x + w] == i).astype(np.uint8)
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        c = max(cs, key=cv2.contourArea)
        full = np.pi / 4 * (w - 1) * (h - 1)
        # a disc fills pi/4 of its square (a square 1.27 times that, a diamond 0.64); a small one loses a little to the pixels
        if not 0.88 <= cv2.contourArea(c) / full <= 1.07 or cv2.contourArea(cv2.convexHull(c)) > 1.08 * full:
            continue
        rgb = tuple(int(v) for v in np.median(img[y:y + h, x:x + w][m > 0], axis=0))
        out.append({"x0": x, "y0": y, "x1": x + w, "y1": y + h, "rgb": rgb, "round": True, "text": ""})
    tiles = [dict(b, round=False, text="") for b in bs]
    kept = []
    for b in tiles:
        same = [o for o in tiles if abs((o["x1"] - o["x0"]) - (b["x1"] - b["x0"])) <= 6 and abs((o["y1"] - o["y0"]) - (b["y1"] - b["y0"])) <= 6]
        # cells of a table and parts of a bar touch a neighbour of any size
        apart = all(o is b or V._holds(o, b) or V._holds(b, o) or max(o["x0"] - b["x1"], b["x0"] - o["x1"], o["y0"] - b["y1"],
                                                                      b["y0"] - o["y1"]) > 2 * V.PAD for o in tiles)
        kept.append((b, len(same), apart))
    # a wider or higher tile of the same grid: apart too, and it starts and ends in line with
    # others, or starts in line with one and has its height or width
    def in_line(b, os):
        at = {q: [o for o in os if abs(b[q] - o[q]) <= 6] for q in ("x0", "x1", "y0", "y1")}
        return bool(at["x0"] and at["x1"] or at["y0"] and at["y1"]) or any(
            abs(o[q + "1"] - o[q + "0"] - b[q + "1"] + b[q + "0"]) <= 6 for p, q in (("x0", "y"), ("y0", "x")) for o in at[p])
    grid = [b for b, n, apart in kept if n >= 2 and apart]
    grid += [b for b, n, apart in kept if n < 2 and apart and in_line(b, grid)]
    out += grid if len(grid) >= 3 else []
    out = [s for s in out if not any(o is not s and V._holds(o, s) and V._area(o) > V._area(s)
                                     and (abs(o["x0"] + o["x1"] - s["x0"] - s["x1"]) <= 6 and abs(o["y0"] + o["y1"] - s["y0"] - s["y1"]) <= 6)
                                     for o in out)]
    # the hole of a letter is no shape
    return [s for s in out if not any(p["box"][0] <= s["x0"] and p["box"][2] >= s["x1"] and p["box"][1] <= s["y0"]
                                      and p["box"][3] >= s["y1"] for p in pieces)]


def _away(box, s):
    """Distance from a text to the edge of a shape, 0 when they touch."""
    if s["round"]:
        r = (s["x1"] - s["x0"]) / 2
        cx, cy = s["x0"] + r, (s["y0"] + s["y1"]) / 2
        dx, dy = max(box[0] - cx, cx - box[2], 0), max(box[1] - cy, cy - box[3], 0)
        return max(0.0, (dx * dx + dy * dy) ** 0.5 - r)
    return _gap(box, [s["x0"], s["y0"], s["x1"], s["y1"]])


def _gap(a, b):
    return (max(a[0] - b[2], b[0] - a[2], 0) ** 2 + max(a[1] - b[3], b[1] - a[3], 0) ** 2) ** 0.5


def _pairs(n, m, dist, unit):
    """{i: j} when each i has its own j that is clearly the nearest, seen from both sides; None when any i has not.
    Clear: every other one is at least twice as far. Under a quarter of a line distances count as equal, since the
    box that OCR gives a text has a margin of about that size."""
    out = {}
    for i in range(n):
        ds = sorted((dist(i, j), j) for j in range(m))
        if not ds or ds[0][0] > 1.5 * unit:
            return None
        d, j = ds[0]
        others = [x for x, _ in ds[1:2]] + [dist(k, j) for k in range(n) if k != i]
        if any(x < 2 * max(d, unit / 4) for x in others):
            return None
        out[i] = j
    return out if len(set(out.values())) == n else None


def _side(anchors, names, unit):
    """{anchor: name} when every anchor has its clearly nearest name on the same side and lined up the same way."""
    got = _pairs(len(anchors), len(names), lambda i, j: _gap(anchors[i], names[j]["box"]), unit)
    if got is None:
        return None

    def side(i, j):
        a, b = anchors[i], names[j]["box"]
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        return {s for s, ok, axis in (("above", cy < a[1], 0), ("below", cy > a[3], 0), ("left", cx < a[0], 1), ("right", cx > a[2], 1))
                if ok and _aligned(a, b, 0.5 * unit, axis)}
    return got if set.intersection(*(side(i, j) for i, j in got.items())) else None


def _joined(img, lines, anchors, names, others, unit):
    """{anchor: name} when one drawn line joins each anchor to a name of its own; None when any anchor has none or two."""
    def node(b):
        return dict(zip(("x0", "y0", "x1", "y1"), (int(v) for v in b)))
    e = unit / 2                                     # such a line stops a little before the words
    nodes = [node(b) for b in anchors] + [node([n["box"][0] - e, n["box"][1] - e, n["box"][2] + e, n["box"][3] + e]) for n in names] + others
    _, nets = V._nets(img, lines, nodes, [])
    a, out = len(anchors), {}
    for n in nets:
        js = sorted(n["boxes"])
        if not any(j < a for j in js) or not any(a <= j < a + len(names) for j in js):
            continue
        if len(js) != 2 or n["free"] or n["cross"] or js[0] in out:
            return None
        out[js[0]] = js[1] - a
    return out if len(out) == a and len(set(out.values())) == a else None


_LABEL = re.compile(rf"([^\W_].*?)\s?[,:;]\s?({_NUM}%)", re.I)


def _rings(img, lines, ps, unit):
    """[{items, bbox}] of rings with a value in the middle, one entry for each row of rings. The names stand on one and the
    same side of all rings, one for each; a number right above a ring is said with it."""
    got = []
    for s in _shapes(img, [], ps):
        x, y, r = (s["x0"] + s["x1"]) / 2, (s["y0"] + s["y1"]) / 2, (s["x1"] - s["x0"]) / 2
        inside = [p for p in ps if max(abs((p["box"][0] + p["box"][2]) / 2 - x), abs((p["box"][1] + p["box"][3]) / 2 - y)) < 0.7 * r]
        if len(inside) != 1 or not (_is_value(inside[0]["text"]) or inside[0]["text"].upper() == "N/A"):
            continue
        ends = []                                    # where the colour of the hole comes back: the outer edge of the ring
        for a in np.arange(24) * np.pi / 12:
            far = np.arange(r + 3, 2.5 * r)
            xs, ys = (x + far * np.cos(a)).astype(int), (y + far * np.sin(a)).astype(int)
            ok = (xs >= 0) & (ys >= 0) & (xs < img.shape[1]) & (ys < img.shape[0])
            like = np.abs(img[ys[ok], xs[ok]].astype(int) - s["rgb"]).max(axis=1) < 20
            hit = np.flatnonzero(like[:-2] & like[1:-1] & like[2:])
            ends.append(far[hit[0]] if len(hit) else 9e9)
        out = float(np.median(ends))
        if out < 2.4 * r:
            got.append({"x": x, "y": y, "hole": r, "r": out, "ring": out > 1.15 * r, "value": inside[0]["text"]})
    rings = [g["r"] for g in got if g["ring"]]
    if len(got) < 2 or not rings or max(rings) > 1.08 * min(rings) or max(g["hole"] for g in got) > 1.08 * min(g["hole"] for g in got):
        return []
    for g in got:                                    # an empty ring is only an outline: as large as the others
        g["r"] = g["r"] if g["ring"] else max(rings)
    held = lambda p: any(np.hypot((p["box"][0] + p["box"][2]) / 2 - g["x"], (p["box"][1] + p["box"][3]) / 2 - g["y"]) < g["r"] for g in got)
    out = [p for p in ps if not held(p)]
    words = [p for p in out if not any(ch.isdigit() for ch in p["text"]) and sum(ch.isalpha() for ch in p["text"]) >= 2 and len(p["text"].split()) <= 6]

    def at(g, b, side):
        x, y, axis = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, side in ("left", "right")
        gap = {"right": b[0] - g["x"], "left": g["x"] - b[2], "below": b[1] - g["y"], "above": g["y"] - b[3]}[side] - g["r"]
        return -unit <= gap <= 1.5 * unit and abs((y - g["y"]) if axis else (x - g["x"])) <= g["r"] * (1 if axis else 0.6)
    ways = []
    for side in ("right", "left", "below", "above"):
        each = [[p for p in words if at(g, p["box"], side)] for g in got]
        if all(len(e) == 1 for e in each) and len({id(e[0]) for e in each}) == len(got):
            ways.append([e[0] for e in each])
    if len(ways) != 1:
        return []
    rows = []
    for g, n in sorted(zip(got, ways[0]), key=lambda q: (q[0]["y"], q[0]["x"])):
        over = [p for p in out if any(ch.isdigit() for ch in p["text"]) and at(g, p["box"], "above")]
        box = [f(v) for f, v in ((min, [g["x"] - g["r"], n["box"][0]]), (min, [g["y"] - g["r"], n["box"][1]] + [p["box"][1] for p in over]),
                                 (max, [g["x"] + g["r"], n["box"][2]]), (max, [g["y"] + g["r"], n["box"][3]]))]
        item = {"name": n["text"], "value": g["value"], "above": " ".join(p["text"] for p in over)}
        if rows and abs(rows[-1]["y"] - g["y"]) < g["r"]:
            rows[-1]["items"].append(item)
            rows[-1]["bbox"] = [f(a, b) for f, a, b in zip((min, min, max, max), rows[-1]["bbox"], box)]
        else:
            rows.append({"y": g["y"], "items": [item], "bbox": box})
    return [{"how": "the value stands in a ring, its name beside the ring", "items": r["items"], "bbox": [float(v) for v in r["bbox"]]} for r in rows]


def named(img, lines):
    """Figures whose values are named by print alone: rings with a name each, and labels "name, 12%" whose names a colour key
    prints once more."""
    lines = [l for l in lines if "score" not in l or l["score"] >= 0.5]
    ps = _pieces(lines)
    if not ps:
        return []
    out = _rings(img, lines, ps, float(np.median([_h(p) for p in ps])))
    plain = lambda t: re.sub(r"[^\w+]+", "", t).lower()
    labels = [(m, l) for l in lines for m in [_LABEL.fullmatch(l["text"].strip())] if m]
    keys = {plain(p["text"]) for p in ps}
    labels = [(m, l) for m, l in labels if plain(m[1]) in keys]
    if len(labels) >= 3 and len({plain(m[1]) for m, _ in labels}) == len(labels):
        out.append({"how": "name and value printed as one label", "items": [{"name": m[1], "value": m[2], "above": ""} for m, _ in labels],
                    "bbox": [float(f(l["box"][q] for _, l in labels)) for q, f in enumerate((min, min, max, max))]})
    return out


def values(img, bs, lines):
    # a line more likely misread than not (an icon taken for "8") is no value and no name; the page text still has it
    lines = [l for l in lines if "score" not in l or l["score"] >= 0.5]
    ps = _pieces(lines)
    shapes = _shapes(img, bs, ps)
    if len(shapes) < 3:
        return None
    ps = [dict(p, ink=S.ink(img, p["box"])) for p in _pieces(lines, shapes)]
    texts = [[] for _ in shapes]
    out_ps = []
    for p in ps:
        b = p["box"]
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        held = [k for k, s in enumerate(shapes) if s["x0"] <= cx <= s["x1"] and s["y0"] <= cy <= s["y1"]
                and b[0] >= s["x0"] - 8 and b[2] <= s["x1"] + 8]
        if held:
            texts[min(held, key=lambda k: V._area(shapes[k]))].append(p)
        else:
            out_ps.append(p)
    for k, s in enumerate(shapes):                      # a frame around several shapes with a text is no tile
        if texts[k] and sum(bool(texts[o]) and V._holds(s, x) for o, x in enumerate(shapes) if o != k) > 1:
            out_ps += texts[k]
            texts[k] = []
    items, bare, spent, unread = [], [], set(), []      # named inside their shape; shapes that hold only a value
    for k, inside in enumerate(texts):
        inside.sort(key=lambda p: (p["box"][1] + p["box"][3], p["box"][0]))
        if not inside:
            continue
        spent.add(k)
        got = S.inside(inside, _is_value)
        if got and got[0]:
            items.append({"shape": k, "name": got[0], "value": got[1], "how": "in one shape"})
        elif got:
            bare.append((k, got[1]))
        else:
            unread.append((k, " ".join(p["text"] for p in inside)))
    valued = [shapes[i["shape"]] for i in items] + [shapes[k] for k, _ in bare]
    unread = [(k, t) for k, t in unread if any(s["round"] == shapes[k]["round"] and abs(s["y1"] - s["y0"] - shapes[k]["y1"] + shapes[k]["y0"]) <= 6
                                              for s in valued)]      # of the kind that holds the values
    unit = float(np.median([_h(p) for p in ps]))
    inks = [p["ink"] for p in out_ps if p["ink"] and any(_away(p["box"], shapes[k]) <= 3 * unit for k, _ in bare)]
    if len(inks) > 1 and all(S.same_ink(inks[0], c) for c in inks):
        for p in out_ps:
            p["ink"] = None                             # one colour for all names says nothing about any of them
    names = [c for c in _clusters([p for p in out_ps if not _is_value(p["text"])]) if sum(ch.isalpha() for ch in c["text"]) >= 2]
    free = [k for k in range(len(shapes)) if k not in spent and max(abs(a - b) for a, b in zip(
        shapes[k]["rgb"], np.median(img.reshape(-1, 3), axis=0))) > 25]
    loose = [p for p in out_ps if _is_value(p["text"]) and any(_away(p["box"], shapes[k]) <= 4 * unit for k in free)]
    sure, meaning, own = True, {}, {}
    if loose:                                           # values printed beside their shapes, each with its name
        # shortcut: names beside values only when no shape holds a bare value; both kinds in one figure stay unnamed
        named = _side([p["box"] for p in loose], names, unit) if not bare else None
        groups = [dict(text="", box=[f(p["box"][q], names[named[i]]["box"][q]) for q, f in enumerate((min, min, max, max))])
                  for i, p in enumerate(loose)] if named else [dict(p) for p in loose]
        at = _pairs(len(loose), len(free), lambda i, j: _away(groups[i]["box"], shapes[free[j]]), unit)
        if at is None and not items and not bare and len(loose) < 3:
            return None
        if at is None and not named:
            return None                                 # neither names nor shapes fit the values: no such figure
        sure = named is not None and at is not None
        for i, p in enumerate(loose):
            items.append({"shape": free[at[i]] if at else None, "name": names[named[i]]["text"] if named else "",
                          "value": p["text"], "how": "printed together", "box": groups[i]["box"]})
    if bare:
        boxes = [[shapes[k][q] for q in ("x0", "y0", "x1", "y1")] for k, _ in bare]
        others = [shapes[k] for k in range(len(shapes)) if k not in {b for b, _ in bare}]
        named, how = _joined(img, lines, boxes, names, others, unit), "joined by a line"
        if named is None:
            named, how = _side(boxes, names, unit), "all names on the same side"
            tints = [S.tint(img, shapes[k]) for k, _ in bare]
            if named and any(names[j]["ink"] and not S.same_ink(names[j]["ink"], tints[i]) and any(
                    S.same_ink(names[j]["ink"], t) for t in tints) for i, j in named.items()):
                named = None                            # a name printed in the colour of another shape
        for i, (k, v) in enumerate(bare):
            items.append({"shape": k, "name": names[named[i]]["text"] if named else "", "value": v, "how": how,
                          "box": V._extent([shapes[k], dict(zip(("x0", "y0", "x1", "y1"), names[named[i]]["box"]))]) if named else boxes[i]})
        own = S.beside(img, {k for k, _ in bare}, shapes, names, _away, unit)
        if named:                                       # when a value of the figure stands apart: those that both ways agree on
            own = {k: j for i, j in named.items() for k in [bare[i][0]] if k in own and own[k] == j}
        else:                                           # not one way for all of them: each that is sure by itself
            for i in items:
                if i["shape"] in own:
                    n = names[own[i["shape"]]]
                    i.update(name=n["text"], how="the only name beside it or in its colour", box=V._extent([dict(zip(("x0", "y0", "x1", "y1"), q)) for q in (i["box"], n["box"])]))
        sure = sure and named is not None
    used = {i["shape"] for i in items}
    key = V._key([shapes[k] for k in free if k not in used] + [b for b in bs if not b["text"]], ps) or []
    for i in items:
        if i["shape"] is not None:
            hit = [k[1] for k in key if V._near(k[0], shapes[i["shape"]]["rgb"])]
            meaning[id(i)] = hit[0] if len(hit) == 1 else None
    of_key = [meaning[id(i)] for i in items if id(i) in meaning]
    if bare and not loose and named is None and not own and len(bare) == len(items) and len(key) == len(items) and None not in of_key \
            and len(set(of_key)) == len(items):         # a key with one colour for each shape names them
        for i in items:
            i["name"], i["how"] = meaning[id(i)], "by the colour key"
        meaning, sure = {}, True
    main = [i["value"].split("; also printed there")[0] for i in items]
    nums = [re.sub(r"(?<=\d)\s+[^\W\d].*", "", v) for v in main]
    if not any(i["name"] for i in items) and 2 * sum(map(_is_value, main)) < len(items):
        return None                                     # "4 Mill Lane": numbers in words, none of them the value of anything
    if not items or len(items) + len(unread) < 3 or len({i["shape"] for i in items} | {k for k, _ in unread}) < 3 and sure or \
            all(v.isdigit() for v in nums) and sorted(map(int, nums)) == list(range(min(map(int, nums)), min(map(int, nums)) + len(nums))):
        return None                                     # 1, 2, 3 are the numbers of steps, not values
    for i in items:
        s = shapes[i["shape"]] if i["shape"] is not None else None
        b = i["box"] if "box" in i else None
        i["at"] = V._extent([dict(zip(("x0", "y0", "x1", "y1"), q)) for q in (b, [s[c] for c in ("x0", "y0", "x1", "y1")] if s else None) if q])
    box = [f(i["at"][q] for i in items) for q, f in enumerate((min, min, max, max))]
    inside = [p for p in ps if box[0] <= (p["box"][0] + p["box"][2]) / 2 <= box[2] and box[1] <= (p["box"][1] + p["box"][3]) / 2 <= box[3]]
    taken = [i["value"] for i in items]
    if sum(_is_value(p["text"]) for p in inside) > len(items):
        sure = False                                    # a value of the figure that belongs to none of its shapes
    # the words that say what the numbers are: in the figure, or within three lines above or below it
    says = [p["text"] for p in sorted(ps, key=lambda p: p["box"][1]) if _SAYS.search(p["text"]) and p["text"] not in taken and (
        p in inside or min(p["box"][2], box[2]) > max(p["box"][0], box[0]) and (
            0 <= box[1] - p["box"][3] <= 3 * unit or 0 <= p["box"][1] - box[3] <= 3 * unit))]
    items.sort(key=lambda i: (round(i["at"][1] / unit), i["at"][0]))

    def full(i):
        return i["name"], meaning[id(i)] if id(i) in meaning else None
    alone = [i for i in items if i["how"] == "in one shape" or i["shape"] in own]      # sure without the others
    if len({full(i) for i in items}) < len(items):
        sure = False                                    # two values under one name: nothing tells them apart
    good = items if sure else [i for i in alone if sum(full(o) == full(i) for o in items) == 1]
    left = [j for j, n in enumerate(names) if j not in own.values() and len(n["text"].split()) <= 12       # longer: a sentence
            and any(_away(n["box"], shapes[k]) <= 3 * unit for k, _ in bare)] if bare and named is None else []
    where = lambda b: V._where((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, img.shape)
    return {"items": [{"name": i["name"], "value": i["value"], "how": i["how"], "key": full(i)[1]} for i in good],
            "unsure": [[i["value"] + f" (printed with it: {i['name']})" * (i in alone), where(i["at"])]
                       for i in items if not any(i is g for g in good)],
            "loose": [[names[j]["text"], where(names[j]["box"])] for j in left] + [
                [t, where([shapes[k][q] for q in ("x0", "y0", "x1", "y1")])] for k, t in unread],
            "says": says, "bbox": [float(v) for v in box]}
