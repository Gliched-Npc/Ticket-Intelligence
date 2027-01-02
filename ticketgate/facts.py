"""Database-first answers: a question that asks for one stored value is
answered from the table cells already in the database, before RAG.

The table_row chunks of the sealed build (read through the access-checked
functions, see ragstore) carry each cell with its row label, column header,
table, page and quality. A question qualifies when it asks for one thing,
is not a reasoning request (explain, compare, calculate, ...), names a row
label as a whole phrase, names nothing the cell's table does not (every
content word of the question is in the row label, column, table title or
section headings, so "total revenue" never takes the Total of a cost
table), and names the period of exactly one column (or the
row has one numeric column). Every matching row in every table must give the
same value; anything ambiguous, unread or disputed between readings goes to
RAG. The answer is a claim citing the cell, and it is still checked by
verify.verify_answers like any model answer; only a clean "answered" result
is delivered from the database.

A question worded unlike the table goes on to a second step: hybrid retrieval
finds the likely tables, the model names one cell of them (pick_prompt) and
Python copies its number and unit (hit_from_pick, answer_obj). The model never
gives the number. The year in the question must be the cell's own year, the
answer passes the same checks, and RAG must reach the same number on its own
(same_number): the model sometimes names a wrong cell. When RAG adds other numbers,
its first one must be the cell's, its answer clean and the question about this one
figure (same_main_number); RAG's text is then kept under the database answer.
Anything else stays with RAG.

Chart readings and figure values are not used: they are model-read and
approximate, so they stay RAG evidence with their approximate label.
"""

from __future__ import annotations

import math
import re

from ticketgate import answer as A
from ticketgate import docmodel as D
from ticketgate import verify as V
from ticketgate.retrieve import _FILLER

DELIVERY_DATABASE = "database"
DELIVERY_RAG = "rag"

# A question with one of these words asks for reasoning, not one stored value.
_NOT_LOOKUP = re.compile(
    r"\b(explain\w*|why|how|distinguish\w*|compar\w*|calculat\w*|chang\w*|differen\w*|reconcil\w*|"
    r"describ\w*|summar\w*|list|increas\w*|decreas\w*|grow\w*|growth|ratio|percentage|between|versus|"
    r"vs|trend\w*|or|each|all|whether|if)\b", re.I)
_PERIOD = re.compile(r"\b(?:19|20)\d{2}(?:\s*[-/–]\s*\d{2,4})?\b|\b[QH][1-4]\b", re.I)
_CLEAN_QUALITY = ("agreed", "stage1_only", "stage1_selected", "stage2_selected")
_ASKING = frozenset("were give state please report reported value figure amount shown show tell much many "
                    "level stated recorded".split())


def _stems(text: str) -> set:
    return {w[:-1] if w.endswith("s") else w for w in A._content_words(text)} - _ASKING


def _names(row: dict) -> list[str]:
    """The name of a row: its first column, and the next ones where that column does not tell the rows apart."""
    m = row["meta"]
    return [x for x in [m["row_label"], *(m["also_named"] if "also_named" in m else [])] if x]


def _context(row: dict, cell: dict) -> str:
    m = row["meta"]
    return " ".join([*_names(row), cell["column"], m["title"] if "title" in m and m["title"] else "",
                     " ".join(m["heading_chain"]) if "heading_chain" in m else ""])


def _row_line(row: dict, cell: dict) -> str | None:
    want = f"{cell['column']}: {cell['raw']}"
    return next((ln.strip() for ln in row["text"].splitlines() if ln.strip() == want), None)


