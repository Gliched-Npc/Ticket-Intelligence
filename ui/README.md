# Dashboard (Task 6)

A small local Streamlit dashboard over the pipeline's run packs (`out/`) and
database receipts, with `.eml` upload. Read-only except for two actions,
each through existing code: starting `scripts/answer_ticket.py` and the ask
box (`answering.run` + `pack.write`). Lanes cannot be changed from the
dashboard (task 7: there is no human review).

## Setup (once)

```sh
python -m venv ui/.venv
ui/.venv/Scripts/python -m pip install --require-hashes --only-binary :all: -r ui/requirements.txt
```

`ui/.venv` holds Streamlit only; the shared `.venv` is not changed. Pipeline
work (the answer job, database reads, review, ask) runs as subprocesses with
the shared `.venv` interpreter through `ui/backend.py`, so the dashboard
process imports nothing from `ticketgate`.

Add a token to `.env` (16 characters or more), e.g. from
`python -c "import secrets; print(secrets.token_urlsafe(32))"`:

```
UI_TOKEN=TicketIntelligence
```

## Run

```sh
cd ui
.venv/Scripts/streamlit run app.py
```

`ui/.streamlit/config.toml` (read from the working directory) binds
127.0.0.1:8501, turns usage statistics off, hides error details and caps
uploads at 60 MB. The app refuses to render if `server.address` is not
127.0.0.1, and shows nothing until the token is entered.

Optional settings (environment): `UI_USER` (default `answer-cli`, the CLI's
default user), `UI_DATABASE` (default: the main database), `UI_OUT_ROOT`
(default `out/`), `UI_VAULT` (default `ui/vault/`), `UI_MAX_EML_MB` (60),
`UI_DEMO_TICKET` (the real ticket run opened by Demo mode).

## Pages

- **Upload**: `.eml` saved by sha256 in `ui/vault/emails/`, then
  `answer_ticket.py --eml … --provider … --questions auto` as a subprocess;
  live stage events (known log lines only), gate outcome, stage timings from
  the run record. A ticket that is not GREEN: verdict and reason codes only
  (read from `out/_pending_*`).
- **Runs**: every run under `out/` (per-run folders, older flat packs,
  `_pending_*` gate records); latest per ticket and newest overall marked.
- **Run view**: answers, status, claims, citations with the page image beside
  the chunk text, flags, missing evidence, Python-vs-model calculations,
  conflicts, email thread, document and chunk counts, conservation, model
  calls and data sent, the pack's disclosure text, stage receipts ("no receipt
  recorded" where a stage has none) and timings.
- **Ask**: a free-form question on an existing ticket, through the same answer
  path (see `ui/backend.py`, `cmd_ask`); output in `ui/vault/asks/`.
- **Security board**: GREEN / AMBER / RED / NEEDS_ATTENTION, a read-only
  "Flagged attachments" list (lane, reason codes, scan, and whether the part
  is read with flags or not read), the lane-decision audit log.
- **Demo mode** (sidebar): opens the real ticket's latest run, read-only.

## Defaults, state and job control (Task 8b)

- **Defaults** come from `ui/defaults.json` (provider `gemini`, model
  `gemini-3.8-flash`, embedder `worker`). Provider, model and embedder sit in
  a closed **Advanced** expander; the visible form is only the file (Upload)
  or the ticket and question (Ask). Gemini models are read from
  `config/llm.json` (each maps to the CLI profile that starts with it; Gemini
  jobs run with `--no-fallback`). Ollama is labelled "small tickets only".
- `fake` and `hash` appear only with `UI_DEV=1`. A missing `GEMINI_API_KEY`
  (environment or `.env`) is shown as an error and nothing starts; there is no
  silent fallback.
- **State**: choices and the Ask ticket are kept across page switches
  (`pref_<page>_<name>` in session state). An upload cannot survive a switch,
  so the page shows "Last upload: name, size, start time" from the job record.
- **Job record** (`ui/vault/jobs/<id>.json`): parameters, PID, status
  (`running`, `finished`, `failed`, `cancelled`), `finished_at`, and
  `attempts` (the model of each attempt). The running panel shows the
  record's parameters, never the current widgets. Elapsed stops at
  `finished_at` (or the "pack written" log time).
- **Retry**: a transient Gemini error (HTTP 500/502/503/504, 429, quota)
  shows a "Retry on Flash-Lite" button; only a click starts a new attempt.
- **Stop job** (Upload, with a confirming click) ends only the job's own
  process tree, and only if this dashboard started it. It then writes
  `stopped.json` and `LATEST` through `receipts.stop_run`
  (`ui/backend.py stop`) and marks the job `cancelled`.
- **Open this run** (Runs page and the finished-job panel) switches to Run
  view. A run with no pack yet shows "still running" or its stopped reason.

## Tests

```sh
ui/.venv/Scripts/python -m pytest tests/test_ui_core.py tests/test_ui_app.py
CLAMD_TESTS=1 ui/.venv/Scripts/python -m pytest tests/test_ui_core.py tests/test_ui_app.py   # + end to end
```

The end-to-end test uses the Fake provider, the hash embedder (no GPU) and
its own database `tickets_ui_test` (dropped and recreated).
