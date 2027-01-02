# ticket-intelligence

Ticket-gate pipeline: email intake → malware scan → parse → page accounting →
OCR → chunking → embedding → Postgres/pgvector → retrieval → cited answers.

## Email-to-answer pipeline

### What it is and why

An incoming email (`.eml`) arrives with attachments and a thread of
questions. This project turns it into answers you can check. The email goes
through security scanning, complete extraction of its attachments,
reconstruction of the document (pages, tables, charts), chunking, storage,
indexing and retrieval, and only then are answers written. Every answer
traces back to a page, a table cell or an email message. When something
cannot be checked, the system fails closed: it does not release the part,
it drops the claim, or the answer becomes "partly" or "abstain".

It was built as a technical assessment.

### The pipeline

1. **Gate**: ClamAV 1.4.7 (`clamav/clamav:1.4`, pinned by digest) scans the
   whole email, then every MIME part. PDFs are screened with pdfid and pypdf.
   Each part gets a lane: GREEN, AMBER, RED or NEEDS_ATTENTION.
2. **Extraction**: scanned pages go through per-page routing, layout and OCR
   (PaddleOCR / PaddleOCR-VL, in `work/extract/`, copied in `extraction/`).
   The run is frozen and pinned by hash.
3. **Document model and chunks**: blocks, tables (cell by cell), figures,
   and email messages, including quoted earlier messages.
4. **Embeddings and storage**: `BAAI/bge-m3` embeddings go to Postgres 17 +
   pgvector 0.8.1 (`pgvector/pgvector:0.8.1-pg17`, pinned by digest).
5. **Retrieval**: hybrid (vector + full-text + exact match), then the
   `BAAI/bge-reranker-v2-m3` reranker.
6. **Answering**: two LLM calls. Call 1 finds the questions; call 2 answers
   all of them with JSON schema output. Models come from `config/llm.json`:
   Gemini Flash / Flash-Lite with a local Ollama
   `qwen2.5:7b-instruct-q4_K_M` fallback, or a deterministic fake provider.
7. **Verification and pack**: Python checks every claim, then writes
   `out/<ticket>/<run-id>/`.

### What is verified

- **Quote-backed claims**: each claim carries a quote that must be verbatim
  (after whitespace and OCR-confusable normalisation) in its cited chunk.
- **Cell-backed claims**: a table value must match the stored cell (row
  label, column header, period).
- **Dash is not zero**: a "–" cell is reported as "no amount printed",
  never as 0.
- **Conflict reporting**: two sources that disagree are reported with both
  verified quotes.
- **Byte-identical recovery**: every attachment is recovered from the stored
  email bytes and its SHA-256 compared.
- **Append-only records**: the database tables are append-only, enforced by
  ownership, privileges, triggers and event triggers (limit described below).
- **Per-run receipts**: gate record, extraction summary, retrieval receipts,
  or `stopped.json` when a stage fails.
- **Replayable answers**: every LLM call is recorded. `--replay-only`
  rebuilds the answers from the records with no network and no API key.

### Quick start

```sh
cp .env.example .env
# fill in POSTGRES_PASSWORD, TG_APP_PASSWORD, TG_WORKER_PASSWORD (generate each with
#   python -c "import secrets; print(secrets.token_urlsafe(32))")
# add GEMINI_API_KEY (only for live Gemini calls) and UI_TOKEN (dashboard, 16+ chars)
docker compose up -d                                   # Postgres + ClamAV; wait for "(healthy)"
python -m venv .venv
.venv/Scripts/python -m pip install --require-hashes -r requirements.txt
.venv/Scripts/python -I scripts/db_migrate.py

# answer an email (fake provider: no network)
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider fake --questions auto
# live Gemini
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider gemini --profile testing --questions auto
# replay a recorded run on an existing ticket: no network, no key
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider gemini --profile <profile> \
  --questions auto --reuse --ticket <ticket-id> --replay-only

# dashboard (setup in ui/README.md)
cd ui && .venv/Scripts/streamlit run app.py
```

