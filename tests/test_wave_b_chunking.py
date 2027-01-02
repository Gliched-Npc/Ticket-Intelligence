"""Wave B (chunk-embed): reading order, figures, headings, paragraphs, ticks.

Synthetic, domain-agnostic PDFs and document models only. No database, no
GPU: the embedder is HashEmbedder (tests only).
"""

from __future__ import annotations

import os
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "fixtures")]

import make_fixtures as F  # noqa: E402
import pdfbuild  # noqa: E402
import pytest

from ticketgate import adapters as A  # noqa: E402
from ticketgate import chunking as C  # noqa: E402
from ticketgate import docmodel as D  # noqa: E402

FILL = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor "
        "incididunt ut labore et dolore magna aliqua ut enim ad minim veniam quis nostrud").split()


def _line(tag: str, k: int, n_words: int) -> str:
    words = [f"{tag}{k}"] + [FILL[(k * 3 + i) % len(FILL)] for i in range(n_words - 1)]
    return " ".join(words)


def _pdf(items: list, extra_objs: dict | None = None, xobject: bytes = b"",
         media=(612, 792)) -> bytes:
    """One page of text items (font, size, x, y-from-bottom, text), plus an
    optional image XObject drawn by extra content."""
    objs: dict[int, bytes] = {
        1: pdfbuild.CATALOG,
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        6: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
    }
    res = b"/Font << /F1 5 0 R /F2 6 0 R >>"
    content = F._text_ops(items)
    if extra_objs:
        objs.update(extra_objs)
        res += b" /XObject << /Im0 7 0 R >>"
        content = xobject + b"\n" + content
    objs[3] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents 4 0 R "
               b"/Resources << %s >> >>" % (media[0], media[1], res))
    objs[4] = pdfbuild.stream_obj(content)
    return pdfbuild.build_pdf(objs)


