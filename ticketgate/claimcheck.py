"""Three questions about a claim that its own quote does not settle; Python answers them from the stored cells.

  1. states_structure: the claim's value is not the cell's number but what the table prints around it
     (its column header, row name, period or unit): is it this very cell's?
  2. cells_prove: a claim that repeats several numbers: is each one the stored cell that the claim's own
     words name (row, period, column), and is any arithmetic in it one that Python has computed?
  3. states_facts: a text given as "no answer" that states things the evidence says.

Each says yes only when every word that could change the meaning is accounted for; in doubt the answer is no.
"""

from __future__ import annotations

import re
from decimal import Decimal

from ticketgate import answer as A
from ticketgate import docmodel as D
from ticketgate import verify as V

_WORD = re.compile(r"[^\W\d_]+")
# Words that say nothing about which cell a number is.
_GLUE = frozenset("a an and are as at be by for from in is it its of on that the this to was were which while with "
                  "amount amounts amounted figure figures value stated reported shown year years ended ending "
                  "used calculation total totals exact exactly".split())
_PLUS, _MINUS, _EQUALS = frozenset({"plus"}), frozenset({"minus", "less"}), frozenset({"equals", "equal", "gives", "sum"})
_MONEY = frozenset("gbp usd eur jpy chf inr pounds dollars euros thousand thousands million millions billion billions "
                   "m mn bn k".split())
_NOT = re.compile(r"\b(?:not|rather than|instead of|as opposed to)\s+(?:(?:an?|the|in|as)\s+)*([^\W\d_]+)")
_ANY_NOT = re.compile(r"\b(?:not|nor|neither|never|no|cannot|without|rather|instead|opposed)\b|n't\b")


def _word_list(text: str) -> list[str]:
    return _WORD.findall(V.norm_quote(text or "").casefold().replace("'", ""))


def _words(text: str) -> set[str]:
    return set(_word_list(text))


def _around(row: dict) -> list[str]:
    m = row["meta"]
    return [str(x) for x in [m["row_label"] or "", (m["title"] if "title" in m else "") or "",
                             *((m["heading_chain"] if "heading_chain" in m else None) or [])]]


def states_structure(cl: dict, cell: dict, row: dict) -> bool:
    """The claim's value is what is printed for this cell (header or a part of it, row name, period, unit), and
    its text says that and names no other column, period or unit."""
    value = V.norm_label(cl["value"])
    if not (re.search(r"[^\W\d_]{2}|[%£$€¥₹]", value) or V._period_tokens(cl["value"])):
        return False                                 # a bare number is an amount, not a header
    said, unit = V.unit_scale(cl["value"]), V._cell_unit(
        {"column": cell["column"], "stored": cell["raw"] or "", "row_label": row["meta"]["row_label"]}, row)
    if "%" in (cell["raw"] or ""):
        unit = V.unit_scale("%")
    text = V.norm_quote(cl["text"]).casefold()
    text_unit = V.unit_scale(D.find_unit([text])[1])
    if said is not None:
        if unit is None or said[:2] != unit[:2]:
            return False
        return not _ANY_NOT.search(text) and (V._unit_text(cl["value"]) in V._unit_text(text)
                                              or (text_unit is not None and text_unit[:2] == unit[:2]))
    if text_unit is not None and (unit is None or text_unit[1] != unit[1] or not (
            V._same_dimension(text_unit[0], unit[0]) or V._same_dimension(unit[0], text_unit[0]))):
        return False
    if value != V.norm_label(cell["column"]) and any(value == V.norm_label(x["column"]) for x in V._cells(row)):
        return False                                 # the whole header of another column ("Total" beside "Total 2031")
    near = [cell["column"], *_around(row)]
    if not (any(f" {value} " in f" {V.norm_label(x)} " for x in near[:2])
            or any(value == V.norm_label(x) for x in near[2:])
            or f" {V.norm_period(cl['value'])} " in f" {V.norm_period(cell['column'])} "):
        return False
    own = set().union(*map(_words, near))
    columns = [_words(x["column"]) for x in V._cells(row)]
    others = set().union(*columns) - own
    named = _words(value) - _GLUE
    telling = {w for w in named if any(w not in c for c in columns)}      # what sets this column apart
    for m in list(_NOT.finditer(text)):              # "outturn, not budget": the other column is denied
        if m.group(1) not in others:
            return False
        text = text.replace(m.group(0), " ", 1)
    return (not _ANY_NOT.search(text)
            and not any(w == o or (len(o) > 3 and w.startswith(o)) for w in _words(text) for o in others)
            and V._period_tokens(text) <= V._period_tokens(" | ".join(near))
            and (telling <= _words(text) if telling else
                 bool((named or set(value.split())) & (_words(text) | set(V.norm_label(text).split())))))


