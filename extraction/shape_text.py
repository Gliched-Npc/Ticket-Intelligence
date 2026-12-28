"""The words in and around the shapes of an infographic (geometry only, used by figure_values): which line of a tile is
its value, which its name and which an earlier year or a target; and which name outside belongs to which amount, by
place and by the colour it is printed in. What two readings fit stays unread, and figure_values says so."""
import re
import numpy as np
import visual_read as V

NUM = r"[(+\-\u2212]?\s?[£$€]?\s?\d[\d,]*(?:\.\d+)?\s?(?:%|(?:bn|m|k|million|billion)\b)?\)?"
_YEAR = r"\b(?:19|20)\d\d\b"
# a number with up to four more words: a unit ("9.4 weeks"), a scale ("8.3 out of 10"); a longer line is a sentence
_PHRASE = re.compile(rf"{NUM}(?:\s?[-\u2013/]\s?{NUM})?(?:\s*(?:[a-z]|[^\W\d]{{2,}})[.,]?(?:\s?[-/]?\s?{NUM})?){{1,4}}", re.I)
_SCALE = re.compile(r"(?:%|bn|m|k|thousand|million|billion|trillion|per ?cent)", re.I)
# words that set a number against another one: such a line is never the value or the name
_THEN = re.compile(rf"{_YEAR}|\b(?:last|previous|prior|year|yr|ago|target|plan|planned|budget|forecast|goal|from|up|down|vs|versus|compared|change|since|"
                   r"was|than|average for|benchmark|baseline|increase|decrease|rise|fall|higher|lower|more|less|fewer)\b", re.I)
# a name that ends in one of these goes on in the next line
_OPEN = re.compile(r"\b(?:in|of|from|to|for|by|at|on|with|per|and|against|between|since|until|the)$", re.I)
LARGER = 1.3          # OCR boxes of one letter size differ by up to a fifth in height (letters with and without a tail)


def _h(p):
    return p["box"][3] - p["box"][1]


