"""Names that stand beside a table's rows in another way than one per row: a unit printed sideways along several rows, and a
short outer name ("m³", "A4") that the reader put in the name column with the real name in the first value column. Also the
cut of a region that holds several tables, one under the other with a blank row between."""
from __future__ import annotations

import re
import statistics


def _filled(r: dict) -> list[dict]:
    return [c for c in r["reading_by_x"] if c is not None and c["raw"].strip()]


def _is_text(c: dict) -> bool:
    return "text" in c["kinds"] or "year" in c["kinds"]


def _named(name: str, more: str) -> str:
    return f"{name} ({more})" if more and more.lower() not in name.lower() else name


_TOTAL = re.compile(r"\W*(?:sub-?|grand |gross |net )?total\b", re.I)


def outer_names(columns: list[str | None], label_header: str | None, rows: list[dict], lines: list[dict] = ()) -> bool:
    """Rows named "m³ | Water consumption | 11,603" or "Tonnes | Gas boilers", then "| Vans": the name goes to the name
    column, the outer one, which holds until the next, behind it. A total names itself in the outer column."""
    if len(columns) < 2 or columns[0] or label_header or not rows:
        return False
    names = [r["reading_by_x"][0] if r["reading_by_x"] else None for r in rows]
    labels = [(r["label"] or "").strip() for r in rows]
    whole = [l["text"] for l in _whole_names(list(lines)) if "sideways" in l]       # the reader may see its first word only: "A4" of "A4 ream equiv."
    if any(not c and not label for c, label in zip(names, labels)) \
            or any(c is not None and ("text" not in c["kinds"] or not re.search(r"[^\W\d_]{3}", c["raw"])) for c in names) \
            or any(c is None and not _TOTAL.match(label) for c, label in zip(names, labels)):
        return False
    outer = [label for c, label in zip(names, labels) if c is not None and label]
    printed = {" ".join(l["text"].split()).lower() for l in lines if "sideways" in l}
    spans_rows = any(c is not None and not label for c, label in zip(names, labels)) and names[0] is not None and labels[0]
    if not outer or not (max(map(len, outer)) <= 12 or spans_rows or all(x.lower() in printed for x in outer)):
        return False
    labels = [next((w for w in whole if x and w.lower().startswith(x.lower() + " ")), x) for x in labels]
    now = ""
    for r, c, label in zip(rows, names, labels):
        now = label if c is not None and label else now if c is None or spans_rows else ""
        r["label"], r["reading_by_x"] = _named(c["raw"] if c is not None else label, now), r["reading_by_x"][1:]
        if "blank" in r:
            r["blank"] = [k - 1 for k in r["blank"] if k]
    del columns[0]
    return True


def _whole_names(lines: list[dict]) -> list[dict]:
    """A name printed sideways on two lines ("ream" and "equiv." side by side) as one."""
    out: list[dict] = []
    for l in sorted(lines, key=lambda l: l["box"][0]):
        b = l["box"]
        a = next((o for o in out if "sideways" in l and "sideways" in o and b[0] - o["box"][2] < 0.5 * (b[2] - b[0])
                  and min(b[3], o["box"][3]) - max(b[1], o["box"][1]) > 0.6 * min(b[3] - b[1], o["box"][3] - o["box"][1])), None)
        if a:
            out[out.index(a)] = {**a, "text": f"{a['text']} {l['text']}", "box": [f(p, q) for f, p, q in zip((min, min, max, max), a["box"], b)]}
        else:
            out.append(l)
    return out


def units_again(lines: list[dict]) -> None:
    """A unit printed sideways that was read upside down ("000.J" for "£'000"), where the page prints that unit sideways again."""
    known = {l["text"] for l in lines if "sideways" in l and re.fullmatch(r"[£$€]\W?000", l["text"])}
    for l in lines if len(known) == 1 else []:
        b = l["box"]
        if "sideways" not in l and b[3] - b[1] > 1.5 * (b[2] - b[0]) and re.fullmatch(r"000\W?\w?", l["text"]):
            l.update(first_read=l["text"], text=next(iter(known)), words=[{"text": next(iter(known)), "box": b}], sideways=True)


