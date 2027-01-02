"""Figure text grouped by geometry (Task 5e, B1). No model calls.

A figure, image or chart region that the extraction did not read still has
OCR lines with boxes (words.json). This module groups those lines by their
position on the page, so a value printed in a figure travels with the label
printed under it, or a timeline entry with its month:

values mode   lines are assigned to columns by x-overlap (a line across
              several columns is a title or note, not a label); a numeric line
              that is taller than the label lines and has a high OCR score is
              a value; the smaller lines that follow it in the same column
              (until the next value or a large vertical gap) are its label.
timeline mode three or more month (or quarter) lines stacked on one vertical
              axis are the spine; the other lines on each side are grouped
              into boxes, and each box is paired with the spine label nearest
              to it by y.

The result is a separate chunk, "figure text, geometry-grouped"; the chart
chunk and its OCR words are never changed. Pairings are by position only:
they are approximate and are labelled so wherever they are shown.

Coordinates: boxes are [x0, y0, x1, y1] with y growing downwards.
Nothing here is specific to any document.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass

from ticketgate import docmodel as D

LABEL = "figure text, geometry-grouped"
NOTE = ("OCR lines of a figure region grouped by their position on the page (no model read the "
        "image); each pairing is approximate")

_NUMERIC = re.compile(
    r"^[(+\-]?\s*[£$€]?\s*[+\-]?\d[\d,]*(?:\.\d+)?\s*(?:%|pp|bn|m|k|x|billion|million|trillion)?\)?$", re.I)
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_SPINE = re.compile(r"^(?:" + _MONTH + r"(?:\s+\d{2,4})?|q[1-4](?:\s+\d{2,4})?|\d{4}\s+" + _MONTH + r")$",
                    re.I)


@dataclass
class GeometryConfig:
    value_min_score: float = 0.85     # a value is read with high OCR confidence ...
    value_height_ratio: float = 1.25  # ... and is this much taller than the label lines
    min_column_overlap: float = 0.3   # x-overlap / narrower width to join a column
    label_gap_ratio: float = 2.0      # a gap above this many label-line heights ends a label
    spine_min: int = 3                # month labels needed for a timeline
    spine_x_share: float = 0.06       # spine labels' centres lie within this share of the width
    box_gap_ratio: float = 0.8        # a gap above this many line heights starts a new box
    tick_min: int = 3                 # numeric lines in one aligned stack to be an axis scale
    tick_align_ratio: float = 0.5     # edges or centres within this many line heights align
    tick_spacing_ratio: float = 1.25  # largest / smallest gap between ticks (even spacing)


def _clean(t: str) -> str:
    return D.search_norm(t)


def _h(ln) -> float:
    return max(ln["box"][3] - ln["box"][1], 1e-6)


def _w(ln) -> float:
    return max(ln["box"][2] - ln["box"][0], 1e-6)


def _cx(ln) -> float:
    return (ln["box"][0] + ln["box"][2]) / 2.0


def _cy(ln) -> float:
    return (ln["box"][1] + ln["box"][3]) / 2.0


def _xov(a, b) -> float:
    return min(a[2], b[2]) - max(a[0], b[0])


def is_numeric(text: str) -> bool:
    return bool(_NUMERIC.match(_clean(text)))


def is_spine_label(text: str) -> bool:
    return bool(_SPINE.match(_clean(text)))


def _norm_lines(lines: list[dict]) -> list[dict]:
    out = []
    for i, ln in enumerate(lines):
        if not ln["text"].strip():
            continue
        out.append({"i": i, "text": ln["text"].strip(), "box": [float(v) for v in ln["box"]],
                    "score": float(ln["score"]) if "score" in ln and ln["score"] is not None else None})
    return out


def group_lines(lines: list[dict], region: list[float] | None = None,
                cfg: GeometryConfig | None = None) -> dict:
    """lines: [{"text", "box", "score"}]. Returns {"mode", "groups", "unpaired"};
    each group has "key" (the value or the spine label), "label" (the text
    paired with it), "key_line" and "label_lines" (input indexes)."""
    cfg = cfg or GeometryConfig()
    ls = _norm_lines(lines)
    if not ls:
        return {"mode": "none", "groups": [], "unpaired": [], "axis_ticks": []}
    if region is None:
        region = [min(l["box"][0] for l in ls), min(l["box"][1] for l in ls),
                  max(l["box"][2] for l in ls), max(l["box"][3] for l in ls)]
    ticks = _axis_ticks(ls, cfg)
    tick_ids = {l["i"] for l in ticks}
    ls = [l for l in ls if l["i"] not in tick_ids]
    tl = _timeline(ls, region, cfg) if ls else None
    res = tl if tl is not None else (_values(ls, region, cfg) if ls else
                                      {"mode": "values", "groups": [], "unpaired": []})
    res["axis_ticks"] = [l["text"] for l in sorted(ticks, key=_cy)]
    return res


# --- axis scale -------------------------------------------------------------------------

_NUM_PART = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _value(text: str) -> float | None:
    t = _clean(text)
    m = _NUM_PART.search(t)
    if m is None:
        return None
    v = float(m.group(0).replace(",", ""))
    return -v if t.startswith(("(", "-")) else v


def _axis_ticks(ls: list[dict], cfg: GeometryConfig) -> list[dict]:
    """Standalone numeric labels of a vertical axis: tick_min or more numeric
    lines stacked on one edge or centre line, evenly spaced, whose values step
    by one constant amount (0, 10, 20, ...). They are the scale, not values
    of the figure, so they are kept apart instead of being paired."""
    nums = [l for l in ls if is_numeric(l["text"]) and _value(l["text"]) is not None]
    if len(nums) < cfg.tick_min:
        return []
    tol = cfg.tick_align_ratio * statistics.median(_h(l) for l in nums)
    found: dict[int, dict] = {}
    for edge in (lambda l: l["box"][0], lambda l: l["box"][2], _cx):
        for seed in nums:
            stack = sorted((l for l in nums if abs(edge(l) - edge(seed)) <= tol), key=_cy)
            if len(stack) < cfg.tick_min or any(l["i"] in found for l in stack):
                continue
            gaps = [_cy(b) - _cy(a) for a, b in zip(stack, stack[1:])]
            vals = [_value(l["text"]) for l in stack]
            steps = [b - a for a, b in zip(vals, vals[1:])]
            even = min(gaps) > 0 and max(gaps) <= cfg.tick_spacing_ratio * min(gaps)
            scale = steps[0] != 0 and all(abs(s - steps[0]) <= 1e-6 * max(1.0, abs(steps[0]))
                                          for s in steps)
            if even and scale:
                found.update({l["i"]: l for l in stack})
    return list(found.values())


# --- timeline ---------------------------------------------------------------------------

def _timeline(ls: list[dict], region, cfg: GeometryConfig) -> dict | None:
    width = max(region[2] - region[0], 1e-6)
    cand = [l for l in ls if is_spine_label(l["text"])]
    if len(cand) < cfg.spine_min:
        return None
    # the largest set of month labels whose centres share one vertical axis
    best: list[dict] = []
    for c in cand:
        near = [o for o in cand if abs(_cx(o) - _cx(c)) <= cfg.spine_x_share * width]
        if len(near) > len(best):
            best = near
    if len(best) < cfg.spine_min:
        return None
    spine = sorted(best, key=_cy)
    sx0 = min(l["box"][0] for l in spine)
    sx1 = max(l["box"][2] for l in spine)
    axis = statistics.median(_cx(l) for l in spine)
    spine_ids = {l["i"] for l in spine}
    others = [l for l in ls if l["i"] not in spine_ids]
    spine_ext = [sx0, 0, sx1, 0]
    off = [l for l in others if _xov(l["box"], spine_ext) <= 0]
    left = [l for l in off if _cx(l) < axis]
    right = [l for l in off if _cx(l) > axis]
    straddle = [l for l in others if _xov(l["box"], spine_ext) > 0]
    if not left and not right:
        return None
    groups, unpaired = [], [l["text"] for l in straddle]
    for side, side_lines in (("left", left), ("right", right)):
        for box in _boxes(side_lines, cfg):
            bcy = (min(l["box"][1] for l in box) + max(l["box"][3] for l in box)) / 2.0
            key = min(spine, key=lambda s: (abs(_cy(s) - bcy), _cy(s)))
            groups.append({"key": key["text"], "label": " ".join(l["text"] for l in box), "side": side,
                           "key_line": key["i"], "label_lines": [l["i"] for l in box],
                           "y_distance": round(abs(_cy(key) - bcy), 2)})
    groups.sort(key=lambda g: (g["key_line"], g["side"], min(g["label_lines"])))
    return {"mode": "timeline", "groups": groups, "unpaired": unpaired,
            "spine": [l["text"] for l in spine]}


def _boxes(side_lines: list[dict], cfg: GeometryConfig) -> list[list[dict]]:
    """Lines of one side of the spine grouped into boxes: a line joins the
    box above it when it overlaps it horizontally and the vertical gap is
    small."""
    boxes: list[list[dict]] = []
    for ln in sorted(side_lines, key=lambda l: (l["box"][1], l["box"][0])):
        placed = False
        for box in reversed(boxes):
            last = max(box, key=lambda l: l["box"][3])
            ext = [min(l["box"][0] for l in box), 0, max(l["box"][2] for l in box), 0]
            gap = ln["box"][1] - last["box"][3]
            if _xov(ln["box"], ext) > 0 and gap <= cfg.box_gap_ratio * max(_h(last), _h(ln)):
                box.append(ln)
                placed = True
                break
        if not placed:
            boxes.append([ln])
    return boxes


# --- values and labels ------------------------------------------------------------------

def _values(ls: list[dict], region, cfg: GeometryConfig) -> dict:
    rest = ls
    small = [l for l in rest if not is_numeric(l["text"])]
    ref_h = statistics.median(_h(l) for l in (small or rest)) if rest else 0.0
    values = [l for l in rest if is_numeric(l["text"])
              and (l["score"] is None or l["score"] >= cfg.value_min_score)
              and _h(l) >= cfg.value_height_ratio * ref_h]
    if not values:
        return {"mode": "values", "groups": [], "unpaired": [l["text"] for l in ls]}
    # columns: values that overlap in x share a column
    cols: list[list[dict]] = []
    for v in sorted(values, key=lambda l: l["box"][0]):
        for col in cols:
            ext = [min(l["box"][0] for l in col), 0, max(l["box"][2] for l in col), 0]
            if _xov(v["box"], ext) >= cfg.min_column_overlap * min(_w(v), ext[2] - ext[0]):
                col.append(v)
                break
        else:
            cols.append([v])
    exts = [[min(l["box"][0] for l in c), 0, max(l["box"][2] for l in c), 0] for c in cols]
    value_ids = {v["i"] for v in values}
    members: list[list[dict]] = [list(c) for c in cols]
    unpaired = []
    for l in rest:
        if l["i"] in value_ids:
            continue
        best, best_ov, n_cols = None, 0.0, 0
        for k, e in enumerate(exts):
            ov = _xov(l["box"], e) / min(_w(l), max(e[2] - e[0], 1e-6))
            if ov >= cfg.min_column_overlap:
                n_cols += 1
            if ov > best_ov + 1e-9:
                best, best_ov = k, ov
        if n_cols > 1:                       # spans several columns: a title or a note
            unpaired.append(l["text"])
        elif best is None or best_ov < cfg.min_column_overlap:
            unpaired.append(l["text"])
        else:
            members[best].append(l)
    groups = []
    for col in members:
        cur = None
        for l in sorted(col, key=lambda x: (x["box"][1], x["box"][0])):
            if l["i"] in value_ids:
                cur = {"key": l["text"], "label_parts": [], "key_line": l["i"], "label_lines": [],
                       "_last": l, "_h": _h(l)}
                groups.append(cur)
                continue
            if cur is None:
                unpaired.append(l["text"])
                continue
            gap = l["box"][1] - cur["_last"]["box"][3]
            if _h(l) < cur["_h"] and gap <= cfg.label_gap_ratio * _h(l):
                cur["label_parts"].append(l["text"])
                cur["label_lines"].append(l["i"])
                cur["_last"] = l
            else:
                unpaired.append(l["text"])
                cur = None
    out = []
    for g in groups:
        out.append({"key": g["key"], "label": " ".join(g["label_parts"]), "key_line": g["key_line"],
                    "label_lines": g["label_lines"]})
    out.sort(key=lambda g: g["key_line"])
    return {"mode": "values", "groups": out, "unpaired": unpaired}


def render(result: dict, page_ref: str, region_name: str) -> str | None:
    """The chunk text, or None when nothing was paired."""
    # a name has letters: two numbers one above the other are two values, not a value and its name
    gs = [g for g in result["groups"] if g["label"] and re.search(r"[^\W\d_]{2}", g["label"])]
    if not gs:
        return None
    lines = [f"Figure text, geometry-grouped, {page_ref}, region {region_name} ({NOTE}).",
             "Mode: " + ("timeline (each box paired with the nearest month on the spine)"
                         if result["mode"] == "timeline" else
                         "values (each value with the smaller lines under it in its column)")]
    for g in gs:
        if result["mode"] == "timeline":
            lines.append(f"{g['key']} ({g['side']}): {g['label']}")
        else:
            lines.append(f"{g['key']}: {g['label']}")
    bare = [t for g in result["groups"] if g not in gs for t in (g["key"], g["label"]) if t]
    if result["unpaired"] or bare:
        lines.append("Not paired: " + " | ".join(result["unpaired"] + bare))
    if "axis_ticks" in result and result["axis_ticks"]:
        lines.append("Axis scale labels (not values): " + " | ".join(result["axis_ticks"]))
    return "\n".join(lines)


# --- big values under period headings -----------------------------------------------------

KPI_NOTE = "read from the positions of the printed words, no model; approximate"
_PERIOD = (r"(?:(?:(?:FY|Q[1-4]|H[12]|(?:\d{1,2}\s+)?" + _MONTH + r")[\s,]*)?(?:19|20)\d\d"
           r"(?:\s*[-/]\s*(?:(?:19|20)\d\d|\d\d))?(?:\s*(?:Q[1-4]|H[12]))?|FY\s*\d\d(?:\s*[-/]\s*\d\d)?|Q[1-4])")
_PERIOD_FULL = re.compile(_PERIOD, re.I)
_PERIOD_IN = re.compile(r"(?<![\w-])" + _PERIOD + r"(?!\w)", re.I)


def _yov(a, b) -> float:
    return min(a[3], b[3]) - max(a[1], b[1])


def _union(ls: list[dict]) -> list[float]:
    return [f(l["box"][k] for l in ls) for k, f in enumerate((min, min, max, max))]


def _split_wide(ls: list[dict]) -> list[dict]:
    """A line of only values or only periods ("2.9%   1.6%" read as one line) becomes one line per word group."""
    out = []
    for l in ls:
        ws = [w for w in (l["words"] if "words" in l else []) if w["text"].strip()]
        runs: list[list[dict]] = []
        for w in ws:
            if runs and w["box"][0] - runs[-1][-1]["box"][2] <= _h(l):
                runs[-1].append(w)
            else:
                runs.append([w])
        parts = [dict(l, text=" ".join(w["text"] for w in r), box=_union(r)) for r in runs]
        same = len(parts) > 1 and any(all(test(p["text"]) for p in parts) for test in (is_numeric, _is_period))
        out += parts if same else [l]
    return out


def _is_period(text: str) -> bool:
    return bool(_PERIOD_FULL.fullmatch(_clean(text)))


def kpi_rows(lines: list[dict], tables: list[list[float]] | tuple = (), cfg: GeometryConfig | None = None) -> list[dict]:
    """Big values printed under period headings, with the measure's name at the left of the row:
    [{"label", "values": [[period, value]], "bbox"}]. Every value of a row needs its own period directly above it,
    and the row exactly one name; any doubt (a value without a period, a second name, other text in the row or
    right above or below a value, a period also below) gives no reading. Lines inside `tables` are left alone."""
    cfg = cfg or GeometryConfig()
    ls = _norm_lines(_split_wide([l for l in lines if not any(
        t[0] <= _cx(l) <= t[2] and t[1] <= _cy(l) <= t[3] for t in tables)]))
    ticks = {l["i"] for l in _axis_ticks(ls, cfg)}
    periods = [l for l in ls if _is_period(l["text"])]
    pids = {l["i"] for l in periods}
    nums = [l for l in ls if l["i"] not in pids and is_numeric(l["text"])]
    nids = {l["i"] for l in nums}
    texts = [l for l in ls if l["i"] not in pids | nids]
    blocks = [_union(b) for b in _boxes(texts, cfg)]
    out, done = [], set()

    def period_over(v: dict) -> dict | None:
        col = [l for l in ls if l is not v and _xov(l["box"], v["box"]) > 0]
        above = max((l for l in col if _cy(l) < v["box"][1]), key=lambda l: l["box"][3], default=None)
        if above is None or above["i"] not in pids:
            return None
        gap = v["box"][1] - above["box"][3]
        if gap > 2.5 * _h(v) or abs(_cx(above) - _cx(v)) > 0.5 * _h(v):
            return None
        for l in col:
            under = l["box"][1] - v["box"][3]
            if _cy(l) > v["box"][3] and under <= (2 * max(gap, _h(v)) if l["i"] in pids else _h(v)):
                return None              # the period, or a qualifier, may be the text printed below
        if any(_xov(b, above["box"]) > 0 and b[2] - b[0] <= 2 * _w(above)
               and -0.5 * _h(above) <= above["box"][1] - b[3] <= _h(above) for b in blocks):
            return None                  # a second heading on top of the period ("Target")
        return above

    for seed in sorted(nums, key=lambda l: l["box"][0]):
        row = [n for n in nums if _yov(n["box"], seed["box"]) > 0.5 * min(_h(n), _h(seed))]
        if seed["i"] in done:
            continue
        done.update(n["i"] for n in row)
        row.sort(key=_cx)
        heads = [period_over(v) for v in row]
        if any(h is None for h in heads) or any(v["i"] in ticks or (v["score"] is not None and
                                                v["score"] < cfg.value_min_score) for v in row):
            continue
        band, hband = _union(row), _union(heads)
        if len({period_key(h["text"]) for h in heads}) < len(row) or max(_h(h) for h in heads) < 0.5 * (hband[3] - hband[1]) \
                or sum(1 for p in periods if _yov(p["box"], hband) > 0) != len(row):
            continue                     # the same period twice, headings not on one line, or a heading without a value
        names = [b for b in _boxes([t for t in texts if t["box"][2] <= band[0] and t["box"][1] >= hband[1]], cfg)
                 if _yov(_union(b), band) > 0]
        if len(names) != 1 or any(_yov(t["box"], band) > 0 and band[0] < _cx(t) < band[2] for t in texts):
            continue
        name = names[0]
        nb, label = _union(name), " ".join(l["text"] for l in name)
        beside = nb[1] <= (band[1] + band[3]) / 2 <= nb[3] or band[1] <= (nb[1] + nb[3]) / 2 <= band[3]
        if not beside or len(name) > 5 or label.endswith((".", ",", ";", ":")) \
                or not re.search(r"[^\W\d_]{2}", label):
            continue
        if statistics.median(_h(v) for v in row) < cfg.value_height_ratio * statistics.median(_h(l) for l in name):
            continue                     # values in the size of the text: a table or a list, not a figure
        out.append({"label": label, "values": [[h["text"], v["text"]] for h, v in zip(heads, row)],
                    "bbox": _union(heads + row + name)})
    return sorted(out, key=lambda r: r["bbox"][1])


# --- a sentence that gives another figure -------------------------------------------------

_FIGURE = re.compile(r"(?<![\w.,])([£$€]?)\s?(\d[\d,]*(?:\.\d+)?)\s*(%|(?:bn|m|k|billion|million|trillion)\b)?", re.I)
_NOT_ACTUAL = re.compile(r"\b(?:forecast|expect|predict|project|target|plan|estimate|revis|previously|than in|compared)", re.I)


def period_key(text: str) -> str:
    """'2024/25', '2024-2025' and '2024-25' are one period."""
    return re.sub(r"(\d{4})\s*[-/]\s*(?:\d\d)?(\d\d)\b", r"\1-\2", _clean(text)).lower()


def _stated(sentence: str) -> tuple[str, tuple] | None:
    """(period, figure) of a sentence that has exactly one of each."""
    s = _clean(sentence)
    ps = _PERIOD_IN.findall(s)
    fs = _FIGURE.findall(_PERIOD_IN.sub(" ", s))
    return (period_key(ps[0]), _figure(fs[0])) if len(ps) == len(fs) == 1 else None


def _figure(m: tuple) -> tuple:
    return m[0], (m[2] or "").lower(), float(m[1].replace(",", ""))


def other_figures(row: dict, sentences: list[str]) -> list[str]:
    """Sentences of one paragraph that give another figure for a measure and period of `row` (kpi_rows). Only when
    the paragraph is plainly about this measure: it names it, gives the row's own figure for another of its
    periods, and the differing sentence names the measure too or carries on with "it"."""
    words = re.findall(r"\w+", re.sub(r"\([^)]*\)", " ", row["label"]).lower())

    def names(s: str) -> bool:           # at least three words in a row, and most of the name
        t = " " + " ".join(re.findall(r"\w+", s.lower())) + " "
        n = max(3, len(words) // 2 + 1)
        return any(" " + " ".join(words[i:i + n]) + " " in t for i in range(len(words) - n + 1))
    mine = {}
    for p, v in row["values"]:
        m = _FIGURE.search(_clean(v))
        mine[period_key(p)] = _figure(m.groups()) if m else None
    agreed, other, named = False, [], False
    for s in sentences:
        said = _stated(s)
        about = names(s) or named and bool(re.search(r"\bit\b", s, re.I))
        named = about
        if not about or said is None or said[0] not in mine or mine[said[0]] is None or _NOT_ACTUAL.search(s):
            continue
        own = mine[said[0]]
        if said[1] == own:               # sign aside: "fell by 0.9%" is -0.9%
            agreed = True
        elif said[1][:2] == own[:2]:
            other.append(s)
    return other if agreed else []
