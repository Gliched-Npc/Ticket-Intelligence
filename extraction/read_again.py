"""The words of a page, read again line by line. Read as a whole page, the reader now and then drops or swaps a small
character ("since April 202.", "2o24") and is sure of it. So every line is cut out and read alone, twice: from the same
image and from a sharper one. The two make different mistakes (the sharper one gets digits right and capitals wrong).

A change counts only when both say the same, and never when it is a slip the reader is known for: a digit left out or made a
letter, a full stop for a comma. Between 1 and 7 the shape on the page decides. Capitals, and I against l, stay as first
read. Digits that neither of the two confirms lower the line's score, so what uses them is flagged.
"""
import difflib, re, unicodedata

AGAIN_DPI = 300
IN_DOUBT = 0.6       # the score of a line whose digits no second reading confirms (below common.LOW_CONF)


def _bare(s):
    return re.sub(r"\s+", "", s)


def _fold(s):
    return re.sub(r"[il|]", "i", unicodedata.normalize("NFKC", s).lower().replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-"))


def _digits(s):
    return re.findall(r"\d", unicodedata.normalize("NFKC", s))


def _changes(a, b):
    other = {(i, i + 1, y) for i, (x, y) in enumerate(zip(a, b)) if x != y}
    if len(a) == len(b) <= 8 and len(other) <= 1:        # a lone number: "71" and "11" differ in one place, not two
        return other
    out = set()
    for t, i, j, m, n in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if t != "equal":             # as many characters for as many: each is a change of its own
            out |= {(i + q, i + q + 1, b[m + q]) for q in range(j - i) if a[i + q] != b[m + q]} if j - i == n - m else {(i, j, b[m:n])}
    return out


def _signs(s):
    """The numbers of a text with their minus, brackets, points and commas. The commas of thousands are left out: the later readings
    drop them now and then, and 1,234 and 1234 are one number."""
    s = re.sub(r"\s+(?=[.,)])|(?<=[(.,])\s+", "", re.sub("[\u2010-\u2015\u2212]", "-", unicodedata.normalize("NFKC", s)))
    return [(re.sub("[£$€]", "", m.group(1)), m.group(2).replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", m.group(2)) else m.group(2)) for m in re.finditer(r"((?:(?<![^\s(])-|\()?[£$€]?-?)(\d+(?:[.,]\d+)*)", s)]


def _gaps(s):
    """Where a text has its spaces: after how many characters."""
    out, n = set(), 0
    for c in s.strip():
        if c.isspace():
            out.add(n)
        else:
            n += 1
    return out


_MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\b"


def _numbers(text):
    """The text with the letters o and l that stand in a number read as 0 and 1 ("2oo9", "£l25", "3l March"). As long as before."""
    def digits(m):
        t = m.group(0)
        litres = re.fullmatch(r"[\d.,]+[lI]", t) and not m.string[m.end():m.end() + 1].isalpha() and m.string[max(0, m.start() - 1):m.start()] not in tuple("£$€")
        return t if not re.search(r"\d", t) or litres else re.sub(r"[oO]", "0", re.sub(r"[lI]", "1", t))      # "2l": litres
    text = re.sub(r"(?<![^\W_])[\doOlI][\doOlI.,]*[\doOlI](?=(?:m|bn|k|th|st)?(?![^\W_]))", digits, text)
    text = re.sub(r"(?<=[£$€])[lI](?=\d|[lI]\d)|(?<=[£$€][lI])[lI](?=\d)", "1", text)
    return re.sub(r"\b([0-3]?)[lI](?=\s?" + _MONTH + ")", r"\g<1>1", text)


def _marks(part):
    """(ink, [columns of one mark]): what is printed in this image of a line, cut where a column is empty. The lines of a table
    and what reaches in at the sides are left out."""
    import numpy as np
    part = part.astype(int).mean(axis=2)
    if min(part.shape) < 8 or part.max() == part.min():
        return None, []
    away = np.abs(part - np.median(part))
    ink = away > 0.4 * away.max()
    ink = ink[ink.mean(axis=1) < 0.8]
    columns = np.nonzero(ink.any(axis=0))[0]
    marks = np.split(columns, np.nonzero(np.diff(columns) > 1)[0] + 1) if len(columns) else []
    return ink, [m for m in marks if m[0] > 0 and m[-1] < ink.shape[1] - 1 and ink[:, m[0]:m[-1] + 1].any(axis=1).mean() < 0.95]


def _is_seven(part, text, at):
    """Is the character at this place (spaces not counted) drawn as a 7, with a long bar on top, or as a 1? None: not to be told,
    because the characters in this image of the line do not stand apart."""
    import numpy as np
    ink, marks = _marks(part)
    if len(marks) != len(text):
        return None
    glyph = ink[:, marks[at][0]:marks[at][-1] + 1]
    rows = np.nonzero(glyph.any(axis=1))[0]
    high = rows[-1] - rows[0] + 1
    return bool(glyph[rows[0]:rows[0] + max(2, round(0.2 * high))].sum(axis=1).max() >= 0.42 * high)


def _hangs(part, text, at):
    """Does the sign at this place (spaces not counted) hang below the digits beside it, as a comma does and a point does not? None: not to be told."""
    ink, marks = _marks(part)
    if len(marks) != len(text) or not 0 < at < len(text) - 1:
        return None
    foot = [ink[:, m[0]:m[-1] + 1].any(axis=1).nonzero()[0] for m in marks[at - 1:at + 2]]
    high = foot[0][-1] - foot[0][0] + 1
    return None if high < 14 or len(foot[1]) > 0.6 * high else bool(foot[1][-1] - max(foot[0][-1], foot[2][-1]) >= 0.1 * high)


def _settle_signs(line, b, c, sharp):
    """A point, comma, minus or bracket of a number that neither later reading has: a comma or a point is told by its shape, for the
    rest the line is in doubt. b, c: the later readings; sharp: the line in the sharper image."""
    if _signs(line["text"]) in (_signs(b), _signs(c)) or _digits(line["text"]) not in (_digits(b), _digits(c)):
        return                                              # (other digits are the business of merge)
    bare = _bare(line["text"])
    told = {}
    for i, ch in enumerate(bare):
        if ch in ".," and bare[i - 1:i].isdigit() and bare[i + 1:i + 2].isdigit():
            hangs = _hangs(sharp, bare, i)
            if hangs is not None and hangs != (ch == ","):
                told[i] = "," if hangs else "."
    if told:
        n = 0
        for w in line["words"]:
            out = ""
            for ch in w["text"]:
                out, n = out + (ch if ch.isspace() else told[n] if n in told else ch), n + (not ch.isspace())
            w["text"] = out
        line.update(first_read=line["first_read"] if "first_read" in line else line["text"], text="".join(w["text"] for w in line["words"]).strip())
    if _signs(line["text"]) not in (_signs(b), _signs(c)):
        line["score"] = min(line["score"], IN_DOUBT)


def _left_out(part, text):
    """Are there more marks printed than characters read? The reader takes 111 for 11. Signs drawn in several marks say nothing."""
    text = _bare(text)
    return bool(re.search(r"\d", text)) and not re.search(r"[^\w£$€.,()+\u2013-]", text) and len(_marks(part)[1]) > len(text)


def _strokes(part):
    """How many marks, if each is a plain upright stroke as high as the others, like the 1s of 111; else 0."""
    ink, marks = _marks(part)
    boxes = [(rows[0], rows[-1], m[-1] - m[0] + 1) for m in marks for rows in [ink[:, m[0]:m[-1] + 1].any(axis=1).nonzero()[0]]]
    if not boxes or any(max(b[k] for b in boxes) - min(b[k] for b in boxes) > 2 for k in (0, 1)):
        return 0
    high = boxes[0][1] - boxes[0][0] + 1
    plain = all(w <= 0.5 * high and ink[:, m[-1] - max(1, w // 3) + 1:m[-1] + 1].any(axis=1).sum() >= 0.9 * high
                for (_, _, w), m in zip(boxes, marks))
    return len(marks) if high >= 8 and plain and all(_is_seven(part, "1" * len(marks), q) is False for q in range(len(marks))) else 0


def _pieces(part):
    """The words of this image of a line, each cut out alone: [(image, how many marks it holds)]."""
    ink, marks = _marks(part)
    if not marks:
        return []
    high, words = ink.any(axis=1).sum(), [[marks[0]]]
    for m in marks[1:]:
        if m[0] - words[-1][-1][-1] > 0.22 * high:
            words.append([])
        words[-1].append(m)
    side = max(2, int(0.15 * high))
    return [(part[:, max(0, w[0][0] - side):w[-1][-1] + 1 + side], len(w)) for w in words]


def look_closer(rec, line, part):
    """A line in doubt, its words read one by one and stretched, so that the strokes of 111 come apart. A number counts when it
    has as many characters as there are marks, in two of the readings alike, or all three say the same and marks only touch (fewer
    of them than characters: nothing is left out). True when every number of the line is settled."""
    import numpy as np
    ones = _strokes(part)
    if ones and re.fullmatch("[1lI]+", _bare(line["text"])):         # nothing but strokes, which the reader makes nonsense of
        if line["text"].strip() != "1" * ones:
            line.update(first_read=line["first_read"] if "first_read" in line else line["text"], text="1" * ones,
                        words=[{"text": "1" * ones, "box": line["box"]}])
        line["score"] = 0.95
        return True
    cuts = _pieces(part)
    if not cuts:
        return False
    wide = [np.repeat(p, 2, axis=0).repeat(k, axis=1).copy() for p, _ in cuts for k in (2, 3, 4)]
    got = [(_numbers(re.sub(r"\bf(?=[\dlI][\d,oO]+)", "£", r["rec_text"].strip())), float(r["rec_score"])) for r in rec(wide)]      # stretched, a £ looks like an f
    words, sure, clear = [], True, True
    for n, (cut, marks) in enumerate(cuts):
        said = [t for t, score in got[3 * n:3 * n + 3] if score >= 0.7 and "cid:" not in t]
        if any(re.fullmatch("1+", t) for t in said) and _strokes(cut):
            said = ["1" * marks] * 2
        good = [t for t in said if len(_bare(t)) == marks and said.count(t) > 1]
        if not good and len(said) == 3 and all(_digits(t) == _digits(said[0]) for t in said) and marks < min(len(_bare(t)) for t in said):
            good = sorted(said, key=said.count, reverse=True)
        clear = clear and len(said) >= 2
        words.append(good[0] if good else said[0] if said else "")
        sure = sure and (bool(good) or not any(_digits(t) for t in said))
    text = " ".join(words)
    if not sure or not _digits(text):
        return False
    if clear and difflib.SequenceMatcher(None, _bare(line["text"]), _bare(text), autojunk=False).ratio() < 0.8:
        line.update(first_read=line["first_read"] if "first_read" in line else line["text"], text=text, score=0.95,
                    words=[{"text": text, "box": line["box"]}])      # read as nonsense in one piece, clear word by word
        return True
    score, line["score"] = line["score"], 1.0
    merge(line, text, text, [part], numbers=True)
    settled = _digits(line["text"]) == _digits(text)
    line["score"] = 0.95 if settled else score
    return settled


def merge(line, b, c, images=(), numbers=False):
    """The line with what both later readings (b, c) say otherwise put right, in its text and in its words. numbers: only digits, and
    what stands between them, are taken over. True if changed."""
    words = [dict(w) for w in line["words"]]
    if _bare("".join(w["text"] for w in words)) != _bare(line["text"]):
        words = [{"text": line["text"], "box": line["box"]}]
    a, kb, kc = _bare(line["text"]), _bare(b), _bare(c)
    owner = [(n, m) for n, w in enumerate(words) for m, ch in enumerate(w["text"]) if not ch.isspace()]
    said = _changes(a, kb) & _changes(a, kc)
    seven = {i: next((v for v in (_is_seven(x, a, i) for x in images) if v is not None), None) for i, j, new in said if {a[i:j], new} == {"1", "7"}}
    settled = any(v is not None for v in seven.values())
    def worse(i, j, new):
        old = a[i:j]
        if numbers and not (re.fullmatch(r"[.,]*\d[\d.,]*", new) and re.fullmatch(r"[\dlIoOº°³]*", old)):
            return True
        if {old, new} == {"1", "7"}:
            return seven[i] is not (new == "7")
        return (len(_digits(new)) < len(_digits(old))                                       # left out, or made a letter ("10,0oo")
                or i == j == 0 and bool(_digits(new)) and not numbers                                       # from what is printed before the line
                or old in (",", ".") and a[i - 1:i].isdigit() and a[j:j + 1].isdigit()      # inside a number
                or old == "," and new == "." and a[j:j + 1].islower())
    both = [(i, j, new) for i, j, new in said if _fold(a[i:j]) != _fold(new) and not worse(i, j, new)]
    wide = _gaps(b) & _gaps(c) if kb == kc and not numbers else set()
    for i, j, new in sorted(both, reverse=True):           # from the end, so that the places before stay as they are
        if i == j:                                         # something left out: it belongs to the word before, unless a space is there
            at = _changes(a, kb)
            shift = i + sum(len(x[2]) - (x[1] - x[0]) for x in at if x[0] < i)
            before = i > 0 and (shift not in _gaps(b) or i == len(a))
            n, m = owner[i - 1] if before else owner[i]
            t = words[n]["text"]
            words[n]["text"] = t[:m + before] + new + t[m + before:]
        else:
            for q in range(j - 1, i - 1, -1):
                n, m = owner[q]
                t = words[n]["text"]
                words[n]["text"] = t[:m] + (new if q == i else "") + t[m + 1:]
    words = [w for w in words if w["text"]]
    if both or wide:
        out, k = [], 0
        for w in words:                                    # a space both see inside a word cuts it, the box by its letters
            t, box, cut = w["text"], w["box"], []
            for m, ch in enumerate(t):
                if k in wide and m and not t[m - 1].isspace() and not ch.isspace() and not (t[m - 1] in ",.0123456789" and ch.isdigit()):
                    cut.append(m)
                k += not ch.isspace()
            for s, e in zip([0, *cut], [*cut, len(t)]):
                x = [box[0] + (box[2] - box[0]) * v / len(t) for v in (s, e)]
                if s:
                    out.append({"text": " ", "box": [x[0], box[1], x[0], box[3]]})
                out.append({"text": t[s:e], "box": [x[0], box[1], x[1], box[3]]})
        words = out
    text = "".join(w["text"] for w in words).strip()
    changed = text != line["text"].strip() and _bare(text) != "" and (bool(both) or _gaps(text) != _gaps(line["text"]))
    if changed:
        line.update(first_read=line["first_read"] if "first_read" in line else line["text"], text=text, words=words)
    if _digits(line["text"]) not in (_digits(b), _digits(c)) and not settled:
        line["score"] = min(line["score"], IN_DOUBT)
    return changed


def read_again(rec, page, sharp, scale, lines, keep=()):
    """rec: the line reader; page: the image the lines were found in, sharp: the same at AGAIN_DPI, scale times as large (BGR
    arrays). Lines are put right in place. A speck the page reader took for a character (hardly sure, and nothing there when
    looked at alone) is taken out, except in the boxes of keep (tables: a lone mark there can mean something). Returns the
    number of model calls."""
    todo = [l for l in lines if "sideways" not in l and l["text"].strip() and l["box"][3] - l["box"][1] <= 1.25 * (l["box"][2] - l["box"][0])
            or l["score"] < 0.5]
    if not todo:
        return 0
    def cut(l, img, f, side):
        x0, y0, x1, y1 = (int(v * f) for v in l["box"])
        return img[max(0, y0):max(y1, y0 + 1), max(0, x0 - int(side * f)):max(x1, x0 + 1) + int(side * f)].copy()
    def read(img, f):
        cuts = [cut(l, img, f, 4) for l in todo]
        order = sorted(range(len(cuts)), key=lambda i: cuts[i].shape[1] / cuts[i].shape[0])      # like lengths together
        got = [None] * len(cuts)
        for i, r in zip(order, rec([cuts[i] for i in order])):
            got[i] = (r["rec_text"], float(r["rec_score"]))
        return got
    specks = set()
    for l in todo:
        now = _numbers(l["text"])
        if now != l["text"] and "".join(w["text"] for w in l["words"]) == l["text"]:
            n = 0
            for w in l["words"]:
                w["text"], n = now[n:n + len(w["text"])], n + len(w["text"])
            l.update(first_read=l["text"], text=now)
    signs = []
    for l, b, c in zip(todo, read(page, 1), read(sharp, scale)):
        b, c = (_numbers(b[0]), b[1]), (_numbers(c[0]), c[1])
        if l["score"] < 0.5 and max(b[1], c[1]) < 0.5:
            x, y = (l["box"][0] + l["box"][2]) / 2, (l["box"][1] + l["box"][3]) / 2
            if not any(k[0] <= x <= k[2] and k[1] <= y <= k[3] for k in keep):
                specks.add(id(l))
        elif min(b[1], c[1]) >= 0.85:
            merge(l, b[0], c[0], (cut(l, page, 1, 1), cut(l, sharp, scale, 1)))
        elif _digits(l["text"]) not in (_digits(b[0]), _digits(c[0])) and max(b[1], c[1]) >= 0.9:
            l["score"] = min(l["score"], IN_DOUBT)
        if id(l) not in specks and _left_out(cut(l, sharp, scale, 1), l["text"]):
            l["score"] = min(l["score"], IN_DOUBT)
        if id(l) not in specks and min(b[1], c[1]) >= 0.85:
            signs.append((l, b[0], c[0]))
    for l in todo:
        if l["score"] == IN_DOUBT:
            look_closer(rec, l, cut(l, sharp, scale, 1))
    for l, b, c in signs:
        if _bare("".join(w["text"] for w in l["words"])) == _bare(l["text"]):
            _settle_signs(l, b, c, cut(l, sharp, scale, 1))
    lines[:] = [l for l in lines if id(l) not in specks]
    for i, l in enumerate(lines):
        l["id"] = i
    return 2
