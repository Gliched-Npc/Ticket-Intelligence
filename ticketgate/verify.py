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
from ticketgate.lanes import FLAG_PREFIX as AMBER_FLAG_PREFIX

FLAG_LOW_CONF = "low-confidence source reading"
FLAG_UNCITED = "no valid citation: downgraded to abstain"
FLAG_MISSING = "missing evidence listed: status downgraded from answered to partly"
FLAG_REDUCED = "reduced evidence"
FLAG_FALLBACK = "fallback model, reduced evidence"
FLAG_APPROX = "approximate: value read from a chart image by a model (chart reading, model-read)"
FLAG_LEAK = "output withheld: it contained internal system details"
FLAG_ASKS = "not every ask is supported: status downgraded from answered to partly"
FLAG_NO_CLAIM = "no claim could be verified against its quote: downgraded to abstain"
FLAG_DASH = "a cell printed as a dash or left empty is stated as a number or zero"
FLAG_CONFLICT = "source conflict reported"
FLAG_UNREPORTED_CONFLICT = "possible source conflict not reported by the model"
WITHHELD = "[withheld: it contained internal system details]"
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
    # unit strings ("£000", "£'000s") and names that contain a number
    # ("IFRS 17", "IAS 19", "COVID-19"); currency codes are amounts, not names
    ("unit", re.compile(r"[£$€]\s?'?000(?:'?s)?(?![\d,.]\d|\d)", re.I)),
    ("name", re.compile(r"\b(?!(?:GBP|USD|EUR|GDP|CPI)\b)[A-Z]{2,}[ -]?\d{1,4}(?![\d,%]|\.\d)")),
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


# A positive amount written right after one of these states a fall in words
# ("a decrease of 92"), so it agrees with a negative result.
_DECREASE_BEFORE = re.compile(
    r"\b(?:decrease[sd]?|declined?|declines|fell|fall(?:en|s)?|drop(?:ped|s)?|reduc(?:ed|tion)|"
    r"lower|down|less|shrank|contracted)\s+(?:of|by|to\s+a\s+lesser\s+extent\s+by)?\s*[£$€]?\s*$",
    re.I)


def states_decrease_before(text: str, start: int) -> bool:
    return bool(_DECREASE_BEFORE.search(text[max(0, start - 40):start]))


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
                    "suffix": (m.group("suf") or "").lower(), "num_raw": m.group("num"), "start": m.start()})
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
                               r"missing_evidence|instructions_applied|quality_notes|ask_id|row_label|"
                               r"column_header|citation_[ab]|quote_[ab]|value_[ab])\b", re.I)),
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


# --- quotes, claims, asks, cells, conflicts (Task 5e) -------------------------------

def norm_quote(s: str) -> str:
    """The form quotes and cited text are compared in: docmodel.search_norm
    (NFKC, plain quotes and dashes, whitespace collapsed, OCR confusables
    l/I = 1 and o/O = 0 next to a digit, q = g inside a word). Applied to
    both sides, so "3l March" in a chunk matches "31 March". The search legs
    use the same function (B2)."""
    return D.search_norm(s)


def norm_label(s: str) -> str:
    """Row labels, column headers and periods: norm_quote, case folded,
    punctuation dropped (whole-phrase comparison)."""
    return " ".join(re.sub(r"[^\w%£$€]+", " ", norm_quote(s).casefold()).split())


_ORDINAL = {"first": "1", "second": "2", "third": "3", "fourth": "4", "1st": "1", "2nd": "2", "3rd": "3", "4th": "4"}


def norm_period(s: str) -> str:
    """norm_label, with quarter and half-year spellings made equal:
    "Quarter 3", "third quarter", "3rd quarter" and "Q3" all give "q3";
    "Half 1", "first half" and "H1" give "h1"."""
    t = norm_label(s)
    t = re.sub(r"\bquarter (\d)\b", r"q\1", t)
    t = re.sub(r"\b(first|second|third|fourth|1st|2nd|3rd|4th) quarter\b", lambda m: "q" + _ORDINAL[m.group(1)], t)
    t = re.sub(r"\bhalf (\d)\b", r"h\1", t)
    t = re.sub(r"\b(first|second|1st|2nd) half\b", lambda m: "h" + _ORDINAL[m.group(1)], t)
    return t


def quote_in(quote: str, text: str) -> bool:
    """quote in text after norm_quote. An ellipsis ("…" or "...") joins
    fragments: each fragment must be in the text, in order. A literal
    ellipsis that is in the text matches as written."""
    q, t = norm_quote(quote), norm_quote(text)
    if not q:
        return False
    if q in t:
        return True
    frags = [f.strip() for f in q.split("...")]
    if len(frags) < 2 or not any(frags):
        return False
    pos = 0
    for f in frags:
        if not f:
            continue
        i = t.find(f, pos)
        if i < 0:
            return False
        pos = i + len(f)
    return True


def is_dash(raw) -> bool:
    """A cell printed as a dash, or left empty (not: a cell not read)."""
    return raw is not None and norm_quote(raw).strip(" -") == ""


