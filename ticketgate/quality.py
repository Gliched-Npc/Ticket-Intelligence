"""Document data-quality validation (Task 8, docs/8_data_quality_plan.md).

Pure functions over stored chunks (the dicts `ragstore.read_chunks` returns)
and optional chart readings. No database code, no model calls.

Step 1, facts: every stated value with what is needed to compare it: value as
written and parsed, unit dimension and scale, period, measure (label content
words), qualifiers (per capita, real, restated, forecast, ...), scope (column
words other than the period), kind (a level, or a change such as "rose by
4%"), role inside a comparison, source type and location.

Every rule is general: nothing here names a document, a page, a measure or a
value. Stored values are never changed; a fact only points at them.
"""

from __future__ import annotations

import re
import time
from decimal import Decimal
from itertools import combinations

from ticketgate import docmodel as D
from ticketgate import verify as V

# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------

_STOP = frozenset(
    "a an the of in on at to for by from with and or as its it's their our his her this that these "
    "those is are was were be been being has have had which who whom whose than then there here into "
    "per cent percent percentage pp ppt point points per_cent i e g eg ie etc vs versus about around "
    "approximately approx nearly almost some all each any both more less over under also only just "
    "slightly sharply significantly broadly marginally strongly kpi kpis key performance indicator "
    "measure measures measured shows show shown chart figure table graph source sources note notes "
    "see page we us you compared comparison relative against contrast respectively".split())
# Change words: a value next to one of these is a change, not a level, and the
# word itself is not part of the measure.
_CHANGE_WORDS = frozenset(
    "growth grow grew grown growing increase increased increases increasing rise rose risen rises "
    "rising fall fell fallen falls falling decrease decreased decreases decreasing decline declined "
    "declines declining drop dropped drops dropping reduction reduced reduce reduces cut cuts change "
    "changed changes changing up down higher lower".split())
_DOWN_WORDS = frozenset(
    "fall fell fallen falls falling decrease decreased decreases decreasing decline declined declines "
    "declining drop dropped drops dropping reduction reduced reduce reduces cut cuts down lower".split())
_UNIT_WORDS = frozenset(
    "million millions billion billions thousand thousands bn mn m k pound pounds sterling gbp usd eur "
    "jpy chf inr dollar dollars euro euros yen rupee rupees £m £bn £000 £k".split())
_PERIOD_WORDS = frozenset(
    "year years yr fy financial calendar annual annually month months quarter quarters q1 q2 q3 q4 h1 h2 "
    "ended ending end as at january february march april may june july august september october "
    "november december jan feb mar apr jun jul aug sep sept oct nov dec".split())
_PRONOUN_WORDS = frozenset("it this that these they them which figure rate number level value".split())
# Qualifiers: two facts are compared only when these match exactly.
_QUALIFIER_WORDS = {
    "real": "real", "nominal": "nominal", "adjusted": "adjusted", "underlying": "underlying",
    "restated": "restated", "forecast": "forecast", "forecasts": "forecast", "projected": "projected",
    "projection": "projected", "target": "target", "targets": "target", "budget": "budget",
    "budgeted": "budget", "estimate": "estimate", "estimated": "estimate", "estimates": "estimate",
    "outturn": "outturn", "plan": "plan", "planned": "plan", "provisional": "provisional",
    "cumulative": "cumulative", "average": "average", "median": "median", "statutory": "statutory",
    "headline": "headline", "core": "core", "seasonally": "seasonally", "constant": "constant",
    "actual": "actual", "actuals": "actual", "prior": "prior", "previous": "prior", "opening": "opening",
    "closing": "closing", "gross": "gross", "net": "net",
}
# A measure made only of these words says nothing about what is measured.
_GENERIC = frozenset(
    "total totals subtotal sub other others net gross balance amount amounts value values number numbers "
    "item items adjustment adjustments movement movements line lines row rows column columns "
    "which whom including include includes of".split())
_VERBS = frozenset(
    "is are was were be been being has have had rose fell grew increased decreased declined dropped "
    "reached totalled totaled amounted stood remained represented represents accounted accounts "
    "came comes went goes moved rises falls grows increases decreases declines drops reaches totals "
    "amounts stands remains equalled equaled equals means meant showed shows recorded records "
    "reported reports saw sees made makes spent spends cost costs raised raises received receives "
    "paid pays delivered delivers generated generates achieved achieves exceeded exceeds expanded "
    "contracted shrank improved improves worsened deteriorated climbed slipped eased edged jumped".split())
_AUXILIARY = frozenset("is are was were be been being has have had".split())
_LEAD_PREP = re.compile(
    r"^\s*(?:in|during|over|for|at|by|since|after|before|across|between|throughout|within|compared|as|"
    r"on|from|under|overall|however|meanwhile|similarly|additionally|furthermore|again)\b[^,]{0,80},\s*",
    re.I)
_CONNECT = re.compile(r"^[\s,;:]*(?:and|but|while|whereas|with|although|though|as|so|or|which|whilst)\b", re.I)
_ACRONYM_DEF = re.compile(r"\(([A-Z]{2,8})\b")
_WORD = re.compile(r"[a-z][a-z0-9']*")


def _singular(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def _expand_acronyms(text: str) -> str:
    """'Gross Domestic Product per capita (GDP per capita)' -> 'GDP per capita (GDP per capita)':
    words whose initials spell the acronym in brackets right after them give
    way to the acronym, so the long and short names give the same measure."""
    out = text
    for m in reversed(list(_ACRONYM_DEF.finditer(text))):
        acr = m.group(1)
        head = text[:m.start()]
        words = list(re.finditer(r"\S+", head))[-12:]
        caps = [w for w in words if w.group(0)[0].isupper()]
        for k in range(len(caps), 1, -1):
            run = caps[-k:]
            if "".join(w.group(0)[0] for w in run) == acr and \
                    all(not w.group(0)[0].isupper() or w in run for w in words if w.start() >= run[0].start()
                        and w.start() <= run[-1].start()):
                out = out[:run[0].start()] + acr + out[run[-1].end():]
                break
    return out


def label_terms(text: str) -> tuple[frozenset, frozenset, bool]:
    """(measure words, qualifiers, has a change word) for a label or subject.
    Periods, units, numbers, stop words and change words are taken out;
    'per capita' becomes the qualifier per_capita, any other 'per X' per_X."""
    t = V.norm_quote(_expand_acronyms(text or "")).casefold()
    t = re.sub(r"\bper[\s-]+cent\b", " ", t)
    t = re.sub(r"\bper[\s-]+(capita|head|person)\b", " per_capita ", t)
    # any other "per <word>" is a ratio too: costs per resident are not costs
    t = re.sub(r"\bper\s+([a-z]{3,})\b", lambda m: f" per_{_singular(m.group(1))} ", t)
    t = re.sub(r"(?:19|20)\d\d\s*[-/–]\s*\d{2,4}|\b(?:19|20)\d\d\b|\d+(?:[.,]\d+)*", " ", t)
    measure, quals, change = set(), set(), False
    for w in re.findall(r"[a-z_][a-z0-9_']*", t):
        w = w.strip("'")
        if w.endswith("'s"):
            w = w[:-2]
        if w.startswith("per_"):
            quals.add(w)
        elif w in _QUALIFIER_WORDS:
            quals.add(_QUALIFIER_WORDS[w])
        elif w in _CHANGE_WORDS:
            change = True
        elif w in _STOP or w in _UNIT_WORDS or w in _PERIOD_WORDS or len(w) < 2:
            continue
        else:
            measure.add(_singular(w))
    return frozenset(measure), frozenset(quals), change


def is_generic(measure: frozenset) -> bool:
    return not measure or measure <= _GENERIC


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------

_MONTHS = {m: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), 1)}
_FY = re.compile(r"(?<!\d)((?:19|20)\d\d)\s*[-/–]\s*((?:19|20)?\d\d)(?!\d)")
_YEAR_ENDED = re.compile(
    r"\b(?:year|period|twelve months|12 months)\s+(?:ended|ending|to)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+((?:19|20)\d\d)",
    re.I)
_AS_AT = re.compile(
    r"\b(?:as\s+at|as\s+of|at)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+((?:19|20)\d\d)",
    re.I)
_DATE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\s+((?:19|20)\d\d)\b", re.I)
_YEAR = re.compile(r"(?<![\d.,£$€\-–/])((?:19|20)\d\d)(?![\d%]|[.,]\d|\s*[-/–]\s*\d)")


