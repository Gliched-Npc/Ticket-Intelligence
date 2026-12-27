# Test on four reports nobody had used (23 Dec, code c8491c5, no change during the test)

Reports: City of Anna Maria 2022 and Peace Corps FY 2024 (dollars), East and North Hertfordshire NHS Trust 2023-24,
Woodland Trust 2023-24. Eight random table pages each; up to 8 random numbers a page, 202 inside tables. Row, column, unit
and section were written from the page images before any run (`answer_keys/unseen_table_key.csv`, commit 1fb2b7b).
The user checked 23 of 25 randomly chosen rows and reported no mistake. NHS page 109 was drawn again without zeros.

| | old reader | new reader |
|---|---|---|
| value found | 164/202 (81%) | 196/202 (97%) |
| row name | 155/202 (77%) | 188/202 (93%) |
| column name | 29/197 (15%) | 169/197 (86%) |
| unit | 42/188 (22%) | 102/188 (54%) |
| **value, row and column** | **29/202 (14%)** | **165/202 (82%)** |

New reader by report: Anna Maria 40/45, NHS 48/53, Woodland 47/51, Peace Corps 30/53.
Five of the 37 misses are the scoring, not the reader (Woodland p63: four row names followed by their printed
description; Peace Corps p44: the page prints "Acccumulated"). Without them 170/202 (84%). The rule was not changed.

## The 32 real misses
| cause | stage | values | pages | warned |
|---|---|---|---|---|
| a title band as first table row: we take it as data and drop the headings under it, which Docling had marked right | our code | 21 | Peace Corps 46, 47, 48, 51 | yes, no column names |
| rows held back because Docling joined two printed rows, or put the row name in a value column | Docling, held back by our check | 5 | Anna Maria 14 | yes, values left out |
| a row name on two lines split: the value is under the last line only | Docling | 3 | NHS 113, 133 | no |
| sideways table that continues from the page before: its first row becomes the heading | Docling | 2 | NHS 109 | yes |
| "Interest" and "(In Thousands)" cut into two columns | Docling | 1 | Peace Corps 47 | no |

No wrong year was found. Four of the 32 have no warning.

## Also seen
- Unit: a plain "$" is not stored as a unit, and "(In Thousands)" printed above the table or in a lost heading is missed.
- Section: of 49 values whose row is under a named group ("Depreciation"), 32 rows do not carry the group name. Where the same
  row name appears twice ("At 31 May 2023"), the row alone does not say which one it is.
- Not tested: scanned pages (no scanned report found yet), questions and answers.
- These four reports are used up as proof once a fix is based on them. Kept unopened: Materion 2024, North
  Lanarkshire Council 2023-24.
- Tables with a title row above headings marked by Docling: 9 of 30 in Peace Corps, 2 of 105 in NHS (pages 110, 155,
  counted by script, not looked at), 0 of 715 in the 8 older reports, 0 in Anna Maria and Woodland.