_ZERO = re.compile(r"(?<![\w.,])[£$€]?\s?0(?:\.0+)?(?![\w.,]?\d)|\bzero\b|\bnil\b", re.I)


def states_zero(text: str) -> bool:
    return bool(_ZERO.search(mask_non_quantities(text or "")[0]))


def is_date(text: str) -> bool:
    """A value that is a date as written (one of the masked date forms)."""
    return any(x["kind"] == "date" for x in mask_non_quantities(norm_quote(text))[1])


def has_dash_phrase(text: str) -> bool:
    return norm_quote(A.DASH_PHRASE).casefold() in norm_quote(text).casefold()


def _quantities(text: str) -> list[dict]:
    return [n for n in numbers_in(mask_non_quantities(norm_quote(text))[0]) if n["value"] is not None]


def _number_supported(n: dict, keys: set, nums: list, computed: list) -> bool:
    if ("num", n["value"]) in keys or any(("num", abs(r).normalize()) == ("num", n["value"]) for r in computed):
        return True
    return any(_rounds_to(n, v) for v in nums) or any(_rounds_to(n, r) for r in computed)


def _cells(row: dict) -> list[dict]:
    return row["meta"]["cells"] if "cells" in row["meta"] and row["meta"]["cells"] else []


def _display_name(sender: str) -> str:
    return (sender or "").split("<")[0].strip().strip('"').strip()


class _Ctx:
    """What claim checks need from the pack: citable texts, rows of tables,
    thread messages and their parents."""

    def __init__(self, pack: A.Pack, labels: dict, in_prompt: set):
        self.pack, self.labels, self.in_prompt = pack, labels, in_prompt
        self.msgs = {m["id"]: m for m in pack.thread}
        self.parent = {}
        ref_to_id = {m["message_ref"]: m["id"] for m in pack.thread}
        for m in pack.thread:
            pr = m["parent_message_ref"] if "parent_message_ref" in m else None
            self.parent[m["id"]] = ref_to_id[pr] if pr in ref_to_id else None
        self.rows_by_table: dict[str, list[dict]] = {}
        for ch in pack.chunks.values():
            if ch["kind"] == "table_row" and "table_chunk_id" in ch["meta"]:
                self.rows_by_table.setdefault(ch["meta"]["table_chunk_id"], []).append(ch)
        for rows in self.rows_by_table.values():
            rows.sort(key=lambda r: r["meta"]["row_index"] if "row_index" in r["meta"] else 0)

    def text_of(self, label: str) -> str | None:
        if label in self.msgs:
            return self.msgs[label]["text"]
        if label in self.labels and self.labels[label] in self.pack.chunks:
            return self.pack.chunks[self.labels[label]]["text"]
        return None

    def chunk_of(self, label: str) -> dict | None:
        if label in self.labels and label not in self.msgs and self.labels[label] in self.pack.chunks:
            return self.pack.chunks[self.labels[label]]
        return None

    def valid(self, label: str) -> bool:
        return label in self.labels and label in self.in_prompt

    def where_quote(self, quote: str, besides: str) -> list[str]:
        return [k for k in sorted(self.in_prompt) if k != besides and self.text_of(k) is not None
                and quote_in(quote, self.text_of(k))]

    def table_rows(self, ch: dict) -> list[dict]:
        if ch["kind"] == "table_row":
            return [ch]
        return list(self.rows_by_table[ch["chunk_id"]]) if ch["chunk_id"] in self.rows_by_table else []


