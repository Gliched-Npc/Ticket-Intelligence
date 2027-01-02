"""Drawn lines between boxes, for visual_read: dashes joined to one line, arrowheads, shapes that are no rectangles.
Geometry only. All sizes are taken from the drawing itself (the line's own width, its own gaps, the height of the text)
or are plain reading sizes of a 150 dpi page, named where they are used."""
import cv2
import numpy as np

DASH = 40          # px, a quarter of an inch at 150 dpi: a longer straight piece is a line of its own, not a dash
HEAD = 24          # px, half the width and half the length of the largest arrowhead looked for


def shapes(img, boxes, edge):
    """Areas of one colour that hold text and that a search for rectangles with a clear edge (`boxes`) does not find:
    diamonds, circles, slanted boxes, pale areas without an outline, boxes with a pierced outline. A diamond fills half of its box and nothing
    convex that touches all four sides fills less, so 0.45 is the floor. Pale: 8 of 255 steps away from the paper, the
    faintest tint that scan noise does not make once it is smoothed."""
    smooth = cv2.medianBlur(img, 5)                  # without scan noise, but also without thin outlines: both are looked at
    g, soft = ((cv2.morphologyEx(i, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).max(axis=2) < edge).astype(np.uint8) for i in (img, smooth))
    paper = np.median(img[::4, ::4].reshape(-1, 3), axis=0)
    tint = np.abs(smooth.astype(np.int16) - paper).max(axis=2)
    pale = cv2.morphologyEx(((tint > 8) & (tint < 60)).astype(np.uint8), cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))    # no lines
    ink = (cv2.absdiff(img, cv2.medianBlur(img, 31)).max(axis=2) > 40).astype(np.uint8)
    tight = 1 - cv2.dilate(ink, np.ones((3, 3), np.uint8))           # a thin outline that scan noise has pierced
    H, W = g.shape
    out = []
    for mask, most in ((g, 0.85), (soft, 0.85), (pale, 1.01), (tight, 1.01)):
        _, lab, st, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
        for i in range(1, len(st)):
            x, y, w, h, a = (int(v) for v in st[i])
            if w < 18 or h < 14 or w * h > 0.25 * W * H or a < 0.25 * w * h:
                continue
            m = (lab[y:y + h, x:x + w] == i).astype(np.uint8)
            c, full = _convex(m)
            if not c and mask is pale:               # a box all the same, but for the smear a line leaves where it meets it
                r, k = (np.flatnonzero(m.sum(axis=q) >= 0.5 * m.sum(axis=q).max()) for q in (1, 0))
                m = m[r[0]:r[-1] + 1, k[0]:k[-1] + 1]
                x, y, (h, w) = x + int(k[0]), y + int(r[0]), m.shape
                c, full = _convex(m)
                c = c and full >= 0.9 * w * h and min(w, h) >= 14
            mid = (x + w / 2, y + h / 2)
            if c and 0.45 * (w - 1) * (h - 1) <= full < most * w * h and not any(
                    b["x0"] < mid[0] < b["x1"] and b["y0"] < mid[1] < b["y1"] and (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]) < 1.5 * w * h
                    for b in boxes + out):
                rgb = tuple(int(v) for v in np.median(img[y:y + h, x:x + w][m > 0], axis=0))
                out.append({"x0": x, "y0": y, "x1": x + w, "y1": y + h, "rgb": rgb})
    return out


def _convex(m):
    """(whether the area is convex, its size): closed first, since scan noise frays a slanted edge."""
    m = cv2.morphologyEx(np.pad(m, 7), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    c = max(cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0], key=cv2.contourArea)
    full = cv2.contourArea(c)
    return full >= 0.95 * cv2.contourArea(cv2.convexHull(c)) > 0, full


def without_text(ink, lines):
    """The ink without the printed text. A straight run through a text's box that is longer than the text is high, and goes
    on outside of it, is a drawn line and stays."""
    out = ink.copy()
    H, W = ink.shape
    for l in lines:
        x0, y0, x1, y1 = (max(0, int(v)) for v in l["box"])
        out[y0:y1, x0:x1] = 0
        k = y1 - y0
        if k < 4:
            continue
        a, b, c, d = max(0, x0 - k), max(0, y0 - k), min(W, x1 + k), min(H, y1 + k)
        part = ink[b:d, a:c]
        run = cv2.morphologyEx(part, cv2.MORPH_OPEN, np.ones((2 * k, 1), np.uint8)) \
            | cv2.morphologyEx(part, cv2.MORPH_OPEN, np.ones((1, x1 - x0 + k), np.uint8))
        out[y0:y1, x0:x1] = run[y0 - b:y1 - b, x0 - a:x1 - a]
    return out


