"""What a message plainly asks, read by Python alone.

Whether a question exists is not left to the model: these rules say which
sentences ask something, and whether a text typed in the app asks its own
question or only points at the questions of the email ("answer the questions
below", "answer Q3 from the email"). Plain text rules, no document wording.
"""

from __future__ import annotations

import re

_POLITE = (r"(?:(?:please|kindly|just|now|also|and|then|hi|hello|ok|okay|so)[,\s]+|(?:can|could|would|will)\s+you\s+|"
           r"(?:i|we)(?:\s+(?:want|need|would\s+like)|'d\s+like)\s+you\s+to\s+)*")
_VERB = (r"(?:explain|calculate|identify|confirm|provide|compare|reconcile|describe|quantify|outline|state|give|report|"
         r"list|show|tell|find|summari[sz]e|define|distinguish|analy[sz]e|assess|name|work\s+out)\b")
_QWORD = (r"(?:what|which|who|whom|whose|when|where|why|how|is|are|was|were|does|do|did|can|could|should|would|will|"
          r"has|have|had)\b(?!\s+not\b)")
_ASKS = re.compile(rf"^\W*{_POLITE}(?:{_QWORD}|{_VERB})|[,;:.]\s+{_POLITE}{_VERB}|\?\W*$", re.I)
_LABEL_START = re.compile(r"^\s*\(?(?:q(?:uestion)?\.?\s*)?(\d{1,2})\s*[.):]\s*(?=\S)", re.I)
_LABEL_BEFORE = re.compile(r"(?:^|\s)\(?(?:q(?:uestion)?\.?\s*)?(\d{1,2})\s*[.):]\s*$", re.I)


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().casefold().rstrip(" .?!;:,")


def overlaps(a: str, b: str) -> bool:
    a, b = norm(a), norm(b)
    return bool(a and b) and (a in b or b in a)


def asking_sentences(text: str) -> list[str]:
    """The sentences (verbatim) that ask for something."""
    parts = (_LABEL_START.sub("", s).strip() for s in re.split(r"(?<=[.?!;])\s+|\n+", text))
    return [s for s in parts if s and _ASKS.search(s)]


def numbered_requests(text: str) -> list[str]:
    """The lines (verbatim) with a number of their own that ask for something."""
    items = [_LABEL_START.sub("", ln).strip() for ln in text.split("\n") if _LABEL_START.match(ln)]
    return [s for s in items if _ASKS.search(s)]


def numbered_items(text: str) -> list[tuple[int, str]]:
    """The separate questions of a typed text whose lines are numbered from 1 ("1. ...", "2. ..."): each number and its
    text on one line. Empty, so the text is one question, when something stands before the 1, there is no 2 or an item
    asks nothing. A line without the next number goes on with the question before it."""
    items: list[tuple[int, str]] = []
    for line in filter(None, (" ".join(ln.split()) for ln in text.splitlines())):
        m = _LABEL_START.match(line)
        if m and not line[m.end()].isdigit() and int(m[1]) == len(items) + 1:       # '1.5m' is no label
            items.append((int(m[1]), line[m.end():]))
        elif items:
            items[-1] = (items[-1][0], f"{items[-1][1]} {line}")
        else:
            return []
    return items if len(items) > 1 and all(asking_sentences(x) for _, x in items) else []


def typed_text(text: str) -> str:
    """A typed text as it is kept: numbered questions on a line each, anything else on one line."""
    return "\n".join(f"{n}. {x}" for n, x in numbered_items(text)) or " ".join(text.split())


# --- a typed text that points at the email's questions -------------------------

_ANSWER = (r"(?:answer|address|respond\s+to|reply\s+to|handle|deal\s+with|(?:go|work)\s+through|"
           r"(?:give|show|send|tell)\s+(?:(?:me|us)\s+)?(?:the\s+)?answers?\s+(?:to|for)|"
           r"what\s+(?:is|are)\s+the\s+answers?\s+(?:to|for))\s+")
_LOOK = r"(?:see|check|review|read|look\s+(?:at|into))\s+"
_DET = (r"(?:(?:all|each|every|any|only|both|of|the|these|those|this|that|my|his|her|their|our|its|other|remaining|"
        r"numbered|original|forwarded|quoted|earlier|previous|\d{1,2}|two|three|four|five|six|seven|eight|nine|ten)\s+)*")
_QUESTIONS = r"(?:questions|queries)\b"
_MESSAGE = r"(?:e-?mails?|mails?|messages?|(?:e-?mail\s+)?threads?|conversation)\b"
_BELOW = r"(?:below|beneath|underneath)\b"
_IN_MESSAGE = (r"(?:(?:that\s+|which\s+)?(?:are\s+|were\s+)?(?:asked|raised|listed|written|set\s+out|given|contained|sent)\s+)?"
               rf"(?:in|from|of|on|within)\s+{_DET}{_MESSAGE}(?:\s+{_BELOW})?")