## Title-row fix (after the test; these four reports are no longer unseen)
Rule: unmarked rows without numbers above the first row Docling marked as headings are the table's title, not data. If the
marked row holds numbers (NHS p110: a person's pay marked as headings), nothing changes.

| | before | after |
|---|---|---|
| value, row and column, these 202 values | 165 (82%) | 186 (92%), not an unseen score |
| Peace Corps | 30/53 | 51/53 |
| unit | 102/188 | 123/188 |
| 208 values of the 8 older reports | 195 | 195 |

Same Docling output, all 937 tables of the 12 reports compared: names or rows changed in 14 (13 Peace Corps, 1 NHS), no
number lost or altered (the 750 on p48 moved from the row name into its column); 0 of 715 in the older reports. All 21 title-row misses are fixed; 11 real misses are left.

Side effect found while checking: Peace Corps p48 holds 2024 and, lower down under its own headings, 2023 in one table. With
names filled in, the old "no column names" warning was gone and the 2023 rows sat under a title saying 2024. Now a table
that prints its headings again lower down is warned (`heading_check`). 17 tables: 7 in the new reports, 10 in 6 older ones
(e.g. Montanaro p50), all real. Only a warning: the lower part is still not split off or given its own period.

Still wrong: Peace Corps p50, two columns read as one by Docling, so "240 687" is stored as one number (240 and 687 on the page).
The table is warned, the number itself is not.

## Correction (24 Dec): the row score above is too kind
The scorer accepted a row name found anywhere in the row. Where a table has a group column first ("Depreciation") and the
row names in the second column, the reader stores the row without a name and puts the name in a value column. Woodland: 167
of 480 rows in 20 tables; DfT 40 rows in 10 tables; a few elsewhere. Counting only the stored row name:

| value, row and column | first said | strict |
|---|---|---|
| unseen test (before the title-row fix) | 165 (82%) | **143 (71%)** |
| after the title-row fix, not unseen | 186 (92%) | **164 (81%)** |
| old reader | 29 (14%) | 29 (14%) |
| 208 values of the 8 older reports | 195 (94%) | 191 (92%) |

## Questions and answers (24 Dec, code f24d622, no change during the test)
38 questions with answers written first (`answer_keys/question_key.csv`, commit 8df2847), one email per report, loaded with
`ingest_batch.py`, asked with `answer_ticket.py --provider gemini --reuse` (Flash-Lite). Montanaro is an older report.

| report | right | no answer | other figure | not in the report: said so |
|---|---|---|---|---|
| Montanaro | 4/5 | 1 | 0 | 1/1 |
| Peace Corps | 5/8 | 3 | 0 | 1/1 |
| Woodland | 4/6 | 1 | 1 | 1/1 |
| NHS | 5/8 | 3 | 0 | 1/1 |
| **asked** | **18/27 (67%)** | **8** | **1** | **4/4** |
| Anna Maria | not loaded, 7 questions could not be asked | | | |

Other figure: Woodland 3, "total costs" 81.4m on p63; the answer gives total expenditure 69.5m (p62). Both are printed; the question
can be read either way. Four right answers are marked "partly"; two of them for conflicts that are not real (Montanaro 2, 4).

### Why there was no answer
In 7 of the 8 the model's first answer had the right number. Our check rejected it and the repair call then gave up.

| cause | questions |
|---|---|
| lower half of a two-year table is stored under the first year, so the check cannot find the year | Montanaro 1, Peace Corps 6, NHS 6 |
| the year is in the row name ("FY 2025", "at 1 April 2022"); the check looks only at column, title and section | Peace Corps 3, NHS 8 |
| row stored without its name (see the correction above) | Woodland 1 |
| two numbers joined in one cell ("240 687"): refusing is right | Peace Corps 8 |
| first answer came from another table: refusing is right | NHS 4 |

The two-year tables gave no wrong year in 10 questions: 6 right, 4 without an answer.

### Loading
- Anna Maria failed: the PDF is encrypted (opens without a password). `work/extract/controller.py` counts pages with pypdf, which needs
  the `cryptography` package; it is missing in `work/.venv`. Only PDFs with a page that needs OCR reach this. Bay Lake and Bankers are
  encrypted too.
- NHS: 121 contradictions reported; 120 compare the Group table with the Trust table of the same note (p161-170). False alarms.
  They make the check take 10.5 minutes, at loading and again when questions are asked.
- No answer of the 31 was delivered from the database; all went through search (RAG). Not traced yet.

## After the three fixes (24 December, same questions, reports loaded again)

| Report | Right before | Right after |
|---|---|---|
| Montanaro | 4 of 5 | 0 of 5 |
| Peace Corps | 5 of 8 | 6 of 8 |
| Woodland | 4 of 6 | 5 of 6 |
| NHS | 5 of 8 | 6 of 8 |
| All | 18 of 27 | 17 of 27 |

Not in the report: 4 of 4 right, as before. No year or row-name complaint is left for the questions the fixes were meant for.
One question changed from no answer to another figure (NHS 4: current liabilities from p131, not the table on p193).

**Why Montanaro lost all five:** the model's first answers were all right. It wrote "£3,922,000" where the cell says 3,922 under £'000;
the checker (`verify.py`, "the claim states ..., which is not in its quote") compares digits and does not apply the unit, and the
repair call then gave up. The rule is older than these fixes; in the first run the model happened to write "3,922". Only this
complaint stops Montanaro 1, 2, 3, 5 and Peace Corps 7. Montanaro 4 and Peace Corps 8 also name a column wrongly.
One run each: the model words its answers differently every time, so a difference of 1 says little.

**NHS contradictions:** 121 before and after; the split added none. **Loading:** NHS 1,491 s.

**Bay Lake (never used before):** the email run failed at loading: encrypted PDF, same cause as Anna Maria. The table reader alone
read its 6 tables of numbers (p5, 6, 8, 9, 10, 14) without a mistake against the page. It has none of the layouts of fixes 2 and 3,
so it does not prove them.

## After the unit rule and the encrypted-PDF fix (24 December, `edff655`, `40cb001`)

### Two reports asked for the first time
Questions and answers were written down before any run.

| Report | Pages | Loading | Number questions right | "Not in the report" right |
|---|---|---|---|---|
| Anna Maria | 49 | 255 s | 6 of 6 | 1 of 1 |
| Bay Lake | 20 | 93 s | 7 of 7 | 1 of 1 |

Both are short US city reports in whole dollars. They say nothing about tables in thousands, and are easier than the four below.

### The four earlier reports, same questions (not unseen any more)

| Report | First run | After the three fixes | Now |
|---|---|---|---|
| Montanaro | 4 of 5 | 0 of 5 | 4 of 5 |
| Peace Corps | 5 of 8 | 6 of 8 | 7 of 8 (6 if the unit counts, see below) |
| Woodland | 4 of 6 | 5 of 6 | 5 of 6 |
| NHS | 5 of 8 | 6 of 8 | 6 of 8 |
| All | 18 of 27 | 17 of 27 | 22 of 27 (21) |

Not in the report: 4 of 4, as before. The model's first answers were the stored ones, so the difference comes from the checker,
not from new wording. The unit rule was used in exactly the five answers it was made for: Montanaro 1, 2, 3, 5 and Peace Corps 7.

Still wrong or unanswered: Montanaro 4 and Peace Corps 8 (column named wrongly), NHS 4 (p131 instead of p193), NHS 6 (row name
missing), Woodland 3 (69.5m, not 81.4m; the question can be read either way).

### Found in these runs, not fixed
- **Peace Corps 4:** the first answer said "$461,551 thousand (or $461,551,000)" and was right. The full amount was flagged, and the
  repair call rewrote it as "461,551 $", without "thousand". First real case of the repair step making an answer worse.
- **The checker accepts a wrong size when the digits match:** "£3,922 million" for a cell 3,922 under £'000 passes. Older than the
  unit rule (made-up case, not seen in a real answer).
- **Anna Maria p14:** the stored table has no values for the rows General Government and Interest. The sum check flagged it.
- **Anna Maria p9:** false warning; the sum check adds the row above the group (deferred outflows) to Total liabilities.
- **Montanaro 2** is marked "partly" for conflicts that are not real (net revenue compared with other rows).
- All 46 answers came from search (RAG), none from the database.
- NHS questions still take about 14 minutes, most of it the contradiction check.
- Docling gave no result within 126 s in one test while other work was running; the reader then falls back to the spacing rules.

## After the two unit fixes (24 December, `ac113fe`, `fdbe1a0`)
- **Cause of Peace Corps 4:** p34 prints "(In Thousands)" as the last line of a four-line title; the reader looked at one-line titles
  only. The table had no unit, the checker could not confirm "$461,551,000", and the repair call dropped "thousand".
- **Reading:** a line above the table that states only a unit is now its unit. 4 of 953 tables in 12 reports change (Peace Corps p33-36).
- **Checker:** the cell's digits in another size or currency are refused; an answer without a size gets a line "Unit in the table: ...".
  A table without a printed unit is not checked.
- **Same questions, all six reports:** 22 of 27 and 13 of 13, the size now right in all of them (Bay Lake 3 has no "$" sign). Peace Corps 4 says "$461,551 thousand
  ($461,551,000)". No right answer was lost. The added line was not needed in this run; it is only proven by made-up tests.
- Peace Corps was loaded again, so its answers are new model wording; the other five are the stored answers, checked again.

### Why no answer comes from the database (traced, nothing changed)
`facts.py lookup` needs a question that is worded like the table. Of 46 questions: 18 are ruled out by the word "how" (also in "how
much"), 4 by "between", "or", "ratio", "reconciliation"; the other 24 have words the table does not print, a year that is not in the
column heading, or more than one column that fits.
Tried without changing the code: allowing "how much" gives 0 more answers; also ignoring words such as "year", "receive", "total" gives
2, one right (Woodland 4) and one **wrong** (Montanaro 3: 4,986 instead of 7,917). Loosening the word rules is therefore not the way.
35 of the 37 number answers delivered from search were checked against the stored database cell.

## Answers from the database (24 December): the model names the cell, RAG confirms it
How it works: search finds the likely tables, the model names one cell (table, row, column), Python copies its number and unit, checks
that its year is the year asked for, and runs the usual checks. RAG still answers every question; the cell is delivered only when RAG's
answer states the same number and no other. Otherwise the RAG answer is delivered as before.

Same 46 questions, before and after:

| | before | after |
|---|---|---|
| answered from the database | 0 | 23, all 23 numbers right |
| right, four earlier reports | 22 of 27 | 22 of 27 |
| right, Anna Maria and Bay Lake | 13 of 13 | 13 of 13 |
| "not in the report" | 6 of 6 | 6 of 6 |

- The 23 other answers are word for word those of the last run without this step. All calls of the "after" run are replayed, so model
  chance plays no part in the comparison.
- **It does not raise the score.** A question that RAG gets wrong or cannot answer stays that way.
- **Without the RAG check it made things worse** (first version, live run): 25 or more from the database, but Montanaro 4 (1,504, not
  11,137), Bay Lake 7 (17,256,155, not 10,722,957) and Woodland 6 (2,184 on p92; the key takes 2,182 from p93) were wrong, and Bay Lake 4
  got no answer. The model names a similar cell when the right one is elsewhere.
- Montanaro 2: the number is right, the cell is "Net return before taxation, Revenue", not the row "Net revenue for the year".
- Cost: 4 to 6 seconds and 1 to 2 more model calls per email (about 12,000 to 32,000 tokens in).
- These six reports were used to build the step, so this is not an unseen score. Materion and North Lanarkshire are still unopened.

### Found, not fixed
Docling's table positions differ by up to 0.007 points between two reads of the same PDF (Bay Lake, 5 reads; no text or number differed).
A PDF loaded twice is then not always recognised as identical, and `test_rebuild_reuses_identical_document_and_seals_new_build` fails now and then.

## The user's own test on Materion and North Lanarkshire, and the twelve fixes (24 December)
The user loaded both reports in the app and asked 12 questions: **9 right. That is the unseen score.** Everything below was measured on
reports already used to find the faults, so it is not an unseen score.

| | before | after the fixes |
|---|---|---|
| the user's questions, asked again (11 of them) | 8 of 11 | 11 of 11 (`c57977e`), then **10 of 11** (`92dd840`) |
| 46 older questions (`c57977e`, read by hand) | 41 | 44 |
| council report: table values stored | 4,260 | 4,302, none lost |
| council report: warnings | 69 | 27 |
| council report: loading | 977 s | 485 s |

- The 46 older questions were not asked again after the last table corrections. Old and new table code were compared on the same Docling
  readings of all eight reports instead: no number lost; only "£000" headings stopped counting as 0 (NHS 30, council the rest).
- Woodland 3 counts as right: it gives 69,501k and 81.4 million including land; the key is 81.4 million.
- Read charts, tried on two questions whose answer is only in a chart (Materion p5): off, no answer; on, 97% and 152%, both right.

### Open
- **Materion capital expenditure came and went; a second look now catches it** (was right in 2 of 4 runs since fix 1, no answer in 2). The cash flow row is found through the other
  names the first call gives. With "purchase of property, plant and equipment" it ranks 1st; in the last run that name was missing, it ranked
  7th, and only 3 rows are kept (`facts.NAMED_ROWS`). Keeping 8 (`ba38ec5`) was tried and **undone**: this question was right 6 of 6 times, NHS 6
  and Anna Maria 6 got better, but NHS 4 (111,542 instead of 88,385) and Woodland 3 (only 69.5 million, not 81.4) became wrong, with the same
  names and only the extra rows as the difference. Built instead (`a855b7c`): only when there is no answer, one more look with 8 rows, used only
  if it passes every check. Capital expenditure 5 of 5 (3 of them through the second look); the 46 older answers are word for word the same.
  17 questions on things not in the reports (library fines, lithium sales, overtime ...) were asked: 14 were answered "not in the report", 12 of
  them after a full second look, none invented; 3 could not be asked because the free Gemini calls of the day were used up
  (council overtime, Bay Lake fuel and pension contributions). NHS 6 is not helped. Cost: usually 2 to 6 seconds and one call, only without an answer.
- The daily limit of 400 Gemini calls is counted per database, Google counts them together (500): with two databases the app goes over it.
- NHS 6 (pay ratio): no answer. Anna Maria 6: the right number is there, but another total leads (was clearer before).
- Fixed since: two questions started in the same second no longer crash (`69e0af7`; two runs started together both finished); a crashed Docling
  is tried once more (`743c43b`; tested with a simulated crash only). After a second crash or a timeout the older, weaker reader is still used,
  and only the log says so.
- "Possible source conflict" on net sales between figures that are not the same thing; brackets stay in "spent $(68,649) thousand".

## Horniman (25 December, opened for the first time)
- 12 of 12 main numbers right, 2 of them correctly "not in the report"; the Nature + Love fund is labelled "Partly answered".
- 4 of 9 table answers from the database. The others: RAG added numbers (total income, Exhibitions, life expectancy), the column says only
  "31/03/24" (Anthropology), two notes stored as one table (Nature + Love). For the visits the model named a wrong cell (776k): correctly blocked.
- `85d9419` loosens the first cause. Trial on saved answers of 9 reports (55 rejections): with any wording 9 would move, all right, but
  some read badly ("25.0 for "Females" (2024 % p.a.)"), so a clear sentence is required: **1 moves** (total income), no wrong cell passes.
- Tried and removed: letting the sentence repeat a number of the question ("age 65"). The later check refuses it.
- Horniman is used for this fix, so it is no longer unseen. Replays cannot repeat the correction call of 25 December (old code: same).
- Open: the same amount typed in full (£88,385,000 for 88,385 under £000) gives no clear sentence; "31/03/24" as a year; joined tables.

## Dorothy House (26 December, opened for the first time; loaded by batch in 97 s)
- **9 of 12 right** (2 correctly "not in the report"), 3 with no answer, no wrong number. 6 of the 8 table questions came from the database.
- No answer: employees £110,000-£120,000 (table stored without column names, the band is a cell and not the row name; the checks refused the
  right number); capital expenditure contracted for (page 42: rows stored with empty values); volunteers (1,130 is in a page 6 paragraph,
  the search did not bring it).
- The PDF holds hidden, cut-off copies of its tables; page 41 stores two texts mixed letter by letter. Likely the cause on page 42, not traced yet.
- Three answers have no £ sign: it is only in the column name ("Total 2024 £"), which `facts._column_sign` does not use.
- The looser database check (`85d9419`) showed "More detail" on 4 answers. Read charts was off; no chart is stored for this report.

## Royal Armouries (27 December, opened for the first time; 103 pages, loaded by batch in 228 s, code `aa1efeb`)
- First pass: questions 7-12 gave 5 of 6; questions 1-6 crashed as a set, twice. Asked in smaller sets: **11 of 12 right**, 1 wrong number.
- Wrong: female employees in total, 111 (row "Staff") instead of 114 (row "Total"), marked "supported". Not traced.
- National Insurance 2022/23 says 439 without "£ thousand"; total income and the pay band are right but "Partly answered".
- Questions 7-12 used gemini-3.6-flash, the others fell back to 3.5-flash-lite (daily limit). 13 "does not add up" warnings, not judged.
- Crash, fixed in `6f38d65`: questions share a prompt, question 1 cited a paragraph found for question 2, and the database answer of question 2
  dropped it. Both recorded crashes replayed after the fix finish. Full tests: 1,311 passed, 1 skipped, 0 failed.

## Dorothy House, the two table failures traced (27 December, nothing changed)
- Page 42: placed artwork keeps text outside its clip box; Docling and `adapters._words` both read it. Dropping only what docling-parse marks
  "clipped-out", in both places, gives right tables on pages 41 and 42 (scratch test). 14 of 43 pages have such text.
- Page 35: `to_reading` does not count "£60,000 - £70,000" as a row name (6 of 12, a tie), so the wrong column is taken; and the years are
  printed only in the middle of the table, so it has no column names.

## Courtauld Institute (27 December, opened for the first time; 88 pages, loaded by batch in 834 s, code `6f38d65`)
- **9 of 12 fully right** (corrected: first noted as 11, which counted two answers that state a wrong unit), asked in three sets of four; no crash. A message over 500 characters is refused ("bad arguments"), so not two sets of six.
- Not answered: staff in the £220,000 to £224,999 band (1). The row is stored with "no value read" in all four columns; the PDF prints 1, 1, -, -.
  The table also lost its years (both pairs of columns are "Consolidated / Institute £'000"). Why is not traced.
- Wrong as delivered: "30 is in £'000" (staff; the page prints "No." above that part, the stored table lost it) and "4.81 is in £'000"
  (a pay multiple; the page itself prints £'000 above it). The note is added by our own code (`verify.py`, "Unit in the table").
  Fixed in `d7bfa0f`: the recorded replies replayed give both answers without the note, so 11 of 12 on the same replies (not asked again live).
  The stored rows still say £'000; only the answers changed. Full tests: 1,319 passed, 1 skipped, 0 failed.
- The 30 was marked "supported" although its year could not be checked; the flag says so.
- 1 of 12 from the database (total income), 11 from RAG. All answers by gemini-3.5-flash-lite (3.6 daily limit used up).
- 28 "does not add up", 4 ambiguous, 2 missing, 1 broken reference warnings, not judged.

## Courtauld page 62 traced (27 December, no code changed)
- Docling reads two printed rows as one, twice: £170,000 + £190,000, and £220,000 + the unnamed totals row ("1 5", "1 5", "- 4", "- 4").
  In £105,000 a value of the row above slips in ("2 -"). `to_reading` then blanks the whole row (`merged_row`), as designed: no wrong value is stored.
- The fallback (`_spacing_reading`) reads all 8 rows of this part right, but is refused: it finds 3 tables where 1 is required, and its totals row
  has no "Total" label, so the sum cannot be checked.
- Years: "Year ended 31 July 2024 / 2023" is read into the last cells of the row above, so `split_repeated` starts the second table without them.
- Not flagged: £100,000 has an empty last cell (printed 2), and the £155,000 row is split in two.
- Same blanking in all 4 stored reports: 46 of 1,842 rows, in 11 of 176 tables.
- Scratch repair: rebuild only the glued rows from their printed lines, when each line has one value per column. All 7 rows from £105,000 to the
  totals come out right, the other rows unchanged. Tried on this page only. It does not bring the years back or fill the £100,000 cell.

## Joined rows are read again from their lines (27 December, `ae62a75`)
- Courtauld page 62: the whole pay-band part is right now, with the £100,000 cell that was empty without a flag. The years are still missing.
- Small effect elsewhere: 4 of 46 joined rows in the 4 newest reports, 1 of 100 on 18 affected pages of 4 older ones. Changed rows checked against
  the PDF: all right. Tables without joined rows did not change.
- Why 138 of the others stay empty: a line has an empty column 83, below a second set of headings 22, garbled text 16, a heading row without
  values 9, names over two lines or other differences 8. (Three of the 141 left were not classified.)
- Stored tickets keep their old tables until they are loaded again; question 5 was not asked again.
- Tests: 1,325 passed, 1 skipped. Two failed in the first run (a Docling timeout while another Docling run was going, and the known
  unsteady `test_rebuild_reuses...`) and passed when run again.

## Table picture test: white padding and reading in parts (27 Dec, no code changed)

TableFormer squeezes every table into a 448 x 448 picture, so the rows of a tall table end up very close together.
Two ideas were tried in a scratch copy of the Docling worker:

- **Padding**: 10% white margin around the table.
- **Parts**: a table of more than 10 lines is read in parts of about 10 lines, and the parts are put back together
  only when all have the same number of columns; otherwise the whole table is read as today.

Every stored row with values was held to the printed lines of the page (same values, same order, matching name).
"Today" includes the joined-row repair of `ae62a75`.

| 27 pages with joined rows (9 newer, 18 older) | Joined rows | Values confirmed | Not confirmed |
|---|---|---|---|
| Today | 141 | 1,066 | 131 |
| Padding for every table | 82 | 1,212 | 203 |
| Parts for every table | 67 | 1,340 | 132 |
| Only pages with joined rows read again, best of the two | 37 | 1,436 | 180 |

| 16 random pages that read well today | Joined rows | Values confirmed | Not confirmed |
|---|---|---|---|
| Today | 0 | 985 | 9 |
| Padding for every table | 1 | 989 | 6 |
| Parts for every table | 3 | 981 | 10 |

- Neither should replace today's reading: each damages some pages (padding: Courtauld 62, Armouries 96; parts: Armouries 100).
- Reading again only where rows are joined leaves the good pages exactly as they are.
- "Not confirmed" is not "wrong". Those looked at were mostly names over two lines or bullets the check does not match.
  At least one is a real mistake: in parts, North Lanarkshire page 81 has a cash total under the name "Financing Activities:".
- "Best of the two" was picked per page with this check: fewest joined rows, never fewer confirmed values. The product
  would need its own rule, per table, so 37 is the best case, not a promise.
- The nine newer and 18 older pages were chosen because they fail; the gain on whole reports is not measured.
- Not tested: infographics (another route, no TableFormer), answers to questions, extra load time.

### Real questions, without and with reading again (27 Dec, scratch only)

Rule used, one the product could follow: read a table with joined rows again with padding and in parts; keep the reading
with the fewest joined rows, never one with fewer stored values.

- Courtauld: no joined rows left with today's code, so nothing to read again and no change.
- Dorothy House, Horniman, Royal Armouries: joined rows 42 -> 21, 51 more stored values, 5 tables changed.
  None of the 36 old key questions asks about a changed row (Dorothy House question 8, page 42, stays unread).
- So 12 new questions were written from the printed pages 31, 42, 50 and 99, before any answer was seen. They are about the
  changed rows on purpose: they show whether the rows help, not how much a whole report gains.

| 12 questions, one run each, same model | Without | With |
|---|---|---|
| Right | 5 | 9 |
| Wrong answer given | 2 | 1 |
| No answer | 5 | 2 |

- Horniman 1 -> 2, Dorothy House 3 -> 4 (all four from the database, was one), Royal Armouries 1 -> 3.
- The three right Royal Armouries answers are shown as "partly" (not verified); the row that was "answered" from the
  database before is now "partly" too.
- Still wrong: Horniman trading subsidiary costs 2024 ("no amount printed", the page prints 501). Its table has the years
  over the wrong columns, which reading again does not repair. Same table: charity total 2024 (672) not answered.
- One Dorothy House answer (94,244) has no £ sign.

### Built (27 Dec): tables with joined rows are read again

- `build_index.text_document` finds pages with joined rows after today's repair; `docling_worker.py --again-pages` reads only
  those, with padding and in parts; `adapters._best_reading` keeps a new reading only with fewer joined rows, more values
  and no newly failing total. A failed second reading keeps the first.
- The nine newer problem pages through the finished code: joined rows 42 -> 21, values 372 -> 423, the same five tables as
  in the question test. One value is lost on the way: Royal Armouries page 99, 6,934 is read as "6,934 Museum" and not stored.
- Whole Dorothy House report (43 pages, 4 read again): 27 -> 19 joined rows, 689 -> 714 values, 32 s more for the second reading.
  A report without joined rows (Courtauld) is not read again.
- Reports already stored keep their old tables until they are loaded again. Not measured: whole Horniman and Royal
  Armouries through the finished code, scanned PDFs with some text pages, a report with very many such pages (deadline 120 s + 20 s a page).

### The three reports loaded again and asked (27 Dec, evening)

Loaded into `tickets_fresh2` with `a853d63`: 137, 119 and 167 s. Against the first load only the five intended tables
changed (Dorothy House 31, 38, 42; Horniman 50; Royal Armouries 99). All answers by gemini-3.5-flash-lite (3.6 limit used
up); the earlier scores were mostly gemini-3.6-flash, so old and new scores are not a clean comparison. First run counts:

| | 12 new questions (changed rows) | 36 old questions | old score |
|---|---|---|---|
| Horniman | 2 of 4, 1 wrong | 10 of 12 | 12 |
| Dorothy House | 4 of 4 | 9 of 12, 1 wrong | 9 |
| Royal Armouries | 0 of 4 | 10 of 12, 1 wrong | 11 |
| Together | **6 of 12**, 1 wrong | **29 of 36**, 2 wrong | 32 |

- **The 9 of 12 in the afternoon was too hopeful.** Same tables, same model, now 6 (5 without the change). Dorothy House holds in
  both runs; Royal Armouries page 99 gave 3, 0, 1 and 2 of 4 right in four runs, once with a wrong figure (364 is the
  Group's, the Museum's is 77). Group and Museum, two years each, are stored as one table, so the row does not say whose it is.
- The three old questions lost (Horniman 9 and 10, Royal Armouries 5) are on tables that did not change. For Horniman the model had the
  right number each time and the checker refused it ("31 March 2024" not in the column name; "65" not in the quote). Asked
  again: Horniman 10 right twice, Royal Armouries 5 right, Horniman 9 refused twice more.
- **Dorothy House 8 is wrong and shown as verified:** 2,644,342 (lease commitments, page 41) for capital expenditure contracted for
  in 2023 (121,170, page 42, still not stored). It had no answer before and none when asked again.
- Royal Armouries 10 is wrong as before (111, not 114).

## Why a wrong answer was shown as verified (traced 27 Dec, no code changed)

Dorothy House question 8: "How much capital expenditure was contracted for in 2023?" Right: £121,170 (page 42). Given: £2,644,342
(the lease commitments of page 41, 2,573,002 + 71,340), shown as verified.

1. **Hidden text (the first cause).** Pages 41 and 42 of the PDF hold extra copies of the notes, cut off by a clip area, so they are never seen.
   Our reader takes them as normal text. The hidden heading "CAPITAL COMMITMENTS" became the name of the leases total row, and
   the real note 16 rows were joined with hidden ones and stored without values.
   Check: the hidden text objects removed from a scratch copy, the pages look exactly the same (0 bytes differ);
   page 42 goes from 4,491 to 748 characters.
2. **The checker never compares the claim with the question.** It checks that the value is in the row and column the model names.
   Replayed: the same claims pass as "supported" for "How many nurses worked at the hospice in 2023?".
3. **The year may be left empty.** The question said 2023, the model gave no period, and that is only a note.
   Replayed with period "2023": refused.
4. The model's own text said the reports "do not explicitly list" the figure; nothing looks at that.

Test of cause 1 (pages 31, 38, 41, 42; same worker, the words that exist only as hidden text left out): note 16 reads
"Contracted for 88,870 | 121,170", and nearly every joined row is gone. Left: "five Less than one year", one joined row in the 2023 funds table,
"£ 1,050" and "Bank balances House" on page 31. So the second reading (v2) mostly treated a symptom on this report.
How common: of 17 test reports only Dorothy House has it badly (14 pages, 26-28, 31-35, 37-42); TNA has one page (10). Small amounts elsewhere
were not looked at. Rotated pages were left out: the count does not work on them.
