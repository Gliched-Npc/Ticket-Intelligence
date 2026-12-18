"""Task 8 'Document issues' panel helpers (ui/core.py): whitelists and crops."""

from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "ui")
if UI not in sys.path:
    sys.path.insert(0, UI)

import core as C  # noqa: E402

KEY = "0123456789abcdef"


def _issue(**kw):
    i = {"key": KEY, "type": "conflict", "class": "source_inconsistency", "summary": "a\x1b[31m vs b",
         "class_reason": "both spots read the same", "match": "exact",
         "evidence": [{"source": "text", "raw": "0.2%", "context": "rose by 0.2%", "crop": f"quality/{KEY}_0.png",
                       "location": {"page_physical": 18, "page_printed": "17"}},
                      {"source": "figure", "raw": "0.4%", "context": "0.4%", "crop": "../../etc/passwd",
                       "location": {"page_physical": "18"}}],
         "readings": [{"spot": 0, "stored": "0.2%", "outcome": "same",
                       "reads": [{"reader": "text_layer", "text": "0.2%"}, {"reader": "ocr", "error": "boom"}]}]}
    i.update(kw)
    return i


def _run(tmp_path, issues, png=True):
    (tmp_path / "quality").mkdir()
    (tmp_path / "quality_issues.json").write_text(json.dumps({"n_facts": 7, "seconds": 1.5, "issues": issues}))
    if png:
        (tmp_path / "quality" / f"{KEY}_0.png").write_bytes(C.PNG_SIG + b"x")
    return str(tmp_path)


def test_quality_view_whitelists(tmp_path):
    d = _run(tmp_path, [_issue(), _issue(type="made_up"), _issue(**{"class": "nope"}), "junk"])
    q = C.quality_view(d)
    assert q["n_facts"] == 7 and len(q["issues"]) == 1
    i = q["issues"][0]
    assert i["summary"] == "a\x1b[31m vs b"  # shown via st.text only
    assert [e["crop_id"] for e in i["evidence"]] == [f"{KEY}_0.png", None]
    assert i["evidence"][1]["page"] is None  # a non-int page is not shown as one
    assert [r["read"] for r in i["readings"]] == ["0.2%", "error: boom"]
    assert q["counts"] == [{"type": "conflict", "class": "source_inconsistency", "issues": 1}]


def test_quality_view_none_without_record(tmp_path):
    assert C.quality_view(str(tmp_path)) is None


def test_quality_crop_only_from_run_quality_folder(tmp_path):
    d = _run(tmp_path, [_issue()])
    assert C.quality_crop_bytes(d, f"{KEY}_0.png").startswith(C.PNG_SIG)
    for bad in ["../quality_issues.json", f"{KEY}_0.jpg", "x.png", f"{KEY}_1.png"]:
        with pytest.raises(C.UnsafePath):
            C.quality_crop_bytes(d, bad)
    (tmp_path / "quality" / f"{KEY}_2.png").write_bytes(b"not a png")
    with pytest.raises(C.UnsafePath):
        C.quality_crop_bytes(d, f"{KEY}_2.png")