_NUMBER = r"\d{1,2}(?!\d|[.,]\d)"
_LABELS = (rf"(?P<labels>(?:questions?|q|query|queries)\s*(?:nos?\.?|numbers?|#)?\s*{_NUMBER}"
           rf"(?:\s*(?:,\s*and\b|,|&|-|–|\band\b|\bor\b|\bto\b)\s*(?:questions?\s*|q\s*)?{_NUMBER})*)")
_BEGIN = rf"(?:^\W*|(?<=[.?!;,:])\s+|\band\s+){_POLITE}"
# what may follow when no message is named: the end, or how to answer; anything else ("Q3 revenue") is a question,
# and so is a place in the document ("in the audit section", but not "in millions")
_ENDS = (r"(?=\s*(?:\W*$|[.;,!?]\s|(?:and|using|with|based|but)\b|"
         r"in\s+(?!(?:the|this|that|these|those|an?|each|section|page|table|figure|chapter|appendix|annex|note)\b)))")

_NAMED = re.compile(rf"{_BEGIN}{_ANSWER}{_DET}{_LABELS}(?:\s+{_IN_MESSAGE}|{_ENDS})", re.I)
_NAMED_ALONE = re.compile(rf"^\W*(?:(?:what|how)\s+about\s+)?{_LABELS}(?:\s+{_IN_MESSAGE})?\W*$", re.I)
_ALL_IN_MESSAGE = re.compile(
    rf"{_BEGIN}(?:{_ANSWER}|{_LOOK}){_DET}(?:{_QUESTIONS}|(?:requests|points|items|everything)\b)\s+{_IN_MESSAGE}", re.I)
_ALL = re.compile(
    rf"{_BEGIN}(?:{_ANSWER}|{_LOOK}){_DET}(?:(?:{_QUESTIONS}|requests\b|points\b|items\b|everything\b|{_MESSAGE})"
    rf"(?:\s+(?:asked|raised|listed|written|given))?(?:\s+(?:{_BELOW}|above\b|earlier\b))?|{_BELOW}){_ENDS}", re.I)


def pointer(text: str) -> tuple[list[int], list[str]] | None:
    """None: the typed text asks its own question. Otherwise it points at the
    email's: (the question numbers it names, empty for all of them; the parts
    of the text, verbatim, that ask something besides)."""
    named = _NAMED.search(text) or _NAMED_ALONE.search(text)
    m = named or _ALL_IN_MESSAGE.search(text) or _ALL.search(text)
    if m is None:
        return None
    # "... in the email using net figures?": that question mark is the pointer's own
    tail = re.sub(r"^(?!\s*(?:and|also|plus)\b)([^.?!]+)\?\s*$", r"\1", text[m.end():], flags=re.I)
    rest = [re.sub(r"^[\s,.;:!?]*(?:(?:and|also|then|but|plus)\b[\s,]*)*", "", p, flags=re.I).strip()
            for p in (text[:m.start()], tail)]
    rest = [p for p in rest if asking_sentences(p)]
    if m.re is _ALL and rest:
        return None                  # "answer the questions below: 1. What ...": the typed text's own questions
    return (_numbers(m["labels"]) if named else []), rest


def _numbers(labels: str) -> list[int]:
    out: list[int] = []
    for sep, n in re.findall(r"(-|–|\bto\b)?\s*(?:questions?|q)?\s*(\d+)", labels, re.I):
        out += range(out[-1] + 1, int(n) + 1) if sep and out else [int(n)]
    return list(dict.fromkeys(out))


def numbered(questions: list[dict], thread: list[dict], n: int) -> dict | None:
    """The email question a person calls "question n": the one printed with that
    number, or, when the thread prints no numbers, the nth of the latest message
    that has questions."""
    first: list[dict] = []
    printed = False
    for m in sorted(thread, key=lambda m: m["position"]):
        text = re.sub(r"\s+", " ", m["text"] or "")
        mine = [(text.find(re.sub(r"\s+", " ", q["quote"]).strip()), q) for q in questions if q["message"] == m["id"]]
        for at, q in mine:
            k = _LABEL_START.match(q["quote"]) or _LABEL_BEFORE.search(text[:max(at, 0)])
            printed = printed or k is not None
            if k is not None and int(k[1]) == n:
                return q
        first = first or [q for _, q in sorted(mine, key=lambda x: x[0])]
    return first[n - 1] if not printed and 0 < n <= len(first) else None
