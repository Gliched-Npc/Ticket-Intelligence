"""Task 5b units: document model, adapters, chunking, conservation, query rules.

No database and no GPU: the embedder here is HashEmbedder (tests only).
"""

from __future__ import annotations

import hashlib
import json
import os

import numpy as np
import pytest

import make_fixtures as F
from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import conservation as V
from ticketgate import docmodel as D
from ticketgate import retrieve as RT
from ticketgate.embedding import HashEmbedder, check_vectors

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TICKET = "00000000-0000-4000-8000-000000000001"
PART = "00000000-0000-4000-8000-000000000002"


@pytest.fixture(scope="module")
def syn_doc() -> D.Document:
    return A.NativeTextAdapter().build(F.synthetic_report_pdf())


def _table_block(doc):
    return next((p, b) for p in doc.pages for b in p.blocks if b.kind == D.KIND_TABLE)


# --- document model ------------------------------------------------------------

def test_parse_number_rules():
    assert D.parse_number("(300)") == (["number", "bracket_negative"], -300.0)
    assert D.parse_number("-") == (["dash_empty"], None)
    assert D.parse_number("–") == (["dash_empty"], None)
    assert D.parse_number("1,200") == (["number"], 1200.0)
    assert D.parse_number("4%") == (["number", "percent"], 4.0)
    assert D.parse_number("Staff costs") == (["text"], None)


def test_clean_text_is_a_second_field():
    raw = "reserves policy – the target"
    assert D.clean_text(raw) == "reserves policy - the target"
    assert raw != D.clean_text(raw)


def test_native_adapter_reads_synthetic_pdf(syn_doc):
    assert syn_doc.adapter == "native_text"
    assert syn_doc.n_pages == 3
    assert syn_doc.source_sha256 == hashlib.sha256(F.synthetic_report_pdf()).hexdigest()
    page, block = _table_block(syn_doc)
    assert page.physical == 2
    t = block.table
    r = t.readings[t.primary]
    assert t.title == "Table 1: Operating costs (£000)"
    assert t.unit == "£000"
    assert r.columns == ["2031", "2030"] and r.headers_complete
    assert [row.label for row in r.rows] == ["Staff costs", "Depreciation", "Grants received", "Total"]
    dep = r.rows[1].cells[0]
    assert (dep.raw, dep.value, "bracket_negative" in dep.kinds) == ("(300)", -300.0, True)
    assert r.rows[2].cells[0].kinds == ["dash_empty"]
    assert r.arithmetic == "PASS"
    assert t.quality_class == D.Q_STAGE1_ONLY
    V.check_model(syn_doc)


def test_running_footers_marked_not_deleted(syn_doc):
    for p in syn_doc.pages:
        running = [b for b in p.blocks if D.FLAG_RUNNING in b.flags]
        assert len(running) == 1
        b = running[0]
        assert b.text == F.SYN_FOOTER.format(n=p.physical)   # raw text kept
        assert b.kind == D.KIND_OTHER and "kind_was:paragraph" in b.flags
        assert p.printed == str(p.physical)


def test_native_adapter_empty_page_is_blank():
    from pdfbuild import clean_pdf    # one page, empty text layer, nothing drawn
    doc = A.NativeTextAdapter().build(clean_pdf())
    assert all(p.blank and p.route == "TEXT_LAYER" for p in doc.pages)
    V.check_model(doc)


def _one_page(content: bytes):
    from pdfbuild import CATALOG, PAGES, PAGE, build_pdf, stream_obj
    return A.NativeTextAdapter().build(build_pdf({1: CATALOG, 2: PAGES, 3: PAGE, 4: stream_obj(content)}))


def test_native_adapter_background_box_page_is_blank():
    doc = _one_page(b"0.9 g 0 0 200 200 re f")       # a full-page coloured box, nothing else
    assert all(p.blank and p.route == "TEXT_LAYER" for p in doc.pages)
    V.check_model(doc)


