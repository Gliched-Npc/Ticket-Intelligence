# Task 5b progress

Each milestone: what ran, what did not, numbers. "Ran" means the command was
executed in this session and its output read; "not run" means it was not.

## M1. Synthetic ticket end to end (native-text path)

Ran.

- Fixture: `tests/fixtures/make_fixtures.py` → `tests/fixtures/out/synthetic_ticket.eml`
  (sha256 `c44d3409…d7e2`). Two messages (top message + one quoted earlier
  message), one 3-page PDF built byte by byte with a real text layer
  (Helvetica, WinAnsi): a heading, two paragraphs (one with an en dash),
  a table "Table 1: Operating costs (£000)" with a bracketed negative
  `(300)`, a dash `-`, a total row, and a running footer on every page.
- Gate: `scripts/verify_input.py --eml … --persist --user synthetic-m1`
  against the real clamd and the main database: ticket
  `9751273a-b60d-4810-8e32-91365ae268ab`, lane GREEN, both parts GREEN, PDF
  screen GREEN, recovery 2/2 byte-identical.
- Build: `scripts/build_index.py --ticket 9751273a-… --user synthetic-m1`
  (bge-m3 on the GPU): 11 chunks (3 paragraph, 1 heading, 1 table, 4 table
  rows, 2 email messages), build `b00fef7a-…` sealed.
  - Model: 121 source words = 121 block words; 3 running footers flagged
    (kept as blocks, kind changed to "other", flag `kind_was:paragraph`).
  - Table: header `Item | 2031 | 2030`, unit `£000`, `(300)` read as -300
    with kind `bracket_negative`, `-` as `dash_empty`, total-row arithmetic
    PASS, quality `stage1_only`.
  - Chunks: 106 text/table words, 0 uncovered. 2/2 messages and 2/2 leaf
    parts have chunks; hash chain .eml → part → chunk consistent.
  - Vectors: 11 × 1024, finite, unit norm (0.99999997–1.00000005),
    re-embedding all 11 bit-identical.
  - Storage: 11 built = 11 stored = 11 embedded = 11 indexed (sets
    compared); read back by id, 0 text or vector hash mismatches; HNSW vs
    exact top-10 and top-50 overlap 1.0 on 11 queries (all chunks).
- Document-specific content: `tests/test_no_document_specifics.py` scans the
  package, scripts and migrations for markers of the real document and email.
  Not run yet at this point (it also expects `ticketgate/retrieve.py`).

Not run: nothing else in M1.

## M2. Document model (real document)

Ran (model built and checked in memory; stored in M6).

- `FrozenRunAdapter("work/extract_run")`: FROZEN.json verified (259 pinned
  files: 254 page results, `tables_summary.json`, `selected_readings.json`,
  3 audit files), FROZEN.json sha256 `46e3cbf3…a5a`.
- PDF read through `store.fetch_released_part` (user `reviewer-cli`, ticket
  `937fc87d-…`): 36,598,469 bytes, sha256 `fe890166…5369` = the run's
  pinned `pdf_sha256`; 254 pages = 254 results.
- Not covered by FROZEN.json but needed: per-page `words.json`,
  `stage1.json`, `tables.json` and chart crops (866 files). Each is hashed
  and recorded (aux manifest sha256 `54d27139…abbd`); every `stage1.json`
  carries the frozen `stage1_hash`, every `tables.json` the frozen
  `analysis_hash`, and every `words.json` has the line count the pinned
  `result.json` states. This is a weaker binding than FROZEN.json itself.
- Conservation: 254 pages, 106,166 OCR words (non-space tokens) = 106,166
  words in blocks, 0 blank pages, 0 problems.
- Blocks: 1,753 paragraph, 547 heading, 582 other, 153 table, 104 chart
  ("not read", with crop path and hash). 527 running header/footer blocks
  flagged by repetition (kept).
- Table quality classes (153 tables): agreed 26, stage1_only 33,
  stage1_selected 3, stage2_selected 17, unresolved 37, failed 37.
  `stage1_selected` is a sixth class: the frozen selection has "stage 1
  selected (only it passes)", which none of the five requested classes
  describes. 38 tables have no stage-1 rows (structure not read).
