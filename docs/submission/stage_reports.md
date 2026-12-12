# Stage reports

Final run: ticket `592db799-d251-47b1-b3d1-6d2cc904fbd4`, run
`20261212T161406Z-c346d9`, build `13f7a84d-7ad3-4e36-829c-f04402e9e9ae`.

The final run reused three earlier results, so several stages did not run
again in it:

- the **gate** ran once for this ticket on 2026-12-11 (ticket gate record);
- **extraction** is a frozen OCR run, verified by hash on each use;
- the **build** (reconstruction, chunking, embedding, storage, indexing) ran
  on 2026-12-12 10:06-10:21 UTC and was sealed; the final run reused it
  (`--reuse`).

Sources used for these reports:

| Short name | What it is | In this pack |
|---|---|---|
| gate record | ticket-level `gate.json` / `gate.log` written by the gate run | no (values copied here) |
| extraction summary | `extraction_summary.json` of the final run | `receipts/` |
| build report | `report.json` of build `13f7a84d…` | no (values copied here) |
| retrieval receipts | `retrieval_receipts.json` of the final run | `receipts/` |
| answers | `answers.json` of the final run | `answers/` |
| identifier rereads | `identifier_rereads.json` of the final run | `receipts/` |

Stage times of the final run are from `stage_seconds` in the extraction
summary.

## 1. Gate and scan

Source: gate record (session started 2026-12-11T16:08:53Z).

- Scanner session trusted. ClamAV 1.4.7, signature database version 28207
  (database date Thu Dec 10 06:26:00 2026), clamd INSTREAM on 127.0.0.1:3310,
  scan deadline 600 s. EICAR canary (built in memory): `INFECTED`,
  `Eicar-Test-Signature`.
- Whole email: 50,091,840 bytes, sha256 `a65dec29…a805`, `CLEAN`, 58,077 ms,
  attempt 1.
- Parts: 3 leaf parts, each scanned separately, all `CLEAN`:
  text/plain 3,888 bytes (30 ms), text/html 4,408 bytes (15 ms),
  `Financial.pdf` 36,598,469 bytes (579 ms).
- PDF screen: lane GREEN, no reason codes. pdfid 0.2.7 (package 1.1.3) and
  pypdf 7.3.1. 2,182 objects parsed, 1,670 streams located, 0 tokens outside
  streams, structure pass 1.578 s.
- Lanes: ticket GREEN; all 3 parts GREEN.
- Recovery from the stored email bytes: 3 of 3 parts byte-identical.
- Final run: gate 0.63 s. No new scan: the ticket was reused (`--reuse
  --ticket`), and the gate record above is the receipt.

## 2. Parsing (MIME and thread)

Source: gate record and build report (`m3_chunks.email`).

- 3 messages: one MIME message (3 Dec 2026) and two quoted earlier messages
  (2 Dec and 1 Dec 2026), found inside the body text.
- 3 leaf parts: text/plain body, text/html alternative, PDF attachment. The
  HTML part is recorded as the alternative of the plain-text part; its 566
  words are all in the plain-text chunks (0 not covered).
- 3 of 3 messages have a chunk; 0 chain breaks; 0 problems; 3 released parts
  re-hashed.

## 3. Profiling (per-page routing)

Source: extraction summary (`routes`) and the extraction event log.

- 254 pages routed `SCANNED`: the PDF has no text layer (each page: 0
  characters in the text layer and visible ink), so every page goes to OCR.
- No receipt beyond the route counts is recorded in the final run. The
  per-page reasons are in the extraction run's event log, which stays in
  `work/` and is not in the pack.

## 4. Extraction (OCR)

Source: extraction summary (`parts.<pdf>.timings`, `models`).

- Route: frozen run, PDF sha256 `fe890166…5369` (matches the gate record).
- 254 pages, 254 result files, 0 errors, stage `finished`, frozen at
  2026-12-11T15:51:56.
- 153 tables; 120 escalated to the second-stage reader (PaddleOCR-VL).
- Stage 1: 254 pages at 2.57 s/page on average. Stage 2: 120 regions at 15.0
  s/region on average. 887 model calls. Peak GPU memory 4,729 MB above
  baseline. Budget 10 h.
- Wall clock 12:07:58 to 15:49:43 (3.696 h). This includes idle gaps; see
  `timings.md`.
- Models: PP-DocLayout-L, PP-LCNet_x1_0_doc_ori, PP-LCNet_x1_0_table_cls,
  PP-OCRv5_server_det, PP-OCRv5_server_rec, PaddlePaddle/PaddleOCR-VL,
  RT-DETR-L_wired_table_cell_det, RT-DETR-L_wireless_table_cell_det,
  SLANeXt_wired, SLANeXt_wireless, UVDoc. Each is pinned by revision in
  `FROZEN.json`.
