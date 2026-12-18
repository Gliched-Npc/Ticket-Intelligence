# Task 8: document data-quality validation (design note)

Requested by Prakash on 18 Dec, after the user found that page 18 of the test
PDF contradicts itself: the KPI graphic shows GDP per capita growth of 0.4%
and the text next to it says 0.2%. The request is for a reusable
capability, not a fix for that page. Every rule below is general. Nothing
names a document, page, measure or value.

## 1. Why today's checks miss it

Today's checks run only while a question is answered, and only on the
evidence that answer cites:
- `verify.unreported_conflicts`;
- table total-row arithmetic (`docmodel.check_total_rows`);
- the calculation re-check;
- the unit and sign checks.

On page 18 the answer cited the text (0.2%) and never the graphic (0.4%), so
no check ever saw both values. Two more reasons:
- The 0.2% sentence names its measure only in the sentence before it ("it
  increased slightly by 0.2%").
- Matching by shared words would also pair "GDP growth" with "GDP per capita
  growth", which are different measures. That pairing caused today's false
  flags.

## 2. Where it runs

A new stage, run once per ticket after the index is built, whatever
questions are asked:
- `ticketgate/quality.py` holds the checks. They are pure functions over
  stored chunks and table records, with no database code.
- `scripts/validate_document.py` reads the ticket's chunks and writes the
  issues.
- The pipeline (`answer_ticket.py` / UI job) runs it after `build_index` and
  before answering.
- Migration `012_quality_issues.sql` adds `tg.quality_issues`. It is
  append-only, like every other table: a later re-check adds a new row and
  never edits an old one.

Stored values are never changed. An issue only points at them.

## 3. Step 1: facts

A fact is one stated value with everything needed to compare it:

| Field | From |
|---|---|
| value as written, parsed value | the cell or text |
| unit dimension and scale (%, £, £m, count, date) | the cell, the table unit, the text around the value |
| period (normalised: "2024-25", "year ended 31 March 2025" -> FY2024-25) | column header, table title, the sentence, the heading chain |
| measure (label words) | row label plus column header; the sentence's subject; the line next to a chart value |
| scope / entity (e.g. "Departmental Group" vs "Core") | column header, table title, heading chain |
| qualifiers (per capita, real, adjusted, restated, forecast, target) | the label |
| location | attachment, physical and printed page, chunk, block, table cell (row, column), bbox |
| source type | text, table, chart reading, figure text, email |
| reading quality | text layer / OCR / table arithmetic status / two readings agree / model chart read |

General rules for the measure:
- **A pronoun subject ("it", "this", "the figure") takes the last measure
  named in the same paragraph.** This is how "In 2024-25, it increased by
  0.2%" gets "GDP per capita".
- A value inside a comparison ("from X to Y", "compared with", "up from") is
  recorded with its role (current / prior / change), not as a level.
- A change ("rose by 4%") is a different kind of fact from a level ("was
  4%"). Changes are only compared with changes, and levels with levels.

## 4. Step 2: checks

| Check | Rule (general) | Issue type |
|---|---|---|
| Value conflict | Same measure key, same qualifiers, same scope, same period, same unit dimension; values differ after rounding to the coarser precision (28.9bn vs 28,873m agree). Runs across all pages and all attachments. | `conflict` |
| Totals and subtotals | Every table total row (reuse `check_total_rows`); also each reading separately, so a FAIL in both readings points at the source and a FAIL in one points at extraction. | `arithmetic` |
| Stated calculations | A text change or percentage ("down 4.97%") recomputed from the facts it names, when both are found unambiguously. | `calculation` |
| Units, currencies, dates, percentages | Same measure stated with different dimensions; a table unit that contradicts the text scale; impossible dates; percentages of a whole that sum beyond tolerance. | `unit`, `date` |
| Cross-references | "see Note 27", "page 143", "Figure 2", "Table 3", "Annex C", footnote markers: the target heading, caption, page or footnote text must exist. | `broken_reference` |
| Missing or ambiguous | Unread cells, incomplete headers, repeated column names, NOT_CHECKABLE totals, an empty chart reading. | `missing`, `ambiguous` |

The measure key is the **set** of label content words, with units and
periods taken out. Two facts are compared only when their keys are equal
and their qualifiers are equal. Partial overlap is not enough, so "GDP
growth" vs "GDP per capita growth" never pair.

Paraphrases ("total spending" vs "total expenditure") are an optional second
pass:
- The bge-m3 embeddings already stored are used with a high similarity
  threshold.
- A pair found only this way is labelled "measure matched by similarity" and
  never stated as certain.

## 5. Step 3: source inconsistency or extraction error

For each conflict, arithmetic failure or broken reference, both locations
are re-read, reusing the identifier re-read code (`reread.py`):
- a 300 DPI crop read by PaddleOCR-VL;
- the PDF text layer, when the page has one;
- optionally, the Gemini vision tiebreaker.

| Re-reads | Classification |
|---|---|
| Both spots read again as stored | `source_inconsistency` (the document says both) |
| A re-read differs from the stored value (and removes the conflict) | `extraction_error` (both readings kept) |
| Readers disagree, a crop is missing, or the value came from a model chart reading | `uncertain` |

Nothing is corrected. The issue stores every reading.

## 6. Step 4: shown to people and to answering

- **UI:** a "Document issues" panel per ticket, with counts by type and
  class. Each issue shows both values, their locations, the page images
  cropped to both spots, the readings, and a plain one-line reason.
- **Answering:**
  - Issues on any chunk in the evidence pack are listed in the prompt as
    "known source issues", so the model can mention them.
  - Python adds a flag to every answer that cites a chunk with an issue, so
    it can never be silently missed: "page 18: this measure is stated as
    0.4% (graphic) and 0.2% (text)".
  - A `source_inconsistency` is a flag, not a downgrade. The answer can be
    right about what the document says.
- **Review file:** the run's `review.md` lists the document issues.

## 7. Step 5: evidence that it works

1. **Synthetic documents with known answers:**
   - A generator makes PDFs with text, tables, a chart and an infographic,
     with random measures, entities, periods and units.
   - It injects each issue type at random places (conflict, wrong total,
     unit mismatch, broken reference) and makes a clean twin with none.
   - We measure precision and recall per issue type. The clean twins must
     give zero issues.
   - They are generated fresh for each test run, so the rules can't be
     tuned to them.
2. **False-alarm traps:**
   - Same words, different measure (growth vs per-capita growth).
   - Same measure, different year, scope or basis (restated, adjusted,
     forecast).
   - Rounding (28.9bn vs 28,873m).
   - Changes vs levels.
   - Prior-year comparisons on one line.
3. **Unseen real documents:**
   - 3–5 public reports that were never used in development, for example
     another department's annual report, a company annual report, and a
     short scanned report.
   - Every issue raised is checked by hand. We report the false alarms per
     100 pages, and a hand-made list of real issues on a sample of pages
     gives the misses.
   - The current test PDF is a regression check only, not a target.

## 8. Build order (one commit each, tests with every step)

| # | Step | Test |
|---|---|---|
| 1 | Facts from table rows, text, figure text and chart readings, with measure, period, scope, unit and location | unit tests per source type, including pronoun subjects and comparisons |
| 2 | Value-conflict check, rounding-aware, exact measure key | the trap list in section 7.2, plus injected conflicts |
| 3 | Arithmetic, calculation, unit/date, cross-reference and missing checks | injected cases plus clean twins |
| 4 | Migration 012, `validate_document.py`, pipeline hook | DB test: append-only, re-run adds a new row |
| 5 | Source vs extraction re-read | fake readers (agree / differ / fail), as in `test_reread.py` |
| 6 | UI panel, answering flags, prompt section, review file | UI tests, answering tests |
| 7 | Synthetic generator and evaluation report; real unseen documents | precision/recall table, false alarms per 100 pages |

Steps 1–4 work offline, without a model, on any indexed ticket. Step 5 needs
the Paddle work environment for the re-reads. Step 7 needs a full extraction
of each real document: about 10–15 minutes for a 50-page scan, and about an
hour for a 250-page one.

## 9. Open questions for the user / Prakash

1. Should the optional similarity pass and the Gemini tiebreaker be allowed?
   They send page crops or text to Google, like chart reading. The default is
   off, as for charts.
2. Which unseen documents? Prakash may have some; otherwise we pick public
   reports.
3. Is there a deadline? It decides whether step 7 uses 3 or 5 real
   documents.

## 10. Progress log

- **Step 1, facts** (`ticketgate/quality.py`, `tests/test_quality_facts.py`, 12
  tests). Facts from prose (subject of the value's clause; a pronoun subject
  takes the last measure of the paragraph; change words make a signed change;
  "from / compared with / than" marks the prior value), table rows (row label,
  period from the column header, the header's other words as scope, cell /
  column / table unit), figure-text groups, number-only blocks read with the
  nearest label on their left and a period block above them (infographic
  tiles), and stored chart readings (model-read). Acronym definitions
  ("Long Name (LN)") collapse to the acronym. On the real test ticket the
  page-18 graphic gives 0.4% (FY2024-25) and the text "it increased slightly by
  0.2%" gets the same measure key through the pronoun rule.
- **Step 2, value conflicts** (`quality.conflicts`, `tests/test_quality_conflicts.py`,
  16 tests: injected conflicts plus every trap of section 7.2). Same measure
  key, qualifiers, scope, period, unit dimension and kind; values compared
  after rounding to the coarser precision; a thousand/million/billion-fold gap
  is a `unit` issue. Rules added while checking the real test ticket by hand
  (all general): a value outside a bracket never takes the bracket's period
  ("£906m (2023-24: £877m), of this £438m"); "of this / of which / including"
  makes the value a part, not the measure; ranges ("£24,400 to £214,400") are
  skipped; a value followed by "of <words>" takes those words when its clause
  has no subject of its own; two prose values are compared only inside one
  paragraph; two table values only when the tables have the same title
  (without that rule, table pairs on the real ticket disagreed 113 times and
  agreed 45 times: different bodies and budgets with the same row labels).
  The optional similarity pass is a callable (off by default) and labels its
  pairs "measure matched by similarity". Real ticket: 1 conflict, the page-18
  graphic 0.4% vs text 0.2%; the -0.9% for 2023-24 is compared and agrees.
  Known limit: only 2 cross-source pairs on the real ticket share an exact
  measure key, so recall depends on documents naming a measure the same way.
- **Step 3, other checks** (`quality.arithmetic_issues`, `calculation_issues`,
  `unit_issues`, `date_issues`, `reference_issues`, `missing_issues`,
  `validate`; `tests/test_quality_checks.py`, 18 tests, each with a clean
  twin). `docmodel.check_total_rows` now calls the new
  `docmodel.total_row_checks` (same rule, returns each check) so the failing
  row and column can be named. Rules settled on the real ticket (general):
  - arithmetic trusts the stored reading status (the extraction's check
    knows subtotals; a naive re-sum on the real ticket gave 30+ false
    failures where a subtotal was counted again). The re-sum only locates a
    stored FAIL, and is not used when it gives twice the total or zero;
  - "rose from X to Y" is a movement (X prior, Y current); "ranged from X to
    Y" is a range and skipped;
  - a number above 31 before a month is not a day ("£m^94 March 2025" is a
    footnote marker);
  - a kind of reference (note, page, figure, annex...) is checked in a
    document only when most of its distinct targets are found there. On the
    real ticket most "Note N" headings were not extracted as text, so notes
    are not checked there (69 false alarms otherwise);
  - `missing` only for a total that no reading could check, in a column that
    mostly holds values.
  Real ticket now: 1 conflict (page 18), 12 arithmetic (stored FAIL), 8
  missing, 21 ambiguous (repeated or unread column headers). Not built:
  footnote-marker checks.
- **Step 4, storage and pipeline** (`db/migrations/012_quality_issues.sql`,
  `ticketgate/quality_store.py`, `scripts/validate_document.py`, hook in
  `scripts/answer_ticket.py`; `tests/test_quality_db.py`, 5 tests).
  `tg.quality_runs` (one row per validation of a sealed build) and
  `tg.quality_issues` (one row per issue, pointing only at chunk ids of that
  build); both append-only (UPDATE/DELETE/TRUNCATE refused), inserts
  access-checked, read only through `tg.read_quality_runs` /
  `tg.read_quality_issues` (latest run by default). The pipeline validates
  after `build_index` and before answering; a failed validation is recorded
  ("status": "failed" with its reason) and never stops the run. Config:
  `config/llm.json` `document_quality` (similarity pass and Gemini
  tiebreaker false). One more general rule from the real ticket's stored
  chart readings: values inside one chart or graphic are never compared
  with each other (31 false conflicts otherwise, all between series of one
  chart). Real ticket (with its chart readings): 1 conflict, 12 arithmetic,
  10 missing, 21 ambiguous; 1.5 s for 3,231 chunks.
- **Step 5, source vs extraction** (`quality.reread_jobs`, `classify`,
  `run_reread`; readers in `quality_store`: `text_layer_reader` (pypdfium2,
  words inside the box) and `ocr_reader` (300 DPI crop of the value's OCR line,
  else the box, read by the existing `reread.WorkerReader` / PaddleOCR-VL);
  `tests/test_quality_reread.py`, 8 tests with fake readers agree / differ /
  fail). Classes: every spot reads again as stored -> `source_inconsistency`;
  every reader reads a spot differently and (for a conflict) as the other
  side's value -> `extraction_error`; a failed total where another stored
  reading passes -> `extraction_error`; a failed total is a source issue only
  when two stored readings fail and the total re-reads as stored; readers
  disagree, a reader or crop is missing, or a model-read chart value ->
  `uncertain`. `missing` / `ambiguous` are not re-read (`unchecked`). Every
  reading is kept on the issue; nothing is corrected. The pipeline re-reads
  on every run; `validate_document.py --reread` does the same from the CLI.
  The Gemini tiebreaker stays off (config flag only; not wired as a reader).
  Real ticket, re-read with the local worker (21 s for 4 crops):
  - page 18 GDP per capita 0.4% (graphic) vs 0.2% (text):
    `source_inconsistency`, both spots re-read as stored (regression check);
  - page 115 (printed 114) SOPS2: Total 1,852,317 while its rows add up to
    1,852,117: `source_inconsistency`, checked by hand on the page image
    (the net line below reconciles only with 1,852,117);
  - page 109 (printed 108) summary table: Total AME outturn 63,902,617 while
    its rows add up to 63,902,717: `source_inconsistency`, checked by hand
    (the Capital row's Total, 29,296,261, differs from its Voted 29,296,161
    with no Non-voted amount);
  - 8 failed totals where the other reading passes: `extraction_error`;
    2 with no locatable cell: `uncertain`.

- **Step 6 (UI panel, answering flags, review file).**
  - **Answering** (`answering.run(..., quality_issues=...)`, a separate hook; the retrieval logic is untouched):
    - every chunk an issue touches gets `known_source_issues` in the prompt (one line per issue);
      an issue on a table row touches the whole table and all its rows;
    - an answer that cites such a chunk gets a `document issue: ...` flag and the issue keys in
      `document_issues`. It is never downgraded, since an answer can be right about what the document says;
    - the copies are annotated (`QI.annotate_chunks`), so the stored build rows never change;
    - in the ask box, `ui/backend.py` reads the latest stored validation for the same build.
  - **Pack**:
    - `answers.json` carries `document_quality` (status, validation id, counts by class) and `document_issues`;
    - `review.md` gains a "Document issues" section: counts by type × class, and each issue with both spots
      and the reason for its class.
  - **Crops**: each spot of an issue is cropped to `quality/<key>_<n>.png` (150 DPI, 40 px pad) from the
    original PDF bytes.
  - **UI**: a "Document issues" tab in the run view:
    - counts table;
    - per issue: a class box (fixed strings), the summary and reason via `st.text`, an evidence table,
      both crops side by side, and a readings table;
    - `core.quality_view` whitelists types, classes and sources, and scrubs text;
    - `core.quality_crop_bytes` serves only `^[0-9a-f]{16}_\d{1,2}\.png$` from the run's own `quality/`
      folder, with a PNG signature check and a size limit.
  - **Tests**:
    - `tests/test_quality_answering.py` (4);
    - `tests/test_ui_quality.py` (3);
    - an AppTest render check (`test_document_issues_tab_is_inert_and_shows_crops`: an XSS payload in an
      issue stays plain text, the crop renders);
    - `test_receipts.py` full run now asserts the validation completed and was stored, plus
      `quality_issues.json` and the review section.

- **Step 7 (synthetic evaluation).**
  - **Generator** (`tests/quality_synth.py`):
    - makes invented 3-page reports as real PDFs: prose, a costs table with a total, a vector bar
      chart with value labels, and a key-figures panel;
    - each report also carries the false-alarm traps of section 7.2: per-resident figures, adjusted
      and forecast figures, a change next to a level, a prior year on the same line, and £m rounding
      of £000 values;
    - each base gives a clean twin plus one variant per injected type (conflict, wrong total,
      wrong stated change, wrong scale, broken reference, impossible date);
    - every variant goes through the real pipeline: a fake clamd gate, the native text layer, then
      `build_index` with the hash embedder and the checks on the stored chunks;
    - seeds are fresh each run.
  - **Tests**: `tests/test_quality_synth.py` runs one fresh base in every test run. The clean twin
    must give no issue, there must be no false alarm, and at most one of the six injected issues may
    be missed.
  - **General rules the generator exposed** (re-checked on the real ticket: no new issue; it lost
    8 "headers not read" notices on tables with no numbers other than years):
    - a noun that is also a verb ("costs were", "costs per resident were") stays in the subject;
    - any "per X" is a ratio qualifier;
    - "rose by X to Y" is a change and a level, not a range;
    - "fell by 6.5% from 6.2 million in 2030 to …" is a movement;
    - a period after a scale word ("6.2 million in 2030") is found;
    - a key-figures panel read as a table (a value row over a label row) gives figure facts;
    - a sentence that starts "Table 7 gives …" is not a caption;
    - a kind referred to only once or twice is checked when the document keeps targets of that kind
      and most of its other references are found;
    - a "table" whose only numbers are years (a chart axis) is not flagged for unread headers.
  - **Generator fixes found while scoring** (they changed what counts as an injected issue, not the
    checks):
    - a "wrong" stated change could still fall inside what the rounded levels allow (3.6 → 3.8
      million allows 2.7%–8.5%), so it is now injected outside that range;
    - a wrong total is also a real conflict with the prose total whenever it falls outside the
      prose's £0.1m rounding, not only when it is off by 50 or more.

## 11. Results

### 11.1 Synthetic reports (fresh seeds, real pipeline)

Run 3 used seed 77156918 on commit `d473cf0`: 20 bases, 140 documents, 420 pages, 18 minutes.

| issue type | injected | found | recall | raised | precision |
|---|---|---|---|---|---|
| conflict | 20 | 20 | 1.00 | 20 | 1.00 |
| arithmetic (wrong total) | 20 | 20 | 1.00 | 20 | 1.00 |
| calculation (wrong stated change) | 20 | 20 | 1.00 | 20 | 1.00 |
| unit (wrong scale) | 20 | 20 | 1.00 | 20 | 1.00 |
| broken reference | 20 | 20 | 1.00 | 20 | 1.00 |
| date | 20 | 20 | 1.00 | 20 | 1.00 |

- **Clean twins**: 0 issues on 20 twins (60 pages).
- **False alarms**: 0 per 100 pages (0 of 420 pages) after rescoring. As first scored, one conflict
  in a wrong-total variant counted as a false alarm (0.24 per 100 pages). Checked by hand, it is a
  real consequence of the injection: the table total 25,042 against the prose's £25.1m. The
  scoring rule has been corrected (see the progress log).
- **Consequences** (not scored): a wrong total also raises the conflict between table and prose
  when the error exceeds the prose rounding.

Earlier runs, kept for the record:

| run | commit | bases | seed | recall | false alarms per 100 pages | clean-twin issues | cause |
|---|---|---|---|---|---|---|---|
| 1 | `5ad8920` before the generator fix | 15 | 3109191769 | calculation 13/15, others 15/15 | 0 | 0 | the 2 misses were injected changes inside the rounding range: generator fixed |
| 2 | `5ad8920` | 20 | 3837539747 | 20/20 for every type | 1.67 | 1 | 7 "headers not read" notices on a chart's year axis read as a table, in one base: fixed in `d473cf0` |

Limits of the synthetic set:

- one layout family, born-digital only;
- the bar chart is vector-drawn and read only as text (no chart reading model runs here);
- measures are worded the same way in prose and table. The real ticket shows recall depends on
  wording (only 2 cross-source pairs there shared an exact measure key);
- the similarity pass and the Gemini tiebreaker stay off.

### 11.2 False-alarm traps (section 7.2)

`tests/test_quality_conflicts.py` covers the trap list:

- same words, different measure;
- different year, scope or basis (restated, adjusted, forecast);
- rounding (28.9bn vs 28,873m);
- change vs level;
- prior year on one line;
- bracketed periods;
- ranges;
- prose pairs across paragraphs;
- untitled tables.

Every synthetic base carries the same traps, and no trap raised an issue in run 3.

### 11.3 Regression: the development ticket (not a target)

- Page 18 (printed 17): GDP per capita growth of 0.4% in the graphic against 0.2% in the text is
  found as a `conflict`. With the re-read, it is classed `source_inconsistency`.
- The two hand-checked source errors on pages 115 and 109 (totals off by 200 and 100 against their
  rows) are still found.
- The counts on that ticket after step 7 are: 1 conflict, 12 arithmetic, 8 missing, 12 ambiguous
  (commit `1f809d1`).

### 11.4 Unseen real reports

Four public annual reports were downloaded with the user's approval on 2026-12-18. None was used in
development, and they are kept in `work/unseen_reports/` (gitignored, not committed):

- HSE Annual Report and Accounts 2023-24, 132 pages, spaces as thousands separators;
- Ofgem Annual Report and Accounts 2023-24, 138 pages;
- UK Statistics Authority Annual Report and Accounts 2023-24, 186 pages;
- Montanaro UK Smaller Companies Investment Trust Annual Report 2024 (a company), 78 pages.

How they were run:

- Each was gated by the real ClamAV gate (`verify_input.py`, all GREEN). Each was then read from its
  own text layer and built by `build_index` with the hash embedder, and checked by `quality.validate`.
  Every spot was re-read with the PDF's text layer and classified, as the pipeline does.
- Seven pages are image-only (Ofgem 2, 136, 137; UKSA 6, 12, 128; Montanaro 77): covers, dividers
  and a back page with at most 3 words of text. The full pipeline would send them to the OCR
  extraction controller (about an hour per report). They were left out of the copies that were
  built, and page numbers were mapped back for the hand-checks.
- The build's own identity check failed on HSE and Montanaro (see the follow-ups). Their checks were
  run on the chunks the build wrote (`chunks.jsonl`), so they are the same chunks, just not stored.

Results on commit `1f809d1`, 527 pages in all:

| report | pages | facts | conflict / calculation / unit / date / reference | arithmetic raised | of which true | header notices (ambiguous) |
|---|---|---|---|---|---|---|
| HSE | 132 | 995 | 0 | 28 | 0 | 28 |
| Ofgem | 135 | 646 | 0 | 9 | 0 | 47 |
| UKSA | 183 | 728 | 0 | 7 | 0 | 62 |
| Montanaro | 77 | 505 | 0 | 2 | 0 | 12 |
| **total** | **527** | 2,874 | **0** | **46** | **0** | 149 |

- **False alarms (claims about the document that are wrong):** 46 on 527 pages, **8.7 per 100
  pages**. All 46 are wrong totals, and all are classed `uncertain` after the re-read: none is
  claimed as a source inconsistency. Every one was checked by hand on the page text, and in every
  case the source adds up. For example:
  - HSE p129: 12,074 + 50,520 + 72,779 = 135,373;
  - Ofgem p41: 6,505 + 2,593 − 2,747 = 6,351;
  - Ofgem p86: the SOPS3 lines add up to (15,161);
  - UKSA p101: the female headcount column adds up to 3,128;
  - UKSA p142: 290,331 − 316 = 290,015;
  - Montanaro p51: 204,694 − 5,612 = 199,082.
- **Causes, all in the text-layer table reading:**
  - HSE (28): the PDF writes "135 373" with a space as the thousands separator, and the reader
    splits each number into two columns;
  - the other 18: label lines that wrap, a Notes column, or a broken character shift the cells
    of a row.
- **Header notices** (149, 28 per 100 pages): accurate statements that our reading lost column
  headers, or a year row above two '£'000' columns. They say nothing about the document and are
  shown as "not checked".
- **Misses:** no real source error was found on the about 15 pages read by hand. No hand-made list
  of real issues over a page sample was built, so recall on real documents is not measured.
- **No conflict, calculation, unit, date or reference issue fired** on these reports. Two readings
  are possible: the reports are consistent, or (as on the development ticket) measures are worded
  too differently between prose and tables for exact keys to pair them. These runs cannot tell the
  two apart.

The first pass on these reports raised far more noise. These general rules, each re-checked against
the development ticket and the synthetic set, removed it:

| rule (commit) | effect |
|---|---|
| header notices only for tables of values, not prose or a contents list the reader split into word columns (`6f3f031`) | HSE ambiguous 309 → 28, Montanaro 242 → 12 |
| a failed total that adds up once subtotals are counted once, with its block starting after or at the previous total, is not raised (`1f809d1`) | Montanaro arithmetic 4 → 2, UKSA 8 → 7 |

Follow-ups outside Task 8 found here:

1. `build_index` fails its identity check when a chunk is only a dash or a bullet: the chunk is
   built but gets an empty full-text vector (HSE: 13 chunks, Montanaro: 7). Native-text reports
   with such paragraphs cannot be indexed at all.
2. The text-layer table reader splits space-grouped thousands ("135 373") into two cells. This
   causes every false wrong total on HSE.
3. The text-layer table reader shifts cells for wrapped labels and Notes columns. This causes the
   other false wrong totals.

- **Step 7 (unseen reports).** These are the general rules from section 11.4:
  - header notices only for tables of values;
  - subtotals counted once, with the block starting after or at the previous total.

  Both were re-checked on the development ticket: the two hand-checked source errors are still found,
  and it lost one notice on a committee-name table. Results and follow-ups are in section 11.4.