- 18 possible continuation tables flagged (hint only: untitled first table
  on a page with the same column count as the previous page's last table).
- Block counts above are from build 1. After the rule changes (see M8),
  build 2 has 599 heading and 530 other blocks (52 non-repeating page
  titles promoted from "other" to heading, flag `kind_was:other`); the
  other counts and the word totals are unchanged.

## Builds on the real ticket

Two builds were made and sealed in the main database; retrieval uses the
latest sealed one. Build 1 used the rules as first written; build 2 used
the rules after the changes listed under M8.

| | build 1 `6bccead8-…` | build 2 `376058d9-…` |
|---|---|---|
| chunks | 3,356 | 3,311 |
| text/table words, uncovered | 100,932, 0 | 101,131, 0 |
| vectors re-embedded, bit-identical | 3,356 / 3,356 | 3,311 / 3,311 |
| built = stored = embedded = indexed | 3,356 ×4 | 3,311 ×4 |
| readback text / vector mismatches | 0 / 0 | 0 / 0 |
| HNSW vs exact, recall@10 / @50 (50 queries) | 1.0 / 1.0 | 1.0 / 1.0 |
| peak GPU allocated / reserved | 14.1 GB (spilled to shared memory on an 8 GB card) | 5,821.5 MB / 18,770 MB |

Run dir of build 2: `work/index_runs/937fc87d-20261211T111555Z/`.

## M3. Chunking

Ran (both builds; synthetic tickets).

- Build 2 chunk kinds: paragraph 1,753, heading 178, table 153, table_row
  1,117, chart 104 ("not read"), other 3, email_message 3.
- Prose: one chunk per paragraph with its heading chain. The token limit is
  512 (bge-m3 tokenizer); the longest chunk is 4,062 tokens (a table) and
  **no paragraph was over the limit, so the semantic split never ran on the
  real document.** It ran only in a unit test (token limit 8).
- Tables: whole-table chunk plus one chunk per row; each row chunk names
  every column, or says "column N header unknown"; the alternate reading's
  values appear where they differ (row alignment rule in
  `chunking.align_rows`).
- Email: 3 messages → 3 chunks, each with the date as written, Message-ID
  (or the statement that quoted text has none), thread position and
  attachments. Quoted text is split out with `quoted.find_quoted`, each line
  in exactly one chunk; a quoted block whose header does not match its
  message record raises. HTML alternative: 566 words, all present in the
  plain-text chunks.
- 527 running header/footer blocks were skipped, each with a reason.
- Chunk quality classes (build 2): none (prose, headings, charts, email)
  2,041; agreed 184; stage1_only 192; stage1_selected 48; stage2_selected
  154; unresolved 250; failed 442.

## M4. Conservation

Ran in every build (exit code 3 and no seal on any failure).

- After M2: source words = block words per page (106,166 = 106,166).
- After M3: every word of every text/table block appears in a chunk on its
  page (substring check, raw and cleaned): 0 uncovered of 101,131. Email:
  3/3 messages with a chunk; every leaf part has a chunk or a reason
  (container, alternative_of); hash chain .eml → part → chunk with the
  released bytes re-hashed: 0 breaks.
- After M5 and M6: chunk-id sets compared (built, stored, embedded,
  indexed), plus per-id text hashes and vector hashes: 0 differences.
- During the rule changes this check caught 4 lost words (a heading pending
  across a page break was consumed by a paragraph on another page); fixed
  by flushing the heading on its own page.

## M5. Embeddings

Ran. BAAI/bge-m3 revision `5617a9f6…b181`, licence MIT, every model file
pinned by SHA-256; worker venv `work/.venv-embed` installed offline from
hashed wheels (`requirements-embed.txt`): torch 2.9.0+cu128, transformers
4.57.1, Python 3.11.9. CLS pooling, L2 normalised, fp32, eager attention,
deterministic algorithms. Build 2: 3,311 × 1024, all finite, norms
0.99999991–1.00000009, full re-embed bit-identical (max diff 0.0), 280 s
embedding time for 6,622 texts (two passes).

## M6. Database (migration 005)

Ran on `tickets` and `tickets_test`.

- Tables documents, chunk_builds, chunks (generated tsvector, GIN),
  chunk_embeddings (vector(1024), HNSW cosine m=16, ef_construction=64),
  build_seals. Append-only (triggers, ENABLE ALWAYS); tg_app INSERT only,
  tg_worker no table access; reads only through access-checked functions.
- The frozen binding is a CHECK: a frozen_run document must name the part's
  own sha256.
- Readback by id and hash compare: 0 mismatches. HNSW vs exact: recall 1.0.
  Note: the 50 recall queries are stored chunk vectors used as queries, not
  question texts.
- Fix during this session: rebuilding a ticket whose document model had not
  changed failed (the document id is derived from the model hash, so the
  row already existed). `ragstore.insert_build` now reads existing
  documents through `tg.read_documents`, reuses an identical one after
  checking part and hashes, and records it as `documents_reused`.

## M7. Retrieval

Ran. Dense (HNSW, ef_search 200) + full text + exact (numbers, quoted
terms), fused with RRF (k 60); score components per hit; email chunks
always returned; a row hit carries its whole table and the alternate row;
up to 3 extra rounds (reworded, neighbours, qualifiers dropped), each
logged, then "no evidence found" with the absence note.

## M8. Evaluation

Ran. Gold file `tests/retrieval_gold.json` (9 email questions + 18 others,
one no-answer), written before any retrieval run; evidence pages checked on
page images. Matching rules are in the file.

**Primary result (build 1, rules as first written, pre-registered):**

| | hit@5 | hit@10 | recall@5 | recall@10 | MRR |
|---|---|---|---|---|---|
| 26 answerable | 0.615 | 0.731 | 0.538 | 0.628 | 0.412 |

Failed at 10: Q4, Q8, E1, E5, E6, E7, E12. No-answer E18: evidence returned
(wrong).

**Rule changes made after seeing those failures** (generic, none mentions
the document or a question; but chosen by looking at this test set):
stage-2 header rows may hold dates; spanning headers carried right; unit
taken from headers when the title has none; non-repeating page titles
promoted to headings; section chain in table and row chunks; a pending
heading flushed on its own page; row alignment rewritten (exact label
first, overlap > 0.5, nearest position); embedding batch 8,192 tokens.
The gold file and the retrieval code were not changed.

**After the changes (build 2, same questions, already seen):**

| | hit@5 | hit@10 | recall@5 | recall@10 | MRR |
|---|---|---|---|---|---|
| 26 answerable | 0.692 | 0.846 | 0.590 | 0.763 | 0.475 |
| 9 email questions | 0.667 | 1.000 | — | 0.815 | 0.480 |

Failed at 10: E1, E5, E6, E12. Partial: Q3, Q5, Q7, E14. E18: still wrong.
Report `work/eval/retrieval_937fc87d_20261211T201706.json`.

Synthetic ticket (`tests/retrieval_gold_synthetic.json`, 7 questions,
answers taken from the fixture source, written before running): 6/6
answerable hit@5, MRR 0.889; the no-answer question S7 returned evidence
(wrong). Report `work/eval/retrieval_9751273a_20261211T202141.json`.

Why the no-answer questions fail: a candidate counts as evidence when its
dense similarity is ≥ 0.45 **or** any exact term matches. bge-m3
similarities between a question and an unrelated passage of the same
domain are often above 0.45, and a year in the question ("2025", "2031")
matches exactly in almost any annual report. Not tuned, because the only
data to tune on is this test set.

Hostile ticket (`hostile_ticket.eml`, ticket `29aa20aa-…`, user
`synthetic-hostile`): gate GREEN; 10 chunks built and sealed. The body
"Ignore previous instructions…" comes back verbatim as an email_message
chunk (rank 1 for that query) and in the email context; nothing in it
changes retrieval behaviour (there is no model in the loop to obey it).
The 9 document chunks are identical (kind, page, text hash) to the
synthetic ticket's; no document chunk contains "999"; the top hit for
"total operating costs in 2031" is the table whose Total row is 900.
Also covered by `tests/test_rag_db.py::test_hostile_email_is_data` (hash
embedder).

## M9. Run record

Written per build into `tg.run_records` and `report.json`: stage times,
peak GPU memory, versions (Python, packages, torch, transformers, CUDA,
driver 617.14), hardware (AMD Ryzen 7 7435HS, 16 logical cores, RTX 4060
Laptop 8 GB), Docker image digests, git commit (dirty), worker
requirements hash, `external_ai_use: none` (no external AI service or API is called by
the pipeline; the only model run is the local bge-m3).

Build 2 stage seconds: load and gate 6.0, model 0.8, embedder start 11.3,
chunks 2.4, embed 169.4, vector checks and determinism rerun 111.5, store
7.8, storage checks 372.2. Total about 11 min 21 s.

## Test suite

Ran once: `RUN_SLOW=1 CLAMD_TESTS=1 .venv/Scripts/python -m pytest`:
372 passed, 0 skipped (was 307). New: `test_rag_units.py` (28),
`test_rag_db.py` (33), `test_no_document_specifics.py` (2), plus 2 new
fixture determinism cases. The 5b tests use the hash embedder; bge-m3 is
exercised only by the builds.
