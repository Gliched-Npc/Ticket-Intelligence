"""Python verification of the model's answers (Task 5c, S5).

Per answer, in this order:
  1. schema (the caller retries once on failure; the retry is a recorded call)
  2. every cited id exists in the pack AND was in the prompt that was sent;
     unknown ids are removed and flagged
  3. an answer that is not "abstain" and has no valid citation is downgraded
     to "abstain"
  4. every number in the answer text and in the calculation operands must
     appear in a cited chunk after normalisation (thousands separators,
     currency signs, brackets for negatives, unicode minus, trailing zeros);
     a number that does not is flagged (numbers Python computed and numbers
     in the question itself are allowed and marked)
  5. all arithmetic is recomputed in Python with Decimal; Python's result
     replaces the model's, and any difference is flagged
  6. units are taken from the cited table chunks and shown; operands from
     chunks with different units are flagged as mixed units
  7. a cited row or table whose quality class is unresolved or failed gets
     "low-confidence source reading" and both readings; where the readings
     disagree on the cited cell both numbers are shown
  8. instruction message ids must exist; unknown ones are removed and flagged
  9. readback: every cited chunk is fetched again by id from the database
     and its text hash compared with the hash recorded in the pack

Nothing here trusts the model: every check reads the pack and the database.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext

from ticketgate import answer as A
from ticketgate import docmodel as D
from ticketgate import ragstore as R

FLAG_LOW_CONF = "low-confidence source reading"
FLAG_UNCITED = "no valid citation: downgraded to abstain"
FLAG_REDUCED = "reduced evidence"
FLAG_FALLBACK = "fallback model, reduced evidence"

# A number token: optional currency, optional bracket/minus, digits with
# separators, optional decimals, optional % or a scale suffix.
_NUM_TOKEN = re.compile(
    r"(?<![\w.])(?P<neg>[(\-−–])?\s?(?P<cur>[£$€])?\s?(?P<neg2>[(\-−])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<close>\))?(?P<suf>%|bn|m|k|p)?(?![\w])", re.I)
_YEAR_RANGE = re.compile(r"(?<!\d)(\d{4})\s?[-/–]\s?(\d{2,4})(?!\d)")


def _dec(s: str) -> Decimal | None:
    try:
        return Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None


def numbers_in(text: str) -> list[dict]:
    """Every number in text: raw token, absolute Decimal value, sign, suffix.
    Year ranges ("2024-25") are one token and not split into numbers."""
    text = text or ""
    out, spans = [], []
    for m in _YEAR_RANGE.finditer(text):
        out.append({"raw": m.group(0), "value": None, "range": (m.group(1), m.group(2)), "neg": False})
        spans.append(m.span())
    for m in _NUM_TOKEN.finditer(text):
        if any(a <= m.start("num") < b for a, b in spans):
            continue
        v = _dec(m.group("num"))
        if v is None:
            continue
        neg = bool(m.group("neg2")) or (bool(m.group("neg")) and m.group("neg") != "(") or \
            (m.group("neg") == "(" and bool(m.group("close")))
        out.append({"raw": m.group(0).strip(), "value": v.normalize(), "neg": neg,
                    "suffix": (m.group("suf") or "").lower()})
    return out


def number_keys(text: str) -> set:
    """Comparable keys for every number in text (absolute values and ranges)."""
    keys = set()
    for n in numbers_in(text):
        if n["value"] is None:
            a, b = n["range"]
            keys.add(("range", a, b[-2:]))
        else:
            keys.add(("num", n["value"]))
    return keys


def parse_operand(s: str) -> Decimal | None:
    """A model operand string to a signed Decimal. Brackets mean negative.
    A dash or an empty cell is not a number (None)."""
    s = (s or "").strip()
    ns = numbers_in(s)
    vals = [n for n in ns if n["value"] is not None]
    if len(vals) != 1:
        return None
    n = vals[0]
    return -n["value"] if n["neg"] else n["value"]


def compute(op: str, vals: list[Decimal]) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 34
        if op == "add":
            return sum(vals, Decimal(0))
        if op == "subtract":
            if len(vals) < 2:
                raise ValueError("subtract needs at least two operands")
            r = vals[0]
            for v in vals[1:]:
                r -= v
            return r
        if op == "multiply":
            r = Decimal(1)
            for v in vals:
                r *= v
            return r
        if op == "divide":
            if len(vals) != 2:
                raise ValueError("divide needs exactly two operands")
            if vals[1] == 0:
                raise ValueError("division by zero")
            return vals[0] / vals[1]
        if op == "percent_change":
            if len(vals) != 2:
                raise ValueError("percent_change needs exactly two operands (old, new)")
            if vals[0] == 0:
                raise ValueError("percent change from zero")
            return (vals[1] - vals[0]) / vals[0] * 100
    raise ValueError(f"unknown operation {op!r}")


def fmt(d: Decimal, places: int | None) -> str:
    if places is None:
        places = 0 if d == d.to_integral_value() else 4
    q = Decimal(1).scaleb(-places)
    v = d.quantize(q, rounding=ROUND_HALF_EVEN)
    s = f"{v:,.{places}f}"
    return s


def _places_of(raw: str) -> int | None:
    m = re.search(r"\.(\d+)", raw or "")
    return len(m.group(1)) if m else None


def _unit_of(chunk: dict) -> str | None:
    m = chunk["meta"]
    if "unit_raw" in m and m["unit_raw"]:
        return D.clean_text(m["unit_raw"])
    if "unit" in m and m["unit"]:
        return m["unit"]
    return None


def _unit_key(u: str | None) -> str | None:
    if not u:
        return None
    s = u.lower().replace(" ", "")
    for k, pats in (("£000", ("£000", "£'000", "£thousand", "000")), ("£m", ("£m", "million", "£million")),
                    ("£bn", ("£bn", "billion")), ("%", ("%", "percent"))):
        if any(p in s for p in pats):
            return k
    return s


def _cell_readings(chunk: dict, value: Decimal) -> list[dict]:
    """For a row chunk: the primary cells whose value equals |value|, with the
    alternate reading's value in the same column."""
    m = chunk["meta"]
    if "cells" not in m:
        return []
    alt = m["alternate_row"] if "alternate_row" in m else None
    out = []
    for i, cell in enumerate(m["cells"]):
        keys = number_keys(cell["raw"] or "")
        if ("num", abs(value).normalize()) in keys:
            a = None
            if alt is not None and i < len(alt["values"]):
                a = alt["values"][i]
            out.append({"column": cell["column"], "primary": cell["raw"], "alternate": a,
                        "alternate_name": m["alternate"] if "alternate" in m else None,
                        "agree": alt is None or a is None or
                        number_keys(a) == number_keys(cell["raw"] or "")})
    return out


