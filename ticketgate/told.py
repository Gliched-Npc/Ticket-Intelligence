"""What the answer tells the reader, against what was found (called by verify.verify_answers):
- an ask for discrepancies: "there are none" is not accepted while our document checks hold a note on a table of a cited page;
- an ask marked supported whose claims the answer text never mentions;
- a figure of a section about one body, given in an answer about the group without saying whose it is."""

from __future__ import annotations

import re

from ticketgate import docmodel as D

_GAP = r"(?:discrepanc|inconsisten|mismatch|contradict|irreconcil|unreconcil)\w*"
ASKS_GAPS = re.compile(rf"\b{_GAP}|\bunexplained\s+(?:differences?|variances?|movements?)\b"
                       r"|\b(?:do|does|did)\s+not\s+(?:agree|match|reconcile|tie|add\s+up)\b|\bwhether\b[^.;?]*\badds?\s+up\b", re.I)
_FAULT = rf"(?:{_GAP}|misstatements?|unexplained\s+(?:differences?|variances?|movements?))"
SAYS_NONE = re.compile(
    rf"\b(?:no|without|not\s+(?:identify|find|note|see|contain|show|reveal)|none\s+of\s+the)\b[^.;\n]{{0,60}}?\b{_FAULT}"
    rf"|\b{_FAULT}\b[^.;\n]{{0,30}}\b(?:not|never)\s+(?:\w+\s+)?(?:found|identified|noted|seen)\b", re.I)
_LIMITED = re.compile(r"\bin\s+the\s+(?:pages|tables|evidence|passages)\b", re.I)

# words of an answer that deals with discrepancies at all
_ON_GAPS = re.compile(rf"\b{_FAULT}|\bdiffer\w*|\badds?\s+up\b|\bnot\s+(?:equal|agree|match|reconcile|tie|explained)\b", re.I)

_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_GROUP = re.compile(r"\b(?:group|consolidated)\b", re.I)
_SHORT = re.compile(r"([A-Z][A-Za-z&]*[A-Z]) = ([^;\n]+)")
_COMMON = frozenset("about above after also amount amounts annex been before between both change from give given have into "
                    "page pages printed report shown statement table that their there these they this total were what when "
                    "where which with year years".split())

# what the reader is asked to do is not what the text has to speak of
_TASKS = {w[:5] for w in "explain describe identify provide calculate compare analyse analyze reconcile quantify state list".split()}


# the differences that a note on a row of two tables gives
_TWO_TABLES = "two tables that do not agree: "
_DIFFERENCE = re.compile(r"' is (\S+) on .*? and (\S+) on ")


def _numbers(text: str) -> set:
    from ticketgate import verify as V
    return {n["value"] for n in V.numbers_in(V.mask_non_quantities(V.norm_quote(text or ""))[0]) if n["value"] is not None}


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", (text or "").casefold()) if w not in _COMMON}


def _two_amounts(note: str) -> set:
    """The amounts a note says do not agree: the first one it gives as printed or stated, and its last."""
    from ticketgate import verify as V
    if _TWO_TABLES in note:                           # every one of them: two alone can stand in a sum of the answer
        rest = note.split(_TWO_TABLES, 1)[1]
        return _numbers(" ; ".join(x for pair in _DIFFERENCE.findall(rest) for x in pair) or rest.split(" a minus on ")[0])
    said = re.split(r"\b(?:printed|stated)\s+as\b", note, maxsplit=1)[-1]
    ns = [n["value"] for n in V.numbers_in(V.mask_non_quantities(V.norm_quote(said))[0]) if n["value"] is not None]
    return {ns[0], ns[-1]} if ns else set()


def gaps(asks: list[dict], answer: str, chunks, cited: list[dict]) -> tuple[str | None, list[str], bool]:
    """(the ask for discrepancies, notes of our checks the answer leaves out, the answer says there are none without
    a limit). chunks: all of the report, as a note holds whether or not its table was sent; only notes on cited pages count."""
    ask = next((k for k in asks if k["kind"] != "constraint" and ASKS_GAPS.search(f"{k['quote']} ; {k['ask']}")), None)
    if ask is None:
        return None, [], False

    def page(c): return c["part_id"] if "part_id" in c else None, c["page_physical"]
    pages = {page(c) for c in cited if c["page_physical"] is not None}
    notes = dict.fromkeys(x for c in chunks if page(c) in pages and "contradictions" in c["meta"] for x in c["meta"]["contradictions"])
    told = _numbers(answer)
    left_out = [x for x in notes if not _two_amounts(x) <= told]
    claims = " ".join(r["claim"]["text"] or "" for r in ask["claims"])
    none = any(SAYS_NONE.search(s) and not _LIMITED.search(s) for s in _SENTENCE.split(answer)) \
        or not SAYS_NONE.search(answer) and bool(SAYS_NONE.search(claims))
    return ask["ask_id"], left_out, none and not notes and bool(_ON_GAPS.search(answer))


