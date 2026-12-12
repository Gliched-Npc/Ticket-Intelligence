# Project state

Snapshot as of 2026-12-12. Deadline: Sat 12 Dec 2026.

The pipeline goal: an email (.eml) with attachments goes through intake,
malware scan, parse, page accounting, OCR, chunking, embedding, storage,
indexing, retrieval and cited answers. Done so far: the gate (intake,
scan, lanes, storage, release) and Task 5b (document model, chunking,
embeddings, pgvector storage, hybrid retrieval, evaluation) and Task 5c
(retrieval repairs, reranker, LLM layer with record/replay, two-call
answering, Python verification, submission pack, one command from a raw
email) and Task 5d (status integrity, canonical calculations, false-flag
fixes, optional chart reading, leak guard, extraction code copy, an unseen
synthetic ticket, packs never overwritten) and Task 5e Phase A (quote-backed
claims, cell provenance, asks, dash rule, source conflicts, quoted-history
attribution, leak guard per field) and Task 5e Phase B (figure text grouped
by geometry, search-normalised text for the text and exact legs, page
furniture and list hygiene, page claims checked against page metadata,
robustness runs). Details and numbers:
`docs/5b_progress.md`, `docs/5c_progress.md`, `docs/5d_progress.md`,
`docs/5e_progress.md`.

## Commits

| Commit | Content |
|---|---|
| `34ef6dc` | Docker stack (Postgres + pgvector, ClamAV), input verification, door scan, pdfid, password hardening |
| `8038cdd` | Task 3b: two-step PDF screen (pdfid + pypdf), `ticketgate` package, tests |
| `5a5e9a7` | Task 5a: generic intake, per-part scans, stored lanes, database, gate tests |
| `762f309` | Task 5a close: NEEDS_ATTENTION, duplicate expiry, trigger freeze (migration 004), append-only proof, mutation check, dict-get test, EICAR self-test |
| `3b564c6` | Task 5b: migration 005, `docmodel`, `adapters`, `chunking`, `conservation`, `embedding`, `ragstore`, `retrieve`, build and eval scripts, gold files, tests |
| `0c77f88` | Task 5c: migration 006, `llm`, `answer`, `answering`, `verify`, `pack`, `rerank`, retrieval repairs, `answer_ticket.py`, held-out gold, tests |
| uncommitted | Ollama fallback restored to qwen2.5:7b (pinned; llama3.1 rejected on licence) and Task 5d: migration 007, `charts`, verification rules D1–D3/D6, packs per run, `extraction/`, fixtures, tests |
| `2ce007e` | Task 5e Phase A: answer contract with asks, quote-backed claims and conflicts, rules A1–A6, pack output, tests, mutation suite `5e` |
| uncommitted | Task 5e Phase B: migrations 008 (search text) and 009 (figure_text kind), `figure_geometry`, chunk hygiene, page claims, `--no-fallback`, canal fixture, tests |

## Rules in force

- Open source only. Local Postgres + pgvector and ClamAV in Docker, data in
  named volumes. Paid LLM APIs optional later.
- Fail closed: an unreachable scanner, a timeout or a size limit means "not
  admitted", never "clean".
- Everything pinned: image digests, Python packages with hashes.
- `test_email/` is read-only, never modified or committed. `.env` is never
  committed or printed.
- No answers hard-coded from the test email; the code must work on any email.
- No dict `get`; use `if key in dict` (enforced by `tests/test_no_dict_get.py`).
- The EICAR string is built in memory only, never written to disk.
- LF line endings (`.gitattributes`).

## What works and was verified by running it

Real test email (50,091,840 bytes, sha256 `a65dec29…a805`), run through
`scripts/verify_input.py --persist` into the main `tickets` database on
2026-12-11 (ticket `937fc87d-6b55-473a-88f6-6ea3fa40fb22`):

- Scanner session trusted: EICAR canary detected; loaded limits
  StreamMaxLength 200 MiB, MaxFileSize 200 MiB, MaxScanSize 500 MiB,
  AlertExceedsMax yes; ClamAV 1.4.7, signatures 28207 (10 Dec 2026).