def sideways(rows: list[dict], lines: list[dict]) -> list[str]:
    """Each name printed sideways left of the row names goes to the rows it stands along: the rows are shared out in order
    so that every name stands at the middle of its rows. A total closes the rows above it, so none starts with one, and the
    name may be centred with or without it. Returns what is to be said when that is not certain."""
    lines = _whole_names(lines)
    named = [l for l in lines if "sideways" in l and re.search(r"[^\W\d_]|[£$€]", l["text"])]
    if not named:
        return []
    right = max(l["box"][2] for l in named)
    first = [l["box"][0] for l in lines if "sideways" not in l and l["box"][2] - l["box"][0] > 3 * (l["box"][3] - l["box"][1])]
    names = [w for r in rows for w in re.findall(r"[^\W\d_]{4,}", r["label"] or "")]
    if not first or not names or right > min(first) + 12:
        return []                        # not in a strip of its own beside the names: a page header, a chart's axis
    # everything in that strip is a name, also what could not be read
    side = sorted((l for l in lines if l["box"][2] <= right + 6 and ("sideways" in l or l["box"][3] - l["box"][1] > 1.2 * (l["box"][2] - l["box"][0]))),
                  key=lambda l: l["box"][1] + l["box"][3])
    said = [f"printed sideways beside the rows, not certain for which: {', '.join(l['text'] for l in named)}"]
    at = [r["y"] if "y" in r else None for r in rows]
    if any(a is None for a, r in zip(at, rows) if _filled(r)):
        return said
    for i in range(len(rows)):           # a heading among the rows has no numbers to find it by: halfway between its neighbours
        if at[i] is None:
            before, after = next((a for a in at[:i][::-1] if a is not None), None), next((a for a in at[i + 1:] if a is not None), None)
            if before is None or after is None:
                return said
            at[i] = (before + after) / 2
    if any(a >= b for a, b in zip(at, at[1:])):
        return said
    total = [bool(_TOTAL.match(r["label"] or "")) for r in rows]
    lead = next((i for i, t in enumerate(total) if not t), len(rows))      # totals of a part on the page before
    n, k = len(rows), len(side)
    if n - lead < k:
        return said
    middle = [(l["box"][1] + l["box"][3]) / 2 for l in side]

    def off(s: int, e: int, m: float) -> float:
        ends = [e - 1] + [e - 2] * (total[e - 1] and e - s > 1)
        return min(abs((at[s] + at[q]) / 2 - m) for q in ends)
    best = {(lead, 0): (0.0, [])}        # (rows used, names used) -> (sum of the distances, first row of each group)
    for j in range(1, k + 1):
        for e in range(lead + j, n + 1):
            ways = [(best[s, j - 1][0] + off(s, e, middle[j - 1]), best[s, j - 1][1] + [s])
                    for s in range(lead + j - 1, e) if (s, j - 1) in best and not total[s]]
            if ways:
                best[e, j] = min(ways)
    pitch = statistics.median(b - a for a, b in zip(at, at[1:])) if n > 1 else 30
    if (n, k) not in best:
        return said
    starts = best[n, k][1]
    groups = list(zip(side, starts, starts[1:] + [n]))
    if any(off(s, e, (l["box"][1] + l["box"][3]) / 2) > 0.6 * pitch for l, s, e in groups):
        return said                      # half a row off is the usual slack of a centred name; more is another grouping
    for l, s, e in groups:
        for r in rows[s:e]:
            if "sideways" in l and _filled(r):
                r["label"] = _named(r["label"] or "", l["text"].strip())
    lost = [r["label"] for l, s, e in groups if "sideways" not in l for r in rows[s:e]]
    return [f"a name printed sideways beside {len(lost)} rows from '{lost[0]}' could not be read"] if lost else []


def blank_row_parts(t: dict, lines: list[dict], box: list[float]) -> list[tuple]:
    """[(table, lines, box)] when the second reading has blank rows and each block below one has headings of its own;
    one entry otherwise. Stage 1 reads such a region as one grid, so its rows are left out of the parts."""
    whole = [(t, lines, box)]
    s2 = t["stage2"]
    if not isinstance(s2, dict) or "rows" not in s2 or s2["row_check"]:
        return whole
    blocks: list[list[dict]] = [[]]
    for r in s2["rows"]:
        if not (r["label"] or "").strip() and not _filled(r):
            blocks.append([])
        else:
            blocks[-1].append(r)
    blocks = [b for b in blocks if b]
    if len(blocks) < 2:
        return whole
    heads: list[list[dict]] = []
    for b in blocks:
        n = 0
        while n < len(b) and len(_filled(b[n])) > 1 and all(map(_is_text, _filled(b[n]))):
            n += 1
        if not n or n == len(b) or not any("y" in r for r in b):
            return whole
        heads.append(b[:n])

    def same(a: dict, b: dict) -> bool:
        return [c and c["raw"] for c in a["reading_by_x"]] == [c and c["raw"] for c in b["reading_by_x"]]
    for i in range(1, len(blocks)):      # the same headings again: what stands above them the first time counts here too
        if len(heads[i]) < len(heads[i - 1]) and same(heads[i][-1], heads[i - 1][-1]):
            more = heads[i - 1][:len(heads[i - 1]) - len(heads[i])]
            blocks[i], heads[i] = more + blocks[i], more + heads[i]
    ends = [max(r["y"] for r in b if "y" in r) + 14 for b in blocks[:-1]]        # a line of print below the last row
    edges = [box[1], *ends, box[3]]
    if edges != sorted(edges):
        return whole
    out = []
    for i, b in enumerate(blocks):
        width = max(len(r["reading_by_x"]) for r in b)
        cells = [list(r["reading_by_x"]) + [None] * (width - len(r["reading_by_x"])) for r in b]
        keep = [k for k in range(width) if any(c[k] is not None for c in cells)]
        rows = [{**r, "reading_by_x": [c[k] for k in keep]} for r, c in zip(b, cells)]
        unit = t["unit"] if t["unit"]["source"] is not None and "header" not in t["unit"]["source"] else {"unit": None, "raw": None, "source": None}
        out.append(({**t, "title": t["title"] if i == 0 else None, "unit": unit,
                     "stage1": {**t["stage1"], "rows": None, "arithmetic": None}, "stage2": {**s2, "rows": rows}},
                    [l for l in lines if edges[i] <= (l["box"][1] + l["box"][3]) / 2 <= edges[i + 1]],
                    [box[0], edges[i], box[2], edges[i + 1]]))
    return out