def _grey_image(w: int = 40, h: int = 30) -> bytes:
    raw = bytes((x * 5 + y * 3) % 256 for y in range(h) for x in range(w))
    return pdfbuild.stream_obj(zlib.compress(raw),
                               b"/Type /XObject /Subtype /Image /Width %d /Height %d "
                               b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode " % (w, h))


def _order_tags(doc: D.Document) -> list[str]:
    """First token of every line, in block reading order."""
    out = []
    for b in doc.pages[0].blocks:
        for ln in b.text.split("\n"):
            out.append(ln.split()[0] if ln.split() else "")
    return out


# --- reading order -------------------------------------------------------------------

def test_three_column_paper_reads_column_by_column():
    items = [("F2", 16, 40, 740, "Synthetic three column paper title")]
    for c, x in enumerate((40, 230, 420)):
        tag = "abc"[c]
        for k in range(12):
            items.append(("F1", 9, x, 700 - 12 * k, _line(tag, k, 6)))
    doc = A.NativeTextAdapter().build(_pdf(items))
    tags = [t for t in _order_tags(doc) if t[:1] in "abc" and t[1:].isdigit()]
    want = [f"{t}{k}" for t in "abc" for k in range(12)]
    assert tags == want
    assert not any(b.kind == D.KIND_TABLE for b in doc.pages[0].blocks)
    assert doc.pages[0].blocks[0].kind == D.KIND_HEADING
    assert doc.pages[0].n_source_words == sum(len(b.words) for b in doc.pages[0].blocks)


def test_boxed_sidebar_is_read_as_one_unit():
    items = [("F2", 16, 40, 740, "Synthetic report with a side box")]
    for k in range(16):
        items.append(("F1", 9, 40, 700 - 12 * k, _line("m", k, 11)))
    for k in range(6):
        items.append(("F1", 9, 420, 690 - 12 * k, _line("s", k, 6)))
    doc = A.NativeTextAdapter().build(_pdf(items))
    tags = [t for t in _order_tags(doc) if t[:1] in "ms" and t[1:].isdigit()]
    assert tags == [f"m{k}" for k in range(16)] + [f"s{k}" for k in range(6)]


def test_table_columns_are_not_cut_into_text_columns():
    items = [("F1", 10, 72, 700, "Table 1: Synthetic values")]
    rows = [("Item", "Year A", "Year B")] + [(f"Line item {k}", f"{k * 10 + 5}", f"{k * 7 + 3}")
                                              for k in range(6)]
    for r, (a, b, c) in enumerate(rows):
        y = 680 - 16 * r
        items += [("F1", 10, 72, y, a), ("F1", 10, 300, y, b), ("F1", 10, 400, y, c)]
    doc = A.NativeTextAdapter().build(_pdf(items))
    tables = [b for b in doc.pages[0].blocks if b.kind == D.KIND_TABLE]
    assert len(tables) == 1 and len(tables[0].table.readings["text_layer"].rows) == 6


def _blk(i, box, kind=D.KIND_PARAGRAPH):
    return D.Block(block_id=f"b{i}", kind=kind, label="text", bbox=box, order=0, text=f"t{i}",
                   text_norm=f"t{i}", provenance=D.PROV_OCR, words=[f"t{i}"])


def test_block_reading_order_n_columns_and_spanning_bands():
    # full-width title, three columns whose paragraph gaps line up, full-width footer
    blocks = [_blk(0, [100, 50, 1100, 100])]
    n = 1
    for c, x in enumerate((100, 450, 800)):
        for r, y in enumerate((150, 400)):
            blocks.append(_blk(n, [x, y, x + 300, y + 200]))
            n += 1
    blocks.append(_blk(n, [100, 1500, 1100, 1550]))
    A.reading_order(blocks, 1275.0)
    assert [b.block_id for b in blocks] == ["b0", "b1", "b2", "b3", "b4", "b5", "b6", "b7"]


# --- embedded figures in a digital PDF -------------------------------------------------

def _figure_pdf(img_box=(100, 400, 400, 600)) -> bytes:
    x0, y0, x1, y1 = img_box
    items = [("F2", 16, 72, 740, "Synthetic page with a figure"),
             ("F1", 10, 72, 710, "Body text above the figure explains what the image shows here."),
             ("F1", 10, 72, y1 + 10, "Figure 1: Synthetic measurements by group"),
             ("F1", 8, x0 + 20, y0 + 100, "Group one"), ("F1", 8, x0 + 150, y0 + 100, "Group two"),
             ("F1", 10, 72, 300, "Body text below the figure continues the discussion of results.")]
    draw = b"q %d 0 0 %d %d %d cm /Im0 Do Q" % (x1 - x0, y1 - y0, x0, y0)
    return _pdf(items, extra_objs={7: _grey_image()}, xobject=draw)


def test_embedded_image_becomes_a_figure_region():
    doc = A.NativeTextAdapter().build(_figure_pdf())
    page = doc.pages[0]
    charts = [b for b in page.blocks if b.kind == D.KIND_CHART]
    assert len(charts) == 1
    ch = charts[0]
    assert ch.chart["status"] == D.CHART_NOT_READ
    assert [l["text"] for l in ch.chart["ocr_lines"]] == ["Group one Group two"]
    assert ch.chart["caption"] == "Figure 1: Synthetic measurements by group"
    # words inside the figure are the figure's, counted once
    assert page.n_source_words == sum(len(b.words) for b in page.blocks)
    order = [b.kind for b in page.blocks]
    assert order.index(D.KIND_CHART) < max(i for i, k in enumerate(order) if k == D.KIND_PARAGRAPH)


def test_full_page_image_is_background_not_figure():
    doc = A.NativeTextAdapter().build(_figure_pdf((0, 0, 612, 792)))
    page = doc.pages[0]
    assert not any(b.kind == D.KIND_CHART for b in page.blocks)
    assert any("background" in n for n in page.notes)


def test_native_figure_is_chunked_and_conserved():
    from ticketgate import chunking as C
    from ticketgate import conservation as V
    from ticketgate.embedding import HashEmbedder
    doc = A.NativeTextAdapter().build(_figure_pdf())
    V.check_model(doc)
    chunks, info = C.document_chunks("t", "p", doc.source_sha256, doc, HashEmbedder())
    V.check_chunks(doc, chunks, info["skipped_blocks"])
    chart = [c for c in chunks if c.kind == C.K_CHART]
    assert len(chart) == 1 and "Group one" in chart[0].text


# --- frozen run: TEXT / MIXED / BLANK pages ----------------------------------------------

def _frozen_run(tmp_path, pdf_bytes: bytes, files: dict) -> str:
    import hashlib
    import json
    run = tmp_path / "run"
    base = {"tables_summary.json": [], "selected_readings.json": {"tables": [], "rule": "r"},
            "audit/a.json": {"ok": True}}
    for rel, obj in {**base, **files}.items():
        path = run.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(json.dumps(obj).encode("utf-8"))

    def sha(rel):
        return hashlib.sha256(run.joinpath(*rel.split("/")).read_bytes()).hexdigest()
    pinned = [r for r in list(base) + list(files) if r.endswith("result.json")
              or r in ("tables_summary.json", "selected_readings.json")]
    frozen = {"pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
              "outputs": {r: sha(r) for r in pinned}, "audit": {"audit/a.json": sha("audit/a.json")},
              "n_result_files": sum(1 for r in pinned if r.endswith("result.json")),
              "stage1_hash": "s1", "analysis_hash": "an"}
    (run / "FROZEN.json").write_bytes(json.dumps(frozen).encode("utf-8"))
    return str(run)


def test_frozen_run_reads_text_mixed_and_blank_pages(tmp_path):
    from ticketgate import conservation as V
    pdf = F._text_pdf_n([[("F1", 10, 72, 700, "page one")], [("F1", 10, 72, 700, "page two")],
                         [("F1", 10, 72, 700, "page three")]], media=(612, 792))

    def res(p, route, **kw):
        return {"physical_index": p, "printed_label": None, "printed_label_source": "none",
                "route": route, "route_reason": "test", **kw}
    tl1 = {"words": [{"text": t, "box_pt": [72 + 40 * i, 90, 72 + 40 * i + 30, 100]}
                     for i, t in enumerate(["alpha", "beta", "gamma"])]}
    ocr_line = {"text": "image words", "score": 0.95, "box": [200.0, 400.0, 400.0, 430.0],
                "words": [{"text": "image", "box": [200, 400, 290, 430]},
                          {"text": "words", "box": [300, 400, 400, 430]}]}
    tl2 = {"words": [{"text": "delta", "box_pt": [72, 90, 110, 100]},
                     # the same word as the OCR line, inside the image region: not doubled
                     {"text": "image", "box_pt": [100, 194, 135, 204]}]}
    files = {
        "pages/p001/result.json": res(1, "TEXT"),
        "pages/p001/text_layer.json": tl1,
        "pages/p002/result.json": res(2, "MIXED", ocr={"n_lines": 1, "orientation": None},
                                      tables=[], charts=[]),
        "pages/p002/words.json": {"size": [1275, 1650], "lines": [ocr_line]},
        "pages/p002/stage1.json": {"stage1_hash": "s1", "layout_regions": []},
        "pages/p002/text_layer.json": tl2,
        "pages/p003/result.json": res(3, "BLANK"),
    }
    doc = A.FrozenRunAdapter(_frozen_run(tmp_path, pdf, files)).build(pdf)
    p1, p2, p3 = doc.pages
    assert " ".join(b.text for b in p1.blocks) == "alpha beta gamma"
    assert p1.blocks[0].provenance == D.PROV_TEXT_LAYER and p1.size[0] > 1000
    assert sorted(w for b in p2.blocks for w in b.words) == ["delta", "image", "words"]
    assert p3.blank and not p3.blocks
    V.check_model(doc)


def _s2_row(label, cells):
    return {"label": label, "reading_by_x": [{"raw": c, "kinds": D.parse_number(c)[0],
                                              "value": D.parse_number(c)[1]} for c in cells]}


def _s2_table(rows):
    t = {"table_id": 0, "title": "Synthetic", "unit": {"unit": None, "raw": None, "source": None},
         "decision": {"decision": "d", "triggered": []},
         "stage1": {"reader": "s1", "rows": None, "arithmetic": None},
         "stage2": {"reader": "s2", "rows": rows, "arithmetic": {"status": "NOT_CHECKABLE"},
                    "unresolved": False, "row_check": None}}
    sel = {"class": "stage 2 selected", "selected": "stage2"}
    return A.FrozenRunAdapter("unused")._table(1, t, None, sel, None, {"rule": "r"})


def test_stage2_text_only_table_keeps_body_rows():
    rows = [_s2_row("Topic", ["Owner", "Status"])] + \
        [_s2_row(f"Topic {k}", [f"Team {k}", "Open"]) for k in range(5)]
    r = _s2_table(rows).readings["stage2"]
    assert r.columns == ["Owner", "Status"] and len(r.rows) == 5


def test_stage2_header_rows_are_capped():
    rows = [_s2_row(f"Head {k}", [f"Col {k}a", f"Col {k}b"]) for k in range(5)] + \
        [_s2_row("Value row", ["10", "20"])]
    r = _s2_table(rows).readings["stage2"]
    assert len(r.rows) == 6 - A.MAX_HEAD_ROWS


# --- headings: page titles and sticky sections -------------------------------------------

def _b(bid, kind, label, text, y):
    return D.Block(block_id=bid, kind=kind, label=label, bbox=[100, y, 900, y + 40], order=0,
                   text=text, text_norm=D.clean_text(text), provenance=D.PROV_OCR, words=text.split())


def _doc(pages_blocks):
    pages = [D.Page(physical=i + 1, printed=None, printed_source=None, route="SCANNED",
                    route_reason=None, coord_space="test", size=[1000, 1400], blocks=bl)
             for i, bl in enumerate(pages_blocks)]
    return D.Document(document_key="d" * 64, source_sha256="d" * 64, adapter="test",
                      adapter_version="t", n_pages=len(pages), pages=pages, binding={})


def _chunks(doc):
    from ticketgate import chunking as C
    from ticketgate.embedding import HashEmbedder
    return C.document_chunks("t", "p", doc.source_sha256, doc, HashEmbedder())


def test_non_running_page_title_kept_running_header_skipped():
    doc = _doc([
        [_b("a1", D.KIND_OTHER, "header", "Part two of the report", 20),
         _b("a2", D.KIND_HEADING, "paragraph_title", "Earlier topic", 100),
         _b("a3", D.KIND_PARAGRAPH, "text", "Prose about the earlier topic.", 200)],
        [_b("b1", D.KIND_OTHER, "header", "Part two of the report", 20),
         _b("b2", D.KIND_OTHER, "header", "Summary of quarterly balances", 60),
         _b("b3", D.KIND_PARAGRAPH, "text", "Prose under the page title.", 200)],
    ])
    chunks, info = _chunks(doc)
    paras = {c.meta["block_id"]: c for c in chunks if c.kind == "paragraph"}
    assert paras["a3"].meta["heading_chain"] == ["Earlier topic"]
    # the unique page title replaces the stale section from the page before
    assert paras["b3"].meta["heading_chain"] == ["Summary of quarterly balances"]
    skipped = {s["block_id"] for s in info["skipped_blocks"]}
    assert {"a1", "b1"} <= skipped and "b2" not in skipped
    assert not any("Part two" in c.text for c in chunks)


def test_continuation_paragraph_merged_across_layout_boxes():
    doc = _doc([
        [_b("a1", D.KIND_PARAGRAPH, "text", "The measured values rose across every", 100),
         _b("a2", D.KIND_PARAGRAPH, "text", "group in the second period of the study.", 300),
         _b("a3", D.KIND_PARAGRAPH, "text", "a new sentence never starts in lower case.", 500),
         _b("a4", D.KIND_PARAGRAPH, "text", "A separate paragraph without a full stop", 700)],
        [_b("b1", D.KIND_PARAGRAPH, "text", "continues on the next page but is not joined.", 100)],
    ])
    chunks, _ = _chunks(doc)
    paras = {c.meta["block_id"]: c for c in chunks if c.kind == "paragraph"}
    assert set(paras) == {"a1", "a3", "a4", "b1"}
    assert paras["a1"].meta["continuation_blocks"] == ["a2"]
    assert "every\ngroup in the second" in paras["a1"].text
    assert "continuation_joined" in paras["a1"].quality_flags
    assert "continuation_blocks" not in paras["a3"].meta


# --- align_rows across readings ------------------------------------------------------------

def _reading(rows):
    return D.Reading(name="r", reader="r", provenance=D.PROV_OCR, columns=["a", "b"],
                     label_header=None, headers_complete=True, arithmetic="NOT_CHECKABLE",
                     rows=[D.Row(label=l, cells=[D.Cell(raw=v, kinds=D.parse_number(v)[0],
                                                        value=D.parse_number(v)[1]) for v in vals])
                           for l, vals in rows])


def test_align_rows_matches_misread_labels_by_values():
    from ticketgate import chunking as C
    prim = _reading([("Opening balance", ["10", "20"]), ("Movement in yaer", ["5", "(3)"]),
                     ("", ["15", "17"]), ("Notes", ["-", "-"])])
    alt = _reading([("Opening balance", ["10", "20"]), ("Total", ["15", "17"]),
                    ("Movement in the year", ["5", "(3)"]), ("Other", ["-", "-"])])
    assert C.align_rows(prim, alt) == [0, 2, 1, None]


def test_align_rows_values_never_match_different_numbers():
    from ticketgate import chunking as C
    prim = _reading([("Item one", ["1", "2"])])
    alt = _reading([("Item two", ["1", "3"])])
    assert C.align_rows(prim, alt) == [None]


def test_the_next_column_names_a_row_only_where_the_first_does_not():
    from ticketgate import chunking as C
    rows = [("Price risk", ["Ferry shares", "1.3"]), ("Price risk", ["Harbour loan", "(0.2)"])]
    assert C.also_named(_reading(rows)) == [["Ferry shares"], ["Harbour loan"]]
    assert C.also_named(_reading([rows[0], ("Tide risk", ["Pier", "4"])])) == [[], []]             # the first column is enough
    assert C.also_named(_reading([("", ["Boats", "4"]), ("", ["5", "6"])])) == [["Boats"], []]


def test_the_same_words_in_other_columns_are_no_difference():
    from ticketgate import chunking as C
    prim = _reading([("Price risk", ["Ferry shares", "1.3"]), ("Price risk", ["Harbour loan", "(0.2)"]), ("Tide risk", ["Pier", "4"])])
    alt = _reading([("Price risk Ferry shares", ["1.3", ""]), ("Price risk Harbour loan", ["0.2", ""]), ("Tide risk Pier", ["4", ""])])
    # the second row lost its brackets: that is a difference and stays one
    assert C.cut_differently(prim, alt, [None, None, None]) == {0: 0, 2: 2}
    assert C.cut_differently(prim, alt, [0, None, None]) == {2: 2}


# --- figure geometry: y-axis tick labels ----------------------------------------------------

def _ln(text, box, score=0.99):
    return {"text": text, "box": [float(v) for v in box], "score": score}


def test_y_axis_tick_labels_are_not_values():
    from ticketgate import figure_geometry as G
    ticks = [_ln(str(v), [10, 400 - 80 * k, 40, 430 - 80 * k]) for k, v in enumerate((0, 25, 50, 75, 100))]
    bars = [_ln("62", [120, 150, 170, 180]), _ln("Group one", [110, 190, 180, 205]),
            _ln("38", [260, 230, 310, 260]), _ln("Group two", [250, 270, 320, 285])]
    res = G.group_lines(ticks + bars, [0, 0, 400, 450])
    assert res["axis_ticks"] == ["100", "75", "50", "25", "0"]
    assert [(g["key"], g["label"]) for g in res["groups"]] == [("62", "Group one"), ("38", "Group two")]
    text = G.render(res, "page 1", "r0")
    assert "Axis scale labels (not values): 100 | 75 | 50 | 25 | 0" in text


def test_uneven_numeric_stack_is_not_an_axis():
    from ticketgate import figure_geometry as G
    vals = [_ln(v, [10, y, 40, y + 30]) for v, y in (("7", 50), ("19", 130), ("4", 210))]
    assert G.group_lines(vals, [0, 0, 400, 450])["axis_ticks"] == []


# --- embed worker: pin check with a stamp cache ----------------------------------------------

def _embed_worker():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "embed_worker_t", os.path.join(os.path.dirname(HERE), "scripts", "embed_worker.py"))
    mod = importlib.util.module_from_spec(spec)
    saved = sys.stdout
    try:
        spec.loader.exec_module(mod)      # the worker moves stdout aside at import
    finally:
        sys.stdout = saved
    return mod


