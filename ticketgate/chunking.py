"""Chunks: structure first, semantic second.

Prose      one chunk per paragraph, with its heading chain. Only a paragraph
           longer than the token limit is split, at the sentence boundary
           where neighbouring sentences are least similar (embeddings).
Tables     one whole-table chunk plus one chunk per row. A row chunk keeps
           every column header (or says it is unknown), the unit, the page
           (physical and printed), the table id, the quality class and the
           alternate reading's values where they differ. Tables are never
           split semantically.
Charts     one chunk: "chart on page N, not read", with nearby caption text.
Email      one chunk per message: sender, date exactly as written,
           Message-ID, thread position (document order, not time), and its
           attachments. A quoted earlier message is its own chunk, linked to
           the message that quotes it; its text is not repeated.

Every chunk carries ticket, message, part, part sha256, page, bbox, kind,
text, text hash, token count, quality flags and provenance.
"""

from __future__ import annotations

import difflib
import re
import statistics
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field

import numpy as np

from ticketgate import docmodel as D
from ticketgate import figure_geometry as G
from ticketgate import quoted as Q

_NS = uuid.UUID("3c0b3c8e-1f7a-4a59-9d55-6a1c2b7e0f42")

K_PARAGRAPH = "paragraph"
K_HEADING = "heading"
K_OTHER = "other"
K_TABLE = "table"
K_TABLE_ROW = "table_row"
K_CHART = "chart"
K_EMAIL = "email_message"
K_ATTACHMENT = "attachment_record"
K_FIGURE_TEXT = "figure_text"          # B1: OCR lines of a figure grouped by geometry
CHUNK_KINDS = (K_PARAGRAPH, K_HEADING, K_OTHER, K_TABLE, K_TABLE_ROW, K_CHART, K_EMAIL,
               K_ATTACHMENT, K_FIGURE_TEXT)
# a joined table is as good as its worst part (best first)
JOINED_QUALITY = (D.Q_AGREED, D.Q_STAGE1_SELECTED, D.Q_STAGE2_SELECTED, D.Q_STAGE1_ONLY, D.Q_UNRESOLVED, D.Q_FAILED)
# B3: a paragraph that starts with a list marker (bullet, dash, "(a)", "1.")
_LIST_MARK = re.compile(r"^\s*(?:[\u2022\u25cf\u25aa\u25e6\u2023\u2219\u00b7\u25a0\u27a2\u25ba]\s*|"
                        r"[-\u2013\u2014*]\s+|\(?(?:\d{1,2}|[a-z]|[ivx]{1,4})[.)]\s+)")

DEFAULT_PROSE_TOKEN_LIMIT = 512

SECTION_HEADING_LABELS = {"paragraph_title", "large_font"}
DOC_HEADING_LABELS = {"doc_title"}
CAPTION_LABELS = {"table_title", "chart_title", "figure_title"}


@dataclass
class Chunk:
    chunk_id: str
    ticket_id: str
    message_ref: str | None
    part_id: str
    part_sha256: str
    document_key: str | None
    page_physical: int | None
    page_printed: str | None
    bbox: list[float] | None
    kind: str
    text: str
    text_norm: str
    text_sha256: str
    token_count: int | None
    quality_class: str | None
    quality_flags: list[str]
    provenance: str
    meta: dict = field(default_factory=dict)
    # B2: search-normalised copy of text (docmodel.search_norm), used only by
    # the full-text and exact-match search legs; text itself is never altered
    text_search: str = ""

    def __post_init__(self):
        if not self.text_search:
            self.text_search = D.search_norm(self.text)

    def to_dict(self) -> dict:
        return asdict(self)


def chunk_id(ticket_id: str, part_sha256: str, local_key: str) -> str:
    return str(uuid.uuid5(_NS, f"{ticket_id}:{part_sha256}:{local_key}"))


def _mk(ticket_id, part_id, part_sha, local_key, *, kind, text, provenance, message_ref=None,
        document_key=None, page=None, bbox=None, quality_class=None, flags=None, meta=None) -> Chunk:
    return Chunk(chunk_id=chunk_id(ticket_id, part_sha, local_key), ticket_id=ticket_id,
                 message_ref=message_ref, part_id=part_id, part_sha256=part_sha,
                 document_key=document_key,
                 page_physical=page.physical if page is not None else None,
                 page_printed=page.printed if page is not None else None,
                 bbox=bbox, kind=kind, text=text, text_norm=D.clean_text(text),
                 text_sha256=D.sha256_text(text), token_count=None,
                 quality_class=quality_class, quality_flags=list(flags or []),
                 provenance=provenance, meta=dict(meta or {}, local_key=local_key))


# ---------------------------------------------------------------------------
# Document chunks
# ---------------------------------------------------------------------------

def _page_ref(page: D.Page) -> str:
    return f"page {page.physical} (printed {page.printed if page.printed is not None else 'none'})"


def _cell_text(cell: D.Cell) -> str:
    if cell.raw is None:
        return "[blank on the page]" if "empty" in cell.kinds else "[no value read]"
    if cell.raw == "":
        return "[" + "/".join(cell.kinds) + ", no text]" if cell.kinds else "[empty]"
    return cell.raw


def _col_name(reading: D.Reading, i: int) -> str:
    h = reading.columns[i] if i < len(reading.columns) else None
    return h if h else f"column {i + 1} header unknown"


def _label_tokens(s: str) -> set[str]:
    return set(re.findall(r"\w+", D.clean_text(s).lower()))


def align_rows(primary: D.Reading, alt: D.Reading) -> list[int | None]:
    """For each primary row, the matching alternate row (or None). Each
    alternate row is used once; the best label-word overlap wins (an exact
    label scores 1), ties go to the nearest position. Overlap must be above
    0.5, so 'total assets' does not match 'total assets less liabilities'.
    A row left unmatched then matches an unused row with identical values."""
    used: set[int] = set()
    out: list[int | None] = []
    alt_tokens = [_label_tokens(r.label) for r in alt.rows]
    n_p, n_a = max(1, len(primary.rows)), max(1, len(alt.rows))
    for i, r in enumerate(primary.rows):
        a = _label_tokens(r.label)
        expect = i * n_a / n_p
        best, best_key = None, None
        for j, b in enumerate(alt_tokens):
            if j in used:
                continue
            if not a and not b:
                sc = 0.0
            elif not a or not b:
                sc = 0.0
            else:
                sc = len(a & b) / len(a | b)
            if sc <= 0.5:
                continue
            key = (sc, -abs(j - expect))
            if best_key is None or key > best_key:
                best, best_key = j, key
        out.append(best)
        if best is not None:
            used.add(best)
    # second pass: a row whose label was read differently (or not at all) by
    # the other reader still matches when every value is the same, nearest first
    alt_vals = [_numbers(r) for r in alt.rows]
    for i, r in enumerate(primary.rows):
        if out[i] is not None:
            continue
        mine = _numbers(r)
        if not mine:
            continue
        expect = i * n_a / n_p
        cands = [j for j in range(len(alt.rows)) if j not in used and alt_vals[j] == mine]
        if cands:
            j = min(cands, key=lambda j: (abs(j - expect), j))
            out[i] = j
            used.add(j)
    return out


def _words_of_row(row: D.Row) -> Counter:
    """Every word and number of a row, without its columns. A lone sign ("&") is left out: one reader keeps it, one does not."""
    return Counter(w for t in (row.label, *(c.raw or "" for c in row.cells)) for w in D.clean_text(t).split() if re.search(r"\w", w))


def cut_differently(primary: D.Reading, alt: D.Reading, match: list[int | None]) -> dict[int, int]:
    """primary row -> alternate row for the rows align_rows left alone that hold the same words and numbers, only cut into
    other columns: the readings agree on what is printed there."""
    free = [j for j in range(len(alt.rows)) if j not in match]
    out = {}
    for i, j in enumerate(match):
        mine = _words_of_row(primary.rows[i])
        same = [k for k in free if _words_of_row(alt.rows[k]) == mine] if j is None and any(re.search(r"\d", w) for w in mine) else []
        if len(same) == 1 and same[0] not in out.values():
            out[i] = same[0]
    return out


def also_named(reading: D.Reading) -> list[list[str]]:
    """Per row, the words in the columns before its first number that belong to its name. Only in a table whose first column
    does not tell the rows apart ("Price risk" twice, or nothing at all): there the next column does."""
    def lead(r: D.Row) -> list[str]:
        out = []
        for i, c in enumerate(r.cells):
            if not c.raw or not c.kinds or set(c.kinds) != {"text"} or D.NOTE_COLUMN.fullmatch(_col_name(reading, i)) or len(c.raw.split()) > 12:
                break
            out.append(c.raw)
        return out
    names = [" ".join(D.clean_text(r.label).lower().split()) for r in reading.rows if any(c.value is not None for c in r.cells)]
    if len(set(names)) == len(names) and all(names):
        return [[] for _ in reading.rows]
    return [lead(r) for r in reading.rows]


def _numbers(row: D.Row) -> tuple:
    """The row's values in order (None for an empty cell); () when no cell
    holds a number, so rows of text or dashes never match on values."""
    vals = tuple(c.value for c in row.cells)
    return vals if any(v is not None for v in vals) else ()


def _named(row: D.Row) -> str:
    """The name of a row in front of its values; a name may be printed with a colon of its own."""
    return row.label.rstrip().removesuffix(":") or "[no label]"


def _under(row: D.Row) -> str | None:
    """The heading a row stands under, where the page shows it (row_names)."""
    return next((f[len(D.UNDER):] for f in row.flags if f.startswith(D.UNDER)), None)


def _signs(row: D.Row) -> list[str]:
    """What the signs printed in a row mean (adapters._signs_on_rows)."""
    said = [f[len(D.SIGN):] for f in row.flags if f.startswith(D.SIGN)]
    return ["The sign in this row means " + "; ".join(said)] if said else []


def long_names(doc: D.Document, text: str) -> list[str]:
    """"HRB = Harbour Repair Board" for every short name in the text that the document spells out (short_names); a name like
    "HB(RC)" is one name, not HB and RC, and is given when the document spells it out in one way."""
    out = []
    for s in dict.fromkeys(re.findall(r"\b[A-Z]{1,6}\([A-Z]{1,6}\)", text)):
        text = text.replace(s, " ")
        first = r"[\s-]+".join(rf"{ch}[^\W\d_]*" for ch in re.sub(r"\W", "", s))
        full = {" ".join(m[1].split()) for _, b in doc.blocks() for m in re.finditer(rf"\b({first})\s*\({re.escape(s)}\)", b.text)}
        if len(full) == 1:
            out.append(f"{s} = {full.pop()}")
    names = short_names([b.text for _, b in doc.blocks() if b.text])
    return out + [f"{s} = {names[s]}" for s in dict.fromkeys(re.findall(r"\b[A-Z][A-Za-z]{1,7}\b", text)) if s in names]


def _row_values(reading: D.Reading, row: D.Row) -> list[str]:
    return [_cell_text(c) for c in row.cells]


_POINTS_BELOW = re.compile(r"\btables?\b(?! above)|\bbelow\b|\bas follows\b", re.I)
NAME_CHARS = 500            # a longer introduction is a text of its own, not the name of a table


def _introduction(text: str) -> str | None:
    """The sentences of a paragraph that introduce the table printed under it: from the first one that points to it
    ("the table below", "as follows") to the end; else the last one, when it ends with a colon."""
    said = re.split(r"(?<=[.!?])\s+(?=[^\W\d_a-z]|[£$€])", " ".join(D.clean_text(text).split()))
    start = next((i for i, x in enumerate(said) if _POINTS_BELOW.search(x)), len(said) - 1 if said[-1].endswith(":") else None)
    intro = " ".join(said[start:]) if start is not None else ""
    return intro if 0 < len(intro) <= NAME_CHARS else None


# the scales of the rating agencies (S&P and Fitch; Moody's): the same letters in every report
_RATING = re.compile(r"(?:AAA|AA|A|BBB|BB|B|CCC|CC|C|D)[+-]?|(?:Aaa|Aa|A|Baa|Ba|B|Caa|Ca|C)[1-3]?")


def _rows_are_ratings(rows: list[D.Row]) -> bool:
    """Whether a table is broken down by credit rating: the top grade and at least three more of the scale are row names."""
    said = {m[0] for r in rows if (m := re.match(r"(\S+?)(?: (?:and|or) (?:below|lower|above|higher))?$", D.clean_text(r.label)))
            and _RATING.fullmatch(m[1])}
    return len(said) > 3 and bool(said & {"AAA", "Aaa"})


def _total_line(t: D.TableData) -> tuple | None:
    """(name, first value) of the total a table ends with."""
    rows = t.readings[t.primary].rows
    last = rows[-1] if rows else None
    if last is None or not D.clean_text(last.label).lower().startswith("total"):
        return None
    value = next((c for c in last.cells if c.value is not None), None)
    return (D.clean_text(last.label), value.raw) if value is not None else None


