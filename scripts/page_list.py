#!/usr/bin/env python3
"""One CSV row for every page of every attached document of a ticket: what the
page shows, what is stored of it, and what is missing.

    python -I scripts/page_list.py --ticket <id> [--user U] [--database D] [--out FILE]

The source is the finished extraction of the PDF (its frozen run, matched by the
PDF's hash) and the PDF's own text; without a frozen run, the PDF's own text
alone. It is compared with the chunks of the ticket's sealed build. Read-only.

Status: Extracted / Partly / Title only / No data / Check needed. A page or a
document that cannot be compared is "Check needed", with the reason.

A picture has its own entry in the last column (its meaning is not read, so a person can look); it does not change the
status, nor does a note such as "possibly continued by". What the stored pieces call unclear makes a page Partly.

Limit: words that no reading of the page found cannot be reported as missing.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import os
import re
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (PROJECT_ROOT, os.path.join(PROJECT_ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import answer_ticket as AT  # noqa: E402
from ticketgate import adapters as A  # noqa: E402
from ticketgate import chunking as C  # noqa: E402
from ticketgate import db  # noqa: E402
from ticketgate import docmodel as D  # noqa: E402
from ticketgate import isolated as Iso  # noqa: E402
from ticketgate import ragstore as R  # noqa: E402
from ticketgate import store  # noqa: E402

COLUMNS = ["Document", "Page (PDF page)", "Printed page", "On the page", "Extracted", "Status", "What is missing"]
EXTRACTED, PARTLY, TITLE, NO_DATA, CHECK = "Extracted", "Partly", "Title only", "No data", "Check needed"

CLEAR_SCORE = 0.8               # the adapter's own limit for a low-score line
MARGIN = 0.06                   # a lone number this close to the page's top or bottom is its page number
TITLE_HEIGHT = 0.025            # a title line's height, as a share of the page's
FIGURE_WORDS, FIGURE_NUMBERS = 8, 3     # fewer than both: a picture, not a figure with content
SHOWN = 20                      # missing items named in one cell

NUMBER = re.compile(r"(?<![^\W_])\d(?:[\d,.]*\d)?")
WELL_FORMED = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
WORD = re.compile(r"[^\W\d_]{2,}")
LOOSE_VALUE = re.compile(r"[£$€+\-–−(]*\d[\d.,%()\s£$€]*(?:k|m|bn)?\)?")
# Numbers a chunk's own wording adds (table and region ids, counts), not the source's.
CHUNK_WORDING = re.compile(r"p\d{4}-t\d+|, region \d+|rows that differ \(\d+\)")
# What the stored pieces themselves say is not certain: a line of a figure, or a flag of a text or table. Flags about
# how a table was read (escalated, joined, corrected) are no doubt about what is stored.
UNCLEAR_LINE = re.compile(r"\W*(?:unclear|possibly misread|value without a sure name)\b", re.I)
DOUBT = re.compile(r"^possibly misread|not certain|with certainty|may be |does not add up|printed beside no single row"
                   r"|structure not read|^unclear|^unverified_cell|^merged_row|^collision", re.I)
NOTE = re.compile(r"\W*(?:Possibly continue[sd] |Not joined with |Note: a sentence on the same page gives a different figure)")
UNREAD_MARK = "[unread_mark, no text]"
NOT_IN_ROWS = "Other text in the table region (not placed in rows):"


def numbers(text: str) -> list[str]:
    return NUMBER.findall(D.search_norm(text))          # "202l" is 2021 on both sides


def plain(number: str) -> str:
    """Thousands separators out, also a full stop misread for one, so '2.123' is '2,123' but '2.5' is not '25'."""
    return re.sub(r"[.,](?=\d{3}(?!\d))", "", number).replace(",", "")


def is_stored(number: str, have: set[str]) -> bool:
    if plain(number) in have:
        return True
    if WELL_FORMED.fullmatch(number):
        return False
    # Two neighbouring numbers read as one word ("1,2003,400"): stored apart is stored.
    d = re.sub(r"\D", "", number)
    digits = {re.sub(r"\D", "", h) for h in have}
    return d in digits or any(d[:i] in digits and d[i:] in digits for i in range(2, len(d) - 1))


def one_character_apart(a: str, b: str) -> bool:
    """One character added, dropped or changed; words of three characters or fewer say too little."""
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 1:
        return False
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[i + (len(a) >= len(b)):] == b[i + (len(b) >= len(a)):]


def read_differently(number: str, text: str, stored_words: list[str]) -> str | None:
    """'£43m, stored £143m': the source word with this number is stored one character apart (a table has two readings)."""
    for w in D.search_norm(text).split():
        if number in numbers(w):
            near = next((s for s in stored_words if one_character_apart(w, s)), None)
            if near is not None:
                return f"{w}, stored {near}"
    return None


def some(items: list[str]) -> str:
    items = list(dict.fromkeys(items))
    return ", ".join(items[:SHOWN]) + (f" and {len(items) - SHOWN} more" if len(items) > SHOWN else "")


def count(n: int, what: str) -> str:
    return f"{n} {what}" + ("" if n == 1 else "s")


def furniture(b: D.Block) -> bool:
    return b.label in D.FURNITURE_LABELS or D.FLAG_RUNNING in b.flags


def page_lines(page: D.Page) -> list[dict]:
    """The page's own lines without headers, footers and page numbers: text, clear (read with
    confidence), title (large, or in a heading)."""
    out = []
    height = page.size[1] if page.size else 0.0
    for b in page.blocks:
        if furniture(b):
            continue
        if b.kind == D.KIND_CHART and b.chart and "ocr_lines" in b.chart:
            lines = [(l["text"], l["score"] >= CLEAR_SCORE, l["box"]) for l in b.chart["ocr_lines"]]
        else:
            texts = [t for t in b.text.split("\n") if t.strip()]
            low = sum(int(f.split(":")[1]) for f in b.flags if f.startswith("low_ocr_score_lines:"))
            step = (b.bbox[3] - b.bbox[1]) / len(texts) if b.bbox and texts else 0.0
            lines = [(t, low < len(texts), [b.bbox[0], b.bbox[1] + i * step, b.bbox[2], b.bbox[1] + (i + 1) * step]
                      if b.bbox else None) for i, t in enumerate(texts)]
        for text, clear, box in lines:
            if re.fullmatch(r"\W*\d{1,4}\W*", text):
                mid = (box[1] + box[3]) / 2 if box and height else None
                if re.sub(r"\D", "", text) == str(page.printed) or \
                        (mid is not None and not MARGIN * height < mid < (1 - MARGIN) * height):
                    continue
            out.append({"text": " ".join(text.split()), "clear": clear, "title": b.kind == D.KIND_HEADING or bool(
                box and height and box[3] - box[1] >= TITLE_HEIGHT * height)})
    return out


def figures(page: D.Page) -> tuple[list[D.Block], list[D.Block]]:
    """(figures with content, pictures): a picture has next to no words in it."""
    charts = [b for b in page.blocks if b.kind == D.KIND_CHART]
    fig, pic = [], []
    for b in charts:
        if not b.words and any(o is not b and (o.words or o.block_id < b.block_id) and b.bbox and o.bbox
                               and C._shared(o.bbox, b.bbox) >= 0.8 * A._area(b.bbox) for o in charts):
            continue                                    # a region found again inside a larger one
        found = len(WORD.findall(b.text)) >= FIGURE_WORDS or len(numbers(b.text)) >= FIGURE_NUMBERS
        (fig if found else pic).append(b)
    return fig, pic


def pictures(page: D.Page, pics: list[D.Block]) -> str:
    """An entry for each picture. What a picture means, or whether it matters, is not detected."""
    seen = Counter()
    for b in pics:
        lines = b.chart["ocr_lines"] if b.chart and "ocr_lines" in b.chart else []
        clear, blurred = (" ".join(" ".join(l["text"].split()) for l in lines if WORD.search(l["text"])
                                   and (l["score"] >= CLEAR_SCORE) == want) for want in (True, False))
        what = f'picture with the words "{clear}"' if clear else \
            f'picture with marks that may be words "{blurred}"' if blurred else "picture without words"
        where = "place not known"
        if b.bbox and page.size:
            w, h = page.size
            x, y = (b.bbox[0] + b.bbox[2]) / 2 / w, (b.bbox[1] + b.bbox[3]) / 2 / h
            where = "whole page" if A._area(b.bbox) >= 0.8 * w * h else \
                ("top", "middle", "bottom")[min(int(3 * y), 2)] + " " + ("left", "centre", "right")[min(int(3 * x), 2)]
        seen[(what, where)] += 1
    return "; ".join(what + ", meaning not read (" + ", ".join(
        place + (f", {n} times" if n > 1 else "") for (w, place), n in seen.items() if w == what) + ")"
        for what in dict.fromkeys(w for w, _ in seen))


def open_notes(page: D.Page) -> list[str]:
    """The notes of the reading that say something of the page is missing or unproven."""
    return [n for n in page.notes if "is not read" in n or "could not be checked" in n]


def doubts(page: D.Page, chunks: list[dict]) -> tuple[list[str], list[str]]:
    """(what is stored but not certain, notes that say nothing against what is stored)."""
    unclear, notes, marks = [], [], []
    for c in chunks:
        lines = [CHUNK_WORDING.sub(" ", l) if NOTE.match(l) is None else l for l in c["text"].split("\n")]
        if c["kind"] == C.K_FIGURE_TEXT:
            unclear += [" ".join(l.replace(f" on {C._page_ref(page)}", "").split()).rstrip(".") for l in lines if UNCLEAR_LINE.match(l)]
        if c["kind"] in (C.K_FIGURE_TEXT, C.K_TABLE):
            notes += [re.sub(r"(?:table )?\bp0*(\d+)-t[\d-]+", r"the table on page \1", l) for l in lines if NOTE.match(l)]
        unclear += [f for f in c["quality_flags"] if DOUBT.search(f)]
        if c["kind"] == C.K_TABLE_ROW and any(UNREAD_MARK in l for l in c["text"].split("\n") if not l.startswith("Alternate")):
            marks.append(f"\"{c['meta']['row_label'] or 'no name'}\"")
    if marks:
        unclear.append(f"a printed mark was not read in {count(len(marks), 'table row')}: " + some(marks))
    unclear += open_notes(page)
    return list(dict.fromkeys(unclear)), list(dict.fromkeys(notes))


def has_words(text: str, stored: list[str]) -> bool:
    """At least half of the text's words are stored on the page (a word read slightly differently is not a loss)."""
    words = WORD.findall(D.search_norm(text).lower())
    have = set(WORD.findall(D.search_norm(" ".join(stored)).lower()))
    return 2 * sum(w in have for w in words) >= len(words)