The LLM, embedding and dashboard dependencies are in `requirements-llm.txt`,
`requirements-embed.txt` and `ui/requirements.txt`; `requirements-extract.txt`
is added to `work/.venv` so scanned pages of an encrypted PDF can be read. The full setup is in
`docs/submission/runbook.md`. A replay must use the same profile and options
as the recorded run, or the prompt differs and the run stops.

### Limits

1. **Charts are not interpreted.** Only their printed text is read by OCR.
   The optional vision path (`--read-charts`) is off by default.
2. **PDF attachments only.** Word and Excel attachments are not read.
3. **Free-tier model quota.** Gemini free-tier calls are capped per day and
   often fail with HTTP 503; they are retried, then fall back.
4. **The local fallback model handles small tickets only.**
   `qwen2.5:7b-instruct-q4_K_M` has a 5,500-token prompt budget.
5. **Extraction time scales with page count.** Scanned PDFs are OCR'd page
   by page; the recorded 254-page run took 3.7 h wall clock
   (`docs/submission/timings.md`). Default budget 3 h
   (`--extract-budget-seconds`).

## Documentation

| File | What it is |
|---|---|
| `docs/STATE.md` | State summary: goal, commits, rules in force. **Stale**: its commit table ends at Task 5e Phase B (with rows marked "uncommitted") and does not list Tasks 7–9. |
| `docs/5b_progress.md` | Build log, Task 5b: document model, chunking, embeddings, pgvector storage, hybrid retrieval, evaluation. |
| `docs/5c_progress.md` | Build log, Task 5c: reranker, LLM record/replay, two-call answering, verification, one command from a raw email. |
| `docs/5d_progress.md` | Build log, Task 5d: status integrity, canonical calculations, chart reading, leak guard. |
| `docs/5e_progress.md` | Build log, Task 5e: asks, quote-backed claims, cells, conflicts (Phase A); figure text, search text, chunk hygiene (Phase B). |
| `docs/6_progress.md` | Build log, Task 6: the Streamlit dashboard (`ui/`). |
| `docs/submission/README.md` | Pack source: entry page of the submission pack (system, pipeline, folder map, final run). |
| `docs/submission/ai_disclosure.md` | Pack source: every external AI model used, what was sent, how often. |
| `docs/submission/conservation.md` | Pack source: input and output counts and hashes from the receipts. |
| `docs/submission/hardware_software.md` | Pack source: machine and software versions. |
| `docs/submission/limitations.md` | Pack source: what the system does not do, or does only partly (full list). |
| `docs/submission/review_by_human.md` | Pack source: a person's verdict on each final answer, checked against page images. |
| `docs/submission/runbook.md` | Pack source: setup, running a new email, replaying the recorded answers, dashboard. |
| `docs/submission/security_evidence.md` | Pack source: scanner and gate evidence for the real email. |
| `docs/submission/stage_reports.md` | Pack source: one section per stage of the final run. |
| `docs/submission/timings.md` | Pack source: how long each stage takes. |

The pack is built from `docs/submission/` by `scripts/make_pack.py` into
`submission/` (git-ignored).

## Services

| Service  | Image (pinned by digest)                     | Host port          | Data volume                         |
|----------|----------------------------------------------|--------------------|-------------------------------------|
| postgres | `pgvector/pgvector:0.8.1-pg17` (PG 17.8)     | `127.0.0.1:5433`   | `ticket-intelligence_pgdata`        |
| clamav   | `clamav/clamav:1.4` (ClamAV 1.4.7)           | `127.0.0.1:3310`   | `ticket-intelligence_clamav-db`     |

Both ports bind to localhost only. Data lives in Docker named volumes, not
in this folder.

Postgres uses host port **5433** because a local Windows PostgreSQL service
already holds 5432.

Settings and secrets live in `.env`, which git ignores. There is **no default
password**: `docker compose` refuses to start unless `POSTGRES_PASSWORD` is
set. First-time setup:

```sh
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste as POSTGRES_PASSWORD
```

`POSTGRES_PASSWORD` only takes effect when the data volume is first
initialised. To change it later on an existing volume:

```sh
export NEWPW="$(awk -F= '$1=="POSTGRES_PASSWORD"{print $2}' .env)"
docker compose exec -T -e NEWPW postgres sh -c \
  'echo "ALTER ROLE tickets PASSWORD :'"'"'pw'"'"';" | psql -U tickets -d tickets -v pw="$NEWPW"'
docker compose up -d
```

Connections through the published port need SCRAM-SHA-256 password auth.
Inside the container, socket and loopback connections are `trust` (the
image's default, used by the healthcheck).

ClamAV limits are in [config/clamav/clamd.conf](config/clamav/clamd.conf):
`StreamMaxLength 200M`, `MaxFileSize 200M`, `MaxScanSize 500M`,
`MaxScanTime 300000` (ms) and `AlertExceedsMax yes`, so a file over a limit
is reported as `Heuristics.Limits.Exceeded.*` instead of being partly scanned
without notice.

## Start

```sh
docker compose up -d
```

On the first start ClamAV downloads its signature database before clamd
listens. Allow a few minutes; the healthcheck allows up to 10 minutes.

## Check health

```sh
docker compose ps                     # both services should show "(healthy)"
```

Individual checks:

```sh
# Postgres up and pgvector installed
docker compose exec postgres psql -U tickets -d tickets -tAc "SELECT extversion FROM pg_extension WHERE extname='vector'"

# clamd: PING -> PONG, then version / signature db version / signature date
docker compose exec clamav sh -c 'echo PING | nc 127.0.0.1 3310'
docker compose exec clamav sh -c 'echo VERSION | nc 127.0.0.1 3310'

# clamd log (limit warnings, detections)
docker compose exec clamav tail -n 50 /var/log/clamav/clamd.log
```

## Stop

```sh
docker compose stop        # stop, keep containers and data
docker compose down        # remove containers, keep data volumes
docker compose down -v     # remove containers AND data volumes (deletes DB and signatures)
```

## Python environment

Python 3.11. Dependencies are pinned by version and SHA-256:

```sh
python -m venv .venv
.venv/Scripts/python -m pip install --require-hashes -r requirements.txt       # runtime (Windows)
.venv/Scripts/python -m pip install --require-hashes -r requirements-dev.txt   # + pytest
# .venv/bin/python ... on Linux/macOS
```

## Database

Migrations live in `db/migrations/` (applied in order, each recorded with its
SHA-256; an applied file that changes is an error). They create:

- roles: `tg_owner` (owns the schema, cannot log in), `tg_app` (the app:
  SELECT and INSERT only), `tg_worker` (later stages: SELECT, no raw email
  bytes). None is a superuser. Passwords come from `TG_APP_PASSWORD` and
  `TG_WORKER_PASSWORD` in `.env`.
- schema `tg`: `tickets`, `raw_emails` (original bytes, hash checked by a
  constraint), `ticket_access` (per user and ticket), `messages`,
  `attachments` (one row per MIME part), `attachment_mentions`,
  `scan_sessions`, `scan_receipts`, `pdf_screens`, `lane_decisions`,
  `run_records`. All except `ticket_access` are append-only (see below).
- the gate: `tg.fetch_released_source(user, ticket, part)` is the only way
  to read part bytes. It checks the user's access, that the ticket lane is
  GREEN and that the part lane is GREEN, or AMBER with only "not sure" codes
  (`tg.part_release`, migration 011). Every chunk of an AMBER part must carry
  its `amber:<CODE>` flags (`chunk_guard`).
  `lane_decision_guard` makes RED and REJECTED final, refuses every human
  lane decision (lanes are set by the system only), refuses AMBER with no
  codes or with a "don't touch" code, refuses GREEN or AMBER for a part
  without a CLEAN scan receipt, and lets only RED follow NEEDS_ATTENTION.
  `scan_receipt_guard` lets a duplicate inherit a verdict only from a scan in
  the same scanner session with the same signature database version.

### Append-only: what enforces it, and its limit

1. **Ownership.** Every table and function in `tg` is owned by `tg_owner`,
   which cannot log in and has no members. Only an owner or a superuser can
   ALTER a table, disable or drop a trigger, or replace a function.
2. **Privileges.** `tg_app` has SELECT and INSERT; `tg_worker` SELECT only.
   Neither can UPDATE, DELETE, TRUNCATE, `SET ROLE tg_owner`, or set
   `session_replication_role`.
3. **Triggers.** BEFORE UPDATE/DELETE and BEFORE TRUNCATE triggers raise for
   everyone, including the superuser. They are `ENABLE ALWAYS`, so
   `session_replication_role = replica` does not skip them.
4. **Event triggers** (`tg_freeze_ddl`, `tg_freeze_drop`) refuse any DDL on
   schema `tg` for every role: disabling or dropping a trigger, replacing a
   function, dropping or renaming tables or the schema.

**The limit:** a superuser can still `SET event_triggers = off` (or disable
the event trigger) and then disable a table trigger. Nothing inside Postgres
stops a superuser; `tests/test_append_only.py` shows this path explicitly.
The control for that is operational: the application connects only as
`tg_app`, and the superuser password is used only to run migrations. A later
migration that has to change schema `tg` must turn the freeze off on purpose.

```sh
.venv/Scripts/python -I scripts/db_migrate.py                       # main database (POSTGRES_DB)
.venv/Scripts/python -I scripts/db_migrate.py --database tickets_test
```

## Run an email through the gate

`scripts/verify_input.py` takes any `.eml` (opened read-only, nothing written
unless `--json` or `--persist`):

1. **scanner session**: clamd host must be loopback, the compose service
   `clamav`, or listed in `CLAMD_ALLOWED_HOSTS`; the scan deadline must be at
   most 1800 s; the settings clamd actually loaded (`clamconf` inside the
   container plus the startup log) must have `AlertExceedsMax yes` and
   stream/file/scan limits of at least 100 MiB; the image digest is read
   from the running container; an EICAR canary (built in memory) must be
   detected over the same host and port. Otherwise the session is untrusted
   and nothing is admitted.
2. **door scan** of the whole email. Only CLEAN, or INFECTED that a part
   then explains, lets the ticket go on. A failure that may be temporary
   (scanner unreachable, deadline, signature change, untrusted session) is
   retried (PENDING); after `PENDING_MAX_ATTEMPTS` scans or
   `PENDING_DEADLINE_SECONDS`, the ticket is NEEDS_ATTENTION. Any other
   result makes it RED. In both cases the email is not split.
3. **intake** (`ticketgate/intake.py`): every MIME part at any depth,
   including nested `message/rfc822`, inline parts and archives (kept as
   opaque files). Each part records parent, position, declared type, type
   detected from magic bytes, size, SHA-256 and file name; each message
   records Message-ID, sender and date exactly as in the header, parent and
   position. Duplicates are linked by hash. Every part is recovered again
   from the stored email bytes and its hash compared.
4. **per-part scans**: each part gets its own receipt, with the same retries
   (every attempt's receipt is kept). A part that is not CLEAN is never read
   again (`ticketgate/vault.py`). A duplicate reuses the verdict of its first
   copy only within the same scanner session and while clamd still reports
   the same signature database version; otherwise it is scanned again.
   A signature change or an untrusted session starts a new scanner session
   (new canary) for the retry.
5. **CLEAN parts only**: PDF screen, then quoted earlier messages in the
   text. A file named in a quoted message with no bytes in the email is
   recorded as "not present".
6. **lanes**: GREEN, AMBER ("not sure": read, and every answer that cites it
   is flagged with its codes), RED ("don't touch": final, never read) or
   NEEDS_ATTENTION (never readable; only RED may follow). The codes decide
   the lane (`ticketgate/lanes.py`). AMBER needs every code to be one of
   `PDF_ACTIVE_CONTENT`, `PDF_TOKENS_OUTSIDE_STREAMS`,
   `PDF_TOKEN_COUNT_MISMATCH`, `PDF_PARSER_PROBLEMS`,
   `PDF_UNREADABLE_OBJECTS`, `TYPE_MISMATCH` or `DECODE_DEFECT`. Any other
   code, including an unknown one, makes the part RED. There is no human
   approve or reject.

If the door scan says INFECTED and no part's own scan explains it, the
ticket is RED and no content stage runs. The MIME structure has been split
by then (to find the infected part) and every part sent to clamd, but
nothing is screened, parsed for quotes, or released.

```sh
.venv/Scripts/python -I tests/fixtures/make_fixtures.py     # synthetic emails -> tests/fixtures/out/
.venv/Scripts/python -I scripts/verify_input.py --eml tests/fixtures/out/three_messages.eml
.venv/Scripts/python -I scripts/verify_input.py --eml path/to/mail.eml \
  --expect-sha256 <sha256> --persist --user alice --json result.json
.venv/Scripts/python -I scripts/verify_input.py --eicar-selftest   # EICAR email in memory only
```

Exit code 0 only if the ticket is GREEN and every part has a GREEN or AMBER
lane. `--persist` stores the ticket, receipts, lanes and a run record (CPU,
GPU, RAM, OS, Python, package versions, Docker image digests, git commit) as
`tg_app`.

Verdicts fail closed: only a clamd reply of exactly `stream: OK` is `CLEAN`.
Connection refused, timeout, a missed deadline, connection dropped, a
`Heuristics.Limits.Exceeded.*` alert, data larger than the loaded
`StreamMaxLength` (not sent at all), a signature database that changes
during the scan, or any unrecognised reply all give `NOT_ADMITTED`.

A scan receipt holds: receipt id, ticket, message and part id, session id,
git commit, clamd image digest, loaded settings and their hash, scanner and
signature version and date, SHA-256 and size, timings, clamd's reply,
verdict, structured reason codes, the full reason count plus a truncated
flag, and no local file paths.

### PDF lane rules

The screen (`ticketgate/pdf_screen.py`) looks for `/JS`, `/JavaScript`,
`/OpenAction`, `/AA`, `/Launch`, `/EmbeddedFile`, `/RichMedia`, `/XFA`,
`/SubmitForm` and `/ImportData` in two steps: pdfid counts raw tokens, then
pypdf parses every object (xref entries, object streams, orphans).

- **AMBER** if pypdf finds any of the names as a real key or name value in
  a parsed object (catalog, pages, annotations, form fields, anything else).
- **Except** an `/OpenAction` that only opens a page, which Word and
  LibreOffice write into almost every exported PDF
  (`/OpenAction [page /XYZ null null 0]`). It counts as harmless only as a
  top-level catalog key whose value is an explicit destination (a `/Page`
  reference, a known destination type, the exact count of numbers or nulls),
  with its raw token the only, non-hex-escaped `/OpenAction` token in that
  object. It is listed in the green evidence. Any action dictionary (even
  `/GoTo`), a named destination or anything else stays AMBER.
- **GREEN** if pdfid's tokens are all explained: the locator, which
  reproduces pdfid's tokenizer, finds the same count for each name, every
  token lies inside stream data, and no parsed object has the names. The
  receipt lists each token with the stream object holding it.
- **not GREEN** on any doubt: pdfid or parser error, a timeout
  (`PDFID_DEADLINE_SECONDS`, `PDF_PARSE_DEADLINE_SECONDS`), a crashed
  worker, an encrypted file, an unreadable object, any problem pypdf
  reports while parsing (even one it worked around), counts that don't
  match, or a token outside stream data. Active names, unexplained tokens,
  count mismatches, parser problems and unreadable objects make the part
  AMBER (read, flagged). An encrypted file, or a pdfid or parse failure
  (including timeouts and a crashed worker), makes it RED.

pdfid alone over-reports (it counts bytes inside compressed streams and
images) and under-reports (it cannot see inside compressed object streams).
The parsed step covers both.

## Answer a ticket (Task 5c)

One command runs everything, from the raw email to a submission pack:

```sh
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider fake   --questions auto
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider gemini --profile testing --questions auto
.venv/Scripts/python -I scripts/answer_ticket.py --eml <file> --provider ollama --questions auto
#   --reuse   use this user's GREEN ticket with a sealed build for the same email bytes
#   --ticket <id>  with --reuse: reuse this ticket instead of the newest GREEN one
#   --replay-only  no network and no API key: answers only from recorded calls; a call
#                  with no record stops the run (needs --reuse, excludes --force)
#   --force   send even when an identical call (same prompt + config) is recorded
#   --read-charts  read the chart that is a question's top evidence with a vision model (off by default)
#   --no-fallback  only the profile's first model; if it fails (e.g. HTTP 503 after the
#                  bounded retries) the run stops and reports it instead of falling back
```

`scripts/page_list.py --ticket <id>` writes `out/<ticket>/page_list.csv` (opens in Excel): one row per page of every attached document, what the page shows, what is stored of it, and what is missing. Read-only.

Stages: gate (`verify_input.py --persist`; only a GREEN ticket goes on) →
extraction route per released PDF (a frozen run whose pinned PDF hash
matches; else the text layer; else the extraction controller in `work/extract`
started detached with a time budget, then `audit --select` and `freeze`) →
`build_index.py` (model, chunks, embeddings, storage, checks) → call 1
(questions and instructions from the thread, quotes checked verbatim) →
retrieval per question (hybrid + reranker `BAAI/bge-reranker-v2-m3`) → call 2
(one call over all questions and evidence, JSON schema) → Python verification
and readback → `out/<ticket>/<run-id>/answers.json`, `answers.md`, `review.md`,
`pages/*.png`. Every run writes a new `<run-id>` directory (UTC time + random
suffix, created with no overwrite); `out/<ticket>/LATEST` and `latest.json`
point at the newest run. A thread with no question stops with `stopped.json`
(exit 3).

LLM settings are in `config/llm.json` (model ids, digest and licence pins, profiles, daily caps,
retries, token budgets), not in code. Profiles: `testing` = Gemini Flash-Lite
→ Ollama `qwen2.5:7b-instruct-q4_K_M` (Apache-2.0, pinned by digest and licence hash; llama3.1:8b rejected on licence grounds); `live` = Gemini Flash → Flash-Lite → Ollama; `live_alt` = the alternative Flash → Flash-Lite → Ollama; `ollama` = Ollama only; `offline` = the model on our own server (empty address until it is set up; never an API); `fake` = deterministic,
no network. temperature 0, no tools, JSON schema output. Every call (and
every replay, refusal and failed attempt) is a row in the append-only
`tg.llm_calls`; an identical request is replayed from it instead of sent.
The Gemini key is read from `GEMINI_API_KEY` (environment or `.env`), never
printed, never stored (responses are scrubbed; a prompt containing it is
refused). Free tier: Google may use submitted content to improve its
products; the pack's disclosure lists every byte and chunk id sent.

Verification (`ticketgate/verify.py`), per answer: cited ids must exist and
have been in the prompt; an answer with no valid citation becomes "abstain";
"answered" also needs an empty `missing_evidence` list, otherwise it becomes
"partly". Calculations use a canonical spec (sum; difference a − b;
ratio numerator/denominator; percentage change old → new; each operand with
its role, value, chunk and unit); Python computes with Decimal, converts
£000/£m/£bn exactly, refuses mixed dimensions, and renders the result
("Calculated by Python") beside the model's own text, with a flag when they
differ or the text has the opposite sign. Numbers in the answer must appear
in a cited chunk, except page/table/figure references, citation ids, years,
dates, times and list numbers (not checked), and numbers that only round a
cited value ("rounded"). Units come from the cited tables; a cited table of
quality unresolved/failed gets "low-confidence source reading" and both
readings; instruction message ids must exist; an answer that contains
prompt text, database or file names, key material or data-format field
names that are not in the evidence is withheld (abstain); every cited chunk
is read back by id and its hash compared.

Task 5e adds asks and quote-backed claims: call 1 splits each question into
its asks; call 2 answers each ask with claims, each carrying one citation and
a verbatim quote (compared after whitespace and OCR-confusable
normalisation), the cell (row label, column header, period) for a table
value, and the message's own sender and date for email text. Python checks
quotes, the numbers in each claim, table cells against the stored record,
dash/empty cells ("shown as – (no amount printed)", never 0), reported source
conflicts (two verified quotes) and quoted-history attribution; "answered"
needs every ask supported, and the final text lists the asks that are not.
The leak guard redacts only the field that leaks and keeps the refusal
sentence. A claim about where evidence sits (`value_type` "page") is checked
against the cited chunk's page metadata (physical page or printed label),
not its text.

Task 5e Phase B (chunking and retrieval): a figure region's OCR lines are
also grouped by position into a `figure_text` chunk (each value with the
smaller lines under it, or each timeline box with the nearest month;
approximate, flagged when cited; the chart chunk is unchanged). Each chunk
carries `text_search`, its text with OCR confusables normalised ("3l March"
= "31 March"), used only by the full-text and exact-match legs (migration
008). Layout header/footer/page-number regions are kept as chunk metadata,
never as text or headings; a list's intro line stays with its bullets, and a
long list is split at its items with the intro repeated. Call 1 types each ask as a
deliverable (needs verified claims) or a constraint (how to answer: needs no
claim; a unit or sign constraint is checked by Python). Quote and value
fragments are joined only with "…". Transient provider
errors (429, 500, 502, 503, 504) are retried 3 times with waits of 10, 30
and 60 s before the next model of the chain; each attempt counts against
the daily cap.

Chart reading (`--read-charts`, off by default): when a question's top
evidence is a chart chunk, its crop (sha256 pinned on the chunk) is sent once
to a model marked `"vision": true` in `config/llm.json`; the reading is a new
append-only row in `tg.chart_readings` ("chart reading, approximate,
model-read"; migration 007) and a separate evidence item. Answers that use it
are flagged APPROXIMATE and cite the chart chunk and the crop's page image.
At most 5 chart calls per ticket. LLM dependencies: `requirements-llm.txt`
(hash-pinned).

## Extraction code

`extraction/` is a copy of the scanned-PDF extraction code (`work/extract/`)
for review and reproducibility, with how it is launched and what was changed
from the original; see `extraction/README.md`. The pipeline runs it from
`work/extract/`.

## Mutation check

`scripts/mutation_check.py` breaks one gate rule at a time (RED released,
a read before CLEAN, PENDING passable, a stale duplicate verdict, an AMBER
part read without its flags, a human setting a lane, a dict get) in a temporary copy of the code and shows
that a test fails for each. `--suite 5c` does the same for the answer
verification rules (`tests/test_answering.py`); `--suite 5d` adds status
integrity, calculation roles and unit conversion, the sign check, masking,
rounding, chart flags and cap, the leak guard and pack directories
(`tests/test_answering.py`, `tests/test_charts.py`); `--suite 5e` adds the
claim, cell, ask, dash, conflict, attribution and per-field leak rules,
page claims, figure grouping, the search copy and chunk hygiene (72 in all;
the suites hold gate 24, 5c 6, 5d 16, 5e 72 mutations). The working tree is never edited; it uses the
database `tickets_mutation_test`.

## Tests

```sh
.venv/Scripts/python -m pytest                     # fast tests (+ DB tests if Postgres is up)
CLAMD_TESTS=1 .venv/Scripts/python -m pytest       # + EICAR and a real session against clamd
RUN_SLOW=1 .venv/Scripts/python -m pytest          # + full screen of the real PDF (pdfid: CPU-heavy)
```

The dashboard tests (`tests/test_ui_app.py`, `tests/test_ui_core.py`) must be
run with **`ui/.venv`**, which is the only environment with Streamlit:

```sh
ui/.venv/Scripts/python -m pytest tests/test_ui_core.py tests/test_ui_app.py
CLAMD_TESTS=1 ui/.venv/Scripts/python -m pytest tests/test_ui_core.py tests/test_ui_app.py   # + end to end
```

Under the pipeline's `.venv`, `tests/test_ui_app.py` is skipped ("streamlit
is not installed here"), not an error; `tests/test_ui_core.py` needs no
Streamlit and runs in both.

`tests/test_receipts.py` (Task 7) covers the run-folder receipts written by
`scripts/answer_ticket.py`: `stopped.json` (stage, reason, UTC time; paths and
key-shaped strings scrubbed) for any stage failure, with `LATEST` updated; a
run folder with the gate record for RED and NEEDS_ATTENTION tickets (EICAR in
memory only); `extraction_summary.json` (pages, tables, timings, model names;
no paths); and one retrieval receipt per question (candidate ranks, scores,
timings) in `retrieval_receipts.json` and `tg.retrieval_receipts`
(migration 010, append-only).

Database tests drop and recreate `tickets_test` (`TEST_DATABASE`; the name
must end in `_test`) and never touch the main database. All test emails are
synthetic, built by `tests/fixtures/make_fixtures.py`; the EICAR email is
built in memory only.

- `tests/test_intake.py`: three messages nested in one file (Word, PDF,
  second PDF), a PDF sent as `application/octet-stream` without extension,
  type mismatch, unsupported types and archives, duplicates, deep nesting,
  inline parts, raw headers, byte-identical recovery.
- `tests/test_pipeline.py`: the gate end to end with a fake clamd: an
  EICAR part is RED and never read while the other parts go through; an
  unexplained or failed door scan; an untrusted session; quoted messages
  with attachments that are not present; XFA and SubmitForm are AMBER.
- `tests/test_append_only.py`: UPDATE, DELETE, TRUNCATE, disabling or
  dropping triggers, replacing functions, replica role, `SET ROLE tg_owner`,
  dropping or renaming tables and the schema, as `tg_app`, `tg_worker` and
  the superuser; data unchanged afterwards; the superuser's residual path.
- `tests/test_no_dict_get.py`: fails if a dict get call appears anywhere in
  the source, scripts, migrations or tests.
- `tests/test_store.py`: limited roles, append-only tables, per-user
  access, RED never released or changed (even by the superuser), AMBER
  released only with flags, human lane decisions refused, the gate function returning byte-identical parts.
- `tests/test_pdf_screen.py`: tiny PDFs built byte by byte in
  `tests/pdfbuild.py`, timeouts, a crashed worker, and the locator matching
  pdfid's counts.
- `tests/test_clamd_failclosed.py`: a fake clamd acts out unreachable,
  timeouts, stream size limit, limit alerts, garbage replies and a
  signature change mid-scan (all NOT_ADMITTED); session trust checks
  (canary, host allow-list, deadline maximum, weak or drifting settings).
- `tests/test_answering.py`: LLM record and replay, daily cap, 429 backoff
  and fallback, key never sent or stored, every verification rule, evidence
  trimming, call-1 validators, end to end with the Fake provider, and two
  injection tickets (hostile email body; hostile paragraph inside the PDF).
- `tests/test_charts.py`: chart reading on a synthetic chart image (Fake
  vision model): new record only, call recorded with the image hash, reuse,
  cap, pinned crop hash, no vision model, bad output, append-only guard,
  APPROXIMATE answer citing chart and page image.
- `tests/test_real_pdf.py`: PDFs attached to every `.eml` in the folder
  `TEST_EML_DIR` (outside the project; skipped when not set), read-only. No document-specific expected values.