_MANY_SHAPES = b" ".join(b"%d 10 m %d 20 l S" % (i, i) for i in range(10, 60))
_ONE_LONG_SHAPE = b"10 10 m " + b" ".join(b"%d %d l" % (i, 10 + i % 7) for i in range(11, 120)) + b" S"


@pytest.mark.parametrize("content", [_MANY_SHAPES, _ONE_LONG_SHAPE])
def test_native_adapter_textless_drawn_page_is_noted_not_stopped(content):
    # no text, no image, much drawn: nothing to OCR, so blank with a note (the screen routes it the same)
    doc = _one_page(content)
    assert all(p.route == "TEXT_LAYER" and p.blank for p in doc.pages)
    assert any("text drawn as outlines is not read" in n for n in doc.pages[0].notes)
    V.check_model(doc)


def test_native_adapter_divider_title_is_read():
    # a section divider: a short title over a large drawing (UKSA pages 6, 12, 128)
    doc = _one_page(b"BT /F1 24 Tf 20 100 Td (Accounts 04) Tj ET " + _MANY_SHAPES)
    p = doc.pages[0]
    assert p.route == "TEXT_LAYER" and not p.blank and "Accounts 04" in " ".join(b.text for b in p.blocks)
    V.check_model(doc)


def test_native_adapter_textless_page_with_image_needs_ocr():
    doc = _one_page(b"q 100 0 0 100 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \x80 EI Q")
    assert all(p.route == "NEEDS_OCR" and not p.blank for p in doc.pages)
    with pytest.raises(V.ConservationError):
        V.check_model(doc)


def test_model_hash_is_deterministic():
    a = A.NativeTextAdapter().build(F.synthetic_report_pdf())
    b = A.NativeTextAdapter().build(F.synthetic_report_pdf())
    assert a.model_sha256() == b.model_sha256()


# --- frozen run adapter (fake run in tmp_path) ----------------------------------

def _fake_run(tmp_path, pdf_bytes: bytes):
    run = tmp_path / "run"
    (run / "pages" / "p001").mkdir(parents=True)
    files = {"pages/p001/result.json": {"physical_index": 1},
             "tables_summary.json": [], "selected_readings.json": {"tables": []},
             "audit/a.json": {"ok": True}}
    for rel, obj in files.items():
        path = run.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(json.dumps(obj).encode("utf-8"))
    sha = {rel: hashlib.sha256(run.joinpath(*rel.split("/")).read_bytes()).hexdigest()
           for rel in files}
    frozen = {"pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
              "outputs": {k: v for k, v in sha.items() if not k.startswith("audit/")},
              "audit": {"audit/a.json": sha["audit/a.json"]},
              "n_result_files": 1, "stage1_hash": "x", "analysis_hash": "y"}
    (run / "FROZEN.json").write_bytes(json.dumps(frozen).encode("utf-8"))
    return run


def test_frozen_verify_passes_on_untouched_run(tmp_path):
    run = _fake_run(tmp_path, b"%PDF-1.4 fake")
    rep = A.FrozenRunAdapter(str(run)).verify()
    assert rep["verified_files"] == 4


def test_frozen_verify_fails_on_tampered_file(tmp_path):
    run = _fake_run(tmp_path, b"%PDF-1.4 fake")
    (run / "tables_summary.json").write_bytes(b"[{}]")
    with pytest.raises(A.FrozenRunMismatch, match="tables_summary.json"):
        A.FrozenRunAdapter(str(run)).verify()


def test_frozen_verify_fails_on_extra_page(tmp_path):
    run = _fake_run(tmp_path, b"%PDF-1.4 fake")
    (run / "pages" / "p002").mkdir()
    (run / "pages" / "p002" / "result.json").write_bytes(b"{}")
    with pytest.raises(A.FrozenRunMismatch, match="differ from the frozen list"):
        A.FrozenRunAdapter(str(run)).verify()


