# Docling Tables on Text Pages: Implementation Plan

> **For agentic workers:** use superpowers:executing-plans, task by task. Steps use checkboxes.

**Goal:** on pages with real text, tables are read by standard Docling instead of our spacing rules.

**Architecture:** Docling runs in its own environment as a worker process and returns the tables of a PDF
(cells, header marks, boxes). `NativeTextAdapter` still reads the words, paragraphs, headings and figures;
words inside a Docling table box go to that table. If Docling fails, today's reader is used and the report says so.

**Tech stack:** docling 2.159.1 (`work/.venv-docling`, already installed), pypdfium2, pytest. No new dependency
in the app environment.

**Spec:** `docs/9_table_reader_comparison.md` (measurements, causes, weak points).

**Status:** waiting for the user's approval. No code written.

## What does not change
- The scanned route (PP-OCR, table models, PaddleOCR-VL), chunking, embedding, search, answering, lanes, database schema.
- Charts, conflict checks and cross-statement checks. The false-conflict problem is separate work.

## Global constraints
- General rules only: no report name, page number or value in code. `tests/test_no_document_specifics.py` must pass.
- Use Docling's own header marks. Never pass its tables through `grid_header_labels`.
- Local only: `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, remote services and external plugins off.
- PDF bytes are parsed only in a separate process with a deadline, as today (`ticketgate/isolated.py`).
- One GPU process at a time; the worker exits before embedding starts.
- Speed limit: 2 s a page on average, over a whole report.
- Branch `docling-tables` from `test-all`; one commit per task; no push, no merge without the user's word.
- The answer key and the pass rule stay frozen.

## Review focus
1. A number glued from two rows (`8,8926,836`): must never be stored as a value. Task 3.
2. Docling crashes, hangs or runs out of GPU memory: the report is still read by the old reader, and it says so. Tasks 2, 4.
3. A sideways page: words and Docling boxes must be in the same coordinates. Task 1.
4. A table with no header, or with a blank header cell: column shown as "header unknown", never guessed. Task 3.
5. Text beside or under a table: must stay in the paragraphs, neither lost nor stored twice. Task 3.

## Files
| File | Change |
|---|---|
| `scripts/docling_worker.py` | new: runs in `work/.venv-docling`, PDF in, tables JSON out |
| `ticketgate/docling_tables.py` | new: starts the worker; turns its JSON into `D.Reading` |
| `ticketgate/adapters.py` | page rotation; `build(pdf, tables=None)`; version `native-text/3` |
| `ticketgate/isolated.py` | `native_document(data, tables=None, timeout_s=None)` |
| `scripts/build_index.py` | runs Docling before both `native_document` calls; report entry |
| `tests/test_native_rotation.py`, `tests/test_docling_tables.py`, `tests/test_docling_worker.py` | new |

---

### Task 1: Read sideways pages upright

**Files:** modify `ticketgate/adapters.py` (`_words`, `_figures`); test `tests/test_native_rotation.py`

**Produces:** word and figure boxes in the page as displayed (`pt_top_left`), for rotation 0, 90, 180 and 270.

- [ ] **Step 1: failing test.** Build one PDF page with a 4-column table using `_scaled_pdf`, and the same page with
  `/Rotate` 90, 180 and 270 and its text drawn so that it displays upright.
  ```python
  @pytest.mark.parametrize("rot", [90, 180, 270])
  def test_rotated_page_gives_the_same_words(rot):
      assert [w.text for w in words(rotated(rot))] == [w.text for w in words(rotated(0))]
  ```
  Also assert that every box lies inside `page.get_size()`.
- [ ] **Step 2:** `.venv/Scripts/python -m pytest tests/test_native_rotation.py -q`. Expected: the rotated cases fail.
- [ ] **Step 3:** map each character box and image box from PDF space to the displayed page with `page.get_rotation()`,
  once, before words are grouped.
- [ ] **Step 4:** the new tests pass, and so do `tests/test_native_*.py tests/test_rag_units.py tests/test_figure_geometry.py`.
- [ ] **Step 5:** commit `Reading: a sideways page is read upright`.

### Task 2: Docling worker

**Files:** create `scripts/docling_worker.py`, `ticketgate/docling_tables.py`; test `tests/test_docling_worker.py`

**Produces:**
- `read_tables(pdf: bytes, n_pages: int, *, python=DEFAULT_PYTHON, model_dir=DEFAULT_MODEL_DIR, timeout_s: float | None = None) -> dict[int, list[dict]]`:
  page number to tables, `{"bbox": [x0, top, x1, bottom], "n_rows", "n_cols", "caption": str | None, "cells": [{"r0","r1","c0","c1","text","header": bool}]}`.
  Boxes are points, top-left origin, displayed page.
- `class DoclingError(RuntimeError)`; default deadline `120 + 2 * n_pages` seconds.

- [ ] **Step 1:** put the layout and TableFormer files in `work/models/docling` with
  `docling-tools models download layout tableformer -o work/models/docling`; pin the sha256 of every file the worker loads
  in `MODEL_FILES`, as `ticketgate/rerank.py` does. The worker stops if a hash differs.
- [ ] **Step 2: failing tests.**
  ```python
  def test_missing_python_is_an_error():      # DoclingError, message names the path
  def test_deadline_kills_the_worker():       # stub worker that sleeps; DoclingError; process is gone
  def test_worker_crash_is_an_error():        # stub worker exits 3; DoclingError
  @slow
  def test_reads_a_simple_table():            # synthetic_report_pdf(): one table, its header cells marked, its box on the page
  ```
- [ ] **Step 3:** worker options: `do_ocr=False`, TableFormer `ACCURATE`, `artifacts_path=model_dir`; run with `python -I`,
  offline environment, input and output through a temporary folder that is always deleted.
- [ ] **Step 4:** tests pass, the slow one with `RUN_SLOW=1`.
- [ ] **Step 5:** commit `Reading: Docling worker for tables on text pages`.

### Task 3: Docling tables in the document model

**Files:** modify `ticketgate/docling_tables.py`, `ticketgate/adapters.py`; test `tests/test_docling_tables.py`

**Consumes:** the table dicts of Task 2.
**Produces:** `to_reading(table: dict, page_words: set[str]) -> D.Reading`;
`NativeTextAdapter.build(pdf_bytes, tables: dict[int, list[dict]] | None = None)`.

Rules, all decided here:
- **Columns:** the distinct header texts over a column, top to bottom, joined by a space; none gives `None`.
- **Extra header rows:** rows at the top without a header mark whose filled cells are all units or periods
  (`D.find_unit`, `D.is_period_label`) are header rows too.
- **Row label:** the first column that is mostly text; the next text column joins it only if it has no header.
  All other columns stay as cells, including notes and rankings.
- **Number check:** every space-separated part of a cell that contains a digit must be a word on the page.
  If not: `raw=None`, `kinds=["unverified"]`, and the row flag `unverified_cell: <column>: <text>`. The value is then
  never used as a fact or in a sum.
- **`tables` given:** the spacing-rule table detection is off for that document. **`tables=None`:** exactly today's behaviour.
- **Title:** Docling's caption, else the single line directly above the table (at most 2 line heights away).

- [ ] **Step 1: failing tests** (made-up names and values).
  ```python
  def test_two_level_header():         # columns == ["2031 Gross", "2031 Net", "2030 Gross", "2030 Net"]
  def test_unit_row_joins_header():    # columns == ["Outturn £'000", "Estimate £'000"]
  def test_blank_header_is_unknown():  # columns[1] is None; headers_complete is False
  def test_space_thousands():          # cell "16 999" -> value 16999.0
  def test_glued_number_is_not_a_value():   # "8,8926,836": raw None, kinds ["unverified"], row flag present
  def test_leading_number_column_keeps_label():  # ranking | name | value -> label is the name
  def test_words_go_to_one_place():    # table words only in the table block; text beside it only in the paragraph
  def test_without_tables_nothing_changes():     # build(pdf).model_sha256() == build(pdf, None).model_sha256()
  ```
- [ ] **Step 2:** run them; they fail.
- [ ] **Step 3:** implement. In `_page_blocks`, table boxes are taken out of the text flow the way figure boxes are.
  Arithmetic, unit and quality class are set as `_table_block` does today; reader name `docling 2.159.1`.
- [ ] **Step 4:** the new tests and all non-database tests pass.
- [ ] **Step 5:** commit `Reading: tables from Docling with a number check`.

### Task 4: Use it in uploads and batches

**Files:** modify `ticketgate/isolated.py`, `scripts/build_index.py`; test `tests/test_isolated.py`, `tests/test_rag_db.py`

Single upload and batch both go through `build_index.py`, so this covers both.

- [ ] **Step 1: failing tests.**
  ```python
  def test_docling_failure_falls_back():    # read_tables raises -> document built, report["table_reader"][part] starts "spacing rules: "
  def test_docling_used_is_reported():      # report["table_reader"][part] == "docling 2.159.1"
  def test_fully_scanned_pdf_skips_docling():  # every page needs OCR -> read_tables not called
  ```
- [ ] **Step 2:** run them; they fail.
- [ ] **Step 3:** one helper in `build_index.py` used by both call sites: `Iso.pages_needing_ocr` decides whether to skip,
  then `read_tables`, then `Iso.native_document(data, tables)`. Print one line when the old reader had to be used. Record seconds under `times["tables"]`.
- [ ] **Step 4:** full test suite with Docker: no failures.
- [ ] **Step 5:** commit `Build: text pages use Docling tables, old reader as fallback`.

### Task 5: Measure through our own code

The 92% was Docling alone. This measures what the project would store.

- [ ] **Step 1:** score the 208 cells from the `D.Document` built by the new code, with the frozen key and rule.
  **Pass: at least 187 (90%).** Report every page, including any that got worse.
- [ ] **Step 2:** count over the 8 reports: number cells with unknown header (45% before, on 7 reports), `unverified` cells,
  and pages where the old reader found a table and Docling did not. Look at 10 of those pages.
- [ ] **Step 3:** rebuild the shortest and the longest report (78 and 332 pages). Pass: Docling at most 2 s a page.
- [ ] **Step 4:** list document-check flags before and after for those two, and judge each new flag on its page.
- [ ] **Step 5:** write results in `docs/9_table_reader_comparison.md` and `docs/7_progress.md`; commit.

If a pass line is missed: stop, report the cause by stage, change nothing to make the number fit.

### Task 6: Proof on reports nobody has opened

- [ ] **Step 1:** the user supplies 4 public reports, or approves a named list for download. Code is frozen first.
- [ ] **Step 2:** 4 random pages each, same method: key written and frozen before the reader runs. The user checks 20 rows.
- [ ] **Step 3:** score once. **Pass: at least 80% fully right**, and better than the old reader on the same cells.
- [ ] **Step 4:** ask 10 questions per report whose answers are table cells; record right, wrong and not answered, old reader against new.
- [ ] **Step 5:** report. The user decides on merging.

## Known limits after this plan
- A real number placed in the wrong row passes the number check. Sums catch only some of these.
- A table Docling does not see is stored as text; the "not checked" notice covers pages with many numbers.
- Existing tickets keep their old tables until they are reprocessed.
- Scanned pages still use the old header code, including the `£000` bug (cause 3 in the comparison). Next piece of work.
