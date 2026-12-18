"""Wave A retrieval & rerank unit tests (no database, no GPU required)."""

from __future__ import annotations

import uuid

import numpy as np

from ticketgate import docmodel as D
from ticketgate import ragstore as R
from ticketgate import rerank as RK
from ticketgate import retrieve as RT
from ticketgate.embedding import HashEmbedder


def _uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, seed))


def _chunk(
    cid: str,
    text: str,
    *,
    kind: str = "paragraph",
    page: int | None = 1,
    part_id: str | None = None,
    doc_id: str | None = None,
    meta: dict | None = None,
    token_count: int | None = None,
) -> dict:
    return {
        "build_id": _uid("build"),
        "chunk_id": cid,
        "document_id": doc_id or (_uid("doc") if kind != "email_message" else None),
        "message_ref": _uid("msg") if kind == "email_message" else None,
        "part_id": part_id or _uid("part1"),
        "part_sha256": "a" * 64,
        "page_physical": page,
        "page_printed": str(page) if page is not None else None,
        "bbox": [0.0, 0.0, 100.0, 20.0],
        "kind": kind,
        "text": text,
        "text_norm": D.clean_text(text),
        "text_sha256": D.sha256_text(text),
        "token_count": token_count if token_count is not None else len(text.split()),
        "quality_class": "stage1_only" if kind in ("table", "table_row") else None,
        "quality_flags": [],
        "provenance": "ocr" if kind != "email_message" else "email",
        "meta": meta or {},
        "has_tsv": True,
        "text_search": D.search_norm(text),
    }


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    """In-memory stand-in for psycopg connection exercising Retriever without Postgres."""

    def __init__(self, chunks: list[dict], embedder: HashEmbedder, *, part_release_fn=None):
        self.chunks = chunks
        self.by_id = {c["chunk_id"]: c for c in chunks}
        self.embedder = embedder
        self.vecs = {
            c["chunk_id"]: embedder.embed([c["text"]])[0]
            for c in chunks
        }
        self.sql_log: list[str] = []
        self.part_release_calls: list[str] = []
        self.part_release_fn = part_release_fn

    def execute(self, sql: str, params=()):
        self.sql_log.append(sql)
        if "tg.read_chunks" in sql:
            rows = []
            for c in self.chunks:
                rows.append((
                    c["build_id"], c["chunk_id"], c["document_id"], c["message_ref"],
                    c["part_id"], c["part_sha256"], c["page_physical"], c["page_printed"],
                    c["bbox"], c["kind"], c["text"], c["text_norm"], c["text_sha256"],
                    c["token_count"], c["quality_class"], c["quality_flags"],
                    c["provenance"], c["meta"], c["has_tsv"], c["text_search"],
                ))
            return _FakeResult(rows)
        if "tg.part_release" in sql:
            pid = str(params[1])
            self.part_release_calls.append(pid)
            val = self.part_release_fn(pid) if self.part_release_fn else "full"
            return _FakeResult([(val,)])
        if "tg.search_dense" in sql:
            qvec = R.parse_vector(params[2])
            k = int(params[3])
            scored = []
            for cid, vec in self.vecs.items():
                sim = float(np.dot(vec, qvec))
                scored.append((cid, 1.0 - sim))
            scored.sort(key=lambda x: (x[1], x[0]))
            return _FakeResult(scored[:k])
        if "tg.search_text" in sql:
            terms = [t.lower() for t in params[2]]
            k = int(params[3])
            scored = []
            for c in self.chunks:
                txt = c["text_search"].lower()
                hits = sum(1 for t in terms if t in txt)
                if hits:
                    scored.append((c["chunk_id"], float(hits)))
            scored.sort(key=lambda x: (-x[1], x[0]))
            return _FakeResult(scored[:k])
        if "tg.read_embeddings" in sql:
            ids = {str(x) for x in (params[3] or [])}
            rows = []
            for cid in sorted(ids):
                if cid in self.vecs:
                    rows.append((cid, R.vector_literal(self.vecs[cid]), "vsha", "hash", "1"))
            return _FakeResult(rows)
        raise AssertionError(f"unexpected SQL: {sql}")


