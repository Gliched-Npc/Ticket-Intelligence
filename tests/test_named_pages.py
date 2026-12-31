"""A question that names a page gets that page's stored text as evidence. Made-up data."""

from __future__ import annotations

import pytest

from test_answering import _chunk
from ticketgate import answering


def _on(cid, page, *, printed=None, kind="paragraph", part="p", pages=12, top=0.0, meta=None):
    return dict(_chunk(cid, f"text of {cid}", kind=kind, page=page, meta=meta), part_id=part, document_pages=pages,
                page_printed=printed, bbox=[0.0, top, 1.0, top + 1])


CHUNKS = {c["chunk_id"]: c for c in [
    _on("low", 12, printed="11", top=50.0), _on("high", 12, printed="11", top=5.0), _on("p1", 1),
    _on("p4", 4, printed="3"), _on("p5", 5, printed="4"), _on("p6", 6, printed="5"),
    _on("whole", 7, kind="table"), _on("row", 7, kind="table_row", meta={"table_chunk_id": "whole"}),
    _on("other-last", 3, part="q", pages=3, printed="3"),
    dict(_on("mail", None, part=None, pages=None), kind="email_message")]}


@pytest.mark.parametrize("text, want", [
    ("Which address is printed on the final page of the attachment?", ["high", "low", "other-last"]),
    ("What does the last PDF page say?", ["high", "low", "other-last"]),
    ("What is on the first page?", ["p1"]),
    ("What is on page 4?", ["p4"]),
    ("What is on PDF page no. 4?", ["p4"]),
    ("What is printed on page 4?", ["p4"]),
    ("What is on printed page 4?", ["p5"]),
    ("Compare pages 4 and 6.", ["p4", "p6"]),
    ("Compare pages 4, 5 and 6.", ["p4", "p5", "p6"]),
    ("See pp. 4-6.", ["p4", "p5", "p6"]),
    ("See p. 5 and page 12", ["p5", "high", "low"]),
    ("What does the table on page 7 show?", ["whole"]),              # the whole table holds its rows
    ("Give the total with its physical PDF page number.", []),
    ("Cite the page. 5 depots closed in 2031.", []),
    ("What is on page 99?", []),
    ("Summarise pages 1-12.", []),                                    # too many to name one place
])
def test_the_pages_a_question_names(text, want):
    assert answering.named_pages(text, CHUNKS, []) == want


def test_text_already_in_the_evidence_is_not_added_again():
    assert answering.named_pages("the final page", CHUNKS, ["high", "other-last"]) == ["low"]


def test_no_final_page_without_a_stored_page_count():
    ch = {"x": dict(_on("x", 12), document_pages=None)}
    assert answering.named_pages("the final page", ch, []) == []