def _fy(a: str, b: str) -> str | None:
    y1 = int(a)
    y2 = int(b) if len(b) == 4 else (y1 // 100) * 100 + int(b)
    if y2 != y1 + 1:
        return None
    return f"FY{y1}-{str(y2)[-2:]}"


def periods_in(text: str) -> list[tuple[int, int, str]]:
    """Every period written in text, normalised: (start, end, period).
    '2024-25', '2024/25', '2024-2025', 'financial year 2024/25' and 'year ended
    31 March 2025' all give 'FY2024-25'; a year alone gives '2024'; 'as at 31
    March 2025' gives the date '2025-03-31'. A year ending in December is the
    calendar year."""
    text = text or ""
    out, taken = [], []

    def free(s, e):
        return not any(a < e and s < b for a, b in taken)

    for rx, kind in ((_YEAR_ENDED, "ended"), (_AS_AT, "at"), (_FY, "fy"), (_DATE, "date"), (_YEAR, "year")):
        for m in rx.finditer(text):
            if not free(m.start(), m.end()):
                continue
            if kind == "fy":
                p = _fy(m.group(1), m.group(2))
            elif kind == "ended":
                mon, y = _MONTHS[m.group(2).lower()], int(m.group(3))
                p = str(y) if mon == 12 else f"FY{y - 1}-{str(y)[-2:]}"
            elif kind in ("at", "date"):
                p = f"{m.group(3)}-{_MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
            else:
                p = m.group(1)
            if p is None:
                continue
            out.append((m.start(), m.end(), p))
            taken.append((m.start(), m.end()))
    return sorted(out)


def previous_period(p: str) -> str | None:
    m = re.fullmatch(r"FY(\d{4})-\d\d", p or "")
    if m:
        y = int(m.group(1)) - 1
        return f"FY{y}-{str(y + 1)[-2:]}"
    if re.fullmatch(r"\d{4}", p or ""):
        return str(int(p) - 1)
    return None


# ---------------------------------------------------------------------------
# Values and units
# ---------------------------------------------------------------------------

def _places(raw: str) -> int:
    m = re.search(r"\.(\d+)", raw or "")
    return len(m.group(1)) if m else 0


def _unit_of_token(text: str, n: dict, default=None):
    """(dimension, factor, display) written with the number, else default."""
    u = V._token_unit_scale(text, n)
    return u if u is not None else default


def _base(fact_or_value, factor=None) -> Decimal:
    if isinstance(fact_or_value, dict):
        return fact_or_value["value"] * fact_or_value["factor"]
    return fact_or_value * factor


def _body(chunk: dict) -> str:
    """The chunk's own text: raw_text when kept, else the text without the
    'Section:' line chunking adds."""
    m = chunk["meta"] if "meta" in chunk and chunk["meta"] else {}
    if "raw_text" in m and isinstance(m["raw_text"], str) and m["raw_text"].strip():
        return m["raw_text"]
    lines = (chunk["text"] or "").split("\n")
    if lines and lines[0].startswith("Section: "):
        lines = lines[1:]
    return "\n".join(lines)


def _location(chunk: dict, **extra) -> dict:
    m = chunk["meta"] if "meta" in chunk and chunk["meta"] else {}
    loc = {"chunk_id": chunk["chunk_id"], "part_id": chunk["part_id"],
           "document_id": chunk["document_id"] if "document_id" in chunk else None,
           "page_physical": chunk["page_physical"] if "page_physical" in chunk else None,
           "page_printed": chunk["page_printed"] if "page_printed" in chunk else None,
           "bbox": chunk["bbox"] if "bbox" in chunk else None, "kind": chunk["kind"],
           "block_id": m["block_id"] if "block_id" in m else None,
           "section": m["heading_chain"][-1] if "heading_chain" in m and m["heading_chain"] else None}
    loc.update(extra)
    return loc


def _reading(chunk: dict) -> dict:
    m = chunk["meta"] if "meta" in chunk and chunk["meta"] else {}
    r = {"provenance": chunk["provenance"] if "provenance" in chunk else None,
         "quality_class": chunk["quality_class"] if "quality_class" in chunk else None,
         "flags": list(chunk["quality_flags"]) if "quality_flags" in chunk and chunk["quality_flags"] else []}
    if "arithmetic" in m:
        r["arithmetic"] = m["arithmetic"]
    return r


def _fact(*, value: Decimal, raw: str, unit, kind: str, measure: frozenset, quals: frozenset,
          scope: frozenset = frozenset(), period: str | None, source: str, chunk: dict, loc: dict,
          context: str, role: str | None = None) -> dict:
    dim, factor, udisp = unit if unit is not None else (None, Decimal(1), None)
    return {"value": value, "raw": raw, "places": _places(raw), "unit_dim": dim, "factor": factor,
            "unit": udisp, "kind": kind, "role": role, "measure": tuple(sorted(measure)),
            "qualifiers": tuple(sorted(quals)), "scope": tuple(sorted(scope)), "period": period,
            "source": source, "reading": _reading(chunk), "location": loc,
            "context": " ".join((context or "").split())[:300]}


# ---------------------------------------------------------------------------
# Text facts
# ---------------------------------------------------------------------------

_SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[\"'(\[]?[A-Z£$€0-9])")
_CHANGE_BEFORE = re.compile(
    r"\b(?P<w>increased|decreased|rose|fell|grew|declined|dropped|went\s+up|went\s+down|up|down|"
    r"rise|fall|increase|decrease|growth|reduction|reduced|cut|drop|decline|climbed|slipped|jumped|"
    r"expanded|contracted|shrank|improved|worsened)\b(?:\s+(?:slightly|sharply|strongly|marginally|"
    r"significantly|broadly|only|just|a\s+further|further|again|overall|by\s+around|by\s+about|"
    r"around|about|some|nearly|almost|of\s+around|of\s+about|by\s+nearly))?\s*(?:by|of)?\s*$", re.I)
_CHANGE_AFTER = re.compile(r"^\s*(?P<w>higher|lower|more|less|up|down|above|below|increase|decrease|"
                           r"rise|fall|growth|reduction)\b", re.I)
_PRIOR_BEFORE = re.compile(
    r"\b(?:from|compared\s+(?:with|to)|relative\s+to|against|vs\.?|versus|up\s+from|down\s+from|"
    r"than)\s*(?:the\s+)?(?:[£$€]\s*)?$", re.I)
_PART_OF = re.compile(r"\b(?:of\s+(?:this|which|that|these|whom)|including|includes)\b", re.I)
_OF_AFTER = re.compile(r"^\s*(?:\([^)]*\)\s*)?of\s+((?:[A-Za-z][\w'-]*\s*){1,6})")
# "rose from X to Y" is a movement (X prior, Y current), "ranged from X to Y" a range
_MOVEMENT = re.compile(r"\b(?:rose|fell|increased|decreased|grew|declined|dropped|moved|changed|climbed|"
                       r"slipped|went\s+(?:up|down)|up|down|rising|falling|reduced|improved|worsened)\s+"
                       r"(?:\S+\s+){0,3}from\b(?:(?!\bfrom\b).)*$", re.I)
_RANGE_AFTER = re.compile(r"^\s*(?:to|-|–|and)\s*[(£$€]?\s*\d")
_BY_TO = re.compile(r"\bby\s+[£$€]?\s*[\d.,]+\s*(?:%|per\s*cent|bn|mn|m|k|p|million|billion)?\s*to\s*[£$€]?\s*$", re.I)
_RANGE_BEFORE = re.compile(r"(?:\d\s*(?:%|m|bn|k|million|billion)?\s*(?:to|-|–)|\bbetween)\s*[£$€]?\s*$", re.I)
_PERIOD_AFTER = re.compile(r"^\s*(?:(?:million|billion|thousand|bn|mn|m|k|%|per\s*cent)\s+)?(?:in|for|during|over)\s+(?:the\s+)?(?:financial\s+|calendar\s+)?(?:year\s+)?$", re.I)


def _sentences(text: str) -> list[str]:
    t = " ".join((text or "").split())
    return [s for s in _SENT_SPLIT.split(t) if s.strip()]


def _subject_before(seg: str) -> tuple[str, bool]:
    """Words of a clause before its verb: (subject text, found a verb)."""
    s = _LEAD_PREP.sub("", seg, count=1)
    s = _CONNECT.sub("", s, count=1)
    words = re.findall(r"\S+", s)
    bare = [re.sub(r"[^a-z]", "", w.lower()) for w in words]
    for i, w in enumerate(bare):
        if w in _VERBS:
            if w not in _AUXILIARY and ((i + 1 < len(bare) and bare[i + 1] in _VERBS)
                                        or any(x in _AUXILIARY for x in bare[i + 1:])):
                continue         # "costs were", "costs per resident were": the first word is a noun
            return " ".join(words[:i]), True
    return s, False


def _is_pronoun(subject: str) -> bool:
    ws = [w for w in _WORD.findall(subject.casefold()) if w not in ("the", "a", "an")]
    return bool(ws) and all(w in _PRONOUN_WORDS or w in _STOP for w in ws) and ws[0] in _PRONOUN_WORDS


def _closed_bracket_between(sent: str, ps: int, start: int) -> bool:
    """A period inside a bracket that closes before the value ('(2030-31:
    £5m), of which £2m') belongs to the bracket only."""
    depth = 0
    for ch in sent[ps:start]:
        if ch == ")":
            if depth == 0:
                return True
            depth -= 1
        elif ch == "(":
            depth += 1
    return False


def _value_period(sent: str, start: int, end: int, plist: list, n_values: int) -> str | None:
    """The period a value belongs to: one written right after it ('0.9% in
    2023-24'), else the nearest one before it in the sentence, else the only
    one in the sentence when the value is the sentence's only value."""
    for ps, pe, p in plist:
        if ps >= end and _PERIOD_AFTER.match(sent[end:ps]) is not None and ps - end <= 30:
            return p
    before = [p for ps, pe, p in plist if pe <= start and not _closed_bracket_between(sent, ps, start)]
    if before:
        return before[-1]
    ps_ = {p for _, _, p in plist}
    return next(iter(ps_)) if len(ps_) == 1 and n_values == 1 else None


def text_facts(chunk: dict, *, source: str = "text") -> list[dict]:
    """Facts from prose: one per number with a written unit (%, currency or a
    scale word). The measure is the subject of the value's clause; a pronoun
    subject ('it', 'this', 'the figure') takes the last measure named in the
    same paragraph. A value after a change word ('rose by', 'fell by', 'up')
    or before one ('2.9% higher') is a change, signed by the word; a value
    after 'from', 'compared with', 'than' is the prior value of a comparison."""
    out = []
    last_measure: tuple[frozenset, frozenset] | None = None
    for sent in _sentences(_body(chunk)):
        masked, _ = V.mask_non_quantities(sent)
        plist = periods_in(sent)
        nums = [n for n in V.numbers_in(masked) if n["value"] is not None]
        prev_end = 0
        subj = None
        for i, n in enumerate(nums):
            seg = sent[prev_end:n["start"]]
            prev_end = n["end"]
            unit = _unit_of_token(masked, n)
            sub_text, has_verb = _subject_before(seg)
            m_words, q_words, _ = label_terms(sub_text)
            own = False
            if _is_pronoun(sub_text) and last_measure is not None:
                subj, own = last_measure, True
            elif (has_verb or i == 0) and not is_generic(m_words) and len(m_words) <= 8:
                subj, own = (m_words, q_words), True
                last_measure = subj
            elif not is_generic(label_terms(seg)[0]) or _PART_OF.search(seg):
                subj = None          # words between the values but no clear subject: ambiguous
            before = sent[max(0, n["start"] - 60):n["start"]]
            after = sent[n["end"]:n["end"] + 60]
            this = subj
            mo = _OF_AFTER.match(after)
            if not own and mo is not None:
                aw, aq, _ = label_terms(mo.group(1))
                this = (aw, aq) if not is_generic(aw) else None    # "£22m of widget liabilities"
            movement = _MOVEMENT.search(sent[max(0, n["start"] - 90):n["start"]]) is not None
            cb, ca = _CHANGE_BEFORE.search(before), _CHANGE_AFTER.match(after)
            by_to = cb is not None or _BY_TO.search(before) is not None     # "rose by X to Y"
            if unit is None or this is None or \
                    (not movement and not by_to and (_RANGE_AFTER.match(after) or _RANGE_BEFORE.search(before))):
                continue
            kind, role = "level", None
            sign = Decimal(-1) if n["neg"] else Decimal(1)
            if cb or ca:
                kind = "change"
                w = (cb or ca).group("w").lower().split()[-1]
                if w in _DOWN_WORDS or w in ("less", "below"):
                    sign = -sign if not n["neg"] else sign
            elif _PRIOR_BEFORE.search(before):
                role = "prior"
            measure, quals = this
            _, ctx_q, ctx_change = label_terms(sub_text)
            win = V._window(sent, n["start"], n["end"])
            quals = frozenset(quals | {_QUALIFIER_WORDS[b.split()[0]] for b in V._basis(win)
                                       if b.split()[0] in _QUALIFIER_WORDS})
            if kind == "level" and ctx_change and unit[0] == "percent":
                kind = "change"           # "growth of 0.4%", "GDP growth was 0.4%"
            period = _value_period(sent, n["start"], n["end"], plist, len(nums))
            out.append(_fact(value=sign * n["value"], raw=n["raw"], unit=unit, kind=kind, measure=measure,
                             quals=quals, period=period, source=source, chunk=chunk, role=role,
                             loc=_location(chunk), context=sent))
    return out


# ---------------------------------------------------------------------------
# Table facts
# ---------------------------------------------------------------------------

def table_facts(chunk: dict) -> list[dict]:
    """Facts from one stored table row (the primary reading's cells). The
    measure is the row label; the period comes from the column header (or the
    table title); the column header's other words are the scope; the unit is
    the cell's own (%), else the column's, else the table's."""
    m = chunk["meta"]
    if "cells" not in m:
        return []
    title = m["title"] if "title" in m and m["title"] else ""
    label = m["row_label"] if "row_label" in m and m["row_label"] else ""
    measure, quals, change = label_terms(label)
    if is_generic(measure) or len(measure) > 10:
        return []
    t_unit = V.unit_scale(m["unit_raw"] if "unit_raw" in m and m["unit_raw"] else
                          (m["unit"] if "unit" in m else None))
    t_periods = {p for _, _, p in periods_in(title)}
    out = []
    for ci, cell in enumerate(m["cells"]):
        if cell["value"] is None or cell["raw"] is None:
            continue
        col = cell["column"] or ""
        if re.match(r"^column \d+ header unknown$", col):
            col = ""
        cps = {p for _, _, p in periods_in(col)}
        period = next(iter(cps)) if len(cps) == 1 else (next(iter(t_periods)) if not cps and len(t_periods) == 1 else None)
        c_unit_n, c_unit_raw = D.find_unit([col])
        if "percent" in cell["kinds"] or (cell["raw"] or "").strip().endswith("%"):
            unit = ("percent", Decimal(1), "%")
        elif c_unit_raw:
            unit = V.unit_scale(c_unit_raw) or t_unit
        else:
            unit = t_unit
        scope_w, scope_q, _ = label_terms(col)
        raw = cell["raw"].strip()
        kind = "change" if change and unit is not None and unit[0] == "percent" else "level"
        out.append(_fact(value=Decimal(str(cell["value"])), raw=raw, unit=unit, kind=kind, measure=measure,
                         quals=quals | scope_q, scope=scope_w, period=period, source="table", chunk=chunk,
                         loc=_location(chunk, table_key=m["table_key"] if "table_key" in m else None,
                                       table_title=" ".join(sorted(label_terms(title)[0] | label_terms(title)[1])) or None,
                                       row_index=m["row_index"] if "row_index" in m else None,
                                       row_label=label, column=cell["column"], column_index=ci),
                         context=f"{label} | {cell['column']}: {raw}"))
    return out


# ---------------------------------------------------------------------------
# Figure facts: geometry-grouped figure text, and number-only blocks
# ---------------------------------------------------------------------------

def figure_text_facts(chunk: dict) -> list[dict]:
    """Facts from a figure_text chunk: each value with the lines grouped
    under it (its label)."""
    m = chunk["meta"]
    out = []
    for g in (m["groups"] if "groups" in m else []):
        key, label = g["key"] or "", g["label"] or ""
        nums = [n for n in V.numbers_in(key) if n["value"] is not None]
        if len(nums) != 1:
            continue
        n = nums[0]
        unit = _unit_of_token(key, n)
        measure, quals, change = label_terms(label)
        if unit is None or is_generic(measure):
            continue
        ps = {p for _, _, p in periods_in(label)}
        kind = "change" if change and unit[0] == "percent" else "level"
        out.append(_fact(value=(-n["value"] if n["neg"] else n["value"]), raw=n["raw"], unit=unit, kind=kind,
                         measure=measure, quals=quals, period=next(iter(ps)) if len(ps) == 1 else None,
                         source="figure", chunk=chunk, loc=_location(chunk, line=key),
                         context=f"{key}: {label}"))
    return out


def _lines(chunk: dict) -> list[str]:
    return [ln.strip() for ln in _body(chunk).split("\n") if ln.strip()]


def _value_line(ln: str) -> dict | None:
    nums = [n for n in V.numbers_in(ln) if n["value"] is not None]
    if len(nums) == 1 and re.fullmatch(r"[\s()\-−–+£$€%.,\d]*(?:bn|m|k|mn|million|billion|thousand)?\s*%?", ln, re.I) \
            and not periods_in(ln):
        return nums[0]
    return None


def _vov(a, b) -> float:
    """Vertical overlap of two boxes, as a share of the smaller height."""
    ov = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, ov) / max(1e-6, min(a[3] - a[1], b[3] - b[1]))


