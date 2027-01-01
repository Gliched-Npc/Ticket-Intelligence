# Runbook

Commands are for Windows with Git Bash or PowerShell from the project root.
On Linux or macOS, use `.venv/bin/python` in place of `.venv/Scripts/python`.

## 1. Setup

Requirements: Docker with Compose, Python 3.11, and an NVIDIA GPU for the
embedding, reranking and OCR workers.

```sh
cp .env.example .env
python -m venv .venv
.venv/Scripts/python -m pip install --require-hashes -r requirements.txt
.venv/Scripts/python -m pip install --require-hashes -r requirements-dev.txt
.venv/Scripts/python -m pip install --require-hashes -r requirements-llm.txt

# embedding / reranking worker: its own environment (from the header of requirements-embed.txt)
python -m venv work/.venv-embed
work/.venv-embed/Scripts/python -m pip install --require-hashes --no-deps -r requirements-embed.txt \
    --extra-index-url https://download.pytorch.org/whl/cu128
```

The OCR extraction environments (`work/.venv-paddle`, `work/.venv`) are set
up as described in `extraction/README.md`. They are needed only for a PDF that
has no frozen extraction.

### `.env` entries

Generate each password or token with:

```sh
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Use a different value for each entry. `.env` is git-ignored; never commit it
or paste it anywhere.

| Entry | What it is | Default in `.env.example` |
|---|---|---|
| `POSTGRES_USER` | Database owner role | `tickets` |
| `POSTGRES_DB` | Main database name | `tickets` |
| `POSTGRES_PASSWORD` | Owner role's password. **Required**: compose refuses to start without it. Takes effect only when the data volume is first created. | empty: generate one |
| `POSTGRES_PORT` | Host port for Postgres (localhost only) | `5433` |
| `CLAMD_PORT` | Host port for clamd (localhost only) | `3310` |
| `SCAN_DEADLINE_SECONDS` | Deadline for each scan (whole email and each part), at most 1800 | `600` |
| `PDFID_DEADLINE_SECONDS` | Deadline for the pdfid step of the PDF screen; a timeout gives RED (never read) | `300` |
| `PDF_PARSE_DEADLINE_SECONDS` | Deadline for the structure-parse step; a timeout gives RED (never read) | `120` |
| `PDF_EXTRACT_DEADLINE_SECONDS` | Deadline for each isolated parse after release (text layer, scanned-page check, page images); a timeout means that PDF is recorded as not read | `600` |
| `CLAMD_HOST` | clamd address: loopback, the compose service `clamav`, or listed in `CLAMD_ALLOWED_HOSTS` | `127.0.0.1` |
| `CLAMD_ALLOWED_HOSTS` | Extra allowed clamd hosts, comma separated | empty |
| `TG_APP_PASSWORD` | Password of the limited application role created by `scripts/db_migrate.py` | empty: generate one |
| `TG_WORKER_PASSWORD` | Password of the limited worker role created by `scripts/db_migrate.py` | empty: generate one |
| `PENDING_MAX_ATTEMPTS` | Scans of a possibly temporary failure before NEEDS_ATTENTION | `3` |
| `PENDING_DEADLINE_SECONDS` | Time limit for those retries | `1800` |
| `PENDING_RETRY_DELAY_SECONDS` | Wait between retries | `5` |

Two more entries are read from `.env` but are not in `.env.example`; add them
by hand:

| Entry | What it is |
|---|---|
| `GEMINI_API_KEY` | Gemini API key, from Google AI Studio. Needed only for live calls; not for `--replay-only`, `--provider fake` or `--provider ollama`. Never printed or stored. |
| `UI_TOKEN` | Dashboard access token, at least 16 characters; generate it as above. |

The optional local fallback model needs Ollama with
`qwen2.5:7b-instruct-q4_K_M`. Its digest and licence are checked against
`config/llm.json` before each use.

## 2. Start (one command), then create the schema

```sh
docker compose up -d                       # Postgres + clamd; first start downloads signatures (allow up to 10 min)
docker compose ps                          # both should show "(healthy)"
.venv/Scripts/python -I scripts/db_migrate.py
```

## 3. Run a new email

One command runs everything, from the raw email to the answer pack:

```sh
.venv/Scripts/python -I scripts/answer_ticket.py --eml path/to/email.eml \
    --provider gemini --profile live_alt --questions auto --no-fallback
