"""The heading a figure is stored under, by its place on the page. Made-up pages."""
from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate.embedding import HashEmbedder

WORDS = "Harbour staff trend 12 14"


def _b(n, kind, text, box, label="text", lines=None):
    chart = {"caption": None, "ocr_lines": [{"text": t, "score": 0.9, "box": b} for t, b in lines or []]} if kind == D.KIND_CHART else None
    return D.Block(block_id=f"b{n}", kind=kind, label=label, bbox=[float(x) for x in box], order=n, text=text, text_norm=text,
                   provenance=D.PROV_OCR, words=text.split(), chart=chart)


def _page(n, *blocks, size=(1600.0, 1200.0), visual=None):
    for b in blocks:
        b.block_id = f"p{n}-{b.block_id}"
    return D.Page(physical=n, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=list(size),
                  blocks=list(blocks), visual=visual)


def _chunks(*pages):
    return C.document_chunks("t", "p", "s", D.Document("k", "s", "a", "v", len(pages), list(pages), {}), HashEmbedder())[0]


def _chain(chunks, bid):
    return next(c.meta["heading_chain"] for c in chunks if c.kind == C.K_CHART and c.meta["block_id"] == bid)


def _rows_page():
    """Two rows of two figures, each row under its own heading at the left; the right-hand figures are read last."""
    return [_b(1, D.KIND_HEADING, "Dockers", [80, 150, 340, 180], "paragraph_title"), _b(2, D.KIND_CHART, WORDS, [280, 250, 800, 540], "chart"),
            _b(3, D.KIND_HEADING, "Sailors and other crew", [80, 575, 680, 600], "chart_title"),
            _b(4, D.KIND_CHART, WORDS, [280, 675, 800, 960], "chart"), _b(5, D.KIND_CHART, WORDS, [840, 190, 1360, 540], "chart"),
            _b(6, D.KIND_CHART, WORDS, [840, 610, 1360, 955], "chart")]


def test_figures_in_rows_stand_under_the_heading_of_their_row():
    got = _chunks(_page(1, *_rows_page()))
    assert [_chain(got, f"p1-b{n}") for n in (2, 4, 5, 6)] == [
        ["Dockers"], ["Sailors and other crew"], ["Dockers"], ["Sailors and other crew"]]


def test_a_figure_in_a_column_of_text_keeps_the_reading_order():
    text = "The quay was repaired in spring and opened again for the ferries."
    got = _chunks(_page(1, _b(1, D.KIND_HEADING, "Dockers", [80, 150, 340, 180], "paragraph_title"), _b(2, D.KIND_PARAGRAPH, text, [80, 200, 700, 500]),
                        _b(3, D.KIND_HEADING, "Sailors", [80, 575, 340, 605], "paragraph_title"), _b(4, D.KIND_PARAGRAPH, text, [840, 150, 1400, 300]),
                        _b(5, D.KIND_CHART, WORDS, [840, 320, 1360, 540], "chart")))
    assert _chain(got, "p1-b5") == ["Sailors"]


def test_a_heading_does_not_name_the_chart_above_it_but_a_portrait_has_its_name_below():
    blocks = _rows_page()
    A._attach_captions(blocks, [1600, 1200])
    assert [blocks[k].chart["caption"] for k in (1, 3)] == ["Dockers", "Sailors and other crew"]
    pic, name = _b(1, D.KIND_CHART, "1", [100, 100, 300, 300], "image"), _b(2, D.KIND_HEADING, "Ada Quay", [100, 320, 300, 340], "paragraph_title")
    A._attach_captions([pic, name], [1600, 1200])
    assert pic.chart["caption"] == "Ada Quay"


def test_chart_titles_printed_below_stay_with_the_chart_above():
    blocks = [_b(1, D.KIND_CHART, WORDS, [100, 100, 700, 400], "chart"), _b(2, D.KIND_HEADING, "Boats sold", [100, 410, 400, 430], "chart_title"),
              _b(3, D.KIND_CHART, WORDS, [100, 480, 700, 800], "chart"), _b(4, D.KIND_HEADING, "Nets sold", [100, 810, 400, 830], "chart_title")]
    A._attach_captions(blocks, [1600, 1200])
    assert [blocks[k].chart["caption"] for k in (0, 2)] == ["Boats sold", "Nets sold"]


def test_a_large_title_in_a_picture_that_fills_the_page_starts_a_new_part():
    text = "The quay was repaired in spring and opened again for the ferries."
    first = _page(1, _b(1, D.KIND_HEADING, "Ropes", [80, 100, 300, 130], "paragraph_title"), _b(2, D.KIND_PARAGRAPH, text, [80, 150, 900, 174]), size=(1200, 1600))

    def cover(high):
        return _page(2, _b(1, D.KIND_CHART, "Harbour Report", [50, 100, 1150, 1550], "image", [("Harbour Report", [100, 120, 500, 120 + high])]), size=(1200, 1600))
    after = _page(3, _b(1, D.KIND_PARAGRAPH, text, [80, 150, 900, 174]), size=(1200, 1600))
    got = _chunks(first, cover(60), after)
    assert _chain(got, "p2-b1") == ["Harbour Report"]
    assert next(c for c in got if c.page_physical == 3).meta["heading_chain"] == ["Harbour Report"]
    assert _chain(_chunks(_page(1, *[_b(1, D.KIND_HEADING, "Ropes", [80, 100, 300, 130], "paragraph_title"), _b(2, D.KIND_PARAGRAPH, text, [80, 150, 900, 174])],
                                size=(1200, 1600)), cover(24)), "p2-b1") == ["Ropes"]          # as small as the text: no title


def test_a_drawing_is_stored_under_its_own_heading_and_title():
    visual = {"timeline": {"labels": [{"label": "May", "events": ["Boat sold"]}], "bbox": [110, 510, 690, 890]}}
    got = _chunks(_page(1, _b(1, D.KIND_HEADING, "Ropes", [80, 100, 300, 130], "paragraph_title"),
                        _b(2, D.KIND_HEADING, "Year in the harbour", [80, 400, 400, 430], "paragraph_title"),
                        _b(3, D.KIND_CHART, WORDS, [100, 500, 700, 900], "image", [("Figure 7: What happened", [110, 505, 400, 525])]), visual=visual))
    c = next(c for c in got if c.kind == C.K_FIGURE_TEXT)
    assert c.text.startswith("Section: Year in the harbour\nThis timeline has the title Figure 7 - What happened\n")