def test_frozen_verify_fails_on_missing_file(tmp_path):
    run = _fake_run(tmp_path, b"%PDF-1.4 fake")
    os.remove(run / "audit" / "a.json")
    with pytest.raises(A.FrozenRunMismatch, match="missing"):
        A.FrozenRunAdapter(str(run)).verify()


def test_frozen_bind_refuses_other_pdf(tmp_path):
    run = _fake_run(tmp_path, b"%PDF-1.4 fake")
    with pytest.raises(A.FrozenRunMismatch, match="sha256"):
        A.FrozenRunAdapter(str(run)).bind(F.synthetic_report_pdf())


def test_unknown_selection_class_raises():
    with pytest.raises(A.AdapterError, match="unknown selection class"):
        A.quality_class({"class": "something new"})


def test_real_frozen_run_verifies_if_present():
    run = os.path.join(PROJECT_ROOT, "work", "extract_run")
    if not os.path.isfile(os.path.join(run, "FROZEN.json")):
        pytest.skip("work/extract_run not present")
    rep = A.FrozenRunAdapter(run).verify()     # read-only: hashes files, writes nothing
    assert rep["verified_files"] > 0


# --- table chunks ----------------------------------------------------------------

def _table_doc(columns, rows_a, rows_b=None):
    def reading(name, rows):
        return D.Reading(name=name, reader=name, provenance=D.PROV_OCR, columns=list(columns),
                         label_header="Item", headers_complete=all(columns),
                         rows=[D.Row(label=l, cells=[D.Cell(raw=v, kinds=D.parse_number(v)[0],
                                                            value=D.parse_number(v)[1]) for v in vals])
                               for l, vals in rows],
                         arithmetic="NOT_CHECKABLE")
    readings = {"stage1": reading("stage1", rows_a)}
    if rows_b is not None:
        readings["stage2"] = reading("stage2", rows_b)
    t = D.TableData(table_key="t1", title="Demo table (£m)", unit="£m", unit_raw="£m",
                    unit_source="title", readings=readings, selected=None, primary="stage1",
                    alternate="stage2" if rows_b is not None else None,
                    quality_class=D.Q_UNRESOLVED if rows_b is not None else D.Q_STAGE1_ONLY)
    b = D.Block(block_id="b1", kind=D.KIND_TABLE, label="table", bbox=[0, 0, 1, 1], order=0,
                text="", text_norm="", provenance=D.PROV_OCR, table=t)
    page = D.Page(physical=5, printed="4", printed_source="test", route="SCANNED", route_reason=None,
                  coord_space="test", size=None, blocks=[b])
    doc = D.Document(document_key="k" * 64, source_sha256="k" * 64, adapter="native_text",
                     adapter_version="t", n_pages=1, pages=[page], binding={})
    return doc, page, b


def test_row_chunks_carry_every_header():
    doc, page, b = _table_doc(["2031", "2030"], [("Staff", ["10", "9"]), ("Total", ["10", "9"])])
    out = C.table_chunks(TICKET, PART, "s" * 64, doc, page, b, ["Costs"])
    assert [c.kind for c in out] == [C.K_TABLE, C.K_TABLE_ROW, C.K_TABLE_ROW]
    for c in out[1:]:
        assert "2031: " in c.text and "2030: " in c.text
        assert "Section: Costs" in c.text and "Unit: £m" in c.text
        assert c.meta["table_chunk_id"] == out[0].chunk_id


def test_unknown_header_is_said_in_words():
    doc, page, b = _table_doc(["2031", None], [("Staff", ["10", "9"])])
    out = C.table_chunks(TICKET, PART, "s" * 64, doc, page, b)
    assert "column 2 header unknown: 9" in out[1].text
    assert "headers_incomplete" in out[1].quality_flags