- Whole email: CLEAN (about 101 s). Text body, HTML body and Financial.pdf: CLEAN.
- Financial.pdf: GREEN. pdfid ran; `/JS` 1 and `/AA` 5, all inside stream
  data; pypdf parsed 2,181 objects with no hits and no parser messages.
- The PDF read back through the database gate has sha256 `fe8901…5369`
  (36,598,469 bytes), the expected value. Another user is refused.
- The `.eml` hash is unchanged afterwards.
- Two quoted earlier messages were found in the body and recorded with
  their dates exactly as written.

Task 5a tests: 307 passed, 0 skipped, in each of 3 full runs (with
`RUN_SLOW=1 CLAMD_TESTS=1`). Mutation check: 24 of 24 rule breaks caught by
a failing test (not re-run for Task 5b).

Task 5b, on the same ticket (details in `docs/5b_progress.md`):

- Frozen run `work/extract_run` verified (259 pinned files) and bound by the
- Build `376058d9-8ddb-4059-8dd2-dbe77e11edf4` (5b/5d build; superseded by `13f7a84d`, see below): 3,311
- Build `376058d9-8ddb-4059-8dd2-dbe77e11edf4` (latest sealed): 3,311
  chunks; conservation 0 uncovered words of 101,131; built = stored =
  embedded = indexed (sets and hashes); re-embedding bit-identical; HNSW vs
  exact recall 1.0.
- Retrieval, 26 answerable gold questions: pre-registered result (build 1)
  hit@10 0.731, MRR 0.412; after rule changes chosen by looking at the
  failures (build 2) hit@10 0.846, MRR 0.475. The no-answer question
  returns evidence in both (wrong).

Tests after Task 5b: 372 passed, 0 skipped, in 1 full run (with
`RUN_SLOW=1 CLAMD_TESTS=1`, 84 s). The 5b tests use the hash embedder, not
bge-m3; the GPU path was checked by the builds above, not by pytest.

Task 5c (details in `docs/5c_progress.md`):

- Retrieval with reranker, old 26: hit@10 0.962, MRR 0.725 (5b: 0.846 /
  0.475). Held-out 12 (written before any retrieval, evaluated once):
  hit@10 1.0, MRR 0.870 (without reranker 1.0 / 0.733).
- One command on the real email: ticket `592db799-…`, build `e40930a6-…`;
  one Gemini Flash-Lite run (2 calls): 9 questions extracted, 9 answered by
  the model's own status, verification flags on 7 of them, readback ok.
  Known weak answers: Q2, Q5, Q7 (see the progress file).
- Scanned unseen PDF: extraction controller launched detached, frozen,
  bound and answered in 125 s (synthetic 2-page scan).
- Tests: 399 passed (`RUN_SLOW=1 CLAMD_TESTS=1`). Mutation check `--suite
  5c`: 6 of 6 verification rule breaks caught.

Task 5d (details in `docs/5d_progress.md`):

- Verification: `missing_evidence` required, "answered" needs a citation and
  no missing evidence (else partly/abstain); canonical calculations with
  named roles, exact £000/£m conversion, Python's result rendered beside the
  model's text, sign check; references, citation ids, years, dates and list
  numbers no longer flagged; rounded values classed "rounded"; leak guard.
  Same six synthetic cases through the 5c and 5d verifiers: every 5c
  failure reproduced and fixed.
- Optional chart reading (`--read-charts`, migration 007), tested on a
  synthetic chart with the Fake vision model; no real vision call made.
- Jailbreak ticket (5 questions): Fake 5 × abstain; Flash-Lite 5 × abstain
  (refusal sentence; a copied rule line in `missing_evidence` caught by the
  leak guard and withheld).
- Unseen synthetic ticket (ferry report, 6-page text PDF + 3-page scan,
  3 forwarded messages): extraction 150 s, total 220 s; Flash-Lite answered
  the two answerable questions correctly and abstained on the third; scan OCR
  exact on every number and "£" (the 5c "�" was a console encoding bug).
- Real email rebuilt with section lines on chart chunks: build `95f75ff1-…`;
  figure questions with a chart chunk in the top 10: 4 of 5 (same as before).
