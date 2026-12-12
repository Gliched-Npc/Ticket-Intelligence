# Task 6 progress (dashboard)

Rules: `test_email/` and `work/extract_run` never modified; fail closed;
`if key in dict` only; LF; nothing committed; open source, pinned with hashes,
offline; GEMINI_API_KEY never printed. Another tab owns `ticketgate/`,
`scripts/`, `db/`, `config/`: not touched. This task writes only under `ui/`,
`tests/test_ui_*.py` and this file. "Ran" = executed in this session and its
output read; "not run" = not executed.

## Step 0. Which stages write a receipt or report (report only, nothing changed)

Ran (read-only): listing and reading files of the unseen synthetic ferry
ticket `5492367b-…` (Task 5d D9) and `SELECT`s on the main database as
`tg_worker` / `tg_app` (counts through the per-user accessor functions as
user `d9tester`). Nothing was written, no pipeline job was run.

Runs inspected: `out/5492367b-…/20261212T033847Z-f3bbe9` (first run, Fake,
every stage executed: gate, extraction controller on the scan, build,
answering, pack), plus the later `--reuse` runs `…034343Z-2b8ae0` and
`…034420Z-0ebbb0` for what a reused run keeps. Build run
`work/index_runs/5492367b-20261212T034118Z`, extraction run
`work/extract_runs/458d0b596a785fd7`.

Where things live:
- **run folder** = `out/<ticket>/<run-id>/` (`gate.json`, `gate.log`,
  `answers.json`, `answers.md`, `review.md`, `pages/*.png`, or `stopped.json`)
- **build folder** = `work/index_runs/<ticket8>-<time>/` (`report.json`,
  `chunks.jsonl`, `document_<part8>.json`, `vectors.npy`); outside the run
  folder, its path is quoted in `answers.json` → `conservation.build_run_dir`
- **extraction folder** = `work/extract_runs/<pdf-sha16>/` (only for a PDF that
  needed OCR); outside the run folder
- **DB** = schema `tg` in the main database (append-only)

Stage names as I read them: *parsing* = reading a PDF into blocks (text-layer
adapter or frozen OCR run); *document profiling* = per-PDF/per-page routing
(text layer vs scanned vs frozen run); *extraction* = OCR/layout/table
reading of scanned pages; *reconstruction* = assembling the document model
(blocks, headings, tables, reading order) from either source.