def table_names(doc: D.Document) -> tuple[dict[str, str], dict[str, str]]:
    """What each table is called in its chunks, by table key: its printed title; without one, or with a mere repeat of the
    heading, the sentence that introduces it; a part of a joined table takes the name of the first part. A table with neither
    that stands directly under another one says so. Nothing is made up: a table with none of these stays "untitled".
    Second: where a table goes on, for each part of a joined table but the last."""
    names: dict[str, str] = {}
    goes_on: dict[str, str] = {}
    pages: dict[str, D.Page] = {}
    for page, b in doc.blocks():
        t = b.table
        if t is None:
            continue
        pages[t.table_key] = page
        if t.joined and t.continuation_of in names:
            first = names[t.continuation_of].split(" (continued from page ")[0]
            goes_on[t.continuation_of] = f"{_page_ref(page)}, table {t.table_key}"
            names[t.table_key] = f"{first} (continued from {_page_ref(pages[t.continuation_of])})"
            continue
        headings = {D.clean_text(o.text) for o in page.blocks if o.kind == D.KIND_HEADING}
        above = [o for o in page.blocks if o is not b and b.bbox and o.bbox and o.bbox[3] <= b.bbox[1] + 5
                 and min(o.bbox[2], b.bbox[2]) > max(o.bbox[0], b.bbox[0])
                 and o.label not in D.FURNITURE_LABELS and D.FLAG_RUNNING not in o.flags]
        near = max(above, key=lambda o: o.bbox[3], default=None)
        name = t.title or "untitled"
        if near is not None and (not t.title or D.clean_text(t.title) in headings):
            if near.kind == D.KIND_PARAGRAPH and (intro := _introduction(near.text)):
                name = f"{t.title}: {intro}" if t.title else intro
            elif not t.title and near.table is not None and near.table.table_key in names and not names[near.table.table_key].startswith("untitled"):
                total = _total_line(t)
                name += f", printed directly below the table \"{names[near.table.table_key].split(' (continued from page ')[0]}\"" + (
                    f" and with the same total ({total[0]}: {total[1]})" if total and total == _total_line(near.table) else "")
        names[t.table_key] = name
    return names, goes_on


def table_chunks(ticket_id, part_id, part_sha, doc: D.Document, page: D.Page,
                 block: D.Block, heading_chain: list[str] | None = None, name: str | None = None, goes_on: str | None = None) -> list[Chunk]:
    """name, goes_on: from table_names."""
    t = block.table
    prim = t.readings[t.primary]
    if D.AS_LINES in prim.flags:
        rows = [" | ".join(x for x in (r.label, *(c.raw for c in r.cells)) if x) for r in prim.rows]
        have = set(re.findall(r"\w+", " ".join(rows).lower()))
        loose = [w for w in block.words if not set(re.findall(r"\w+", w.lower())) <= have]
        text = [*(["Section: " + " > ".join(heading_chain)] if heading_chain else []), *([t.title] if t.title else []),
                "A diagram without column names, in the order printed from top to bottom:", *rows,
                *(["Other text in the diagram: " + " ".join(loose)] if loose else [])]
        return [_mk(ticket_id, part_id, part_sha, f"{block.block_id}:lines", kind=K_PARAGRAPH, text="\n".join(text),
                    provenance=block.provenance, document_key=doc.document_key, page=page, bbox=block.bbox, flags=[D.AS_LINES],
                    meta={"block_id": block.block_id, "label": "diagram", "heading_chain": list(heading_chain or [])})]
    name = name or t.title or "untitled"
    alt = t.readings[t.alternate] if t.alternate is not None else None
    match = align_rows(prim, alt) if alt is not None else []
    same = alt is not None and len(prim.rows) == len(alt.rows) and None not in match \
        and all(_row_values(alt, alt.rows[j]) == _row_values(prim, r) for r, j in zip(prim.rows, match))
    recut = cut_differently(prim, alt, match) if alt is not None else {}
    flags = list(t.flags) + list(prim.flags)
    if not prim.headers_complete:
        flags.append("headers_incomplete")
    base_meta = {"table_key": t.table_key, "block_id": block.block_id, "title": t.title,
                 "unit": t.unit, "unit_raw": t.unit_raw, "selected": t.selected,
                 "primary": t.primary, "alternate": t.alternate,
                 "continuation_of": t.continuation_of,
                 "arithmetic": {k: r.arithmetic for k, r in t.readings.items()},
                 "headers_complete": prim.headers_complete, "heading_chain": list(heading_chain or [])}
    section = ("Section: " + " > ".join(heading_chain)) if heading_chain else None
    unit_txt = t.unit_raw or t.unit or "not stated"
    if t.names_from and (t.unit_source or "").startswith("carried over"):
        unit_txt += f" ({t.unit_source}, not printed here)"
    # what is known of the column names besides the names themselves
    about = [f[0].upper() + f[1:] for f in flags if f.startswith("column names carried over")
             or f.startswith(("group headings ", "several columns are named")) and "not certain" in f]
    if _rows_are_ratings(prim.rows):
        about.append("Breakdown by credit rating: the rows are the credit rating grades, AAA is the highest")
    cols = [_col_name(prim, i) for i in range(len(prim.columns))]
    sel_txt = (f"selected reading: {t.selected}" + (f"; {D.TOTAL_OFF}" if D.TOTAL_OFF in flags else "") if t.selected else
               ("read the same two ways, but a printed total is not the sum of its rows; "
                if any(f.startswith("agrees with the colour reading") for f in flags) else
                "both readings hold the same values; " if t.quality_class == D.Q_AGREED and same else "no reading selected (readings disagree or both fail); ") +
               f"{t.primary} shown first" + (f", {t.alternate} kept" if t.alternate else ""))
    head = [f"Table: {name}",
            f"Location: {_page_ref(page)}, table {t.table_key}",
            f"Quality: {t.quality_class}; {sel_txt}",
            f"Unit: {unit_txt}",
            f"Columns: {prim.label_header or 'row label'} | " + " | ".join(cols)]
    if section:
        head.insert(1, section)
    if t.continuation_of:
        head.append(f"Continues table {t.continuation_of} ({t.joined})" if t.joined else
                    f"Possibly continues table {t.continuation_of}")
    if goes_on:
        head.append(f"Continues on {goes_on}: the rows here are not the whole table")
    head += [f[0].upper() + f[1:] for f in t.flags if f.startswith(("possibly continued by ", "not joined with "))]
    head += about
    lines = list(head)
    lines.append(f"Rows ({t.primary} reading):")
    diffs = []
    group = None
    for i, r in enumerate(prim.rows):
        if _under(r) != group:
            group = _under(r)
            lines.append(f"Under the heading {group}:" if group else "Under no heading:")
        lines.append(f"{_named(r)}: " + " | ".join(_row_values(prim, r) + _signs(r) + _colours_say(page, block, r, prim)))
        if alt is not None:
            j = match[i]
            if i in recut:
                continue
            if j is None:
                diffs.append(f"{_named(r)}: no matching row in {t.alternate}")
            else:
                av = _row_values(alt, alt.rows[j])
                if av != _row_values(prim, r):
                    diffs.append(f"{_named(alt.rows[j])}: " + " | ".join(av))
    if alt is not None:
        unmatched = set(range(len(alt.rows))) - {j for j in match if j is not None} - set(recut.values())
        for j in sorted(unmatched):
            diffs.append(f"{_named(alt.rows[j])}: "
                         + " | ".join(_row_values(alt, alt.rows[j])) + " (no matching row)")
        if diffs:
            lines.append(f"Alternate reading ({t.alternate}), columns: {alt.label_header or 'row label'} | "
                         + " | ".join(_col_name(alt, i) for i in range(len(alt.columns))))
            lines.append(f"Alternate reading rows that differ ({len(diffs)}):")
            lines.extend(diffs)
        else:
            lines.append("Alternate reading: same values in every matched row"
                         + f"; {len(recut)} rows with the same words cut into other columns" * bool(recut))
    # OCR / text-layer words of the region that the rows above do not contain
    present = "\n".join(lines).lower()
    numbers = set(re.findall(r"\d+", present))              # "7" is not in the rows because "147" is
    loose = [w for w in block.words if w.lower() not in present
             or not set(re.findall(r"\d+", w)) <= numbers]
    if loose:
        lines.append("Other text in the table region (not placed in rows): " + " ".join(loose))
    out = [_mk(ticket_id, part_id, part_sha, f"{block.block_id}:table", kind=K_TABLE,
               text="\n".join(lines), provenance=block.provenance, document_key=doc.document_key,
               page=page, bbox=block.bbox, quality_class=t.quality_class, flags=flags,
               meta=dict(base_meta, n_rows=len(prim.rows), alternate_differs=len(diffs)))]
    whole_id = out[0].chunk_id
    more = also_named(prim)
    for i, r in enumerate(prim.rows):
        rl = [f"Table row: {', '.join([*([r.label] if r.label else []), *more[i]]) or '[no label]'}",
              f"Table: {name} ({t.table_key}), {_page_ref(page)}",
              f"Quality: {D.Q_UNRESOLVED if D.IN_FAILED_SUM in r.flags else t.quality_class}; reading {t.primary}"
              + f"; {D.IN_FAILED_SUM}" * (D.IN_FAILED_SUM in r.flags),
              f"Unit: {unit_txt}"]
        if _under(r):
            rl.insert(1, f"Under the heading: {_under(r)}")
        if section:
            rl.insert(2, section)
        rl += about + _signs(r)
        for c, cell in enumerate(r.cells):
            rl.append(f"{_col_name(prim, c)}: {_cell_text(cell)}")
        for says in _colours_say(page, block, r, prim):
            short = long_names(doc, says)
            rl.append(f"{says} (read from the colours of the cells and the colour key" + "".join(f"; {x}" for x in short) + ")")
        dashes = [_col_name(prim, c) for c, cell in enumerate(r.cells) if cell.raw and "dash_empty" in cell.kinds]
        if dashes:
            rl.append("Printed as a dash, no amount: " + ", ".join(dashes))
        alt_vals = None
        if alt is not None:
            j = match[i]
            if i in recut:
                rl.append(f"Alternate reading ({t.alternate}): the same words and numbers, cut into other columns")
            elif j is None:
                rl.append(f"Alternate reading ({t.alternate}): no matching row")
            else:
                ar = alt.rows[j]
                av = _row_values(alt, ar)
                if av != _row_values(prim, r):
                    alt_vals = {"label": ar.label, "values": av,
                                "columns": [_col_name(alt, c) for c in range(len(ar.cells))]}
                    rl.append(f"Alternate reading ({t.alternate}), row {_named(ar)}: "
                              + "; ".join(f"{_col_name(alt, c)}: {v}" for c, v in enumerate(av)))
        rflags = flags + list(r.flags)
        out.append(_mk(ticket_id, part_id, part_sha, f"{block.block_id}:row{i}", kind=K_TABLE_ROW,
                       text="\n".join(rl), provenance=block.provenance,
                       document_key=doc.document_key, page=page, bbox=block.bbox,
                       quality_class=D.Q_UNRESOLVED if D.IN_FAILED_SUM in r.flags else t.quality_class, flags=rflags,
                       meta=dict(base_meta, row_index=i, row_label=r.label, **({"also_named": more[i]} if more[i] else {}),
                                 table_chunk_id=whole_id, alternate_row=alt_vals,
                                 cells=[{"column": _col_name(prim, c), "raw": cell.raw,
                                         "value": cell.value, "kinds": cell.kinds}
                                        for c, cell in enumerate(r.cells)])))
    return out


def joined_chunks(ticket_id, part_id, part_sha, doc: D.Document, chunks: list[Chunk], names: dict[str, str]) -> list[Chunk]:
    """One more whole-table chunk for each table that runs over a page break (docmodel.TableData.joined). It has no row
    chunks of its own: its rows are the row chunks of its parts, which name it (joined_chunk_id) and stay as they are."""
    runs: dict[str, list[tuple[D.Page, D.Block]]] = {}
    for page, b in doc.blocks():
        if b.table is not None:
            before = runs.pop(b.table.continuation_of) if b.table.joined else []
            runs[b.table.table_key] = [*before, (page, b)]
    out = []
    for run in (r for r in runs.values() if len(r) > 1):
        (page, first), t, end = run[0], run[0][1].table, run[-1][1].table
        prim, keys = t.readings[t.primary], [b.table.table_key for _, b in run]
        parts = [c for c in chunks if c.kind in (K_TABLE, K_TABLE_ROW) and c.meta["table_key"] in keys]
        head = next(c for c in parts if c.kind == K_TABLE and c.meta["table_key"] == keys[0])
        quality = max((b.table.quality_class for _, b in run), key=JOINED_QUALITY.index)
        lines = ["Section: " + " > ".join(head.meta["heading_chain"])] if head.meta["heading_chain"] else []
        lines += [f"Table: {names[t.table_key]}",
                  "Location: one table over " + " and ".join(_page_ref(p) for p, _ in run) + f", tables {' + '.join(keys)}",
                  f"Quality: {quality}; joined from its parts, which are also stored one by one",
                  f"Joined: the same headings are printed on each page; {end.joined}",
                  f"Unit: {t.unit_raw or t.unit or 'not stated'}",
                  f"Columns: {prim.label_header or 'row label'} | " + " | ".join(_col_name(prim, i) for i in range(len(prim.columns))),
                  "Rows (joined):"]
        for p, b in run:
            r = b.table.readings[b.table.primary]
            lines.append(f"On {_page_ref(p)}:")
            lines += [f"{_named(x)}: " + " | ".join(_row_values(r, x) + _signs(x) + _colours_say(p, b, x, r)) for x in r.rows]
        checked = end.joined.startswith("total checked")
        out.append(_mk(ticket_id, part_id, part_sha, f"{first.block_id}:joined", kind=K_TABLE, text="\n".join(lines),
                       provenance=first.provenance, document_key=doc.document_key, page=page, bbox=first.bbox,
                       quality_class=quality, flags=[f"joined_over_pages: {end.joined}"],
                       meta=dict(head.meta, table_key="+".join(keys), selected=None, primary="joined", alternate=None,
                                 continuation_of=keys[0], joined_from=keys, alternate_differs=0,
                                 arithmetic={"joined": "PASS" if checked else "NOT_CHECKABLE"},
                                 n_rows=sum(len(b.table.readings[b.table.primary].rows) for _, b in run))))
        for c in parts:
            c.meta["joined_chunk_id"] = out[-1].chunk_id
    return out


