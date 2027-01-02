"""Is a list in an answer the whole list, and only that list?

verify.check_claim checks every claim alone, so a list whose members are all real can still hold a member of another
group or miss one. This module compares the set an answer gives with the set the stored evidence holds:
  - what a total is made of: the rows of the table that add up to it;
  - rows of one kind ("7 / Tug hire / Reserve", "8 / Crane works / Reserve"): the other rows whose name has that part;
  - a stored list: the boxes linked to a box, the events of a period, the coloured columns of a row, the blocks of a chart.
It adds nothing to the answer: it returns what is wrong in plain words. Only a question for a set is checked for missing
items; a question for one item, or for some of them ("the largest", "above 100"), is not."""

from __future__ import annotations

import re
from decimal import Decimal

from ticketgate import docmodel as D
from ticketgate import verify as V
from ticketgate import wording as W

# "makes up", "comprises", "is split into": the words say that the parts are given
_PARTS = re.compile(r"\b(?:ma(?:ke|kes|king) (?:\w+ ){0,3}?up|made up|compris\w+|consist\w* of|compos(?:ed|ition)\b|constitut\w+|"
                    r"br(?:eak|eaks|eaking|oken) (?:\w+ ){0,3}?down|breakdown|split\w* (?:\w+ )?(?:into|between|across)|"
                    r"add(?:s|ing)? up to|contribut\w+ to)", re.I)
_ALL = re.compile(r"\ball (?:of )?(?:the )?\w|\bevery\b|\blist\b", re.I)
# the question wants some of the items, or the answer says that it gives only some
_SOME = re.compile(r"\b(?:largest|biggest|highest|greatest|smallest|lowest|least|most|main|mainly|major|top|first|last|latest|"
                   r"earliest|any|some|one|examples?|such as|among|between|before|after|since|until|other than|besides|except|"
                   r"excluding|apart from|whose|rose|fell|grew|increas\w+|decreas\w+|exceed\w*|changed)\b|\be\.g\.|"
                   r"\b(?:above|over|under|below|more than|less than|at least|at most)\s+[£$€]?\d", re.I)
_HEDGE = re.compile(r"\b(?:among others|among other|for example|such as|including but|largest|biggest|main|mainly|mostly|most of)\b"
                    r"|\be\.g\.", re.I)
_APART = re.compile(r"\b(?:not|separate\w*|exclud\w+|outside|apart from|other than|different)\b|n't\b", re.I)
_TOTAL = re.compile(r"\b(?:sub)?totals?\b", re.I)
_VERBS_ONE = frozenset("is was has does makes sits stands comprises consists".split())
_VERBS_MANY = frozenset("are were have do make sit stand comprise consist".split())
_RELATION = re.compile(r"\b(?:above|below|beneath|under|beside|besides|next to|link\w*|connect\w*|report\w*|leads?)\b", re.I)
# a sum along a row is no list of the rows below each other
_ALONG_ROW = re.compile(r"\b(?:across|along)\b[^.;]*\brows?\b|\b(?:in|of) (?:its|the|that|this|each|their) rows?\b|\b(?:its|the|their|each) rows?(?:'s)? "
                        r"(?:values?|amounts?|figures?|items?|columns?|adds?|sums?)\b", re.I)
_SMALL = frozenset("a an and as at by for from in into is it its of on or that the this to was were with".split())


# --- what the question asks for -----------------------------------------------------------

def _plural(w: str) -> bool:
    return len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) or w in ("people", "children", "staff")


def asked_for(text: str) -> str:
    """'set' ("which projects make it up", "list the items"), 'one' ("which project is"), or 'open' ("what is above")."""
    words = re.findall(r"[a-z0-9]+|[?.,;]", text.lower())
    seen = set()
    for i, w in enumerate(words):
        if w in ("which", "what", "who"):
            for j, x in enumerate(words[i + 1:i + 7]):
                if x in _VERBS_ONE | _VERBS_MANY:
                    noun = words[i + j] if j else ""
                    seen.add("set" if x in _VERBS_MANY or _plural(noun) else "one" if j else "open")
                    break
                if _plural(x):
                    seen.add("set")
                    break
                if not x.isalnum():
                    break
        elif w in ("list", "identify", "name", "state", "give", "show") and any(
                _plural(x) for x in words[i + 1:i + 5]) and not {"of", "in", "for"} & set(words[i + 1:i + 4]):
            seen.add("set")
    return "set" if "set" in seen else "one" if "one" in seen else "open"


