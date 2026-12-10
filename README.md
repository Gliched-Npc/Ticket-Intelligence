# ticket-intelligence

Ticket-gate pipeline: email intake → malware scan → parse → page accounting →
OCR → chunking → embedding → Postgres/pgvector → retrieval → cited answers.

Current state: infrastructure (Postgres + pgvector, ClamAV) and an input
verification script. No pipeline code yet.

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
  `run_records`. All except `ticket_access` are append-only (triggers block
  UPDATE, DELETE and TRUNCATE, for the superuser too).
- the gate: `tg.fetch_released_source(user, ticket, part)` is the only way
  to read part bytes. It checks the user's access, that the ticket lane is
  GREEN and that the part lane is GREEN or an approved AMBER.
  `lane_decision_guard` makes RED and REJECTED final, lets humans decide only
  AMBER parts (with `can_review`), and refuses GREEN or AMBER for a part
  without a CLEAN scan receipt.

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
   then explains, lets the ticket go on. A transient failure leaves the
   ticket pending; any other result makes it RED, and the email is not split.
3. **intake** (`ticketgate/intake.py`): every MIME part at any depth,
   including nested `message/rfc822`, inline parts and archives (kept as
   opaque files). Each part records parent, position, declared type, type
   detected from magic bytes, size, SHA-256 and file name; each message
   records Message-ID, sender and date exactly as in the header, parent and
   position. Duplicates are linked by hash. Every part is recovered again
   from the stored email bytes and its hash compared.
4. **per-part scans**: each part gets its own receipt. A part that is not
   CLEAN is never read again (`ticketgate/vault.py`).
5. **CLEAN parts only**: PDF screen, then quoted earlier messages in the
   text. A file named in a quoted message with no bytes in the email is
   recorded as "not present".
6. **lanes**: GREEN, AMBER (needs a logged human approve or reject) or RED
   (final).

```sh
.venv/Scripts/python -I tests/fixtures/make_fixtures.py     # synthetic emails -> tests/fixtures/out/
.venv/Scripts/python -I scripts/verify_input.py --eml tests/fixtures/out/three_messages.eml
.venv/Scripts/python -I scripts/verify_input.py --eml path/to/mail.eml \
  --expect-sha256 <sha256> --persist --user alice --json result.json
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
- **GREEN** if pdfid's tokens are all explained: the locator, which
  reproduces pdfid's tokenizer, finds the same count for each name, every
  token lies inside stream data, and no parsed object has the names. The
  receipt lists each token with the stream object holding it.
- **AMBER** on any doubt: pdfid or parser error, a timeout
  (`PDFID_DEADLINE_SECONDS`, `PDF_PARSE_DEADLINE_SECONDS`), a crashed
  worker, an encrypted file, an unreadable object, any problem pypdf
  reports while parsing (even one it worked around), counts that don't
  match, or a token outside stream data.

pdfid alone over-reports (it counts bytes inside compressed streams and
images) and under-reports (it cannot see inside compressed object streams).
The parsed step covers both.

## Tests

```sh
.venv/Scripts/python -m pytest                     # fast tests (+ DB tests if Postgres is up)
CLAMD_TESTS=1 .venv/Scripts/python -m pytest       # + EICAR and a real session against clamd
RUN_SLOW=1 .venv/Scripts/python -m pytest          # + full screen of the real PDF (pdfid: CPU-heavy)
```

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
- `tests/test_store.py`: limited roles, append-only tables, per-user
  access, RED never released or changed (even by the superuser), the AMBER
  review flow, the gate function returning byte-identical parts.
- `tests/test_pdf_screen.py`: tiny PDFs built byte by byte in
  `tests/pdfbuild.py`, timeouts, a crashed worker, and the locator matching
  pdfid's counts.
- `tests/test_clamd_failclosed.py`: a fake clamd acts out unreachable,
  timeouts, stream size limit, limit alerts, garbage replies and a
  signature change mid-scan (all NOT_ADMITTED); session trust checks
  (canary, host allow-list, deadline maximum, weak or drifting settings).
- `tests/test_real_pdf.py`: PDFs attached to every `.eml` in `test_email/`
  (or `TEST_EML_DIR`), read-only. No document-specific expected values.
