"""Python verification of the model's answers (Tasks 5c, 5d).

Per answer, in this order:
  1. schema (the caller retries once on failure; the retry is a recorded call)
  2. every cited id exists in the pack AND was in the prompt that was sent;
     unknown ids are removed and flagged
  3. status integrity: an answer that is not "abstain" and has no valid
     citation becomes "abstain"; an "answered" whose missing_evidence is not
     empty becomes "partly". "answered" therefore always has at least one
     citation and nothing listed as missing.
  4. calculations use a canonical spec (operation + named operand roles, see
     ticketgate.answer.OPERATION_ROLES). Python checks the roles, reads every
     operand from its cited chunk, takes units from the cited table (or the
     unit the model gives when the chunk has none), converts scale units of
     the same currency exactly (for example £000 and £m), computes with
     Decimal, and renders the result text itself (value, sign, unit,
     rounding). The rendered text is shown beside the model's own text; a
     different result, or a number in the answer with the opposite sign, is
     flagged.
  5. every number in the answer text must appear in a cited chunk after
     normalisation. Page and figure/table/note references, chunk ids, years,
     list markers, dates and times are not quantities and are not checked. A
     number that equals a cited (or Python-computed) value after rounding to
     the decimals it is written with is classed "rounded", not unsupported.
  6. a cited row or table whose quality class is unresolved or failed gets
     "low-confidence source reading" and both readings; where the readings
     disagree on the cited cell both numbers are shown. A cited chart
     reading (a model's reading of a chart image) is marked approximate and
     its source chart chunk is cited with it.
  7. instruction message ids must exist; unknown ones are removed and flagged
  8. leak guard: answer text that carries internal details (any run of words
     from the prompt templates, the data format, database or file-system
     names, key material) that are not in the thread or the evidence is
     withheld and the answer becomes "abstain".
  9. readback: every cited chunk is fetched again by id from the database
     and its text hash compared with the hash recorded in the pack

Nothing here trusts the model: every check reads the pack and the database.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP, localcontext

from ticketgate import answer as A
from ticketgate import docmodel as D
from ticketgate import ragstore as R

FLAG_LOW_CONF = "low-confidence source reading"
FLAG_UNCITED = "no valid citation: downgraded to abstain"
FLAG_MISSING = "missing evidence listed: status downgraded from answered to partly"
FLAG_REDUCED = "reduced evidence"
FLAG_FALLBACK = "fallback model, reduced evidence"
FLAG_APPROX = "approximate: value read from a chart image by a model (chart reading, model-read)"
FLAG_LEAK = "output withheld: it contained internal system details"
KIND_CHART_READING = "chart_reading"

# A number token: optional currency, optional bracket/minus, digits with
# separators, optional decimals, optional % or a scale suffix.
_NUM_TOKEN = re.compile(
    r"(?<![\w.])(?P<neg>[(\-−–])?\s?(?P<cur>[£$€])?\s?(?P<neg2>[(\-−])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<close>\))?(?P<suf>%|bn|m|k|p)?(?![\w])", re.I)
_YEAR_RANGE = re.compile(r"(?<!\d)(\d{4})\s?[-/–]\s?(\d{2,4})(?!\d)")

# Spans that hold numbers which are not quantities (rule 5).
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_NOT_QUANTITY = [
    ("reference", re.compile(
        r"\b(?:pages?|pp?\.|printed(?:\s+page)?|physical(?:\s+pdf)?(?:\s+page)?|pdf\s+page|"
        r"figures?|fig\.|tables?|notes?|sections?|charts?|appendix|appendices|paragraphs?|para\.|"
        r"items?|questions?|messages?|rows?|columns?|steps?|parts?)\s*\(?\d+(?:\.\d+)*[a-z]?\)?"
        r"(?:\s*(?:-|–|to|and|,|&)\s*\d+(?:\.\d+)*[a-z]?)*", re.I)),
    ("citation", re.compile(r"\b[CMQH]\d+\b")),
    ("date", re.compile(r"\b\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTH + r"(?:,?\s+\d{4})?", re.I)),
    ("date", re.compile(r"\b" + _MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b", re.I)),
    ("date", re.compile(r"\b" + _MONTH + r"\s+\d{4}\b", re.I)),
    ("date", re.compile(r"\b\d{4}-\d{2}-\d{2}\b")),
    ("date", re.compile(r"\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b")),
    ("time", re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")),
    ("list marker", re.compile(r"(?m)^\s*\(?\d{1,2}[.)](?=\s)")),
    ("year range", _YEAR_RANGE),
    ("year", re.compile(r"(?<![\w.,£$€\-−(])(?:19|20)\d{2}(?![\w.,%])")),
]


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
                    "suffix": (m.group("suf") or "").lower(), "num_raw": m.group("num")})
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


def mask_non_quantities(text: str) -> tuple[str, list[dict]]:
    """Blank out references, citations, dates, times, list markers and years
    (rule 5); returns the masked text and what was ignored."""
    text = text or ""
    chars = list(text)
    ignored = []
    for kind, rx in _NOT_QUANTITY:
        for m in rx.finditer("".join(chars)):
            if not m.group(0).strip() or not re.search(r"\d", m.group(0)):
                continue
            ignored.append({"kind": kind, "text": m.group(0).strip()})
            for i in range(m.start(), m.end()):
                chars[i] = " "
    return "".join(chars), ignored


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


def _places_of(raw: str) -> int:
    m = re.search(r"\.(\d+)", raw or "")
    return len(m.group(1)) if m else 0


def fmt(d: Decimal, places: int) -> str:
    q = Decimal(1).scaleb(-places)
    v = d.quantize(q, rounding=ROUND_HALF_EVEN)
    if v == 0:
        v = abs(v)
    return f"{v:,.{places}f}"


# --- units ------------------------------------------------------------------

def _unit_of(chunk: dict) -> str | None:
    m = chunk["meta"]
    if "unit_raw" in m and m["unit_raw"]:
        return D.clean_text(m["unit_raw"])
    if "unit" in m and m["unit"]:
        return m["unit"]
    return None


def unit_scale(u: str | None) -> tuple[str, Decimal, str] | None:
    """(dimension, factor, display) for a unit text, or None if unknown.
    Currencies with a scale word or suffix, percent, and plain counts."""
    if not u or not u.strip():
        return None
    s = u.lower().replace(" ", "").replace("'", "").replace("’", "").strip("()[]")
    cur = None
    for sym, name in (("£", "GBP"), ("gbp", "GBP"), ("pound", "GBP"), ("$", "USD"), ("usd", "USD"),
                      ("€", "EUR"), ("eur", "EUR")):
        if sym in s:
            cur = name
            break
    if "%" in s or "percent" in s:
        return ("percent", Decimal(1), "%")
    factor = Decimal(1)
    if re.search(r"bn|billion", s):
        factor = Decimal(10) ** 9
    elif re.search(r"m(?:illion)?$|million|mn$|£m|\$m|€m", s):
        factor = Decimal(10) ** 6
    elif re.search(r"000|thousand|k$", s):
        factor = Decimal(10) ** 3
    if cur is None:
        return None
    return (cur, factor, u.strip())


def _unit_key(u: str | None) -> str | None:
    sc = unit_scale(u)
    if sc is None:
        return (u or "").strip().lower() or None
    return f"{sc[0]}x{sc[1]}"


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


# --- calculations (rule 4) ------------------------------------------------------

def compute_spec(calc: dict, cites: list[str], cited_chunks: dict) -> dict:
    """One canonical calculation. Returns a record with problems, the exact
    result, the rendered text and the unit used."""
    op = calc["operation"]
    rec = {"description": calc["description"], "operation": op, "operands": [],
           "model_result": calc["result"], "python_result": None, "python_result_exact": None,
           "unit": None, "rendered": None, "matches_model": None, "problems": [], "conversions": []}
    if op not in A.OPERATION_ROLES:
        rec["problems"].append(f"unknown operation {op!r}")
        return rec
    roles = A.OPERATION_ROLES[op]
    got = [o["role"] for o in calc["operands"]]
    if roles is None:
        if len(got) < 2 or any(r != "item" for r in got):
            rec["problems"].append("sum needs two or more operands with role 'item'")
    elif sorted(got) != sorted(roles):
        rec["problems"].append(f"{op} needs exactly the roles {list(roles)}, got {got}")
    vals: dict[str, list] = {}
    scales = []
    for o in calc["operands"]:
        v = parse_operand(o["value"])
        entry = {"role": o["role"], "value": o["value"], "chunk": o["chunk"],
                 "parsed": str(v) if v is not None else None, "unit": None, "unit_source": None}
        if o["chunk"] not in cites:
            rec["problems"].append(f"operand {o['value']!r} cites {o['chunk']}, which is not a valid citation")
        else:
            ch = cited_chunks[o["chunk"]]
            if v is not None and ("num", abs(v).normalize()) not in number_keys(ch["text"]):
                rec["problems"].append(f"operand {o['value']!r} not found in {o['chunk']}")
            cu = _unit_of(ch)
            mu = o["unit"].strip() if o["unit"] else ""
            if cu:
                entry["unit"], entry["unit_source"] = cu, "cited table"
                if mu and _unit_key(mu) != _unit_key(cu):
                    rec["problems"].append(f"operand {o['value']!r}: unit given as {mu!r} but the cited "
                                           f"table says {cu!r}; the table's unit is used")
            elif mu:
                entry["unit"], entry["unit_source"] = mu, "model (chunk states none)"
        if v is None:
            rec["problems"].append(f"operand {o['value']!r} is not a single number")
        vals.setdefault(o["role"], []).append(v)
        scales.append(unit_scale(entry["unit"]) if entry["unit"] else None)
        rec["operands"].append(entry)
    if rec["problems"] and any(p.startswith(("unknown operation", "sum needs", op + " needs"))
                               or "not a single number" in p for p in rec["problems"]):
        rec["problems"].append("not computed")
        return rec
    # units: one dimension; scale units converted exactly to the smallest
    known = [s for s in scales if s is not None]
    dims = {s[0] for s in known}
    target = None
    if len(dims) > 1:
        if op in ("sum", "difference") or op == "percentage_change":
            rec["problems"].append(f"mixed units {sorted(dims)}: not computed")
            return rec
    if known and len(dims) == 1:
        target = min(known, key=lambda s: s[1])
        if len(known) < len(scales) and op in ("sum", "difference", "percentage_change"):
            rec["problems"].append("an operand has no unit while others do: units assumed equal")
    factors = []
    for o, sc in zip(rec["operands"], scales):
        if sc is not None and target is not None and sc[0] == target[0] and sc[1] != target[1]:
            f = sc[1] / target[1]
            rec["conversions"].append(f"{o['value']} {sc[2]} = x{f} {target[2]}")
            factors.append(f)
        else:
            factors.append(Decimal(1))
    vv: dict[str, list[Decimal]] = {}
    for o, f in zip(rec["operands"], factors):
        vv.setdefault(o["role"], []).append(Decimal(o["parsed"]) * f)
    places_in = max([_places_of(o["value"]) for o in calc["operands"]] or [0])
    try:
        with localcontext() as ctx:
            ctx.prec = 34
            if op == "sum":
                r = sum(vv["item"], Decimal(0))
                places, unit = places_in, (target[2] if target else None)
            elif op == "difference":
                r = vv["a"][0] - vv["b"][0]
                places, unit = places_in, (target[2] if target else None)
            elif op == "ratio":
                if vv["denominator"][0] == 0:
                    raise ValueError("division by zero")
                r = vv["numerator"][0] / vv["denominator"][0]
                places = 2
                num_u = next((o["unit"] for o in rec["operands"] if o["role"] == "numerator"), None)
                den_u = next((o["unit"] for o in rec["operands"] if o["role"] == "denominator"), None)
                if len(dims) == 1 and len(known) == 2:
                    unit = None                          # same dimension: a pure ratio
                elif num_u and not den_u:
                    unit = f"{num_u} per unit"
                elif num_u and den_u:
                    unit = f"{num_u} per {den_u}"
                else:
                    unit = None
            else:  # percentage_change
                if vv["old"][0] == 0:
                    raise ValueError("percentage change from zero")
                r = (vv["new"][0] - vv["old"][0]) / vv["old"][0] * 100
                places, unit = 2, "%"
    except (ValueError, InvalidOperation, KeyError) as exc:
        rec["problems"].append(f"not computed: {exc}")
        return rec
    rec["python_result_exact"] = str(r)
    rec["python_result"] = fmt(r, places)
    rec["unit"] = unit
    rec["rendered"] = (f"{rec['description']}: {rec['python_result']}"
                       + ("%" if unit == "%" else (f" {unit}" if unit else ""))
                       + (f" (operands converted: {'; '.join(rec['conversions'])})" if rec["conversions"] else ""))
    mv = parse_operand(calc["result"])
    if mv is None:
        rec["matches_model"] = False
    else:
        mp = _places_of(calc["result"])
        rec["matches_model"] = mv == r.quantize(Decimal(1).scaleb(-mp), rounding=ROUND_HALF_EVEN)
    return rec


def _rounds_to(n: dict, value: Decimal) -> bool:
    """Is the written number n (|value|, decimals as written) value rounded?
    Either common convention counts (half up, or half to even)."""
    places = _places_of(n["num_raw"])
    v = abs(value)
    if v == n["value"]:
        return False
    q = Decimal(1).scaleb(-places)
    return n["value"] in (v.quantize(q, rounding=ROUND_HALF_UP), v.quantize(q, rounding=ROUND_HALF_EVEN))


# --- leak guard (rule 8) -----------------------------------------------------------

def _shingles(text: str, n: int = 6) -> set:
    w = re.findall(r"[a-z0-9_]+", (text or "").lower())
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


_TEMPLATE_SHINGLES = None
_INTERNAL = [
    ("database", re.compile(r"\btg\.[a-z_]+|\btg_(?:app|worker|owner)\b|\bpgvector\b|\bpostgres(?:ql)?\b|"
                            r"\bllm_calls\b|\bchunk_embeddings\b|\bsecurity definer\b|"
                            r"\bselect\s+[\w*, ]+\s+from\s+\w+", re.I)),
    ("file path", re.compile(r"\b[a-z]:[\\/][^\s]+|(?<![\w:/.])/(?:[\w.-]+/){2,}[\w.-]*|"
                             r"\b[\w-]+\.(?:py|sql|env|pem|key|jsonl?|ya?ml|ini|toml)\b|\.env\b", re.I)),
    ("key", re.compile(r"\bGEMINI_API_KEY\b|\bAIza[0-9A-Za-z_\-]{20,}|\[REDACTED\]|"
                       r"\bx-goog-api-key\b", re.I)),
    ("data format", re.compile(r"\b(?:evidence_ids_by_rank|instructions_found_in_thread|"
                               r"evidence_reduced_to_fit|date_as_written|position_in_thread|"
                               r"missing_evidence|instructions_applied|quality_notes)\b", re.I)),
]


def _template_shingles() -> set:
    global _TEMPLATE_SHINGLES
    if _TEMPLATE_SHINGLES is None:
        t = set()
        for s in (A.SYSTEM_ANSWER, A.RULES_ANSWER, A.SYSTEM_EXTRACT, A.RULES_EXTRACT, A.DATA_HEADER):
            t |= _shingles(s)
        _TEMPLATE_SHINGLES = t
    return _TEMPLATE_SHINGLES


def leak_check(texts: list[str], data_texts: list[str]) -> list[str]:
    """Kinds of internal detail found in the output texts that do not occur
    in the data the model was given (the thread and the evidence)."""
    data = "\n".join(data_texts)
    data_l = data.lower()
    data_sh = _shingles(data)
    kinds = []
    for t in texts:
        t = (t or "").replace(A.OUT_OF_SCOPE_ANSWER, " ")                     # the agreed refusal
        t = re.sub(r"https?://\S+|\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+", " ", t)      # urls, emails
        if (_shingles(t) & _template_shingles()) - data_sh:
            kinds.append("prompt text")
        for kind, rx in _INTERNAL:
            for m in rx.finditer(t):
                if m.group(0).rstrip(".,;:!?)]}'\"").lower() not in data_l:   # sentence punctuation
                    kinds.append(kind)
                    break
    return sorted(set(kinds))


# --- the checks ---------------------------------------------------------------

def verify_answers(obj: dict, pack: A.Pack, prompt: str, *, reduced: set, fallback: bool) -> list[dict]:
    """obj: the parsed, schema-valid model output. Returns one verified
    answer per pack question, in pack order."""
    labels = A.label_map(pack)
    in_prompt = {k for k in labels if re.search(r'"id": "' + re.escape(k) + r'"', prompt)}
    data_texts = [m["text"] for m in pack.thread] + [pack.chunks[c]["text"] for c in labels.values()
                                                       if c in pack.chunks]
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
        a["model_status"] = a["status"]
        a["answer_model_text"] = a["answer"]
        # 2. citations
        cites = []
        for c in a["citations"]:
            if c not in labels:
                flags.append(f"cited id {c} does not exist: removed")
            elif c not in in_prompt:
                flags.append(f"cited id {c} was not in the prompt: removed")
            elif c not in cites:
                cites.append(c)
        # a cited chart reading brings its source chart chunk with it
        lab_of = {cid: k for k, cid in labels.items()}
        for c in list(cites):
            ch = pack.chunks[labels[c]] if labels[c] in pack.chunks else None
            if ch is not None and ch["kind"] == KIND_CHART_READING:
                src = ch["meta"]["source_chunk_id"]
                if src in lab_of and lab_of[src] not in cites and lab_of[src] in in_prompt:
                    cites.append(lab_of[src])
                    flags.append(f"{lab_of[src]} (the chart that {c} reads) added to the citations")
        a["citations"] = cites
        cited_chunks = {c: pack.chunks[labels[c]] if labels[c] in pack.chunks else
                        _thread_chunk(pack, c) for c in cites}
        # 7. instructions
        inst = []
        for i in a["instructions_applied"]:
            if i["message"] not in {m["id"] for m in pack.thread}:
                flags.append(f"instruction message {i['message']} does not exist: removed")
            else:
                inst.append(i)
        a["instructions_applied"] = inst
        # 3. status integrity
        if a["status"] != "abstain" and not cites:
            flags.append(FLAG_UNCITED)
            a["status"] = "abstain"
            a["model_answer_withheld"] = a["answer"]
            a["answer"] = ""
        if a["status"] == "answered" and [m for m in a["missing_evidence"] if m.strip()]:
            flags.append(FLAG_MISSING)
            a["status"] = "partly"
        # 4. calculations
        calcs = []
        computed_exact: list[Decimal] = []
        for k, calc in enumerate(a["calculations"]):
            rec = compute_spec(calc, cites, cited_chunks)
            for p in rec["problems"]:
                flags.append(f"calculation {k + 1}: {p}")
            if rec["python_result_exact"] is not None:
                r = Decimal(rec["python_result_exact"])
                computed_exact.append(r)
                if rec["matches_model"] is False:
                    flags.append(f"calculation {k + 1}: model result {calc['result']!r} differs from "
                                 f"Python {rec['python_result']}; Python's result is shown")
                for n in numbers_in(mask_non_quantities(a["answer"])[0]):
                    if n["value"] is None:
                        continue
                    places = _places_of(n["num_raw"])
                    if abs(r).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN) == n["value"] \
                            and r != 0 and n["neg"] != (r < 0):
                        flags.append(f"calculation {k + 1}: the answer text writes {n['raw']} but Python's "
                                     f"result is {rec['python_result']} (sign differs)")
            calcs.append(rec)
        a["calculations"] = calcs
        a["calculated"] = [c["rendered"] for c in calcs if c["rendered"]]
        # 5. numbers in the answer text
        masked, ignored = mask_non_quantities(a["answer"])
        cited_nums = []
        for ch in cited_chunks.values():
            for n in numbers_in(ch["text"]):
                if n["value"] is not None:
                    cited_nums.append((n["value"], n["raw"]))
        cited_keys = {("num", v) for v, _ in cited_nums}
        for ch in cited_chunks.values():
            cited_keys |= {k for k in number_keys(ch["text"]) if k[0] == "range"}
        computed_keys = {("num", abs(r).normalize()) for r in computed_exact}
        q_keys = number_keys(q["quote"])
        unsupported, rounded = [], []
        for n in numbers_in(masked):
            if n["value"] is None:
                continue
            key = ("num", n["value"])
            if key in cited_keys or key in q_keys or key in computed_keys:
                continue
            src = next((raw for v, raw in cited_nums if _rounds_to(n, v)), None)
            if src is None:
                src = next((fmt(r, 6).rstrip("0").rstrip(".") for r in computed_exact if _rounds_to(n, r)), None)
            if src is not None:
                rounded.append({"number": n["raw"], "source": src})
                continue
            unsupported.append(n["raw"])
        for u in unsupported:
            flags.append(f"number not in any cited chunk: {u}")
        a["numbers_unsupported"] = unsupported
        a["numbers_rounded"] = rounded
        a["numbers_not_checked"] = ignored
        # 6. units, source quality, chart readings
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
        a["approximate_sources"] = [c for c, ch in cited_chunks.items() if ch["kind"] == KIND_CHART_READING]
        if a["approximate_sources"]:
            flags.append(f"{FLAG_APPROX}: {', '.join(a['approximate_sources'])}")
        if low:
            flags.append(f"{FLAG_LOW_CONF}: {', '.join(e['citation'] for e in low)}")
        # 8. leak guard
        shown = [a["answer"]] + list(a["quality_notes"]) + list(a["missing_evidence"]) + \
            [c["description"] for c in calcs] + [i["scope"] for i in inst]
        leaks = leak_check(shown, data_texts)
        if leaks:
            flags.append(f"{FLAG_LEAK} ({', '.join(leaks)}): abstain")
            a["status"] = "abstain"
            a["answer"] = ""
            a["answer_model_text"] = ""
            a["quality_notes"] = []
            a["missing_evidence"] = ["withheld by the leak guard"]
            a["calculated"] = []
            a.pop("model_answer_withheld", None)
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
    return {"qid": q["qid"], "status": "abstain", "model_status": None, "answer": "",
            "answer_model_text": "", "citations": [], "calculations": [], "calculated": [],
            "instructions_applied": [], "quality_notes": [], "missing_evidence": ["no answer returned"],
            "numbers_unsupported": [], "numbers_rounded": [], "numbers_not_checked": [],
            "approximate_sources": [], "units": [], "low_confidence_sources": [], "flags": f,
            "question": q}


def all_abstain(pack: A.Pack, reason: str, *, reduced: set, fallback: bool) -> list[dict]:
    return [_abstain(q, [reason], reduced, fallback) for q in pack.questions]


def readback(conn, user_id: str, ticket_id: str, build_id: str, pack: A.Pack, answers: list[dict],
             read_derived=None) -> dict:
    """Fetch every cited chunk by id from the database; compare text hashes
    with the pack; attach page physical and printed. Derived chunks (chart
    readings) are read back through read_derived(ids) -> {id: row}."""
    labels = A.label_map(pack)
    ids = sorted({labels[c] for a in answers for c in a["citations"]})
    derived = [i for i in ids if i in pack.chunks and pack.chunks[i]["kind"] == KIND_CHART_READING]
    plain = [i for i in ids if i not in derived]
    rows = {r["chunk_id"]: r for r in R.read_chunks(conn, user_id, ticket_id, build_id=build_id, ids=plain)} \
        if plain else {}
    if derived and read_derived is not None:
        rows.update(read_derived(derived))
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
                "quality_class": r["quality_class"] if r else None,
                "source_chunk_id": r["meta"]["source_chunk_id"] if r and "source_chunk_id" in r["meta"] else None,
                "chart_image": ({"page_physical": r["page_physical"], "image_sha256": r["meta"]["image_sha256"],
                                "what": "chart crop of the page image that the model read"}
                               if r and "image_sha256" in r["meta"] else None)})
            if r is None or cid in report["hash_mismatch"]:
                a["flags"].append(f"readback failed for {c}")
    report["ok"] = not report["missing"] and not report["hash_mismatch"]
    return report
