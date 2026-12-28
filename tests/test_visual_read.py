"""Colours, timelines, block charts and diagrams: the reader (own venv), and how its result is stored."""

from __future__ import annotations

import os
import subprocess

import pytest

from test_wave_b_chunking import F, _frozen_run
from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import conservation as V
from ticketgate.embedding import HashEmbedder

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PADDLE = os.path.join(ROOT, "work", ".venv-paddle", "Scripts", "python.exe")

FOUND = {
    "colour_matrix": {"key": [{"colour": "yellow", "meaning": "Asset"}, {"colour": "teal", "meaning": "Debt"}],
                      "rows": [{"row": ["Boats", "106"], "cells": [["2025", "Asset"], ["2026", "Asset"]]},
                               {"row": ["Nets", "(9)"], "cells": [["2026", "Debt"]]}], "bbox": [0, 0, 500, 300]},
    "timeline": {"labels": [{"label": "May", "events": ["Boat sold"]}], "bbox": [100, 400, 600, 900]},
    "blocks": {"items": [{"name": "AB", "value": "£59m", "colour": "red"}], "bbox": [700, 400, 900, 900]}}


@pytest.mark.skipif(not os.path.isfile(PADDLE), reason="OCR venv not installed")
def test_reader_on_drawn_pages():
    r = subprocess.run([PADDLE, "-I", os.path.join(ROOT, "extraction", "test_visual_read.py")],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


def _build(tmp_path, visual, stage1_hash="s1"):
    pdf = F._text_pdf_n([[("F1", 10, 72, 700, "x")]], media=(612, 792))

    def ln(t, x, y):
        return {"text": t, "score": 0.99, "box": [x, y, x + 100.0, y + 20.0], "words": [{"text": t, "box": [x, y, x + 100, y + 20]}]}
    lines = [ln("June", 300.0, 420.0), ln("May", 300.0, 700.0), ln("Boat sold", 120.0, 720.0)]
    files = {
        "pages/p001/result.json": {
            "physical_index": 1, "printed_label": None, "printed_label_source": "none", "route": "SCANNED",
            "route_reason": "test", "ocr": {"n_lines": 3, "orientation": None}, "tables": [],
            "charts": [{"region": 0, "label": "image", "box_upright_150": [100, 400, 600, 900], "crop": None,
                        "status": "chart: not yet read"}]},
        "pages/p001/words.json": {"size": [1275, 1650], "lines": lines},
        "pages/p001/stage1.json": {"stage1_hash": "s1", "layout_regions": []}}
    if visual is not None:
        files["pages/p001/visual.json"] = {"page": 1, "stage1_hash": stage1_hash, "found": visual}
    doc = A.FrozenRunAdapter(_frozen_run(tmp_path, pdf, files)).build(pdf)
    chunks, info = C.document_chunks("t", "p", doc.source_sha256, doc, HashEmbedder())
    V.check_chunks(doc, chunks, info["skipped_blocks"])
    chart = next(c for c in chunks if c.kind == C.K_CHART)
    return [c for c in chunks if c.kind == C.K_FIGURE_TEXT], chart


def test_visual_reading_is_stored_as_text(tmp_path):
    got, chart = _build(tmp_path, FOUND)
    assert len({c.chunk_id for c in got}) == len(got) == 4       # 2 matrix rows, timeline, blocks; no nearest-month text
    text = "\n".join(c.text for c in got)
    assert "Row: Boats | 106\nAsset: first 2025, last 2026; coloured columns: 2025, 2026" in text
    assert "yellow = Asset; teal = Debt" in text and "May: Boat sold" in text and "AB: £59m (red block)" in text
    tl = next(c for c in got if c.meta["mode"] == "timeline")
    assert tl.meta["source_chunk_id"] == chart.chunk_id          # one figure, not two sources that disagree
    assert all("approximate" in c.quality_flags and c.page_physical == 1 for c in got)


def test_diagram_is_stored_as_one_line_per_parent(tmp_path):
    note = "Note (the box below Board)"
    d = {"links": [["Board", "Fleet", "above", []], ["Board", note, "above", ["the line passes behind Reports"]],
                   ["Audit", note, "above", []], ["Fleet", "Harbour", "arrow", []], ["Audit", "Board", "beside", []]],
         "unclear": [{"where": "upper left of the page", "boxes": ["Nets"], "why": "has an end that reaches no box"}],
         "no_link": ["Ropes"], "areas": {"Reports": [note]}, "bbox": [100, 400, 600, 900]}
    got, chart = _build(tmp_path, {"diagram": d})
    c = next(c for c in got if c.meta["mode"] == "diagram")
    assert c.text.split("\n")[1:] == [
        'Directly below "Board": "Fleet"; "Note (the box below Board)" (the line passes behind Reports).',
        'Directly below "Audit": "Note (the box below Board)".',
        'Directly above "Note (the box below Board)": "Board" (the line passes behind Reports); "Audit".',
        '"Fleet" leads by an arrow to: "Harbour".',
        '"Audit" is linked by a line, side by side, with: "Board".',
        '"Board" is linked by a line, side by side, with: "Audit".',
        'Unclear on page 1 (printed none), upper left of the page: a line at "Nets" has an end that reaches no box; not read as a link.',
        'No link shown (no line found at the box): "Ropes".',
        'Under the title "Reports" stand: "Note (the box below Board)".']
    assert c.meta["source_chunk_id"] == chart.chunk_id and "Boat sold" in chart.text      # the words as read stay stored


def test_a_large_diagram_is_stored_in_parts():
    lines = [f"line {i} " + "x" * 90 for i in range(60)]
    parts = C._parts(lines)
    assert len(parts) == 3 and sum(parts, []) == lines and all(sum(map(len, p)) <= 2800 for p in parts)


def test_runs_without_a_visual_reading_still_load(tmp_path):
    assert not [c for c in _build(tmp_path, None)[0] if c.meta["label"] == "visual reading"]


def test_visual_reading_of_another_run_is_refused(tmp_path):
    with pytest.raises(A.FrozenRunMismatch):
        _build(tmp_path, FOUND, stage1_hash="other")


def test_a_reading_that_only_touches_a_figure_does_not_hide_its_text():
    from ticketgate import docmodel as D
    pg = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x",
                size=None, visual={"timeline": {"labels": [], "bbox": [0, 0, 600, 900]}})

    def fig(*box):
        return D.Block(block_id="c", kind=D.KIND_CHART, label="chart", bbox=list(box), order=0, text="", text_norm="",
                       provenance=D.PROV_OCR)
    assert C._read_by_lines(pg, fig(0, 0, 620, 950)) and not C._read_by_lines(pg, fig(599, 899, 900, 1200))
