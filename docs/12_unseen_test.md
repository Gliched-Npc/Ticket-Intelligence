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