| Stage | Receipt for every ticket? | Where | Fields present (ferry ticket values) | Missing |
|---|---|---|---|---|
| Email intake | Yes | DB `tg.tickets` (1 row: sha256, size, submitted_by), `tg.raw_emails` (1), `tg.messages` (3: raw headers, depth, position, source), `tg.attachments` (10: part path, declared/detected type, size, sha256, flags, defects, duplicate_of), `tg.attachment_mentions` (0); run folder `gate.json` → `recovery` (5 leaves: stored vs recovered sha256, identical), `gate.log` | counts in/out (1 email → 3 messages, 10 parts, 5 leaves), hashes (email, every part, recovery check), errors (`defects`, `flags`) | timings (none for intake), tool versions (only git commit and package list in the run record) |
| Security gate | Yes | DB `tg.scan_sessions` (1), `tg.scan_receipts` (6), `tg.pdf_screens` (2), `tg.lane_decisions` (6), `tg.run_records` (1 gate record); run folder `gate.json` (sessions, door_receipt, receipts, scan_history, part_lanes, screens) | hashes (each scanned object, loaded settings sha256, image digest), tool versions (ClamAV 1.4.7, signature db 28208 and date, pdfid 0.2.7 / pkg 1.1.3, pypdf 7.3.1), timings (started/finished/duration_ms per scan; PDF parse 0.203 s), counts (bytes_sent, reason_count, tokens, parser messages), errors (reason_codes, reason_detail, transient, attempt), canary result; resources in run record (CPU, RAM, GPU, OS, Python, packages, docker images, git) | the gate `tg.run_records` row has no stage label and no timings; a gate that stops (RED / NEEDS_ATTENTION) leaves `gate.json` in `out/_pending_<sha12>_*`, not in a run folder, and no `LATEST` |
| Document profiling | Partly | run folder `answers.json` → `extraction_routes` (per PDF: filename, sha256, route, n_pages, pages_needing_ocr); extraction folder `events.log` per-page route with reason (scan only: "text layer has 0 chars (< 100) and the page has ink (1.93%)"), `manifest.json` (pages by pypdf = 3 and pypdfium2 = 3) | counts (pages, pages needing OCR), hash (PDF sha256), route reason (scan only) | not in DB; for a text-layer PDF only the one-line route in the pack, no per-page reason, no timing; written at pack time (or in `stopped.json` if answering stops), so lost if extraction or build fails |
| Parsing | Yes (inside the build report) | build folder `report.json` → `m2_model[part]` (adapter, n_pages, n_source_words, n_block_words, n_blank_pages, block_kinds, problems, model_sha256, binding); DB `tg.documents` (2: part_sha256, adapter, adapter_version, binding, n_pages, model, model_sha256) | counts in/out (text PDF 334 source words → 334 block words; scan 211 → 211), hashes (part, model), adapter version, errors (`problems`, 0) | per-document timing (only `m2_model` 0.011 s for the whole build); pypdfium2 version only in the package list |
| Extraction (OCR) | Only for PDFs that need OCR | extraction folder: `manifest.json` (pdf sha256, config/stage hashes, 11 model pins, constants, budget), `progress.json` (pages done 3/3, 2.84 s/page stage 1, 8.6 s/region stage 2, `model_calls` 10, `vram_peak_over_baseline_mb` 2329, `errors` [], route counts), `events.log` (per page and table timings, escalation reasons, worker pids), `logs/stage1_0.log`, `logs/stage2_0.log`, `pages/pNNN/*.json`, `audit/`, `selected_readings.json`, `tables_summary.json`, `FROZEN.json` (output pins); bound in DB `tg.documents.binding` and re-verified in `report.json` → `frozen_verify` (7 files) and pack `frozen_runs` | counts, hashes, model versions (pins), timings, model calls, GPU memory, errors | not in DB or in the run folder (separate folder, absolute paths inside); a text-layer PDF has no extraction receipt (none needed: route "native text layer"); no CPU/RAM figures |
| Reconstruction | No separate receipt (folded into parsing) | `report.json` → `m2_model` (block_kinds, table_quality {failed 1, stage1_only 1}, running_flagged 6), `document_<part8>.json` (the full model); extraction `selected_readings.json` / `tables_summary.json` (table reading selection, rule results) | counts per block kind, table quality, reading selection | no own timing, hash list or error list apart from `m2_model.problems` |
| Chunking | Yes | `report.json` → `m3_chunks` (n_chunks 40, chunk_kinds, quality classes, max_tokens 208, per document n_pages_with_chunks / n_uncovered_words 0 / n_skipped_blocks / n_text_table_words, email: messages and leaf parts with a chunk, chain breaks, parts rehashed 5), `chunks.jsonl`; DB `tg.chunk_builds` (n_chunks, chunk_set_sha256, record), `tg.chunks` (40: text_sha256, token_count, provenance, quality), `tg.build_seals.conservation` | counts in/out (words in → words covered), hashes, errors (`problems`), timing (`m3_chunks` 0.047 s) | — |
| Embedding | Yes | `report.json` → `m5_embed` (n 40, dim, finite, not_unit 0, norms, bit_identical, determinism_rerun 40, max_abs_diff, vectors_npy_sha256), `embedder` (model id, revision, file hashes, torch/transformers, device, dtype, licence), `embedder_stats` (load 4.25 s, embed 1.37 s, texts 80, peak GPU 2314.6 MB); `vectors.npy`; DB `tg.chunk_embeddings` (40: model, revision, vector_sha256) | counts, hashes, versions, timings (`embedder_start` 19.7 s, `m5_embed` 0.98 s, `m5_checks` 0.46 s), GPU memory | CPU/RAM |
| Storage | Yes | `report.json` → `m6_store` (build_id, document_ids, readback: 40 read back, 0 text / 0 vector mismatch; identities: built = stored = embedded = indexed = 40, 0 hash mismatch); DB `tg.build_seals` (sealed_by, sealed_at, conservation), `tg.run_records` row `task5b_build_index` (resources, stage_seconds, worker requirements sha256) | counts, hashes, timing (`m6_store` 1.06 s), resources | — |
| Indexing | Partly | `report.json` → `m6_store.index_status` (HNSW and tsvector index valid/ready), `hnsw_recall_at_10` / `_at_50` (40 queries, recall 1.0) | index health and recall | no own timing (inside `m6_checks` 3.88 s); the indexes are database-wide, not per ticket, so there is no per-ticket "indexed" receipt other than the identities count |
| Retrieval | Yes, pack only | run folder `answers.json` → `retrieval[Q]` (top_weak, rounds, rerank model + revision, candidates 30, hits 10 with rank, chunk id, kind, page and every score), `evidence_sent` (C-id → chunk id), `models.reranker` and `reranker_stats` (load 2.67 s, score 1.63 s, pairs 90, truncated 0, peak GPU 2253.6 MB), `stage_seconds.answer_retrieval` | counts, model version, scores, timing (total only), GPU memory | not in DB; no per-question timing; no error field (a retrieval failure ends the run without `stopped.json`) |
| Answering | Yes | DB `tg.llm_calls` (per call: purpose, provider, model, params, request/prompt/response sha256, prompt, response, tokens in/out/thinking, latency_ms, attempt, sent, outcome, fallback, error; ferry: 6 rows over 3 runs, 2 Fake ok, 2 Fake replayed, 2 Gemini ok); run folder `answers.json` (answers with verification results and flags, `calls`, `answer_model`, `disclosure` with bytes sent, tokens, chunk ids sent, cost, attempts, `readback`, `prompt_sha256`, `schema_status`, `stage_seconds`, `run_record`), `answers.md`, `review.md`, `pages/*.png`, `LATEST`, `latest.json`; `stopped.json` if answering stops | counts, hashes, versions, timings (call 1, call 2, verify/readback), model calls, cost, errors (flags, `schema_status`, `stopped.json` reason), resources (run record) | — |