def _check_cell(cl: dict, ch: dict, ctx: _Ctx, value_raw: str, rec: dict) -> None:
    """A1b/A3: a value from a table names its cell; Python finds the cell in
    the stored table record and compares label, column, period and value."""
    p = rec["problems"]
    # The period is needed only to tell apart columns with the same header
    # (checked below); a table whose column header already says the period
    # ("Q3 current") has no separate period to name.
    missing = [k for k in ("row_label", "column_header") if not cl[k].strip()]
    if missing:
        p.append(f"a value from table {ch['meta']['table_key'] if 'table_key' in ch['meta'] else '?'} "
                 f"must name its cell: {', '.join(missing)} missing")
        return
    rows = ctx.table_rows(ch)
    if not rows:
        p.append("no stored row record for this table: the cell cannot be checked")
        return
    want = norm_label(cl["row_label"])
    matched = [r for r in rows if norm_label(r["meta"]["row_label"] or "") == want]
    v = parse_operand(value_raw) if not is_dash(value_raw) else None
    holders = []
    if v is not None:
        for r in rows:
            for x in _cells(r):
                if x["raw"] is not None and not is_dash(x["raw"]) and parse_operand(x["raw"]) is not None \
                        and abs(parse_operand(x["raw"])) == abs(v):
                    holders.append(f"'{A.clean(r['meta']['row_label'] or '[no label]')}' / {x['column']}")
    if not matched:
        p.append(f"row label {cl['row_label']!r} does not match "
                 + (f"the cited row {A.clean(rows[0]['meta']['row_label'] or '[no label]')!r}"
                    if ch["kind"] == "table_row" else "any row of the cited table")
                 + (f"; the value {value_raw} is in {', '.join(holders[:3])}" if holders else ""))
        return
    row = matched[0]
    rec["cell"] = {"row_label": row["meta"]["row_label"], "chunk_id": row["chunk_id"]}
    cells = [x for x in _cells(row) if norm_label(x["column"]) == norm_label(cl["column_header"])]
    if not cells:
        p.append(f"column header {cl['column_header']!r} is not a column of row "
                 f"{A.clean(row['meta']['row_label'] or '')!r} (columns: "
                 + "; ".join(x["column"] for x in _cells(row)) + ")")
        return
    m = ch["meta"]
    if not cl["period"].strip():
        if len(cells) > 1:
            p.append(f"a value from table {m['table_key'] if 'table_key' in m else '?'} must name its cell: "
                     f"period missing (the column header {cl['column_header']!r} occurs {len(cells)} times in "
                     f"row {A.clean(row['meta']['row_label'] or '')!r})")
            return
        rec["notes"] = (rec["notes"] if "notes" in rec else []) + [
            f"no period given: the cell was identified by its row and its column {cells[0]['column']!r}, "
            "which occurs once in the row"]
    cell = cells[0]
    rec["cell"].update(column=cell["column"], stored=cell["raw"])
    heads = m["heading_chain"] if "heading_chain" in m and isinstance(m["heading_chain"], list) else []
    where = " ".join(norm_period(str(x)) for x in [cell["column"], m["title"] if "title" in m and m["title"] else "",
                                                   m["unit_raw"] if "unit_raw" in m and m["unit_raw"] else ""]
                     + heads)
    if cl["period"].strip() and f" {norm_period(cl['period'])} " not in f" {where} ":
        p.append(f"period {cl['period']!r} is not in the column header {cell['column']!r}, the table title "
                 "or its section headings")
    if is_dash(cell["raw"]):
        rec["dash_cell"] = True
        if not is_dash(value_raw) and value_raw.strip():
            p.append(f"{FLAG_DASH}: the stored cell is {cell['raw'] or 'empty'!r}, the claim gives {value_raw!r}")
        if states_zero(cl["text"]):
            p.append(f"{FLAG_DASH}: the claim states zero or nil for it")
        if not has_dash_phrase(cl["text"]):
            p.append(f"the claim must say \"{A.DASH_PHRASE}\" for a dash or empty cell")
        return
    if cell["raw"] is None:
        p.append("the stored cell has no value read: the value cannot be confirmed")
        return
    sv = parse_operand(cell["raw"])
    if v is None or sv is None or abs(v) != abs(sv):
        p.append(f"value {value_raw!r} is not the stored cell value {cell['raw']!r}")


_PAGE_VALUE = re.compile(r"^(?:(printed|physical|pdf)\s+)?(?:page\s+|p\.\s*)?([0-9]+|[ivxlcdm]+)\.?$", re.I)


def _check_page(cl: dict, c: str, ctx: _Ctx, rec: dict) -> None:
    """B4: a claim about where evidence sits is checked against the cited
    chunk's page metadata (physical page, printed label), never its text.
    "printed" names the printed label only, "physical"/"pdf" the physical
    page only; a bare page may be either."""
    p = rec["problems"]
    value = cl["value"].strip()
    if not value:
        p.append("a page claim must give the page as its value")
        return
    ch = ctx.chunk_of(c)
    if ch is None or (ch["page_physical"] is None and not ch["page_printed"]):
        p.append(f"{c} has no page: a page claim must cite a document chunk")
        return
    m = _PAGE_VALUE.match(norm_quote(value))
    if not m:
        p.append(f"page {value!r} is not a page number")
        return
    which, num = (m.group(1) or "").casefold(), m.group(2).casefold()
    phys = str(ch["page_physical"]) if ch["page_physical"] is not None else None
    prin = norm_quote(ch["page_printed"]).casefold() if ch["page_printed"] else None
    matched = None
    if which != "printed" and phys is not None and num.lstrip("0") == phys:
        matched = "physical"
    elif which not in ("physical", "pdf") and prin is not None and num == prin:
        matched = "printed"
    if matched is None:
        p.append(f"page {value!r} is not the cited chunk's page (physical {ch['page_physical']}, "
                 f"printed {ch['page_printed'] or 'none'})")
        return
    rec["page"] = {"page_physical": ch["page_physical"], "page_printed": ch["page_printed"], "matched": matched}