def _alternate_disagrees(row: dict, cell: dict) -> bool:
    alt = row["meta"]["alternate_row"] if "alternate_row" in row["meta"] else None
    if not alt:
        return False
    # The other reading got no value of this row at all ("[no value read]"): nothing it says differs. Enough when every cell
    # of the row has a value, so none can stand in the wrong column, and the numbers of the table are the printed ones.
    if all(v == "[no value read]" for v in alt["values"]) and all(c["raw"] for c in row["meta"]["cells"]) \
            and "every number checked against the print" in row["quality_flags"]:
        return False
    for col, val in zip(alt["columns"], alt["values"]):
        if V.norm_label(col) == V.norm_label(cell["column"]):
            return V.parse_operand(str(val)) != V.parse_operand(cell["raw"])
    # No column of that name. The other reading may have cut it short ("Whole group" for "31 March 2031 Whole
    # group"). It is this column when it stands in the same place, or when the short name fits no other.
    cells = row["meta"]["cells"]
    names = [set(V.norm_label(c["column"]).split()) for c in cells]
    here = next((k for k, c in enumerate(cells) if c is cell), None)
    found = []
    for j, (col, val) in enumerate(zip(alt["columns"], alt["values"])):
        fits = [k for k, name in enumerate(names) if (short := set(V.norm_label(col).split())) and short <= name]
        if here in fits and (len(fits) == 1 or j == here and len(alt["columns"]) == len(cells)):
            found.append(V.parse_operand(str(val)))
    return not found or any(v != V.parse_operand(cell["raw"]) for v in found)      # not found: not confirmed


def _names_another(question: str, hit: dict, chunks: dict) -> bool:
    """Does the question also name another row of the cell's table, or another column of its row?
    One cell would then answer only a part of it."""
    row, cell = hit["row"], hit["cell"]
    own = {V._strip_footnote_label(x) for x in _names(row)}
    rest = f" {V.norm_label(question)} "
    for name in sorted({*own, V.norm_label(cell["column"])}, key=len, reverse=True):
        rest = rest.replace(f" {name} ", " | ")
    for other in chunks.values():
        if other["kind"] == "table_row" and other["meta"]["table_key"] == row["meta"]["table_key"] \
                and any(c["raw"] for c in other["meta"]["cells"]):
            if any(_stems(x) and x not in own and f" {x} " in rest for x in map(V._strip_footnote_label, _names(other))):
                return True
    return any((_stems(c["column"]) - _stems(cell["column"])) & _stems(rest) for c in row["meta"]["cells"])


def lookup(question: dict, chunks: dict) -> dict | None:
    """The one stored cell a question asks for, or None (then RAG answers).
    Returns {"chunk_id", "row", "cell", "line"}."""
    asks = [k for k in A.asks_of(question) if A.ask_kind(k) == "deliverable"]
    q = question["quote"]
    if len(asks) != 1 or _NOT_LOOKUP.search(q):
        return None
    qn = f" {V.norm_label(q)} "
    qperiods = [V.norm_period(p) for p in _PERIOD.findall(q)]
    qwords = _stems(q)
    best_len, found = 0, []
    for cid, row in chunks.items():
        if row["kind"] != "table_row" or row["quality_class"] not in _CLEAN_QUALITY:
            continue
        label = max((x for x in map(V._strip_footnote_label, _names(row)) if f" {x} " in qn), key=len, default="")
        if len(label) < 3 or len(label) < best_len:
            continue
        cells = [c for c in (row["meta"]["cells"] if "cells" in row["meta"] else [])
                 if c["raw"] and V.parse_operand(c["raw"]) is not None
                 and not c["column"].endswith("header unknown")]
        if " note " not in qn and " notes " not in qn:           # the number of a note is no amount
            cells = [c for c in cells if not D.NOTE_COLUMN.fullmatch(c["column"])]
        if qperiods:
            cells = [c for c in cells if all(f" {p} " in f" {V.norm_period(c['column'])} " for p in qperiods)]
        if cells and not qwords <= _stems(_context(row, cells[0])):
            continue                  # the question names something this table does not
        if len(cells) != 1 or _alternate_disagrees(row, cells[0]):
            if len(label) > best_len:
                best_len, found = len(label), [None]     # the best-named row cannot give one value
            elif len(label) == best_len:
                found.append(None)
            continue
        line = _row_line(row, cells[0])
        hit = {"chunk_id": cid, "row": row, "cell": cells[0], "line": line} if line else None
        if len(label) > best_len:
            best_len, found = len(label), [hit]
        else:
            found.append(hit)
    if not found or any(h is None for h in found):
        return None
    if len({V.parse_operand(h["cell"]["raw"]) for h in found}) != 1:
        return None                   # same row and period, different values in different tables
    if _count_in_money(question["quote"], found[0]["row"], found[0]["cell"]) or _names_another(q, found[0], chunks):
        return None
    return found[0]


