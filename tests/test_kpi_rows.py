"""Big values under period headings, linked by position only. Made-up pages."""

from __future__ import annotations

import pytest

from test_verify_wave_a import _ans, _claim, _pack
from test_wave_b_chunking import F, _frozen_run
from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import conservation as K
from ticketgate import docmodel as D
from ticketgate import figure_geometry as G
from ticketgate import verify as V
from ticketgate.embedding import HashEmbedder


def ln(text, x, y, h=24.0, w=None, score=0.99):
    return {"text": text, "score": score, "box": [x, y, x + (w or 0.5 * h * len(text)), y + h]}


def mid(text, cx, y, h=24.0):
    w = 0.5 * h * len(text)
    return ln(text, cx - w / 2, y, h, w)


def card(y=100.0, heads=("2030-31", "2029-30"), vals=("4.2%", "-1.5%"), name=("Ferry trips per", "resident (%)")):
    return [mid(t, 500 + 170 * i, y) for i, t in enumerate(heads)] \
        + [mid(t, 500 + 170 * i, y + 75, 40) for i, t in enumerate(vals)] \
        + [ln(t, 170, y + 70 + 26 * i) for i, t in enumerate(name)]


def read(lines, tables=()):
    return [(r["label"], r["values"]) for r in G.kpi_rows(lines, tables)]


GOOD = [("Ferry trips per resident (%)", [["2030-31", "4.2%"], ["2029-30", "-1.5%"]])]


def test_values_get_their_period_and_name():
    assert read(card()) == GOOD
    beside = [ln("Ferry trips rose by 4.2%", 780, 100), ln("in 2030-31, helped by", 780, 126), ln("a dry summer.", 780, 178)]
    above = [ln("This measures how often each person takes the ferry in a year, and why", 430, 40), ln("it matters.", 430, 68, w=180)]
    assert read(card() + beside + above) == GOOD
    two = read(card() + card(y=500, vals=("£7m", "£6m"), name=("Harbour income",)))
    assert two == GOOD + [("Harbour income", [["2030-31", "£7m"], ["2029-30", "£6m"]])]


@pytest.mark.parametrize("a,b", [("2031", "2030"), ("Q1 2031", "Q4 2030"), ("March 2031", "March 2030"), ("FY31", "FY30"),
                                 ("2030/31", "2029/30"), ("31 March 2031", "31 March 2030")])
def test_kinds_of_period(a, b):
    assert read(card(heads=(a, b)))[0][1] == [[a, "4.2%"], [b, "-1.5%"]]


def test_values_and_periods_read_as_one_line_are_split_by_their_gaps():
    c = card()

    def joined(p, q):
        return {"text": p["text"] + " " + q["text"], "score": 0.99, "box": G._union([p, q]), "words": [dict(p), dict(q)]}
    assert read([joined(c[0], c[1]), joined(c[2], c[3])] + c[4:]) == GOOD


@pytest.mark.parametrize("change", [
    lambda c: c[1:],                                                      # a value without a period
    lambda c: c[:3] + c[4:],                                              # a period without a value
    lambda c: c[:4],                                                      # no name
    lambda c: c + [ln("Bus trips", 20, 175, w=90)],                       # two names in the band
    lambda c: c + [ln("up", 575, 180)],                                   # other text between the values
    lambda c: c + [mid("Target", 500, 72)],                               # a second heading over the period
    lambda c: c + [mid("provisional", 500, 222)],                         # a qualifier under the value
    lambda c: c + [mid("2031-32", 500, 225), mid("2030-31", 670, 225)],   # periods above and below
    lambda c: c + [mid("9.9%", 900, 175, 40)],                            # a third value without a period
    lambda c: card(heads=("2030-31", "2030-31")),                         # the same period twice
    lambda c: card(heads=("Actual", "Target")),                           # headings that are not periods
    lambda c: card(name=("It rose, as more people", "took the ferry.")),  # running text at the left
])
def test_any_doubt_gives_no_reading(change):
    assert read(change(card())) == []


def test_periods_printed_under_their_values_are_not_taken_for_the_next_row():
    c = []
    for y, p, v in ((100, "2031", "10%"), (260, "2030", "20%"), (420, "2029", "30%")):
        c += [mid(v, 500, y, 40), mid(p, 500, y + 45), ln("Harbour income", 170, y + 8)]
    assert read(c) == []