def check_claim(cl: dict, ctx: _Ctx, computed: list) -> dict:
    """One claim: its citation, its verbatim quote (holding the claimed value
    or label), its numbers, its table cell and, for an email message, the
    message's own sender and date. A table-cell claim whose stored cell
    checks (row, column, period, value) passes even if its quote does not."""
    rec = {"claim": cl, "problems": [], "notes": [], "verified": False}
    p = rec["problems"]
    c = cl["citation"].strip()
    if not ctx.valid(c):
        p.append(f"cites {c or '(nothing)'}, which is not an id in the prompt")
        return rec
    src = ctx.text_of(c)
    q = cl["quote"]
    value = cl["value"].strip()
    vt = cl["value_type"] if "value_type" in cl and cl["value_type"] in A.VALUE_TYPES else (
        "number" if value else "none")
    qp: list[str] = []                       # quote problems (forgiven by a verified cell)
    if not norm_quote(q) and vt == "page":
        pass                                 # a page claim is checked on page metadata; no quote needed
    elif not norm_quote(q):
        qp.append("quote missing")
    elif not quote_in(q, src):
        others = ctx.where_quote(q, c)
        if others:
            o = others[0]
            if o in ctx.msgs:
                mo = ctx.msgs[o]
                qp.append(f"quote is not in {c}; it is in {o} (from {mo['from']}, dated {mo['date_as_written']})")
            else:
                qp.append(f"quote is not in {c}; it is in {o}")
        elif "..." in norm_quote(q):
            qp.append(f"quote is not in {c} (a fragment between the ellipses is missing or out of order)")
        else:
            qp.append(f"quote is not in {c}")
    qn = [n for n in numbers_in(norm_quote(q)) if n["value"] is not None]
    qkeys = {("num", n["value"]) for n in qn}
    qvals = [n["value"] for n in qn]
    nq = norm_quote(q).casefold()
    if vt == "page":
        _check_page(cl, c, ctx, rec)
        if "page" in rec:                    # the checked page supports the claim's text
            for n in numbers_in(value):
                if n["value"] is not None:
                    qkeys.add(("num", n["value"]))
    elif value and not is_dash(value):
        if vt == "date":
            if not is_date(value):
                p.append(f"value {value!r} is typed as a date but is not a date")
            elif norm_quote(value).casefold() not in nq:
                qp.append(f"date {value!r} is not in the quote")
        elif vt == "text":
            # B6: a value spanning fragments joins them with "…", fragments in order in the quote
            if norm_quote(value).casefold() not in nq and not quote_in(value.casefold(), q.casefold()):
                qp.append(f"value {value!r} is not in the quote")
        else:
            vq = [n for n in numbers_in(norm_quote(value)) if n["value"] is not None]   # one explicit value
            if len(vq) != 1:
                p.append(f"value {value!r} is not a single number")
            elif not _number_supported(vq[0], qkeys, qvals, []):
                qp.append(f"value {value!r} is not in the quote")
    elif not value and cl["row_label"].strip() and norm_label(cl["row_label"]) not in norm_label(q):
        qp.append(f"label {cl['row_label']!r} is not in the quote")
    # table cell provenance (A1b) and dashes (A3)
    cell_ok = False
    ch = ctx.chunk_of(c)
    if ch is not None and ch["kind"] in ("table", "table_row") and vt in ("number", "none"):
        vraw = value
        if not vraw:
            tq = _quantities(cl["text"])
            vraw = tq[0]["raw"] if len(tq) == 1 else ""
            if len(tq) > 1:
                p.append("a claim from a table with several numbers must give one value")
        if vraw or cl["row_label"].strip() or cl["column_header"].strip():
            cp: list[str] = []
            crec = {"problems": cp}
            _check_cell(cl, ch, ctx, vraw, crec)
            for k in ("cell", "dash_cell"):
                if k in crec:
                    rec[k] = crec[k]
            if "notes" in crec:
                rec["notes"] += crec["notes"]
            p += cp
            cell_ok = not cp and "cell" in rec and "column" in rec["cell"]
            if cell_ok and rec["cell"]["stored"] is not None and not is_dash(rec["cell"]["stored"]):
                for n in numbers_in(norm_quote(rec["cell"]["stored"])):
                    if n["value"] is not None:
                        qkeys.add(("num", n["value"]))
                        qvals.append(n["value"])
    if qp and cell_ok:
        rec["notes"] += qp + ["accepted on the stored cell (row, column, period and value checked)"]
    else:
        p += qp
    # numbers the claim states must be in its own quote (or the checked cell,
    # or a Python result); every number of the quote counts
    for n in _quantities(cl["text"]):
        if not _number_supported(n, qkeys, qvals, computed):
            p.append(f"the claim states {n['raw']}, which is not in its quote")
    # attribution of email text (A5)
    if c in ctx.msgs:
        m = ctx.msgs[c]
        par = ctx.msgs[ctx.parent[c]] if ctx.parent[c] in ctx.msgs else None
        s_ok = bool(cl["sender"].strip()) and (norm_label(cl["sender"]) in norm_label(m["from"] or "")
                                               or norm_label(m["from"] or "") in norm_label(cl["sender"]))
        d_claim, d_msg = norm_label(cl["date_as_written"]), norm_label(m["date_as_written"] or "")
        d_ok = bool(d_claim) and (d_claim == d_msg or (len(d_claim) >= 8 and d_claim in d_msg))
        if not (s_ok and d_ok):
            outer = ""
            if par is not None and ((cl["sender"].strip() and norm_label(cl["sender"]) in norm_label(par["from"] or ""))
                                    or (d_claim and d_claim in norm_label(par["date_as_written"] or ""))):
                outer = (f"; it is attributed to the message that quotes it ({par['id']}, from {par['from']}, "
                         f"dated {par['date_as_written']})")
            p.append(f"{c} is from {m['from']}, dated {m['date_as_written']}: the claim gives sender "
                     f"{cl['sender']!r} and date {cl['date_as_written']!r}{outer}")
        if par is not None:
            t = norm_label(cl["text"])
            pn, mn = norm_label(_display_name(par["from"])), norm_label(_display_name(m["from"]))
            pd = norm_label(par["date_as_written"] or "")
            if (pn and pn != mn and f" {pn} " in f" {t} ") or (pd and pd in t and pd != d_msg):
                p.append(f"the claim's text names the sender or date of {par['id']}, the message that quotes {c}")
    rec["verified"] = not p
    return rec


