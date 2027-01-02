"""Task 8 step 6: document issues reach the prompt, the answers and the review file."""

from __future__ import annotations

from ticketgate import answer as A
from ticketgate import quality as QI


def _chunks():
    base = {"page_physical": 3, "page_printed": "2", "quality_class": "GREEN", "text": "t", "bbox": None}
    return {"tbl": dict(base, kind="table", meta={}),
            "r1": dict(base, kind="table_row", meta={"table_chunk_id": "tbl"}),
            "r2": dict(base, kind="table_row", meta={"table_chunk_id": "tbl"}),
            "p": dict(base, kind="paragraph", meta={})}


ISSUE = {"key": "k1", "type": "arithmetic", "class": "source_inconsistency", "summary": "total 10 but rows add to 9",
         "chunk_ids": ["r1"], "evidence": []}


def test_table_issue_touches_every_row_and_the_table():
    idx = QI.chunk_index([ISSUE], _chunks())
    assert set(idx) == {"tbl", "r1", "r2"}


def test_annotated_chunks_reach_the_prompt_and_originals_stay():
    ch = _chunks()
    out = QI.annotate_chunks(ch, [ISSUE])
    assert "quality_issues" not in ch["r2"]["meta"]
    e = A.chunk_label_text(out["r2"])
    assert e["known_source_issues"] == [QI.issue_line(ISSUE)]
    assert "known_source_issues" not in A.chunk_label_text(out["p"])


def test_flag_never_downgrades():
    answers = [{"status": "answered", "flags": [], "citation_details": [{"chunk_id": "r2"}]},
               {"status": "answered", "flags": [], "citation_details": [{"chunk_id": "p"}]}]
    assert QI.flag_answers(answers, [ISSUE], _chunks()) == 1
    assert answers[0]["status"] == "answered" and answers[0]["document_issues"] == ["k1"]
    assert any(f.startswith("document issue:") for f in answers[0]["flags"])
    assert answers[1]["flags"] == []


def test_an_issue_is_listed_once_and_another_one_is_kept():
    other = dict(ISSUE, key="k2", summary=ISSUE["summary"] + " and 7")
    a = {"status": "partly", "flags": ["not told: A1: " + ISSUE["summary"]], "citation_details": [{"chunk_id": "r2"}]}
    QI.flag_answers([a], [ISSUE, other], _chunks())
    assert a["flags"][1:] == ["document issue: " + QI.issue_line(other)] and a["document_issues"] == ["k1", "k2"]


def test_review_section():
    lines = QI.review_lines([ISSUE])
    assert "| arithmetic | source_inconsistency | 1 |" in lines
    assert QI.review_lines([]) == ["No document issues found."]
