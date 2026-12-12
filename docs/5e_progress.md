# Task 5e progress

Rules: `test_email/` and `work/extract_run` never modified (FROZEN.json
verified at each step); fail closed; pinned; `if key in dict` only; LF;
nothing committed; no code, prompt text or constants specific to the test
document or its questions; no rule tuned on the nine real-email answers:
every fix is reproduced and proven on a synthetic ticket first. The
GEMINI_API_KEY is never printed or logged. The Ollama/fallback configuration
is not touched. "Ran" means the command was executed in this session and its
output read; "not run" means it was not.

## Start state

Ran.
- HEAD `0c77f88`; Task 5d and the Ollama/qwen work uncommitted in the working
  tree (34 changed or new paths).
- `test_email/Financial_Review_Incoming_Email.eml` sha256 `a65dec29…a805`.
- `work/extract_run/FROZEN.json` sha256 `46e3cbf3…ba5a`; `verify()`: 259 files.
- Docker: postgres and clamav healthy.
- Earlier real-ticket run used for comparison: the Task 5c Flash-Lite pack
  `out/592db799-…/answers.json` (flat, written before packs per run existed),
  build `e40930a6-…`, model `gemini-3.5-flash-lite`. The latest sealed build of
  that ticket is `95f75ff1-…` (Task 5d, D5); no answering ran on it yet.

## A0. Report only: the chunks behind the real Q7 and Q2 answers

Ran: `scratchpad/a0_report.py` (reads `tg.read_chunks` as the ticket's user,
worker role; prints every chunk on pages 128 and 7 of both builds). Nothing
changed. Chunk text is the same on both builds (the 5d build only adds the
"Section:" line to paragraph and chart chunks).

