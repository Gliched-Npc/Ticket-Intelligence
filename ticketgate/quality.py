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
from decimal import Decimal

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
    "see page we us you".split())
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
    'per capita' becomes the qualifier per_capita."""
    t = V.norm_quote(_expand_acronyms(text or "")).casefold()
    t = re.sub(r"\bper[\s-]+(capita|head|person)\b", " per_capita ", t)
    t = re.sub(r"\bper[\s-]+cent\b", " ", t)
    t = re.sub(r"(?:19|20)\d\d\s*[-/–]\s*\d{2,4}|\b(?:19|20)\d\d\b|\d+(?:[.,]\d+)*", " ", t)
    measure, quals, change = set(), set(), False
    for w in re.findall(r"[a-z_][a-z0-9_']*", t):
        w = w.strip("'")
        if w.endswith("'s"):
            w = w[:-2]
        if w == "per_capita":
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
           "block_id": m["block_id"] if "block_id" in m else None}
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
_PERIOD_AFTER = re.compile(r"^\s*(?:in|for|during|over)\s+(?:the\s+)?(?:financial\s+|calendar\s+)?(?:year\s+)?$", re.I)


def _sentences(text: str) -> list[str]:
    t = " ".join((text or "").split())
    return [s for s in _SENT_SPLIT.split(t) if s.strip()]


def _subject_before(seg: str) -> tuple[str, bool]:
    """Words of a clause before its verb: (subject text, found a verb)."""
    s = _LEAD_PREP.sub("", seg, count=1)
    s = _CONNECT.sub("", s, count=1)
    words = re.findall(r"\S+", s)
    for i, w in enumerate(words):
        if re.sub(r"[^a-z]", "", w.lower()) in _VERBS:
            return " ".join(words[:i]), True
    return s, False


def _is_pronoun(subject: str) -> bool:
    ws = [w for w in _WORD.findall(subject.casefold()) if w not in ("the", "a", "an")]
    return bool(ws) and all(w in _PRONOUN_WORDS or w in _STOP for w in ws) and ws[0] in _PRONOUN_WORDS


def _value_period(sent: str, start: int, end: int, plist: list) -> str | None:
    """The period a value belongs to: one written right after it ('0.9% in
    2023-24'), else the nearest one before it in the sentence, else the only
    one in the sentence."""
    for ps, pe, p in plist:
        if ps >= end and _PERIOD_AFTER.match(sent[end:ps]) is not None and ps - end <= 30:
            return p
    before = [p for ps, pe, p in plist if pe <= start]
    if before:
        return before[-1]
    ps_ = {p for _, _, p in plist}
    return next(iter(ps_)) if len(ps_) == 1 else None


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
        for n in nums:
            seg = sent[prev_end:n["start"]]
            prev_end = n["end"]
            unit = _unit_of_token(masked, n)
            sub_text, _ = _subject_before(seg)
            m_words, q_words, _ = label_terms(sub_text)
            if _is_pronoun(sub_text) and last_measure is not None:
                subj = last_measure
            elif not is_generic(m_words) and len(m_words) <= 8:
                subj = (m_words, q_words)
                last_measure = subj
            if unit is None or subj is None:
                continue
            before = sent[max(0, n["start"] - 60):n["start"]]
            after = sent[n["end"]:n["end"] + 20]
            cb, ca = _CHANGE_BEFORE.search(before), _CHANGE_AFTER.match(after)
            kind, role = "level", None
            sign = Decimal(-1) if n["neg"] else Decimal(1)
            if cb or ca:
                kind = "change"
                w = (cb or ca).group("w").lower().split()[-1]
                if w in _DOWN_WORDS or w in ("less", "below"):
                    sign = -sign if not n["neg"] else sign
            elif _PRIOR_BEFORE.search(before):
                role = "prior"
            measure, quals = subj
            _, ctx_q, ctx_change = label_terms(sub_text)
            win = V._window(sent, n["start"], n["end"])
            quals = frozenset(quals | {_QUALIFIER_WORDS[b.split()[0]] for b in V._basis(win)
                                       if b.split()[0] in _QUALIFIER_WORDS})
            if kind == "level" and ctx_change and unit[0] == "percent":
                kind = "change"           # "growth of 0.4%", "GDP growth was 0.4%"
            period = _value_period(sent, n["start"], n["end"], plist)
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
    if len(nums) == 1 and re.fullmatch(r"[\s()\-−–+£$€%.,\d]*(?:bn|m|k|mn)?\s*%?", ln, re.I) \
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
    for c in chunks:
        if c["chunk_id"] in tile_ids:
            continue
        if c["kind"] in TEXT_KINDS:
            out += text_facts(c, source="email" if c["kind"] == "email_message" else "text")
        elif c["kind"] == "table_row":
            out += table_facts(c)
        elif c["kind"] == "figure_text":
            out += figure_text_facts(c)
    for ch, rd in chart_readings or []:
        out += chart_reading_facts(ch, rd)
    return out
