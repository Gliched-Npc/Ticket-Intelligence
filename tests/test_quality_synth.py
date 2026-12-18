"""Task 8 step 7: one freshly generated synthetic report (a new seed each run)
and its injected variants, through the real pipeline (fake clamd, native text
layer, hash-embedder build) and the document checks. The clean twin must give
no issue; every issue raised on a variant must be the injected one (or its
stated consequence). The seed is printed so a failure can be replayed:

    .venv/Scripts/python -I tests/quality_synth.py --bases 1 --seed <seed> --out <dir>
"""

from __future__ import annotations

import os

import quality_synth as QS

from conftest import TEST_DATABASE


def test_generator_injects_one_issue_and_keeps_the_twin_clean():
    b = QS.base(12345)
    clean, none = QS.render(b)
    assert none is None and clean.startswith(b"%PDF")
    for inj in QS.INJECT:
        pdf, truth = QS.render(b, inj)
        assert truth["type"] == inj and pdf != clean
    assert QS.render(b)[0] == clean                      # same seed, same report


def test_score_counts_hits_consequences_and_false_alarms():
    cases = [{"name": "a", "truth": None, "pages": 3, "issues": [{"type": "date", "pages": [1], "summary": "x"}]},
             {"name": "b", "truth": {"type": "arithmetic", "page": 2, "also": ["conflict"]}, "pages": 3,
              "issues": [{"type": "arithmetic", "pages": [2], "summary": "y"},
                         {"type": "conflict", "pages": [1, 2], "summary": "z"}]}]
    s = QS.score(cases)
    assert s["per_type"]["arithmetic"]["recall"] == 1.0 and s["per_type"]["arithmetic"]["precision"] == 1.0
    assert s["per_type"]["conflict"]["raised"] == 0 and len(s["consequences"]) == 1
    assert len(s["clean_twin_issues"]) == 1 and s["false_alarms_per_100_pages"] == round(100 / 6, 2)


def test_fresh_synthetic_report_through_the_pipeline(pg, tmp_path):
    seed = int.from_bytes(os.urandom(4), "big")
    print(f"synthetic seed {seed}")
    res = QS.evaluate(pg, TEST_DATABASE, 1, seed, str(tmp_path), log=print)
    assert res["clean_twin_issues"] == [], (seed, res["clean_twin_issues"])
    assert res["false_alarms"] == [], (seed, res["false_alarms"])
    found = sum(v["found"] for v in res["per_type"].values())
    assert found >= len(QS.INJECT) - 1, (seed, res["per_type"])     # at most one miss in six
