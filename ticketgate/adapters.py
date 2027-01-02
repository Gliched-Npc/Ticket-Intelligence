"""Adapters: fill the standard document model (ticketgate.docmodel).

NativeTextAdapter  reads a PDF's own text layer with pypdfium2.
FrozenRunAdapter   reads a frozen extraction run (OCR + two table readers)
                   and binds it to the PDF bytes by SHA-256.

Both take the PDF *bytes* the caller got from the release gate
(ticketgate.store.fetch_released_part); neither opens a part by path.

Everything here is generic: no page numbers, words or values of any
particular document. The frozen run's own files say which page is which.
"""

from __future__ import annotations

import ctypes
import glob
import hashlib
import json
import os
import re
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace

from ticketgate import docmodel as D
from ticketgate import figure_geometry as G
from ticketgate import side_names as SN

NATIVE_VERSION = "native-text/11"   # 2: XY-cut reading order, embedded figures; 3: sideways pages read as displayed
MANY_SEGMENTS = 40                  # a low-text page drawing more line segments than this gets a note
FROZEN_VERSION = "frozen-run/10"   # 2: figure OCR lines kept with boxes (B1); no header promotion (B3); 3: visual.json;
                                  # 4: tables split at a repeated heading and joined over a page break; 5: row names from the print
                                  # 6: group headings by repeated names, column names carried to the next page; 7: icons take the heading beside them
                                  # 8: a heading names the figure below it, not the one above; all columns of a colour reading
                                  # 9: a photo is no icon of the heading beside it; the words of a diagram box by box
                                   # 10: the title and text printed on a picture page; signs in table rows and time lines


class AdapterError(Exception):
    """The source cannot be turned into a document model. Fail closed."""


class FrozenRunMismatch(AdapterError):
    """A frozen file differs from its pinned hash, or the run is not for these bytes."""


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Reading order: recursive XY-cut (generic: N columns, boxed blocks, bands)
# ---------------------------------------------------------------------------

def _proj_gaps(spans: list[tuple[float, float]], min_gap: float) -> list[tuple[float, float]]:
    """Gaps wider than min_gap in the union of 1-D spans, left to right."""
    spans = sorted(spans)
    gaps, end = [], spans[0][1]
    for a, b in spans[1:]:
        if a - end > min_gap:
            gaps.append((end, a))
        end = max(end, b)
    return gaps


def xy_cut(items: list[tuple[list[float], object]], page_width: float, *, min_gutter: float,
           min_vgap: float, piece_gap: float | None = None, min_col_frac: float = 0.15,
           min_fill: float = 0.6, min_lines: int = 1, touching: bool = False) -> list[list[int]]:
    """Recursive XY-cut by geometry only. items: (box [x0, y0, x1, y1], line
    key or None). Returns leaves (lists of item indexes) in reading order.

    A node is first cut at vertical whitespace gutters into columns, left to
    right. A strip only counts as a column when it is at least min_col_frac
    of the page wide, has min_lines lines, and its lines fill it (median
    piece width >= min_fill of the strip; a piece is a run of one line's
    items without a gap > piece_gap). Table columns fail this test (narrow,
    or short pieces), so a failing strip is merged into its neighbour across
    the narrower gutter. With no column cut the node is cut at horizontal
    gaps into bands, each cut again; consecutive bands without columns are
    merged back into one leaf so a single flow (and a table) stays whole.
    touching: a wide item right above or below columns, without a gap of
    min_vgap, is a band of its own: else it would hide the columns."""

    def lines_of(idx):
        groups: dict = {}
        for i in idx:
            key = items[i][1] if items[i][1] is not None else ("item", i)
            groups.setdefault(key, []).append(items[i][0])
        return groups

    def is_column(idx) -> bool:
        x0 = min(items[i][0][0] for i in idx)
        x1 = max(items[i][0][2] for i in idx)
        width = x1 - x0
        groups = lines_of(idx)
        if width < min_col_frac * page_width or len(groups) < min_lines:
            return False
        pieces = []
        for boxes in groups.values():
            boxes = sorted(boxes)
            a, b = boxes[0][0], boxes[0][2]
            for bx in boxes[1:]:
                if piece_gap is not None and bx[0] - b > piece_gap:
                    pieces.append(b - a)
                    a = bx[0]
                b = max(b, bx[2])
            pieces.append(b - a)
        return statistics.median(pieces) >= min_fill * width

    def columns(idx: list[int]) -> list[list[int]] | None:
        gaps = _proj_gaps([(items[i][0][0], items[i][0][2]) for i in idx], min_gutter)
        if not gaps:
            return None
        strips: list[list[int]] = [[] for _ in range(len(gaps) + 1)]
        for i in idx:
            strips[sum(1 for g in gaps if items[i][0][0] >= g[1])].append(i)
        widths = [g[1] - g[0] for g in gaps]
        while len(strips) > 1:
            bad = [k for k, s in enumerate(strips) if not is_column(s)]
            if not bad:
                break
            k = bad[0]
            j = 0 if k == 0 else (k - 1 if k == len(strips) - 1 or widths[k - 1] <= widths[k] else k)
            strips[j:j + 2] = [strips[j] + strips[j + 1]]
            del widths[j]
        return strips if len(strips) > 1 else None

    def rec(idx: list[int]) -> tuple[list[list[int]], bool]:
        if len(idx) <= 1:
            return [idx], False
        strips = columns(idx)
        if strips is not None:
            return [leaf for s in strips for leaf in rec(s)[0]], True
        spans = [(items[i][0][1], items[i][0][3]) for i in idx]
        hg = _proj_gaps(spans, min_vgap)
        for g in _proj_gaps(spans, 0.0) if touching else []:
            if g not in hg:
                top, end = max([h[1] for h in hg if h[1] <= g[0]] + [float("-inf")]), min([h[0] for h in hg if h[0] >= g[1]] + [float("inf")])
                near = [i for i in idx if items[i][0][1] >= top and items[i][0][3] <= end]
                over, under = [i for i in near if items[i][0][3] <= g[0]], [i for i in near if items[i][0][1] >= g[1]]
                if near and columns(near) is None and over and under and (columns(over) is None) != (columns(under) is None):
                    hg = sorted(hg + [g])
        if not hg:
            return [sorted(idx, key=lambda i: (items[i][0][1], items[i][0][0]))], False
        bands: list[list[int]] = [[] for _ in range(len(hg) + 1)]
        for i in idx:
            bands[sum(1 for g in hg if items[i][0][1] >= g[1])].append(i)
        done = [(band,) + rec(band) for band in bands]
        out, split, k = [], False, 0
        while k < len(done):
            band, leaves, sp = done[k]
            if not sp:
                # consecutive bands without columns are one flow
                flow = list(leaves[0])
                while k + 1 < len(done) and not done[k + 1][2]:
                    k += 1
                    flow += done[k][1][0]
                out.append(flow)
                k += 1
                continue
            # consecutive banded columns (a horizontal gap that happens to cross
            # every column) are read column by column when they share gutters
            j = k
            while j + 1 < len(done) and done[j + 1][2]:
                j += 1
            union = [i for d in done[k:j + 1] for i in d[0]]
            strips = columns(union)
            # the next bands join while the gutters still run through them
            # (a column that goes on after its neighbour ended)
            while strips is not None and j + 1 < len(done):
                bottom = max(items[i][0][3] for i in union)
                if min(items[i][0][1] for i in done[j + 1][0]) - bottom > 3 * min_vgap:
                    break                # a far band (a footer) stays a band of its own
                more = columns(union + done[j + 1][0])
                if more is None or len(more) < len(strips):
                    break
                j += 1
                union, strips = union + done[j][0], more
            if strips is not None:
                out.extend(leaf for s in strips for leaf in rec(s)[0])
            else:
                out.extend(leaf for d in done[k:j + 1] for leaf in d[1])
            split = True
            k = j + 1
        return out, split

    if not items:
        return []
    return rec(list(range(len(items))))[0]


def _one_box_per_text(regions: list[dict], lines: list[dict] = ()) -> list[dict]:
    """Two text regions over the same lines (one paragraph found twice) are one: else its lines would be shared out between them.
    Lines found both as text and as a heading are the heading, unless they end as a sentence does."""
    def heading_too(r: dict) -> bool:
        a = r["coordinate"]
        same = [t for t in regions if t["label"] == "paragraph_title" and _box_overlap(a, t["coordinate"]) > 0.8 * max(_area(a), _area(t["coordinate"]))]
        inside = [l["text"] for l in lines if _box_overlap(l["box"], a) > 0.5 * _area(l["box"])] if same else []
        return bool(inside) and not re.search(r"[.:;,]$", inside[-1].strip())
    regions = [r for r in regions if r["label"] != "text" or not heading_too(r)]
    out: list[dict] = []
    for r in sorted(regions, key=lambda r: -_area(r["coordinate"])):
        box = [float(v) for v in r["coordinate"]]
        o = next((o for o in out if r["label"] == o["label"] == "text" and _box_overlap(box, o["coordinate"]) > 0.6 * _area(box)), None)
        if o is None:
            out.append(dict(r, coordinate=box))
        else:
            a = o["coordinate"]
            o.update(coordinate=[min(a[0], box[0]), min(a[1], box[1]), max(a[2], box[2]), max(a[3], box[3])], score=max(o["score"], r["score"]))
    return out


SURE_LINE = 0.95


def _bare_word(w: str) -> str:
    return w.strip(".,;:()'\"“”‘’")


def _letters_unsure(lines: list[dict], known: set[str] = frozenset()) -> list[str]:
    """A note when a page whose letters were checked by their outlines (extraction/letter_shapes.py) has lines that could not be.
    known: the words that were, anywhere in the document. A line read with confidence that has only these is no doubt; a
    number always is. A lone sign counts when it was hardly read."""
    def sure(l):
        words = l["text"].split()
        return l["score"] >= SURE_LINE and not any(ch.isdigit() for ch in l["text"]) and all(_bare_word(w) in known or not any(ch.isalnum() for ch in w) for w in words)
    left = [" ".join(l["text"].split()) for l in lines if "spelled" not in l and l["text"].strip() != "一" and not sure(l)
            and (n := len(re.findall(r"[^\W_]", l["text"]))) and (n > 1 or l["score"] < 0.5)]
    if not left or not any("spelled" in l for l in lines):
        return []
    return [f"{len(left)} line{'s' if len(left) > 1 else ''} of text could not be checked against the drawn letters: "
            + ", ".join(f'"{t[:60]}"' for t in left[:3]) + (", ..." if len(left) > 3 else "")]


def _large_lines(blocks: list[D.Block], lines: list[dict], inner: list[dict], height: float) -> list[D.Block]:
    """Short lines printed larger than the text of their page are headings, also where the layout model took them for text;
    one right under a heading of its size is that heading's next line.
    lines: the running text; inner: the lines inside figures, for a page that has no other."""
    plain = [b for b in blocks if b.kind == D.KIND_PARAGRAPH and b.label in ("text", "no_layout_region") and b.bbox]
    tall = lambda b: (b.bbox[3] - b.bbox[1]) / (b.text.count("\n") + 1)
    running = [[l["box"][3] - l["box"][1] for l in ls if len(l["text"].split()) > 5 and l["box"][2] - l["box"][0] > 3 * (l["box"][3] - l["box"][1])]
               for ls in (lines, inner)]
    if not any(running):
        return blocks
    body, gone = statistics.median(running[0] or running[1]), set()

    def under(a, b) -> bool:
        """b is printed right under a, in the same size and from the same edge."""
        return (0 <= b.bbox[1] - a.bbox[3] + 0.5 * tall(a) <= tall(a) and abs(a.bbox[0] - b.bbox[0]) < 2 * body
                and abs(tall(a) - tall(b)) < 0.25 * tall(b))
    def in_a_list(b) -> bool:
        """As close to the text above it as to the text below, all from one edge: a point of a list, not the start of a part."""
        level = [o for o in blocks if o is not b and o.bbox and o.kind == D.KIND_PARAGRAPH and abs(o.bbox[0] - b.bbox[0]) < 0.5 * body]
        up = min((b.bbox[1] - o.bbox[3] for o in level if o.bbox[3] <= b.bbox[1]), default=height)
        down = min((o.bbox[1] - b.bbox[3] for o in level if o.bbox[1] >= b.bbox[3]), default=height)
        return max(up, down) < body and abs(up - down) < 0.2 * body
    for b in plain:
        text, x0, y0, x1, y1 = b.text.strip(), *b.bbox
        letters = [c for c in text if c.isalpha()]
        if text.count("\n") > (b.label == "no_layout_region") or len(letters) < 3 or not (letters[0].isupper() and text[0].isalnum()) or text[-1] in ".,;:" or len(text.split()) > 12 \
                or tall(b) < 1.25 * body or x1 - x0 < y1 - y0 or y0 < 0.04 * height:
            continue
        others = [o for o in blocks if o is not b and o.bbox and o.block_id not in gone]
        if any(min(y1, o.bbox[3]) - max(y0, o.bbox[1]) > 0.5 * (y1 - y0) and tall(o) < 2 * tall(b) and "\n" not in o.text and 0 <= o.bbox[0] - x1 < 15 * body for o in others):
            continue                                                       # a name with its value beside it
        if in_a_list(b):
            continue
        above = next((o for o in others if o.kind == D.KIND_HEADING and under(o, b)), None)
        if above:
            above.text += "\n" + text
            above.text_norm = D.clean_text(above.text)
            above.bbox = [min(above.bbox[0], x0), above.bbox[1], max(above.bbox[2], x1), y1]
            above.words = list(above.words) + list(b.words)
            gone.add(b.block_id)
        elif not any(o.kind == D.KIND_PARAGRAPH and (under(b, o) or under(o, b)) for o in others):       # one line of a large quotation
            b.kind, b.label = D.KIND_HEADING, "large_font"
    for b in [b for b in blocks if b.kind == D.KIND_HEADING and b.bbox and b.block_id not in gone]:
        # a "heading" that goes on in small letters right below, in the same size, is the first line of that paragraph
        rest = next((o for o in plain if o.kind == D.KIND_PARAGRAPH and o.text[:1].islower() and under(b, o)), None)
        if rest:
            rest.text = b.text + "\n" + rest.text
            rest.text_norm = D.clean_text(rest.text)
            rest.bbox = [min(b.bbox[0], rest.bbox[0]), b.bbox[1], max(b.bbox[2], rest.bbox[2]), rest.bbox[3]]
            rest.words = list(b.words) + list(rest.words)
            gone.add(b.block_id)
    return [b for b in blocks if b.block_id not in gone]


def lines_in_order(lines: list[dict], tiles: bool = False, boxes: bool = False) -> list[dict]:
    """The lines of one block from top to bottom, but two or more columns side by side one after the other: their lines are
    no pairs. A narrow column of names is read name by name, each before the text beside it; rows of single
    lines that stand level (a name and its value) stay rows, unless they are running text.
    tiles: the lines of a picture, where words that touch from line to line and hold no number are one name each.
    boxes: the lines of a diagram: each box is read whole, whatever it holds, and the boxes of a row from left to right."""
    lines = sorted(lines, key=lambda l: (l["box"][1], l["box"][0]))
    if len(lines) < 2:
        return lines
    high = statistics.median(l["box"][3] - l["box"][1] for l in lines)
    level = lambda a, b, by: abs(a["box"][1] + a["box"][3] - b["box"][1] - b["box"][3]) / 2 < by * high
    if boxes or tiles and not any(ch.isdigit() for l in lines for ch in l["text"]):
        stacks = []
        for l in lines:
            on = [s for s in stacks if -0.5 * high < l["box"][1] - s[-1]["box"][3] < 0.3 * high and min(l["box"][2], s[-1]["box"][2]) > max(l["box"][0], s[-1]["box"][0])]
            (min(on, key=lambda s: abs(s[-1]["box"][0] + s[-1]["box"][2] - l["box"][0] - l["box"][2])) if on else stacks.append([]) or stacks[-1]).append(l)
        usual = [id(l) for l in lines_in_order(lines, tiles)] if boxes else []
        at = {l: i for i, l in enumerate(usual)}
        if boxes and all(id(l) in at for l in lines) and all(at[id(b)] == at[id(a)] + 1 for s in stacks for a, b in zip(s, s[1:])):
            return lines_in_order(lines, tiles)      # that order keeps every box whole, and a column of boxes together
        if boxes:
            rows = []
            for s in sorted(stacks, key=lambda s: s[-1]["box"][3] - s[0]["box"][1], reverse=True):      # the tallest box sets the row
                top, end = s[0]["box"][1], s[-1]["box"][3]
                on = next((r for r in rows if r[0][0]["box"][1] <= (top + end) / 2 <= r[0][-1]["box"][3]), None)
                rows.append([s]) if on is None else on.append(s)
            return [l for r in sorted(rows, key=lambda r: r[0][0]["box"][1]) for s in sorted(r, key=lambda s: s[0]["box"][0]) for l in s]
        if max(map(len, stacks)) <= 4:               # names, no running text
            out = []
            for s in stacks:                         # by the row their first lines stand in
                if out and s[0]["box"][1] - out[-1][0][0]["box"][1] < high:
                    out[-1].append(s)
                else:
                    out.append([s])
            return [l for row in out for s in sorted(row, key=lambda s: s[0]["box"][0]) for l in s]
    rows = []                                        # the pieces of one printed line, from left to right
    for l in lines:
        if rows and level(rows[-1][0], l, 0.3) and not any(min(l["box"][2], o["box"][2]) - max(l["box"][0], o["box"][0]) > high for o in rows[-1]):
            rows[-1].append(l)
        else:
            rows.append([l])
    lines = [l for r in rows for l in sorted(r, key=lambda l: l["box"][0])]
    if len(lines) < 5:
        return lines
    spans = lambda ls: [(l["box"][0], l["box"][2]) for l in ls]
    gaps = _proj_gaps(spans(lines), 0.25 * high)
    if not gaps and len(lines) >= 8:                 # one line read across the gap between two columns is cut there
        for l in lines:
            for a, b in _proj_gaps(spans([o for o in lines if o is not l]), 0.25 * high):
                words = [w for w in l["words"] if w["text"].strip()] if "words" in l and l["words"] else []
                cut = [[w for w in words if (w["box"][0] + w["box"][2]) / 2 < (a + b) / 2], [w for w in words if (w["box"][0] + w["box"][2]) / 2 >= (a + b) / 2]]
                if all(cut) and cut[0][-1]["box"][2] <= b and cut[1][0]["box"][0] >= a:
                    parts = [dict(l, text=" ".join(w["text"].strip() for w in c), words=c,
                                  box=[max(c[0]["box"][0], b * k), l["box"][1], c[-1]["box"][2] if k else min(c[-1]["box"][2], a), l["box"][3]]) for k, c in enumerate(cut)]
                    return lines_in_order([o for o in lines if o is not l] + parts, tiles)
    strips = [[] for _ in range(len(gaps) + 1)]
    for l in lines:
        strips[sum(1 for g in gaps if l["box"][0] >= g[1])].append(l)
    k = 0
    while len(strips) > 1 and k < len(strips):       # one line alone is no column
        if len(strips[k]) < 2:
            j = k - 1 if k else 0
            strips[j:j + 2] = [[l for l in lines if any(l is o for o in strips[j] + strips[j + 1])]]
            k = 0
        else:
            k += 1
    if len(strips) == 1:                             # a line over the whole width between them: what is above it and what is below
        cuts = _proj_gaps([(l["box"][1], l["box"][3]) for l in lines], 0.3 * high)
        if not cuts or not any(level(a, b, 0.5) for a, b in zip(lines, lines[1:])):
            return lines
        cut = max(cuts, key=lambda g: g[1] - g[0])
        parts = [l for l in lines if l["box"][1] < cut[1]], [l for l in lines if l["box"][1] >= cut[1]]
        return [l for p in parts for l in (lines_in_order(p, tiles) if len(p) < len(lines) else p)]
    first, rest = strips[0], [l for s in strips[1:] for l in s]
    marked = lambda s: 2 * sum(bool(re.match(r"\s*[•·●▪■\-–—]", l["text"])) for l in s) >= len(s)
    prose = [s for s in strips if statistics.median(len(l["text"].split()) for l in s) >= 3
             and statistics.median(b["box"][1] - a["box"][3] for a, b in zip(s, s[1:])) < 0.4 * high]
    if not all(map(marked, strips)) and len(prose) < 2 and all(sum(any(level(a, b, 0.3) for b in o) for a in s) >= 0.8 * len(s)
                                            for s, o in ((first, rest), *((s, first) for s in strips[1:]))):
        return lines
    names = [[first[0]]]
    for l in first[1:]:
        if l["box"][1] - names[-1][-1]["box"][3] > 0.6 * high:
            names.append([])
        names[-1].append(l)
    x0, x1 = min(l["box"][0] for l in lines), max(l["box"][2] for l in lines)
    if len(strips) == 2 and len(names) > 1 and max(l["box"][2] for l in first) - x0 < 0.35 * (x1 - x0) and len(rest) > len(first):
        out, mid = [], [(n[0]["box"][1] + n[-1]["box"][3]) / 2 for n in names]
        for n, a, b in zip(names, mid, mid[1:] + [None]):
            stop = len(rest)
            if b is not None:                        # the text of the next name begins after the widest gap between the two
                at = [i for i in range(1, len(rest)) if rest[i]["box"][3] > a and rest[i - 1]["box"][1] < b]
                stop = max(at, key=lambda i: rest[i]["box"][1] - rest[i - 1]["box"][3]) if at else 0
            out += n + rest[:stop]
            rest = rest[stop:]
        return out + rest
    return [l for s in strips for l in lines_in_order(s, tiles)]


