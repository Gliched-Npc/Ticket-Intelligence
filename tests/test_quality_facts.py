"""Task 8 step 1: facts from text, table rows, figure text, number-only blocks
and chart readings. Synthetic chunks only; every name and value is made up."""
from decimal import Decimal

from ticketgate import quality as Q

_N = [0]


def chunk(kind, text, *, page=3, bbox=None, meta=None, part="part-1"):
    _N[0] += 1
    m = {"block_id": f"b{_N[0]}"}
    m.update(meta or {})
    return {"chunk_id": f"c{_N[0]}", "part_id": part, "document_id": "d1", "page_physical": page,
            "page_printed": str(page - 1), "bbox": bbox, "kind": kind, "text": text,
            "provenance": "ocr", "quality_class": None, "quality_flags": [], "meta": m}


def row(label, cells, *, title="Widget summary", unit="£m", key="t1", page=4):
    return chunk("table_row", f"Table row: {label}", page=page, meta={
        "table_key": key, "row_index": 0, "row_label": label, "title": title, "unit": unit, "unit_raw": unit,
        "arithmetic": {"stage1": "PASS"},
        "cells": [{"column": c, "raw": r, "value": v, "kinds": ["number"]} for c, r, v in cells]})


def by_raw(fs):
    return {f["raw"]: f for f in fs}


def test_periods_are_normalised():
    ps = [p for _, _, p in Q.periods_in("In 2031-32, then 2030/31, the financial year 2029/2030, "
                                         "the year ended 31 March 2033 and as at 30 June 2034; also 2035.")]
    assert ps == ["FY2031-32", "FY2030-31", "FY2029-30", "FY2032-33", "2034-06-30", "2035"]
    assert Q.periods_in("year ended 31 December 2033")[0][2] == "2033"
    assert Q.previous_period("FY2031-32") == "FY2030-31" and Q.previous_period("2035") == "2034"


def test_label_terms_take_out_units_periods_and_change_words():
    m, q, ch = Q.label_terms("Real Widget Output per capita growth 2031-32 (£m)")
    assert m == {"widget", "output"} and q == {"real", "per_capita"} and ch
    m2, _, _ = Q.label_terms("Gross Widget Output per head (GWO per head)")
    assert m2 == {"gwo"}


def test_pronoun_subject_takes_last_measure_in_paragraph():
    c = chunk("paragraph", "Widget output per head fell by 1.7% in 2030-31, as demand weakened.\n"
                           "In 2031-32, it increased slightly by 0.6%, meaning a small recovery.")
    f = by_raw(Q.text_facts(c))
    assert f["1.7%"]["value"] == Decimal("-1.7") and f["1.7%"]["kind"] == "change"
    assert f["1.7%"]["period"] == "FY2030-31"
    assert f["0.6%"]["measure"] == ("output", "widget") and f["0.6%"]["qualifiers"] == ("per_capita",)
    assert f["0.6%"]["period"] == "FY2031-32" and f["0.6%"]["value"] == Decimal("0.6")


def test_comparison_values_carry_their_role_and_change_vs_level():
    c = chunk("paragraph", "Gizmo spending was £41.2m in 2031-32, compared with £38.0m in 2030-31. "
                           "Gizmo spending rose by 8% over the year.")
    f = by_raw(Q.text_facts(c))
    assert f["£41.2m"]["kind"] == "level" and f["£41.2m"]["role"] is None
    assert f["£41.2m"]["unit_dim"] == "GBP" and f["£41.2m"]["factor"] == Decimal(10) ** 6
    assert f["£38.0m"]["role"] == "prior" and f["£38.0m"]["period"] == "FY2030-31"
    assert f["8%"]["kind"] == "change" and f["8%"]["measure"] == ("gizmo", "spending")


def test_value_after_higher_than_is_a_change():
    c = chunk("paragraph", "In the financial year 2031/32, gadget income per head was 3.1% higher than in 2030/31.")
    f = Q.text_facts(c)[0]
    assert f["kind"] == "change" and f["period"] == "FY2031-32" and f["value"] == Decimal("3.1")


def test_numbers_without_a_unit_and_references_are_not_facts():
    c = chunk("paragraph", "Widget teams met 14 times; see Note 12 and page 40 for details in 2031.")
    assert Q.text_facts(c) == []


def test_table_row_facts_take_period_scope_and_unit():
    c = row("Gizmo spending", [("2031-32", "41.2", 41.2), ("Core 2030-31", "(38.0)", -38.0),
                               ("Share %", "12%", 12.0)])
    f = by_raw(Q.table_facts(c))
    assert f["41.2"]["period"] == "FY2031-32" and f["41.2"]["unit_dim"] == "GBP" and f["41.2"]["scope"] == ()
    assert f["(38.0)"]["value"] == Decimal("-38.0") and f["(38.0)"]["qualifiers"] == ("core",)
    assert f["12%"]["unit_dim"] == "percent"
    assert f["41.2"]["location"]["table_key"] == "t1" and f["41.2"]["location"]["column"] == "2031-32"


def test_generic_row_labels_give_no_facts():
    assert Q.table_facts(row("Total", [("2031-32", "41.2", 41.2)])) == []
    assert Q.table_facts(row("Of which: other", [("2031-32", "4.2", 4.2)])) == []


def test_figure_text_groups():
    c = chunk("figure_text", "Figure text", meta={"groups": [
        {"key": "4.5%", "label": "Gadget output growth 2031-32"}, {"key": "17", "label": "teams"}]})
    fs = Q.figure_text_facts(c)
    assert len(fs) == 1 and fs[0]["kind"] == "change" and fs[0]["period"] == "FY2031-32"


def test_number_only_block_reads_label_left_and_periods_above():
    label = chunk("paragraph", "Section: X\nWidget output per head\ngrowth (%)", bbox=[100, 500, 250, 560])
    periods = chunk("paragraph", "Section: X\n2031-32\n2030-31", bbox=[300, 440, 520, 470])
    values = chunk("paragraph", "Section: X\n0.7%\n-1.1%", bbox=[300, 510, 520, 560])
    far = chunk("paragraph", "Section: X\nSomething else entirely", bbox=[100, 900, 250, 950])
    fs = Q.value_block_facts([label, periods, values, far])
    got = {(f["raw"], f["period"], f["kind"], f["measure"]) for f in fs}
    assert got == {("0.7%", "FY2031-32", "change", ("output", "widget")),
                   ("-1.1%", "FY2030-31", "change", ("output", "widget"))}
    assert all(f["source"] == "figure" and f["location"]["label_chunk_id"] == label["chunk_id"] for f in fs)
    # the tile is not read again as prose
    assert {f["location"]["chunk_id"] for f in Q.facts([label, periods, values, far])} == {values["chunk_id"]}


def test_number_block_without_label_gives_nothing():
    values = chunk("paragraph", "0.7%\n-1.1%", bbox=[300, 510, 520, 560])
    assert Q.value_block_facts([values]) == []


def test_chart_reading_facts_are_model_read():
    ch = chunk("chart", "Chart", meta={"chart": {"caption": "Gadget exports"}})
    rd = {"title": "", "values": [{"label": "2031", "value": "52", "unit": "£bn", "how": "printed label"},
                                  {"label": "2030", "value": "n/a", "unit": "", "how": "printed label"}]}
    fs = Q.chart_reading_facts(ch, rd)
    assert len(fs) == 1 and fs[0]["period"] == "2031" and fs[0]["source"] == "chart_reading"
    assert fs[0]["reading"]["model_read"] and fs[0]["measure"] == ("export", "gadget")
