"""Letters that are drawn, read by their shape. A PDF made with "Print to PDF" holds no text, but every letter in it is an
outline of its own, the same one wherever that letter stands. The page reader's own lines teach which outline is which letter
(the lines with as many outlines as characters vote); then every line is spelled from its outlines, which cannot take 111 for
11 or 1 for 7. A photographed page has no outlines and is left as it was read.

python letter_shapes.py RUN: corrects words.json, the table titles and visual.json of the run's OCR pages, once per run."""
import collections, ctypes, difflib, pathlib, re, statistics, sys, unicodedata

CAPITALS, RISING = "BDEFHKLNPRTXZ", "bdhk"            # letters with flat ends: their height is that of the type
ALIKE = "cosuvwxz"   # drawn the same large and small, but for the size
SAME = 0.09          # two outlines drawn in the same order are one letter when no point is further off than this share of its size
SURE = 0.6           # share of the votes the commonest letter needs
RAISED = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
SEEN = 3             # and how many votes: one line where outlines and characters only happen to be as many teaches nothing
LIKE = 0.6           # share of its characters a line has to have in common with what the page reader read
ENOUGH = 0.5         # share of the lines that must have as many outlines as characters, or the outlines are no letters
CONFIRMED = 0.96     # confidence of a line spelled from its outlines
DRAWING = 100        # no letter has more points than this: an icon has
IN_DOUBT = 0.6       # below common.LOW_CONF: flagged further on


def outlines(page, transpose, dpi):
    """[(drawing order, points, box)] of the filled outlines of letter size on this page, box in pixels of the upright image."""
    import pypdfium2.raw as r
    W, H = page.get_size()
    left, bottom = page.get_mediabox()[:2] if page.get_cropbox() is None else page.get_cropbox()[:2]
    k, out = dpi / 72, []
    if page.get_rotation():                  # shortcut: a page with a /Rotate entry is left as read, until one turns up
        return out
    x, y, fill, stroke = ctypes.c_float(), ctypes.c_float(), ctypes.c_int(), ctypes.c_int()
    for o in page.get_objects(filter=[r.FPDF_PAGEOBJ_PATH], max_depth=6):
        n = r.FPDFPath_CountSegments(o.raw)
        r.FPDFPath_GetDrawMode(o.raw, fill, stroke)
        if not 4 <= n <= 400 or not fill.value or stroke.value:
            continue
        order, points = [], []
        for i in range(n):
            s = r.FPDFPath_GetPathSegment(o.raw, i)
            r.FPDFPathSegment_GetPoint(s, x, y)
            order.append(str(r.FPDFPathSegment_GetType(s))); points += [round(x.value, 3), round(y.value, 3)]
        order = "".join(order)
        for i, j, (a, b, c, d) in _apart(order, points, o):
            if max(c - a, d - b) > 60:
                continue
            a, b, c, d = a - left, H - (d - bottom), c - left, H - (b - bottom)
            box = {"none": (a, b, c, d), "ROTATE_90": (b, W - c, d, W - a), "ROTATE_180": (W - c, H - d, W - a, H - b),
                   "ROTATE_270": (H - d, a, H - b, c)}[transpose]
            at = points[2 * i:2 * j]
            if j - i <= 5 and all(u == p or v == q for u, v, p, q in zip(at[::2], at[1::2], at[2::2], at[3::2])):
                l, t, m, n = box                          # a bar as it stands on the upright page: on a turned one an l lies like a dash
                at = [l, t, m, t, m, n, l, n, l, t][:2 * (j - i)]
            out.append((order[i:j], tuple(round(v, 3) for v in at), tuple(v * k for v in box)))
    return out


def _apart(order, points, obj):
    """[(first point, end, bounds)] of a path: one, but for plain bars far from each other. The l that ends a line and the I
    that begins the next are drawn in one go."""
    whole = [(0, len(order), obj.get_bounds())]
    starts = [i for i, t in enumerate(order) if t == "2"] + [len(order)]           # 2: move to
    if len(starts) < 3 or starts[0] or max(j - i for i, j in zip(starts, starts[1:])) > 5:
        return whole
    m, parts = obj.get_matrix(), []
    for i, j in zip(starts, starts[1:]):
        at = [m.on_point(points[2 * q], points[2 * q + 1]) for q in range(i, j)]
        parts.append((i, j, tuple(f(p[q] for p in at) for f, q in ((min, 0), (min, 1), (max, 0), (max, 1)))))
    size = max(max(b[2] - b[0], b[3] - b[1]) for _, _, b in parts)
    far = lambda p, q: max(max(p[0], q[0]) - min(p[2], q[2]), max(p[1], q[1]) - min(p[3], q[3])) > 0.4 * size
    return parts if all(far(p[2], q[2]) for p, q in zip(parts, parts[1:])) else whole