def reading_order(blocks: list[D.Block], page_width: float) -> None:
    """Set block.order by recursive XY-cut over the block boxes: columns left
    to right (any number), boxed side blocks as their own column, full-width
    blocks as bands. Blocks without a box go last."""
    with_box = [b for b in blocks if b.bbox]
    without = [b for b in blocks if not b.bbox]
    ordered: list[D.Block] = []
    if with_box:
        leaves = xy_cut([(b.bbox, None) for b in with_box], page_width,
                        min_gutter=0.01 * page_width, min_vgap=0.012 * page_width,
                        min_fill=0.0, touching=True)   # blocks are whole units: no fill test
        ordered = [with_box[i] for leaf in leaves for i in leaf]
    ordered.extend(without)
    for i, b in enumerate(ordered):
        b.order = i
    blocks.sort(key=lambda b: b.order)


# ---------------------------------------------------------------------------
# Native text layer
# ---------------------------------------------------------------------------

@dataclass
class _Seg:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    line: int = -1          # baseline number (words only)
    bold: bool = False      # the name of its font says so


@dataclass
class _Line:
    segs: list[_Seg]
    top: float
    bottom: float
    size: float

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segs)

    @property
    def x0(self) -> float:
        return min(s.x0 for s in self.segs)

    @property
    def x1(self) -> float:
        return max(s.x1 for s in self.segs)


def _values_only(ln) -> bool:
    """A line of values alone (not column labels such as years or units)."""
    return not _is_header_line(ln) and all("number" in D.parse_number(g.text)[0] or D.parse_number(g.text)[0] == ["dash_empty"] for g in ln.segs)


def _merge_offset_lines(lines: list) -> list:
    """A row whose label is set on two lines with its values centred between them ('SCS Pay Band 1' /
    values / '(Deputy Director)', each line less than 0.6 of a line height below the last) is one line:
    the label lines are joined where they overlap. Only where one of the lines is values alone, so text
    in two columns of a page is never joined."""
    out: list = []
    last_top, has_values = None, False
    for ln in lines:
        h = max(ln.bottom - ln.top, 1.0)
        if out and last_top is not None and 0 <= ln.top - last_top < 0.6 * h and (has_values or _values_only(ln)):
            g = out[-1]
            segs = [_Seg(x.text, x.x0, x.x1, x.top, x.bottom, x.size) for x in g.segs]
            for n in ln.segs:
                hit = next((x for x in segs if min(x.x1, n.x1) - max(x.x0, n.x0) > 0), None)
                if hit is None:
                    segs.append(_Seg(n.text, n.x0, n.x1, n.top, n.bottom, n.size))
                else:
                    hit.text, hit.x0, hit.x1 = hit.text + " " + n.text, min(hit.x0, n.x0), max(hit.x1, n.x1)
            out[-1] = _Line(sorted(segs, key=lambda x: x.x0), g.top, max(g.bottom, ln.bottom), max(g.size, ln.size))
            last_top, has_values = ln.top, has_values or _values_only(ln)
            continue
        out.append(ln)
        last_top, has_values = ln.top, _values_only(ln)
    return out


def _table_run_end(lines: list, i: int) -> int:
    """End of the table run starting at lines[i]: lines with >= 3 segments,
    and a shorter line between two of them that sits close to both and reads
    as a continuation, not a capitalised sub-heading (the second line of a
    wrapped row label or column header: 'safety staff', '2022', "£'000")."""
    j = i
    while j < len(lines):
        if len(lines[j].segs) >= 3:
            j += 1
            continue
        # a label ending in ':' introduces the rows under it ('Adjustments to remove non-cash items:')
        lead = lines[j].text.rstrip().endswith(":") and len(lines[j].segs) == 1
        if j > i and j + 1 < len(lines) and len(lines[j + 1].segs) >= 3 and (lead or not lines[j].text[:1].isupper()) \
                and not any("number" in D.parse_number(s.text)[0] and not D.is_period_label(s.text)
                            for s in lines[j].segs):      # a short line of values is a subtotal, not a wrap
            near = 2.0 * max(lines[j].size, 1.0)
            if lines[j].top - lines[j - 1].bottom < near and lines[j + 1].top - lines[j].bottom < near:
                j += 1
                continue
        break
    return j


_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_HEADER_TOKEN = re.compile(r"notes?|(?:\d{1,2}\s+)?" + _MONTHS + r"\s+\d{4}|(?:19|20)\d{2}(?:\s?[/-]\s?\d{2,4})?"
                           r"|[£$€]\s?['’]?000s?|[£$€]\s?(?:m|bn)|%", re.I)
_HEADER_LINE = re.compile(r"\s*(?:(?:" + _HEADER_TOKEN.pattern + r")\s*)+", re.I)


def _header_parts(ln) -> list[tuple[str, float, float]] | None:
    """The column labels of a line made of labels only (years, dates, units, 'Notes': "2023/24 2022/23",
    "£'000 £'000", "Notes 31 March 2024 31 March 2023"), each with its x-range; None for any other line.
    Labels inside one segment get x-ranges in proportion to their characters."""
    parts = []
    for sg in ln.segs:
        if not _HEADER_LINE.fullmatch(sg.text):
            return None
        w = (sg.x1 - sg.x0) / max(len(sg.text), 1)
        parts += [(m.group(0), sg.x0 + w * m.start(), sg.x0 + w * m.end()) for m in _HEADER_TOKEN.finditer(sg.text)]
    return parts or None


def _notes_only(ln) -> bool:
    return all(re.fullmatch(r"notes?", s.text.strip(), re.I) for s in ln.segs)


def _split_labels(sg) -> list:
    """A segment holding two or more column labels ("31 March 2024 31 March 2023") as one segment per label;
    any other segment as it is."""
    if not _HEADER_LINE.fullmatch(sg.text):
        return [sg]
    ms = list(_HEADER_TOKEN.finditer(sg.text))
    if len(ms) < 2:
        return [sg]
    w = (sg.x1 - sg.x0) / max(len(sg.text), 1)
    return [_Seg(m.group(0), sg.x0 + w * m.start(), sg.x0 + w * m.end(), sg.top, sg.bottom, sg.size) for m in ms]


def _is_header_line(ln) -> bool:
    return _header_parts(ln) is not None


def _displayed(page):
    """PDF box (left, bottom, right, top) -> (x0, top, x1, bottom) on the page as shown, its /Rotate applied."""
    w, h = page.get_size()
    return {0: lambda l, b, r, t: (l, h - t, r, h - b),
            90: lambda l, b, r, t: (b, l, t, r),
            180: lambda l, b, r, t: (w - r, b, w - l, t),
            270: lambda l, b, r, t: (w - t, h - r, w - b, h - l)}[page.get_rotation()]


def _drawn(page, pdfium_c) -> tuple[list[tuple], list[tuple]]:
    """As displayed: the filled shapes of the page in paint order (x0, top, x1, bottom, colour), and its
    horizontal lines (x0, x1, y)."""
    import ctypes
    shown, fills, rules = _displayed(page), [], []
    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_PATH], max_depth=4):
        mode, stroke = ctypes.c_int(), ctypes.c_int()
        rgba = [ctypes.c_uint() for _ in range(4)]
        if not pdfium_c.FPDFPath_GetDrawMode(obj.raw, mode, stroke) or not (mode.value or stroke.value):
            continue
        box = shown(*obj.get_bounds())
        if box[3] - box[1] <= 5 and box[2] - box[0] >= 15:      # the bounds of a line include its width
            rules.append((box[0], box[2], (box[1] + box[3]) / 2))
        if mode.value and \
                pdfium_c.FPDFPageObj_GetFillColor(obj.raw, *rgba) and rgba[3].value:
            fills.append((*box, tuple(c.value for c in rgba[:3])))
    return fills, rules


def pdf_box(page, x0: float, top: float, x1: float, bottom: float) -> tuple[float, float, float, float]:
    """The inverse of _displayed: a box on the page as shown -> PDF (left, bottom, right, top)."""
    w, h = page.get_size()
    return {0: (x0, h - bottom, x1, h - top), 90: (top, x0, bottom, x1),
            180: (w - x1, top, w - x0, bottom), 270: (h - bottom, w - x1, h - top, w - x0)}[page.get_rotation()]


MIN_RUNNING_WORDS = 20    # words outside tables that show the size of the running text


