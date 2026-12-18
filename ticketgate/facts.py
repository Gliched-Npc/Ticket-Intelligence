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

Chart readings and figure values are not used: they are model-read and
approximate, so they stay RAG evidence with their approximate label.
"""

from __future__ import annotations

import re

from ticketgate import answer as A
from ticketgate import verify as V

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


def _context(row: dict, cell: dict) -> str:
    m = row["meta"]
    return " ".join([m["row_label"] or "", cell["column"], m["title"] if "title" in m and m["title"] else "",
                     " ".join(m["heading_chain"]) if "heading_chain" in m else ""])


def _row_line(row: dict, cell: dict) -> str | None:
    want = f"{cell['column']}: {cell['raw']}"
    return next((ln.strip() for ln in row["text"].splitlines() if ln.strip() == want), None)


def _alternate_disagrees(row: dict, cell: dict) -> bool:
    alt = row["meta"]["alternate_row"] if "alternate_row" in row["meta"] else None
    if not alt:
        return False
    for col, val in zip(alt["columns"], alt["values"]):
        if V.norm_label(col) == V.norm_label(cell["column"]):
            return V.parse_operand(str(val)) != V.parse_operand(cell["raw"])
    return True                       # the other reading has no such column: not confirmed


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
        label = V._strip_footnote_label(row["meta"]["row_label"] or "")
        if len(label) < 3 or f" {label} " not in qn or len(label) < best_len:
            continue
        cells = [c for c in (row["meta"]["cells"] if "cells" in row["meta"] else [])
                 if c["raw"] and V.parse_operand(c["raw"]) is not None
                 and not c["column"].endswith("header unknown")]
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
    return found[0]


def answer_obj(question: dict, hit: dict, label: str) -> dict:
    """A schema-valid answer for one question, built from its stored cell."""
    row, cell = hit["row"], hit["cell"]
    m = row["meta"]
    unit = m["unit_raw"] or m["unit"] if "unit" in m else None
    text = f"{A.clean(m['row_label'])}, {A.clean(cell['column'])}: {cell['raw']}" + (f" ({unit})" if unit else "")
    ask = [k for k in A.asks_of(question) if A.ask_kind(k) == "deliverable"][0]
    claim = {"text": text, "citation": label, "quote": hit["line"], "value": cell["raw"],
             "value_type": "number", "row_label": m["row_label"], "column_header": cell["column"],
             "period": cell["column"], "sender": "", "date_as_written": ""}
    return {"qid": question["qid"], "status": "answered", "answer": text, "citations": [label],
            "calculations": [], "instructions_applied": [], "quality_notes": [], "missing_evidence": [],
            "asks": [{"ask_id": k["ask_id"], "status": "supported" if k is ask else "not_supported",
                      "claims": [claim] if k is ask else []} for k in A.asks_of(question)],
            "conflicts": []}
