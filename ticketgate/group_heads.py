"""Headings printed over several columns of a frozen-run table ('2031' over 'Number | Share'), held against the page.

over_columns  which columns each heading of the stage-2 grid covers
between       stage-1 headings that were taken for columns of their own, because they stand between the columns they cover
carry         the column names of a table for the next page's part of it, which prints none

The columns of one heading never have the same name twice; that, the printed positions and names that repeat in equal
blocks are all that is used. What they do not settle is left off and said.
"""

from __future__ import annotations

import itertools
import re
import statistics

from ticketgate import adapters as A
from ticketgate import docmodel as D

NOT_CERTAIN = "it is not certain which columns they cover"


def _text(cell) -> str | None:
    return cell["raw"] if cell is not None and cell["raw"] else None


def _key(text: str | None) -> str:
    return " ".join(A._tokens(text or ""))


def spread(head: list[list]) -> list[list[str | None]]:
    """The texts of the header rows, each heading also in the empty cells to its right, up to the next heading of its
    row or of a row above; a row that fills every column has no such headings."""
    out, starts = [], set()              # starts: columns where a row above starts a cell
    for cells in head:
        full = all(_text(c) for c in cells)
        left, row = None, []
        for i, c in enumerate(cells):
            left = _text(c) or (None if i in starts or full else left)
            row.append(left)
        out.append(row)
        starts |= {i for i, c in enumerate(cells) if _text(c)}
    return out


