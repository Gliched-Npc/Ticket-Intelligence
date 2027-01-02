"""Task 5e B3: chunk hygiene, on hand-made synthetic documents.

1. Layout regions labelled header / footer / number are page furniture: not
   chunk text, not a heading, kept as metadata of the page's chunks.
2. A list's intro line stays in one chunk with its bullet items.
"""

from __future__ import annotations

from ticketgate import chunking as C
from ticketgate import conservation as K
from ticketgate import docmodel as D


def _b(bid, kind, label, text, y):
    return D.Block(block_id=bid, kind=kind, label=label, bbox=[100.0, y, 900.0, y + 30.0], order=0,
                   text=text, text_norm=D.clean_text(text), provenance=D.PROV_OCR, words=text.split())


def _doc(pages_blocks):
    pages = []
    for i, blocks in enumerate(pages_blocks):
        pages.append(D.Page(physical=i + 1, printed=str(i + 1), printed_source=None, route="SCANNED",
                            route_reason=None, coord_space="px150_upright", size=[1275, 1650],
                            blocks=blocks, n_source_words=sum(len(b.words) for b in blocks)))
    return D.Document(document_key="d" * 64, source_sha256="d" * 64, adapter="frozen_run",
                      adapter_version="t", n_pages=len(pages), pages=pages, binding={})


class _Emb:
    def count_tokens(self, texts):
        return [len(t.split()) for t in texts]


def _chunks(doc):
    return C.document_chunks("t" * 8, "p" * 8, "s" * 64, doc, _Emb())


def test_header_footer_and_page_number_regions_are_metadata_not_text_or_headings():
    doc = _doc([
        [_b("p1-b1", D.KIND_OTHER, "header", "Harbour Board Quarterly Review", 20),
         _b("p1-b2", D.KIND_HEADING, "paragraph_title", "Fleet renewal", 120),
         _b("p1-b3", D.KIND_PARAGRAPH, "text", "Two vessels were ordered in the quarter.", 170),
         _b("p1-b4", D.KIND_OTHER, "footer", "Prepared by the harbour office", 1580),
         _b("p1-b5", D.KIND_OTHER, "number", "14", 1610)],
        # a header region the layout model also called a heading-like block: still furniture
        [_b("p2-b1", D.KIND_HEADING, "header", "Harbour Board Quarterly Review (continued)", 20),
         _b("p2-b2", D.KIND_PARAGRAPH, "text", "Crew training hours rose in the quarter.", 170)],
        [_b("p3-b1", D.KIND_OTHER, "number", "16", 1610)],
    ])
    chunks, report = _chunks(doc)
    text = "\n".join(c.text for c in chunks)
    for furniture in ("Harbour Board Quarterly Review", "Prepared by the harbour office"):
        assert furniture not in text
    assert all(c.text.strip() != "14" for c in chunks)
    chains = [h for c in chunks for h in c.meta["heading_chain"]] if chunks else []
    assert "Fleet renewal" in chains and not any("Harbour Board" in h for h in chains)
    p1 = [c for c in chunks if c.page_physical == 1]
    assert p1 and all([f["label"] for f in c.meta["page_furniture"]] == ["header", "footer", "number"]
                      for c in p1)
    p2 = [c for c in chunks if c.page_physical == 2]
    assert p2[0].meta["page_furniture"][0]["text"] == "Harbour Board Quarterly Review (continued)"
    assert sorted(s["reason"] for s in report["skipped_blocks"]) == sorted(
        ["page furniture (layout label header)"] * 2 + ["page furniture (layout label footer)"]
        + ["page furniture (layout label number)"] * 2)
    cons = K.check_chunks(doc, chunks, report["skipped_blocks"])
    assert cons["n_problems"] == 0 and cons["n_furniture_words"] == 16
    assert cons["page_reasons"][3].startswith("page furniture only")


def test_a_list_intro_stays_with_its_bullets_in_one_chunk():
    doc = _doc([
        [_b("p1-b1", D.KIND_HEADING, "paragraph_title", "Loans", 100),
         _b("p1-b2", D.KIND_PARAGRAPH, "text", "The loans made in the year were to:", 150),
         _b("p1-b3", D.KIND_PARAGRAPH, "text", "•Harbour Dredging Fund (to the port authority); and", 190),
         _b("p1-b4", D.KIND_PARAGRAPH, "text", "• Ferry Renewal Trust – Loan Investments.", 230),
         _b("p1-b5", D.KIND_PARAGRAPH, "text", "No other loans were made.", 300),
         _b("p1-b6", D.KIND_PARAGRAPH, "text", "Items reviewed:", 360),
         _b("p1-b7", D.KIND_PARAGRAPH, "text", "(a) berth fees", 400),
         _b("p1-b8", D.KIND_PARAGRAPH, "text", "- pilotage", 440),
         _b("p1-b9", D.KIND_PARAGRAPH, "text", "1. harbour dues", 480)],
        [_b("p2-b1", D.KIND_PARAGRAPH, "text", "• a bullet on the next page stays apart", 100)],
    ])
    chunks, _ = _chunks(doc)
    paras = [c for c in chunks if c.kind == C.K_PARAGRAPH]
    first = paras[0]
    assert "The loans made in the year were to:" in first.text
    assert "Harbour Dredging Fund" in first.text and "Ferry Renewal Trust" in first.text
    assert first.meta["list_blocks"] == ["p1-b2", "p1-b3", "p1-b4"] and "list_joined" in first.quality_flags
    assert first.text.startswith("Section: Loans\n")
    assert paras[1].meta["raw_text"] == "No other loans were made." and "list_blocks" not in paras[1].meta
    assert paras[2].meta["list_blocks"] == ["p1-b6", "p1-b7", "p1-b8", "p1-b9"]
    assert paras[3].page_physical == 2 and "list_blocks" not in paras[3].meta
    assert len(paras) == 4
    # every word is still in a chunk
    _, report = _chunks(doc)
    assert K.check_chunks(doc, chunks, report["skipped_blocks"])["n_problems"] == 0


