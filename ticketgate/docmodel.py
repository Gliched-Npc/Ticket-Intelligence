"""One standard document model, filled by adapters (ticketgate.adapters).

    Document -> pages -> blocks

A page has its physical index (1-based position in the file), the printed
label as found on the page (or None), and the route that produced its
content (text layer, OCR). A block has a kind (heading, paragraph, table,
chart, other), a box, a reading-order position, its raw text and a cleaned
copy, and its provenance (text_layer, ocr, stage1, stage2).

Raw text is never replaced. Cleaning writes a second field (text_norm):
whitespace collapsed and dash glyphs unified. Running headers and footers
are found by repetition across pages and flagged, never deleted.

Tables keep both readings when there are two. The selected reading and the
alternate are labels on top of the readings, not replacements.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace

KIND_HEADING = "heading"
KIND_PARAGRAPH = "paragraph"
KIND_TABLE = "table"
AS_LINES = "a diagram without column names, not a table: its lines are stored as printed"
KIND_CHART = "chart"
KIND_OTHER = "other"
KINDS = (KIND_HEADING, KIND_PARAGRAPH, KIND_TABLE, KIND_CHART, KIND_OTHER)

PROV_TEXT_LAYER = "text_layer"
PROV_OCR = "ocr"
PROV_STAGE1 = "stage1"
PROV_STAGE2 = "stage2"
PROVENANCES = (PROV_TEXT_LAYER, PROV_OCR, PROV_STAGE1, PROV_STAGE2)

# Table quality classes.
Q_AGREED = "agreed"                    # two readings, both pass, same numbers
Q_STAGE1_ONLY = "stage1_only"          # one reading; no second read was made
Q_STAGE1_SELECTED = "stage1_selected"  # two readings, only stage 1 passes
Q_STAGE2_SELECTED = "stage2_selected"  # two readings, only stage 2 passes
Q_UNRESOLVED = "unresolved"            # two readings, both pass, numbers differ
Q_FAILED = "failed"                    # every reading fails its checks
QUALITY_CLASSES = (Q_AGREED, Q_STAGE1_ONLY, Q_STAGE1_SELECTED, Q_STAGE2_SELECTED,
                   Q_UNRESOLVED, Q_FAILED)

TOTAL_OFF = "every number is as printed, but a printed total is not the sum of its rows"
FLAG_RUNNING = "running_header_footer"
# Layout labels for page furniture (B3): kept as metadata of the page's
# chunks, never chunk text and never a heading.
FURNITURE_LABELS = ("header", "footer", "number")
CHART_NOT_READ = "not read"
NOTE_COLUMN = re.compile(r"\W*notes?(?:\s+to\s+the\s+accounts|\s+no\.?)?\W*", re.I)      # its numbers point to a note, they are no amounts
PART_TITLE = "part_title"            # block label: the title of a picture page that opens a part of the report

# Dash-like glyphs that cleaning maps to "-" (in text_norm only).
_DASHES = "‐‑‒–—―−﹘﹣－"
_DASH_RE = re.compile("[" + _DASHES + "]")
_WS_RE = re.compile(r"\s+")


def clean_text(raw: str) -> str:
    """Second field only: NFC, dash glyphs to '-', whitespace collapsed."""
    t = unicodedata.normalize("NFC", raw)
    t = t.replace(" ", " ").replace(" ", " ")
    t = _DASH_RE.sub("-", t)
    return _WS_RE.sub(" ", t).strip()


# Search-normalised form (Task 5e A1, B2): the OCR confusables. Used to
# compare quotes with cited text and, as chunks' text_search, by the
# full-text and exact-match search legs only; never stored over the text.
_SN_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_SN_QUOTES = {"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u201c": '"', "\u201d": '"',
              "\u201e": '"', "\u2032": "'", "\u00b4": "'"}
_SN_L_DIGIT = re.compile(r"(?<=\d)[lI]|[lI](?=\d)")
_SN_O_DIGIT = re.compile(r"(?<=\d)[oO]|[oO](?=\d)")
_SN_Q_WORD = re.compile(r"(?<=[^\W\d_])q(?=[^\W\d_])")


def search_norm(s: str, *, ocr_q: bool = False) -> str:
    """Unicode NFKC, typographic quotes and dashes made plain, whitespace
    collapsed, and the OCR confusables l/I = 1 and o/O = 0 next to a digit.
    Applied to both sides of a comparison, so "3l March" in a chunk matches
    "31 March" in a query or quote.

    Note: mid-word q -> g OCR confusion is opt-in (`ocr_q=True` or
    `search_norm_ocr`) so primary normalization never corrupts real words
    such as "equivalents" -> "eguivalents"."""
    s = unicodedata.normalize("NFKC", s or "")
    s = "".join(_SN_QUOTES[ch] if ch in _SN_QUOTES else ("-" if ch in _SN_DASHES else ch) for ch in s)
    s = re.sub(r"\s+", " ", s).strip()
    for _ in range(8):
        t = _SN_O_DIGIT.sub("0", _SN_L_DIGIT.sub("1", s))
        if t == s:
            break
        s = t
    if ocr_q:
        return _SN_Q_WORD.sub("g", s)
    return s


def search_norm_ocr(s: str) -> str:
    """Explicit OCR-confusion fallback extending `search_norm` with mid-word
    q -> g normalization."""
    return search_norm(s, ocr_q=True)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Cell:
    raw: str | None                 # None: no cell read in this column
    kinds: list[str] = field(default_factory=list)
    value: float | None = None


@dataclass
class Row:
    label: str
    cells: list[Cell]
    flags: list[str] = field(default_factory=list)


@dataclass
class Reading:
    name: str                       # "stage1" | "stage2" | "text_layer"
    reader: str
    provenance: str
    columns: list[str | None]       # header per value column (None: unknown)
    label_header: str | None
    headers_complete: bool
    rows: list[Row]
    arithmetic: str                 # PASS | FAIL | NOT_CHECKABLE | ...
    passes: bool | None = None      # from the selection rule, when known
    flags: list[str] = field(default_factory=list)
    column_x: list | None = None    # x-range of each column on the page, when known


@dataclass
class TableData:
    table_key: str                  # unique inside the document
    title: str | None
    unit: str | None
    unit_raw: str | None
    unit_source: str | None
    readings: dict[str, Reading]    # every reading, never overwritten
    selected: str | None            # name of the selected reading, or None
    primary: str                    # reading shown first in chunks
    alternate: str | None           # the other reading, if any
    quality_class: str
    selection_rule: str | None = None
    selection_class_raw: str | None = None
    decision: str | None = None
    flags: list[str] = field(default_factory=list)
    continuation_of: str | None = None   # table_key of an earlier part, if detected
    joined: str | None = None            # why continuation_of is certain (its total was checked or not); None: only possible
    names_from: int | None = None        # page the column names were carried over from, when this one prints none


@dataclass
class Block:
    block_id: str
    kind: str
    label: str                      # finer label from the source (layout class etc.)
    bbox: list[float] | None
    order: int                      # reading order on the page
    text: str                       # raw, as read
    text_norm: str                  # cleaned copy
    provenance: str
    words: list[str] = field(default_factory=list)   # raw word tokens (for conservation)
    flags: list[str] = field(default_factory=list)
    score: float | None = None
    table: TableData | None = None
    chart: dict | None = None       # {"status", "crop", "caption", "region"}


@dataclass
class Page:
    physical: int                   # 1-based position in the file
    printed: str | None             # label printed on the page, if found
    printed_source: str | None
    route: str                      # TEXT_LAYER | SCANNED | ...
    route_reason: str | None
    coord_space: str                # what bbox numbers mean
    size: list[float] | None
    blocks: list[Block] = field(default_factory=list)
    blank: bool = False
    notes: list[str] = field(default_factory=list)
    orientation: dict | None = None
    n_source_words: int = 0          # words the source gave for this page (conservation)
    visual: dict | None = None       # meaning of colours, timeline lines, block charts and diagrams (extraction/visual_read.py), values under periods (figure_geometry.kpi_rows)


@dataclass
class Document:
    document_key: str               # sha256 of the source bytes
    source_sha256: str
    adapter: str
    adapter_version: str
    n_pages: int
    pages: list[Page]
    binding: dict                   # how the content is tied to the source bytes
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def model_sha256(self) -> str:
        return hashlib.sha256(canonical_json(self.to_dict()).encode("utf-8")).hexdigest()

    def blocks(self):
        for p in self.pages:
            for b in p.blocks:
                yield p, b


def only_a_picture(page: Page) -> Block | None:
    """The picture of a page that holds nothing else: no word on it but the page number."""
    own = [b for b in page.blocks if b.label not in FURNITURE_LABELS and FLAG_RUNNING not in b.flags]
    if len(own) != 1 or own[0].kind != KIND_CHART or page.visual or "checked" in (own[0].chart or {}):
        return None
    return own[0] if own[0].text.strip() in ("", str(page.printed)) else None


# what PDF readers give for the hyphen a word is broken with at the end of a line: U+FFFE, U+0002 or the soft hyphen
HIDDEN_HYPHEN = "\ufffe\x02\u00ad"
_BROKEN_WORD = re.compile(rf"([^\W_]+)([{HIDDEN_HYPHEN}]\s*|-\s+)([^\W_]+)")


def show_hidden_hyphens(doc: Document) -> None:
    """Hidden hyphens written out. How the word is spelled is taken from the rest of the document: "long-term" or
    "international"; a word printed nowhere else keeps its hyphen, as on the page. Block.words stay as read."""
    texts = [b.text for _, b in doc.blocks()]
    if not any(ch in t for t in texts for ch in HIDDEN_HYPHEN):
        return

    def hidden(sep: str) -> bool:
        return any(ch in sep for ch in HIDDEN_HYPHEN)
    whole = {w for t in texts for w in re.findall(
        r"[^\W_]+(?:-[^\W_]+)*", _BROKEN_WORD.sub(lambda m: " " if hidden(m[2]) else m[0], t).lower())}

    def fix(x, stems: set[str]):
        """stems: a table reader writes the break as "Interna- tional"; these first parts are known to be broken there."""
        if isinstance(x, str):
            def word(m) -> str:
                a, sep, b = m.groups()
                if not hidden(sep) and a.lower() not in stems:
                    return m[0]
                one = (a + b).lower() in whole and f"{a}-{b}".lower() not in whole
                return a + b if one else f"{a}-{b}"
            return re.sub(f"[{HIDDEN_HYPHEN}]", "-", _BROKEN_WORD.sub(word, x))
        if isinstance(x, list):
            return [fix(v, stems) for v in x]
        if isinstance(x, dict):
            return {k: fix(v, stems) for k, v in x.items()}
        if is_dataclass(x):
            for f in fields(x):
                setattr(x, f.name, fix(getattr(x, f.name), stems))
        return x
    for p in doc.pages:
        for b in p.blocks:
            if b.table is not None:
                # its text runs across the columns: the next word there is another cell's
                b.table = fix(b.table, {w[:-1].lower() for w in b.words if w[-1] in HIDDEN_HYPHEN})
                b.text, b.text_norm = (re.sub(f"[{HIDDEN_HYPHEN}]", "-", t) for t in (b.text, b.text_norm))
            else:
                b.text, b.text_norm, b.chart = fix(b.text, set()), fix(b.text_norm, set()), fix(b.chart, set())
        p.visual = fix(p.visual, set())


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False)


# ---------------------------------------------------------------------------
# Generic helpers used by the adapters
# ---------------------------------------------------------------------------

_DIGITS = re.compile(r"\d+")


def repetition_key(text: str) -> str:
    """Text with numbers masked, for finding repeated running headers/footers."""
    return _DIGITS.sub("#", clean_text(text).lower())


def mark_running_headers(pages: list[Page], *, edge_frac: float = 0.10,
                         min_pages: int = 3, min_share: float = 0.05) -> int:
    """Flag blocks whose masked text repeats near the top or bottom edge on
    many pages. Generic: nothing about any particular document. Returns the
    number of blocks flagged. Blocks are flagged, never removed."""
    seen: dict[str, set[int]] = {}
    known: dict[str, list] = {}          # where the layout model itself saw this text as a header or footer
    cand: list[tuple[str, Block]] = []

    def same_place(k: str, b: Block) -> bool:
        at = known[k] if k in known else []
        return len({n for n, box in at if max(abs(p - q) for p, q in zip(box, b.bbox)) <= box[3] - box[1]}) >= 2
    for p in pages:
        if not p.size:
            continue
        h = p.size[1]
        for b in p.blocks:
            if b.kind in (KIND_TABLE, KIND_CHART) or not b.bbox or not b.text.strip():
                continue
            x0, y0, x1, y1 = b.bbox
            near_edge = y0 <= edge_frac * h or y1 >= (1 - edge_frac) * h or (      # or along the side of a page printed sideways
                y1 - y0 > 3 * (x1 - x0) and (x1 <= edge_frac * p.size[0] or x0 >= (1 - edge_frac) * p.size[0]))
            if not near_edge:
                continue
            k = repetition_key(b.text)
            if not k or len(k) > 200:
                continue
            seen.setdefault(k, set()).add(p.physical)
            if b.label in ("header", "footer"):
                known.setdefault(k, []).append((p.physical, b.bbox))
            cand.append((k, b))
    need = max(min_pages, math.ceil(min_share * len(pages)))
    n = 0
    for k, b in cand:
        if (len(seen[k]) >= need or same_place(k, b)) and FLAG_RUNNING not in b.flags:
            b.flags.append(FLAG_RUNNING)
            if b.kind != KIND_OTHER:          # page furniture, not body text; text kept
                b.flags.append(f"kind_was:{b.kind}")
                b.kind = KIND_OTHER
            n += 1
    return n


# "135 373": a space as the thousands separator (strict groups of three, so "2024 2023" stays text)
_NUM_RE = re.compile(r"^\(?[-−–]?[£$€]?(?:\d{1,3}(?: \d{3})+|\d[\d,]*)(\.\d+)?%?(?: ?\))?$")


def parse_number(raw: str) -> tuple[list[str], float | None]:
    """Kinds and value of a table cell. '(300)' -> -300, '-' -> dash, '1,200' -> 1200."""
    s = re.sub(r"(?<=[\d)%])[⁰¹²³⁴⁵⁶⁷⁸⁹]+$", "", clean_text(raw))     # the mark of a footnote is no part of the value
    if s == "":
        return ["empty"], None
    if s in ("-", "--", "—", "_"):
        return ["dash_empty"], None
    if _NUM_RE.match(s):
        neg = False
        core = s
        if core.startswith("(") and core.endswith(")"):
            neg = True
            core = core[1:-1]
        core = core.replace(",", "").replace(" ", "").replace("%", "").strip().lstrip("£$€")
        if core[:1] in ("-", "−", "–"):
            neg = not neg
            core = core[1:].lstrip("£$€")
        try:
            v = float(core)
        except ValueError:
            return ["text"], None
        kinds = ["number"]
        if s.startswith("("):
            kinds.append("bracket_negative")
        if s.endswith("%"):
            kinds.append("percent")
        return kinds, -v if neg else v
    return ["text"], None


def is_number_list(raw: str) -> bool:
    """Note or page numbers in one cell: '3, 4', '18, 21-22, 31'."""
    return bool(re.fullmatch(r"\d+[\d.\-–]*(?:, \d+[\d.\-–]*)+", clean_text(raw)))


_PERIOD_RE = re.compile(r"^(19|20)\d\d([-/](\d\d|(19|20)\d\d))?$")


def is_period_label(raw: str) -> bool:
    """A year or financial-year label (2031, 2024-25, 2024/2025)."""
    return bool(_PERIOD_RE.match(clean_text(raw)))


# Currency codes other than GBP, USD, EUR, JPY, CHF and INR
CODES = "AED|AUD|BRL|CAD|CNY|CZK|DKK|HKD|HUF|IDR|ILS|KRW|MXN|MYR|NOK|NZD|PLN|RUB|SAR|SEK|SGD|THB|TRY|TWD|ZAR"
_UNIT = (r"(?:(?:[£$€¥₹]|\b(?:GBP|USD|EUR|JPY|CHF|INR|" + CODES + r"))\s?(?:['’]?000s?|['’]?(?:mn?|bn|thousands?|millions?|billions?)\b)"
         r"|\bthousands?\b|\bmillions?\b|\bbillions?\b)")
_UNIT_RE = re.compile("(" + _UNIT + "|%)", re.I)
_AMOUNT_BEFORE = re.compile(r"(?:^|[^\d/.,\u2013-])\d{1,3}(?:[.,]\d+)?\s?$")        # "at least 50%" is no unit, "2024/25 %" is one
# where a title says its unit, not where it only has the word ("Grants over 3 million")
_TITLE_UNIT = re.compile(r"(?:^|[,(:;\u2013-]|\bin)\s*(?:in\s+)?(" + _UNIT + r")\s*(?:$|[),:;])", re.I)


def _unit_signs(t: str) -> str:
    """OCR's usual misreadings of a unit's signs put right: "(fm)" for (£m), "£o00" for £000. Nothing else is written so."""
    return re.sub(r"([£$€¥₹]\s?['’]?)[0oO]{3}(?=['’]?s?\b)", r"\g<1>000", re.sub(r"\(fm\)", "(£m)", t))


def find_unit(texts: list[str]) -> tuple[str | None, str | None]:
    """First unit marker in the given texts (title, header). (normalised, raw)."""
    for t in texts:
        if not t:
            continue
        t = _unit_signs(t)
        m = next((m for m in _UNIT_RE.finditer(t) if m[1] != "%" or not _AMOUNT_BEFORE.search(t[:m.start()])), None)
        if m:
            raw = m.group(1)
            norm = re.sub(r"[\s'’]", "", raw).lower().replace("000s", "000")
            return norm, raw
    return None, None


def title_unit(title: str | None) -> tuple[str | None, str | None]:
    """The unit a table title states: "Investment projects, NOK thousand", "Costs (€m)", "in millions"."""
    m = _TITLE_UNIT.search(_unit_signs(title or ""))
    return find_unit([m.group(1)]) if m else (None, None)


_UNIT_LINE_REST = re.compile(r"\W*(?:(?:all|amounts?|figures?|values?|are|is|shown|stated|expressed|reported|in|of|"
                             r"dollars|pounds|euros|sterling|us)\W*)*(?:except\b.*)?", re.I | re.S)


def unit_line(line: str) -> tuple[str | None, str | None]:
    """The unit of a line that states nothing but a unit: "(In Thousands)", "Amounts in £'000",
    "(in millions, except per share amounts)". A sentence that mentions a unit is not one."""
    line = _unit_signs(line)
    unit, raw = find_unit([line])
    if unit is None or unit == "%" or not _UNIT_LINE_REST.fullmatch(line.replace(raw, " ", 1)):
        return None, None
    return unit, raw


RATIO_HEADER = re.compile(r"%|\bper\s*cent\b|\bpercent(?:age)?\b", re.I)
# A row that breaks down the row above ("Of which: staff costs") is not an addend.
SUB_ROW = re.compile(r"^\W*(?:(?:of\s+which|of\s+whom|including|includes)\b|incl\.)", re.I)


def ratio_columns(reading: Reading) -> set[int]:
    """Value columns holding percentages or ratios: the header says so, or
    every printed value in the column ends in "%"."""
    ncol = max([len(r.cells) for r in reading.rows] + [len(reading.columns)], default=0)
    out = set()
    for c in range(ncol):
        if c < len(reading.columns) and RATIO_HEADER.search(reading.columns[c] or ""):
            out.add(c)
            continue
        raws = [(r.cells[c].raw or "").strip() for r in reading.rows
                if c < len(r.cells) and r.cells[c].value is not None]
        if raws and all(x.endswith("%") for x in raws):
            out.add(c)
    return out


_NUMS = re.compile(r"\(?\d[\d,]*(?:\.\d+)?\)?%?")
_OF_WHICH_END = re.compile(r"\bof\s+which:?\s*$", re.I)


def group_subtotal_rows(rows: list) -> set[int]:
    """Rows that are unlabelled group subtotals: in every column the row equals
    the sum of the two or more value rows since the previous such row (a
    dash counts as 0), with at least one value not 0 ('Technology' over
    'Software' and 'Hardware' in a sector table). Rounded values may differ
    by 0.05 per row added."""
    out: set[int] = set()
    seg: list = []
    for i, r in enumerate(rows):
        cols = [c for c, cell in enumerate(r.cells) if cell.value is not None]
        if len(seg) >= 2 and cols and any(r.cells[c].value for c in cols):
            def part(x, c):
                if c >= len(x.cells):
                    return None
                return x.cells[c].value if x.cells[c].value is not None else \
                    0.0 if ("dash_empty" in x.cells[c].kinds or "empty" in x.cells[c].kinds) else None
            ok = True
            for c in range(len(r.cells)):
                vals = [part(x, c) for x in seg]
                want = r.cells[c].value if r.cells[c].value is not None else (
                    0.0 if "dash_empty" in r.cells[c].kinds or "empty" in r.cells[c].kinds else None)
                if want is None or any(v is None for v in vals) or abs(sum(vals) - want) > 0.05 * len(seg) + 1e-9:
                    ok = False
                    break
            if ok:
                out.add(i)
                seg = []
                continue
        if any(cell.raw is not None for cell in r.cells) and not SUB_ROW.search(clean_text(r.label)):
            seg.append(r)
    return out


_RATE_LABEL = re.compile(r"%|\bper\s*cent\b|\bpercentage\b", re.I)


SIGN = "sign in the row: "       # row flag, followed by what the sign means and the page of its key
UNDER = "under the heading: "    # row flag, followed by the heading printed once above or beside a run of rows
IN_FAILED_SUM = "part of a printed total that is not the sum of its rows"      # row flag: which of these numbers is off is open
GROUP_NAME = "group_name"      # row flag: the name printed once beside several rows, no row of values


def table_id(chunk: dict) -> str:
    """The whole table a table or row chunk belongs to: the joined one, when its table runs over several pages."""
    m = chunk["meta"]
    return next((m[k] for k in ("joined_chunk_id", "table_chunk_id") if k in m), chunk["chunk_id"])


_GROUP = re.compile(r"\b(?:group|consolidated)\b", re.I)
# a sentence, a table for both, or another sense of the word names no group statement
_NOT_GROUP = re.compile(r"\b(?:is|are|was|were|has|have|which|provides?|provided)\b|\b(?:group|consolidated)\s*(?:and|&|/)\s*\w"
                        r"|\b(?:ethnic|age|peer|staff|working|focus|user)\s+group\b", re.I)


def group_tables(chunks: dict) -> set[str]:
    """Ids of the tables about the group (the organisation with its subsidiaries), by their printed heading, title or first
    column heading. Empty unless the report prints both versions: a column headed 'Group', or the same name with and
    without the word. A report with only consolidated statements has nothing to tell apart."""
    def says(t) -> bool:
        return bool(t) and bool(_GROUP.search(str(t))) and not _NOT_GROUP.search(str(t))

    def plain(t) -> str:
        return " ".join(re.findall(r"[a-z]+", _GROUP.sub(" ", str(t)).lower()))
    marked, own_column, with_word, without = set(), False, set(), set()
    for cid, c in chunks.items():
        if c["kind"] not in ("table", "table_row"):
            continue
        m = c["meta"]
        names = [x for x in [*((m["heading_chain"] if "heading_chain" in m else None) or []),
                             m["title"] if "title" in m else None] if x]
        first = re.search(r"^Columns: ([^|\n]*)", c["text"] or "", re.M)
        column = first.group(1).strip() if first else ""
        by_column = says(column) and bool(re.match(r"(?:the )?(?:group|consolidated)\b", column, re.I))
        own_column = own_column or by_column
        with_word |= {plain(x) for x in names if says(x)}
        without |= {plain(x) for x in names if not _GROUP.search(str(x))}
        if by_column or any(says(x) for x in names):
            marked.add(m["table_chunk_id"] if "table_chunk_id" in m else cid)
    return marked if own_column or (with_word & without) - {""} else set()


def covers_group(chunk: dict, marked: set[str]) -> bool:
    """marked: group_tables(chunks). False says only that nothing is printed."""
    return (chunk["meta"]["table_chunk_id"] if "table_chunk_id" in chunk["meta"] else chunk["chunk_id"]) in marked


def near(total: float, stated: float) -> bool:
    """A printed total and the sum of its printed parts: large amounts are rounded one by one, so they may differ by 1."""
    return abs(total - stated) <= (1.0 if abs(stated) >= 100 else 0.5)


def join_side_by_side(reading: Reading) -> Reading:
    """Details in one column and their totals in the next one under the same heading are one column for adding up:
    its values are put together in the left one. Columns with values in the same row are left as they are."""
    def num(row: Row, c: int) -> bool:
        return c < len(row.cells) and row.cells[c].value is not None
    names = reading.columns
    pairs = []
    for c in range(len(names) - 1):
        if (names[c] and names[c] == names[c + 1] and names.count(names[c]) == 2
                and any(num(r, c) for r in reading.rows) and any(num(r, c + 1) for r in reading.rows)
                and not any(num(r, c) and num(r, c + 1) for r in reading.rows)):
            pairs.append(c)
    if not pairs:
        return reading
    rows = []
    for r in reading.rows:
        cells = list(r.cells)
        for c in pairs:
            if c + 1 < len(cells) and (num(r, c + 1) or cells[c].raw is None and "unverified" not in cells[c].kinds):
                cells[c], cells[c + 1] = cells[c + 1], Cell(raw=None, kinds=["empty"])
        rows.append(replace(r, cells=cells))
    return replace(reading, rows=rows)


def _rate_rows(rows: list[Row]) -> set[int]:
    """Rows holding only percentages in a table of amounts ('Average allowance (%)'): not part of any sum."""
    rates = {i for i, r in enumerate(rows) if any(c.value is not None for c in r.cells)
             and all("percent" in c.kinds for c in r.cells if c.value is not None)}
    amounts = any(c.value is not None and "percent" not in c.kinds for r in rows for c in r.cells)
    return rates if amounts else set()


def total_row_checks(reading: Reading) -> list[dict]:
    """Every checkable total: a row labelled 'total...' against the sum of
    the value rows above it (since the previous total; with that previous
    total added when that is what makes it agree, a grand total). One dict per (total
    row, column): row index, column index, stated value, sum, ok.
    Percentage/ratio columns are left out (`ratio_columns`): they do not add up."""
    ratio, rates = ratio_columns(reading), _rate_rows(reading.rows)
    out = []
    # a cell holding two or more numbers means the columns were not read in line: no sum says anything
    if any(c.value is None and len(_NUMS.findall(c.raw)) >= 2 and not is_number_list(c.raw)
           for r in reading.rows for c in r.cells if c.raw):
        return out
    start = 0
    prev_total = None
    breakdown = False
    for i, row in enumerate(reading.rows):
        if not clean_text(row.label).lower().startswith("total"):
            continue
        # 'Total return (%)' under rows in pence or £: a worked-out percentage, not their sum
        if _RATE_LABEL.search(clean_text(row.label)) and not all(
                _RATE_LABEL.search(clean_text(r.label)) for r in reading.rows[start:i] if r.label):
            start, prev_total = i + 1, row
            continue
        # the rows after 'Total X Of which:' break that total down: the next total is not their sum
        after_breakdown, breakdown = breakdown, bool(_OF_WHICH_END.search(clean_text(row.label)))
        if after_breakdown:
            start, prev_total = i + 1, row
            continue
        # sub-rows ('of which') and label-only rows (a sub-heading, no cell read at all) add nothing;
        # a total may also cover only the rows under the last sub-heading ('Adjustments ...:')
        starts = [start] + [k + 1 for k in range(start, i) if all(c.raw is None for c in reading.rows[k].cells)]
        blocks = [[r for k, r in enumerate(reading.rows[a:i], a) if k not in rates and not SUB_ROW.search(clean_text(r.label))
                   and any(c.raw is not None for c in r.cells)] for a in starts]
        above = blocks[0]
        start = i + 1
        sub, prev_total = prev_total, row
        if len(above) < 2 and sub is None:    # one row is no sum: the table was cut above its total
            continue
        for c, cell in enumerate(row.cells):
            if cell.value is None or c in ratio:
                continue
            vals = []
            ok = True
            for r in above:
                if c >= len(r.cells):
                    ok = False
                    break
                rc = r.cells[c]
                if rc.value is not None:
                    vals.append(rc.value)
                elif "dash_empty" in rc.kinds or "empty" in rc.kinds:
                    vals.append(0.0)
                else:
                    ok = False
                    break
            if not ok or not vals:
                continue
            total = sum(vals)
            if abs(total - cell.value) > 0.5:
                for blk in blocks[1:]:
                    part = [r.cells[c].value if c < len(r.cells) and r.cells[c].value is not None else 0.0
                            for r in blk]
                    if len(blk) >= 2 and abs(sum(part) - cell.value) <= 0.5:
                        total = sum(part)
                        break
            # a grand total that includes the subtotal above ('Total' + 'Other fees' = 'Total fees')
            if abs(total - cell.value) > 0.5 and sub is not None and c < len(sub.cells) \
                    and sub.cells[c].value is not None and abs(total + sub.cells[c].value - cell.value) <= 0.5:
                total += sub.cells[c].value
            # right under its group's name a total has no items above it: only a sum that agrees says anything
            if abs(total - cell.value) > 0.5 and i and GROUP_NAME in reading.rows[i - 1].flags:
                continue
            out.append({"row": i, "column": c, "stated": cell.value, "sum": total,
                        "ok": near(total, cell.value)})
    return out


def _collapsed_sum(values: list[float]) -> float:
    """Sum of a column's values where a value equal to the sum of the two or
    more items just above it is their subtotal and replaces them (a balance
    sheet's 'net current assets', 'income from investments' over its parts)."""
    items: list[float] = []
    for v in values:
        for k in range(2, len(items) + 1):
            if abs(sum(items[-k:]) - v) <= 0.5:
                del items[-k:]
                break
        items.append(v)
    return sum(items)


def subtotals_explain(rd, x: dict) -> bool:
    """The failed total adds up once subtotals above it are counted once. Its
    block starts after the previous total row, or at it ('Total', 'Less
    recoveries', 'Total net costs'); either start may explain it. So does a list of items followed by the same
    items added up by group: both parts are the total, and all rows together twice that."""
    fresh, running = [], []
    for r in rd.rows[:x["row"]]:
        cell = r.cells[x["column"]] if x["column"] < len(r.cells) else None
        value = None if cell is None else 0.0 if "dash_empty" in cell.kinds else cell.value
        if clean_text(r.label).lower().startswith("total"):
            fresh, running = [], ([value] if value is not None else [])
            continue
        if value is not None:
            fresh.append(value)
            running.append(value)
    return any(len(v) >= 2 and near(_collapsed_sum(v), x["stated"]) for v in (fresh, running)) or any(
        near(sum(fresh[:k]), x["stated"]) and near(sum(fresh[k:]), x["stated"]) for k in range(2, len(fresh) - 1))


def explained_totals(reading: Reading, before: list[Row] | tuple = ()) -> dict[tuple[int, int], float]:
    """(total row, column) -> the sum it stands for, for totals that are more than the rows just above them.
    before: the rows of the table this one continues from the page before. Rows are compared whole: a total is
    explained when its columns agree with the same rows above (three or more columns: all but one may do, and the
    sum of the last shows how far off it is), those rows being, with confirmed subtotals counted once,
      - everything above, or everything since a subtotal, total or sub-heading;
      - the last totals ('Total budget' over two sections with a breakdown between them);
      - or nothing but one confirmed sum ('Total revenue' under 'Net assets'): then it is no sum of the rows above."""
    ratio = ratio_columns(reading)
    rows = [*before, *reading.rows]
    rates = _rate_rows(rows)
    out: dict[tuple[int, int], float] = {}
    items: list[tuple[list, bool]] = []      # (values, a block may start here)
    totals: list[list] = []
    boundary = True

    def agreeing(parts: list[list], want: list, cols: list[int]) -> list[int]:
        hit = [c for c in cols if all(p[c] is not None for p in parts)
               and near(sum(p[c] for p in parts), want[c])]
        enough = len(hit) == len(cols) or len(cols) >= 3 and len(hit) == len(cols) - 1
        return hit if enough and any(want[c] for c in hit) else []

    for i, row in enumerate(rows):
        if all(c.raw is None and "unverified" not in c.kinds for c in row.cells):
            boundary = True
            continue
        if i in rates or SUB_ROW.search(clean_text(row.label)):
            continue
        # an unread value is None (its column says nothing), a blank or a dash is 0
        vals = [c.value if c.value is not None else 0.0 if {"dash_empty", "empty"} & set(c.kinds) else None
                for c in row.cells] + [0.0] * (len(reading.columns) - len(row.cells))
        cols = [c for c, cell in enumerate(row.cells) if cell.value is not None and c not in ratio]
        is_total = clean_text(row.label).lower().startswith("total")
        best: tuple[list[int], int] = ([], 0)
        for k in range(2, len(items) + 1):
            if is_total and k < len(items) and not items[-k][1]:
                continue
            hit = agreeing([v for v, _ in items[-k:]], vals, cols)
            if hit and len(hit) >= len(best[0]):
                best = (hit, k)
        k = best[1]
        if is_total and i >= len(before):
            parts = [v for v, _ in items[-k:]] if k else next(
                (totals[-n:] for n in range(2, len(totals) + 1) if agreeing(totals[-n:], vals, cols)), None)
            nonzero = [v for v, _ in items if any(v)]
            if parts:
                out |= {(i - len(before), c): sum(p[c] for p in parts) for c in cols if all(p[c] is not None for p in parts)}
            elif len(nonzero) == 1 and items[-1][0] is nonzero[0] and items[-1][1] and not totals:
                out |= {(i - len(before), c): vals[c] for c in cols}
        if not k and not is_total and items and any(vals) and vals == items[-1][0]:
            k = 1                        # the same values again under another name: the subtotal of one row
        if k:
            del items[-k:]
        items.append((vals, bool(k) or is_total or boundary))
        boundary = False
        if is_total:
            totals.append(vals)
    return out


def percent_total_checks(reading: Reading) -> list[dict]:
    """A percentage column whose total row says 100 must add up to 100, group subtotals counted once.
    A column with a value held back as unverified is not summed."""
    out = []
    groups = group_subtotal_rows(reading.rows)
    for x in ratio_columns(reading):
        for i, row in enumerate(reading.rows):
            if not (clean_text(row.label).lower().startswith("total") and x < len(row.cells)
                    and row.cells[x].value is not None and abs(row.cells[x].value - 100) <= 0.5):
                continue
            above = [(k, r.cells[x]) for k, r in enumerate(reading.rows[:i]) if x < len(r.cells)]
            parts = [c.value for k, c in above if c.value is not None and k not in groups
                     and not SUB_ROW.search(clean_text(reading.rows[k].label))]
            if parts and not any("unverified" in c.kinds for _, c in above):
                out.append({"row": i, "column": x, "stated": 100.0, "sum": sum(parts),
                            "ok": abs(sum(parts) - 100) <= max(1.0, 0.05 * len(parts))})
            break
    return out


def totals_add_up(reading: Reading) -> bool:
    """At least one total could be checked and none disagrees."""
    percent = percent_total_checks(reading)
    status = check_total_rows(reading)
    return status != "FAIL" and all(x["ok"] for x in percent) and (status == "PASS" or bool(percent))


def check_total_rows(reading: Reading, before: list[Row] | tuple = ()) -> str:
    """Generic arithmetic check: a row labelled 'total...' should equal the
    sum of the value rows above it (since the previous total). PASS if every
    checkable total agrees, FAIL if any disagrees, NOT_CHECKABLE otherwise.
    A total that agrees once unlabelled subtotals are counted once agrees.
    before: the rows of the table this one continues."""
    reading = join_side_by_side(reading)
    checks = total_row_checks(reading)
    if not checks:
        return "NOT_CHECKABLE"
    failed = [c for c in checks if not c["ok"] and not subtotals_explain(reading, c)]
    sums = explained_totals(reading, before) if failed else {}
    at = [(c["row"], c["column"]) for c in failed]
    return "PASS" if all(k in sums and near(sums[k], c["stated"]) for k, c in zip(at, failed)) else "FAIL"
