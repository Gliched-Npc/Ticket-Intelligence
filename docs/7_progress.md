# Task 7: any attachment, honest lanes (progress log)

Branch: `word-adapter`. This file is the single record of decisions, findings
and test results for this task. It is updated after every step, so nothing
depends on chat history.

## Starting point (2026-12-13)

Two synthetic emails were tried in the dashboard (same text, same questions
Q1-Q7; one attaches `Route_Cost_Review.pdf`, the other
`Route_Cost_Review.docx`). The email bodies were read correctly; the
attachments were not used, and most answers abstained.

Findings, reproduced offline (intake + PDF screen, no database, no model):

| Sample | What happened | Cause |
|---|---|---|
| PDF email | part AMBER, codes `PDF_ACTIVE_CONTENT`, `PDF_TOKENS_OUTSIDE_STREAMS` | catalog has `/OpenAction [1 0 R /XYZ null null 0]` ("open at page 1"). LibreOffice Writer made the file; Word and LibreOffice add this to almost every export. The screen treated any `/OpenAction` as active content, and its raw token in the catalog as unexplained. |
| Word email | part GREEN, but no text reached the model | no reader for `.docx`: `scripts/build_index.py` writes only an "attachment record" chunk ("no extractor for word"). The model then said the document was "missing". |
| Approve/Reject on the security board | refused: "user 'answer-cli' may not review this ticket" | the submitter gets `can_review = false` (`store.persist`), the UI runs as the submitter, and nothing grants a reviewer. |

## Decisions (user, 2026-12-13)

1. **Lane policy (final; two groups).**
   - AMBER = "not sure": read and used in answers, and every answer that
     cites an AMBER part shows its flags (reason codes).
   - RED = "don't touch": fully blocked, never read. Executables, archives,
     unsupported types, encrypted or unparseable files, and any code the
     system does not know go here.
   - (An earlier draft had a third group, "unreadable AMBER, flags only".
     The user replaced it with this two-group rule, so it was never built.)
2. **No human override.** No reviewer right; the Approve/Reject form is
   removed, not repaired.
3. **Docling** reads only what Paddle cannot: Word, Excel, PowerPoint, CSV,
   HTML. Own venv (`work/.venv-docling`), worker process, no Docling ML
   models. Scanned PDFs stay on the Paddle pipeline (unchanged); images are
   wrapped in a one-page PDF and sent to Paddle. `extraction/` and the
   frozen runs are not touched.
4. Work step by step; tests (with edge cases) after every step; this file
   updated after every step.

## Plan

| # | Step | Status |
|---|---|---|
| 1 | PDF screen: a harmless `/OpenAction` page destination stays GREEN | done |
| 2 | AMBER (read, flagged) vs RED (blocked); DB migration 011 for the release gate; flags in answers | done, waiting for the user's dashboard test |
| 3 | Remove the Approve/Reject form and the backend `review` command | done (merged into step 2 / migration 011) |
| 4 | Office file screen (macros, embedded objects, external links) | todo |
| 5 | Docling worker + adapter; location references for non-paged files | todo |
| 6 | Images -> one-page PDF -> Paddle | todo |
| 7 | Both sample emails end to end; README / limitations updated | todo |

## Step 1: harmless `/OpenAction`

Baseline before the change: `tests/test_pdf_screen.py` 25 passed.

Note: the old test `test_real_open_action_is_amber` required a harmless
`[3 0 R /Fit]` OpenAction to be AMBER. That was a deliberate earlier choice;
it is reversed here by decision of the user (step 1 approved), and the test is
replaced, not deleted silently.

### What changed

`ticketgate/pdf_screen.py`:
- A top-level `/OpenAction` key of a dictionary with `/Type /Catalog` is
  checked by `_benign_open_action`. Harmless only if its value (directly or
  through exactly one reference) is an explicit destination array: element 0
  a reference to a `/Page`, element 1 one of `/XYZ /Fit /FitB /FitH /FitV
  /FitBH /FitBV /FitR`, then exactly 3/0/0/1/1/1/1/4 numbers or nulls
  (PDF 32000-1, table 151).
- For an object stored as plain bytes (`xref@N`, `orphan@N`), the object's
  bytes must hold exactly one raw `/OpenAction` token and it must not be
  hex-escaped; that token is then marked `explained_by` and no longer counts
  as "outside streams". For an object in a compressed object stream there
  are no raw bytes; the structural check alone decides.
- Harmless ones go to `structure.benign` and `green_evidence.harmless_open_actions`;
  everything else stays in `structure.hits` (AMBER) as before.
- Not changed: every other name, every other rule, pdfid, deadlines, the
  database receipt (it stores the count of `hits`).

`README.md` "PDF lane rules" updated to match.

### Tests (all run 2026-12-13)

`tests/test_pdf_screen.py`: 25 -> 59 tests, all pass. New edge cases:

| GREEN (harmless) | AMBER (stays a hit) |
|---|---|
| `[p /Fit]`, the LibreOffice/Word form `[p /XYZ null null 0]` | action dicts: `/JavaScript` (direct and by reference), `/Launch`, `/URI` (direct and by reference), `/GoTo`, `/GoToR` |
| all 8 destination types with the right argument count | `[p]`, too many / too few numbers, unknown type `/Zoom`, a string as a number, a dict inside the array |
| destination reached through one reference (`5 0 R` -> array) | `[0 /Fit]` (page number), reference to a non-page, reference to a missing object, reference to a reference |
| harmless destination inside a compressed object stream | named destination `/SomeName`, string value |
| | `/OpenAction` on a page instead of the catalog |
| | harmless `/OpenAction` + catalog `/AA` JavaScript (benign recorded, `/AA` still a hit) |
| | harmless key + a second `/OpenAction` name in the same object |
| | hex-escaped `/Open#41ction` with a harmless value (existing test) |
| | JavaScript `/OpenAction` hidden in an object stream (existing test, now with a JS value) |

Other runs:
- Full suite (`.venv`): 599 passed, 4 skipped (UI x2 -> run in `ui/.venv`,
  clamd, slow).
- `RUN_SLOW=1 tests/test_real_pdf.py` (the real ticket PDF): 2 passed, so
  its screen result is unchanged.
- UI tests (`ui/.venv`): 27 passed, 1 skipped (clamd).
- The user's sample `Route_Cost_Review.pdf` (from the PDF email): was AMBER
  `PDF_ACTIVE_CONTENT`, `PDF_TOKENS_OUTSIDE_STREAMS`; now **GREEN, no
  codes**. This confirms the unexplained token was the same `/OpenAction`.
  The sample is not committed (user-supplied); the tests rebuild the same
  structure byte by byte (`pdfbuild.libreoffice_style_pdf`).

### Security effect (asked by the user)

Only one thing moved from AMBER to GREEN: a catalog `/OpenAction` whose
value is a bare page destination. A destination can only tell a viewer which
page to show and at what zoom; it cannot run code, launch a program, open a
link, submit data or load another file. Every action dictionary (including
`/GoTo`), `/AA`, `/JS`, `/JavaScript`, `/Launch`, `/URI`, `/SubmitForm`,
`/ImportData`, `/EmbeddedFile`, `/RichMedia`, `/XFA` stay AMBER; hex-escaped
names stay AMBER; a harmless `/OpenAction` does not hide any other hit in the
same file (tested). ClamAV still runs first, and nothing in the pipeline
opens a PDF in a viewer (text extraction never executes `/OpenAction`).
Unchanged residual risk: the check depends on pypdf parsing the file, as
before.

Not yet verified: the PDF email end to end through the dashboard (needs
clamd, the database and the model). Planned for step 7.

## Step 2: AMBER is read, with flags

### How the gate works today (read before changing)

- Every lane is a row in `tg.lane_decisions` (append-only; the latest row per
  part is its lane; it stores `reason_codes`). The system may set a first
  lane or tighten to RED, never relax (`tg.lane_decision_guard`).
- Two SQL functions are the release gate: `tg.fetch_released_source` (002,
  bytes of a part) and `tg.released_part` (005, used by the document and
  chunk insert guards and by every chunk read and search). Both require the
  ticket lane GREEN and the part lane GREEN or APPROVED.
- The test database is rebuilt from all migrations on every test run
  (`tests/conftest.py`), so a new migration is tested automatically.

### What was built (final two-group policy)

Code groups. One list lives in Python (`ticketgate/lanes.py`) and one in SQL
(`tg.amber_readable_codes()`, migration 011). Tests check that they are equal.

| Lane | Codes | Effect |
|---|---|---|
| AMBER ("not sure") | `PDF_ACTIVE_CONTENT`, `PDF_TOKENS_OUTSIDE_STREAMS`, `PDF_TOKEN_COUNT_MISMATCH`, `PDF_PARSER_PROBLEMS`, `PDF_UNREADABLE_OBJECTS`, `TYPE_MISMATCH`, `DECODE_DEFECT` | read; every chunk carries `amber:<CODE>`; every answer citing it gets a flag |
| RED ("don't touch") | `EXECUTABLE`, `ARCHIVE_UNSUPPORTED`, `UNSUPPORTED_TYPE`, `RECOVERY_MISMATCH`, `PDF_SCREEN_MISSING`, `PDF_ENCRYPTED`, `PDF_PARSE_FAILED`, `PDF_PDFID_FAILED`, and **any unknown code** | never read, never indexed |

Rule: no codes gives GREEN. AMBER only if every code is an AMBER code.
Anything else is RED (fail closed). Office codes join in step 4.

Python:
- `ticketgate/lanes.py`: `AMBER_CODES`, `RED_CODES`, `lane_for_codes`,
  `release_mode` ('full' / 'flagged' / None), `amber_flags`. `decide_part`
  uses `lane_for_codes`. An executable is still RED, and its codes now keep
  any other code too.
- `ticketgate/ragstore.load_ticket`: returns `part_release` and `part_codes`
  per part, from the database.
- `scripts/build_index.py`: reads a part whenever `part_release` is not None.
  It appends the AMBER flags to every chunk of a flagged part, and the build
  report lists `amber_parts`. `scripts/answer_ticket.py` routes the same way.
- `ticketgate/verify.readback`: for each citation, it reads the `amber:`
  flags from the chunk as stored in the database. It adds the answer flag
  "Sn is from an AMBER attachment (not sure, check it): CODES", and sets
  `citation_details[].amber`. The answer status is not changed. The UI
  answer card and the pack already show answer flags.
- Review removed: `store.review` / `ReviewRefused`, the `review` command in
  `ui/backend.py`, and the Approve/Reject form in `ui/app.py`. The security
  board now has a read-only "Flagged attachments" list (lane, codes, scan,
  and "Read, with flags" / "Not read"). `ui/backend.cmd_board` adds
  `lane_codes` and `release` per part.

Database, `db/migrations/011_amber_flagged.sql` (new file; 002-010 not
edited):
- `tg.amber_readable_codes()`, `tg.part_decision()`, `tg.release_mode(decision, codes)` (the pure rule, same as Python `lanes.release_mode`), `tg.part_release()` (applies it to the latest decision).
- `tg.released_part` and `tg.fetch_released_source`: release when the
  ticket lane is GREEN and `part_release` is not NULL.
- `tg.chunk_guard`: a chunk of a flagged part must carry every
  `amber:<CODE>` of the part's latest decision, or the insert is refused.
- `tg.lane_decision_guard`: refuses every `actor_kind = 'human'` decision
  ("lanes are decided by the system only"). Refuses an AMBER part decision
  with no codes or with a code outside the AMBER list ("use RED"). All
  earlier rules are kept (never relax, RED final, NEEDS_ATTENTION only to
  RED, receipt and screen checks).

Old tickets keep their old lanes (append-only). To use the new rules on the
sample emails, upload them again after migrating.

### Tests (all run 2026-12-13)

New and changed tests:
- `tests/test_lanes.py` (new): every code is in exactly one group; cases for
  `lane_for_codes`, `release_mode` and `amber_flags`; unknown code gives RED.
- `tests/test_pipeline.py`: archives and unsupported files are now RED. A
  new fixture `amber_lanes_eml` (JS PDF, PDF labelled image/png, .exe, .zip)
  gives AMBER, AMBER, RED, RED.
- `tests/test_store.py`: AMBER released as 'flagged', RED not released. The
  Python and SQL lists are equal, and `release_mode` equals `part_release`
  for every case. The database refuses every human decision, and refuses
  AMBER with a don't-touch code. The system cannot relax a lane.
- `tests/test_amber_index.py` (new, end to end with the database):
  - AMBER chunks have text and flags; GREEN chunks have no AMBER flag.
  - RED parts are not indexed.
  - The database refuses an AMBER chunk with no flags or with one flag
    missing, and accepts it with all flags.
  - The database refuses a chunk of a RED part.
  - Readback flags an AMBER citation.

Runs:
- Full suite (`.venv`): **634 passed, 4 skipped** (final run).
- UI tests (`ui/.venv`, test_ui_app + test_ui_core + test_ui_jobs): **63
  passed, 1 skipped**.