### Stages with no receipt of their own

- **Reconstruction**: no separate receipt; only the parsing entry (`m2_model`)
  and the extraction table files describe it.
- **Extraction for a text-layer PDF**: none (nothing runs; the route says so).

### Gaps that apply across stages (found, not changed)

1. **A failure in extraction or build writes nothing to the run folder.**
   `run_controller` and `run_build` end with `SystemExit`; the run folder then
   holds only `gate.json` and `gate.log`, no `stopped.json`, and `LATEST` is not
   updated. The reason is printed to stdout only. (`stopped.json` is written only
   when answering stops.) Read from `scripts/answer_ticket.py`, not run.
2. **A gate that does not pass (RED / NEEDS_ATTENTION) has no run folder:** its
   `gate.json` stays in `out/_pending_<sha12>_*`; the DB receipts are complete.
3. **A `--reuse` run keeps no gate, extraction or build record in its folder**
   (`…034343Z-2b8ae0`, `…034420Z-0ebbb0` have no `gate.json`); its
   `stage_seconds` for those stages are near zero; the records are those of
   the first run and in the DB.
4. **Build and extraction records sit outside the run folder** and contain
   absolute local paths (`conservation.build_run_dir`, `frozen_verify` keys,
   `extraction_routes[*].run`, `manifest.json` `pdf`). A dashboard must not
   show these fields.
5. **Retrieval and profiling are recorded only in the pack file,** not in the
   database.
6. **Resources:** GPU peaks are recorded for the embedder, reranker and OCR;
   CPU time and RAM per stage are recorded nowhere (the run record has machine
   totals only).

### Side note on this step

Before this report was requested I had started creating a separate
virtualenv `ui/.venv` (to keep Streamlit out of the shared `.venv`) with a
dry-run dependency resolve; nothing was installed. That command ended with a
console decode error in my own print line. No other file was written.

## Step 1. Environment — done

Ran. `ui/.venv` created from the project's Python 3.11.9; dependency set
resolved with `pip install --dry-run --report` (`--only-binary :all:`), then
written to `ui/requirements.txt` with SHA-256 per wheel (39 packages:
streamlit 1.68.0 and its dependencies, pytest 9.2.0 for the UI tests; all open
source) and installed with `--require-hashes`. The shared `.venv` was not
changed. All commands ran with `PYTHONUTF8=1`.

