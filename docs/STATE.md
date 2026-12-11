# Project state

Snapshot as of 2026-12-11. Deadline: Sat 12 Dec 2026.

The pipeline goal: an email (.eml) with attachments goes through intake,
malware scan, parse, page accounting, OCR, chunking, embedding, storage,
indexing, retrieval and cited answers. Done so far: everything up to and
including the gate (intake, scan, lanes, storage, release). Everything after
the gate is not started in this repository.

## Commits

| Commit | Content |
|---|---|
| `34ef6dc` | Docker stack (Postgres + pgvector, ClamAV), input verification, door scan, pdfid, password hardening |
| `8038cdd` | Task 3b: two-step PDF screen (pdfid + pypdf), `ticketgate` package, tests |
| `5a5e9a7` | Task 5a: generic intake, per-part scans, stored lanes, database, gate tests |
| uncommitted | Task 5a close: NEEDS_ATTENTION, duplicate expiry, trigger freeze (migration 004), append-only proof, mutation check, dict-get test, EICAR self-test |

## Rules in force

- Open source only. Local Postgres + pgvector and ClamAV in Docker, data in
  named volumes. Paid LLM APIs optional later.
- Fail closed: an unreachable scanner, a timeout or a size limit means "not
  admitted", never "clean".
- Everything pinned: image digests, Python packages with hashes.
- `test_email/` is read-only, never modified or committed. `.env` is never
  committed or printed.
- No answers hard-coded from the test email; the code must work on any email.
- No dict `get`; use `if key in dict` (enforced by `tests/test_no_dict_get.py`).
- The EICAR string is built in memory only, never written to disk.
- LF line endings (`.gitattributes`).

## What works and was verified by running it

Real test email (50,091,840 bytes, sha256 `a65dec29…a805`), run through
`scripts/verify_input.py --persist` into the main `tickets` database on
2026-12-11 (ticket `937fc87d-6b55-473a-88f6-6ea3fa40fb22`):

- Scanner session trusted: EICAR canary detected; loaded limits
  StreamMaxLength 200 MiB, MaxFileSize 200 MiB, MaxScanSize 500 MiB,
  AlertExceedsMax yes; ClamAV 1.4.7, signatures 28207 (10 Dec 2026).
- Whole email: CLEAN (about 101 s). Text body, HTML body and Financial.pdf: CLEAN.
- Financial.pdf: GREEN. pdfid ran; `/JS` 1 and `/AA` 5, all inside stream
  data; pypdf parsed 2,181 objects with no hits and no parser messages.
- The PDF read back through the database gate has sha256 `fe8901…5369`
  (36,598,469 bytes), the expected value. Another user is refused.
- The `.eml` hash is unchanged afterwards.
- Two quoted earlier messages were found in the body and recorded with
  their dates exactly as written.

Tests: 307 passed, 0 skipped, in each of 3 full runs (with `RUN_SLOW=1 CLAMD_TESTS=1`).
Mutation check: 24 of 24 rule breaks caught by a failing test.

## How the gate works

1. Scanner session: allowed host, deadline at most 1800 s, loaded settings
   checked, image digest read, EICAR canary over the same connection.
2. Whole-email scan. What happens next depends on its verdict:
   - CLEAN: the email is split and the ticket goes on.
   - INFECTED: the email is split and each part is sent to clamd, to find
     the infected part. If a part's own scan explains the detection, the
     ticket is GREEN and goes on. If not, the ticket is RED.
   - A failure that may be temporary is retried; after the limit the ticket
     is NEEDS_ATTENTION. Any other failure (a limit alert, an unrecognised
     reply) makes it RED. In these two cases the email is not split and no
     part is scanned.

   For any ticket that is RED or NEEDS_ATTENTION, whether split or not, no
   content stage runs (no PDF screen, no quoted-message finder) and nothing
   is released.
3. MIME split into every part at any depth; type from magic bytes; every
   part recovered from the stored bytes and its hash compared.
4. Each part scanned separately, with the same retries. Duplicates reuse a
   verdict only within the same session and signature version.
5. Only CLEAN parts are read, by the PDF screen and the quoted-message finder.
6. Lanes: GREEN, AMBER (needs a logged human approve or reject), RED
   (final), NEEDS_ATTENTION (never readable).
7. Later stages read part bytes only through `tg.fetch_released_source`
   (`ticketgate.store.fetch_released_part`): per-user access, ticket GREEN,
   part GREEN or APPROVED.

Database roles: `tg_owner` (owner, cannot log in), `tg_app` (SELECT and
INSERT), `tg_worker` (SELECT, no raw email bytes). Record tables are
append-only through ownership, privileges, `ENABLE ALWAYS` triggers and
event triggers that freeze schema `tg`. Known limit: a superuser can still
switch event triggers off; the app never connects as superuser.

## Known gaps and open decisions

- **Unexplained infected email:** the ticket is RED, no content stage runs
  and nothing is released, but the email has been split and each part sent
  to clamd (step 2 above). To stop before the split is a one-line change,
  but then one infected part would block the clean ones. Not decided.
- **Retries** happen within one run. There is no persistent queue that
  retries a NEEDS_ATTENTION item later.
- **Flaky test, found and fixed:** `test_amber_needs_logged_review` failed
  about 1 run in 5. Cause: the zip fixture stamped its entry with the current
  time (2-second resolution), and the test built the zip twice; when a
  2-second boundary fell between the two builds, the bytes differed in the
  timestamp only. The gate itself returned the stored bytes correctly.
  Fix: every fixture is now deterministic (fixed zip timestamp for the zip
  and Word fixtures, fixed MIME boundaries instead of random ones), checked
  by `tests/test_fixtures_deterministic.py`. After the fix the test passed
  40 of 40 runs alone.
- **Run records** of the real run show commit `5a5e9a7` marked dirty,
  because the close-out work is not committed.
- **Not started here:** page accounting, OCR, chunking, embedding, pgvector
  indexing, retrieval, cited answers. Extraction work exists outside the
  repository; see the next section.

## Extraction (outside the repo)

Task 6 (extraction) is built and tested on pages 85, 111, 112 and 113 in
`work/extract/`, which git ignores. The full run has not been launched.
When it runs, its progress file will be `work/extract_run/progress.txt`.
The launch command is in the Task 6 report.

Not tested: killing the run in the middle of a page, the chart crops, and
the retry after runaway output.

## Commands

```sh
docker compose up -d                                          # Postgres :5433, clamd :3310
.venv/Scripts/python -I scripts/db_migrate.py                 # migrate main database
.venv/Scripts/python -I scripts/verify_input.py --eml <file> --persist
.venv/Scripts/python -I scripts/verify_input.py --eicar-selftest
.venv/Scripts/python -m pytest                                # fast tests
RUN_SLOW=1 CLAMD_TESTS=1 .venv/Scripts/python -m pytest       # everything
.venv/Scripts/python -I scripts/mutation_check.py             # about 30 minutes
```

See `README.md` for setup, configuration and details.