def verify_answers(obj: dict, pack: A.Pack, prompt: str, *, reduced: set, fallback: bool) -> list[dict]:
    """obj: the parsed, schema-valid model output. Returns one verified
    answer per pack question, in pack order."""
    labels = A.label_map(pack)
    in_prompt = {k for k in labels if re.search(r'"id": "' + re.escape(k) + r'"', prompt)}
    by_q = {}
    extra = []
    for a in obj["answers"]:
        if a["qid"] in by_q or a["qid"] not in {q["qid"] for q in pack.questions}:
            extra.append(a["qid"])
            continue
        by_q[a["qid"]] = a
    out = []
    for q in pack.questions:
        flags: list[str] = []
        if q["qid"] not in by_q:
            out.append(_abstain(q, ["no answer returned for this question: abstain"], reduced, fallback))
            continue
        a = dict(by_q[q["qid"]])
        # 2. citations
        cites = []
        for c in a["citations"]:
            if c not in labels:
                flags.append(f"cited id {c} does not exist: removed")
            elif c not in in_prompt:
                flags.append(f"cited id {c} was not in the prompt: removed")
            elif c not in cites:
                cites.append(c)
        a["citations"] = cites
        cited_chunks = {c: pack.chunks[labels[c]] if labels[c] in pack.chunks else
                        _thread_chunk(pack, c) for c in cites}
        # 8. instructions
        inst = []
        for i in a["instructions_applied"]:
            if i["message"] not in {m["id"] for m in pack.thread}:
                flags.append(f"instruction message {i['message']} does not exist: removed")
            else:
                inst.append(i)
        a["instructions_applied"] = inst
        # 3. uncited answer
        if a["status"] != "abstain" and not cites:
            flags.append(FLAG_UNCITED)
            a["status"] = "abstain"
            a["model_answer_withheld"] = a["answer"]
            a["answer"] = ""
        # 5. arithmetic (before the number check, so computed results are known)
        computed: set = set()
        calcs = []
        units_used = set()
        for k, calc in enumerate(a["calculations"]):
            rec = {"description": calc["description"], "operation": calc["operation"],
                   "operands": [], "model_result": calc["result"], "python_result": None,
                   "matches_model": None, "problems": []}
            vals = []
            for op in calc["operands"]:
                v = parse_operand(op["value"])
                o = {"value": op["value"], "chunk": op["chunk"], "parsed": str(v) if v is not None else None}
                if op["chunk"] not in cites:
                    rec["problems"].append(f"operand {op['value']!r} cites {op['chunk']}, which is not a valid citation")
                elif v is not None and ("num", abs(v).normalize()) not in number_keys(cited_chunks[op["chunk"]]["text"]):
                    rec["problems"].append(f"operand {op['value']!r} not found in {op['chunk']}")
                if v is None:
                    rec["problems"].append(f"operand {op['value']!r} is not a single number")
                else:
                    vals.append(v)
                if op["chunk"] in cited_chunks:
                    u = _unit_of(cited_chunks[op["chunk"]])
                    o["unit"] = u
                    units_used.add(_unit_key(u))
                rec["operands"].append(o)
            if len(vals) == len(calc["operands"]) and vals:
                try:
                    r = compute(calc["operation"], vals)
                    places = _places_of(calc["result"])
                    if calc["operation"] in ("percent_change", "divide") and places is None:
                        places = 2
                    rec["python_result"] = fmt(r, places)
                    rec["python_result_exact"] = str(r)
                    mv = parse_operand(calc["result"])
                    rec["matches_model"] = mv is not None and \
                        abs(mv - r) <= Decimal(1).scaleb(-(places or 0)) / 2
                    if not rec["matches_model"]:
                        flags.append(f"calculation {k + 1}: model result {calc['result']!r} differs from "
                                     f"Python {rec['python_result']}: Python's result used")
                        if calc["result"] and calc["result"] in a["answer"]:
                            a["answer"] = a["answer"].replace(calc["result"], rec["python_result"])
                    computed |= number_keys(rec["python_result"]) | number_keys(calc["result"]) \
                        if rec["matches_model"] else number_keys(rec["python_result"])
                except (ValueError, InvalidOperation) as exc:
                    rec["problems"].append(f"not computed: {exc}")
            else:
                rec["problems"].append("not computed: an operand is not a number")
            for p in rec["problems"]:
                flags.append(f"calculation {k + 1}: {p}")
            calcs.append(rec)
        a["calculations"] = calcs
        if len({u for u in units_used if u}) > 1:
            flags.append(f"mixed units in calculations: {sorted(u for u in units_used if u)}")
        # 4. numbers in the answer and operands
        cited_keys = set()
        for ch in cited_chunks.values():
            cited_keys |= number_keys(ch["text"])
        q_keys = number_keys(q["quote"])
        unsupported = []
        for n in numbers_in(a["answer"]):
            key = ("range", n["range"][0], n["range"][1][-2:]) if n["value"] is None else ("num", n["value"])
            if key in cited_keys or key in q_keys or key in computed:
                continue
            unsupported.append(n["raw"])
        for u in unsupported:
            flags.append(f"number not in any cited chunk: {u}")
        a["numbers_unsupported"] = unsupported
        # 6/7. units and source quality
        units, low = [], []
        for c, ch in cited_chunks.items():
            if ch["kind"] in ("table", "table_row"):
                units.append({"citation": c, "unit": _unit_of(ch) or "not stated"})
            if ch["kind"] in ("table", "table_row") and ch["quality_class"] in A.LOW_CONFIDENCE:
                entry = {"citation": c, "quality_class": ch["quality_class"],
                         "table": ch["meta"]["table_key"] if "table_key" in ch["meta"] else None}
                if ch["kind"] == "table_row":
                    m = ch["meta"]
                    entry["row"] = m["row_label"]
                    entry["primary_reading"] = [{"column": x["column"], "value": x["raw"]} for x in m["cells"]]
                    entry["alternate_reading"] = m["alternate_row"]
                    cells = []
                    for n in numbers_in(a["answer"]) + [
                            {"value": parse_operand(o["value"])} for cc in calcs for o in cc["operands"]
                            if o["chunk"] == c]:
                        if n["value"] is not None:
                            cells += _cell_readings(ch, n["value"])
                    seen = set()
                    entry["cited_cells"] = []
                    for x in cells:
                        key = (x["column"], x["primary"])
                        if key not in seen:
                            seen.add(key)
                            entry["cited_cells"].append(x)
                    for x in entry["cited_cells"]:
                        if not x["agree"]:
                            flags.append(f"readings disagree on {c} '{entry['row']}' / {x['column']}: "
                                         f"primary {x['primary']}, {x['alternate_name']} {x['alternate']}")
                else:
                    entry["rows_that_differ"] = ch["meta"]["alternate_differs"] if "alternate_differs" in ch["meta"] else None
                low.append(entry)
            if ch["kind"] == "chart":
                flags.append(f"{c} is a chart or image region that was not read; values come from OCR "
                             f"words in no guaranteed order")
        if low:
            flags.append(f"{FLAG_LOW_CONF}: {', '.join(e['citation'] for e in low)}")
        if q["qid"] in reduced:
            flags.append(FLAG_REDUCED)
        if fallback:
            flags.append(FLAG_FALLBACK)
        a["units"] = units
        a["low_confidence_sources"] = low
        a["flags"] = flags
        a["question"] = q
        out.append(a)
    if extra:
        for a in out:
            a["flags"].append(f"model returned answers for unknown or duplicate qids {extra}: ignored")
            break
    return out


