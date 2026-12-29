"""scripts/page_list.py on made-up pages: chunks come from the real chunking, no database."""

from __future__ import annotations

import csv
import importlib.util
import os

import pytest

from conftest import PROJECT_ROOT
from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate import embedding as E
from ticketgate import isolated as Iso


def _load():
    spec = importlib.util.spec_from_file_location("page_list_t", os.path.join(PROJECT_ROOT, "scripts", "page_list.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PL = _load()


def _block(kind, text, *, label="text", box=(100, 300, 900, 330), flags=(), **kw):
    return D.Block(block_id="", kind=kind, label=label, bbox=[float(v) for v in box], order=0, text=text,
                   text_norm=D.clean_text(text), provenance=D.PROV_OCR, words=text.split(), flags=list(flags), **kw)


def _figure(lines, label="image", box=(50, 100, 1200, 1640)):
    """lines: (text, score, top, height)"""
    ocr = [{"text": t, "score": s, "box": [100.0, float(y), 600.0, float(y + h)]} for t, s, y, h in lines]
    return _block(D.KIND_CHART, "\n".join(x[0] for x in lines), label=label, box=box,
                  chart={"status": D.CHART_NOT_READ, "region": 0, "caption": None, "ocr_lines": ocr})


def _table(quality, cell="1,250"):
    rd = D.Reading(name="stage2", reader="t", provenance=D.PROV_STAGE2, columns=["2031"], label_header="In £m",
                   headers_complete=True, rows=[D.Row(label="Bridges", cells=[D.Cell(raw=cell, kinds=["number"])])],
                   arithmetic="PASS")
    t = D.TableData(table_key="p0001-t0", title="Works", unit="£m", unit_raw="£m", unit_source=None,
                    readings={"stage2": rd}, selected="stage2", primary="stage2", alternate=None, quality_class=quality)
    return _block(D.KIND_TABLE, "In £m 2031\nBridges 1,250", label="table", table=t)


def _page(*blocks, physical=1, printed="7", route="SCANNED"):
    for i, b in enumerate(blocks):
        b.block_id, b.order = f"p{physical:04d}-b{i:03d}", i
    return D.Page(physical=physical, printed=printed, printed_source=None, route=route, route_reason=None,
                  coord_space="px150_upright", size=[1275.0, 1650.0], blocks=list(blocks),
                  n_source_words=sum(len(b.words) for b in blocks), blank=not blocks)


def _chunks(page):
    doc = D.Document(document_key="k" * 64, source_sha256="k" * 64, adapter="frozen_run", adapter_version="t",
                     n_pages=1, pages=[page], binding={})
    return [c.to_dict() for c in C.document_chunks("6f9619ff-8b86-4d01-b42d-00cf4fc964ff",
                                                   "7f9619ff-8b86-4d01-b42d-00cf4fc964ff", "s" * 64, doc,
                                                   E.HashEmbedder())[0]]


def _row(page, chunks=None, own=None):
    r = PL.page_row(page, _chunks(page) if chunks is None else chunks, own or _page())
    return dict(zip(PL.COLUMNS[1:], r))


NUMBER = ("7", 1.0, 1605, 20)


def test_only_colours_and_a_page_number_is_no_data():
    r = _row(_page(_figure([("A", 0.1, 0, 900), ("|", 0.4, 60, 900), NUMBER], label="chart")))
    assert (r["Status"], r["What is missing"], r["Page (PDF page)"], r["Printed page"]) == (
        "No data", "picture without words, meaning not read (whole page)", 1, "7")
    assert "only colours" in r["On the page"]
    assert _row(_page())["Status"] == "No data"


@pytest.mark.parametrize("line, status", [
    (("Harbour Works", 0.97, 190, 65), "Title only"),
    (("Nil return", 0.97, 700, 22), "Extracted"),            # one ordinary line is content
    (("CEL o TH LSC", 0.46, 700, 20), "Check needed"),       # garbled: may be words
])
def test_one_line_on_a_page(line, status):
    assert _row(_page(_figure([line, NUMBER])))["Status"] == status


def test_words_only_in_the_pdfs_own_text_are_said():
    r = _row(_page(_figure([NUMBER])), own=_page(_block(D.KIND_PARAGRAPH, "Harbour closed")))
    assert r["Status"] == "Check needed" and "Harbour, closed" in r["What is missing"]
    r = _row(_page(_figure([NUMBER])), own=_page(_block(D.KIND_OTHER, "Harbour report", label="footer")))
    assert r["Status"] == "Title only" and "footer: Harbour report" in r["On the page"]


def test_a_misread_page_number_in_the_margin_is_not_data():
    assert _row(_page(_figure([("Harbour Works", 0.97, 190, 65), ("1", 0.95, 1605, 20)])))["Status"] == "Title only"


def test_everything_stored_is_extracted():
    p = _page(_block(D.KIND_PARAGRAPH, "The harbour cost £3,400m, see page 58."), _table(D.Q_STAGE2_SELECTED))
    r = _row(p)
    assert (r["Status"], r["What is missing"]) == ("Extracted", "")
    assert r["On the page"] == "text, 1 table" and "1 table" in r["Extracted"]


def test_a_lost_number_and_lost_text_are_named():
    p = _page(_block(D.KIND_PARAGRAPH, "The harbour cost £3,400m in total."))
    cs = _chunks(p)
    for c in cs:
        c["text"] = c["text"].replace("3,400", "3,900")
    r = _row(p, cs)
    assert r["Status"] == "Partly" and "3,400" in r["What is missing"] and "Text not stored" not in r["What is missing"]
    head = _block(D.KIND_OTHER, "Harbour accounts for the period ended 31 March 2031", label="header")
    r = _row(_page(head, _block(D.KIND_PARAGRAPH, "Ferries ran daily.")),
             [c for c in _chunks(_page(_block(D.KIND_PARAGRAPH, "Ferries ran daily.")))])
    assert r["Status"] == "Partly" and "2031" in r["What is missing"] and "Harbour accounts" in r["What is missing"]
    assert _row(p, [])["Status"] == "Check needed"


@pytest.mark.parametrize("quality, status", [(D.Q_FAILED, "Check needed"), (D.Q_UNRESOLVED, "Partly")])
def test_table_quality_is_said(quality, status):
    r = _row(_page(_table(quality)))
    assert r["Status"] == status and "1 table" in r["What is missing"]


def test_a_figure_that_is_not_read_makes_the_page_partly_and_a_picture_does_not():
    words = [("Pier north and pier south and the long outer wall", 0.99, 300, 20)]
    text = _block(D.KIND_PARAGRAPH, "Ferries ran daily.")
    r = _row(_page(_figure(words, box=(50, 280, 1200, 500), label="image")))
    assert r["Status"] == "Extracted" and "1 picture checked, no data" in r["Extracted"] and not r["What is missing"]
    r = _row(_page(text, _figure(words, box=(50, 280, 1200, 500), label="chart")))
    assert r["Status"] == "Partly" and "1 figure not read" in r["What is missing"]
    r = _row(_page(text, _figure([], box=(50, 280, 1200, 500))))
    assert r["Status"] == "Extracted" and "1 picture" in r["On the page"]


def test_a_number_read_one_character_apart_is_shown_with_its_stored_form():
    t = _table(D.Q_STAGE2_SELECTED)
    t.text = "In £m 2031\nBridges 1,25"
    r = _row(_page(t))
    assert r["Status"] == "Partly" and r["What is missing"] == "Two readings of the table differ: 1,25, stored 1,250"
    assert PL.one_character_apart("£43m", "£143m") and PL.one_character_apart("1,250", "1,290")
    assert not PL.one_character_apart("1,250", "1,250,000") and not PL.one_character_apart("7)", "17)")
    assert not PL.one_character_apart("1,250", "2,150")


def test_number_comparison():
    have = {PL.plain(n) for n in ("1,200", "3,400", "25", "2,123")}
    assert PL.is_stored("1200", have) and PL.is_stored("1,2003,400", have) and PL.is_stored("2.123", have)
    assert not PL.is_stored("2.5", have) and not PL.is_stored("12", have)
    assert PL.numbers("202l and 30 June") == ["2021", "30"]


def test_a_page_or_document_that_cannot_be_compared_says_so(monkeypatch):
    r = _row(_page(_figure([NUMBER]), route="NEEDS_OCR"))
    assert r["Status"] == "Check needed" and "Not compared" in r["What is missing"]

    def fail(data):
        raise Iso.IsolatedFailure("text-layer extraction", "crash", "broken")
    monkeypatch.setattr(PL.Iso, "native_document", fail)
    (row,) = PL.document_rows("a.pdf", b"x", None, [])
    assert row[0] == "a.pdf" and row[5] == "Check needed" and "no finished extraction" in row[6]


def test_csv_opens_in_excel_and_runs_no_formula(tmp_path):
    path = tmp_path / "new" / "list.csv"
    PL.write_csv(str(path), [["=1+1.pdf", 1, "7", "@x", "-", "Partly", "£5; +2"]])
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
    assert rows[0] == PL.COLUMNS and rows[1] == ["'=1+1.pdf", "1", "7", "'@x", "'-", "Partly", "£5; +2"]


# -- what the stored pieces call uncertain, and pictures ---------------------------------

def _figure_piece(*lines, flags=()):
    """A stored figure reading, as chunking makes one."""
    page = _page(_block(D.KIND_PARAGRAPH, "Ferries ran daily."))
    c = _chunks(page)[0]
    return page, [c, {**c, "kind": C.K_FIGURE_TEXT, "text": "\n".join(lines), "quality_flags": list(flags), "meta": {}}]


@pytest.mark.parametrize("line", [
    'Unclear on page 1 (printed 7), upper left of the page: a line at "Ward manager" is broken off; not read as a link.',
    'Possibly misread: "Harbour rnaster".',
    'Value without a sure name, upper left of the page: 41 berths'])
def test_an_unclear_figure_line_makes_the_page_partly_and_is_named(line):
    r = _row(*_figure_piece("Boxes and lines", line))
    assert r["Status"] == "Partly" and "Not certain: " in r["What is missing"]
    assert next(x for x in ("Ward manager", "Harbour rnaster", "41 berths") if x in line) in r["What is missing"]
    assert _row(*_figure_piece("Boxes and lines", 'Directly below "Unclear waters desk": "Tugs".'))["Status"] == "Extracted"


def test_uncertain_tables_and_texts_are_named_and_reading_notes_are_not():
    t = _table(D.Q_STAGE2_SELECTED)
    t.table.flags = ["escalated: low_confidence", "row name 'Pier' left off: it is not certain which row it stands beside"]
    r = _row(_page(t))
    assert r["Status"] == "Partly" and "'Pier' left off" in r["What is missing"] and "escalated" not in r["What is missing"]
    t = _table(D.Q_STAGE2_SELECTED)
    t.table.flags = ["escalated: low_confidence", "column names completed from the same heading on the other page"]
    assert _row(_page(t))["Status"] == "Extracted"
    r = _row(_page(_block(D.KIND_PARAGRAPH, "Two wards are open."), _block(D.KIND_PARAGRAPH, "Nurse5 on duly", flags=["low_ocr_score_lines:1", "possibly misread: Nurse5 on duly"])))
    assert r["Status"] == "Partly" and "Nurse5 on duly" in r["What is missing"]


def test_a_table_that_may_go_on_is_a_note_and_not_a_loss():
    t = _table(D.Q_STAGE2_SELECTED)
    t.table.flags = ["possibly continued by p0012-t0"]
    r = _row(_page(t))
    assert (r["Status"], r["What is missing"]) == ("Extracted", "Possibly continued by the table on page 12")


def test_each_picture_has_an_entry_with_its_place():
    text = _block(D.KIND_PARAGRAPH, "Ferries ran daily.")
    r = _row(_page(text, _figure([], box=(50, 100, 150, 200)), _figure([], box=(60, 300, 160, 400)),
                   _figure([("Quay side", 0.98, 1300, 20)], box=(900, 1200, 1200, 1500))))
    assert r["Status"] == "Extracted"
    assert r["What is missing"] == 'picture without words, meaning not read (top left, 2 times); ' \
                                   'picture with the words "Quay side", meaning not read (bottom right)'


def test_a_picture_that_holds_no_data_says_so_and_one_that_may_does_not():
    def said(*lines, label="image"):
        page = _page(_figure([(t, 0.99, 300 + 40 * i, 20) for i, t in enumerate(lines)], label=label))
        return next(c for c in _chunks(page) if c["kind"] == "chart")
    assert "checked, no data: a picture with no words" in said()["text"] and "chart_not_read" not in said()["quality_flags"]
    assert "checked, no data" in said("7", label="chart")["text"]            # "7" is the page number
    assert "checked, no data besides its text" in said("The harbour report sets out how", "the board met its duties to the town")["text"]
    assert "checked, no data besides its text" in said("Performance Report")["text"] and "not read." in said("Performance Report", label="chart")["text"]
    for lines in (("Board", "Audit committee", "Risk committee"), ("Sales in the first year 40", "sales in the second year 60")):
        assert "not read." in said(*lines)["text"]


def test_a_failed_reading_is_said_also_on_a_page_with_only_a_title():
    said = "print in 1 place is not read (top left)"
    for page, status in ((_page(_block(D.KIND_HEADING, "Annual report", label="doc_title")), "Check needed"),
                         (_page(_block(D.KIND_PARAGRAPH, "The ferries ran every day of the year and carried many people.")), "Partly")):
        assert _row(page)["What is missing"] == ""
        page.notes = [said]
        r = _row(page)
        assert r["Status"] == status and said in r["What is missing"]


def test_lines_the_letter_check_could_not_confirm_are_said():
    from ticketgate.adapters import _letters_unsure
    sure, open_ = {"text": "Ferries ran daily", "spelled": True}, {"text": "Quay  slde", "score": 0.9}
    page = _page(_block(D.KIND_PARAGRAPH, "Ferries ran daily."))
    page.notes = _letters_unsure([sure, open_, {"text": "-", "score": 0.4}])
    r = _row(page)
    assert (r["Status"], r["What is missing"]) == (
        "Partly", 'Not certain: 1 line of text could not be checked against the drawn letters: "Quay slde"')
    assert _letters_unsure([open_]) == [] == _letters_unsure([sure])          # a scan has no drawn letters
    known, logo = {"Harbour", "Trust"}, {"text": "Harbour Trust", "score": 0.99}
    assert _letters_unsure([sure, logo], known) == [] and _letters_unsure([sure, logo]) and _letters_unsure([sure, dict(logo, score=0.9)], known)
    assert _letters_unsure([sure, dict(logo, text="Harbour 12")], known | {"12"})             # a number is always said
    assert _letters_unsure([sure, {"text": "\u03be", "score": 0.32}]) and not _letters_unsure([sure, {"text": "x", "score": 0.9}])