```

- Output: `out/<ticket>/<run-id>/` with `answers.md`, `answers.json`,
  `review.md`, `pages/`, `extraction_summary.json` and
  `retrieval_receipts.json`. `out/<ticket>/LATEST` names the newest run.
  A run that stops writes `stopped.json` with the stage and reason.
- Profiles (`config/llm.json`): `testing` (Flash-Lite, then Ollama), `live`
  (Flash 3.6, then Flash-Lite, then Ollama), `live_alt` (Flash 3.8, then
  Flash-Lite, then Ollama), `live_helium` (Helium, then Flash-Lite).
  `--no-fallback` uses only the first model and
  stops if it fails.
- `--provider fake` runs the whole chain with no network (deterministic
  answers, for testing the plumbing only).
- A PDF whose hash matches no frozen extraction is OCR'd first. This takes
  hours for a long scanned PDF (the 254-page report: 3.696 h wall clock).

## 4. Replay the recorded answers (no network, no API key)

```sh
.venv/Scripts/python -I scripts/answer_ticket.py --eml "test_email/Financial_Review_Incoming_Email.eml" --provider gemini --profile live_alt --questions auto --user answer-cli --no-fallback --earlier-questions answer --retrieval question --reuse --ticket 592db799-d251-47b1-b3d1-6d2cc904fbd4 --replay-only
```

`--earlier-questions answer --retrieval question` is needed for this pack.
It was made before 13 Dec 2026, when a question quoted from an earlier
message (its Q10) was still answered as a ticket question, and when
evidence came from the whole question only (no per-ask search, no footnote
linking). Without the option, the answering
prompt differs and nothing can be replayed. Packs made since then write
the option into their own reproduce line. The checks have changed since
the pack was made, so a replay can differ in its flags. On 13 Dec the only
difference was that one false sign flag on Q3 ("a decrease of £1,912m")
was gone.

This is the reproduce line the final run wrote (`answers/answers.md`,
"Reproduce"). The short form `python scripts/answer_ticket.py --replay-only
--reuse --ticket 592db799-d251-47b1-b3d1-6d2cc904fbd4` does not run as it
stands: `--eml` and `--provider` are required arguments, and the script stops
with "the following arguments are required: --eml, --provider". The profile
must also be `live_alt` for the recorded calls to match.

`--replay-only` takes token counts and answers only from recorded calls; a
call with no record stops the run, and nothing is sent. It needs `--reuse`,
the original email file, and the database that holds the ticket, the sealed
build and the call record.

**Warning: re-uploading the same email (from the dashboard, or a run without
`--reuse`) creates a new ticket.** A new ticket has its own build, and its
prompt differs from the recorded one, so a replay-only run on it stops with
"no recorded call for this prompt". Always pass the ticket id explicitly with
`--reuse --ticket <id>`.

## 5. Dashboard

Setup once (the dashboard has its own environment):

```sh
python -m venv ui/.venv
ui/.venv/Scripts/python -m pip install --require-hashes --only-binary :all: -r ui/requirements.txt
```

Run:

```sh
cd ui
.venv/Scripts/streamlit run app.py
```

It binds to 127.0.0.1:8502 only and shows nothing until `UI_TOKEN` is
entered. Uploads are capped at 60 MB (`UI_MAX_EML_MB`). Defaults are in
`ui/defaults.json` (provider `gemini`, model `gemini-3.8-flash`, embedder
`worker`). `fake` and `hash` appear only with `UI_DEV=1`.

## 6. Stop

```sh
docker compose stop      # keep containers and data
docker compose down      # remove containers, keep data volumes
```

`docker compose down -v` also deletes the database and the call record, and
the recorded answers can no longer be replayed.

## 7. Rebuild this pack

```sh
.venv/Scripts/python -I scripts/make_pack.py \
    --run out/592db799-d251-47b1-b3d1-6d2cc904fbd4/20261212T161406Z-c346d9
# add --with-page-images to include the cited page images
```
