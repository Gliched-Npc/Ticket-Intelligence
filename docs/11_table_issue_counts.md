# How often each table problem happens (measured 23 Dec, nothing built)

Docling and our current code on 8 text reports already used before: 714 tables, 4,231 rows with numbers
outside tables that already show a merged row. No report in dollars, none read by the scanned-page reader.
These are counts on known reports, not accuracy results.

## 1. Row check on every table
Silent wrong rows found: 0. Glued rows, already handled, are a different case.

| Rule | Rows held of 4,231 | Planted: a value moved in from the next row |
|---|---|---|
| Present check on every table | 651 (15%) | 2,712 of 2,715 |
| Same check, corrected | 188 (4.4%) | 2,714 of 2,715 |
| Only "all numbers of the row are on one printed line" | 2 (both correct rows) | 2,556 of 2,585 |

The third rule does not see a wrong label. The rows held by the corrected check were read as a list and compared with the
page on 3 pages; all of those were correct.
Causes of the false holds: numbers and dates inside labels, text columns, wrapped labels, and curly against
straight apostrophes. The apostrophe bug is in the check in use now, in tables with a merged row.
Cell boxes from Docling cannot be used instead: they are clipped, and missed 26 of 27 known bad rows.

## 2. Unit rows under the header
| Page | Row | Effect |
|---|---|---|
| HSE 124 | `£'000`, second table on the page read as one with the first | unit known from the first table |
| DfT 264 | `£m` repeated in the middle | unit already known |
| DfT 248 | `£m` on the last line of a wrapped heading | **unit lost** |

Stored as zeros by the present text reader: 0. By the old reader: 12 rows in 4 reports (UKSA, TNA, HSE, DfT).
The cause is still in the code: `parse_number` reads `£000`, `$000`, `$00.00` as 0. The old reader is still the
fallback, and scanned tables use the same number rule; neither path was counted here.

## 3. Headings over several columns (checked by eye against the page)
88 of 714 tables (12%), in 6 of 8 reports.

| Report | Wrong heading on a column | Heading missing from a column | Garbled |
|---|---|---|---|
| DfT (223 tables) | 27, all a wrong year | 27 | 4 |
| UKSA (78) | 1 | 19 | |
| HSE (64) | | 4 | |
| Bankers (86) | 1 | 2 | |
| TNA (72) | | 2 | |
| Ofgem (81) | 1 | | |
| Montanaro (64), GIAA (46) | | | |

Correction to docs/9: Montanaro p51 is right. The page has two `£'000` columns under each date.

## Also found
- Ofgem p62 to 74: 127 correct values such as `200-205` are blanked. The page words arrive as `200` and `205`,
  so the number check does not find them.
- A data row read into the column names: DfT p158, 239, 268, TNA p101, 102, GIAA p84.

# What was fixed (commits d20c7b2, 8a29871, 36f7a8a)

## Year headings (item 3)
Cause: Docling gives a year to one column only, or stretches it over one too many, and we copied that unchecked.
Rule (`docling_tables.period_columns`): try every way to share the columns among the printed year headings; drop
one that gives a year two columns of the same name, or that the shading on the page contradicts; use the one left.
None or several left: the names stay as they are and the table is marked as unclear.

All tables of the 8 reports, old code against new: 63 changed, all 63 checked against the page, 0 made worse, no
row or value changed. 1,219 values now have a corrected column name. The 27 wrong-year tables are all right now.
Correction to the count above: HSE 95 was already right in our own output, so 87 tables were wrong, not 88.

Still wrong or incomplete, 24 tables (too low, see "Heading check" below):
- a year missing: DfT 17, UKSA 101 (third table), 117, 160
- a group name that is not a year ("Outturn", "Remote", "Ranking"): DfT 263 (2), 277, 316 to 320, UKSA 103, 113,
  114, Bankers 22, 23, 98, TNA 107, 109, Ofgem 83
- garbled: DfT 235, 280, 302

While building, the comparison of all tables caught four mistakes of the new rule (UKSA 111, DfT 77, 143, 281,
Bankers 61); each is fixed and has a test.

## Quotes and the read-back
Curly quotes and control characters no longer make a row look merged. The read-back check switches off the
row-by-row plan for its own two reads; no change to the database.
208 cells: 195 (94%), before 194; no page worse. All tests pass with the slow and scanner tests on.

## Heading check: warns, changes nothing
Every column name is compared with the page (`docling_tables.heading_problems`). A table gets a warning when
1. a name holds a data value, 2. several columns have the same name, 3. a word is printed over a column but is not
in its name, 4. the shading or line of a heading covers other columns than the ones named after it.

8 reports, 715 tables: no name, row or value changed.
- Known wrong tables: 33 (more than I had counted; the check and the page images added DfT 126, 147, 149,
  268 (second table)). 21 now have a warning, before only DfT 302 had one.
- No warning on 12: UKSA 113, 114, Bankers 22, 98, TNA 93 (second table), DfT 17, 235, 263 (2), 268 (first), 277, 280.
  Without shading or a line the check has nothing to go by.
- 8 other tables get a warning because the page repeats a name ("Percentage" twice, Ofgem 75). The name is as
  printed (not checked for Bankers 98, second table), but it does not tell the columns apart.
- The unflagged tables were not all looked at again, so more wrong ones are possible.
- The rules were written while looking at these 8 reports. How well they work on others is not known.

## Docling's cell matching switched off: rejected
208 cells: 133 right (64%) against 195 (94%); numbers found 172 against 206. On the pages with known heading
mistakes it helps on DfT 126, 158 and 280 and makes others worse (Bankers 22, TNA 93, 107, 109). It stays on.

## Fresh rerun of the three old reports (before the heading check)
| | time before | time now | check after saving | numbers in tables | unclear warnings |
|---|---|---|---|---|---|
| DfT | 24.4 min | 17.8 min | 985 s to 569 s | 6,186, same | 45 to 17 |
| GIAA | 4.2 min | 4.9 min | 15 s to 5 s | 406, same | 1, same |
| Montanaro | 3.4 min | 1.9 min | 103 s to 7 s | 925, same | 8, same |

The 569 s still had the slow second half (the search comparison). That is fixed as well now: 40 searches on the DfT data
take 12 s, before 1 to 6 s each. Other work ran on the computer during the rerun, so the times are not exact.