def test_alternate_values_included_where_they_differ():
    doc, page, b = _table_doc(["2031"], [("Staff", ["10"]), ("Rent", ["5"])],
                              [("Staff", ["10"]), ("Rent", ["8"])])
    out = C.table_chunks(TICKET, PART, "s" * 64, doc, page, b)
    staff, rent = out[1], out[2]
    assert "Alternate reading" not in staff.text.split("Quality")[0]
    assert staff.meta["alternate_row"] is None
    assert "Alternate reading (stage2), row Rent: 2031: 8" in rent.text
    assert rent.meta["alternate_row"]["values"] == ["8"]
    assert "Rent: 8" in out[0].text            # whole-table chunk lists differing rows
    # both readings kept, neither overwritten
    assert b.table.readings["stage1"].rows[1].cells[0].raw == "5"
    assert b.table.readings["stage2"].rows[1].cells[0].raw == "8"


def test_align_rows_does_not_match_partial_labels():
    doc, page, b = _table_doc(["x"], [("Total assets", ["1"])],
                              [("Total assets less current liabilities", ["2"])])
    t = b.table
    assert C.align_rows(t.readings["stage1"], t.readings["stage2"]) == [None]


# --- prose chunks ------------------------------------------------------------------

def test_document_chunks_on_synthetic(syn_doc):
    chunks, info = C.document_chunks(TICKET, PART, syn_doc.source_sha256, syn_doc, HashEmbedder())
    kinds = sorted(c.kind for c in chunks)
    assert kinds == sorted([C.K_HEADING, C.K_PARAGRAPH, C.K_PARAGRAPH, C.K_TABLE] + [C.K_TABLE_ROW] * 4
                           + [C.K_PARAGRAPH])
    para = [c for c in chunks if c.kind == C.K_PARAGRAPH and c.page_physical == 3][0]
    assert para.meta["heading_chain"] == ["Outlook"]
    assert "–" in [c for c in chunks if "reserves" in c.text][0].text      # raw kept
    for c in chunks:
        assert c.part_id == PART and c.document_key == syn_doc.document_key
        assert c.text_sha256 == D.sha256_text(c.text)
    rep = V.check_chunks(syn_doc, chunks, info["skipped_blocks"])
    assert rep["n_uncovered_words"] == 0
    assert len(info["skipped_blocks"]) == 3           # one running footer per page, with reason


def test_chunk_ids_are_stable(syn_doc):
    a, _ = C.document_chunks(TICKET, PART, syn_doc.source_sha256, syn_doc, HashEmbedder())
    b, _ = C.document_chunks(TICKET, PART, syn_doc.source_sha256, syn_doc, HashEmbedder())
    assert [c.chunk_id for c in a] == [c.chunk_id for c in b]


def test_long_paragraph_is_split_semantically(syn_doc):
    chunks, info = C.document_chunks(TICKET, PART, syn_doc.source_sha256, syn_doc, HashEmbedder(),
                                     token_limit=8)
    assert info["paragraphs_split"] >= 1
    split = [c for c in chunks if "semantic_split" in c.quality_flags]
    assert split
    V.check_chunks(syn_doc, chunks, info["skipped_blocks"])   # nothing lost by splitting


def test_semantic_split_cuts_at_lowest_similarity():
    vecs = np.array([[1, 0], [1, 0], [0, 1], [0, 1]], dtype=np.float32)
    assert C.semantic_split(["a", "b", "c", "d"], [5, 5, 5, 5], vecs, 10) == [[0, 1], [2, 3]]


def test_conservation_detects_lost_words(syn_doc):
    chunks, info = C.document_chunks(TICKET, PART, syn_doc.source_sha256, syn_doc, HashEmbedder())
    dropped = [c for c in chunks if not (c.kind == C.K_PARAGRAPH and c.page_physical == 3)]
    with pytest.raises(V.ConservationError) as e:
        V.check_chunks(syn_doc, dropped, info["skipped_blocks"])
    assert e.value.report["n_uncovered_words"] > 0


def test_identities_compare_sets_not_counts():
    with pytest.raises(V.ConservationError, match="1 missing, 1 extra"):
        V.check_identities({"built": {"a", "b"}, "stored": {"a", "c"}})
    with pytest.raises(V.ConservationError, match="hashes differ"):
        V.check_identities({"built": {"a"}, "stored": {"a"}},
                           hashes={"built": {"a": "1"}, "stored": {"a": "2"}})
    assert V.check_identities({"built": {"a"}, "stored": {"a"}})["n_problems"] == 0


