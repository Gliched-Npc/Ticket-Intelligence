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