# --- rows found by their own name -------------------------------------------------------------

NAMED_ROWS = 3           # rows per question added to what retrieval found
SECOND_LOOK_ROWS = 8     # the same when the first look gave no answer; always giving 8 made two right answers wrong


def _name_words(text: str) -> set:
    """Unlike _stems, short words count: "net", "tax" and "due" tell rows apart."""
    words = {w for w in re.findall(r"[a-z]{2,}", text.lower()) if w not in _FILLER and w not in _ASKING}
    return {w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words}


def row_names(chunks: dict) -> list[tuple[dict, set]]:
    """(row chunk, words of its name) for every table row that holds a value."""
    out = [(c, _name_words(" ".join(_names(c)))) for c in chunks.values()
           if c["kind"] == "table_row" and "cells" in c["meta"] and any(x["raw"] for x in c["meta"]["cells"])]
    return [(c, w) for c, w in out if w]


def named_rows(queries: list[str], names: list[tuple[dict, set]], limit: int = NAMED_ROWS) -> list[str]:
    """Ids of the rows whose name is best covered by one of the queries, rare words counting more.
    Retrieval ranks a row by its whole text, where the column names are repeated in every row of a wide
    table, so a row can lose to tables that only mention its name in their headings."""
    df: dict[str, int] = {}
    for _, words in names:
        for w in words:
            df[w] = df[w] + 1 if w in df else 1

    def weight(words: set) -> float:
        return sum(math.log(1 + len(names) / df[w]) for w in words)
    wanted = [_name_words(q) for q in queries]
    scored = []
    for c, words in names:
        best = max((weight(words & q) ** 2 for q in wanted if words & q), default=0.0) / weight(words)
        if best > 0:
            scored.append((-best, c["page_physical"] or 0, c["meta"]["row_index"] if "row_index" in c["meta"] else 0, c["chunk_id"]))
    return [cid for *_, cid in sorted(scored)[:limit]]


# --- the model names the cell -------------------------------------------------------------

MAX_TABLES = 8           # tables shown per question, in the order retrieval ranked them
MAX_ROWS = 80            # shortcut: rows after this are not offered; raise it if long tables are missed
VALUE_MARK = "{value}"

PICK_SCHEMA = {
    "type": "object",
    "properties": {"picks": {"type": "array", "items": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in ("qid", "table", "row", "column", "sentence")},
        "required": ["qid", "table", "row", "column", "sentence"]}}},
    "required": ["picks"]}


def candidate_tables(ids: list[str], chunks: dict) -> list[dict]:
    """The stored tables of the ranked evidence (a row or a whole table), best first."""
    keys: list[str] = []
    for cid in ids:
        c = chunks[cid] if cid in chunks else None
        if c is None or c["kind"] not in ("table", "table_row"):
            continue
        k = D.table_id(c)
        if k not in keys:
            keys.append(k)
    rows: dict[str, list] = {k: [] for k in keys}
    for c in chunks.values():
        if c["kind"] == "table_row" and c["quality_class"] in _CLEAN_QUALITY and "table_chunk_id" in c["meta"] \
                and D.table_id(c) in rows and "cells" in c["meta"] and c["meta"]["cells"]:
            rows[D.table_id(c)].append(c)
    marked = D.group_tables(chunks)
    out = [{"key": k, "rows": sorted(rows[k], key=lambda r: (r["page_physical"] or 0, r["meta"]["row_index"]))[:MAX_ROWS],
            "group": D.covers_group(rows[k][0], marked)} for k in keys if rows[k]]
    return out[:MAX_TABLES]


