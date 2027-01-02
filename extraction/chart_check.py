"""A chart as read by the local model (rows "name | value | value"), held against the page.

The model names the series and the periods well but can invent or swap a value, so nothing it says is taken on its word:
  names     the periods (or groups) are found on the page, printed along one line: that is the axis
  numbers   a value counts when it is printed beside its own period
  series    the number stands in, has, or stands nearest to the colour the legend gives its series
A chart that prints no numbers is measured from its bars or lines against the numbers of its scale instead, and only a
value the measurement confirms is given, as "about". What fails is not a reading: the chart stays "not read".

check(rows, box, lines, img) -> {"axis", "series", "rows", "how", "left_over"} or None.
"""
import math, re, statistics

import tables_rebuild as T

MIN_FOUND = 0.8      # share of the periods, and of the values, that must be found on the page
NEAR = 45            # colours closer than this are one colour
ABOUT = 0.03         # a measured value agrees when within 3% of the scale


def _norm(s):
    return re.sub(r"[^a-z0-9%£$€&]+", "", (s or "").lower()).replace("l", "i")      # a capital I is read as l: "lsland"


def number(text):
    """The number a text prints; brackets are minus. None if it is not one number."""
    t = (text or "").strip().replace(",", "").replace("\u2212", "-").replace("\u2013", "-")
    m = re.fullmatch(r"(\()?\s*(-)?\s*[£$€]?\s*(\d+(?:\.\d+)?)\s*(?:%|bn|m|k)?\s*(\))?", t, re.I)
    if not m or bool(m.group(1)) != bool(m.group(4)):
        return None
    return -float(m.group(3)) if m.group(1) or m.group(2) else float(m.group(3))