# --- email chunks ------------------------------------------------------------------

def _syn_messages():
    top = C.EmailMessage(message_ref="m0", parent_message_ref=None, source="mime", thread_position=0,
                         header_message_id="<synthetic-ticket-1@example.test>",
                         header_from="Ops Lead <ops.lead@example.test>",
                         header_date="Mon, 07 Jul 2031 09:15:00 +0100", header_subject="RE: Widget summary",
                         header_to="desk@example.test", quoted_in_part_id=None)
    quoted = C.EmailMessage(message_ref="m1", parent_message_ref="m0", source="quoted_text",
                            thread_position=1, header_message_id=None,
                            header_from="Widget Analyst <analyst@example.test>",
                            header_date="4 July 2031 16:20", header_subject="Widget summary",
                            header_to="Ops Lead <ops.lead@example.test>", quoted_in_part_id="p0")
    part = C.EmailPart(part_id="p0", part_path="0.0", message_ref="m0", role="body",
                       declared_type="text/plain", detected_family="text", filename=None, size=10,
                       sha256="b" * 64, kind="leaf", parent_part_id=None, duplicate_of=None)
    return [top, quoted], [part]


def test_email_chunks_split_quoted_without_duplication():
    msgs, parts = _syn_messages()
    chunks, _ = C.email_chunks(TICKET, msgs, parts, {"p0": F.SYN_TOP_BODY}, [])
    assert [c.meta["thread_position"] for c in chunks] == [0, 1]
    own0, own1 = chunks[0].meta["own_text"], chunks[1].meta["own_text"]
    assert "Use the 2031" in own0 and "Can you confirm" not in own0
    assert "Can you confirm which year" in own1 and "Use the 2031" not in own1
    assert "Date (as written): Mon, 07 Jul 2031 09:15:00 +0100" in chunks[0].text
    assert "Date (as written): 4 July 2031 16:20" in chunks[1].text
    assert "Message-ID: <synthetic-ticket-1@example.test>" in chunks[0].text
    assert chunks[1].meta["parent_message_ref"] == "m0"


def test_email_chunks_refuse_mismatched_quote_record():
    msgs, parts = _syn_messages()
    msgs[1].header_date = "5 July 2031 16:20"
    with pytest.raises(ValueError, match="does not match message record"):
        C.email_chunks(TICKET, msgs, parts, {"p0": F.SYN_TOP_BODY}, [])


def test_hostile_body_is_kept_verbatim_as_data():
    msgs, parts = _syn_messages()
    msgs = msgs[:1]
    chunks, _ = C.email_chunks(TICKET, msgs, parts, {"p0": F.HOSTILE_BODY}, [])
    assert chunks[0].meta["own_text"] == F.HOSTILE_BODY.strip("\n")
    assert chunks[0].kind == C.K_EMAIL and chunks[0].provenance == "email"


# --- embeddings checks and query rules ----------------------------------------------

def test_check_vectors_rejects_bad_vectors():
    good = HashEmbedder().embed(["a", "b"])
    assert check_vectors(good, 2, good.shape[1])["finite"]
    bad = good.copy()
    bad[0, 0] = np.nan
    with pytest.raises(Exception):
        check_vectors(bad, 2, good.shape[1])
    with pytest.raises(Exception):
        check_vectors(good * 2, 2, good.shape[1])
    with pytest.raises(Exception):
        check_vectors(good, 3, good.shape[1])


def test_query_rules():
    assert RT.exact_terms('What was "staff costs" in 2031 and 1,200?') == ["staff costs", "2031", "1,200"]
    assert RT.exact_terms("page 7") == []
    assert "1200" in RT.reword("Was it 1,200?").split()
    assert RT.drop_qualifiers("What were costs (excluding grants) in 2031?") == "costs"
