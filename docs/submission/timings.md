# Timings

## Dashboard end-to-end run on the real email

Ticket `c6bbaac3-2815-4e05-9ed7-bc9d05edcbe3`, run `20261212T143055Z-6869e2`,
started from the dashboard by uploading the real email. Values are from that
run's `extraction_summary.json` (`stage_seconds`); this run's folder is not
in the pack.

| Stage | Seconds |
|---|---|
| Gate (scanner session, whole-email scan 58.3 s, part scans, PDF screen, intake, storage) | 89.96 |
| Extraction (frozen run, hash check only) | 1.97 |
| Build (document model, chunks, embeddings, storage, checks) | 537.60 |
| Answering: load | 0.51 |
| Answering: call 1 (questions) | 6.56 |
| Answering: retrieval | 52.98 |
| Answering: call 2 (answers) | 15.37 |
| Answering: verify and readback | 0.76 |
| Answering total | 78.13 |
| **Total** | **709.42** |
| Pack writing (after the total) | 4.47 |

Two things to read with these numbers:

1. **The OCR extraction was not run again.** The PDF's hash matched a frozen
   extraction, so the 709 s covers only verifying it (2 s). A PDF that has
   not been seen before must be OCR'd first; see below.
2. **The model was live Gemini Flash-Lite, not the fake provider.** The run's
   `answers.json` records `gemini-3.5-flash-lite` (profile `testing`), 2 calls
   sent, 183,737 bytes sent, 65,793 tokens in. The task brief for this pack
   said the run used the fake provider. The record does not support that.

## Final (submitted) run

Run `20261212T161406Z-c346d9`: reused ticket, build and frozen extraction; 3
calls replayed from the record.

| Stage | Seconds |
|---|---|
| Gate | 0.63 (reused ticket, no new scan) |
| Extraction | 2.30 |
| Build | 0.47 (reused) |
| Answering: load | 0.44 |
| Answering: call 1 | 0.04 (replay) |
| Answering: retrieval | 61.41 |
| Answering: call 2 | 0.06 (replay) |
| Answering: verify and readback | 1.01 |
| Identifier reread | 22.45 |
| **Total** | **93.42** |
| Pack writing | 5.38 |

## OCR extraction of the 254-page PDF

From the frozen run's progress record (`receipts/extraction_summary.json`,
`timings`):

- Start 2026-12-11T12:07:58, end 15:49:43: **3.696 h wall clock**.
- Stage 1: 254 pages at 2.57 s/page on average (about 10.9 min of page work).
  Stage 2: 120 table regions at 15.0 s/region on average (about 30 min).
- The event log has 4 gaps over 5 minutes with no events (9.3, 14.9, 6.8 and
  119.7 min; about 150.7 min in total), so the wall clock includes long idle
  time. Wall clock minus these gaps is about 1.2 h. This is an estimate from
  the log, not a recorded figure.

Figures given in the task brief that the records do not show:

- "first run 1.44 h for 254 pages": **not verified**. No receipt or log
  records 1.44 h; the recorded wall clock is 3.696 h.
- "rerun about 21 min": **not verified**. No record of a full rerun of the
  254-page extraction was found.

Extraction time grows with page count and with the number of tables sent to
the second reader.

## Build in more detail

From the build report of build `13f7a84d…` (the build the final run reused):

| Step | Seconds |
|---|---|
| Load and gate check | 17.24 |
| Embedder start | 19.80 |
| Document model | 1.54 |
| Chunks | 5.00 |
| Embedding | 69.91 |
| Embedding checks (determinism rerun) | 72.01 |
| Store | 13.38 |
| Store checks (readback, identities, HNSW recall) | 700.27 |