def _pieces(ink):
    """Small straight pieces of ink: (middle, one end, other end, length, thickness, direction or None for a dot)."""
    n, lab, st, mid = cv2.connectedComponentsWithStats(ink, connectivity=8)
    ok = np.flatnonzero((np.maximum(st[:, 2], st[:, 3]) <= DASH) & (st[:, 4] >= 2))
    out = []
    for i in ok:
        if i == 0:
            continue
        x, y, w, h = (int(v) for v in st[i][:4])
        ps = np.argwhere(lab[y:y + h, x:x + w] == i)[:, ::-1] + (x, y)
        c = ps - ps.mean(axis=0)
        val, vec = np.linalg.eigh(c.T @ c)
        d = vec[:, 1]
        along, over = c @ d, c @ vec[:, 0]
        length, thick = np.ptp(along) + 1, np.ptp(over) + 1
        if thick > 9:
            continue
        m = ps.mean(axis=0)
        out.append((m, m + along.min() * d, m + along.max() * d, length, thick, d if length > 1.8 * thick else None))
    return out


def join_dashes(ink, solid):
    """Ink that closes the gaps of dashed and dotted lines, in any direction. A chain is three or more pieces in one
    straight line with equal gaps; the first and last piece may be cut short by the box they meet. A chain runs on for one
    more gap when that reaches a box, other ink (an arrowhead, a corner), or the end of another chain."""
    ps = _pieces(ink & (1 - solid))
    add = np.zeros_like(ink)
    # shortcut: more specks than some thirty dotted lines have are taken for a screened picture (and would take many
    # seconds); look at the picture's area apart when a page has both
    if not 3 <= len(ps) <= 1500:
        return add
    mids = np.array([p[0] for p in ps])

    def step(i, d):
        """The next piece from i along d: (piece, gap)."""
        v = mids - mids[i]
        far = v @ d
        off = np.abs(v @ np.array([-d[1], d[0]]))
        best = None
        for j in np.flatnonzero((far > 1) & (far < 2.5 * DASH) & (off <= 1.5 + 0.1 * far)):
            gap = far[j] - _reach(ps[i], d) - _reach(ps[j], d)
            if gap >= 0 and (best is None or gap < best[1]):
                best = (int(j), float(gap))
        return best

    def fits(i, d):
        return ps[i][5] is None or abs(ps[i][5] @ d) > 0.97

    chains, sizes, used = [], [], set()
    for i in sorted(range(len(ps)), key=lambda i: -ps[i][3]):
        if i in used:
            continue
        best = []
        for d in [ps[i][5]] if ps[i][5] is not None else [np.array(d) for d in _ways(mids, i)]:
            chain, gaps = [i], []
            for sign in (1, -1):
                at, way = i, d * sign
                while True:
                    s = step(at, way)
                    if s is None or s[0] in chain or not fits(s[0], way) or abs(ps[s[0]][4] - ps[i][4]) > max(2, 0.5 * ps[i][4]) \
                            or s[1] > max(4 * ps[i][4], 1.6 * ps[i][3]) + 3 \
                            or gaps and abs(s[1] - np.median(gaps)) > max(2.5, 0.35 * np.median(gaps)):
                        break
                    gaps.append(s[1])
                    chain = chain + [s[0]] if sign == 1 else [s[0]] + chain
                    v = mids[s[0]] - mids[i]
                    way, at = v / np.linalg.norm(v), s[0]
            if len(chain) > len(best):
                best, g = chain, float(np.median(gaps)) if gaps else 0.0
        inner = [ps[j][3] for j in best[1:-1]]
        # gaps of two pixels are a solid line that scan noise has broken
        if len(best) < 3 or g <= 3 or max(inner) > 1.7 * min(inner) + 2:
            continue
        used |= set(best)
        a, b = mids[best[0]], mids[best[-1]]
        d = (b - a) / np.linalg.norm(b - a)
        t = float(np.median([ps[j][4] for j in best]))
        pen = max(1, int(round(t)) - 1)              # OpenCV draws a line of 3 five wide
        ends = (a - d * _reach(ps[best[0]], d), b + d * _reach(ps[best[-1]], d))
        cv2.line(add, _px(ends[0]), _px(ends[1]), 1, pen)
        chains.append((ends, d, g, t))
        sizes.append((float(np.median(inner)), g, t))
    for i, p in enumerate(ps):                       # one or two dashes left between a corner and a box, as long as the others
        same = [s for s in sizes if i not in used and p[5] is not None and abs(p[3] - s[0]) <= 2 + 0.2 * s[0] and abs(p[4] - s[2]) <= 2]
        if same:
            chains.append(((p[1], p[2]), p[5], same[0][1], same[0][2]))
    H, W = ink.shape
    tips = [(k, e, d * s, g, t) for k, (es, d, g, t) in enumerate(chains) for e, s in ((es[0], -1), (es[1], 1))]
    whole = ink | solid
    for k, e, d, g, t in tips:
        for q in range(2, int(1.5 * g) + 4):
            x, y = _px(e + d * q)
            if not (0 <= x < W and 0 <= y < H):
                break
            if whole[max(0, y - 1):y + 2, max(0, x - 1):x + 2].any():
                cv2.line(add, _px(e), (x, y), 1, max(1, int(round(t)) - 1))
                break
        else:
            for k2, e2, d2, g2, _ in tips:           # the corner of the line falls into a gap
                turn = d[0] * d2[1] - d[1] * d2[0]
                if k2 == k or abs(turn) < 0.5:
                    continue
                v = e2 - e
                a, b = (v[0] * d2[1] - v[1] * d2[0]) / turn, (v[0] * d[1] - v[1] * d[0]) / turn
                if -2 <= a <= 1.3 * g + 2 and -2 <= b <= 1.3 * g2 + 2:
                    cv2.line(add, _px(e), _px(e + d * a), 1, max(1, int(round(t)) - 1))
                    cv2.line(add, _px(e2), _px(e + d * a), 1, max(1, int(round(t)) - 1))
    return add & (1 - ink) & (1 - solid)