class _CountingEmbedder(HashEmbedder):
    def __init__(self):
        super().__init__()
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> np.ndarray:
        self.calls.append(list(texts))
        return super().embed(texts)


class _TruncatingReranker:
    """Simulates cross-encoder 1024-token truncation: only sees the first N words."""
    model_id = "test/truncating-reranker"
    revision = "1"

    def __init__(self, max_words: int = 120, keyword: str = "milestone"):
        self.max_words = max_words
        self.keyword = keyword
        self.calls: list[list[str]] = []

    def score(self, query: str, passages: list[str]) -> list[float]:
        self.calls.append(list(passages))
        out = []
        for p in passages:
            head = " ".join(p.split()[:self.max_words]).lower()
            out.append(5.0 if self.keyword.lower() in head else 0.1)
        return out


# --- 1. docmodel.search_norm fix ----------------------------------------------

def test_search_norm_keeps_q_words_clean_and_exposes_ocr_fallback():
    assert D.search_norm("Cash and cash equivalents") == "Cash and cash equivalents"
    assert D.search_norm("Valuation requires public enquiries") == "Valuation requires public enquiries"
    assert D.search_norm("Balance at 3l March 2025") == "Balance at 31 March 2025"
    assert D.search_norm("as at 3I March 2O25") == "as at 31 March 2025"
    assert D.search_norm_ocr("equivalents") == "eguivalents"
    assert D.search_norm("requires", ocr_q=True) == "reguires"


# --- 2. Query rules, _WORD, boilerplate, exact_terms, idf_max_share -----------

def test_word_no_trailing_period_and_boilerplate_strip():
    terms = RT.text_terms("What happened in 2025. Please cite page numbers and round to 2 decimal places. If not stated, say unavailable.")
    assert "2025" in terms
    assert "2025." not in terms
    assert "decimal" not in terms
    assert "unavailable" not in terms


def test_exact_terms_structural_ids_bigrams_and_boundary_dates():
    q = 'Compare "net surplus" in Figure 2, Note 14, Section 3.1, Exhibit B, IFRS 16 for Harbour Authority in 2024-25.'
    et = RT.exact_terms(q)
    for want in ("net surplus", "Figure 2", "Note 14", "Section 3.1", "Exhibit B",
                 "IFRS 16", "Harbour Authority", "2024-25", "2024/25"):
        assert want in et, et
    assert RT.exact_terms("page 7") == []


def test_exact_idf_boundary_checks_and_no_5_percent_cliff():
    # 10 chunks: "revenue" appears in 3 chunks (30% > old 5% cliff, < 45% smooth cap!)
    chunks = [_chunk(f"c{i}", f"General text chunk {i} with standard wording.") for i in range(10)]
    for i in (0, 1, 2):
        chunks[i]["text"] = f"Total revenue in 2024/25 was 1200 for Figure 21."
        chunks[i]["text_norm"] = D.clean_text(chunks[i]["text"])
        chunks[i]["text_search"] = D.search_norm(chunks[i]["text"])
    chunks[5]["text"] = "See Figure 2 for details of 2025."
    chunks[5]["text_norm"] = D.clean_text(chunks[5]["text"])
    chunks[5]["text_search"] = D.search_norm(chunks[5]["text"])

    emb = HashEmbedder()
    conn = _FakeConn(chunks, emb)
    rt = RT.Retriever(conn, "u", _uid("t"), emb)

    # 30% domain noun is NOT deleted by idf_max_share=0.45
    scored, idf, ignored = rt.exact_idf(["revenue"])
    assert "revenue" not in ignored and len(scored) == 3 and idf["revenue"] > 0

    # Boundary check: "Figure 2" must NOT match "Figure 21"
    scored_fig, _, _ = rt.exact_idf(["Figure 2"])
    assert [cid for cid, _, _ in scored_fig] == ["c5"]

    # Boundary check: "202" must NOT match "2025" or "2024"
    scored_202, _, _ = rt.exact_idf(["202"])
    assert scored_202 == []

    # Comma-optional numeric match and 2024-25 <-> 2024/25
    scored_num, _, _ = rt.exact_idf(["1,200"])
    assert len(scored_num) == 3


