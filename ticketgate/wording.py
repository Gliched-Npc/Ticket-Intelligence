"""What the words of an answer do with its numbers (called by verify):
- a result the text works out itself ("£3m + £4m = £7m", "£7m compared to £4m (an increase of £3m)");
- "increased from A to B" when B is lower than A, and the other way round;
- an amount written for a year its table does not print it for."""

from __future__ import annotations

import re

_PLUS = re.compile(r"\+|\bplus\b", re.I)
_MINUS = re.compile(r"(?<!\w)[-−–](?!\w)|\b(?:minus|less)\b", re.I)
_EQUALS = re.compile(r"[=≈]|\bequals\b", re.I)
_CHANGE = re.compile(r"\b(?:increase|decrease|difference|rise|fall|reduction|change|movement)s?\s+of\s+(?:(?:approximately|about|around|roughly)\s+)?$", re.I)
_DIFFERENCES = re.compile(r"\bdifferences?\b", re.I)
_BREAK = re.compile(r"[;\n]|[.!?](?=\s)")
MAX_GAP = 60             # letters between two numbers of one sum: the name of an amount, not a new thought


def _amount(text: str, n: dict):
    """(signed value at full size, the size or None when none is written)."""
    from ticketgate import verify as V
    u = V._token_unit_scale(text, n)
    size = u[1] if u is not None and u[1] != 1 else None
    minus = n["neg"] or bool(re.search(r"\b(?:negative|minus)\s*$", text[max(0, n["start"] - 12):n["start"]], re.I))
    return (-n["value"] if minus else n["value"]) * (size or 1), size


def _agrees(result: dict, text: str, value) -> bool:
    """The written result is the value, to the last digit it is written with; a plain amount may leave out the minus."""
    from ticketgate import verify as V
    own, size = _amount(text, result)
    return (own < 0) <= (value < 0) and _written_as(result, abs(value) / (size or 1))


def _written_as(n: dict, value) -> bool:
    from ticketgate import verify as V
    return n["value"] == value or V._rounds_to(n, value)


def worked_out(text: str, known) -> set[int]:
    """Where the numbers start that the text itself works out rightly from amounts that are known (a function of a number)."""
    from ticketgate import verify as V
    text = re.sub(r"[*_`]", " ", text)
    ns = [n for n in V.numbers_in(text) if n["value"] is not None]
    done: set[int] = set()

    def sure(n) -> bool:
        return n["start"] in done or known(n)

    def gap(a, b) -> str | None:
        g = text[a["end"]:b["start"]]
        return None if len(g) > MAX_GAP or _BREAK.search(g) else g
    for i in range(len(ns)):
        total, size = _amount(text, ns[i])
        used, sizes, j = [ns[i]], {size}, i
        while j + 1 < len(ns) and (g := gap(ns[j], ns[j + 1])) is not None and not _EQUALS.search(g):
            v, s = _amount(text, ns[j + 1])
            if _PLUS.search(g) or ns[j + 1]["raw"][0] in "-−–":
                total += v
            elif _MINUS.search(g):
                total -= v
            else:
                break
            j += 1
            used.append(ns[j])
            sizes.add(s)
        if len(used) < 2 or not all(map(sure, used)) or None in sizes and len(sizes) > 1:
            continue
        after = gap(ns[j], ns[j + 1]) if j + 1 < len(ns) else None
        if after is not None and _EQUALS.search(after) and _agrees(ns[j + 1], text, total):
            done.add(ns[j + 1]["start"])
        if i and re.fullmatch(r"[^\d(;\n]{0,20}\(?\s*", g := text[ns[i - 1]["end"]:ns[i]["start"]]) \
                and "(" in g + ns[i]["raw"][:1] and _agrees(ns[i - 1], text, total):      # "£7m (£3m + £4m)"
            done.add(ns[i - 1]["start"])
    for i in range(2, len(ns)):
        a, b, n = ns[i - 2:i + 1]
        if _CHANGE.search(text[max(0, n["start"] - 30):n["start"]]) and not _BREAK.search(text[a["end"]:n["start"]]) and sure(a) and sure(b):
            (x, sx), (y, sy) = _amount(text, a), _amount(text, b)
            if sx == sy and _written_as(n, abs(x - y) / (_amount(text, n)[1] or 1)):
                done.add(n["start"])
    # "£28.9bn against £28,873m. The differences of about £27m and £31m come from rounding": each amount with its size
    for i, n in enumerate(ns):
        sentence = V._sentence_at(text, n["start"])
        if n["start"] in done or _amount(text, n)[1] is None or n["value"] < 10 or not _DIFFERENCES.search(sentence):
            continue
        before = [(_amount(text, x), x) for x in ns[max(0, i - 8):i] if "\n" not in text[x["end"]:n["start"]]]
        pairs = [(x, y) for k, ((x, sx), a) in enumerate(before) for (y, sy), b in before[k + 1:] if sx and sy and sx != sy and sure(a) and sure(b)]
        if any(_written_as(n, abs(x - y) / _amount(text, n)[1]) for x, y in pairs):
            done.add(n["start"])
    return done