def _section_of(page: D.Page, block: D.Block, chain: list[str], titles: set[str], chains: dict[str, list[str]]) -> list[str]:
    """The headings a chart stands under by its place on the page; chain: those in force where the page is read.
    That order is wrong beside a heading: charts in a row to the right of the headings are read after the last one. Where the
    chart's part of the page holds no text at all the page is laid out in rows, and the nearest heading above counts.
    chains: the headings in force after each heading of the document read so far (by block id)."""
    if not block.bbox or len(re.findall(r"[^\W_]{2,}", block.text)) < 3:       # an icon or a portrait may stand beside or above its heading
        return chain
    x0, y0, x1, y1 = block.bbox
    beside = lambda b: min(b.bbox[2], x1) > max(b.bbox[0], x0)
    figures = [b for b in page.blocks if b.kind == D.KIND_CHART and b.bbox]
    heads = [b for b in page.blocks if b.bbox and (b.kind == D.KIND_HEADING and b.label not in CAPTION_LABELS or b.block_id in titles)]

    def over_several(t: D.Block) -> bool:
        """A chart title with two charts side by side under it, before the next heading: the heading of that row."""
        end = min((h.bbox[1] for h in heads if h.bbox[1] >= t.bbox[3]), default=float("inf"))
        row = [f for f in figures if t.bbox[3] - 5 <= f.bbox[1] < end]
        return any(a.bbox[2] <= b.bbox[0] and min(a.bbox[3], b.bbox[3]) > max(a.bbox[1], b.bbox[1]) for a in row for b in row)
    rows = [b for b in page.blocks if b.bbox and b.kind == D.KIND_HEADING and b.label in ("chart_title", "figure_title")
            and not re.match(r"\W*(?:figure|fig|chart|graph|table)\b", b.text, re.I) and over_several(b)]
    above = [b for b in heads + rows if b.bbox[3] <= y0 + 5]
    mine = [b for b in above if beside(b)]
    if not mine and not any(beside(b) for b in page.blocks if b.bbox and b.kind in (D.KIND_HEADING, D.KIND_PARAGRAPH, D.KIND_TABLE)
                            and D.FLAG_RUNNING not in b.flags):
        mine = above
    if not mine:
        return chain
    near = max(mine, key=lambda b: b.bbox[3])
    if near in rows:
        before = max((b for b in heads if b.bbox[3] <= near.bbox[1]), key=lambda b: b.bbox[3], default=None)
        base = chains[before.block_id] if before is not None and before.block_id in chains else chain
        alike = before is not None and _line_height(near) >= 0.75 * _line_height(before)
        return (base[:-1] if alike else base) + [" ".join(near.text.split())]
    return chains[near.block_id] if near.block_id in chains else chain


def _heading_beside(page: D.Page, block: D.Block) -> str | None:
    """Block id of the heading a wordless picture, such as an icon, stands beside (adapters._attach_captions found it), or None."""
    if block.kind != D.KIND_CHART or block.text.strip() or not block.bbox or "caption_block" not in (block.chart or {}):
        return None
    h = next((b for b in page.blocks if b.block_id == block.chart["caption_block"] and b.kind == D.KIND_HEADING and b.bbox), None)
    return h.block_id if h and (h.bbox[0] >= block.bbox[2] or h.bbox[2] <= block.bbox[0]) else None


def _page_title(page: D.Page, block: D.Block, body: float) -> tuple[str, float] | None:
    """(text, size) of the title in large print at the top of a picture that fills most of the page: such a page starts a part
    of the document of its own, though the layout saw no heading on it. body: the size of the document's running text."""
    if not page.size or not block.bbox or not body or not block.chart or "ocr_lines" not in block.chart:
        return None
    x0, y0, x1, y1 = block.bbox
    if (x1 - x0) * (y1 - y0) < 0.6 * page.size[0] * page.size[1] or y0 > 0.2 * page.size[1] \
            or any(b.kind == D.KIND_HEADING and b.bbox and b.bbox[1] < y0 for b in page.blocks):
        return None
    top = min((l for l in block.chart["ocr_lines"] if re.search(r"[^\W\d_]{3}", l["text"])), key=lambda l: l["box"][1], default=None)
    if top is None:
        return None
    text, size = " ".join(top["text"].split()), top["box"][3] - top["box"][1]
    return (text, size) if size >= 1.5 * body and _names_a_part(text) and top["box"][1] <= y0 + 0.2 * (y1 - y0) else None


def _heading_above(page: D.Page, block: D.Block, chain: list[str]) -> list[str]:
    """The headings of a chart, the last one replaced by a short line printed right above it (or above the charts beside it)
    that the layout took for plain text; the headings it did find are placed by _section_of."""
    if not block.bbox:
        return chain
    x0, y0, x1, _ = block.bbox
    texts = [b for b in page.blocks if b.bbox and b.kind in (D.KIND_HEADING, D.KIND_PARAGRAPH) and D.FLAG_RUNNING not in b.flags
             and 6 * (b.bbox[2] - b.bbox[0]) > b.bbox[3] - b.bbox[1] and b.label not in ("chart_title", "figure_title")]
    if not any(b.bbox[2] <= x0 and b.bbox[1] < block.bbox[3] and b.bbox[3] > y0 for b in texts):
        x0 = 0                           # no column of text beside it: also what starts further left
    over = [b for b in texts if b.bbox[3] <= y0 + 5 and min(b.bbox[2], x1) > max(b.bbox[0], x0)]
    if not over:
        return chain
    near = max(over, key=lambda b: b.bbox[3])
    last = near.text.strip().split("\n")[-1].strip()
    if near.kind == D.KIND_HEADING or len(last.split()) > 8 or not last[:1].isupper() or last[-1:] in ".,;:?!" \
            or last in chain or re.search(r"\d\s*$", last):
        return chain
    return chain[:-1] + [last]


def _own_title(block: D.Block) -> str:
    """The title a chart prints in its own top line, over up to two lines; "" when it has none."""
    if not block.chart or "ocr_lines" not in block.chart or not block.bbox:
        return ""
    lines = sorted(block.chart["ocr_lines"], key=lambda l: l["box"][1])
    worded = lambda t: len(re.findall(r"[^\W\d_]{2,}", t)) > 1
    if len(lines) < 3 or not worded(lines[0]["text"]) or lines[0]["box"][3] > block.bbox[1] + 0.2 * (block.bbox[3] - block.bbox[1]):
        return ""
    a, b = lines[0]["box"], lines[1]["box"]
    high = a[3] - a[1]
    if abs(a[0] - block.bbox[0]) > 0.1 * (block.bbox[2] - block.bbox[0]) or b[1] < a[1] + 0.5 * high and worded(lines[1]["text"]):
        return ""                        # a name on an axis, or two names side by side
    more = abs(b[0] - a[0]) <= high and b[1] - a[3] <= 0.4 * high and worded(lines[1]["text"])
    return " ".join(lines[0]["text"].split() + (lines[1]["text"].split() if more else []))


def _figure_title(page: D.Page, block: D.Block) -> str:
    """The title of a figure: the one it prints itself, else the chart or figure title that is its caption; "" when it has none."""
    ch = block.chart or {}
    own = _own_title(block)
    if own:
        return own
    first = min(ch["ocr_lines"], key=lambda l: l["box"][1], default=None) if "ocr_lines" in ch else None
    if first is not None and re.match(r"(?:figure|fig\.?|chart|graph)\s*\d", first["text"], re.I):
        return " ".join(first["text"].split())
    label = next((b.label for b in page.blocks if "caption_block" in ch and b.block_id == ch["caption_block"]), "")
    return " ".join(ch["caption"].split()) if label in ("chart_title", "figure_title") and len(ch["caption"].split()) <= 20 else ""


def _stored_apart(page: D.Page, block: D.Block) -> bool:
    """True when what this figure says is stored in an entry of its own: read by its lines and colours, or as rings and labels."""
    if _read_by_lines(page, block):
        return True
    b = block.bbox
    if page.visual and b and "diagram" in page.visual and _shared(page.visual["diagram"]["bbox"], b) >= 0.5 * (b[2] - b[0]) * (b[3] - b[1]):
        return True
    return any(_shared(g["bbox"], block.bbox) > 0.5 * (g["bbox"][2] - g["bbox"][0]) * (g["bbox"][3] - g["bbox"][1])
               for g in (page.visual["named"] if page.visual and "named" in page.visual else []) if block.bbox)


def _no_data(page: D.Page, block: D.Block) -> str | None:
    """What a picture holds when it holds no data, so that nobody takes it for something missed; None when it may hold some."""
    lines = [ln.strip() for ln in block.text.split("\n") if re.search(r"[^\W_]", ln)]
    lines = [ln for ln in lines if ln != str(page.printed)]
    if not lines and block.chart and "text_apart" in block.chart:
        return "checked, no data: a picture behind the text of its page; that text is stored in entries of its own, what the picture shows is not described"
    if not lines and block.chart and "colours" in block.chart:
        return f"checked, no data: only coloured shapes ({', '.join(block.chart['colours'])}), no words, numbers or scale, and no key that gives a colour a meaning"
    if not lines:
        return "checked, no data: a picture with no words, numbers or scale in it"
    if len(lines) == 1 and block.label != "chart":
        return "checked, no data besides its text: a picture with one line of text on it"
    if any(re.search(r"\d", ln) for ln in lines):
        return None
    if block.label != "chart" and statistics.median(len(ln.split()) for ln in lines) >= 4:       # running text, not the names in a figure
        return "checked, no data besides its text: a picture with a text printed on it, no numbers or scale"
    return None


def chart_chunk(ticket_id, part_id, part_sha, doc, page, block, heading_chain=None) -> Chunk:
    """A chart region: its page, the section it sits in (heading chain), its
    nearby caption and the OCR words inside it, so a question about a figure
    can find it by caption, section or page."""
    ch = block.chart or {}
    nothing = _no_data(page, block)
    apart = "checked" in ch or _stored_apart(page, block)
    status = "its values are stored in a separate entry" if apart else nothing or D.CHART_NOT_READ
    if status != D.CHART_NOT_READ:
        ch = dict(ch, status=status, source_status=status)       # the extraction said "not yet read" before the page was checked
    hc = list(heading_chain or [])
    lines = ([("Section: " + " > ".join(hc))] if hc else []) + \
        [f"Chart or image on {_page_ref(page)}, region {ch['region'] if 'region' in ch else '?'}: {status}.",
             f"Layout class: {block.label}."]
    if "caption" in ch and ch["caption"]:
        lines.append(f"Nearby caption: {ch['caption']}")
    elif _figure_title(page, block):              # a question that names the figure is matched by this line (retrieve.named_figures)
        lines.append(f"Nearby caption: {_figure_title(page, block)} (printed in the figure)")
    else:
        lines.append("Nearby caption: none found")
    read = [l for l in ch["ocr_lines"] if re.search(r"[^\W_]", l["text"])] if "ocr_lines" in ch else []
    if len(read) == 1 and block.label == "image" and read[0]["score"] < 0.7:       # windows of a house read as "64300"
        lines.append(f"Read in the picture with low certainty, probably no text at all: {' '.join(block.text.split())}")
    elif block.text.strip() and not ("text_apart" in ch and block.text.strip() == str(page.printed)):
        lines.append(_OCR_LINE + " ".join(block.text.split()))
    return _mk(ticket_id, part_id, part_sha, f"{block.block_id}:chart", kind=K_CHART,
               text="\n".join(lines), provenance=block.provenance, document_key=doc.document_key,
               page=page, bbox=block.bbox, quality_class=None, flags=[] if apart else ["no_data"] if nothing else ["chart_not_read"],
               meta={"block_id": block.block_id, "chart": {k: v for k, v in ch.items() if k != "ocr_lines"},
                     "heading_chain": hc})


