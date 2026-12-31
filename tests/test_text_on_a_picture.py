"""A page that is one picture with a large title opens a part of the report; text printed on it is stored as text."""
import re

from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate import embedding as E
from ticketgate import isolated as I

TITLE = ("Harbour Report", 160, 186, 69)
TEXT = [("This report shows how the harbour is run", 515, 626, 24), ("and what the town gets from it:", 515, 652, 24),
        ("The Safety Report", 515, 700, 24),
        ("Lists the accidents of the year and", 544, 748, 24), ("what was done after each of them.", 544, 774, 24),
        ("Names the people who answer for safety.", 544, 812, 24),
        ("The Money Report", 515, 860, 24),
        ("Sets out what the harbour earned.", 544, 908, 24), ("Includes the opinion of the auditor", 544, 946, 24)]
NUMBER = ("55", 1136, 1601, 21)


def _page(*lines, n=2, label="image", box=(50, 160, 1224, 1649), slant=0, before=()):
    ocr = [{"text": t, "score": 0.98, "box": [float(x), float(y), float(x + 11 * len(t)), float(y + h + slant)]} for t, x, y, h in lines]
    text = "\n".join(t for t, *_ in lines)
    pic = D.Block(block_id=f"p{n:04d}-c001", kind=D.KIND_CHART, label=label, bbox=[float(v) for v in box], order=0, text=text,
                  text_norm=D.clean_text(text), provenance=D.PROV_OCR, words=[w for t, *_ in lines for w in re.findall(r"\w+|[^\w\s]", t)],
                  chart={"status": D.CHART_NOT_READ, "source_status": "chart: not yet read", "region": 0, "caption": None, "ocr_lines": ocr})
    page = D.Page(physical=n, printed="55", printed_source=None, route="SCANNED", route_reason=None, coord_space="px150_upright",
                  size=[1275.0, 1651.0], blocks=[*before, pic], n_source_words=len(pic.words))
    A._text_on_a_picture(page)
    return page


def _text_page(n, *blocks):
    return D.Page(physical=n, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="px150_upright",
                  size=[1275.0, 1651.0], blocks=[
                      D.Block(block_id=f"p{n:04d}-b{i}", kind=k, label=lab, bbox=[100.0, 100.0 + 60 * i, 900.0, (150.0 if lab == "doc_title" else 124.0) + 60 * i], order=i, text=t,
                              text_norm=t, provenance=D.PROV_OCR, words=t.split()) for i, (k, lab, t) in enumerate(blocks)])


def _chunks(*pages):
    doc = D.Document(document_key="k" * 64, source_sha256="k" * 64, adapter="frozen_run", adapter_version="t",
                     n_pages=len(pages), pages=list(pages), binding={})
    return C.document_chunks("6f9619ff-8b86-4d01-b42d-00cf4fc964ff", "7f9619ff-8b86-4d01-b42d-00cf4fc964ff", "s" * 64, doc, E.HashEmbedder())[0]


BEFORE = _text_page(1, (D.KIND_HEADING, "doc_title", "Annual Report"), (D.KIND_HEADING, "paragraph_title", "Fuel costs"), (D.KIND_PARAGRAPH, "text", "Fuel cost more."))
AFTER = _text_page(3, (D.KIND_HEADING, "paragraph_title", "Safety"), (D.KIND_PARAGRAPH, "text", "Nobody was hurt."))


def test_each_named_part_is_one_entry_with_its_own_points():
    got = [c for c in _chunks(BEFORE, _page(TITLE, *TEXT, NUMBER), AFTER) if c.page_physical == 2]
    assert [(c.kind, c.meta["heading_chain"]) for c in got] == [
        ("chart", ["Annual Report", "Harbour Report"]), ("paragraph", ["Annual Report", "Harbour Report"]),
        ("paragraph", ["Annual Report", "Harbour Report", "The Safety Report"]), ("paragraph", ["Annual Report", "Harbour Report", "The Money Report"])]
    assert got[2].meta["raw_text"] == "Lists the accidents of the year and what was done after each of them.\nNames the people who answer for safety."
    assert "Fuel" not in " ".join(c.text for c in got)


def test_the_picture_itself_says_one_thing_about_what_was_read():
    pic = next(c for c in _chunks(_page(TITLE, *TEXT, NUMBER)) if c.kind == "chart")
    assert "checked, no data: a picture behind the text" in pic.text and "accidents" not in pic.text
    assert "not yet read" not in str(pic.meta) and pic.meta["chart"]["status"].startswith("checked, no data") and pic.quality_flags == ["no_data"]


