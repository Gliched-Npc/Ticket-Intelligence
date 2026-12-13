# Limitations

Each item below states what the records show.

## Reading the document

1. **Charts and infographics are not interpreted by default.** Only their
   printed text is read, as OCR words in no guaranteed order. Chart
   reading with a Gemini vision model is optional (`--read-charts` or the
   dashboard switch, at most 5 calls per ticket). Since 13 Dec it reads a
   chart in a question's top 3 evidence, or one the question names
   ("Figure 2"). The submitted answers did not use it. In one later trial
   run on the real ticket it read the page-7 graphic (Q2) and Figure 2
   (Q5). Readings are labelled approximate. A graphic whose label and
   values were extracted as plain text, not as a chart region (page 18,
   GDP per capita 0.4%), is never sent for reading. Similarly, digital
   text-layer PDFs (`NativeTextAdapter`) extract selectable text only, so
   embedded images/diagrams inside them (e.g. the `"A practical RAG
   system"` diagram on ticket `7c55bf4e…`) produce no `chart` chunks and
   are not sent to Gemini Vision.
2. **Table quality labels.** The build records 37 of 153 tables as `failed`
   and 37 as `unresolved` (the others: agreed 26, stage1_only 33,
   stage1_selected 3, stage2_selected 17). Numbers from `failed` or
   `unresolved` tables are marked low-confidence in the answers; the values
   the author checked were correct. Percentage columns used to be included
   in the row-sum check (Task 5d). That is now fixed (`tests/test_table_arithmetic.py`).
   Re-checking this run's tables offline changed none of their results: the
   remaining failures here are mostly single-digit differences between a
   printed total and its rows, which is what the check is for.
3. **Table header hierarchy is partial.** The build records
   `headers_complete` true for the shown reading of 140 of 153 tables.
   Stage 2 reads nested headers ("Outturn" over Voted / Non-Voted / Total).
   Stage 1 places header words by position only, so since 13 Dec a table
   with spanning or repeated header labels is sent to stage 2 (11 more of
   the 153 tables would have been). The frozen run was not re-extracted.
   Text-layer PDFs have no stage 2.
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
9. **Python detects only some conflicts the model does not report.** Since
   13 Dec, a flag is raised when two prose items give the same measure
   (the same lead words) with different numbers. It does not catch Q2's
   case: the infographic shows GDP per capita growth 0.4%, the paragraph
   0.2%. On page 18 the infographic's label and numbers were extracted into
   separate chunks, so nothing links "0.4%" to the measure. The answer
   gives 0.2% without a flag.
10. **Calculation asks answered only by a Python-checked calculation count as
    partly.** Q4 is correct but shows "partly" for this reason.
11. **Retrieval misses.** In the submitted run: Q3's footnote 72 (page 143)
    and Q7's audit opinion (page 126) were not retrieved. Since 13 Dec each
    ask of a multi-part question is searched too, and a retrieved table
    brings its marked footnotes. Rebuilding the evidence without model
    calls, 10 of 14 gold items reach the model instead of 8; footnote 72
    now does. Q7's opinion still does not: its chunk is a fragment ("give a
    true and fair view …") split from "In my opinion, the financial
    statements:". The model sees only the top-ranked chunks per question.
12. **Quoted messages carried the container message's date (fixed in code
    after this run).** In the submitted answers, Q1's source line for the
    quoted 1 Dec message shows the 3 Dec date of the message that contains
    it. Only the display was wrong; the answer check used the right message.
    The pack now takes the citation's own message
    (`pack.cited_message`, tested). The submitted answers were not
    regenerated.
13. **A constraint ask needs no quote-backed claim.** When call 1 marks part
    of a question as a constraint, Python accepts that ask as supported with
    no claim (`tests/test_answering.py`,
    `test_b5_constraint_asks_need_no_claim_and_python_checks_the_unit`).
    Only a unit constraint and a sign constraint are checked by Python; any
    other constraint gets the note "constraint: not checked by Python
    (followed as the model states)". Numbers the answer writes to meet such
    a constraint are not tied to any claim: they get only the answer-level
    check that each number appears in a cited source. Example: Q2's ask
    "Distinguish the figures from GDP per capita growth" has no claim, and
    the sentence that meets it (GDP per capita growth 0.2% in 2024-25, after
    falling by 0.9% in 2023-24) is not backed by a quote.

