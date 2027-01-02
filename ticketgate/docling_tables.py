"""Tables on pages with real text, read by standard Docling in its own venv.

The worker (scripts/docling_worker.py) parses the PDF in a separate process with a deadline, offline.
Licence: MIT (docling); models: CDLA-Permissive-2.0 / Apache-2.0 per their model cards.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections import Counter

from ticketgate import docmodel as D
from ticketgate.db import PROJECT_ROOT
from ticketgate.group_heads import repeating

DEFAULT_PYTHON = os.path.join(PROJECT_ROOT, "work", ".venv-docling", "Scripts", "python.exe")
DEFAULT_MODEL_DIR = os.path.join(PROJECT_ROOT, "work", "models", "docling")
WORKER_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "docling_worker.py")
_LAYOUT = "docling-project--docling-layout-heron/"
_TABLES = "docling-project--docling-models/model_artifacts/tableformer/accurate/"
MODEL_FILES = {   # sha256 of every file the worker loads
    _LAYOUT + "config.json": "fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d",
    _LAYOUT + "model.safetensors": "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c",
    _LAYOUT + "preprocessor_config.json": "cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1",
    _TABLES + "tableformer_accurate.safetensors": "2a7d6c924b3cd12fb99a09280ca9c33a89c5d60b93253617d2e088c1a40374d9",
    _TABLES + "tm_config.json": "984e122ceb8ccf84d84c9d2882f6f2302a44b4f1e577babd6289892c36f3cffd",
}


class DoclingError(RuntimeError):
    pass


def read_tables(pdf: bytes, n_pages: int, *, python: str = DEFAULT_PYTHON, script: str = WORKER_SCRIPT,
                model_dir: str = DEFAULT_MODEL_DIR, timeout_s: float | None = None,
                again_pages: list[int] | tuple = ()) -> tuple[str, dict[int, list[dict]]]:
    """(reader name, {page: tables}). Raises DoclingError on anything but a complete read.
    again_pages: only these pages, each table once per view of the worker (its "view")."""
    if not os.path.isfile(python):
        raise DoclingError(f"worker python not found: {python}")
    limit = timeout_s if timeout_s is not None else 120 + (20 * len(again_pages) if again_pages else 2 * n_pages)
    again = ["--again-pages", ",".join(map(str, again_pages))] if again_pages else []
    env = dict(os.environ, PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    with tempfile.TemporaryDirectory(prefix="docling-xchg-", ignore_cleanup_errors=True) as d:
        src, out = os.path.join(d, "in.pdf"), os.path.join(d, "tables.json")
        with open(src, "wb") as fh:
            fh.write(pdf)
        for _ in range(2):               # a crash (a full GPU) gets one more try; a timeout does not, it would double the wait
            try:
                proc = subprocess.run([python, "-I", script, "--pdf", src, "--out", out, "--model-dir", model_dir,
                                       "--expect", json.dumps(MODEL_FILES, sort_keys=True), *again], env=env, timeout=limit,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                      text=True, encoding="utf-8", errors="replace")
            except subprocess.TimeoutExpired:
                raise DoclingError(f"no result within {limit:g}s") from None
            if proc.returncode == 0:
                break
        if proc.returncode != 0 or not os.path.isfile(out):
            last = (proc.stderr or "").strip().splitlines()[-1:] or ["no message"]
            raise DoclingError(f"worker exit code {proc.returncode}: {last[0][:300]}")
        with open(out, encoding="utf-8") as fh:
            got = json.load(fh)
    return f"docling {got['version']}", {int(p): ts for p, ts in got["tables"].items()}


def with_again(tables: dict[int, list[dict]], again: dict[int, list[dict]]) -> dict[int, list[dict]]:
    """Each table of the pages read again gets the other readings of the same place on the page as "again"."""
    def same_place(a: dict, b: dict) -> bool:
        return all(abs(x - y) <= 3 for x, y in zip(a["bbox"], b["bbox"]))
    return {**tables, **{p: [{**t, "again": [{**x, "bbox": t["bbox"], "caption": t["caption"]} for x in others if same_place(x, t)]}
                             for t in tables[p]] for p, others in again.items() if p in tables}}


# ---------------------------------------------------------------------------
# Docling's cells -> a reading of the document model
# ---------------------------------------------------------------------------

def _is_number(text: str) -> bool:
    return "number" in D.parse_number(text)[0] and not D.is_period_label(text)


def _core(token: str) -> str:
    return re.sub(r"^\D+|\D+$", "", token)


_CURRENCY_UNIT = re.compile(r"[£$€]\s?['’]?000s?")


def _glued(text: str) -> bool:
    """Two printed cells read as one ('8,892 6,836', '6,752 -', "£'000 2,724"). A range ('£0 - £25') is one cell."""
    if any(ch.isalpha() for ch in text) or "number" in D.parse_number(text)[0] or D.is_number_list(text):
        return False
    text = re.sub(r"(?<=\d) \([-–+]?[\d.]+%\)$", "", text)           # '156,734 (-62%)': a value and its change
    toks = re.sub(r"([£$€]) |(\S) (?=%)", r"\1\2", text).split()
    kinds = ["-" if D.parse_number(t)[0] == ["dash_empty"] else
             "n" if _CURRENCY_UNIT.fullmatch(t) or "number" in D.parse_number(t)[0] else "" for t in toks]
    return sum(k != "" for k in kinds) >= 2 and kinds != ["n", "-", "n"]


def _verified(text: str, page_cores: set[str]) -> bool:
    """Every number of a cell must be printed on the page as it stands. Cells with words in them are not
    values and are not checked."""
    if any(ch.isalpha() for ch in text):
        return True
    return all(c in page_cores for c in map(_core, text.split()) if c)


_SPACED = re.compile(r"\d \d{3}(?!\d)")


def _plain(text: str) -> str:
    """For comparing Docling's text with the page's: Docling writes curly quotes straight and keeps control characters."""
    return "".join(ch for ch in D.clean_text(text.translate({0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"'}))
                   if ch.isprintable())


def _printed_together(text: str, lines: list[list[str]]) -> bool:
    """The words of a cell stand next to each other on one printed line."""
    want = [_plain(t) for t in text.split()]
    return any(want == ln[i:i + len(want)] for ln in lines for i in range(len(ln)))


def _line_label(line: list[str], dates: bool = False) -> tuple[str, list[str]]:
    """(words before the first value, the values) of a printed line. dates: the day and year beside a month belong to
    the words: 'Balance at 31 March 2031', and 'March 2031' at the end of a wrapped name has no value."""
    def month(i: int) -> bool:
        return 0 <= i < len(line) and re.match(rf"(?:{_MONTHS})[a-z]*$", line[i], re.I) is not None

    def in_date(i: int, t: str) -> bool:
        return D.is_period_label(t) and month(i - 1) or bool(re.match(r"\d{1,2}(?:st|nd|rd|th)?$", t)) and month(i + 1)
    i = next((i for i, t in enumerate(line) if (t == "-" or "number" in D.parse_number(t)[0]) and not (dates and in_date(i, t))),
             len(line))
    return " ".join(line[:i]), line[i:]


def _on_its_line(label: str, texts: list[str], lines: list[list[str]]) -> bool:
    """The values of a row are printed on one line, that line's label is part of the row's label, and the rest
    of the row's label is not the label of another line with values."""
    label = _plain(label)
    values = Counter(_plain(t) for x in texts for t in x.split() if any(ch.isdigit() for ch in t))
    if not values:
        return True
    for line in lines:
        own, _ = _line_label(line)
        if values - Counter(line) or f" {own} " not in f" {label} " and own:
            continue
        rest = f" {label} ".replace(f" {own} ", "  ", 1) if own else f" {label} "
        others = (_line_label(o, dates=True) for o in lines if o is not line)
        if not any(vals and any(ch.isalpha() for ch in lab) and f" {lab} " in rest for lab, vals in others):
            return True
    return False


