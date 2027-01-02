"""A stored chart entry, read alone, says its section, its title and what its short names stand for; a list stays whole."""

from __future__ import annotations

import pytest

from test_answering import _ans, _asks, _chunk, _claim, _pack, _verify
from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate.embedding import HashEmbedder

BLOCKS = {"blocks": {"items": [{"name": "HO", "value": "£59m", "colour": "red"}, {"name": "UKBR", "value": "£20m", "colour": "blue"}],
                     "bbox": [100, 200, 900, 600]}}


def _b(n, kind, text, box, label="text", **more):
    return D.Block(block_id=f"b{n}", kind=kind, label=label, bbox=[float(x) for x in box], order=n, text=text, text_norm=text,
                   provenance=D.PROV_OCR, words=text.split(), **more)


def _page(n, blocks, visual=None):
    return D.Page(physical=n, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x",
                  size=[1275.0, 1650.0], blocks=blocks, visual=visual)


def _chunks(*pages):
    return C.document_chunks("t", "p", "a" * 64, D.Document("k", "a" * 64, "a", "v", len(pages), list(pages), {}), HashEmbedder())[0]


def _report(intro="Money goes to the Harbour Office (HO) and UK Boat Repairs (UKBR)."):
    chart = {"region": 0, "status": "not read", "caption": "Figure 4: Funding (£m)", "caption_block": "b3", "ocr_lines": []}
    return _chunks(
        _page(1, [_b(1, D.KIND_HEADING, "Where the money went in 2030-31", (100, 100, 700, 130), "paragraph_title"),
                  _b(2, D.KIND_PARAGRAPH, intro, (100, 150, 900, 180))]),
        _page(2, [_b(3, D.KIND_HEADING, "Figure 4: Funding (£m)", (100, 100, 500, 130), "figure_title"),
                  _b(4, D.KIND_CHART, "HO £59m\nUKBR £20m", (90, 190, 910, 610), "image", chart=chart)], BLOCKS))


def _blocks(chunks):
    return next(c for c in chunks if c.kind == C.K_FIGURE_TEXT and c.meta["mode"] == "blocks")


def test_a_drawn_chart_names_the_section_it_stands_in_and_its_own_title():
    c = _blocks(_report())
    assert c.text.split("\n")[0] == "Section: Where the money went in 2030-31"
    assert "Figure: Figure 4: Funding (£m)" in c.text.split("\n")
    assert c.meta["heading_chain"] == ["Where the money went in 2030-31"]


def test_a_chart_says_what_its_short_names_stand_for():
    chunks = _report()
    say = "Short names, written out elsewhere in this document: HO = Harbour Office; UKBR = UK Boat Repairs"
    assert say in _blocks(chunks).text.split("\n")
    assert "HO" not in next(c for c in chunks if c.kind == C.K_CHART).text       # its words stand in that entry, short names with them
    assert "Short names" not in "".join(c.text for c in chunks if c.kind == C.K_PARAGRAPH)


@pytest.mark.parametrize("text, got", [
    ("The Office for Boat Rules (OBR) and Arm's Length Bodies (ALBs).", {"OBR": "Office for Boat Rules", "ALB": "Arm's Length Bodies"}),
    ("The UK Boat Repairs (UKBR) yard.", {"UKBR": "UK Boat Repairs"}),
    ("See the harbour office (HO).", {"HO": "harbour office"}),
    ("Costs of the yard (HO) rose.", {}),                                       # the letters do not fit the words
    ("Harbour Office (HO) and Head Office (HO).", {}),                          # two meanings: none is given
    ("Office for Boat Rules (OBR), Office of Boat Rules (OBR).", {"OBR": "Office for Boat Rules"}),
    ("Paid in the year (A).", {}),
    ("The Boat Audit Agency (BAA). The Boat Audit Agency's (BAA) plan.", {"BAA": "Boat Audit Agency"}),       # the same name
    ("Department Fee Limit (DFL), Departmental Fee Limits (DFL), Departmental Fee Limits (DFL).", {"DFL": "Departmental Fee Limits"}),
    ("The Statement of Boat Fees (SoBF).", {"SoBF": "Statement of Boat Fees"}),
    ("A 'Senior Boat Officer' (SBO).", {"SBO": "Senior Boat Officer"})])
def test_a_short_name_is_explained_only_where_the_document_does(text, got):
    assert C.short_names([text]) == got


def test_a_printed_block_value_is_not_called_approximate():
    c = _blocks(_report())
    assert "approximate" not in c.text and "approximate" not in c.quality_flags


@pytest.mark.parametrize("flags, warned", [([], False), (["geometry_grouped", "approximate"], True)])
def test_an_answer_warns_only_about_figure_text_that_is_approximate(flags, warned):
    ch = _chunk("c1", "Block chart on page 3.\nHO: £59m (red block)", kind="figure_text")
    ch["quality_flags"], ch["meta"]["mode"] = flags, "blocks"
    pack, prompt = _pack([ch])
    cl = _claim("C1", "HO: £59m (red block)", text="HO got £59m.", value="£59m")
    (a,) = _verify(pack, prompt, _ans(answer="HO got £59m.", citations=["C1"], asks=_asks(cl)))
    assert any("approximate" in f for f in a["flags"]) == warned, a["flags"]


def _list_page(x_item, intro="There are two types:"):
    return _chunks(_page(1, [_b(1, D.KIND_PARAGRAPH, intro, (163, 100, 800, 120)),
                             _b(2, D.KIND_PARAGRAPH, "Planned: set aside early.", (x_item, 140, 900, 160)),
                             _b(3, D.KIND_PARAGRAPH, "Demand-led: hard to predict.", (x_item, 180, 900, 200)),
                             _b(4, D.KIND_PARAGRAPH, "Most of it was planned.", (160, 220, 900, 240))]))


def test_an_indented_list_whose_bullets_were_not_read_stays_with_its_opening_sentence():
    got = [c.meta["raw_text"] for c in _list_page(192)]
    assert got == ["There are two types:\nPlanned: set aside early.\nDemand-led: hard to predict.", "Most of it was planned."]


@pytest.mark.parametrize("x, intro", [(163, "There are two types:"), (700, "There are two types:"), (192, "There are two types.")])
def test_text_that_is_no_indented_list_stays_apart(x, intro):
    assert len(_list_page(x, intro)) == 4
