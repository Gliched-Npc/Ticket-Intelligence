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

## Verify the test input

Opens the .eml read-only and writes nothing to disk; the PDF is extracted
and analysed in memory.

1. checks the .eml size and SHA-256;
2. extracts the PDF and checks its size and SHA-256;
3. EICAR test (built in memory) must be detected;
4. scans the extracted PDF;
5. **door scan**: streams the whole .eml to clamd under one overall deadline
   (`SCAN_DEADLINE_SECONDS` in `.env`, default 600) and prints a receipt:
   SHA-256 of the bytes sent, duration, scanner and signature version and
   date, declared limits, verdict and reasons;
6. **PDF active-content screen** (`ticketgate/pdf_screen.py`), two steps:
   pdfid counts raw `/JS`, `/JavaScript`, `/OpenAction`, `/AA`, `/Launch`,
   `/EmbeddedFile` tokens; then pypdf parses every object (all xref entries
   at their own offsets, all objects in object streams, and orphan objects
   no xref points to) and reports each name that is a real dictionary key
   or name value, with its object number, key path and path from the
   trailer. Lane rules are below.

```sh
.venv/Scripts/python -I scripts/verify_input.py \
  --eml test_email/Financial_Review_Incoming_Email.eml \
  --eml-size 50091840 \
  --eml-sha256 a65dec29efd2665601dd9417ecf84f124a651a520e6eb1427367a1724086a805 \
  --pdf-size 36598469 \
  --pdf-sha256 fe89016601a8cee2c78a991c6269a2227c7e395a7dfa87435008db8c4ef35369
```

Exit code 0 only if every check passes (an AMBER lane is a routing outcome,
not a failure). Scanning the 36.6 MB PDF takes about two minutes on this
machine.

Verdicts fail closed: only a clamd reply of exactly `stream: OK` is `CLEAN`.
Connection refused, timeout, a missed deadline, connection dropped (e.g. clamd
closing the stream at `StreamMaxLength`), a `Heuristics.Limits.Exceeded.*`
alert, a signature database that changes during the scan, or any unrecognised
reply all give `NOT_ADMITTED`.

The limits in the receipt are those *declared* in `config/clamav/clamd.conf`.
clamd does not report its effective limits over the socket; its startup log
does (`docker compose logs clamav | grep Limits`).

### PDF lane rules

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
.venv/Scripts/python -m pytest                     # fast tests
CLAMD_TESTS=1 .venv/Scripts/python -m pytest       # + EICAR against the running clamd
RUN_SLOW=1 .venv/Scripts/python -m pytest          # + full screen of the real PDF (pdfid: CPU-heavy)
```

- `tests/test_pdf_screen.py`: tiny PDFs built byte by byte in
  `tests/pdfbuild.py` (clean, real /OpenAction, truncated, names only in
  stream bytes, hex-obfuscated key, key hidden in a compressed object
  stream, orphan object, annotation /AA, encrypted), timeouts, a crashed
  worker, and the locator matching pdfid's counts.
- `tests/test_clamd_failclosed.py`: a fake clamd in a thread acts out
  unreachable, timeout waiting for a verdict, timeout while sending,
  stream size limit, MaxFileSize alert, garbage reply, and a signature
  database that changes mid-scan. All must be NOT_ADMITTED.
- `tests/test_real_pdf.py`: PDFs attached to every `.eml` in `test_email/`
  (or `TEST_EML_DIR`), read-only. No document-specific expected values.