def _bare(text):
    return re.sub(r"\s", "", text)


def _digits(text):
    return re.findall(r"\d", text)


_LOOKS = str.maketrans({"I": "l", "|": "l", "’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "−": "-", "一": "-", "º": "°", **dict(zip("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789"))})


def _fold(ch):
    """The same for characters whose outlines are alike: the page reader's word on them stands."""
    return ch.translate(_LOOKS).lower()


def by_line(shapes, boxes):
    """For each line's box the outlines it is made of, from left to right, each once. An outline within reach of two lines
    belongs to the one whose middle is nearer."""
    out = [[] for _ in boxes]
    for s in shapes:
        x, y, wide, high = (s[2][0] + s[2][2]) / 2, (s[2][1] + s[2][3]) / 2, s[2][2] - s[2][0], s[2][3] - s[2][1]
        near = []
        for n, b in enumerate(boxes):
            size = min(b[3] - b[1], b[2] - b[0]) if b[3] - b[1] > 2.5 * (b[2] - b[0]) else b[3] - b[1]      # (a lone 1 is tall, too)
            aside = max(b[0] - x, x - b[2], 0) / size          # the reader's boxes cut a little off at the ends and below
            if aside <= 0.3 and b[1] - 0.1 * size <= y <= b[3] + 0.1 * size and high <= 1.1 * size and not (len(s[0]) <= 5 and wide > 1.2 * size):
                off = abs(2 * y - b[1] - b[3]) / (b[3] - b[1])                       # (no rules, no shading)
                near.append((aside > 0 or off > 0.6, off + 4 * aside, n))
        if near:
            line = out[min(near)[2]]
            if not any(s[0] == t[0] and max(abs(u - v) for u, v in zip(s[2], t[2])) < 1 for t in line):
                line.append(s)
    return [sorted(line, key=lambda s: s[2][0]) for line in out]


def is_sideways(line, made):
    if "sideways" in line or len(made) < 2:
        return "sideways" in line
    x, y = ([(s[2][k] + s[2][k + 2]) / 2 for s in made] for k in (0, 1))
    return max(y) - min(y) > 2 * (max(x) - min(x))


def respell_sideways(line, made, letters, ways):
    """Letters standing one above the other: read from below upwards or from above down, whichever is the more like what was
    read, or as the other such lines of the page (ways: how many of them went up, -1, and down, 1)."""
    old = _bare(line["text"])
    both = {way: _fill(letters.spell(sorted(made, key=lambda s: way * s[2][1]), alone=True), old) for way in (-1, 1)}
    both = {way: "".join(t) for way, t in both.items() if None not in t}
    if not both:
        return None
    like = lambda t: difflib.SequenceMatcher(None, _fold(old), _fold(t), autojunk=False).ratio()
    way = max(both, key=lambda w: (like(both[w]), ways[w]))
    new = both[way]
    if like(new) < LIKE:
        return None
    if len(both) == 2 and like(both[-way]) == like(new) and both[-way] != new:
        if ways[way] == ways[-way]:
            return None
    elif like(new) > 0.8 and len(new) > 1:
        ways[way] += 1
    if _digits(new) == _digits(old):
        return "same"
    text = line["text"] if _fold(new) == _fold(old) else new
    line.update(first_read=line["first_read"] if "first_read" in line else line["text"], text=text, sideways=True,
                score=max(line["score"], CONFIRMED), words=[{"text": text, "box": line["box"]}])
    return "changed"


class Letters:
    def __init__(self):
        self.groups, self.known = collections.defaultdict(list), {}
        self.votes, self.plain = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
        self.words = collections.Counter()
        self.rise = None                     # how much taller than a capital the l, b, d, h and k are, where all lines agree
        self.gaps = {}                       # how much nearer than usual the next letter stands after (1) and before (0) an outline

    def learn_gaps(self, rows):
        """The top of an f and the foot of a j lean over their neighbours: beside them a space looks too narrow."""
        near = collections.defaultdict(list)
        for line in rows:
            size = max((s[2][3] - s[2][1] for s in line), default=0)
            for a, b in zip(line, line[1:]):
                gap = (b[2][0] - a[2][2]) / size
                if -0.5 < gap < 0.2:         # within a word, and not one printed over the other
                    near[self.kind(a), 1].append(gap); near[self.kind(b), 0].append(gap)
        usual = statistics.median(g for gs in near.values() for g in gs) if near else 0
        self.gaps = {k: max(0, usual - statistics.median(gs)) for k, gs in near.items() if len(gs) >= 10}

    def leaning(self, a, b):
        """By how much the gap between two outlines is wider than it looks, as a share of the line's height."""
        return sum(self.gaps[k] for k in ((self.kind(a), 1), (self.kind(b), 0)) if k in self.gaps)

    def kind(self, shape):
        """The number of this outline: one for all that are drawn in the same order through nearly the same points."""
        if shape[:2] not in self.known:
            xs, ys = shape[1][::2], shape[1][1::2]
            size = max(max(xs) - min(xs), max(ys) - min(ys)) or 1
            at = [v for x, y in zip(xs, ys) for v in ((x - min(xs)) / size, (y - min(ys)) / size)]
            off, n = min(((max(abs(a - b) for a, b in zip(at, other)), n) for other, n in self.groups[shape[0]]), default=(1, 0))
            if off > SAME:
                n = len(self.known)
                self.groups[shape[0]].append((at, n))
            self.known[shape[:2]] = n
        return self.known[shape[:2]]

    def l_or_i(self, word, drawn=False):
        """l and I are one bar in many types. Among capitals it is an I; else the word the document has more often counts.
        drawn: the bars are told apart by their height already."""
        for m in re.finditer(r"[^\W\d_]{2,}", word):
            w = m[0]
            if not drawn and "l" in w and w.replace("l", "I").isupper() and len(re.sub("[lI]", "", w)) > 1:
                new = w.replace("l", "I")
            else:
                ways = [w] + [w[:i] + ("l" if ch == "I" else "I") + w[i + 1:] for i, ch in enumerate(w) if ch in "lI" and not drawn]
                if sum(ch.isupper() for ch in w) > 1:                          # "covID": letters drawn alike small and large
                    ways.append(w.upper())
                new = max(ways, key=lambda v: self.words[v])
                new = new if self.words[new] > 3 * self.words[w] else w
            word = word[:m.start()] + new + word[m.end():]
        return word

    def heights(self, line):
        """(height of the capitals, height of the small letters that rise highest) in this line, None where it has none or
        where its letters are of more than one size."""
        found = {True: [], False: []}
        for s, ch in zip(line, self.spell(line)):
            if ch and ch in CAPITALS + RISING:
                found[ch in CAPITALS].append(s[2][3] - s[2][1])
        return tuple(statistics.median(found[k]) if found[k] and max(found[k]) < 1.05 * min(found[k]) else None for k in (True, False))

    def learn_heights(self, rows):
        both = [low / cap for cap, low in map(self.heights, rows) if cap and low]
        usual = statistics.median(both) if both else 1
        self.rise = usual if len(both) >= 10 and sum(abs(r - usual) < 0.03 for r in both) > 0.9 * len(both) else None

    def bars(self, line, said):
        """{place in the line: letter} where the height tells: a capital O is an o as tall as the other capitals, and in many
        types a small l, a plain bar like an I, stands taller than a capital. A line without capitals, or without small letters that rise, goes by what the document's other lines say."""
        cap, low = self.heights(line)
        if self.rise:
            cap, low = cap or low and low / self.rise, low or cap and cap * self.rise
        out = {}
        for i, (s, ch) in enumerate(zip(line, said)):
            if (cap or low) and ch and ch.lower() in ALIKE:
                high = (s[2][3] - s[2][1]) / (cap or low)
                if 0.95 < high < 1.06 or 0.6 < high < 0.82:
                    out[i] = ch.upper() if high > 0.9 else ch.lower()
        if not cap or not low or low < 1.03 * cap:
            return out
        for i, (s, ch) in enumerate(zip(line, said)):
            high = s[2][3] - s[2][1]
            if ch in ("l", "I", "|") and min(abs(high - cap), abs(high - low)) < 0.25 * (low - cap):
                out[i] = "I" if abs(high - cap) < abs(high - low) else "l"
        return out

    def keys(self, line):
        """(kind, height, foot) of each outline, the last two against the line: they tell s from S and a comma from an apostrophe."""
        size, foot = max(s[2][3] - s[2][1] for s in line) or 1, statistics.median(s[2][3] for s in line)
        return [(self.kind(s), round((s[2][3] - s[2][1]) / size * 3), round((foot - s[2][3]) / size * 3)) for s in line]

    def learn(self, line, text, which=None):
        for i, (key, ch) in enumerate(zip(self.keys(line), _bare(text))):
            if which is None or which[i]:
                ch = unicodedata.normalize("NFKC", ch) if ch.isdigit() else ch
                self.votes[key][ch] += 1
                self.plain[key[0]][ch] += 1

    def spell(self, line, alone=False):
        """What each outline stands for; None where that is not known. alone: whatever its place in the line."""
        out = []
        for key in self.keys(line) if line else []:
            v = self.plain[key[0]] if alone else self.votes[key] if key in self.votes and sum(self.votes[key].values()) >= SEEN else self.plain[key[0]] if key[0] in self.plain else None
            ch, n = v.most_common(1)[0] if v else (None, 0)
            out.append(ch if v and n >= max(SEEN, SURE * sum(v.values())) else None)
        return out

    def learn_joined(self, line, text):
        """An outline that is several letters ("fi"): what the page reader has where only this one is unknown."""
        said, old = self.spell(line), _bare(text)
        for i, ch in enumerate(said):
            if ch is None and all(said[max(0, i - 3):i]) and all(said[i + 1:i + 4]):
                before, after = "".join(said[max(0, i - 3):i]), "".join(said[i + 1:i + 4])
                m = re.search(re.escape(before) + r"([^\s\d]{2,3})" + re.escape(after), old)
                if m and len(before) + len(after) >= 3:
                    for votes in (self.votes[self.keys(line)[i]], self.plain[self.kind(line[i])]):
                        votes[m.group(1)] += 1


def _doc_letters(pages):
    """The letters of a document, or None if its outlines are no letters. pages: [(outlines, lines)]."""
    letters, rows = Letters(), []
    for shapes, lines in pages:
        flat = [l for l in lines if "sideways" not in l and _bare(l["text"])]
        rows += zip(by_line(shapes, [l["box"] for l in flat]), [l["text"] for l in flat])
    even = [(line, text) for line, text in rows if len(line) == len(_bare(text))]
    if len(even) < 20 or len(even) < ENOUGH * len(rows):
        return None
    for line, text in even:
        letters.learn(line, text)
    first, letters.votes, letters.plain = [letters.spell(line) for line, _ in even], collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    for (line, text), said in zip(even, first):          # again, only where the neighbours fit: a line may happen to have as many of both
        fits = [True, *(a is not None and _fold(a) == _fold(b) for a, b in zip(said, _bare(text))), True]
        letters.learn(line, text, [fits[i] and fits[i + 2] and sum(fits) > 0.8 * len(fits) for i in range(len(line))])
    for line, text in rows:
        letters.words.update(re.findall(r"[^\W\d_]{2,}", text))
        if line:
            letters.learn_joined(line, text)
    letters.learn_gaps(line for line, _ in rows)
    letters.learn_heights(line for line, _ in rows if line)
    return letters


def _fill(said, old):
    """Outlines that are not known (a bullet, a % in a rare type) take the page reader's characters from the same place, never digits."""
    new = "".join(ch or "\0" for ch in said)
    at = [i for i, ch in enumerate(said) for _ in (ch or "\0")]
    out = list(said)
    for how, a, b, c, d in difflib.SequenceMatcher(None, _fold(old), _fold(new), autojunk=False).get_opcodes():
        part = old[a:b]
        if how == "replace" and set(new[c:d]) == {"\0"} and not _digits(part) and (d - c == b - a or d - c == 1 and b - a <= 3):
            for q in range(c, d):
                out[at[q]] = part if d - c == 1 else part[q - c]
    return out


def respell(line, made, letters, ways):
    """The line as its outlines spell it, in its text and its words. "changed", "same", "doubt" (its numbers differ, and it is
    not certain that the outlines are all of it) or None (nothing to go by)."""
    old = _bare(line["text"])
    if not made or not old or all(len(s[0]) > DRAWING for s in made):
        return None
    if is_sideways(line, made):
        return respell_sideways(line, made, letters, ways)
    said = _fill(letters.spell(made), old)
    new = "".join(ch or "\0" for ch in said)
    if line["score"] < 0.5 and None not in letters.spell(made) and len(made) > 2 and made[-1][2][2] - made[0][2][0] > 0.7 * (line["box"][2] - line["box"][0]):
        old = new = "".join(said := letters.spell(made))                  # more likely misread than not: what is drawn counts alone
    agree = difflib.SequenceMatcher(None, _fold(old), _fold(new), autojunk=False)
    if None in said and not _digits(old):                                 # signs among the letters that the reader saw nothing of (arrowheads)
        odd = {q for how, _, _, c, d in agree.get_opcodes() if how == "insert" for q in range(c, d) if new[q] == "\0"}
        if odd and new.count("\0") == len(odd) and len(old) >= 6:
            at = [i for i, ch in enumerate(said) for _ in (ch or "\0")]
            gone = {at[q] for q in odd}
            made, said = ([v for i, v in enumerate(vs) if i not in gone] for vs in (made, said))
            new = "".join(said)
            agree = difflib.SequenceMatcher(None, _fold(old), _fold(new), autojunk=False)
    if None in said and _fold(new.replace("\0", "")) == _fold(old):       # drawn among the letters, and none of them (an arrow)
        line["score"] = max(line["score"], CONFIRMED)
        return "same"
    if None in said or agree.ratio() < LIKE and not ((line["score"] < 0.9 or "£" in new) and len(new) == len(old) <= 2) and not (_bare(new).isdigit() and _bare(old).isdigit() and abs(len(new) - len(old)) <= 1):
        if _digits(old) != _digits(new) and agree.ratio() >= LIKE and not any(ch is None for ch in said):
            line["score"] = min(line["score"], IN_DOUBT)
            return "doubt"
        return None
    keep = {}                                # where both have the same character but for case and the like, the reader's stands
    for a, b, n in agree.get_matching_blocks():
        keep.update({b + q: old[a + q] for q in range(n)                 # (an M is drawn unlike an m, an S like an s)
                     if old[a + q].lower() != new[b + q].lower() or old[a + q] == new[b + q] or new[b + q].lower() in "ckopsuvwxz"})
    owner = [s for s, ch in zip(made, said) for _ in ch]
    size = max(s[2][3] - s[2][1] for s in made)
    for how, a, b, c, d in agree.get_opcodes():
        if how == "delete" and old[a:b].isdigit() and (owner[c][2][0] if c < len(owner) else line["box"][2]) - (owner[c - 1][2][2] if c else line["box"][0]) < 0.6 * size * (b - a):
            continue                         # no room for it on the page
        if how == "delete" and b - a == 1 and (a == 0 or b == len(old)) and len(old) >= 10:
            continue                         # the end of the text beside it, or a mark: at the edge of a line, and not drawn in it
        if how == "replace" and any({old[a:b], new[c:d]} <= alike for alike in ({",", "'"}, {".", "•", "·"}, {"'", "l", "I"}, {"_", "-"})):    # one outline, told apart by height or size
            keep[c] = old[a:b]
        elif how == "delete" and len(new) < len(old) and any(ch.isalnum() for ch in old[a:b]):
            if _digits(old[a:b]):        # an outline may be missing here
                line["score"] = min(line["score"], IN_DOUBT)
                return "doubt"
            return None
    at, words, last = 0, [], None
    high = max((s[2][3] - s[2][1] for s, ch in zip(made, said) if ch.isalnum() or ch in "£$€¥₹"), default=0)
    foot = statistics.median([s[2][3] for s in made if s[2][3] - s[2][1] >= 0.75 * high] or [s[2][3] for s in made])     # of the full-sized ones: in "£⁵⁶" the marks are the most
    spaces = {len(_bare(line["text"][:m.start()])) for m in re.finditer(r"\s+", line["text"])}
    spaces = {b + spot - a for a, b, n in agree.get_matching_blocks() for spot in spaces if a < spot <= a + n}
    bars, unsure = letters.bars(made, said), set()
    for i, (s, ch) in enumerate(zip(made, said)):
        text = bars[i] if i in bars else "".join(keep[at + q] if at + q in keep else c for q, c in enumerate(ch))
        if ch.isdigit():                                 # the mark of a footnote: small, and standing higher than the rest
            text = unicodedata.normalize("NFKC", text)
            if s[2][3] - s[2][1] < 0.75 * high and foot - s[2][3] > 0.2 * high:
                text = text.translate(RAISED)
        at += len(ch)
        gap = last is not None and s[2][0] - last[2][2] + (letters.leaning(last, s) * size if apart_from(text, words) else 0)     # as wide as a space, or nearly and the page reader saw one
        if last is None or gap > (0.2 if at - len(ch) in spaces else 0.38) * size:
            if last is not None:
                words.append({"text": " ", "box": [last[2][2], line["box"][1], s[2][0], line["box"][3]]})
            words.append({"text": text, "box": [s[2][0], line["box"][1], s[2][2], line["box"][3]]})
        else:
            words[-1]["text"] += text; words[-1]["box"][2] = max(words[-1]["box"][2], s[2][2])
        cut = next((q for q in range(1, len(ch)) if at - len(ch) + q in spaces), None)
        if cut:                                          # "l I" drawn in one go
            words[-1]["text"] = words[-1]["text"][:cut - len(ch)]
            x = (s[2][0] + s[2][2]) / 2
            words[-1]["box"][2] = x
            words += [{"text": " ", "box": [x, line["box"][1], x, line["box"][3]]},
                      {"text": text[cut:], "box": [x, line["box"][1], s[2][2], line["box"][3]]}]
        last = s
        if i not in bars and {*text} & {*"lI|"}:
            unsure.add(len(words) - 1)
    for i, w in enumerate(words):
        w["text"] = letters.l_or_i(w["text"], bool(bars) and i not in unsure)
    text = "".join(w["text"] for w in words)
    line["score"] = max(line["score"], CONFIRMED)
    if text == line["text"]:
        return "same"
    line.update(first_read=line["first_read"] if "first_read" in line else line["text"], text=text, words=words)
    return "changed"


def apart_from(text, words):
    """A closing sign, a footnote mark or what follows an apostrophe or an opening bracket never needs a space made out."""
    return (text[:1].isalnum() and text[:1] not in "⁰¹²³⁴⁵⁶⁷⁸⁹" or text[:1] in "-–—(“\"") and words[-1]["text"][-1:] not in "('’‘“"


def _runs(shapes):
    """Letters standing close together, side by side or one above the other, as groups in reading order."""
    groups = []
    for s in sorted(shapes, key=lambda s: (s[2][0], s[2][1])):
        size = max(s[2][2] - s[2][0], s[2][3] - s[2][1])
        near = [g for g in groups if any(max(o[2][0], s[2][0]) - min(o[2][2], s[2][2]) <= 0.6 * size and max(o[2][1], s[2][1]) - min(o[2][3], s[2][3]) <= 0.6 * size for o in g)]
        groups = [g for g in groups if not any(g is n for n in near)] + [[o for g in near for o in g] + [s]]
    return groups


def respell_page(lines, shapes, letters, visible=lambda box: True):
    """All lines of a page, in place. How many ended how; letters and digits that are in none
    of its lines become lines of their own ("added"), unless they cannot be seen on the page ("hidden")."""
    for l in [l for l in lines if l["box"][3] - l["box"][1] > 1.25 * (l["box"][2] - l["box"][0])]:
        made = sorted(by_line(shapes, [l["box"]])[0], key=lambda s: s[2][1])
        size = max((max(o[2][2] - o[2][0], o[2][3] - o[2][1]) for o in made), default=0)

        def split(gap):
            rows = [[s] for s in made[:1]]
            for s in made[1:]:
                rows.append([s]) if s[2][1] - max(o[2][3] for o in rows[-1]) > gap * size else rows[-1].append(s)
            return rows
        rows = split(0.6)
        if len(rows) == 1 and not is_sideways(l, made) and any(len(r) > 2 for r in split(-0.15)[1:]):      # a sign right above a word
            rows = split(-0.15)
        said = [letters.spell(sorted(r, key=lambda s: s[2][0]), alone=True) for r in rows]
        if len(rows) > 1 and not any(None in t for t in said) and not any(len(r) > 2 and is_sideways({}, r) for r in rows):       # no word on its side: values of a column, one under the other
            was = l["first_read"] if "first_read" in l else l["text"]
            for n, (r, t) in enumerate(zip(rows, said)):
                box = [min(s[2][0] for s in r) - 2, min(s[2][1] for s in r) - 2, max(s[2][2] for s in r) + 2, max(s[2][3] for s in r) + 2]
                one = {"text": "".join(t), "score": CONFIRMED, "box": box, "words": [{"text": "".join(t), "box": box}], "first_read": was}
                if n:
                    lines.append({"id": len(lines), **one})
                else:
                    l.pop("sideways", None); l.update(one)
    ways, did, per_line = collections.Counter(), collections.Counter(), by_line(shapes, [l["box"] for l in lines])
    for i in sorted(range(len(lines)), key=lambda i: -len(lines[i]["text"])):          # long ones first: they show which way a page is read
        how = respell(lines[i], per_line[i], letters, ways)
        did[how] += 1
        if how in ("same", "changed"):
            lines[i]["spelled"] = True           # every letter known by its outline: its numbers are the printed ones
    used = {id(s) for made in per_line for s in made}
    left = [s for s in shapes if id(s) not in used and len(s[0]) > 5 and (letters.spell([s], alone=True)[0] or "").isalnum()]      # no rules, no dashes
    for group in _runs(left):
        box = [f(s[2][k] for s in group) for k, f in enumerate((min, min, max, max))]
        up = len(group) > 1 and box[3] - box[1] > 1.25 * (box[2] - box[0])
        if not visible(box) or up and ways[-1] == ways[1]:
            did["hidden"] += len(group)
            continue
        if up:
            group = sorted(group, key=lambda s: (1 if ways[1] > ways[-1] else -1) * s[2][1])
        text = "".join(letters.spell(group, alone=True))
        box = [box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2]
        lines.append({"id": len(lines), "text": text, "score": CONFIRMED, "box": box, "words": [{"text": text, "box": box}],
                      "spelled": True, "not_seen": True, **({"sideways": True} if up else {})})
        did["added"] += len(group)
    for l in lines:                             # one drawing of two like parts side by side is no number
        if "spelled" not in l and len(_bare(l["text"])) < 3 and is_quote_mark([s for s in shapes if _within(s, l["box"])]):
            l.update(first_read=l["text"], text='"', words=[{"text": '"', "box": l["box"]}], score=CONFIRMED, spelled=True)
            did["changed"] += 1
    if used:                                    # hardly sure, and nothing is drawn there
        gone = {id(l) for l in lines if l["score"] < (0.9 if len(_bare(l["text"])) < 3 and not _digits(l["text"]) else 0.5) and any(ch.isalnum() and ch != "一" for ch in l["text"]) and all(len(s[0]) > DRAWING or _around(s, l["box"]) for s in shapes if _within(s, l["box"]))}
        lines[:] = [l for l in lines if id(l) not in gone]
        did["not there"] += len(gone)
        for i, l in enumerate(lines):
            l["id"] = i
    return did


def _within(s, b):
    return s[2][0] < b[2] and s[2][2] > b[0] and s[2][1] < b[3] and s[2][3] > b[1]


def _around(s, b):
    return s[2][0] <= b[0] and s[2][1] <= b[1] and s[2][2] >= b[2] and s[2][3] >= b[3]


def is_quote_mark(made):
    """One outline alone, of two parts that are the same and stand side by side: a double quotation mark."""
    if len(made) != 1:
        return False
    order, at, _ = made[0]
    n = len(order) // 2
    if len(order) % 2 or order[:n] != order[n:] or order.count("2") != 2:       # 2: move to
        return False
    (ax, ay), (bx, by) = ((at[k:k + 2 * n:2], at[k + 1:k + 2 * n:2]) for k in (0, 2 * n))
    dx, dy = bx[0] - ax[0], by[0] - ay[0]
    size = max(max(at[::2]) - min(at[::2]), max(at[1::2]) - min(at[1::2]))
    alike = all(abs(q - p - d) <= SAME * size for u, v, d in ((ax, bx, dx), (ay, by, dy)) for p, q in zip(u, v))
    return alike and abs(dx) >= max(ax) - min(ax) and abs(dy) <= SAME * size


def usual_spelling(lines):
    """Two letters may be drawn in one go ("II", "dj"), and the line stays as the reader had it. There a word seen only once is
    written as the document writes it elsewhere, if just the letters i, j, l and I tell the two apart. The lines it changed."""
    find = lambda l: re.findall(r"[^\W\d_]{4,}", l["text"])
    words = collections.Counter(w for l in lines for w in find(l))
    bars = lambda w: re.sub("[ijlI]", "l", w) if w[1:].islower() else re.sub("[ijlI]+", "l", w)      # "filing" is no "filling"
    alike, changed = collections.defaultdict(list), []
    for w, n in words.items():
        if n > 3:
            alike[bars(w)].append(w)
    for l in lines:
        new = {w: alike[bars(w)][0] for w in find(l) if "spelled" not in l and words[w] == 1 and len(alike[bars(w)]) == 1}
        if new:
            put = lambda t: re.sub(r"[^\W\d_]+", lambda m: new[m[0]] if m[0] in new else m[0], t)
            l.update(first_read=l["first_read"] if "first_read" in l else l["text"], text=put(l["text"]), words=[dict(w, text=put(w["text"])) for w in l["words"]])
            changed.append(l)
    return changed


def as_lines(text, now):
    """A title made of several lines, with each line as it is now; a footnote mark in it stays raised ("2025.90" is no number)."""
    for was, new in now.items():
        if len(was) > 8:
            text = text.replace(was, new)
    raised = {unicodedata.normalize("NFKC", w): w for l in now.values() for w in l.split() if re.search(r"[^\W\d⁰¹²³⁴⁵⁶⁷⁸⁹][⁰¹²³⁴⁵⁶⁷⁸⁹]|\.[⁰¹²³⁴⁵⁶⁷⁸⁹]", w)}
    plain = {w for l in now.values() for w in l.split()}
    return " ".join(raised[w] if w in raised and w not in plain else w for w in text.split(" "))


def main():
    import common as C, pypdfium2 as pdfium, numpy as np, unread, visual_read
    from PIL import Image
    run = pathlib.Path(sys.argv[1]); pdf = pdfium.PdfDocument(C.read_json(run / "manifest.json")["pdf"])
    found = []
    for p in range(1, C.n_pages(run) + 1):
        s1, w = C.stage1_valid(run, p), C.read_json(C.page_dir(run, p) / "words.json")
        if s1 and w and w["source"] == "ocr" and s1["route"] == "SCANNED":
            found.append((p, s1, w, outlines(pdf[p - 1], s1["orientation"]["applied_transpose"], C.STAGE1_DPI)))
    letters = _doc_letters([(shapes, w["lines"]) for _, _, w, shapes in found])
    total, done = collections.Counter(), []
    for p, s1, w, shapes in found if letters else []:
        before = [(l, l["text"]) for l in w["lines"]]
        d = C.page_dir(run, p)

        def visible(box):
            part = np.asarray(Image.open(d / "page150_upright.png").convert("L").crop([round(v) for v in box])).astype(int)
            return part.size > 0 and part.max() - part.min() > 60
        done.append((p, s1, w, d, before, respell_page(w["lines"], shapes, letters, visible)))
    usual = {id(l) for l in usual_spelling([l for _, _, w, *_ in done for l in w["lines"]])}
    for p, s1, w, d, before, did in done:
        did["changed"] += sum(id(l) in usual for l in w["lines"])
        total += did
        if not did["changed"] and not did["same"] and not did["doubt"] and not did["added"] and not did["not there"]:
            continue
        s1["n_ocr_lines"] = len(w["lines"])
        now = {was: l["text"] for l, was in before}
        for t in s1["tables"]:
            t["title_texts"] = [[src, now[x] if x in now else as_lines(x, now)] for src, x in t["title_texts"]]
        if s1["printed_label"] in now and now[s1["printed_label"]].isdigit():
            s1["printed_label"] = now[s1["printed_label"]]
            C.save_record(run, dict(C.load_record(run, p), printed_label_ocr=s1["printed_label"]))
        if did["changed"] or did["added"] or did["not there"]:
            img, pictures = np.asarray(Image.open(d / "page150_upright.png").convert("RGB")), [c["box_upright_150"] for c in s1["charts"]]
            seen = dict(C.read_json(d / "visual.json") or {"found": {}}, page=p, stage1_hash=s1["stage1_hash"], failed=None,
                        unread=unread.areas(np.asarray(Image.fromarray(img).convert("L")), w["lines"], pictures))
            try:
                seen["found"] = visual_read.read(img, w["lines"], pictures)
            except Exception as e:
                seen["failed"] = f"{type(e).__name__}: {e}"
                C.log_event(run, f"p{p} visual reading failed {seen['failed']}")
            C.atomic_write(d / "visual.json", seen)
        C.atomic_write(d / "words.json", w)
        C.atomic_write(d / "stage1.json", s1)
        (d / "tables.json").unlink(missing_ok=True)          # made from the lines as they were
    C.atomic_write(run / "letter_shapes.json", {"stage1_hash": C.stage1_hash(), "letters": bool(letters), "lines": {str(k): v for k, v in total.items()}})
    C.log_event(run, f"letter shapes: {dict(total) if letters else 'the pages hold none'}")


if __name__ == "__main__":
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    main()
