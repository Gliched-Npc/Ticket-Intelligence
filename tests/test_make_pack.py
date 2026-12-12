"""Task 9: scripts/make_pack.py builds the submission pack from existing files.

Synthetic run folder and pack pages in tmp_path; no network, no database.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("make_pack", os.path.join(ROOT, "scripts", "make_pack.py"))
MP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(MP)

USER = "Zorblax"
WIN_PATH = "C:" + "\\Users\\" + USER + "\\proj\\work\\extract_run"
FAKE_KEY = "AI" + "za" + "Sy" + "A" * 33


def _run_dir(tmp_path, answers_extra: dict | None = None) -> str:
    run = tmp_path / "out" / "t1" / "20260101T000000Z-abc123"
    (run / "pages").mkdir(parents=True, exist_ok=True)
    answers = {"ticket_id": "t1", "run_id": "20260101T000000Z-abc123",
               "frozen_runs": {WIN_PATH: {"verified_files": 3}}, "note": f"built by {USER}",
               "email": {"path": "test_email/x.eml", "sha256": "ab" * 32},
               "build_run_dir": "work\\index_runs\\t1-20260101T000000Z"}
    if answers_extra is not None:
        answers.update(answers_extra)
    (run / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
    (run / "answers.md").write_bytes(b"# Answers\r\nQ1 (answered)\r\n")
    (run / "review.md").write_text("# Review\n", encoding="utf-8")
    (run / "retrieval_receipts.json").write_text(json.dumps({"receipts": []}), encoding="utf-8")
    (run / "pages" / "x_p001.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    return str(run)


def _src_dir(tmp_path) -> str:
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    for name in MP.REQUIRED_DOCS:
        (src / name).write_text(f"# {name}\n\nSee `POSTGRES_PASSWORD` in .env.example.\n", encoding="utf-8")
    return str(src)


def _build(tmp_path, **kw):
    run = kw.pop("run", None) or _run_dir(tmp_path)
    out = str(tmp_path / "submission")
    zp = str(tmp_path / "submission_x.zip")
    return MP.build(run, _src_dir(tmp_path), out, zp, words=[USER], **kw), out, zp


def test_pack_layout_manifest_and_zip(tmp_path):
    summary, out, zp = _build(tmp_path)
    files = set(MP._files(out))
    assert {"README.md", "answers/answers.md", "answers/answers.json", "answers/review.md",
            "answers/review_by_human.md", "receipts/retrieval_receipts.json", "runbook.md",
            "MANIFEST.sha256"} <= files
    assert not any(f.startswith("answers/pages/") for f in files)          # page images off by default
    assert "receipts/identifier_rereads.json" not in files                 # optional file absent in run

    lines = open(os.path.join(out, "MANIFEST.sha256"), encoding="utf-8").read().splitlines()
    listed = {}
    for line in lines:
        digest, rel = line.split("  ", 1)
        listed[rel] = digest
    assert set(listed) == files - {"MANIFEST.sha256"}
    for rel, digest in listed.items():
        with open(os.path.join(out, rel), "rb") as fh:
            assert hashlib.sha256(fh.read()).hexdigest() == digest

    with zipfile.ZipFile(zp) as zf:
        names = set(zf.namelist())
        assert names == {f"submission/{f}" for f in files}
        assert all(i.date_time == MP.ZIP_TIME for i in zf.infolist())
    assert summary["files"] == len(files) and summary["page_images"] == 0


def test_paths_user_scrubbed_lf_and_json_still_valid(tmp_path):
    _, out, _ = _build(tmp_path)
    raw = open(os.path.join(out, "answers", "answers.json"), "rb").read()
    text = raw.decode("utf-8")
    assert USER not in text and "C:" not in text
    obj = json.loads(text)
    assert MP.PATH_MARK in obj["frozen_runs"]
    assert obj["email"]["path"] == "test_email/x.eml"                     # relative paths kept
    assert obj["build_run_dir"] == "work\\index_runs\\t1-20260101T000000Z"   # not mistaken for UNC
    assert open(os.path.join(out, "answers", "answers.md"), "rb").read() == b"# Answers\nQ1 (answered)\n"
    assert MP.check_pack(out, [USER]) == []


def test_unchanged_json_keeps_its_bytes(tmp_path):
    run = _run_dir(tmp_path)
    _, out, _ = _build(tmp_path, run=run)
    assert (open(os.path.join(out, "receipts", "retrieval_receipts.json"), "rb").read()
            == open(os.path.join(run, "retrieval_receipts.json"), "rb").read())


def test_page_images_only_with_flag(tmp_path):
    summary, out, _ = _build(tmp_path, with_page_images=True)
    assert summary["page_images"] == 1
    assert "answers/pages/x_p001.png" in MP._files(out)


def test_key_shaped_string_refuses_and_removes_the_pack(tmp_path):
    run = _run_dir(tmp_path, {"leak": f"key {FAKE_KEY}"})
    with pytest.raises(MP.PackError, match="key-shaped"):
        _build(tmp_path, run=run)
    assert not os.path.exists(tmp_path / "submission")
    assert not os.path.exists(tmp_path / "submission_x.zip")


def test_password_value_refused_but_the_name_alone_is_allowed(tmp_path):
    assert MP.problems_in_text("a.md", "set `POSTGRES_PASSWORD` in .env", []) == []
    assert MP.problems_in_text("a.md", "POSTGRES_PASSWORD=<generated>", []) == []
    assert MP.problems_in_text("a.md", "POSTGRES_PASSWORD=hunter2hunter2", []) != []
    assert MP.problems_in_text("a.json", '{"db_password": "hunter2"}', []) != []


def test_file_over_5_mb_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(MP, "MAX_BYTES", 10)
    with pytest.raises(MP.PackError, match="over 5 MB"):
        _build(tmp_path)


def test_forbidden_names():
    for bad in ("x.eml", "answers/Financial.pdf", ".env", "a/.env.local", "work/extract_run/x.json",
                "vectors.npy"):
        assert MP.forbidden_name(bad), bad
    for ok in ("answers/answers.json", "runbook.md", "answers/pages/p1.png", "network.md"):
        assert not MP.forbidden_name(ok), ok


def test_missing_required_files_refused(tmp_path):
    run = _run_dir(tmp_path)
    os.remove(os.path.join(run, "review.md"))
    with pytest.raises(MP.PackError, match="review.md"):
        MP.build(run, _src_dir(tmp_path), str(tmp_path / "s"), str(tmp_path / "s.zip"), words=[])


def test_refuses_to_replace_a_folder_that_is_not_a_pack(tmp_path):
    out = tmp_path / "submission"
    out.mkdir()
    (out / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(MP.PackError, match="refusing"):
        MP.build(_run_dir(tmp_path), _src_dir(tmp_path), str(out), str(tmp_path / "z.zip"), words=[])
    assert (out / "keep.txt").exists()


def test_rebuild_over_an_existing_pack(tmp_path):
    _build(tmp_path)
    summary, out, _ = _build(tmp_path)
    assert os.path.exists(os.path.join(out, "MANIFEST.sha256")) and summary["files"] > 0