def test_tables_axes_contents_and_text_are_left_alone():
    table = [mid("2031", 500, 100), mid("2030", 670, 100)]
    for i, (name, a, b) in enumerate((("Fuel", "120", "118"), ("Crew", "340", "310"), ("Total", "460", "428"))):
        table += [ln(name, 170, 130 + 30 * i), mid(a, 500, 130 + 30 * i), mid(b, 670, 130 + 30 * i)]
    assert read(table) == [] and read(table[:5]) == []                    # also with a single row
    assert read(card(), tables=[[100, 90, 800, 260]]) == []               # a table the reader found
    axis = [mid(str(v), 200, 100 + 60 * i, 30) for i, v in enumerate((30, 20, 10, 0))] \
        + [mid(str(2028 + i), 300 + 100 * i, 330) for i in range(4)] + [ln("Trips", 60, 190)]
    assert read(axis) == []
    contents = [ln("Ferry report 2031", 170, 100), mid("14", 670, 100), ln("Harbour report 2030", 170, 130), mid("28", 670, 130)]
    assert read(contents) == []


ROW = {"label": "Ferry trips per resident growth (%)", "values": [["2030-31", "4.2%"], ["2029-30", "-1.5%"]]}
SAME = "Ferry trips per resident fell by 1.5% in 2029/30."


@pytest.mark.parametrize("sentences,found", [
    ([SAME, "In 2030-31, it rose by 3.9%."], 1),
    ([SAME, "In 2030-31, ferry trips per resident rose by 3.9%."], 1),
    ([SAME, "In 2030-31, it rose by 4.2%."], 0),                          # the same figure
    (["In 2030-31, ferry trips per resident rose by 3.9%."], 0),          # nothing shows it is this very measure
    ([SAME, "In 2030-31, bus trips rose by 3.9%."], 0),                   # another measure
    ([SAME, "In 2031-32, it rose by 3.9%."], 0),                          # another period
    ([SAME, "In 2030-31, it cost £39m."], 0),                             # another unit
    ([SAME, "In 2030-31, it was forecast to rise by 3.9%."], 0),
    ([SAME, "In 2030-31, it rose by 3.9% to 12%."], 0),                   # two figures
])
def test_a_sentence_with_another_figure(sentences, found):
    assert len(G.other_figures(ROW, sentences)) == found


def _chunks(tmp_path):
    pdf = F._text_pdf_n([[("F1", 10, 72, 700, "x")]], media=(612, 792))
    lines = card(name=("Ferry trips per", "resident growth (%)")) + [
        ln("Ferry trips per resident fell by 1.5% in", 760, 100, w=380), ln("2029-30. In 2030-31, it rose by 3.9%.", 760, 126, w=380)]
    lines = [dict(l, words=[{"text": l["text"], "box": l["box"]}]) for l in lines]
    doc = A.FrozenRunAdapter(_frozen_run(tmp_path, pdf, {
        "pages/p001/result.json": {
            "physical_index": 1, "printed_label": None, "printed_label_source": "none", "route": "SCANNED",
            "route_reason": "test", "ocr": {"n_lines": len(lines), "orientation": None}, "tables": [],
            "charts": [{"region": 0, "label": "image", "box_upright_150": [150, 90, 740, 250], "crop": None,
                        "status": "chart: not yet read"}]},
        "pages/p001/words.json": {"size": [1275, 1650], "lines": lines},
        "pages/p001/stage1.json": {"stage1_hash": "s1", "layout_regions": []}})).build(pdf)
    chunks, info = C.document_chunks("t", "p", doc.source_sha256, doc, HashEmbedder())
    K.check_chunks(doc, chunks, info["skipped_blocks"])
    return chunks


def test_the_reading_is_stored_beside_the_original_pieces(tmp_path):
    chunks = _chunks(tmp_path)
    (k,) = [c for c in chunks if c.kind == C.K_FIGURE_TEXT and c.meta["mode"] == "kpi"]
    chart = next(c for c in chunks if c.kind == C.K_CHART)
    assert "Ferry trips per resident growth (%): 2030-31 = 4.2%, 2029-30 = -1.5%" in k.text
    assert 'gives a different figure: "In 2030-31, it rose by 3.9%."' in k.text
    assert k.quality_flags == ["geometry_grouped", "approximate"] and k.meta["source_chunk_id"] == chart.chunk_id
    assert "4.2%" in chart.text and any(c.kind == C.K_PARAGRAPH and "3.9%" in c.text for c in chunks)