# --- several numbers in one claim ---------------------------------------------------

def _periods_for(text: str, numbers: list[dict]) -> list[set] | None:
    """The period each number is for; None when the wording leaves it open. One period covers all; otherwise
    each number has its own right before it, or right after it ("in 2030 it was 5, up from 4 in 2029" too)."""
    found = [("P", m.start(), {V.norm_period(m.group(0))}) for m in V._PERIOD_TOKEN_RX.finditer(text)]
    names = {next(iter(p)) for _, _, p in found}
    if len(names) <= 1:
        return [names] * len(numbers)
    order = sorted(found + [("N", n["start"], n) for n in numbers], key=lambda x: x[1])
    shape = "".join(k for k, _, _ in order)
    if not re.fullmatch(r"(?:PN)+|(?:NP)+|PNNP", shape):
        return None
    p = [x for k, _, x in order if k == "P"]
    return p if len(p) == len(numbers) else None


def _best(items: list, score) -> list:
    top = max(map(score, items), default=None)
    return [x for x in items if score(x) == top]


def _value(raw: str | None) -> Decimal | None:
    return None if raw is None or V.is_dash(raw) else V.parse_operand(raw)


def _beside_heading(words: list[str], row: dict, rows: list[dict]) -> set[str]:
    """The words without those that only repeat a heading over the table ("the financial-statement amount"). It takes two
    words of the heading together, which are in no row or column name of the table: one word, or a name, may mean a cell."""
    def stems(ws):
        return [w.rstrip("s") for w in ws]

    def inside(run, names):
        return any(run == n[k:k + len(run)] for n in names for k in range(len(n) - len(run) + 1))
    heads = [stems(_word_list(h)) for h in _around(row)[1:]]
    names = [stems(_word_list(x)) for r in rows for x in [r["meta"]["row_label"], *(c["column"] for c in V._cells(r))]]
    never = set(stems(_word_list(row["meta"]["row_label"]))) | _PLUS | set(stems(_MINUS | _EQUALS))
    said, keep = stems(words), set(range(len(words)))
    for i in range(len(words)):
        for j in range(i + 2, len(words) + 1):
            run = said[i:j]
            if len(set(words[i:j]) - _GLUE) > 1 and not never & set(run) and not _ANY_NOT.search(" ".join(words[i:j])) \
                    and inside(run, heads) and not inside(run, names):
                keep -= set(range(i, j))
    return {words[k] for k in keep}