_UP, _DOWN = r"increas\w*|rose|risen|grew|grown|went\s+up", r"decreas\w*|fell|fallen|declin\w*|reduc\w*|dropp\w*|went\s+down"
_FROM = re.compile(rf"\b(?:(?P<up>{_UP})|(?P<down>{_DOWN}))\b(?:(?!\b(?:{_UP}|{_DOWN}|from)\b)(?:[^.;\n]|\.\d))*\bfrom\b[^.;\n\d]*$", re.I)
# a larger minus can rightly be called a larger deficit, debt or cost
_OWED = re.compile(r"\b(?:deficits?|loss\w*|liabilit\w+|debts?|owed|obligations?|payables?|provisions?|shortfalls?|outflows?|costs?|"
                   r"expen\w+|charges?|negative\s+(?:position|balance)|in\s+(?:size|absolute))\b", re.I)


def wrong_direction(text: str) -> list[tuple[str, str, str, bool]]:
    """(word, from, to, sure) where the text says that an amount went up but it is lower than before, or down but higher. Not sure
    when both amounts are a minus: some writers mean its size."""
    from ticketgate import verify as V
    masked = V.mask_non_quantities(text)[0]
    ns, out = [n for n in V.numbers_in(masked) if n["value"] is not None], []
    for a, b in zip(ns, ns[1:]):
        m = _FROM.search(masked[max(0, a["start"] - 200):a["start"]])
        if m is None or not re.fullmatch(r"(?:[^.;\n\d]|\.(?=\d))*\bto\b[^.;\n\d]*", masked[a["end"]:b["start"]], re.I):
            continue
        (x, sx), (y, sy) = _amount(masked, a), _amount(masked, b)
        if sx != sy or x == y or a["suffix"] != b["suffix"] and "%" in (a["suffix"], b["suffix"]) or (y > x) == bool(m.group("up")):
            continue
        both_minus = x < 0 and y < 0
        if both_minus and _OWED.search(V._sentence_at(masked, a["start"])):
            continue
        out.append((m.group("up") or m.group("down"), *(text[n["start"]:n["end"]].strip() for n in (a, b)), not both_minus))
    return out


_YEARS = re.compile(r"\b((?:19|20)\d\d)(?:\s*[-/–]\s*(\d{2,4})\b)?")
_OTHER_TIME = re.compile(r"\b(?:opening|brought\s+forward|previous\w*|prior|restated|beginning|start|since|until|expir\w+|matur\w+|by\s+(?:19|20)\d\d)\b|\bdue\b", re.I)