def test_the_part_goes_on_until_the_next_one_opens():
    got = _chunks(BEFORE, _page(TITLE, NUMBER), AFTER, _page(("Money", 160, 186, 69), NUMBER, n=4), _text_page(5, (D.KIND_PARAGRAPH, "text", "We earned more.")))
    chain = {c.text.split("\n")[-1]: c.meta["heading_chain"] for c in got if c.kind == "paragraph"}
    assert chain == {"Fuel cost more.": ["Annual Report", "Fuel costs"], "Nobody was hurt.": ["Annual Report", "Harbour Report", "Safety"],
                     "We earned more.": ["Annual Report", "Money"]}
    assert [c.text for c in got if c.kind == "heading" and c.page_physical in (2, 4)] == ["Harbour Report", "Money"]


def test_a_title_from_inside_one_part_does_not_stand_over_the_next():
    annex = _text_page(3, (D.KIND_HEADING, "doc_title", "Annex C"), (D.KIND_PARAGRAPH, "text", "Pensions."))
    got = _chunks(BEFORE, _page(TITLE, NUMBER), annex, _page(("Trust Accounts", 160, 186, 69), NUMBER, n=4), _text_page(5, (D.KIND_PARAGRAPH, "text", "We earned more.")))
    chain = {c.text.split("\n")[-1]: c.meta["heading_chain"] for c in got if c.kind == "paragraph"}
    assert (chain["Pensions."], chain["We earned more."]) == (["Harbour Report", "Annex C"], ["Trust Accounts"])


def test_no_word_is_lost_or_doubled():
    page = _page(TITLE, *TEXT, NUMBER)
    assert len(page.blocks) == 7 and sum(len(b.words) for b in page.blocks) == page.n_source_words      # the full stops count as words too
    assert sorted(w for b in page.blocks for w in b.words) == sorted(w for t, *_ in (TITLE, *TEXT, NUMBER) for w in re.findall(r"\w+|[^\w\s]", t))


def test_a_photographed_page_keeps_its_slanted_lines_in_the_picture():
    kinds = [b.kind for b in _page(TITLE, *TEXT, NUMBER, slant=38).blocks]
    assert kinds == [D.KIND_HEADING, D.KIND_CHART]


def test_other_pictures_stay_as_they_are():
    small = dict(box=(50, 160, 600, 700))
    heading = AFTER.blocks[0]
    for page in (_page(TITLE, *TEXT, **small), _page(TITLE, *TEXT, label="chart"), _page(*TEXT), _page(TITLE, *TEXT, before=[heading]),
                 _page(NUMBER), _page(TITLE, ("Sales Report", 700, 190, 66), *TEXT)):
        assert sum(b.kind == D.KIND_CHART for b in page.blocks) == 1 and len(page.blocks) == 1 + (heading in page.blocks)


def test_a_page_without_words_does_not_take_the_section_before_it():
    got = _chunks(_page(TITLE, NUMBER, n=1), _text_page(2, (D.KIND_HEADING, "paragraph_title", "Fuel costs"), (D.KIND_PARAGRAPH, "text", "Fuel cost more.")),
                  _page(NUMBER, n=3, label="chart"))
    assert next(c for c in got if c.page_physical == 3).meta["heading_chain"] == ["Harbour Report"]
    annex = _text_page(2, (D.KIND_HEADING, "doc_title", "Annex C"), (D.KIND_PARAGRAPH, "text", "Pensions."))
    got = _chunks(_page(TITLE, NUMBER, n=1), annex, _page(NUMBER, n=3, label="chart"))
    assert next(c for c in got if c.page_physical == 3).meta["heading_chain"] == ["Harbour Report"]


def _drawn(shapes: bytes) -> bytes:
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R>>", b"<</Length %d>>stream\n%s\nendstream" % (len(shapes), shapes)]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (i, o)
    return out + b"xref\n0 5\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at) + b"trailer<</Size 5/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)


def test_a_page_of_coloured_shapes_names_its_colours_and_a_shaded_one_does_not():
    flat = _drawn(b"0.7 0.13 0.14 rg 0 0 200 120 re f 0.06 0.16 0.24 rg 0 120 200 50 re f")
    shaded = _drawn(b"\n".join(b"%.3f 0.2 0.3 rg 0 %d 200 2 re f" % (i / 100, 2 * i) for i in range(100)))
    said = []
    for pdf in (flat, shaded):
        page = _page(NUMBER, n=1, label="chart")
        doc = D.Document(document_key="k" * 64, source_sha256="k" * 64, adapter="frozen_run", adapter_version="t", n_pages=1, pages=[page], binding={})
        A._name_colours(doc, pdf)
        said.append(_chunks(page)[0].text)
    assert "checked, no data: only coloured shapes (red, dark blue)" in said[0]
    assert "a picture with no words, numbers or scale in it" in said[1]
    assert I._colour_name((234, 245, 241)) == "pale green" and I._colour_name((239, 212, 202)) == "pale pink" and I._colour_name((195, 195, 204)) == "grey"
