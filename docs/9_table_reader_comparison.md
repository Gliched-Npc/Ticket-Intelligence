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

## Through the project's own code (branch `docling-tables`, commit `d24acc4`)
Same 208 cells, key and rule, scored on the document model the project builds:

| | Value found | Row right | Column right | All right |
|---|---|---|---|---|
| Our code with Docling | 99% | 94% | 98% | **93%** (194) |

No page is worse than the old reader. Pass mark was 187. The key is still unchecked by a second person.
Correction: Docling writes glued cells with a space (`8,892 6,836`); the earlier text here showed them without it.
Both halves are printed on the page, so a words-only check misses them. The code now treats two values in
one cell as unverified, and drops the values of a row with two such cells.

### Fresh run, nothing frozen reused (batch `20261223T134045Z-a5af94`)
| Report | Pages | Upload before | Upload now | Number cells with unknown header, before -> now | Unverified cells |
|---|---|---|---|---|---|
| Montanaro | 78 | 1.7 min | 4.7 min | 30% -> 3% | 23 |
| GIAA | 114 | 6.6 min | 4.7 min | 64% -> 0.5% | 2 |
| DfT | 332 | 24.8 min | 33.2 min | 59% -> 4% | 64 |

Times vary between runs. For DfT, reading the text and tables took 214 s against 7 s before, about 0.6 s a page.
The largest parts of the 33 minutes were the storage checks (936 s; 629 s before) and re-reading 69 cells for
the document checks (593 s), not Docling.

Pages that had a "table" before and none now: 15. For 12 of them the old stored rows were looked at (not the page images): chart labels,
a list of note numbers or no rows at all; no real table was seen among them.

### Document-check warnings
| Report | Before | Now |
|---|---|---|
| DfT | 44 sums, 11 conflicts | 39 sums, 0 conflicts, 30 "note not found" |
| GIAA | 2 sums, 5 "not found" | 0 |
| Montanaro | 0 sums | 4 sums, 2 "not found", 1 "cell not read" |

- **"Note not found" (DfT):** the check runs only when at least half of a document's notes are found. Before, 0%
  were found, so it was silent; now 63% are, so it runs and reports headings it cannot recognise.
- **Sums (DfT):** 6 pages warned before too, 5 are new, 7 are gone. Tables that continue from the page before
  (150, 152, 165, 185) are summed without their first part; others mix balances and totals (259, 260).
- **Montanaro page 15 is a real step back:** a dense 40-row sector table. Docling merged neighbouring rows; the
  merged values are withheld, not stored wrongly, but the old reader read this page without sum warnings.
  The sum check then adds up a column with withheld cells, which it should not do.

## Fixes 1 to 3 and the second fresh run (batch `20261223T150920Z-7f7194`)
| Report | Upload before -> now | Sum warnings | "Note not found" |
|---|---|---|---|
| Montanaro | 4.7 -> 3.4 min | 4 -> 0 | 2 -> 0 |
| GIAA | 4.7 -> 4.2 min | 0 | 0 |
| DfT | 33.2 -> 24.4 min | 39 -> 4 | 30 -> 0 |

208-cell key: 93% (194), unchanged. Suite with slow and clamd tests: 1,169 passed, 1 skipped.
The 4 DfT warnings left match the printed numbers: p298 a printed sign, p312 a total 356 off its two sections,
p185 and p315 off by 1 (probably rounding).
Injection test: 337 totals that agreed were each changed; the old check caught 337, the new one 333. The 4 are
"Total revenue" rows (p259, p260), which are not sums of the rows above.

Bugs found in the Docling wiring and fixed: values stored under another row's label without a flag (DfT p237);
two cells `55 966` stored as 55,966; correct note lists held back; text above and below a table joined into one
heading (GIAA p107); continued tables never linked on text pages.

### Open
- **Wrong year on a column.** Docling stretches a year heading over one column too many: DfT p185 has 2022-23
  values under "2023-24". 28 tables have a repeated dated column name (27 DfT, 1 Montanaro p51), 350 values
  under those names. p185 was compared with the page; the others were not. Such a table gets an "ambiguous" warning, but
  the wrong year is stored and can be used in an answer.
- DfT p237 has no usable values in its merged rows: both readers fail on it, so they are held back.
- The merged-row check needs two values glued in one cell. A merge without that sign is not seen.
- A wrong "Total" directly under a single confirmed subtotal is no longer flagged.
- 4 of 26 page-to-page links join a similar but separate table (p243, 245, 286, 287). It is a search hint only.
- Slow storage check (DfT 985 of 1,466 s): `tg.read_embeddings` gets a row-by-row plan because the tables are not
  analysed after the load. 965 rows took 28 s; 4,317 rows with fresh statistics took 2 s. Not fixed.
