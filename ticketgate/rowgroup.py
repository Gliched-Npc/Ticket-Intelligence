"""Does a stored table prove that a row stands in the group a claim names?

A group is a row of names only above its rows ("Staff"), or a total row below them ("Total staff"). Proof is
  - the nearest such heading above, with no total, result or unnamed row in between; or
  - the first total below, with no heading in between, when that heading above has the same name, or when the printed
    numbers add up to the total only with this row counted in.
Without proof the answer is no: a total printed below a row need not include it.
"""

from __future__ import annotations

import re
from decimal import Decimal

from ticketgate import claimcheck as CC
from ticketgate import docmodel as D
from ticketgate import verify as V

_TOTAL = re.compile(r"\b(?:grand |sub ?)?totals?\b")         # on norm_label text: "Sub-total" is "sub total"
_RESULT = re.compile(r"net\b")                               # "Net assets" under the liabilities is not one of them
# Words that only say "stands in that group". Any other word (not, except, exceeds) may change the statement.
_BELONGS = frozenset("belong belongs belonging part member included listed grouped classified classed categorised categorized "
                     "reported presented placed shown sits falls fall stands appears comes counted counts within under into "
                     "inside group category section heading subheading subtotal block row rows line item entry column table "
                     "component one".split())
_HOLDS = frozenset("includes include contains contain covers cover".split())     # the group must come first


def _label(row: dict) -> str:
    return V.norm_label(row["meta"]["row_label"] or "")


def _name(label: str) -> str:
    """The group a label names: "total staff" and "staff total" name "staff"; "total" names none."""
    return re.sub(r"^(?:for|of) (?:the )?", "", " ".join(_TOTAL.sub(" ", label).split()))


def _kinds(cell: dict) -> list:
    return cell["kinds"] if "kinds" in cell and cell["kinds"] else []


def _kind(row: dict) -> str:
    """total | heading (a name, no cell with anything in it) | item | unknown (no name, or a cell that was not read)."""
    label, cells = _label(row), V._cells(row)
    if not label or not cells:
        return "unknown"
    if _TOTAL.search(label):
        return "total"
    if any((x["raw"] or "").strip() for x in cells):
        return "item"
    unread = any("unverified" in _kinds(x) for x in cells) or (
        "quality_flags" in row and "unread_marks" in (row["quality_flags"] or []))
    return "unknown" if unread else "heading"


def _amount(cell: dict) -> Decimal | None:
    """The cell's number, 0 for a dash or a blank, None when it cannot be added up."""
    if V.is_dash(cell["raw"]) or (cell["raw"] is None and "empty" in _kinds(cell)):
        return Decimal(0)
    return CC._value(cell["raw"])


def _runs(items: list[dict], total: dict, c: int) -> dict[int, bool]:
    """The starts s for which items[s:] add up to the total in column c -> whether to the last printed digit.
    Every printed number is rounded by at most half its last digit, so the real start is never missed."""
    cells = [V._cells(r)[c] for r in [*items, total]]
    amounts = [_amount(x) for x in cells]
    if None in amounts or not amounts[-1]:
        return {}
    unit = Decimal(1).scaleb(-min(V._places_of(x["raw"]) for x, a in zip(cells, amounts) if a))
    out, acc = {}, Decimal(0)
    for s in range(len(items) - 1, -1, -1):
        acc += amounts[s]
        off = abs(acc - amounts[-1])
        if off <= unit * (len(items) - s + 1) / 2:
            out[s] = off <= unit
    return out


def _counted_in(items: list[dict], row: dict, total: dict) -> bool:
    """Some column adds up only with the row counted in, and no column adds up only without it."""
    at = next((k for k, r in enumerate(items) if r is row), None)
    if at is None or len({len(V._cells(r)) for r in [*items, total]}) != 1:
        return False
    runs = [x for x in (_runs(items, total, c) for c in range(len(V._cells(total)))) if x]
    return not any(min(x) > at for x in runs) and any(max(x) <= at and any(x.values()) for x in runs)


def _in_order(rows: list[dict]) -> bool:
    """No row is missing between the first and the last one."""
    return all("row_index" in r["meta"] for r in rows) and all(
        b["meta"]["row_index"] == (a["meta"]["row_index"] + 1 if a["meta"]["table_chunk_id"] == b["meta"]["table_chunk_id"]
                                   else 0) for a, b in zip(rows, rows[1:]))


def groups_of(row: dict, rows: list[dict]) -> set[str]:
    """The labels (norm_label) of the groups the row provably stands in. rows: all rows of its table, in order."""
    at = next((k for k, r in enumerate(rows) if r["chunk_id"] == row["chunk_id"]), None)
    if at is None or not _in_order(rows):
        return set()
    row, kinds = rows[at], [_kind(r) for r in rows]
    if kinds[at] != "item":
        return set()
    up = next((k for k in range(at - 1, -1, -1) if kinds[k] != "item"), None)
    down = next((k for k in range(at + 1, len(rows)) if kinds[k] != "item"), None)
    heading = _label(rows[up]) if up is not None and kinds[up] == "heading" else None
    total = _label(rows[down]) if down is not None and kinds[down] == "total" and _name(_label(rows[down])) else None
    if heading and total and _name(total) == heading:
        return {heading, total}
    out = set()
    if heading and not any(_RESULT.match(_label(r)) for r in rows[up + 1:at + 1]):
        out.add(heading)
    if total:
        # the total before may be carried into this one; a heading or an unnamed row is no amount to add
        first = 0 if up is None else up if kinds[up] == "total" else up + 1
        items = [r for r in rows[first:down] if not D.SUB_ROW.search(D.clean_text(r["meta"]["row_label"]))]
        if _counted_in(items, row, rows[down]):
            out |= {total, _name(total)}
    return out


def states_group(cl: dict, cell: dict, row: dict, rows: list[dict]) -> bool:
    """The claim's value is a group the row provably stands in, and its text says that and nothing else: it names no
    other row or group, no other number or period, and has no word that is not accounted for."""
    value, own = V.norm_label(cl["value"]), groups_of(row, rows)
    if value not in own:
        return False
    here = {_label(row), V.norm_label(cell["column"])} - {""}
    others = {x for r in rows for x in (_label(r), _name(_label(r))) if x}
    names = sorted(own | here | others, key=len, reverse=True)
    rx = re.compile(r"(?<!\w)(?:" + "|".join(r"[\W_]+".join(map(re.escape, n.split())) for n in names) + r")(?!\w)")
    text = V.norm_quote(V.join_spaced(cl["text"])).casefold()
    found = [V.norm_label(m.group(0)) for m in rx.finditer(text)]
    rest = rx.sub(" it ", text)                       # a word, or "(16)" would then open the line like a list number
    if not set(found) <= own | here or not any(f in own and _name(f) == _name(value) for f in found):
        return False
    words = CC._words(rest)
    if words & _HOLDS and found[0] not in own:
        return False
    near = [cell["column"], *CC._around(row)]
    amount = CC._value(cell["raw"])
    return (words <= CC._GLUE | CC._MONEY | _BELONGS | _HOLDS | set().union(*map(CC._words, near))
            and V._period_tokens(rest) <= V._period_tokens(" | ".join(near))
            and all(amount is not None and n["value"] == abs(amount) for n in V._quantities(rest)))