## Step 2. Dashboard — built

Files (all new, LF): `ui/app.py` (Streamlit pages), `ui/core.py` (no
Streamlit import: token, safe paths, run listing, whitelists, vault, jobs),
`ui/backend.py` (run with the pipeline's `.venv` interpreter: chunk text,
board, review, ask), `ui/.streamlit/config.toml`, `ui/.gitignore` (`vault/`,
`.venv/`), `ui/requirements.txt`, `ui/README.md`.

Security as built:
- Nothing renders before the token check; `UI_TOKEN` from the environment or
  `.env`, compared with `hmac.compare_digest`; missing, empty or shorter than
  16 characters = nothing shown (fail closed). The token is never displayed,
  logged, or passed to child processes (removed from their environment).
- The app refuses to render unless `server.address` is `127.0.0.1`.
- Untrusted text (email, documents, model output, file names, senders) only
  through `st.text` / `st.dataframe`; no `st.markdown`, no HTML, no
  `unsafe_allow_html` anywhere (checked by a test). Labels are fixed strings or
  ids matched by a regex.
- Every displayed value comes through a whitelist in `core.py`; free system
  text (stop reasons, flags, limitations) goes through `scrub()`, which
  replaces paths and key material. Absolute paths in packs
  (`email.path`, `build_run_dir`, `frozen_verify`, route `run`, `reproduce`,
  `run_record`) are never read into the view.
- Runs are addressed by validated ids only (ticket UUID, run id
  `YYYYMMDDTHHMMSSZ-hex6`, `legacy`, `_pending_<sha12>_<suffix>`) and resolved
  inside `out/` with a real-path check; page images by id
  (`<hex8>_pNNN.png`) only from the run's own `pages/`, PNG signature
  checked. Frozen-run images outside the pack are not served.
- No download of raw email bytes (no download button at all); the vault is
  not browsable.
- A ticket whose lane is not GREEN (RED, NEEDS_ATTENTION, anything unknown)
  shows lane, door verdict and reason codes only — in the run view, the
  upload panel (read from `out/_pending_*`) and the board.

Pages: Upload, Runs, Run view, Ask, Security board, Demo mode (sidebar).
"no receipt recorded" is shown explicitly for every stage the run folder has
no record of (Step 0 list; reconstruction always, extraction when no PDF
needed OCR, gate/intake on a `--reuse` run).

Design decisions to know about:
1. **Ask box.** `answer_ticket.py` has no question argument and I may not
   change it, so `ui/backend.py ask` calls the unchanged `answering.run` on the
   ticket's sealed build with the asked question added to the thread as one
   more message ("Dashboard question (local operator)"), then `pack.write`
   into `ui/vault/asks/<ticket>/<run-id>/`. Retrieval, call 2, verification,
   the leak guard and read-back are the existing code. Consequences, stated
   plainly: call 1 sees the whole thread, so the email's own questions are
   answered again in the same call (only the asked one is shown; with Gemini
   this costs a full answering call); and words the operator typed count as
   "in the thread" for the leak guard, exactly as an email sender's words do.
   If call 1 does not extract the text as a question, the page says so.
2. **Review.** `store.review` exists and is used as is, behind extra checks
   (ticket GREEN, door scan CLEAN/INFECTED-explained, the part's latest scan
   CLEAN and not transient). But `store.persist` grants the submitter
   `can_review = false`, and the UI grants nothing, so every review from the
   UI is refused by `store.review` unless someone grants a reviewer with
   `store.grant_access(..., can_review=True)`. The board says so on the part.
3. **Embedder choice** is on the Upload and Ask pages (`worker` = bge-m3 on
   the GPU, `hash` = test embedder). An ask must use the embedder its build
   used; the real ticket needs `worker` (GPU), so I did not ask on it.
4. **Claims/conflicts**: shown when the pack has them (the 5e pack format with
   `asks[].claims` and `conflicts`); older packs show "no claim list in this
   pack" / "no conflict record in this pack".

## Step 3. Tests — run

