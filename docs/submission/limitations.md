# Limitations

Each item below was checked against the records where possible. If a figure
could not be found in any record, it is marked **not verified** and the
recorded figure is given beside it.

## Reading the document

1. **Charts and infographics are not interpreted.** Only their printed text
   is read, as OCR words in no guaranteed order. An optional vision path
   exists (`--read-charts`, capped at 5 calls per ticket). It is off by
   default and has never been run on the real ticket. Q5 (Figure 2) is
   affected.
2. **Table quality labels.** The task brief says 137 of 153 tables carry a
   "failed" label because a "Change %" column trips the check: **not
   verified**. The build records 37 of 153 tables as `failed` and 37 as
   `unresolved` (the others: agreed 26, stage1_only 33, stage1_selected 3,
   stage2_selected 17). That a percentage column is wrongly included in the
   row-sum check is a known, unfixed defect (project notes, Task 5d).
   Numbers from `failed` or `unresolved` tables are marked low-confidence in
   the answers; the values the human checked were correct.
3. **Table header hierarchy is partial.** The brief says 84 of 153 tables
   are complete: **not verified**. The build records `headers_complete` true
   for the shown reading of 140 of 153 tables. That flag may not measure the
   same thing as "hierarchy complete".
4. **Frozen extraction, no deskew.** The OCR output is frozen and pinned by
   hash. It is not re-run or improved per ticket.
5. **Reading order on infographic pages is row-major.** Figure text is
   grouped by geometry and flagged approximate.
6. **Identifier second read uses a resample.** The second reader reads a crop
   of the frozen 150 DPI page image resampled to 200 DPI, not a fresh
   high-resolution render. On Q8 the two readers disagreed (`enguiries` /
   `enquiries`); both are shown and neither is chosen.
7. **The 866 auxiliary per-page files are only weakly pinned.** They are not
   listed in `FROZEN.json`. They are hashed into the build's binding and
   checked against the pinned run hashes, but not pinned by the frozen run
   itself.

## Answering and verification

8. **Verified is not the same as right.** The final answers are verified
   claims: each quote is verbatim in its cited source, and each number is in
   the quote or the cited table cell. This does not prove that the model
   chose the right evidence, or that it covered every ask.
9. **Python cannot detect a source conflict the model does not report.**
   Q2: the infographic shows GDP per capita growth 0.4%, the paragraph 0.2%;
   the answer gives 0.2% without a flag.
10. **Calculation asks answered only by a Python-checked calculation count as
    partly.** Q4 is correct but shows "partly" for this reason.
11. **Retrieval misses.** Q3: footnote 72 on page 143 was not retrieved (the
    table on the same page was). Q7: the audit opinion on page 126 was not
    retrieved. The model sees only the top-ranked chunks per question.
12. **Quoted messages carry the container message's date.** Q1's source line
    for the quoted 1 Dec message shows the 3 Dec date of the message that
    contains it.

## Models and providers

13. **The local fallback model is for small tickets only.**
    `qwen2.5:7b-instruct-q4_K_M` has a 5,500-token prompt budget and cannot
    take the real ticket's prompt (call 2 for the final run was 71,630
    tokens).
14. **Free-tier Gemini is unreliable and small.** 9 of 26 live calls failed
    with HTTP 503. Daily caps in `config/llm.json`: Flash 15 (free-tier limit
    20), Flash-Lite 400 (limit 500). The final answers are a replay of 3
    recorded live calls.
15. **Ask re-runs the full answering call** and may fall back to another
    model.

## Input and operation

16. **Upload size.** The dashboard caps uploads at 60 MB. It has been tested
    only up to the real email (50,091,840 bytes, a 254-page PDF). Extraction
    time grows with page count.
17. **Only PDF attachments are supported.** Word and Excel attachments are
    not read.
18. **AMBER review** needs review rights to be granted and has no real run.
19. **ClamAV is reported by database version** (28207 / 28208), not by
    signature count.
20. **The `extraction/` copy of the extraction code still uses `dict.get`.**
    The project's no-`dict.get` test covers `ticketgate/`, `scripts/`,
    `tests/` and `db/` only.
21. **No Qwen3-Embedding comparison** was done against bge-m3.
22. **Re-uploading the same email creates a new ticket.** To reuse a ticket
    the id must be passed explicitly (`--reuse --ticket <id>`).
23. **The replay needs the database.** `--replay-only` works only with the
    database that holds the call record, and with the original email. Neither
    is in this pack.

## Testing

24. **Mutation check** (`scripts/mutation_check.py`): last complete run 68
    of 70; the 2 survivors and 2 new mutations re-verified individually and
    killed. Full suite: 556 passed. These results were reported from console
    output; the script keeps no log file. For reference, the largest mutation
    set (`--suite 5e`) now defines 72 mutations, and pytest collects 567
    tests.

## Development method

25. During development the real ticket's answers were used to find defects.
    Each fix was first reproduced on synthetic data. Evidence that the system
    generalises comes from synthetic runs only.

## Found while building this pack

26. The dashboard end-to-end run (709 s) used live Gemini Flash-Lite, not the
    fake provider as the task brief said (`timings.md`).
27. The extraction times in the brief (1.44 h first run, about 21 min rerun)
    are not in any record. The recorded wall clock is 3.696 h, including
    about 2.5 h of idle gaps (`timings.md`).
28. The submitted answers come from a ticket gated with signature database
    28207, not 28208 (`security_evidence.md`).
29. OCR model licences (PaddleOCR family) are not recorded in the
    repository's pins (`ai_disclosure.md`).
30. `wmic` is not present on the build machine; `hardware_software.md` uses
    `Get-CimInstance` instead.
