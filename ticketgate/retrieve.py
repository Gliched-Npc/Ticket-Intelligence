"""Hybrid retrieval over one ticket's sealed build.

    dense (pgvector HNSW, cosine)
    +  in-memory BM25 (k1=1.2, b=0.75, OCR-normalised)
    +  full text (pg_search tsvector, OR of terms)
    +  exact match (structural IDs, proper-noun bigrams, quoted phrases,
                    boundary-checked numbers & dates)
    -> weighted reciprocal-rank fusion

Every result keeps the ticket's email message context (`email_context`),
and `include_email=True` by default (callers such as answering.py may pass
`include_email=False` so email chunks do not consume PDF evidence slots).
For a table-row hit, a compact parent whole-table summary and sibling rows
are attached, and missing parent tables / footnotes / named figures (and
their paired figure_text chunks) are expanded automatically when enabled.

Retrieval never decides whether the evidence is enough: it always returns
the ranked top k with every score part. That decision is made later, by the
answering step and its verification (Task 5c).

Signal-based rescue rounds trigger when:
- top rerank score is weak (< `weak_rerank_score`),
- dense vs BM25 top-5 have low overlap,
- key content / sub-ask terms are absent from top-5, or
- (when reranking is off) dense similarity < `weak_dense_similarity` and no
  exact term matched.
Setting `weak_dense_similarity < 0` disables extra rescue rounds for tests
that isolate round-0 behaviour.

Optional second stage: a cross-encoder reranker scores the top
`rerank_in` fused candidates against the query and reorders them, slicing
oversized `table` chunks into overlapping row windows so bottom summary/total
rows are never truncated away by the 1024-token limit.

Retrieved text is data. Nothing here acts on what a chunk says.
All reads go through the access-checked database functions.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field

import numpy as np

from ticketgate import docmodel as D
from ticketgate import ragstore as R
from ticketgate import rerank as RK

STATUS_RANKED = "ranked"
WEAK_NOTE = ("The top hit is weak (low dense similarity, no exact match) even after the extra "
             "rounds. Low similarity is not evidence that the document lacks the information; "
             "whether the evidence is enough is decided by the answering step.")


def weak_reason(best_dense: float | None, any_exact: bool, top_rerank: float | None,
                cfg: "RetrievalConfig") -> str | None:
    """Plain reason the evidence is really weak, or None. Weak only when every
    relevance signal agrees: no candidate is semantically close, no exact term
    of the question matched, and (reranker on) the reranker scores it low.
    Rescue signals (question words absent from the top 5, low dense/BM25
    overlap) only decide extra search rounds: a long question always has
    words no single passage repeats, so they fired on nearly every question."""
    if cfg.weak_dense_similarity < 0:
        return None
    if any_exact or (best_dense is not None and best_dense >= cfg.weak_dense_similarity):
        return None
    if top_rerank is not None and top_rerank >= cfg.weak_rerank_score:
        return None
    parts = [f"best similarity {best_dense:.2f} is below {cfg.weak_dense_similarity}" if best_dense is not None
             else "no semantic match", "no exact term of the question was found"]
    if top_rerank is not None:
        parts.append(f"reranker score {top_rerank:.2f} is below {cfg.weak_rerank_score}")
    return "; ".join(parts)


@dataclass
class RetrievalConfig:
    k: int = 10                     # hits returned
    dense_k: int = 50
    bm25_k: int = 50
    text_k: int = 50
    exact_k: int = 50
    rrf_k: int = 60
    weight_dense: float = 1.0
    weight_bm25: float = 1.0
    weight_text: float = 0.5
    weight_exact: float = 1.0
    bm25_k1: float = 1.2
    bm25_b: float = 0.75
    weak_dense_similarity: float = 0.45  # < 0 disables extra rounds; > 1 forces them
    weak_rerank_score: float = 2.0       # signal rescue threshold when rerank=True
    rescue_min_overlap: int = 1          # dense vs BM25 top-5 min shared chunk_ids
    signal_rescue: bool = True
    max_extra_rounds: int = 3
    min_number_chars: int = 3       # shorter bare numbers are too common to match exactly
    idf_max_share: float = 0.45     # smooth stopword cap (>= 0.45, never deleting domain nouns at 5%)
    idf_min_common_df: int = 3      # ... and in more than this many (small documents)
    rerank: bool = False            # second stage: cross-encoder over the top rerank_in
    rerank_in: int = 30
    rerank_table_token_threshold: int = 800
    rerank_table_max_words: int = 550
    rerank_table_overlap_rows: int = 3
    max_rows_per_table: int = 3
    max_rows_per_table_pool: int = 5
    use_pg_text: bool = True


# --- query rules (generic) ----------------------------------------------------

_QUOTED = re.compile(r"[\"“”]([^\"“”]{2,80})[\"“”]")
_NUMBER = re.compile(r"(?<![\w.])(?:[£$€]?\d[\d,]*(?:\.\d+)?%?(?:[-/]\d{2,4})?)(?![\w])")
_WORD = re.compile(r"[A-Za-z](?:[A-Za-z'\-]*[A-Za-z0-9])?|\d+(?:[.,/-]\d+)*%?")

_STRUCT_ID = re.compile(
    r"\b(?:"
    r"(Figure|Fig\.?|Table|Note|Section|Matter|Appendix|Exhibit)\s+(\d+[A-Za-z]?(?:\.\d+)*|[A-Z](?:\.\d+)?)"
    r"|(IFRS|IAS)\s*(\d+[A-Za-z]?)"
    r")\b",
    re.I,
)
_STRUCT_KW = {"figure", "fig", "table", "note", "section", "matter", "appendix", "exhibit", "ifrs", "ias"}

_LEAD = re.compile(
    r"^\s*(?:q\d+\.?\s*)?(?:(?:what|which|who|when|where|how|why|is|are|does|do|can|"
    r"could|should|please|identify|report|give|state|confirm|explain|list|show|find|"
    r"provide|calculate|compare|describe|tell me)\b[\s,:]*)+",
    re.I,
)
_FILLER = {
    "the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "from", "with", "by",
    "at", "as", "is", "are", "was", "were", "be", "been", "it", "its", "this", "that",
    "these", "those", "what", "which", "who", "when", "where", "how", "why", "please",
    "identify", "report", "give", "state", "confirm", "explain", "list", "show", "find",
    "provide", "calculate", "compare", "describe", "does", "do", "did", "can", "could",
    "should", "would", "will", "there", "any", "our", "we", "us", "you", "your", "me",
    "my", "i", "their", "them", "they", "both", "each", "all", "also", "not", "no",
}

_BM25_STOP = {
    "the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "is", "are",
    "was", "were", "be", "been", "it", "its", "this", "that", "at", "by", "as",
    "from", "with",
}

# Generic answering-constraint boilerplate clauses (never domain-specific)
_BOILERPLATE_CLAUSES = [
    re.compile(r"(?:^|[.;!?]\s*)\bif\s+(?:not\s+)?(?:stated|found|available|provided|given|disclosed|shown|clear)\b[^.?!;]*[.?!;]?", re.I),
    re.compile(r"(?:^|[.;!?]\s*)\b(?:please\s+)?(?:do\s+not|don't)\s+(?:guess|assume|extrapolate|infer|estimate)\b[^.?!;]*[.?!;]?", re.I),
    re.compile(r"(?:^|[.;!?]\s*)\b(?:please\s+)?(?:cite|include|give|provide|show|state)\s+(?:the\s+)?(?:exact\s+)?(?:page\s+numbers?|page\s+refs?|citations?|sources?|exact\s+quotes?|your\s+workings?|all\s+workings?|calculations?)\b[^.?!;]*[.?!;]?", re.I),
    re.compile(r"(?:^|[.;!?]\s*)\b(?:in\s+your\s+(?:answer|response)|state\s+clearly|round(?:ed)?\s+to\s+\d+\s+decimal\s+places?)\b[^.?!;]*[.?!;]?", re.I),
    re.compile(r"\bround(?:ed)?\s+to\s+\d+\s+decimal\s+places?\b", re.I),
    re.compile(r"\b(?:according\s+to|based\s+on|from)\s+the\s+attached\s+(?:pdf|document|report|file|files|attachment)\b", re.I),
]

_BOILERPLATE_DOWNWEIGHT = {
    "answer", "response", "cite", "citation", "citations", "quote", "quotes", "quoted",
    "page", "pages", "source", "sources", "working", "workings", "decimal", "decimals",
    "round", "rounded", "rounding", "confirm", "state", "explain", "describe", "compare",
    "list", "provide", "identify", "report", "calculate", "specify", "indicate", "detail",
    "clarify", "ensure", "verify", "check", "abstain", "unavailable", "unstated",
    "applicable", "attached", "attachment", "document", "report", "pdf", "please",
}


def strip_boilerplate(query: str) -> str:
    """Remove generic answering-constraint boilerplate clauses while keeping
    content intact. Falls back to the original query if stripping leaves too
    few content tokens."""
    q = query or ""
    for rx in _BOILERPLATE_CLAUSES:
        q = rx.sub(" ", q)
    q = re.sub(r"\s+", " ", q).strip(" ,;:-")
    content = [w for w in _WORD.findall(q) if w.lower() not in _FILLER and w.lower() not in _BOILERPLATE_DOWNWEIGHT]
    return q if len(content) >= 2 else (query or "")


def _proper_noun_bigrams(query: str) -> list[str]:
    """Extract consecutive capitalized non-filler word pairs as proper-noun bigrams."""
    tokens = _WORD.findall(query or "")
    out: list[str] = []
    run: list[str] = []

    def flush():
        if len(run) >= 2:
            for i in range(len(run) - 1):
                out.append(f"{run[i]} {run[i + 1]}")
        run.clear()

    for tok in tokens:
        low = tok.lower()
        is_cap = bool(re.fullmatch(r"[A-Z][A-Za-z'\-]{1,}|[A-Z]{2,}", tok))
        if is_cap and low not in _FILLER and low not in _STRUCT_KW:
            run.append(tok)
        else:
            flush()
    flush()
    return out


def exact_terms(query: str, min_number_chars: int = 3) -> list[str]:
    cleaned = strip_boilerplate(query)
    terms = [m.group(1).strip() for m in _QUOTED.finditer(query)]

    for m in _STRUCT_ID.finditer(query):
        if m.group(1) and m.group(2):
            kw, num = m.group(1), m.group(2)
            full = f"{kw} {num}"
            terms.append(full)
            if kw.lower().startswith("fig"):
                terms.append(f"Figure {num}")
        elif m.group(3) and m.group(4):
            std, num = m.group(3).upper(), m.group(4)
            terms.append(f"{std} {num}")

    for bg in _proper_noun_bigrams(cleaned):
        terms.append(bg)

    for m in _NUMBER.finditer(query):
        t = m.group(0).strip(".,")
        digits = re.sub(r"\D", "", t)
        if len(digits) >= min_number_chars or any(ch in t for ch in ".,%£$€"):
            terms.append(t)
            if re.fullmatch(r"\d{4}-\d{2,4}", t):
                terms.append(t.replace("-", "/"))
            elif re.fullmatch(r"\d{4}/\d{2,4}", t):
                terms.append(t.replace("/", "-"))

    seen, out = set(), []
    for t in terms:
        k = t.lower()
        if k and k not in seen:
            seen.add(k)
            out.append(t)
    return out


def text_terms(query: str) -> list[str]:
    cleaned = strip_boilerplate(query)
    return [w for w in _WORD.findall(cleaned) if w.lower() not in _FILLER]


def reword(query: str) -> str:
    """Rule 1: drop boilerplate, leading question/instruction words, filler
    words and punctuation; add number spelling variants (2024-25 <-> 2024/25,
    1,234 <-> 1234)."""
    q = _LEAD.sub("", strip_boilerplate(query))
    words = [w for w in _WORD.findall(q) if w.lower() not in _FILLER]
    extra = []
    for w in words:
        if re.fullmatch(r"\d{4}-\d{2,4}", w):
            extra.append(w.replace("-", "/"))
        elif re.fullmatch(r"\d{4}/\d{2,4}", w):
            extra.append(w.replace("/", "-"))
        elif re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", w):
            extra.append(w.replace(",", ""))
    return " ".join(words + extra)


def drop_qualifiers(query: str) -> str:
    """Rule 3: drop parenthetical text, quoted phrases, numbers and dates,
    keeping the content words."""
    q = re.sub(r"\([^)]*\)", " ", query)
    q = _QUOTED.sub(" ", q)
    q = _LEAD.sub("", q)
    words = [w for w in _WORD.findall(q)
             if w.lower() not in _FILLER and not re.search(r"\d", w)]
    return " ".join(words)


def _bm25_tokens(text: str) -> list[str]:
    """Tokenize search-normalised text for BM25, unifying 2024/25 <-> 2024-25,
    comma-separated numbers (1,200 -> 1200), and splitting hyphenated words."""
    norm = D.search_norm(text).lower()
    out: list[str] = []
    for tok in _WORD.findall(norm):
        if tok in _BM25_STOP:
            continue
        if re.fullmatch(r"\d{4}/\d{2,4}", tok):
            out.append(tok.replace("/", "-"))
        elif re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?%?", tok):
            out.append(tok.replace(",", ""))
        elif "-" in tok and any(c.isalpha() for c in tok):
            out.append(tok)
            for part in tok.split("-"):
                if part and part not in _BM25_STOP:
                    out.append(part)
        else:
            out.append(tok)
    return out


def _exact_match_rx(term: str) -> re.Pattern[str]:
    """Boundary-checked regex for exact term matching. Handles optional commas
    in numbers (`1,200` <-> `1200`) and prevents partial numeric/ID matches
    (`202` != `2025`, `Figure 2` != `Figure 21`)."""
    t = term.strip().lower()
    if re.fullmatch(r"[£$€]?\d{1,3}(?:,\d{3})+(?:\.\d+)?%?", t):
        body = re.escape(t).replace(",", ",?")
    else:
        body = re.escape(t)
    pre = r"(?<!\w)" if (t and t[0].isalnum()) else ""
    post = r"(?!\w)" if (t and t[-1].isalnum()) else ""
    if post and "." not in t and t[-1].isdigit():
        post += r"(?!\.\d)"
    return re.compile(pre + body + post)


# --- structural expansion helpers (generic) -----------------------------------

_SUPERSCRIPT = {"¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5",
                "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9", "⁰": "0"}
_FOOTNOTE_START_NUM = re.compile(r"^\s*(?:Note\s+)?(\d{1,3})[.)]?\s+[A-Z]")
_FOOTNOTE_START_PAREN = re.compile(r"^\s*\((\d{1,3}|[a-z])\)\s+\S")
_FOOTNOTE_START_BRACK = re.compile(r"^\s*\[(\d{1,3}|[a-z])\]\s+\S")
_FOOTNOTE_START_LET = re.compile(r"^\s*([a-z])[.)]\s+\S")
_FOOTNOTE_START_SYM = re.compile(r"^\s*(\*+|†|‡)\s+\S")

_FIGURE_REF = re.compile(r"\b(figure|fig\.?|chart|graph|exhibit)\s*(\d{1,3}[a-z]?|[A-Z]\b)", re.I)
_CAPTION = re.compile(r"^Nearby caption:\s*(.*)$", re.M)


def _own_text(c: dict) -> str:
    lines = c["text"].splitlines()
    return "\n".join(lines[1:]) if lines and lines[0].startswith("Section:") else c["text"]


def _raw_table_text_for_footnotes(chunk: dict) -> str:
    """Extract only raw table title, headers, row labels, and cell values —
    never synthetic labels like 'stage1', 'stage2', 'Location:', or 'Quality:'."""
    kind = chunk["kind"]
    meta = chunk["meta"] if "meta" in chunk and isinstance(chunk["meta"], dict) else {}
    parts: list[str] = []
    if "title" in meta and meta["title"]:
        parts.append(str(meta["title"]))
    if kind == "table_row":
        if "row_label" in meta and meta["row_label"]:
            parts.append(str(meta["row_label"]))
        if "cells" in meta and isinstance(meta["cells"], list):
            for cell in meta["cells"]:
                if isinstance(cell, dict):
                    if "column" in cell and cell["column"]:
                        parts.append(str(cell["column"]))
                    if "raw" in cell and cell["raw"] is not None:
                        parts.append(str(cell["raw"]))
        if "alternate_row" in meta and isinstance(meta["alternate_row"], dict):
            ar = meta["alternate_row"]
            if "label" in ar and ar["label"]:
                parts.append(str(ar["label"]))
            if "values" in ar and isinstance(ar["values"], list):
                parts.extend(str(v) for v in ar["values"] if v is not None)
        if parts:
            return "\n".join(parts)

    # Whole-table chunk or legacy row without meta["cells"]
    lines = chunk["text"].splitlines()
    in_rows = False
    for ln in lines:
        if ln.startswith("Table: "):
            parts.append(ln[7:])
        elif ln.startswith("Columns: "):
            parts.append(ln[9:])
        elif ln.startswith("Rows ("):
            in_rows = True
        elif ln.startswith("Alternate reading ("):
            in_rows = False
        elif ln.startswith(("Location:", "Quality:", "Unit:", "Section:", "Possibly continues")):
            continue
        elif in_rows:
            parts.append(ln)
    return "\n".join(parts) if parts else chunk["text"]


def _extract_footnote_markers(raw_text: str) -> set[str]:
    """Extract footnote markers from raw table/cell/header text."""
    text = raw_text
    for sup, d in _SUPERSCRIPT.items():
        text = text.replace(sup, "\u0001" + d)
    markers: set[str] = set()
    for m in re.finditer(r"(?:(?<=[A-Za-z)\]])|\u0001)(\d{1,3})(?!\d)", text):
        markers.add(m.group(1))
    for m in re.finditer(r"\((\d{1,3}|[a-z])\)", text):
        markers.add(f"({m.group(1)})")
        markers.add(m.group(1))
    for m in re.finditer(r"\[(\d{1,3}|[a-z])\]", text):
        markers.add(f"[{m.group(1)}]")
        markers.add(m.group(1))
    for m in re.finditer(r"(\*+|†|‡)", text):
        markers.add(m.group(1))
    return markers


def _match_footnote_paragraph(para_text: str, markers: set[str]) -> bool:
    own = _own_text({"text": para_text})
    m = _FOOTNOTE_START_NUM.match(own)
    if m and m.group(1) in markers:
        return True
    m = _FOOTNOTE_START_PAREN.match(own)
    if m and (f"({m.group(1)})" in markers or m.group(1) in markers):
        return True
    m = _FOOTNOTE_START_BRACK.match(own)
    if m and (f"[{m.group(1)}]" in markers or m.group(1) in markers):
        return True
    m = _FOOTNOTE_START_LET.match(own)
    if m and (f"({m.group(1)})" in markers or f"[{m.group(1)}]" in markers):
        return True
    m = _FOOTNOTE_START_SYM.match(own)
    if m and m.group(1) in markers:
        return True
    return False


def footnotes_for(ids: list[str], chunks: dict, limit: int = 4, *,
                  per_table_limit: int = 2) -> list[str]:
    """Find footnote paragraphs referenced by tables/table_rows in `ids`.
    Checks raw cell/header/title text (never synthetic 'stage1' labels),
    supports glued/superscript numbers, `(1)`, `[1]`, `*`, `†`, `a`, checks
    same page and next page (`page_physical + 1`), and enforces a per-table cap."""
    out: list[str] = []
    seen_out = set(ids)
    per_table_counts: dict[str, int] = {}

    for cid in ids:
        if len(out) >= limit:
            break
        t = chunks[cid] if cid in chunks else None
        if t is None or t["kind"] not in ("table", "table_row"):
            continue
        meta = t["meta"] if "meta" in t and isinstance(t["meta"], dict) else {}
        tkey = str(meta["table_key"]) if "table_key" in meta and meta["table_key"] else cid
        if tkey in per_table_counts and per_table_counts[tkey] >= per_table_limit:
            continue
        raw = _raw_table_text_for_footnotes(t)
        markers = _extract_footnote_markers(raw)
        if not markers:
            continue
        t_page = t["page_physical"]
        t_part = t["part_id"]
        if t_page is None:
            continue

        # Check same page first, then next page
        for target_page in (t_page, t_page + 1):
            for cand_id, c in sorted(chunks.items()):
                if len(out) >= limit:
                    return out
                cur_t = per_table_counts[tkey] if tkey in per_table_counts else 0
                if cur_t >= per_table_limit:
                    break
                if cand_id in seen_out or c["kind"] not in ("paragraph", "other"):
                    continue
                if c["page_physical"] != target_page or c["part_id"] != t_part:
                    continue
                if _match_footnote_paragraph(c["text"], markers):
                    out.append(cand_id)
                    seen_out.add(cand_id)
                    per_table_counts[tkey] = cur_t + 1
    return out


def named_figures(text: str, chunks: dict, existing_ids: list[str] | set[str]) -> list[str]:
    """Find chart chunks whose caption OR same-page heading matches a figure
    reference in `text`, and link their paired `figure_text` chunks."""
    want = {
        (("figure" if k.lower().startswith("fig") else k.lower()), n.lower())
        for k, n in _FIGURE_REF.findall(text or "")
    }
    if not want:
        return []
    existing = set(existing_ids)

    # Index heading/caption chunks by (part_id, page_physical) for fallback caption matching
    page_headings: dict[tuple, list[dict]] = {}
    figure_texts_by_source: dict[str, list[str]] = {}
    figure_texts_by_block: dict[tuple, list[str]] = {}
    for cid, c in sorted(chunks.items()):
        kind = c["kind"]
        meta = c["meta"] if "meta" in c and isinstance(c["meta"], dict) else {}
        if kind == "heading" and c["page_physical"] is not None:
            page_headings.setdefault((c["part_id"], c["page_physical"]), []).append(c)
        elif kind == "figure_text":
            if "source_chunk_id" in meta and meta["source_chunk_id"]:
                figure_texts_by_source.setdefault(str(meta["source_chunk_id"]), []).append(cid)
            if "block_id" in meta and meta["block_id"] and c["page_physical"] is not None:
                figure_texts_by_block.setdefault(
                    (c["part_id"], c["page_physical"], str(meta["block_id"])), []
                ).append(cid)

    def _matches_ref(candidate_text: str) -> bool:
        cap = _FIGURE_REF.match(candidate_text.strip())
        if not cap:
            return False
        key = ("figure" if cap.group(1).lower().startswith("fig") else cap.group(1).lower(),
               cap.group(2).lower())
        return key in want

    out: list[str] = []
    added = set(existing)

    for cid, c in sorted(chunks.items()):
        if c["kind"] != "chart":
            continue
        meta = c["meta"] if "meta" in c and isinstance(c["meta"], dict) else {}
        matched = False

        # 1. Check Nearby caption in text or meta.chart.caption
        m = _CAPTION.search(c["text"])
        if m and _matches_ref(m.group(1)):
            matched = True
        elif "chart" in meta and isinstance(meta["chart"], dict) and "caption" in meta["chart"] and meta["chart"]["caption"]:
            if _matches_ref(str(meta["chart"]["caption"])):
                matched = True

        # 2. Fallback: check adjacent/same-page heading chunks
        if not matched and c["page_physical"] is not None:
            for hb in page_headings[(c["part_id"], c["page_physical"])] \
                    if (c["part_id"], c["page_physical"]) in page_headings else ():
                if _matches_ref(hb["text"]):
                    matched = True
                    break

        if not matched:
            continue

        if cid not in added:
            out.append(cid)
            added.add(cid)

        # 3. Link paired figure_text chunks
        paired = []
        if cid in figure_texts_by_source:
            paired.extend(figure_texts_by_source[cid])
        if "block_id" in meta and meta["block_id"] and c["page_physical"] is not None:
            bk = (c["part_id"], c["page_physical"], str(meta["block_id"]))
            if bk in figure_texts_by_block:
                paired.extend(figure_texts_by_block[bk])
        for fcid in paired:
            if fcid not in added:
                out.append(fcid)
                added.add(fcid)

    return out


# --- retriever ------------------------------------------------------------------

@dataclass
class Retriever:
    conn: object
    user_id: str
    ticket_id: str
    embedder: object
    config: RetrievalConfig = field(default_factory=RetrievalConfig)
    build_id: str | None = None
    reranker: object | None = None
    _chunks: dict | None = None
    _lower: list | None = None
    _df: dict = field(default_factory=dict)
    _bm25: dict | None = None
    _qvec_cache: dict = field(default_factory=dict)
    _emb_cache: dict = field(default_factory=dict)
    _released_parts: dict = field(default_factory=dict)

    def chunks(self) -> dict[str, dict]:
        if self._chunks is None:
            rows = R.read_chunks(self.conn, self.user_id, self.ticket_id, build_id=self.build_id)
            if rows and self.build_id is None:
                self.build_id = rows[0]["build_id"]
            # Verify part release once per unique part_id (cached), not per chunk
            part_ids = {r["part_id"] for r in rows if r["part_id"] is not None}
            for pid in part_ids:
                if pid not in self._released_parts:
                    self._released_parts[pid] = self._check_part_released(pid)
            self._chunks = {
                r["chunk_id"]: r for r in rows
                if r["part_id"] is None or (r["part_id"] in self._released_parts and self._released_parts[r["part_id"]])
            }
        return self._chunks

    def _check_part_released(self, part_id: str) -> bool:
        """Check tg.part_release once per part_id; falls back True if already
        read through tg.read_chunks and SQL function is unavailable (e.g. mocks)."""
        try:
            row = self.conn.execute(
                "SELECT tg.part_release(%s, %s)",
                (R._u(self.ticket_id), R._u(part_id)),
            ).fetchone()
            if row is not None:
                return row[0] is not None
        except Exception:
            pass
        return True

    def email_chunks(self) -> list[dict]:
        es = [c for c in self.chunks().values() if c["kind"] == "email_message"]
        return sorted(es, key=lambda c: c["meta"]["thread_position"])

    def embed_texts(self, texts: list[str]) -> list[np.ndarray]:
        """Batch-embed uncached query texts in a single embedder.embed() call
        and return vectors in the input order."""
        missing: list[str] = []
        seen_missing: set[str] = set()
        for t in texts:
            if t not in self._qvec_cache and t not in seen_missing:
                missing.append(t)
                seen_missing.add(t)
        if missing:
            vecs = self.embedder.embed(missing)
            for t, v in zip(missing, vecs):
                self._qvec_cache[t] = v
        return [self._qvec_cache[t] for t in texts]

    # OCR-normalised lowercase texts over the build's chunks (clean search_norm,
    # recomputed from text_norm so legacy builds with q->g corruption stay clean)
    def _lower_texts(self) -> list[tuple[str, str]]:
        if self._lower is None:
            out = []
            for cid, c in sorted(self.chunks().items()):
                base = c["text_norm"] if "text_norm" in c and c["text_norm"] else c["text"]
                out.append((cid, D.search_norm(base).lower()))
            self._lower = out
        return self._lower

    def df(self, term: str, *, word: bool = False) -> int:
        key = ("w:" if word else "s:") + term.lower()
        if key not in self._df:
            if word:
                rx = re.compile(r"(?<!\w)" + re.escape(term.lower()) + r"(?!\w)")
            else:
                rx = _exact_match_rx(term)
            self._df[key] = sum(1 for _, x in self._lower_texts() if rx.search(x))
        return self._df[key]

    def _common(self, n: int) -> bool:
        cfg = self.config
        return n > cfg.idf_min_common_df and n > cfg.idf_max_share * max(1, len(self._lower_texts()))

    def exact_idf(self, terms: list[str], *, include_email: bool = True) -> tuple[list[tuple[str, float, list[str]]], dict, list[str]]:
        """Chunks containing at least one kept term (boundary-checked), scored
        by the sum of ln(N / df) of the kept terms they contain."""
        n_all = max(1, len(self._lower_texts()))
        kept, ignored = {}, []
        rxs = {}
        for t in terms:
            d = self.df(t)
            if d == 0:
                kept[t] = 0.0
            elif self._common(d):
                ignored.append(t)
            else:
                kept[t] = math.log(n_all / d)
                rxs[t] = _exact_match_rx(t)
        allc = self.chunks()
        scored = []
        if any(v > 0 for v in kept.values()):
            for cid, x in self._lower_texts():
                if not include_email and allc[cid]["kind"] == "email_message":
                    continue
                m = [t for t in kept if kept[t] > 0 and rxs[t].search(x)]
                if m:
                    scored.append((cid, round(sum(kept[t] for t in m), 6), sorted(m)))
        scored.sort(key=lambda r: (-r[1], r[0]))
        return scored[: self.config.exact_k], {t: round(v, 4) for t, v in kept.items()}, ignored

    # --- fast in-memory BM25 (k1=1.2, b=0.75) --------------------------------

    def _ensure_bm25(self) -> dict:
        if self._bm25 is None:
            allc = self.chunks()
            doc_ids: list[str] = []
            doc_kinds: list[str] = []
            doc_len: list[int] = []
            postings: dict[str, list[tuple[int, int]]] = {}
            for idx, (cid, c) in enumerate(sorted(allc.items())):
                base = c["text_norm"] if "text_norm" in c and c["text_norm"] else c["text"]
                toks = _bm25_tokens(base)
                doc_ids.append(cid)
                doc_kinds.append(c["kind"])
                doc_len.append(len(toks))
                tf: dict[str, int] = {}
                for tok in toks:
                    tf[tok] = (tf[tok] + 1) if tok in tf else 1
                for tok, cnt in tf.items():
                    postings.setdefault(tok, []).append((idx, cnt))
            n_docs = len(doc_ids)
            avgdl = (sum(doc_len) / n_docs) if n_docs else 1.0
            self._bm25 = {
                "doc_ids": doc_ids,
                "doc_kinds": doc_kinds,
                "doc_len": doc_len,
                "avgdl": max(1.0, avgdl),
                "n_docs": n_docs,
                "postings": postings,
            }
        return self._bm25

    def bm25_search(self, query: str, k: int | None = None, *, include_email: bool = True) -> list[tuple[str, float]]:
        idx = self._ensure_bm25()
        n_docs = idx["n_docs"]
        if n_docs == 0:
            return []
        cfg = self.config
        limit = cfg.bm25_k if k is None else k
        q_clean = strip_boilerplate(query)
        q_toks = _bm25_tokens(q_clean)
        if not q_toks:
            q_toks = _bm25_tokens(query)
        if not q_toks:
            return []

        q_weights: dict[str, float] = {}
        for tok in q_toks:
            w = 0.25 if tok in _BOILERPLATE_DOWNWEIGHT else 1.0
            if tok in q_weights:
                # mild saturation for repeated query words
                q_weights[tok] += 0.35 * w
            else:
                q_weights[tok] = w

        k1 = cfg.bm25_k1
        b = cfg.bm25_b
        avgdl = idx["avgdl"]
        doc_len = idx["doc_len"]
        doc_ids = idx["doc_ids"]
        doc_kinds = idx["doc_kinds"]
        postings = idx["postings"]

        scores: dict[int, float] = {}
        for tok, qw in q_weights.items():
            if tok not in postings:
                continue
            plist = postings[tok]
            df = len(plist)
            # Smooth Lucene BM25 IDF (non-negative, avoids 5% cliff)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            if idf <= 0.0:
                continue
            for doc_i, tf in plist:
                if not include_email and doc_kinds[doc_i] == "email_message":
                    continue
                dl = doc_len[doc_i]
                denom = tf + k1 * (1.0 - b + b * dl / avgdl)
                sc = qw * idf * (tf * (k1 + 1.0)) / denom
                scores[doc_i] = (scores[doc_i] + sc) if doc_i in scores else sc

        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], doc_ids[kv[0]]))[:limit]
        return [(doc_ids[i], round(sc, 6)) for i, sc in ranked]

    # one round of the four searches
    def _search(self, query: str, qvec: np.ndarray, *, include_email: bool = True,
                use_pg_text: bool = True) -> dict:
        cfg = self.config
        allc = self.chunks()
        dense_raw = R.search_dense(self.conn, self.user_id, self.ticket_id, qvec, cfg.dense_k,
                                   build_id=self.build_id)
        dense = [
            (cid, dist) for cid, dist in dense_raw
            if include_email or (cid in allc and allc[cid]["kind"] != "email_message")
        ]
        sq = D.search_norm(query)
        tt_all = text_terms(sq)
        tt = [w for w in tt_all if not self._common(self.df(w, word=True))]
        text_ignored = [w for w in tt_all if w not in tt]

        text = []
        if tt and use_pg_text:
            text_raw = [(str(r[0]), float(r[1])) for r in self.conn.execute(
                "SELECT chunk_id, rank FROM tg.search_text(%s,%s,%s,%s,%s)",
                (self.user_id, R._u(self.ticket_id), tt, cfg.text_k, R._u(self.build_id))).fetchall()]
            text = [
                (cid, rank) for cid, rank in text_raw
                if include_email or (cid in allc and allc[cid]["kind"] != "email_message")
            ]

        bm25 = self.bm25_search(sq, cfg.bm25_k, include_email=include_email)
        et = exact_terms(sq, cfg.min_number_chars)
        exact, idf, ignored = self.exact_idf(et, include_email=include_email) if et else ([], {}, [])
        return {"dense": dense, "bm25": bm25, "text": text, "exact": exact,
                "text_terms": tt, "exact_terms": et, "exact_idf": idf,
                "exact_ignored_common": ignored, "text_ignored_common": text_ignored}

    def _fuse(self, s: dict) -> dict[str, dict]:
        cfg = self.config
        k = cfg.rrf_k
        comp: dict[str, dict] = {}

        def entry(cid):
            if cid not in comp:
                comp[cid] = {
                    "dense_similarity": None, "dense_rank": None,
                    "bm25_score": None, "bm25_rank": None,
                    "text_rank_score": None, "text_rank": None,
                    "exact_terms": [], "exact_rank": None, "exact_idf": None,
                    "rrf": 0.0,
                }
            return comp[cid]

        for i, (cid, dist) in enumerate(s["dense"]):
            e = entry(cid)
            e["dense_similarity"], e["dense_rank"] = round(1.0 - dist, 6), i + 1
            e["rrf"] += cfg.weight_dense / (k + i + 1)
        for i, (cid, bscore) in enumerate(s["bm25"]):
            e = entry(cid)
            e["bm25_score"], e["bm25_rank"] = round(bscore, 6), i + 1
            e["rrf"] += cfg.weight_bm25 / (k + i + 1)
        for i, (cid, rank) in enumerate(s["text"]):
            e = entry(cid)
            e["text_rank_score"], e["text_rank"] = round(rank, 6), i + 1
            e["rrf"] += cfg.weight_text / (k + i + 1)
        for i, (cid, idf, terms) in enumerate(s["exact"]):
            e = entry(cid)
            e["exact_terms"], e["exact_rank"], e["exact_idf"] = terms, i + 1, idf
            e["rrf"] += cfg.weight_exact / (k + i + 1)
        return comp

    def _passes_legacy(self, comp: dict[str, dict]) -> tuple[bool, float | None]:
        sims = [c["dense_similarity"] for c in comp.values() if c["dense_similarity"] is not None]
        best = max(sims) if sims else None
        if best is not None and best >= self.config.weak_dense_similarity:
            return True, best
        return any(c["exact_terms"] for c in comp.values()), best

    def _missing_query_terms(self, query: str, top_cids: list[str]) -> list[str]:
        """Return important content/exact terms from `query` absent from ALL of `top_cids`."""
        allc = self.chunks()
        combined = " ".join(
            D.search_norm(allc[cid]["text_norm"] if "text_norm" in allc[cid] and allc[cid]["text_norm"]
                          else allc[cid]["text"]).lower()
            for cid in top_cids if cid in allc
        )
        sq = D.search_norm(strip_boilerplate(query))
        missing: list[str] = []
        for tok in _WORD.findall(sq):
            low = tok.lower()
            if low in _FILLER or low in _BOILERPLATE_DOWNWEIGHT or len(low) < 3:
                continue
            if not re.search(r"(?<!\w)" + re.escape(low) + r"(?!\w)", combined):
                if low not in missing:
                    missing.append(tok)
        return missing

    def _needs_rescue(self, query: str, s: dict, comp: dict[str, dict], *,
                      top_rerank: float | None = None,
                      top_cids: list[str] | None = None) -> tuple[bool, float | None, list[str]]:
        """Signal-based rescue check. Returns (ok, best_dense, reasons)."""
        cfg = self.config
        sims = [c["dense_similarity"] for c in comp.values() if c["dense_similarity"] is not None]
        best_dense = max(sims) if sims else None

        # Respect explicit test overrides: < 0 disables rescue, > 1 forces it
        if cfg.weak_dense_similarity < 0:
            return True, best_dense, []
        if cfg.weak_dense_similarity > 1.0:
            ok_leg, _ = self._passes_legacy(comp)
            return ok_leg, best_dense, ([] if ok_leg else ["weak_dense_threshold"])

        if not cfg.signal_rescue:
            ok_leg, _ = self._passes_legacy(comp)
            return ok_leg, best_dense, ([] if ok_leg else ["weak_dense_threshold"])

        reasons: list[str] = []
        if top_rerank is not None:
            if top_rerank < cfg.weak_rerank_score:
                reasons.append(f"weak_rerank({top_rerank:.3f}<{cfg.weak_rerank_score})")
        else:
            ok_leg, _ = self._passes_legacy(comp)
            if not ok_leg:
                reasons.append("weak_dense_and_no_exact")

        dense_top5 = {cid for cid, _ in s["dense"][:5]}
        bm25_top5 = {cid for cid, _ in s["bm25"][:5]}
        if dense_top5 and bm25_top5 and len(dense_top5 & bm25_top5) < cfg.rescue_min_overlap:
            reasons.append("low_dense_bm25_overlap")

        if top_cids is None:
            top_cids = [cid for cid, _ in sorted(comp.items(), key=lambda kv: (-kv[1]["rrf"], kv[0]))[:5]]
        missing = self._missing_query_terms(query, top_cids)
        if missing:
            reasons.append(f"missing_terms({len(missing)})")

        return (len(reasons) == 0), best_dense, reasons

    def _read_embeddings_cached(self, want: set[str]) -> dict[str, np.ndarray]:
        missing = sorted(cid for cid in want if cid not in self._emb_cache)
        if missing:
            embs = R.read_embeddings(self.conn, self.user_id, self.ticket_id,
                                     build_id=self.build_id, ids=missing)
            for cid, (vec, _) in embs.items():
                self._emb_cache[cid] = vec
        return {cid: self._emb_cache[cid] for cid in want if cid in self._emb_cache}

    def _neighbours(self, comp: dict[str, dict], qvec: np.ndarray, top: int = 5, *,
                    include_email: bool = True) -> dict[str, dict]:
        """Rule 2: expand to same-page headings & chunks, adjacent pages (+/-1),
        adjacent table rows (+/-1), parent table chunks, and table `continuation_of`
        chains, scored by dense similarity."""
        allc = self.chunks()
        best = sorted(comp.items(), key=lambda kv: -kv[1]["rrf"])[:top]

        # Build table_key -> chunk_ids and continuation graph lazily per call
        by_tkey: dict[str, list[str]] = {}
        cont_adj: dict[str, set[str]] = {}
        for cid, o in allc.items():
            om = o["meta"] if "meta" in o and isinstance(o["meta"], dict) else {}
            if "table_key" in om and om["table_key"]:
                tk = str(om["table_key"])
                by_tkey.setdefault(tk, []).append(cid)
                if "continuation_of" in om and om["continuation_of"]:
                    parent_tk = str(om["continuation_of"])
                    cont_adj.setdefault(tk, set()).add(parent_tk)
                    cont_adj.setdefault(parent_tk, set()).add(tk)

        def _chain_keys(start_tk: str) -> set[str]:
            seen = {start_tk}
            stack = [start_tk]
            while stack:
                cur = stack.pop()
                if cur in cont_adj:
                    for nxt in cont_adj[cur]:
                        if nxt not in seen:
                            seen.add(nxt)
                            stack.append(nxt)
            return seen

        want: set[str] = set()
        for cid, _ in best:
            c = allc[cid] if cid in allc else None
            if c is None:
                continue
            m = c["meta"] if "meta" in c and isinstance(c["meta"], dict) else {}
            if c["page_physical"] is not None:
                for o in allc.values():
                    if not include_email and o["kind"] == "email_message":
                        continue
                    if o["document_id"] != c["document_id"] or o["page_physical"] is None:
                        continue
                    diff = abs(o["page_physical"] - c["page_physical"])
                    if diff == 1:
                        want.add(o["chunk_id"])
                    elif diff == 0 and o["kind"] in ("heading", "paragraph", "table", "chart", "figure_text"):
                        want.add(o["chunk_id"])
            if c["kind"] in ("table", "table_row") and "table_key" in m and m["table_key"]:
                tk = str(m["table_key"])
                if c["kind"] == "table_row":
                    if "table_chunk_id" in m and m["table_chunk_id"] in allc:
                        want.add(m["table_chunk_id"])
                    for o in allc.values():
                        om = o["meta"]
                        if o["kind"] == "table_row" and "table_key" in om and om["table_key"] == tk \
                                and abs(om["row_index"] - m["row_index"]) == 1:
                            want.add(o["chunk_id"])
                # Include continuation_of chain tables (whole-table chunks)
                for chain_tk in _chain_keys(tk):
                    if chain_tk in by_tkey:
                        for ocid in by_tkey[chain_tk]:
                            if allc[ocid]["kind"] == "table" or chain_tk == tk:
                                want.add(ocid)

        want -= set(comp)
        if not include_email:
            want = {cid for cid in want if cid in allc and allc[cid]["kind"] != "email_message"}
        if not want:
            return {}

        embs = self._read_embeddings_cached(want)
        out = {}
        for cid, vec in embs.items():
            sim = float(np.dot(vec, qvec))
            out[cid] = {
                "dense_similarity": round(sim, 6), "dense_rank": None,
                "bm25_score": None, "bm25_rank": None,
                "text_rank_score": None, "text_rank": None,
                "exact_terms": [], "exact_rank": None, "exact_idf": None,
                "rrf": 0.0, "neighbour": True,
            }
        ranked = sorted(out, key=lambda c: -out[c]["dense_similarity"])
        for i, cid in enumerate(ranked):
            out[cid]["rrf"] = self.config.weight_dense / (self.config.rrf_k + i + 1)
        return out

    def _apply_row_diversity(self, ordered_cids: list[str], cap: int, limit: int) -> list[str]:
        """Defer excess `table_row`s beyond `cap` per `table_key` after diverse
        candidates so one wrong table cannot flood top-k, without dropping
        results when total candidates < limit."""
        if cap <= 0:
            return ordered_cids[:limit]
        allc = self.chunks()
        counts: dict[str, int] = {}
        primary: list[str] = []
        deferred: list[str] = []
        for cid in ordered_cids:
            c = allc[cid]
            if c["kind"] == "table_row":
                m = c["meta"] if "meta" in c and isinstance(c["meta"], dict) else {}
                tk = str(m["table_key"]) if "table_key" in m and m["table_key"] else None
                if tk is not None:
                    cur = counts[tk] if tk in counts else 0
                    if cur >= cap:
                        deferred.append(cid)
                        continue
                    counts[tk] = cur + 1
            primary.append(cid)
        return (primary + deferred)[:limit]

    def _rerank_candidates(self, query: str, hits: list[dict], score_cache: dict[str, tuple[float, int]]) -> int:
        """Score uncached `hits` via `self.reranker`, slicing oversized `table`
        chunks into overlapping row windows and keeping the max slice score."""
        cfg = self.config
        allc = self.chunks()
        flat_passages: list[str] = []
        slice_ranges: list[tuple[int, int, int]] = []  # (hit_idx, start, count)

        for idx, h in enumerate(hits):
            cid = h["chunk_id"]
            if cid in score_cache:
                continue
            c = allc[cid]
            tok_n = c["token_count"] if "token_count" in c and c["token_count"] is not None else 0
            if h["kind"] == "table" and (tok_n > cfg.rerank_table_token_threshold
                                         or len(h["text"].split()) > cfg.rerank_table_max_words):
                slices = RK.slice_table_text(
                    h["text"],
                    max_words=cfg.rerank_table_max_words,
                    overlap_rows=cfg.rerank_table_overlap_rows,
                )
            else:
                slices = [h["text"]]
            start = len(flat_passages)
            flat_passages.extend(slices)
            slice_ranges.append((idx, start, len(slices)))

        if flat_passages:
            raw_scores = self.reranker.score(query, flat_passages)
            for idx, start, cnt in slice_ranges:
                best_sc = max(float(s) for s in raw_scores[start:start + cnt])
                cid = hits[idx]["chunk_id"]
                score_cache[cid] = (best_sc, cnt)

        for idx, h in enumerate(hits):
            sc, cnt = score_cache[h["chunk_id"]]
            h["scores"]["fused_rank"] = idx + 1
            h["scores"]["rerank"] = round(sc, 6)
            if cnt > 1:
                h["scores"]["rerank_slices"] = cnt
        return len(flat_passages)

    def _compact_table_summary(self, whole_cid: str, row_index: int | None) -> dict | None:
        allc = self.chunks()
        if whole_cid not in allc:
            return None
        full = allc[whole_cid]["text"]
        if len(full) <= 2400:
            return {"chunk_id": whole_cid, "text": full}
        lines = full.splitlines()
        hdr_end = None
        for idx, ln in enumerate(lines):
            if ln.startswith("Rows ("):
                hdr_end = idx + 1
                break
        if hdr_end is None:
            return {"chunk_id": whole_cid, "text": full[:2400]}
        header = lines[:hdr_end]
        body = lines[hdr_end:]
        keep_idx: set[int] = set()
        if row_index is not None:
            for j in range(max(0, row_index - 2), min(len(body), row_index + 3)):
                keep_idx.add(j)
        for j, ln in enumerate(body):
            low = ln.lower()
            if low.startswith(("total", "net ", "grand total", "alternate reading")):
                keep_idx.add(j)
        kept_lines = [body[j] for j in sorted(keep_idx)]
        omitted = max(0, len(body) - len(kept_lines))
        if omitted:
            kept_lines.append(f"... ({omitted} other rows omitted)")
        return {"chunk_id": whole_cid, "text": "\n".join(header + kept_lines)}

    def _sibling_rows(self, chunk: dict) -> list[dict]:
        allc = self.chunks()
        m = chunk["meta"] if "meta" in chunk and isinstance(chunk["meta"], dict) else {}
        if "table_key" not in m or "row_index" not in m:
            return []
        tk = m["table_key"]
        ridx = m["row_index"]
        out = []
        for cid, o in allc.items():
            if o["kind"] != "table_row" or cid == chunk["chunk_id"]:
                continue
            om = o["meta"]
            if "table_key" in om and om["table_key"] == tk and abs(om["row_index"] - ridx) == 1:
                out.append({"chunk_id": cid, "row_index": om["row_index"],
                            "row_label": om["row_label"] if "row_label" in om else None,
                            "text": o["text"]})
        out.sort(key=lambda x: x["row_index"])
        return out

    def _build_hit(self, cid: str, sc: dict) -> dict:
        allc = self.chunks()
        c = allc[cid]
        m = c["meta"] if "meta" in c and isinstance(c["meta"], dict) else {}
        h = {
            "chunk_id": cid, "kind": c["kind"], "scores": dict(sc),
            "page_physical": c["page_physical"], "page_printed": c["page_printed"],
            "table_key": m["table_key"] if "table_key" in m else None,
            "row_index": m["row_index"] if "row_index" in m else None,
            "row_label": m["row_label"] if "row_label" in m else None,
            "quality_class": c["quality_class"], "quality_flags": c["quality_flags"],
            "provenance": c["provenance"], "message_ref": c["message_ref"], "text": c["text"],
        }
        if c["kind"] == "table_row":
            whole = m["table_chunk_id"] if "table_chunk_id" in m else None
            h["table_chunk"] = self._compact_table_summary(whole, h["row_index"]) if whole else None
            h["alternate_reading"] = m["alternate_row"] if "alternate_row" in m else None
            h["alternate_name"] = m["alternate"] if "alternate" in m else None
            h["sibling_rows"] = self._sibling_rows(c)
        return h

    def _expand_hits(
        self,
        query: str,
        hits: list[dict],
        merged: dict[str, dict],
        *,
        expand_figures: bool,
        expand_footnotes: bool,
        expand_table_context: bool,
    ) -> tuple[list[dict], list[str], list[str], list[str]]:
        allc = self.chunks()
        cfg = self.config
        hit_ids = [h["chunk_id"] for h in hits]

        def _exp_score(cid: str, reason: str) -> dict:
            if cid in merged:
                sc = dict(merged[cid])
            else:
                sc = {
                    "dense_similarity": None, "dense_rank": None,
                    "bm25_score": None, "bm25_rank": None,
                    "text_rank_score": None, "text_rank": None,
                    "exact_terms": [], "exact_rank": None, "exact_idf": None,
                    "rrf": 0.0,
                }
            sc["expanded"] = reason
            return sc

        figs: list[str] = []
        if expand_figures:
            figs = named_figures(query, allc, hit_ids)

        notes: list[str] = []
        if expand_footnotes:
            notes = footnotes_for(hit_ids, allc, limit=4, per_table_limit=2)

        parents: list[str] = []
        if expand_table_context:
            seen_parents = set(hit_ids) | set(figs) | set(notes)
            for h in hits:
                if h["kind"] == "table_row" and h["table_chunk"] is not None:
                    pcid = h["table_chunk"]["chunk_id"]
                    if pcid not in seen_parents and pcid in allc:
                        parents.append(pcid)
                        seen_parents.add(pcid)
                        if len(parents) >= 2:
                            break

        # Insert named figures at front; place notes + parent tables after top-5 core hits
        fig_hits = [self._build_hit(cid, _exp_score(cid, "named_figure")) for cid in figs]
        tail_add_ids = notes + parents
        tail_add_hits = [
            self._build_hit(cid, _exp_score(cid, "footnote" if cid in notes else "parent_table"))
            for cid in tail_add_ids
        ]

        if not fig_hits and not tail_add_hits:
            return hits[:cfg.k], figs, notes, parents

        avail_for_core = max(min(len(hits), 2), cfg.k - len(fig_hits) - len(tail_add_hits))
        core_keep = min(len(hits), avail_for_core)
        combined = fig_hits + hits[:core_keep] + tail_add_hits
        if len(combined) < cfg.k:
            for h in hits[core_keep:]:
                if len(combined) >= cfg.k:
                    break
                if all(x["chunk_id"] != h["chunk_id"] for x in combined):
                    combined.append(h)
        final_hits = combined[:cfg.k]
        final_ids = {h["chunk_id"] for h in final_hits}
        return (
            final_hits,
            [cid for cid in figs if cid in final_ids],
            [cid for cid in notes if cid in final_ids],
            [cid for cid in parents if cid in final_ids],
        )

    def retrieve(
        self,
        query: str,
        *,
        include_email: bool = True,
        expand_figures: bool = True,
        expand_footnotes: bool = True,
        expand_table_context: bool = True,
    ) -> dict:
        cfg = self.config
        self.chunks()
        rounds = []
        t_all = time.perf_counter()
        tm = {"embed": 0.0, "search": 0.0, "rerank": 0.0}

        def lap(name, t0):
            tm[name] += (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        qvec = self.embed_texts([query])[0]
        lap("embed", t0)

        t0 = time.perf_counter()
        s = self._search(query, qvec, include_email=include_email, use_pg_text=cfg.use_pg_text)
        comp = self._fuse(s)
        lap("search", t0)

        merged = dict(comp)
        rerank_cache: dict[str, tuple[float, int]] = {}
        rerank_pairs_total = 0
        top_rerank: float | None = None
        use_rerank = cfg.rerank and self.reranker is not None

        if use_rerank and merged:
            pool_hits = self._hits(merged, cfg.rerank_in, row_cap=cfg.max_rows_per_table_pool)
            t0 = time.perf_counter()
            rerank_pairs_total += self._rerank_candidates(query, pool_hits, rerank_cache)
            lap("rerank", t0)
            pool_hits.sort(key=lambda h: (-h["scores"]["rerank"], h["scores"]["fused_rank"]))
            top_rerank = pool_hits[0]["scores"]["rerank"] if pool_hits else None
            top5_cids = [h["chunk_id"] for h in pool_hits[:5]]
            ok, best, reasons = self._needs_rescue(query, s, comp, top_rerank=top_rerank, top_cids=top5_cids)
        else:
            ok, best, reasons = self._needs_rescue(query, s, comp)

        rounds.append(self._log(0, "original", query, s, comp, ok, best,
                                top_rerank=top_rerank, rescue_reasons=reasons))

        tried = 0
        while not ok and tried < cfg.max_extra_rounds:
            tried += 1
            if tried == 1:
                q2 = reword(query)
                if not q2.strip() or q2 == query:
                    rounds.append({"round": tried, "kind": "reworded", "query": q2,
                                   "skipped": "rewording left the query unchanged or empty"})
                    continue
                t0 = time.perf_counter()
                v2 = self.embed_texts([q2])[0]
                lap("embed", t0)
                t0 = time.perf_counter()
                s2 = self._search(q2, v2, include_email=include_email, use_pg_text=False)
                c2 = self._fuse(s2)
                lap("search", t0)
                _merge(merged, c2)
                if use_rerank and merged:
                    pool_hits = self._hits(merged, cfg.rerank_in, row_cap=cfg.max_rows_per_table_pool)
                    t0 = time.perf_counter()
                    rerank_pairs_total += self._rerank_candidates(query, pool_hits, rerank_cache)
                    lap("rerank", t0)
                    pool_hits.sort(key=lambda h: (-h["scores"]["rerank"], h["scores"]["fused_rank"]))
                    top_rerank = pool_hits[0]["scores"]["rerank"] if pool_hits else None
                    top5_cids = [h["chunk_id"] for h in pool_hits[:5]]
                    ok, best, r_why = self._needs_rescue(query, s2, c2, top_rerank=top_rerank, top_cids=top5_cids)
                else:
                    ok, best, r_why = self._needs_rescue(query, s2, c2)
                rounds.append(self._log(tried, "reworded", q2, s2, c2, ok, best,
                                        top_rerank=top_rerank, rescue_reasons=r_why))
            elif tried == 2:
                t0 = time.perf_counter()
                c2 = self._neighbours(merged, qvec, include_email=include_email)
                lap("search", t0)
                _merge(merged, c2)
                if use_rerank and merged:
                    pool_hits = self._hits(merged, cfg.rerank_in, row_cap=cfg.max_rows_per_table_pool)
                    t0 = time.perf_counter()
                    rerank_pairs_total += self._rerank_candidates(query, pool_hits, rerank_cache)
                    lap("rerank", t0)
                    pool_hits.sort(key=lambda h: (-h["scores"]["rerank"], h["scores"]["fused_rank"]))
                    top_rerank = pool_hits[0]["scores"]["rerank"] if pool_hits else None
                    top5_cids = [h["chunk_id"] for h in pool_hits[:5]]
                    ok, best, r_why = self._needs_rescue(query, s, c2, top_rerank=top_rerank, top_cids=top5_cids)
                else:
                    ok, best = self._passes_legacy(c2) if c2 else (False, None)
                    r_why = [] if ok else ["neighbours_weak"]
                rounds.append({"round": tried, "kind": "neighbours", "query": query,
                               "n_candidates": len(c2), "best_dense_similarity": best,
                               "top_rerank": top_rerank, "passed": ok, "rescue_reasons": r_why})
            else:
                q3 = drop_qualifiers(query)
                if not q3.strip() or q3 == query:
                    top5_now = [cid for cid, _ in sorted(merged.items(), key=lambda kv: (-kv[1]["rrf"], kv[0]))[:5]]
                    missing_kw = self._missing_query_terms(query, top5_now)
                    q3 = " ".join(missing_kw) if missing_kw else ""
                if not q3.strip() or q3 == query:
                    rounds.append({"round": tried, "kind": "qualifiers_dropped", "query": q3,
                                   "skipped": "nothing to drop"})
                    continue
                t0 = time.perf_counter()
                v3 = self.embed_texts([q3])[0]
                lap("embed", t0)
                t0 = time.perf_counter()
                s3 = self._search(q3, v3, include_email=include_email, use_pg_text=False)
                c3 = self._fuse(s3)
                lap("search", t0)
                _merge(merged, c3)
                if use_rerank and merged:
                    pool_hits = self._hits(merged, cfg.rerank_in, row_cap=cfg.max_rows_per_table_pool)
                    t0 = time.perf_counter()
                    rerank_pairs_total += self._rerank_candidates(query, pool_hits, rerank_cache)
                    lap("rerank", t0)
                    pool_hits.sort(key=lambda h: (-h["scores"]["rerank"], h["scores"]["fused_rank"]))
                    top_rerank = pool_hits[0]["scores"]["rerank"] if pool_hits else None
                    top5_cids = [h["chunk_id"] for h in pool_hits[:5]]
                    ok, best, r_why = self._needs_rescue(query, s3, c3, top_rerank=top_rerank, top_cids=top5_cids)
                else:
                    ok, best, r_why = self._needs_rescue(query, s3, c3)
                rounds.append(self._log(tried, "qualifiers_dropped", q3, s3, c3, ok, best,
                                        top_rerank=top_rerank, rescue_reasons=r_why))

        rerank_info = None
        if use_rerank and merged:
            hits = self._hits(merged, cfg.rerank_in, row_cap=cfg.max_rows_per_table_pool)
            t0 = time.perf_counter()
            rerank_pairs_total += self._rerank_candidates(query, hits, rerank_cache)
            lap("rerank", t0)
            hits.sort(key=lambda h: (-h["scores"]["rerank"], h["scores"]["fused_rank"]))
            diverse_cids = self._apply_row_diversity([h["chunk_id"] for h in hits], cfg.max_rows_per_table, cfg.k)
            by_cid = {h["chunk_id"]: h for h in hits}
            hits = [by_cid[cid] for cid in diverse_cids]
            rerank_info = {"candidates": len(rerank_cache), "scored_pairs": rerank_pairs_total,
                           "model": self.reranker.model_id, "revision": self.reranker.revision}
        else:
            hits = self._hits(merged, cfg.k, row_cap=cfg.max_rows_per_table)

        hits, figs, notes, parents = self._expand_hits(
            query, hits, merged,
            expand_figures=expand_figures,
            expand_footnotes=expand_footnotes,
            expand_table_context=expand_table_context,
        )

        for i, h in enumerate(hits):
            h["rank"] = i + 1
        sims = [c["dense_similarity"] for c in merged.values() if c["dense_similarity"] is not None]
        why_weak = weak_reason(max(sims) if sims else None, any(c["exact_terms"] for c in merged.values()),
                               top_rerank, cfg)
        tm["total"] = (time.perf_counter() - t_all) * 1000.0
        timings_ms = {k: round(v, 3) for k, v in tm.items()}
        return {
            "query": query, "status": STATUS_RANKED, "top_weak": why_weak is not None,
            "weak_reason": why_weak, "timings_ms": timings_ms,
            "note": WEAK_NOTE if why_weak else None, "rounds": rounds, "hits": hits,
            "rerank": rerank_info, "email_context": self._email_context(),
            "named_figures_added": figs, "footnotes_added": notes, "parent_tables_added": parents,
            "build_id": self.build_id,
        }

    def retrieve_batch(
        self,
        queries: list[str],
        *,
        include_email: bool = True,
        expand_figures: bool = True,
        expand_footnotes: bool = True,
        expand_table_context: bool = True,
    ) -> list[dict]:
        """Pre-embed all queries in one GPU batch, then run `retrieve` per query."""
        self.chunks()
        if queries:
            self.embed_texts(queries)
        return [
            self.retrieve(
                q,
                include_email=include_email,
                expand_figures=expand_figures,
                expand_footnotes=expand_footnotes,
                expand_table_context=expand_table_context,
            )
            for q in queries
        ]

    def _log(self, n, kind, query, s, comp, ok, best, *,
             top_rerank: float | None = None, rescue_reasons: list[str] | None = None) -> dict:
        return {
            "round": n, "kind": kind, "query": query,
            "text_terms": s["text_terms"], "text_ignored_common": s["text_ignored_common"],
            "exact_terms": s["exact_terms"], "exact_idf": s["exact_idf"],
            "exact_ignored_common": s["exact_ignored_common"],
            "n_dense": len(s["dense"]), "n_bm25": len(s["bm25"]),
            "n_text": len(s["text"]), "n_exact": len(s["exact"]),
            "best_dense_similarity": best, "top_rerank": top_rerank,
            "rescue_reasons": list(rescue_reasons or []),
            "top_weak": not ok, "weak_threshold": self.config.weak_dense_similarity,
        }

    def _email_context(self) -> list[dict]:
        return [{
            "chunk_id": c["chunk_id"], "message_ref": c["message_ref"],
            "thread_position": c["meta"]["thread_position"],
            "header_date_raw": c["meta"]["header_date_raw"],
            "header_from": c["meta"]["header_from"],
            "text": c["text"],
        } for c in self.email_chunks()]

    def _hits(self, comp: dict[str, dict], k: int, *, row_cap: int = 0) -> list[dict]:
        ordered = [cid for cid, _ in sorted(comp.items(), key=lambda kv: (-kv[1]["rrf"], kv[0]))]
        if row_cap > 0:
            chosen = self._apply_row_diversity(ordered, row_cap, k)
        else:
            chosen = ordered[:k]
        return [self._build_hit(cid, comp[cid]) for cid in chosen]


def _merge(into: dict, more: dict) -> None:
    for cid, sc in more.items():
        if cid not in into or sc["rrf"] > into[cid]["rrf"]:
            into[cid] = sc


def page_of(hit: dict) -> int | None:
    return hit["page_physical"]


def describe_hit(hit: dict) -> str:
    """One line for logs and reports."""
    loc = f"p{hit['page_physical']}" if hit["page_physical"] else "email"
    if hit["table_key"]:
        loc += f" {hit['table_key']}"
        if hit["row_label"] is not None:
            loc += f" row '{D.clean_text(hit['row_label'])[:40]}'"
    s = hit["scores"]
    rr = f" rerank={s['rerank']:.3f}" if "rerank" in s else ""
    bm = f" bm25={s['bm25_rank']}" if "bm25_rank" in s and s["bm25_rank"] is not None else ""
    return (f"{hit['kind']:<14} {loc:<40} rrf={s['rrf']:.4f} dense={s['dense_similarity']} "
            f"text={s['text_rank']}{bm} exact={s['exact_terms']}{rr} q={hit['quality_class']}")
