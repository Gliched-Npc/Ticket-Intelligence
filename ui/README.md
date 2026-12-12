# Dashboard (Task 6)

A small local Streamlit dashboard over the pipeline's run packs (`out/`) and
database receipts, with `.eml` upload. Read-only except for three actions,
each through existing code: starting `scripts/answer_ticket.py`, the ask box
(`answering.run` + `pack.write`), and the logged AMBER review (`store.review`).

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
UI_TOKEN=<paste>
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
- **Security board**: GREEN / AMBER / RED / NEEDS_ATTENTION, AMBER parts with
  approve/reject through `store.review`, the lane-decision audit log.
- **Demo mode** (sidebar): opens the real ticket's latest run, read-only.

## Tests

```sh
ui/.venv/Scripts/python -m pytest tests/test_ui_core.py tests/test_ui_app.py
CLAMD_TESTS=1 ui/.venv/Scripts/python -m pytest tests/test_ui_core.py tests/test_ui_app.py   # + end to end
```

The end-to-end test uses the Fake provider, the hash embedder (no GPU) and
its own database `tickets_ui_test` (dropped and recreated).