def test_embed_worker_pin_cache_skips_unchanged_and_catches_changes(tmp_path):
    import hashlib
    W = _embed_worker()
    model = tmp_path / "model"
    (model / "sub").mkdir(parents=True)
    (model / "a.bin").write_bytes(b"weights one")
    (model / "sub" / "b.json").write_bytes(b"{}")
    expect = {"a.bin": hashlib.sha256(b"weights one").hexdigest(),
              "sub/b.json": hashlib.sha256(b"{}").hexdigest()}
    cache = str(tmp_path / "pins.json")
    bad, how = W.check_pins(str(model), expect, cache)
    assert bad == [] and set(how.values()) == {"full sha256"}
    bad, how = W.check_pins(str(model), expect, cache)
    assert bad == [] and all(v.startswith("size+mtime") for v in how.values())
    os.utime(model / "a.bin", (1, 1))
    with open(cache, encoding="utf-8"):                    # another worker reads the cache at the same moment: no crash
        assert W.check_pins(str(model), expect, cache)[0] == []
    assert not list(tmp_path.glob("*.tmp"))
    (model / "a.bin").write_bytes(b"weights two")          # changed file: hashed again, refused
    bad, how = W.check_pins(str(model), expect, cache)
    assert bad == ["a.bin: hash differs"]
    assert W.check_pins(str(model), dict(expect, **{"c.bin": "0" * 64}), None)[0][0] == "c.bin: missing"


