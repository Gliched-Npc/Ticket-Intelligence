"""scripts/ingest_batch.py with fakes for the gate, the database lookups,
extraction and the build: no clamd, no database, no LLM.

A batch of four emails: a GREEN one, one that fails in extraction, a RED one
and a byte-identical copy of the GREEN one. The failure does not stop the
batch, RED stops at the gate with its stop record, the copy is skipped.
"""

from __future__ import annotations

import importlib.util
import json
import os
import uuid

import pytest

from conftest import PROJECT_ROOT


def _load():
    spec = importlib.util.spec_from_file_location(
        "ingest_batch_t", os.path.join(PROJECT_ROOT, "scripts", "ingest_batch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Conn:
    def close(self):
        pass


@pytest.fixture
def fake(monkeypatch, tmp_path):
    IB = _load()
    # tickets: sha -> [(ticket, lane)] newest first; body: ticket -> email text
    st = {"tickets": {}, "body": {}, "built": set(), "gated": [], "fail": {"BOOM"}, "fresh": [], "checked": []}

    def gate_record(eml, user, database, out_dir):
        body = open(eml, encoding="utf-8").read()
        lane = "RED" if "RED" in body else "GREEN"
        tid = str(uuid.uuid4())
        st["tickets"].setdefault(IB.AT.sha256_file(eml), []).insert(0, (tid, lane))
        st["gated"].append(os.path.basename(eml))
        st["body"][tid] = body
        g = {"ticket_id": tid, "ticket_lane": lane, "part_lanes": {"p1": [lane, []]}}
        with open(os.path.join(out_dir, "gate.json"), "w", encoding="utf-8") as fh:
            json.dump(g, fh)
        return g

    def route_extraction(conn, user, ticket, tk, reused, budget, fresh=False):
        if any(w in st["body"][ticket] for w in st["fail"]):
            raise RuntimeError("extraction broke")
        st["fresh"].append(fresh)
        return {}, []

    def run_build(ticket, user, database, frozen, embedder):
        st["built"].add(ticket)
        return f"build-{ticket[:8]}", {"m2_model": {"p1": {"n_pages": 3}, "email": {"n_pages": None}}}

    monkeypatch.setattr(IB.db, "settings", lambda *a: {"database": "fake"})
    monkeypatch.setattr(IB.db, "connect", lambda *a, **k: _Conn())
    monkeypatch.setattr(IB, "stored_tickets", lambda app, user, sha: list(st["tickets"][sha])
                        if sha in st["tickets"] else [])
    monkeypatch.setattr(IB.AT, "find_reusable", lambda app, conn, user, sha: next(
        (t for t, lane in st["tickets"][sha] if lane == "GREEN" and t in st["built"]), None)
        if sha in st["tickets"] else None)
    monkeypatch.setattr(IB.AT, "gate_record", gate_record)
    monkeypatch.setattr(IB.R, "load_ticket", lambda app, user, ticket: {"parts": [], "part_release": {}})

    def validate_document(conn, app, user, ticket, build_id, out_dir, part_release, runs):
        st["checked"].append(build_id)
        if "BADCHECK" in st["body"][ticket]:
            return {"status": "failed", "reason": "RuntimeError: reader broke", "issues": []}
        return {"status": "complete", "issues": [{}], "counts": {"arithmetic": 1}}

    monkeypatch.setattr(IB.AT, "route_extraction", route_extraction)
    monkeypatch.setattr(IB.AT, "run_build", run_build)
    monkeypatch.setattr(IB.AT, "validate_document", validate_document)
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "a_green.eml").write_text("green email", encoding="utf-8")
    (inbox / "b_boom.eml").write_text("BOOM email", encoding="utf-8")
    (inbox / "c_red.eml").write_text("RED email", encoding="utf-8")
    (inbox / "d_copy.eml").write_text("green email", encoding="utf-8")     # same bytes as a_green
    return IB, st, inbox, tmp_path / "out"


def _run(IB, inbox, out, *extra):
    rc = IB.main(["--folder", str(inbox), "--out-root", str(out), "--embedder", "hash", *extra])
    bdir = max(os.listdir(out / "_batch"), key=lambda d: os.path.getmtime(out / "_batch" / d))
    doc = json.load(open(out / "_batch" / bdir / "summary.json", encoding="utf-8"))
    return rc, doc, out / "_batch" / bdir


def test_batch_green_red_duplicate_and_a_failure(fake):
    IB, st, inbox, out = fake
    rc, doc, bdir = _run(IB, inbox, out)
    by = {e["file"]: e for e in doc["emails"]}
    assert [e["file"] for e in doc["emails"]] == ["a_green.eml", "b_boom.eml", "c_red.eml", "d_copy.eml"]
    assert by["a_green.eml"]["status"] == "stored" and by["a_green.eml"]["lane"] == "GREEN"
    assert by["a_green.eml"]["pages"] == 3 and by["a_green.eml"]["build_id"].startswith("build-")
    assert by["b_boom.eml"]["status"] == "failed" and by["b_boom.eml"]["stage"] == "extraction"
    assert "extraction broke" in by["b_boom.eml"]["reason"]
    assert by["c_red.eml"]["status"] == "stopped" and by["c_red.eml"]["lane"] == "RED"
    assert by["c_red.eml"]["build_id"] is None                    # RED is never extracted or built
    assert by["d_copy.eml"]["status"] == "skipped" and by["d_copy.eml"]["ticket"] == by["a_green.eml"]["ticket"]
    assert st["gated"] == ["a_green.eml", "b_boom.eml", "c_red.eml"]   # the copy never reaches the gate
    assert doc["counts"] == {"stored": 1, "failed": 1, "stopped": 1, "skipped": 1}
    # the document checks run once, on the stored build only (not RED, not the failure, not the copy)
    assert st["checked"] == [by["a_green.eml"]["build_id"]]
    assert by["a_green.eml"]["issues"] == {"arithmetic": 1} and "issues" not in by["c_red.eml"]
    assert rc == 1                                                # a failure shows in the exit code
    # the RED stop is recorded like answer_ticket's: out/<ticket>/LATEST -> stopped.json
    red_root = out / by["c_red.eml"]["ticket"]
    run = (red_root / "LATEST").read_text(encoding="utf-8").strip()
    assert json.load(open(red_root / run / "stopped.json", encoding="utf-8"))["stage"] == "gate"
    assert (red_root / run / "gate.json").is_file()
    # the failure is recorded in its own folder; the summary has every email
    assert any((bdir / d / "stopped.json").is_file() for d in os.listdir(bdir) if d.startswith("002-"))
    md = (bdir / "summary.md").read_text(encoding="utf-8")
    assert all(f in md for f in by) and "stopped 1" in md and "arithmetic 1" in md


def test_second_run_skips_stored_and_builds_a_ticket_left_without_a_build(fake):
    IB, st, inbox, out = fake
    _run(IB, inbox, out)
    st["fail"] = set()
    gated = list(st["gated"])
    rc, doc, _ = _run(IB, inbox, out)
    by = {e["file"]: e for e in doc["emails"]}
    assert st["gated"] == gated                                   # nothing is gated again
    assert by["a_green.eml"]["status"] == "skipped" and by["c_red.eml"]["status"] == "skipped"
    assert by["c_red.eml"]["lane"] == "RED"
    assert by["b_boom.eml"]["status"] == "stored" and "not gated again" in by["b_boom.eml"]["note"]
    assert rc == 0


def test_reprocess_reextracts_stored_green_only(fake):
    IB, st, inbox, out = fake
    st["fail"] = set()
    _run(IB, inbox, out)
    st["fresh"].clear()
    _, doc, _ = _run(IB, inbox, out, "--reprocess")
    by = {e["file"]: e for e in doc["emails"]}
    assert by["a_green.eml"]["status"] == "reprocessed" and by["d_copy.eml"]["status"] == "reprocessed"
    assert by["c_red.eml"]["status"] == "skipped"                 # RED is never read, not even again
    assert st["fresh"] and all(st["fresh"])


def test_force_gates_again(fake):
    IB, st, inbox, out = fake
    st["fail"] = set()
    _run(IB, inbox, out)
    n = len(st["gated"])
    _, doc, _ = _run(IB, inbox, out, "--force")
    assert len(st["gated"]) == n + 4 and doc["counts"]["stored"] == 3


def test_supersede_moves_a_frozen_run_and_refuses_one_outside(monkeypatch, tmp_path):
    IB = _load()
    runs, sup = tmp_path / "extract_runs", tmp_path / "superseded"
    (runs / "abc").mkdir(parents=True)
    (runs / "abc" / "FROZEN.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(IB.AT, "RUNS_DIR", str(runs))
    monkeypatch.setattr(IB.AT, "SUPERSEDED_DIR", str(sup))
    dest = IB.AT.supersede_run(str(runs / "abc"))
    assert not (runs / "abc").exists() and os.path.isfile(os.path.join(dest, "FROZEN.json"))
    (tmp_path / "legacy").mkdir()
    with pytest.raises(SystemExit, match="outside"):
        IB.AT.supersede_run(str(tmp_path / "legacy"))


def test_a_failed_document_check_is_recorded_and_the_email_still_stored(fake):
    IB, st, inbox, out = fake
    for f in os.listdir(inbox):
        os.remove(inbox / f)
    (inbox / "x.eml").write_text("BADCHECK email", encoding="utf-8")
    rc, doc, bdir = _run(IB, inbox, out)
    e = doc["emails"][0]
    assert e["status"] == "stored" and e["issues"] == "check failed: RuntimeError: reader broke"
    assert rc == 0
    assert "check failed" in (bdir / "summary.md").read_text(encoding="utf-8")
