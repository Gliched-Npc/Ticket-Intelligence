"""The code a PDF puts for a hyphen at the end of a line, and dashes in ranges. Made-up words and values."""

from __future__ import annotations

from ticketgate import conservation as V
from ticketgate import docling_tables as DT
from ticketgate import docmodel as D


def _doc(*texts, cell=None):
    blocks = [D.Block(block_id=f"b{i}", kind=D.KIND_PARAGRAPH, label="text", bbox=None, order=i, text=t, text_norm=D.clean_text(t),
                      provenance=D.PROV_TEXT_LAYER, words=t.split()) for i, t in enumerate(texts)]
    if cell:
        r = D.Reading(name="text_layer", reader="x", provenance=D.PROV_TEXT_LAYER, columns=[cell], label_header=None,
                      headers_complete=True, rows=[D.Row(label=cell, cells=[D.Cell(raw="5")])], arithmetic="PASS")
        blocks[0].table = D.TableData(table_key="t", title=None, unit=None, unit_raw=None, unit_source=None,
                                      readings={"text_layer": r}, selected="text_layer", primary="text_layer", alternate=None, quality_class="x")
    page = D.Page(physical=1, printed=None, printed_source=None, route="TEXT", route_reason=None, coord_space="x", size=None, blocks=blocks)
    doc = D.Document("k", "s", "a", "1", 1, [page], {})
    D.show_hidden_hyphens(doc)
    return [b.text for b in blocks], blocks


def test_the_rest_of_the_document_says_how_the_word_is_written():
    texts, _ = _doc("the harbour\x02master and a depart\ufffe\nment, long\u00adterm", "a department for long-term work")
    assert texts[0] == "the harbour-master and a department, long-term"


def test_unknown_word_keeps_its_hyphen_and_a_printed_one_is_not_touched():
    texts, _ = _doc("the slow\ufffe moving kiln, pre- and post-war", "slowmo")
    assert texts[0] == "the slow-moving kiln, pre- and post-war"


def test_table_names_follow():
    _, blocks = _doc("Interna\x02 5 7\ntional trade", "international", cell="Interna- tional trade")
    assert blocks[0].text.startswith("Interna- 5 7")
    r = blocks[0].table.readings["text_layer"]
    assert r.columns == ["International trade"] and r.rows[0].label == "International trade"


def test_safety_check_forgives_the_hyphen_only():
    assert V.word_is_stored("post\ufffeprocessing", "the post-processing step")
    assert V.word_is_stored("Interna\x02", "international trade")
    assert not V.word_is_stored("post\ufffeprocessing", "the post office")
    assert not V.word_is_stored("2024-25", "2024 and 25")
    assert not V.word_is_stored("-5", "the 7")


def test_range_with_a_long_dash_is_the_printed_one():
    t = {"bbox": [0, 0, 1, 1], "n_rows": 3, "n_cols": 3, "caption": None, "cells": [
        {"r0": r, "r1": r + 1, "c0": c, "c1": c + 1, "text": x, "header": r == 0}
        for r, row in enumerate([["", "Salary", "Bonus"], ["Ann Weir", "95\u2013100", "0\u20135"], ["Bo Lund", "80\u201385", "5\u201310"]])
        for c, x in enumerate(row)]}
    r = DT.to_reading(t, set("Ann Weir Bo Lund 95\u2013100 0\u20135 80\u201385 5\u201310".split()), "x")
    assert [[c.raw for c in x.cells] for x in r.rows] == [["95-100", "0-5"], ["80-85", "5-10"]]