# --- 3. BM25, include_email, part_release caching, batch embed_texts ----------

def test_bm25_and_include_email_and_batch_embed_and_part_release_once():
    p1, p2 = _uid("part1"), _uid("part2")
    chunks = [
        _chunk("e0", "Email body discussing staffing", kind="email_message", page=None, part_id=p1,
               meta={"thread_position": 0, "header_date_raw": "Mon", "header_from": "a@b.test"}),
        _chunk("c1", "Staffing levels at 3l March 2025 rose to 1200 FTE in 2024/25.", page=1, part_id=p1),
        _chunk("c2", "Please cite page numbers and show decimal workings for general policy.", page=2, part_id=p2),
        _chunk("c3", "Unrelated appendix notes.", page=3, part_id=p2),
    ]
    emb = _CountingEmbedder()
    conn = _FakeConn(chunks, emb)
    rt = RT.Retriever(conn, "u", _uid("t"), emb, RT.RetrievalConfig(k=4, weak_dense_similarity=-1.0))

    # include_email=False excludes email_message from hits while keeping email_context
    res_pdf = rt.retrieve("What were staffing levels on 31 March 2025 in 2024-25?", include_email=False)
    assert all(h["kind"] != "email_message" for h in res_pdf["hits"])
    assert len(res_pdf["email_context"]) == 1
    assert res_pdf["hits"][0]["chunk_id"] == "c1"
    assert res_pdf["hits"][0]["scores"]["bm25_rank"] == 1

    # part_release checked only once per unique part_id (2 parts, 4 chunks)
    assert sorted(conn.part_release_calls) == sorted([p1, p2])

    # embed_texts batches uncached queries in ONE call and caches them
    emb.calls.clear()
    rt.embed_texts(["query alpha", "query beta", "query alpha"])
    assert len(emb.calls) == 1 and emb.calls[0] == ["query alpha", "query beta"]
    rt.embed_texts(["query alpha"])
    assert len(emb.calls) == 1


# --- 4. Signal-based rescue rounds & continuation_of / same-page headings -----

def test_signal_rescue_triggers_and_expands_continuations_and_headings():
    doc_id = _uid("doc")
    chunks = [
        _chunk("h2", "Harbour Infrastructure Continuation", kind="heading", page=2, doc_id=doc_id),
        _chunk("t1", "Table: Capital projects\nColumns: Item | Amount\nRows (stage1 reading):\nDredging: 50",
               kind="table", page=1, doc_id=doc_id, meta={"table_key": "t1", "continuation_of": None}),
        _chunk("t2", "Table: Capital projects (continued)\nColumns: Item | Amount\nRows (stage1 reading):\nQuay wall: 80",
               kind="table", page=2, doc_id=doc_id, meta={"table_key": "t2", "continuation_of": "t1"}),
        _chunk("p3", "Unrelated paragraph about office stationery.", page=3, doc_id=doc_id),
    ]
    emb = _CountingEmbedder()
    conn = _FakeConn(chunks, emb)

    class _WeakTopReranker:
        model_id = "test/weak"
        revision = "1"

        def score(self, query, passages):
            return [0.5 for _ in passages]  # < 2.0 triggers signal rescue

    cfg = RT.RetrievalConfig(k=4, rerank=True, rerank_in=10, weak_rerank_score=2.0)
    rt = RT.Retriever(conn, "u", _uid("t"), emb, cfg, reranker=_WeakTopReranker())
    res = rt.retrieve("What was the Quay wall capital project amount?")
    assert res["top_weak"] is True
    assert len(res["rounds"]) > 1
    assert any(r["kind"] == "neighbours" for r in res["rounds"])
    # Neighbours round pulled in t2 / h2
    hit_ids = {h["chunk_id"] for h in res["hits"]}
    assert "t2" in hit_ids


