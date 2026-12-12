# Ticket intelligence: submission pack

Start here.

## What the system is

A local pipeline that takes one raw email (`.eml`) with a PDF attachment and
answers the questions in the email thread from the attachment and the thread
itself. Every answer is checked by Python before it is shown. No attachment
is extracted, indexed or sent to a model before it passes the scan. Each
stage writes a receipt: hashes, counts, timings and model versions.

The submitted run answers the assessment email: a three-message thread (one
MIME message and two quoted earlier messages) with the HM Treasury Annual
Report and Accounts 2024-25 (254 scanned pages) attached. It asks 10 questions.
Result: 5 answered, 5 partly, 0 abstain (`answers/answers.json`,
`status_counts`). The author checked every answer against the page images;
this is not an independent review. See `answers/review_by_human.md`.

## The pipeline in one line

`.eml` → ClamAV scan (whole email, then each part) and PDF screen → lanes
(GREEN / AMBER / RED) → per-page routing and OCR extraction (PaddleOCR, frozen
and hash-pinned) → document model (blocks, tables, charts) → chunks →
bge-m3 embeddings → Postgres + pgvector (HNSW and full-text indexes) → hybrid
retrieval + bge-reranker-v2-m3 → Gemini call 1 (find the questions) and call 2
(answer all of them) → Python verification (quotes, numbers, cells, arithmetic,
readback) → answer pack.

## Folder map

| Path | What it is |
|---|---|
| `README.md` | This page |
| `answers/answers.md` | The answers, readable |
| `answers/answers.json` | The same answers, with claims, citations, check results, calls, disclosure, run record |
| `answers/review.md` | Review sheet produced by the run: each claim beside its evidence |
| `answers/review_by_human.md` | The author's verdicts per question (checked against page images; not an independent review) |
| `answers/pages/` | Page images cited by the answers; present only if the pack was built with `--with-page-images` |
| `receipts/` | Run receipts copied from the final run: `extraction_summary.json`, `retrieval_receipts.json`, `identifier_rereads.json` |
| `stage_reports.md` | One section per stage, from the receipts |
| `conservation.md` | Input and output counts and hashes |
| `timings.md` | How long each stage takes |
| `extraction_benchmark.md` | The extraction model benchmark on 10 hard pages: candidates, speed, GPU memory, the one reference table, what was not measured |
| `hardware_software.md` | The machine and the software versions |
| `ai_disclosure.md` | Every external AI model used, what was sent, how often, cost |
| `security_evidence.md` | Scanner and gate evidence for the real email |
| `limitations.md` | What the system does not do, or does only partly |
| `mutation_run.md` | Mutation check of suite 5e: summary and the full log |
| `runbook.md` | Setup, running a new email, replaying the recorded answers, dashboard |
| `MANIFEST.sha256` | SHA-256 of every other file in the pack |

The pack does not contain the email, the PDF, `.env`, the database or the
`work/` folder.

## Final run

Ticket `592db799-d251-47b1-b3d1-6d2cc904fbd4`, run `20261212T161406Z-c346d9`,
build `13f7a84d-7ad3-4e36-829c-f04402e9e9ae`. Answering model
`gemini-3.8-flash`. The run replayed 3 recorded live calls: nothing was sent
over the network during this run (`disclosure.calls_sent` 0,
`calls_replayed` 3).

## How long it takes

| What | Time | Source |
|---|---|---|
| Final run (reused ticket, build and frozen extraction; 3 replayed calls) | 93.4 s | `receipts/extraction_summary.json` `stage_seconds.total` |
| Dashboard end-to-end on the real email (new gate and build, frozen extraction reused, live Flash-Lite) | 709.4 s | UI run record, see `timings.md` |
| OCR extraction of the 254-page PDF (wall clock, including idle gaps) | 3.696 h | `receipts/extraction_summary.json` `timings.elapsed_h` |

No cold end-to-end run was timed, because extraction was frozen; the 93 s
figure excludes the gate, the build and OCR.

Details and caveats: `timings.md`.