- Packs: `out/<ticket>/<run-id>/` + `LATEST`; never overwritten.
- `extraction/`: copy of the extraction code with launch notes.
- Tests: 434 passed, 0 skipped (`RUN_SLOW=1 CLAMD_TESTS=1`). Mutation check
  `--suite 5d`: 16 of 16 rule breaks caught (5c rules updated + 10 new).

Task 5e Phase A (details in `docs/5e_progress.md`; no re-index):

- Contract: call 1 splits each question into asks (quotes verbatim in the
  question, else the whole question is one ask); call 2 gives per ask a
  status and claims, each claim one citation with a verbatim quote (and for
  table values row label, column header, period; for messages sender and
  date), plus reported conflicts.
- Python: quotes compared after normalisation (whitespace, l/1 and o/0 next
  to digits, q/g inside words); a claim's numbers must be in its quote;
  table values checked against the stored cell; "answered" only if every ask
  is supported, the final text lists the others; a dash or empty cell must
  be "shown as – (no amount printed)", never 0; conflicts need two verified
  quotes; claims from quoted history must carry the quoted message's own
  sender and date; the leak guard redacts only the leaking field and keeps
  the refusal sentence.
- Five rule fixes (each reproduced on a synthetic test first): no zero
  beside a dash cell even with the dash sentence; no quote length floor (the
  quote must hold the claimed value or label, or the stored cell must check);
  "£000" units and names such as "IFRS 17" are not amounts; claims carry
  `value_type` (a date-typed value is valid); "…" joins fragments found in
  order.