def is_merged_row(row: D.Row) -> bool:
    return any(f.startswith("merged_row") for f in row.flags)


def has_merged_rows(reading: D.Reading) -> bool:
    return any(is_merged_row(r) for r in reading.rows)


def _title_rows(table: dict) -> int:
    """Rows of a title bar ('Note 9' | 'Leases') above the first row Docling marked as column names. A marked row
    with numbers in it holds values, not names; then nothing above it is a title bar."""
    first = min((c["r0"] for c in table["cells"] if c["header"]), default=0)
    texts = [(c, D.clean_text(c["text"])) for c in table["cells"] if D.clean_text(c["text"])]
    if any(_is_number(t) for c, t in texts if c["r0"] <= first):
        return 0
    for r in range(first):
        filled = [c for c, _ in texts if c["r0"] == r]
        if len(filled) > 1 and not any(c["c0"] <= 1 and c["c1"] == table["n_cols"] > 2 for c in filled):
            return 0
    return first


def _header_rows(grid: list[list[str]], marked: list[bool]) -> int:
    """Rows at the top that belong to the header: the ones Docling marked, then rows of units or periods only.
    Without a marked row: rows of column names over columns of numbers."""
    n = next((i for i, m in enumerate(marked) if not m), len(marked))

    def period_or_unit(t: str) -> bool:
        if D.is_period_label(t):
            return True
        unit, raw = D.find_unit([t])
        rest = " ".join(t.replace(raw or "", " ").split())       # '£000 6,452': the unit and the first value read together
        value = any(ch.isdigit() for ch in rest) and not any(ch.isalpha() for ch in rest) and not D.is_period_label(rest)
        return unit is not None and not _is_number(t) and not value

    def is_header(row: list[str]) -> bool:
        filled = [t for t in row[1:] if t]
        if not filled or any(_is_number(t) for t in filled):
            return False
        if all(period_or_unit(t) for t in filled):
            return True
        return not any(marked) and len(row) > 2 and 2 * len(filled) >= len(row) - 1

    k = n
    while k < len(grid) and is_header(grid[k]):
        k += 1
    return k if any(_is_number(t) for row in grid[k:] for t in row) else n


_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_PERIOD_WORD = re.compile(rf"(?:(?:{_MONTHS})[a-z]*|\d{{1,2}}(?:st|nd|rd|th)?|as|at|to|the|for|year|years|period|"
                          r"ended|ending|\(?restated\)?)$", re.I)
_REFERENCE = re.compile(r"\b(?:notes?|ref(?:erence)?s?)$", re.I)


def _year(text: str) -> str:
    return next((t for t in (x.strip("()") for x in D.clean_text(text).split()) if D.is_period_label(t)), "")


def _same_colour(a: tuple | None, b: tuple | None) -> bool:
    return a is b or (a is not None and b is not None and all(abs(x - y) <= 4 for x, y in zip(a, b)))