def pick_prompt(questions: list[dict], tables_of: dict, tables: list[dict]) -> str:
    """tables_of: qid -> table ids ("T1" is tables[0])."""
    shown = []
    both = len({t["group"] for t in tables}) == 2
    for n, t in enumerate(tables, 1):
        m = t["rows"][0]["meta"]
        shown.append({
            "table": f"T{n}", "title": A.clean(m["title"] or ""), "section": [A.clean(h) for h in m["heading_chain"]],
            "page": t["rows"][0]["page_physical"], "unit": m["unit_raw"] or m["unit"] or "not stated",
            **({"scope": "group" if t["group"] else "not marked as group"} if both else {}),
            "columns": {f"c{i}": A.clean(c["column"]) for i, c in enumerate(m["cells"], 1)},
            "rows": [{"row": f"r{i}", "label": A.clean(r["meta"]["row_label"] or ""),
                      "values": {f"c{j}": c["raw"] for j, c in enumerate(r["meta"]["cells"], 1) if c["raw"]}}
                     for i, r in enumerate(t["rows"], 1)]})
    data = {"questions": [{"qid": q["qid"], "text": q["quote"], "tables": tables_of[q["qid"]]} for q in questions],
            "tables": shown}
    return "TASK: pick_cell\n" + A.RULES_PICK + "\n\n" + A._data_block(data)


_YEARS = re.compile(r"\b((?:19|20)\d{2})(?:\s*[-/–]\s*(\d{2,4})\b)?")
_PART = re.compile(r"\b[qh][1-4]\b")


def _periods(text: str) -> set[tuple[int, bool]]:
    """(year it ends in, is it a financial year) for every year in a text: "2030/31" and "2031"."""
    out = set()
    for a, b in _YEARS.findall(text):
        end = int(b) if len(b) == 4 else int(a[:2] + b) if len(b) == 2 else int(a)
        out.add((end, True) if b and end == int(a) + 1 else (int(a), False))
        if b and end != int(a) + 1:
            out.add((end, False))
    return out


def _count_in_money(q: str, row: dict, cell: dict) -> bool:
    return V.count_not_money(q, V._cell_unit(
        {"column": cell["column"], "stored": cell["raw"], "row_label": row["meta"]["row_label"]}, row))


def _period_problem(q: str, row: dict, cell: dict) -> str | None:
    """Why the cell is not (certainly) of the period the question names, or None."""
    m = row["meta"]
    want = _periods(q)
    if len(want) > 1:
        return "the question names more than one year"
    parts = set(_PART.findall(V.norm_period(q)))
    where = V.norm_period(" ".join([cell["column"], m["row_label"] or "", m["title"] or ""]))
    if parts - set(_PART.findall(where)) or (parts and not parts >= set(_PART.findall(V.norm_period(cell["column"])))):
        return "the quarter or half year is not the cell's"
    if not want:
        years = {frozenset(_periods(c["column"])) for c in m["cells"]} - {frozenset()}
        return "the question names no year and the table has several" if len(years) > 1 else None
    ((year, financial),) = want
    # the nearest name that has a year decides: the column, the row, the title, the section
    for name in (cell["column"], m["row_label"] or "", m["title"] or "", " ".join(m["heading_chain"])):
        got = _periods(name)
        if not got:
            continue
        if len(got) > 1:
            return "the cell's year is not certain"
        ((y, fin),) = got
        # "2029/30" is the year that ends in 2030; "in 2030" is not certainly "2029/30"
        return None if y == year and (financial or not fin) else "the cell is of another year"
    return "no year is printed for the cell"


def hit_from_pick(question: dict, pick: dict, tables: list[dict]) -> tuple[dict | None, str | None]:
    """(hit as from lookup, None) or (None, why this question goes to RAG)."""
    ids = [re.fullmatch(p + r"(\d+)", pick[k].strip()) for p, k in (("T", "table"), ("r", "row"), ("c", "column"))]
    if not all(ids):
        return None, "no cell named"
    t, r, c = (int(i.group(1)) - 1 for i in ids)
    if t < 0 or t >= len(tables) or r < 0 or r >= len(tables[t]["rows"]):
        return None, "the named cell does not exist"
    row = tables[t]["rows"][r]
    if c < 0 or c >= len(row["meta"]["cells"]):
        return None, "the named cell does not exist"
    cell = row["meta"]["cells"][c]
    if not cell["raw"] or V.parse_operand(cell["raw"]) is None or cell["column"].endswith("header unknown"):
        return None, "the cell has no number or no column name"
    if _alternate_disagrees(row, cell):
        return None, "the two readings of the cell differ"
    why = _period_problem(question["quote"], row, cell) or (
        "a count is asked and the table is in money" if _count_in_money(question["quote"], row, cell) else None)
    line = _row_line(row, cell)
    if why or not line:
        return None, why or "the cell is not in the row's text"
    column = [x["meta"]["cells"][c]["raw"] or "" if c < len(x["meta"]["cells"]) else "" for x in tables[t]["rows"]]
    return {"chunk_id": row["chunk_id"], "row": row, "cell": cell, "line": line, "sentence": pick["sentence"],
            "sign": _column_sign(column, r)}, None