def stored_lines(page: D.Page, chunks: list[dict]) -> tuple[list[str], list[str], list[str]]:
    """The stored text of a page: (its own lines, section lines, table words not placed in a row).
    A section line can name a heading of an earlier page, so it only vouches for headings."""
    own, section, loose = [], [], []
    for c in chunks:
        for line in c["text"].split("\n"):
            line = CHUNK_WORDING.sub(" ", line.replace(C._page_ref(page), " "))
            (loose if line.startswith(NOT_IN_ROWS) else section if line.startswith("Section: ") else own).append(line)
        if "page_furniture" in c["meta"]:
            own += [f["text"] for f in c["meta"]["page_furniture"]]
    return own, section, loose


def page_row(page: D.Page, chunks: list[dict], own_page: D.Page | None) -> list:
    """One row, without the document name. own_page: the page as the PDF's own text gives it,
    None when that could not be read."""
    kinds = Counter(c["kind"] for c in chunks)
    tables = [b for b in page.blocks if b.table is not None]
    fig, pic = figures(page)
    lines = page_lines(page)
    content = [l for l in lines if l["clear"] and (WORD.search(l["text"]) or numbers(l["text"]))]
    unclear = [l["text"] for l in lines if not l["clear"] and WORD.search(l["text"])]
    header = [" ".join(b.text.split()) for b in page.blocks + (own_page.blocks if own_page else [])
              if furniture(b) and WORD.search(b.text)]

    read = {c["meta"]["source_chunk_id"] for c in chunks if "source_chunk_id" in c["meta"]}
    empty = {c["meta"]["block_id"] for c in chunks if c["kind"] == C.K_CHART and ": checked, no data" in c["text"]}      # seen to hold none
    n_unread = sum(1 for c in chunks if c["kind"] == C.K_CHART and c["chunk_id"] not in read and c["meta"]["block_id"] not in empty)
    stored = [count(n, what) for n, what in (
        (kinds[C.K_PARAGRAPH] + kinds[C.K_HEADING], "text piece"), (kinds[C.K_TABLE], "table"),
        (kinds[C.K_FIGURE_TEXT], "figure reading")) if n]
    if n_unread:
        stored.append(count(n_unread, "picture") + " or figure" + ("" if n_unread == 1 else "s") + " noted, not read")
    if empty:
        stored.append(count(len(empty), "picture") + " checked, no data")
    own, section, loose_lines = stored_lines(page, chunks)

    def row(shown: str, status: str, missing: str = "") -> list:
        return [page.physical, page.printed or "", shown, ", ".join(stored) or "nothing", status, missing]

    seen = pictures(page, pic)

    if page.route == "NEEDS_OCR":
        return row("not known", CHECK, "Not compared: the page is a picture and no finished image reading was found")

    # Pages with nothing, or only a title
    title = len(content) <= 2 and all(l["title"] for l in content) and \
        sum(len(WORD.findall(l["text"])) for l in content) <= 10 and all(WORD.search(l["text"]) for l in content)
    if not tables and title:
        own_text = " ".join(b.text for b in own_page.blocks if not furniture(b)) if own_page else ""
        extra = [w for w in WORD.findall(own_text) if len(w) > 2 and w.lower() not in
                 " ".join([l["text"] for l in lines] + header).lower()]
        note = "" if own_page is not None else "The PDF's own text could not be read, so only the image reading was used"
        name = " / ".join(l["text"] for l in content)
        picture = "colours or pictures" if fig or pic else ""
        shown = f"title: {name}" if name else f"only the page header or footer: {' / '.join(dict.fromkeys(header))}" if header else \
            "only " + (picture or "an empty page")
        if name and picture:
            shown += ", " + picture
        if page.printed:
            shown += ", page number"
        if extra:
            return row(shown, CHECK, "; ".join(filter(None, ["The PDF's own text has words the image reading does not: " + some(extra), seen])))
        if open_notes(page):
            return row(shown, CHECK, "; ".join(filter(None, ["Not certain: " + "; ".join(open_notes(page)), seen])))
        if unclear:
            return row(shown, CHECK, "; ".join(filter(None, ["Unclear marks that may be words: " + some(unclear), seen])))
        lost = [l["text"] for l in content if not has_words(l["text"], own + section)]
        if lost:
            return row(shown, CHECK, "; ".join(filter(None, ["Title not stored: " + some(lost), seen])))
        return row(shown, TITLE if name or header else NO_DATA, "; ".join(filter(None, [note, seen])))

    # Source against stored
    in_own, in_section, in_loose = ({plain(n) for l in ls for n in numbers(l)} for ls in (own, section, loose_lines))
    missing, not_in_rows, differ, lost_text = [], [], [], []
    words = [w for w in D.search_norm(" ".join(own)).split() if NUMBER.search(w)]
    for b in page.blocks:
        if D.FLAG_RUNNING in b.flags or b.label == "number":
            continue
        head = b.kind == D.KIND_HEADING or b.label == "header"
        gone = [n for n in numbers(b.text)
                if n != str(page.printed) and not is_stored(n, in_own | in_section if head else in_own)]
        if b.table is not None:
            pairs = {n: read_differently(n, b.text, words) for n in gone}
            differ += [p for p in pairs.values() if p is not None]
            gone = [n for n in gone if pairs[n] is None]
        not_in_rows += [n for n in gone if plain(n) in in_loose]
        missing += [n for n in gone if plain(n) not in in_loose]
        if not has_words(b.text, own + loose_lines + (section if head else [])):
            lost_text.append('"' + " ".join(b.text.split())[:80] + '"')

    read_blocks = {c["meta"]["block_id"] for c in chunks if c["kind"] == C.K_CHART and c["chunk_id"] in read}
    not_read = [b for b in fig if b.block_id not in read_blocks | empty]
    unlinked = [u for c in chunks if c["kind"] == C.K_FIGURE_TEXT and "unpaired" in c["meta"]
                for u in c["meta"]["unpaired"] if LOOSE_VALUE.fullmatch(u) and not D.is_period_label(u) and len(numbers(u)) <= 3]
    quality = Counter(c["quality_class"] for c in chunks if c["kind"] == C.K_TABLE)
    # both ways of reading the table agree; only its printed total does not fit (the doubt names it)
    agreed = sum(1 for c in chunks if c["kind"] == C.K_TABLE and c["quality_class"] == D.Q_FAILED
                 and any(f.startswith("agrees with the colour reading") for f in c["quality_flags"]))
    unsure, notes = doubts(page, chunks)
    n_lost_tables = len(tables) - kinds[C.K_TABLE]

    check, partly = [], []
    if not chunks:
        check.append("Nothing of this page is stored")
    if n_lost_tables > 0:
        check.append(count(n_lost_tables, "table") + " not stored")
    if quality[D.Q_FAILED] > agreed:
        check.append(count(quality[D.Q_FAILED] - agreed, "table") + " with no reading that passed the checks; values may be wrong")
    if agreed:
        check.append(count(agreed, "table") + " read the same way by position and by colours, but a printed total does not add up")
    if quality[D.Q_UNRESOLVED]:
        partly.append(count(quality[D.Q_UNRESOLVED], "table") + " with two readings that differ; both are stored")
    if missing:
        partly.append("Numbers not stored: " + some(missing))
    if differ:
        partly.append("Two readings of the table differ: " + some(differ))
    if lost_text:
        partly.append("Text not stored: " + some(lost_text))
    if not_in_rows:
        partly.append("Numbers stored but not placed in a table row: " + some(not_in_rows))
    if not_read:
        partly.append(count(len(not_read), "figure") + " not read, only the loose words are stored")
    if unlinked:
        partly.append("Figure values stored without their label: " + some(unlinked))
    if unsure:
        partly.append("Not certain: " + "; ".join(unsure[:SHOWN]) + (f"; and {len(unsure) - SHOWN} more" if len(unsure) > SHOWN else ""))

    n_text = sum(1 for b in page.blocks if b.kind in (D.KIND_HEADING, D.KIND_PARAGRAPH) and not furniture(b))
    shown = [s for s in ("text" if n_text else "", count(len(tables), "table") if tables else "",
                         count(len(fig), "figure") if fig else "",
                         count(len(pic), "picture") if pic else "") if s]
    return row(", ".join(shown) or "marks only", CHECK if check else PARTLY if partly else EXTRACTED,
               "; ".join(check + partly + notes + ([seen] if seen else [])))