def _cells(label, cells):
    return {"label": label, "reading_by_x": [None if c is None else
                                             {"raw": c, "kinds": D.parse_number(c)[0], "value": D.parse_number(c)[1]}
                                             for c in cells]}


def test_stage2_phantom_leaf_header_cell_is_dropped():
    # A two-row header read one leaf cell too many ("Actual" twice under one group):
    # the prior-year group label lands right of its data and a column no body row fills
    # appears. The header must line up with the body again.
    rows = [_cells("Item", ["This year", None, None, "Last year", None]),
            _cells("", ["Budget", "Actual", "Actual", "Actual", None]),
            _cells("Staff", ["10", "12", "9", None, None]),
            _cells("Rent", ["5", "6", "4", None, None])]
    r = _s2_table(rows).readings["stage2"]
    assert r.columns == ["This year Budget", "This year Actual", "Last year Actual"]
    assert [c.raw for c in r.rows[0].cells] == ["10", "12", "9"] and r.headers_complete


def test_stage2_repeated_leaf_label_kept_when_body_fills_it():
    rows = [_cells("Item", ["Current", None, "Prior", None]),
            _cells("", ["Total", "Total", "Total", "Total"]),
            _cells("Staff", ["1", "2", "3", "4"])]
    assert _s2_table(rows).readings["stage2"].columns == ["Current Total"] * 2 + ["Prior Total"] * 2