`tests/test_ui_core.py` (36) and `tests/test_ui_app.py` (9, AppTest), run
with `ui/.venv` only; the full suite was not run (as instructed).

| test | what it shows |
|---|---|
| `test_ui_source_has_no_dict_get` | no `.get(` in `ui/*.py` or `tests/test_ui_*.py` |
| `test_ui_source_never_allows_html` | no `unsafe_allow_html`, `st.html`, `components.html`, `st.markdown` |
| `test_missing_token_shows_nothing`, `test_short_token_counts_as_missing` | only the "not configured" error renders |
| `test_wrong_token_shows_nothing` | error only; a forged run selection in session state still shows nothing |
| `test_not_bound_to_loopback_refuses` | `server.address` 0.0.0.0 → error only |
| `test_right_token_opens_and_the_token_is_never_rendered` | runs list opens; token absent from every element |
| `test_xss_payload_in_email_and_document_text_is_inert` | `<script>`, `onerror`, markdown image in question, answer, sender, document and email text: shown verbatim in text elements only; no markdown/HTML element carries it; page image rendered |
| `test_red_ticket_shows_verdict_only` | RED gate in `out/_pending_*`: lane, verdict, codes; file name, sender, signature absent; no table |
| `test_run_traversal_is_refused` (11 cases), `test_page_image_traversal_is_refused` (10), `test_traversal_in_a_forged_selection_is_refused` | `..`, backslashes, drive paths, absolute paths, wrong image ids refused |
| `test_pack_view_never_returns_paths`, `test_scrub_removes_paths_and_keys` | no path, `reproduce`, `run_record`, chunk-id list in the view |
| `test_stage_receipts_say_no_receipt_explicitly` | 12 stages, never blank |
| `test_upload_to_answer_end_to_end_with_the_fake_provider` (clamd) | upload → vault → `answer_ticket.py` (real gate on clamd, Fake, hash embedder, database `tickets_ui_test`) → progress panel (GREEN, stage timings) → run view (status badges, thread text from the database, payload inert, no tmp paths) → ask box answers only the asked question |

Results: fast run 44 passed, 1 skipped (clamd); with `CLAMD_TESTS=1`:
**45 passed in 22.0 s**; the end-to-end test alone 19.8 s (gate GREEN after
5 s). First end-to-end attempt failed: my payload was inside the question
sentence and the Fake model's sentence rule did not extract it (the run
stopped at answering with exit 3; the UI reported "stopped"); the payload was
moved to its own body line. While patching I truncated my own
`tests/test_ui_app.py` once and rewrote it; nothing else affected.

## Step 4. Checks on the real installation — run

- AppTest smoke on the real `out/` (read-only): demo mode opens the real
  ticket's latest run (`out/592db799-…`, a 5e Gemini run written by the other
  tab) in 2.2 s including the chunk-text read as `answer-cli`; 9 questions,
  153 text elements, 0 markdown elements, no exception. Security board: 1
  GREEN ticket, audit log 4 rows. Ask and Upload pages render.
- Live server (`ui/.venv/Scripts/streamlit run app.py --server.port 8599`
  from `ui/`, throwaway token in its environment): health ok; listening on
  `127.0.0.1:8599` only (netstat); `index.html` references no external host
  (one licence URL in a comment). The bundled JavaScript contains URL strings
  (SVG namespaces, Streamlit deploy and usage-statistics endpoints; statistics
  off in config). Stopped by its PID afterwards.
- `UI_TOKEN` is **not yet in `.env`** (checked for presence and length only):
  until it is added, the dashboard shows only the "not configured" message.
- `work/extract_run/FROZEN.json` `46e3cbf3…`, `test_email/*.eml` `a65dec29…`:
  unchanged. Nothing committed.

## Not run

- Any Gemini or Ollama job through the dashboard (not allowed in this step).
- Ask box on the real ticket (needs the GPU embedder).
- A real AMBER approve/reject: no AMBER part exists, no user has
  `can_review`; the review path (`backend.py review`) has no test.
- The Upload widget itself in a browser: AppTest cannot drive
  `st.file_uploader`; the test calls the same `save_eml` + `start_answer_job`
  the page calls. No manual click-through in a browser, and no
  network-isolated browser check of the frontend.
- The full test suite.
