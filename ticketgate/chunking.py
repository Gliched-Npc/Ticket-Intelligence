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

import re
import uuid
from dataclasses import asdict, dataclass, field

import numpy as np

from ticketgate import docmodel as D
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
CHUNK_KINDS = (K_PARAGRAPH, K_HEADING, K_OTHER, K_TABLE, K_TABLE_ROW, K_CHART, K_EMAIL,
               K_ATTACHMENT)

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
        return "[no value read]"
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
    0.5, so 'total assets' does not match 'total assets less liabilities'."""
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
    return out


def _row_values(reading: D.Reading, row: D.Row) -> list[str]:
    return [_cell_text(c) for c in row.cells]


def table_chunks(ticket_id, part_id, part_sha, doc: D.Document, page: D.Page,
                 block: D.Block, heading_chain: list[str] | None = None) -> list[Chunk]:
    t = block.table
    prim = t.readings[t.primary]
    alt = t.readings[t.alternate] if t.alternate is not None else None
    match = align_rows(prim, alt) if alt is not None else []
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
    cols = [_col_name(prim, i) for i in range(len(prim.columns))]
    sel_txt = (f"selected reading: {t.selected}" if t.selected else
               "no reading selected (readings disagree or both fail); "
               f"{t.primary} shown first, {t.alternate} kept")
    head = [f"Table: {t.title or 'untitled'}",
            f"Location: {_page_ref(page)}, table {t.table_key}",
            f"Quality: {t.quality_class}; {sel_txt}",
            f"Unit: {unit_txt}",
            f"Columns: {prim.label_header or 'row label'} | " + " | ".join(cols)]
    if section:
        head.insert(1, section)
    if t.continuation_of:
        head.append(f"Possibly continues table {t.continuation_of}")
    lines = list(head)
    lines.append(f"Rows ({t.primary} reading):")
    diffs = []
    for i, r in enumerate(prim.rows):
        lines.append(f"{r.label or '[no label]'}: " + " | ".join(_row_values(prim, r)))
        if alt is not None:
            j = match[i]
            if j is None:
                diffs.append(f"{r.label or '[no label]'}: no matching row in {t.alternate}")
            else:
                av = _row_values(alt, alt.rows[j])
                if av != _row_values(prim, r):
                    diffs.append(f"{alt.rows[j].label or '[no label]'}: " + " | ".join(av))
    if alt is not None:
        acols = [_col_name(alt, i) for i in range(len(alt.columns))]
        lines.append(f"Alternate reading ({t.alternate}), columns: "
                     f"{alt.label_header or 'row label'} | " + " | ".join(acols))
        unmatched = set(range(len(alt.rows))) - {j for j in match if j is not None}
        for j in sorted(unmatched):
            diffs.append(f"{alt.rows[j].label or '[no label]'}: "
                         + " | ".join(_row_values(alt, alt.rows[j])) + " (no matching row)")
        if diffs:
            lines.append(f"Alternate reading rows that differ ({len(diffs)}):")
            lines.extend(diffs)
        else:
            lines.append("Alternate reading: same values in every matched row")
    # OCR / text-layer words of the region that the rows above do not contain
    present = "\n".join(lines).lower()
    loose = [w for w in block.words if w.lower() not in present]
    if loose:
        lines.append("Other text in the table region (not placed in rows): " + " ".join(loose))
    out = [_mk(ticket_id, part_id, part_sha, f"{block.block_id}:table", kind=K_TABLE,
               text="\n".join(lines), provenance=block.provenance, document_key=doc.document_key,
               page=page, bbox=block.bbox, quality_class=t.quality_class, flags=flags,
               meta=dict(base_meta, n_rows=len(prim.rows), alternate_differs=len(diffs)))]
    whole_id = out[0].chunk_id
    for i, r in enumerate(prim.rows):
        rl = [f"Table row: {r.label or '[no label]'}",
              f"Table: {t.title or 'untitled'} ({t.table_key}), {_page_ref(page)}",
              f"Quality: {t.quality_class}; reading {t.primary}",
              f"Unit: {unit_txt}"]
        if section:
            rl.insert(2, section)
        for c, cell in enumerate(r.cells):
            rl.append(f"{_col_name(prim, c)}: {_cell_text(cell)}")
        alt_vals = None
        if alt is not None:
            j = match[i]
            if j is None:
                rl.append(f"Alternate reading ({t.alternate}): no matching row")
            else:
                ar = alt.rows[j]
                av = _row_values(alt, ar)
                if av != _row_values(prim, r):
                    alt_vals = {"label": ar.label, "values": av,
                                "columns": [_col_name(alt, c) for c in range(len(ar.cells))]}
                    rl.append(f"Alternate reading ({t.alternate}), row {ar.label or '[no label]'}: "
                              + "; ".join(f"{_col_name(alt, c)}: {v}" for c, v in enumerate(av)))
        rflags = flags + list(r.flags)
        out.append(_mk(ticket_id, part_id, part_sha, f"{block.block_id}:row{i}", kind=K_TABLE_ROW,
                       text="\n".join(rl), provenance=block.provenance,
                       document_key=doc.document_key, page=page, bbox=block.bbox,
                       quality_class=t.quality_class, flags=rflags,
                       meta=dict(base_meta, row_index=i, row_label=r.label,
                                 table_chunk_id=whole_id, alternate_row=alt_vals,
                                 cells=[{"column": _col_name(prim, c), "raw": cell.raw,
                                         "value": cell.value, "kinds": cell.kinds}
                                        for c, cell in enumerate(r.cells)])))
    return out


def chart_chunk(ticket_id, part_id, part_sha, doc, page, block, heading_chain=None) -> Chunk:
    """A chart region: its page, the section it sits in (heading chain), its
    nearby caption and the OCR words inside it, so a question about a figure
    can find it by caption, section or page."""
    ch = block.chart or {}
    hc = list(heading_chain or [])
    lines = ([("Section: " + " > ".join(hc))] if hc else []) + \
        [f"Chart or image on {_page_ref(page)}, region {ch['region'] if 'region' in ch else '?'}: "
             f"{D.CHART_NOT_READ}.",
             f"Layout class: {block.label}."]
    if "caption" in ch and ch["caption"]:
        lines.append(f"Nearby caption: {ch['caption']}")
    else:
        lines.append("Nearby caption: none found")
    if block.text.strip():
        lines.append("OCR text found inside the region (not interpreted, layout order not "
                     "guaranteed): " + " ".join(block.text.split()))
    return _mk(ticket_id, part_id, part_sha, f"{block.block_id}:chart", kind=K_CHART,
               text="\n".join(lines), provenance=block.provenance, document_key=doc.document_key,
               page=page, bbox=block.bbox, quality_class=None, flags=["chart_not_read"],
               meta={"block_id": block.block_id, "chart": ch, "heading_chain": hc})


_SENT_RE = re.compile(r"(?<=[.!?;:])\s+(?=[\"'(\[]?[A-Z0-9£$€])")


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


def document_chunks(ticket_id: str, part_id: str, part_sha: str, doc: D.Document, embedder,
                    *, token_limit: int = DEFAULT_PROSE_TOKEN_LIMIT) -> tuple[list[Chunk], dict]:
    """Chunks for one document, plus a report of blocks not chunked and why."""
    chunks: list[Chunk] = []
    skipped: list[dict] = []
    doc_heading: str | None = None
    section: str | None = None
    pending_heading: tuple[D.Page, D.Block] | None = None

    def chain() -> list[str]:
        return [h for h in (doc_heading, section) if h]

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

    for page, b in doc.blocks():
        if b.kind == D.KIND_HEADING:
            one_line = " ".join(b.text.split())
            if b.label in CAPTION_LABELS:
                chunks.append(_mk(ticket_id, part_id, part_sha, f"{b.block_id}:caption",
                                  kind=K_HEADING, text=b.text, provenance=b.provenance,
                                  document_key=doc.document_key, page=page, bbox=b.bbox,
                                  flags=b.flags, meta={"block_id": b.block_id, "label": b.label,
                                                       "heading_chain": chain()}))
                continue
            flush_heading()
            if b.label in DOC_HEADING_LABELS:
                doc_heading, section = one_line, None
            else:
                section = one_line
            pending_heading = (page, b)
            continue
        if b.kind == D.KIND_PARAGRAPH:
            if pending_heading is not None and pending_heading[0].physical != page.physical:
                flush_heading()          # a heading keeps a chunk on its own page
            pending_heading = None
            hc = chain()
            prefix = ("Section: " + " > ".join(hc) + "\n") if hc else ""
            text = prefix + b.text
            chunks.append(_mk(ticket_id, part_id, part_sha, f"{b.block_id}:para", kind=K_PARAGRAPH,
                              text=text, provenance=b.provenance, document_key=doc.document_key,
                              page=page, bbox=b.bbox, flags=b.flags,
                              meta={"block_id": b.block_id, "label": b.label, "heading_chain": hc,
                                    "raw_text": b.text, "split": None}))
            continue
        if b.kind == D.KIND_TABLE:
            chunks.extend(table_chunks(ticket_id, part_id, part_sha, doc, page, b, chain()))
            continue
        if b.kind == D.KIND_CHART:
            chunks.append(chart_chunk(ticket_id, part_id, part_sha, doc, page, b, chain()))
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
        for gi, g in enumerate(groups):
            piece = " ".join(sents[i] for i in g)
            pc = _mk(ticket_id, part_id, part_sha, f"{c.meta['local_key']}:s{gi}", kind=K_PARAGRAPH,
                     text=prefix + piece, provenance=c.provenance, document_key=c.document_key,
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