def _spans(cols: list[dict], picked: set[str]) -> str:
    """The picked columns in order, neighbours together: "2025 to 2028, 2031". A column an arrow leads to counts from its first year."""
    out, run = [], []
    for c in [*cols, None]:
        if c is not None and c["name"] in picked:
            run.append(c)
        elif run:
            a, z = run[0]["since"] if "since" in run[0] else run[0]["name"], run[-1]["name"]
            out.append(a if a == z else f"{a} to {z}")
            run = []
    return ", ".join(out)


def matrix_says(m: dict, row: dict) -> str | None:
    """What the coloured cells of one row say, blank columns included; None when not all columns are known."""
    if "columns" not in m:
        return None
    got = [(_spans(m["columns"], {c for c, t in row["cells"] if t == meaning}), meaning) for meaning in dict.fromkeys(t for _, t in row["cells"])]
    blank = _spans(m["columns"], {c["name"] for c in m["columns"]} - {c for c, _ in row["cells"]})
    return f"{m['over'] or 'Coloured columns'}: " + "; ".join(f"{cols} = {meaning}" for cols, meaning in got) + (
        f"; blank (no colour): {blank}" if blank else "; no blank columns")


def _matrix_row(page: D.Page, block: D.Block, row: D.Row, reading: D.Reading) -> dict | None:
    """The row of the page's colour reading that is this table row: the same names and the same printed values, once."""
    m = page.visual["colour_matrix"] if page.visual and "colour_matrix" in page.visual else None
    b = m["bbox"] if m and block.bbox else None
    if b is None or _shared(b, block.bbox) < 0.5 * (b[2] - b[0]) * (b[3] - b[1]):
        return None

    def same(r: D.Row) -> list[dict]:
        raws = [D.clean_text(c.raw) for c in r.cells if c.raw]
        return [x for x in m["rows"] if raws and [D.clean_text(t) for t in x["row"][-len(raws):]] == raws
                and _label_tokens(" ".join(x["row"][:-len(raws)])) == _label_tokens(r.label)]
    hits = same(row)
    return hits[0] if len(hits) == 1 and sum(same(r) == hits for r in reading.rows) == 1 else None


def _colours_say(page: D.Page, block: D.Block, row: D.Row, reading: D.Reading) -> list[str]:
    """What the coloured cells of this table row say, as one more part of its line; empty when it has none."""
    mr = _matrix_row(page, block, row, reading)
    says = matrix_says(page.visual["colour_matrix"], mr) if mr is not None else None
    return [says] if says else []


def _labelled(header: str | None, label: str) -> str:
    """'Berth: 12; Place: North quay' when the names of a row stand under as many headings as it has parts, else the label."""
    names, parts = [x.split(" / ") for x in (header or "", label)]
    return "; ".join(f"{n}: {p}" for n, p in zip(names, parts)) if len(names) == len(parts) > 1 else label


# extraction/visual_read.blocks() keeps a block chart only when every block prints its own name and amount and the areas fit
BLOCK_NOTE = ("each name and amount is printed inside its own block; the size of a block shows its amount, "
              "its colour only tells it from the others")
VISUAL_NOTE = "as printed; what belongs together is read from the colours, boxes and lines drawn on the page, no model"
_PERIOD = r"(?:19|20)\d\d(?:\s?[-/\u2013]\s?\d{2,4})?"
_AMOUNT = r"[£$€]?\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:%|bn|m|k))?"
_BRACKET_PERIOD = re.compile(rf"\(({_PERIOD})[\s:=]+({_AMOUNT})\)", re.I)


def two_periods(m: dict) -> list[str] | None:
    """The values of a figure that prints "7.0 (3.5)" everywhere and says once what stands in the brackets: "(2023-24 £30.2bn)".
    Each value then gets its own period, so that no bracket is taken for a minus. None when the figure does not say it once,
    or when a value has no bracket."""
    said = [x for x in (_BRACKET_PERIOD.fullmatch(t.strip()) for t in m["says"]) if x]
    if len(said) != 1 or m["unsure"] or len(m["items"]) < 4:
        return None
    before, whole = said[0].groups()
    split = [re.fullmatch(rf"({_AMOUNT})(?:; also printed there:)?\s*\((?:{re.escape(before)}[\s:=]+)?({_AMOUNT})\)", i["value"], re.I)
             for i in m["items"]]
    if not all(split):
        return None
    total = [i["name"] for i, x in zip(m["items"], split) if x.group(2) == whole]
    now = {p for p in re.findall(_PERIOD, total[0]) if p != before} if len(total) == 1 else set()
    now = f"{now.pop()} = " if len(now) == 1 else ""
    units = {u for t in m["says"] for u in re.findall(r"\((?:in\s)?([£$€]\s?(?:bn|m|k|'?000s?)|%)\)", t, re.I)}
    unit = f" ({units.pop()})" if len(units) == 1 else ""
    keys = list(dict.fromkeys(i["key"] for i in m["items"] if i["key"]))
    return [f"{i['name']}{' (' + i['key'] + ')' if i['key'] else ''}: {now}{x.group(1)}, {before} = {x.group(2)}"
            + unit * (not re.search(r"[£$€%]|bn$|m$", x.group(1))) for i, x in zip(m["items"], split)] + [
        f"By the colour key of the figure: {', '.join(keys)}."] * bool(keys) + [
        f"In this figure the number in brackets is the value of {before}, not a minus: it prints \"{said[0].group(0)}\"."]


def _shared(a, b) -> float:
    """Area two boxes have in common."""
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _read_by_lines(page: D.Page, block: D.Block) -> bool:
    """True when the visual reading of the page (timeline, block chart or named values) covers at least half of this figure region."""
    b = block.bbox
    return bool(page.visual and b) and any(
        k in page.visual and _shared(page.visual[k]["bbox"], b) >= 0.5 * (b[2] - b[0]) * (b[3] - b[1])
        for k in ("timeline", "blocks", "values", "colour_table") if k != "values" or ("values" in page.visual and (
            page.visual[k]["items"] or "loose" in page.visual[k] and page.visual[k]["loose"])))


def _parts(lines: list[str], limit: int = 2800) -> list[list[str]]:
    """Whole entries (a line, or the lines of one box) in groups of at most `limit` characters: the reranker reads 1024 tokens of a chunk."""
    out: list[list[str]] = [[]]
    for ln in lines:
        if out[-1] and sum(map(len, out[-1])) + len(ln) > limit:
            out.append([])
        out[-1].append(ln)
    return out


DIAGRAM_NOTE = ("The lines of one box stand together; the boxes with most links come first. "
                "A box with one link stands only in the line of the box it is linked to.")
# (link as read, the box is its second end, line, short name). completeness.stored_link reads these lines: one quoted box
# before the colon, the boxes linked to it after it, and no quotes in the notes
DIAGRAM_SAY = (("above", True, 'Directly above "{}": ', "above"), ("arrow", True, '"{}" is reached by an arrow from: ', "with an arrow to it"),
               ("beside", None, '"{}" is linked by a line, side by side, with: ', "side by side"),
               ("above", False, 'Directly below "{}": ', "below"), ("arrow", False, '"{}" leads by an arrow to: ', "with an arrow from it"))


def diagram_lines(d: dict, ref: str) -> list[str]:
    """An organisation chart or flow as text. The lines of a box are one entry and say how many other links it has, the
    boxes with most links come first: a reader who stops early still knows what is missing. Then what is not certain."""
    def names(pairs) -> str:
        return "; ".join(f'"{t}"' + (f" ({', '.join(how)})" if how else "") for t, how in pairs)
    boxes = dict.fromkeys(t for x in d["links"] for t in x[:2])
    around = {box: [(say, short, got) for kind, second, say, short in DIAGRAM_SAY if (got := [
        (x[0] if x[1] == box else x[1], x[3]) for x in d["links"]
        if x[2] == kind and box in (x[:2] if second is None else x[1:2] if second else x[:1])])] for box in boxes}
    total = {box: sum(len(got) for *_, got in by) for box, by in around.items()}
    out = []
    for box in sorted(boxes, key=lambda b: -total[b]):
        doubt = any(box in u["boxes"] for u in d["unclear"])
        if total[box] == 1 and not doubt and total[around[box][0][2][0][0]] > 1:
            continue                             # said in the longer line of the other box; a short line first would hide the rest
        lines = []
        for say, short, got in around[box]:
            ln = say.format(box) + names(got) + "."
            if len(got) > 1:
                ln += f" {len(got)} boxes in all."
            rest = [f"{len(g)} {s}" for _, s, g in around[box] if s != short]
            if rest:
                ln += f" This box also has links to {', '.join(rest)}, see the lines next to this one."
            if doubt:
                ln += " Another line at this box is unclear, see below."
            lines.append(ln)
        out.append("\n".join(lines))
    for u in d["unclear"]:
        out.append(f"Unclear on {ref}, {u['where']}: a line at {names((t, []) for t in u['boxes'])} {u['why']}; "
                   "not read as a link.")
    if d["no_link"]:
        out.append(f"No link shown (no line found at the box): {names((t, []) for t in d['no_link'])}.")
    first = f"The titled areas stand one below the other, from the top down: {names((t, []) for t in d['areas'])}.\n" if "down" in d and d["down"] else ""
    for t, boxes in d["areas"].items():
        out.append(f'{first}Under the title "{t}" stand: {names((x, []) for x in boxes)}.')
        first = ""                       # one entry with the first area, so the two are not stored apart
    for says, boxes in (d["colours"] if "colours" in d else {}).items():          # older runs do not have it
        out.append((f'Boxes in the colour that the key names "{says}": ' if says else "Boxes in no single colour of the key: ")
                   + names((x, []) for x in boxes) + ".")
    return out


def _as_printed(d: dict, page: D.Page) -> dict:
    """A diagram with its lists of boxes in the order in which its figure is read, and its titled areas from the top down.
    'down': no two titles stand side by side. A list with a name that is not found in the figure stays as it is."""
    b = max((b for b in page.blocks if b.chart and b.bbox and _shared(b.bbox, d["bbox"]) > 0), key=lambda b: _shared(b.bbox, d["bbox"]), default=None)
    if b is None or "ocr_lines" not in b.chart:
        return d
    texts = b.text.split("\n")

    def in_order(boxes: list[str], title: str | None = None) -> list[str]:
        at, start = {}, texts.index(title) if title in texts else 0       # a name may stand in an area further up as well
        for t in boxes:
            name = t.split(" (the box ")[0]
            at[t] = next((i for i in range(start, len(texts)) for n in range(1, len(name.split()) + 1) if " ".join(texts[i:i + n]) == name), None)
        return boxes if None in at.values() else sorted(boxes, key=lambda t: at[t])
    spots = {t: [l["box"] for l in b.chart["ocr_lines"] if l["text"] == t] for t in d["areas"]}
    areas, down = {t: in_order(x, t) for t, x in d["areas"].items()}, False
    if spots and all(len(s) == 1 for s in spots.values()):
        order = sorted(spots, key=lambda t: spots[t][0][1])
        areas = {t: areas[t] for t in order}
        down = len(order) > 1 and all(spots[a][0][3] <= spots[c][0][1] for a, c in zip(order, order[1:]))
    return {**d, "no_link": in_order(d["no_link"]), "areas": areas, "down": down}


def misread(lines: list[str], doc: D.Document, page: D.Page) -> list[tuple[str, str]]:
    """Words of a figure whose first sign OCR may have lost or misread (white letters at a box edge), each with the form
    read elsewhere. Only said, never replaced. The word must stand on no other page, and either lack the first letter of
    a word that other pages have at least twice before the same next word ("arbour Office", "Harbour Office"), or have
    a letter where the same word is printed with a currency sign. A sign before digits is not judged: A100 is no £100."""
    def split(t: str) -> list[str]:
        return [w for w in (x.strip("()[]{}\"'.,:;*|") for x in t.split()) if w]
    texts = [(p is page, split(b.text or " ".join(b.words))) for p, b in doc.blocks()]
    here = {w for same, t in texts if same for w in t}
    other = Counter(w for same, t in texts if not same for w in t)
    pairs = Counter(p for same, t in texts if not same for p in zip(t, t[1:]))
    out = {}
    for t in lines:
        ws = split(t)
        for w, after in zip(ws, ws[1:] + [""]):
            if w in other or len(w) < 3 or not w.isalpha():
                continue
            full = [a for a, b in pairs if b == after and a[1:] == w and a[0].isalpha() and pairs[a, b] >= 2] if w[0].islower() else []
            full += [c + w[1:] for c in "£$€" if c + w[1:] in other or c + w[1:] in here]
            if len(full) == 1:
                out[w] = full[0]
    return list(out.items())


_SHORT = re.compile(r"([^.;:()]{3,120})\(([A-Z][A-Za-z&]{0,7}[A-Z])s?\)")
_JOINING = {"of", "for", "and", "or", "the", "in", "on", "to", "&"}