# --- 5. Oversized table slicing, row diversity cap, figures, footnotes --------

def test_oversized_table_slicing_rescues_bottom_total_row():
    rows = [f"Line item {i}: 10 | 20" for i in range(60)]
    rows.append("Total milestone expenditure: 999 | 888")
    table_text = (
        "Table: Annual Expenditure (£m)\n"
        "Location: page 5 (printed 5), table t1\n"
        "Quality: stage1_only\n"
        "Unit: £m\n"
        "Columns: Item | 2025 | 2024\n"
        "Rows (stage1 reading):\n" + "\n".join(rows)
    )
    slices = RK.slice_table_text(table_text, max_words=100, overlap_rows=2)
    assert len(slices) >= 3
    assert all(s.startswith("Table: Annual Expenditure") and "Columns: Item | 2025 | 2024" in s for s in slices)
    assert "Total milestone expenditure: 999 | 888" in slices[-1]

    chunks = [
        _chunk("tbl_big", table_text, kind="table", page=5, meta={"table_key": "t1"}, token_count=1500),
        _chunk("p_decoy", "Annual expenditure overview without totals.", kind="paragraph", page=1),
    ]
    emb = HashEmbedder()
    conn = _FakeConn(chunks, emb)
    rer = _TruncatingReranker(max_words=120, keyword="milestone")
    cfg = RT.RetrievalConfig(
        k=2, rerank=True, rerank_in=5,
        rerank_table_token_threshold=200, rerank_table_max_words=100, rerank_table_overlap_rows=2,
        weak_dense_similarity=-1.0,
    )
    rt = RT.Retriever(conn, "u", _uid("t"), emb, cfg, reranker=rer)
    res = rt.retrieve("What was total milestone expenditure?")
    assert res["hits"][0]["chunk_id"] == "tbl_big"
    assert res["hits"][0]["scores"]["rerank"] == 5.0
    assert res["hits"][0]["scores"]["rerank_slices"] >= 3


def test_per_table_row_diversity_cap():
    chunks = [
        _chunk(f"r{i}", f"Table row: Wrong item {i}\n2025: 100", kind="table_row", page=1,
               meta={"table_key": "wrong_tbl", "row_index": i, "row_label": f"Wrong item {i}",
                     "table_chunk_id": "t_wrong"})
        for i in range(8)
    ] + [
        _chunk("t_wrong", "Table: Wrong\nColumns: 2025\nRows (stage1 reading):\nWrong item 0: 100",
               kind="table", page=1, meta={"table_key": "wrong_tbl"}),
        _chunk("p_right", "The exact narrative answer for 2025.", kind="paragraph", page=2),
        _chunk("r_other", "Table row: Other item\n2025: 50", kind="table_row", page=3,
               meta={"table_key": "other_tbl", "row_index": 0, "row_label": "Other item",
                     "table_chunk_id": "t_other"}),
    ]
    emb = HashEmbedder()
    conn = _FakeConn(chunks, emb)
    cfg = RT.RetrievalConfig(k=6, max_rows_per_table=3, weak_dense_similarity=-1.0)
    rt = RT.Retriever(conn, "u", _uid("t"), emb, cfg)
    res = rt.retrieve("2025 Wrong item", expand_table_context=False)
    wrong_rows = [h for h in res["hits"] if h["kind"] == "table_row" and h["table_key"] == "wrong_tbl"]
    assert len(wrong_rows) <= 3
    assert any(h["chunk_id"] == "p_right" for h in res["hits"])