_SIGNS = {"GBP": "£", "USD": "$", "EUR": "€", "JPY": "¥", "INR": "₹"}


def _column_sign(column: list[str], r: int) -> str:
    """The currency sign of a column that prints it only on its first and last
    amounts (the nearest signs above and below row r, when they are the same)
    or alone in a row under the column names."""
    alone = [x.strip() for x in column[:r] if re.fullmatch(r"\s*[£$€¥₹]\s*", x)]
    if alone:                                # a row of bare signs under the column names
        return alone[-1]
    above, below = ("".join(re.findall(r"[£$€¥₹]", " ".join(x))) for x in (column[:r], column[r + 1:]))
    return above[-1] if above and below and above[-1] == below[0] else ""


def shown_value(row: dict, cell: dict, column_sign: str = "") -> str:
    """The cell's digits as printed, with its currency and size: "£(810) thousand"."""
    raw = A.clean(cell["raw"])
    unit = V._cell_unit({"column": cell["column"], "stored": raw, "row_label": row["meta"]["row_label"]}, row)
    sign = "".join(re.findall(r"[£$€¥₹]", raw))[:1]
    if not sign and unit and unit[0] in _SIGNS:
        sign = _SIGNS[unit[0]]
    if not sign and not re.search(r"[%A-Za-z]", raw) and not V._OWN_MEASURE.search(
            f"{row['meta']['row_label'] or ''} {cell['column']}") and (unit is None or unit[0] == "count"):
        sign = column_sign
    size = V.SIZE_WORDS[int(unit[1])] if unit and int(unit[1]) in V.SIZE_WORDS else ""
    return (sign + re.sub(r"\s*[£$€¥₹]\s*", "", raw) + " " + size).strip()


_SIZE_WORD = r"(?:\s*(?:k|m|bn|thousands?|millions?|billions?|[£$€¥₹]\s?'?000s?)\b)*"


def _numbers_against(rag: dict, hit: dict) -> list[tuple[dict, bool]]:
    """Every number the RAG answer states, in order, and whether it is the cell's."""
    m, cell = hit["row"]["meta"], hit["cell"]
    v = abs(V.parse_operand(cell["raw"]))
    unit = V._cell_unit({"column": cell["column"], "stored": cell["raw"], "row_label": m["row_label"]}, hit["row"])
    full = v * unit[1] if unit else v
    said = V._quantities(rag["answer"])

    def same(n: dict) -> bool:
        size = V._token_unit_scale(rag["answer"], n)
        if size is not None and size[1] != 1:
            return abs(n["value"]) * size[1] == full
        return abs(n["value"]) in (v, full)
    return [(n, same(n)) for n in said]


def same_number(rag: dict, hit: dict) -> bool:
    """Does the RAG answer state the cell's number, and no other number?"""
    said = _numbers_against(rag, hit)
    return rag["status"] != "abstain" and bool(said) and all(ok for _, ok in said)


_SEVERAL = re.compile(r"\b(?:both|each|every|all|respectively)\b", re.I)


def _asks_more(question: str, sentence: str) -> bool:
    """Does the question name something the sentence around the one number leaves out ("the Estimate and the saving")?
    A sentence in other words counts as well: the RAG answer, shown instead, is complete and checked."""
    def words(text: str) -> set:
        return {w[:-1] if w.endswith("s") else w for w in re.findall(r"[a-z]{3,}", text.lower())
                if w not in _FILLER and w not in _ASKING}
    return bool(_SEVERAL.search(question)) or not words(question) <= words(sentence)