def short_names(texts: list[str]) -> dict[str, str]:
    """Short name -> full name, where the document itself writes "Full Name (FN)" and the first letters fit. A short name
    given two different full names is left out: which one a figure means is not known."""
    quotes = ",'\"\u2018\u2019\u201c\u201d"
    found: dict[str, Counter] = {}

    def spelled(words: list[str], want: str, capitals: bool = False) -> str | None:
        """The last words whose first letters are the short name; capitals: none of them starts in lower case."""
        letters, every, n = "", "", 0                                  # every: the joining words counted too (SoFP)
        for i in range(len(words) - 1, -1, -1):
            w = words[i].strip(quotes)
            first = (w if len(w) > 1 and w.isupper() else "".join(x[0] for x in w.split("-") if x)).upper()
            every = first.replace("&", "") + every
            if w.lower() in _JOINING:
                continue
            letters, n = first + letters, n + 1
            if capitals and not w[:1].isupper():
                return None
            if n > 1 and want in (letters, every):
                return " ".join(words[i:]).strip(quotes)
            if len(letters) >= len(want):
                return None
        return None

    for t in texts:
        for before, short in _SHORT.findall(" ".join(t.split())):
            words, want = before.split(), short.upper().replace("&", "")
            full = spelled(words, want)
            if full is None and re.fullmatch(r"[a-z]{3,}", words[-1]) and words[-1] not in _JOINING:
                full = spelled(words[:-1], want, capitals=True)         # "Harbour Safety Survey report (HSS)"
                full = f"{full} {words[-1]}" if full else None
            if full:
                found.setdefault(short, Counter())[re.sub(r"['\u2019]s$", "", full)] += 1

    def same(a: str, b: str) -> bool:
        """Two spellings of one name: "Department Limit", "Departmental Limits", "Office of" and "Office for"."""
        x, y = ([w for w in t.lower().split() if w not in _JOINING] for t in (a, b))
        return len(x) == len(y) and all(p.startswith(q) or q.startswith(p) for p, q in zip(x, y))
    out = {}
    for short, fulls in found.items():
        full = fulls.most_common(1)[0][0]
        if all(same(full, f) for f in fulls):
            out[short] = full
    return out


def _explain_short_names(chunks: list[Chunk], names: dict[str, str]) -> None:
    """Figures and tables print short names only; each entry of one says what they stand for."""
    for c in chunks:
        if c.kind not in (K_CHART, K_FIGURE_TEXT, K_TABLE, K_TABLE_ROW):
            continue
        used = [k for k in names if re.search(rf"(?<![\w-]){re.escape(k)}(?![\w-])", c.text) and names[k].lower() not in c.text.lower()]
        if used:
            c.text += "\nShort names, written out elsewhere in this document: " + "; ".join(f"{k} = {names[k]}" for k in used)
            c.text_norm, c.text_sha256, c.text_search = D.clean_text(c.text), D.sha256_text(c.text), D.search_norm(c.text)


def _figure_part(page: D.Page, block: D.Block, raw: str, bbox) -> str:
    """The line that says which row of big values (G.kpi_rows) a piece of text belongs to, so that it can be read alone: its
    name, periods and values, the text that explains it and its source; "" for any other text."""
    words, sources = set(raw.split()), []
    for r in page.visual["kpis"] if page.visual and "kpis" in page.visual and bbox else []:
        explains, _, source = _around_figure(page, r)
        if block is explains:
            return f"Explains the measure: {r['label']}\n"
        if block is source:
            sources.append(r["label"])
        periods, values = ({w for pair in r["values"] for w in pair[k].split()} for k in (0, 1))
        if _shared(bbox, r["bbox"]) >= 0.9 * (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) and words <= periods | values | set(r["label"].split()):
            return f"Part of a figure ({G.KPI_NOTE}): {r['label']}" + (
                "" if words <= periods else ": " + ", ".join(f"{p} = {x}" for p, x in r["values"])) + "\n"
    return f"Printed below the figures: {'; '.join(sources)}\n" if sources else ""


def _around_figure(page: D.Page, row: dict) -> tuple[D.Block | None, list[D.Block], D.Block | None]:
    """What the page prints around a row of big values (G.kpi_rows), by position: the text that explains the measure, beside a
    title above the row that has its name; the texts at the right of the row that repeat one of its values; the source below."""
    x0, y0, x1, y1 = row["bbox"]
    texts = [b for b in page.blocks if b.bbox and b.kind in (D.KIND_HEADING, D.KIND_PARAGRAPH) and D.FLAG_RUNNING not in b.flags]
    level = lambda a, b: min(a[3], b[3]) - max(a[1], b[1]) >= 0.5 * min(a[3] - a[1], b[3] - b[1])
    name = _label_tokens(row["label"])
    title = max((b for b in texts if b.bbox[3] <= y0 and b.bbox[0] < x1 and b.bbox[2] > x0 and len(b.text.split()) <= 15
                 and len(name & _label_tokens(b.text)) >= 0.6 * len(name)), key=lambda b: b.bbox[3], default=None)
    says = [b for b in texts if b.bbox[0] >= title.bbox[2] and b.bbox[3] <= y0 and level(b.bbox, title.bbox) and len(b.text.split()) >= 8] if title else []
    if len(says) != 1 or y0 - max(title.bbox[3], says[0].bbox[3]) > 2 * _line_height(title):
        says = [None]
    values = [re.sub(r"^\W+", "", v) for _, v in row["values"]]
    beside = [b for b in texts if b.bbox[0] >= x1 and level(b.bbox, row["bbox"])
              and any(re.search(rf"(?<![\d.,]){re.escape(v)}", b.text) for v in values)]
    below = min((b for b in texts if b.bbox[1] >= y1 and (b.kind == D.KIND_HEADING or re.match(r"\s*sources?\s*:", b.text, re.I))),
                key=lambda b: b.bbox[1], default=None)
    return says[0], beside, below if below is not None and below.kind == D.KIND_PARAGRAPH else None


def _about_figure(page: D.Page, row: dict) -> list[str]:
    explains, beside, source = _around_figure(page, row)
    flat = lambda b: " ".join(b.text.split())
    return ([f"What it measures: {flat(explains)}"] if explains is not None else []) + [f"Printed beside it: {flat(b)}" for b in beside] + \
        ([flat(source)] if source is not None else [])


_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")


def month_years(labels: list[str], title: str) -> list[str]:
    """The year of each month of a time line whose title or heading names two years ("2031-32"), when the months run once over a new year;
    [] when the title and the order do not settle it."""
    spans = [(int(a), int(a[:2] + b) if len(b) == 2 else int(b)) for a, b in re.findall(r"(?<!\d)(\d{4})\s?[-\u2013/]\s?(\d{4}|\d{2})(?!\d)", title)]
    at = [next((i for i, m in enumerate(_MONTHS) if t.strip().lower() in (m, m[:3])), None) for t in labels]
    if len(spans) != 1 or spans[0][1] != spans[0][0] + 1 or None in at:
        return []
    turns = [i for i in range(1, len(at)) if at[i] <= at[i - 1]]
    if len(turns) != 1 or at[-1] >= at[0]:
        return []
    return [str(spans[0][i >= turns[0]]) for i in range(len(at))]


def timeline_parts(m: dict, title: str) -> tuple[list[list[str]], list[list[str]]]:
    """The lines of each label of a time line, then of each sign its events carry: every one says by itself what happened, when, and
    what its signs mean. Only an event of a label has ': ' behind that label (completeness reads those lines)."""
    flat = lambda t: t.replace(": ", " - ")
    years = month_years([t["label"] for t in m["labels"]], title)
    when = [f"{t['label']} {y}" for t, y in zip(m["labels"], years)] or [t["label"] for t in m["labels"]]
    key = f"key on page {m['sign_key']}" if "sign_key" in m else ""
    parts, by_sign = [], {}
    for t, w in zip(m["labels"], when):
        lines = [f"{t['label']} is {w}, by the heading and the order of the months."] * bool(years)
        if not t["events"]:
            lines.append(f"No event is shown for {w}.")
        for e, signs in zip(t["events"], t["signs"] if key else [[]] * len(t["events"])):
            lines.append(f"{t['label']}: {e}")
            known = [flat(s) for s in signs if s]
            if known:
                lines.append(f"The signs beside this event mean {'; '.join(known)} ({key}).")
            lines += ["A sign beside this event is not in the key."] * (None in signs) + ["No sign stands beside this event."] * bool(key and not signs)
            for s in known:
                by_sign.setdefault(s, []).append(f"{w} - {flat(e)}")
        parts.append(lines)
    total = sum(len(t["events"]) for t in m["labels"])
    return parts, [[f"Events with the sign {s} ({key}), {len(es)} of the {total} events."] + es for s, es in by_sign.items()]


