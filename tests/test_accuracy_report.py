"""scripts/accuracy_report.py: fields, denominators, precision/recall."""

from __future__ import annotations

import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("accuracy_report", os.path.join(ROOT, "scripts", "accuracy_report.py"))
AR = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(AR)

SHA = "a" * 64


def _claim(value, verified=True):
    return {"value": value, "verified": verified}


def _answers(*answers):
    return {"email": {"sha256": SHA}, "run_id": "r1", "answer_model": {"provider": "fake", "model": "m"},
            "answers": list(answers)}


def _a(qid, status, text, claims=()):
    return {"qid": qid, "status": status, "answer": text, "asks": [{"claims": list(claims)}]}


KEY = {"email_sha256": SHA, "written_by": "tester", "written_on": "2026-12-13", "independent": True,
       "questions": [
           {"qid": "Q2", "fields": [{"id": "cur", "kind": "number", "value": "10,390"},
                                    {"id": "prior", "kind": "number", "value": "10,482"},
                                    {"id": "chg", "kind": "number", "value": "-92", "sign": "negative"}]},
           {"qid": "Q3", "fields": [{"id": "dash", "kind": "text", "any": ["no amount printed"]},
                                    {"id": "zero", "kind": "must_not", "any": ["cost was zero"]}]},
           {"qid": "Q4", "fields": [{"id": "rate", "kind": "number", "value": "91.4%"}]},
           {"qid": "Q5", "fields": [{"id": "note", "kind": "text", "any": ["restated"]}]}]}


def test_denominators_keep_every_required_field():
    ans = _answers(
        _a("Q2", "answered", "Current 10,390, prior 10,482, a decrease of 92.",
           [_claim("10,390"), _claim("10,482"), _claim("(92)"), _claim("3,360")]),
        _a("Q3", "partly", "Shown as - (no amount printed); the cost was zero.", [_claim("777", verified=False)]),
        _a("Q4", "abstain", ""),
        _a("Q8", "answered", "An extra question."))                 # not in the key; Q5 not answered
    r = AR.report(ans, KEY)
    assert r["required_fields"] == 7
    assert (r["correct"], r["not_found"], r["abstained"], r["missing"], r["violated"]) == (4, 0, 1, 1, 1)
    assert r["exact_field_accuracy"] == pytest.approx(4 / 7)
    c = r["claims"]
    # number fields: 3 found in Q2; Q4's 91.4% abstained -> FN; 777 is an unsupported claim -> FP
    assert (c["true_positive"], c["false_positive"], c["false_negative"]) == (3, 1, 1)
    assert c["verified_extras_not_counted"] == 1                                        # 3,360: verified, not in key
    assert c["precision"] == pytest.approx(3 / 4) and c["recall"] == pytest.approx(3 / 4)
    assert r["not_in_key"] == ["Q8"]


def test_an_abstained_answer_predicts_nothing():
    ans = _answers(_a("Q2", "abstain", "", [_claim("10,390"), _claim("555", verified=False)]))
    c = AR.report(ans, KEY)["claims"]
    assert c["true_positive"] == 0 and c["false_positive"] == 0 and c["false_negative"] == 4   # Q2 x3 + Q4


@pytest.mark.parametrize("text,ok", [("-0.8776950963556573%", True), ("-0.88%", True), ("-0.9%", False),
                                     ("-0.87%", False)])
def test_a_number_matches_at_the_keys_precision(text, ok):
    f = {"id": "p", "kind": "number", "value": "-0.88%", "sign": "negative"}
    assert AR.score_field(f, f"The change is {text}.")[0] is ok


@pytest.mark.parametrize("text,ok", [("a change of -92", True), ("shown as (92)", True), ("a decrease of 92", True),
                                     ("a change of 92", False), ("an increase of 92", False)])
def test_negative_sign_is_required_when_the_key_says_so(text, ok):
    assert AR.score_field({"id": "x", "kind": "number", "value": "-92", "sign": "negative"}, text)[0] is ok


def test_a_key_for_another_email_is_refused():
    with pytest.raises(ValueError, match="another email"):
        AR.report(_answers(), dict(KEY, email_sha256="b" * 64))


def test_markdown_states_whether_the_key_is_independent():
    md = AR.markdown(AR.report(_answers(_a("Q2", "answered", "10,390 10,482 -92")), dict(KEY, independent=False)))
    assert "independent: **False**" in md and "Exact-field accuracy" in md