_UNIT_ASK = re.compile(r"\bunits?\b", re.I)
_SIGN_ASK = re.compile(r"\bsigns?\b", re.I)


def _unit_text(u: str) -> str:
    return re.sub(r"[\s'’]+", "", norm_quote(u).casefold())


def unit_in_answer(unit: str, answer: str) -> bool:
    """The unit as written ("£m", "£000"), or wrapped around a number: a
    currency symbol before it and the scale after it ("£28,873m",
    "£(181,784)m", "£ 900 m")."""
    u, t = _unit_text(unit), _unit_text(answer)
    if u in t:
        return True
    m = re.fullmatch(r"([£$€])(.+)", u)
    if not m:
        return False
    cur, scale = re.escape(m.group(1)), re.escape(m.group(2))
    spaced = norm_quote(answer).casefold()
    return re.search(cur + r"\s?[-−(]*\d[\d,.]*\)?\s?" + scale + r"(?![a-z0-9])", spaced) is not None


def check_constraint(k: dict, e: dict, a: dict, cited: dict, sign_flags: list[str]) -> tuple[str, list[str], list[str]]:
    """B5: a constraint ask needs no claim. Python checks what it can:
    a unit constraint (the unit of every cited table appears in the answer),
    a sign constraint (no sign difference between the text and Python's
    result). Returns (status, problems, notes)."""
    words = f"{k['ask']} {k['quote']}"
    problems, notes, checked = [], [], False
    if _UNIT_ASK.search(words):
        checked = True
        ans = a["answer_model_text"] if "answer_model_text" in a else a["answer"]
        for c, ch in cited.items():
            if ch["kind"] in ("table", "table_row"):
                u = _unit_of(ch)
                if u and not unit_in_answer(u, ans):
                    problems.append(f"constraint: the unit {u!r} of {c} is not in the answer")
    if _SIGN_ASK.search(words):
        checked = True
        problems += [f"constraint: {f}" for f in sign_flags]
    if not checked:
        notes.append("constraint: not checked by Python (followed as the model states)")
    status = e["status"]
    if problems and status == "supported":
        status = "partly"
    return status, problems, notes


def check_asks(a: dict, q: dict, ctx: _Ctx, computed: list, cited: dict | None = None,
               sign_flags: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """A2: one entry per ask of the question; each ask's status is what its
    verified claims support, never more than the model said. B5: a
    constraint ask needs no claim (see check_constraint)."""
    flags = []
    given = {}
    for e in a["asks"] if "asks" in a and isinstance(a["asks"], list) else []:
        if e["ask_id"] in given:
            flags.append(f"ask {e['ask_id']} given twice: the first is used")
            continue
        given[e["ask_id"]] = e
    known = {k["ask_id"] for k in A.asks_of(q)}
    for k in given:
        if k not in known:
            flags.append(f"ask {k} is not an ask of this question: ignored")
    out = []
    for k in A.asks_of(q):
        rec = {"ask_id": k["ask_id"], "ask": k["ask"], "quote": k["quote"], "kind": A.ask_kind(k),
               "model_status": None, "status": "not_supported", "claims": [], "problems": [], "notes": []}
        if k["ask_id"] not in given:
            rec["problems"].append("no entry for this ask in the answer")
        elif rec["kind"] == "constraint":
            e = given[k["ask_id"]]
            rec["model_status"] = e["status"]
            rec["claims"] = [check_claim(cl, ctx, computed) for cl in e["claims"]]
            st, cp, notes = check_constraint(k, e, a, cited or {}, sign_flags or [])
            if any(not r["verified"] for r in rec["claims"]) and st == "supported":
                st = "partly"
                cp.append("a claim given for this constraint does not verify")
            rec["status"], rec["notes"] = st, notes
            rec["problems"] += cp
            if rec["status"] != e["status"]:
                rec["problems"].append(f"status {e['status']} downgraded to {rec['status']}")
        else:
            e = given[k["ask_id"]]
            rec["model_status"] = e["status"]
            rec["claims"] = [check_claim(cl, ctx, computed) for cl in e["claims"]]
            ok = sum(1 for r in rec["claims"] if r["verified"])
            bad = len(rec["claims"]) - ok
            if e["status"] == "supported":
                rec["status"] = "supported" if ok and not bad else ("partly" if ok else "not_supported")
            elif e["status"] == "partly":
                rec["status"] = "partly" if ok else "not_supported"
            if e["status"] != "not_supported" and not rec["claims"]:
                rec["problems"].append(f"status {e['status']} with no claim")
            if rec["status"] != e["status"]:
                rec["problems"].append(f"status {e['status']} downgraded to {rec['status']}")
        for i, r in enumerate(rec["claims"]):
            for pr in r["problems"]:
                flags.append(f"ask {k['ask_id']} claim {i + 1}: {pr}")
        for pr in rec["problems"]:
            flags.append(f"ask {k['ask_id']}: {pr}")
        out.append(rec)
    return out, flags


def check_conflicts(a: dict, ctx: _Ctx) -> tuple[list[dict], list[str], list[str]]:
    """A4: a reported conflict names two values, each with a citation and a
    verbatim quote holding it; both values must be in the answer text."""
    out, flags, cites = [], [], []
    ans_keys = {("num", n["value"]) for n in _quantities(a["answer"])}
    for i, cf in enumerate(a["conflicts"] if "conflicts" in a and isinstance(a["conflicts"], list) else []):
        probs = []
        vals = {}
        for side in ("a", "b"):
            c, q, v = cf[f"citation_{side}"].strip(), cf[f"quote_{side}"], cf[f"value_{side}"]
            if not ctx.valid(c):
                probs.append(f"side {side} cites {c or '(nothing)'}, not an id in the prompt")
                continue
            if not quote_in(q, ctx.text_of(c)):
                probs.append(f"side {side}: quote is not in {c}")
            vq = _quantities(v)
            if len(vq) != 1:
                probs.append(f"side {side}: value {v!r} is not a single number")
                continue
            vals[side] = vq[0]
            if ("num", vq[0]["value"]) not in {("num", n["value"]) for n in _quantities(q)}:
                probs.append(f"side {side}: value {v!r} is not in its quote")
            if ("num", vq[0]["value"]) not in ans_keys:
                probs.append(f"side {side}: value {v!r} is not reported in the answer text")
            if c not in cites:
                cites.append(c)
        if len(vals) == 2 and vals["a"]["value"] == vals["b"]["value"]:
            probs.append("the two values are equal: not a conflict")
        rec = dict(cf, problems=probs, verified=not probs)
        out.append(rec)
        if probs:
            flags += [f"conflict {i + 1} ({cf['measure']}): {x}" for x in probs]
        else:
            flags.append(f"{FLAG_CONFLICT}: {cf['measure']}: {cf['value_a']} ({cf['citation_a']}) vs "
                         f"{cf['value_b']} ({cf['citation_b']})")
    return out, flags, cites


_LEAD_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\-]*")