def _hov(a, b) -> float:
    ov = min(a[2], b[2]) - max(a[0], b[0])
    return max(0.0, ov) / max(1e-6, min(a[2] - a[0], b[2] - b[0]))


def value_block_facts(chunks: list[dict]) -> list[dict]:
    """Infographic tiles: a text block made only of numbers (one per line) is
    read with its neighbours on the page. Its label is the nearest short text
    block level with it on the left (else directly above it); its periods are
    a block of only periods directly above it, overlapping it across, with the
    same number of lines (line i goes with line i). General layout rule; no
    page, label or value is named."""
    by_page: dict = {}
    for c in chunks:
        if c["kind"] in ("paragraph", "other", "heading") and c["bbox"] and c["page_physical"]:
            by_page.setdefault((c["part_id"], c["page_physical"]), []).append(c)
    out = []
    for blocks in by_page.values():
        for vb in blocks:
            lines = _lines(vb)
            vals = [_value_line(ln) for ln in lines]
            if not lines or any(v is None for v in vals):
                continue
            units = [_unit_of_token(ln, n) for ln, n in zip(lines, vals)]
            box = vb["bbox"]
            h = box[3] - box[1]
            labels, above_labels, period_blocks = [], [], []
            for ob in blocks:
                if ob is vb:
                    continue
                ol = _lines(ob)
                if not ol:
                    continue
                o = ob["bbox"]
                if all(_value_line(x) is not None for x in ol):
                    continue
                if all(re.fullmatch(r"\W*", _PERIOD_STRIP.sub("", x)) for x in ol):
                    if len(ol) == len(lines) and _hov(o, box) >= 0.5 and o[3] <= box[1] + 0.25 * h \
                            and box[1] - o[3] <= 3 * max(h, o[3] - o[1]):
                        period_blocks.append((box[1] - o[3], ol))
                    continue
                words = len(" ".join(ol).split())
                if words > 15:
                    continue
                if _vov(o, box) >= 0.5 and o[2] <= box[0] + 0.1 * (box[2] - box[0]):
                    labels.append((box[0] - o[2], ob))
                elif _hov(o, box) >= 0.5 and o[3] <= box[1] + 0.25 * h and box[1] - o[3] <= 2 * h:
                    above_labels.append((box[1] - o[3], ob))
            if labels:
                lab = min(labels, key=lambda x: x[0])[1]
            elif above_labels:
                lab = min(above_labels, key=lambda x: x[0])[1]
            else:
                continue
            label_text = " ".join(_lines(lab))
            measure, quals, change = label_terms(label_text)
            if is_generic(measure):
                continue
            pers = None
            if period_blocks:
                pl = min(period_blocks, key=lambda x: x[0])[1]
                pers = [periods_in(x) for x in pl]
                pers = [p[0][2] if len(p) == 1 else None for p in pers]
            for i, (ln, n, unit) in enumerate(zip(lines, vals, units)):
                if unit is None and re.search(r"%|\bper\s*cent\b", label_text, re.I):
                    unit = ("percent", Decimal(1), "%")     # the label carries the unit: "growth (%)"
                if unit is None:
                    continue
                kind = "change" if change and unit[0] == "percent" else "level"
                period = pers[i] if pers else None
                out.append(_fact(value=(-n["value"] if n["neg"] else n["value"]), raw=n["raw"], unit=unit,
                                 kind=kind, measure=measure, quals=quals, period=period, source="figure",
                                 chunk=vb, loc=_location(vb, line=ln, line_index=i,
                                                         label_chunk_id=lab["chunk_id"]),
                                 context=f"{label_text}: {ln}" + (f" ({period})" if period else "")))
    return out


def _panel_pairs(rows: list[dict]) -> list[tuple[dict, dict]] | None:
    """A key-figures panel read as a table: a row of values (label and cells
    each one value) with a row of words right below it, column by column.
    Returns the (value row, label row) pairs when every row is part of one;
    None for an ordinary table."""
    def vals(r):
        m = r["meta"]
        return [m["row_label"] or ""] + [c["raw"] or "" for c in m["cells"]]
    pairs, i = [], 0
    while i + 1 < len(rows):
        v, w = vals(rows[i]), vals(rows[i + 1])
        if len(v) != len(w) or not all(_value_line(x) is not None for x in v if x.strip()) \
                or not v[0].strip() or any(_value_line(x) is not None for x in w if x.strip()):
            return None
        pairs.append((rows[i], rows[i + 1]))
        i += 2
    return pairs if pairs and i == len(rows) else None


def panel_facts(chunks: list[dict]) -> tuple[list[dict], set]:
    """Facts of key-figures panels read as tables (see `_panel_pairs`): each
    value takes the words in the same column of the row below as its label,
    and the period of the table title. Returns the facts and the ids of the
    row chunks read this way (not read again as table rows)."""
    out, used = [], set()
    for t, rows in _tables(chunks):
        pairs = _panel_pairs(rows)
        if pairs is None:
            continue
        tp = {p for _, _, p in periods_in(t["meta"]["title"] or "")}
        period = next(iter(tp)) if len(tp) == 1 else None
        for vr, lr in pairs:
            used |= {vr["chunk_id"], lr["chunk_id"]}
            vm, lm = vr["meta"], lr["meta"]
            vs = [vm["row_label"]] + [c["raw"] for c in vm["cells"]]
            ls = [lm["row_label"]] + [c["raw"] for c in lm["cells"]]
            for j, (v, lab) in enumerate(zip(vs, ls)):
                n = _value_line(v or "")
                if n is None or not lab:
                    continue
                unit = _unit_of_token(v, n)
                measure, quals, change = label_terms(lab)
                if unit is None or is_generic(measure):
                    continue
                kind = "change" if change and unit[0] == "percent" else "level"
                out.append(_fact(value=(-n["value"] if n["neg"] else n["value"]), raw=n["raw"], unit=unit,
                                 kind=kind, measure=measure, quals=quals, period=period, source="figure",
                                 chunk=vr, loc=_location(vr, line=v, line_index=j, label_chunk_id=lr["chunk_id"]),
                                 context=f"{lab}: {v}" + (f" ({period})" if period else "")))
    return out, used


_PERIOD_STRIP = re.compile(r"(?:19|20)\d\d\s*[-/–]\s*\d{2,4}|(?:19|20)\d\d|\b(?:FY|Q[1-4]|H[12])\b", re.I)


# ---------------------------------------------------------------------------
# Chart readings (model-read, approximate)
# ---------------------------------------------------------------------------

def chart_reading_facts(chart_chunk: dict, reading: dict) -> list[dict]:
    """Facts from a stored chart reading (charts.CHART_SCHEMA). The measure is
    the chart's title (else its caption); a label that is a period is the
    period, any other label adds to the measure. Always model-read."""
    title = reading["title"] if "title" in reading and reading["title"] else ""
    cm = chart_chunk["meta"]["chart"] if "chart" in chart_chunk["meta"] else {}
    if not title and "caption" in cm and cm["caption"]:
        title = cm["caption"]
    out = []
    for i, v in enumerate(reading["values"] if "values" in reading else []):
        nums = [n for n in V.numbers_in(v["value"]) if n["value"] is not None]
        if len(nums) != 1:
            continue
        n = nums[0]
        unit = _unit_of_token(v["value"], n) or V.unit_scale(v["unit"]) or \
            (("percent", Decimal(1), "%") if "%" in (v["unit"] or "") else None)
        ps = periods_in(v["label"])
        label_rest = v["label"] if not ps else ""
        measure, quals, change = label_terms(title + " " + label_rest)
        if unit is None or is_generic(measure):
            continue
        kind = "change" if change and unit[0] == "percent" else "level"
        f = _fact(value=(-n["value"] if n["neg"] else n["value"]), raw=v["value"], unit=unit, kind=kind,
                  measure=measure, quals=quals, period=ps[0][2] if len(ps) == 1 else None,
                  source="chart_reading", chunk=chart_chunk,
                  loc=_location(chart_chunk, line=v["label"], line_index=i), context=f"{title}: {v['label']} {v['value']}")
        f["reading"]["model_read"] = True
        f["reading"]["how"] = v["how"] if "how" in v else None
        out.append(f)
    return out


# ---------------------------------------------------------------------------
# All facts of a ticket
# ---------------------------------------------------------------------------

TEXT_KINDS = ("paragraph", "email_message")


def facts(chunks: list[dict], chart_readings: list[tuple[dict, dict]] | None = None) -> list[dict]:
    """Every fact in the chunks (and the given (chart chunk, reading) pairs).
    Blocks read as infographic tiles are not also read as prose."""
    out = value_block_facts(chunks)
    tile_ids = {f["location"]["chunk_id"] for f in out}
    marked = D.group_tables({c["chunk_id"]: c for c in chunks})
    pf, panel_rows = panel_facts(chunks)
    out += pf
    for c in chunks:
        if c["chunk_id"] in tile_ids or c["chunk_id"] in panel_rows:
            continue
        if c["kind"] in TEXT_KINDS:
            out += text_facts(c, source="email" if c["kind"] == "email_message" else "text")
        elif c["kind"] == "table_row":
            out += [dict(f, group=D.covers_group(c, marked)) for f in table_facts(c)]
        elif c["kind"] == "figure_text":
            out += figure_text_facts(c)
    for ch, rd in chart_readings or []:
        out += chart_reading_facts(ch, rd)
    return out


# ---------------------------------------------------------------------------
# Issues
# ---------------------------------------------------------------------------

ISSUE_TYPES = ("conflict", "arithmetic", "calculation", "unit", "date", "broken_reference",
               "missing", "ambiguous")
CLASSES = ("unchecked", "source_inconsistency", "extraction_error", "uncertain")
SOURCE_NAMES = {"text": "text", "table": "table", "figure": "graphic", "chart_reading": "chart reading",
                "email": "email"}


def where(loc: dict) -> str:
    """'page 18 (printed 17)' / 'the email'."""
    if loc["page_physical"] is None:
        return "the email" if loc["kind"] == "email_message" else "the ticket"
    pr = loc["page_printed"]
    return f"page {loc['page_physical']}" + (f" (printed {pr})" if pr not in (None, "", str(loc["page_physical"])) else "")


def evidence(f: dict) -> dict:
    """A fact as stored in an issue: JSON-safe, nothing recomputed."""
    return {"raw": f["raw"], "value": str(f["value"]), "unit": f["unit"], "unit_dim": f["unit_dim"],
            "kind": f["kind"], "period": f["period"], "source": f["source"],
            "measure": list(f["measure"]), "qualifiers": list(f["qualifiers"]), "scope": list(f["scope"]),
            "context": f["context"], "reading": f["reading"], "location": f["location"]}


def _measure_text(f: dict) -> str:
    q = [x.replace("_", " ") for x in f["qualifiers"]]
    return " ".join(list(f["measure"]) + q) + (" (change)" if f["kind"] == "change" else "")


def issue(type_: str, summary: str, evid: list[dict], *, match: str = "exact", details: dict | None = None) -> dict:
    assert type_ in ISSUE_TYPES
    locs = [e["location"] for e in evid if "location" in e]
    key_parts = [type_] + sorted(f"{x['chunk_id']}:{x['line'] if 'line' in x else ''}:"
                                 f"{x['column'] if 'column' in x else ''}" for x in locs)
    return {"type": type_, "class": "unchecked", "summary": summary, "evidence": evid, "match": match,
            "chunk_ids": sorted({x["chunk_id"] for x in locs}),
            "pages": sorted({x["page_physical"] for x in locs if x["page_physical"] is not None}),
            "key": D.sha256_text("|".join(key_parts))[:16], "details": details or {}, "readings": []}


def _quantum(f: dict) -> Decimal:
    return Decimal(1).scaleb(-f["places"]) * f["factor"]


def agree(a: dict, b: dict) -> bool:
    """Same value after rounding to the coarser precision (28.9bn agrees with
    28,873m). Levels compare sizes (a bracketed figure and a word such as
    'deficit' are both negatives); changes compare signs too."""
    va, vb = _base(a), _base(b)
    if a["kind"] == "level":
        va, vb = abs(va), abs(vb)
    q = max(_quantum(a), _quantum(b))
    return abs(va - vb) <= q / 2