class NativeTextAdapter:
    """Pages with a text layer. A page whose layer has fewer than
    min_chars characters and that has an image is reported as needing OCR
    (no blocks); without an image it is read as it is, or blank."""

    def __init__(self, *, min_chars: int = 20, column_gap_em: float = 1.5,
                 heading_ratio: float = 1.2, word_gap_em: float = 0.25,
                 min_figure_frac: float = 0.02, max_figure_frac: float = 0.6):
        self.min_chars = min_chars
        self.word_gap_em = word_gap_em
        self.min_figure_frac = min_figure_frac
        self.max_figure_frac = max_figure_frac
        self.column_gap_em = column_gap_em
        self.heading_ratio = heading_ratio

    def build(self, pdf_bytes: bytes, tables: tuple[str, dict[int, list[dict]]] | None = None) -> D.Document:
        """tables: what docling_tables.read_tables returned for this PDF. Then no table is made from the
        spacing of the words; without it the spacing rules find the tables."""
        import pypdfium2 as pdfium
        import pypdfium2.raw as pdfium_c

        sha = hashlib.sha256(pdf_bytes).hexdigest()
        pdf = pdfium.PdfDocument(pdf_bytes)
        pages: list[D.Page] = []
        try:
            read, plain = [], []             # the words of every page; sizes of the document's words outside tables
            for i in range(len(pdf)):
                page = pdf[i]
                tp = page.get_textpage()
                read.append(self._words(page, tp, pdfium_c))
                boxes = [tb["bbox"] for tb in tables[1][i + 1]] if tables and i + 1 in tables[1] else []
                plain += [x.size for x in read[-1] if not x.bold
                          and not any(_inside(((x.x0 + x.x1) / 2, (x.top + x.bottom) / 2), box, pad=1.0) for box in boxes)]
                tp.close()
                page.close()
            usual = statistics.median(plain) if plain else 0.0
            for i in range(len(pdf)):
                page = pdf[i]
                w, h = page.get_size()
                tp = page.get_textpage()
                words = read[i]
                n_chars = tp.count_chars()
                # As the screen routes pages: little text needs OCR only with an image to OCR. Without
                # one the page is read from its text layer (a divider title) or is blank; much drawing
                # there is noted, since text drawn as outlines is not read.
                low = n_chars < self.min_chars
                objs = list(page.get_objects(max_depth=4)) if low else []
                needs_ocr = any(o.type == pdfium_c.FPDF_PAGEOBJ_IMAGE for o in objs)
                segments = sum(pdfium_c.FPDFPath_CountSegments(o.raw) for o in objs
                               if o.type == pdfium_c.FPDF_PAGEOBJ_PATH)
                label = None
                try:
                    label = pdf.get_page_label(i) or None
                except Exception:   # noqa: BLE001 - labels are optional
                    label = None
                pg = D.Page(physical=i + 1, printed=label,
                            printed_source="pdf_page_label" if label else None,
                            route="NEEDS_OCR" if needs_ocr else "TEXT_LAYER",
                            route_reason=f"text layer has {n_chars} chars (threshold {self.min_chars})",
                            coord_space="pt_top_left", size=[w, h])
                pg.n_source_words = len(words)
                if needs_ocr:
                    pg.notes.append("no usable text layer: OCR needed, not available in this adapter")
                elif words:
                    figs = self._figures(page, pdfium_c, w, h, pg)
                    page_tables = None if tables is None else tables[1][i + 1] if i + 1 in tables[1] else []
                    pg.blocks = self._page_blocks(i + 1, words, figs, w, page_tables, tables[0] if tables else None,
                                                  _drawn(page, pdfium_c) if page_tables else None, usual)
                    _attach_captions(pg.blocks, [w, h])
                else:
                    pg.blank = True
                    pg.notes.append("blank page: no text, no image")
                if low and not needs_ocr and segments > MANY_SEGMENTS:
                    pg.notes.append(f"little text but {segments} drawn line segments: text drawn as outlines is not read")
                pages.append(pg)
                tp.close()
                page.close()
        finally:
            pdf.close()
        D.mark_running_headers(pages)
        _number_and_label_pages(pages)
        if tables:
            _link_continuations(pages, same_headers=True)
            _recheck_continued(pages)
            _note_on_both(pages)
        return D.Document(document_key=sha, source_sha256=sha, adapter="native_text",
                          adapter_version=NATIVE_VERSION, n_pages=len(pages), pages=pages,
                          binding={"kind": "native_text", "source_sha256": sha,
                                   **({"table_reader": tables[0]} if tables else {})})

    # -- characters -> words ------------------------------------------------------
    def _words(self, page, tp, pdfium_c) -> list[_Seg]:
        """Characters grouped into baselines (not by the order or the line
        breaks pdfium generates), then into words at whitespace or a gap.
        Each word carries its baseline number (line)."""
        n = tp.count_chars()
        shown = _displayed(page)
        chars = []
        for i in range(n):
            code = pdfium_c.FPDFText_GetUnicode(tp.raw, i)
            ch = chr(code) if code else ""
            if ch in ("", "\ufffe", "\uffff") or ch.isspace():
                continue
            l, top, r, bottom = shown(*tp.get_charbox(i, loose=True))
            # the font size as drawn: many PDFs set "1 Tf" and scale the text
            # matrix to 10, so the bare font size is 1 and every space looks
            # like a column gap
            m = pdfium_c.FS_MATRIX()
            scale = abs(m.a * m.d - m.b * m.c) ** 0.5 \
                if pdfium_c.FPDFText_GetMatrix(tp.raw, i, ctypes.byref(m)) else 1.0
            size = float(pdfium_c.FPDFText_GetFontSize(tp.raw, i)) * scale or (bottom - top)
            chars.append((ch, l, r, top, bottom, size, i, self._bold(tp, i, pdfium_c)))
        chars.sort(key=lambda c: (c[4], c[1]))
        groups: list[list] = []
        for c in chars:
            if groups and abs(c[4] - groups[-1][0][4]) <= 0.5 * max(c[5], 1.0):
                groups[-1].append(c)
            else:
                groups.append([c])
        words: list[_Seg] = []
        for gid, g in enumerate(groups):
            g.sort(key=lambda c: (c[1], c[6]))
            buf: list = []
            for c in g:
                if buf and _superscript_digit(c, buf[-1]):
                    continue                 # a footnote marker drawn small and raised: not part of the word
                # a whitespace char was dropped, or the glyphs are a word space apart
                if buf and (c[6] != buf[-1][6] + 1 or c[1] - buf[-1][2] > self.word_gap_em * max(c[5], 1.0)):
                    words.append(self._seg(buf, gid))
                    buf = []
                buf.append(c)
            if buf:
                words.append(self._seg(buf, gid))
        return words

    @staticmethod
    def _bold(tp, i: int, pdfium_c) -> bool:
        name, flags = ctypes.create_string_buffer(128), ctypes.c_int()
        pdfium_c.FPDFText_GetFontInfo(tp.raw, i, name, 128, flags)
        return b"bold" in name.value.lower()

    @staticmethod
    def _seg(buf, line: int) -> _Seg:
        return _Seg(text="".join(c[0] for c in buf), x0=min(c[1] for c in buf),
                    x1=max(c[2] for c in buf), top=min(c[3] for c in buf),
                    bottom=max(c[4] for c in buf), size=statistics.median(c[5] for c in buf),
                    line=line, bold=all(c[7] for c in buf))

    def _line(self, words: list[_Seg]) -> _Line:
        """Words of one baseline -> segments split at wide gaps."""
        words = sorted(words, key=lambda s: s.x0)
        segs: list[_Seg] = []
        buf: list[_Seg] = [words[0]]
        for wd in words[1:]:
            if wd.x0 - buf[-1].x1 > self.column_gap_em * max(wd.size, 1.0):
                segs.append(self._join(buf))
                buf = []
            buf.append(wd)
        segs.append(self._join(buf))
        return _Line(segs=segs, top=min(s.top for s in segs), bottom=max(s.bottom for s in segs),
                     size=statistics.median(s.size for s in segs))

    @staticmethod
    def _join(ws: list[_Seg]) -> _Seg:
        return _Seg(text=" ".join(x.text for x in ws), x0=min(x.x0 for x in ws), x1=max(x.x1 for x in ws),
                    top=min(x.top for x in ws), bottom=max(x.bottom for x in ws),
                    size=statistics.median(x.size for x in ws), line=ws[0].line, bold=all(x.bold for x in ws))

    # -- page: XY-cut leaves -> lines -> blocks ---------------------------------
    def _page_blocks(self, page_no: int, words: list[_Seg], figs: list[list[float]],
                     page_w: float, tables: list[dict] | None = None, reader: str | None = None,
                     drawn: tuple[list, list] | None = None, usual: float = float("inf")) -> list[D.Block]:
        """usual: the size of the document's running text; the words of a page of tables may be headings only."""
        if not words and not figs:
            return []
        page_words = {x.text for x in words}
        if tables:
            from ticketgate import docling_tables as DT
            tables = [{**DT.whole_names(tb, (drawn or ([], []))[1]), **({"again": [DT.whole_names(x, (drawn or ([], []))[1]) for x in tb["again"]]}
                                                                        if "again" in tb else {})} for tb in tables]
            tables = [self._best_reading(page_no, tb, words, page_words, reader, drawn or ([], [])) for tb in tables]
            tables = [{**part, "key": f"{n:03d}" + (f"-{m}" if m > 1 else "")} for n, tb in enumerate(tables, 1)
                      for m, part in enumerate(DT.split_repeated(tb), 1)]
        table_words: list[list[_Seg]] = [[] for _ in tables or []]
        body = statistics.median(x.size for x in words) if words else 10.0
        # words inside an embedded figure belong to the figure, not the text flow
        fig_words: list[list[_Seg]] = [[] for _ in figs]
        flow: list[_Seg] = []
        for wd in words:
            cx, cy = (wd.x0 + wd.x1) / 2.0, (wd.top + wd.bottom) / 2.0
            t = next((t for t, tb in enumerate(tables or []) if _inside((cx, cy), tb["bbox"], pad=1.0)), None)
            if t is not None:
                table_words[t].append(wd)
                continue
            k = next((k for k, f in enumerate(figs) if _inside((cx, cy), f, pad=0.0)), None)
            if k is None:
                flow.append(wd)
            else:
                fig_words[k].append(wd)
        # tables are set in smaller print: beside them the body text itself would pass for headings
        plain = [x.size for x in flow if not x.bold]
        running = min(usual, statistics.median(plain)) if len(plain) >= MIN_RUNNING_WORDS else 0.0
        items = [([wd.x0, wd.top, wd.x1, wd.bottom], wd.line) for wd in flow] + \
                [(list(f), None) for f in figs] + [(list(tb["bbox"]), None) for tb in tables or []]
        leaves = xy_cut(items, page_w, min_gutter=1.0 * body, min_vgap=0.5 * body,
                        piece_gap=self.column_gap_em * body, min_lines=2)
        counter = [0]
        out: list[D.Block] = []
        for leaf in leaves:
            by_line: dict[int, list[_Seg]] = {}
            leaf_figs, leaf_tables = [], []
            for i in leaf:
                if i < len(flow):
                    by_line.setdefault(flow[i].line, []).append(flow[i])
                elif i < len(flow) + len(figs):
                    leaf_figs.append(i - len(flow))
                else:
                    leaf_tables.append(i - len(flow) - len(figs))
            lines = sorted((self._line(ws) for ws in by_line.values()),
                           key=lambda ln: (round(ln.top, 1), ln.x0))
            lines = _merge_offset_lines(lines)
            blocks = []
            # text above and below a table is never one block
            for end in [*sorted((tables[k]["bbox"][1] + tables[k]["bbox"][3]) / 2 for k in leaf_tables), float("inf")]:
                above = [ln for ln in lines if (ln.top + ln.bottom) / 2 < end]
                lines = [ln for ln in lines if (ln.top + ln.bottom) / 2 >= end]
                if above:
                    blocks += self._blocks(page_no, above, body, counter, spacing_tables=tables is None, running=running)
            blocks += [self._figure_block(page_no, k, figs[k], fig_words[k]) for k in leaf_figs]
            blocks += [self._docling_block(page_no, tables[k], table_words[k], page_words, reader, body, *(drawn or ([], [])))
                       for k in leaf_tables]
            blocks.sort(key=lambda b: b.bbox[1])
            out.extend(blocks)
        for i, b in enumerate(out):
            b.order = i
        if tables:
            _title_tables(out, body)
        return out

    def _spacing_reading(self, page_no: int, lines: list[list[_Seg]], body: float, n_cols: int) -> D.Reading | None:
        """The table read by the spacing rules, if they find one table with as many columns whose totals add up."""
        found = [b.table for b in self._blocks(page_no, _merge_offset_lines([self._line(ws) for ws in lines]), body, [0])
                 if b.table]
        if len(found) != 1:
            return None
        r = found[0].readings[found[0].primary]
        return r if len(r.columns) == n_cols and D.totals_add_up(r) else None

    def _best_reading(self, page_no: int, table: dict, words: list[_Seg], page_words: set[str], reader: str,
                      drawn: tuple[list, list]) -> dict:
        """The table, or the reading of it made again with the fewest joined rows. Another reading is only used when
        it has fewer joined rows, more values and no total that fails while today's do not."""
        if "again" not in table or not table["again"]:
            return table
        from ticketgate import docling_tables as DT
        body = statistics.median(x.size for x in words)

        def score(tb: dict) -> tuple[int, int, bool]:
            got = []
            for part in DT.split_repeated(tb):
                inside = [w for w in words if _inside(((w.x0 + w.x1) / 2, (w.top + w.bottom) / 2), part["bbox"], pad=1.0)]
                got.append(self._docling_block(page_no, {**part, "key": "0"}, inside, page_words, reader, body, *drawn)
                           .table.readings["text_layer"])
            return (sum(DT.is_merged_row(r) for g in got for r in g.rows),
                    sum(c.value is not None for g in got for r in g.rows for c in r.cells), all(g.passes for g in got))
        now = score(table)
        better = [(s, tb) for tb in table["again"] if (s := score(tb)) and s[0] < now[0] and s[1] > now[1] and s[2] >= now[2]]
        return min(better, key=lambda x: (x[0][0], -x[0][1]))[1] if better else table

    def _docling_block(self, page_no: int, table: dict, words: list[_Seg], page_words: set[str],
                       reader: str, body: float, fills: list[tuple], rules: list[tuple]) -> D.Block:
        """A table Docling found, with the words of the page inside its box. The title is set by _title_tables."""
        from ticketgate import docling_tables as DT
        by_line: dict[int, list[_Seg]] = {}
        for wd in words:
            by_line.setdefault(wd.line, []).append(wd)
        lines = sorted(by_line.values(), key=lambda ws: min(x.top for x in ws))
        text = "\n".join(" ".join(x.text for x in sorted(ws, key=lambda s: s.x0)) for ws in lines)
        printed: list[list[_Seg]] = []
        for wd in sorted(words, key=lambda x: x.top + x.bottom):
            if printed and abs(wd.top + wd.bottom - printed[-1][0].top - printed[-1][0].bottom) <= 0.8 * wd.size:
                printed[-1].append(wd)
            else:
                printed.append([wd])
        args = (table, page_words, reader, [[x.text for x in sorted(ws, key=lambda s: s.x0)] for ws in printed],
                words, fills, rules)
        reading = DT.to_reading(*args)
        rule = "single reading from the text layer (Docling); numbers checked against the page's words"
        if DT.has_merged_rows(reading):
            other = self._spacing_reading(page_no, lines, body, len(reading.columns))
            if other:
                reading, rule = other, "Docling read rows as one; the spacing rules' reading adds up and is used"
            else:
                again = DT.to_reading(*args, rebuild=True)
                if again.passes and again.rows != reading.rows:
                    reading, rule = again, "Docling read rows as one; rows that match their printed lines are read from them"
        if "view" in table:
            rule = f"Docling read rows as one; the table was read again ({table['view']}); " + rule
        data = D.TableData(table_key=f"p{page_no:04d}-t{table['key']}", title=table["caption"], unit=None, unit_raw=None,
                           unit_source=None, readings={"text_layer": reading}, selected="text_layer",
                           primary="text_layer", alternate=None,
                           quality_class=D.Q_STAGE1_ONLY if reading.passes else D.Q_FAILED,
                           selection_rule=rule + "; arithmetic check on 'total' rows")
        return D.Block(block_id=f"p{page_no:04d}-t{table['key']}", kind=D.KIND_TABLE, label="text_layer_table",
                       bbox=[float(v) for v in table["bbox"]], order=0, text=text, text_norm=D.clean_text(text),
                       provenance=D.PROV_TEXT_LAYER, words=text.split(), table=data)

    def _figures(self, page, pdfium_c, w: float, h: float, pg: D.Page) -> list[list[float]]:
        """Embedded image regions big enough to be a figure (touching images
        merged). An image over most of the page is a page background or a
        scan under its text layer, not a figure: noted, not a region."""
        boxes = []
        shown = _displayed(page)
        for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=4):
            l, top, r, bottom = shown(*obj.get_bounds())
            box = [max(0.0, l), max(0.0, top), min(w, r), min(h, bottom)]
            if box[2] > box[0] and box[3] > box[1]:
                boxes.append(box)
        merged = True
        while merged:
            merged = False
            for i in range(len(boxes)):
                for j in range(i + 1, len(boxes)):
                    a, c = boxes[i], boxes[j]
                    if a[0] <= c[2] and c[0] <= a[2] and a[1] <= c[3] and c[1] <= a[3]:
                        boxes[i] = [min(a[0], c[0]), min(a[1], c[1]), max(a[2], c[2]), max(a[3], c[3])]
                        del boxes[j]
                        merged = True
                        break
                if merged:
                    break
        out = []
        for bx in boxes:
            frac = _area(bx) / (w * h)
            if frac >= self.max_figure_frac:
                pg.notes.append(f"image covering {frac:.0%} of the page treated as background, not a figure")
            elif frac >= self.min_figure_frac:
                out.append(bx)
        return sorted(out, key=lambda b: (b[1], b[0]))

    @staticmethod
    def _figure_block(page_no: int, k: int, box: list[float], words: list[_Seg]) -> D.Block:
        by_line: dict[int, list[_Seg]] = {}
        for wd in words:
            by_line.setdefault(wd.line, []).append(wd)
        lines = sorted((sorted(ws, key=lambda s: s.x0) for ws in by_line.values()),
                       key=lambda ws: (min(x.top for x in ws), ws[0].x0))
        ocr_lines = [{"text": " ".join(x.text for x in ws),
                      "box": [ws[0].x0, min(x.top for x in ws), max(x.x1 for x in ws),
                              max(x.bottom for x in ws)], "score": 1.0} for ws in lines]
        text = "\n".join(l["text"] for l in ocr_lines)
        return D.Block(block_id=f"p{page_no:04d}-f{k + 1:03d}", kind=D.KIND_CHART, label="image",
                       bbox=[float(v) for v in box], order=0, text=text, text_norm=D.clean_text(text),
                       provenance=D.PROV_TEXT_LAYER, words=text.split(),
                       chart={"status": D.CHART_NOT_READ,
                              "source_status": "embedded image in the PDF text layer; not read",
                              "region": k, "crop": None, "crop_sha256": None, "caption": None,
                              "ocr_lines": ocr_lines})

    # -- lines -> blocks --------------------------------------------------------
    def _blocks(self, page_no: int, lines: list[_Line], body: float,
                counter: list[int], spacing_tables: bool = True, running: float = 0.0) -> list[D.Block]:
        """Blocks of one reading-order leaf; body is the page's body size and
        counter the page's block number, so ids run on across leaves. running: the size of the text outside
        the tables; a heading is larger than that too, or bold."""
        if not lines:
            return []
        blocks: list[D.Block] = []
        run_end = _table_run_end if spacing_tables else (lambda _lines, k: k)
        i = 0

        def large(ln: _Line) -> bool:
            return ln.size >= self.heading_ratio * body and (
                ln.size >= 1.05 * running or all(s.bold for s in ln.segs))
        inherit: list[_Line] = []     # header lines of the statement so far: a later piece of it has the same columns

        def bid() -> str:
            counter[0] += 1
            return f"p{page_no:04d}-b{counter[0]:03d}"

        while i < len(lines):
            ln = lines[i]
            # table: a run of >= 2 consecutive lines with >= 3 segments (short wrapped lines inside it included)
            j = run_end(lines, i)
            if j - i >= 2:
                title_line = None
                prev = lines[i - 1] if i > 0 else None
                if prev is not None and len(prev.segs) == 1 and blocks \
                        and (ln.top - prev.bottom) < 2.0 * max(ln.size, 1.0) \
                        and blocks[-1].text.endswith(prev.text):
                    title_line = prev
                    last = blocks[-1]
                    # move the title line out of the previous block into the table
                    if last.text == prev.text:
                        blocks.pop()
                    else:
                        last.text = last.text[: -len(prev.text)].rstrip("\n")
                        last.text_norm = D.clean_text(last.text)
                        last.words = last.text.split()
                # column labels just above (a year band, "£'000"): moved into the table as its header lines
                start = i - (1 if title_line is not None else 0)
                k = start
                while k > 0 and _is_header_line(lines[k - 1]) \
                        and lines[k].top - lines[k - 1].bottom < 2.0 * max(lines[k].size, 1.0):
                    k -= 1
                above = lines[k:start]
                if all(_notes_only(x) for x in above):      # 'Note' alone says nothing about the columns
                    above = []
                htext = "\n".join(x.text for x in above)
                if above and blocks and blocks[-1].kind == D.KIND_PARAGRAPH and blocks[-1].text.endswith(htext):
                    last = blocks[-1]
                    if last.text == htext:
                        blocks.pop()
                    else:
                        last.text = last.text[: -len(htext)].rstrip("\n")
                        last.text_norm = D.clean_text(last.text)
                        last.words = last.text.split()
                else:
                    above = []
                if above:
                    inherit = above
                blocks.append(self._table_block(bid(), lines[i:j], title_line, page_no, above=above,
                                                inherited=[] if above else inherit))
                i = j
                continue
            # heading: larger font than the body text
            if large(ln):
                k = i + 1
                while k < len(lines) and large(lines[k]) \
                        and len(lines[k].segs) < 3:
                    k += 1
                blocks.append(self._text_block(bid(), D.KIND_HEADING, "large_font", lines[i:k]))
                inherit = []
                i = k
                continue
            # paragraph: consecutive body lines with a small vertical gap
            k = i + 1
            while k < len(lines):
                nxt = lines[k]
                gap = nxt.top - lines[k - 1].bottom
                if run_end(lines, k) - k >= 2:
                    break
                if large(nxt):
                    break
                if gap > 0.8 * max(lines[k - 1].size, 1.0):
                    break
                k += 1
            blocks.append(self._text_block(bid(), D.KIND_PARAGRAPH, "text", lines[i:k]))
            i = k
        return blocks

    @staticmethod
    def _text_block(block_id: str, kind: str, label: str, lines: list[_Line]) -> D.Block:
        text = "\n".join(ln.text for ln in lines)
        return D.Block(block_id=block_id, kind=kind, label=label,
                       bbox=[min(l.x0 for l in lines), min(l.top for l in lines),
                             max(l.x1 for l in lines), max(l.bottom for l in lines)],
                       order=0, text=text, text_norm=D.clean_text(text),
                       provenance=D.PROV_TEXT_LAYER, words=text.split())

    def _table_block(self, block_id: str, lines: list[_Line], title_line: _Line | None,
                     page_no: int, above: list[_Line] = (), inherited: list[_Line] = ()) -> D.Block:
        template = max(lines, key=lambda ln: len(ln.segs))
        anchors = [(s.x0, s.x1) for s in template.segs]
        centres = [(a0 + a1) / 2 for a0, a1 in anchors]

        step = min((b - a for a, b in zip(centres[1:], centres[2:])), default=1e9)
        pad = min(step, 4.0 * template.size)
        lo, hi = min(a0 for a0, _ in anchors[1:]) - pad, max(a1 for _, a1 in anchors[1:]) + pad

        def spread(hlines: list[_Line], cap: float | None) -> list[str | None]:
            # each value column takes the label nearest above it (a year band names all its sub-columns)
            names: list[str | None] = [None] * len(anchors)
            for hl in hlines:
                parts = _header_parts(hl) or [(g.text, g.x0, g.x1) for g in hl.segs]
                # only labels over the table's value columns (not text in the next column of the page)
                parts = [x for x in parts if lo <= (x[1] + x[2]) / 2 <= hi]
                if not parts:
                    continue
                pc = [(x0 + x1) / 2 for _, x0, x1 in parts]
                near = {c: min(range(len(parts)), key=lambda q: abs(pc[q] - centres[c])) for c in range(1, len(anchors))}
                got: dict[int, str] = {}
                nv = len(anchors) - 1
                if len(parts) < nv and nv % len(parts) == 0 and not _notes_only(hl):
                    # k band labels over k equal groups of columns, in order, wherever each label is aligned
                    m = nv // len(parts)
                    got = {c: parts[(c - 1) // m][0] for c in range(1, len(anchors))
                           if cap is None or abs(pc[(c - 1) // m] - centres[c]) <= cap * m}
                for q in ([] if got else range(len(parts))):
                    cols = sorted(c for c in near if near[c] == q)
                    # a label is centred over the columns it names: drop outer columns until it is
                    while len(cols) > 1 and abs(sum(centres[c] for c in cols) / len(cols) - pc[q]) > 0.5 * step:
                        cols.remove(max(cols, key=lambda c: abs(centres[c] - pc[q])))
                    for c in cols:
                        if cap is None or abs(pc[q] - centres[c]) <= cap:
                            got[c] = parts[q][0]
                # a header line names every value column but one (a notes column); labels over a few columns
                # only belong to another table
                if len(got) < len(anchors) - 2 and not _notes_only(hl):
                    continue
                for c, t in got.items():
                    names[c] = t if names[c] is None else names[c] + " " + t
            return names

        # labels carried from an earlier piece of the same statement only where they sit right over a column
        top_names = spread(list(above), None) if above else spread(list(inherited), 0.75 * (centres[-1] - centres[1]) / max(len(centres) - 2, 1))

        def column_of(seg: _Seg) -> int:
            best, best_ov = 0, -1e9
            for c, (a0, a1) in enumerate(anchors):
                ov = min(seg.x1, a1) - max(seg.x0, a0)
                if ov > best_ov:
                    best, best_ov = c, ov
            return best

        def is_numeric_row(row) -> bool:
            # column labels such as 2031 or 2024-25 are periods, not values
            return any(v is not None and "number" in D.parse_number(v)[0]
                       and not D.is_period_label(v) for v in row[1:])

        def join(into: list, row: list) -> None:
            for c, v in enumerate(row):
                if v is not None:
                    into[c] = v if into[c] is None else into[c] + " " + v

        grid: list[list[str | None]] = []
        for ln in lines:
            row: list[str | None] = [None] * len(anchors)
            for s in [p for g in ln.segs for p in _split_labels(g)]:
                c = column_of(s)
                row[c] = s.text if row[c] is None else row[c] + " " + s.text
            # a short line without values continues the row above (a wrapped label or header)
            if grid and len(ln.segs) < 3 and not is_numeric_row(row) and not ln.text.rstrip().endswith(":"):
                join(grid[-1], row)
            else:
                grid.append(row)

        header = grid[0] if not is_numeric_row(grid[0]) else None
        body = grid[1:] if header is not None else grid
        # header lines on more rows ('Income' over "£'000"): every leading row without values that fills
        # at least two value columns belongs to the header
        while header is not None and body and not is_numeric_row(body[0]) \
                and sum(v is not None for v in body[0][1:]) >= 2:
            header = list(header)
            join(header, body.pop(0))
        rows = []
        for r in body:
            cells = []
            for v in r[1:]:
                if v is None:
                    cells.append(D.Cell(raw=None, kinds=["missing"], value=None))
                else:
                    kinds, value = D.parse_number(v)
                    cells.append(D.Cell(raw=v, kinds=kinds, value=value))
            rows.append(D.Row(label=r[0] or "", cells=cells))
        columns = [h for h in header[1:]] if header is not None else [None] * (len(anchors) - 1)
        columns = [t if h is None else h if t is None else t + " " + h for t, h in zip(top_names[1:], columns)]
        reading = D.Reading(name="text_layer", reader="pdf text layer, columns by x-position",
                            provenance=D.PROV_TEXT_LAYER, columns=columns,
                            label_header=header[0] if header is not None else None,
                            headers_complete=all(bool(c) for c in columns), rows=rows,
                            arithmetic="NOT_CHECKABLE")
        reading.arithmetic = D.check_total_rows(reading)
        reading.passes = reading.arithmetic != "FAIL"
        title = title_line.text if title_line is not None else None
        unit, unit_raw = D.find_unit([title or ""] + [D.clean_text(c or "") for c in columns])
        table = D.TableData(table_key=f"p{page_no:04d}-t{block_id[-3:]}", title=title, unit=unit,
                            unit_raw=unit_raw,
                            unit_source="title_or_header" if unit else None,
                            readings={"text_layer": reading}, selected="text_layer",
                            primary="text_layer", alternate=None,
                            quality_class=D.Q_STAGE1_ONLY if reading.passes else D.Q_FAILED,
                            selection_rule="single reading from the text layer; arithmetic "
                                           "check on 'total' rows")
        all_lines = list(above) + ([title_line] if title_line is not None else []) + lines
        text = "\n".join(ln.text for ln in all_lines)
        return D.Block(block_id=block_id, kind=D.KIND_TABLE, label="text_layer_table",
                       bbox=[min(l.x0 for l in all_lines), min(l.top for l in all_lines),
                             max(l.x1 for l in all_lines), max(l.bottom for l in all_lines)],
                       order=0, text=text, text_norm=D.clean_text(text),
                       provenance=D.PROV_TEXT_LAYER, words=text.split(), table=table)


def _without_slips(line: dict) -> dict:
    """The line put right by _plain_slips, and its words with it: a word that is stored nowhere stops the build."""
    line = dict(line, text=_plain_slips(line["text"]))
    if "words" in line and line["words"]:
        line["words"] = [dict(w, text=_plain_slips(w["text"])) for w in line["words"]]
    return line


_CUT = re.compile(r"(?:\b(?:and|or|of|the|for|to|in|on|as|with|by|from|at)|:)$")
_NUMBERED = re.compile(r"(\d{1,2})\. [A-Z]")


def _whole_headings(blocks: list[D.Block]) -> list[D.Block]:
    """Headings the layout saw in part: "Recruitment and", whose second line went to the text below, and "2. Ann Lee" where
    "1. Bo Dahl" and "3. Cy Fox", printed the same, were left as text."""
    height = lambda b: (b.bbox[3] - b.bbox[1]) / (b.text.count("\n") + 1)
    short = lambda b: b.kind == D.KIND_PARAGRAPH and b.bbox and len(b.text.split()) <= 16 and b.text.count("\n") < 4 \
        and not re.search(r"[.;,]$", b.text.strip()) and not re.match(r"\W*[•·●▪◦]", b.text)
    alike = lambda a, b: 0.7 <= height(a) / height(b) <= 1.4
    out: list[D.Block] = []
    for b in blocks:
        h = out[-1] if out else None
        if h is not None and h.kind == D.KIND_HEADING and h.label == "paragraph_title" and h.bbox and _CUT.search(h.text.strip()) and short(b) \
                and alike(h, b) and abs(b.bbox[0] - h.bbox[0]) <= 0.6 * height(h) and -0.5 * height(h) <= b.bbox[1] - h.bbox[3] <= 0.6 * height(h):
            text = h.text.strip() + "\n" + b.text.strip()
            out[-1] = replace(h, text=text, text_norm=D.clean_text(text), words=[*h.words, *b.words],
                              bbox=[min(h.bbox[0], b.bbox[0]), h.bbox[1], max(h.bbox[2], b.bbox[2]), b.bbox[3]])
        else:
            out.append(b)
    def named(i: int) -> int | None:
        """The number of a short numbered line that has a text of its own below it."""
        m = _NUMBERED.match(out[i].text) if short(out[i]) else None
        return int(m[1]) if m and i + 1 < len(out) and out[i + 1].kind == D.KIND_PARAGRAPH and not _NUMBERED.match(out[i + 1].text) else None
    seen = {int(m[1]): b for b in out if b.kind == D.KIND_HEADING and b.bbox and (m := _NUMBERED.match(b.text))}
    lone = {n: b for i, b in enumerate(out) if (n := named(i)) is not None}
    if not seen and len(lone) > 2 and sorted(lone) == list(range(min(lone), max(lone) + 1)):      # 4., 5., 6., each with its text
        seen = {min(lone): lone[min(lone)]}
    todo = True
    while seen and todo:
        todo = [(i, n) for i in range(len(out)) if (n := named(i)) is not None
                and any(k in seen and alike(seen[k], out[i]) for k in (n - 1, n, n + 1)) and (n not in seen or seen[n] is out[i])]
        for i, n in todo:
            out[i] = seen[n] = replace(out[i], kind=D.KIND_HEADING, label="paragraph_title")
    return out


def _named_by_first_row(r: D.Reading) -> str | None:
    """A table without a title whose first row is one name and nothing else, the only such row: the name of what follows."""
    names = [i for i, x in enumerate(r.rows) if x.label and all(c.raw is None for c in x.cells)]
    return r.rows[0].label if names == [0] and len(r.rows) > 1 and D.AS_LINES not in r.flags else None


def _title_tables(blocks: list[D.Block], size: float) -> None:
    """Title and unit of Docling's tables: its caption, else a one-line block just above the table, else the
    label header, where a title inside the table's box ends up. The lower part of a split table (key 'p0001-t001-2')
    also takes the title above the upper one, unless that names a period: it may not be the lower part's."""
    titles: dict[str, str | None] = {}
    for b in blocks:
        if b.table is None:
            continue
        t, r = b.table, b.table.readings[b.table.primary]
        above = [o for o in blocks if o.kind in (D.KIND_HEADING, D.KIND_PARAGRAPH) and "\n" not in o.text
                 and min(o.bbox[2], b.bbox[2]) > max(o.bbox[0], b.bbox[0])
                 and -0.5 * size <= b.bbox[1] - o.bbox[3] <= 2.0 * size]
        t.title = t.title or (max(above, key=lambda o: o.bbox[3]).text if above else None) or r.label_header
        whole = t.table_key[:10]
        if t.table_key == whole:
            titles[whole] = t.title if t.title != r.label_header and not re.search(r"\b(?:19|20)\d\d\b", t.title or "") else None
        elif titles[whole]:
            t.title = " - ".join(x for x in [titles[whole], t.title] if x)
        t.unit, t.unit_raw = D.find_unit([D.clean_text(x or "") for x in [t.title, r.label_header, *r.columns]])
        t.unit_source = "title_or_header" if t.unit else None
        if not t.unit:                       # the last line of the title lines above: "(In Thousands)"
            over = [o for o in blocks if o is not b and min(o.bbox[2], b.bbox[2]) > max(o.bbox[0], b.bbox[0])
                    and -0.5 * size <= b.bbox[1] - o.bbox[3] <= 6.0 * size]
            near = max(over, key=lambda o: o.bbox[3], default=None)
            if near is not None and near.kind in (D.KIND_HEADING, D.KIND_PARAGRAPH):
                t.unit, t.unit_raw = D.unit_line(D.clean_text(near.text.strip().split("\n")[-1]))
                t.unit_source = "line_above" if t.unit else None


def _number_and_label_pages(pages: list[D.Page]) -> None:
    """Fallback printed label: a running header/footer block that is a bare
    number on its page. Generic; recorded with its source."""
    for p in pages:
        if p.printed is not None:
            continue
        for b in p.blocks:
            t = D.clean_text(b.text)
            if D.FLAG_RUNNING in b.flags:
                toks = [x for x in t.replace("|", " ").split() if x.isdigit()]
                if len(toks) == 1:
                    p.printed = toks[0]
                    p.printed_source = "running header/footer number"
                    break


NEAR_PAGES, SAME_COUNT = 4, 3


def number_pages(doc: D.Document) -> None:
    """The printed page number of every page, from the numbers in its header and footer. Which one it is, is said by the
    pages around it: a page number counts on with the pages, a year or the number of a chapter does not. A spread (two
    printed pages side by side) counts on by two and prints both, "36-37". A label that is there already is only
    replaced on a spread, where one number cannot be right. Without enough pages that agree nothing is changed."""
    seen: dict[int, set[int]] = {}
    for p in doc.pages:
        margin = [b for b in p.blocks if D.FLAG_RUNNING in b.flags or b.label in D.FURNITURE_LABELS]
        seen[p.physical] = {int(t) for b in margin for t in re.findall(r"(?<![\w.,/\u2013-])\d{1,4}(?![\w/\u2013-]|[.,]\d)", b.text)}

    def agreeing(p: int, n: int, step: int) -> int:
        near = range(p - NEAR_PAGES, p + NEAR_PAGES + 1)
        return sum(q in seen and n + step * (q - p) in seen[q] and (step == 1 or n + 1 + step * (q - p) in seen[q]) for q in near)
    for p in doc.pages:
        wide = bool(p.size) and p.size[0] > p.size[1]
        spread = [(agreeing(p.physical, n, 2), n) for n in seen[p.physical] if wide and n + 1 in seen[p.physical]]
        single = [(agreeing(p.physical, n, 1), n) for n in seen[p.physical]]
        for found, two in ((spread, True), (single, False)):
            best = max(found, default=(0, 0))
            if best[0] < SAME_COUNT or sum(c == best[0] for c, _ in found) > 1:
                continue
            if (two or p.printed is None) and best[1] > 0:
                p.printed = f"{best[1]}-{best[1] + 1}" if two else str(best[1])
                p.printed_source = f"number in the header or footer; {best[0]} pages around it count on with it"
            break
        else:
            # a spread that prints no number of its own: the spreads around it say which two it is
            due = Counter(n + 2 * (p.physical - q) for q in range(p.physical - NEAR_PAGES, p.physical + NEAR_PAGES + 1) if wide and q in seen
                          for n in seen[q] if n + 1 in seen[q])
            n, votes = max(due.items(), key=lambda x: x[1], default=(0, 0))
            if votes >= SAME_COUNT:
                p.printed = f"{n}-{n + 1}" if n > 0 else None
                p.printed_source = f"not printed here; inferred from {votes} spreads around it" if n > 0 else None


# ---------------------------------------------------------------------------
# Frozen extraction run
# ---------------------------------------------------------------------------

HEADING_LABELS = {"paragraph_title", "doc_title", "figure_title", "chart_title", "table_title"}
OTHER_LABELS = set(D.FURNITURE_LABELS)    # page furniture: never chunk text or a heading (B3)
VISUAL_LABELS = {"image", "chart", "header_image", "table"}
MAX_HEAD_WORDS = 25     # a column name can be long, a sentence of content is longer
MAX_HEAD_ROWS = 3       # stage-2 header rows (multi-row spanning headers); more are body rows

_CLASS_MAP_PREFIX = [
    ("stage 1 only", D.Q_STAGE1_ONLY),
    ("stage 2 selected", D.Q_STAGE2_SELECTED),
    ("stage 1 selected", D.Q_STAGE1_SELECTED),
    ("unresolved: both fail", D.Q_FAILED),
    ("unresolved: both pass", D.Q_UNRESOLVED),   # becomes agreed if numbers are identical
]


_RAISED = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")


def _plain_slips(text: str) -> str:
    """Slips that no English word can be: "IIl" for "Ill" (one bar drawn three times), "Revenue& Customs", a full stop for the
    point of a list, and the readers' codes for raised and lowered digits."""
    text = re.sub(r"\\\(\^\{?([\d,]+)\}?\\\)", lambda m: m[1].translate(_RAISED), text)
    text = re.sub(r"(?<=[A-Z])\{(\d)\} ?", r"\1", text)                     # "CO{2} e"
    text = re.sub(r"^\. (?=['‘“\"]?[A-Z])", "• ", text)
    text = re.sub(r"(?<=[a-z⁰¹²³⁴⁵⁶⁷⁸⁹)]),(?=[£$€]\d)|(?<=[a-z]\)[.,])(?=[A-Z][a-z])|(?<=[A-Za-z][⁰¹²³⁴⁵⁶⁷⁸⁹])(?=[a-z]{2})|(?<=[A-Za-z][⁰¹²³⁴⁵⁶⁷⁸⁹]{2})(?=[a-z]{2})",
                  lambda m: m[0] + " ", text)                               # the space behind a comma, a full stop or a footnote mark
    return re.sub(r"(?<=[a-z])& (?=[A-Z])", " & ", re.sub(r"\bIIl(?![A-Z])", "Ill", text))


PRINT_OK = "every number checked against the print"
_NUMBER = re.compile(r"([(\-]?)[£$€]?(\d+(?:[.,]\d+)*)")


def _numbers(texts) -> Counter:
    """The numbers of some texts with their signs, brackets and minus alike."""
    return Counter(("-" if m[1] else "") + m[2] 
                   for t in texts for m in _NUMBER.finditer(re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda r: f" {unicodedata.normalize('NFKC', r[0])} ", re.sub(r"(\d{4})- (\d\d)\b", r"\1-\2", D.clean_text(t or "")))))


def _against_print(r: D.Reading, lines: list[dict]) -> tuple[Counter, Counter] | None:
    """(printed numbers the reading does not have, numbers of its cells that are not printed), where the letters' outlines
    or the text layer say for certain what is printed; None where they do not."""
    known = lambda l: "spelled" in l or "source" in l and l["source"] == "text_layer"
    lines = [l for l in lines if any(ch.isdigit() for ch in l["text"])]
    if not lines or not all(known(l) or l["score"] >= 0.95 for l in lines) or not any(map(known, lines)):
        return None
    printed = _numbers(l["text"] for l in lines)
    cells = _numbers(c.raw for x in r.rows for c in x.cells)
    named = _numbers([r.label_header, *r.columns, *(x.label for x in r.rows)])
    return printed - cells - named, cells - printed


def _words_as_printed(r: D.Reading, lines: list[dict]) -> list[str]:
    """Two words a reader ran together where a printed line of a cell ends ("and" / "tackling"): written apart when the
    table prints the two one after the other and nowhere the one. And a word the table prints in one way only, but for
    its capitals. Only where the letters' outlines say what is printed."""
    if not any("spelled" in l for l in lines):
        return []
    said = [ws for l in lines if (ws := re.findall(r"[^\W\d_]+", l["text"]))]
    whole = {w for ws in said for w in ws}
    ends = {m[1] for l in lines if (m := re.search(r"([^\W\d_]+)[.,;:]?\s*$", l["text"]))}            # not "infor-"
    beside = {p for ws in said for p in zip(ws, ws[1:])}
    done = []

    def put(m: re.Match) -> str:
        w = m[0]
        like = [v for v in whole if v.lower() == w.lower()]
        if w not in whole and len(like) == 1:            # a capital that is not printed, or the other way round
            done.append(like[0])
            return like[0]
        ways = [] if w in whole else [(w[:i], w[i:]) for i in range(1, len(w)) if (w[:i], w[i:]) in beside or w[:i] in ends and w[i:] in whole and i > 1 and len(w) - i > 3]
        if len(ways) != 1:
            return w
        done.append(" ".join(ways[0]))
        return done[-1]
    fix = lambda t: re.sub(r"[^\W\d_]{4,}", put, t) if t else t
    r.columns = [fix(c) for c in r.columns]
    for x in r.rows:
        x.label = fix(x.label)
        for c in x.cells:
            c.raw = fix(c.raw) if c.value is None else c.raw
    return done


def _fill_empty(r: D.Reading, other: D.Reading) -> list[str]:
    """Cells and row names one reading left out, taken from the one row of the other that has the same values at all other places."""
    done = []
    if len(r.columns) != len(other.columns):
        return done
    said = lambda c: "-" if {"dash_empty", "dash_mark"} & set(c.kinds) else D.clean_text(c.raw or "")
    for x in r.rows:
        have = {i: said(c) for i, c in enumerate(x.cells) if said(c)}
        same = [y for y in other.rows if all(said(y.cells[i]) == v for i, v in have.items())]
        if sum(v != "-" for v in have.values()) < 2 or len(same) != 1:
            continue
        for i, c in enumerate(same[0].cells):
            if i not in have and said(c):
                x.cells[i] = replace(c)
                done.append(f"{x.label} / {r.columns[i]}: {c.raw or '-'}")
        if not x.label.strip() and same[0].label.strip():
            x.label = same[0].label
            done.append(x.label)
    return done


def _names_from_other(r: D.Reading, other: D.Reading) -> bool:
    """A reading built from positions can tie half of a section title to the row beside it. Where the other reading has the
    same words and the same rows of values, its row names and section titles are taken; the values stay."""
    words = lambda *texts: Counter(w for t in texts for w in re.findall(r"\w+", D.clean_text(t or "").casefold()))
    said, printed = words(*(x.label for x in r.rows)), words(*(x.label for x in other.rows))
    mine, theirs = ([x for x in y.rows if any(c.value is not None for c in x.cells)] for y in (r, other))
    if [x.label for x in r.rows] == [x.label for x in other.rows] or len(mine) != len(theirs) \
            or said - printed or printed - said - words(r.label_header) \
            or any(2 * sum((Counter(_values(a)) & Counter(_values(b))).values()) < len(_values(a)) for a, b in zip(mine, theirs)):
        return False
    if any(_values(x) for x in r.rows if x not in mine):        # a row of dashes has no partner to be sure of
        return False
    left = iter(mine)
    if printed - said:                                          # the first section title was taken for a column heading
        r.label_header = other.label_header
    r.rows = [replace(next(left), label=y.label) if any(c.value is not None for c in y.cells) else replace(y) for y in other.rows]
    return True


def _settled(q: str, readings: dict[str, D.Reading], primary: str) -> tuple[str, str | None]:
    """The quality class once the numbers were held against the print, and why it changes (None: it does not). A reading with
    all printed numbers and no other stands when the other reading has the same rows, or has the numbers wrong itself. A total
    that does not add up is then the document's."""
    other = next((r for k, r in readings.items() if k != primary), None)
    if q not in (D.Q_UNRESOLVED, D.Q_FAILED) or other is None or PRINT_OK not in readings[primary].flags:
        return q, None
    rows = [Counter(tuple(_values(x)) for x in r.rows if any(c.value is not None for c in x.cells)) for r in (readings[primary], other)]
    if rows[0] and rows[0] == rows[1]:
        return D.Q_AGREED, "both readings have the same rows, with the printed numbers"
    if PRINT_OK in other.flags and all(x.label.strip() for x in readings[primary].rows if any(c.value is not None for c in x.cells)):
        free = [Counter(c.value for c in x.cells if c.value is not None) for x in readings[primary].rows]
        for x in other.rows:                     # every row of the other is a row of this one, or a part of it
            want = Counter(c.value for c in x.cells if c.value is not None)
            at = next((i for i, have in enumerate(free) if want and not want - have), None)
            if want and at is None:
                break
            if want:
                free.pop(at)
        else:
            return D.Q_STAGE2_SELECTED if primary == "stage2" else D.Q_STAGE1_SELECTED, "it has every printed number and every row of the other reading"
    if any("not printed" in f or "not in this reading" in f for f in other.flags):
        return D.Q_STAGE2_SELECTED if primary == "stage2" else D.Q_STAGE1_SELECTED, "its numbers are the printed ones, those of the other reading are not"
    return q, None


def quality_class(entry: dict) -> str:
    raw = entry["class"]
    for prefix, q in _CLASS_MAP_PREFIX:
        if raw.startswith(prefix):
            if q == D.Q_UNRESOLVED and "numbers_identical" in entry and entry["numbers_identical"] is True:
                return D.Q_AGREED
            return q
    raise AdapterError(f"unknown selection class {raw!r}: refusing to guess a quality class")


def _box_overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def _area(a) -> float:
    return max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])


def _inside(pt, box, pad: float = 4.0) -> bool:
    return box[0] - pad <= pt[0] <= box[2] + pad and box[1] - pad <= pt[1] <= box[3] + pad


def _superscript_digit(c, prev) -> bool:
    """A digit drawn under 0.8 of the previous character's size with its foot raised by a fifth of that
    size: a footnote marker such as the 33 in '5' + '33' (else read as 533)."""
    return c[0].isdigit() and c[5] < 0.8 * prev[5] and c[4] < prev[4] - 0.2 * prev[5] and c[1] - prev[2] < prev[5]


class FrozenRunAdapter:
    """Reads a frozen extraction run directory.

    verify(): every file listed in FROZEN.json ("outputs" and "audit") must
    match its SHA-256; any difference, a missing file or an extra page result
    raises FrozenRunMismatch. bind(pdf_bytes): the bytes must hash to the
    run's pdf_sha256 and have as many pages as the run has results.

    Some per-page files the model needs (OCR words, layout regions, table
    analysis) are not listed in FROZEN.json. They are hashed here, their
    internal run hashes are checked against FROZEN.json (stage1_hash,
    analysis_hash) and their OCR line counts against the pinned results, and
    the whole set is recorded in the binding (aux_manifest_sha256).
    """

    def __init__(self, run_dir: str):
        self.run_dir = os.path.abspath(run_dir)
        self.frozen_path = os.path.join(self.run_dir, "FROZEN.json")
        self.frozen: dict | None = None
        self.frozen_sha256: str | None = None
        self.verified_files = 0
        self._words: set[str] | None = None

    def _known_words(self) -> set[str]:
        """Every word of the document whose letters are all known by their outlines."""
        if self._words is None:
            self._words = set()
            for d in glob.glob(os.path.join(glob.escape(self.run_dir), "pages", "*", "words.json")):
                self._words |= {_bare_word(w) for l in _read_json(d)["lines"] if "spelled" in l for w in l["text"].split()}
        return self._words

    # -- integrity ---------------------------------------------------------
    def verify(self) -> dict:
        if not os.path.isfile(self.frozen_path):
            raise FrozenRunMismatch("FROZEN.json missing")
        self.frozen_sha256 = _sha256_file(self.frozen_path)
        fz = _read_json(self.frozen_path)
        for key in ("pdf_sha256", "outputs", "audit", "n_result_files", "stage1_hash",
                    "analysis_hash"):
            if key not in fz:
                raise FrozenRunMismatch(f"FROZEN.json has no {key!r}")
        listed = {}
        listed.update(fz["outputs"])
        listed.update(fz["audit"])
        bad = []
        for rel, want in sorted(listed.items()):
            path = os.path.join(self.run_dir, *rel.split("/"))
            if not os.path.isfile(path):
                bad.append(f"{rel}: missing")
                continue
            got = _sha256_file(path)
            if got != want:
                bad.append(f"{rel}: sha256 {got} != pinned {want}")
        results = sorted(k for k in fz["outputs"] if k.endswith("/result.json"))
        if len(results) != fz["n_result_files"]:
            bad.append(f"{len(results)} result files listed, FROZEN says {fz['n_result_files']}")
        on_disk = []
        pages_dir = os.path.join(self.run_dir, "pages")
        if os.path.isdir(pages_dir):
            for d in sorted(os.listdir(pages_dir)):
                if os.path.isfile(os.path.join(pages_dir, d, "result.json")):
                    on_disk.append(f"pages/{d}/result.json")
        if sorted(on_disk) != results:
            bad.append("result.json files on disk differ from the frozen list")
        for need in ("tables_summary.json", "selected_readings.json"):
            if need not in fz["outputs"]:
                bad.append(f"{need} is not pinned in FROZEN.json")
        if bad:
            raise FrozenRunMismatch("frozen run does not match FROZEN.json: " + "; ".join(bad[:10])
                                    + (f" (+{len(bad) - 10} more)" if len(bad) > 10 else ""))
        self.frozen = fz
        self.verified_files = len(listed)
        return {"frozen_json_sha256": self.frozen_sha256, "verified_files": len(listed)}

    def bind(self, pdf_bytes: bytes) -> dict:
        if self.frozen is None:
            self.verify()
        fz = self.frozen
        sha = hashlib.sha256(pdf_bytes).hexdigest()
        if sha != fz["pdf_sha256"]:
            raise FrozenRunMismatch(f"PDF sha256 {sha} is not the frozen run's {fz['pdf_sha256']}")
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(pdf_bytes)
        try:
            n = len(pdf)
            sizes = [list(pdf[i].get_size()) for i in range(n)]
        finally:
            pdf.close()
        if n != fz["n_result_files"]:
            raise FrozenRunMismatch(f"PDF has {n} pages, frozen run has {fz['n_result_files']}")
        return {"pdf_sha256": sha, "n_pages": n, "page_sizes_pt": sizes}

    # -- model ---------------------------------------------------------------
    def build(self, pdf_bytes: bytes) -> D.Document:
        ver = self.verify()
        bnd = self.bind(pdf_bytes)
        fz = self.frozen
        sel = _read_json(os.path.join(self.run_dir, "selected_readings.json"))
        summary = _read_json(os.path.join(self.run_dir, "tables_summary.json"))
        sel_by = {(t["page"], t["table_id"]): t for t in sel["tables"]}
        sum_by = {(t["page"], t["table_id"]): t for t in summary}
        aux: dict[str, str] = {}
        pages: list[D.Page] = []
        results = sorted(k for k in fz["outputs"] if k.endswith("/result.json"))
        for rel in results:
            pdir = os.path.join(self.run_dir, *rel.split("/")[:-1])
            res = _read_json(os.path.join(pdir, "result.json"))
            pages.append(self._page(pdir, rel.rsplit("/", 1)[0], res, sel_by, sum_by, aux, sel,
                                    bnd["page_sizes_pt"]))
        pages.sort(key=lambda p: p.physical)
        if [p.physical for p in pages] != list(range(1, len(pages) + 1)):
            raise FrozenRunMismatch("page results are not a complete 1..N sequence")
        D.mark_running_headers(pages)
        _link_continuations(pages)
        aux_manifest = D.canonical_json(dict(sorted(aux.items())))
        binding = {
            "kind": "frozen_run",
            "run": os.path.basename(self.run_dir),
            "frozen_json_sha256": ver["frozen_json_sha256"],
            "frozen_files_verified": ver["verified_files"],
            "pdf_sha256": bnd["pdf_sha256"],
            "pdf_pages": bnd["n_pages"],
            "config_hash": fz["config_hash"] if "config_hash" in fz else None,
            "stage1_hash": fz["stage1_hash"],
            "analysis_hash": fz["analysis_hash"],
            "stage2_hash": fz["stage2_hash"] if "stage2_hash" in fz else None,
            "pins": fz["pins"] if "pins" in fz else {},
            "aux_files": len(aux),
            "aux_manifest_sha256": hashlib.sha256(aux_manifest.encode("utf-8")).hexdigest(),
            "aux_note": "words.json, stage1.json, tables.json and chart crops are not listed in "
                        "FROZEN.json; hashed here and checked against the pinned run hashes",
        }
        doc = D.Document(document_key=bnd["pdf_sha256"], source_sha256=bnd["pdf_sha256"],
                         adapter="frozen_run", adapter_version=FROZEN_VERSION,
                         n_pages=len(pages), pages=pages, binding=binding)
        _join_over_pages(doc)
        _name_colours(doc, pdf_bytes)
        return doc

    def _aux(self, aux: dict, path: str) -> dict:
        rel = os.path.relpath(path, self.run_dir).replace(os.sep, "/")
        aux[rel] = _sha256_file(path)
        return _read_json(path)

    def _page(self, pdir, rel_dir, res, sel_by, sum_by, aux, sel, sizes_pt) -> D.Page:
        """One page. A SCANNED page has OCR (words.json, stage1.json); a TEXT
        page has only its text layer (text_layer.json); a MIXED page has both
        (OCR of the image regions plus the text layer); a BLANK page neither."""
        fz = self.frozen
        phys = res["physical_index"]

        def opt(name):
            path = os.path.join(pdir, name)
            return self._aux(aux, path) if os.path.isfile(path) else None

        words = opt("words.json")
        stage1 = opt("stage1.json")
        tables_file = opt("tables.json")
        tl = opt("text_layer.json")
        visual = opt("visual.json")          # runs made before the visual reading do not have it
        if stage1 is not None and stage1["stage1_hash"] != fz["stage1_hash"]:
            raise FrozenRunMismatch(f"{rel_dir}/stage1.json is from another stage-1 run")
        if visual is not None and visual["stage1_hash"] != fz["stage1_hash"]:
            raise FrozenRunMismatch(f"{rel_dir}/visual.json is from another stage-1 run")
        if tables_file is not None and tables_file["analysis_hash"] != fz["analysis_hash"]:
            raise FrozenRunMismatch(f"{rel_dir}/tables.json is from another analysis run")
        if "ocr" in res:
            if words is None:
                raise FrozenRunMismatch(f"{rel_dir}: the result has OCR but words.json is missing")
            if len(words["lines"]) != res["ocr"]["n_lines"]:
                raise FrozenRunMismatch(f"{rel_dir}/words.json has {len(words['lines'])} lines, "
                                        f"pinned result says {res['ocr']['n_lines']}")
        scale = _FROZEN_DPI / 72.0
        if words is not None and "size" in words:
            size = [float(words["size"][0]), float(words["size"][1])]
        elif stage1 is not None and "size_upright_150" in stage1:
            size = [float(v) for v in stage1["size_upright_150"]]
        else:
            size = [sizes_pt[phys - 1][0] * scale, sizes_pt[phys - 1][1] * scale]
        ocr_lines = [_without_slips(l) for l in words["lines"]] if words is not None else []
        tl_lines = _text_layer_lines(tl["words"], scale, ocr_lines) if tl is not None else []
        all_lines = ocr_lines + tl_lines
        SN.units_again(all_lines)                       # before the words are counted
        printed = res["printed_label"]
        orientation = res["ocr"]["orientation"] if "ocr" in res else None
        page = D.Page(physical=phys, printed=None if printed is None else str(printed),
                      printed_source=res["printed_label_source"], route=res["route"],
                      route_reason=res["route_reason"], coord_space="px150_upright",
                      size=size, orientation=orientation,
                      n_source_words=len(_words(all_lines)),
                      visual=visual["found"] if visual is not None and visual["found"] else None)
        if tl_lines and isinstance(orientation, dict) and "applied_transpose" in orientation \
                and orientation["applied_transpose"] != "none":
            page.notes.append("text-layer boxes are in the unrotated page; the OCR image was rotated")
        blocks: list[D.Block] = []
        nb = 0

        def bid(prefix: str = "b") -> str:
            nonlocal nb
            nb += 1
            return f"p{phys:04d}-{prefix}{nb:03d}"

        # regions that can hold text, from the layout model
        regions = [r for r in stage1["layout_regions"] if r["label"] not in VISUAL_LABELS] \
            if stage1 is not None else []
        table_boxes = [(t, [float(v) for v in t["box_upright_150"]])
                       for t in (res["tables"] if "tables" in res else [])]
        chart_boxes = [(c, [float(v) for v in c["box_upright_150"]])
                       for c in (res["charts"] if "charts" in res else [])]
        # one region around several charts of the page is none of its own
        chart_boxes = [(c, cb) for c, cb in chart_boxes if "local_read" in c and c["local_read"] and "checked" in c["local_read"] and c["local_read"]["checked"]
                       or sum(o is not c and _box_overlap(ob, cb) >= 0.9 * _area(ob) and _area(ob) < 0.7 * _area(cb) for o, ob in chart_boxes) < 2]
        if page.visual and "colour_matrix" in page.visual:
            from ticketgate import row_names as N
            whole = N.matrix_columns(page.visual["colour_matrix"], all_lines)
            if whole:
                page.visual = dict(page.visual, colour_matrix={**page.visual["colour_matrix"], **whole})
        kpis = G.kpi_rows(all_lines, [tb for _, tb in table_boxes])
        if kpis:
            page.visual = dict(page.visual or {}, kpis=kpis)
        tables_meta = {}
        if tables_file is not None:
            for t in tables_file["tables"]:
                tables_meta[t["table_id"]] = t

        regions = _one_box_per_text(regions, all_lines)
        assigned: dict[tuple, list[dict]] = {}
        for ln in all_lines:
            box = [float(v) for v in ln["box"]]
            centre = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
            key = None
            for t, tb in table_boxes:
                if _inside(centre, tb):
                    key = ("table", t["table_id"])
                    break
            if key is None:
                held = [(_area(cb), c["region"]) for c, cb in chart_boxes if _inside(centre, cb)]
                if held:
                    key = ("chart", min(held)[1])
            if key is None:
                best, best_frac, best_area = None, 0.0, 0.0
                la = _area(box) or 1.0
                for ri, r in enumerate(regions):
                    rb = [float(v) for v in r["coordinate"]]
                    frac = _box_overlap(box, rb) / la
                    ra = _area(rb)
                    if frac > best_frac + 1e-9 or (abs(frac - best_frac) <= 1e-9 and best is not None
                                                   and ra < best_area):
                        best, best_frac, best_area = ri, frac, ra
                key = ("region", best) if best is not None and best_frac >= 0.5 else ("none", None)
            assigned.setdefault(key, []).append(ln)

        # an amount alone that no region holds goes to the one short line it stands beside ("Tax covenant  £290m")
        for ln in list(assigned[("none", None)]) if ("none", None) in assigned else []:
            if re.search(r"\d", ln["text"]) and not re.search(r"[^\W\d_]{3}", ln["text"]):
                a, b = ln["box"][1], ln["box"][3]
                beside = [(k, l) for k, ls in assigned.items() for l in ls if l is not ln and l["box"][1] < (a + b) / 2 < l["box"][3]
                          and l["box"][2] <= ln["box"][0] and ln["box"][0] - l["box"][2] < 0.25 * size[0]]
                k, near = max(beside, key=lambda x: x[1]["box"][2], default=(None, None))
                if k and k[0] == "region" and len(assigned[k]) == 1 and regions[k[1]]["label"] == "text" and re.search(r"[^\W\d_]{3}", near["text"]):
                    assigned[k].append(ln)
                    assigned[("none", None)].remove(ln)
        # text regions -> heading / paragraph / other blocks
        for ri, r in enumerate(regions):
            lines = assigned[("region", ri)] if ("region", ri) in assigned else []
            if not lines:
                continue
            label = r["label"]
            kind = D.KIND_HEADING if label in HEADING_LABELS else (
                D.KIND_OTHER if label in OTHER_LABELS else D.KIND_PARAGRAPH)
            if kind == D.KIND_HEADING and sum(len(l["text"].split()) for l in lines) > MAX_HEAD_WORDS:
                kind = D.KIND_PARAGRAPH          # a paragraph the layout model took for a title
            blocks.append(self._ocr_block(bid(), kind, label, lines, r["score"]))
        # lines outside every region: consecutive groups become paragraphs
        if ("none", None) in assigned:
            loose = sorted(assigned[("none", None)], key=lambda l: (l["box"][1], l["box"][0]))
            group: list[dict] = []
            for ln in loose:
                if group:
                    prev = group[-1]
                    h = max(prev["box"][3] - prev["box"][1], 1.0)
                    if ln["box"][1] - prev["box"][3] > 1.0 * h or \
                            abs(ln["box"][0] - group[0]["box"][0]) > 0.3 * size[0]:
                        blocks.append(self._ocr_block(bid(), D.KIND_PARAGRAPH, "no_layout_region",
                                                      group, None))
                        group = []
                group.append(ln)
            if group:
                blocks.append(self._ocr_block(bid(), D.KIND_PARAGRAPH, "no_layout_region", group, None))

        # tables
        for t, tb in table_boxes:
            lines = assigned[("table", t["table_id"])] if ("table", t["table_id"]) in assigned else []
            key = (phys, t["table_id"])
            if key not in sel_by:
                raise FrozenRunMismatch(f"page {phys} table {t['table_id']} has no selection entry")
            meta = tables_meta[t["table_id"]] if t["table_id"] in tables_meta else None
            parts = _split_at_headings(t, meta, lines, tb)
            blank = SN.blank_row_parts(t, lines, tb) if len(parts) == 1 and sel_by[key]["selected"] != "stage1" else []
            if len(blank) > 1:
                parts = [(pt, None, plines, pbox) for pt, plines, pbox in blank]
            for n, (pt, pmeta, plines, pbox) in enumerate(parts, 1):
                table = self._table(phys, pt, pmeta, sel_by[key] if len(parts) == 1 or len(blank) > 1 else
                                    {"class": "unresolved: both fail", "selected": None},
                                    sum_by[key] if key in sum_by else None, sel, plines, _matrix_in(page.visual, pbox))
                _signs_on_rows(table, plines, pbox, page.visual)
                if len(blank) > 1:
                    table.table_key += f"-{n}" if n > 1 else ""
                    table.flags.append(f"split: this region holds {len(blank)} tables with headings of their own; table {n}")
                elif len(parts) > 1:
                    _choose_part_reading(table, n, len(parts))
                elif _heading_line_again(plines):
                    table.flags.append("the first heading line is printed again lower down: this may be more than one table, not split")
                first = table.readings[table.primary]
                if len(parts) > 1 or not any(first.columns):
                    table.title = table.title or _named_by_first_row(first)
                if table.title and (m := re.fullmatch(r"(\D+) (\d{1,2}\.)", table.title)):       # the number of a heading stands on a line of its own height
                    table.title = f"{m[2]} {m[1]}"
                text = "\n".join(l["text"] for l in sorted(plines, key=lambda l: (l["box"][1], l["box"][0])))
                blocks.append(D.Block(block_id=bid("t"), kind=D.KIND_TABLE, label="table", bbox=pbox,
                                      order=0, text=text, text_norm=D.clean_text(text),
                                      provenance=D.PROV_STAGE2 if table.primary == "stage2" else D.PROV_STAGE1,
                                      words=_table_words(plines), table=table))

        # charts and images: not read, unless a local reading was confirmed by the page (extraction/chart_check.py)
        found = visual["found"] if visual is not None and "found" in visual else {}
        area = found["diagram"]["bbox"] if "diagram" in found else None

        def drawn(box) -> bool:
            """True for a figure that is, for the most part, the page's box-and-line diagram."""
            shared = max(0.0, min(area[2], box[2]) - max(area[0], box[0])) * max(0.0, min(area[3], box[3]) - max(area[1], box[1])) if area else 0.0
            return shared >= 0.5 * (box[2] - box[0]) * (box[3] - box[1]) > 0
        for c, cb in chart_boxes:
            lines = assigned[("chart", c["region"])] if ("chart", c["region"]) in assigned else []
            text = "\n".join(l["text"] for l in (lines_in_order(lines, tiles=True, boxes=drawn(cb)) if c["label"] == "image" or drawn(cb) else sorted(lines, key=lambda l: (l["box"][1], l["box"][0]))))
            crop_rel = c["crop"].replace("\\", "/") if c["crop"] else None
            crop_sha = None
            if crop_rel:
                crop_path = os.path.join(self.run_dir, *crop_rel.split("/"))
                if os.path.isfile(crop_path):
                    crop_sha = _sha256_file(crop_path)
                    aux[crop_rel] = crop_sha
            blocks.append(D.Block(block_id=bid("c"), kind=D.KIND_CHART, label=c["label"], bbox=cb,
                                  order=0, text=text, text_norm=D.clean_text(text),
                                  provenance=D.PROV_OCR, words=_words(lines),
                                  chart={"status": D.CHART_NOT_READ, "source_status": c["status"],
                                         "region": c["region"], "crop": crop_rel,
                                         "crop_sha256": crop_sha, "caption": None,
                                         **({"checked": c["local_read"]["checked"]} if "local_read" in c and c["local_read"]
                                            and "checked" in c["local_read"] and c["local_read"]["checked"] else {}),
                                         # B1: the OCR lines with their boxes, for geometry grouping
                                         "ocr_lines": [{"text": l["text"], "box": [float(v) for v in l["box"]],
                                                        "score": l["score"]} for l in
                                                       sorted(lines, key=lambda l: (l["box"][1], l["box"][0]))]}))
        page.notes += res["problems"] if "problems" in res else []      # what failed or was left unread while this page was read
        page.notes += _letters_unsure([l for ls in assigned.values() for l in ls], self._known_words())
        reading_order(blocks, size[0])
        blocks = _large_lines(blocks, *([l for (what, _), ls in assigned.items() if what in w for l in ls] for w in (("region", "none"), ("chart",))), size[1])
        blocks = _whole_headings(blocks)
        page.blocks = blocks
        _text_on_a_picture(page)
        _attach_captions(blocks, size)
        if not blocks:
            page.blank = True
            page.notes.append("no OCR or text-layer text, no table and no chart region on this page")
        return page

    @staticmethod
    def _ocr_block(block_id, kind, label, lines, score) -> D.Block:
        lines = lines_in_order(lines)
        text = "\n".join(l["text"] for l in lines)
        box = [min(l["box"][0] for l in lines), min(l["box"][1] for l in lines),
               max(l["box"][2] for l in lines), max(l["box"][3] for l in lines)]
        flags = []
        low = [l["score"] for l in lines if l["score"] < 0.8]
        if low:
            flags.append(f"low_ocr_score_lines:{len(low)}")
            # one character alone is as a rule a bullet or an icon, not words
            flags += [f"possibly misread: {l['text']}" for l in lines if l["score"] < 0.8 and re.search(r"[^\W_]{2}", l["text"])]
        text_layer = all("source" in l and l["source"] == "text_layer" for l in lines)
        return D.Block(block_id=block_id, kind=kind, label=label, bbox=[float(v) for v in box],
                       order=0, text=text, text_norm=D.clean_text(text),
                       provenance=D.PROV_TEXT_LAYER if text_layer else D.PROV_OCR,
                       words=_words(lines), flags=flags, score=score)

    def _table(self, phys, t, meta, sel_entry, sum_entry, sel, lines=(), matrix=None) -> D.TableData:
        """matrix: the colour reading of this table (visual.json), if it has one."""
        from ticketgate import group_heads as H
        from ticketgate import row_names as N
        readings: dict[str, D.Reading] = {}
        flags: list[str] = []
        s1 = t["stage1"]
        rb = meta["rebuild"] if meta is not None and "rebuild" in meta else None
        s1_rows = s1["rows"] if s1["rows"] is not None else []
        s1_arith = s1["arithmetic"]["status"] if isinstance(s1["arithmetic"], dict) else "NOT_READ"
        n_cols = max([len(r["reading_by_x"]) for r in s1_rows] or [0])
        cols: list[str | None] = [None] * n_cols
        label_header = None
        if rb is not None and "column_header_labels" in rb:
            labels = list(rb["column_header_labels"])
            for i in range(min(len(labels), n_cols)):
                cols[i] = labels[i] if labels[i] else None
            label_header = rb["label_header"] if "label_header" in rb else None
        named = N.place_names(s1_rows, rb["column_x_ranges"], list(lines), matrix) \
            if rb is not None and "column_x_ranges" in rb else None
        if named:
            s1_rows, cols, label_header = named["rows"], cols[named["cut"]:], named["header"]
            n_cols = len(cols)
        ranges = rb["column_x_ranges"] if rb is not None and "column_x_ranges" in rb else []
        ranges1 = ranges[named["cut"]:] if named else ranges
        put = H.between(cols, ranges1, s1_rows, list(lines))
        if put:
            keep, cols = put
            s1_rows = [{**r, "reading_by_x": [r["reading_by_x"][k] if k < len(r["reading_by_x"]) else None for k in keep]}
                       for r in s1_rows]
            ranges1, n_cols = [ranges1[k] for k in keep], len(cols)
        r1 = D.Reading(name="stage1", reader=s1["reader"], provenance=D.PROV_STAGE1, columns=cols,
                       label_header=label_header,
                       headers_complete=n_cols > 0 and all(bool(c) for c in cols),
                       rows=[_row(r, n_cols, stage=1) for r in s1_rows],
                       arithmetic=s1_arith, column_x=ranges1 if len(ranges1) == n_cols else None)
        if put:
            r1.flags.append("stage1: headings printed between two columns put over both")
        if s1["rows"] is None:
            r1.flags.append("stage1_no_rows: structure not read")
        if named:
            for row, r in zip(r1.rows, s1_rows):
                if "under" in r:
                    row.flags.append(D.UNDER + r["under"])
            r1.flags.append("stage1: row names taken from the words printed on the same line")
            if named["loose"]:
                r1.flags.append("printed beside no single row, not placed: " + "; ".join(named["loose"]))
        if "stage1" in sel_entry:
            r1.passes = sel_entry["stage1"]["passes"]
            if sel_entry["stage1"]["row_flags"]:
                r1.flags.append(f"row_flags:{sel_entry['stage1']['row_flags']}")
        readings["stage1"] = r1
        s2 = t["stage2"]
        if isinstance(s2, dict) and "rows" in s2 and not s2["rows"] and s1_rows:
            flags.append("stage2: read again, no table came back")      # an empty reading is no reading: never shown first
        elif isinstance(s2, dict) and "rows" in s2:
            rows2 = s2["rows"]
            n2 = max([len(r["reading_by_x"]) for r in rows2] or [0])
            # header rows: leading rows whose every filled cell has words or a
            # period label (a date such as "31 March 2025" is a header, not a value)
            head_n = 0
            if len(rows2) > 2 and not any(rows2[0]["reading_by_x"]):       # the title of the table stands above its column names
                names = [c["raw"] if c else "" for c in rows2[1]["reading_by_x"]]
                if len(names) == n2 > 1 and all(c and c["value"] is None and len(c["raw"].split()) > 1 for c in rows2[1]["reading_by_x"]) \
                        and not any(c and c["raw"] in names for r in rows2[2:] for c in r["reading_by_x"]):
                    rows2 = [rows2[1], rows2[0], *rows2[2:]]
            for r in rows2:
                cells = [c for c in r["reading_by_x"] if c is not None]
                if not cells:
                    break
                if not all("text" in c["kinds"] or "year" in c["kinds"] for c in cells):
                    break
                if any(len(c["raw"].split()) > MAX_HEAD_WORDS for c in cells):
                    break                # sentences are content, not column names
                if head_n and any(re.match(r"[•·●▪◦]\s*\w", text) for text in (r["label"] or "", *(c["raw"] for c in cells))):
                    break                # so are the points of a list
                head_n += 1
            # a text-only table is not all header: its first row is the header;
            # otherwise at most MAX_HEAD_ROWS header rows
            if head_n >= len(rows2) and rows2:
                head_n = 1 if len(rows2) > 1 else 0
            filled = [[i for i, c in enumerate(r["reading_by_x"]) if c is not None] for r in rows2]
            if 1 < head_n < len(rows2) and len(filled[head_n - 1]) == 1 and filled[head_n - 1] in filled[head_n:]:
                head_n -= 1          # one lone text, as further down again: the first section title, not a heading
            head_n = min(head_n, MAX_HEAD_ROWS)
            head = [list(r["reading_by_x"]) + [None] * (n2 - len(r["reading_by_x"])) for r in rows2[:head_n]]
            body_w = max((i + 1 for r in rows2[head_n:] for i, c in enumerate(r["reading_by_x"])
                          if c is not None), default=0)
            if head and 0 < body_w < n2:
                head = _fit_header_to_body(head, body_w)
                n2 = body_w              # the cut columns hold no body value
            ranges2 = next((x for x in (ranges1, ranges) if len(x) == n2), None) or H.printed_columns(rows2[head_n:], list(lines), n2)
            head, off, said = H.over_columns(head, list(lines), ranges2, t["stage1"]["head_rules"] if "head_rules" in t["stage1"] else [])
            body, moved = _names_beside_their_rows(rows2[head_n:], lines)
            body, apart = _dates_beside_their_names(body, lines)
            body, spelled = N.as_printed(body, list(lines))
            moved += apart + spelled
            flags += said + moved + N.names_elsewhere(body, list(lines))
            cols2: list[str | None] = [None] * n2
            levels = H.spread(head)
            for k, texts in enumerate(levels):
                for i, text in enumerate(texts):
                    if text is not None and (k, i) not in off:
                        cols2[i] = text if cols2[i] is None else cols2[i] + " " + text
            for i in range(n2):          # "Total Group" belongs to "Group" as a whole, not to the part of it printed last
                own = [texts[i] for k, texts in enumerate(levels) if texts[i] is not None and (k, i) not in off]
                if len(own) > 2 and _tokens(own[-1]) == ["total", *_tokens(own[0])]:
                    cols2[i] = own[-1]
            lh = " ".join(r["label"] for r in rows2[:head_n] if r["label"]) or None
            if SN.outer_names(cols2, lh, body, list(lines)):
                n2, ranges2 = n2 - 1, ranges2[1:] if ranges2 else ranges2
            else:
                flags += SN.sideways(body, list(lines))
            # words only, the reader saw no heading row, and one "name" would stand over several columns: a diagram, not a table
            as_lines = "header_rows" in s2 and s2["header_rows"] == 0 and body and any(c and cols2.count(c) > 1 for c in cols2) \
                and not any(c is not None and c["value"] is not None for r in rows2 for c in r["reading_by_x"])
            if as_lines:
                n2, ranges2, lh, body = max(len(r["reading_by_x"]) for r in rows2), None, None, [*rows2[:head_n], *body]
                cols2 = [None] * n2
            r2 = D.Reading(name="stage2", reader=s2["reader"], provenance=D.PROV_STAGE2,
                           columns=cols2, label_header=lh,
                           headers_complete=n2 > 0 and all(bool(c) for c in cols2) and not any(H.NOT_CERTAIN in x for x in said),
                           rows=[_row(r, n2, stage=2) for r in body],
                           arithmetic=s2["arithmetic"]["status"],
                           column_x=ranges2 or None)
            if "stage2" in sel_entry:
                r2.passes = sel_entry["stage2"]["passes"]
                if sel_entry["stage2"]["row_flags"]:
                    r2.flags.append(f"row_flags:{sel_entry['stage2']['row_flags']}")
            if s2["unresolved"]:
                r2.flags.append("stage2_read_unresolved")
            if s2["row_check"]:
                r2.flags.append(f"row_check:{len(s2['row_check'])}")
            if as_lines:
                r2.flags.append(D.AS_LINES)
            readings["stage2"] = r2
            if r2.headers_complete and len(cols) == n2 and all(cols) and len(set(cols)) < n2 \
                    and all(set(_tokens(x)) <= set(_tokens(y)) for x, y in zip(cols, cols2)):
                r1.columns = list(cols2)     # stage 1 did not place the headings above names that repeat
                r1.flags.append("stage1: column names completed from the other reading, which has the same ones and the headings above them")
        elif isinstance(s2, str):
            flags.append("stage2: " + s2)
        twice = sorted({c for c in r1.columns if c and r1.columns.count(c) > 1})
        if twice:
            r1.flags.append(f"several columns are named {', '.join(map(repr, twice))}: it is not certain what sets them apart")
        q = quality_class(sel_entry)
        selected = sel_entry["selected"]
        if selected is not None and selected not in readings:
            raise FrozenRunMismatch(f"page {phys} table {t['table_id']}: selected reading "
                                    f"{selected!r} is not in the result")
        if selected is not None:
            primary = selected
        elif "stage2" in readings:
            primary = "stage2"
            flags.append("no reading selected: stage2 shown first by rule (the escalated reader); "
                         "stage1 kept as the alternate")
        else:
            primary = "stage1"
        rule = sel["rule"]
        if q == D.Q_FAILED and list(readings) == ["stage1"] and named and named["agrees"] and r1.headers_complete \
                and all(r.label for r in r1.rows):
            # two ways to the same rows: the values by their position, the cells by their drawn lines and colours
            rest = len(r1.rows) - named["matched"]
            flags.append(f"agrees with the colour reading of this table in {named['matched']} rows"
                         + (f"; the other {rest} rows have no coloured cells and one reading only" if rest else ""))
            r1.arithmetic = D.check_total_rows(r1)
            if r1.arithmetic != "FAIL":
                q, selected, r1.passes = D.Q_STAGE1_SELECTED, "stage1", True
                rule = "the colour reading has the same rows with the same values, every row is named, no total fails"
            else:
                # read the same two ways: what is open is the printed sum, not the reading. Only its rows that were read
                # once stay open, the total among them.
                q, selected, r1.passes = D.Q_STAGE1_SELECTED, "stage1", True
                rule = "the colour reading has the same rows with the same values; a printed total does not add up, its rows read once stay open"
                flags.append(D.TOTAL_OFF)
                totals = [-1, *sorted({x["row"] for x in D.total_row_checks(r1)})]
                for x in D.total_row_checks(r1):
                    if x["ok"] or D.subtotals_explain(r1, x):
                        continue
                    flags.append(f"total row {r1.rows[x['row']].label!r} does not add up under {r1.columns[x['column']]!r}")
                    for i in range(max(t for t in totals if t < x["row"]) + 1, x["row"] + 1):
                        if i not in named["confirmed"] and D.IN_FAILED_SUM not in r1.rows[i].flags:
                            r1.rows[i].flags.append(D.IN_FAILED_SUM)
        if q == D.Q_UNRESOLVED and len(readings) == 2 and all(r.passes for r in readings.values()):
            said = [[(sorted(_tokens(r.label)), *_values(r)) for r in x.rows if any(c.raw for c in r.cells)] for x in readings.values()]
            if said[0] and said[0] == said[1]:
                q = D.Q_AGREED           # every row has the same name and the same printed values in both readings
        if len(readings) == 2:
            filled = _fill_empty(readings[primary], readings["stage1" if primary == "stage2" else "stage2"])
            flags += ["left out by the reading shown, taken from the other one: " + "; ".join(filled)] * bool(filled)
            if "stage1" in readings and "stage2" in readings and readings["stage1"].columns and len(readings["stage1"].columns) == len(readings["stage2"].columns) \
                    and _names_from_other(readings["stage1"], readings["stage2"]):
                flags.append("stage1: row names and section titles as in the other reading, which has the same words and values")
        put = [_words_as_printed(r, list(lines)) for r in readings.values()]
        flags += ["words written as they are printed: " + ", ".join(dict.fromkeys(w for ws in put for w in ws))] * any(put)
        for name, r in readings.items():
            off = _against_print(r, list(lines))
            if off is None:
                continue
            if not any(off):
                r.flags.append(PRINT_OK)
            else:
                r.flags += [f"printed in the table, not in this reading: {', '.join(sorted(off[0].elements()))}"] * bool(off[0]) \
                    + [f"in this reading, not printed: {', '.join(sorted(off[1].elements()))}"] * bool(off[1])
        other = next((k for k in readings if k != primary), None)
        if other and PRINT_OK in readings[other].flags and any("not printed" in f or "not in this reading" in f for f in readings[primary].flags) \
                and readings[other].arithmetic != "FAIL" and readings[other].headers_complete and len(readings[other].columns) >= len(readings[primary].columns) \
                and all(r.label.strip() for r in readings[other].rows if any(c.raw for c in r.cells)):
            primary = selected = other           # the only one of the two that has the printed numbers
            q = D.Q_STAGE1_SELECTED if other == "stage1" else D.Q_STAGE2_SELECTED
            rule = "its numbers are the printed ones, those of the other reading are not"
        q, why = _settled(q, readings, primary)
        if why:
            selected, rule = primary, why
            if readings[primary].arithmetic == "FAIL":
                flags.append(D.TOTAL_OFF)
        others = [k for k in readings if k != primary]
        decision = t["decision"]["decision"] if isinstance(t["decision"], dict) else str(t["decision"])
        if t["decision"]["triggered"] if isinstance(t["decision"], dict) else False:
            flags.append("escalated: " + ", ".join(t["decision"]["triggered"]))
        unit = dict(t["unit"])
        if unit["unit"] is None:
            prim = readings[primary]
            u, raw = D.find_unit([prim.label_header or ""] + [c or "" for c in prim.columns])
            if u == "%" and not all("%" in re.sub(r"\d\s*%", "", c or "") for c in prim.columns):
                u = None                 # a share in one column ("Movement %"), or one that names it ("Median (50%)"), is not the unit of the table
            if u is not None:
                unit = {"unit": u, "raw": raw, "source": "column or label header (derived)"}
            else:
                u, raw = D.title_unit(t["title"])
                if u is not None:
                    unit = {"unit": u, "raw": raw, "source": "title (derived)"}
        return D.TableData(table_key=f"p{phys:04d}-t{t['table_id']}", title=t["title"] or (named["title"] if named else None),
                           unit=unit["unit"], unit_raw=unit["raw"], unit_source=unit["source"],
                           readings=readings, selected=selected, primary=primary,
                           alternate=others[0] if others else None, quality_class=q,
                           selection_rule=rule, selection_class_raw=sel_entry["class"],
                           decision=decision, flags=flags)


def _matrix_in(visual: dict | None, box: list[float]) -> dict | None:
    """The colour reading of the page if it lies in this table's box."""
    m = visual["colour_matrix"] if visual and "colour_matrix" in visual else None
    return m if m and _box_overlap(m["bbox"], box) >= 0.5 * _area(m["bbox"]) else None


_FROZEN_DPI = 150          # the run's page images (extraction STAGE1_DPI)


def _text_layer_lines(words: list[dict], scale: float, ocr_lines: list[dict]) -> list[dict]:
    """text_layer.json words (boxes in PDF points) -> line dicts in the run's
    pixel space, split at wide gaps so neighbouring columns stay apart.
    Words inside an OCR line (a MIXED page's image regions) are not doubled."""
    ws = []
    for w in words:
        if not w["text"].strip() or w["box_pt"] is None:
            continue
        box = [float(v) * scale for v in w["box_pt"]]
        c = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
        if any(_inside(c, l["box"], pad=0.0) for l in ocr_lines):
            continue
        ws.append((w["text"], box))
    ws.sort(key=lambda w: (w[1][3], w[1][0]))
    rows: list[list] = []
    for w in ws:
        h = max(w[1][3] - w[1][1], 1.0)
        if rows and abs(w[1][3] - rows[-1][0][1][3]) <= 0.5 * h:
            rows[-1].append(w)
        else:
            rows.append([w])
    out = []
    for row in rows:
        row.sort(key=lambda w: w[1][0])
        run = [row[0]]
        for w in row[1:] + [None]:
            if w is not None and w[1][0] - run[-1][1][2] <= 1.5 * max(w[1][3] - w[1][1], 1.0):
                run.append(w)
                continue
            out.append({"text": " ".join(x[0] for x in run), "score": 1.0, "source": "text_layer",
                        "box": [min(x[1][0] for x in run), min(x[1][1] for x in run),
                                max(x[1][2] for x in run), max(x[1][3] for x in run)]})
            if w is not None:
                run = [w]
    return out


def _words(lines: list[dict]) -> list[str]:
    out: list[str] = []
    for l in lines:
        if "words" in l and l["words"]:
            out.extend(w["text"] for w in l["words"] if w["text"].strip())
        else:
            out.extend(l["text"].split())
    return out


def _table_words(lines: list[dict]) -> list[str]:
    """The words of a table. A drawn dash is often read as the Chinese sign for one (U+4E00): it is a dash where nothing
    else of the table is Chinese."""
    words = _words(lines)
    if any("\u3400" <= ch <= "\u9fff" and ch != "\u4e00" for w in words for ch in w):
        return words
    return ["-" if w == "\u4e00" else w for w in words]


def _fit_header_to_body(head: list[list], body_w: int) -> list[list]:
    """Header rows (equal-length cell lists, None = empty) wider than every body row
    carry phantom columns: a column whose every header cell is empty or repeats its left
    neighbour's text (a group span read too wide, a leaf label read twice) cannot be told
    from the column before it, so the leftmost such column is removed until the header
    fits, moving later group labels back over their data; columns no body row fills are cut.
    Same rule as extraction/tables_rebuild.fit_header_to_body (separate venv)."""
    def txt(c):
        return " ".join(c["raw"].casefold().split()) if c is not None and c["raw"] else None
    head = [list(r) for r in head]
    while len(head[0]) > body_w:
        j = next((j for j in range(1, len(head[0]))
                  if all(txt(r[j]) is None or txt(r[j]) == txt(r[j - 1]) for r in head)), None)
        if j is None:
            break
        for r in head:
            del r[j]
    return [r[:body_w] for r in head]


def _row(r: dict, n_cols: int, *, stage: int) -> D.Row:
    cells: list[D.Cell] = []
    src = list(r["reading_by_x"]) + [None] * (n_cols - len(r["reading_by_x"]))
    blank = r["blank"] if "blank" in r else []       # nothing is printed there: seen on the page image
    for k, c in enumerate(src[:n_cols]):
        if c is None:
            cells.append(D.Cell(raw=None, kinds=["empty" if k in blank else "missing"], value=None))
        elif c["kinds"] in (["dash_empty"], ["dash_mark"]) and c["raw"].lower() != "nil":    # one sign for every printed dash
            cells.append(D.Cell(raw="-", kinds=list(c["kinds"]), value=None))
        else:
            cells.append(D.Cell(raw=c["raw"], kinds=list(c["kinds"]), value=c["value"]))
    flags = []
    if stage == 1:
        if "collisions_by_x" in r and r["collisions_by_x"]:
            flags.append("collision")
        if "unread_marks" in r and r["unread_marks"]:
            flags.append("unread_marks")
    return D.Row(label=_plain_slips(r["label"] or ""), cells=cells, flags=flags)


def _tokens(text: str) -> list[str]:
    return re.findall(r"\w+|[£$€%]", D.clean_text(text).lower())


def _printed_lines(lines: list[dict]) -> list[list[dict]]:
    """The word lines of a region put together into printed lines, top to bottom, each left to right."""
    out: list[list[dict]] = []
    for l in sorted(lines, key=lambda l: l["box"][1] + l["box"][3]):
        if out and abs(l["box"][1] + l["box"][3] - out[-1][0]["box"][1] - out[-1][0]["box"][3]) <= l["box"][3] - l["box"][1]:
            out[-1].append(l)
        else:
            out.append([l])
    return [sorted(x, key=lambda l: l["box"][0]) for x in out]


def _printed_words(lines: list[dict]) -> list[tuple[str, list[float]]]:
    """The word tokens of these lines with the box of their word, in the order given."""
    return [(tok, w["box"]) for l in lines for w in (l["words"] if "words" in l and l["words"] else [l]) for tok in _tokens(w["text"])]


def _found(want: list[str], words: list[tuple[str, list[float]]], at: int = 0) -> tuple[int, list[float]] | None:
    """Where these tokens stand one after the other: the index after the last, and the box around them."""
    hit = next((i for i in range(at, len(words) - len(want) + 1) if [t for t, _ in words[i:i + len(want)]] == want), None) if want else None
    if hit is None:
        return None
    boxes = [b for _, b in words[hit:hit + len(want)]]
    return hit + len(want), [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _names_beside_their_rows(rows: list[dict], lines: list[dict]) -> tuple[list[dict], list[str]]:
    """A total row whose name stands in the second column is named by it. If the reader gave that row the name printed
    in the first column beside the row below, the name goes back there; if its place is not certain it is left off.
    Only a total row is checked: with any other row the same picture can be one name for several rows."""
    def total(r: dict) -> int | None:
        """The column of the total's name."""
        k = next((i for i, c in enumerate(r["reading_by_x"]) if c is not None and c["raw"]), None)
        return k if k is not None and re.match(r"total\b", r["reading_by_x"][k]["raw"], re.I) \
            and any(c is not None and c["value"] is not None for c in r["reading_by_x"][k + 1:]) else None

    def middle(b: list[float]) -> float:
        return (b[1] + b[3]) / 2
    rows, flags = [dict(r) for r in rows], []
    suspects = [i for i, r in enumerate(rows[:-1]) if r["label"] and not rows[i + 1]["label"] and total(r) is not None]
    printed = _printed_lines(lines) if suspects else []
    at, n = [], 0                        # per row with values: its printed line; all or nothing, else a row could take the next one's
    for r in rows if suspects else []:
        values = [_tokens(c["raw"]) for c in r["reading_by_x"] if c is not None and c["value"] is not None]
        if any(values):
            while n < len(printed) and not all(_found(v, _printed_words(printed[n])) for v in values if v):
                n += 1
            n += 1
        at.append(n - 1 if any(values) and n <= len(printed) else None)
    sure = n <= len(printed)
    for i in suspects:
        r, below = rows[i], rows[i + 1]
        beside = None                    # 0: on the total row, 1: on the row below, None: not certain
        if sure and at[i] is not None and at[i + 1] is not None:
            name = _tokens(r["reading_by_x"][total(r)]["raw"])
            y = [middle(_found(next(v for c in x["reading_by_x"] if c is not None and c["value"] is not None
                                    and (v := _tokens(c["raw"]))), _printed_words(printed[k]))[1]) for x, k in ((r, at[i]), (below, at[i + 1]))]
            tall = statistics.median(l["box"][3] - l["box"][1] for l in lines)
            start = _found(name[:2], [w for x in printed for w in _printed_words(x) if abs(middle(w[1]) - y[0]) <= tall])
            column = [w for x in printed for w in _printed_words(x) if w[1][2] <= start[1][0] and w[1][3] > y[0] - 2 * tall] if start else []
            hit = _found(_tokens(r["label"]), column)
            if hit and not _found(_tokens(r["label"]), column, hit[0]):
                b = hit[1]
                near = [k for k in (0, 1) if abs(middle(b) - y[k]) <= tall / 2]
                beside = near[0] if len(near) == 1 else None
        if beside == 0:
            continue
        if beside == 1:
            below["label"] = r["label"]
            flags.append(f"row name {r['label']!r} moved from a total row to the row below, beside which it is printed")
        else:
            flags.append(f"row name {r['label']!r} left off: it is not certain which row it stands beside")
        r["label"] = ""
    for r in rows:
        k = total(r) if not r["label"] else None
        if k is not None:
            r["label"] = r["reading_by_x"][k]["raw"]
            r["reading_by_x"] = [None if j == k else c for j, c in enumerate(r["reading_by_x"])]
    return rows, flags


_A_DATE = re.compile(r"(?:\d{1,2}(?:st|nd|rd|th)? )?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?: \d{4})?|\d{1,2}[/.]\d{1,2}[/.]\d{2,4}", re.I)


def _dates_beside_their_names(rows: list[dict], lines: list[dict]) -> tuple[list[dict], list[str]]:
    """A list of names with a date each, read as one row with all names and one cell with all dates, is a row per printed line
    again. Only where the printed lines are these names and these dates, one for one, and nothing else."""
    out, flags, printed = [], [], None
    for r in rows:
        full = [k for k, c in enumerate(r["reading_by_x"]) if c is not None and c["raw"]]
        dates = _A_DATE.findall(r["reading_by_x"][full[0]]["raw"]) if len(full) == 1 and r["label"] else []
        if len(dates) < 2:
            out.append(r)
            continue
        printed = _printed_lines(lines) if printed is None else printed
        cell, name, want = r["reading_by_x"][full[0]], _tokens(r["label"]), _tokens(r["reading_by_x"][full[0]]["raw"])
        for i in range(len(printed)):
            made, names, seen = [], [], []
            for x in printed[i:]:
                date = x[-1]["text"].strip() if _A_DATE.fullmatch(x[-1]["text"].strip()) and len(x) > 1 else None
                label = " ".join(l["text"].strip() for l in (x[:-1] if date else x))
                names += _tokens(label); seen += _tokens(date or "")
                if names != name[:len(names)] or seen != want[:len(seen)]:
                    break
                if made and not date and label[:1].islower():          # a name goes on in a second line
                    made[-1] = (f"{made[-1][0]} {label}", made[-1][1])
                else:
                    made.append((label, date))
                if names == name:
                    break
            if names == name and seen == want and sum(d is not None for _, d in made) == len(dates):
                out += [dict(r, label=n, reading_by_x=[dict(cell, raw=d) if d and k == full[0] else None for k in range(len(r["reading_by_x"]))]) for n, d in made]
                flags.append(f"{len(dates)} dates read as one cell put back beside their names, as printed")
                break
        else:
            out.append(r)
    return out, flags


def _heading_line_again(lines: list[dict]) -> bool:
    printed = [_tokens(" ".join(l["text"] for l in x)) for x in _printed_lines(lines)]
    return bool(printed) and len(printed[0]) > 2 and printed[0] in printed[1:]


def _heading_names(cells: list[dict | None], heading: list[list[dict]], ranges: list, columns: list[int]) -> list[str | None]:
    """The heading printed over each column (its x-range); None where that is not certain."""
    words = _printed_words([l for x in heading for l in x])
    spans, at = [], 0
    for c in cells:
        hit = _found(_tokens(c["raw"]) if c is not None and c["raw"] else [], words, at)
        if hit is not None:
            at = hit[0]
            spans.append((hit[1][0], hit[1][2], c["raw"]))
    names = []
    for k in columns:
        over = [s for s in spans if k < len(ranges) and min(s[1], ranges[k][1]) > max(s[0], ranges[k][0])]
        names.append(over[0][2] if len(over) == 1 else None)
    return names


def _split_at_headings(t: dict, meta: dict | None, lines: list[dict], box: list[float]) -> list[tuple]:
    """A region whose heading row is printed again lower down holds two tables: (table, analysis, lines, box) of each.
    The heading must be found again both in the stage-2 rows (docling_tables.split_repeated) and in the page's words,
    which say where stage 1 is cut; else the region stays whole."""
    from ticketgate import docling_tables as DT
    whole = [(t, meta, lines, box)]
    s1, s2 = t["stage1"], t["stage2"]
    if not isinstance(s2, dict) or "rows" not in s2 or not s1["rows"] or any("y" not in r for r in s1["rows"]) \
            or meta is None or "rebuild" not in meta or "column_x_ranges" not in meta["rebuild"]:
        return whole
    rows2 = s2["rows"]
    grid = [[r["label"] or ""] + [c["raw"] or "" if c is not None else "" for c in r["reading_by_x"]] for r in rows2]
    parts = DT.split_repeated({
        "n_rows": len(grid), "n_cols": max((len(r) for r in grid), default=0), "caption": None, "bbox": [0, 0, 1, len(grid)],
        "cells": [{"r0": i, "r1": i + 1, "c0": k, "c1": k + 1, "header": i == 0, "text": x, "box": [0, i, 1, i + 1]}
                  for i, r in enumerate(grid) for k, x in enumerate(r) if x]})
    if len(parts) == 1:
        return whole
    start = parts[0]["n_rows"]
    printed = _printed_lines(lines)

    def heading_at(i: int, row: int) -> list[list[dict]] | None:
        want = Counter(_tokens(" ".join(grid[row])))
        return next((printed[i:j] for j in range(i + 1, i + 5)
                     if Counter(_tokens(" ".join(l["text"] for x in printed[i:j] for l in x))) == want), None)
    top = heading_at(0, 0)
    again = [h for i in range(1, len(printed)) if (h := heading_at(i, start))]
    if top is None or len(again) != len(parts) - 1:
        return whole
    y = min(l["box"][1] for x in again[0] for l in x)

    def part(upper: bool, heading: list[list[dict]], head_row: dict) -> tuple:
        mine = [r for r in s1["rows"] if (r["y"] < y) == upper]
        width = max((len(r["reading_by_x"]) for r in mine), default=0)
        raws = [[r["reading_by_x"][k]["raw"] for r in mine if k < len(r["reading_by_x"])
                 and r["reading_by_x"][k] is not None and r["reading_by_x"][k]["raw"]] for k in range(width)]
        columns = [k for k in range(width) if raws[k]]
        names = _heading_names(head_row["reading_by_x"], heading, meta["rebuild"]["column_x_ranges"], columns)
        # one heading over an amount and its share: the printed % tells the two apart
        names = [f"{n} (%)" if n and names.count(n) > 1 and all(x.strip().endswith("%") for x in raws[k]) else n
                 for n, k in zip(names, columns)]
        names = [n if names.count(n) == 1 else None for n in names]
        rows1 = [{**r, "reading_by_x": [r["reading_by_x"][k] if k < len(r["reading_by_x"]) else None for k in columns]}
                 for r in mine]
        mine2 = [r for i, (r, g) in enumerate(zip(rows2, grid)) if (i < start) == upper and any(g)]
        if rows1 and len(mine2) > 1:     # heading words the reader glued to the first row's name
            read, name = _tokens(rows1[0]["label"] or ""), _tokens(mine2[1]["label"] or "")
            glued = len(read) - len(name)
            if name and glued > 0 and read[glued:] == name and \
                    read[:glued] == _tokens(" ".join(l["text"] for x in heading for l in x))[:glued]:
                rows1[0]["label"] = mine2[1]["label"]
        inside = [l for l in lines if ((l["box"][1] + l["box"][3]) / 2 < y) == upper]
        return ({**t, "title": t["title"] if upper else None, "stage1": {**s1, "rows": rows1},
                 "stage2": {**s2, "rows": mine2, "row_check": []}},
                {**meta, "rebuild": {**meta["rebuild"], "column_header_labels": names, "label_header": head_row["label"],
                                     "column_x_ranges": [meta["rebuild"]["column_x_ranges"][k] for k in columns
                                                         if k < len(meta["rebuild"]["column_x_ranges"])]}},
                inside, [box[0], box[1], box[2], y] if upper else [box[0], y, box[2], box[3]])
    return [part(True, top, rows2[0]), *_split_at_headings(*part(False, again[0], rows2[start]))]


def _values(r: D.Row) -> list[str]:
    """The printed values of a row in order, every dash alike, empty cells left out."""
    return ["-" if {"dash_empty", "dash_mark"} & set(c.kinds) else D.clean_text(c.raw) for c in r.cells
            if c.raw or "dash_mark" in c.kinds]


def _choose_part_reading(t: D.TableData, n: int, of: int) -> None:
    """The reading of one part of a split region. Both read the same values: agreed. One read every value of the
    other and more, under named columns, and its totals add up: that one. Else it stays failed, and says so."""
    t.table_key += f"-{n}" if n > 1 else ""
    t.flags = [f for f in t.flags if not f.startswith("no reading selected")] + [
        f"split: the headings are printed again in this region; table {n} of {of}"]
    t.selection_rule = "split at the repeated heading; each table's reading chosen again: every value of the other reading, totals add up"
    s1, s2 = t.readings["stage1"], t.readings["stage2"]
    for r in (s1, s2):
        r.arithmetic = D.check_total_rows(r)
        r.passes = r.headers_complete and r.arithmetic != "FAIL"
    v1, v2 = [_values(r) for r in s1.rows], [_values(r) for r in s2.rows]

    def holds(more: list[list[str]], less: list[list[str]]) -> bool:
        return len(more) == len(less) and all(all(x in it for x in b) for a, b in zip(more, less) for it in [iter(a)])
    if v1 == v2 and len(s1.columns) == len(s2.columns) and (s1.headers_complete or s2.headers_complete):
        full = s2 if s2.headers_complete else s1
        t.primary, t.alternate = full.name, (s1 if full is s2 else s2).name
        t.quality_class = D.Q_AGREED if full.passes else D.Q_FAILED
        t.selected = full.name if full.passes else None
        return
    for full, less, q in ((s1, s2, D.Q_STAGE1_SELECTED), (s2, s1, D.Q_STAGE2_SELECTED)):
        a, b = (v1, v2) if full is s1 else (v2, v1)
        if holds(a, b) and full.headers_complete and D.totals_add_up(full):
            less.passes = False
            t.primary = t.selected = full.name
            t.alternate, t.quality_class = None, q
            t.flags.append(f"{less.name} left out columns; every value it read is in {full.name}, whose totals add up")
            return
    t.flags.append("the columns of this table could not be told with certainty: values may be missing or under the wrong heading")


def _signs_on_rows(t: D.TableData, lines: list[dict], box: list[float], visual: dict | None) -> None:
    """Each sign the page draws in a table (extraction/signs.py) goes to the row whose printed name stands above or beside it. When
    a row's name is not found on the page, or a sign stands above the first one, it is not known whose sign it is: none is given."""
    found = visual["table_signs"] if visual and "table_signs" in visual else {"signs": []}
    signs = [(s, (s["box"][1] + s["box"][3]) / 2) for s in found["signs"] if _inside(((s["box"][0] + s["box"][2]) / 2, (s["box"][1] + s["box"][3]) / 2), box)]
    rows = t.readings[t.primary].rows
    if not signs or not rows:
        return
    flat = lambda x: " ".join(D.clean_text(x or "").lower().split())
    printed, tops = sorted(((l["box"][1], flat(l["text"])) for l in lines if len(flat(l["text"])) > 2), key=lambda x: x[0]), []
    for r in rows:
        name = flat(r.label)
        top = next((y for y, x in printed if name and (not tops or y > tops[-1]) and (name + " ").startswith(x + " ")), None)
        if top is None:
            break
        tops.append(top)
    if len(tops) < len(rows) or min(y for _, y in signs) < tops[0]:
        t.flags.append(f"signs in the table not given to a row: {'; '.join(dict.fromkeys(s['meaning'] for s, _ in signs))}")
        return
    for s, y in signs:
        rows[max(i for i, top in enumerate(tops) if top <= y)].flags.append(f"{D.SIGN}{s['meaning']} (key on page {found['key']})")


ICON_HEIGHT = 5     # an icon is at most this many times as high as the heading beside it; a photo beside another column is far higher


def _words_by_line(words: list[str], lines: list[dict]) -> list[list[str]] | None:
    """The words of a block, as the reader cut them, given back to its lines; None when they do not fit."""
    left, out = list(words), []
    for l in lines:
        want = "".join(l["text"].split())
        for i in range(len(left)):
            j, got = i, ""
            while j < len(left) and len(got) < len(want):
                got, j = got + "".join(left[j].split()), j + 1
            if got == want:
                out.append(left[i:j])
                del left[i:j]
                break
        else:
            return None
    return None if left else out


def _text_on_a_picture(page: D.Page) -> None:
    """A page that is one picture with a large title at its top opens a part of the report: the title becomes a heading, and
    text printed level under it becomes headings and paragraphs. Lines printed at a slant (a photographed page) stay with the picture."""
    if not page.size or any(b.kind in (D.KIND_HEADING, D.KIND_PARAGRAPH, D.KIND_TABLE) for b in page.blocks):
        return
    pics = [b for b in page.blocks if b.kind == D.KIND_CHART and b.bbox]
    if len(pics) != 1 or pics[0].label != "image" or page.visual or "checked" in pics[0].chart or _area(pics[0].bbox) < 0.5 * page.size[0] * page.size[1]:
        return
    pic = pics[0]
    lines = [l for l in pic.chart["ocr_lines"] if l["text"].strip() != str(page.printed)]
    high = lambda l: l["box"][3] - l["box"][1]
    if not lines:
        return
    title, rest = lines[0], lines[1:]
    given = _words_by_line(pic.words, pic.chart["ocr_lines"])
    if given is None:
        return
    words = lambda ls: [w for l, ws in zip(pic.chart["ocr_lines"], given) if l in ls for w in ws]
    if high(title) < 0.025 * page.size[1] or title["box"][1] > 0.3 * page.size[1] or not re.match(r"[A-Z0-9]", title["text"]) \
            or len(re.findall(r"[^\W\d_]", title["text"])) < 3 or len(title["text"].split()) > 12 or any(high(l) > 0.8 * high(title) and l["box"][1] < title["box"][3] + high(title) for l in rest):
        return
    level = all(b["box"][1] >= a["box"][3] - 0.4 * min(high(a), high(b)) for a, b in zip(rest, rest[1:]))
    if not level or not rest or statistics.median(len(l["text"].split()) for l in rest) < 4:
        rest = []
    parts: list[list[dict]] = []         # one part per printed paragraph or point
    if rest:
        body = statistics.median(map(high, rest))
        steps = sorted(b["box"][1] - a["box"][1] for a, b in zip(rest, rest[1:]))
        step = steps[(len(steps) - 1) // 4] if steps else 0      # from line to line in a paragraph, also when most points are one line long
        for a, l in zip([None] + rest, rest):
            if a is None or l["box"][1] - a["box"][1] > 1.25 * step or abs(l["box"][0] - a["box"][0]) > 0.5 * body:
                parts.append([])
            parts[-1].append(l)
    n = 0

    def block(kind: str, label: str, group: list[list[dict]]) -> D.Block:
        nonlocal n
        n += 1
        ls = [l for g in group for l in g]
        text = "\n".join(" ".join(l["text"] for l in g) for g in group)
        low = sum(l["score"] < 0.8 for l in ls)
        return D.Block(block_id=f"{pic.block_id}-t{n}", kind=kind, label=label, order=0, text=text, text_norm=D.clean_text(text),
                       bbox=[f(l["box"][i] for l in ls) for i, f in enumerate((min, min, max, max))],
                       provenance=pic.provenance, words=words(ls), flags=[f"low_ocr_score_lines:{low}"] * bool(low))
    left = lambda g: g[0]["box"][0]
    out, i = [], 0
    while i < len(parts):
        g, j = parts[i], i + 1
        while j < len(parts) and left(parts[j]) > left(g) + 0.5 * body:
            j += 1
        if j > i + 1 and len(g) == 1 and g[0]["text"][:1].isupper() and g[0]["text"].strip()[-1] not in ".,;:":
            out += [block(D.KIND_HEADING, "paragraph_title", [g]), block(D.KIND_PARAGRAPH, "text", parts[i + 1:j])]      # a name with its points set in under it
        else:
            out.append(block(D.KIND_PARAGRAPH, "text", parts[i:j]))
        i = j
    head = block(D.KIND_HEADING, D.PART_TITLE, [[title]])
    gone = [title] + rest
    kept = [l for l in pic.chart["ocr_lines"] if l not in gone]
    pic.words = words(kept)
    pic.text = "\n".join(l["text"] for l in kept)
    pic.text_norm = D.clean_text(pic.text)
    pic.chart = dict(pic.chart, ocr_lines=kept, text_apart=True)
    at = page.blocks.index(pic)
    page.blocks[at:at + 1] = [head, pic] + out
    for k, b in enumerate(page.blocks):
        b.order = k


def _name_colours(doc: D.Document, data: bytes) -> None:
    """A page of coloured shapes and nothing else says which colours it shows."""
    from ticketgate import isolated
    alone = {p.physical: b for p in doc.pages if (b := D.only_a_picture(p)) is not None}
    if not alone:
        return
    try:
        found = isolated.flat_colours(data, sorted(alone))
    except isolated.IsolatedFailure as e:
        for p in doc.pages:
            if p.physical in alone:
                p.notes.append(f"colours not read: {e.status}")
        return
    for n, names in found.items():
        alone[n].chart = dict(alone[n].chart, colours=names)


def _attach_captions(blocks: list[D.Block], size: list[float]) -> None:
    """Nearby caption text for chart blocks: the closest heading or paragraph
    block just above or below, overlapping horizontally. A picture without
    words, such as an icon, belongs to a heading printed beside it, if any.
    A section heading names what follows, never the chart above it (a picture with hardly a word, such as a portrait, may have
    its name below); so does a chart title that stands
    between two charts, unless the lower one has a title of its own below."""
    near = 0.08 * size[1]
    titled = ("chart_title", "figure_title", "table_title")
    figures = [b for b in blocks if b.kind == D.KIND_CHART and b.bbox]

    def across(a, b) -> bool:
        return min(a.bbox[2], b.bbox[2]) > max(a.bbox[0], b.bbox[0])

    def names_the_next(o) -> bool:
        if o.kind != D.KIND_HEADING or o.label == "doc_title":
            return False
        if o.label not in titled:
            return True
        after = min((f for f in figures if across(f, o) and 0 <= f.bbox[1] - o.bbox[3] <= near), key=lambda f: f.bbox[1], default=None)
        return after is not None and not any(
            t.label in titled and t.bbox and across(t, after) and 0 <= t.bbox[1] - after.bbox[3] <= near for t in blocks)
    for b in blocks:
        if b.kind != D.KIND_CHART or not b.bbox:
            continue
        best, best_d = None, None
        for o in blocks:
            if o is b or o.kind not in (D.KIND_HEADING, D.KIND_PARAGRAPH) or not o.bbox:
                continue
            gap = max(o.bbox[0] - b.bbox[2], b.bbox[0] - o.bbox[2])
            if not b.text.strip() and o.kind == D.KIND_HEADING and b.bbox[1] <= (o.bbox[1] + o.bbox[3]) / 2 <= b.bbox[3] and 0 <= gap <= near \
                    and b.bbox[3] - b.bbox[1] <= ICON_HEIGHT * (o.bbox[3] - o.bbox[1]):
                if best_d is None or (-1, gap) < best_d:
                    best, best_d = o, (-1, gap)
                continue
            if min(o.bbox[2], b.bbox[2]) - max(o.bbox[0], b.bbox[0]) <= 0:
                continue
            if o.bbox[3] <= b.bbox[1]:
                d = b.bbox[1] - o.bbox[3]
            elif o.bbox[1] >= b.bbox[3] and not (len(re.findall(r"[^\W_]{2,}", b.text)) > 2 and names_the_next(o)):
                d = o.bbox[1] - b.bbox[3]
            else:
                continue
            pref = 0 if o.label in ("chart_title", "figure_title") else 1
            if d <= near and (best_d is None or (pref, d) < best_d):
                best, best_d = o, (pref, d)
        if best is not None:
            b.chart["caption"] = best.text
            b.chart["caption_block"] = best.block_id


def _link_continuations(pages: list[D.Page], same_headers: bool = False) -> None:
    """Hint only: a table at the top of a page with no title, whose column
    count equals the last table on the previous page, may continue it.
    same_headers: also ask for no heading above it and mostly the same words in the column headers."""
    def words(t: D.TableData) -> set[str]:
        return set(re.findall(r"\w+", " ".join(c or "" for c in t.readings[t.primary].columns).lower()))

    prev_last: D.TableData | None = None
    for p in pages:
        tables = [b for b in p.blocks if b.kind == D.KIND_TABLE and b.table is not None]
        if tables and prev_last is not None:
            first = tables[0].table
            n_first = len(first.readings[first.primary].columns)
            n_prev = len(prev_last.readings[prev_last.primary].columns)
            title = (first.title or "").lower()
            same = first.title and first.title == prev_last.title
            a, z = words(prev_last), words(first)
            fits = not same_headers or 2 * len(a & z) > len(a | z) and not any(
                b.kind == D.KIND_HEADING for b in p.blocks[:p.blocks.index(tables[0])])
            if (not first.title or same or "continued" in title) and n_first == n_prev and n_first > 0 and fits:
                first.continuation_of = prev_last.table_key
                first.flags.append(f"possible continuation of {prev_last.table_key}")
        prev_last = tables[-1].table if tables else None


def _note_on_both(pages: list[D.Page]) -> None:
    """A table that may go on on the next page says so too, not only the part it may go on with."""
    tables = {b.table.table_key: b.table for p in pages for b in p.blocks if b.table is not None}
    for t in tables.values():
        if t.continuation_of and not t.joined:
            tables[t.continuation_of].flags.append(f"possibly continued by {t.table_key}")


def _recheck_continued(pages: list[D.Page]) -> None:
    """The totals of a table that continues another, checked with the rows of the pages before."""
    rows: dict[str, list[D.Row]] = {}
    for b in (b for p in pages for b in p.blocks if b.table is not None):
        t, r = b.table, b.table.readings[b.table.primary]
        before = rows[t.continuation_of] if t.continuation_of else []
        rows[t.table_key] = before + r.rows
        if before:
            r.arithmetic = D.check_total_rows(r, before)
            r.passes = r.arithmetic != "FAIL"
            t.quality_class = D.Q_STAGE1_ONLY if r.passes else D.Q_FAILED


def _heading_words(texts: list[str | None]) -> set[str]:
    raised = "⁰¹²³⁴⁵⁶⁷⁸⁹"
    text = " ".join(re.sub(f"[{raised}]+", lambda m: " " + m.group(0).translate(str.maketrans(raised, "0123456789")), x or "")
                    for x in texts)
    return set(re.findall(r"[^\W\d]+|\d+", text.lower()))     # '1year' and '1 year' are the same


def _total_over_pages(before: list[D.Row], r: D.Reading) -> tuple[str, int]:
    """What the total rows of a table say about the rows of the page before: 'both' (a total is the sum of both, not of
    its own rows alone; and in how many columns), 'own' (its own rows only), 'differs', 'none' (no total row)."""
    def dashes(rows: list[D.Row]) -> list[D.Row]:       # a dash drawn there but not read as a character counts as a dash
        return [replace(x, cells=[replace(c, kinds=["dash_empty"]) if "dash_mark" in c.kinds else c for c in x.cells])
                for x in rows]
    before, rows = dashes(before), dashes(r.rows)
    seen = set()
    for i, row in enumerate(rows):
        if not D.clean_text(row.label).lower().startswith("total") or all(c.value is None for c in row.cells):
            continue

        def agrees(above: list[D.Row]) -> tuple[bool, int]:
            checks = [x for x in D.total_row_checks(replace(r, rows=[*above, *rows[:i + 1]])) if x["row"] == len(above) + i]
            sums = D.explained_totals(replace(r, rows=rows[:i + 1]), above)
            return bool(checks) and all(x["ok"] or (i, x["column"]) in sums and D.near(sums[i, x["column"]], x["stated"])
                                        for x in checks), len(checks)
        (both, n), (own, _) = agrees(before), agrees([])
        if both and not own:
            return "both", n
        seen.add("own" if own else "differs")
    return ("differs" if "differs" in seen else "own" if seen else "none"), 0


def _is_note_of(o: D.Block, t: D.TableData) -> bool:
    """A line the layout model did not name, numbered with a raised mark this table itself carries ("Cost^7", "7 At prices of ...")."""
    n = re.match(r"(\d{1,3})\s+[^\W\d]", D.clean_text(o.text))
    if o.label != "no_layout_region" or not n:
        return False
    said = " | ".join(x or "" for r in t.readings.values() for x in [t.title, r.label_header, *r.columns,
                                                                     *(y for row in r.rows for y in [row.label, *(c.raw for c in row.cells)])])
    marks = {(m[1], (m[2] or m[3]).translate(str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")))
             for m in re.finditer(r"([mM]?)(?:\^\{?(\d+)|([⁰¹²³⁴⁵⁶⁷⁸⁹]+))", said)}
    return any(mark == n[1] and not (unit and mark in ("2", "3")) for unit, mark in marks)      # m² and m³ are units


def _join_over_pages(doc: D.Document) -> None:
    """The last table of a page and the first of the next are one table when the same headings are printed, only page
    furniture stands between them, the lower part has no title of its own, and its total (if any) is the sum of both.
    Sets continuation_of and joined; what is not certain stays a hint or is not linked, with a flag."""
    from ticketgate import group_heads as H
    from ticketgate.chunking import page_titles
    titles = page_titles(doc)
    chain: list[D.TableData] = []       # the table so far, first page first
    last: tuple[D.Page, D.Block] | None = None

    def unlink(t: D.TableData, why: str | None) -> None:
        if t.continuation_of:
            t.flags = [f for f in t.flags if f != f"possible continuation of {t.continuation_of}"]
        t.continuation_of = t.joined = None
        if why:
            t.flags.append(why)

    def between(p: D.Page, b: D.Block, below: bool, title: str | None) -> list[D.Block]:
        """What is printed on the page below the last table, or above the first."""
        return [o for o in p.blocks if o is not b and o.bbox
                and (o.bbox[3] > b.bbox[3] + 5 if below else o.bbox[1] < b.bbox[1] - 5)
                and not (o.block_id not in titles and (o.label in D.FURNITURE_LABELS or D.FLAG_RUNNING in o.flags))
                and not (below and (o.label == "footnote" or _is_note_of(o, b.table)))
                and not (not below and (title and D.clean_text(o.text) == D.clean_text(title) or "continued" in o.text.lower()))]

    def add(t: D.TableData, gap: list[D.Block], same_edges: bool) -> bool:
        """Joins t to the chain, if it continues it."""
        nonlocal chain
        a = chain[-1]
        ra, rb = a.readings[a.primary], t.readings[t.primary]
        title = (t.title or "").lower()
        if any(o.label != "no_layout_region" for o in gap) or title and t.title != a.title and "continued" not in title:
            unlink(t, None)              # something else is printed between them, or a title of its own
            return False

        def rows(parts: list[D.TableData]) -> list[D.Row]:
            return [r for x in parts for r in x.readings[x.primary].rows]
        ended = bool(ra.rows) and D.clean_text(ra.rows[-1].label).lower().startswith("total")
        wa, wb = _heading_words([ra.label_header, *ra.columns]), _heading_words([rb.label_header, *rb.columns])
        cols = [(x, y, _heading_words([x]), _heading_words([y])) for x, y in zip(ra.columns, rb.columns)]
        if gap or not (ra.headers_complete and rb.headers_complete and wa == wb and a.unit == t.unit
                       and len(ra.columns) == len(rb.columns) and all(x <= y or y <= x for _, _, x, y in cols)):
            # with no headings read on one of the two only the place speaks: same edges, and about as many columns (a
            # reader leaves out empty columns, seldom half of them)
            n, m = sorted((len(ra.columns), len(rb.columns)))
            alike = 2 * len(wa & wb) > len(wa | wb) or not (any(ra.columns) and any(rb.columns)) \
                and 2 * n > m and same_edges
            if not gap and not t.continuation_of and alike:
                t.continuation_of = a.table_key
                t.flags.append(f"possible continuation of {a.table_key}")
            if t.continuation_of:
                t.flags.append("not joined: " + ("other text is printed between the two" if gap else
                                                 "the headings of the two were not read the same"))
            if not gap and t.continuation_of == a.table_key and len(ra.columns) == len(rb.columns) and (H.agrees(a, t) or not ended \
                    and _total_over_pages(rows(chain), rb)[0] in ("both", "none")):
                H.carry(a, t, last[0].physical)
            return False
        said, n = _total_over_pages(rows(chain), rb)
        cut = next((k for k in range(1, len(chain)) if _total_over_pages(rows(chain[k:]), rb)[0] == "both"), 0) \
            if said == "differs" else 0
        if cut:                          # the total leaves the first pages out: they are another table
            unlink(chain[cut], f"not joined with {chain[cut - 1].table_key}: the total on a later page leaves its rows out")
            chain = chain[cut:]
            said, n = _total_over_pages(rows(chain), rb)
        why = {"differs": "a total row does not equal the rows of both", "own": "its total covers its own rows only",
               "none": "the table before ends with its total" if ended else ""}[said] if said != "both" else ""
        if why:
            unlink(t, f"not joined with {a.table_key} (same headings, page before): {why}")
            if said == "differs":        # one misread digit does this too: the pair may still belong together
                a.flags.append(f"possibly continued by {t.table_key}")
            return False
        t.flags = [f for f in t.flags if f != f"possible continuation of {a.table_key}"]
        t.continuation_of = a.table_key
        t.joined = "total not checked: no total row is printed"
        if said == "both":
            before = rows(chain)
            for x in [*chain[1:], t]:
                x.joined = f"total checked in {n} of {len(rb.columns)} columns: it is the sum of the rows of all parts"
            for r in t.readings.values():
                if D.check_total_rows(r, before) != "FAIL" and _total_over_pages(before, r)[0] == "both":
                    r.arithmetic, r.passes = "PASS", r.headers_complete
            for x in [*chain, t]:        # both readers read the same values and the sum over the pages proves them
                if x.quality_class in (D.Q_FAILED, D.Q_UNRESOLVED) and x.alternate and x.readings[x.primary].arithmetic != "FAIL" \
                        and [_values(r) for r in x.readings[x.primary].rows] == [_values(r) for r in x.readings[x.alternate].rows]:
                    x.quality_class, x.selected = D.Q_AGREED, x.primary
                    x.flags = [f for f in x.flags if not f.startswith("no reading selected")] + [
                        "agreed: both readings hold the same values, and the total over the pages adds up"]
        names = [x if len(p) >= len(q) else y for x, y, p, q in cols]
        for x in [*chain, t]:
            r = x.readings[x.primary]
            if r.columns != names:
                if [_heading_words([c]) for c in r.columns] != [_heading_words([c]) for c in names]:
                    x.flags.append("column names completed from the same heading on the other page")
                r.columns = list(names)
        return True

    for p in doc.pages:
        tables = [b for b in p.blocks if b.table is not None]
        if not tables:
            chain, last = [], None
            continue
        first, end = min(tables, key=lambda b: b.bbox[1]), max(tables, key=lambda b: b.bbox[3])
        joined = last is not None and add(
            first.table, between(*last, True, None) + between(p, first, False, chain[-1].title),
            all(abs(first.bbox[k] - last[1].bbox[k]) <= 0.01 * p.size[0] for k in (0, 2)))
        chain = [*chain, first.table] if joined and end is first else [end.table]
        last = (p, end)
    for t in (b.table for _, b in doc.blocks() if b.table is not None and b.table.joined):
        t.flags.append(f"joined with {t.continuation_of}: {t.joined}")
    _note_on_both(doc.pages)


def _as_whole(new: list[D.Block], old: list[D.Block]) -> bool:
    """The new tables lose nothing the old ones have: every printed number stands in a row or a heading, no value of a row
    went into a column name, and no more columns or rows are without a name."""
    a, b = ([x.table.readings[x.table.primary] for x in bs] for bs in (new, old))
    names = lambda rs: [c or "" for r in rs for c in (r.label_header, *r.columns)]
    placed = _numbers(names(a) + [t for r in a for x in r.rows for t in (x.label, *(c.raw for c in x.cells))])
    values = {c.raw.strip() for r in b for x in r.rows for c in x.cells if c.value is not None and "year" not in c.kinds}
    unnamed = lambda rs: sum(not x.label.strip() for r in rs for x in r.rows if any(c.raw for c in x.cells))
    return not _numbers(x.text for x in new) - placed \
        and not values & ({w for c in names(a) for w in c.split()} - {w for c in names(b) for w in c.split()}) \
        and (all(r.columns and r.headers_complete for r in a) or not all(r.headers_complete for r in b)) and unnamed(a) <= unnamed(b)


def _tables_from_layer(page: D.Page, native: D.Page, scale: float) -> dict[str, str]:
    """A page with shaded table cells looks as if a figure were drawn on it, so its tables were read from the picture. Where
    the text-layer reader has tables of exactly the same printed characters at the same place, and as whole, they take that
    place: there the characters are known, and a picture can be misread. {key of a table that went: key of the one in its place}"""
    def printed(blocks) -> Counter:
        return Counter(ch for b in blocks for ch in unicodedata.normalize("NFKC", b.text) if ch.isalnum() or ch in "()£$€%")

    def met(a, b) -> bool:
        return _box_overlap(a, b) >= 0.5 * min(_area(a), _area(b)) > 0

    became: dict[str, str] = {}
    new = [(b, [v * scale for v in b.bbox]) for b in native.blocks if b.table is not None and b.bbox]
    left = [b for b in page.blocks if b.table is not None and b.bbox]
    while left:
        olds, news = [left.pop(0)], []
        while True:                          # all tables, old and new, that lie on one another
            n = [x for x in new if x not in news and any(met(x[1], o.bbox) for o in olds)]
            o = [x for x in left if any(met(b, x.bbox) for _, b in n)]
            if not n and not o:
                break
            news, olds, left = news + n, olds + o, [x for x in left if x not in o]
        if not news or any(b.table.joined or D.AS_LINES in b.table.readings[b.table.primary].flags for b in olds) or printed(olds) != printed(b for b, _ in news) \
                or not _as_whole([b for b, _ in news], olds):
            continue
        at = min(page.blocks.index(b) for b in olds)
        page.n_source_words += sum(len(b.words) for b, _ in news) - sum(len(b.words) for b in olds)     # "2 % " and "2%" are the same print
        for b, box in news:
            b.bbox, b.order = box, olds[0].order
            if len(news) == len(olds) == 1:
                b.table.title = olds[0].table.title                  # named by the layout of the page
        became.update({b.table.table_key: news[0][0].table.table_key for b in olds})
        page.blocks = [b for b in page.blocks[:at] if b not in olds] + [b for b, _ in news] + [b for b in page.blocks[at:] if b not in olds]
    return became


def _links_after_a_swap(doc: D.Document, became: dict[str, str]) -> None:
    """"Continues table ..." names the table that now stands there; a link to a table that is not in the document goes."""
    tables = [b.table for p in doc.pages for b in p.blocks if b.table is not None]
    keys = {t.table_key for t in tables}
    link = re.compile(r"(possible continuation of |possibly continued by )(\S+)$")
    for t in tables:
        if t.continuation_of in became:
            t.continuation_of = became[t.continuation_of]
        if t.continuation_of not in keys:
            t.continuation_of = None
        flags = [link.sub(lambda m: m[1] + (became[m[2]] if m[2] in became else m[2]), f) for f in t.flags]
        t.flags = [f for f in flags if not (m := link.match(f)) or m[2] in keys]


def text_pages_from_layer(doc: D.Document, native: D.Document) -> list[int]:
    """Pages of a frozen-run document whose content all came from the text layer (route TEXT, or MIXED with
    nothing read by OCR) are replaced by the text-layer reader's page, which also builds tables: one image
    page (a cover) sends the whole PDF through OCR, and that route builds no tables on text pages.
    A page that stays as read may still get the text-layer reader's tables (_tables_from_layer).
    Coordinates move to the run's px150 space. Returns the pages replaced."""
    if native.n_pages != doc.n_pages:
        return []
    k = _FROZEN_DPI / 72.0
    done, became = [], {}
    for i, (fp, npg) in enumerate(zip(doc.pages, native.pages)):
        if fp.route not in ("TEXT", "MIXED") or npg.route != "TEXT_LAYER" or not npg.blocks:
            continue
        if any(b.provenance != D.PROV_TEXT_LAYER for b in fp.blocks):
            became.update(_tables_from_layer(fp, npg, k))
            continue                         # something on the page was read by OCR: keep the page as read
        for b in npg.blocks:
            if b.bbox:
                b.bbox = [v * k for v in b.bbox]
        npg.coord_space = "px150_upright"
        npg.size = [v * k for v in npg.size] if npg.size else fp.size
        npg.route, npg.route_reason = fp.route, (fp.route_reason or "") + "; read by the text-layer reader"
        npg.printed, npg.printed_source = fp.printed, fp.printed_source
        npg.visual = fp.visual
        doc.pages[i] = npg
        done.append(fp.physical)
    if became:
        _links_after_a_swap(doc, became)
    if done:
        doc.binding = dict(doc.binding or {}, text_layer_pages=done)
    return done