def _lead_before(text: str, start: int) -> list[str]:
    """The words right before position start, back to the start of the
    sentence or line (at most 6). Empty if another number is in between."""
    before = re.split(r"[.;:!?](?=\s)|[|\n]", text[:start])[-1]
    words = _LEAD_WORD.findall(before.casefold())
    if any(re.fullmatch(r"[\d.,]+", w) for w in words[-6:]):
        return []
    return words[-6:]


def unreported_conflicts(a: dict, ctx: _Ctx) -> list[str]:
    """Python's own check for a conflict the model did not report. A verified
    claim states "<lead words> N"; another item of the evidence sent to the
    model states the same lead words (3 to 6, back to the start of the
    sentence) followed by a different number with the same unit. It only
    flags (heuristic); the status is not changed. It cannot link a label and
    a value that sit in different items (for example an infographic whose
    label and number were read as separate chunks)."""
    reported = set()
    for cf in a["conflicts"] if "conflicts" in a and isinstance(a["conflicts"], list) else []:
        for side in ("a", "b"):
            for n in _quantities(cf[f"value_{side}"] if f"value_{side}" in cf else ""):
                reported.add(n["value"])
    flags, seen = [], set()

    def prose(label: str) -> bool:
        # Table text is left out: repeated header words ("Outturn vs Estimate
        # Total") are not a measure, and table values are checked cell by cell.
        ch = ctx.chunk_of(label)
        return ch is None or ch["kind"] not in ("table", "table_row")
    others = [k for k in sorted(ctx.in_prompt) if ctx.text_of(k) and prose(k)]
    for k in a["asks"] if "asks" in a else []:
        for r in k["claims"]:
            cl = r["claim"]
            if not r["verified"] or not prose(cl["citation"]):
                continue
            q = norm_quote(cl["quote"])
            for n in numbers_in(q):
                if n["value"] is None or n["value"] in reported:
                    continue
                lead = _lead_before(q, n["start"])
                if len(lead) < 3:
                    continue
                pat = re.compile(r"(?<![\w])" + r"[^\w%]+".join(re.escape(w) for w in lead) + r"[^\w%]{1,4}"
                                 r"(?P<v>[-\u2212(]?\s*[£$€]?\s*\d[\d,]*(?:\.\d+)?\s*\)?\s*(?:%|per\s*cent)?)",
                                 re.I)
                for other in others:
                    if other == cl["citation"]:
                        continue
                    for m in pat.finditer(norm_quote(ctx.text_of(other))):
                        (o,) = _quantities(m.group("v")) or [None]
                        if o is None or o["value"] == n["value"] or (o["suffix"] == "%") != (n["suffix"] == "%"):
                            continue
                        key = (cl["citation"], n["value"], other, o["value"])
                        if key in seen:
                            continue
                        seen.add(key)
                        flags.append(f"{FLAG_UNREPORTED_CONFLICT}: {cl['citation']} gives {n['raw']} after "
                                     f"'{' '.join(lead)}', {other} gives {m.group('v').strip()}")
    return flags