def _scaled_alike(a: dict, b: dict) -> bool:
    """Values that agree once one side is rescaled by a thousand, million or
    billion: a scale written wrongly on one side (a unit issue)."""
    va, vb = abs(_base(a)), abs(_base(b))
    if not va or not vb:
        return False
    for k in (3, 6, 9):
        f = Decimal(10) ** k
        for x, y in ((va * f, vb), (vb * f, va)):
            q = max(_quantum(a), _quantum(b)) * f
            if abs(x - y) <= q / 2:
                return True
    return False


def _comparable(f: dict) -> bool:
    return f["role"] != "prior" and f["period"] is not None and f["unit_dim"] is not None \
        and not is_generic(frozenset(f["measure"]))


def _same_table(a: dict, b: dict) -> bool:
    """Two values of one table, one chart or one graphic: different series or
    cells, never compared with each other here."""
    la, lb = a["location"], b["location"]
    if la["chunk_id"] == lb["chunk_id"] and a["source"] not in _PROSE:
        return True
    # the parts of a split table (keys 'p0001-t001' and 'p0001-t001-2') are one printed table
    return "table_key" in la and "table_key" in lb and la["table_key"] is not None and lb["table_key"] is not None \
        and la["table_key"][:10] == lb["table_key"][:10] and la["part_id"] == lb["part_id"]


def _same_spot(a: dict, b: dict) -> bool:
    la, lb = a["location"], b["location"]
    return la["chunk_id"] == lb["chunk_id"] and a["raw"] == b["raw"] and a["context"] == b["context"]


_PROSE = ("text", "email")


def _same_context(a: dict, b: dict) -> bool:
    """Two prose values are compared only inside one paragraph (the same
    words in two paragraphs often describe two schemes or two bodies); two
    table values only when their tables have the same title. Prose against a
    table, a graphic or a chart is compared anywhere."""
    la, lb = a["location"], b["location"]
    if a["source"] in _PROSE and b["source"] in _PROSE:
        return la["chunk_id"] == lb["chunk_id"] or \
            (la["block_id"] is not None and la["block_id"] == lb["block_id"] and la["part_id"] == lb["part_id"])
    if a["source"] == "table" and b["source"] == "table":
        # the group's statement and the organisation's own one give two right values, not a conflict
        return la["table_title"] is not None and la["table_title"] == lb["table_title"] and a["group"] == b["group"]
    return True


_NAME_WORD = re.compile(r"(?<=\s)[A-Z][\w’'&-]*")


def _names(sentence: str) -> set[str]:
    """Capitalised words after the first word, months left out: the named
    bodies, schemes and people a sentence is about."""
    return {w.lower().rstrip("’'s") for w in _NAME_WORD.findall(sentence)} - set(_MONTHS)


def _distinct_prose(a: dict, b: dict) -> bool:
    """Two prose values that are never one measure stated twice: both in one
    sentence ('mean 18% and median 21.2%', 'turnover 16.3%, against an
    average of 7.4%'), or in two sentences that each name someone or something
    the other does not (two schemes, two suppliers)."""
    if a["source"] not in _PROSE or b["source"] not in _PROSE:
        return False
    if a["context"] == b["context"]:
        return True
    na, nb = _names(a["context"]), _names(b["context"])
    return bool(na - nb) and bool(nb - na)


def _pick(cluster: list[dict]) -> dict:
    """The representative of agreeing facts: printed sources before model reads."""
    order = {"table": 0, "text": 1, "figure": 2, "email": 3, "chart_reading": 4}
    return sorted(cluster, key=lambda f: (order[f["source"]], f["location"]["page_physical"] or 0))[0]


def _pair_summary(a: dict, b: dict, what: str) -> str:
    sa, sb = SOURCE_NAMES[a["source"]], SOURCE_NAMES[b["source"]]
    if where(a["location"]) == where(b["location"]):
        return f"{where(a['location'])}: {what} {a['raw']} ({sa}) and {b['raw']} ({sb})"
    return f"{what} {a['raw']} ({sa}, {where(a['location'])}) and {b['raw']} ({sb}, {where(b['location'])})"


def conflicts(fs: list[dict], *, similar=None) -> list[dict]:
    """Value conflicts: facts with the same measure key (the exact set of
    label words), qualifiers, scope, period, unit dimension and kind whose
    values differ after rounding to the coarser precision. Across all pages
    and attachments; never inside one table (that is the arithmetic check's).
    Two values that differ only by a factor of a thousand, million or billion
    are a unit issue instead.

    similar: optional callable(measure_a, measure_b) -> bool for measures
    named differently (a paraphrase pass, off by default); a pair found only
    that way is labelled 'similarity', never certain."""
    groups: dict = {}
    for f in fs:
        if _comparable(f):
            k = (f["measure"], f["qualifiers"], f["scope"], f["period"], f["unit_dim"], f["kind"])
            groups.setdefault(k, []).append(f)
    out = []
    seen = set()

    def compare(members: list[dict], match: str):
        clusters: list[list[dict]] = []
        for f in members:
            for cl in clusters:
                if any(agree(f, g) for g in cl):
                    cl.append(f)
                    break
            else:
                clusters.append([f])
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                pairs = [(a, b) for a in clusters[i] for b in clusters[j]
                         if not _same_table(a, b) and not _same_spot(a, b) and _same_context(a, b)
                         and not _distinct_prose(a, b)]
                if not pairs:
                    continue
                a, b = pairs[0] if len(pairs) == 1 else (_pick([p[0] for p in pairs]), _pick([p[1] for p in pairs]))
                if _same_table(a, b):
                    a, b = pairs[0]
                t = "unit" if _scaled_alike(a, b) else "conflict"
                what = ("this measure is stated as" if t == "conflict" else
                        "this measure is stated at scales a thousand-fold apart:")
                iss = issue(t, _pair_summary(a, b, what) + (" (measure matched by similarity)" if match != "exact" else ""),
                            [evidence(a), evidence(b)], match=match,
                            details={"measure": _measure_text(a), "period": a["period"], "unit": a["unit_dim"],
                                     "agreeing": [[evidence(x)["location"]["chunk_id"] for x in clusters[i]],
                                                  [evidence(x)["location"]["chunk_id"] for x in clusters[j]]]})
                if iss["key"] not in seen:
                    seen.add(iss["key"])
                    out.append(iss)

    for members in groups.values():
        compare(members, "exact")
    if similar is not None:
        keys = list(groups)
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                ka, kb = keys[i], keys[j]
                if ka[1:] == kb[1:] and ka[0] != kb[0] and similar(ka[0], kb[0]):
                    compare(groups[ka] + groups[kb], "similarity")
    return out


def repeated_row_issues(chunks: list[dict]) -> list[dict]:
    """A row that two tables print, where an amount of it differs, or has a minus in one of them only. The names, years
    and columns have to match, the tables need the same title (one may say more), and the rows already share an amount:
    the same words alone often stand for two things. An amount found in another row of the same column of the other
    table is split up differently there and is no contradiction."""
    marked = D.group_tables({c["chunk_id"]: c for c in chunks})
    rows, columns = [], {}
    for c in chunks:
        m = c["meta"]
        name = V._name_stems(m["row_label"]) if c["kind"] == "table_row" and "cells" in m else None
        if not name:
            continue
        cells, t_unit = [], V.unit_scale(m["unit_raw"] if "unit_raw" in m else None)
        for i, x in enumerate(m["cells"]):
            if x["value"] is None or not x["raw"]:
                continue
            col, title = x["column"] or "", (m["title"] if "title" in m else None) or ""
            unit = V._printed_unit(x["raw"], col, m["row_label"], c) or t_unit
            value, factor = Decimal(str(x["value"])), unit[1] if unit else Decimal(1)
            cell = {"i": i, "raw": x["raw"].strip(), "column": col, "base": abs(value) * factor, "minus": value < 0,
                    "quantum": Decimal(1).scaleb(-_places(x["raw"])) * factor, "dim": unit[0] if unit else None,
                    "periods": {p for _, _, p in periods_in(col)} or {p for _, _, p in periods_in(title)},
                    "scope": set(re.findall(r"[a-z]{3,}", col.casefold())) - {"total"} - set(_MONTHS),
                    "telling": len(re.sub(r"\D", "", x["raw"]).strip("0")) >= 3}     # 10 or 5.0 is shared by chance
            cells.append(cell)
            columns.setdefault((m["table_chunk_id"], col), []).append((c["chunk_id"], cell["base"]))
        rows.append((c, name, cells, title_of(c), V._bodies(m["row_label"], *V._headings(c)), D.covers_group(c, marked)))

    def elsewhere(x: dict, other: dict, y: dict) -> bool:
        return any(cid != other["chunk_id"] and v == x["base"] for cid, v in columns[(other["meta"]["table_chunk_id"], y["column"])])

    rows.sort(key=lambda r: r[0]["page_physical"] or 0)
    out = []
    for n, (a, name_a, cells_a, title_a, *about_a) in enumerate(rows):
        for b, name_b, cells_b, title_b, *about_b in rows[n + 1:]:
            ka, kb = a["meta"]["table_key"], b["meta"]["table_key"]
            if len(name_a & name_b) < 0.75 * len(name_a | name_b) or about_a != about_b \
                    or a["part_id"] == b["part_id"] and ka[:10] == kb[:10] \
                    or not (title_a and title_b and (title_a <= title_b or title_b <= title_a)):
                continue
            shared = [(x, y) for x in cells_a for y in cells_b if x["telling"] and x["base"] == y["base"] and x["dim"] == y["dim"]]
            pairs = [(x, y) for x in cells_a for y in cells_b
                     if x["dim"] == y["dim"] and x["periods"] and x["periods"] == y["periods"]]
            differ = [(x, y) for x, y in pairs if shared and x["scope"] == y["scope"]
                      and abs(x["base"] - y["base"]) > max(x["quantum"], y["quantum"]) / 2
                      and not elsewhere(x, b, y) and not elsewhere(y, a, x)]
            # all amounts the other way round is a way of showing them; one of several is not
            steady = any(x["minus"] == y["minus"] for x, y in shared)
            signs = [(x, y) for x, y in pairs if steady and (x, y) in shared and x["minus"] != y["minus"]]
            if not differ and not signs:
                continue
            pa, pb = where(_location(a)), where(_location(b))
            said = [f"'{x['column']}' is {x['raw']} on {pa} and {y['raw']} on {pb}" for x, y in differ]
            for minus, page, other in ((True, pa, pb), (False, pb, pa)):
                if got := [(x if minus else y)["raw"] for x, y in signs if x["minus"] is minus]:
                    said.append(f"{' and '.join(dict.fromkeys(got))} {'has' if len(set(got)) == 1 else 'have'} a minus on {page}, not on {other}")
            out.append(issue("conflict", f"'{a['meta']['row_label']}' is printed in two tables that do not agree: " + "; ".join(said),
                             [_cell_ev(r, cell["i"], f"{r['meta']['row_label']} | {cell['column']}")
                              for x, y in [*differ, *signs] for r, cell in ((a, x), (b, y))],
                             details={"two_tables": True}))
    return out


def title_of(c: dict) -> set[str]:
    return V._name_stems(c["meta"]["title"] if "title" in c["meta"] else None)


# ---------------------------------------------------------------------------
# Step 3: arithmetic, calculations, units, dates, references, missing
# ---------------------------------------------------------------------------

def _tables(chunks: list[dict]) -> list[tuple[dict, list[dict]]]:
    """(table chunk, its row chunks in order)."""
    rows: dict = {}
    for c in chunks:
        if c["kind"] == "table_row" and "table_chunk_id" in c["meta"]:
            rows.setdefault(c["meta"]["table_chunk_id"], []).append(c)
    return [(c, sorted(rows[c["chunk_id"]] if c["chunk_id"] in rows else [],
                       key=lambda r: r["meta"]["row_index"]))
            for c in chunks if c["kind"] == "table"]


def _reading_of(rows: list[dict]) -> D.Reading:
    """The primary reading rebuilt from the stored row chunks."""
    cols = []
    rs = []
    for r in rows:
        cells = r["meta"]["cells"]
        if len(cells) > len(cols):
            cols = [c["column"] for c in cells]
        rs.append(D.Row(label=r["meta"]["row_label"] or "",
                        cells=[D.Cell(raw=c["raw"], kinds=list(c["kinds"]), value=c["value"]) for c in cells],
                        flags=[f for f in (r["quality_flags"] if "quality_flags" in r else None) or [] if f == D.GROUP_NAME]))
    return D.Reading(name="primary", reader="stored", provenance="", columns=cols, label_header=None,
                     headers_complete=True, rows=rs, arithmetic="")