# --- names in a text ------------------------------------------------------------------------

def _norm(s: str) -> str:
    return V.norm_label((s or "").replace("&", " and "))


def _short(name: str) -> str:
    """The name without what stands in brackets."""
    before = None
    while before != name:
        before, name = name, re.sub(r"\([^()]*\)", " ", name)
    return _norm(name)


def names_in(text: str, names) -> dict[str, set[str]]:
    """name as found in the text -> the names it may stand for. The longest name wins ('Audit Committee' is not found inside
    'Group Audit Committee'); a name without its brackets may stand for two."""
    keys: dict[str, set[str]] = {}
    for n in names:
        for k in {_norm(n), _short(n)} - {""}:
            keys.setdefault(k, set()).add(n)
    t, out = _norm(text), {}
    for k in sorted(keys, key=len, reverse=True):
        t, hits = re.subn(rf"(?<!\S){re.escape(k)}(?!\S)", "|", t)
        if hits:
            out[k] = keys[k]
    return out


def _words(s: str) -> set[str]:
    """Words cut to five letters, so that 'appoints' and 'appointing' are one; numbers stay whole."""
    return {w if w[0].isdigit() else w[:5] for w in _norm(s).split()} - {w[:5] for w in _SMALL}


def _not_named(items, text: str, question: str) -> list[str]:
    """The items the text does not give. An answer may shorten or reword an item: it is missing only when less than a third of
    the words that tell it from the other items (and that the question did not bring) are there."""
    found = set().union(*names_in(text, items).values())
    have, asked = _words(text), _words(question)
    out = []
    for x in items:
        own = _words(x) - set().union(set(), *(_words(y) for y in items if y != x)) - asked
        if x not in found and not (own and 3 * len(own & have) >= len(own)):
            out.append(x)
    return out