def dash_violations(answer: str, cited: dict, ctx: _Ctx) -> list[str]:
    """A3 over the answer text: a sentence that names the row of a cited dash
    or empty cell and states 0, zero or nil for it."""
    out = []
    sentences = [x for x in re.split(r"(?<=[.;:!?])\s+|\n+", answer or "") if x.strip()]
    rows = []
    for c, ch in cited.items():
        if ch["kind"] in ("table", "table_row"):
            rows += [(c, r) for r in ctx.table_rows(ch)]
    seen = set()
    for c, r in rows:
        lab = norm_label(r["meta"]["row_label"] or "")
        if not lab or r["chunk_id"] in seen:
            continue
        seen.add(r["chunk_id"])
        dash_cols = [x["column"] for x in _cells(r) if is_dash(x["raw"])]
        if not dash_cols:
            continue
        for snt in sentences:
            if f" {lab} " in f" {norm_label(snt)} " and states_zero(snt):
                out.append(f"{FLAG_DASH}: {c} row {A.clean(r['meta']['row_label'])!r} has no amount printed in "
                           f"{', '.join(dash_cols)}; the answer says: {snt.strip()[:120]!r}")
                break
    return out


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
        # every id a claim or a reported conflict relies on is a citation
        ctx = _Ctx(pack, labels, in_prompt)
        extra_ids = [cl["citation"].strip() for e in (a["asks"] if "asks" in a and isinstance(a["asks"], list) else [])
                     for cl in e["claims"]]
        extra_ids += [cf[f"citation_{s}"].strip() for cf in (a["conflicts"] if "conflicts" in a and
                                                              isinstance(a["conflicts"], list) else [])
                      for s in ("a", "b")]
        for c in extra_ids:
            if ctx.valid(c) and c not in cites and a["status"] != "abstain":
                cites.append(c)
                flags.append(f"{c} (relied on by a claim or conflict) added to the citations")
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
                masked = mask_non_quantities(a["answer"])[0]
                for n in numbers_in(masked):
                    if n["value"] is None:
                        continue
                    if r < 0 and not n["neg"] and states_decrease_before(masked, n["start"]):
                        continue                    # "a decrease of 92" agrees with -92
                    places = _places_of(n["num_raw"])
                    if abs(r).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN) == n["value"] \
                            and r != 0 and n["neg"] != (r < 0):
                        flags.append(f"calculation {k + 1}: the answer text writes {n['raw']} but Python's "
                                     f"result is {rec['python_result']} (sign differs)")
            calcs.append(rec)
        a["calculations"] = calcs
        a["calculated"] = [c["rendered"] for c in calcs if c["rendered"]]
        # 3b. asks and their quote-backed claims (A1, A1b, A2, A3, A5); conflicts (A4)
        a["asks"], ask_flags = check_asks(a, q, ctx, computed_exact, cited_chunks,
                                          [f for f in flags if "(sign differs)" in f])
        flags += ask_flags
        a["conflicts"], conf_flags, _ = check_conflicts(a, ctx)
        flags += conf_flags
        flags += unreported_conflicts(a, ctx)
        n_verified = sum(1 for k in a["asks"] for r in k["claims"] if r["verified"])
        # 3. status integrity
        if a["status"] != "abstain" and not cites:
            flags.append(FLAG_UNCITED)
            a["status"] = "abstain"
            a["model_answer_withheld"] = a["answer"]
            a["answer"] = ""
        if a["status"] != "abstain" and n_verified == 0:
            flags.append(FLAG_NO_CLAIM)
            a["status"] = "abstain"
            a["model_answer_withheld"] = a["answer"]
            a["answer"] = ""
        if a["status"] == "answered" and [m for m in a["missing_evidence"] if m.strip()]:
            flags.append(FLAG_MISSING)
            a["status"] = "partly"
        not_supported = [k for k in a["asks"] if k["status"] != "supported"]
        if a["status"] == "answered" and not_supported:
            flags.append(f"{FLAG_ASKS}: " + ", ".join(f"{k['ask_id']} {k['status']}" for k in not_supported))
            a["status"] = "partly"
        if a["status"] == "answered" and any(not cf["verified"] for cf in a["conflicts"]):
            flags.append("a reported conflict could not be verified: status downgraded from answered to partly")
            a["status"] = "partly"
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
            if ch["kind"] == "figure_text":
                flags.append(f"{c} is figure text grouped by position (OCR lines paired by geometry; no model "
                             f"read the image): each value-label pairing is approximate")
        a["approximate_sources"] = [c for c, ch in cited_chunks.items() if ch["kind"] == KIND_CHART_READING]
        if a["approximate_sources"]:
            flags.append(f"{FLAG_APPROX}: {', '.join(a['approximate_sources'])}")
        if low:
            flags.append(f"{FLAG_LOW_CONF}: {', '.join(e['citation'] for e in low)}")
        # 3c. a dash is not zero (A3): over the answer text, and a dash cell a claim names
        dv = dash_violations(a["answer_model_text"], cited_chunks, ctx)
        dash_claims = [r for k in a["asks"] for r in k["claims"] if "dash_cell" in r]
        if dash_claims and a["answer_model_text"] and not has_dash_phrase(a["answer_model_text"]):
            dv.append(f"{FLAG_DASH}: a cited cell has no amount printed and the answer does not say "
                      f"\"{A.DASH_PHRASE}\"")
        flags += dv
        if dv and a["status"] == "answered":
            flags.append("dash rule: status downgraded from answered to partly")
            a["status"] = "partly"
        # 8. leak guard, field by field (A6): only a field that leaks is redacted
        redact_fields(a, calcs, inst, data_texts, flags)
        # the final text lists the asks the evidence does not support (A2)
        a["unsupported_asks"] = [{"ask_id": k["ask_id"], "ask": k["ask"], "status": k["status"]}
                                 for k in a["asks"] if k["status"] != "supported"]
        if a["answer"] and a["unsupported_asks"] and a["status"] != "abstain":
            a["answer"] += "\n\nNot supported by the cited evidence: " + "; ".join(
                f"{k['ask_id']} {k['ask']}" + (" (only partly)" if k["status"] == "partly" else "")
                for k in a["unsupported_asks"]) + "."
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