def repeating(names: list[str], m: int) -> tuple[int, int] | None:
    """(start, length) of m equal blocks of names side by side, no name twice in a block and none of them outside;
    None if there is no such division or more than one. One name each beside other names is not enough: 'Plan | Actual |
    Actual' can as well be two columns and one."""
    hits = []
    for size in range(1, len(names) // m + 1):
        for a in range(len(names) - size * m + 1):
            block = names[a:a + size]
            if (size > 1 or m == len(names)) and all(block) and len(set(block)) == size and block * m == names[a:a + size * m] \
                    and not set(block) & {*names[:a], *names[a + size * m:]}:
                hits.append((a, size))
    return hits[0] if len(hits) == 1 else None


def printed_columns(rows: list[dict], lines: list[dict], width: int) -> list[list[float]]:
    """The x-range of each column, from the rows with a value in every column whose values end a printed line; else []."""
    boxes: list[list[list[float]]] = [[] for _ in range(width)]
    printed = [A._printed_words(x) for x in A._printed_lines(lines)]
    for r in rows:
        cells = [A._tokens(_text(c) or "") for c in r["reading_by_x"][:width]]
        if len(cells) != width or not all(cells):
            continue
        want = [t for c in cells for t in c]
        for words in printed:
            end = words[-len(want):]
            if [t for t, _ in end] == want:
                at = 0
                for k, c in enumerate(cells):
                    boxes[k] += [b for _, b in end[at:at + len(c)]]
                    at += len(c)
    if not all(boxes):
        return []
    out = [[min(b[0] for b in x), max(b[2] for b in x)] for x in boxes]
    return out if all(a[1] <= b[0] for a, b in zip(out, out[1:])) else []


def over_columns(head: list[list], lines: list[dict], ranges: list, rules: list = ()) -> tuple[list[list], set[tuple[int, int]], list[str]]:
    """Neighbouring group headings against where they are printed. Where the columns the reader gave them do not fit and
    exactly one other division does (every heading over the middle of its columns), that one is taken; where none does, a
    heading stays only on the columns it is printed over. Before
    that: names that repeat once per heading say it alone. ranges: the x-range of every column, or [] when not known.
    rules: the lines printed under headings; where every heading has its own, its columns are those above the line.
    Returns the header rows, the (row, column) left off, the flags."""
    head, off, flags = [list(r) for r in head], set(), []
    width = len(head[0]) if head else 0
    if len(head) < 2:
        return head, off, flags
    right = [r[1] for r in ranges]
    steps = [b - a for a, b in zip(right, right[1:])]
    tol = 0.15 * statistics.median(steps) if steps else 0
    border = [min(right[0] - max(steps), ranges[0][0]), *right[:-1]] if steps else []      # a column begins somewhere between this and its first print
    above: set[int] = set()
    for k, row in enumerate(head[:-1]):
        texts = spread(head)[k + 1:]
        below = [_key(" ".join(r[i] or "" for r in texts)) for i in range(width)]
        starts = [i for i, c in enumerate(row) if _text(c)]
        # also around a heading with no name under it: it is the name of that one column, wherever and on however many lines
        # it is printed
        alone = {i for i in starts if not below[i]}
        cuts = sorted({i for i in starts if i in above} | alone | {i + 1 for i in alone if i + 1 < width})
        for lo, end in zip([0, *cuts], [*cuts, width]):
            run = [i for i in starts if lo <= i < end]
            if not run:
                continue

            def spans(first: list[int]) -> list[tuple[int, int]]:
                return list(zip(first, [i - 1 for i in first[1:]] + [end - 1]))

            def twice(first: list[int]) -> bool:
                """A heading would have two columns of the same name, and not every heading the same columns."""
                own = [[x for x in below[a:b + 1] if x] for a, b in spans(first)]
                return any(len(set(x)) < len(x) for x in own) and (len(own) == 1 or any(x != own[0] for x in own))
            one = [i for i in run if i == lo or _key(_text(row[i])) != _key(_text(row[i - 1]))]     # printed once, read into each cell
            wrong = twice(one)
            heads = one if wrong else run
            # a heading with no name under it is the name of one column, not a group
            own_name = {i for i in run if not below[i]}
            groups = [i for i in heads if i not in own_name]
            block = repeating(["" if i in own_name else below[i] for i in range(lo, end)], len(groups)) if len(groups) > 1 else None
            first = [lo + block[0] + n * block[1] for n in range(len(groups))] if block else []
            names = " | ".join(_text(row[i]) for i in heads)
            if not wrong and (len(run) < 2 or len(run) == end - run[0] and not first):
                continue
            boxes: list[list[float]] = []
            for line in A._printed_lines(lines) if steps and width > 2 else []:   # all on one printed line, over these columns: the same words can stand over others
                words = [w for w in A._printed_words(line) if border[lo] <= (w[1][0] + w[1][2]) / 2 <= right[end - 1]]
                at, boxes = 0, []
                for i in heads:
                    hit = A._found(A._tokens(_text(row[i])), words, at)
                    if hit is None:
                        break
                    at = hit[0]
                    boxes.append(hit[1])
                if len(boxes) == len(heads):
                    break
                boxes = []

            def centred(where: list[tuple[int, int]], xs: list[list[float]]) -> bool:
                return all((border[a] + right[b]) / 2 - tol <= (x[0] + x[2]) / 2 <= (ranges[a][0] + right[b]) / 2 + tol
                           for (a, b), x in zip(where, xs))

            def alike(where: list[tuple[int, int]], xs: list[list[float]]) -> bool:
                """Every heading is printed at the same place over its columns; one column more would move their middle
                by half a step."""
                aside = [(x[0] + x[2] - ranges[a][0] - right[b]) / 2 for (a, b), x in zip(where, xs)]
                return bool(aside) and max(aside) - min(aside) <= statistics.median(steps) / 4

            def put(where: list[int]) -> None:
                cells = [row[i] for i in heads]
                for i in run:
                    row[i] = None
                for i, c in zip(where, cells):
                    row[i] = c
            read = spans(heads)
            under = [[r for r in rules if r[0] <= (x[0] + x[2]) / 2 <= r[2] and 0 <= r[1] - x[3] + 6 <= 1.5 * (x[3] - x[1])] for x in boxes]
            if boxes and all(len(u) == 1 for u in under):
                mine = [[i for i in range(lo, end) if min(ranges[i][1], u[0][2]) - max(ranges[i][0], u[0][0]) > 0.5 * (ranges[i][1] - ranges[i][0])] for u in under]
                flat = [i for m in mine for i in m]
                if all(mine) and len(set(flat)) == len(flat) and flat == sorted(flat):
                    before = spread(head)[k][lo:end]
                    put([m[0] for m in mine])
                    off |= {(k, i) for i in range(lo, end) if i not in flat}
                    if before != [None if (k, i) in off else x for i, x in enumerate(spread(head)[k])][lo:end]:
                        flags.append(f"group headings {names}: columns corrected to the lines printed under the headings")
                    continue
            blocks = [(a, a + block[1] - 1) for a in first]
            group_boxes = [x for i, x in zip(heads, boxes) if i in groups]
            if first and all(border[a] <= (x[0] + x[2]) / 2 <= right[b] for (a, b), x in zip(blocks, group_boxes)):
                # surer than the middle of a heading, which moves with the width of the columns
                bare = [i for i in range(lo, end) if i not in own_name and not any(a <= i <= b for a, b in blocks)]
                last = blocks[-1][1] + 1
                tail = [i for i in bare if i >= last]
                wider = [*blocks[:-1], (blocks[-1][0], tail[-1])] if tail == list(range(last, last + len(tail))) and tail else []
                covers = bool(wider) and alike(wider, group_boxes)      # the last heading is printed over these too
                bare = [i for i in bare if not covers or i not in tail]
                before = spread(head)[k][lo:end]
                put([first[groups.index(i)] if i in groups else i for i in heads])
                off |= {(k, i) for i in bare}
                if before != [None if i in bare else x for i, x in enumerate(spread(head)[k])][lo:end]:
                    flags.append(f"group headings {names}: columns corrected, each heading stands over the same column names")
                if bare and not alike(blocks, group_boxes):
                    flags.append(f"group headings {names}: {NOT_CERTAIN}; left off the columns whose names do not repeat")
                continue
            if boxes:
                edges = [[x[0] - ranges[a][0] for (a, _), x in zip(read, boxes)], [right[b] - x[2] for (_, b), x in zip(read, boxes)]]
                if not wrong and (centred(read, boxes) and alike(read, boxes) or any(max(e) <= tol and max(e) - min(e) <= tol for e in edges)):
                    continue             # in the middle of their columns, or all alike at the left or right edge
            # shortcut: over more than 16 columns no other division is tried; search only near each heading if such tables appear
            fits = [c for c in map(list, itertools.combinations(range(lo, end), len(heads)))
                    if c[0] in (lo, heads[0]) and centred(spans(c), boxes) and alike(spans(c), boxes)
                    and not twice(c)] if boxes and end - lo <= 16 else []
            if len(fits) == 1:
                put(fits[0])
                flags.append(f"group headings {names}: columns corrected to where they are printed")
            elif boxes and not wrong:
                off |= {(k, i) for (a, b), x in zip(read, boxes) for i in range(a, b + 1)
                        if min(x[2], right[i]) <= max(x[0], border[i])}
                flags.append(f"group headings {names}: {NOT_CERTAIN}; left off where they are not printed above")
            elif wrong:
                off |= {(k, i) for i in range(lo, end) if i not in own_name}
                flags.append(f"group headings {names}: {NOT_CERTAIN}, one would have two columns of the same name; left off")
        above |= {i for i, c in enumerate(row) if _text(c)}
    return head, off, flags


def between(labels: list[str | None], ranges: list, rows: list[dict], lines: list[dict]) -> tuple[list[int], list[str | None]] | None:
    """A heading printed in the middle of two columns stands over neither, so stage 1 makes a column of it that has no
    value. (The real columns, their names with the headings in front), or None: nothing to put right. Only when
    the other names repeat once per such heading, and each heading is printed above and within its own block."""
    empty = [k for k, x in enumerate(labels) if x and all(k >= len(r["reading_by_x"]) or r["reading_by_x"][k] is None for r in rows)]
    if len(empty) < 2 or len(ranges) != len(labels):
        return None
    real = [k for k in range(len(labels)) if k not in empty]
    block = repeating([_key(labels[k]) for k in real], len(empty))
    if not block:
        return None

    def middle(k: int) -> float | None:
        """How far down the name of this column is printed."""
        own = [w for x in A._printed_lines(lines) for w in A._printed_words(x)
               if min(w[1][2], ranges[k][1]) > max(w[1][0], ranges[k][0])]
        hit = A._found(A._tokens(labels[k]), own)
        return (hit[1][1] + hit[1][3]) / 2 if hit else None
    names = [labels[k] for k in real]
    for n, k in enumerate(empty):
        mine = range(block[0] + n * block[1], block[0] + (n + 1) * block[1])
        x, y = (ranges[k][0] + ranges[k][1]) / 2, [middle(real[i]) for i in mine]
        up = middle(k)
        if up is None or None in y or up >= min(y) or not ranges[real[mine[0]]][0] <= x <= ranges[real[mine[-1]]][1]:
            return None
        for i in mine:
            names[i] = f"{labels[k]} {names[i]}"
    return real, names


def _kind(rows: list[D.Row], k: int) -> str | None:
    """What most of a column's cells are: "%" , "number" or "words"; None if it has nothing to go by."""
    raws = [D.clean_text(r.cells[k].raw) for r in rows if r.cells[k].raw]
    kinds = ["%" if x.endswith("%") else "number" if r else "words" if any(ch.isalpha() and ch != "\u4e00" for ch in x) else None      # 4e00: a long dash, misread
             for x in raws for r in ["number" in D.parse_number(x)[0]]]
    kinds = [x for x in kinds if x]
    top = statistics.mode(kinds) if kinds else None
    return top if top and 2 * kinds.count(top) > len(kinds) else None


def agrees(a: D.TableData, t: D.TableData) -> bool:
    """t prints column names that do not tell its columns apart ("Net" twice), and each of them is a part of the name the
    same column has in a, where all names are different: the same heading, read in full only there."""
    ra, rb = a.readings[a.primary], t.readings[t.primary]
    own, full = [_key(c) for c in rb.columns], [_key(c) for c in ra.columns]
    return len(own) == len(full) > 1 and all(own) and all(full) and len(set(own)) < len(own) and len(set(full)) == len(full) \
        and all(set(x.split()) <= set(y.split()) for x, y in zip(own, full))


def carry(a: D.TableData, t: D.TableData, page: int) -> None:
    """Gives t, which prints no column names (or only parts of them, see agrees), those of a, the table just before it on the page before. Only when each
    column of t stands under the same column of a and under no other, holds the same kind of values, and unit and
    heading of the row names do not differ. The rows stay apart. page: the page a is on."""
    ra, rb = a.readings[a.primary], t.readings[t.primary]
    same = agrees(a, t)
    if any(rb.columns) and not same or not all(ra.columns) or not (ra.headers_complete or a.names_from) \
            or len({_key(c) for c in ra.columns}) < len(ra.columns) or t.unit and a.unit and t.unit != a.unit or not same and rb.label_header and _key(rb.label_header) != _key(ra.label_header):
        return
    source = a.names_from or page
    for r in t.readings.values():
        if any(r.columns) and not (same and r is rb) or not r.column_x or not ra.column_x or len(r.columns) != len(ra.columns):
            continue
        under = [[k for k, y in enumerate(ra.column_x) if min(x[1], y[1]) > max(x[0], y[0])] for x in r.column_x]
        kinds = [(_kind(ra.rows, k), _kind(r.rows, k)) for k in range(len(r.columns))]
        if under != [[k] for k in range(len(r.columns))] and not same or any(x and y and x != y for x, y in kinds):
            continue
        r.columns = list(ra.columns)                 # not the heading of the row names: it can be the name of the first group
        # headers_complete stays as it is: these names were not read here
        r.flags.append(f"column names carried over from page {source}: " + ("read only in part here" if same else "none are printed here"))
        if same:                                     # what was not certain is settled
            r.flags = [f for f in r.flags if NOT_CERTAIN not in f and not f.startswith("several columns are named")]
            t.flags = [f for f in t.flags if NOT_CERTAIN not in f]
        if r is rb:
            t.names_from = source
            if t.unit is None and a.unit:
                t.unit, t.unit_raw, t.unit_source = a.unit, a.unit_raw, f"carried over from page {source}"