- Final run: extraction 2.30 s (hash verification of the frozen run only).

## 5. Reconstruction (document model)

Source: build report (`m2_model`).

- 254 pages, 0 blank, 0 problems. Source words 106,166 = block words 106,166.
- Blocks: 1,753 paragraph, 547 heading, 153 table, 104 chart, 582 other.
- Table quality classes (153 tables): agreed 26, stage1_only 33,
  stage1_selected 3, stage2_selected 17, unresolved 37, failed 37.
- 527 running headers/footers flagged.
- Binding: `FROZEN.json` sha256 `46e3cbf3…ba5a`, 259 frozen files verified;
  866 auxiliary files (words, stage-1 output, tables, chart crops) hashed in
  the binding (aux manifest `54d27139…abbd`).
- Build time: 1.54 s.

## 6. Chunking

Source: build report (`m3_chunks`).

- 3,249 chunks: 1,703 paragraph, 1,117 table_row, 153 table, 151 heading,
  104 chart, 18 figure_text, 3 email_message.
- Document: 3,246 chunks, 254 of 254 pages have chunks, 0 pages with a
  missing-coverage reason, 0 uncovered words, 2,097 furniture words, 582
  skipped blocks. Recorded `token_limit` 512; largest chunk (`max_tokens`)
  4,062 tokens.
- Build time: 5.0 s.

## 7. Embedding

Source: build report (`embedder`, `embedder_stats`, `m5_embed`).

- BAAI/bge-m3, revision `5617a9f6…b181`, licence MIT (model card), CLS
  pooling, L2-normalised, 1,024 dimensions, float32, on the RTX 4060 Laptop
  GPU, torch 2.9.0+cu128, transformers 4.57.1.
- 6,498 texts embedded (3,249 chunks, then all of them again as a determinism
  rerun): bit-identical, max abs difference 0.0, all finite, 0 not unit
  length. Embedding 141.1 s, peak GPU 5,335 MB.
- `vectors.npy` sha256 `a25dd387…68f4`.

## 8. Storage

Source: build report (`m6_store`).

- Database `tickets`; build `13f7a84d…` sealed.
- Identities: built 3,249 = embedded 3,249 = indexed 3,249 = stored 3,249;
  0 hash mismatches.
- Readback: 3,249 texts and 3,249 vectors read back; 0 missing, 0 text
  mismatches, 0 vector mismatches.
- Store 13.4 s; store checks 700.3 s.

## 9. Indexing

Source: build report (`m6_store.index_status`, `hnsw_recall_*`).

- Indexes `chunk_embeddings_hnsw`, `chunks_tsv` and `chunks_tsv_search`: all
  ready and valid.
- HNSW recall against exact search over 50 query chunks: recall@10 = 1.0 and
  recall@50 = 1.0 (minimum 1.0; 0 queries below 1).

## 10. Retrieval

Source: retrieval receipts.

- 10 questions, 1 round each (no weak first round; weak threshold 0.45), 10
  candidates kept per question. Each round takes 50 dense and 50 full-text
  candidates plus exact-term matches, fuses them (RRF), and reranks the top
  30 with BAAI/bge-reranker-v2-m3 (revision `953dc6f6…d41e`, Apache-2.0).
- Each receipt records the query sha256, terms, every candidate's scores and
  ranks, and timings.
- Known misses (from the human review): Q3 retrieved the page-143 table but
  not the paragraph with footnote 72 on the same page; Q7 retrieved nothing
  from page 126 (the audit opinion).
- Final run: retrieval 61.4 s.

## 11. Answering

Source: answers (`calls`, `disclosure`, `answer_model`, `schema_status`).

- Profile `live_alt`, model `gemini-3.8-flash`, no fallback.
- 3 calls, all replayed from the call record (nothing sent): extract (1,728
  tokens in, 3,494 out), answer (71,630 in, 7,891 out), answer_repair (71,681
  in, 8,427 out). Output schema: valid after one repair.
- Evidence sent to call 2: the evidence map in `answers.json`
  (`evidence_sent`); no evidence reduced for budget.
- Final run: call 1 0.04 s, call 2 0.06 s (replays), answering total 65.1 s.

## 12. Verification

Source: answers (`readback`, `status_counts`, per-answer `flags`) and
identifier rereads.

- Readback: 14 of 14 cited chunks read back from the database, 0 missing, 0
  hash mismatches.
- Status after Python's checks: 5 answered, 5 partly, 0 abstain. The model
  claimed "answered" for Q4 and Q8; Python lowered both to partly.
- Identifier reread: 1 identifier (Q8, an email address on page 254) read
  again by a second reader on a 200 DPI resample of the frozen 150 DPI page
  image. The readings differ (`enguiries` / `enquiries`), so both are shown
  and the ask is partly.
- Verify and readback 1.0 s; identifier reread 22.5 s.