def _cell_ev(row: dict, col: int, note: str) -> dict:
    cell = row["meta"]["cells"][col]
    m = row["meta"]
    return {"raw": cell["raw"], "value": str(cell["value"]), "source": "table", "context": note,
            "reading": _reading(row),
            "location": _location(row, table_key=m["table_key"], row_index=m["row_index"],
                                  row_label=m["row_label"], column=cell["column"], column_index=col)}


def _printed_in(row: dict, col: int) -> int:
    """The column that holds the value join_side_by_side put into col."""
    return col if row["meta"]["cells"][col]["value"] is not None else col + 1


def _fmt(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


_TOTAL_COLUMN = re.compile(r"\W*\btotal$", re.I)


def _number(cell: D.Cell) -> float | None:
    """A cell's value; a dash or a blank is 0, an unread cell None."""
    return cell.value if cell.value is not None else 0.0 if {"dash_empty", "empty"} & set(cell.kinds) else None


def across_checks(rd: D.Reading) -> list[dict]:
    """Rows whose 'Total' column is not the sum of the columns it covers (those before it under the same heading).
    Reported only when the table itself shows that this column is such a sum: at least 4 rows agree, and
    twice as many as disagree."""
    cols = [D.clean_text(c or "") for c in rd.columns]
    ratio = D.ratio_columns(rd)
    good, bad = 0, []
    for c, name in enumerate(cols):
        if c in ratio or not _TOTAL_COLUMN.search(name):
            continue
        prefix, parts = _TOTAL_COLUMN.sub("", name), []
        for k in range(c - 1, -1, -1):
            if k in ratio or _TOTAL_COLUMN.search(cols[k]) or not cols[k].startswith(prefix):
                break
            parts.insert(0, k)
        for i, r in enumerate(rd.rows):
            if len(parts) < 2 or c >= len(r.cells) or r.cells[c].value is None:
                continue
            vals = [_number(r.cells[k]) for k in parts]
            if None in vals or not any(vals):
                continue
            if D.near(sum(vals), r.cells[c].value):
                good += 1
            else:
                bad.append({"row": i, "column": c, "stated": r.cells[c].value, "sum": sum(vals),
                            "parts": [(i, k) for k, v in zip(parts, vals) if v], "of": "the values in its row",
                            "confirmed": "the other rows of the table do add up across"})
    return bad if good >= 4 and good >= 2 * len(bad) else []


def _row_kind(label: str) -> str:
    """'142 / Pensions / Provision' and 'Provisions (Note 19)' are both 'provision'."""
    last = re.sub(r"\([^)]*\)", " ", D.clean_text(label).split(" / ")[-1])
    return " ".join(_singular(w) for w in last.lower().split())


def kind_checks(rd: D.Reading) -> list[dict]:
    """A table of items in groups ('140 / Loans / Payables') can end with one sum per kind of row ('Payables (Note 9)')
    and a total. A sum per kind that is off is reported only when the items themselves add up to the printed
    total, so the misprint is in the sum per kind and not in an item or the total."""
    kinds = [_row_kind(r.label) for r in rd.rows]
    sums = {i: [k for k in range(i) if " / " in rd.rows[k].label and kinds[k] == kinds[i]]
            for i, r in enumerate(rd.rows) if kinds[i] and " / " not in r.label}
    sums = {i: m for i, m in sums.items() if len(m) >= 2}
    total = next((i for i, r in enumerate(rd.rows) if sums and i > max(sums)
                  and D.clean_text(r.label).lower().startswith("total")), None)
    if len(sums) < 2 or total is None:
        return []
    items = range(min(sums))
    if sorted(k for m in sums.values() for k in m) != list(items):       # every item belongs to one sum
        return []
    out = []
    for c, cell in enumerate(rd.rows[total].cells):
        val = {k: _number(rd.rows[k].cells[c]) if c < len(rd.rows[k].cells) else None for k in [*items, *sums]}
        if cell.value is None or None in val.values() or not D.near(sum(val[k] for k in items), cell.value):
            continue
        for i, m in sums.items():
            made = sum(val[k] for k in m)
            if rd.rows[i].cells[c].value is not None and abs(made - val[i]) > max(1.0, 0.5 * len(m)):  # parts are rounded one by one
                out.append({"row": i, "column": c, "stated": val[i], "sum": made, "total_row": total,
                            "parts": [(k, c) for k in m if val[k]],
                            "of": f"the {len(m)} '{rd.rows[m[0]].label.split(' / ')[-1]}' rows above it",
                            "confirmed": "the rows add up to the table's own total"})
    return out


def _fmt_like(x: float, printed: str) -> str:
    """A sum written the way the table writes its numbers: (10) and not -10 beside a number in brackets."""
    return f"({_fmt(-x)})" if x < 0 and "(" in printed else _fmt(x)


def _looks_like_misprint(x: dict, checks: list[dict]) -> bool:
    """Is a total that is off still surely the sum of the rows above it? Yes when it adds up in another column;
    when no other column can be checked, only if one digit is different."""
    others = [y["ok"] for y in checks if y["row"] == x["row"] and y["column"] != x["column"]]
    a, b = _fmt(x["stated"]), _fmt(x["sum"])
    return any(others) if others else len(a) == len(b) and sum(p != q for p, q in zip(a, b)) == 1


def arithmetic_issues(chunks: list[dict]) -> list[dict]:
    """Total rows that do not add up: a stored reading status FAIL (the
    extraction's own check, which knows subtotals), pointed at the failing
    row and column of the primary reading when a re-sum finds it. Every reading failing
    points at the source; one failing while another passes points at the
    extraction (kept as a hint; the re-read step decides the class).
    A percentage column whose total row says 100 must add up to 100. A
    failure that adds up once subtotals are counted once is not an issue."""
    out = []
    tables = _tables(chunks)
    by_key = {(t["part_id"], t["meta"]["table_key"]): (t["meta"], rows) for t, rows in tables}

    def rows_before(part: str, m: dict) -> list[D.Row]:
        """Rows of the tables this one continues, first page first."""
        got: list[D.Row] = []
        while "continuation_of" in m and (part, m["continuation_of"]) in by_key:
            m, rows = by_key[(part, m["continuation_of"])]
            got = _reading_of(rows).rows + got
        return got

    for t, rows in tables:
        m = t["meta"]
        status = m["arithmetic"] if "arithmetic" in m else {}
        failing = sorted(k for k, v in status.items() if v == "FAIL")
        passing = sorted(k for k, v in status.items() if v == "PASS")
        title = m["title"] or "untitled table"
        named = f"{title}: " if m["title"] else ""
        if rows:
            rd = D.join_side_by_side(_reading_of(rows))
            # the re-sum only locates a failure the stored status reports; a sum of
            # twice the total is a subtotal counted again, and a sum of zero a grand total
            # over earlier totals: neither is a located failure
            resum = D.total_row_checks(rd)
            sums = D.explained_totals(rd, rows_before(t["part_id"], m))
            for x in resum:
                if not x["ok"] and (x["row"], x["column"]) in sums:
                    x["sum"] = sums[(x["row"], x["column"])]
                    x["ok"] = D.near(x["sum"], x["stated"])
            located = [x for x in resum if not x["ok"] and failing]
            checks = [x for x in located if x["sum"] != 0 and abs(x["sum"] - 2 * x["stated"]) > 0.5
                      and not D.subtotals_explain(rd, x)]
            if resum and all(x["ok"] or D.subtotals_explain(rd, x) for x in resum):
                failing = []               # every total adds up, or is a subtotal counted twice
            checks += [x for x in D.percent_total_checks(rd) if not x["ok"]]
            stored = _reading_of(rows)
            own = across_checks(stored) + kind_checks(stored)
            # a total that is off only because of one of these misprints is right itself
            left = [x for x in checks if not any(
                o["column"] == x["column"] and (x["row"] == o["total_row"] if "total_row" in o else o["row"] < x["row"]
                                                and D.near(x["sum"] - o["stated"] + o["sum"], x["stated"])) for o in own)]
            if own and not left:
                failing = []               # located: no second, vague message for this table
            checks = left
            for o in own:
                r = rows[o["row"]]
                label, col = r["meta"]["row_label"] or "total", r["meta"]["cells"][o["column"]]["column"]
                raw = r["meta"]["cells"][o["column"]]["raw"]
                out.append(issue(
                    "arithmetic", f"{where(_location(r))}: {named}'{label}' under '{col}' is printed as {raw}, "
                    f"but {o['of']} add up to {_fmt_like(o['sum'], raw)}",
                    [_cell_ev(rows[k], c, f"{rows[k]['meta']['row_label']} | {rows[k]['meta']['cells'][c]['column']}")
                     for k, c in [(o["row"], o["column"]), *o["parts"]]],
                    details={"stated": o["stated"], "sum": o["sum"], "confirmed": o["confirmed"],
                             "table_chunk_id": t["chunk_id"]}))
        else:
            checks = []
        if not failing and not checks:
            continue
        hint = ("every reading fails" if failing and not passing else
                f"{', '.join(failing)} fails, {', '.join(passing)} passes" if failing else
                "a percentage column does not add up to 100")
        if not checks and failing:
            out.append(issue("arithmetic", f"{where(_location(t))}: {title}: a total does not add up ({hint})",
                             [{"raw": None, "value": None, "source": "table", "context": title,
                               "reading": _reading(t), "location": _location(t, table_key=m["table_key"])}],
                             details={"readings": status, "hint": hint}))
            continue
        # a sum over values that were not read says nothing: one warning for the table, without a wrong sum
        unread = [x for x in checks if any("unverified" in c["kinds"] for r in rows[:x["row"]] for c in r["meta"]["cells"])]
        if unread:
            r = rows[unread[0]["row"]]
            out.append(issue("arithmetic", f"{where(_location(r))}: {title}: '{r['meta']['row_label'] or 'total'}' cannot be "
                             "checked, because some values above it could not be read",
                             [_cell_ev(r, _printed_in(r, unread[0]["column"]), r["meta"]["row_label"] or "total")],
                             details={"readings": status, "hint": hint, "table_chunk_id": t["chunk_id"]}))
        for x in checks:
            if x in unread:
                continue
            r = rows[x["row"]]
            x["column"] = _printed_in(r, x["column"])
            label = r["meta"]["row_label"] or "total"
            col, raw = r["meta"]["cells"][x["column"]]["column"], r["meta"]["cells"][x["column"]]["raw"]
            out.append(issue(
                "arithmetic",
                f"{where(_location(r))}: {named}'{label}' under '{col}' is printed as {raw}, "
                f"but the rows above add up to {_fmt_like(x['sum'], raw)}",
                [_cell_ev(r, x["column"], f"{label} | {col}")],
                details={"readings": status, "hint": hint, "stated": x["stated"], "sum": x["sum"],
                         "table_chunk_id": t["chunk_id"],
                         "looks_like_misprint": _looks_like_misprint(x, resum)}))
    return out


def _interval(fn, a: dict, b: dict) -> tuple[Decimal, Decimal] | None:
    """Range of fn(prior, current) over the rounding intervals of both."""
    qa, qb = _quantum(a) / 2, _quantum(b) / 2
    va, vb = _base(a), _base(b)
    vals = []
    for x in (va - qa, va + qa):
        for y in (vb - qb, vb + qb):
            try:
                vals.append(fn(x, y))
            except (ArithmeticError, ZeroDivisionError):
                return None
    return min(vals), max(vals)


def _check_change(prior: dict, cur: dict, ch: dict) -> tuple[bool, Decimal] | None:
    """(stated change agrees, computed change) or None when not checkable."""
    if ch["unit_dim"] == "percent" and prior["unit_dim"] != "percent":
        if _base(prior) == 0:
            return None
        rng = _interval(lambda p, c: (c - p) / abs(p) * 100, prior, cur)
        exact = (_base(cur) - _base(prior)) / abs(_base(prior)) * 100
    elif ch["unit_dim"] == prior["unit_dim"] and ch["unit_dim"] != "percent":
        rng = _interval(lambda p, c: c - p, prior, cur)
        exact = _base(cur) - _base(prior)
        rng = (rng[0] / ch["factor"], rng[1] / ch["factor"]) if rng else None
        exact = exact / ch["factor"]
    else:
        return None
    if rng is None:
        return None
    q = _quantum(ch) / ch["factor"] / 2
    v = ch["value"]
    ok = rng[0] - q <= v <= rng[1] + q
    return ok, exact


def calculation_issues(fs: list[dict]) -> list[dict]:
    """Stated changes recomputed from the values they name:
    - inside one sentence: two levels in one unit, one marked as the prior
      value ('from A to B', 'compared with A'), and a change ('a rise of 8%');
    - across the document: a percentage change for a measure and period, and
      the same measure's levels for that period and the one before, each
      stated once (or always agreeing), so the pairing is unambiguous."""
    out = []
    by_sent: dict = {}
    for f in fs:
        if f["source"] in _PROSE:
            by_sent.setdefault((f["location"]["chunk_id"], f["context"]), []).append(f)
    used = set()
    for group in by_sent.values():
        levels = [f for f in group if f["kind"] == "level" and f["unit_dim"] not in (None, "percent")]
        changes = [f for f in group if f["kind"] == "change"]
        if len(levels) != 2 or not changes or levels[0]["unit_dim"] != levels[1]["unit_dim"]:
            continue
        priors = [f for f in levels if f["role"] == "prior"]
        if len(priors) != 1:
            continue
        prior = priors[0]
        cur = levels[0] if levels[1] is prior else levels[1]
        for ch in changes:
            res = _check_change(prior, cur, ch)
            if res is None:
                continue
            used.add(id(ch))
            if not res[0]:
                out.append(issue("calculation",
                                 f"{where(ch['location'])}: the change is stated as {ch['raw']}, but {prior['raw']} to "
                                 f"{cur['raw']} is {_fmt(float(res[1]))}{'%' if ch['unit_dim'] == 'percent' else ''}",
                                 [evidence(ch), evidence(prior), evidence(cur)],
                                 details={"computed": str(res[1]), "stated": str(ch["value"])}))
    levels: dict = {}
    for f in fs:
        if f["kind"] == "level" and _comparable(f) and f["unit_dim"] != "percent":
            levels.setdefault((f["measure"], f["qualifiers"], f["scope"], f["period"]), []).append(f)

    def one(k):
        if k not in levels:
            return None
        g = levels[k]
        return g[0] if all(agree(g[0], x) for x in g[1:]) else None

    for ch in fs:
        if id(ch) in used or ch["kind"] != "change" or ch["unit_dim"] != "percent" or not _comparable(ch):
            continue
        prev = previous_period(ch["period"])
        if prev is None:
            continue
        cur, prior = one((ch["measure"], ch["qualifiers"], ch["scope"], ch["period"])), \
            one((ch["measure"], ch["qualifiers"], ch["scope"], prev))
        if cur is None or prior is None or cur["unit_dim"] != prior["unit_dim"]:
            continue
        res = _check_change(prior, cur, ch)
        if res is not None and not res[0]:
            out.append(issue("calculation",
                             f"{where(ch['location'])}: the change is stated as {ch['raw']}, but {prior['raw']} "
                             f"({prev}, {where(prior['location'])}) to {cur['raw']} ({ch['period']}, "
                             f"{where(cur['location'])}) is {_fmt(float(res[1]))}%",
                             [evidence(ch), evidence(prior), evidence(cur)],
                             details={"computed": str(res[1]), "stated": str(ch["value"])}))
    return out


_CURRENCIES = ("GBP", "USD", "EUR", "JPY", "CHF", "INR")


def unit_issues(fs: list[dict]) -> list[dict]:
    """The same measure and period stated in two currencies with the same
    number (the scale case is found by `conflicts`)."""
    groups: dict = {}
    for f in fs:
        if _comparable(f) and f["unit_dim"] in _CURRENCIES:
            groups.setdefault((f["measure"], f["qualifiers"], f["scope"], f["period"], f["kind"]), []).append(f)
    out = []
    for g in groups.values():
        for i, a in enumerate(g):
            b = next((b for b in g[i + 1:] if b["unit_dim"] != a["unit_dim"] and b["value"] == a["value"]
                      and _same_context(a, b) and not _same_table(a, b)), None)
            if b is not None:
                out.append(issue("unit", _pair_summary(a, b, "this measure is stated in two currencies:"),
                                 [evidence(a), evidence(b)]))
                break
    return out


_DAYS = {1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}
_DATE_ANY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(january|february|march|april|may|june|july|august|"
                       r"september|october|november|december)(?:\s+((?:19|20)\d\d))?\b", re.I)


_BEFORE = re.compile(r"\b(?:previously|originally|as)\s+(?:reported|stated|published)\b", re.I)
_ADJUSTED_BY = re.compile(r"\b(?:adjustments?|restatements?|corrections?|reclassifications?)\b", re.I)
_RESTATED = re.compile(r"\brestated\b", re.I)


def restated_issues(chunks: list[dict]) -> list[dict]:
    """A row of a restatement table whose amount before and adjustment do not add up to the restated amount. Certain when only
    the sign is wrong and another row of the table does add up."""
    out, good = [], set()
    for r in chunks:
        cells = r["meta"]["cells"] if r["kind"] == "table_row" and "cells" in r["meta"] else []
        names = [c["column"] or "" for c in cells]
        at = [[i for i, n in enumerate(names) if rx.search(n) and not (rx is not _RESTATED and _RESTATED.search(n))]
              for rx in (_BEFORE, _ADJUSTED_BY, _RESTATED)]
        if len(cells) < 3 or any(len(x) != 1 for x in at) or any(cells[x[0]]["value"] is None for x in at):
            continue
        b, a, n = (x[0] for x in at)
        before, change, now = (cells[i]["value"] for i in (b, a, n))
        if D.near(before + change, now):
            good.add(D.table_id(r))
            continue
        hint = "; it does with the opposite sign on the adjustment" if D.near(before - change, now) else ""
        out.append(issue("arithmetic", f"{where(_location(r))}: '{r['meta']['row_label']}' under '{names[n]}' is printed as {cells[n]['raw']}, but "
                         f"{cells[b]['raw']} and the adjustment {cells[a]['raw']} add up to {_fmt_like(before + change, cells[n]['raw'])}{hint}",
                         [_cell_ev(r, i, f"{r['meta']['row_label']} | {names[i]}") for i in (n, b, a)],
                         details={"stated": now, "sum": before + change, "table": D.table_id(r), "sign_only": bool(hint)}))
    for i in out:
        if i["details"]["sign_only"] and i["details"]["table"] in good:
            i["details"]["confirmed"] = "another row of the table adds up, as this one does with the opposite sign"
    return out


def size_issues(chunks: list[dict]) -> list[dict]:
    """An amount and its two parts in one sentence that add up only when one of them has the size of the others
    ("£40.3bn: £23.0bn and £17.3m"). Only amounts of three or more digits, which do not add up by chance."""
    out = []
    for c in chunks:
        if c["kind"] in ("table", "chart"):
            continue
        for sent in _sentences(c["meta"]["row_label"] if c["kind"] == "table_row" else _body(c)):
            masked = V.mask_non_quantities(sent)[0]
            ns = [(n, u) for n in V.numbers_in(masked) if n["value"] is not None and len(re.sub(r"\D", "", n["num_raw"])) >= 3
                  and (u := _unit_of_token(masked, n)) is not None and u[0] in _CURRENCIES]
            sizes = [u[1] for _, u in ns]
            odd = [i for i, x in enumerate(sizes) if sizes.count(x) == 1]
            if not 3 <= len(ns) <= 8 or len(odd) != 1 or len(set(sizes)) != 2 or len({u[0] for _, u in ns}) != 1:
                continue
            fits = [g for g in combinations(range(len(ns)), 3) if odd[0] in g
                    and abs(ns[g[1]][0]["value"] + ns[g[2]][0]["value"] - ns[g[0]][0]["value"])
                    <= max(Decimal(1).scaleb(-_places(ns[i][0]["num_raw"])) for i in g)]
            if len(fits) == 1:
                group = [ns[i] for i in fits[0]]
                raws = [V._with_unit(masked, n) for n, _ in group]
                out.append(issue("unit", f"{where(_location(c))}: {V._with_unit(masked, ns[odd[0]][0])} is printed in another size than the amounts beside it, but {raws[0]}, "
                                 f"{raws[1]} and {raws[2]} add up only when all three have the same size",
                                 [{"raw": n["raw"], "value": str(n["value"]), "source": "text", "context": sent[:300],
                                   "reading": _reading(c), "location": _location(c)} for n, _ in group]))
    return out


def date_issues(chunks: list[dict]) -> list[dict]:
    """Dates that cannot exist (31 April, 30 February, 29 February in a year
    that is not a leap year). A number above 31 before a month is not read
    as a day."""
    out = []
    for c in chunks:
        if c["kind"] not in TEXT_KINDS + ("heading", "table"):
            continue
        text = _body(c)
        for m in _DATE_ANY.finditer(text):
            d, mon = int(m.group(1)), _MONTHS[m.group(2).lower()]
            y = int(m.group(3)) if m.group(3) else None
            if d == 0 or d > 31 or re.search(r"[\w^]$", text[:m.start()]):
                continue             # not meant as a day: a footnote number glued to a month, a code
            bad = d > _DAYS[mon] or (mon == 2 and d == 29 and y is not None
                                               and not (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)))
            if bad:
                out.append(issue("date", f"{where(_location(c))}: '{m.group(0)}' is not a real date",
                                 [{"raw": m.group(0), "value": None, "source": "text", "context": text[
                                     max(0, m.start() - 60):m.end() + 60], "reading": _reading(c),
                                   "location": _location(c)}]))
    return out


