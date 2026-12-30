"""The printed page number, found by how it counts on. Made-up pages."""

from __future__ import annotations

from ticketgate import adapters as A
from ticketgate import docmodel as D


def _labels(footers, size=(600, 800), printed=None):
    pages = [D.Page(physical=i, printed=printed, printed_source=None, route="TEXT", route_reason=None, coord_space="x", size=list(size),
                    blocks=[D.Block(block_id=f"b{i}", kind=D.KIND_PARAGRAPH, label="text", bbox=None, order=0, text=t, text_norm=t,
                                    provenance=D.PROV_TEXT_LAYER, flags=[D.FLAG_RUNNING])]) for i, t in enumerate(footers, 1)]
    A.number_pages(D.Document("k", "s", "a", "1", len(pages), pages, {}))
    return [p.printed for p in pages]


def test_the_year_beside_the_number_is_not_taken():
    assert _labels([f"{n} Harbour report and accounts 2031" for n in range(5, 10)]) == ["5", "6", "7", "8", "9"]
    assert _labels([f"Report 2030/31 {n}" for n in range(5, 10)]) == ["5", "6", "7", "8", "9"]


def test_nothing_is_said_when_the_numbers_do_not_count_on():
    assert _labels(["Harbour report 2031"] * 6) == [None] * 6
    assert _labels(["5 Harbour", "6 Harbour"]) == [None] * 2


def test_a_spread_prints_two_pages():
    spreads = [f"Harbour report 2031\n{n}\n{n + 1}" for n in range(8, 18, 2)]
    assert _labels(spreads, size=(1200, 800), printed="3") == ["8-9", "10-11", "12-13", "14-15", "16-17"]


def test_a_spread_without_a_number_is_inferred_and_the_wrong_single_one_goes():
    spreads = [f"{n}\n{n + 1}" for n in range(0, 14, 2)]
    spreads[0] = spreads[3] = "Harbour"
    got = _labels(spreads, size=(1200, 800), printed="7")
    assert got[3] == "6-7" and got[0] is None


def test_a_label_read_before_stays():
    assert _labels([f"{n} Harbour" for n in range(5, 10)], printed="iv") == ["iv"] * 5