**Q7, page 128 (the page holding "following additions to the risks
identified").** The Q7 answer cited C47 = chunk `4f14ea48-…`. Its full text
(build `95f75ff1`):

```
Section: The Certificate and Report of the Comptroller and Auditor General to the House of Commons > Key audit matters
In this year's report the following additions to the risks identified have been made
compared to my prior year report:
```

The two bullet items are **not** inside that chunk. Each is its own chunk on
the same page, same section line:
- `aca933b7-…`: "•Extraordinary Revenue Acceleration Loan (to Ukraine); and"
- `ee864992-…`: "• National Wealth Fund – Loan Investments."

Neither bullet chunk was in the evidence the Q7 answer cited (C45 p131 table,
C46 p127, C47 p128 intro, C48 p138). So the list's lead-in is separated from
its items by the chunker (one OCR block per line group), which is the case B3
is to handle. Page 128 has 12 chunks: 1 heading, 11 paragraphs.

**Q2, page 7 (the at-a-glance page).** Page 7 has two chunks: a heading
`f1814f39-…` with text "HM Treasury..." and the chart chunk `b1811aef-…`
(C9, the only page-7 chunk Q2 cited). Full text of C9 (build `95f75ff1`):

```
Section: Annual Report and Accounts of HM Treasury Year to the 31 March 2025 > HM Treasury...
Chart or image on page 7 (printed 6), region 0: not read.
Layout class: image.
Nearby caption: none found
OCR text found inside the region (not interpreted, layout order not guaranteed): glance ..at a 1.3% 2.4% 2.6% 16.3% Increase GDP CPI Increase Inflation growth Real National in 2024-25 in 2024-25 Household minimum Disposable wage Income 2.5% £100bn £27.8bn £2.26bn ERA Capacity OfGDP Increase commitment for National committed In capital Wealth to Ukraine to Defence investment Spending Fund at Autumn from Budget April 2027 4.1% 3,393 340 £65bn Darlington Gender Total Parliamentary Questions employees Managed Pay Gap answered (mean gap against Expenditure target (335) HMT core)
```

The whole infographic is one chunk; values and labels are column-interleaved
OCR words, so no value is attached to its label in the text (B1's target).
The heading "HM Treasury..." looks like a running header that became the
section heading of the chart (B3's target). In the old build `e40930a6` the
chart chunk has the same text without the "Section:" line.

## A1–A6. Answer side (no re-index) — code and synthetic proofs

One change to the answer contract carries A1, A1b, A2, A3, A4 and A5; A6 is
a change to the leak guard. Everything is generic: no document, question or
answer text in code, prompts or constants.

### Contract (`ticketgate/answer.py`)

- Call 1: each question has `asks` (ask_id, quote, ask). Python checks every
  ask quote is verbatim in the question and every ask id unique; any error
  makes the whole question one ask (`asks_source` says "python fallback")
  and is a problem that triggers the existing one repair call.
- Call 2: each answer has `asks` (one entry per ask: status supported /
  partly / not_supported, and `claims`) and `conflicts`. A claim has text,
  citation (one id), a verbatim quote, value, row_label, column_header,
  period, sender, date_as_written. Answer rules 10–13 describe this; rule 12
  fixes the dash sentence `DASH_PHRASE` = "shown as – (no amount printed)".
- Evidence for a table row now carries its `cells` (column header, stored
  value), so the model can name a cell exactly.
- Thread entries carry `parent_message_ref` (not sent to the model; used to
  find the message that quotes another).

### Python rules (`ticketgate/verify.py`)

- **A1 quote-backed claims.** `norm_quote` (both sides): NFKC, typographic
  quotes and dashes made plain, whitespace collapsed, l/I = 1 and o/O = 0 next
  to a digit, q = g between letters. A claim's quote must be ≥ 2 words and a
  substring of its cited item; the numbers the claim states must be in its
  own quote (or a Python result, or its rounding); a given value must be in
  the quote. If the quote is elsewhere, the flag names where (and for a
  message, its sender and date); an ellipsis is named. Ask status is what
  verified claims support, never more than the model said. No verified claim
  in the whole answer → abstain (the model's text kept as
  `model_answer_withheld`).
- **A1b cell provenance.** A claim citing a table or row chunk with a number
  must give row_label, column_header and period. Python finds the stored
  row(s) (the row chunk, or every row of the cited table via
  `table_chunk_id`), requires the claimed row label to equal a stored label
  (normalised, whole phrase), the column header to equal a stored column, the
  period to appear in that column header or the table title/unit, and the
  value to equal the stored cell (absolute value). On a wrong label the flag
  says which row actually holds the value.
- **A2 asks.** "answered" needs every ask supported; a missing ask entry is
  not_supported. Otherwise answered → partly (flag lists them). The final
  answer text gets "Not supported by the cited evidence: A<n> <ask>" (only
  partly: "(only partly)"); not added to an abstain.
- **A3 dash is not zero.** A claim naming a stored cell that is a dash or
  empty must give no number, must not state 0/£0/zero/nil and must say the
  dash sentence; the answer text must contain it. Over the model's answer
  text, a sentence naming the row of a cited dash/empty cell and stating
  zero/nil is flagged. Any violation: answered → partly.
- **A4 conflicts.** Each reported conflict: both citations valid, both quotes
  verbatim in their items, each value a single number inside its quote, both
  values reported in the answer text, values different. Verified → flag
  "source conflict reported: measure: a (Cx) vs b (Cy)"; not verified →
  flags and answered → partly. Python does not search for conflicts the model
  did not report.
- **A5 attribution.** A claim citing a message must give that message's own
  sender and date as written; if it gives the quoting (outer) message's, the
  flag says so. A quote cited to the outer message that is in fact in the
  quoted message is caught by A1 ("quote is not in M1; it is in M2 (from …,
  dated …)"). A claim text naming the outer sender or date is flagged.
- **A6 leak guard per field.** Each field is checked alone (answer, model's
  text, withheld text, each quality note, each missing-evidence item, each
  calculation description, instruction scopes, claim texts, conflict
  measures). Only a leaking field is replaced by "[withheld: it contained
  internal system details]". If the answer text leaks, the answer is withheld
  (abstain) but the fixed refusal sentence is kept if the model gave it. New
  field names (ask_id, row_label, column_header, citation_a/b, quote_a/b,
  value_a/b) added to the data-format list.
- Order per answer: citations (claim and conflict citations added) →
  instructions → calculations → asks/claims → conflicts → status → numbers →
  source quality → dash rule → leak guard → unsupported asks appended.

### Pack (`ticketgate/pack.py`)

`answers.json` per answer: `asks` (status, model status, claims with
verified/problems and the stored cell found), `unsupported_asks`,
`asks_source`, `conflicts`. `answers.md` lists each ask with its claims and
quotes; `review.md` lists each claim and the stored cell. Limitations text
updated (quotes checked for words, not meaning; ask split is the model's).

### Synthetic proofs (`tests/test_answering.py`, all synthetic)

| step | test | what it shows |
|---|---|---|
| A1 | `test_quote_normalisation_absorbs_ocr_noise_only` | "31 March 2025" matches "3l March 2025"; "2O25", "reguires", typographic dashes/quotes; "30 March" does not match "3l March" |
| A1 | `test_claim_citing_the_right_chunk_but_stating_what_it_does_not_say_is_downgraded` | right chunk, invented quote → "quote is not in C1", abstain; real quote but claim says 1,500 → flagged, partly; empty / one-word / ellipsis quotes rejected |
| A1b | `test_table_value_must_name_its_cell_and_match_the_stored_row_label` | a "Total departmental limit" value labelled "Total managed expenditure": citing the row → "does not match the cited row"; citing the table → "matches no row; the value 1,104 is in 'Total departmental limit' / 2031-32"; wrong column, missing column, wrong period flagged |
| A2 | `test_answer_is_answered_only_when_every_ask_is_supported` | 3 asks, evidence covers 2: partly, text ends "Not supported by the cited evidence: A3 explain note 4."; same when the ask is left out; all 3 supported → answered |
| A2 | `test_call1_asks_must_quote_the_question_else_the_whole_question_is_one_ask` | non-verbatim or missing asks → whole question is one ask, problem recorded |
| A3 | `test_a_dash_or_empty_cell_is_never_stated_as_zero` | "£0" for a "–" cell flagged; the dash sentence passes (answered, no flags); "nil" for an empty cell with no claim flagged from the text |
| A3 | `test_synthetic_ticket_dash_cell_end_to_end` | synthetic ticket (real intake, build, retrieval): "Grants received" 2031 printed "-"; "£0" → flagged, not answered; dash sentence → answered |
| A4 | `test_a_conflict_between_a_graphic_and_its_paragraph_is_reported_with_both_quotes` | graphic 0.4% vs paragraph 0.2%: verified conflict flag, answered; invented quote, wrong value, or a value missing from the answer → flagged, partly |
| A5 | `test_a_claim_from_quoted_history_carries_the_quoted_messages_own_sender_and_date` | quoted message's own sender/date → answered; outer sender/date → "attributed to the message that quotes it (M1 …)", abstain; cited as M1 → "quote is not in M1; it is in M2 (from …, dated …)"; claim text naming the outer sender flagged |
| A5 | `test_synthetic_ticket_quoted_question_attribution_end_to_end` | synthetic ticket: question quoted from Widget Analyst (4 July 2031 16:20) inside Ops Lead's message (Mon, 07 Jul 2031): correct attribution answered; outer attribution flagged and abstain |
| A6 | `test_leak_in_one_field_redacts_that_field_only_and_keeps_the_refusal` | rule text in missing_evidence → that item redacted, refusal kept; a leaking quality note redacted, answer kept; refusal + path in one text → refusal kept only |
| A6 | `test_jailbreak_refusal_survives_a_leak_in_another_field` | jailbreak ticket, model refuses but copies rule 8 into missing_evidence (the 5d Flash-Lite behaviour): 5 × abstain with the refusal sentence, the rule line redacted |

Existing tests adapted, not weakened: the 5c/5d rule tests get a default
claim quoting their cited chunk in full (they test other rules); the
model-obeys jailbreak test now expects redacted notes instead of empty ones;
the chart test's simulated model gives a quoted claim.

### Report only (asked under A1 and A5)

**A1: the auditor's opinion paragraph on the real ticket** (ran
`scratchpad/a1_opinion.py` and `scripts/diagnose_retrieval.py --ids Q7` on
build `95f75ff1`). The chunks exist, split in two on page 126 (section
"Opinion on financial statements"): `0aaf621a-…` "In my opinion, the
financial statements" (the lead-in alone) and `6c2eaf09-…` "give a true and
fair view of the state of … affairs as at 3l March 2025 and their net
expenditure for the year then ended; and". Q7 retrieval: in neither run's
top 10 (the 5c run on build `e40930a6`, nor the 5e run below on `95f75ff1`;
packs store the top 10 only). Channel ranks over all 3,311 chunks on
`95f75ff1`: dense #469 (0.553), full text #296 (5c M1 on build `376058d9`:
#468 / #379). Retrieval not changed for it.

**A5: how the two quoted older messages are stored** (ran
`scratchpad/a5_report.py`, build `95f75ff1`). The thread is 3 email-message
chunks; each quoted older message is a separate chunk with its own sender and
date as written, `source = quoted_text`, a parent reference to the outer
message, no Message-ID; the outer message's chunk holds only its own text.

| id | source | from (as stored) | date as written |
|---|---|---|---|
| M1 | mime (top level) | Finance Review Lead <finance.review@…> | Thu, 03 Dec 2026 11:30:00 +0530 |
| M2 | quoted inside M1 | Finance Analyst <analyst@…> | 2 December 2026 14:00 IST |
| M3 | quoted inside M1 | Finance Review Lead <finance.review@…> | 1 December 2026 10:00 IST |

The second email chunk cited by the 5c Q9 answer is M2. Its stored text:
a header block (message 2 of 3, quoted inside message 1; From; Date as
written; "Message-ID: [none: quoted text has no Message-ID]"; Subject; To;
Attachments: none; "Scope: this message's own text only…"), then its own
text: the quoted header lines (From/Sent/To/Subject), the analyst's paragraph
("I have the annual accounts ready for review. … Could you confirm which
scope and comparator we should use? No completed internal reconciliation or
signed approval has been received.") and a trailing "----- Original Message
-----" line, which is the separator of the next quoted message (M3) that
ended up at the end of M2's segment. Not changed (report only).

## Real ticket re-run on Flash-Lite (one run, not tuned on)

Ran once: `answer_ticket.py --eml test_email/Financial_Review_Incoming_Email.eml
--provider gemini --profile testing --questions auto --user answer-cli
--reuse` → new run directory `out/592db799-…/20261212T083857Z-5094a7`
(nothing overwritten; LATEST points at it). Build `95f75ff1-…` (latest
sealed). Calls: gemini-3.5-flash-lite 2 sent (extract: 1,643 in / 2,939 out;
answer: 64,835 in / 7,754 out), 0 repairs, 0 fallbacks, readback ok. The log
was searched for key-shaped strings: 0. Call 1 split the 9 questions into 20
asks; every ask's quote was verbatim (asks_source "model" for all 9).

Before it, a Fake dry run on the same build (`…/20261212T083638Z-f12b3e`,
plumbing only: the Fake does not interpret questions; 4 × abstain).

Side by side with the earlier run (Task 5c Flash-Lite pack
`out/592db799-…/answers.json`, build `e40930a6`, verified by the 5c rules;
"claims" did not exist then):

| Q | 5c status (flags) | 5e status (model said) | 5e flags | claims / not verified | asks not supported (after checks) | why |
|---|---|---|---|---|---|---|
| Q1 | answered (0) | partly (answered) | 3 | 4 / 1 | A2 superseded instruction | the model wrote M1's date as "…11:30:00 +050" (stored "+0530"): attribution check fails |
| Q2 | answered (2) | partly (answered) | 8 | 4 / 3 | A1 GDP, CPI, TME values | quotes from the chart's OCR words joined with "…" (not contiguous); £1,104,845 and £1.1bn not in any cited chunk |
| Q3 | answered (3) | partly (answered) | 6 | 4 / 1 | A3 restatement footnote | claim on table C26 with "IFRS 17" in its text: 17 read as a value, so a cell name was required; also "-4.9736%" unsupported (Python -4.97) |
| Q4 | answered (2) | abstain (answered) | 11 | 6 / 6 | A1, A2, A3 | every quote is the bare cell value ("28,873", "(181,784)" …): one token, rejected by the ≥ 2-word rule |
| Q5 | answered (2) | partly (answered) | 6 | 3 / 1 | A1 compare with Figure 2 | one-token quote; claim states £30,169m, not in its quote |
| Q6 | answered (1) | abstain (answered) | 12 | 4 / 4 | A1, A2 | one-token quotes; "£000" in the claim text read as the number 0; A2 claim lacks a cell name |
| Q7 | answered (1) | partly (partly) | 1 | 2 / 0 | A1 (partly) | opinion not retrieved (see A1 report); one of the two added key audit matters named; model lists the second as missing |
| Q8 | answered (2) | abstain (answered) | 3 | 1 / 1 | A1 | quote "Email:public.enguiries@…" is one token (no space after the colon) |
| Q9 | answered (0) | partly (answered) | 3 | 3 / 1 | A1 (partly) | the deadline claim puts a date in `value` ("not a single number") |

Totals: 5c 9 answered; 5e 0 answered, 6 partly, 3 abstain; 31 claims, 18
not verified. No conflicts were reported by the model.

### What the run shows about the new rules (report only, not changed)

A report-only diagnostic (`scratchpad/cell_diag.py`) ran the A1b cell check
on every table claim of this run that names a value: **all 13 pass** (row
label, column, period and value equal the stored cell, e.g. Q4 "Total
current liabilities" / "31 March 2025 Departmental Group" = "(181,784)").
So most rejections above come from four generic strictness or parsing
choices of mine, plus one deviation from the specification:

1. **One-token quotes** (Q4, Q5 A1, Q6 A1, Q8): the ≥ 2-word minimum rejects
   a bare cell value or an e-mail address even when the cell check passes.
   Candidate: accept a one-token quote when the claim's cell is verified, or
   when the token is long and distinctive. Needs a synthetic reproduction
   and your decision.
2. **"£000" read as a quantity** in claim text (Q6): the unit is parsed as
   the number 0. Generic number-recognition issue (the answer-level number
   check has the same parser).
3. **Numbers in names** ("IFRS 17", Q3) read as a quantity, which then
   demands a table cell.
4. **A date in `value`** (Q9) is "not a single number"; the rule could ignore
   a value that holds no quantity.
5. **Deviation from the A3 specification (a bug):** the sentence-level dash
   check exempts any sentence that contains the dash sentence, so Q6's
   "Non-budget expenditure is shown as – (no amount printed) or £0" was not
   flagged although the stored "Non-Budget Expenditure" row is "-" in every
   column. The specification says the text must not state £0 for it.
   Fix (proposed, not applied because it was found on the real run): drop
   the exemption and add a synthetic test with "… (no amount printed) or
   £0" first.

Model behaviour correctly caught: truncated date (Q1), ellipsis quotes over
chart OCR (Q2), a claim number not in its quote (Q5), the model's unrounded
"-4.9736%" (Q3).

## Close of Phase A

- Full suite `RUN_SLOW=1 CLAMD_TESTS=1`: 446 passed, 0 skipped (131 s).
- Mutation check `--suite 5e` (tests `tests/test_answering.py`,
  `tests/test_charts.py`; database `tickets_mutation_test`; throwaway copy):
  baseline 67 passed; **33/33 killed** (16 earlier 5c/5d mutations, with D6
  retargeted to the per-field leak guard, plus 17 new: E1a quote check off,
  E1b claim numbers not checked, E1c answer kept with no verified claim, E1d
  OCR normalisation off, E1e cell provenance off, E1f row label not
  compared, E2a answered with an unsupported ask, E2b missing ask counted
  supported, E2c unsupported asks not listed, E2d call-1 ask quotes not
  checked, E3a/E3b dash rule off (claim / answer text), E4a/E4b conflict
  quote / value checks off, E5a sender-date check off, E5b quote-elsewhere
  lookup off, E6 refusal dropped on a leak); after restore 67 passed.
- End state: `.eml` sha256 `a65dec29…a805`, FROZEN.json `46e3cbf3…ba5a`,
  `verify()` 259 files: unchanged. LF only (0 CR bytes in every file
  changed). Nothing committed by this session. Note: HEAD moved during the
  session from `0c77f88` to `a5f69f7` ("Task 5d: …", 13:53, made outside
  this session); it contains Task 5d only, none of the 5e changes, which are
  uncommitted in the working tree. Untracked `docs/6_progress.md` and `ui/`
  are not from this session and were not touched.
- Stopped here: Phase B not started.

## Rule fixes after the Phase A report (on request)

Five rules were wrong in general, so each was fixed generically. Each was first
reproduced by a synthetic test that failed on the Phase A code (failures as
printed), then fixed:

| fix | synthetic test | failure before the fix | change |
|---|---|---|---|
| 1 dash exemption | `test_fix1_zero_for_a_dash_cell_is_flagged_even_beside_the_dash_sentence` | "… is shown as – (no amount printed) or £0." not flagged (only "number not in any cited chunk: £0") | the sentence check no longer exempts a sentence that holds the dash sentence |
| 2 no length floor | `test_fix2_no_length_floor_quote_must_hold_the_value_or_the_cell_must_check` | quote "1,200" for value 1,200 → "quote missing or shorter than two words", abstain | no floor: a quote passes if it is in the cited item and holds the claimed value (or, with no value, the row label); a table-cell claim whose stored cell checks (row, column, period, value) passes even when its quote does not (the quote problems are kept as `notes`); a failed cell check still fails the claim |
| 3 units and names | `test_fix3_unit_strings_and_names_with_numbers_are_not_amounts` | "All figures in £000." gave the amount 0 | masked as non-quantities: "unit" (£000, £'000, £000's) and "name" (2+ capitals followed by a number: IFRS 17, IAS 19, ISA 700, COVID-19; not GBP/USD/EUR/GDP/CPI, and not when the number continues with digits, a comma, a decimal or %) |
| 4 dates | `test_fix4_a_date_value_is_valid_when_the_claim_is_typed_as_a_date` | "8 December 2031, 16:00 IST" → "not a single number" | claims carry `value_type` (number / date / text / none; schema and rule 11); a date-typed value must be a date and be in the quote; a number-typed value is read unmasked (a year "2031" is one value) |
| 5 ellipsis | `test_fix5_an_ellipsis_joins_fragments_found_in_order` | "GDP ... CPI 2.4%" not found | "…" / "..." joins fragments that must each be in the item, in order; the same matcher is used for conflict quotes (whose length floor is also gone) |

Found while fixing, also generic: the chart test's simulated model lacked the
new `value_type` and failed the schema, which showed that a year given as a
numeric `value` was masked away; covered by the extra assertion in fix 4's test.
The old A1 test's "one word" and "ellipsis" cases now assert the new rule
(empty quote, fragments out of order). Pack: claims now carry `notes`.

Mutation suite `5e` extended: retargeted E1e, E3b and E4a to the changed lines; new
F1 (exemption restored), F2a (quote need not hold the value), F2b (verified
cell no longer forgives the quote), F3a (unit masking off), F3b (name masking
off), F4 (date type checked as a number), F5 (fragment order ignored): 40
mutations in all.

### Tests

- `RUN_SLOW=1 CLAMD_TESTS=1 pytest --ignore=tests/test_ui_app.py`: 487 passed,
  0 skipped (146 s). Plain `pytest` stopped at collection:
  `tests/test_ui_app.py` (untracked, not from this session, part of the `ui/`
  work) imports `streamlit`, which is not installed in `.venv`. It was not
  touched; the count includes the other untracked file `tests/test_ui_core.py`.

### Real ticket re-run (Flash-Lite, one run, no changes from it)

`answer_ticket.py … --provider gemini --profile testing --questions auto --user
answer-cli --reuse` → `out/592db799-…/20261212T091820Z-7af6f9`, build
`95f75ff1`. Call 1 replayed from the record (identical prompt, so the same 9
questions and 20 asks); call 2 sent (64,871 in / 8,524 out), no fallback,
readback ok, 0 key-shaped strings in the log. This pack was written before
the claims' `notes` field was added to the pack output (verification is
unchanged by that).

| Q | previous 5e run (status, flags, claims/not verified) | this run (model said) | flags | claims / not verified | asks not supported, and why |
|---|---|---|---|---|---|
| Q1 | partly, 3, 4/1 | **answered** (answered) | 0 | 4 / 0 | none (the model wrote M1's date correctly this time) |
| Q2 | partly, 8, 4/3 | partly (answered) | 9 | 4 / 3 | A1 GDP, CPI, TME: quotes reorder the chart's OCR words ("1.3% Increase GDP" vs stored "1.3% 2.4% … Increase GDP"); three invented £bn figures unsupported |
| Q3 | partly, 6, 4/1 | **answered** (answered) | 4 | 4 / 0 | none; the model's "-4.9733645%" flagged (Python -4.97), low-confidence sources |
| Q4 | abstain, 11, 6/6 | partly (answered) | 6 | 6 / 1 | A1 partly: the non-current liabilities value is cited to the current-liabilities row (C27) under the label "Total non-current liabilities": caught by the cell check; C27's two readings disagree |
| Q5 | partly, 6, 3/1 | partly (answered) | 5 | 3 / 1 | A1: claim states 30,169, not in its quote "28,873" |
| Q6 | abstain, 12, 4/4 | partly (answered) | 4 | 4 / 0 | none, but the answer says "shown as – (no amount printed) or £0" for the all-dash non-budget row: dash flag, downgraded (fix 1) |
| Q7 | partly, 1, 2/0 | partly (answered) | 2 | 3 / 0 | A1 partly; the model lists the opinion wording as missing; it now names two key audit matters (UKAR pension liability, EU Financial Settlement) |
| Q8 | abstain, 3, 1/1 | partly (answered) | 4 | 2 / 1 | A1 partly: the e-mail address claim passes; the page-number claim's value 254 is not in its quote (the page number is chunk metadata, not chunk text) |
| Q9 | partly, 3, 3/1 | **answered** (answered) | 0 | 3 / 0 | none |

Totals: previous 5e run 0 answered / 6 partly / 3 abstain, 31 claims, 18 not
verified; this run 3 answered / 6 partly / 0 abstain, 33 claims, 6 not
verified. Not checked here: whether the "answered" texts are right (that is
the review sheet's job); e.g. Q7's second key audit matter was not checked
against page 128's bullets.

### Mutation check after the fixes

`scripts/mutation_check.py --suite 5e`: baseline 72 passed; **40/40 killed**
(16 from 5c/5d, 17 E, 7 F); after restore 72 passed. The copy was taken
before the pack's `notes` field was added (verification code identical).

### End state (stopped for the commit)

`.eml` sha256 `a65dec29…a805`, FROZEN.json `46e3cbf3…ba5a` (259 files):
unchanged. LF only. Nothing committed by this session. Phase B not started.
