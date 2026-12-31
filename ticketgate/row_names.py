"""Row names of a frozen-run table checked against the words printed on the page.

place_names      gives stage-1 rows the names that the reader took for unread marks.
names_elsewhere  finds a stage-2 row name printed beside another row's values.
as_printed       gives a stage-2 row name the letter it lost or was given.

Only positions are used. Nothing is guessed: what stands beside no row is said, not placed.
"""

from __future__ import annotations

import re
import statistics

from ticketgate import adapters as A
from ticketgate import docmodel as D

_WORD = re.compile(r"[^\W\d_]{2,}")


def _middle(box) -> float:
    return (box[1] + box[3]) / 2


def _raws(cells) -> list[str]:
    return [c["raw"] for c in cells if c is not None and c["raw"]]


def _dash(text: str) -> bool:
    """A list dash, also as the characters OCR takes it for (the CJK one and long-vowel signs)."""
    return bool(re.fullmatch(r"\s*[-–—−_一ー]\s*", text))


def _step(ys: list[float]) -> float:
    """The usual distance between neighbouring rows."""
    ys = sorted(ys)
    return statistics.median([b - a for a, b in zip(ys, ys[1:])] or [0.0])


def place_names(rows: list[dict], ranges: list, lines: list[dict], matrix: dict | None = None) -> dict | None:
    """The row-name columns of a stage-1 reading that has values but hardly any names.

    Stage 1 makes a column of every position that holds a number or a dash. An id, a list dash or a number inside a
    name ("Berth (12)") left of the values makes such a column, and the name itself then lies in columns, where words
    are only marks. A column that printed words run across is part of the names; so is everything left of it.

    matrix: the colour reading (visual.json) of this table, if any. It took its rows from the drawn cells, so it also
    knows a name that stands once for several rows; it is used for a row whose values are exactly its values.
    Returns rows (label, cells of the value columns), cut (columns that were names), header, title (printed above the header), matched (how many rows
    the colour reading has too), agrees (it has no row this reading lacks), loose (words beside no row); None: nothing to do."""
    width = max((len(r["reading_by_x"]) for r in rows), default=0)
    if not width or len(ranges) != width or any("y" not in r for r in rows) \
            or 2 * sum(bool((r["label"] or "").strip()) for r in rows) >= len(rows):
        return None
    # a name centred between two rows stands half a step from each; one on its own row stands on it
    near = _step([r["y"] for r in rows]) / 4 or statistics.median([l["box"][3] - l["box"][1] for l in lines] or [0]) / 2
    on = [[l for l in lines if abs(_middle(l["box"]) - r["y"]) <= near] for r in rows]

    def crossed(k: int) -> bool:
        """Printed words run over at least half of column k on some row, and no row has a number of its own there."""
        a, b = ranges[k]
        hit = False
        for r, mine in zip(rows, on):
            over = [l for l in mine if _WORD.search(l["text"]) and min(l["box"][2], b) - max(l["box"][0], a) >= (b - a) / 2]
            c = r["reading_by_x"][k] if k < len(r["reading_by_x"]) else None
            if c is not None and c["value"] is not None and not any(c["raw"] in l["text"] for l in over):
                return False
            hit = hit or bool(over)
        return hit
    cut = max((k for k in range(width) if crossed(k)), default=-1) + 1
    if not cut or cut == width or not any(c is not None and c["value"] is not None for r in rows for c in r["reading_by_x"][cut:]):
        return None
    zone = [l for l in lines if (l["box"][0] + l["box"][2]) / 2 < ranges[cut][0]]
    names, used, out = {}, set(), []
    values = [_raws(r["reading_by_x"][cut:]) for r in rows]
    for row in matrix["rows"] if matrix else []:
        text = [D.clean_text(x) for x in row["row"]]
        hits = [i for i, v in enumerate(values) if v and text[-len(v):] == [D.clean_text(x) for x in v]
                and all(D.clean_text(l["text"]) in text for l in on[i] if l in zone)]
        if len(hits) == 1 and hits[0] not in names:
            names[hits[0]] = row["row"][:-len(values[hits[0]])]
    for i, r in enumerate(rows):
        own = [l for l in on[i] if l in zone]
        used |= {id(l) for l in own}
        # cells of one printed line side by side; a second line goes on with the name
        said = names[i] if i in names else [" ".join(
            " / ".join("-" if _dash(l["text"]) else l["text"] for l in x) for x in A._printed_lines(own))] if own else []
        # what the reader itself put in this row stays in it
        kept = [x for x in _raws(r["reading_by_x"][:cut]) if not _dash(x) and not any(x in s for s in said)]
        label = " / ".join([r["label"]] * bool(r["label"]) + kept + said)
        out.append({**r, "label": re.sub(r"^- / (- ?)?", "- ", label),
                    "reading_by_x": r["reading_by_x"][cut:],
                    **({"unread_marks": {k: v for k, v in r["unread_marks"].items() if int(k) >= cut}}
                       if "unread_marks" in r and r["unread_marks"] else {})})
    in_names = {D.clean_text(x) for n in names.values() for x in n}
    top = min(r["y"] for r in rows) - near
    header = [l for l in zone if _middle(l["box"]) < top and D.clean_text(l["text"]) not in in_names]
    printed = A._printed_lines(header)
    # one line across the names, over a line that names each of their columns: the title of the table
    title = printed.pop(0)[0]["text"] if len(printed) > 1 and len(printed[0]) == 1 and len(printed[-1]) > 1 else None
    left = [l for l in sorted(zone, key=lambda l: (l["box"][1], l["box"][0])) if id(l) not in used
            and _middle(l["box"]) >= top and D.clean_text(l["text"]) not in in_names]
    under = _group_rows([r["y"] for r in rows], [None if i in names else [l for l in on[i] if l in zone] for i in range(len(rows))],
                        left, near) if names else {}
    for i, l in under.items():
        out[i]["under"] = l["text"].strip()
    loose = [l["text"] for l in left if not any(l is x for x in under.values())]
    return {"rows": out, "cut": cut, "matched": len(names), "loose": loose,
            "confirmed": sorted(names), "agrees": bool(matrix) and len(names) == len(matrix["rows"]),
            "title": title,
            "header": " ".join(" / ".join(l["text"] for l in x) for x in printed) or None}


