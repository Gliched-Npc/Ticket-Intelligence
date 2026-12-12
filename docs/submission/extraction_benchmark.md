# Extraction model benchmark (10 hard pages)

This is a summary of the benchmark run on 10 Dec 2026, before the full
extraction. The raw records are in `work/`, which is not in the repository
(it holds page images and model files): `work/selection_rule.md`,
`work/dpi_test.md`, `work/runs.json`, `work/results/*.json`,
`work/results_variants/*.json`, `work/not_measured.json` and `work/logs/`.
Every number below is copied from those files.

## Pages

The 10 pages were chosen from `Financial.pdf` by a rule written before any
model ran (`work/selection_rule.md`, rendered with pypdfium2 at 150 DPI):

- 2 sideways or rotated pages;
- 3 chart or image pages;
- 4 of the densest numeric-table pages;
- near-blank pages excluded.

Three of the four table pages are also sideways, so 5 of the 10 are rotated.
The sample is deliberately hard. It is not random, so it does not represent
an average page.

## Candidates

| Candidate | Status | 10 pages: seconds (total / mean / max) | Peak GPU over baseline | Errors / token-cap hits |
|---|---|---|---|---|
| PP-OCRv5 + table pipeline (classic, no VLM), 150 DPI | ran | 43.5 / 4.4 / 7.3 | 2,277 MiB | 0 / 0 |
| Granite-Docling 258M, 200 DPI | ran | 2,122.5 / 212.2 / 882.9 | 1,666 MiB | 0 / 1 |
| PaddleOCR-VL official pipeline | **not run within budget**: out of memory while loading, under 5,600 and 5,900 MiB caps | — | uncapped page-85 run: card full | — |
| PaddleOCR-VL 0.9B (transformers), whole pages | not run (table crops instead, below) | — | — | — |
| Qwen3-VL-2B-Instruct | skipped by the author's instruction (only a page-85 DPI-test output exists) | — | — | — |

Table crops (5 crops):

| Candidate | seconds (total / mean / max) | Peak GPU over baseline |
|---|---|---|
| Granite-Docling 258M | 376.6 / 75.3 / 147.0 | 1,416 MiB |
| PaddleOCR-VL 0.9B (transformers) | 525.9 / 105.2 / 140.9 | 4,731 MiB |

Table arithmetic on the 10 pages (self-consistency, not ground truth;
`work/results/checks.json`):

| Candidate | PASS | FAIL | NOT_CHECKABLE |
|---|---|---|---|
| Granite-Docling | 2 | 1 | 3 |
| PP-OCRv5 classic | 2 | 3 | 1 |

## Accuracy against a reference: one table only

Page 85 (12 rows, 77 numeric tokens) is the only page with a reference. It
was transcribed by hand by Claude from the 200 DPI image and **not checked by
a second person**. Score: in-order recall of the 77 tokens (scorer v2,
`work/dpi_test.md`).

| Candidate and DPI | Page-85 recall |
|---|---|
| Qwen3-VL-2B, 150 DPI | 77/77 |
| PaddleOCR-VL official pipeline, 150 and 200 DPI (both over the GPU budget) | 77/77 |
| Granite-Docling, 150 DPI | 0/77 (table emitted empty) |
| Granite-Docling, 200 DPI | 68/77 |
| PP-OCRv5 classic, 150 DPI | 63/77 |

## DPI

- Qwen3-VL-2B: 150 DPI chosen. 200 and 300 DPI went over the 6 GB GPU
  budget.
- Granite-Docling: 200 DPI. At 150 DPI its table came out empty.
- PaddleOCR-VL official pipeline: 150 and 200 DPI scored the same, but both
  were over budget.

## What the pipeline uses, and how it ran on the full document

The extraction code (`extraction/`, pins in `extraction/common.py`):
- **Stage 1** on every page: the PP-OCRv5 classic pipeline. It is the
  fastest by far (4.4 s per hard page here) and fits the budget.
- **Stage 2** only on table regions that stage 1's rules flag:
  PaddleOCR-VL on a crop.

Full run on `Financial.pdf` (`stage_reports.md`, `timings.md`):
- stage 1: 254 pages at 2.57 s per page;
- stage 2: 120 regions at 15.0 s per region;
- 887 model calls;
- recorded wall clock 3.696 h, of which about 2.5 h was idle gaps.

## Not measured (from `work/not_measured.json`)

- No candidate ran on all 254 pages during the benchmark. Whole-document
  figures there were extrapolations.
- Text accuracy (words, names, reading order) was not scored on any page.
- Chart values were not checked.
- Each page was run once, and timing variance was not measured.
- Speed-ups (batching pages, CUDA graphs or torch.compile, a vLLM server)
  were not tried.
- Qwen3-VL-4B was not run: about 8.9 GB in bf16, over budget.
- The pages come from one document. Other layouts were not benchmarked.