def document_rows(name: str, data: bytes, run_dir: str | None, chunks: list[dict]) -> list[list]:
    by_page: dict[int, list[dict]] = {}
    for c in chunks:
        by_page.setdefault(c["page_physical"], []).append(c)
    native, why = None, ""
    try:
        native = Iso.native_document(data)
    except Iso.IsolatedFailure as e:
        why = str(e)
    if run_dir is None and native is None:
        return [one_row(name, chunks, f"no finished extraction found and the PDF's own text could not be read ({why})")]
    doc = native
    if run_dir is not None:
        try:
            doc = A.FrozenRunAdapter(run_dir).build(data)
        except A.AdapterError as e:
            return [one_row(name, chunks, f"the finished extraction does not match its record ({e})")]
    out = []
    for i, p in enumerate(doc.pages):
        out.append([name] + page_row(p, by_page[p.physical] if p.physical in by_page else [],
                                     None if native is None else native.pages[i]))
    return out


def one_row(name: str, chunks: list[dict], why: str) -> list:
    return [name, "", "", "not known", count(len(chunks), "stored piece"), CHECK, "Not compared: " + why]


def ticket_rows(conn, user: str, ticket: str) -> list[list]:
    tk = R.load_ticket(conn, user, ticket)
    chunks = R.read_chunks(conn, user, ticket)
    runs = AT.frozen_runs()
    names = {p.part_id: p.filename or f"attachment {p.part_path}" for p in tk["parts"]}
    out = []
    for p in tk["parts"]:
        if p.kind != "leaf" or p.role == "body":
            continue
        name = names[p.part_id]
        mine = [c for c in chunks if c["part_id"] == p.part_id]
        if p.duplicate_of is not None:
            out.append(one_row(name, mine, f"same file as {names[p.duplicate_of]}, listed there"))
        elif tk["part_release"][p.part_id] is None:
            out.append(one_row(name, mine, f"not released by the gate (lane {tk['part_lanes'][p.part_id]})"))
        elif p.detected_family != "pdf":
            out.append(one_row(name, mine, "not a PDF, so it has no pages to compare"))
        else:
            data = store.fetch_released_part(conn, user, ticket, p.part_id)
            out += document_rows(name, data, runs[p.sha256] if p.sha256 in runs else None, mine)
    return out


def safe(value):
    """A text cell that Excel would run as a formula gets a leading apostrophe."""
    return "'" + value if isinstance(value, str) and value.lstrip()[:1] in ("=", "+", "-", "@") and value.strip() \
        else value


def write_csv(path: str, rows: list[list]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        w.writerows([[safe(v) for v in r] for r in rows])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--user", default="answer-cli")
    ap.add_argument("--database", default=None)
    ap.add_argument("--out", default=None, help="default: out/<ticket>/page_list.csv")
    args = ap.parse_args()
    s = db.settings()
    conn = db.connect(s, database=args.database or s["database"], role="worker")
    try:
        conn.execute("SET default_transaction_read_only = on")
        rows = ticket_rows(conn, args.user, args.ticket)
    finally:
        conn.close()
    path = args.out or os.path.join(PROJECT_ROOT, "out", args.ticket, "page_list.csv")
    write_csv(path, rows)
    n = Counter(r[COLUMNS.index("Status")] for r in rows)
    print(f"{len(rows)} rows: " + ", ".join(f"{k} {n[k]}" for k in (EXTRACTED, PARTLY, TITLE, NO_DATA, CHECK)))
    print(f"written: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