## Models and providers

14. **The local fallback model is for small tickets only.**
    `qwen2.5:7b-instruct-q4_K_M` has a 5,500-token prompt budget and cannot
    take the real ticket's prompt (call 2 for the final run was 71,630
    tokens).
15. **Free-tier Gemini is unreliable and small.** 9 of 26 live calls failed
    with HTTP 503. Daily caps in `config/llm.json`: Flash 15 (free-tier limit
    20), Flash-Lite 400 (limit 500). The final answers are a replay of 3
    recorded live calls.
16. **Ask re-runs the full answering call** and may fall back to another
    model.

## Input and operation

17. **Upload size.** The dashboard caps uploads at 60 MB. It has been tested
    only up to the real email (50,091,840 bytes, a 254-page PDF). Extraction
    time grows with page count.
18. **Only PDF attachments are supported.** Word and Excel attachments are
    not supported, and no end-to-end run has been made with a Word
    attachment.
19. **The dashboard is for localhost only.** It shows only an error unless
    it is bound to the loopback address and the right token is given. It has
    not been hardened for exposure beyond the local machine.
20. **AMBER is read with flags, not reviewed.** There is no human approve
    or reject. An AMBER ("not sure") attachment is used in answers, and each
    answer that cites it carries its codes. The reader has to judge whether
    to trust it.
21. **ClamAV is reported by database version** (28207 / 28208), not by
    signature count.
22. **The `extraction/` copy of the extraction code still uses `dict.get`.**
    The project's no-`dict.get` test covers `ticketgate/`, `scripts/`,
    `tests/` and `db/` only.
23. **No Qwen3-Embedding comparison** was done against bge-m3.
24. **Re-uploading the same email creates a new ticket.** To reuse a ticket
    the id must be passed explicitly (`--reuse --ticket <id>`).
25. **The replay needs the database.** `--replay-only` works only with the
    database that holds the call record, and with the original email. Neither
    is in this pack.

## Testing

26. **Mutation check** (`scripts/mutation_check.py`): full suite 5e, 72 of
    72 mutations killed, 0 survivors, 165 baseline tests green before and
    after; log in mutation_run.md.
    Another process touched the shared test database for a short window
    during this run; the log shows no database errors and every kill names
    its assertion test.

## Development method

27. During development the real ticket's answers were used to find defects.
    Each fix was first reproduced on synthetic data.
28. **Evidence of generalisation is still limited (updated 13 Dec).** By the
    12 Dec submission pack, the main database (`tg.llm_calls`) held 4 synthetic
    tickets answered by a live model (2 Flash-Lite: jailbreak and unseen
    ferry report; 2 Ollama `qwen2.5:7b`). On 13 Dec, 3 additional synthetic
    tickets were run live through the pipeline and dashboard (all `GREEN`,
    `readback_ok: true`): `Synthetic_Route_Review_WORD.eml` (`8530c289…`,
    `7 answered` on `gemini-3.8-flash`), an independent ChatGPT-generated
    case `fictional_llm_eval.eml` (`58157ecf…`, `10 answered` on
    `gemini-3.8-flash` — **9/10 matched** the independent reference, with Q7
    missing one layout detail outside `evidence_k=8`), and
    `RAG_Techniques_Two_Message_Conversation.eml` (`7c55bf4e…`, `1 answered`
    on `gemini-3.5-flash-lite`, plus 3 Ask follow-ups verifying single-question
    isolation, table lookup, and clean `abstain`). All 3 new cases used
    digital text-layer PDFs rather than scanned OCR.

## Found while building this pack

29. The dashboard end-to-end run (709 s) used live Gemini Flash-Lite
    (`timings.md`).
30. The recorded extraction wall clock is 3.696 h, including about 2.5 h of
    idle gaps (`timings.md`).
31. The submitted answers come from a ticket gated with signature database
    28207, not 28208 (`security_evidence.md`).
32. OCR model licences are not recorded in the repository's pins.
    PaddleOCR-VL is Apache-2.0 (checked on its model card, 12 Dec 2026); the
    other PaddleOCR models' licences are not verified (`ai_disclosure.md`).
33. `wmic` is not present on the build machine; `hardware_software.md` uses
    `Get-CimInstance` instead.