def cells_prove(rec: dict, ctx, cited_rows: set[str], calcs: list[dict]) -> bool:
    """Every number of the claim is the cell of the claim's own table that the words before it name, in a row the
    answer cites; every word is explained by that row and column. A claim that does arithmetic must be
    one whole calculation as Python computed it: the same numbers, the same operation, the result last."""
    own_row = ctx.pack.chunks[rec["cell"]["chunk_id"]]
    tid = D.table_id(own_row)
    rows = [r for r in (ctx.rows_by_table[tid] if tid in ctx.rows_by_table else [])
            if any(_value(x["raw"]) is not None for x in V._cells(r))]
    text = V.norm_quote(V.join_spaced(rec["claim"]["text"]))
    masked = V.mask_non_quantities(text)[0]
    numbers = [n for n in V.numbers_in(masked) if n["value"] is not None]
    periods = _periods_for(text, numbers)
    if periods is None or len(numbers) < 2:
        return False
    own_words, row, col, left, at = _words(rec["cell"]["column"]), None, None, set(), 0
    result = None                                    # the last number, when the claim does arithmetic
    clauses, spoken = [], []
    for n in numbers + [None]:
        spoken.append(_word_list(text[at:n["start"] if n else len(text)]))
        clauses.append(set(spoken[-1]) - _MONEY)
        at = n["end"] if n else at
    arithmetic = bool(re.search(r"[=+×÷]", text))
    for i, n in enumerate(numbers):
        clause = clauses[i]
        named = [r for r in rows if (w := _words(r["meta"]["row_label"]) - _GLUE) and w <= clause]
        named = _best(named, lambda r: len(_words(r["meta"]["row_label"]) & clause))
        if named:
            if len(named) > 1:
                return False                         # two rows of this name: which one is not known
            row = named[0]
        rest = clause & _beside_heading(spoken[i], row, rows) if row else clause
        rest = rest - _GLUE - (_words(row["meta"]["row_label"]) if row and named else set())
        arithmetic = arithmetic or bool(rest & (_PLUS | _MINUS | _EQUALS))
        left |= rest & (_PLUS | _MINUS)
        rest -= _PLUS | _MINUS | _EQUALS
        if arithmetic and i == len(numbers) - 1 and not named and not rest:
            result = n                               # "equals 30": checked against the calculation below
            break
        if row is None or row["chunk_id"] not in cited_rows:
            return False
        if periods[i]:
            fits = [x for x in V._cells(row) if periods[i] <= V._period_tokens(x["column"])]
            fits = _best(_best(fits, lambda x: len(_words(x["column"]) & rest)), lambda x: len(_words(x["column"]) & own_words))
        else:                                        # no period in the text: the column the claim itself names
            fits = [x for x in V._cells(row) if V.norm_label(x["column"]) == V.norm_label(rec["cell"]["column"])]
        if len(fits) != 1 or rest - _words(fits[0]["column"]):
            return False
        col, v = fits[0], _value(fits[0]["raw"])
        if v is None or abs(v) != n["value"] or (n["neg"] and v > 0) or (arithmetic and n["neg"] != (v < 0)):
            return False
        unit = V._cell_unit({"column": col["column"], "stored": col["raw"], "row_label": row["meta"]["row_label"]}, row)
        size = V._token_unit_scale(text, n)
        said, stated = V._currency_check(n, text, V._cell_amounts(col["raw"], col["column"], row))
        if (V._said_in(n, text, unit) == "other" if unit else size is not None and size[1] != 1) \
                or (said is not None and V._contradicts(said, stated)):
            return False
    if clauses[-1] - _GLUE - (_words(col["column"]) if col and not arithmetic else set()):
        return False                                 # words after the last number may change what it is
    if not arithmetic:
        return True
    for c in calcs:
        want = [V.parse_operand(o["value"]) for o in c["operands"]]
        r = Decimal(c["python_result_exact"])
        ops = [-n["value"] if n["neg"] else n["value"] for n in numbers[:-1]]
        last = numbers[-1]
        if (c["operation"] == "sum" and not left & _MINUS and sorted(ops) == sorted(want)
                or c["operation"] == "difference" and left <= _MINUS and left
                and ops == [V.parse_operand(o["value"]) for role in ("a", "b") for o in c["operands"] if o["role"] == role]) \
                and last["value"] == abs(r) and last["neg"] == (r < 0) \
                and not c["conversions"] and (result is None or _same_unit(last, text, c, own_row, rec)):
            return True
    return False


def _same_unit(n: dict, text: str, calc: dict, row: dict, rec: dict) -> bool:
    """The result is written in the unit of its operands, or without one."""
    unit = V.unit_scale(calc["unit"])
    said, stated = V._currency_check(n, text, V._cell_amounts(str(n["value"]), rec["cell"]["column"], row))
    size = V._token_unit_scale(text, n)
    return not (said is not None and V._contradicts(said, stated)) and (
        V._said_in(n, text, unit) != "other" if unit else size is None or size[1] == 1)


# --- a "no answer" that answers ------------------------------------------------------

def states_facts(answer: str, question: str, evidence: list[str]) -> bool:
    """A sentence that says nothing is missing and shares three or more longer words with one piece of evidence that
    the question does not have: the text gives facts, not a reason for giving none."""
    asked = _words(question)
    have = [{w for w in _words(t) if len(w) > 3} for t in evidence]
    for s in re.split(r"(?<=[.;!?])\s+|\n+", (answer or "").replace(A.OUT_OF_SCOPE_ANSWER, " ")):
        new = {w for w in _words(s) if len(w) > 3} - asked
        if not re.search(r"\b(?:unable|missing|absent|insufficient|unclear|unreadable|lacks?|fails?)\b", s, re.I) \
                and not _ANY_NOT.search(V.norm_quote(s).casefold()) and any(len(new & h) >= 3 for h in have):
            return True
    return False