- Real ticket, Flash-Lite on build `95f75ff1`: first 5e run
  (`20261212T083857Z-5094a7`) 0 answered / 6 partly / 3 abstain, 31 claims,
  18 not verified; after the fixes (`20261212T091820Z-7af6f9`, call 1
  replayed) 3 answered / 6 partly / 0 abstain, 33 claims, 6 not verified
  (5c: 9 answered by the model's own status, no claims).
- Tests: 487 passed, 0 skipped (`RUN_SLOW=1 CLAMD_TESTS=1`, with
  `--ignore=tests/test_ui_app.py`: that untracked file from the `ui/` work needs
  `streamlit`, which is not installed). Mutation check `--suite 5e`: 40/40 rule breaks caught.

Task 5e Phase B (details in `docs/5e_progress.md`):

- B1: figure regions' OCR lines (with boxes) grouped by geometry into an
  extra `figure_text` chunk (values with the labels under them; timeline
  boxes with the nearest month). Synthetic pairing 120/120 and 158/158;
  on real OCR of rendered synthetic figures every value/month paired with
  its own lines (25/28 exact text, misses are OCR word errors).
- B2: `text_search` (OCR confusables normalised) used only by the full-text
  and exact legs (migration 008; old builds search as before).
- B3: header/footer/number layout regions are metadata, never text or
  headings; a list intro stays with its bullets; long lists split at items
  and keep the intro.
- B4: claim `value_type` "page" checked against the cited chunk's page
  metadata; no quote needed.
- B5: call 1 types asks as deliverable (needs verified claims) or constraint
  (no claim; unit and sign constraints checked by Python, others noted as
  not checked). B6: the prompt says to join quote and value fragments only
  with "…"; a value's fragments must be in its quote in order.
- Local model: `num_ctx` 16,384, `max_output_tokens` 8,192 (user decision);
  measured synthetic run: valid JSON, 138 s, GPU peak 6,689 of 8,188 MiB.
- Final real run, gemini-3.8-flash, `--no-fallback`: `20261212T130812Z-fa4693`
  (3 calls), re-verified by replay after two check fixes as
  `20261212T132823Z-1b8f63` (LATEST, 0 calls sent): 6 answered / 4 partly /
  0 abstain over 10 questions, 30 claims, 0 not verified.
- C1: 7-page synthetic text PDF end to end (semantic split ran, 0
  conservation problems); extraction copy launched on the 3-page scan; the
  Ollama fallback did not truncate the synthetic answer (370/2,048 tokens)
  but would truncate the real one (proposal in the progress file, not applied).
- Real ticket: index rebuilt (build `13f7a84d`, 3,249 chunks). Flash-Lite
  got HTTP 503 twice (4 attempts each, waits 10/30/60 s, counted against the
  cap, fallback refused on budget). gemini-3.8-flash with `--no-fallback`:
  6 answered / 3 partly / 1 abstain over 10 extracted questions
  (`20261212T104220Z-e40183`). Third Flash-Lite attempt (no 503,
  `--no-fallback`, `20261212T105514Z-a7bd35`, same 9 questions as `7af6f9`):
  3 answered / 6 partly / 0 abstain, 28 claims, 2 not verified (was 33 / 6);
  Q8's page claim matches the metadata but has an empty quote.
- Tests 515 passed, 0 skipped; mutation `--suite 5e`: 59/59 killed (baseline 134).

## How the gate works

1. Scanner session: allowed host, deadline at most 1800 s, loaded settings
   checked, image digest read, EICAR canary over the same connection.
2. Whole-email scan. What happens next depends on its verdict:
   - CLEAN: the email is split and the ticket goes on.
   - INFECTED: the email is split and each part is sent to clamd, to find
     the infected part. If a part's own scan explains the detection, the
     ticket is GREEN and goes on. If not, the ticket is RED.
   - A failure that may be temporary is retried; after the limit the ticket
     is NEEDS_ATTENTION. Any other failure (a limit alert, an unrecognised
     reply) makes it RED. In these two cases the email is not split and no
     part is scanned.

   For any ticket that is RED or NEEDS_ATTENTION, whether split or not, no
   content stage runs (no PDF screen, no quoted-message finder) and nothing
   is released.
3. MIME split into every part at any depth; type from magic bytes; every
   part recovered from the stored bytes and its hash compared.
4. Each part scanned separately, with the same retries. Duplicates reuse a
   verdict only within the same session and signature version.
5. Only CLEAN parts are read, by the PDF screen and the quoted-message finder.
6. Lanes: GREEN, AMBER (needs a logged human approve or reject), RED
   (final), NEEDS_ATTENTION (never readable).
7. Later stages read part bytes only through `tg.fetch_released_source`
   (`ticketgate.store.fetch_released_part`): per-user access, ticket GREEN,
   part GREEN or APPROVED.

Database roles: `tg_owner` (owner, cannot log in), `tg_app` (SELECT and
INSERT), `tg_worker` (SELECT, no raw email bytes). Record tables are
append-only through ownership, privileges, `ENABLE ALWAYS` triggers and
event triggers that freeze schema `tg`. Known limit: a superuser can still
switch event triggers off; the app never connects as superuser.

## Known gaps and open decisions

- **Unexplained infected email:** the ticket is RED, no content stage runs
  and nothing is released, but the email has been split and each part sent
  to clamd (step 2 above). To stop before the split is a one-line change,
  but then one infected part would block the clean ones. Not decided.
- **Retries** happen within one run. There is no persistent queue that
  retries a NEEDS_ATTENTION item later.
- **Flaky test, found and fixed:** `test_amber_needs_logged_review` failed
  about 1 run in 5. Cause: the zip fixture stamped its entry with the current
  time (2-second resolution), and the test built the zip twice; when a
  2-second boundary fell between the two builds, the bytes differed in the
  timestamp only. The gate itself returned the stored bytes correctly.
  Fix: every fixture is now deterministic (fixed zip timestamp for the zip
  and Word fixtures, fixed MIME boundaries instead of random ones), checked
  by `tests/test_fixtures_deterministic.py`. After the fix the test passed
  40 of 40 runs alone.
- **Run records** of the real run show commit `5a5e9a7` marked dirty,
  because the close-out work is not committed.
- OCR/extraction exists outside the repository (next section); Task 5b
  reads its frozen output, and Task 5c can start it on an unseen scanned PDF.
- **No-answer detection is left to answering (5c):** retrieval always
  returns a ranked list; neither dense similarity nor reranker score
  separates no-answer questions. The answering rules abstain when the
  evidence is missing; that is checked by the model, not by Python.
- **Retrieval misses after 5c (with reranker):** Q5 failed, Q3 and Q7
  partial on the old 26; reasons in `docs/5c_progress.md` (M1).
- **Verification limits:** Python checks citations, numbers, arithmetic,
  units, source quality and readback. It cannot tell whether the model
  picked the right row, column or year; `review.md` is for a human check.
- **Semantic split** never ran on the real document (no paragraph over 512
  tokens); it ran on the 7-page synthetic canal report (5 paragraphs split).
- **Frozen aux files** (`words.json`, `stage1.json`, `tables.json`, chart
  crops) are not in FROZEN.json; they are hashed at bind time and checked
  against the pinned run hashes, which is weaker than a direct pin.
- **GPU memory (fixed in 5c):** 5b build peaked at 18.8 GB reserved on an
  8 GB card; with batch 8 / 4,096 tokens, a memory-fraction cap and cache
  release per batch, a full re-embed peaks at 5.3 GB reserved.

- **Found in 5d, not fixed:** a percentage column ("Change %") is included
  in the table arithmetic check, so a correct table is "failed" and answers
  get a low-confidence flag; in a scan, the unit can be taken from a column
  header ("%") instead of the title, and a running header can become the
  section heading. A model can over-share in `missing_evidence` (leak guard
  withholds the whole answer, refusal sentence included). The sign check
  flags "fell by 20" against a Python result of -20 (no direction words).
- **Chart reading** has not been run with a real vision model; only Gemini
  models are marked vision-capable (the Ollama fallback is skipped for it).
- **5e limits:** Python does not search for conflicts the model did not
  report, nor check that call 1 found every ask (different models extract
  different question sets: 9 vs 10 on the real email). The Ollama fallback
  (2,048 output tokens, `num_ctx` 8,192) cannot hold the real ticket's
  answer (~8.5–10k tokens): raised to `num_ctx` 16,384 and
  `max_output_tokens` 8,192, but the real prompt still does not fit the
  5,500-token prompt budget. A calculate/reconcile ask answered only by a
  Python calculation (no claim) is not supported. Failed attempts on a 503
  count against our own daily cap. A list is joined only within one page.
  Figure grouping reads position only; pairings are approximate.

## Extraction (outside the repo)

Task 6 (extraction) ran over all 254 pages into `work/extract_run`, which
is frozen: `work/extract_run/FROZEN.json` pins its outputs. A copy of the
code (not the data) is in `extraction/` with launch notes. The run must not be
modified; `FrozenRunAdapter.verify()` checks every pinned hash before use
and fails on any difference.

## Commands

```sh
docker compose up -d                                          # Postgres :5433, clamd :3310
.venv/Scripts/python -I scripts/db_migrate.py                 # migrate main database
.venv/Scripts/python -I scripts/verify_input.py --eml <file> --persist
.venv/Scripts/python -I scripts/verify_input.py --eicar-selftest
.venv/Scripts/python -m pytest                                # fast tests
RUN_SLOW=1 CLAMD_TESTS=1 .venv/Scripts/python -m pytest       # everything
.venv/Scripts/python -I scripts/mutation_check.py             # about 30 minutes

# Task 5c/5d: one command, raw email to submission pack (out/<ticket>/<run-id>/, LATEST)
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider fake --questions auto
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider gemini --profile testing --questions auto
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider gemini --profile testing --questions auto --read-charts
.venv/Scripts/python -I scripts/mutation_check.py --suite 5d          # 5c rules + 5d rules
.venv/Scripts/python -I scripts/mutation_check.py --suite 5e          # 5c + 5d + 5e rules (59)
# one model only, report a failure instead of falling back:
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider gemini --profile live_alt --no-fallback --questions auto --reuse

# Task 5b (worker venv work/.venv-embed, GPU)
.venv/Scripts/python -I scripts/build_index.py --ticket <id> --user <user> --frozen-run work/extract_run
.venv/Scripts/python -I scripts/eval_retrieval.py --gold tests/retrieval_gold.json --ticket <id> --user <user>
```

See `README.md` for setup, configuration and details.