_REF = re.compile(r"\b(note|figure|fig\.|table|chart|annex|appendix|page)\s+(\d{1,3}(?:\.\d{1,2})?[a-z]?|[A-Z])\b(?![.,]\d)",
                  re.I)
_OTHER_DOC = re.compile(r"\b(?:report|publication|accounts|act|regulations?|statute|standard|ifrs|ias|guidance|"
                        r"manual|www|https?|gov\.uk|\.com|\.org|white\s+paper|consultation|budget|statement|"
                        r"review|strategy|plan|framework|website|annual|document|letter)\b", re.I)
_TARGET = re.compile(r"^\W{0,3}(note|figure|fig\.|table|chart|annex|appendix)\s+(\d{1,3}(?:\.\d{1,2})?[a-z]?|[A-Z])\b",
                     re.I)
# a caption run into other text by the reader: 'Table 2: Expenditure ...' (a colon or dash after the number)
_INLINE_CAPTION = re.compile(r"\b(figure|fig\.|table|chart|annex|appendix)\s+(\d{1,3}(?:\.\d{1,2})?[a-z]?|[A-Z])"
                             r"\s*(?::|[–—]\s*[A-Z])", re.I)
_NUMBERED_HEADING = re.compile(r"^\W{0,3}(\d{1,3}(?:\.\d{1,2})?)[.)]?\s*(?:[A-Z][a-z]|[A-Z]{2,}\s+[A-Z][a-z])")      # '15. EU Gizmo loans' too
_REF_KIND = {"fig.": "figure"}


def _kind(k: str) -> str:
    k = k.lower()
    return _REF_KIND[k] if k in _REF_KIND else k