def _say(names: list[str]) -> str:
    return "; ".join(f"'{n}'" for n in names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


# --- what a total is made of ------------------------------------------------------------------

class _Table:
    """The rows of a (joined) table, and which of them stand under a total."""

    def __init__(self, rows: list[dict]):
        cells = [[(c["column"], c["raw"], *((c["kinds"], c["value"]) if "kinds" in c and "value" in c
                                            else D.parse_number(c["raw"] or ""))) for c in r["meta"]["cells"]] for r in rows]
        self.reading = D.join_side_by_side(D.Reading(
            name="primary", reader="stored", provenance="", columns=[c[0] for c in max(cells, key=len)], label_header=None,
            headers_complete=True, arithmetic="", rows=[
                D.Row(label=r["meta"]["row_label"] or "", cells=[D.Cell(raw=raw, kinds=list(kinds), value=v) for _, raw, kinds, v in x])
                for r, x in zip(rows, cells)]))
        ratio = D.ratio_columns(self.reading)
        self.cols = [c for c in range(len(self.reading.columns)) if c not in ratio] or list(range(len(self.reading.columns)))
        self.unit = [10.0 ** -max((V._places_of(r.cells[c].raw) for r in self.reading.rows if c < len(r.cells)
                                   and r.cells[c].value is not None), default=0) for c in range(len(self.reading.columns))]
        self.rates = D._rate_rows(self.reading.rows)

    def label(self, i: int) -> str:
        return D.clean_text(self.reading.rows[i].label or "")

    def named(self, i: int, col: int) -> str:
        cell = self.reading.rows[i].cells[col]
        return f"'{self.label(i) or 'a row without a name'}'" + (f" ({cell.raw})" if cell.raw else "")

    def value(self, i: int, c: int) -> float | None:
        """None: not read. A blank or a dash is 0."""
        cells = self.reading.rows[i].cells
        if c >= len(cells):
            return 0.0
        return cells[c].value if cells[c].value is not None else 0.0 if {"dash_empty", "empty"} & set(cells[c].kinds) else None

    def near(self, total: float, stated: float, c: int) -> bool:
        return D.near(total / self.unit[c], stated / self.unit[c])

    def _adds(self, i: int, runs: list[tuple[list[int], bool]], last: bool = True) -> tuple | None:
        """(.., .., number of the run) for the run of rows that adds up to row i in its columns (of three or more columns one may
        differ: a misread cell). A run that begins where a group begins goes before one that does not, which one column alone
        does not prove (it may be chance; a subtotal on the way, not last, is proved by the total that uses it); then the closest
        sum wins."""
        cols = [c for c in self.cols if c < len(self.reading.rows[i].cells) and self.reading.rows[i].cells[c].value is not None]
        best = None
        for n, (run, at_start) in enumerate(runs):
            vals = {c: [self.value(k, c) for k in run] for c in cols}
            hit = [c for c in cols if None not in vals[c] and self.near(sum(vals[c]), self.value(i, c), c)]
            enough = len(hit) == len(cols) or len(cols) >= 3 and len(hit) == len(cols) - 1
            if enough and any(self.value(i, c) for c in hit) and (at_start or len(hit) > 1 or not last):
                key = (not at_start, sum(abs(sum(vals[c]) - self.value(i, c)) for c in hit), n)
                best = min(best, key) if best else key
        return best

    def parts(self, i: int) -> tuple[list, bool]:
        """([(row, its own parts)], sure) of the total in row i. Not sure: no run of rows adds up to it, and the rows since the
        total or sub-heading before it are given."""
        got, best = None, None
        for subtotals in (False, True):              # second: a subtotal that no word calls a total is counted once
            items, start = [], True                  # (row, parts, a group starts here)
            for k in range(i + 1):
                r = self.reading.rows[k]
                if k < i and all(c.raw is None and "unverified" not in c.kinds for c in r.cells):
                    start = True
                    continue
                if k < i and (k in self.rates or D.SUB_ROW.search(self.label(k))):
                    continue
                total = k == i or bool(_TOTAL.search(self.label(k)))
                least = 1 if _TOTAL.search(self.label(k)) else 2
                runs = [([x[0] for x in items[-n:]], items[-n][2]) for n in range(least, len(items) + 1)]
                fit = self._adds(k, runs, k == i) if total or subtotals else None
                n = fit[2] + least if fit else 0
                if not fit and total:                # the rows since the last total or sub-heading
                    n = next((m for m in range(1, len(items) + 1) if items[-m][2]), len(items))
                    if n and _TOTAL.search(self.label(items[-n][0])):
                        n -= 1
                own = items[-n:] if n else []
                if k == i:
                    if fit and (best is None or fit[:2] < best[0]):
                        best = fit[:2], [x[:2] for x in own]
                    got = got or [x[:2] for x in own]
                    continue
                if n:
                    del items[-n:]
                items.append((k, [x[:2] for x in own], bool(n) or total or start))
                start = total
        if best:
            return best[1], True
        below = []                                   # a total printed over its parts
        for k in range(i + 1, len(self.reading.rows)):
            if _TOTAL.search(self.label(k)):
                break
            if k not in self.rates and any(c.raw is not None for c in self.reading.rows[k].cells):
                below.append(k)
        fit = self._adds(i, [(below[:m], m == len(below)) for m in range(2, len(below) + 1)])
        return ([(k, []) for k in below[:fit[2] + 2]], True) if fit else (got or [], False)


def _all_rows(parts: list) -> set[int]:
    return set().union(set(), *({k} | _all_rows(own) for k, own in parts))


_WHOLE = {"the", "its", "their", "all", "of", "and", "or", "total", "group", "department", "what", "which", "overall", "full"}


def _means_the_whole(name: str, question: str) -> bool:
    """'Assets' alone is the row 'Total assets', but not in 'net pension assets' or 'underlying assets'."""
    if len(name.split()) != 1:
        return True
    before = re.findall(rf"([\w'’]+)\W+{re.escape(name.strip())}\b", question, re.I)
    return not before or any(w.casefold() in _WHOLE or re.search(r"['’]s?$", w) for w in before)


def _total_problems(asks: list[dict], answer: str, question: str, ctx) -> list[tuple[str, str]]:
    claims = []                                       # (ask, claim record, row chunk)
    rows_of = {}
    for k in asks:
        for r in k["claims"]:
            cell = r["cell"] if "cell" in r else None
            row = ctx.pack.chunks[cell["chunk_id"]] if cell else None
            if row is not None and D.table_id(row) in ctx.rows_by_table:
                claims.append((k, r, row))
                rows_of.setdefault(D.table_id(row), ctx.rows_by_table[D.table_id(row)])
    said_labels = {_norm(row["meta"]["row_label"]) for _, _, row in claims}
    sentences = re.split(r"(?<=[.;!?])\s+(?=[A-Z\"'“(])", answer)
    out = []
    for tid, rows in rows_of.items():
        t = _Table(rows)
        at = {r["chunk_id"]: n for n, r in enumerate(rows)}
        mine = [(k, r, at[row["chunk_id"]]) for k, r, row in claims if D.table_id(row) == tid]
        labels = {t.label(n) for n in range(len(rows))} - {""}

        def ask_text(k) -> str:                       # without the names of rows: 'Main Road' asks for nothing
            text = _norm(f"{k['quote']} ; {k['ask']}")
            for name in sorted(map(_norm, labels), key=len, reverse=True):
                text = text.replace(f" {name} ", " it ")
            return text
        in_answer = names_in(answer, labels)
        bare = answer                                 # without the names: the 7 of 'Grade 7' is no amount
        for name in sorted(in_answer, key=len, reverse=True):
            bare = re.sub(r"\b" + r"\W+".join(map(re.escape, name.split())) + r"\b", " ", bare, flags=re.I)
        masked = V.mask_non_quantities(answer)[0]
        written = [x for x in V.numbers_in(masked) if x["value"] is not None]
        stored = {abs(Decimal(str(t.value(m, c)))) for m in range(len(rows)) for c in t.cols if t.value(m, c) is not None}
        worked = W.worked_out(masked, lambda x: x["value"] in stored)
        numbers = [float(x["value"]) for x in V.numbers_in(V.mask_non_quantities(bare)[0]) if x["value"] is not None]
        in_answer = set().union(set(), *in_answer.values())
        about = [(k, ask_text(k)) for k in asks]
        about = [(k, x) for k, x in about if _PARTS.search(x) or _ALL.search(x)]
        given = {n for k, r, n in mine if any(k is x for x, _ in about)}
        in_words = [s for s in sentences if _PARTS.search(s) and not _ALONG_ROW.search(s)]      # the answer itself says that these are the parts
        for s in in_words:
            found = set().union(set(), *names_in(s, labels).values())
            given |= {n for _, _, n in mine if t.label(n) in found}
        if not given or not (about or in_words):
            continue
        ask_id = (about[-1][0] if about else mine[0][0])["ask_id"]
        core = {n: re.sub(r"^\W*(?:sub-?\s?)?totals?\b\W*(?:(?:for|of)\b)?\s*(?:the\b)?", "", t.label(n), flags=re.I)
                for n in range(len(rows)) if _TOTAL.search(t.label(n))}
        in_question = set().union(set(), *names_in(question, [x for x in core.values() if x.strip()]).values())
        named = [n for n, x in core.items() if x in in_question and _means_the_whole(x, question)]
        totals = named or sorted({n for _, _, n in mine if n in core})
        if not totals:                                # 'Net assets': no word says total, but the rows given add up to it
            totals = [n for n in sorted({n for _, _, n in mine})[-1:] if (p := t.parts(n))[1] and _all_rows(p[0]) & given]
        col_of = {n: r["cell"]["column"] for _, r, n in mine if "column" in r["cell"]}
        results = []
        for n in totals:
            parts, sure = t.parts(n)
            under, members = _all_rows(parts), given - {n}
            cells = rows[n]["meta"]["cells"]
            col = next((c for c in t.cols if c < len(cells) and n in col_of and cells[c]["column"] == col_of[n]), None)
            if col is None:
                col = next((c for c in t.cols if t.value(n, c)), None)
            if col is None or not members - set(totals):
                continue
            vals = [t.value(m, col) if m < len(rows) and col < len(t.reading.rows[m].cells) else None for m in members]
            if len(vals) > 1 and None not in vals and (round((sum(vals) - t.value(n, col)) / t.unit[col], 3) == 0
                                                       or not sure and t.near(sum(vals), t.value(n, col), col)):
                results.append((n, [], [], True, True))     # another way to split the same total
                continue
            in_text = {m for m in under if t.label(m) in in_answer}
            free = list(numbers)                      # a number of a row that is named says nothing about another row
            for m in given | in_text | {n}:
                if t.value(m, col) is not None and abs(t.value(m, col)) in free:
                    free.remove(abs(t.value(m, col)))

            def is_given(part) -> bool:
                m, own = part
                v = t.value(m, col)
                return (v == 0 or m in given or _norm(t.label(m)) in said_labels - {""} or m in in_text
                        or v is not None and abs(v) in free or bool(own) and all(map(is_given, own)))
            missing = [m for m, own in parts if not is_given((m, own))]
            span = range(min(under | {n}), max(under | {n}) + 1)
            foreign = [m for m in sorted(members) if m not in span and m not in totals and t.value(m, col)
                       and not (m > n and m in core) and not D.SUB_ROW.search(t.label(m))
                       and not names_in(question, [t.label(m)])
                       and not any(_APART.search(s) and names_in(s, [t.label(m)]) for s in sentences)]
            wants = [x for _, x in about]
            some = any(asked_for(x) == "one" or _SOME.search(x) for x in wants) if wants else False
            only_all = wants and not in_words and not any(_PARTS.search(x) for x in wants)
            if some or _HEDGE.search(answer) or only_all and names_in(question, [t.label(m) for m in under if t.label(m)]):
                missing = []
            if only_all:                              # 'all the rows of the table': rows of other groups are asked for too
                foreign = []
            results.append((n, missing, foreign, sure, bool(under & members)))
        if any(x[4] for x in results):               # a total none of whose parts are given is not the one that is split up
            results = [x for x in results if x[4]]
        # which of two totals the list belongs to is not said: one that it fits is enough, else the one it fits best
        if not named and results:
            results = [min(results, key=lambda x: (len(x[1]) + len(x[2]), -x[0]))]
        in_any = set().union(set(), *(_all_rows(t.parts(n)[0]) for n in totals))
        for n, missing, foreign, sure, _ in results:
            col = next((c for c in t.cols if t.value(n, c)), t.cols[0])
            total, foreign = t.named(n, col), [m for m in foreign if m not in in_any]
            if not missing and not foreign:
                continue
            if not sure and any(x["start"] in worked and float(x["value"]) == abs(t.value(n, col)) for x in written):
                continue                              # the answer shows the sum that makes this total, and it is right
            if not sure:
                out.append((ask_id, f"the parts given for {total} could not be confirmed: no group of rows in the table "
                                    "clearly adds up to it"))
                continue
            if foreign:
                out.append((ask_id, f"{'; '.join(t.named(m, col) for m in foreign[:5])} is given as a part of {total}, but the rows of "
                                    "the table that add up to that total do not include it"))
            if missing:
                more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
                out.append((ask_id, f"the list of the parts of {total} is not complete: the table also has "
                                    f"{'; '.join(t.named(m, col) for m in missing[:5])}{more}"))
    return out


# --- rows of one kind ---------------------------------------------------------------------------

def _kind_problems(asks: list[dict], answer: str, question: str, ctx, sums: list[list[dict]]) -> list[tuple[str, str]]:
    """Rows of one kind may stand anywhere in a table: their names share a part. An answer that adds up or lists those the
    question asks for has to have them all. sums: the operands of each sum the answer calculates; an
    amount that stands in one cell only of the table it cites is a row the answer gives, also without a claim.
    shortcut: only names of several parts ("a / b / kind") say the kind; use the group headings when a table needs it."""
    out, summed = [], []                              # summed: (table, column, row) of the amounts of the sums
    operands = [(o["chunk"], abs(Decimal(o["parsed"]))) for s in sums for o in s if o["parsed"] is not None]
    for label, size in operands:
        cited = ctx.chunk_of(label)
        cells = [(D.table_id(r), c["column"], r) for r in (ctx.table_rows(cited) if cited is not None else [])
                 for c in V._cells(r) if (v := V.parse_operand(c["raw"] or "")) is not None and abs(v) == size]
        summed += cells if len(cells) == 1 else []
    for k in asks:
        text = f"{k['quote']} ; {k['ask']} ; {question}"
        listed = _PARTS.search(text) or _ALL.search(text)
        by_column: dict[tuple, dict[str, dict]] = {}
        for r in k["claims"]:
            if r["verified"] and "cell" in r and "column" in r["cell"]:
                row = ctx.pack.chunks[r["cell"]["chunk_id"]]
                by_column.setdefault((D.table_id(row), r["cell"]["column"]), {})[row["chunk_id"]] = row
        for tid, column, row in summed:
            by_column.setdefault((tid, column), {})[row["chunk_id"]] = row
        for (tid, column), given in by_column.items():
            if tid not in ctx.rows_by_table:
                continue

            def amount(row: dict) -> tuple[str | None, float | None]:
                return next(((c["raw"], V.parse_operand(c["raw"] or "")) for c in V._cells(row) if c["column"] == column), (None, None))

            def parts(row: dict) -> list[str]:
                return [p for p in (row["meta"]["row_label"] or "").split(" / ") if p.strip()]
            given = [r for r in given.values() if len(parts(r)) > 1]
            if not listed:
                given = [r for r in given if (v := amount(r)[1]) is not None and abs(v) in {size for _, size in operands}]
            kind = set.intersection(*(set(parts(r)) for r in given)) if len(given) > 1 else set()
            asked = _words(text)
            if not any(_words(p) and _words(p) <= asked for p in kind) or _SOME.search(text) or _HEDGE.search(answer):
                continue
            title = given[0]["meta"]["title"] if "title" in given[0]["meta"] else ""
            if (set().union(*(_words(p) for r in given for p in parts(r) if p not in kind)) - _words(title or "")) & asked:
                continue                              # the question names the rows it wants
            numbers = {n["value"] for n in V.numbers_in(V.mask_non_quantities(answer)[0])}
            missing = []
            for row in ctx.rows_by_table[tid]:
                raw, v = amount(row)
                own = [p for p in parts(row) if p not in kind and re.search(r"[^\W\d_]", p)]
                if row not in given and kind <= set(parts(row)) and v and abs(v).normalize() not in numbers \
                        and not names_in(answer, own) and not _TOTAL.search(row["meta"]["row_label"]):
                    missing.append(f"'{row['meta']['row_label']}' ({raw})")
            if missing:
                more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
                out.append((k["ask_id"], f"the list of the rows for '{' / '.join(p for p in parts(given[0]) if p in kind)}' is not complete: "
                                         f"the table also has {'; '.join(missing[:5])}{more}"))
    return out


# --- stored lists ---------------------------------------------------------------------------------

_QUOTED = r'"[^"]+"'
_LINE = re.compile(rf'^((?:[^":]|{_QUOTED})*): ({_QUOTED}.*)$')


def stored_link(line: str) -> tuple[str, str, list[str]] | None:
    """(the words around the box, box, boxes linked to it) of a line 'words "A" words: "B" (how); "C".'"""
    m = _LINE.match(line.strip())
    box = re.findall(_QUOTED, m.group(1)) if m else []
    if len(box) != 1 or m.group(2).count('"') % 2:
        return None
    return m.group(1).replace(box[0], "{}").strip(), box[0][1:-1], [x[1:-1] for x in re.findall(_QUOTED, m.group(2))]


def _figure_chunks(ask: dict, ctx) -> list[dict]:
    """The stored readings of the figures the ask's claims cite: a long one is stored in parts."""
    cited = [ctx.chunk_of(r["claim"]["citation"].strip()) for r in ask["claims"]]
    cited = [c for c in cited if c is not None and c["kind"] in ("chart", "figure_text")]

    def page(c) -> tuple:
        return c["part_id"] if "part_id" in c else None, c["page_physical"]
    pages = {page(c) for c in cited if c["page_physical"] is not None}
    return [c for c in ctx.pack.chunks.values() if c["kind"] == "figure_text" and "mode" in c["meta"] and (
        c["meta"]["mode"] in ("diagram", "timeline") and page(c) in pages
        or any(c["chunk_id"] == x["chunk_id"] for x in cited))]


def _link_sets(ask: dict, chunks: list[dict], text: str, question: str) -> list[tuple[str, list[str], bool]]:
    """(box, the boxes linked to it, the claims quote such a link) for the boxes the question names."""
    links = [x for c in chunks if c["meta"]["mode"] == "diagram" for ln in c["text"].splitlines() if (x := stored_link(ln))]
    boxes = {b for _, box, items in links for b in [box, *items]}
    named = names_in(text, boxes) or names_in(question, boxes)
    quoted = [x for r in ask["claims"] for ln in (r["claim"]["quote"] or "").splitlines() if (x := stored_link(ln))]
    out = []
    for box in {next(iter(v)) for v in named.values() if len(v) == 1}:
        for how in dict.fromkeys(x[0] for x in links):
            out.append((box, [i for h, b, items in links if h == how and b == box for i in items],
                        any(h == how and b == box for h, b, _ in quoted)))
            out.append((box, [b for h, b, items in links if h == how and box in items],      # read from the other side
                        any(h == how and box in items for h, _, items in quoted)))
    return [(b, list(dict.fromkeys(items)), q) for b, items, q in out if items]


def _list_problems(ask: dict, answer: str, question: str, ctx) -> list[tuple[str, str]]:
    chunks = _figure_chunks(ask, ctx)
    if not chunks:
        return []
    text = f"{ask['quote']} ; {ask['ask']}"
    values = " ; ".join(r["claim"]["value"] or "" for r in ask["claims"])
    said = f"{values} ; " + " ; ".join(r["claim"]["text"] or "" for r in ask["claims"])
    wants = asked_for(text)
    sets = []                                         # (what the list is about, items, quoted)
    if wants == "set" or wants == "open" and _RELATION.search(text):
        sets += [(f"the boxes linked to '{b}'", items, q) for b, items, q in _link_sets(ask, chunks, text, question)]
    for c in chunks:
        lines = [ln.split(": ", 1) for ln in c["text"].splitlines() if ": " in ln]
        mode = c["meta"]["mode"]
        if mode == "timeline" and (wants == "set" or re.search(r"\bwhat (?:happened|took place|occurred)\b", text, re.I)):
            for label in names_in(text, {x[0] for x in lines}):
                sets.append((f"the events at '{label}'", [e for x, e in lines if _norm(x) == label], False))
        if mode == "colour_matrix" and wants == "set":
            for meaning, rest in lines:
                if "coloured columns: " in rest:
                    cols = rest.split("coloured columns: ", 1)[1].split(", ")
                    span = rf"\b{re.escape(cols[0])}\s*(?:(?:up )?to|until|till|through|[-–—])\s*{re.escape(cols[-1])}\b"
                    if not re.search(span, answer):          # "2031 to 2034" names them all
                        sets.append((f"the columns coloured as '{meaning}'", cols, False))
        if mode == "blocks" and _ALL.search(text):
            sets.append(("the blocks of the chart", [x for x, e in lines if e.endswith(" block)")], False))
    if not sets or _HEDGE.search(_blank(answer, sets)) or _SOME.search(_blank(text, sets)):
        return []
    open_ = []
    for about, items, quoted in sets:
        asked = set().union(set(), *names_in(question, items).values())
        left = _not_named(items, f"{answer} ; {values}", question)
        # a box is given only by its name: names share words ('risk'), and a claim may quote the line of another link
        in_claims = set().union(set(), *names_in(said if quoted else values, items).values()) if about.startswith("the boxes") \
            else set(items) - set(_not_named(items, said, question))
        if len(items) > 1 and in_claims - asked - set(left):
            if not left and not quoted:
                return []                             # one stored list is given in full: it is the one asked for
            open_.append((not quoted, len(left) - len(items), about, left))
    open_ = [x for x in open_ if x[3] and (not x[0] or all(y[0] for y in open_))]
    if not open_:
        return []
    _, _, about, left = min(open_, key=lambda x: x[:2])
    return [(ask["ask_id"], f"the list of {about} is not complete: the stored text also has {_say(left)}")]


def _blank(text: str, sets: list) -> str:
    """The text without the names in the lists: 'Main Board' does not ask for the main ones."""
    t = f" {_norm(text)} "
    for name in sorted({k for _, items, _ in sets for x in items for k in (_norm(x), _short(x))} - {""}, key=len, reverse=True):
        t = t.replace(f" {name} ", " it ")
    return t


def list_problems(asks: list[dict], answer: str, question: str, ctx, sums: list[list[dict]] = ()) -> list[tuple[str, str]]:
    """(ask_id, what is wrong) for every list in the answer that is not the list the evidence holds.
    asks: the checked asks (verify.check_asks); sums: see _kind_problems."""
    asks = [k for k in asks if k["kind"] != "constraint"]
    out = _total_problems(asks, answer, question, ctx) or _kind_problems(asks, answer, question, ctx, sums)
    for k in asks:
        out += _list_problems(k, answer, question, ctx)
    return list(dict.fromkeys(out))