def colour_at(img, box):
    """The most common colour in a box: behind a text that is its background."""
    x0, y0, x1, y1 = (max(0, int(v)) for v in box)
    px = img[y0:y1, x0:x1].reshape(-1, 3).astype(int)
    if not len(px):
        return None
    most = int(np.bincount(px // 16 @ [256, 16, 1]).argmax())
    near = px[np.abs(px - [16 * (most >> 8) + 8, 16 * (most >> 4 & 15) + 8, 16 * (most & 15) + 8]).max(axis=1) <= 16]
    return tuple(int(v) for v in np.median(near, axis=0))


def _strongest(px, ground):
    """The colour that stands out most from the ground: the middle of a stroke, not its blurred edge."""
    d = np.abs(px.astype(int) - np.array(ground)).max(axis=1)
    return tuple(int(v) for v in np.median(px[d >= 0.8 * d.max()], axis=0)) if len(d) and d.max() > 60 else None


def ink(img, box):
    """The colour a text is printed in, None when it is no colour (black and grey say nothing about what it belongs to)."""
    ground = colour_at(img, box)
    if ground is None:
        return None
    x0, y0, x1, y1 = (max(0, int(v)) for v in box)
    got = _strongest(img[y0:y1, x0:x1].reshape(-1, 3), ground)
    return got if got and V._coloured(got) else None


def tint(img, s):
    """The colour of a shape: its fill, or its outline when the fill is no colour."""
    if V._coloured(s["rgb"]):
        return s["rgb"]
    x0, y0, x1, y1 = max(0, s["x0"] - V.PAD), max(0, s["y0"] - V.PAD), s["x1"] + V.PAD, s["y1"] + V.PAD
    part = img[y0:y1, x0:x1]
    yy, xx = np.mgrid[y0:y0 + part.shape[0], x0:x0 + part.shape[1]]
    if s["round"]:
        r = np.hypot(xx - (s["x0"] + s["x1"]) / 2, yy - (s["y0"] + s["y1"]) / 2)
        rim = np.abs(r - (s["x1"] - s["x0"]) / 2) < V.PAD
    else:
        rim = (xx < s["x0"]) | (xx >= s["x1"]) | (yy < s["y0"]) | (yy >= s["y1"])
    got = _strongest(part[rim], s["rgb"])
    return got if got and V._coloured(got) else s["rgb"]


def same_ink(a, b):
    """False only when both are a colour and clearly not the same one (thin letters come out a little paler)."""
    return a is None or b is None or max(abs(x - y) for x, y in zip(a, b)) <= 45


def inside(ps, is_value):
    """(name, value) of the lines in one shape, top to bottom; name "" when only a value stands there; None when it is
    not certain which line is the value or the name."""
    lines = []                                       # [kind, text, height, top, bottom]
    for p in ps:
        t = p["text"].strip()
        if lines and lines[-1][0] == "value" and _SCALE.fullmatch(t):
            lines[-1][1] += " " + t                  # "4.2" over "million"
            lines[-1][4] = p["box"][3]
            continue
        if not any(ch.isdigit() for ch in t):
            kind = "beside" if lines and lines[-1][0] == "beside" and _THEN.search(t) else "name"
        elif is_value(t):
            kind = "value"
        elif _THEN.search(t) or re.fullmatch(r"\(.*\)", t):
            kind = "beside"
        else:
            kind = "value" if _PHRASE.fullmatch(t) else "text"
        lines.append([kind, t, _h(p), p["box"][1], p["box"][3]])
    values = [l for l in lines if l[0] == "value"]
    if len(values) > 1:
        plain = [l for l in values if not l[1].startswith("(")]
        values = plain if len(plain) == 1 else [l for l in values if all(o is l or l[2] >= LARGER * o[2] for o in values)]
    if len(values) != 1 or any(l[2] >= LARGER * values[0][2] for l in lines if l[0] in ("beside", "text")):
        return None
    main = values[0]
    names = [l for l in lines if l[0] == "name" and sum(ch.isalpha() for ch in l[1]) >= 2]
    if not names:                                    # "Under 18s seen": a number in the middle of a name, never at its end
        names = [l for l in lines if l[0] == "text" and l[1][0].isalpha() and l[1][-1].isalpha() and not re.search(r"[%£$€]|\d\.\d", l[1])]
        if len(names) > 1:
            return None
    at = lines.index(names[0]) if names else 0
    end = at
    while names and end < len(lines) and lines[end] in names:
        end += 1
    # ... and a line right under it in the same letter size that is only a period ("April 2027"), or that an open end calls for
    while names and end < len(lines) and lines[end][0] in ("beside", "text"):
        k, t, h, top, bottom = lines[end]
        head, _, tail = t.partition("(")
        period = re.sub(_YEAR + r"(?:\s?[-\u2013/]\s?\d{2,4})?", "", head)
        if not head.strip() or top - lines[end - 1][4] > 0.6 * h or max(h, lines[end - 1][2]) >= LARGER * min(h, lines[end - 1][2]) \
                or any(ch.isdigit() for ch in period) or not _OPEN.search(lines[end - 1][1]) and (_THEN.search(period) or period == head):
            break
        lines[end:end + 1] = [["name", head.strip(), h, top, bottom]] + [["beside", "(" + tail, h, top, bottom]] * bool(tail)
        end += 1
    name = lines[at:end]
    rest = [l for l in lines if l is not main and not any(l is n for n in name)]
    if any(l[0] in ("value", "text") and not l[1].startswith("(") and n[2] < LARGER * l[2] and l[2] < LARGER * n[2]
           and max(l[3] - n[4], n[3] - l[4]) <= 0.6 * l[2] for l in rest for n in name):
        return None                                  # a number in a line that may just as well go on with the name
    value = main[1]
    k = lines.index(main) + 1
    if name and k < len(lines) and lines[k][0] == "name" and lines[k] in rest and not any(ch.isalpha() for ch in value):
        value += " " + lines[k][1]                   # the unit on a line of its own
        rest.remove(lines[k])
    if rest:
        value += "; also printed there: " + " ".join(l[1] for l in rest)
    return " ".join(l[1] for l in name), value


def beside(img, held, shapes, names, away, unit):
    """{k: j}: the shape k (of held, those with a value) and the name j outside it, for each pair that is sure on its own.
    The name is the only near one of the shape and the shape the only near one of the name: every other is at least
    twice as far (under a quarter of a line distances count as equal, the margin of an OCR box). A name printed in the
    colour of some of the shapes belongs to one of those; it may stand on any side and up to three lines away. Any other
    name must stand left or right of its shape, at the same height, within a line and a half."""
    tints = [tint(img, s) for s in shapes]
    may = []                                         # the shapes each name can belong to
    for n in names:
        b, own = n["box"], []
        near = sorted((max(abs(x - y) for x, y in zip(n["ink"], t)), k) for k, t in enumerate(tints)) if n["ink"] else []
        if near and near[0][0] <= 45:
            alike = [k for d, k in near if V._near(tints[k], tints[near[0][1]])]
            others = [d for d, k in near if k not in alike]
            if not others or others[0] >= max(2 * near[0][0], near[0][0] + 30):
                own = alike
        outer = [k for k, s in enumerate(shapes) if not (s["x0"] <= b[0] and s["y0"] <= b[1] and s["x1"] >= b[2] and s["y1"] >= b[3])]
        may.append(([k for k in outer if not own or k in own], bool(own) and len(own) < len(shapes)))
    d = {(k, j): away(names[j]["box"], shapes[k]) for j, (ks, _) in enumerate(may) for k in ks}
    out = {}
    for (k, j), x in d.items():
        b, s = names[j]["box"], shapes[k]
        off = abs(b[1] + b[3] - s["y0"] - s["y1"]) / 2
        level = off <= 0.75 * unit and (b[0] + b[2] < 2 * s["x0"] or b[0] + b[2] > 2 * s["x1"])
        if k in held and x <= (3 if may[j][1] else 1.5) * unit and (may[j][1] or level) and all(
                o >= 2 * max(x, unit / 4) for q, o in d.items() if (q[0] == k) != (q[1] == j)):
            out[k] = j
    return out
