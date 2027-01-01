"""A conflict needs the same name, year, unit and owner; a sum along a row is no list. A made-up harbour group."""

from __future__ import annotations

import pytest

from test_answering import _chunk
from test_claim_checks import _claim, _run, _table
from ticketgate import completeness as C
from ticketgate import quality as QI
from ticketgate import verify as V


def _hits(row, heading, columns=("2031 Total", "2030 Total"), unit="£m"):
    a_rows = _table([("Net pension assets", ["350", "331"])], ["2031 Total", "2030 Total"], "£m", "Quay pensions")
    b_rows = _table([(row, ["364", "340"])], list(columns), unit, heading, tid="T2")
    claim = _claim("C1", "350", "Net pension assets were £350m in 2031.", "350", "Net pension assets", "2031 Total")
    a, _ = _run([*a_rows, *b_rows], claim)
    return [f for f in a["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)]


def test_the_same_measure_with_another_amount_is_a_conflict():
    assert len(_hits("Net pension assets", "Quay pensions")) == 1
    assert len(_hits("Net pension asset/(Liability)", "Quay pensions")) == 1      # the name differs a little


@pytest.mark.parametrize("row, heading, columns, unit", [
    ("Net pension liabilities paid", "Quay pensions", ("2031 Total", "2030 Total"), "£m"),     # two shared words are not enough
    ("Net pension assets", "Quay pensions", ("2029 Total", "2028 Total"), "£m"),                # another year
    ("Net pension assets", "Quay pensions", ("2031 Total", "2030 Total"), "%"),                 # another unit
    ("Net pension assets", "QPA pensions", ("2031 Total", "2030 Total"), "£m"),                 # another body
    ("Net pension assets", "Quay pensions", ("2031 Medical scheme", "2030 Medical scheme"), "£m"),  # a part, not the total
])
def test_another_name_year_unit_owner_or_column_is_no_conflict(row, heading, columns, unit):
    assert _hits(row, heading, columns, unit) == []


def test_the_owner_of_an_amount_in_brackets_stands_in_the_sentence_before():
    text = "The amount relating\nto QPA is a net asset of £118m. (2030: net asset of £117m)."
    assert V._bodies(V._whole_sentence(text, text.index("£117"))) == {"QPA"}
    assert V._name_stems(V._clause_before("Dock profit in 2030 (£900m, 2031 £950m)", 33, 38)) == {"dock", "profi"}


@pytest.mark.parametrize("other, conflict", [
    ("In 2031 the scheme is a net\npension asset of £117m.", True),                               # the same thing, over two lines
    ("The amount for the scheme of the QPA, recognised in\nfull, is a net pension asset of £117m in 2031.", False),  # its owner on the line above
    ("In 2031 the scheme is a net pension asset per member of £117m.", False),
    ("In 2031 the scheme is a net pension asset per year of £117m.", True),
])
def test_a_sentence_over_two_lines_keeps_its_owner_and_its_name(other, conflict):
    quote = "In 2031 the scheme is a net pension asset of £350m."
    a, _ = _run([_chunk("C1", quote), _chunk("C2", other)], _claim("C1", quote, quote, "£350m", period="2031"))
    assert bool([f for f in a["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)]) is conflict, a["flags"]


@pytest.mark.parametrize("text, along", [
    ("The total is 364 but its row values add up to 377.", True), ("The values in its row add up to 377.", True),
    ("Adding across the row gives 377.", True), ("The rows below add up to 377.", False),
    ("It is made up of cranes and docks.", False)])
def test_a_sum_along_a_row_is_no_list_of_parts(text, along):
    assert bool(C._ALONG_ROW.search(text)) is along


def test_the_reader_is_not_told_that_the_document_says_it():
    assert "our own check" in QI.CLASS_TEXT["source_inconsistency"] and "itself states" not in QI.CLASS_TEXT["source_inconsistency"]


@pytest.mark.parametrize("source, conflict", [
    ("The amount relating to the QPA is a net asset of £118m. (2031: net asset of £117m).", False),
    ("The amount relating to the pier is a net asset of £118m. (2031: net asset of £117m).", True),         # no other body named
])
def test_a_quote_that_leaves_out_the_owner_is_read_where_it_stands(source, conflict):
    other = "The ferry scheme is a net asset of £5m (2031: net asset of £5m)."
    quote = "(2031: net asset of £117m)."
    a, _ = _run([_chunk("C1", source), _chunk("C2", other)], _claim("C1", quote, "In 2031 it was £117m.", "£117m", period="2031"))
    assert bool([f for f in a["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)]) is conflict, a["flags"]