def reference_issues(chunks: list[dict]) -> list[dict]:
    """'see Note 27', 'page 143', 'Figure 2', 'Table 3', 'Annex C' in a
    document's prose must have a target in the same document: a heading,
    caption, table title or paragraph that starts with it (a numbered heading
    '27. Widgets' also answers 'Note 27'), or a printed page label. A kind of
    reference is checked in a document only when most of its distinct targets
    there are found (otherwise the extraction did not keep that kind of
    target, and every reference would look broken), or, for a kind referred
    to by one or two distinct targets, when the document has targets of that
    kind and most of its references of every kind are found;
    a reference followed
    by the name of another document ('page 12 of the 2031 review') is not
    checked."""
    targets: dict = {}
    pages: dict = {}
    for c in chunks:
        part = c["part_id"]
        tg = targets.setdefault(part, {})
        if c["page_printed"] not in (None, ""):
            pages.setdefault(part, set()).add(str(c["page_printed"]).strip().lower())
        heads = []
        for h in (c["meta"]["heading_chain"] if "heading_chain" in c["meta"] else None) or []:      # section headings are not always chunks of their own
            mn = _NUMBERED_HEADING.match(h) or re.match(r"\W{0,3}note\s+(\d{1,3}(?:\.\d{1,2})?)\b", h, re.I)
            if mn:
                tg.setdefault("note", set()).add(mn.group(1).lower())
        if c["kind"] in ("heading", "paragraph", "table", "chart", "figure_text"):
            heads.append(_body(c).strip().split("\n")[0])
        m = c["meta"]
        if "title" in m and m["title"]:
            heads.append(m["title"])
        if "chart" in m and isinstance(m["chart"], dict) and "caption" in m["chart"] and m["chart"]["caption"]:
            heads.append(m["chart"]["caption"])
        if c["kind"] in ("heading", "paragraph", "table", "chart", "figure_text"):
            for mc in _INLINE_CAPTION.finditer(_body(c)):
                tg.setdefault(_kind(mc.group(1)), set()).add(mc.group(2).lower())
        for h in heads:
            mt = _TARGET.match(h or "")
            # a paragraph is a caption only when the label stands alone ('Table 2: ...'),
            # not when a sentence starts with it ('Table 7 gives the breakdown')
            if mt and c["kind"] == "paragraph" and not re.match(r"\s*(?:[:.–—-]|$)", h[mt.end():]):
                mt = None
            if mt:
                tg.setdefault(_kind(mt.group(1)), set()).add(mt.group(2).lower())
            mn = _NUMBERED_HEADING.match(h or "")
            # a paragraph can open with the note's heading as its own line ('15 Gizmo assets'); '15. Any ...' is a list
            if mn and (c["kind"] in ("heading", "table")
                       or c["kind"] == "paragraph" and re.match(r"\d[\d.]* ", h) and ". " not in h
                       and "\n" in _body(c).strip() and not h.rstrip().endswith((".", ",", ";", ":"))):
                tg.setdefault("note", set()).add(mn.group(1).lower())
    found = []
    for c in chunks:
        if c["kind"] != "paragraph":
            continue
        text = " ".join(_body(c).split())
        found += [(c, text, mr) for mr in _REF.finditer(text)]
    # how many distinct targets of each kind are found, per document
    seen: dict = {}
    for c, text, mr in found:
        kind, num = _kind(mr.group(1)), mr.group(2).lower()
        part = c["part_id"]
        have = (pages[part] if part in pages else set()) if kind == "page" else \
            (targets[part][kind] if part in targets and kind in targets[part] else set())
        seen.setdefault((part, kind), {})[num] = num in have or num.split(".")[0] in have
    reliable = {k for k, v in seen.items() if len(v) and sum(v.values()) / len(v) >= 0.5}
    # one or two references of a kind say little; if the document has targets
    # of that kind and most of its references (every kind) are found, check them
    for part in {k[0] for k in seen}:
        allv = [ok for (pt, kd), v in seen.items() if pt == part and kd != "page" for ok in v.values()]
        if allv and sum(allv) / len(allv) >= 0.5:
            reliable |= {(part, kd) for (pt, kd), v in seen.items() if pt == part and kd != "page" and len(v) <= 2
                         and part in targets and kd in targets[part] and targets[part][kd]}
    out = []
    for c, text, mr in found:
        part = c["part_id"]
        kind, num = _kind(mr.group(1)), mr.group(2).lower()
        if (part, kind) not in reliable:
            continue
        if kind == "page":
            have = pages[part] if part in pages else set()
            if not have or not num.isdigit():
                continue
            ok = num in have
        else:
            tg = targets[part] if part in targets else {}
            if kind not in tg:
                continue
            ok = num in tg[kind] or num.split(".")[0] in tg[kind]
        tail = text[mr.end():mr.end() + 60]
        if ok or _OTHER_DOC.search(tail.split(".")[0]) or re.match(r"\s*(?:of|in)\s+(?:the\s+)?[A-Z0-9]", tail):
            continue
        out.append(issue("broken_reference",
                         f"{where(_location(c))}: '{mr.group(0)}' is referred to but no such "
                         f"{kind} was found in this document",
                         [{"raw": mr.group(0), "value": None, "source": "text",
                           "context": text[max(0, mr.start() - 80):mr.end() + 60], "reading": _reading(c),
                           "location": _location(c)}],
                         details={"kind": kind, "target": num}))
    return out


def _value_table(rows: list[dict]) -> bool:
    """A table of values: at least two cells hold a number other than a bare
    year, and they are at least half of the filled cells. Prose or a contents
    list split into columns by the reader, or a chart axis of years, is not."""
    filled = [c for r in rows for c in r["meta"]["cells"] if (c["raw"] or "").strip()]
    nums = [c for c in filled if c["value"] is not None
            and not re.fullmatch(r"\s*(?:19|20)\d\d\s*", c["raw"] or "")]
    return len(nums) >= 2 and 2 * len(nums) >= len(filled)


def missing_issues(chunks: list[dict], chart_readings: list[tuple[dict, dict]] | None = None) -> list[dict]:
    """What could not be read, so a check could not be made:
    - missing: a total row that no reading could check, whose rows above
      hold an unread cell in a value column; a chart whose stored reading is
      empty or illegible;
    - ambiguous: a table whose column headers were not all read, or that
      repeats a column name (values under them cannot be told apart).
    Only tables of values are looked at (see `_value_table`)."""
    out = []
    for t, rows in _tables(chunks):
        m = t["meta"]
        title = m["title"] or "untitled table"
        if rows and _panel_pairs(rows) is None and not _value_table(rows):
            continue                  # prose or a list laid out in columns: no value a header would name
        if rows:
            cols = [c["column"] for c in rows[0]["meta"]["cells"]]
            named = [c for c in cols if c and not re.match(r"^column \d+ header unknown$", c)]
            dup = sorted({c for c in named if named.count(c) > 1})
            if dup:
                out.append(issue("ambiguous", f"{where(_location(t))}: {title}: the column name "
                                 f"'{dup[0]}' is used for more than one column",
                                 [{"raw": None, "value": None, "source": "table", "context": " | ".join(c or "" for c in cols),
                                   "reading": _reading(t), "location": _location(t, table_key=m["table_key"])}]))
            status = m["arithmetic"] if "arithmetic" in m else {}
            checked = any(v in ("PASS", "FAIL") for v in status.values())
            start = 0
            for i, r in enumerate(rows):
                label = D.clean_text(r["meta"]["row_label"] or "").lower()
                if not label.startswith("total"):
                    continue
                # a label-only row (a sub-heading such as 'Adjustments:') has no cells to read
                above = [x for x in rows[start:i] if any(c["raw"] is not None for c in x["meta"]["cells"])]
                for ci, cell in enumerate(r["meta"]["cells"]):
                    if cell["value"] is None or checked:
                        continue
                    col = [x["meta"]["cells"][ci] for x in above if ci < len(x["meta"]["cells"])]
                    filled = [x for x in col if x["value"] is not None]
                    if len(filled) * 2 < len(col):
                        continue     # mostly blank: not a value column (a note column, say)
                    # the filled cells already make the total: the unread one is a blank cell on the page
                    if abs(sum(float(x["value"]) for x in filled) - float(cell["value"])) <= 0.5 * len(col):
                        continue
                    if any(x["raw"] is None for x in col):
                        out.append(issue("missing", f"{where(_location(t))}: {title}: a cell above "
                                         f"'{r['meta']['row_label']}' under '{cell['column']}' was not read, "
                                         f"so the total cannot be checked", [_cell_ev(r, ci, label)]))
                        break
                start = i + 1
        if "headers_complete" in m and m["headers_complete"] is False and rows and _panel_pairs(rows) is None:
            out.append(issue("ambiguous", f"{where(_location(t))}: {title}: some column headers were not read or are unclear",
                             [{"raw": None, "value": None, "source": "table", "context": title,
                               "reading": _reading(t), "location": _location(t, table_key=m["table_key"])}]))
    for ch, rd in chart_readings or []:
        if ("legible" in rd and rd["legible"] == "no") or not ("values" in rd and rd["values"]):
            out.append(issue("missing", f"{where(_location(ch))}: the chart could not be read",
                             [{"raw": None, "value": None, "source": "chart_reading",
                               "context": rd["notes"] if "notes" in rd else "", "reading": _reading(ch),
                               "location": _location(ch)}]))
    return out


NUMBERS_FOR_A_TABLE_PAGE = 20     # numbers on figure lines of a page with no table: a table that was not read


# an amount closing a line: with a currency sign, thousands separator, decimals or brackets (not a page number)
_AMOUNT_END = re.compile(r"(?:[£$€]\s?[\d,.]+[kmbn]*|\(?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?|\(\d+(?:\.\d+)?\)|\d+\.\d+%?)\s*$")


def _figure_line_numbers(text: str) -> int:
    """Numbers on lines that are mostly numbers (a table row read as text). A contents line ('Our risks 15')
    or a sentence carries a number or two among many words and does not count."""
    n = 0
    for line in text.split("\n"):
        vals = [float(x["value"]) for x in V.numbers_in(V.mask_non_quantities(line)[0]) if x["value"] is not None]
        k = len(vals)
        toks = line.split()
        steps = [round((b - a) % 100, 6) for a, b in zip(vals, vals[1:])]
        if k >= 4 and k == len(toks) and max(steps.count(x) for x in steps) >= 0.8 * len(steps):
            continue                    # '55 56 58 60 ...' or '0 10 20 30': a chart axis (one tick may be off)
        if k >= 2 and 2 * k >= len(toks):
            n += k
        elif k == 1 and len(toks) >= 2 and re.search(r"[A-Za-z]", line) and _AMOUNT_END.search(line):
            n += 1                      # 'Licences issued (3,197)': a label and an amount
    return n