def test_stage2_group_span_read_too_wide_is_narrowed():
    # "Plan" read over three columns where its data fills two; the next group shifts back.
    rows = [_cells("Item", ["Spent", "Plan", None, None, "Prior year"]),
            _cells("", [None, "Base", "Extra", None, None]),
            _cells("Staff", ["10", "8", "3", "9", None])]
    assert _s2_table(rows).readings["stage2"].columns == ["Spent", "Plan Base", "Plan Extra", "Prior year"]


@pytest.mark.parametrize("prev,nxt,joined", [
    ("The port deals with major lines (Alba,", "Borea, Corvo), and with small ones.", True),        # a bracket closed in the next piece
    ("Fees rose to 40 (last year: 35 and", "£38 before that).", True),
    ("The quay is run by the", "Harbour Board of the town.", True),
    ("It serves Northport,", "Southport and the islands.", True),
    ("Reports on Policies and", "Procedures are kept.", True),
    ("The board met twice", "Harbour Board", False),                                                # may be a title: nothing says it goes on
    ("The quay is safe; and", "The cranes were tested.", False),                                    # the next item of a list
    ("The quay is safe, and", "• the cranes were tested.", False),
    ("It serves the town.", "Southport is next.", False),
    ("See the note (page 4", "Harbour Board (new) meets.", False),                                  # the bracket closed there is another one
])
def test_a_sentence_cut_before_a_name_or_a_number_goes_on(prev, nxt, joined):
    assert C.continues(prev, nxt) is joined