# "Article 147", "Articles 136, 140 & 147": the number is a name
_NUMBERED = re.compile(r"\b(?:articles?|annex(?:es)?|chapters?|clauses?|levels?|phases?|footnotes?|schedules?)\s+(?:\d+\s*(?:,|&|and|to|[-–])\s*(?:and\s+)?)*$", re.I)
_ITS_OWN_YEAR = re.compile(r"[(\[]\s*(?:in\s+)?(?:19|20)\d\d(?:\s*[-/–]\s*\d{2,4})?\s*[:,]?\s*[-−–(]*[£$€]?[-−–(]*\d")      # "£67m (2030: £70m)"


_BOTH_YEARS = re.compile(r"\s*(?:(?:thousand|million|billion)\s+)?(?:for|in|at)\s+both\s+(?:financial\s+)?(?:years|periods|dates)\b", re.I)


def end_years(text: str | None) -> set[int]:
    """The year each period ends in: 2031 for "2030-31", "31 March 2031" and "2031"."""
    out = set()
    for a, b in _YEARS.findall(text or ""):
        end = int(b) if len(b) == 4 else int(a[:2] + b) if len(b) == 2 else int(a)
        out.add(end if end == int(a) + 1 else int(a))
    return out


def wrong_year(answer: str, rows: list[dict], prose: set) -> list[tuple[str, int | str, int, str, int]]:
    """(amount, year written or "both years", year printed, row, page) for each amount of the answer that stands only in cells of other years.
    rows: the rows of the tables the answer cites; prose: values that also stand somewhere else, where nothing is certain."""
    from ticketgate import answer as A
    from ticketgate import claimcheck as CC
    from ticketgate import verify as V
    cells: dict = {}
    for r in rows:
        m = r["meta"]
        for x in V._cells(r):
            v = V.parse_operand(x["raw"]) if x["raw"] is not None and not V.is_dash(x["raw"]) else None
            if v is not None:
                years = end_years(x["column"]) or end_years(m["row_label"]) or end_years(m["title"] if "title" in m else None)
                if end_years(x["column"]) and end_years(m["row_label"]):
                    years = years | end_years(m["row_label"])       # 'Balance at 1 April 2030' under '2030-31'
                cells.setdefault(abs(v), []).append((years, r))
    out = []
    for s in V._SENTENCE_END.split(answer):
        masked = V.mask_non_quantities(s)[0]
        ns = [n for n in V.numbers_in(masked) if n["value"] is not None and not _NUMBERED.search(masked[:n["start"]])]
        for n in ns:
            got = cells[n["value"]] if n["value"] in cells and _BOTH_YEARS.match(s[n["end"]:]) else []
            printed = set().union(set(), *(y for y, _ in got))
            if got and n["value"] >= 10 and n["value"] not in prose and all(y for y, _ in got) and len(printed) == 1:
                row = got[0][1]
                out.append((V._with_unit(s, n), "both years", min(printed), A.clean(row["meta"]["row_label"] or "[no label]"), row["page_physical"]))
        said = end_years(s)
        if not ns or not said or _OTHER_TIME.search(s) or _ITS_OWN_YEAR.search(s):
            continue
        at = [m.start() for m in _YEARS.finditer(s)]
        if len(said) == 1 and len(ns) > 1 and any(x > ns[0]["start"] for x in at):
            continue                                                # which amounts the one year covers is not certain
        periods = CC._periods_for(s, ns)
        if periods is None:
            if len(ns) > 1 or not re.search(r"\b(?:both|each)\b", s, re.I):
                continue
            periods = [{str(y) for y in said}]                      # "£61m in both 2030 and 2031"
        for n, p in zip(ns, periods):
            got = cells[n["value"]] if n["value"] in cells else []
            printed = set().union(set(), *(y for y, _ in got))
            if n["value"] < 10 or n["value"] in prose or not got or not all(y for y, _ in got):
                continue
            for year in sorted(set().union(set(), *(end_years(x.replace(" ", "-")) for x in p)) - printed):
                row = got[0][1]
                out.append((V._with_unit(s, n), year, min(printed), A.clean(row["meta"]["row_label"] or "[no label]"), row["page_physical"]))
    return out