def coverage_issues(chunks: list[dict]) -> list[dict]:
    """A page with no table whose text holds many numbers (not years) was most likely a table read as
    text: its totals were not checked. One issue per such page, so "no issues" is never
    read as "checked and clean". Recorded as 'missing' (the stored issue types are fixed by the schema)."""
    pages: dict = {}
    for c in chunks:
        if c["page_physical"] is None:
            continue
        k = (c["part_id"], c["page_physical"])
        if k not in pages:
            pages[k] = {"table": False, "n": 0, "first": None}
        if c["kind"] in ("table", "table_row"):
            pages[k]["table"] = True
        elif not c["kind"].startswith(("figure", "chart", "email")):
            pages[k]["n"] += _figure_line_numbers(c["text"] or "")
            if pages[k]["first"] is None:
                pages[k]["first"] = c
    out = []
    for (part, page), p in sorted(pages.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        if p["table"] or p["n"] < NUMBERS_FOR_A_TABLE_PAGE or p["first"] is None:
            continue
        loc = _location(p["first"])
        out.append(issue("missing", f"{where(loc)}: not checked: {p['n']} numbers but no table was read, "
                         f"so totals on this page were not checked", [{"raw": None, "value": None, "source": "text",
                         "context": (p["first"]["text"] or "")[:120], "reading": None, "location": loc}]))
    return out


def validate(chunks: list[dict], chart_readings: list[tuple[dict, dict]] | None = None, *,
             similar=None) -> dict:
    """Every check over one ticket's chunks: {'facts': n, 'issues': [...],
    'counts': {type: n}}. Pure; nothing is stored or changed."""
    # a table joined over pages holds the rows of its parts again: they are checked there
    chunks = [c for c in chunks if "joined_from" not in c["meta"]]
    fs = facts(chunks, chart_readings)
    iss = (conflicts(fs, similar=similar) + repeated_row_issues(chunks) + calculation_issues(fs) + unit_issues(fs)
           + size_issues(chunks) + restated_issues(chunks) + arithmetic_issues(chunks) + date_issues(chunks) + reference_issues(chunks)
           + missing_issues(chunks, chart_readings) + coverage_issues(chunks))
    uniq: dict = {}
    for i in iss:
        if i["key"] not in uniq:
            uniq[i["key"]] = i
    iss = list(uniq.values())
    counts: dict = {}
    for i in iss:
        counts[i["type"]] = (counts[i["type"]] if i["type"] in counts else 0) + 1
    return {"n_facts": len(fs), "issues": iss, "counts": counts}


# ---------------------------------------------------------------------------
# Step 5: source inconsistency or extraction error (re-read both spots)
# ---------------------------------------------------------------------------

REREAD_TYPES = ("conflict", "unit", "calculation", "arithmetic", "broken_reference", "date")


def reread_jobs(issues: list[dict]) -> list[dict]:
    """One job per evidence spot of every issue that can be re-read: where to
    crop (part, page, box) and what was stored there (raw)."""
    jobs = []
    for i in issues:
        if i["type"] not in REREAD_TYPES:
            continue
        for k, e in enumerate(i["evidence"]):
            loc = e["location"] if "location" in e else None
            if loc is None or loc["page_physical"] is None or not loc["bbox"] or not e["raw"]:
                continue
            jobs.append({"key": f"{i['key']}:{k}", "issue": i["key"], "spot": k, "part_id": loc["part_id"],
                         "document_id": loc["document_id"], "page": loc["page_physical"],
                         "bbox": list(loc["bbox"]), "raw": e["raw"],
                         "line": loc["line"] if "line" in loc else None,
                         "label": loc["row_label"] if "row_label" in loc else None})
    return jobs


def _num_set(text: str) -> list[dict]:
    return [n for n in V.numbers_in(text or "") if n["value"] is not None]


def _has_value(text: str, raw: str) -> bool | None:
    """Does a re-read text hold the stored value? None when the re-read has
    no number at all (nothing to compare)."""
    want = [n for n in V.numbers_in(raw) if n["value"] is not None]
    got = _num_set(text)
    if not want:                         # a reference or a date: compare the words
        return V.norm_label(raw) in V.norm_label(text or "") if (text or "").strip() else None
    if not got:
        return None
    w = want[0]
    return any(g["value"] == w["value"] for g in got)


def _same_sign(text: str, raw: str) -> bool:
    """Is the amount printed with a minus or brackets in the text as it is in raw?"""
    size = re.search(r"\d[\d,.]*", raw)[0]
    found = re.findall(rf"([(\-−–])?\s?[£$€]?(?<![\d,.]){re.escape(size)}(?![\d,.]*\d)", text)
    return any(bool(f) == bool(re.match(r"\s*[(\-−–]", raw)) for f in found)


def _spot_outcome(readings: list[dict], raw: str, signed: bool = False) -> str:
    """same / differs / uncertain for one spot from its readers' texts. signed: its minus has to be the same too."""
    verdicts = []
    for r in readings:
        if "error" in r and r["error"]:
            continue
        v = _has_value(r["text"], raw)
        if v and signed:
            v = _same_sign(r["text"], raw)
        if v is not None:
            verdicts.append(v)
    if not verdicts:
        return "uncertain"
    if all(verdicts):
        return "same"
    if not any(verdicts):
        return "differs"
    return "uncertain"                   # the readers disagree


def classify(issues: list[dict], results: dict) -> dict:
    """Set each re-readable issue's class from the re-reads of its spots and
    keep every reading on the issue. results: job key -> list of
    {"reader", "text"} or {"reader", "error"}.

    - every spot read again as stored: source_inconsistency (the document
      says both);
    - a spot read differently by every reader that read it, and (for a
      conflict) the new reading agrees with the other side: extraction_error;
      an arithmetic failure where another stored reading of the table adds
      up is an extraction error too;
    - readers disagree, a crop or reader is missing, a re-read that changes
      nothing, or a value read from a chart by a model: uncertain.
    Nothing is corrected. Returns a receipt with counts."""
    counts: dict = {}
    for i in issues:
        if i["type"] not in REREAD_TYPES:
            continue
        spots = []
        for k, e in enumerate(i["evidence"]):
            key = f"{i['key']}:{k}"
            rs = results[key] if key in results else []
            out = _spot_outcome(rs, e["raw"], "two_tables" in i["details"]) if e["raw"] else "uncertain"
            spots.append(out)
            i["readings"].append({"spot": k, "stored": e["raw"], "outcome": out,
                                  "reads": [dict(r) for r in rs] or [{"reader": None, "error": "not re-read"}]})
        hint = i["details"]["hint"] if "hint" in i["details"] else ""
        model_read = any(e["source"] == "chart_reading" for e in i["evidence"])
        if model_read:
            cls, why = "uncertain", "a value was read from a chart by a model"
        elif i["type"] == "arithmetic" and "passes" in hint:
            cls, why = "extraction_error", f"two readings of the table differ ({hint})"
        elif spots and all(s == "same" for s in spots) and "confirmed" in i["details"]:
            cls, why = "source_inconsistency", f"every number reads again as stored, and {i['details']['confirmed']}"
        elif spots and all(s == "same" for s in spots) and i["type"] == "arithmetic" \
                and not ("readings" in i["details"] and sum(v == "FAIL" for v in i["details"]["readings"].values()) >= 2):
            cls, why = "uncertain", "the total reads again as stored, but only one reading of the table was checked"
        elif spots and all(s == "same" for s in spots) and "looks_like_misprint" in i["details"] \
                and not i["details"]["looks_like_misprint"]:
            cls, why = "uncertain", "nothing shows that this total is the sum of these rows"
        elif spots and all(s == "same" for s in spots):
            cls, why = "source_inconsistency", ("every spot reads again as stored: the document says this"
                                                if i["type"] != "arithmetic" else
                                                "both readings of the table fail and the total reads again as stored")
        elif "differs" in spots and "uncertain" not in spots:
            cls, why = "extraction_error", "a spot reads differently from the stored value"
            if i["type"] in ("conflict", "unit") and len(i["evidence"]) == 2:
                k = spots.index("differs")
                other = i["evidence"][1 - k]["raw"]
                new = [r["text"] for r in i["readings"][-len(spots):][k]["reads"] if "text" in r]
                if not any(_has_value(t, other) for t in new):
                    cls, why = "uncertain", "a spot reads differently, but not as the other value"
        else:
            cls, why = "uncertain", "the re-reads are missing or disagree"
        i["class"] = cls
        i["class_reason"] = why
        counts[cls] = (counts[cls] if cls in counts else 0) + 1
    return {"classes": counts, "n_jobs": sum(1 for _ in results)}


def run_reread(issues: list[dict], readers: list) -> dict:
    """Run every reader (name, fn(jobs) -> {key: {"text"} | {"error"}}) over the
    jobs and classify. A reader that fails is recorded on each spot."""
    jobs = reread_jobs(issues)
    results: dict = {j["key"]: [] for j in jobs}
    seconds = {}
    all_jobs, sure, boxes = jobs, set(), {}
    for name, fn in readers:
        t0 = time.perf_counter()
        # the document's own digital text holds the value: reading a picture of it adds nothing
        jobs = [j for j in all_jobs if j["key"] not in sure]
        try:
            got = fn(jobs) if jobs else {}
        except Exception as exc:                  # recorded per spot; the run goes on
            got = {j["key"]: {"error": f"{type(exc).__name__}: {exc}"[:300]} for j in jobs}
        seconds[name] = round(time.perf_counter() - t0, 2)
        boxes.update({k: r["box"] for k, r in got.items() if "box" in r})
        for j in jobs:
            r = got[j["key"]] if j["key"] in got else {"error": "no result"}
            results[j["key"]].append(dict({"reader": name}, **{k: v for k, v in r.items() if k in ("text", "error")}))
            if "exact" in r and r["exact"] and _has_value(r["text"], j["raw"]):
                sure.add(j["key"])
    for i in issues:                              # where the value itself stands on the page, for showing it
        for k, e in enumerate(i["evidence"]):
            key = f"{i['key']}:{k}"
            if key in boxes:
                e["location"]["value_bbox"] = boxes[key]
    rec = classify(issues, results)
    rec["n_jobs"] = len(all_jobs)
    rec["readers"] = [n for n, _ in readers]
    rec["seconds"] = seconds
    return rec


# ---------------------------------------------------------------------------
# Step 6: shown during answering
# ---------------------------------------------------------------------------

CLASS_TEXT = {"source_inconsistency": "printed like this in the document; found by our own check, the document does not say so",
              "extraction_error": "a reading error in our extraction, not in the document",
              "uncertain": "not confirmed by a second reading",
              "unchecked": "not read again"}


def contradictions(issues: list[dict]) -> list[dict]:
    """The issues that show the document contradicting itself: two values, or a total and its parts, that were read
    again as stored. Not a reference whose target was not found: that can be our reading."""
    return [i for i in issues if i["class"] == "source_inconsistency"
            and i["type"] in ("conflict", "calculation", "unit", "arithmetic")]


def marks(issues: list[dict], document_id: str, page: int) -> list[dict]:
    """What to highlight on one page: per contradiction its sentence and the boxes of its values there; the box of
    the whole block or table when the place of no value is known."""
    out = []
    for i in contradictions(issues):
        here = [e["location"] for e in i["evidence"] if e["location"]["document_id"] == document_id
                and e["location"]["page_physical"] == page]
        exact = [loc["value_bbox"] for loc in here if "value_bbox" in loc]
        if here:
            out.append({"text": i["summary"], "boxes": exact if len(exact) == len(here) else exact + [
                loc["bbox"] for loc in here if "value_bbox" not in loc and loc["bbox"] and not (
                    exact and loc["kind"] == "table_row")]})
    return out


def issue_line(i: dict) -> str:
    """One plain line for a person or a prompt."""
    return f"{i['summary']} [{CLASS_TEXT[i['class']]}]"


def chunk_index(issues: list[dict], chunks: dict) -> dict:
    """chunk_id -> issues that touch it. An issue on a table (or a row of it)
    touches every row and the whole-table chunk of that table."""
    table_of = {}
    for cid, c in chunks.items():
        m = c["meta"] if "meta" in c and c["meta"] else {}
        if c["kind"] == "table" or c["kind"] == "table_row" and "table_chunk_id" in m:
            table_of[cid] = D.table_id(dict(c, meta=m, chunk_id=cid))
    out: dict = {}
    for i in issues:
        ids = set(i["chunk_ids"])
        tables = {table_of[x] for x in ids if x in table_of}
        if i["type"] in ("arithmetic", "missing", "ambiguous") or "two_tables" in i["details"]:
            ids |= {cid for cid, t in table_of.items() if t in tables}
        for cid in ids:
            out.setdefault(cid, []).append(i)
    return out


def units_from_same_rows(chunks: dict) -> dict:
    """A table that prints no unit gets the one of another table of the report that prints the same rows with the same
    amounts (two rows or more) and states its unit; meta['unit_page'] says where. Nothing is taken when two tables differ.
    Copies only, as in annotate_chunks."""
    printed, without = {}, {}
    for c in chunks.values():
        if c["kind"] != "table_row" or "cells" not in c["meta"] or not (name := V.norm_label(c["meta"]["row_label"] or "")):
            continue
        amounts = {v for x in c["meta"]["cells"] if x["raw"] and not V.is_dash(x["raw"]) and "%" not in x["raw"]
                   and (v := V.parse_operand(x["raw"])) is not None and abs(v) >= 100}
        table = c["part_id"], D.table_id(c)
        for v in amounts:
            if V._unit_of(c):
                printed.setdefault((c["part_id"], name, v), set()).add((table[1], V._unit_of(c), c["page_physical"]))
            else:
                without.setdefault(table, []).append((name, v))
    found = {}
    for (part, tid), seen in without.items():
        rows: dict = {}
        for name, v in seen:
            for t in printed[(part, name, v)] if (part, name, v) in printed else ():
                rows.setdefault(t, set()).add(name)
        good = [t for t, names in rows.items() if len(names) >= 2]
        if good and len({V.unit_scale(u) for _, u, _ in good}) == 1 and V.unit_scale(good[0][1]) is not None:
            found[tid] = min(good, key=lambda t: t[2] or 0)
    return {cid: dict(c, meta=dict(c["meta"], unit_raw=found[t][1], unit_page=found[t][2]))
            if c["kind"] in ("table", "table_row") and (t := D.table_id(dict(c, chunk_id=cid))) in found and not V._unit_of(c) else c
            for cid, c in chunks.items()}


def annotate_chunks(chunks: dict, issues: list[dict]) -> dict:
    """Copies of the chunks that carry issues, with meta['quality_issues'] (one
    line each), so the prompt lists them as known source issues. The build's
    own rows are never changed."""
    idx = chunk_index(issues, chunks)
    out = dict(chunks)
    for cid, iss in idx.items():
        if cid in out:
            c = out[cid]
            out[cid] = dict(c, meta=dict(c["meta"], quality_issues=[issue_line(i) for i in iss],
                                           contradictions=[i["summary"] for i in contradictions(iss)]))
    return out


def flag_answers(answers: list[dict], issues: list[dict], chunks: dict) -> int:
    """Every answer that cites a chunk with an issue gets a flag per issue not yet among its flags
    (never a downgrade: an answer can be right about what the document says)
    and the issue keys in a['document_issues']. Returns the number flagged."""
    idx = chunk_index(issues, chunks)
    n = 0
    for a in answers:
        cited = [d["chunk_id"] for d in a["citation_details"]] if "citation_details" in a else []
        hit, seen = [], set()
        for cid in cited:
            for i in (idx[cid] if cid in idx else []):
                if i["key"] not in seen:
                    seen.add(i["key"])
                    hit.append(i)
        a["document_issues"] = [i["key"] for i in hit]
        for i in hit:
            if not any(f.endswith(f": {i['summary']}") for f in a["flags"]):       # word for word there already
                a["flags"].append("document issue: " + issue_line(i))
        n += bool(hit)
    return n


def review_lines(issues: list[dict]) -> list[str]:
    """The review file's 'Document issues' section (markdown lines)."""
    if not issues:
        return ["No document issues found."]
    counts: dict = {}
    for i in issues:
        k = (i["type"], i["class"])
        counts[k] = (counts[k] if k in counts else 0) + 1
    out = ["| type | class | count |", "|---|---|---|"]
    out += [f"| {t} | {c} | {n} |" for (t, c), n in sorted(counts.items())]
    out.append("")
    for i in issues:
        out.append(f"- **{i['type']}** ({i['class']}): {i['summary']}")
        if "class_reason" in i:
            out.append(f"  - why this class: {i['class_reason']}")
        for e in i["evidence"]:
            if e["raw"] is not None:
                out.append(f"  - {SOURCE_NAMES[e['source']] if e['source'] in SOURCE_NAMES else e['source']}, "
                           f"{where(e['location'])}: {e['raw']} — \"{(e['context'] or '')[:160]}\"")
    return out