def _join(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _mid(b, k):
    return (b[k] + b[k + 2]) / 2


def find(name, lines):
    """Every place this name is printed, also over several lines, one under the other."""
    want, out = _norm(name), []

    def go(rest, box, seen):
        for n, ws in enumerate(lines):
            if n in seen or box is not None and not (
                    0 < _mid(ws[0][1], 1) - _mid(box, 1) and ws[0][1][1] - box[3] < 0.8 * (ws[0][1][3] - ws[0][1][1])):
                continue
            for i in range(len(ws)):
                text, b = "", None
                for w, wb in ws[i:]:
                    text, b = text + _norm(w), wb if b is None else _join(b, wb)
                    if not rest.startswith(text) or not text:
                        break
                    if box is not None and min(b[2], box[2]) <= max(b[0], box[0]):
                        continue
                    whole = b if box is None else _join(box, b)
                    if text == rest:
                        out.append(whole)
                    elif len(seen) < 3 and w is ws[-1][0] and len(text) > 2:
                        go(rest[len(text):], whole, seen | {n})
    if want:
        go(want, None, frozenset())
    return out


def _axis(names, lines):
    """(k, places): the names stand in this order along x (k=0) or y (k=1). A name not found is None. Else None."""
    spots = [find(n, lines) for n in names]
    best = None
    for k in (0, 1):
        for anchor in (b for s in spots for b in s):
            tall = min(anchor[3] - anchor[1], anchor[2] - anchor[0])      # the height of the letters, also of a name printed sideways
            # names in one row are level at the top line; names in one column end or start at one edge
            level = [[b for b in s if (abs(b[1] - anchor[1]) <= 0.7 * tall if k == 0 else
                                       min(abs(b[2] - anchor[2]), abs(b[0] - anchor[0])) <= 0.7 * tall)] for s in spots]
            got = [s[0] if s else None for s in level]
            at = [_mid(b, k) for b in got if b]
            order = all(a < b for a, b in zip(at, at[1:])) or all(a > b for a, b in zip(at, at[1:]))
            if len(at) < 3 or len(at) < MIN_FOUND * len(names) or not order:
                continue
            step = statistics.median(abs(b - a) for a, b in zip(at, at[1:]))
            if any(abs(b - a) > 2.6 * step for a, b in zip(at, at[1:])) or step < (0.8 if tall < anchor[3] - anchor[1] else 1.2) * tall:
                continue
            if best is None or len(at) > best[0]:
                best = (len(at), k, got, step)
    if best is None:
        return None
    _, k, got, step = best
    at = [_mid(b, k) if b else None for b in got]
    known = [i for i, a in enumerate(at) if a is not None]
    sign = 1 if at[known[-1]] > at[known[0]] else -1
    for i, a in enumerate(at):          # one unread name between read ones: its place is known
        if a is None:
            j = min(known, key=lambda j: abs(j - i))
            at[i] = at[j] + sign * step * (i - j)
    return k, at, step, [b for b in got if b]


def _swatch(img, name_box):
    """The colour the legend prints just left of a series name, and whether it is a line rather than a block. Letters
    have thin strokes, so only a solid patch or a long level run counts (word boxes can start inside the word)."""
    import numpy as np
    h = name_box[3] - name_box[1]
    y0, y1 = int(name_box[1]), int(name_box[3]) + 1
    x0, x1 = max(0, int(name_box[0] - 4.5 * h)), int(name_box[0] + 0.3 * h)
    part = img[y0:y1, x0:x1].astype(int)
    if x1 - x0 < 5 or y1 - y0 < 5:
        return None
    ground = np.median(img[y0:y1, x0:int(name_box[2])].reshape(-1, 3), axis=0)
    runs = []                            # (row, start, end) of level runs of one colour that is not the ground's
    for y, row in enumerate(part):
        s = 0
        for x in range(1, len(row) + 1):
            if x == len(row) or np.abs(row[x] - row[s]).max() > 12:
                if x - s >= 0.35 * h and np.abs(row[(s + x) // 2] - ground).max() > 18:
                    runs.append((y, s, x))
                s = x
    marks = []                           # runs of neighbouring rows over the same place
    for r in runs:
        m = next((m for m in marks if r[0] - m[-1][0] <= 1 and min(r[2], m[-1][2]) > max(r[1], m[-1][1])), None)
        if m is None:
            marks.append([r])
        else:
            m.append(r)
    good = []
    for m in marks:
        wide, tall = max(r[2] for r in m) - min(r[1] for r in m), len(m)
        if tall >= 0.35 * h and wide <= 3 * tall or wide >= 1.2 * h:
            good.append((max(r[2] for r in m), wide, tall, m))
    if not good:
        return None
    end, wide, tall, m = max(good, key=lambda g: g[0])
    # a scan blurs the edge of a mark into a paler rim of its own: of the marks that touch, a block is the largest one, a
    # line the one furthest from the ground
    def edges(q):
        return min(r[1] for r in q), max(r[2] for r in q), q[0][0], q[-1][0]
    a0, a1, b0, b1 = edges(m)
    touch = [q for q in marks for c0, c1, d0, d1 in [edges(q)] if c0 <= a1 + 3 and c1 >= a0 - 3 and d0 <= b1 + 2 and d1 >= b0 - 2]
    left, right = min(edges(q)[0] for q in touch), max(edges(q)[1] for q in touch)
    high = max(edges(q)[3] for q in touch) - min(edges(q)[2] for q in touch) + 1
    if right - left >= 1.2 * h and high < 0.4 * (right - left):
        wide, tall = right - left, high
        m = [max((r for q in touch for r in q if r[2] - r[1] >= 0.5 * wide), default=max(m, key=lambda r: r[2] - r[1]),
                 key=lambda r: np.abs(np.median(part[r[0], r[1]:r[2]], axis=0) - ground).max())]
    else:
        m = max(touch, key=lambda q: sum(r[2] - r[1] for r in q))
        wide, tall = max(r[2] for r in m) - min(r[1] for r in m), len(m)
    y, a, b = max(m, key=lambda r: r[2] - r[1])
    line = bool(wide >= 1.2 * h and tall < 0.4 * wide)
    seen = part[y, a:b] if line else np.concatenate([part[r[0], r[1]:r[2]] for r in m])
    return tuple(int(v) for v in np.median(seen, axis=0)), line


def _same(rgb, colours):
    """The one of these colours a pixel has, or None."""
    d = sorted((max(abs(int(a) - b) for a, b in zip(rgb, c)), j) for j, c in enumerate(colours))
    return d[0][1] if d and d[0][0] < NEAR and (len(d) == 1 or d[1][0] > d[0][0] + 8) else None


def _has(part, c):
    """Which pixels have this colour. A grey one (grid line, letter edge) is none of a coloured series."""
    import numpy as np
    m = np.abs(part - np.array(c)).max(axis=2) < NEAR
    return m & (np.ptp(part, axis=2) > 0.5 * (max(c) - min(c))) if max(c) - min(c) > 40 else m


def _series_of(img, box, colours, k, at, scale, value, span=None):
    """Which series the printed number belongs to by the colours: inside a bar, by its own colour, on the bar beside it,
    or nearest line. None when the page does not say."""
    import numpy as np
    x0, y0, x1, y1 = (int(v) for v in box)
    H, W = img.shape[:2]
    part = img[max(0, y0):y1, max(0, x0):x1].reshape(-1, 3)
    if not len(part):
        return None
    ground = np.median(part, axis=0)
    hit = _same(ground, colours)
    if hit is not None and np.ptp(ground) + abs(255 - ground.max()) > 12:
        return hit
    # its own colour: that of the strokes' middles; their edges are blends that look like a paler series
    away = np.abs(part.astype(int) - ground).max(axis=1)
    core = np.median(part[away >= 0.8 * away.max()], axis=0) if away.max() > 60 else ground
    if core.max() - core.min() > 40:
        j = _same(core, colours)
        if j is not None and max(colours[j]) - min(colours[j]) > 40:
            return j
    # the bar right beside it, towards the zero line
    tall = y1 - y0
    cx, cy = int(_mid(box, 0)), int(_mid(box, 1))
    path = [(cx, y) for y in range(y1, min(H, y1 + tall))] if k == 0 else [(x, cy) for x in range(x0 - 1, max(0, x0 - tall), -1)]
    if value is not None and value < 0 and k == 0:
        path = [(cx, y) for y in range(y0 - 1, max(0, y0 - tall), -1)]
    run = []
    for x, y in path:
        j = _same(img[y, x], colours)
        run = run + [j] if j is not None and (not run or run[-1] == j) else [j] if j is not None else []
        if len(run) >= 5:
            wide = img[y, max(0, cx - 6):cx + 7] if k == 0 else img[max(0, cy - 4):cy + 5, x]
            if all(_same(q, colours) == j for q in wide[::3]):
                return j
            break
    # the line that is where this value lies on the scale
    if k == 0 and scale is not None and value is not None:
        y = scale[0] * value + scale[1]
        seen = _heights(img, at, colours, span)
        d = sorted((abs(v - y), j) for j, v in seen.items())
        # only when every line is seen: else the nearest one is just the one that was found
        if len(d) == len(colours) and d[0][0] <= tall and (len(d) == 1 or d[1][0] - d[0][0] > 0.1 * tall):
            return d[0][1]
    return None


def _heights(img, x, colours, span=None):
    """Per series, the height of its line at this x."""
    import numpy as np
    y0, y1 = span or (0, img.shape[0])
    part = img[y0:y1, int(x) - 2:int(x) + 3].astype(int)
    out = {}
    for j, c in enumerate(colours):
        rows = np.nonzero(_has(part, c).sum(axis=1) >= 3)[0]
        if len(rows) and rows.max() - rows.min() < 30:
            out[j] = y0 + float(rows.mean())
    return out


def _scale(tokens, k, at, step):
    """pixel = a x value + b, from the numbers printed along the value axis; None if they are not one even scale."""
    o = 1 - k
    edge = [t for t in tokens if t[2] is not None and (_mid(t[1], k) < min(at) - 0.45 * step if k == 0
                                                      else _mid(t[1], k) > max(at) + 0.45 * step)]
    if len(edge) < 3:
        return None, edge
    v, p = [t[2] for t in edge], [_mid(t[1], o) for t in edge]
    mv, mp = statistics.mean(v), statistics.mean(p)
    var = sum((x - mv) ** 2 for x in v)
    if not var:
        return None, edge
    a = sum((x - mv) * (y - mp) for x, y in zip(v, p)) / var
    b = mp - a * mv
    tall = statistics.median(t[1][3] - t[1][1] for t in edge)
    if any(abs(a * x + b - y) > 0.4 * tall for x, y in zip(v, p)):
        return None, edge
    return (a, b), edge


def _on_the_lines(img, at, step, scale, edge):
    """The scale moved to the grid lines drawn beside the axis numbers: a number may stand a little above or below its line."""
    import numpy as np
    a, b = scale
    x0, x1 = max(0, int(min(at) - 0.45 * step)), int(max(at) + 0.45 * step)
    tall = statistics.median(t[1][3] - t[1][1] for t in edge)
    grey, off = img[:, x0:x1].astype(int).mean(axis=2), []
    for t in edge:
        y, best = a * t[2] + b, None
        for q in range(max(4, round(y - 0.5 * tall)), min(len(grey) - 4, round(y + 0.5 * tall) + 1)):
            # thin: it differs from what is above and from what is below it, along a good part of the plot
            seen = np.minimum(np.abs(grey[q] - grey[q - 4]), np.abs(grey[q] - grey[q + 4])) > 15
            if seen.mean() >= 0.15:
                best = (best or []) + [q]
        if best and best[-1] - best[0] <= 4:
            off.append(statistics.mean(best) + 0.5 - y)
    if len(off) < 3 or 2 * len(off) < len(edge) or max(off) - min(off) > 3 or abs(statistics.median(off)) <= 1.5:       # within the thickness of a line
        return scale
    return a, b + statistics.median(off)


def _span(edge):
    """The rows between the ends of the scale: no title, legend or frame, and no other chart."""
    ys = [_mid(t[1], 1) for t in edge]
    return int(min(ys)), int(max(ys)) + 2


def _measure(img, at, step, scale, colours, thin, edge):
    """[[value or None per series] per period] of an upright chart, from where its bars end and its lines pass."""
    import numpy as np
    a, b = scale
    top, bottom = _span(edge)
    out = []
    for x in at:
        row = []
        for j, c in enumerate(colours):
            if thin[j]:                  # a line can begin or end just beside the middle of its period's name
                h = next((h for d in range(max(1, int(0.1 * step))) for s in (d, -d) for h in [_heights(img, x + s, colours, (top, bottom))] if j in h), {})
                row.append((h[j] - b) / a if j in h else None)
                continue
            x0, x1 = int(x - 0.48 * step), int(x + 0.48 * step)
            part = img[top:bottom, x0:x1].astype(int)
            m = _has(part, c)
            rows = np.nonzero(m.sum(axis=1) >= max(4, 0.12 * step))[0]
            parts = [r for r in np.split(rows, np.nonzero(np.diff(rows) > 4)[0] + 1) if len(r) >= 5]      # a grid line is no bar
            if not parts:
                row.append(0.0)
                continue
            rows = max(parts, key=len)
            ends = [(top + rows.min() - b) / a, (top + rows.max() + 1 - b) / a]
            row.append(max(ends, key=abs))
        out.append(row)
    return out


def _shade(img, at, step, colours, j, edge):
    """The colour of the bars of series j when the legend prints it in another shade: the one solid colour of the plot that
    no series has, of the same tint. None if there is none."""
    import numpy as np
    top, bottom = _span(edge)
    part = img[top:bottom, int(min(at) - 0.5 * step):int(max(at) + 0.5 * step)].astype(int)
    solid = np.abs(part[4:] - part[:-4]).max(axis=2) < 6       # grid lines are thinner than this
    left = part[4:][solid]
    ground = np.median(part.reshape(-1, 3), axis=0)
    others = [c for i, c in enumerate(colours) if i != j]
    keep = np.abs(left - ground).max(axis=1) > 30
    for c in others:
        keep &= np.abs(left - np.array(c)).max(axis=1) >= NEAR
    tint = np.array(colours[j]) - np.mean(colours[j])
    keep &= np.abs(left - left.mean(axis=1, keepdims=True) - tint).max(axis=1) < 25
    left = left[keep]
    if len(left) < step * step:
        return None
    mid = np.median(left, axis=0)
    return tuple(int(v) for v in mid) if (np.abs(left - mid).max(axis=1) < 12).mean() > 0.7 else None


def check(rows, box, lines, img):
    """The periods can stand down the side or along the top of the reading. A key printed as one row looks like an axis too, so
    the way that fails is followed by the other."""
    if not rows or len({len(r) for r in rows}) != 1 or min(len(rows), len(rows[0])) < 2:
        return None
    return _held(rows, box, lines, img) or (_held([list(r) for r in zip(*rows)], box, lines, img) if len(rows[0]) >= 4 else None)


def _held(rows, box, lines, img):
    inside = [l for l in lines if T.inside(l["box"], box)]
    words = []
    for l in inside:
        ws = [(w["text"], w["box"]) for w in l["words"] if w["text"].strip()] if "words" in l and l["words"] else []
        words.append(ws or [(l["text"], l["box"])])
    grid = [list(r) for r in rows]
    found = _axis([r[0] for r in grid[1:]], words)
    if found is None:
        return None
    k, at, step, places = found
    series, periods = grid[0][1:], [r[0] for r in grid[1:]]
    if len(set(map(_norm, periods))) < len(periods) or len(series) > 1 and len(set(map(_norm, series))) < len(series):
        return None
    colours, thin = [], []
    if len(series) > 1:
        for s in series:                 # every series has its colour in the legend, or the chart is not understood
            marks = [m for m in (_swatch(img, b) for b in find(s, words)) if m]
            if not marks:
                return None
            colours.append(marks[-1][0])
            thin.append(marks[-1][1])
    legend = [b for x in series for b in find(x, words)] if len(series) > 1 else []
    tokens, prose = [], set()            # prose: a number among words ("as at 31 March 2025") is no value of the chart
    for l in inside:
        worded = len(re.findall(r"[^\W\d_]{3,}", l["text"])) > 1
        for t in T.line_tokens(l):
            for q in (T._split_glued(t) if t["kind"] == "text" else [t]):
                v = number(q["text"])
                if v is not None and not any(T.inside([*q["box"]], p, slack=0) for p in places + legend):
                    tokens.append((q["text"], q["box"], v))
                    if worded:
                        prose.add(id(tokens[-1]))
    scale, edge = _scale(tokens, k, at, step)
    free = [t for t in tokens if t not in edge]
    cells, found_n, wrong = [], 0, 0
    values = [[number(c) for c in r[1:]] for r in grid[1:]]
    for i, r in enumerate(values):
        row = []
        for j, v in enumerate(r):
            if v is None:
                row.append(None)
                continue
            near = [t for t in free if abs(abs(t[2]) - abs(v)) < 1e-9 and (t[2] == v or v == 0) and abs(_mid(t[1], k) - at[i]) <= 0.55 * step]
            owner = {id(t): _series_of(img, t[1], colours, k, at[i], scale, t[2], _span(edge) if k == 0 and scale else None) if colours else 0 for t in near}
            mine = [t for t in near if owner[id(t)] == j] or [t for t in near if owner[id(t)] is None]
            if near and not mine:        # the colours name another series; rare, lines cross
                mine = near
                wrong += 1
            if mine:
                t = min(mine, key=lambda t: abs(_mid(t[1], k) - at[i]))
                free.remove(t)
                found_n += 1
                row.append({"text": t[0], "how": "printed", "sure": owner[id(t)] == j})
            else:
                row.append({"text": r and grid[i + 1][j + 1], "how": "not found", "sure": False})
        cells.append(row)
    total = sum(c is not None for r in cells for c in r)
    if not total:
        return None
    how = "printed"
    if found_n < MIN_FOUND * total:
        if found_n or k or scale is None or not colours:
            return None
        scale = _on_the_lines(img, at, step, scale, edge)
        got = _measure(img, at, step, scale, colours, thin, edge)
        # a series whose colour is nowhere in the plot was not measured: "no bar seen" says nothing about it
        unseen = [j for j in range(len(series)) if not any(g[j] for g in got) and any(v[j] for v in values)]
        shade = _shade(img, at, step, colours, unseen[0], edge) if len(unseen) == 1 and not thin[unseen[0]] else None
        if shade:
            got = _measure(img, at, step, scale, [shade if j == unseen[0] else c for j, c in enumerate(colours)], thin, edge)
        elif unseen:
            got = [[None if j in unseen else g for j, g in enumerate(row)] for row in got]
        span = max(t[2] for t in edge) - min(t[2] for t in edge)
        apart = [abs(v - m) / span for a, b in zip(values, got) for v, m in zip(a, b) if v is not None and m is not None]
        # the model guesses by eye: near enough shows that both speak of the same bars, and then the measured value counts
        if sum(d <= 3 * ABOUT for d in apart) < MIN_FOUND * total or statistics.median(apart) > ABOUT:
            return None
        ten = 10 ** math.floor(math.log10(span / 80))                # said in steps of 1, 2 or 5, about 1% of the scale: no finer than it is seen
        unit = max(u for u in (ten, 2 * ten, 5 * ten) if u <= span / 80)
        cells = [[{"text": f"about {round(got[i][j] / unit) * unit + 0.0:.{max(0, -math.floor(math.log10(unit)))}f}", "how": "measured", "sure": True}
                  if v is not None and got[i][j] is not None and abs(v - got[i][j]) <= 3 * ABOUT * span else None
                  for j, v in enumerate(r)] for i, r in enumerate(values)]
        how = "measured"
    elif wrong > 0.1 * total:            # the page's own colours say the series are swapped
        return None
    beside = [[] for _ in periods]
    loose = []
    for t in (t for t in free if id(t) not in prose):
        d = [abs(_mid(t[1], k) - a) for a in at]
        i = d.index(min(d))
        (beside[i] if d[i] <= 0.45 * step else loose).append(t[0])
    return {"axis": "x" if k == 0 else "y", "series": series, "how": how,
            "rows": [{"name": n, "values": r, "beside": b} for n, r, b in zip(periods, cells, beside)], "left_over": loose}