def test_named_figures_matches_headings_and_links_figure_text():
    part = _uid("p")
    chunks = {
        "h_fig": _chunk("h_fig", "Figure 4: Fleet emissions by year", kind="heading", page=12, part_id=part),
        "c_fig": _chunk("c_fig", "Chart or image on page 12, region 1: not read.\nNearby caption: none found",
                        kind="chart", page=12, part_id=part, meta={"block_id": "b12"}),
        "ft_fig": _chunk("ft_fig", "Figure text on page 12: 2025 -> 42t", kind="figure_text", page=12,
                         part_id=part, meta={"source_chunk_id": "c_fig", "block_id": "b12"}),
        "c_21": _chunk("c_21", "Chart or image on page 21: not read.\nNearby caption: Figure 41: Other",
                       kind="chart", page=21, part_id=part, meta={"block_id": "b21"}),
    }
    added = RT.named_figures("Compare Figure 4 with the text.", chunks, [])
    assert added == ["c_fig", "ft_fig"]
    assert "c_21" not in added


def test_footnotes_for_ignores_synthetic_stage1_and_supports_markers_and_next_page():
    part = _uid("p")
    chunks = {
        "t1": _chunk(
            "t1",
            "Table: Costs\nLocation: page 5, table t1\nQuality: stage1_only\n"
            "Columns: Item | 2025 (1) | Note [a] | Flag*\nRows (stage1 reading):\n"
            "Staff(2): 100 | 200 | 300\nAlternate reading (stage2):",
            kind="table", page=5, part_id=part, meta={"table_key": "t1"},
        ),
        "fn_synthetic": _chunk("fn_synthetic", "1 This must NOT match synthetic 'stage1'.", page=5, part_id=part),
        "fn_paren": _chunk("fn_paren", "(1) Includes pension contributions.", page=5, part_id=part),
        "fn_next_page": _chunk("fn_next_page", "[a] Restated under revised policy.", page=6, part_id=part),
        "fn_star": _chunk("fn_star", "* Provisional figure.", page=5, part_id=part),
        "fn_2": _chunk("fn_2", "2 Staff costs exclude contractors.", page=5, part_id=part),
    }
    # fn_synthetic starts with "1 ", but "(1)" in table DOES match "(1)" / "1" ONLY if "(1)" matched;
    # Wait: let's also verify a clean table without "(1)" doesn't match "1 " from "stage1"!
    t_clean = _chunk(
        "t_clean",
        "Table: Clean\nLocation: page 8, table t9\nQuality: stage1_only\n"
        "Columns: Item | 2025\nRows (stage1 reading):\nTotal: 500\nAlternate reading (stage2):",
        kind="table", page=8, part_id=part, meta={"table_key": "t9"},
    )
    fn_1_p8 = _chunk("fn_1_p8", "1 Unreferenced note on page 8.", page=8, part_id=part)
    chunks["t_clean"] = t_clean
    chunks["fn_1_p8"] = fn_1_p8

    assert RT.footnotes_for(["t_clean"], chunks) == []

    # Per-table limit = 2, supports (1), [a] on next page, *, glued 2
    got = RT.footnotes_for(["t1"], chunks, limit=4, per_table_limit=2)
    assert len(got) == 2
    got_all = RT.footnotes_for(["t1"], chunks, limit=6, per_table_limit=6)
    assert "fn_next_page" in got_all and "fn_star" in got_all and "fn_2" in got_all