- Mutation check: the gate mutations R2, R3, C5, C6 and P4 used to target
  the 002/004 function bodies that 011 replaces, so they now target 011. The
  old A1-A4 (review path) are replaced by:
  - A1: AMBER chunk without its flags.
  - A2: AMBER with a don't-touch code released.
  - A3: a human sets a lane.
  - A4: AMBER with a don't-touch code stored.
  - A5: unknown code becomes AMBER.
  - A6: index drops the flags.
  `tests/test_lanes.py` and `tests/test_amber_index.py` join the gate test
  list. Every mutation target in all suites still occurs exactly once
  (checked).
- Gate mutation run: **26 of 26 killed** (first run 24/26, then two fixes
  and a rerun of R2, P4, A2, A6):
  - A2 survived. The lane guard already stops anyone storing AMBER with a
    don't-touch code, so no test could reach the same check in
    `part_release`. Fix: the rule moved into a pure function
    `tg.release_mode(decision, codes)`, and the new test
    `test_release_rule_is_the_same_in_python_and_the_database` compares it
    with Python for every lane times code set, including pairs that cannot
    be stored.
  - A6 gave a setup error, not a failure. Dropping the flags made the
    database refuse the chunks inside the module fixture. The fixture now
    records the build error, and `test_index_build_succeeds` fails on it.
- The 5c/5d/5e answer-suite mutations were not rerun. Their targets all
  still match exactly once, and none of the changed verify.py lines is a
  target.
- Housekeeping: some files had been written with CRLF by a Python edit on
  Windows. They were converted back to LF (the repo uses LF).

### How the user tests it in the dashboard

1. Apply the migration to the real database:
   `.venv/Scripts/python scripts/db_migrate.py`
2. Restart Streamlit.
3. Upload the PDF email again (a new ticket; the old one keeps its AMBER
   lane). Expected: the PDF is GREEN and answers Q1-Q7 from it.
4. Optional: a PDF with real active content should now answer with an
   "AMBER attachment (not sure, check it)" flag instead of abstaining.
5. The Word email still has no reader (step 5, Docling); that is expected.

## Fixes after the plan review (Prakash's reply, 10 Dec)

Work on branch `word-adapter`, one commit per fix, nothing pushed.

### Fix A: percentage columns left out of the table arithmetic check

Prakash, point 3: "Arithmetic consistency must not ... reject otherwise
correct information." A "Change %" column was summed like an amount, so a
correct table was marked `failed`, and answers citing it got a
low-confidence flag (5d problem 2).

- Rule: a column is a percentage/ratio column if its header has `%`,
  "per cent", "percent" or "percentage", or if every printed value in it
  ends in `%`. Such a column is never a total or an addend.
  `arithmetic()` reports `ratio_columns_skipped`.
- Changed in all three places: `extraction/tables_rebuild.py` (the copy),
  `work/extract/tables_rebuild.py` (the live code, CRLF kept, git-ignored),
  with `extraction/MANIFEST.json` hashes updated; and
  `ticketgate/docmodel.check_total_rows` (text-layer PDFs).
- Cache note: `analysis_hash` covers `tables_rebuild.py`, so a new
  controller run on an old PDF redoes the cheap analysis stage. Stage 1
  and stage 2 caches are unaffected. Frozen runs are not re-analysed.

Tests: `tests/test_table_arithmetic.py`, 15 tests:
- five header spellings; percentages recognised from the values alone;
- the bug reproduced (with the `%` lost, the table fails);
- a wrong total in an ordinary column still fails, with the annotation
  and no value changed;
- a column with only some `%` values is still checked;
- a "Total" column across the row does not add a `%` column;
- the text-layer check, both ways;
- the ferry fixture's "Change %" table (`failed` before, PASS now).

Debugging on real data (read-only, the frozen run `work/extract_run`):
all 153 tables were re-checked with the old and new code. **No status
changed**: 100 not checkable, 31 pass, 11 partial, 11 fail; 8 percentage
columns were detected and skipped. The 11 failures are not percentage
problems. Most are one-digit differences between a printed total and its
rows (63,902,617 vs 63,902,717; -286 vs -886), which is what the check is
meant to catch. Two involve "Of which" breakdown rows, which may be
counted as addends: noted, not changed.

Full suite: 649 passed, 4 skipped.

### Fix B: a quoted message is shown with its own sender and date

Prakash, point 2 (email chronology); limitation #12.

- Cause (`ticketgate/pack.py`): a citation's sender and date were looked
  up through the chunk's anchor part. A quoted earlier message has no MIME
  part of its own, so its chunk is anchored to the body part of the message
  that quotes it, and the pack took that message's sender and date.
- Seen on the real pack (`out/592db799…/20261212T161406Z-c346d9`):
  citation M3 has `message_ref` 7c2b0525…, the quoted message, which the
  database dates "1 December 2026 10:00 IST". It was shown as "Thu, 03 Dec
  2026 11:30:00 +0530", thread position 1.
- Fix: `pack.cited_message` takes the chunk's own `message_ref` first, then
  the part's. Attachments are unchanged, because their chunks carry their
  part's `message_ref`. The answer verifier (A5) already used the right
  message, so only the pack display changes.
- Test: `test_a_quoted_message_citation_gets_its_own_sender_and_date`.
  Full suite: 650 passed, 4 skipped. The submitted answers were not
  regenerated.

### Fix C (deferred, needs a decision): same email twice -> one ticket

Not built. Tickets are append-only, so returning the old ticket on a
re-upload would keep its old lanes. The PDF sample email would stay AMBER
from before step 1, and an email could never be gated again after a policy
change or a ClamAV signature update. A rule is needed first: for example,
reuse only if the gate rules and the signature version are unchanged.
Left for the user to decide.

### Fix D: the extraction benchmark is visible in the submission docs

Prakash, point 7, asked for benchmarks of the candidate models. The
benchmark existed, but only in the git-ignored `work/`, and nothing linked
to it. New `docs/submission/extraction_benchmark.md` summarises it. Every
number was copied from `work/runs.json`, `work/results*/`,
`work/dpi_test.md`, `work/selection_rule.md` and `work/not_measured.json`,
and the means and maxima were computed from the per-page records. It
includes what was not measured. Which model each stage uses was checked
in `extraction/stage1_worker.py` and `stage2_worker.py`. It is linked
from `docs/submission/README.md`, and `make_pack` copies every `.md` there.

### Fix E: PDF parsing after release runs in an isolated worker

Since AMBER PDFs are now read, a malformed file could target the parser.
Before this fix, three steps parsed released PDFs inside the main process:
- `build_index`, the text-layer document model;
- `answer_ticket.needs_ocr`;
- `pack.render_pages`.

New `ticketgate/isolated.py` runs each of them in a fresh process with a
deadline (`PDF_EXTRACT_DEADLINE_SECONDS`, default 600). It reuses
`pdf_screen.run_isolated`. This applies to every PDF, not only AMBER ones,
which is simpler and costs about a second per PDF.

On a timeout, crash or error:
- build_index records the part as "not read: <what>: <status>: <detail>";
- answer_ticket sets the route to "not read" and does not start OCR;
- the pack lists the missing page images under limitations.

None of these crash or skip silently. The scanned-PDF OCR controller was
already a separate process.

Tests: `tests/test_isolated.py` (12), covering:
- the same document model as an in-process build;
- the scanned-page check;
- rendering;
- timeout, crash and unreadable PDF each give `IsolatedFailure`;
- deadline parsing.

Also in `tests/test_amber_index.py`, a deadline it cannot meet: both PDFs
are recorded as not read, their text never stored, and the build still
succeeds.

Full suite 663 passed, 4 skipped. UI 63 passed, 1 skipped.

End-to-end debug run: the user's `Synthetic_Route_Review_PDF.eml` through
`answer_ticket.py`, with real clamd, the test database, the fake model and
the hash embedder:
- the PDF is GREEN with no codes, and `part_release` is full;
- route: native text layer, 1 page;
- 11 chunks from the PDF (5 paragraphs, 1 table, 5 table rows), sealed;
- page images rendered for all 4 cited pages; readback ok.

Answer quality is not tested by this run, because the model was fake.

### Fix F: the security board says why a part is not read

The board said "Not read." for every unread part. A spreadsheet is RED only
because there is no reader for it (its only code is `UNSUPPORTED_TYPE`), not
because anything was found in it. The new `lanes.not_read_reason(lane,
codes)` gives:
- "no reader for this file type yet; nothing suspicious was found in it";
- "don't touch: CODES";
- "no lane was decided for this part";
- "its scan never completed (NEEDS_ATTENTION)".

`ui/backend.cmd_board` sends this text, and `ui/app.py` shows it. Lanes and
reading are unchanged: such a part is still not read.

Debugging: the board command was run on the test database. It showed that
a part with no lane was labelled "don't touch: no code recorded", so lane
None and NEEDS_ATTENTION got their own wording. A minimal .xlsx was checked
by its bytes: family spreadsheet, not supported, not an archive, so its
codes are [UNSUPPORTED_TYPE] and the board says "no reader". Tests are in
`tests/test_lanes.py`.

Full suite 664 passed, 4 skipped. UI 63 passed, 1 skipped.

### Fix C (done, user decision 13 Dec): an email uploaded again is recognised

User decision: if the same email is uploaded again, say that it was already
uploaded.

- **Same email** = the exact same file: the SHA-256 of the raw bytes,
  which every ticket already stores (`tg.tickets.email_sha256`).
- **Same Message-ID with different bytes** is not a duplicate (the plan:
  "same ID with a different hash is a conflict, not a duplicate"). The
  user's two Route Review emails are this case: the same message, one with
  a PDF and one with a Word attachment. Such an upload is a new ticket,
  with a note.
- Rule changes: every run record now carries `gate_rules`
  (`lanes.GATE_RULES = "task7-011"`, added by `store.persist`). An earlier
  ticket with no or another rules version is reported as "checked under
  older security rules".

Code:
- `store.find_uploads(conn, user, sha, message_id)` returns the user's own
  earlier tickets with the same bytes, or the same top Message-ID. Each has
  its lane, rules version and signature version.
- `ui/backend.py uploads` command.
- `core.email_message_id` reads the header block only.
- `core.check_upload`.
- `ui/upload_check.py` holds the messages (kept apart from `app.py`, which
  runs the whole app when imported).

