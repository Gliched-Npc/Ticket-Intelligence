"""The model is told how many pages an attachment has, from the stored count. Made-up data."""

from __future__ import annotations

import pytest

from test_answering import _ans, _asks, _chunk, _claim, _pack, _verify
from ticketgate import answer as A


def _paged(cid="p", pages=12, page=12):
    return dict(_chunk(cid, "Write to depots@example.test", page=page), document_pages=pages)


def test_the_page_count_is_in_the_evidence_only_when_stored():
    unpaged = dict(_chunk("w", "No pages here"), page_physical=None, page_printed=None, document_pages=3)
    _, prompt = _pack([_paged(), _chunk("n", "count not known"), dict(_paged("z"), document_pages=None), unpaged])
    ev = A.parse_data_block(prompt)["evidence"]
    assert [e["pages_in_attachment"] if "pages_in_attachment" in e else None for e in ev] == [12, None, None, None]
    assert "pages_in_attachment" not in prompt.split("DATA (one JSON")[0]


def test_a_guessed_page_number_is_not_given_as_printed():
    _, prompt = _pack([dict(_paged(), page_number_guessed=True), dict(_paged("z"), page_number_guessed=False), _paged("y")])
    assert [e["page_printed"] for e in A.parse_data_block(prompt)["evidence"]] == [None, "12", "12"]


@pytest.mark.parametrize("value, guessed, ok", [
    ("printed page 11", True, False), ("printed page 11", False, True), ("physical page 12", True, True)])
def test_a_guessed_page_number_is_not_confirmed_as_printed(value, guessed, ok):
    pack, prompt = _pack([dict(_paged(), page_printed="11", page_number_guessed=guessed)])
    text = f"The address is on {value}."
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=["C1"], asks=_asks(
        _claim("C1", "", text, value, value_type="page"))))
    assert a["asks"][0]["claims"][0]["verified"] is ok, a["flags"]


@pytest.mark.parametrize("value, text, ok", [
    ("page 12 of 12", "The address is on page 12 of 12.", True),
    ("physical 12 of 12", "The address is on the last page of the 12-page attachment.", True),
    ("12", "The attachment has 12 pages; the address is on page 12/12.", True),
    ("page 12 of 15", "The address is on the final page.", False),
    ("12", "The address is on page 12 of 15.", False),
    ("page 11 of 12", "The address is on page 11 of 12.", False),
    ("12", "The address of the 12 depots, 15 pages.", False)])
def test_page_n_of_the_page_count_is_checked(value, text, ok):
    pack, prompt = _pack([_paged()])
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=["C1"], asks=_asks(
        _claim("C1", "", text, value, value_type="page"))))
    assert a["asks"][0]["claims"][0]["verified"] is ok, a["flags"]
    assert (a["status"] == "answered") is ok, a["flags"]


def test_a_page_count_that_is_not_stored_is_not_confirmed():
    pack, prompt = _pack([_chunk("n", "x", page=12)])
    (a,) = _verify(pack, prompt, _ans(answer="Page 12 of 12.", citations=["C1"], asks=_asks(
        _claim("C1", "", "Page 12 of 12.", "page 12 of 12", value_type="page"))))
    assert a["status"] == "abstain"


def test_the_count_in_a_text_claim_and_in_the_answer():
    pack, prompt = _pack([_paged()])
    text = "The address on the final page (page 12 of 12 pages) is depots@example.test."
    (a,) = _verify(pack, prompt, _ans(answer=text, citations=["C1"], asks=_asks(
        _claim("C1", "depots@example.test", text, "depots@example.test", value_type="text"))))
    assert a["status"] == "answered" and a["numbers_unsupported"] == [], a["flags"]
