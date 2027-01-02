"""Task 8b: dashboard defaults and state (U1-U8), with a fake job runner only.

No real pipeline run, no Gemini or Ollama call, no GPU work: the answer script
is replaced by a small Python file that prints known log lines and sleeps.

    ui/.venv/Scripts/python -m pytest tests/test_ui_jobs.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "ui")
if UI not in sys.path:
    sys.path.insert(0, UI)

st = pytest.importorskip("streamlit", reason="streamlit is not installed here; run the UI tests with ui/.venv")

import core as C  # noqa: E402
from streamlit import config as st_config  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = os.path.join(UI, "app.py")
TICKET = "11111111-2222-4333-8444-555555555555"
RUN = "20261212T120000Z-abc123"

FAKE_RUNNER = r'''
import os, subprocess, sys, time, datetime as dt
def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)
mode = os.environ["FAKE_MODE"] if "FAKE_MODE" in os.environ else "long"
log("gate: scan, intake, lanes")
log("gate: ticket TICKET GREEN")
log("pack directory: out/TICKET/RUN")
if mode == "long":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    open(os.environ["FAKE_CHILD_PID"], "w").write(str(child.pid))
    log("build: model, chunks, embeddings, storage, checks")
    time.sleep(300)
elif mode == "transient":
    log("build: model, chunks, embeddings, storage, checks")
    print("ticketgate.llm.TransientError: HTTP 503: The model is overloaded.", flush=True)
    log("STOPPED (no answers written): every model of the chain refused or failed")
    sys.exit(1)
'''.replace("TICKET", TICKET).replace("RUN", RUN)


@pytest.fixture
def env(tmp_path, monkeypatch):
    out, vault = tmp_path / "out", tmp_path / "vault"
    out.mkdir()
    vault.mkdir()
    monkeypatch.setenv("UI_OUT_ROOT", str(out))
    monkeypatch.setenv("UI_VAULT", str(vault))
    monkeypatch.delenv("UI_DEV", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    runner = tmp_path / "fake_answer.py"
    runner.write_text(FAKE_RUNNER, encoding="utf-8")
    monkeypatch.setattr(C, "PIPELINE_PY", sys.executable)
    monkeypatch.setattr(C, "ANSWER_SCRIPT", str(runner))
    monkeypatch.setenv("FAKE_CHILD_PID", str(tmp_path / "child.pid"))
    st_config.set_option("server.address", "127.0.0.1")
    st.cache_data.clear()
    return out, vault, tmp_path


def login(at):
    """The dashboard has no token screen: it opens straight away on 127.0.0.1."""
    return at.run()


def app():
    return AppTest.from_file(APP, default_timeout=60)


def goto(at, page):
    at.radio(key="page").set_value(page).run()
    return at


def alive(pid: int) -> bool:
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill(pid: int) -> None:
    if alive(pid):
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.kill(pid, 9)


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def all_text(at) -> str:
    vals = []
    for kind in ("text", "caption", "markdown", "error", "warning", "info", "success", "subheader"):
        vals += [str(e.value) for e in getattr(at, kind)]
    return "\n".join(vals)


# --- U1: defaults from ui/defaults.json, Advanced expander closed ---------------------------

def test_defaults_come_from_the_json_file():
    with open(os.path.join(UI, "defaults.json"), encoding="utf-8") as fh:
        raw = json.load(fh)
    assert raw == {"provider": "gemini", "model": "gemini-3.6-flash", "embedder": "worker", "read_charts": False}
    assert C.load_defaults() == raw


def test_upload_form_shows_only_the_file_and_advanced_is_closed(env):
    at = goto(login(app()), "Upload")
    assert not at.exception
    assert [e.label for e in at.expander] == ["Advanced"]
    assert at.expander[0].proto.expanded is False
    assert at.selectbox(key="w_up_provider").value == "gemini"
    assert at.selectbox(key="w_up_model").value == "gemini-3.6-flash"
    assert at.selectbox(key="w_up_embedder").value == "worker"


def test_ask_form_preselects_defaults_inside_advanced(env):
    out, _, _ = env
    _write_pack(out)
    at = goto(login(app()), "Ask")
    assert not at.exception
    assert "Advanced" in [e.label for e in at.expander]
    assert at.selectbox(key="w_ask_provider").value == "gemini"
    assert at.selectbox(key="w_ask_model").value == "gemini-3.6-flash"
    assert at.selectbox(key="w_ask_embedder").value == "worker"


# --- U2: dev-only providers, Gemini models from config, missing key -----------------------------

def test_fake_and_hash_hidden_unless_ui_dev(monkeypatch):
    monkeypatch.delenv("UI_DEV", raising=False)
    assert C.provider_options() == ("gemini", "offline", "ollama")
    assert C.embedder_options() == ("worker",)
    monkeypatch.setenv("UI_DEV", "1")
    assert "fake" in C.provider_options() and "hash" in C.embedder_options()


def test_gemini_models_come_from_config_and_ollama_is_labelled():
    models = C.gemini_models()
    assert "gemini-3.8-flash" in models and C.flash_lite_model() in models
    assert "lite" in C.flash_lite_model()
    assert C.provider_label("ollama") == "Ollama (small tickets only)"
    assert C.provider_label("offline") == "Offline (our own server)"


def test_helium_is_a_choice_and_no_other_run_uses_it():
    cfg = C.load_json(C.LLM_CONFIG)
    assert C.gemini_models()["gemini-helium"] == "live_helium"
    assert C.load_defaults()["model"] != "gemini-helium"
    assert [p for p, v in cfg["profiles"].items() if "gemini-helium" in v["chain"]] == ["live_helium"]


def test_upload_dropdowns_have_no_dev_options_and_the_free_tier_note(env):
    at = goto(login(app()), "Upload")
    assert at.selectbox(key="w_up_provider").options == ["Gemini", "Offline (our own server)", "Ollama (small tickets only)"]
    assert at.selectbox(key="w_up_embedder").options == ["worker"]
    assert C.FREE_TIER_NOTE == ("Free tier: about 20 calls a day on this model. "
                                "Use Advanced to pick Flash-Lite for testing.")
    assert C.FREE_TIER_NOTE in all_text(at)


def test_missing_gemini_key_is_a_clear_error_and_no_fallback(env, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(C, "gemini_key_present", lambda: False)
    at = goto(login(app()), "Upload")
    assert any("GEMINI_API_KEY" in e.value for e in at.error)
    assert at.button(key="up_start").disabled
    sha = C.save_eml(b"From: a@b.test\r\n\r\nhello\r\n")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        C.start_answer_job(sha, "gemini", "worker", model="gemini-3.8-flash")


def test_gemini_job_passes_its_profile_and_allows_fallback(env):
    sha = C.save_eml(b"From: a@b.test\r\n\r\nhello\r\n")
    job = C.start_answer_job(sha, "gemini", "worker", model="gemini-3.8-flash", file_name="t.eml", size=20)
    try:
        assert job["cmd_profile"] == C.gemini_models()["gemini-3.8-flash"]
        assert job["no_fallback"] is False
    finally:
        C.stop_job(job, write_record=False)
    job_nf = C.start_answer_job(sha, "gemini", "worker", model="gemini-3.8-flash", file_name="t.eml",
                                size=20, allow_fallback=False)
    try:
        assert job_nf["no_fallback"] is True
    finally:
        C.stop_job(job_nf, write_record=False)


# --- U3: state survives a page switch --------------------------------------------------------------

def test_choices_and_last_upload_survive_a_page_switch(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "quick")
    at = goto(login(app()), "Upload")
    at.selectbox(key="w_up_model").set_value(C.flash_lite_model()).run()
    sha = C.save_eml(b"From: a@b.test\r\n\r\nhello\r\n")
    at.session_state["job"] = C.start_answer_job(sha, "gemini", "worker", model=C.flash_lite_model(),
                                                 file_name="ticket.eml", size=21)
    goto(at, "Runs")
    goto(at, "Upload")
    assert at.selectbox(key="w_up_model").value == C.flash_lite_model()
    t = all_text(at)
    assert "Last upload: ticket.eml, 21 bytes, started" in t


def test_ask_ticket_survives_a_page_switch(env):
    out, _, _ = env
    other = "22222222-2222-4333-8444-555555555555"
    _write_pack(out)
    _write_pack(out, ticket=other)
    at = goto(login(app()), "Ask")
    at.selectbox(key="w_ask_ticket").set_value(other).run()
    goto(at, "Runs")
    goto(at, "Ask")
    assert at.selectbox(key="w_ask_ticket").value == other


# --- U4: running job shows its own parameters -------------------------------------------------------

def test_running_panel_shows_the_job_record_not_the_widgets(env):
    sha = C.save_eml(b"From: a@b.test\r\n\r\nhello\r\n")
    job = C.start_answer_job(sha, "gemini", "worker", model="gemini-3.8-flash", file_name="x.eml", size=20)
    try:
        at = goto(login(app()), "Upload")
        at.selectbox(key="w_up_model").set_value(C.flash_lite_model()).run()
        at.session_state["job"] = job
        at.run()
        assert ("Running: file x.eml, provider gemini, model gemini-3.8-flash, embedder worker"
                in all_text(at))
    finally:
        C.stop_job(job, write_record=False)


# --- U5: transient Gemini error -> explicit retry on Flash-Lite ---------------------------------------

def test_transient_error_offers_an_explicit_flash_lite_retry(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "transient")
    sha = C.save_eml(b"From: a@b.test\r\n\r\nhello\r\n")
    job = C.start_answer_job(sha, "gemini", "worker", model="gemini-3.8-flash", file_name="x.eml", size=20)
    assert C.wait_job(job, 30) == 1
    assert C.transient_error(C.job_log(job)) == "Gemini HTTP 503 (transient)"
    at = goto(login(app()), "Upload")
    at.session_state["job"] = job
    at.run()
    assert any("Gemini HTTP 503 (transient)" in e.value for e in at.error)
    jobs_before = os.listdir(os.path.join(os.environ["UI_VAULT"], "jobs"))
    at.run()                                                     # never automatic
    assert os.listdir(os.path.join(os.environ["UI_VAULT"], "jobs")) == jobs_before
    at.button(key="retry_flash_lite").click().run()
    new = at.session_state["job"]
    assert new["job_id"] != job["job_id"] and new["model"] == C.flash_lite_model()
    rec = C.load_job(new["job_id"])
    assert [a["model"] for a in rec["attempts"]] == ["gemini-3.8-flash", C.flash_lite_model()]
    C.wait_job(new, 30)


# --- U6: stop only this job's process tree, confirm first, stopped.json --------------------------------

def test_stop_job_kills_its_tree_only_and_records_cancelled(env, monkeypatch):
    _, _, tmp = env
    calls = []
    monkeypatch.setattr(C, "backend", lambda args, timeout=120.0: calls.append(args) or {"ok": True})
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    sha = C.save_eml(b"From: a@b.test\r\n\r\nhello\r\n")
    job = C.start_answer_job(sha, "gemini", "worker", model="gemini-3.8-flash", file_name="x.eml", size=20)
    try:
        assert wait_for(lambda: os.path.isfile(tmp / "child.pid") and (tmp / "child.pid").read_text())
        child = int((tmp / "child.pid").read_text())
        assert wait_for(lambda: "build:" in C.parse_progress(C.job_log(job))["events"][-1]["event"])
        at = goto(login(app()), "Upload")
        at.session_state["job"] = job
        at.run()
        at.button(key="stop_job").click().run()
        assert alive(job["pid"])                                 # asks first
        at.button(key="stop_confirm").click().run()
        assert wait_for(lambda: not alive(job["pid"]))
        assert wait_for(lambda: not alive(child))
        assert alive(bystander.pid)                              # a different process is untouched
        rec = C.load_job(job["job_id"])
        assert rec["status"] == "cancelled" and "finished_at" in rec
        assert calls and calls[-1][0] == "stop"
        a = calls[-1]
        assert a[a.index("--ticket") + 1] == TICKET and a[a.index("--run") + 1] == RUN
        assert a[a.index("--stage") + 1] == "build: chunks, embeddings, storage, checks"
        assert a[a.index("--reason") + 1] == "cancelled by user"
    finally:
        kill(bystander.pid)
        kill(job["pid"])


def test_backend_stop_writes_stopped_json_and_latest(tmp_path):
    if not os.path.isfile(C.PIPELINE_PY):
        pytest.skip("pipeline .venv not present")
    out = tmp_path / "out"
    (out / TICKET / RUN).mkdir(parents=True)
    p = subprocess.run([C.PIPELINE_PY, "-I", C.BACKEND_SCRIPT, "stop", "--ticket", TICKET, "--run", RUN,
                        "--stage", "build: done", "--reason", "cancelled by user", "--out-root", str(out),
                        "--user", "x"], capture_output=True, text=True, timeout=120, env=C.child_env())
    assert "UIJSON:" in p.stdout, p.stderr[-2000:]
    rec = json.loads((out / TICKET / RUN / "stopped.json").read_text(encoding="utf-8"))
    assert rec["stage"] == "build: done" and rec["reason"] == "cancelled by user"
    assert (out / TICKET / "LATEST").read_text().strip().startswith(RUN)


def test_stop_refuses_a_process_it_did_not_start(env):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        forged = {"job_id": "f" * 32, "kind": "answer", "pid": other.pid, "started": time.time()}
        with pytest.raises(ValueError):
            C.stop_job(forged, write_record=False)
        assert alive(other.pid)
    finally:
        kill(other.pid)


# --- U7: "Open this run" switches to Run view --------------------------------------------------------

def _write_pack(out, ticket=TICKET, run=RUN):
    d = out / ticket / run
    d.mkdir(parents=True)
    doc = {"ticket_id": ticket, "run_id": run, "generated_at": "2026-12-12T12:00:00+00:00", "answers": [],
           "status_counts": {"answered": 0, "partly": 0, "abstain": 0},
           "answer_model": {"provider": "fake", "model": "fake", "fallback": False, "replayed": False}}
    (d / "answers.json").write_text(json.dumps(doc), encoding="utf-8")
    (out / ticket / "LATEST").write_text(run)
    return d


def _finished_job(vault, ticket=TICKET, run=RUN, finished=True) -> dict:
    jobs = vault / "jobs"
    jobs.mkdir(exist_ok=True)
    jid = "a" * 32
    (jobs / f"{jid}.log").write_text("[10:00:00] gate: scan, intake, lanes\n[10:00:05] pack: out\n"
                                     + json.dumps({"ticket": ticket, "run_id": run}, indent=1) + "\n",
                                     encoding="utf-8")
    job = {"job_id": jid, "kind": "answer", "sha": "b" * 64, "provider": "gemini", "model": "gemini-3.8-flash",
           "embedder": "worker", "file_name": "x.eml", "size": 20, "started": time.time() - 100, "pid": 0,
           "status": "finished", "attempts": [{"model": "gemini-3.8-flash"}]}
    if finished:
        job["finished_at"] = job["started"] + 42
    (jobs / f"{jid}.json").write_text(json.dumps(job), encoding="utf-8")
    return job


def test_open_this_run_from_the_finished_job_panel(env):
    out, vault, _ = env
    _write_pack(out)
    job = _finished_job(vault)
    at = goto(login(app()), "Upload")
    at.session_state["job"] = job
    at.run()
    at.button(key="open_finished").click().run()
    assert at.radio(key="page").value == "Run view"
    assert at.session_state["sel"]["run"] == RUN and at.session_state["sel"]["ticket"] == TICKET
    assert not at.exception


def test_open_from_runs_page_and_no_button_without_a_pack(env):
    out, _, _ = env
    _write_pack(out)
    other = "33333333-2222-4333-8444-555555555555"
    (out / other / "20261212T130000Z-def456").mkdir(parents=True)
    stopped = out / "44444444-2222-4333-8444-555555555555" / "20261212T140000Z-aaa111"
    stopped.mkdir(parents=True)
    (stopped / "stopped.json").write_text(json.dumps({"stage": "build: done", "stopped_at": "build: done",
                                                      "reason": "cancelled by user"}), encoding="utf-8")
    at = login(app())
    labels = at.selectbox(key="runs_pick").options

    def pick(part):
        at.selectbox(key="runs_pick").select_index(next(i for i, lbl in enumerate(labels) if part in lbl)).run()
    pick(other)
    assert len([b for b in at.button if b.key == "runs_open"]) == 0
    assert "still running" in all_text(at)
    pick("44444444")
    assert "cancelled by user" in all_text(at) and len([b for b in at.button if b.key == "runs_open"]) == 0
    pick(TICKET)
    at.button(key="runs_open").click().run()
    assert at.radio(key="page").value == "Run view"
    assert at.session_state["sel"]["run"] == RUN


# --- U8: elapsed stops at the recorded end ------------------------------------------------------------

def test_finished_job_elapsed_is_fixed(env):
    out, vault, _ = env
    _write_pack(out)
    job = _finished_job(vault)
    at = goto(login(app()), "Upload")
    at.session_state["job"] = job
    at.run()
    first = [t for t in all_text(at).splitlines() if t.startswith("Elapsed:")]
    time.sleep(5)
    at.run()
    second = [t for t in all_text(at).splitlines() if t.startswith("Elapsed:")]
    assert first == second == ["Elapsed: 42 s (finished)"]


def test_elapsed_end_falls_back_to_the_pack_written_event(env):
    _, vault, _ = env
    job = _finished_job(vault, finished=False)
    e1 = C.job_elapsed(job)
    time.sleep(1.1)
    assert C.job_elapsed(job) == e1


# --- chart reading switch (task 7 review fixes) -----------------------------------------

def test_chart_reading_switch_reaches_the_command_and_survives_a_retry(env, monkeypatch):
    started = []
    monkeypatch.setattr(C, "_start", lambda kind, cmd, meta: started.append((cmd, meta)) or dict(meta, job_id=f"j{len(started)}", kind=kind))
    monkeypatch.setattr(C, "gemini_key_present", lambda: True)
    sha = C.save_eml(b"From: a@example.test\r\nSubject: s\r\n\r\nbody")
    job = C.start_answer_job(sha, "gemini", "hash", model="gemini-3.8-flash", read_charts=True)
    assert "--read-charts" in started[-1][0] and job["read_charts"] is True
    monkeypatch.setattr(C, "load_job", lambda job_id: None)
    monkeypatch.setattr(C, "save_job", lambda rec: None)
    C.retry_job(job)
    assert "--read-charts" in started[-1][0] and "--reuse" in started[-1][0]
    C.start_answer_job(sha, "gemini", "hash", model="gemini-3.8-flash")            # default: off
    assert "--read-charts" not in started[-1][0]
    C.start_answer_job(sha, "fake", "hash", read_charts=True)                       # only for Gemini
    assert "--read-charts" not in started[-1][0]


def test_chart_reading_switch_is_in_advanced_and_off_by_default(env):
    at = goto(login(app()), "Upload")
    assert not at.exception
    (cb,) = [c for c in at.checkbox if c.key == "up_read_charts"]
    assert cb.value is False and "Gemini vision" in cb.label


# --- an Ask that ends without a result says so ----------------------------------------------------------

@pytest.mark.parametrize("script,error", [
    ("import sys; print('Traceback: out of memory'); sys.exit(3)", True),
    ("print('UIJSON:{\\\"stopped\\\": \\\"no model\\\"}')", False)])
def test_an_ask_that_crashes_is_an_error_not_finished(env, monkeypatch, script, error):
    out, _, tmp = env
    _write_pack(out)
    fake = tmp / "fake_backend.py"
    fake.write_text(script.replace('\\"', '"'), encoding="utf-8")
    monkeypatch.setattr(C, "BACKEND_SCRIPT", str(fake))
    job = C.start_ask_job(TICKET, "What is the total?", "gemini", "worker", model="gemini-3.6-flash")
    C.wait_job(job, 30)
    at = goto(login(app()), "Ask")
    at.session_state["ask_job"] = job
    at.run()
    assert not at.exception
    assert any("was not answered" in e.value for e in at.error) is error
    assert ("exit code 3" in all_text(at)) is error