Upload page:
- **Exact same file:** a warning ("This email was already uploaded: ticket
  …, date, lane …"), with a note on whether it was checked under the
  current or older rules, plus a toast. Nothing starts. A "Check it again
  as a new ticket" button starts a fresh ticket only when clicked.
- **Same Message-ID, other content:** it starts, with an info note.
- **The check fails:** it starts, and says the check did not run.

The command line (`answer_ticket.py`) is unchanged; it reuses a ticket
only with `--reuse --ticket`.

Tests:
- `tests/test_store.py` (3): same bytes, same Message-ID, no Message-ID,
  another user sees nothing, no rules version counts as older, the run
  record carries the version.
- `tests/test_ui_app.py` (5): already uploaded and not started, starts only
  on the second button, older rules, same Message-ID note, a failed check
  said out loud, Message-ID from the headers only.

Runs: full suite 667 passed, 4 skipped. UI 68 passed; with `CLAMD_TESTS=1`
the UI end-to-end test passed too.

Real database (after migration 011 was applied there on 13 Dec):
- the PDF email is found as ticket 6247affc… (older rules), with the Word
  email's ticket listed as same Message-ID;
- the Word email is found as ticket 428f77a0…, the other way round.

### The user's dashboard test, run on 13 Dec (real database, live model)

- Migration 011 was applied to the real database (`scripts/db_migrate.py`).
  `tg.release_mode` answered: AMBER with a not-sure code gives `flagged`,
  AMBER with a don't-touch code gives NULL.
- `Synthetic_Route_Review_PDF.eml` was started through the dashboard's own
  job code (`core.start_answer_job`, the same command as the Start button,
  user `answer-cli`).
  - The duplicate check reported ticket 6247affc… (older rules) and, by
    the same Message-ID, the Word email's ticket 428f77a0….
  - New ticket b9cb5a15…: gate GREEN; the PDF read from its text layer;
    build 28a7be46… sealed; 8 questions extracted.
  - The run then **stopped before answering**: the configured daily cap
    for gemini-3.8-flash (15 calls) was reached. Nothing was sent.
- Answered with **gemini-3.6-flash** (profile `live`, its own cap), reusing
  the ticket and build: run `20261212T215932Z-91a2e8`, 2 calls, 6
  answered / 1 partly / 1 abstain, readback ok.
- Every answer was checked by hand against the email and the PDF text
  (read back from the database):
  - Q1 scope and superseded instruction (8 Dec, North Coast only):
    correct.
  - Q4: 91.4%, target 92.0%, 21 of 37 cancellations weather related:
    correct.
  - Q5: Note 1, verbatim: correct.
  - Q6: Risk R1, no misstatement: correct.
  - Q7: deadline 18 Dec 2026 17:00 IST; sign-off and reconciliation
    missing; not approved: correct.
  - Q2 **abstain, but the model's answer was right**: 10,390, 10,482,
    −92, −0.88%. Python's own calculation agreed.
  - Q3 **partly, but right**: shown as "–" (no amount printed), not zero,
    and 3,360 in both columns.
  - Q8 is not one of the email's Q1–Q7. Question extraction also took the
    analyst's quoted question ("Could you confirm which routes and which
    comparatives we should use?"). The answer is correct, but it is an
    extra question. Noted, not changed.
  - The "�" seen in a console print of Q3 was the console's encoding; the
    stored answer has U+2013.
  - Side note: the PDF email's text calls its attachment
    "Route_Cost_Review.docx". That is in the synthetic email itself.

### Fix G: correct table values were rejected ("period missing", false sign flag)

Two general verification defects caused the Q2 abstain and the Q3 partly:

1. `_check_cell` required a period on every table claim. This table has no
   separate period; it is part of the column name ("Q3 current"). Now a
   period is required only when the column header occurs more than once in
   the row, so it is needed to pick the cell. A period that is given is
   still checked against the column and the title. An accepted claim with
   no period carries a note that says so.
2. The sign check flagged "a decrease of 92" against −92. Now a positive
   amount right after an explicit decrease phrase ("decrease of", "fell
   by", "down", "reduced by"…) agrees with a negative result. "A change of
   20", "rose by" and "an increase of" are still flagged.

Tests in `tests/test_answering.py`:
- the period may be left out when the column names one cell; the wrong
  column is still caught; a wrong given period is still caught;
- the period is still needed when the column header repeats;
- six sign phrasings.

Mutations V9 and V10 were added to the 5e suite: 2/2 killed. The related
existing mutations D2b, E1e, E3a, E3b and F2b: 5/5 killed. Full suite:
675 passed, 4 skipped.

Re-check without new model calls: the same recorded answers were replayed
(`--replay-only`, run `20261213T043415Z-2975b9`, 0 calls sent). The result
is **8 answered / 0 partly / 0 abstain**. Q2 and Q3 were re-checked by hand
and are correct, as above.

### Fix H: questions from earlier messages, and periods spelled out

Both were found on the Route Review email. They are committed together
because they share the test file and the live check.

1. **Extra questions picked up from quoted messages.** The Route email got
   a Q8 (the analyst's quoted "Could you confirm which routes…"), and the
   real Financial email got a Q10 the same way (`out/592db799…`, M2).
   `answer.select_questions`: the questions of the latest message (M1)
   are the ticket's questions. A question from an earlier message is
   answered only if:
   - M1 asks no question (the synthetic ticket, whose only question is
     quoted and answered by M1); or
   - M1 points to earlier questions ("answer the questions below", "the
     points in the forwarded email", "queries raised earlier").

   The others are kept as `extraction.earlier_questions`, with the reason,
   and listed in the pack's limitations. None is dropped silently. It runs
   after validation, so it never triggers a repair call. Checked against
   the three real M1 texts (Financial, Route, synthetic): none points to
   earlier questions.
2. **Period spelled out.** Flash-Lite gave the period as "Quarter 3"; the
   column says "Q3 current" and the section heading "…, Quarter 3".
   `norm_period` makes "Quarter 3", "third quarter", "3rd quarter" and
   "Q3" equal, and the same for halves. The section headings
   (`heading_chain`) now count as a place where the period may be stated.
   A wrong period (Quarter 4, 2031) is still caught.

Tests: 3 for question selection, 5 for period spelling. Mutations V11 and
V12: 2/2 killed. Full suite 685 passed, 4 skipped. UI 68 passed,
1 skipped.

Live checks (Route ticket b9cb5a15…, reused build):
- gemini-3.6-flash: its replayed extraction now gives 7 questions and
  sets Q8 aside. Answering it live failed: **HTTP 503 from Google (high
  demand), 4 attempts**. No answers from that run.
- gemini-3.5-flash-lite (run `20261213T045346Z-22dd1e`, 2 calls):
  extracted the 7 questions itself (no Q8). Result 5 answered / 1 partly /
  1 abstain.
  - Q2 abstained only for "period 'Quarter 3'" (fixed above). One claim
    really cited the wrong chunk; the stored-cell check then verifies the
    value, as designed.
  - Q3 partly is right: the model made up a column name ("Q3 current and
    Q3 prior (restated)") and read the dash as "no change".
- Replayed with the fix (`20261213T045550Z-22628b`, 0 calls sent): 6
  answered / 1 partly (Q3) / 0 abstain. Q2's values checked by hand:
  correct.

### Fix I: "Of which" rows are not addends of a total

Debugged on the real frozen run (read-only):
- **Page 31.** "Of which for Chair" breaks down the Pay row. It was summed
  as a separate row, so all three block checks of "Total spend" failed.
  Without it they check exactly: 202+1=203, 393+2=395, 595+3=598.
- **Page 222.** Its "Of which" rows come after the total and play no part.
  Its two failures come from cells the OCR read as blank or "一", so they
  are not this defect and were not changed.

Rule (`extraction/tables_rebuild.py` copy and live, manifest updated;
`docmodel.check_total_rows`): a row whose label **starts** with "of
which", "of whom", "including", "includes" or "incl." is never an addend.
A merged label such as "Non-Pay Of which for Chair" still counts, because
its numbers are Non-Pay's.

Tests in `tests/test_table_arithmetic.py`:
- six sub-row spellings;
- the merged label still counts;
- a wrong total still fails;
- the text-layer copy of the check.

These tests found that "incl." did not match (`\b` after a full stop),
which was fixed. Full suite: 694 passed, 4 skipped.

Real run, old vs new code over 153 tables: **no status changed.** Page 31
is still FAIL on one other check: a row-across sum in its "Of which" row
against a column whose header OCR read as "Total 611", a real reading
problem that stays flagged.

### Fix J: Python flags a source conflict the model did not report; replay of old packs restored

**Conflicts.** The model reports conflicts itself, and Python only checks
the ones it reports, so an unreported one went unseen (limitation #9).

New `verify.unreported_conflicts`:
- for a verified claim stating "<lead words> N", it looks for another item
  of the evidence sent to the model with the same lead words (3 to 6, back
  to the start of the sentence) and a different number in the same unit;
- it adds the flag "possible source conflict not reported by the model:
  C1 gives …, C7 gives …";
- the status is not changed, because this is a heuristic;
- it compares prose only (paragraphs, figure text, charts, emails). Table
  text is left out: its header words repeat across tables, and table values
  are already checked cell by cell.

Honest limit: the real example (GDP per capita growth, 0.4% in the
infographic vs 0.2% in the paragraph) is **not** caught. On page 18 the
infographic's label "GDP per capita growth (%)" and its numbers "0.4% |
-0.9%" were read into separate chunks, so nothing links the label to 0.4%.
Only reading the graphic as a whole (charts with a vision model) can fix
that.

Debugging on real data: replaying the submitted Financial run found three
false flags in Q6, all from table header words ("Outturn vs Estimate
saving/excess Total"). That is why table text is now left out. After that
change: no conflict flags on the Financial or the Route replay.

**Replay of the submitted pack (regression from Fix H, found and fixed).**
The runbook's replay line no longer worked. The submitted run answered a
quoted Q10 as a ticket question; Fix H sets it aside, so the answering
prompt changed and nothing could be replayed.
- New option `--earlier-questions {skip,answer}`, default `skip`.
  `answering.run(earlier_questions=...)`.
- Every new pack writes the option into its reproduce line.
- The runbook's line for the submitted pack now has
  `--earlier-questions answer`.

Replay of the submitted pack with it: 0 calls sent, **5 answered / 5
partly, the same as the submitted run**. The only difference in flags: the
false sign flag on Q3 ("a decrease of £1,912m (−£1,912m)") is gone (Fix G).
(Earlier notes quoting 6/4 for the final run referred to a different run;
the submitted run `c346d9` is 5/5.)

Tests:
- 4 for conflicts: same value, another measure, another unit, label and
  value apart; model reported; table text;
- the option value is checked.

Mutations V13 and V14: 2/2 killed. Full suite 702 passed, 4 skipped. UI
68 passed, 1 skipped.

### Fix K: nested table headers go to the structure reader

Prakash, point 3: "column positions alone cannot establish hierarchical
table relationships."

Debugged on the real page 109:
- Stage 1, which goes by word positions, gave columns like "Voted |
  Outturn Non- Voted | Total | Voted | Estimate Non- Voted | Total". The
  group header "Outturn" sits centred over its middle column, so position
  put it on that one column.
- Stage 2 (PaddleOCR-VL, OTSL) read the nesting correctly ("Outturn" spans
  3 cells above Voted / Non-Voted / Total). The stored chunk already uses
  it: "Outturn Voted | Outturn Non-Voted | Outturn Total | Estimate Voted
  …".
- So the hierarchy works where stage 2 runs. The gap was tables accepted
  by stage 1 alone: stage 1 collects spanning header words but never uses
  them.
- Page 109 itself stays `failed`. In the model's own output, the header
  rows do not line up with the data columns (3 leaves under "Outturn vs
  Estimate", 2 data columns). That is a reading problem, correctly flagged.

Fix: a new stage-1 escalation rule, `header_hierarchy`
(`extraction/tables_rebuild.escalation`, copy and live, manifest updated).
A table whose header has spanning words, or whose value columns repeat a
label, is sent to stage 2 instead of being guessed from positions.

Cost, measured on the real run (offline, read-only): the rule fires on 39
of 153 tables. 28 were escalated anyway, so 11 are new stage-2 reads, about
15 s each (under 3 minutes on the 254-page document). The new ones are real
nested headers, for example "Departmental Group" under two year columns
(pages 156, 157, 181) and "Heritage NRAM / Total" groups (pages 232, 235,
237).

The frozen run is not re-analysed; this applies to new extractions.

Not covered: text-layer PDFs (NativeTextAdapter) have no stage 2, and their
header nesting was not changed. Where labels repeat there, a table claim
must still name the period (Fix G), so an ambiguous column cannot be
verified by mistake.

Tests in `tests/test_table_arithmetic.py`: a flat header stays with stage
1; repeated leaves, the same label (case and spacing aside), and a spanning
header each go to stage 2. Full suite: 706 passed, 4 skipped.

### Fix L: retrieval searches each ask too, and brings a table's footnotes

Debugged with `scripts/diagnose_retrieval.py` on the real ticket (whole
question as the query):
- Q3: footnote 72 ("Prior periods have been restated due to…", page 143)
  ranked 1,099th by meaning and 876th by words.
- Q7: the audit opinion ("give a true and fair view", page 126) ranked
  461st and 298th.

Searched with **the ask alone**, by meaning: footnote #4, opinion #5, key
audit matters #1. Long multi-part questions blur the query. Separately,
the table on page 143 marks the footnote in its header, "(Restated)72",
but nothing linked the two; the plan promised "footnote linked to its
parent".

Fix (`ticketgate/answering.py`, mode `question+asks`, the default):
- For a question with two or more deliverable asks, each ask is searched
  too. The evidence is the whole question's top 8, unchanged, plus each
  ask's top 3 that are not in yet (`merge_ranked`). A first version took
  turns between the lists inside 8 slots, and it pushed Q5's rank-6
  evidence (page 49) out, so it was replaced by this superset.
- `footnotes_for`: for a table or table row in the evidence, it adds up to
  3 paragraphs on the same page of the same part that start with a number
  the table carries as a marker (glued, "(Restated)72", or superscript,
  "Total³").
- The retrieval receipt records the mode, each ask's hits, and the
  footnotes added.
- `--retrieval question` restores the old evidence, so packs made before
  this replay. The runbook line for the submitted pack now has
  `--earlier-questions answer --retrieval question`: checked, 0 calls
  sent, 5/5 as submitted. New packs write the option into their reproduce
  line.

Measured on the real ticket with no model calls: each question's evidence
was rebuilt both ways with the real retriever (bge-m3 + reranker), using
the questions and asks of the submitted extraction, and scored against
`tests/retrieval_gold.json`. Expected PDF items that reach the model:
**8/14 before, 10/14 after, none lost**.
- Gained: Q3's footnote 72 (by the footnote link) and Q5's page-144
  table (by ask A1).
- Still missing:
  - Q7's audit opinion. It is not in the retriever's final top 10 for any
    query. The chunk is a fragment ("give a true and fair view…") whose
    lead-in "In my opinion, the financial statements:" landed in another
    chunk, so after fusion and reranking it drops out. This is a chunking
    problem, not fixed here.
  - Q3's "after tax" row and two Q4 page-144 items: neither the question
    nor its asks rank them in the top 8.
- Cost: up to 3 more evidence items per extra deliverable ask, inside the
  existing token budget (evidence is trimmed by rank if needed), and one
  more search per ask.
- Also seen, not changed: footnote 72's chunk carries the wrong section
  heading ("… > Gareth Davies"), held over from the section before.

Tests:
- the merge keeps the old evidence;
- footnote linking (glued and superscript markers, another page, another
  attachment, a year, non-table evidence, already present);
- the mode value is checked.

Mutations V15 and V16: 2/2 killed. Full suite 709 passed, 4 skipped. UI
68 passed, 1 skipped.

### Fix M: an answer-accuracy report with denominators

Prakash, point 7 ("record … accuracy"), and the plan's module 13.
`scripts/accuracy_report.py` scores a run's `answers.json` against an
answer key (`docs/answer_keys/`, format in the script's docstring):
- **Number fields** match when the answer's number, rounded to the key's
  decimal places, has the key's value. `"sign": "negative"` also requires a
  negative sign or a decrease word.
- **Text fields** match when any of the listed phrases is in the answer.
- **`must_not` fields** match when none of the phrases is in it.
- Abstained and missing answers stay in the denominator.
- Exact-field accuracy = correct / all required fields.
- Precision, recall and F1: TP = number fields found; FN = not found,
  abstained or missing; FP = unverified numeric claims that match nothing.
  Verified extra facts are reported but not counted. An abstained answer
  predicts nothing.
- The report prints who wrote the key and whether it is independent.

Two scoring mistakes were found while checking the first output and fixed
before committing:
- claims of an abstained answer were counted as predictions;
- "-0.8776950963556573%" did not match a key of "-0.88%" (now compared at
  the key's precision).

Tests: `tests/test_accuracy_report.py` (13). Full suite: 722 passed, 4
skipped.

The sample key `docs/answer_keys/route_review_pdf.key.json` is **not
independent**: I wrote it after seeing the answers, and it says so. Results
with it, as a demonstration only:

| Run | Model | Exact-field accuracy | Number fields P / R |
|---|---|---|---|
| `20261212T215932Z-91a2e8` (before Fix G) | gemini-3.6-flash | 20/24 = 83.3% (Q2's 4 fields abstained) | 100% / 50% |
| `20261213T043415Z-2975b9` (same calls, replayed after Fix G) | gemini-3.6-flash | 24/24 | 100% / 100% |
| `20261213T051414Z-3de83a` | gemini-3.5-flash-lite | 24/24 | 100% / 100% |

These numbers do not show the system is accurate. The ticket is a small
synthetic one, and the key is mine. The flash-lite run is also marked
"partly" on Q3 for real model errors (a made-up column name; reading the
dash as "no change") that this key does not test. A real measurement needs
keys written independently, before the runs: the unseen-ticket set,
deferred by the user.

### Fix N: chart reading with the Gemini vision model actually triggers

The user's question: "how about we use Google vision only for charts?"
That already exists as `--read-charts`. A chart image is sent to a Gemini
model with vision (all three configured Gemini models have it), at most 5
per ticket. The reading is stored as a separate chunk labelled
"approximate, model-read". (Google Cloud Vision only does OCR; it does not
interpret charts.)

It had never run on a real document, and when tried, it read nothing:
- it only read a chart that was a question's **rank-1** evidence, and on
  the real ticket none was ("charts: none at the top", run
  `20261213T054729Z-a812e5`, flash-lite);
- Q2's "at a glance" graphic (page 7: GDP 1.3%, CPI 2.4%, scrambled OCR
  words) was at rank 3;
- Q5 names "Figure 2", whose chart chunk (page 49, caption "Figure 2: HM
  Treasury Group Assets…") was not in Q5's evidence at all.

Fix:
- a chart in a question's **top 3** evidence is read (mode
  `question+asks`; `question` keeps rank 1 for replays);
- `named_figures`: a chart whose caption starts with a figure or chart the
  question names ("Figure 2", "Fig. 2", "Chart 3") is added to the
  evidence, first;
- dashboard: a switch under Advanced ("Read charts with the Gemini vision
  model"). The default is from `ui/defaults.json`, now `"read_charts":
  false`, because it sends images to Google. It is passed on retries, and
  only for Gemini.

Trial on the real ticket (flash-lite, run `20261213T055330Z-fe7cb2`; 2
vision calls + 1 answering call; extraction replayed):
- 2 charts read. Before / after with the same model: 4 answered / 3 partly
  / 2 abstain → 4 / 5 / 0.
- **Q2 answered:** GDP growth 1.3%, CPI 2.4%, total managed expenditure
  £65bn, from the page-7 reading. It is flagged approximate, and the
  author's review lists the same values as right.
- **Q5** compares Figure 2 (£28.9bn / £30.2bn) with the statements
  (£28,873m / £30,169m) and gives rounding as the reason, which is the
  right comparison. It stays partly for real model errors: one quote is
  not in its cited chunk, and the model's own £bn conversions are in no
  source.
- Not fixed: page 18's GDP-per-capita graphic was extracted as plain text,
  not as a chart region, so it is never sent. The 0.4% vs 0.2% conflict is
  still not seen.

Tests:
- `named_figures` (Figure / Fig. / Chart, Figure 21 is not Figure 2,
  already present);
- a chart at rank 3 is read in the new mode and not in the old;
- the UI switch: in the command, kept on retry, off by default, Gemini only.

Full suite 725 passed, 4 skipped. UI 70 passed, 1 skipped.
`docs/submission/ai_disclosure.md` and limitation #1 are updated.

### Ask ordering, UI labels, and unseen synthetic dashboard runs (13 Dec)

Fixes (`7a8c66a`, `386b2b9`, merged to `master`):
- `AskRetriever.chunks` (`ui/backend.py`) previously appended the dashboard
  question at `max(positions) + 1`, so `select_questions` treated it as an
  earlier message and dropped it while re-answering the ticket's original
  questions. It now sets `thread_position = 0` (`M1`) and shifts existing
  `email_message` chunks `+1` without mutating the cached chunks.
- `ui/app.py` now maps progress table headers (`at_s` → `Seconds elapsed`,
  `event` → `Step`) and internal labels (`answering: call 1 done (...)` →
  `Question extraction done (...)`) to plain-English labels, adds a `?`
  tooltip on the Ask box, and explains unextracted non-question inputs clearly.

Tests after merge (`master` `386b2b9`, `CLAMD_TESTS=1`):
- Backend/DB/ClamAV suite (`.venv`): **691 passed, 1 skipped** (`RUN_SLOW=1`).
- UI suite (`ui/.venv`): **71 passed** (`test_ui_core.py` 36, `test_ui_app.py` 14,
  `test_ui_jobs.py` 21).

Live unseen synthetic runs through the dashboard (real ClamAV, GPU `bge-m3` +
`bge-reranker-v2-m3`, live Gemini, `readback_ok: true`):

| Ticket / Email | Run | Model | Result | Notes |
|---|---|---|---|---|
| `Synthetic_Route_Review_WORD.eml` (`8530c289…`) | `20261213T080340Z-ad0160` | `gemini-3.8-flash` | `7 answered` | All 7 questions answered and verified |
| `fictional_llm_eval.eml` (`58157ecf…`, 3-page native PDF) | `20261213T104113Z-fd0e0c` | `gemini-3.8-flash` | `10 answered` (`249.1 s` total; Call 2 `155.3 s`, Verify `0.11 s`) | Independent ChatGPT-generated case; cross-checked against ChatGPT reference: **9/10 fully matched** (Q5 Python `sum` = `155` matched `$155`; Q4 math `$385+$60=$445` correct, intermediate products `$385`/`$60` flagged as not printed in `C14`; Q7 missed `"north aisle must remain at least 8 feet wide"` because page-1 chunk `eb85beae` ranked outside Q7's `evidence_k=8`) |
| `RAG_Techniques_Two_Message_Conversation.eml` (`7c55bf4e…`, native PDF) | `20261213T110141Z-ab7c98` | `gemini-3.5-flash-lite` | `1 answered` (`104.4 s`) | 2-message chronology fallback (latest message asked none, answered earlier request); `--read-charts` on, `0` chart calls sent |
| Ask on `7c55bf4e…` (email summary) | `20261213T110830Z-fe6c0a` | `gemini-3.8-flash` | `1 answered` | Answered only the Ask question (`M1`) from Sam's message |
| Ask on `7c55bf4e…` (metrics & tables) | `20261213T111703Z-a87ef9` | `gemini-3.8-flash` | `1 partly` (`94.5 s`) | All 6 page-8 metrics + page-12 table found; downgraded to `partly` because claim text stated section numbers `7` and `10` not inside those two quotes |
| Ask on `7c55bf4e…` (absent hosting cost) | `20261213T111949Z-3c218a` | `gemini-3.5-flash-lite` (fallback) | `1 abstain` | Correctly refused to guess an unstated dollar cost |
| Ask on `7c55bf4e…` (`"A practical RAG system"` diagram) | `20261213T114319Z-606750` | `gemini-3.5-flash-lite` (fallback) | `1 abstain` | Diagram is an embedded image in a digital text-layer PDF (`NativeTextAdapter` extracts text only, no `chart` chunks); model cleanly abstained instead of guessing |

### Wave B: Stage 1-3 generalisation, safe asks and conflicts (18 Dec)

Branch `wave-b` (from `wave-a-checkpoint` `d08f4e4`), three workers in isolated
worktrees, merged without conflicts at `7ec8f36`. `master` untouched, nothing pushed.

- Worker 1 (gate/extract, 13 commits): empty-password decrypt before
  `PDF_ENCRYPTED` (`GATE_RULES` -> `task7-012`); pdfid + structure check in one
  process; per-page routes in `screen["page_routes"]` (`n_pages`, `pages[].route`
  TEXT/MIXED/SCANNED/BLANK, `ocr_pages`, `scanned_pages`); spanning super-headers
  onto repeated child columns; dash-only rows not merged; `prev2_totals` no longer
  double-counts nested subtotals; analyse/audit fixes (1-col, empty, `<ecel>`,
  NOT_CHECKABLE, multi-table pages); 180-degree guard (skew measured, not applied);
  unified per-page `words.json`/`stage1.json` with `source: text_layer`; local
  chart read (`--no-charts` to turn off); no Stage-1 model load when nothing queued.
- Worker 2 (chunk/embed, 10 commits): recursive XY-cut reading order
  (`native-text/2`); image regions in digital PDFs become chart blocks; frozen-run
  adapter handles TEXT/MIXED/BLANK pages; `MAX_HEAD_ROWS = 3`; non-running page
  titles kept as headings; same-page continuation paragraphs joined; `align_rows`
  value-match pass; y-axis tick labels kept out of figure values; embed worker sdpa
  default, opt-in bf16, `--hash-cache`. Chunks for `fe89016601a8cee2` change
  (-79 / +63 / ~409): index must be rebuilt.
- Worker 3 (asks/verify, 3 commits): `unreported_conflicts` ignores different
  scales/units/bases and explicit comparisons; confirmed conflicts downgrade
  answered -> partly and become repair candidates; compound questions split into
  atomic asks (prompt rule + `split_compound_asks`); `answer_ticket.py` routes per
  page from `page_routes` (absent/invalid = old behaviour).

QA so far (Docker Desktop was not running, so Postgres/ClamAV down):
- `.venv` full suite: **640 passed, 256 skipped (all DB), 0 failed**.
- UI suite (`ui/.venv`): **70 passed, 1 skipped** (clamd).
- No new `.get(` (counts in `extraction/` only fell: analyse 16->15, audit 7->5;
  the remaining ones predate Wave B and that folder is outside the guard test).
- No document-specific markers in any changed file (incl. `extraction/`).

QA with Docker up (Postgres + ClamAV healthy, `CLAMD_TESTS=1 RUN_SLOW=1`):
- `.venv` full suite: **893 passed, 3 skipped (UI files, run in ui/.venv), 0 failed**.
- UI suite (`ui/.venv`, `CLAMD_TESTS=1`): **71 passed**.
- Test builds, none in the live `tickets` DB: `tickets_waveb` and
  `tickets_waveb_base` are copies of `tickets` made with `createdb -T`.
  - Real ticket `bee78ddb` rebuilt in `tickets_waveb` from frozen run
    `work/extract_runs/fe89016601a8cee2`: build `ba8f39ef`, sealed, 3,231 chunks
    (old 3,247), HNSW recall@10 0.996 / @50 1.0, 7 min (`m6_checks` 257 s).
  - Synthetic ticket `4cdb09d4` rebuilt in `tickets_test`.
- `eval_retrieval.py --variants fused,rerank` (worker embedder). Baseline = the
  pre-Wave-B build queried with the same code (`tickets_waveb_base`):

| Gold | Build | Variant | hit@5 | hit@10 | recall@10 | MRR | failed@10 | partial |
|---|---|---|---|---|---|---|---|---|
| gold (26) | base | fused | 0.731 | 0.885 | 0.801 | 0.591 | Q4, E2, E6 | Q3, Q5, Q7, E14 |
| gold (26) | base | rerank | 0.846 | 0.962 | 0.923 | 0.676 | E6 | Q7, E14 |
| gold (26) | Wave B | fused | 0.846 | 0.923 | 0.865 | 0.655 | E6, E11 | Q4, Q5, Q7 |
| gold (26) | Wave B | rerank | **0.923** | **1.000** | **0.962** | **0.786** | none | Q5, Q7 |
| held-out (9) | base | rerank | 1.000 | 1.000 | 1.000 | 0.815 | none | none |
| held-out (9) | Wave B | rerank | 1.000 | 1.000 | 1.000 | 0.815 | none | none |
| synthetic (6) | Wave B | rerank | 1.000 | 1.000 | 1.000 | 1.000 | none | none |

  Held-out fused is identical too (0.944 MRR, H4 partial). Synthetic fused
  MRR 0.917. Reports: `work/eval_waveb/*_new.json`, `*_base.json`.
  Not run: answering (LLM) on the new build; GPU Stage-1/2 on a new extraction.
Known gaps: skew not applied (needs
`reread.py`/`pack.py`), GPU Stage-1/2 paths and chart prompt not run on the real
model, frozen-run text pages still not read through `NativeTextAdapter`.

### Fresh start for manual testing (18 Dec)

At the user's request, all ticket data was permanently deleted: databases
`tickets`, `tickets_waveb`, `tickets_waveb_base` dropped; `out/`, `ui/vault/`,
`work/index_runs*`, `work/eval_waveb` removed. `tickets` recreated empty with
`scripts/db_migrate.py` (migrations 001-011). Kept: models, `work/embed`,
frozen run `work/extract_runs/fe89016601a8cee2`, pytest DBs `tickets_test` and
`tickets_ui_test`. The Wave B eval numbers above remain the record of that run.

### Second reset and Wave B extraction deployed (18 Dec)

- Frozen run moved out of the pipeline's reach to
  `work/archive/extract_run_fe89016601a8cee2_20261217`; `tickets` DB recreated
  empty again; `out/`, `ui/vault/` removed.
- Found: the pipeline launches extraction from git-ignored `work/extract/`,
  not `extraction/`. It still held the Wave A code, so Worker 1's Stage 1/2,
  table, analyse and audit fixes were not live. Backed up to
  `work/archive/extract_code_waveA_20261218`; copied `analyse`, `audit`,
  `controller`, `stage1_worker`, `stage2_worker`, `tables_rebuild` from
  `extraction/` (the other files differed only in CRLF). Imports and
  `controller.py --help` checked in `work/.venv`; GPU paths not yet run.

User request (18 Dec): frozen run, Wave A extract-code backup (`work/archive/`) and the saved input PDF (`work/extract_inputs/`) permanently deleted for stress testing; no `FROZEN.json` left anywhere under `work/`.

### Request-as-instruction fallback (18 Dec)

A fresh run of `RAG_Techniques_Two_Message_Conversation.eml` stopped (exit 3,
"no valid question"): flash-lite listed the only request, "Please prepare a
practical guide...", as an instruction both times. Same prompt answered on 13 Dec;
the model call flipped. Fix: `answer.promote_requests` runs only when no question
was extracted and turns an `instruction` (never constraint/condition/deadline)
that is a request for something to be produced ("please/kindly/could you/we
need you to" + prepare/provide/explain/summarise/...) into a question,
`asks_source` says so. Replay of that run's stored reply: Q1 promoted, no
problems. Tests: 9 new in `tests/test_wave_b_asks_verify.py`; full suite 904
passed, 4 skipped, 0 failed.

### Identifier re-read: 2-of-3 majority corrects a copied OCR typo (18 Dec)

Fresh real-ticket run `5367d02e` (66 min total, extraction 54 min): 7 answered,
2 partly, 0 abstain (13 Dec flash-lite: 4/5/0). Q8 stayed partly: Stage-1 OCR at
150 DPI read q as g (`public.enguiries@...`), the model copied it from the index,
and the 300 DPI re-read and the tiebreaker both read `enquiries`, but
`reread._effect` only accepted a majority the answer already matched. Now, when
Stage-2 and the tiebreaker agree and the answer holds the Stage-1 value, the
majority value replaces it in the answer and claim (quote and reading A kept),
receipt `corrected_to`, flag "corrected by 2-of-3 readers". This reverses the
Wave A fail-closed sub-case of `test_2_of_3_overrides_stage1_quote_typo...`
(user decision). Tests: +3; backend 907 passed, 4 skipped; UI 71 passed.
Open (not fixed): Q5 false conflict flag across periods; weak-retrieval note on
nearly every question; statement tables read as quality "failed"; page-18
GDP-per-capita 0.4%/0.2% conflict.

### Manual review of fresh run `20261218T092211Z-3a8673` (18 Dec)

6 answered / 3 partly / 0 abstain. Checked by hand against the page images:
every value, page and calculation is right (Q3 -1,912 / -4.97%; Q4 reconciles
to (163,470); Q6 matches the rotated SOPS summary row; Q8 corrected email).
- Q2 partly, answer correct: "distinguish them from GDP per capita" was split
  into its own ask (Wave B `ecdeeef`, one ask per clause) and the model tagged
  it constraint; Wave A's constraint-verb check (`ec5f25b`) then failed it
  without reading the answer, which does distinguish. Spurious conflict flags
  (0.2% vs 1.3%/2.4%/... are different measures); the real source
  self-contradiction (page 17 graphic 0.4% vs text 0.2%) is not flagged.
- Q6 partly, answer correct: the table header flattener gave two columns the
  same name, so the cell could not be named.
- Q7 partly, correct outcome, wrong reason: "distinguish risk from
  misstatement" is not addressed; the reason shown is the constraint tag.
- Q8: the fix also rewrote the model's own note about the typo; empty claim.
- Q5: false conflict flag across years (28,873 vs £30.2bn).
Root cause (general, not document-specific): downgrades are triggered by
internal inconsistencies (model's ask labels, our header names) rather than by
the answer vs the evidence, and their reasons are verifier jargon. Agreed
direction (not yet built): downgrade only for an unaddressed ask or a value
not in the source, each with a plain reviewer-checkable reason; internal
inconsistencies become notes; same-measure same-period conflicts become flags.

### Verdicts follow the answer vs the evidence (18 Dec)

General rules, not tuned to one document (user rule: never tailor to the test
ticket; partly is fine when the reason is real and plainly stated).
- `0e72cfe` Asks: an ask using a deliverable verb (distinguish, compare,
  explain, identify, state, define, summarise; not after "not"/"never") is a
  deliverable even if the model tagged it constraint, so it is answered with
  evidence before verification instead of failing on its label. Plain reason
  for no evidence: "the answer gives no cited evidence for this part".
- `e02410c` Verify: when the extracted table repeats a column name (a table
  reading defect) and the claimed value is in only one of those cells, the
  cell is identified by value; a flag says the period could not be checked.
- `12b0bd4` Conflicts: measure words come from the value's own line, not a
  chart caption; a value on a two-year line takes the year written before it;
  "confirmed" (which downgrades) needs the words next to both values to name
  the measure alike.
- `75efd40` Re-read: an answer that already gives the majority value and
  quotes the Stage-1 reading itself is left as written.
Tests: backend 913 passed, 4 skipped; UI 70 passed, 1 skipped (clamd).
Not fixed: SOPS summary table reading (phantom column, prior-year values under
a repeated header; extraction); the page-17 graphic-vs-text conflict is still
only caught if the graphic is cited; the weak-retrieval note.

### Fresh run after the verdict fixes `20261218T125203Z-f9906d` (18 Dec)

8 answered / 1 partly / 0 abstain (85 min; extraction 70 min). Q2, Q6, Q7 now
answered through the general fixes; Q5 lost its false conflict flag; Q8
clean. Tailoring scan: no document strings, pages or values in any logic;
only generic finance words (outturn, estimate, restated... in the conflict
stop list; GDP/CPI as acronyms). Open (user: not now):
- Q4 partly, a fair downgrade: the balance-sheet table's second reading is
  shifted one row (`alternate_row` misaligned), the model mixed the readings,
  cited a wrong row and dropped the signs. General defect in row alignment.
- Q2 still has possible-conflict flags against values in a chart whose text
  is one long line (flags only, no downgrade).

### Batch intake: store now, answer later (18 Dec)

Client direction (Prakash): incoming emails are processed and stored first;
questions are answered later from the database. `scripts/ingest_batch.py`
runs each `.eml` in a folder through the same stages `answer_ticket.py` runs
before answering (`gate_record`, `route_extraction`, `run_build`, now callable
functions; its CLI is unchanged), with no questions and no LLM.

    .venv/Scripts/python -I scripts/ingest_batch.py --folder inbox/ [--user U]
    .venv/Scripts/python -I scripts/ingest_batch.py --folder inbox/ --watch --interval 30
    .venv/Scripts/python -I scripts/ingest_batch.py --folder inbox/ --reprocess   # after code changes
    .venv/Scripts/python -I scripts/answer_ticket.py --eml inbox/x.eml --provider gemini --reuse

- Each email is independent: a failure is written to its folder
  (`stopped.json`) and the batch goes on; exit code 1 if any failed.
- Same sha256 already stored for the user: skipped (GREEN with a sealed build,
  or any other lane). A GREEN ticket left without a build is built without
  gating again. `--force` gates again (a new ticket).
- Lanes as in answer_ticket: a ticket that is not GREEN stops at the gate with
  `out/<ticket>/LATEST` -> `stopped.json`; RED parts are never released or
  read; AMBER parts are read and their chunks carry the `amber:` flags.
- `--reprocess` re-extracts and re-indexes stored GREEN tickets: the frozen run
  under `work/extract_runs/` is moved to `work/superseded_runs/` (never
  deleted), the PDF is extracted again, and a new build is sealed. A frozen
  run outside `work/extract_runs/` (the hand-made `work/extract_run`) is
  refused for that email: move it aside by hand.
- `--watch` polls the folder; a file is taken once unchanged for `--settle`
  seconds; Ctrl-C ends the run with the summary written.
- Summary: `out/_batch/<run-id>/summary.json` and `summary.md` (file, lane,
  ticket, pages, status, seconds, reason), rewritten after every email.
Tests: `tests/test_ingest_batch.py` (fakes for gate, database, extraction and
build): green, failure mid-batch, RED, duplicate; second run, reprocess,
force, frozen-run supersede.

### Stage-2 table headers fit the body (18 Dec, branch `claude/sops-table-a63f34`)

Root cause of the SOPS summary-table defect (phantom column, prior-year values
under a repeated header): the structure reader read the header one column
wider than every body row (a leaf label read twice under one group, or a
group span read too wide). Every later group label then sat one column right
of its data; the flattener also carried blank leaf cells across group
boundaries. General rules, in both flatteners (`adapters._table`,
`tables_rebuild.grid_header_labels`), tested on generic fixtures:
- `14a81ef` A header wider than the body loses its leftmost column whose
  every header cell is blank or repeats its left neighbour, until it fits;
  columns no body row fills are cut.
- `064c0ad` A blank cell in a lower header row does not carry its left label
  across a column where a row above starts a cell.
Checked against the frozen run's stored readings (no re-extraction needed:
the adapter rebuilds headers from stored rows): the summary table now reads
10 columns with the prior-year value under "Prior Year Outturn Total 2023-24
Total"; SOPS 1.1/1.2, an investments table and two outturn/budget tables lose
duplicate names or borrowed words. Not fixed: SOPS 1.1 (AME) page has a body
with an extra leading name column the header lacks (labels shifted by one,
as before). Tests: +5; backend 665 passed with DB tests skipped; with the DB,
failures only "the connection is lost" (shared Postgres busy), unrelated.
Confirm on the ticket with a re-index of the frozen run (no GPU).

### Database first, RAG second; weak-retrieval note fixed (18 Dec)

Client rule (Prakash): answers from the database are the primary delivery,
answers from documents (RAG) the secondary. Before this, every question went
through retrieval + the answering model.
- `db840e9` Database first (`ticketgate/facts.py`, `answering.run`): right after
  question extraction, each question is looked up in the stored table-row cells
  of the sealed build (already in `tg.chunks`, read through the access-checked
  functions; no migration needed). It qualifies only when it asks for one thing,
  has no reasoning words (explain, compare, calculate, change, ...), names a row
  label as a whole phrase, names the period of exactly one numeric column (or
  the row has one), and every content word of the question is named by the
  cell's row, column, table title or section headings (so "total revenue" never
  takes the Total row of a cost table). Rows of unresolved/failed quality, a
  cell the other reading disputes, or two tables giving different values all go
  to RAG. The answer is a claim citing the cell (row, column, period, quote of
  the cell's line) and is checked by `verify.verify_answers` like any model
  answer; only a clean "answered" is delivered from the database. No retrieval
  and no model call for those questions; the rest run the RAG path unchanged.
  Chart readings and figure values are not used: they are model-read and
  approximate, so they stay RAG evidence.
- `6c9b154` Weak-retrieval note: `top_weak` reused the rescue-round trigger,
  and "question words absent from the top 5" fires on every long question (9/9
  on run `20261218T125203Z-f9906d`, including rerank 7.06 / similarity 0.74).
  Rescue signals still decide extra search rounds; the note now needs every
  relevance signal low (best similarity < 0.45, no exact term, and with the
  reranker on, reranker score < 2.0) and states which, e.g. "Retrieval was weak
  for Q3: best similarity 0.30 is below 0.45; no exact term of the question was
  found; reranker score -4.50 is below 2.0." On that run it would fire for none.
How a reviewer sees which path answered: `answers.md` and `review.md` say
"Delivered from: DATABASE (a stored table cell ...)" or "RAG (...)" under each
question, and the header gives the counts; `answers.json` has `delivery` per
answer and `delivery_counts`; `retrieval[qid]` has `mode: "database"` and the
`database_cell` (table, row, column, value, page); the UI shows the same line
under each answer's status badge and the counts in the run summary.
Tests: backend 918 passed, 6 skipped (+6 new: `tests/test_facts.py`, the
injection fixture's value question answered from the database end to end);
UI 70 passed, 2 skipped. Not done: a real-ticket run (the real questions are
mostly reasoning questions, so most will still go to RAG).

### Reader fixes from the unseen reports (2026-12-19, branch test-all)

- Build check on chunks with no searchable word: a paragraph that is only a
  dash or a bullet, '(a)', or stop words only gets an empty full-text vector by
  design (Postgres keeps no lexeme), and `build_index` counted it as "not
  indexed", so the identity check failed and the whole report could not be
  stored (HSE 13 chunks, Montanaro 7, Ofgem 303 unindexed). `readback_check`
  now recomputes which chunks have no searchable word with the same
  `to_tsvector('english', ...)` expression as the column and counts them as
  indexed; a chunk with words but no vector still fails. The count is in the
  report as `n_no_search_words`. Test: `test_chunk_with_no_searchable_word_counts_as_indexed`.
- Text-layer tables in PDFs typeset with "1 Tf" and a scaled text matrix (all
  four unseen reports): pdfium's bare font size is 1.0, so the reader's word
  gap (0.25 em) and column gap (1.5 em) were fractions of a point and every
  space became a column break. Labels split word by word ("Green | Gas |
  scheme") and pushed the numbers into the wrong columns, and "135 373" became
  two cells; this caused all 46 false wrong totals in section 11.4 of the Task 8
  plan, and broke heading detection (same size everywhere). `NativeTextAdapter`
  now uses the size as drawn (font size times the scale of the character's
  matrix, `FPDFText_GetMatrix`); PDFs drawn with a real font size are
  unchanged. `docmodel.parse_number` also reads a space as the thousands
  separator, strict groups of three only ("135 373" = 135373, "(10 277 )" =
  -10277; "2024 2023", "14 4" stay text). Test: `tests/test_native_scaled_text.py`
  (fails 5 of 12 without the fix). Probe on the real pages: HSE p129
  "Total committed | 135 373 | 240 634", Ofgem p41 "Green Gas scheme | 9,627 |
  ...", Montanaro p51 "Net current (liabilities)/assets | (5,612) | 10,872".
  Not yet re-run: the full unseen-report check (the user runs it).
- Batch runs the document checks: `ingest_batch.py` calls
  `answer_ticket.validate_document` after each build, the same call
  `answer_ticket.py` makes, so a batch-stored ticket has its issues in the
  database before any question is asked, and later answers carry them as
  flags. The summary has a "Document issues" column (counts by kind, "none",
  or "check failed: <reason>"); `quality_issues.json` is in the email's
  folder. A failed check never fails the email. Tests: `test_ingest_batch.py`
  (6 passed, +1). Real run on the synthetic email against `tickets_test`
  (real clamd gate, native route, hash embedder): stored, 0 issues, one
  `tg.quality_runs` row.
- Dashboard shows batch-stored emails (no new page, no batch button; batch
  still starts from the command): Runs lists each stored or failed email of a
  batch summary as `batch:<batch id>:<nnn>` ("batch: stored, no answers yet;
  document issues: ..."; a failed one is not openable and gives its scrubbed
  reason); Run view opens a stored one with its Document issues and Gate tabs
  and a pointer to Ask; Ask lists tickets with answers or a batch-stored build.
  `core.resolve_batch` takes only validated ids and the batch summary must name
  that ticket at that number; batches of another user are not shown. Tests:
  UI 72 passed, 1 skipped (+4). Checked in the browser on the real batch run
  against `tickets_test`: the row, Run view (0 issues, GREEN gate) and Ask with
  the fake model and hash embedder ("What were staff costs in 2031?" ->
  "Staff costs, 2031: 1,200 (£000)", Answered, From database).
- Low-text pages follow the screen's rule (Montanaro p77, UKSA pp6/12/128).
  The screen routes a page with little text to OCR only when it has an image;
  `NativeTextAdapter` marked every page under 20 characters NEEDS_OCR, so the
  conservation check stopped the whole build: Montanaro p77 is a plain
  coloured inside cover (no text, no image, one full-page box), UKSA pp6/12/128
  are section dividers ("Introduction 01") over a large drawing (2197 line
  segments, no image). Now NEEDS_OCR needs an image; otherwise the page's text
  layer is read (the divider title) or the page is blank. A low-text page with
  more than `MANY_SEGMENTS` (40) drawn segments gets a note that text drawn as
  outlines is not read (flagged, not stopped: the screen never sends such a
  page to OCR, so stopping only lost the whole document). The old test that
  expected an empty page to fail is replaced. Tests: `test_rag_units.py` (+5).
  All four unseen reports now build the model through the text reader.
- Conflict check: no false conflicts between prose values that are two
  measures. In the unseen batch all 5 conflicts were false (HSE p88 mean 18%
  vs median 21.2%; HSE p79 one bonus measure in two years; Ofgem p77 own
  turnover vs the Civil Service average; Ofgem p123 two schemes; Ofgem p117
  two suppliers, measure "Ofgem"). Two prose values are not compared when
  they are in one sentence, or when each sentence names someone or something
  (capitalised words after the first, months left out) the other does not.
  A restatement where only one side adds a name is still found. Tests:
  `test_quality_conflicts.py` (+3). Recomputed on the stored HSE and Ofgem
  builds: 0 conflicts.
- Text-layer tables: a wrapped row label or column header no longer breaks
  the table (HSE p85 "Inspectors and visiting health and / safety staff",
  p95 "Enforcement of offshore safety / regulation"): the first row was left
  in a paragraph, the wrapped line became the table title, and correct totals
  failed (10 false arithmetic issues). A short line between table lines that
  is close to both, not capitalised and has no values now continues the
  table and is joined to the row above; leading header lines without values
  join the header ('Income' over "£'000"). A capitalised sub-heading and a
  short line of values (an unlabelled subtotal) still end the run. Totals: a
  grand total may include the subtotal above it ('Total' + 'Other HSE fees' =
  'Total fees and charges'); label-only rows add nothing; a total with one row
  above it is not checked (a cut table: 'Salary component' then 'Total pay and
  benefits'). Text-layer table totals over the four unseen reports: FAIL 15 ->
  4 (left: Montanaro p54, UKSA p103 x2, p116, failing before too), PASS 44 ->
  54; HSE 0 FAIL, 22 PASS. Tests: `test_native_wrapped_rows.py` (new, 6).

## 19 Dec, swarm review of the 4 unseen reports (batch 20261219T084104Z-ef7ca7)

One agent per report checked every issue against the rendered PDF pages
(reports in the session scratchpad: review_hse.md, review_montanaro.md,
review_ofgem.md, review_uksa.md).
- No flagged issue is a real document error. All arithmetic FAILs (UKSA 10,
  Montanaro 2) and the 1 UKSA conflict are false; all "headers not read" /
  duplicate-column notices come from table reading, not the document.
- Causes, in order of size: a table split at a bold sub-heading or a
  label-only row, so later pieces have no header (HSE 28, Montanaro 11, UKSA
  ~52); a two-line header (year over "£'000") not joined, so years are lost
  and columns look duplicated (HSE 20, Montanaro 21, UKSA 14); a wrapped row
  label whose first line has no numbers (UKSA p103/p116); subtotal rows added
  with the rows they sum (Montanaro p15).
- Ofgem's 0 issues means "not checked": 7 cover/divider pages were routed
  SCANNED, so the whole PDF went the OCR route, where text pages get no
  tables (tables.n = 0).
- Real errors the checker missed (all need meaning-level or cross-page
  checks): Ofgem p41 income/cost headings swapped and its sentence
  contradicting itself; Ofgem p38 a row label used twice; Montanaro p64
  "0.6%" vs 0.7% elsewhere; Montanaro p40 remuneration total vs p39 table.
- Ask: a finished answer did not appear until a manual refresh (fixed,
  09af3e1). The verifier read "9 240" as two numbers and withheld a correct
  answer (fixed, 15983f0).
- Text-layer table headers (same day, later): column labels printed above a
  table (a year band over sub-columns, "Notes 2023/24 2022/23", "£'000
  £'000", a lone "Note" line) are moved into the table and name the columns
  under them; a band names every sub-column it is centred over; two dates in
  one run of text ("31 March 2024 31 March 2023") are two columns; later
  pieces of a statement split at sub-headings inherit the header (until a
  heading). Labels outside the table's columns, or naming only a few of
  them, are not used. "£’000" with a curly apostrophe is now a unit. Over
  the 4 unseen PDFs: tables with missing headers 236 -> 157 (HSE 48 -> 30),
  duplicate names 68 -> 68, PASS/FAIL unchanged.
- Rebuilt the 4 tickets on bb698ac (batch 20261219T132712Z-665e33, all
  GREEN). Issues: HSE 54 -> 34 ambiguous; Montanaro ambiguous 43 -> 27,
  arithmetic 2 -> 4 (the same p15 subtotal false alarm, now also on the 2023
  columns, which have their own names); UKSA ambiguous 91 -> 65, conflicts
  1 -> 3 (new: p161 'Low value and short term leases' in the expense table
  104/288 vs the cash-flow table 199/377, an expense against cash paid,
  debatable); Ofgem 0 (OCR route). Ask "total HSE staff in post at 31 March
  2024" now answers 2 922 (was 2,871), via RAG: the database route needs the
  row label "Total staff" as a phrase in the question.
- Group subtotals (65ea131): a row equal, in every column, to the sum of the
  two or more value rows since the previous such row (dash = 0, rounding
  0.05 per row) is an unlabelled group subtotal ('Technology' over its
  sub-sectors) and counts once when a percentage column is checked against
  100. Montanaro rebuilt alone (batch 20261219T135309Z-1334ff): arithmetic
  4 -> 0, ambiguous 27.

## 19 Dec evening: frozen-code test on 4 new reports (batch 20261219T141658Z-b2e3f1)

Code frozen at 30aeeed; the reports had never been opened (GIAA ARA, The
National Archives ARA, Bankers Investment Trust AR 2024, DfT ARA, all
2023-24/2024, public). One agent per report judged every flag against the
rendered page (scratchpad review2_*.md).
- Flags (conflict, arithmetic, missing, broken reference): 67 raised, 1 real
  (a £1k rounding total the DfT page warns about). DfT 57 (11 conflicts all
  two companies' tables under one note heading; 39 sums on tables cut at
  wrapped labels / label-only rows; 4 'Total revenue' under balance lines;
  2 blank cells that are really blank). GIAA 10 broken references, all its
  own table captions merged into the chunk before them.
- Coverage: GIAA, TNA and Bankers went the controller route because one
  cover/divider page had no text layer; on that route text pages get no
  tables, so 0 totals were checked in their accounts. Their low counts mean
  "not checked", and nothing says so.
- Missed real errors found by hand: Bankers cash flow closing cash 51,983 vs
  balance sheet 66,689; NAV total return 21.1% vs about 17.5% from its parts;
  TNA revaluation signs reversed (p119), variance split swapped (p109 vs
  p47), IT asset opening balance vs cost/amortisation (p139); GIAA narrative
  figures vs statements (582 vs 579, wrong year dates); DfT a sign error on
  p298. Most need cross-statement or narrative-vs-table checks.
- Honest result: on unseen documents precision is very low and recall is low.
  General causes, in order: route chosen for the whole PDF by one page; no
  coverage report; tables cut at wrapped labels/label-only rows; scope of a
  table not taken from its caption (entity); caption detection only at the
  start of a chunk; no cross-statement checks.
- Rerun after 1a1387e (text pages of OCR-routed PDFs get the text-layer
  reader) and d4ee13b ("not checked" notice), batch 20261219T152719Z-e3004f:
  tables are now read in GIAA/TNA/Bankers (0-6 -> 51-112). Flags judged on the
  page (scratchpad review3_rerun.md): 13 new problem flags, 0 real (sums: 4
  misread - footnote markers glued to numbers, a wrapped label splitting a
  table; 2 a percentage row treated as a sum; 5 broken references whose
  caption is not linked to its table; 2 blank cells reported as unread).
  "Not checked" notices: 3 of 8 fair (contents and prose pages trigger it).
  None of the real errors found by hand was caught: they need cross-statement
  and narrative-vs-table checks. Over both runs: 1 real flag (a rounding
  total) out of about 70.
- Fixes 908c54a (footnote markers, percentage totals) and f968518 (inline
  captions, blank cells, "not checked" only for lost tables). Rerun stopped by
  the user after 2 of 4 reports (laptop load): Bankers 2 false sums + 1 unfair
  notice -> only its 39 header notices; DfT missing 6 -> 1 (conflict 11 and
  arithmetic 44 unchanged). GIAA and TNA not rerun; GIAA's previous frozen run
  was restored after the interrupted extraction (partial run kept in
  work/superseded_runs/4f427d5368dd5100-partial-interrupted).

## 23 Dec: table reader comparison (no code changed)

32 random pages, 208 hand-keyed cells: the current text-layer table reader gets value, row and column
right for 30%; the layout model plus existing rules or table models get 49-53%. No option is good
enough as it is. Standard Docling, added later the same day, gets 92% at 0.3-0.6 s a page.
Causes, method and limits: `docs/9_table_reader_comparison.md`.

## 23 Dec: Docling reads the tables on text pages (branch `docling-tables`)

Built (dbf5242, 4bb1346, ab581af, d24acc4): sideways pages upright; Docling worker in its own venv; number check;
old reader as fallback. Suite: 1,152 passed, 1 skipped. 208-cell key: 93% through our code (old reader 30%).
Fresh run of 3 reports: unknown headers 30-64% -> 0.5-4%. Details: `docs/9_table_reader_comparison.md`.
Open: merged rows on dense tables (Montanaro p15); sum check over withheld cells and over continued tables;
"note not found" false warnings; storage checks are the slowest step (DfT 936 s); about 15 s Docling start per PDF.
Next: user checks the key; proof on 4 unopened reports (plan task 6).

### Fixes 1 to 3 (1f886c2, 792a135, b1f89fe)
Merged rows, false sum warnings, false note warnings: done, rerun fresh, results in `docs/9_table_reader_comparison.md`.
Next: wrong year on repeated column names (most serious), then statistics after load (slow check); then the user's
check of the key and 4 unopened reports.

### Year headings, slow check, heading check (d20c7b2, 8a29871, 36f7a8a and the two commits after it)
63 tables with a missing or wrong year fixed, none made worse; key 195 of 208 (94%). Check after saving: DfT 985 s
to 569 s and its second half fixed since; Montanaro 103 s to 7 s. New check of column names against the page: warns only,
21 of 33 known wrong tables. Docling's cell matching off: tested and rejected (64%). Details: `docs/11_table_issue_counts.md`.
Next: test on unopened real reports with real questions (the user approves the list); user checks 20-30 key rows; then
correct only the heading mistakes that show up there.

### Unseen test (c8491c5, no code change)
Four new reports, 202 random values: new reader 165 (82%) fully right, old 29 (14%). Biggest cause: a title row makes our code
drop the headings under it (21 values). Units in dollars and group names are weak. Details: `docs/12_unseen_test.md`.
Next: user decides on the title-row fix; questions-and-answers test; a scanned report; 2 reports kept unopened.

### Title-row fix and a warning for repeated headings
Headings under a title bar are kept (native-text/7); 21 of 21 such misses fixed, nothing changed in the 8 older reports.
Tables that print their headings again lower down (often last year's half) are now warned: 17 tables in 12 reports.
Not done: splitting those tables. Details: `docs/12_unseen_test.md`.

### Questions test (f24d622, no code change)
18 of 27 right (67%), 8 without an answer, 1 other figure, 4 of 4 "not in the report" right. 6 good first answers were lost to our own check.
Anna Maria did not load (encrypted PDF). NHS: 120 false contradictions (Group against Trust). No answer came from the database.
Table score corrected: unseen 71% (not 82%), after the fix 81% (not 92%): row names in a second column are lost. `docs/12_unseen_test.md`.

### Three fixes for the lost answers (defadab, efe2a26, b207e38; return point: tag `before-answer-fixes`)
Year in the row name; row names beside a group name; headings printed again start a second table. native-text/9, all tests pass.
Table key (used to find the bugs, so not an unseen score): 183/202 (was 164); older key unchanged 191/208; no table made worse.
Same questions again: 17 of 27 right (was 18). The three causes are gone, but an older rule of the checker now costs 5 answers:
"£3,922,000" is refused for a cell that says 3,922 under £'000. Details: `docs/12_unseen_test.md`. Next: user decides on that rule.

### Unit rule in the checker, encrypted PDFs (24 December)
- `edff655` `verify.py`: a claim may state the checked cell times its printed unit (3,922 under £'000 = £3,922,000). Column's unit
  first, else the table's when no column prints one; not for "per", "number", "%" rows; no unit printed = not scaled. 18 test cases.
- `40cb001` `cryptography` added to `work/.venv` (`requirements-extract.txt`), so `controller.py` can count the pages of an encrypted PDF
  that opens without a password. The check that both readers agree on the page count stays.
- Full tests: 1,231 passed, 1 skipped; 2 failed when the machine was overloaded (Docling timed out in one); both files pass on their own.
- Results: 13 of 13 on two reports asked for the first time, 22 of 27 on the four earlier ones (was 17). See `docs/12_unseen_test.md`.
- Next: why no answer comes from the database.

### Units, second half (24 December): `ac113fe` reading, `fdbe1a0` checker, native-text/10
A unit on its own line above a table is read; the cell's digits in another size or currency are refused; a missing unit is added.
Full tests pass (5 errors in `test_receipts` came from my runner giving two groups the same test database; 10 of 10 alone).
22 of 27 and 13 of 13, no unit missing. Database-first: cause traced, see `docs/12_unseen_test.md`; user decides on the design.

### Database step (24 December)
The model names the stored cell, Python copies the number, RAG must give the same number (`facts.py`, `answering.py`). 23 of 46 answers from the
database (was 0), all right; no answer became worse; the score is the same (22 of 27, 13 of 13). `--database-step exact` gives the old
behaviour. Also: a year before a full stop is no longer read as an amount. Full tests: 1,282 passed, 1 skipped, 1 failed
(`test_rebuild_reuses_...`: comes and goes, see `docs/12_unseen_test.md`, older cause). Next: the two unopened reports, user decides.

### Twelve fixes after the user's own test (24 December)
The user asked 12 questions on two reports nobody had opened (Materion, North Lanarkshire): 9 right. Every miss was traced, then fixed with a
general rule, one commit per fix: `27cfdc9` rows found by their own name; `551f2a8` other names for the item from the first model call;
`b5b77ff`, `b406efb` table reading (blanked row, last year's number joined to the row name); `c4825a4` the organisation's figure before the
group's; `8d60a7e` false conflicts; `c108eea` false "does not add up" warnings; `69a2a14` slow document check; `73eced6` direct answers as
sentences with their currency sign; `b1ff49b` Read charts on the Ask page; `2eee117` report names, honest text for an unconfirmed answer;
`657fea3` a Gemini limit per minute was taken for a used-up day (found on the way). Results: `docs/12_unseen_test.md`.
Corrections to my own fixes, found by comparing stored tables: `c57977e` (26 Materion tables marked as group because of a footnote), `1526ef7`
("4 Apartment" split, "£000" stored as a balance), `8434446` (`1526ef7` crashed on a column without a heading: the council report was stored
without any table and nothing said so; it warns now), `92dd840` ("£000" keeps its text).
Full tests on `92dd840`: 1,301 passed, 1 skipped, 1 failed (`test_rebuild_reuses_...`, the known one; alone it failed 2 of 3 times).
Then `69e0af7` (two questions in the same second no longer crash) and `743c43b` (a crashed table reader is tried once more). `ba38ec5` (8 rows
by the other names) made two right answers wrong and was undone (`84919db`). Full tests on `84919db`: 1,303 passed, 1 skipped, 0 failed.
Then `a855b7c`: a second look with 8 rows only when there is no answer. Full tests: 1,307 passed, 1 skipped, 0 failed.
Open, user decides: see "Open" at the end of `docs/12_unseen_test.md`.

### Fresh unseen test and the strict database check (25-26 December)
New empty setup: database `tickets_fresh2`, files `work/fresh_2026-12-25/`, app port 8506. The user asked 12 questions on the Horniman annual
report (63 pages, not opened before): 12 of 12 main numbers right, one of them labelled "Partly answered". Only 4 of 9 table questions came from the database.
`85d9419`: a clean RAG answer whose first number is the cell's is enough; RAG's text is kept under the answer. Effect is small: 1 of 55 saved
rejections moves. Full tests: 1,310 passed, 1 skipped, 0 failed. Details: end of `docs/12_unseen_test.md`.

### Inside the PDF page (31 December)
View-only app page for any stored report (dropdown as on Ask): PDF page with the chunk boxes, what was extracted, the chunks, and the embedding of the picked chunk with its
5 closest chunks. Reads only what is stored (`backend.py page` and `vector`). A table row has no box of its own: its whole table is boxed.

### Page 17, a time line stored with its meaning (31 December)
Three general fixes, one commit each, on `page-17-meaning` (on top of `a1b1d01` of `page-183-meaning`): a month without an event stays in the time line;
the signs (icons) beside the events take their meaning from the key the document prints, on whatever page (`extraction/signs.py`, runs once all pages are read);
each month is one chunk with its year, its events and what their signs mean, plus one chunk per sign with all its events.
Finance: 34 of 34 signs right by eye. Over all 254 pages only page 17 changed (12 chunks more).
The extraction code changed, so finance shows this only after a new reading. The stored data is NOT rebuilt yet: the user decides.
Open: the same signs on pages 22, 36 and 48 are not linked; the reader looks for signs only on time lines.
### Page 18, stored with its meaning (31 December)
Five general fixes, one commit each: a row of big values is stored with its section, explanation, text beside it and source; loose words of a figure
are dropped when every value has its name; blocks of only periods or values name their figure; a clearly larger heading on the same page is kept above;
an icon takes the heading beside it (`frozen-run/7`). Compared over all 254 pages: 138 chunks changed, 1 dropped, 3,404 facts the same.
Search by meaning only: "Which KPIs measure SO1 Growth, and their values?" finds the values at 24 and 15 (was 1,153 and 725).
Sixth fix, after reading every piece alone as for page 183: the explanation, name and source of a figure say which figure they belong to.
The stored data is NOT rebuilt yet: the user decides. Open: page 21 has no explanation (its text is inside a picture region), page 23 has a
section named only "KPI:" and two results without a source; page 20 icon section.

### Page 22, sentences and icons (31 December)
Branch `page-22-meaning`, on top of `page-183-meaning`. Two general fixes: a sentence cut by a column break before a name or a number is joined again
(an open bracket, a comma, or a last word such as "the" or "of" says it goes on); an icon is stored in the section of the heading beside it, and a photo
beside another column no longer counts as an icon. Compared over five reports: 104 pieces joined into the one before, no word lost, no table text changed.
The titles of continued tables come from `page-200-meaning`. The icons in table rows (19, 21, 22, 24, 25; ten rows) are read by `extraction/signs.py` from the key on page 16 and stand in the row and the whole table;
a table whose row names are not all found gets none, with a flag. Tables write out their short names (FRS on 21 and 22; 491 finance pieces changed, only added to).
The icons show only after `signs.py` has run on the reading (about 1.5 minutes for tables). Open: the icons beside paragraphs on page 36.
The stored data is NOT rebuilt.

### Page 49, stored with its meaning (31 December)
Commits on `page-49-meaning` (from `a1b1d01`), general rules only. A number in brackets in a figure gets the period the figure gives it (pages 49, 50);
printed figure values with a sure name (pages 7, 49, 50, 99-102) carry no "approximate" flag or warning; rows with the same words cut into other columns are no difference between readings; the picture copy
of a figure read elsewhere keeps only the words that reading lacks; a table or figure carries the sentence that says what it is for; exact lookup ignores the
note column, and the second column names a row where the first repeats. Compared over all 254 pages: 182 chunks changed, no cell, row label or quality mark
changed. 909 exact questions: 139 answered (was 131), none changed. Not done on purpose: exact cells for the figure's rounded amounts, because page 144 has the
same amounts in £m and the two would look like a conflict. The stored data is NOT rebuilt yet: the user decides.

### Page 76, stored with its meaning (31 December)
Branch `page-76-meaning`, on top of `page-183-meaning` (which gives drawings their title and section). Four general fixes: the words of a diagram are
read box by box when the usual order tears a box apart (`frozen-run/9`); boxes and titled areas are said in the order of the page; a figure without a
caption beside it gives the title it prints itself, so a question naming "Figure 12" also gets its links; short names in a diagram are spelled out.
Compared over all 254 pages: 21 entries changed, none dropped, no number lost. Full tests: 1,943 passed, 16 skipped.
Search with reranker, in memory: "What does Figure 12 show?" and "levels of the hierarchy" now bring the links. Worse: "What does the Audit and Risk
Committee connect to?" now brings page 65 and not page 76; with "in the risk management framework" added, page 76 is first.
The stored data is NOT rebuilt.

### Page 56, text printed on a picture (31 December, branch `page56-picture-text`)
A page that is one picture with a large title opens a part of the report (pages 12, 46, 56, 142, 218, 238). The title is now a heading, text printed
level under it is stored as paragraphs with their own sub-heading, and every later page carries the part's name until the next part opens (`frozen-run/8`).
A picture that was checked no longer says "not yet read" in its details. Slanted lines (photographed page, 238) stay with the picture.
Compared over all 254 pages: the content changed on those six pages only; 3,118 other entries gained the name of their part, none lost a section.
Search trial without reranker, 42 expected items: in the top 10 38 (was 36), in the top 30 39 (was 40; the whole-table entry of page 144 for Q4).
"Which report includes the auditor's opinion?" 3 (was 24). The stored data is NOT rebuilt yet: one rebuild after the other page branches are in.
Not done: what a photo shows is not described; the entry says so.
Page 55 (coloured shapes, no words): such a page (also 11, 217, 253) now names its colours, says no key gives them a meaning, and no longer takes the
section printed before it; it keeps the name of its part. A photo gets no colours: its large even areas cover less than 90% of the page.
Prakash's "56: only colours" fits PDF page 55, not 56; to be confirmed.

### All page fixes merged (31 December)
`docling-tables` now holds the branches of pages 17, 22, 49, 51, 56, 76, 183 and 200-201 (page 18 was there already); `frozen-run/10`. Settled by hand: one function
for short names (page 51's, plus names like HB(RC) from page 76); a bracket in a figure is dated (page 49), page 183's general note stays only where no date is found;
"approximate" goes only when value and name are sure; an introducing sentence is stored once.
Compared over all 254 pages with the version before: 3,247 -> 3,145 chunks (paragraphs joined), no table cell or row name changed, no number lost.
Search, 38 questions, approximation with reranker: entry first 24 -> 26; top 8 33 -> 32. Worse: the Outturn total of page 109, 2 -> 5. Weak before and after: energy use (33 -> 32).
"Which key events related to stability?" has no entry until the signs of page 17 are read.
Tests: 2,023 passed in the copy; the files that need the main folder's tools run again there: 144 + 291 + 34 (UI) passed.
NOT done: the new reading of finance.eml (page 17 signs and August, signs in table rows), the reload, Q1-Q9 on the new text.

### Contradictions highlighted on the PDF page (31 December, branch contradictions-on-page)
"Inside the PDF" marks in yellow the numbers of the report that contradict each other, with one sentence each and the list of pages. Only what the
report says against itself, every number read again as stored; extraction errors, doubtful findings and missing references are not marked.
Checks: a Total column is compared with the columns it covers; a sum per kind of row with its rows; a note heading that starts with an abbreviation
is found (13 false "Note 15" findings gone); a total that is off counts as a misprint only when another column adds up or one digit differs.
Finance, all five checked by eye: 18 (0.4% / 0.2%), 109 (Capital 29,296,261 / 29,296,161), 115 (1,852,317 / 1,852,117), 183 (10,544 / 10,554),
233 (2024-25 totals leave out 13.6). The four other loaded reports: the two new checks raise nothing.
Merged into `docling-tables`; both stored finance copies were checked again (`scripts/validate_document.py --reread`): the five pages show in the app.
Exact places need the frozen OCR lines; a report read from its own text layer gets the box of the block or table.

### A question that names a page gets that page's text (31 December)
Q8 ("the email on the final page") abstained after the reload. The address was stored right on page 254 but never sent to the model: search ranks by words
and nothing told it which page is the final one. It had passed narrowly before; the new section line ("Trust Statement > ...") tipped it out.
Now "the first / last / final page", "page 183", "pages 4-6" and "printed page 253" add the stored text of those pages, first in the evidence
(`answering.named_pages`, recorded as `named_pages_added`). A page number is the physical one unless the question says "printed page". More than 10 pages
named: none are added. A question that names no page is unchanged.
Not done: the ticket's own emails still take places in the search result before they are dropped.

### A page number nobody printed is no longer called printed (31 December)
Q8 said "physical page 254, printed page 253", but the back page prints no number: extraction had worked 253 out from page 253 before it, and that was lost
on the way to the answer. Such a number (no number found, numbered pages on one side only) is no longer given to the model, confirmed in a claim or listed in
the sources. Finance: pages 2, 3 and 254. Pages 5, 8, 112 and 113 keep theirs: they do print it, white on red, where OCR missed it.
A question can still ask for "printed page 253" and gets page 254. Nothing is reloaded: the source of the number was stored already.

### Gemini Helium can be picked (1 January)
Under Advanced (profile `live_helium`): Helium first, Flash-Lite if it fails. Nothing else uses it and the default stays Flash 3.6.
Two tiny test calls answered right, in 31 and 35 seconds. 20 free calls a day. Three finance questions were answered with the right main figures, in about 8 minutes. Not tried on pictures, so chart reading goes to Flash-Lite.

### Quiet failures made visible (2 January)
Same rules for every model. An answer with a number in no cited source, or a sum Python disagrees with, is now "partly" (the model chooses the order of a
difference, so there only the size counts). The size limit counts the whole prompt, also a correction's note, and "reduced evidence" survives a correction and
shows on the card. A rule only the model says it followed is named. `gemini_tiebreaker` is obeyed: with it off no image of an identifier is sent, so two readings that
differ stay open. An Ask that ends without a result is an error. The model's settings are part of the key of a stored reply: the first repeat of an old question
sends new calls; `--replay-only` still finds the old ones.
Tests: 2,259 passed. 26 saved asks replayed without sending: 23 keep their status; 3 are not found, before these changes either.
NOT done: a right number with a wrong meaning in a sentence; a page that search never sent; anything for the offline model.

Live test after these fixes (2 January, Flash-Lite, every call fresh): Q1-Q9 word for word as in the three rounds of 1 January, 8 answered, Q5 still wrongly
"partly". Q10 "partly", the main figures are right and UKAR's income is named as UKAR's. The test showed one false alarm: "(£877.6m)" was not read as a minus, because the unit stands
inside the bracket; fixed in the sign check only.

### One claim with two years of the same row (2 January)
Q5 was "partly" although right: its claim gives 28,873 and 30,169, the quote holds only the first. `cells_prove` can confirm the second from the stored row, but
stopped at harmless words. Now "exact", two or more words that repeat a heading over the table, and words after the last number that are in its own column name
count as explained. Swapped years, another column or row, "not restated", another month, unit or sign are still refused.
Rechecked on the 78 stored answers of the finance report: only Q5 changes (its 3 wordings), to "answered". Tests: 2,201 passed.
Still refused on purpose: a claim that mixes two rows (Q10: 1,424 and 1,279) or gives a sum that is not printed.

### Offline connection and settings per model (2 January)
Built in code and tried only against a small stand-in server on this PC. Nothing was sent to Prakash's server, nothing installed or downloaded.
Offline is a mode of its own (profile `offline`, "Offline (our own server)" under Advanced, `--provider offline`), through the same pipeline and the same checks as Gemini.
- All settings stand per model in `config/llm.json`: address, name of the key's variable, context, prompt size, output size, pieces of evidence, questions per call,
  time limit, tries, thinking. The ones of `offline-qwen3.8-27b` are first guesses, to be measured on the server.
- A profile marked `offline` refuses any API model, before anything is sent. Addresses: only this PC, a private address, or a name listed in `own_hosts`; https, or
  `private_network` when a VPN protects it. No proxy, no redirect, no Ollama cloud model. An API profile may still list the offline model as its second.
- General rules in place of "if Ollama": `questions_per_call` (several wrong answers are now corrected one by one, before they were not corrected at all), and no
  model is told that it is a fallback. Thinking text before a reply is removed, a reply that was cut off says so, a model the server does not have is named.
- Ask and the run page say which model answered.
To set it up: put the address and the server's own model name in `config/llm.json`, the key in `.env` as `OFFLINE_LLM_API_KEY`, run `scripts/db_migrate.py`
once (013 lets the record of calls accept the new kind), then measure. Until then the choice says that it is not set up.
The server must speak the common chat format (vLLM, llama.cpp, SGLang, LM Studio and Ollama do).
NOT done: any answer from Qwen3.8-27B; pictures and charts offline (not sent, said so); a switch from one mode to the other by itself.
Tests: 2,345 passed, 10 skipped. Gemini: the key of a stored reply is the same as before for every model in the config, and its prompts are built as before; no live Gemini call was made.

Live test on today's code (2 January, Flash-Lite, every call fresh: 15 calls, none failed; runs `20270102T070322Z-566d2f` and ask `20270102T070732Z-d7839e`):
Q1-Q9 all "answered" with the right figures, Q5 no longer "partly". Prompts to Gemini are the same as before the offline change. Two faults:
- Q6 writes pounds before figures that are in thousands ("£7,410 non-voted"); only the line at the end says £000's. Not flagged.
- Q10 ("partly") says the obligations add £54m of benefits paid; it must be taken off (1,093 + 51 - 29 - 124 - 9 - 54 = 928). The sentence is in no claim, so no check saw it.

### Units rule built, and a locked test of 20 new questions (2 January)
Rules and edge cases: `docs/13_units_and_signs.md`. Built: rule 1 (an amount of a cited row gets its size in the sentence). On 85 saved answers it changes the 5 replies
with the fault and no status. Rule 2 (added or taken off) is only written down. Tests: 2,345 passed, 10 skipped.
The test: sheet `Question_Sheet_2027-01-02.xlsx` in Downloads, answers read from page pictures, locked before the fix; results in `Question_Results_2027-01-02.xlsx`.
Finance, Flash-Lite, every call fresh (56 calls): 16 right, 3 partly, 1 wrong. No wrong unit in 10 and no wrong direction in 8, one run each: the model wrote the sizes itself,
so the new rule was not needed there.
- F1, our own fault: the database step delivers one cell for a question that asks for three; Gemini's own answer had all three (`same_main_number` in `facts.py` looks at the first number only).
- F12, wrong and shown as "answered": 5,000 and 6,510 (due after 1 year, p144) given as the total; right is 6,480 and 7,638 (p174, was sent). Two rows of p144 have the same name.
- F6, F9 right but "partly". F17 leaves out the two steps. F18 does not give the subtotals asked for.
Not run: part 2 of the sheet (46 older questions, six reports): they are not loaded, 551 pages, an estimated 4 to 5 hours on the graphics card.

### The database step no longer shortens a full answer (2 January)
Correction to F1 above: the full answer was not lost, the app showed it below as "More detail"; the headline answer had one figure of three.
Fix (`facts.py`): a cell replaces the full answer only when its sentence covers all the question names (`_asks_more`); a direct lookup also steps back when the
question names another row or column of the table (`_names_another`). 113 saved answers: F1 was the only one cut. F1 live: all three figures, "answered".
Tests: full suite passed except one new test with a wrong example in it; example corrected, `test_facts.py` passes, code unchanged since.
Q10 to Q15 asked live (Flash-Lite): Q12 "answered", the others "partly". Raw answers: `Q10_to_Q15_raw_answers_2027-01-02.md` in Downloads.
Not scored, nothing fixed: the user reads them first.

### Q10 to Q15 checked against page pictures (2 January, nothing fixed)
List: `Q10_to_Q15_check_against_PDF_2027-01-02.md` in Downloads. Copied figures are right except one (Q11: 61 for 55). The mistakes are in what a figure is called, whose it
is, its unit, direction or date: Q11 liabilities called maximum exposure; Q12 whole Group's net position given for the EU settlement and shown as "answered"; Q13 Pool Re's
derivatives counted as the Bank of England's; Q14 no "million" (the cited tables print no unit) and "increased" for a fall; Q15 date of the second tranche given to the first.
The passage that settles it was not sent to the model in Q13 (p178, Pool Re) and Q15 (p134, 6 March); in Q11 and Q12 it was.

### Flash 3.6 on Q10 to Q15 (2 January, no code changed)
Comparison: `Flash36_vs_FlashLite_2027-01-02.md`, raw answers: `Q11_to_Q15_raw_answers_Flash36_2027-01-02.md`, both in Downloads. Flash-Lite split the questions, 3.6 answered.
The mistakes of Q11, Q12, Q13 and Q15 are gone; Q14 still has no unit and is now "answered". New: Q12 places pension payables within one year, Q15 leaves out 1,734.
Right answers of Q11 to Q13 stay "partly" for form: "2024-25" against the column "March 2025"; Article numbers "142" and "147" taken for figures; table values without a column name.
Q10: no answer. Of 23 tries on 3.6, 7 gave a reply: 13 errors (503 overload, and 504 at our limit of 120 s per call), 3 refused because the free calls were used up.
With 300 s (test script only) four of four questions got a reply before that; one took 140 s. Free calls of 3.6 are back on 3 January, 13:30.

### Fixes after the checks of Q10 to Q15, and Q1 to Q15 on three models (2 January)
Comparison: `Q1_to_Q15_three_models_checked_2027-01-02.md`, raw answers: `Q10_to_Q15_raw_answers_three_models_2027-01-02.md`, both in Downloads. Rules: `13_units_and_signs.md`.
Built: wrong direction and wrong year are caught and said first (`wording.py`); missing units come from the same rows of another table; restatement rows and a part printed in another
size are found by the document check; the page text beside tables goes to the model; 300 s per call. Right answers are no longer refused for: both years in one claim, joined quotes,
brackets the source prints, "Article 147", tables continued from the page before, sums shown in the text.
3.8-flash and Helium: Q1 and Q10 to Q15 right. Q2 to Q9 not run there: Google's 20 free calls a day were used up (its 503 errors count), back 3 January 13:30.
Flash-Lite: Q1 to Q5, Q7 to Q9 right, Q6 with one wrong side number (marked "partly"); Q11 and Q12 wrong in meaning, Q10, Q13, Q14, Q15 partly.
Our own slip: the added page text made Flash-Lite give up on Q1, twice, with the same request. First taken for chance, wrongly. Now a question without an answer is asked once more without that text.
Open, no safe general check found: liabilities called exposure (Q11, no warning shown), the whole Group's figure for a part (Q12), one body's figures counted as another's (Q13), a part left out
of an answer still marked "answered" (Q15). The stronger models did not make these mistakes.
Tests: full suite 2,423 passed, 10 skipped. Replay of 139 saved answers before the last two small fixes: no accepted claim lost, 77 more accepted.
