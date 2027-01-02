# Right number, wrong meaning: two general rules (2 January 2027)

Both faults come from the live test of today. Our code checks the facts a model lists as claims; what stands only in a sentence is hardly checked.

## Rule 1, units (built)
An amount with a currency sign and no size ("£7,410"), whose digits stand in a cited table row printed in thousands, millions or billions, gets that size
written behind it. Until now only for cells a claim names; for the other cells of a cited row a line at the end named the unit, and the sentence stayed wrong.

| Case | What happens |
|---|---|
| The same digits are also plain money (in a cited sentence, the question, a calculation) | not touched: which one is meant is not certain |
| The size follows already ("£7,410 thousand", "£7,410k", "(in thousands)") | not touched |
| No currency sign ("7,410") | not touched; the size may stand elsewhere in the text, else the line at the end |
| Inside a bracket ("(£7,410)", "of £7,410)") | the word goes inside the bracket |
| A range, "per head", a percentage, a year, nil | not touched |
| A zero or a dash | not touched |
| Table without a printed unit | not checked, as before |
| OPEN: the digits stand in two cited rows with different sizes | nothing is written and nothing is said |
| OPEN: only the whole table is cited, not its row | nothing is written and nothing is said |

The open ones did not occur in the 85 saved answers.

## Rule 2, added or taken off (NOT built, for a decision)
When an answer walks from an opening to a closing balance, Python follows the steps it gives and compares the end with the closing balance it states.
If they differ, the answer becomes "partly" and says which step does not fit. Python does not correct the sentence.

| Case | What should happen |
|---|---|
| "adds £54m", and only "minus 54" reaches the closing balance (Q10) | partly, the step is named |
| Liabilities printed as minus amounts: benefits paid is printed as plus 54 and makes the debt smaller | compare sizes, not printed signs |
| A step is left out | say that the steps are not complete, not that one is wrong |
| The table itself does not add up (page 115: the printed subtotal is 200 too high) | no blame on the answer; the report's own slip is named, as today |
| Rounded figures differ by 1 or 2 in the last digit | accepted |
| Words without a direction ("return of £153m", "movement of") | not checked |
| Two years or two columns in one sentence | each on its own; if they cannot be told apart, not checked |
| Subtotals named between the steps | not counted twice |
| Two wrong directions that cancel out | not found |

The hard part is reading the steps from a sentence: a false alarm on a right answer is as bad as a miss. Safer: the model lists every step as a calculation with its
direction, which Python already computes. That changes the prompt, so every stored reply would be asked again.

## Rule 3, right answers that were refused (built, 2 Jan 2027)

| Case | What happens |
|---|---|
| "2030-31" and a column headed "31 March 2031" | the same year, when no other column of the row can be that year; October to December never fit |
| "Article 142", "Level 3" in a claim | a name, not an amount, when the report prints that name; else still refused |
| A number right after "…" in a quote | read |
| A sentence of a text box that was stored as a table row | checked as text: eight words or more, and the value is in the quote |
| "£3m + £4m = £7m", "£7m (£3m + £4m)", "an increase of £3m" after the two amounts | accepted when each amount has a source and Python gets the same result; a wrong sum or two sizes: refused |
| The sum that our own note on the table gives | a known number |

## Rule 4, a table without a unit (built)
It gets the unit of another table of the same report that prints two or more of the same rows with the same amounts (100 or more). Nothing is taken when two such
tables have different units. The answer says from which page the unit is.

## Rule 5, right digits in a wrong sentence (built)

| Case | What happens |
|---|---|
| "increased from 90 to 70", "fell from 70 to 90" | partly, and the answer starts with a warning |
| Both amounts are a minus ("increased from (3) to (5)") | only the warning; nothing when the sentence speaks of a deficit, debt, loss or cost |
| Two sizes ("from £900k to £1.2m") | not checked |
| An amount given for a year, and every cited cell with it is of another year | partly, and the warning names the row and the page |
| "£61m for both years", printed for one of them | the same |
| "£67m (2030: £70m)", "opening", "restated", "due in" | not checked: which amount the year belongs to is not certain |

## The report's own slips, two new checks (built, in ticketgate/quality.py)
- A restatement row: the amount before and the adjustment do not add up to the restated amount.
- An amount and its two parts in one sentence that add up only when all three have the same size ("£40.3bn", "£23.0bn", "£17.2m").