def _group_rows(ys: list[float], own: list, loose: list[dict], near: float) -> dict[int, dict]:
    """row index -> the heading it stands under, among the names printed beside no single row. own: the names printed on each
    row, None where the colour reading gave the row its whole name. Such a heading stands on a line of its own above its rows,
    or in the middle of them, left of their names; any other place says nothing."""
    out: dict[int, dict] = {}
    alone = [l for l in loose if min(abs(_middle(l["box"]) - y) for y in ys) >= 3 * near]          # near: a quarter of a step

    def run(i: int, step: int, l: dict) -> list[int]:
        """The rows from i on that have names only right of the middle of l, up to a heading on a line of its own."""
        got = []
        while 0 <= i < len(ys) and own[i] and all(o["box"][0] >= (l["box"][0] + l["box"][2]) / 2 for o in own[i]):
            got.append(i)
            i += step
            if 0 <= i < len(ys) and any(min(ys[i], ys[i - step]) < _middle(a["box"]) < max(ys[i], ys[i - step]) for a in alone):
                break
        return got
    for l in loose:
        y = _middle(l["box"])
        after = next((i for i, v in enumerate(ys) if v > y), len(ys))
        rows = run(after, 1, l)
        if not any(l is a for a in alone):
            rows += run(after - 1, -1, l)
            if len(rows) < 2 or abs(statistics.mean(ys[i] for i in rows) - y) > near:
                continue
        for i in rows:
            if i in out:                 # two headings for one row: neither is certain
                return {}
            out[i] = l
    return out


_ARROW = re.compile(r"\W*[→➔➜⟶►▶]\W*")
_YEAR = re.compile(r"(?:19|20)\d\d")