def visual_chunks(ticket_id, part_id, part_sha, doc, page, on_page: list[Chunk]) -> list[Chunk]:
    """The meaning of colours, timeline lines, block charts and box-and-line diagrams as text. One chunk per row of a colour matrix.
    on_page: the page's other chunks. The chart chunk of the same region is named as the source, so the two are not taken
    for two sources that disagree, and a question naming the figure finds both."""
    v = page.visual or {}
    charts = [c for c in on_page if c.kind == K_CHART]
    ref = _page_ref(page)
    out = []

    def figure_name(src: Chunk | None, what: str) -> list[str]:
        """The title printed in or at the figure a reading was taken from."""
        block = next((b for b in page.blocks if src is not None and b.block_id == src.meta["block_id"]), None)
        title = _figure_title(page, block) if block is not None and what != "kpi" else ""
        # in a timeline a line with ': ' is an event of a label (completeness)
        return [] if not title else [f"This timeline has the title {title.replace(': ', ' - ')}"] if what.startswith("timeline") else [f"Figure: {title}"]

    def add(what: str, n: int, lines: list[str], bbox, **more):
        src = max((c for c in charts if c.bbox and _shared(c.bbox, bbox) > 0),
                  key=lambda c: _shared(c.bbox, bbox), default=None)
        around = src or max((c for c in on_page if c.kind == K_TABLE and c.bbox and _shared(c.bbox, bbox) > 0),
                            key=lambda c: _shared(c.bbox, bbox), default=None)
        hc, note = list(around.meta["heading_chain"]) if around is not None else [], VISUAL_NOTE
        lead = (["Section: " + " > ".join(hc)] if hc else []) + figure_name(src, what)
        if what == "kpi":                # the page's first heading may stand below the row: the section of the text in it counts
            inside = max((c for c in on_page if c.bbox and c.kind in (K_PARAGRAPH, K_CHART) and _shared(c.bbox, bbox) > 0),
                         key=lambda c: _shared(c.bbox, bbox) / ((c.bbox[2] - c.bbox[0]) * (c.bbox[3] - c.bbox[1])), default=None)
            hc, note = list(inside.meta["heading_chain"]) if inside is not None else [], G.KPI_NOTE
            lead = ["Section: " + " > ".join(hc)] if hc else []
        odd = misread(lines, doc, page)
        if odd:
            lines = lines + ["Possibly misread: " + "; ".join(f"'{w}' (elsewhere in this document: '{o}')" for w, o in odd)]
        if what == "blocks":
            note = BLOCK_NOTE
        # printed values with a sure name are no estimates
        sure = not odd and (what == "blocks" or what in ("values", "named")
                            and not any(x.startswith("Value without a sure name") for x in lines))
        out.append(_mk(ticket_id, part_id, part_sha, f"p{page.physical:04d}:visual:{what}{n}", kind=K_FIGURE_TEXT,
                       text="\n".join(lead + lines), provenance=D.PROV_OCR, document_key=doc.document_key, page=page,
                       bbox=[float(x) for x in bbox], quality_class=None,
                       flags=["geometry_grouped"] + ["approximate"] * (not sure) + ["possibly_misread"] * bool(odd),
                       meta={"label": "visual reading", "note": note, "mode": what,
                             "heading_chain": hc, **more,
                             **({"source_chunk_id": src.chunk_id} if src is not None else {})}))
    if "colour_matrix" in v:
        m = v["colour_matrix"]
        key = "Colour key: " + "; ".join(f"{k['colour']} = {k['meaning']}" for k in m["key"])
        for i, r in enumerate(m["rows"]):
            lines = [f"Coloured table row on {ref} ({VISUAL_NOTE}).", "Row: " + " | ".join(r["row"])]
            for b in page.blocks:
                rd = b.table.readings[b.table.primary] if b.table is not None else None
                x = next((x for x in rd.rows if _matrix_row(page, b, x, rd) is r), None) if rd else None
                if x is not None:
                    lines[0:0] = [f"Table: {b.table.title}"] if b.table.title else []
                    lines.append(f"{_labelled(rd.label_header, x.label)}; " + "; ".join(
                        f"{_col_name(rd, k)}: {_cell_text(c)}" for k, c in enumerate(x.cells)))
            says = matrix_says(m, r)
            if says:
                lines.append(says)
            for meaning in dict.fromkeys(t for _, t in r["cells"]):
                cols = [c for c, t in r["cells"] if t == meaning]
                lines.append(f"{meaning}: first {cols[0]}, last {cols[-1]}; coloured columns: " + ", ".join(cols))
            short = long_names(doc, "\n".join(lines + [key]))
            add("colour_matrix", i, lines + [key] + ["Short names: " + "; ".join(short)] * bool(short), m["bbox"])
    if "colour_table" in v:
        m = v["colour_table"]
        key = "Colour key: " + "; ".join(f"{k['colour']} = {k['meaning']}" for k in m["key"])
        extra = [f"Printed above several columns: {' | '.join(m['above'])}"] * bool(m["above"]) + [
            f"Printed above or beside the row names, for which rows is unclear: {' | '.join(m['loose'])}"] * bool(m["loose"])
        for i, r in enumerate(m["rows"]):
            add("colour_table", i, [f"Coloured table row on {ref} ({VISUAL_NOTE}).", "Row: " + " | ".join(r["row"])
                + " (unclear whether this is the whole name of the row)" * r["unclear"]] + [
                f"{c}: {t or 'no text read'} ({meaning})" for c, t, meaning in r["cells"]] + extra + [key], m["bbox"])
    if "timeline" in v:
        m = v["timeline"]                # an unclear line has no ': ', so completeness does not take it for an event of a label
        head = f"Timeline on {ref} ({VISUAL_NOTE})."
        block = max((b for b in page.blocks if b.kind == D.KIND_CHART and b.bbox and _shared(b.bbox, m["bbox"]) > 0),
                    key=lambda b: _shared(b.bbox, m["bbox"]), default=None)
        title = _figure_title(page, block) if block is not None else ""
        chain = next((c.meta["heading_chain"] for c in charts if block is not None and c.meta["block_id"] == block.block_id), [])
        parts, by_sign = timeline_parts(m, title or (chain[-1] if chain else ""))
        for i, lines in enumerate(parts):
            add("timeline", i, [head] + lines, m["bbox"])
        for i, lines in enumerate(by_sign):
            add("timeline_signs", i, [head] + lines, m["bbox"])
        if "unclear" in m and m["unclear"]:
            add("timeline", len(parts), [head] + [f'Unclear when "{e}" is, its line meets the time line {where}.' for e, where in m["unclear"]], m["bbox"])
    if "blocks" in v:
        add("blocks", 0, [f"Block chart on {ref} ({BLOCK_NOTE})."] + [
            f"{b['name']}: {b['value']} ({b['colour']} block)" for b in v["blocks"]["items"]], v["blocks"]["bbox"])
    for i, g in enumerate(v["label_areas"] if "label_areas" in v else []):
        add("label_areas", i, [f"Words of a picture on {ref}, by the coloured area they stand on ({VISUAL_NOTE})."] + [
            f"On the {a['colour']} area stand {len(a['labels'])}: " + "; ".join(f'"{t}"' for t in a["labels"]) + "." for a in g["areas"]], g["bbox"])
    if "diagram" in v:
        for i, part in enumerate(_parts(diagram_lines(_as_printed(v["diagram"], page), ref))):
            short = long_names(doc, "\n".join(part))
            add("diagram", i, [f"Boxes and lines on {ref} ({VISUAL_NOTE}).", DIAGRAM_NOTE] + part
                + ["Short names: " + "; ".join(short)] * bool(short), v["diagram"]["bbox"])
    for i, g in enumerate(v["named"] if "named" in v else []):
        add("named", i, [f"Values of a figure on {ref} ({VISUAL_NOTE}; {g['how']})."] + [
            f"{n['name']}: {n['value']}" + f" (printed above it: {n['above']})" * bool(n["above"]) for n in g["items"]], g["bbox"])
    if "values" in v:
        m = v["values"]
        says = "; the figure says: " + " | ".join(f'"{t}"' for t in m["says"]) if m["says"] else ""
        given = {x for r in v["kpis"] for _, x in r["values"]} if "kpis" in v else set()
        lines = [f"{i['name']}{' (' + i['key'] + ', by the colour key)' if i['key'] else ''}: {i['value']} ({i['how']}{says})"
                 for i in m["items"]] + [f"Value without a sure name, {where}: {x}{says}" for x, where in m["unsure"] if x not in given] + [
                 f"Words whose value is not certain, {where}: {t}" for t, where in (m["loose"] if "loose" in m else [])]
        dated = two_periods(m)
        lines = dated or lines
        if given and not m["items"] and all(x in given for x, _ in m["unsure"]):
            lines = []                   # every value has its name in the rows below: no word here waits for one
        # "7.0 (3.5)" beside a total printed as "(2030 £30bn)": the bracket holds the value of that period
        periods = {x[1]: t for t in m["says"] for x in [re.fullmatch(r"\(((?:19|20)\d\d(?:\s?[-/\u2013]\s?\d{2,4})?)\s[^()]*\d[^()]*\)", t.strip())] if x}
        paired = any(re.fullmatch(r"[^()]*\d[^()]*\([^()]*\d[^()]*\)", x["value"].strip()) for x in m["items"])
        note = [f'A value in brackets behind another one is that of {p}, not a minus: the figure prints its total as "{t}".'
                for p, t in periods.items()] if len(periods) == 1 and paired else []
        for i, part in enumerate(_parts(lines) if lines else []):
            about = [f"Values of a figure on {ref} ({VISUAL_NOTE})."]
            add("values", i, part + about if dated else about + note + part, m["bbox"])        # values first: search finds them better
    for i, r in enumerate(v["kpis"] if "kpis" in v else []):
        lines = [f"Values under their periods on {ref} ({G.KPI_NOTE}).",
                 f"{r['label']}: " + ", ".join(f"{p} = {x}" for p, x in r["values"])]
        for s in dict.fromkeys(s for b in page.blocks if b.kind == D.KIND_PARAGRAPH
                               for s in G.other_figures(r, split_sentences(" ".join(b.text.split())))):
            lines.append(f"Note: a sentence on the same page gives a different figure: \"{s}\"")
        add("kpi", i, lines + _about_figure(page, r), r["bbox"], measure=r["label"])
    return out


CHART_NOTE = ("names and numbers found on the page; which number belongs to which name was read by a local model and "
              "held against positions and colours")
MEASURED_NOTE = ("approximate, not exact, because no number is printed at the bars or lines: "
                 "each value is read from where its bar or line stands against the scale of the chart")


def chart_values_chunk(ticket_id, part_id, part_sha, doc, page, block, chart: Chunk, heading_chain=None) -> Chunk | None:
    """The values of a chart whose reading the page confirms, one line per period or group."""
    m = block.chart["checked"] if block.chart and "checked" in block.chart else None
    if m is None:
        return None
    own = {D.search_norm(t) for t in m["series"] + [r["name"] for r in m["rows"]]}
    head = [l["text"] for l in block.chart["ocr_lines"][:3] if len(re.findall(r"[^\W\d_]{2,}", l["text"])) > 1 and D.search_norm(l["text"]) not in own]
    near = block.chart["caption"] or ""
    label = next((b.label for b in page.blocks if "caption_block" in block.chart and b.block_id == block.chart["caption_block"]), "")
    own_title = _own_title(block)
    if own_title and D.search_norm(own_title) in own:
        own_title = ""
    title = near if near and len(near.split()) <= 20 and (not own_title or label in ("chart_title", "figure_title")) else own_title or (head[0] if head else "")
    several = len(m["series"]) > 1
    lines = [f"Chart values on {_page_ref(page)} ({MEASURED_NOTE if m['how'] == 'measured' else CHART_NOTE}).",
             f"Chart: {' '.join(title.split()) or 'no title read'}"]
    # the one name printed up the side of the chart says what its scale counts: "Income (£1m)"
    side = [l["text"] for l in block.chart["ocr_lines"] if l["box"][3] - l["box"][1] > 1.5 * (l["box"][2] - l["box"][0])
            and re.search(r"[^\W\d_]{3}", l["text"]) and D.search_norm(l["text"]) not in own]
    if len(side) == 1 and m["axis"] == "x":
        lines.append(f"The values are: {side[0]}")
    for r in m["rows"]:
        # one name that the colours do not confirm is settled by the others; two are not
        open_ = [s for s, v in zip(m["series"], r["values"]) if v is not None and not v["sure"]]
        said = lambda v: re.sub("^about ", "approximately ", v["text"]) if v["how"] == "measured" else v["text"]
        got = [f"{s} = {said(v)}" if several else said(v) for s, v in zip(m["series"], r["values"]) if v is not None and v["how"] != "not found"]
        gone = [s for s, v in zip(m["series"], r["values"]) if v is not None and v["how"] == "not found"]
        ln = f"{r['name']}: " + ("; ".join(got) or "no value read")
        if r["beside"]:
            ln += f" (also printed there: {', '.join(r['beside'])})"
        if gone:
            ln += f" (a value of {', '.join(gone)} could not be found on the page)"
        if several and len(open_) > 1:
            ln += f" (not certain which of these is which: {', '.join(open_)})"
        lines.append(ln)
    if m["left_over"]:
        lines.append("Numbers in the figure that belong to none of these: " + ", ".join(m["left_over"]))
    hc = list(heading_chain or [])
    return _mk(ticket_id, part_id, part_sha, f"{block.block_id}:chart_values", kind=K_FIGURE_TEXT,
               text="\n".join(([("Section: " + " > ".join(hc))] if hc else []) + lines), provenance=block.provenance,
               document_key=doc.document_key, page=page, bbox=block.bbox, quality_class=None,
               flags=["approximate"], meta={"label": "chart values", "note": CHART_NOTE, "mode": "chart",
                                            "heading_chain": hc, "source_chunk_id": chart.chunk_id})


def figure_text_chunk(ticket_id, part_id, part_sha, doc, page, block, chart: Chunk,
                      heading_chain=None) -> Chunk | None:
    """B1: an ADDITIONAL chunk for a figure region whose OCR lines (with
    boxes) are known: the lines grouped by geometry (figure_geometry). The
    chart chunk is not changed. None when nothing pairs."""
    ch = block.chart or {}
    if "ocr_lines" not in ch or not ch["ocr_lines"]:
        return None
    if "checked" in ch or _read_by_lines(page, block):
        return None                      # the drawn lines and colours say it; nearest-text pairing would contradict them
    res = G.group_lines(ch["ocr_lines"], block.bbox)
    text = G.render(res, _page_ref(page), ch["region"] if "region" in ch else "?")
    if text is None:
        return None
    hc = list(heading_chain or [])
    if hc:
        text = "Section: " + " > ".join(hc) + "\n" + text
    return _mk(ticket_id, part_id, part_sha, f"{block.block_id}:figure_text", kind=K_FIGURE_TEXT,
               text=text, provenance=block.provenance, document_key=doc.document_key, page=page,
               bbox=block.bbox, quality_class=None, flags=["geometry_grouped", "approximate"],
               meta={"block_id": block.block_id, "label": G.LABEL, "note": G.NOTE, "mode": res["mode"],
                     "source_chunk_id": chart.chunk_id, "heading_chain": hc,
                     "groups": [{"key": g["key"], "label": g["label"]} for g in res["groups"]],
                     "unpaired": res["unpaired"], "axis_ticks": res["axis_ticks"]})


_SENT_RE = re.compile(r"(?<=[.!?;:])\s+(?=[\"'(\[]?[A-Z0-9£$€])"
                      # a list item starts a new unit too (B3/C1: long lists can be split)
                      r"|\s+(?=[\u2022\u25cf\u25aa\u25e6\u2023\u2219\u25a0\u27a2\u25ba]\s?\S)")


def split_sentences(text: str) -> list[str]:
    parts = [s.strip() for s in _SENT_RE.split(text) if s.strip()]
    return parts or [text]


def semantic_split(sentences: list[str], counts: list[int], vecs: np.ndarray,
                   limit: int) -> list[list[int]]:
    """Recursively cut at the neighbouring-sentence pair with the lowest
    cosine similarity until every piece is within the limit (or is a
    single sentence)."""
    sims = [float(np.dot(vecs[i], vecs[i + 1])) for i in range(len(sentences) - 1)]

    def rec(lo: int, hi: int) -> list[list[int]]:
        if sum(counts[lo:hi]) <= limit or hi - lo <= 1:
            return [list(range(lo, hi))]
        cut = min(range(lo, hi - 1), key=lambda i: (sims[i], i))
        return rec(lo, cut + 1) + rec(cut + 1, hi)

    return rec(0, len(sentences))


# no sentence ends with one of these; "...; and" ends an item of a list, not a line cut by the layout
_UNFINISHED_RE = re.compile(r"(?:,|(?<![;:])\s(?:&|and|or|the|an?|of|to|in|for|by|with|from|at|on|as))$")


