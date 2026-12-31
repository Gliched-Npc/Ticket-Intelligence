"""The picture copy of a figure read elsewhere keeps only what that reading lacks; a table or figure says what it is for."""

from __future__ import annotations

from test_chunk_hygiene import _b, _doc
from ticketgate import chunking as C
from ticketgate import docmodel as D


def _c(key, kind, text, page=1, **meta):
    return C._mk("t", "p", "s" * 64, key, kind=kind, text=text, provenance=D.PROV_OCR,
                 page=D.Page(physical=page, printed=str(page), printed_source=None, route="SCANNED", route_reason=None,
                             coord_space="x", size=[1275, 1650], blocks=[]), meta=meta)


def _figure(read, entry):
    chart = _c("c", C.K_CHART, f"Layout class: chart.\n{C._OCR_LINE}{read}")
    text = _c("f", C.K_FIGURE_TEXT, entry, mode="values", source_chunk_id=chart.chunk_id)
    return chart, text


def test_the_picture_copy_keeps_only_words_the_entry_does_not_have():
    chart, text = _figure("Boats Piers 4.0 (5.5) 77%", "Boats: 2031 = 4.0, 2030 = 5.5\nPiers: 9")
    C.shorten_read_figures([chart, text])
    assert chart.text == "Layout class: chart.\nOther words in the picture, in no order: 77%"
    assert chart.text_sha256 == D.sha256_text(chart.text) and "4.0" not in chart.text_norm + chart.text_search
    chart, text = _figure("Boats 4.0", "Boats: 4.0")
    C.shorten_read_figures([chart, text])
    assert chart.text.endswith("That entry has all its words.")


def test_a_figure_that_was_not_read_keeps_its_words():
    chart, text = _figure("Boats 4.0", "Boats: 4.0")
    chart.quality_flags = ["chart_not_read"]
    before = chart.text
    C.shorten_read_figures([chart, text])
    assert chart.text == before


def _said(sentence, *chunks):
    C.say_what_it_is_for(_doc([[_b("b1", D.KIND_PARAGRAPH, "text", sentence, 100)], []]), list(chunks))
    return [c.text.count("says about it: ") for c in chunks]


def test_a_table_on_the_next_page_gets_the_sentence_that_introduces_it():
    here, first, second = _c("a", C.K_TABLE, "Table: x", 1), _c("b", C.K_TABLE, "Table: y", 2), _c("d", C.K_TABLE, "Table: z", 2)
    assert _said("Boats differ. The table on the next page gives the main ferry risks. More is in Note 4.", here, first, second) == [0, 1, 0]
    assert first.text.endswith('What the text on page 1 (printed 1) says about it: "The table on the next page gives the main ferry risks."')
    assert _said("More about ferries is on the next page.", _c("b", C.K_TABLE, "Table: y", 2)) == [0]


def test_figures_are_found_by_their_number():
    figs = [_c(f"f{n}", C.K_FIGURE_TEXT, f"Figure: Figure {n}: Ferry assets", 2, mode="values") for n in (3, 4, 14)]
    assert _said("Figures 3 & 4 show the assets and debts of the ferry.", *figs) == [1, 1, 0]
    assert _said("As Figure 14 shows, much is new.", *figs) == [1, 1, 0]           # says something about it, not what it is for