def matrix_columns(matrix: dict, lines: list[dict]) -> dict | None:
    """Every column of a colour reading, also those without a coloured cell, from the printed headings: the reading itself
    names a column only where a cell of it is coloured, so what is blank cannot be told from what was not read.
    Returns columns (name, and since: the first year of a column that an arrow leads to, "→ 2050" after 2042) and over (the
    heading printed above all of them). None when a heading is missing, not found or found twice: then nothing is said."""
    used = list(dict.fromkeys(c for r in matrix["rows"] for c, _ in r["cells"]))
    at = {c: [l for l in lines if re.sub(r"^\W+|\W+$", "", l["text"]) == c and _middle(l["box"]) < matrix["bbox"][1]] for c in used}
    if len(used) < 3 or any(len(v) != 1 for v in at.values()):
        return None
    marks = [at[c][0]["box"] for c in used]
    y, left = statistics.median(map(_middle, marks)), min(b[0] for b in marks)
    high = statistics.median(b[3] - b[1] for b in marks)
    row = sorted((l for l in lines if abs(_middle(l["box"]) - y) <= high / 2 and l["box"][0] >= left - 2), key=lambda l: l["box"][0])
    if any(at[c][0] not in row for c in used):
        return None
    middles = [(l["box"][0] + l["box"][2]) / 2 for l in row]
    names = [i for i, l in enumerate(row) if not _ARROW.fullmatch(l["text"])]
    steps = [middles[b] - middles[a] for a, b in zip(names, names[1:]) if b == a + 1]
    if not steps or max(steps) > 1.5 * statistics.median(steps):          # a heading between two others was not read
        return None
    out = []
    for i in names:
        name = re.sub(r"^\W+|\W+$", "", row[i]["text"])
        col = {"name": name}
        if i and _ARROW.fullmatch(row[i - 1]["text"]):
            if not out or not _YEAR.fullmatch(name) or not _YEAR.fullmatch(out[-1]["name"]) or int(name) <= int(out[-1]["name"]) + 1:
                return None
            col["since"] = str(int(out[-1]["name"]) + 1)
        out.append(col)
    if len({c["name"] for c in out}) != len(out) or len(out) < len(names):
        return None
    top, right = min(l["box"][1] for l in row), max(l["box"][2] for l in row)
    over = [l for l in lines if l["box"][3] <= top + 4 and top - l["box"][3] <= high and l["box"][0] >= left - 8 and l["box"][2] <= right + 8]
    return {"columns": out, "over": over[0]["text"].strip() if len(over) == 1 and _WORD.search(over[0]["text"]) else None}


def _one_letter(a: list[str], b: list[str]) -> bool:
    """The same words but for one letter in one of them, dropped, added or changed. A number is no such word."""
    odd = [(x, y) for x, y in zip(a, b) if x != y]
    if len(a) != len(b) or len(odd) != 1 or not (odd[0][0] + odd[0][1]).isalpha():
        return False
    x, y = sorted(odd[0], key=len)
    k = next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), len(x))
    return x[k:] == y[k + 1:] or len(x) == len(y) and x[k + 1:] == y[k + 1:]


def as_printed(rows: list[dict], lines: list[dict]) -> tuple[list[dict], list[str]]:
    """A row name that is printed nowhere, while one sure line that is no row's name differs from it by a letter
    ("UK Investments Limited" for a printed "IUK Investments Limited"): the line is the name. Returns the rows and flags."""
    names = [A._tokens(r["label"] or "") for r in rows]
    printed = [(A._tokens(l["text"]), l) for l in lines]
    every = " " + " ".join(x for words, _ in printed for x in words) + " "
    free = [(words, l) for words, l in printed if words and words not in names and "spelled" in l]     # every letter known by its outline
    out, flags = [], []
    for r, name in zip(rows, names):
        hits = [l["text"] for words, l in free if _one_letter(name, words)] if name and f" {' '.join(name)} " not in every else []
        if len(hits) == 1 and names.count(name) == 1:
            flags.append(f"row name {r['label']!r} put right from the printed line {hits[0]!r}")
            r = {**r, "label": hits[0]}
        out.append(r)
    return out, flags


def names_elsewhere(rows: list[dict], lines: list[dict]) -> list[str]:
    """Flags for a row whose name is printed on the line of another row's values, when that row has another name: the
    reader moved names against numbers. Only a name printed once, as one whole line, and only when every row's
    values are found on their own printed line; a name for several rows (the others have none) is no contradiction."""
    printed = A._printed_lines(lines)
    at, n = [], 0
    for r in rows:
        values = [A._tokens(c["raw"]) for c in r["reading_by_x"] if c is not None and c["value"] is not None]
        if not any(values):
            at.append(None)
            continue
        while n < len(printed) and not all(A._found(v, A._printed_words(printed[n])) for v in values if v):
            n += 1
        if n == len(printed):
            return []                    # some values are not in the print: a row could be given the next one's line
        first = next(v for v in values if v)
        at.append(_middle(A._found(first, A._printed_words(printed[n]))[1]))
        n += 1
    near = _step([y for y in at if y is not None]) / 4
    out = []
    for i, r in enumerate(rows):
        name = A._tokens(r["label"] or "")
        if at[i] is None or not name or [A._tokens(x["label"] or "") for x in rows].count(name) > 1:
            continue
        hits = [_middle(l["box"]) for l in lines if A._tokens(l["text"]) == name]
        if len(hits) != 1 or abs(hits[0] - at[i]) <= near:
            continue
        beside = [k for k, y in enumerate(at) if k != i and y is not None and abs(hits[0] - y) <= near and rows[k]["label"]]
        if len(beside) == 1:
            out.append(f"row name {r['label']!r} is printed beside the values of the row read as {rows[beside[0]]['label']!r}: "
                       "names and numbers may be shifted against each other")
    return out