def continues(prev: str, nxt: str) -> bool:
    """The next block carries on the previous one's sentence: the previous
    text ends without closing punctuation and the next starts in lower case,
    or (a name or a number comes next) the previous text cannot end there: a
    bracket is still open and the next text closes it, or its last word or
    comma asks for more."""
    a, b = prev.rstrip(), nxt.lstrip()
    if not a or not b or _LIST_MARK.match(b):
        return False
    if a[-1] not in ".!?:;\"'\u201d)]" and b[0].islower():
        return True
    is_open = a.rfind("(") > a.rfind(")") and 0 <= b.find(")") < (b.find("(") if "(" in b else len(b))
    return b[0].isalnum() | (b[0] in "£$€") and (is_open and a[-1] not in ".!?" or bool(_UNFINISHED_RE.search(a)))


def _line_height(b: D.Block) -> float:
    text = re.sub(r"^\W*[\d.]+\W*\n", "", b.text)          # the number of a heading stands beside it, not above
    return (b.bbox[3] - b.bbox[1]) / (text.count("\n") + 1) if b.bbox else 0.0


def _names_a_part(text: str) -> bool:
    """A title in form, not a sentence or the end of one that a layout model took for a title."""
    return bool(re.match(r"[A-Z0-9(]", text)) and text[-1] not in ".:;,-" and len(text.split()) <= 15


def page_titles(doc: D.Document) -> set[str]:
    """Block ids of page-top titles the layout marked as a page header but
    whose text appears on no other page (a statement or section title, not a
    running header): they are section headings, not page furniture. A header
    that another page repeats, nearly (OCR noise) or as its start ("...
    (continued)"), stays furniture, unless it is printed larger than the text of
    its page: the title of a statement that goes on over the next page."""
    cand = [(page.physical, D.repetition_key(b.text), b) for page, b in doc.blocks()
            if b.label == "header" and D.FLAG_RUNNING not in b.flags
            and sum(1 for ch in b.text if ch.isalpha()) >= 3]

    def repeats(p, k) -> bool:
        return any(p2 != p and (k.startswith(k2) or k2.startswith(k)
                                or difflib.SequenceMatcher(None, k, k2).ratio() >= 0.9)
                   for p2, k2, _ in cand)
    body = {page.physical: [_line_height(b) for b in page.blocks if b.kind == D.KIND_PARAGRAPH and b.label == "text" and b.bbox]
            for page in doc.pages}

    def large(p, b) -> bool:
        return bool(b.bbox and body[p]) and _line_height(b) >= 1.3 * statistics.median(body[p])
    return {b.block_id for p, k, b in cand if not repeats(p, k) or large(p, b)}


# Letters that reach above or below the line change the measured size of one print size by up to about 1.3
LARGER_HEADING = 1.33


_OCR_LINE = "OCR text found inside the region (not interpreted, layout order not guaranteed): "


def _reword(c: Chunk, text: str) -> None:
    """Another text for a chunk that is not stored yet, with all that is made from it."""
    c.text, c.text_norm, c.text_sha256, c.text_search = text, D.clean_text(text), D.sha256_text(text), D.search_norm(text)


def shorten_read_figures(chunks: list[Chunk]) -> None:
    """The picture copy of a figure whose values are stored in an entry of their own keeps only the words that entry does not
    have. The same words in no order pushed the readable entry out of the search results."""
    entries: dict[str, str] = {}
    for c in chunks:
        if c.kind == K_FIGURE_TEXT and "source_chunk_id" in c.meta:
            k = c.meta["source_chunk_id"]
            entries[k] = (entries[k] if k in entries else "") + "\n" + c.text
    words = lambda t: [w for w in (x.strip("()[]{}\"'.,:;*|") for x in t.split()) if re.search(r"\w", w)]
    for c in chunks:
        if c.kind != K_CHART or c.quality_flags or c.chunk_id not in entries or _OCR_LINE not in c.text:
            continue
        head, read = c.text.split(_OCR_LINE, 1)
        have = {w.lower() for w in words(entries[c.chunk_id] + "\n" + head)}
        left = [w for w in words(read) if w.lower() not in have]
        _reword(c, head + ("Other words in the picture, in no order: " + " ".join(left) if left else "That entry has all its words."))


_NEXT_PAGE = re.compile(r"\b(tables?|figures?|charts?|graphs?)\b[^.]*\b(?:on the (?:following|next) pages?|overleaf)\b", re.I)
_BY_NUMBER = re.compile(r"(figures?|tables?|charts?)\s+(\d+(?:\s*(?:,|&|and)\s*\d+)*)\s+(?:below\s+|overleaf\s+)?"
                        r"(?:shows?|sets?\sout|gives?|presents?|illustrates?|summarises?|provides?)\b", re.I)
_TITLE_LINE = re.compile(r"^(?:Figure|Chart|Table): (.+)$", re.M)


def say_what_it_is_for(doc: D.Document, chunks: list[Chunk]) -> None:
    """The sentence that tells what a table or figure is for, when it is printed apart from it: "The table on the following page
    gives ..." goes to the first table (or figure) of the next page, "Figures 2 & 3 show ..." to the figures of that number
    on the same page or the ones beside it."""
    whole = [c for c in chunks if c.kind == K_TABLE or c.kind == K_FIGURE_TEXT and c.meta["mode"] in ("values", "named", "chart")]
    by_page: dict[int, list[Chunk]] = {}
    for c in whole:
        by_page.setdefault(c.page_physical, []).append(c)
    for page, b in doc.blocks():
        if b.kind != D.KIND_PARAGRAPH or D.FLAG_RUNNING in b.flags:
            continue
        for said in split_sentences(" ".join(b.text.split())):
            targets = []
            if m := _BY_NUMBER.match(said):
                name, numbers = m.group(1).lower().rstrip("s"), set(re.findall(r"\d+", m.group(2)))
                for c in (c for p in (page.physical - 1, page.physical, page.physical + 1) if p in by_page for c in by_page[p]):
                    title = _TITLE_LINE.search(c.text)
                    n = re.match(rf"{name}\s*(\d+)\b", title.group(1), re.I) if title else None
                    if n and n.group(1) in numbers:
                        targets.append(c)
            elif (m := _NEXT_PAGE.search(said)) and page.physical + 1 in by_page:
                kind = K_TABLE if m.group(1).lower().startswith("table") else K_FIGURE_TEXT
                targets = [c for c in by_page[page.physical + 1] if c.kind == kind][:1]
            for c in targets:
                if said in " ".join(c.text.split()):
                    continue             # the name of the table is that sentence already
                _reword(c, c.text + f"\nWhat the text on {_page_ref(page)} says about it: \"{said}\"")


def document_chunks(ticket_id: str, part_id: str, part_sha: str, doc: D.Document, embedder,
                    *, token_limit: int = DEFAULT_PROSE_TOKEN_LIMIT) -> tuple[list[Chunk], dict]:
    """Chunks for one document, plus a report of blocks not chunked and why."""
    names, goes_on = table_names(doc)
    chunks: list[Chunk] = []
    skipped: list[dict] = []
    doc_heading: str | None = None
    section: str | None = None
    doc_height = 0.0                     # printed size of doc_heading
    section_height, last_title = 0.0, ""
    part: tuple[str, float, int] | None = None      # the larger heading on the same page that section stands under: text, size, page
    section_page = 0                     # 0 also for a heading over several lines: the space between them blurs its size
    pending_heading: tuple[D.Page, D.Block] | None = None
    chains: dict[str, list[str]] = {}    # the headings in force after each heading
    sizes = [_line_height(b) for _, b in doc.blocks() if b.kind == D.KIND_PARAGRAPH and b.label == "text" and b.bbox]
    body_size = statistics.median(sizes) if sizes else 0.0

    opened: tuple[str | None, str] | None = None    # the title of the last page that opens a part of the report, and doc_heading there

    def tops() -> list[str]:
        return [h for h in ([doc_heading] if not opened else [doc_heading, opened[1]] if doc_heading == opened[0] else [opened[1], doc_heading]) if h]

    def chain() -> list[str]:
        return list(dict.fromkeys(h for h in (*tops(), part[0] if part and section else None, section) if h))

    def flush_heading():
        nonlocal pending_heading
        if pending_heading is not None:
            pg, hb = pending_heading
            chunks.append(_mk(ticket_id, part_id, part_sha, f"{hb.block_id}:heading", kind=K_HEADING,
                              text=hb.text, provenance=hb.provenance, document_key=doc.document_key,
                              page=pg, bbox=hb.bbox, flags=hb.flags,
                              meta={"block_id": hb.block_id, "label": hb.label,
                                    "heading_chain": chain()}))
            pending_heading = None

    # B3: page furniture (layout header / footer / page number regions) is
    # not chunk text and not a heading; it is kept as metadata of the page's
    # chunks. Running headers/footers stay skipped as before.
    items: list[tuple[D.Page, D.Block]] = []
    furniture: dict[int, list[dict]] = {}
    titles = page_titles(doc)
    for page, b in doc.blocks():
        if b.label in D.FURNITURE_LABELS and b.block_id not in titles:
            furniture.setdefault(page.physical, []).append(
                {"block_id": b.block_id, "label": b.label, "text": b.text})
            skipped.append({"block_id": b.block_id, "page": page.physical,
                            "reason": f"page furniture (layout label {b.label})", "text": b.text[:80]})
            continue
        items.append((page, b))

    # an icon is read before the heading beside it: it goes right after, into the section it belongs to
    for icon, h in [(it, h) for it in items if (h := _heading_beside(*it))]:
        at = next((k for k, (_, b) in enumerate(items) if b.block_id == h), -1)
        if at > items.index(icon):
            items.remove(icon)
            items.insert(at, icon)

    def list_tail(i: int, page: D.Page, b: D.Block) -> int:
        """B3: a paragraph that introduces a list (ends with ':') or is itself
        a list item keeps the list items that follow it on the same page. Bullets are often drawings that no reader
        gives as text: after a ':' the paragraphs below that all start at the same place, a little further right, count too."""
        last = b.text.strip().splitlines()[-1] if b.text.strip() else ""
        if not (last.rstrip().endswith(":") or _LIST_MARK.match(last)):
            return i
        j = i + 1
        while j < len(items) and items[j][0].physical == page.physical \
                and items[j][1].kind == D.KIND_PARAGRAPH and _LIST_MARK.match(items[j][1].text):
            j += 1
        if j == i + 1 and last.rstrip().endswith(":") and b.bbox and page.size:
            def indented(o: D.Block) -> bool:
                return bool(o.bbox) and 0.015 * page.size[0] <= o.bbox[0] - b.bbox[0] <= 0.08 * page.size[0] and o.bbox[1] >= b.bbox[3] - 5
            while j < len(items) and items[j][0].physical == page.physical and items[j][1].kind == D.KIND_PARAGRAPH \
                    and indented(items[j][1]) and (j == i + 1 or abs(items[j][1].bbox[0] - items[i + 1][1].bbox[0]) <= 0.005 * page.size[0]
                                                   and items[j][1].bbox[1] >= items[j - 1][1].bbox[3] - 5):
                j += 1
        return j - 1

    i = 0
    while i < len(items):
        page, b = items[i]
        i += 1
        if b.kind == D.KIND_HEADING or b.block_id in titles:
            one_line = " ".join(b.text.split())
            if b.label in CAPTION_LABELS:
                chunks.append(_mk(ticket_id, part_id, part_sha, f"{b.block_id}:caption",
                                  kind=K_HEADING, text=b.text, provenance=b.provenance,
                                  document_key=doc.document_key, page=page, bbox=b.bbox,
                                  flags=b.flags, meta={"block_id": b.block_id, "label": b.label,
                                                       "heading_chain": chain()}))
                # printed as large as the heading it would stand under, or that heading was the last word of the title before
                # ("... Group", now "... Core"): that section is over
                if section and b.label == "table_title" and _names_a_part(one_line) and (
                        _line_height(b) >= 0.9 * section_height > 0 or last_title.endswith(" " + section) and not one_line.endswith(" " + section)):
                    flush_heading()
                    section, section_height, section_page, part = one_line, _line_height(b), page.physical, None
                last_title = one_line if b.label == "table_title" else last_title
                continue
            flush_heading()
            if b.label == D.PART_TITLE:
                if opened and doc_heading != opened[0]:
                    doc_heading = None       # a title from inside the part that ends here
                opened, section, section_height, section_page, part = (doc_heading, one_line), None, 0.0, 0, None
            elif b.label in DOC_HEADING_LABELS:
                doc_heading, section, doc_height, part = one_line, None, _line_height(b), None
            else:
                # printed as large as the heading it would stand under: a part of its own, not a section of that one. The
                # title at the top of a page may be a little smaller; a cover title is far larger and stays.
                if _line_height(b) >= (0.8 if b.block_id in titles else 1.0) * doc_height > 0:
                    doc_heading = None
                size = _line_height(b)
                if section and size and section_page == page.physical and section_height >= LARGER_HEADING * size:
                    part = (section, section_height, page.physical)
                elif part and not (part[2] == page.physical and part[1] >= LARGER_HEADING * size > 0 and section_height <= 1.15 * size):
                    part = None          # smaller than the heading before it: it may stand under that one, so no parent is named
                section, section_height, section_page = one_line, size, 0 if "\n" in b.text.strip() else page.physical
            pending_heading = (page, b)
            chains[b.block_id] = chain()
            continue
        if b.kind == D.KIND_PARAGRAPH:
            if pending_heading is not None and pending_heading[0].physical != page.physical:
                flush_heading()          # a heading keeps a chunk on its own page
            pending_heading = None
            hc = chain()
            prefix = ("Section: " + " > ".join(hc) + "\n") if hc else ""
            end = list_tail(i - 1, page, b)
            group = [b] + [items[k][1] for k in range(i, end + 1)]
            i = end + 1
            n_list = len(group)
            # a sentence cut by a layout box (column or box break) goes on in
            # the next paragraph block of the page: join it
            while i < len(items) and items[i][0].physical == page.physical \
                    and items[i][1].kind == D.KIND_PARAGRAPH and continues(group[-1].text, items[i][1].text):
                group.append(items[i][1])
                i += 1
            raw = "\n".join(x.text for x in group)
            meta = {"block_id": b.block_id, "label": b.label, "heading_chain": hc,
                    "raw_text": raw, "split": None}
            flags = list(b.flags)
            bbox = b.bbox
            if len(group) > 1:
                if n_list > 1:
                    meta["list_blocks"] = [x.block_id for x in group[:n_list]]
                if len(group) > n_list:
                    meta["continuation_blocks"] = [x.block_id for x in group[n_list:]]
                flags = sorted({f for x in group for f in x.flags}
                               | ({"list_joined"} if n_list > 1 else set())
                               | ({"continuation_joined"} if len(group) > n_list else set()))
                boxes = [x.bbox for x in group if x.bbox]
                bbox = [min(x[0] for x in boxes), min(x[1] for x in boxes),
                        max(x[2] for x in boxes), max(x[3] for x in boxes)] if boxes else None
            chunks.append(_mk(ticket_id, part_id, part_sha,
                              f"{b.block_id}:" + ("list" if n_list > 1 else "para"), kind=K_PARAGRAPH,
                              text=prefix + _figure_part(page, b, raw, bbox) + raw, provenance=b.provenance, document_key=doc.document_key,
                              page=page, bbox=bbox, flags=flags, meta=meta))
            continue
        if b.kind == D.KIND_TABLE:
            chunks.extend(table_chunks(ticket_id, part_id, part_sha, doc, page, b, chain(), names[b.table.table_key],
                                       goes_on[b.table.table_key] if b.table.table_key in goes_on else None))
            continue
        if b.kind == D.KIND_CHART:
            opening = _page_title(page, b, body_size)
            if opening is not None:
                flush_heading()
                section, section_height, section_page, part = *opening, 0, None
                if section_height >= doc_height > 0:
                    doc_heading = None
            beside = _heading_beside(page, b)
            if D.only_a_picture(page) is b:
                # a page with no words names no section, so the last one read before it is not taken for its own
                above = tops()[:1] if opened and doc_heading != opened[0] else tops()
            else:
                above = chains[beside] if beside in chains else _heading_above(page, b, _section_of(page, b, chain(), titles, chains))
            cc = chart_chunk(ticket_id, part_id, part_sha, doc, page, b, above)
            chunks.append(cc)
            fc = chart_values_chunk(ticket_id, part_id, part_sha, doc, page, b, cc, above)
            if fc is not None:
                chunks.append(fc)
            fc = figure_text_chunk(ticket_id, part_id, part_sha, doc, page, b, cc, above)
            if fc is not None:
                chunks.append(fc)
            continue
        # other
        if D.FLAG_RUNNING in b.flags:
            skipped.append({"block_id": b.block_id, "page": page.physical,
                            "reason": D.FLAG_RUNNING, "text": b.text[:80]})
            continue
        chunks.append(_mk(ticket_id, part_id, part_sha, f"{b.block_id}:other", kind=K_OTHER,
                          text=b.text, provenance=b.provenance, document_key=doc.document_key,
                          page=page, bbox=b.bbox, flags=b.flags,
                          meta={"block_id": b.block_id, "label": b.label}))
    flush_heading()
    chunks.extend(joined_chunks(ticket_id, part_id, part_sha, doc, chunks, names))
    for page in doc.pages:
        chunks.extend(visual_chunks(ticket_id, part_id, part_sha, doc, page, [
            c for c in chunks if c.page_physical == page.physical]))
    shorten_read_figures(chunks)
    say_what_it_is_for(doc, chunks)
    # last, so that a sentence added above has its short names spelled out as well
    _explain_short_names(chunks, short_names([b.text for _, b in doc.blocks() if b.text]))
    for c in chunks:
        if c.page_physical in furniture:
            c.meta["page_furniture"] = furniture[c.page_physical]

    # token counts, and semantic splits of over-long paragraphs
    counts = embedder.count_tokens([c.text_norm for c in chunks])
    out: list[Chunk] = []
    n_split = 0
    for c, n in zip(chunks, counts):
        c.token_count = int(n)
        if c.kind != K_PARAGRAPH or n <= token_limit:
            out.append(c)
            continue
        raw = c.meta["raw_text"]
        sents = split_sentences(" ".join(raw.split()))
        if len(sents) <= 1:
            c.quality_flags.append("over_token_limit_single_sentence")
            out.append(c)
            continue
        sc = embedder.count_tokens(sents)
        vecs = embedder.embed(sents)
        groups = semantic_split(sents, sc, vecs, token_limit)
        hc = c.meta["heading_chain"]
        prefix = ("Section: " + " > ".join(hc) + "\n") if hc else ""
        # a split list keeps its intro line with every piece (B3)
        first_line = raw.strip().split("\n")[0].strip()
        intro = first_line if "list_blocks" in c.meta and first_line.endswith(":") else None
        for gi, g in enumerate(groups):
            piece = " ".join(sents[i] for i in g)
            lead = f"List: {intro}\n" if intro is not None and g[0] > 0 else ""
            pc = _mk(ticket_id, part_id, part_sha, f"{c.meta['local_key']}:s{gi}", kind=K_PARAGRAPH,
                     text=prefix + lead + piece, provenance=c.provenance, document_key=c.document_key,
                     page=None, bbox=c.bbox, flags=c.quality_flags + ["semantic_split"],
                     meta=dict(c.meta, raw_text=piece,
                               split={"of": c.chunk_id, "piece": gi, "pieces": len(groups),
                                      "sentences": [g[0], g[-1]]}))
            pc.page_physical, pc.page_printed = c.page_physical, c.page_printed
            out.append(pc)
        n_split += 1
    if n_split:
        new = [c for c in out if c.token_count is None]
        for c, n in zip(new, embedder.count_tokens([c.text_norm for c in new])):
            c.token_count = int(n)
    return out, {"skipped_blocks": skipped, "paragraphs_split": n_split,
                 "token_limit": token_limit}