def _px(p):
    return int(round(p[0])), int(round(p[1]))


def _reach(p, d):
    """How far piece p extends from its middle along d."""
    return max(p[4] / 2 if p[5] is None else 0, abs((p[2] - p[1]) @ d) / 2)


def _ways(mids, i):
    """Directions from a dot to its nearest neighbours."""
    v = mids - mids[i]
    n = np.hypot(v[:, 0], v[:, 1])
    return [v[j] / n[j] for j in np.argsort(n)[1:5] if 0 < n[j] <= DASH]


def is_dashed(mask, gaps):
    """True when the gaps cut the line (mask) into pieces of one length, False when it has none to speak of, None in between:
    a thin line that scan noise has broken has pieces of any length."""
    st = cv2.connectedComponentsWithStats(mask & (1 - gaps), connectivity=8)[2][1:]
    long = np.maximum(st[:, 2], st[:, 3]) if len(st) else np.zeros(1)
    # one piece that is most of the line is a solid line with an open arrowhead; gaps under a twelfth of the ink are specks
    if len(long) < 3 or long.max() > 0.5 * long.sum() or 12 * (mask & gaps).sum() < mask.sum():
        return False
    mid = np.median(long)
    return True if np.mean(np.abs(long - mid) <= 2 + 0.35 * mid) >= 0.6 else None