def redact_fields(a: dict, calcs: list, inst: list, data_texts: list, flags: list) -> None:
    """Leak guard per field. A field that carries internal details not in the
    data is replaced by WITHHELD; the rest of the answer stays. If the answer
    text itself leaks, the answer is withheld (abstain), keeping only the fixed
    refusal sentence if the model gave it."""
    hit: list[str] = []
    kinds: set = set()

    def chk(text: str, name: str) -> bool:
        k = leak_check([text], data_texts)
        if k:
            hit.append(name)
            kinds.update(k)
        return bool(k)

    if chk(a["answer"], "answer"):
        keep = A.OUT_OF_SCOPE_ANSWER if A.OUT_OF_SCOPE_ANSWER in a["answer"] else ""
        a["status"] = "abstain"
        a["answer"] = keep
        a["answer_model_text"] = keep
        a["calculated"] = []
        a.pop("model_answer_withheld", None)
    if "answer" not in hit and chk(a["answer_model_text"], "model's text"):
        a["answer_model_text"] = A.OUT_OF_SCOPE_ANSWER if A.OUT_OF_SCOPE_ANSWER in a["answer_model_text"] else ""
        a["calculated"] = []
    if "model_answer_withheld" in a and chk(a["model_answer_withheld"], "withheld answer"):
        a["model_answer_withheld"] = WITHHELD
    a["quality_notes"] = [WITHHELD if chk(t, f"quality note {i + 1}") else t for i, t in enumerate(a["quality_notes"])]
    a["missing_evidence"] = [WITHHELD if chk(t, f"missing evidence {i + 1}") else t
                             for i, t in enumerate(a["missing_evidence"])]
    for i, c in enumerate(calcs):
        if chk(c["description"], f"calculation {i + 1}"):
            c["description"] = WITHHELD
            if c["rendered"]:
                c["rendered"] = WITHHELD
    if "answer" not in hit and any(c["description"] == WITHHELD for c in calcs):
        a["calculated"] = [c["rendered"] for c in calcs if c["rendered"]]
    for i, x in enumerate(inst):
        if chk(x["scope"], f"instruction scope {i + 1}"):
            x["scope"] = WITHHELD
    for k in a["asks"]:
        for j, r in enumerate(k["claims"]):
            if chk(r["claim"]["text"], f"ask {k['ask_id']} claim {j + 1}"):
                r["claim"] = dict(r["claim"], text=WITHHELD)
    for i, cf in enumerate(a["conflicts"]):
        if chk(cf["measure"], f"conflict {i + 1}"):
            cf["measure"] = WITHHELD
    if hit:
        flags.append(f"{FLAG_LEAK} ({', '.join(sorted(kinds))}) in: {', '.join(hit)}: "
                     + ("answer withheld, abstain" if "answer" in hit else "those fields redacted"))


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
            "asks": [{"ask_id": k["ask_id"], "ask": k["ask"], "quote": k["quote"], "model_status": None,
                      "status": "not_supported", "claims": [], "problems": ["no answer returned"]}
                     for k in A.asks_of(q)],
            "conflicts": [], "unsupported_asks": [{"ask_id": k["ask_id"], "ask": k["ask"],
                                                   "status": "not_supported"} for k in A.asks_of(q)],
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
            # AMBER ("not sure") source: codes as stored on the chunk in the database
            amber = [f[len(AMBER_FLAG_PREFIX):] for f in r["quality_flags"]
                     if f.startswith(AMBER_FLAG_PREFIX)] if r and "quality_flags" in r else []
            if amber:
                a["flags"].append(f"{c} is from an AMBER attachment (not sure, check it): "
                                  + ", ".join(amber))
            a["citation_details"].append({
                "amber": amber,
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