# ---------------------------------------------------------------------------
# Email chunks
# ---------------------------------------------------------------------------

@dataclass
class EmailPart:
    part_id: str
    part_path: str
    message_ref: str
    role: str
    declared_type: str
    detected_family: str | None
    filename: str | None
    size: int | None
    sha256: str | None
    kind: str
    parent_part_id: str | None
    duplicate_of: str | None
    charset: str | None = None


@dataclass
class EmailMessage:
    message_ref: str
    parent_message_ref: str | None
    source: str
    thread_position: int
    header_message_id: str | None
    header_from: str | None
    header_date: str | None
    header_subject: str | None
    header_to: str | None
    quoted_in_part_id: str | None


def split_body(text: str) -> tuple[str, list[tuple[Q.QuotedMessage, str]]]:
    """Own text of the body and the text of each quoted earlier message, using
    the same finder as the gate (ticketgate.quoted). Nothing is duplicated:
    each line belongs to exactly one segment."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    found = Q.find_quoted(text)
    starts = [q.line_number - 1 for q in found]
    own = "\n".join(lines[: starts[0]] if starts else lines).strip("\n")
    segs = []
    for k, q in enumerate(found):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        segs.append((q, "\n".join(lines[starts[k]:end]).strip("\n")))
    return own, segs


def email_chunks(ticket_id: str, messages: list[EmailMessage], parts: list[EmailPart],
                 body_texts: dict[str, str], mentions: list[dict]) -> tuple[list[Chunk], dict]:
    """body_texts: part_id -> decoded text of each released body text part that
    is read (text/plain preferred). Returns chunks and the per-part reasons
    for parts that get no chunk of their own here."""
    by_ref = {m.message_ref: m for m in messages}
    n_thread = len(messages)
    chunks: list[Chunk] = []
    reasons: dict[str, str] = {}
    own_text: dict[str, tuple[str, str, str]] = {}   # message_ref -> (text, part_id, part_sha)
    part_by_id = {p.part_id: p for p in parts}
    for pid, text in body_texts.items():
        p = part_by_id[pid]
        own, segs = split_body(text)
        own_text[p.message_ref] = (own, pid, p.sha256)
        quoted = sorted([m for m in messages if m.source == "quoted_text" and m.quoted_in_part_id == pid],
                        key=lambda m: m.thread_position)
        if len(quoted) != len(segs):
            raise ValueError(f"part {pid}: {len(segs)} quoted blocks in the text, "
                             f"{len(quoted)} quoted message records")
        for m, (q, seg) in zip(quoted, segs):
            if (q.date_raw or None) != (m.header_date or None) or q.from_raw != m.header_from:
                raise ValueError(f"part {pid}: quoted block does not match message record "
                                 f"{m.message_ref}")
            own_text[m.message_ref] = (seg, pid, p.sha256)
    for m in sorted(messages, key=lambda m: m.thread_position):
        if m.message_ref not in own_text:
            text_body, pid, psha = "", None, None
        else:
            text_body, pid, psha = own_text[m.message_ref]
        atts = [p for p in parts if p.message_ref == m.message_ref and p.kind == "leaf"
                and p.role in ("attachment", "inline")]
        ment = [x for x in mentions if x["message_ref"] == m.message_ref]
        att_lines = [f"{p.filename or '[no name]'} ({p.detected_family or p.declared_type}, "
                     f"{p.size} bytes, sha256 {p.sha256[:12] if p.sha256 else '?'}…, part {p.part_path})"
                     for p in atts]
        att_lines += [f"{x['mentioned_name']} (named in the quoted header; not present in this email)"
                      for x in ment]
        parent = by_ref[m.parent_message_ref] if m.parent_message_ref in by_ref else None
        src = ("top-level message" if m.source == "mime" and m.parent_message_ref is None else
               f"quoted inside message {parent.thread_position + 1}" if m.source == "quoted_text"
               and parent is not None else m.source)
        lines = [f"Email message {m.thread_position + 1} of {n_thread} in this ticket "
                 f"(position is document order, not time; {src})",
                 f"From: {m.header_from or '[not given]'}",
                 f"Date (as written): {m.header_date or '[not given]'}",
                 f"Message-ID: {m.header_message_id or '[none: quoted text has no Message-ID]'}",
                 f"Subject: {m.header_subject or '[not given]'}",
                 f"To: {m.header_to or '[not given]'}",
                 "Attachments: " + ("; ".join(att_lines) if att_lines else "none"),
                 "Scope: this message's own text only; quoted earlier messages are separate chunks.",
                 "---",
                 text_body if text_body else "[no body text read for this message]"]
        if pid is None:
            body_part = next((p for p in parts if p.message_ref == m.message_ref and p.kind == "leaf"),
                             None)
            pid = body_part.part_id if body_part else None
            psha = body_part.sha256 if body_part else None
        if pid is None:
            raise ValueError(f"message {m.message_ref} has no part to anchor a chunk")
        c = _mk(ticket_id, pid, psha, f"message:{m.message_ref}", kind=K_EMAIL, text="\n".join(lines),
                provenance="email", message_ref=m.message_ref,
                meta={"thread_position": m.thread_position, "source": m.source,
                      "header_date_raw": m.header_date, "header_from": m.header_from,
                      "header_message_id": m.header_message_id,
                      "parent_message_ref": m.parent_message_ref,
                      "quoted_in_part_id": m.quoted_in_part_id,
                      "attachments": [p.part_id for p in atts],
                      "mentions_not_present": [x["mentioned_name"] for x in ment],
                      "own_text": text_body})
        chunks.append(c)
    # parts with no chunk of their own here
    for p in parts:
        if p.kind != "leaf":
            reasons[p.part_id] = "container"
        elif p.part_id in body_texts:
            continue
        elif p.duplicate_of is not None:
            reasons[p.part_id] = f"duplicate_of:{p.duplicate_of}"
    return chunks, {"reasons": reasons}


def attachment_record_chunk(ticket_id: str, p: EmailPart, why: str) -> Chunk:
    text = (f"Attachment {p.filename or '[no name]'} ({p.detected_family or p.declared_type}, "
            f"{p.size} bytes, sha256 {p.sha256}, part {p.part_path}): content not chunked ({why}).")
    return _mk(ticket_id, p.part_id, p.sha256 or "", f"attachment:{p.part_id}", kind=K_ATTACHMENT,
               text=text, provenance="email", message_ref=p.message_ref,
               flags=["content_not_extracted"], meta={"reason": why, "filename": p.filename})
