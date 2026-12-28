"""Which section a piece of text is stored under. Made-up pages: (label, text, y0, y1)."""

from types import SimpleNamespace

from ticketgate import chunking as C
from ticketgate import docmodel as D

KIND = {"header": D.KIND_OTHER, "text": D.KIND_PARAGRAPH}


def _doc(*pages):
    out = [D.Page(physical=p, printed=None, printed_source=None, route="SCANNED", route_reason="", coord_space="", size=[1000, 1400],
                  blocks=[D.Block(block_id=f"p{p}-{i}", kind=KIND[lab] if lab in KIND else D.KIND_HEADING, label=lab, bbox=[100, y0, 900, y1],
                                  order=i, text=text, text_norm=D.clean_text(text), provenance=D.PROV_STAGE1)
                          for i, (lab, text, y0, y1) in enumerate(bs)]) for p, bs in enumerate(pages, 1)]
    return D.Document(document_key="d" * 64, source_sha256="d" * 64, adapter="frozen_run", adapter_version="", n_pages=len(out), pages=out, binding={})


def _sections(*pages):
    chunks = C.document_chunks("t", "p", "d" * 64, _doc(*pages), SimpleNamespace(count_tokens=lambda t: [1] * len(t)))[0]
    return [c.meta["heading_chain"] for c in chunks if c.kind == "paragraph"]


def _body(text="The lake was full."):
    return ("text", text, 300, 324)


def test_a_statement_title_on_two_pages_in_a_row_names_both():
    assert _sections([("header", "Statement of Boats", 80, 116), _body()],
                     [("header", "Statement of Crews 7\nfor the year", 80, 152), _body()],
                     [("header", "Statement of Crews\nfor the year", 80, 152), _body()]) == \
        [["Statement of Boats"], ["Statement of Crews 7 for the year"], ["Statement of Crews for the year"]]


def test_a_repeated_header_of_text_size_is_still_no_title():
    assert _sections([("paragraph_title", "Boats", 100, 130), _body()], [("header", "Lake report", 20, 42), _body()],
                     [("header", "Lake report", 20, 42), _body()]) == [["Boats"]] * 3


def test_a_heading_as_large_as_the_one_above_it_starts_a_part_of_its_own():
    audit, small = ("doc_title", "Audit of the lake", 80, 122), ("paragraph_title", "Scope", 200, 230)
    assert _sections([audit, small, _body()], [("header", "Statement of Boats", 80, 116), _body()], [small, _body()]) == \
        [["Audit of the lake", "Scope"], ["Statement of Boats"], ["Scope"]]
    assert _sections([audit, small, _body()], [("paragraph_title", "Fishing", 80, 124), _body()]) == [["Audit of the lake", "Scope"], ["Fishing"]]


def test_the_title_on_the_cover_stays_over_the_parts():
    cover = ("doc_title", "Lake report", 80, 160)
    assert _sections([cover, _body()], [("header", "Statement of Boats", 80, 116), _body()]) == [["Lake report"], ["Lake report", "Statement of Boats"]]