def test_the_two_periods_of_a_row_are_not_a_conflict():
    k = dict(chunk_id="k", kind="figure_text", quality_class=None, page_physical=1, page_printed="1", part_id="p1",
             text_sha256="k", meta={}, text="Ferry trips per resident (%): 2030-31 = 4.2%, 2029-30 = -1.5%")
    t = dict(k, chunk_id="t", kind="paragraph", text_sha256="t", text="Ferry trips per resident were 4.2% higher in 2030-31.")
    pack, prompt = _pack([t, k], questions=[{"qid": "Q1", "message": "M1", "position": 1, "quote": "Ferry trips?"}])
    for cite, quote, value, period in (("C1", t["text"], "4.2%", "2030-31"), ("C2", k["text"], "-1.5%", "2029-30")):
        a = _ans(citations=[cite], answer=f"Ferry trips per resident: {value}.", asks=[{
            "ask_id": "A1", "status": "supported", "claims": [_claim(cite, quote, value=value, period=period)]}])
        res = V.verify_answers({"answers": [a]}, pack, prompt, reduced=set(), fallback=False)
        assert not [f for f in res[0]["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)]


@pytest.mark.parametrize("other,flagged", [("Average berth ratio for large harbours", 0), ("Average crew ratio for harbours", 1)])
def test_two_measures_with_words_in_common_are_not_a_conflict(other, flagged):
    def kpi(cid, name, v):
        return dict(chunk_id=cid, kind="figure_text", quality_class=None, page_physical=1, page_printed="1", part_id="p1",
                    text_sha256=cid, meta={"measure": name}, text=f"{name}: 2031 = {v}")
    a, b = kpi("a", "Average crew ratio for harbours", "15.9%"), kpi("b", other, "151.3%")
    pack, prompt = _pack([a, b], questions=[{"qid": "Q1", "message": "M1", "position": 1, "quote": "Crew ratio?"}])
    ans = _ans(citations=["C1"], answer="The crew ratio was 15.9%.", asks=[{"ask_id": "A1", "status": "supported", "claims": [
        _claim("C1", a["text"], text="Average crew ratio for harbours", value="15.9%", period="2031")]}])
    res = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert len([f for f in res[0]["flags"] if f.startswith(V.FLAG_UNREPORTED_CONFLICT)]) == flagged


def test_pages_without_such_rows_keep_no_reading():
    pg = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=None)
    assert C.visual_chunks("t", "p", "s", D.Document("k", "s", "a", "v", 1, [pg], {}), pg, []) == []


def _page(*extra, visual=None, unit="resident (%)"):
    """A row of big values below a title and its explanation, with a text beside it and a source line, as blocks."""
    def b(n, kind, text, x0, y0, x1, y1, label="text"):
        return D.Block(block_id=f"p0001-b{n:03d}", kind=kind, label=label, bbox=[x0, y0, x1, y1], order=n, text=text,
                       text_norm=D.clean_text(text), provenance=D.PROV_OCR, words=text.split())
    P, H = D.KIND_PARAGRAPH, D.KIND_HEADING
    blocks = [b(1, H, "Our harbour", 100, 20, 500, 60, "paragraph_title"), b(2, H, "Goal 1: Ferries", 300, 80, 500, 108, "paragraph_title"),
              b(3, P, "Measure:\nFerry trips per\nresident", 170, 200, 380, 278),
              b(4, P, "This counts how often each person takes the ferry\nin a year, and why it matters.", 430, 200, 1000, 252),
              b(5, P, "2030-31\n2029-30", 460, 300, 730, 326), b(6, P, "4.2%\n-1.5%", 460, 370, 730, 410),
              b(7, P, "Ferry trips per\n" + unit, 170, 360, 380, 412),
              b(8, P, "Ferry trips rose by 4.2%, helped\nby a dry summer.", 780, 300, 1090, 352), *extra,
              b(20, P, "Source: Harbour Office", 170, 600, 500, 622)]
    kpi = {"bbox": [170.0, 300.0, 730.0, 412.0], "label": f"Ferry trips per {unit}", "values": [["2030-31", "4.2%"], ["2029-30", "-1.5%"]]}
    pg = D.Page(physical=1, printed="1", printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=[1275, 1650],
                blocks=blocks, visual={"kpis": [kpi], **(visual or {})})
    doc = D.Document("k", "s", "a", "v", 1, [pg], {})
    chunks, info = C.document_chunks("t", "p", "s", doc, HashEmbedder())
    K.check_chunks(doc, chunks, info["skipped_blocks"])
    return chunks


def _kpi(chunks):
    return next(c for c in chunks if c.kind == C.K_FIGURE_TEXT and c.meta["mode"] == "kpi")


def test_a_row_of_values_carries_its_section_explanation_and_source():
    k = _kpi(_page())
    lines = k.text.split("\n")
    assert lines[0].startswith("Section: ") and lines[0].endswith("Goal 1: Ferries") and k.meta["heading_chain"][-1] == "Goal 1: Ferries"
    assert lines[2:] == ["Ferry trips per resident (%): 2030-31 = 4.2%, 2029-30 = -1.5%",
                         "What it measures: This counts how often each person takes the ferry in a year, and why it matters.",
                         "Printed beside it: Ferry trips rose by 4.2%, helped by a dry summer.", "Source: Harbour Office"]


def test_a_text_that_is_not_plainly_about_the_row_is_left_out():
    other = _kpi(_page(unit="bus and tram journey")).text               # the title above names another measure
    assert "What it measures" not in other
    head = D.Block(block_id="p0001-b010", kind=D.KIND_HEADING, label="paragraph_title", bbox=[170, 500, 500, 530], order=10,
                   text="Goal 2: Cranes", text_norm="Goal 2: Cranes", provenance=D.PROV_OCR, words=["Goal", "2:", "Cranes"])
    assert "Source" not in _kpi(_page(head)).text                         # the source of the next section


def test_words_wait_for_a_value_only_while_one_is_left():
    def said(unsure):
        v = {"values": {"items": [], "unsure": unsure, "says": [], "loose": [["dry summer", "middle right of the page"]], "bbox": [460, 360, 800, 420]}}
        return [c.text for c in _page(visual=v) if c.kind == C.K_FIGURE_TEXT and c.meta["mode"] == "values"]
    known = [["4.2%", "middle centre of the page"], ["-1.5%", "middle centre of the page"]]
    assert said(known) == []
    (left,) = said(known + [["9.9%", "middle right of the page"]])
    assert "9.9%" in left and "dry summer" in left and "4.2%" not in left


def test_each_piece_around_a_figure_says_which_one_it_belongs_to():
    got = {c.meta["raw_text"]: c.text.split("\n")[1:] for c in _page() if c.kind == C.K_PARAGRAPH}
    first = {k.split("\n")[0]: v[0] for k, v in got.items()}
    about, pairs = f"Part of a figure ({G.KPI_NOTE}): Ferry trips per resident (%)", ": 2030-31 = 4.2%, 2029-30 = -1.5%"
    assert first["2030-31"] == about and got["2030-31\n2029-30"][1:] == ["2030-31", "2029-30"]
    assert first["4.2%"] == first["Ferry trips per"] == about + pairs
    assert first["This counts how often each person takes the ferry"] == "Explains the measure: Ferry trips per resident (%)"
    assert first["Source: Harbour Office"] == "Printed below the figures: Ferry trips per resident (%)"
    assert first["Ferry trips rose by 4.2%, helped"] == "Ferry trips rose by 4.2%, helped" and first["Measure:"] == "Measure:"


def _sections(*heads):
    """The section of a paragraph under each heading: (text, printed height, page)."""
    pages, y = {}, 0
    for i, (text, h, p) in enumerate(heads):
        y += 100
        for kind, t, high in ((D.KIND_HEADING, text, h), (D.KIND_PARAGRAPH, f"Text number {i} stands here.", 20)):
            here = pages.setdefault(p, [])
            here.append(D.Block(
                block_id=f"p{p:04d}-b{len(here):03d}", kind=kind, label="paragraph_title" if kind == D.KIND_HEADING else "text",
                bbox=[100, y, 600, y + high * (t.count("\n") + 1)], order=len(here), text=t, text_norm=D.clean_text(t), provenance=D.PROV_OCR, words=t.split()))
            y += 80
    doc = D.Document("k", "s", "a", "v", len(pages), [D.Page(physical=p, printed=None, printed_source=None, route="SCANNED", route_reason=None,
                                                             coord_space="x", size=[1275, 1650], blocks=bs) for p, bs in pages.items()], {})
    return [c.meta["heading_chain"] for c in C.document_chunks("t", "p", "s", doc, HashEmbedder())[0] if c.kind == C.K_PARAGRAPH]


@pytest.mark.parametrize("heads,sections", [
    ([("Our harbour", 40, 1), ("Ferries", 29, 1), ("Cranes", 28, 1)], [["Our harbour"], ["Our harbour", "Ferries"], ["Our harbour", "Cranes"]]),
    ([("Our harbour", 40, 1), ("Ferries", 29, 1), ("Staff", 40, 1)], [["Our harbour"], ["Our harbour", "Ferries"], ["Staff"]]),
    ([("Trips (all)", 29, 1), ("Cranes", 23, 1)], [["Trips (all)"], ["Cranes"]]),                     # brackets, not a larger print
    ([("Our harbour", 40, 1), ("Ferries", 29, 1), ("Crew", 23, 1)], [["Our harbour"], ["Our harbour", "Ferries"], ["Crew"]]),
    ([("Our harbour\nand docks", 40, 1), ("Ferries", 29, 1)], [["Our harbour and docks"], ["Ferries"]]),
    ([("Our harbour", 40, 1), ("Ferries", 29, 2)], [["Our harbour"], ["Ferries"]]),
])
def test_a_clearly_larger_heading_on_the_page_is_kept_above(heads, sections):
    assert _sections(*heads) == sections


def test_an_icon_belongs_to_the_heading_beside_it():
    def b(n, kind, text, box):
        return D.Block(block_id=f"b{n}", kind=kind, label="text", bbox=box, order=n, text=text, text_norm=text, provenance=D.PROV_OCR,
                       words=text.split(), chart={"caption": None} if kind == D.KIND_CHART else None)
    above, head = b(1, D.KIND_PARAGRAPH, "An introduction.", [150, 100, 900, 200]), b(2, D.KIND_HEADING, "Ferries", [380, 250, 560, 280])
    icon, chart = b(3, D.KIND_CHART, "", [160, 220, 300, 350]), b(3, D.KIND_CHART, "4.2%", [160, 220, 300, 350])
    for pic, caption in ((icon, "Ferries"), (chart, "An introduction.")):
        A._attach_captions([above, head, pic], [1275, 1650])
        assert pic.chart["caption"] == caption


def _icon_page(icon_box):
    """An icon beside its heading, under another section; the picture is read before the heading."""
    def b(n, kind, text, box):
        return D.Block(block_id=f"b{n}", kind=kind, label="paragraph_title" if kind == D.KIND_HEADING else "text", bbox=[float(x) for x in box], order=n,
                       text=text, text_norm=text, provenance=D.PROV_OCR, words=text.split(), chart={"caption": None} if kind == D.KIND_CHART else None)
    blocks = [b(1, D.KIND_HEADING, "Known risks", [160, 60, 420, 90]), b(2, D.KIND_PARAGRAPH, "The quay wall is old.", [160, 100, 900, 130]),
              b(3, D.KIND_CHART, "", icon_box), b(4, D.KIND_HEADING, "Ferries", [380, 250, 560, 280]),
              b(5, D.KIND_PARAGRAPH, "Ferries sail each day.", [380, 285, 900, 310])]
    A._attach_captions(blocks, [1275, 1650])
    page = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=[1275, 1650], blocks=blocks)
    return C.document_chunks("t", "p", "s", D.Document("k", "s", "a", "v", 1, [page], {}), HashEmbedder())[0]


@pytest.mark.parametrize("box,section", [
    ([160, 220, 300, 350], "Ferries"),           # an icon
    ([160, 220, 300, 700], "Known risks"),       # a photo in the column beside the heading
])
def test_an_icon_is_stored_in_the_section_of_the_heading_beside_it(box, section):
    chunks = _icon_page(box)
    assert next(c.meta["heading_chain"] for c in chunks if c.kind == C.K_CHART)[-1] == section
    assert [c.meta["heading_chain"][-1] for c in chunks if c.kind == C.K_PARAGRAPH] == ["Known risks", "Ferries"]