def test_retrieve_expands_parent_table_and_opt_out_flags():
    part = _uid("p")
    doc = _uid("doc")
    chunks = [
        _chunk("tbl", "Table: Assets\nLocation: page 1, table t1\nColumns: Item | 2025\nRows (stage1 reading):\nCash: 500",
               kind="table", page=1, part_id=part, doc_id=doc, meta={"table_key": "t1"}),
        _chunk("row0", "Table row: Cash\n2025: 500", kind="table_row", page=1, part_id=part, doc_id=doc,
               meta={"table_key": "t1", "row_index": 0, "row_label": "Cash", "table_chunk_id": "tbl"}),
        _chunk("row1", "Table row: Debt\n2025: 100", kind="table_row", page=1, part_id=part, doc_id=doc,
               meta={"table_key": "t1", "row_index": 1, "row_label": "Debt", "table_chunk_id": "tbl"}),
        _chunk("p1", "Cash reserves summary for 2025.", page=1, part_id=part, doc_id=doc),
        _chunk("p2", "Cash flow statement highlights for 2025.", page=1, part_id=part, doc_id=doc),
        _chunk("p3", "Cash balance reconciliation for 2025.", page=1, part_id=part, doc_id=doc),
        _chunk("h_fig2", "Figure 2: Liquidity trend", kind="heading", page=2, part_id=part, doc_id=doc),
        _chunk("ch2", "Chart or image on page 2: not read.\nNearby caption: none found",
               kind="chart", page=2, part_id=part, doc_id=doc, meta={"block_id": "b2"}),
        _chunk("ft2", "Bar series Q1 -> 450", kind="figure_text", page=2, part_id=part, doc_id=doc,
               meta={"source_chunk_id": "ch2", "block_id": "b2"}),
    ]
    emb = HashEmbedder()
    conn = _FakeConn(chunks, emb)
    rt = RT.Retriever(conn, "u", _uid("t"), emb, RT.RetrievalConfig(k=4, weak_dense_similarity=-1.0))

    res = rt.retrieve("What is Cash reserves balance in 2025 compared to Figure 2?")
    assert res["named_figures_added"] == ["ch2", "ft2"]
    assert res["hits"][0]["chunk_id"] == "ch2" and res["hits"][1]["chunk_id"] == "ft2"
    row_hit = next((h for h in res["hits"] if h["kind"] == "table_row"), None)
    if row_hit is not None:
        assert row_hit["table_chunk"]["chunk_id"] == "tbl"
        assert row_hit["sibling_rows"]

    # Opt-out flags disable expansions cleanly
    res_plain = rt.retrieve("What is Cash reserves balance in 2025 compared to Figure 2?",
                            expand_figures=False, expand_footnotes=False, expand_table_context=False)
    assert res_plain["named_figures_added"] == []
    assert res_plain["footnotes_added"] == []
    assert res_plain["parent_tables_added"] == []

    # Parent table expansion when a table_row hits without its parent table
    res_row = rt.retrieve("Debt", expand_figures=False, expand_footnotes=False, expand_table_context=True)
    assert res_row["hits"][0]["chunk_id"] == "row1"
    assert res_row["hits"][0]["table_chunk"]["chunk_id"] == "tbl"
    assert any(s["chunk_id"] == "row0" for s in res_row["hits"][0]["sibling_rows"])
    assert any(h["chunk_id"] == "tbl" for h in res_row["hits"])


def test_weak_only_when_every_relevance_signal_is_low():
    """Rescue signals (missing question words, low dense/BM25 overlap) fired on
    nearly every real question; the reviewer note needs all relevance signals low."""
    cfg = RT.RetrievalConfig(rerank=True)
    # real run: good dense, strong reranker, but question words absent from top 5 -> not weak
    assert RT.weak_reason(0.74, False, 7.06, cfg) is None
    # long multi-part question: low reranker logit, but a close passage exists -> not weak
    assert RT.weak_reason(0.57, False, -4.5, cfg) is None
    assert RT.weak_reason(0.30, True, -4.5, cfg) is None          # an exact term matched
    assert RT.weak_reason(0.30, False, 3.0, cfg) is None          # reranker is confident
    why = RT.weak_reason(0.30, False, -4.5, cfg)
    assert why == ("best similarity 0.30 is below 0.45; no exact term of the question was found; "
                   "reranker score -4.50 is below 2.0")
    assert RT.weak_reason(0.30, False, None, RT.RetrievalConfig(weak_dense_similarity=-1.0)) is None