def _thread_chunk(pack: A.Pack, label: str) -> dict:
    m = next(x for x in pack.thread if x["id"] == label)
    return {"kind": "email_message", "text": m["text"], "meta": {}, "quality_class": None,
            "chunk_id": m["chunk_id"], "page_physical": None, "page_printed": None}


def _abstain(q, flags, reduced, fallback) -> dict:
    f = list(flags)
    if q["qid"] in reduced:
        f.append(FLAG_REDUCED)
    if fallback:
        f.append(FLAG_FALLBACK)
    return {"qid": q["qid"], "status": "abstain", "answer": "", "citations": [], "calculations": [],
            "instructions_applied": [], "quality_notes": [], "missing": "no answer returned",
            "numbers_unsupported": [], "units": [], "low_confidence_sources": [], "flags": f,
            "question": q}


def all_abstain(pack: A.Pack, reason: str, *, reduced: set, fallback: bool) -> list[dict]:
    return [_abstain(q, [reason], reduced, fallback) for q in pack.questions]


def readback(conn, user_id: str, ticket_id: str, build_id: str, pack: A.Pack, answers: list[dict]) -> dict:
    """Fetch every cited chunk by id from the database; compare text hashes
    with the pack; attach page physical and printed."""
    labels = A.label_map(pack)
    ids = sorted({labels[c] for a in answers for c in a["citations"]})
    rows = {r["chunk_id"]: r for r in R.read_chunks(conn, user_id, ticket_id, build_id=build_id, ids=ids)} \
        if ids else {}
    expected = {cid: c["text_sha256"] for cid, c in pack.chunks.items()}
    expected.update({m["chunk_id"]: m["text_sha256"] for m in pack.thread})
    report = {"n_cited_chunks": len(ids), "n_read_back": len(rows), "missing": [], "hash_mismatch": []}
    for cid in ids:
        if cid not in rows:
            report["missing"].append(cid)
            continue
        r = rows[cid]
        if D.sha256_text(r["text"]) != r["text_sha256"] or r["text_sha256"] != expected[cid]:
            report["hash_mismatch"].append(cid)
    for a in answers:
        a["citation_details"] = []
        for c in a["citations"]:
            cid = labels[c]
            r = rows[cid] if cid in rows else None
            a["citation_details"].append({
                "citation": c, "chunk_id": cid,
                "readback": "ok" if r is not None and cid not in report["hash_mismatch"] else "FAILED",
                "kind": r["kind"] if r else None,
                "page_physical": r["page_physical"] if r else None,
                "page_printed": r["page_printed"] if r else None,
                "part_id": r["part_id"] if r else None, "message_ref": r["message_ref"] if r else None,
                "table": r["meta"]["table_key"] if r and "table_key" in r["meta"] else None,
                "row": r["meta"]["row_label"] if r and "row_label" in r["meta"] else None,
                "quality_class": r["quality_class"] if r else None})
            if r is None or cid in report["hash_mismatch"]:
                a["flags"].append(f"readback failed for {c}")
    report["ok"] = not report["missing"] and not report["hash_mismatch"]
    return report
