# Table reader comparison (23 Dec 2026)

No project code was changed. Code measured: `8ab2aba` on `test-all`.

## Method
- 32 pages, 4 from each of the 8 public reports. Candidates are pages with at least 25 numbers in
  the PDF text; order by fixed seed; the first 4 that show a numeric table. Pages studied earlier the
  same day (DfT 150, 165, 186, 312; UKSA 103) were excluded.
- 9 random numbers marked per page. Numbers outside table cells and duplicates were dropped: 208 cells.
- The answer key (value, row label, column header) was written from the page images and frozen before
  the models ran. The current reader had been run (row counts only were seen) after the key was frozen.
- A cell is correct only when the value, the row label and the column header are all right.
- Key and per-cell results: `docs/answer_keys/table_comparison_key.csv`. Marked pages and scripts:
  `out/table_comparison/` (not in git). **The key has not yet been checked by a second person.**

## Results (208 cells)
| Reader | Value found | Row right | Column right | All right |
|---|---|---|---|---|
| Current (spacing rules on PDF text) | 81% | 77% | 32% | **30%** (62) |
| Layout model finds the table, existing rebuild rules, PDF text | 89% | 61% | 73% | **49%** (101) |
| Table models + OCR, existing header code | 91% | 82% | 28% | 25% (52) |
| Table models + PDF text, existing header code | 85% | 78% | 28% | 26% (55) |
| Table models + OCR, corrected header rule (added after seeing results) | 91% | 82% | 55% | 52% (108) |
| Table models + PDF text, corrected header rule (added after seeing results) | 85% | 78% | 55% | **53%** (110) |

- Difference from the current reader, 95% range resampling pages: region rules +2 to +35 points;
  models with corrected headers +5 to +40. The three new options are too close to rank.
- None of these is good enough: 61 of 208 cells were wrong in all four main readers. Docling, added below, is.
- The layout model's table boxes contained all 208 value cells.
- The current reader's rows equal the stored build on 26 of 28 pages (Ofgem has no comparable build).

## Docling (added the same day, after the scores above)
Standard Docling 2.159.1 (layout model + TableFormer accurate mode, PDF text, no OCR) in its own
environment, `work/.venv-docling`. Same pages, same frozen key and pass rule. Scoring from Docling's own
header marks, and a limit of 2 s a page, were fixed before it ran.

| Reader | Value found | Row right | Column right | All right |
|---|---|---|---|---|
| Docling, its own header marks | 99% | 94% | 97% | **92%** (192) |
| Docling, existing header code | 99% | 94% | 52% | 48% (100) |

- 95% range, difference from the current reader: +47 to +77 points; from the best other option: +24 to +55.
- On the 139 cells whose value is printed once on the page: Docling 91%, current 32%.
- Its header marks must be used directly: our `grid_header_labels` throws away half of the gain.
- Whole reports, GPU: 78 pages 41 s, 168 pages 55 s, 332 pages 202 s (0.3-0.6 s a page); start 7 s
  (62 s the first time, with the model download); peak GPU memory 0.9 GB.
- Sideways DfT pages 150, 152, 186, 312 were read as proper tables (looked at, not scored; the sums
  checked on page 150 agree). The current reader scrambles sideways pages.

Misses (16): 9 on DfT 153, where the cells are in place but a long explanation column exceeds the pass rule's
extra-word limit (the rule was not changed); 2 on DfT 45 and 2 on Bankers 23 and 1 on HSE 126, header or row
wrong; 2 on GIAA 100, header text stuck to the number (`£000 2,724`).
Weak point: on the densest page (Bankers 23) some neighbouring rows were glued (`8,8926,836`). A cell whose
number is not in the PDF text shows this: 14 of 1,131 numeric cells on the 32 pages. That check is needed.

## Causes, by stage
| # | Stage | Cause | Evidence |
|---|---|---|---|
| 1 | Our code, table detection (`adapters._table_run_end`) | A table is guessed from line spacing, so it is cut or missed | 39 of 146 current-reader failures: value in no table |
| 2 | Our code, headers (`adapters._table_block`) | Headers lost, or neighbouring words mixed | 66 failures with no header, 37 with a wrong or partial one |
| 3 | Our code, `tables_rebuild.classify` / `grid_header_labels` | `£000` and the day in `31 March 2024` count as data values, so real headers are rejected. This code also serves scanned tables | Column right 28% -> 55% when corrected |
| 4 | Our code, `tables_rebuild.rebuild` | The label column is taken to end at the first number, so digits in labels, note numbers or rankings blank the label | 44 of its 59 row-label failures are blank |
| 5 | Our code, `tables_rebuild` | A space as thousands separator splits the number ("16 999") | 22 of its 23 missing values |
| 6 | Model | Two header levels are flattened, rows are merged on dense or multi-line tables | UKSA 113, UKSA 152, TNA 94, Bankers 23 |
| 7 | Model | A layout box can miss the label column | Bankers 87 |
| 8 | Library (paddlex) | Divides by zero when a detected cell has no area | Bankers 23, models + PDF text |
| 9 | Our code, `NativeTextAdapter` | Page rotation ignored | 19 DfT pages, 982 scrambled rows; none fell in this sample |

PDF text was not the cause in any failure looked at. Chunking stores what the reader gives it.
Embedding, search and answering were not measured here.

## Not done
- PaddleOCR-VL (averaged 15 s per table region on the 254-page scan) was not compared.
- The winner has not been confirmed on unopened reports.
- Table count and pages are small; read differences of a few points as ties.

## Time
On these 32 table-heavy pages the layout and table models took about 0.5 s a page on PDF text (0.6 s on OCR
text); the OCR step they do not need on real-text pages took 2.3 s. Full first uploads on 19 Dec took 4 to 24
minutes for reports of 100 to 332 pages. Docling: see below.

## Tests the same day
Backend, database, scanner and UI tests: no failures. One skip needs `work/extract_run`, which was deleted earlier.