def period_columns(table: dict, n_head: int, value_cols: list[int], words: list,
                   fills: list[tuple]) -> tuple[dict[int, str], list[str], list[int]] | None:
    """Which columns each period heading ('2031', 'Year to 31 March 2031') printed above other column names covers.

    words: the page's words inside the table (text, x0, x1, top, bottom, size); fills: (x0, top, x1, bottom, colour)
    in paint order. Returns ({column: heading}, all headings, columns left unclear) or None without such a heading.
    Every way to share the columns out among the headings is tried. One that gives a heading two columns of the
    same name, or that the shading contradicts, is dropped. Unless exactly one is left, the columns are unclear."""
    cells = [c for c in table["cells"] if "box" in c and c["box"] and c["text"].strip()]
    body = [c for c in cells if c["r0"] >= n_head and c["c1"] - c["c0"] == 1]
    numbers = [c for c in body if _is_number(D.clean_text(c["text"])) or not any(ch.isalpha() for ch in c["text"])]
    if not numbers:
        return None
    end = min(c["box"][1] for c in body)
    span: dict[int, tuple[float, float]] = {}
    for k in value_cols:
        own = [c["box"] for c in numbers if c["c0"] == k]
        if own or not any(c["c0"] == k for c in body):       # not a column of words
            own += [c["box"] for c in cells if c["r0"] < n_head and c["c0"] == k and c["c1"] == k + 1]
            if own:
                span[k] = (min(b[0] for b in own), max(b[2] for b in own))
    # header words -> pieces of a printed line
    pieces: list[list] = []
    for w in sorted((w for w in words if (w.top + w.bottom) / 2 < end), key=lambda w: (round(w.top + w.bottom), w.x0)):
        last = pieces[-1][-1] if pieces else None
        if last and abs(w.top + w.bottom - last.top - last.bottom) <= 0.8 * w.size and 0 <= w.x0 - last.x1 <= w.size:
            pieces[-1].append(w)
        else:
            pieces.append([w])

    def heading(ws: list) -> bool:
        ts = D.clean_text(" ".join(w.text for w in ws)).split()
        years = [t for t in ts if D.is_period_label(t.strip("()"))]
        return len(years) == 1 and all(t in years or _PERIOD_WORD.match(t) for t in ts)

    def kind(ws: list) -> tuple[bool, str]:
        ts = " ".join(w.text for w in ws)
        return bool(re.search(rf"\b(?:{_MONTHS})", ts, re.I)), re.sub(r"\d", "0", _year(ts))

    heads = [ws for ws in pieces if heading(ws)]
    if not heads:
        return None
    # '1994' in the name '1994 Section' under '31 March 2031' is no heading: another kind of date
    top = heads[0]
    heads = [ws for ws in heads if kind(ws) == kind(top)]
    level = [ws for ws in heads if abs(ws[0].top - top[0].top) <= 0.5 * top[0].size]
    years = {_year(" ".join(w.text for w in ws)) for ws in heads}
    others = [t for ws in pieces if ws not in heads for t in [D.clean_text(w.text) for w in ws] if D.is_period_label(t)]
    # dates at several heights, or more years of the same kind, are parts of the columns' own names
    if 1 < len(level) < len(heads) or any(t in years or (False, re.sub(r"\d", "0", t)) == kind(top) for t in others):
        return None
    heads.sort(key=lambda ws: ws[0].x0)
    # the rest of a date set on two lines ('2030-31' over '(restated)') is no column name
    named = [w for ws in pieces if ws not in heads and not all(_PERIOD_WORD.match(D.clean_text(w.text)) for w in ws)
             for w in ws]

    def below(k: int, y: float) -> list[str] | None:
        """The column's own name under the heading's line; None when its name starts on that line or above."""
        x0, x1 = span[k]
        own = [w for w in named if x0 - 1 <= (w.x0 + w.x1) / 2 <= x1 + 1]
        if any((w.top + w.bottom) / 2 <= y for w in own):
            return None
        return [w.text for w in own]

    ys = [max(w.bottom for w in ws) for ws in heads]
    names: dict[int, str] = {}
    printed: dict[int, str] = {}         # also a name that is only a unit
    for k in span:
        own = below(k, max(ys))
        name = D.clean_text(" ".join(own)) if own else ""
        if own and not _REFERENCE.search(name):
            printed[k] = name.lower()
        if k in printed and any(D.find_unit([t])[0] is None and any(ch.isalpha() for ch in t)
                                                       for t in own):
            names[k] = name.lower()
    everything = sorted(printed, key=lambda k: span[k][0])
    blocks = repeating([printed[k] for k in everything], len(heads)) if len(heads) > 1 else None
    if blocks and blocks == (0, len(everything) // len(heads)):
        names = printed                  # 'Number | %' under each heading: here the unit tells the columns apart
    cols = sorted(names, key=lambda k: span[k][0])
    mids = [(ws[0].x0 + ws[-1].x1) / 2 for ws in heads]
    texts = [D.clean_text(" ".join(w.text for w in ws)) for ws in heads]
    if len(cols) < 2 or len(cols) < len(heads):
        return None
    # a date outside the value columns (over the row labels, say) belongs to the whole table
    left, right = min(span[k][0] for k in cols), max(span[k][1] for k in cols)
    if any(not left - 1 <= m <= right + 1 for m in mids):
        return None

    def colour(x: float, y: float) -> tuple | None:
        top = next((f[4] for f in reversed(fills) if f[0] <= x <= f[2] and f[1] <= y <= f[3]), None)
        return None if top and min(top) >= 250 else top      # white is the page itself

    y = [(ws[0].top + ws[0].bottom) / 2 for ws in heads]
    head_colour = [colour(m, v) for m, v in zip(mids, y)]
    centre = {k: (span[k][0] + span[k][1]) / 2 for k in cols}

    def shares(i: int, start: int):
        """Ways to give heads[i:] the columns from start on, each heading over its own columns."""
        if i == len(heads):
            if start == len(cols):
                yield []
            return
        for stop in range(start + 1, len(cols) + 1):
            if span[cols[start]][0] - 1 <= mids[i] <= span[cols[stop - 1]][1] + 1:
                for rest in shares(i + 1, stop):
                    yield [cols[start:stop], *rest]

    ways = list(shares(0, 0))
    distinct = [w for w in ways if all(len({names[k] for k in g}) == len(g) for g in w)]
    ways = distinct or ways
    if len(heads) == 1:
        ways = [w for w in ways if head_colour[0] is not None
                and all(_same_colour(colour(centre[k], y[0]), head_colour[0]) for k in cols)]
    elif any(not _same_colour(a, b) for a, b in zip(head_colour, head_colour[1:])):
        shaded = [w for w in ways if all(_same_colour(colour(centre[k], y[i]), head_colour[i])
                                         for i, g in enumerate(w) for k in g)]
        ways = shaded or (ways if len(ways) > 1 else [])
    if len(ways) != 1:
        return {}, texts, cols
    groups, bare = ways[0], []
    blocks = repeating([names[k] for k in cols], len(heads)) if len(heads) > 1 else None
    if blocks and blocks[0] == 0 and blocks[1] * len(heads) < len(cols) and len(set(head_colour)) == 1:
        # a last column whose name does not repeat ('Change') is the last heading's only if that heading is printed further
        # to the right over its columns than the others are over theirs
        same = [cols[i * blocks[1]:(i + 1) * blocks[1]] for i in range(len(heads))]
        aside = [m - (span[g[0]][0] + span[g[-1]][1]) / 2 for m, g in zip(mids, same)]
        step = min(b - a for a, b in zip((centre[k] for k in cols), (centre[k] for k in cols[1:])))
        if max(aside) - min(aside) <= step / 4:      # one more column would move the middle by half a step
            groups, bare = same, cols[blocks[1] * len(heads):]
    # a column between two of one heading's columns is that heading's too, whatever its own name or values
    return {**{k: texts[i] for i, g in enumerate(groups) for k in value_cols if g[0] <= k <= g[-1]}, **{k: "" for k in bare}}, texts, []


def heading_problems(table: dict, n_head: int, names: dict[int, str | None], words: list,
                     fills: list[tuple], rules: list[tuple]) -> list[str]:
    """Where the column names ({column: name}) do not agree with the page. Nothing is changed.

    1. a data value inside a name; 2. one name for several columns; 3. a word of a name printed over another column;
    4. a heading whose shading or line covers other columns than the ones named after it.
    rules: (x0, x1, y) of the horizontal lines."""
    cells = [c for c in table["cells"] if "box" in c and c["box"] and c["text"].strip()]
    body = [c for c in cells if c["r0"] >= n_head and c["c1"] - c["c0"] == 1]
    if not body or not n_head:
        return []
    out = []
    for k, name in names.items():
        if name and re.search(r"(?<![\d£$€,.])\(?\d{1,3}(?:,\d{3})+\)?(?![\d,])", name):
            out.append(f"a value inside the column name '{name}'")
    plain = [_plain(name).lower() for name in names.values() if name]
    out += [f"several columns are named '{name}'" for name in dict.fromkeys(plain) if plain.count(name) > 1]
    end = min(c["box"][1] for c in body)
    span = {}
    for k in range(table["n_cols"]):
        own = [c["box"] for c in body if c["c0"] == k]
        if own:
            span[k] = (min(b[0] for b in own), max(b[2] for b in own))
    cols = [k for k in names if k in span]
    if len(cols) < 2:
        return out
    size = max(w.size for w in words) if words else 0
    heads = sorted((w for w in words if (w.top + w.bottom) / 2 < end), key=lambda w: (round(w.top + w.bottom), w.x0))
    pieces: list[list] = []
    for w in heads:
        last = pieces[-1][-1] if pieces else None
        if last and abs(w.top + w.bottom - last.top - last.bottom) <= 0.8 * w.size and 0 <= w.x0 - last.x1 <= w.size:
            pieces[-1].append(w)
        else:
            pieces.append([w])

    if 2 * sum(len("".join(w.text for w in ws)) <= 2 for ws in pieces) > len(pieces):
        return out                   # names printed sideways come letter by letter

    def has(k: int, text: str) -> bool:
        plain = [" ".join(re.sub(r"[-\u2010\u2011]", " ", _plain(x)).lower().split()) for x in (text, names[k] or "")]
        return f" {plain[0]} " in f" {plain[1]} "

    def under(x: float) -> int | None:
        return next((k for k in cols if span[k][0] - 1 <= x <= span[k][1] + 1), None)

    def colour(x: float, y: float) -> tuple | None:
        top = next((f[4] for f in reversed(fills) if f[0] <= x <= f[2] and f[1] <= y <= f[3]), None)
        return None if top and min(top) >= 250 else top

    centre = {k: (span[k][0] + span[k][1]) / 2 for k in cols}
    for ws in pieces:
        text = _plain(" ".join(w.text for w in ws))
        if not any(ch.isalnum() for ch in text) or D.find_unit([text])[0] or _is_number(text):
            continue
        x0, x1, y = ws[0].x0, ws[-1].x1, (ws[0].top + ws[0].bottom) / 2
        lower = [w for w in heads if w.top >= ws[0].bottom - 1]
        inside = [w for w in heads if w.x0 < x1 and w.x1 > x0 and w not in ws]
        k = under((x0 + x1) / 2)
        named = [c for c in cols if has(c, text)]
        if k is not None and span[k][0] - 1 <= x0 and x1 <= span[k][1] + 1 and k not in named:
            out.append(f"'{text}' is printed over the column '{names[k]}' but is not in its name")
            continue
        if any(w.bottom <= ws[0].top + 1 or w.top - ws[0].bottom <= 0.15 * size for w in inside):
            continue                 # a line of a wrapped name
        # a group heading: other names are printed below it
        if not named or not any(under((w.x0 + w.x1) / 2) is not None and any(ch.isalpha() for ch in w.text) for w in lower):
            continue
        here = colour((x0 + x1) / 2, y)
        level = {c: colour(centre[c], y) for c in cols}
        covered = None
        if here is not None and any(not _same_colour(v, here) for v in level.values()):
            others = [v for v in pieces if v is not ws and abs(v[0].top - ws[0].top) <= 0.5 * size
                      and _same_colour(colour((v[0].x0 + v[-1].x1) / 2, y), here)]
            if not others:
                covered = [c for c in cols if _same_colour(level[c], here)]
        if covered is None:
            line = [r for r in rules if 0 <= r[2] - ws[-1].bottom <= size and r[0] - 1 <= x0 and x1 <= r[1] + 1]
            if line:
                r0 = min(line, key=lambda r: r[1] - r[0])
                on = [c for c in cols if r0[0] <= centre[c] <= r0[1]]
                covered = on if 1 < len(on) < len(cols) else None
        if not covered or len(covered) < 2:
            continue
        # columns that print the same words themselves are not this heading's
        printed = {under((w.x0 + w.x1) / 2) for w in heads if w not in ws and _plain(w.text) == _plain(ws[0].text)}
        missing = [c for c in covered if c not in named and not _REFERENCE.search(names[c] or "")]
        extra = [c for c in named if c not in covered and c not in printed]
        for what, which in (("does not name", missing), ("wrongly names", extra)):
            if which:
                out.append(f"'{text}' {what} " + ", ".join(f"'{names[c]}'" for c in which))
    return list(dict.fromkeys(out))


def _with_period(name: str | None, period: str, headings: list[str]) -> str:
    """The column's name with this heading in front and the other headings taken out."""
    if name and [h for h in set(headings) if f" {h} " in f" {name} "] == [period]:
        return name
    rest = f" {name or ''} "
    for h in sorted(set(headings), key=len, reverse=True):
        rest = rest.replace(f" {h} ", " ")
    return D.clean_text(f"{period} {rest}")


def _grid_and_header(table: dict, n_title: int) -> tuple[list[list[str]], int, list[str | None]]:
    """The cells as rows of text, the number of heading rows at the top, and the name of every column."""
    n_rows, n_cols = table["n_rows"], table["n_cols"]
    grid = [[""] * n_cols for _ in range(n_rows)]
    names: list[list[tuple[int, str]]] = [[] for _ in range(n_cols)]
    marked = [r < n_title for r in range(n_rows)]
    for c in table["cells"]:
        text = D.clean_text(c["text"])
        grid[c["r0"]][c["c0"]] = text
        for r in range(c["r0"], c["r1"]):
            marked[r] = marked[r] or c["header"]
        # a merged header cell names every column under it; one across the whole table is a title, no column's name
        for k in range(c["c0"], c["c0"] + 1 if c["c1"] - c["c0"] == n_cols > 2 else c["c1"]):
            names[k].append((c["r0"], text))
    n_head = _header_rows(grid, marked)
    header: list[str | None] = []
    for col in names:
        parts: list[str] = []
        for r, t in sorted(col):
            if r < n_head and t and t not in parts:
                parts.append(t)
        header.append(" ".join(parts) or None)
    return grid, n_head, header


_AMOUNT_IN_NAME = re.compile(r"(?<![\d,.])\(?\d{1,3}(?:,\d{3})+\)?(?![\d,])")


def split_names_after_values(table: dict, n_title: int, words: list | None) -> tuple[dict, int | None]:
    """A table printed with its row names between the columns of two periods is sometimes read with the last column
    before the names joined to them ('924 Total costs'). (The table with that column on its own, its index).
    Only when the names are not the first column, their column has a heading with a year or a unit ('Property types' over
    '4 bedrooms' is a heading of names), and most of the names in rows
    with values start with a value; '2031 bonds' and names in the first column are never split."""
    grid, n_head, header = _grid_and_header(table, n_title)
    body = [row for row in grid[n_head:] if any(row)]
    n_cols = table["n_cols"]

    def words_in(t: str) -> bool:
        return any(ch.isalpha() for ch in t)
    k = next((k for k in range(n_cols) if 2 * sum(words_in(row[k]) for row in body) > sum(bool(row[k]) for row in body)), None)

    def parts(t: str) -> tuple[str, str]:
        first, _, rest = t.partition(" ")
        kinds = D.parse_number(first)[0]
        return (first, rest) if words_in(rest) and (_is_number(first) or kinds == ["dash_empty"]) else ("", t)
    if not k or not re.search(r"\b(?:19|20)\d\d\b|[£$€¥₹%]", header[k] or ""):
        return table, None
    named = [row for row in body if words_in(row[k]) and all(row[:k])]
    if len(named) < 2 or 3 * sum(bool(parts(row[k])[0]) for row in named) < 2 * len(named):
        return table, None
    cells = []
    for c in table["cells"]:
        if c["c0"] > k:
            cells.append({**c, "c0": c["c0"] + 1, "c1": c["c1"] + 1})
        elif c["c0"] < k or c["r0"] < n_head:
            cells.append({**c, "c1": c["c1"] + 1} if c["c1"] > k + 1 else c)
        else:
            value, name = parts(D.clean_text(c["text"]))
            box = c["box"] if "box" in c else None
            at = next((w for w in words or [] if box and D.clean_text(w.text) == value and box[1] <= (w.top + w.bottom) / 2 <= box[3]
                       and box[0] - 1 <= w.x0 <= box[2]), None)
            if value:
                cells.append({**c, "text": value, "box": [at.x0, box[1], at.x1, box[3]] if at else None})
            cells.append({**c, "c0": k + 1, "c1": c["c1"] + 1, "text": name,
                          "box": [at.x1, *box[1:]] if at else box if not value else None})
    return {**table, "n_cols": n_cols + 1, "cells": cells}, k


def _heading_again(name: str | None, t: str) -> bool:
    """The cell prints a heading of its own column (its name or a part of it, more than a unit)."""
    without_unit = t.replace(D.find_unit([t])[1] or "", "")
    return (any(ch.isalnum() for ch in without_unit) and not _is_number(t)
            and f" {t.lower()} " in f" {(name or '').lower()} ")


def whole_names(table: dict, rules: list[tuple]) -> dict:
    """A name beside several rows, in a cell of its own: the table reader gives it to the row in its middle, or cuts a
    wrapped name over the rows. Where lines are drawn between the rows of the other columns and not across the first
    column, the rows between two lines across it have the one name that is printed there. The cell gets all these
    rows and is marked "whole". Without such lines nothing is changed."""
    cells = [c for c in table["cells"] if "box" in c and c["box"] and c["text"].strip()]
    names = [c for c in cells if c["c0"] == 0 and c["c1"] == 1]
    rest = [c for c in cells if c["c0"] > 0]
    if not names or not rest:
        return table
    x0, y0, x1, y1 = table["bbox"]
    left = min(c["box"][0] for c in names)
    inside = sorted((r for r in rules if y0 - 4 <= r[2] <= y1 + 4 and r[1] > x0 and r[0] < x1), key=lambda r: r[2])
    levels: list[list[tuple]] = []
    for r in inside:
        if levels and r[2] - levels[-1][0][2] <= 2:
            levels[-1].append(r)
        else:
            levels.append([r])

    def over(level: list[tuple], x: float) -> bool:
        return any(r[0] - 1 <= x <= r[1] + 1 for r in level)
    starts = {k: min(c["box"][0] for c in rest if c["c0"] == k) for k in {c["c0"] for c in rest}}
    across = [n for n, lv in enumerate(levels) if over(lv, left)]
    changed, out = False, list(table["cells"])
    for a, b in zip(across, across[1:]):
        inner = levels[a + 1:b]
        # a line under the numbers only (above a total) is not a line between rows
        if not inner or not all(over(lv, x) for lv in inner for x in starts.values()):
            continue
        top, end = levels[a][0][2], levels[b][0][2]
        ys = {r: [c for c in rest if c["r0"] == r and top < (c["box"][1] + c["box"][3]) / 2 < end] for r in range(table["n_rows"])}
        rows = [r for r in ys if ys[r]]
        own = [c for c in names if top < (c["box"][1] + c["box"][3]) / 2 < end]
        cuts = [lv[0][2] for lv in inner]
        bands = [sum(y < min((c["box"][1] + c["box"][3]) / 2 for c in ys[r]) for y in cuts) for r in rows]
        if not own or bands != list(range(len(rows))) or len(rows) != len(cuts) + 1 or rows != list(range(rows[0], rows[-1] + 1)) \
                or any(c["r0"] < rows[0] or c["r1"] > rows[-1] + 1 or c["header"] for c in own):
            continue
        own.sort(key=lambda c: c["box"][1])
        if len(own) == 1 and (own[0]["r0"], own[0]["r1"]) == (rows[0], rows[-1] + 1):
            continue                     # the reader saw the merged cell itself
        boxes = [c["box"] for c in own]
        out = [c for c in out if not any(c is o for o in own)]
        out.append({**own[0], "r0": rows[0], "r1": rows[-1] + 1, "text": " ".join(c["text"].strip() for c in own), "whole": True,
                    "box": [min(q[0] for q in boxes), min(q[1] for q in boxes), max(q[2] for q in boxes), max(q[3] for q in boxes)]})
        changed = True
    return {**table, "cells": sorted(out, key=lambda c: (c["r0"], c["c0"]))} if changed else table


def split_repeated(table: dict) -> list[dict]:
    """A table whose headings are printed again lower down is two tables read as one ('2024 | Stock | Loans' above
    '2023 | Stock | Loans'): each with its own headings. Only where the lower one prints a name of its own, beside
    its headings or on the row above them; else the table stays whole, and to_reading warns."""
    n_title, n_cols = _title_rows(table), table["n_cols"]
    grid, n_head, header = _grid_and_header({**table, "cells": [c for c in table["cells"] if c["r0"] >= n_title]}, n_title)

    def repeats(row: list[str]) -> bool:
        filled = [k for k in range(1, n_cols) if row[k]]
        again = sum(_heading_again(header[k], row[k]) for k in filled)
        return again >= 2 and 2 * again >= len(filled) and not any(_is_number(row[k]) for k in filled)

    for r in range(n_head + 1, len(grid) - 1):
        if not repeats(grid[r]):
            continue
        start = r if grid[r][0] else r - 1
        if not grid[start][0] or start < r and any(grid[start][1:]):
            continue
        low = [c for c in table["cells"] if c["r0"] >= start]
        up = [c for c in table["cells"] if c["r1"] <= start]
        tops = [c["box"][1] for c in low if "box" in c and c["box"]]
        ends = [c["box"][3] for c in up if "box" in c and c["box"]]
        if len(up) + len(low) != len(table["cells"]) or not tops or not ends or start <= n_head:
            continue
        last = r
        while last + 1 < len(grid) and repeats(grid[last + 1]):
            last += 1                # headings over two rows
        x0, y0, x1, y1 = table["bbox"]
        cut = (max(ends) + min(tops)) / 2
        lower = {**table, "caption": None, "bbox": [x0, cut, x1, y1], "n_rows": table["n_rows"] - start,
                 "cells": [{**c, "r0": c["r0"] - start, "r1": c["r1"] - start, "header": c["header"] or r <= c["r0"] <= last}
                           for c in low]}
        return [{**table, "bbox": [x0, y0, x1, cut], "n_rows": start, "cells": up}, *split_repeated(lower)]
    return [table]


def _is_value(text: str) -> bool:
    return D.parse_number(text)[0] == ["dash_empty"] or _is_number(text) and not _CURRENCY_UNIT.fullmatch(text)


# shortcut: longer runs of wrong rows are only repaired in parts; raise it if such a table is found
_MAX_REBUILT = 12


def _from_their_lines(body: list[list[str]], label_cols: list[int], value_cols: list[int],
                      printed: list[list[str]]) -> list[list[str]]:
    """Neighbouring rows are read again from neighbouring printed lines when both hold exactly the same names and the
    same values and every line has one value per column. Rows under a second set of headings are left as they are:
    their columns may have other names."""
    n = len(value_cols)
    lines = [(ln[:-n], ln[-n:]) if len(ln) >= n and all(map(_is_value, ln[-n:])) else None for ln in printed]
    rows = [([t for k in label_cols for t in _plain(row[k]).split()], [t for k in value_cols for t in _plain(row[k]).split()])
            for row in body]

    def content(run: list) -> tuple:
        return tuple(tuple(sorted(t for part in run for t in part[i])) for i in (0, 1))
    spans: dict[tuple, list | None] = {}
    for a in range(len(lines)):
        for b in range(a + 1, min(a + 2 * _MAX_REBUILT, len(lines)) + 1):
            if lines[b - 1] is None:
                break
            key = content(lines[a:b])
            spans[key] = lines[a:b] if key not in spans or spans[key] == lines[a:b] else None      # not clear which
    seen, end = False, len(rows)
    for r, (_, values) in enumerate(rows):
        if any(map(_is_value, values)):
            seen = True
        elif seen and sum(bool(body[r][k]) for k in value_cols) >= 2:
            end = r
            break
    out: dict[int, tuple[int, list]] = {}
    free = set(range(end))
    for size in range(min(_MAX_REBUILT, end), 0, -1):
        for a in range(end - size + 1):
            key = content(rows[a:a + size])
            if free.issuperset(range(a, a + size)) and key in spans and spans[key]:
                out[a] = size, spans[key]
                free -= set(range(a, a + size))
    new, r = [], 0
    while r < len(body):
        size, found = out[r] if r in out else (1, None)
        if found is None:
            new.append(body[r])
        for label, values in found or []:
            row = [""] * len(body[r])
            row[label_cols[0]] = " ".join(label)
            for k, t in zip(value_cols, values):
                row[k] = t
            new.append(row)
        r += size
    return new


def to_reading(table: dict, page_words: set[str], reader: str, lines: list[list[str]] | None = None,
               words: list | None = None, fills: list[tuple] | None = None,
               rules: list[tuple] | None = None, rebuild: bool = False) -> D.Reading:
    """lines: the words of each printed line inside the table's box. Two values in one cell that are not next to
    each other on a line are two rows read as one; then every row of the table is held to its printed line.
    words, fills: see period_columns. rebuild: see _from_their_lines."""
    n_cols = table["n_cols"]
    n_title = _title_rows(table)
    bar = [c for c in table["cells"] if c["r0"] < n_title]
    if bar:
        # the title bar goes to the label header; the heading rules below must not take its words for column names
        table = {**table, "cells": [c for c in table["cells"] if c["r0"] >= n_title]}
        edge = max((c["box"][3] for c in bar if "box" in c and c["box"]), default=0)
        words = [w for w in words or [] if (w.top + w.bottom) / 2 > edge]
    table, joined = split_names_after_values(table, n_title, words)
    n_cols = table["n_cols"]
    grid, n_head, header = _grid_and_header(table, n_title)
    body = [row for row in grid[n_head:] if any(row)]

    def mostly_text(k: int) -> bool:
        filled = [row[k] for row in body if row[k]]
        words = sum(any(ch.isalpha() for ch in t) or (k == 0 and D.is_period_label(t)) for t in filled)
        return 2 * words > len(filled)

    first = next((k for k in range(n_cols) if mostly_text(k)), None)
    label_cols = [] if first is None else [first]
    if first is not None and first + 1 < n_cols and header[first + 1] is None and mostly_text(first + 1):
        label_cols.append(first + 1)
    # a name printed once beside several rows is their group; the rows' own names are the words in the next column
    grouped = (first is not None and first + 2 < n_cols
               and any(c["c0"] == first and c["c1"] == first + 1 and c["r1"] - c["r0"] > 1 and c["r0"] >= n_head
                       and c["text"].strip() for c in table["cells"])
               and 5 * sum(any(ch.isalpha() for ch in row[first + 1]) and not _is_number(row[first + 1])
                           for row in body) >= 4 * len(body)
               and any(_is_number(t) for row in body for t in row[first + 2:]))
    if grouped:
        label_cols = [first, first + 1]
    else:
        for c in table["cells"]:
            for r in range(c["r0"], c["r1"]) if "whole" in c else ():
                grid[r][0] = D.clean_text(c["text"])
    value_cols = [k for k in range(n_cols) if k not in label_cols]
    # without a label column the first column holds the row names
    under = value_cols if label_cols else value_cols[1:]
    placed = period_columns(table, n_head, under, words, fills or []) if words else None
    unclear = False
    if placed:
        periods, headings, unsure = placed
        for k, period in periods.items():
            header[k] = _with_period(header[k], period, headings)
        # some columns carry a period and others do not, and the page does not settle it
        unclear = any(not any(h in (header[k] or "") for h in headings) for k in unsure)
    doubts = heading_problems(table, n_head, {k: header[k] for k in under}, words, fills or [], rules or []) if words else []

    if any(sum(_heading_again(header[k], row[k]) for k in under) >= 2 for row in body):
        doubts.append("the headings are printed again lower down; the rows below may belong to another period")
    columns = [header[k] for k in value_cols]
    cores = {_core(D.clean_text(w)) for w in page_words}
    printed = [[_plain(t) for t in ln] for ln in lines or []]

    def glued(t: str) -> bool:
        if _glued(t):
            return True
        # '55 966' is one number only when it is printed together
        return bool(printed and _SPACED.search(t)) and not _printed_together(t, printed)

    merged = bool(printed) and any(glued(row[k]) and not _CURRENCY_UNIT.match(row[k])
                                   and not _printed_together(row[k], printed) for row in body for k in value_cols)
    if rebuild and merged and label_cols and value_cols and not grouped:
        body = _from_their_lines(body, label_cols, value_cols, printed)
    rows = []
    for row in body:
        cells, flags = [], []
        label = " ".join(row[k] for k in label_cols if row[k])
        if grouped and row[first] and row[first + 1]:
            rows.append(D.Row(label=row[first], cells=[D.Cell(raw=None) for _ in value_cols], flags=[D.GROUP_NAME]))
            label = row[first + 1]
        two_rows = sum(glued(row[k]) and not _CURRENCY_UNIT.match(row[k]) for k in value_cols) >= 2   # no sure label
        if merged and any(row[k] for k in value_cols) and (
                any(glued(row[k]) for k in value_cols) or not _on_its_line(label, [row[k] for k in value_cols], printed)):
            two_rows = True
            flags.append("merged_row: the values are not on one printed line with this label")
        for k in value_cols:
            t = row[k]
            if t and (two_rows or glued(t) or not _verified(t, cores)):
                cells.append(D.Cell(raw=None, kinds=["unverified"]))
                flags.append(f"unverified_cell: {header[k] or 'header unknown'}: {t}")
            else:
                kinds, value = D.parse_number(t) if not _CURRENCY_UNIT.fullmatch(t) else ([], None)      # '£000': a unit, not 0
                cells.append(D.Cell(raw=t or None, kinds=kinds, value=value))
            if k == joined and not t and _AMOUNT_IN_NAME.search(label):       # which row the value belongs to is not clear
                cells[-1] = D.Cell(raw=None, kinds=["unverified"])
                flags.append(f"unverified_cell: {header[k] or 'header unknown'}: {label}")
        rows.append(D.Row(label=label, cells=cells, flags=flags))
    title = [D.clean_text(c["text"]) for c in sorted(bar, key=lambda c: (c["r0"], c["c0"]))]
    label_header = " ".join(t for t in [*title, *(header[k] for k in (label_cols if grouped else label_cols[:1]))] if t) or None
    reading = D.Reading(name="text_layer", reader=reader, provenance=D.PROV_TEXT_LAYER, columns=columns,
                        label_header=label_header,
                        headers_complete=all(columns) and not unclear and not doubts, rows=rows, arithmetic="NOT_CHECKABLE",
                        flags=["unclear_heading: the page does not show which columns a period covers"] * unclear
                        + [f"heading_check: {x}" for x in doubts])
    reading.arithmetic = D.check_total_rows(reading)
    reading.passes = reading.arithmetic != "FAIL"
    return reading