def head(net, raw, b, side, at, pad):
    """True when the line ends in an arrowhead that points at this side of box b: from a tip near the box it widens evenly
    on both sides of the line, then drops to the line's own width at once. False when it ends as thin as it is, None when it
    ends wider but not as an arrowhead. raw: all ink, used for the few pixels right at the box, where `net` has none."""
    H, W = raw.shape
    y0, y1, x0, x1 = {"top": (b["y0"] - 2 * HEAD, b["y0"], at - HEAD, at + HEAD + 1), "bottom": (b["y1"], b["y1"] + 2 * HEAD, at - HEAD, at + HEAD + 1),
                      "left": (at - HEAD, at + HEAD + 1, b["x0"] - 2 * HEAD, b["x0"]), "right": (at - HEAD, at + HEAD + 1, b["x1"], b["x1"] + 2 * HEAD)}[side]
    if min(y0, x0) < 0 or y1 > H or x1 > W:
        return None

    def turned(m):
        c = m[y0:y1, x0:x1]
        return {"top": c[::-1], "bottom": c, "left": c.T[::-1], "right": c.T}[side]          # row 0 is next to the box
    rows = np.isin(turned(net["lab"]), net["ids"])
    near = turned(raw)[:pad]
    for i in range(pad - 1, -1, -1):                 # a tip gets narrower towards the box; where it widens the box's outline begins
        if not near[i].any() or rows[i + 1].any() and np.ptp(np.flatnonzero(near[i])) > np.ptp(np.flatnonzero(rows[i + 1])):
            break
        rows[i] = near[i]
    lo = np.array([np.flatnonzero(r)[0] if r.any() else 0 for r in rows])
    hi = np.array([np.flatnonzero(r)[-1] if r.any() else -1 for r in rows])
    wide = hi - lo + 1
    drawn = np.flatnonzero(wide)
    if not len(drawn):
        return None
    far = wide[HEAD:][wide[HEAD:] > 0]               # the line beyond the head, unless something else is there
    far = float(np.median(far)) if len(far) else 0.0
    width = far if net["width"] < far <= net["width"] + 4 else net["width"]
    tip, thin = int(drawn[0]), width + 2
    while tip + 1 < pad + 4 and 0 < wide[tip + 1] < wide[tip]:           # the sharp corner of a diamond's outline
        tip += 1
    while tip + 1 < pad + 4 and 0 < wide[tip + 1] <= width:              # a blunt tip: the head begins where it widens
        tip += 1
    for k in range(tip + 3, min(len(wide) - 6, tip + 2 * HEAD)):
        if wide[k] < max(2 * width, width + 4) or wide[k] < wide[tip:k + 4].max() or wide[k] >= 2 * HEAD:
            continue
        after = wide[k + 1:k + 9]
        if np.count_nonzero(after[3:] <= thin) < len(after[3:]) - 1 or not after.any() and not wide[k + 9:].any():
            continue
        half = wide[tip + (k - tip) // 2]
        line = rows[k + 4:k + 12]
        mid = np.mean(np.nonzero(line)[1]) if line.any() else HEAD
        left, right = mid - lo[k], hi[k] - mid
        # between tip and base it is wider than the line: a square at the far end of a short line is not
        if half <= 0.8 * wide[k] and half - width >= 0.2 * (wide[k] - width) and wide[tip] <= 0.75 * wide[k] and min(left, right) >= 0.5 * max(left, right) > 0:
            return True
        break
    return None if wide[tip:tip + HEAD].max() > max(width + 3, 1.8 * width) else False


def rings_text(mask, x, y, lines):
    """True when the ink runs round a line of text: the outline of a box that was not found. mask starts at x, y."""
    _, lab = cv2.connectedComponents(np.pad(1 - mask, 1, constant_values=1), connectivity=4)
    for l in lines:
        cx, cy = int((l["box"][0] + l["box"][2]) / 2) - x + 1, int((l["box"][1] + l["box"][3]) / 2) - y + 1
        if 0 < cx < lab.shape[1] - 1 and 0 < cy < lab.shape[0] - 1 and lab[cy, cx] not in (0, lab[0, 0]) and any(ch.isalpha() for ch in l["text"]):
            return True
    return False


def word_at(box, h, nets):
    """The one line a word stands at: nearer than the word is high, and every other line at least twice as far."""
    far = []
    for n in nets:
        x, y = n["at"][:, 1], n["at"][:, 0]
        dx = np.maximum(np.maximum(box[0] - x, x - box[2]), 0)
        dy = np.maximum(np.maximum(box[1] - y, y - box[3]), 0)
        far.append(float(np.hypot(dx, dy).min()))
    order = np.argsort(far)
    if not len(order) or far[order[0]] > h or len(order) > 1 and far[order[1]] < 2 * max(far[order[0]], h / 4):
        return None
    return nets[int(order[0])]
