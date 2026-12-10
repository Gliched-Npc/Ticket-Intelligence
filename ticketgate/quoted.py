"""Find earlier messages quoted inside a body text, and what they mention.

Runs only on text that has already been scanned CLEAN (the caller gets the
bytes from PartVault.read_clean). Looks for header blocks such as

    -----Original Message-----
    From: Jane <jane@example.com>
    Sent: Monday, 7 December 2026 09:14
    To: ...
    Subject: ...
    Attachments: invoice.pdf; notes.docx

A quoted message never carries attachment bytes. Names listed in it are
recorded with status "not_present". Parts elsewhere in the email with the
same file name are listed as candidates only, never linked: a matching name
is not evidence of the same file.
"""

from __future__ import annotations

import html.parser
import re
from dataclasses import dataclass, field

_LABELS = {
    "from": "from", "von": "from", "de": "from",
    "sent": "sent", "date": "date", "gesendet": "sent", "envoyé": "sent", "datum": "date",
    "to": "to", "an": "to", "à": "to",
    "cc": "cc",
    "subject": "subject", "betreff": "subject", "objet": "subject",
    "attachments": "attachments", "attachment": "attachments", "anlagen": "attachments",
    "pièces jointes": "attachments",
}
_LINE = re.compile(r"^\s*(?:>\s*)*\*?([A-Za-zÀ-ÿ ]{2,20}?)\*?\s*:\s*(.*?)\s*$")
_MAX_BLOCK_LINES = 12


@dataclass
class QuotedMessage:
    from_raw: str
    date_raw: str | None          # exactly as written in the text
    to_raw: str | None
    subject_raw: str | None
    attachments_raw: str | None
    attachment_names: list[str] = field(default_factory=list)
    line_number: int = 0


class _TextExtractor(html.parser.HTMLParser):
    _BREAKS = {"br", "p", "div", "tr", "li", "hr", "h1", "h2", "h3", "h4", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        if tag in self._BREAKS:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag in self._BREAKS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def html_to_text(markup: str) -> str:
    p = _TextExtractor()
    p.feed(markup)
    p.close()
    return "".join(p.out)


def decode_text(data: bytes, charset: str | None) -> str:
    for cs in (charset, "utf-8", "cp1252", "latin-1"):
        if not cs:
            continue
        try:
            return data.decode(cs)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("latin-1")


def split_names(raw: str) -> list[str]:
    sep = ";" if ";" in raw else ","
    return [n.strip() for n in raw.split(sep) if n.strip()]


def find_quoted(text: str) -> list[QuotedMessage]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    found: list[QuotedMessage] = []
    i = 0
    while i < len(lines):
        m = _LINE.match(lines[i])
        label = m.group(1).strip().lower() if m else ""
        if not (label in _LABELS and _LABELS[label] == "from"):
            i += 1
            continue
        block: dict[str, str] = {"from": m.group(2)}
        j = i + 1
        last = None
        while j < len(lines) and j - i <= _MAX_BLOCK_LINES:
            mm = _LINE.match(lines[j])
            key = mm.group(1).strip().lower() if mm else ""
            if mm and key in _LABELS and _LABELS[key] not in block:
                last = _LABELS[key]
                block[last] = mm.group(2)
                j += 1
                continue
            # wrapped continuation of a long header value (e.g. To:, Attachments:)
            if last in ("to", "cc", "attachments") and lines[j].startswith((" ", "\t")) \
                    and lines[j].strip():
                block[last] += " " + lines[j].strip()
                j += 1
                continue
            break
        if "sent" in block or "date" in block:
            att = block["attachments"] if "attachments" in block else None
            found.append(QuotedMessage(
                from_raw=block["from"],
                date_raw=block["sent"] if "sent" in block else block["date"],
                to_raw=block["to"] if "to" in block else None,
                subject_raw=block["subject"] if "subject" in block else None,
                attachments_raw=att,
                attachment_names=split_names(att) if att else [],
                line_number=i + 1))
            i = j
        else:
            i += 1
    return found