def same_main_number(question: str, rag: dict, hit: dict) -> bool:
    """Is the cell's number the first one of a clean RAG answer (numbers repeated from the question aside),
    does the database have a clear sentence for it, and is it all the question asks for?
    An answer with a warning, a conflict or a weak source is not clean: its other numbers may matter."""
    if rag["status"] != "answered" or any(rag[k] for k in ("flags", "conflicts", "approximate_sources",
                                                             "low_confidence_sources")) \
            or clear_sentence(question, hit) is None or _asks_more(question, hit["sentence"]):
        return False
    asked = {abs(n["value"]) for n in V._quantities(question)}
    said = [ok for n, ok in _numbers_against(rag, hit) if ok or abs(n["value"]) not in asked]
    return bool(said) and said[0]


_SCOPE = re.compile(r"\b(?:non-?|un)?consolidated\b", re.I)


def clear_sentence(question: str, hit: dict) -> str | None:
    """The model's sentence with the stored number in it, or None when it has no single place for the number,
    states another number (the checks refuse one the cell does not have), or says "(un)consolidated" where
    neither question nor table does."""
    value, s = shown_value(hit["row"], hit["cell"], hit["sign"]), A.clean(hit["sentence"])
    if VALUE_MARK not in s:                  # the model copied the number itself: its place is taken by the stored one
        digits = re.escape(re.sub(r"[^\d.,]", "", hit["cell"]["raw"]).strip(".,"))
        s, n = re.subn(rf"(?:[-(−]\s?)?(?<![\d.,]){digits}(?![\d]|[.,]\d)\)?%?", VALUE_MARK, s)
        s = s if n == 1 else ""
    s = re.sub(r"[£$€¥₹]\s*" + re.escape(VALUE_MARK), VALUE_MARK, s)
    s = re.sub(re.escape(VALUE_MARK) + _SIZE_WORD, VALUE_MARK, s, flags=re.I)
    if re.search(r"[£$€¥₹]", value):
        s = re.sub(re.escape(VALUE_MARK) + r"\s+(?:dollars|pounds|euros|yen|rupees)\b", VALUE_MARK, s, flags=re.I)
    rest = s.replace(VALUE_MARK, " ")
    known = {w.lower() for w in _SCOPE.findall(question + " " + _context(hit["row"], hit["cell"]))}
    if s.count(VALUE_MARK) == 1 and not V._quantities(rest) and "{" not in rest and rest.strip(" .") \
            and {w.lower() for w in _SCOPE.findall(rest)} <= known:
        return s.replace(VALUE_MARK, value)
    return None


def _plain_sentence(row: dict, cell: dict, sign: str) -> str:
    return f'The report gives {shown_value(row, cell, sign)} for "{A.clean(", ".join(_names(row)))}" ({A.clean(cell["column"])}).'


def answer_obj(question: dict, hit: dict, label: str) -> dict:
    """A schema-valid answer for one question, built from its stored cell."""
    row, cell = hit["row"], hit["cell"]
    m = row["meta"]
    # the model named the cell and worded the sentence around its value; a direct lookup has a fixed sentence
    text = (clear_sentence(question["quote"], hit) or _plain_sentence(row, cell, hit["sign"])) if "sentence" in hit \
        else _plain_sentence(row, cell, "")
    ask = [k for k in A.asks_of(question) if A.ask_kind(k) == "deliverable"][0]
    claim = {"text": text, "citation": label, "quote": hit["line"], "value": cell["raw"],
             "value_type": "number", "row_label": m["row_label"], "column_header": cell["column"],
             "period": cell["column"], "sender": "", "date_as_written": ""}
    return {"qid": question["qid"], "status": "answered", "answer": text, "citations": [label],
            "calculations": [], "instructions_applied": [], "quality_notes": [], "missing_evidence": [],
            "asks": [{"ask_id": k["ask_id"], "status": "supported" if k is ask else "not_supported",
                      "claims": [claim] if k is ask else []} for k in A.asks_of(question)],
            "conflicts": []}