def left_out(asks: list[dict], answer: str, question: str) -> list[str]:
    """Ids of the supported asks (of two or more) of which the answer text mentions no claim: no number of it and
    hardly any of its own words. A sentence that takes up the ask's own words deals with it, however the claim is worded. An ask for discrepancies is dealt with when the text speaks of them at all."""
    numbers, words, asked, flat = _numbers(answer), _stems(answer), _stems(question), " ".join(answer.casefold().split())

    def mentioned(cl: dict) -> bool:
        value = " ".join((cl["value"] or "").casefold().split())
        if value and value in flat or (_numbers(cl["value"]) | _numbers(cl["text"])) & numbers:
            return True
        own = _stems(cl["text"]) - asked
        return not own or 4 * len(own & words) >= len(own)

    def dealt_with(k: dict) -> bool:
        if ASKS_GAPS.search(f"{k['quote']} ; {k['ask']}"):
            return bool(_ON_GAPS.search(answer))
        own = _stems(k["quote"]) - _TASKS - set().union(*(_stems(o["quote"]) for o in parts if o is not k))
        return any(mentioned(r["claim"]) for r in k["claims"]) or len(own) >= 2 and any(
            4 * len(own & _stems(s)) >= 3 * len(own) for s in _SENTENCE.split(answer))
    parts = [k for k in asks if k["kind"] != "constraint"]
    return [] if len(parts) < 2 else [k["ask_id"] for k in parts if k["status"] == "supported" and "calc_verified" not in k
            and k["claims"] and not dealt_with(k)]


def unnamed_owner(asks: list[dict], answer: str, question: str, chunk_of, chunks: dict) -> list[tuple[str, str, int]]:
    """(the amount as written in the answer, the body, page) for each claimed table figure of a section about one body (named in
    its heading by a short name the document spells out) when the question is about the group and neither the sentence
    nor the one before says so. It says whose section it is, never whose figure it must be."""
    from ticketgate import verify as V
    if not _GROUP.search(question):
        return []
    shorts = {a: b.strip() for c in chunks.values() if "Short names" in (c["text"] or "")
              for a, b in _SHORT.findall(c["text"].rpartition("Short names")[2]) if a.isupper()}
    sentences, out = _SENTENCE.split(answer), {}
    for k in asks:
        for r in k["claims"]:
            c = chunk_of(r["claim"]["citation"].strip())
            if not r["verified"] or c is None or c["kind"] not in ("table", "table_row") \
                    or "continuation_of" in c["meta"] and c["meta"]["continuation_of"]:     # it began under an earlier heading
                continue
            heading = " ".join(str(x) for x in (c["meta"]["heading_chain"] if "heading_chain" in c["meta"] else None) or [])
            names = [(a, b) for a, b in shorts.items() if re.search(rf"\b{re.escape(a)}\b", heading)]
            values = _numbers(r["claim"]["value"])
            rows = [x["meta"]["row_label"] or "" for x in chunks.values() if x["kind"] == "table_row" and D.table_id(x) == D.table_id(c)] if names else []
            for short, full in names:
                named = re.compile(rf"\b(?:{re.escape(short)}|{re.escape(full)})\b", re.I)
                if any(map(named.search, rows)):        # a row of its own: the table is about more than this body
                    continue
                if named.search(k["quote"]):
                    continue
                for i, s in enumerate(sentences):
                    if named.search(s) or i and named.search(sentences[i - 1]):
                        continue
                    for n in V.numbers_in(V.mask_non_quantities(s)[0]):
                        if n["value"] in values:
                            out.setdefault((n["value"], short), (V._with_unit(s, n), short, c["page_physical"]))
    return list(out.values())