class _SplitEmb(_Emb):
    def embed(self, texts):
        import numpy as np
        v = np.zeros((len(texts), 4))
        v[:, 0] = 1.0
        return v


def test_a_long_list_is_split_at_its_items_and_every_piece_keeps_the_intro():
    """C1 found it: a joined list over the token limit was one 'sentence'
    (no sentence break before a bullet) and was never split."""
    items = [_b("p1-b1", D.KIND_PARAGRAPH, "text", "The works finished in the year were:", 100)]
    for k in range(12):
        items.append(_b(f"p1-b{k + 2}", D.KIND_PARAGRAPH, "text",
                        f"• lock gate {k + 1} rebuilt with oak from the estate and rehung by the crew", 140 + 40 * k))
    doc = _doc([items])
    chunks, report = C.document_chunks("t" * 8, "p" * 8, "s" * 64, doc, _SplitEmb(), token_limit=60)
    paras = [c for c in chunks if c.kind == C.K_PARAGRAPH]
    assert report["paragraphs_split"] == 1 and len(paras) > 1
    assert all("over_token_limit_single_sentence" not in c.quality_flags for c in paras)
    assert paras[0].text.startswith("The works finished in the year were:")
    for c in paras[1:]:
        assert c.text.startswith("List: The works finished in the year were:\n• lock gate"), c.text[:80]
    assert all(c.token_count <= 60 + 10 for c in paras)
    assert K.check_chunks(doc, chunks, report["skipped_blocks"])["n_problems"] == 0


def _sections(*blocks):
    return {c.text.split("\n")[-1]: c.text.split("\n")[0] for c in _chunks(_doc([list(blocks)]))[0] if c.kind == C.K_PARAGRAPH}


def test_a_table_title_as_large_as_the_heading_above_it_ends_that_section():
    got = _sections(_b("b1", D.KIND_HEADING, "paragraph_title", "8. Cash", 100), _b("b2", D.KIND_PARAGRAPH, "text", "Cash rose.", 140),
                    _b("b3", D.KIND_HEADING, "table_title", "9. Trade payables", 200), _b("b4", D.KIND_PARAGRAPH, "text", "Payables fell.", 400),
                    _b("b5", D.KIND_HEADING, "table_title", "the amounts are shown below:", 500), _b("b6", D.KIND_PARAGRAPH, "text", "Other text.", 600))
    assert got == {"Cash rose.": "Section: 8. Cash", "Payables fell.": "Section: 9. Trade payables", "Other text.": "Section: 9. Trade payables"}


def test_a_small_table_title_stays_under_its_section():
    big = _b("b1", D.KIND_HEADING, "paragraph_title", "8. Cash", 100)
    big.bbox[3] = 160.0
    got = _sections(big, _b("b2", D.KIND_HEADING, "table_title", "Cash by year", 200), _b("b3", D.KIND_PARAGRAPH, "text", "Cash rose.", 400))
    assert got == {"Cash rose.": "Section: 8. Cash"}


def test_a_running_line_down_the_side_or_seen_as_a_header_elsewhere_is_no_text():
    def b(bid, label, text, box):
        x = _b(bid, D.KIND_OTHER if label == "header" else D.KIND_PARAGRAPH, label, text, 0)
        x.bbox = box
        return x
    tab, side = [1100.0, 20.0, 1200.0, 44.0], [20.0, 700.0, 44.0, 1100.0]
    doc = _doc([[b(f"p{i}-1", "header" if i < 2 else "text", "Annexes", tab), b(f"p{i}-2", "aside_text", "Annual Report 2031", side),
                 b(f"p{i}-3", "text", f"Body {'abc'[i]}", [100.0, 300.0, 900.0, 330.0])] for i in range(3)])
    D.mark_running_headers(doc.pages)
    assert [x.text for _, x in doc.blocks() if D.FLAG_RUNNING not in x.flags] == ["Body a", "Body b", "Body c"]
    one = _doc([[b("p0-1", "text", "Annexes", tab)], [b("p1-1", "header", "Annexes", tab)]])
    D.mark_running_headers(one.pages)
    assert D.FLAG_RUNNING not in one.pages[0].blocks[0].flags                 # seen as a header only once: not enough


def test_the_name_up_the_side_of_a_chart_says_what_its_values_are():
    b = _b("c1", D.KIND_CHART, "chart", "", 100)
    line = lambda text, x0, y0, x1, y1: {"text": text, "box": [x0, y0, x1, y1], "score": 0.99}
    row = {"name": "2031", "values": [{"text": "about 5", "how": "measured", "sure": True}], "beside": []}
    b.chart = {"caption": "Income by year", "ocr_lines": [line("Income (£m)", 100, 200, 120, 330), line("2031", 200, 400, 240, 420)],
               "checked": {"axis": "x", "series": ["Income"], "how": "measured", "rows": [row], "left_over": []}}
    doc = _doc([[b]])
    chart = C.chart_chunk("t" * 8, "p" * 8, "s" * 64, doc, doc.pages[0], b)
    text = C.chart_values_chunk("t" * 8, "p" * 8, "s" * 64, doc, doc.pages[0], b, chart).text
    assert "The values are: Income (£m)" in text and "2031: approximately 5" in text and "approximate, not exact, because no number is printed" in text
