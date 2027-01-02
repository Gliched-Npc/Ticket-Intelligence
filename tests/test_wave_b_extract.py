"""Wave B gate + extraction fixes, on synthetic, domain-agnostic inputs.

PDFs are built in the test (pypdf writer or tests/pdfbuild.py bytes); tables
are synthetic OCR lines with word boxes. Nothing here comes from a real file.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extraction"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pdfbuild  # noqa: E402


# --- encryption: an empty user password opens the file, anything else stays RED ---

def _encrypted(user_password: str, algorithm: str = "AES-256") -> bytes:
    pypdf = pytest.importorskip("pypdf")
    w = pypdf.PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.encrypt(user_password=user_password, owner_password="owner-pass", algorithm=algorithm)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@pytest.mark.parametrize("algorithm", ["RC4-128", "AES-128", "AES-256"])
def test_empty_password_pdf_is_screened_not_encrypted_red(algorithm):
    pytest.importorskip("pdfid")
    from ticketgate import lanes as L
    from ticketgate.pdf_screen import C_ENCRYPTED, screen_pdf
    r = screen_pdf(_encrypted("", algorithm))
    assert r["structure"]["encrypted"] is True and r["structure"]["empty_password"] is True
    assert C_ENCRYPTED not in r["reason_codes"]
    assert L.lane_for_codes(r["reason_codes"]) != L.RED


def test_real_password_pdf_stays_red():
    pytest.importorskip("pdfid")
    from ticketgate import lanes as L
    from ticketgate.pdf_screen import C_ENCRYPTED, screen_pdf
    r = screen_pdf(_encrypted("a-real-password"))
    assert r["structure"]["empty_password"] is False
    assert C_ENCRYPTED in r["reason_codes"]
    assert L.lane_for_codes(r["reason_codes"]) == L.RED


@pytest.mark.parametrize("algorithm", ["RC4-128", "AES-128", "AES-256"])
def test_the_ocr_controller_can_count_pages_of_an_empty_password_pdf(tmp_path, algorithm):
    """controller.py runs in its own venv: that one must decrypt what the gate let through."""
    py = os.path.join(ROOT, "work", ".venv", "Scripts", "python.exe")
    if not os.path.isfile(py):
        pytest.skip("work/.venv is not installed")
    pdf = tmp_path / "e.pdf"
    pdf.write_bytes(_encrypted("", algorithm))
    code = ("import sys, pypdf, pypdfium2; r = pypdf.PdfReader(sys.argv[1]); "
            "print(len(r.pages), len(pypdfium2.PdfDocument(sys.argv[1])), r.page_labels)")
    r = subprocess.run([py, "-I", "-c", code, str(pdf)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and r.stdout.split()[:2] == ["1", "1"], r.stderr[-300:]


def test_decide_lane_encrypted_only_when_not_opened():
    from ticketgate.pdf_screen import C_ENCRYPTED, SCREEN_KEYWORDS, decide_lane_coded
    pdfid = {"ok": True, "error": None,
             "counts": {kw: {"count": 0, "hexcode_count": 0} for kw in SCREEN_KEYWORDS}}
    base = {"ok": True, "error": None, "encrypted": True, "parser_messages": [],
            "parser_message_count": 0, "objects": {"unreadable": []}, "hits": [],
            "token_counts": {kw: 0 for kw in SCREEN_KEYWORDS}, "tokens_outside_streams": 0}
    assert C_ENCRYPTED in decide_lane_coded(pdfid, dict(base))[1]          # old results: no key
    assert C_ENCRYPTED in decide_lane_coded(pdfid, dict(base, empty_password=False))[1]
    assert decide_lane_coded(pdfid, dict(base, empty_password=True))[1] == []


# --- per-page routing: one scanned page does not make the whole file "scanned" ---

_FONT = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
_IMAGE = pdfbuild.stream_obj(b"\x00\xff\xff\x00", b"/Type /XObject /Subtype /Image /Width 2 /Height 2 "
                                                 b"/ColorSpace /DeviceGray /BitsPerComponent 8 ")
_TEXT_OPS = b"BT /F1 9 Tf 10 180 Td (" + b"lorem ipsum dolor " * 8 + b") Tj ET\n"
_FULL_IMAGE_OPS = b"q 200 0 0 200 0 0 cm /Im1 Do Q\n"
_HALF_IMAGE_OPS = b"q 100 0 0 100 0 0 cm /Im1 Do Q\n"


def mixed_pdf() -> bytes:
    """Page 1 text only, page 2 a full-page image (a scan), page 3 text plus a
    large image, page 4 empty."""
    contents = [_TEXT_OPS, _FULL_IMAGE_OPS, _TEXT_OPS + _HALF_IMAGE_OPS, b""]
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [10 0 R 11 0 R 12 0 R 13 0 R] /Count 4 >>",
            3: _FONT, 4: _IMAGE}
    for k, ops in enumerate(contents):
        objs[10 + k] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents %d 0 R "
                        b"/Resources << /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R >> >> >>" % (20 + k))
        objs[20 + k] = pdfbuild.stream_obj(ops)
    return pdfbuild.build_pdf(objs)


def test_page_route_rule():
    from ticketgate.pdf_screen import page_route
    assert page_route(500, 0, 0.0) == "TEXT"
    assert page_route(500, 1, 0.01) == "TEXT"       # a small logo does not need OCR
    assert page_route(500, 1, 0.30) == "MIXED"
    assert page_route(3, 1, 1.0) == "SCANNED"
    assert page_route(12, 0, 0.0) == "TEXT"         # a short text page: read its text layer
    assert page_route(0, 0, 0.0) == "BLANK"


def test_route_thresholds_match_the_extraction_router():
    import common as C
    from ticketgate import pdf_screen as S
    assert S.ROUTE_TEXT_MIN_CHARS == C.ROUTE_TEXT_MIN_CHARS
    assert S.ROUTE_MIXED_MIN_IMAGE_FRAC == C.ROUTE_MIXED_MIN_IMAGE_FRAC


def test_mixed_digital_and_scanned_pdf_is_routed_per_page():
    pytest.importorskip("pypdfium2")
    from ticketgate.pdf_screen import page_routes
    r = page_routes(mixed_pdf())
    assert [p["route"] for p in r["pages"]] == ["TEXT", "SCANNED", "MIXED", "BLANK"]
    assert r["n_pages"] == 4 and r["ocr_pages"] == [2, 3] and r["scanned_pages"] == [2]


def test_screen_result_carries_page_routes():
    pytest.importorskip("pypdfium2")
    pytest.importorskip("pdfid")
    pytest.importorskip("pypdf")
    from ticketgate.pdf_screen import screen_pdf
    r = screen_pdf(mixed_pdf())
    assert r["lane"] == "GREEN", r["reasons"]
    assert r["page_routes"]["scanned_pages"] == [2] and r["page_routes_error"] is None


def test_red_file_is_not_routed():
    pytest.importorskip("pdfid")
    from ticketgate.pdf_screen import screen_pdf
    r = screen_pdf(_encrypted("a-real-password"))
    assert r["page_routes"] is None and "not readable" in r["page_routes_error"]


# --- table rebuild on synthetic OCR lines (150-DPI pixel boxes) ---------------

_LID = [0]


def _line(y, words, h=10):
    """One OCR line: words = [(text, x0, x1)]; later words carry a leading space
    segment, as the recogniser emits them."""
    _LID[0] += 1
    ws = [{"text": (" " if k else "") + t, "box": [x0, y, x1, y + h]} for k, (t, x0, x1) in enumerate(words)]
    return {"id": _LID[0], "text": " ".join(t for t, _, _ in words), "score": 0.99,
            "box": [words[0][1], y, words[-1][2], y + h], "words": ws}


_RIGHTS = [150, 210, 270, 330, 390, 450]       # right edges of six value columns


def _vals(y, label, values):
    words = [(label, 0, 60)] + [(v, r - 8 * len(v), r) for v, r in zip(values, _RIGHTS) if v is not None]
    return [_line(y, words[:1])] + [_line(y, [w]) for w in words[1:]]


def _grouped_table():
    lines = [_line(0, [("GroupA", 100, 270)]), _line(0, [("GroupB", 280, 450)])]
    heads = ["Q1", "Q2", "Total"] * 2
    lines += [_line(20, [(t, r - 30, r)]) for t, r in zip(heads, _RIGHTS)]
    lines += _vals(40, "Alpha", ["1", "2", "3", "10", "20", "30"])
    lines += _vals(60, "Beta", ["4", "5", "9", "40", "50", "90"])
    lines += _vals(80, "Total", ["5", "7", "12", "50", "70", "120"])
    return lines


def test_spanning_super_header_goes_onto_repeated_child_labels():
    import tables_rebuild as T
    tb = T.rebuild([0, 0, 460, 100], _grouped_table())
    assert tb["column_header_labels"] == ["GroupA Q1", "GroupA Q2", "GroupA Total",
                                          "GroupB Q1", "GroupB Q2", "GroupB Total"]
    assert tb["arithmetic"]["status"] == "PASS"
    assert T.escalation(tb, 0.9)["stage2"]                 # a hierarchy still goes to stage 2


def test_unique_child_labels_are_not_prefixed():
    import tables_rebuild as T
    assert T.super_header_labels(["A", "B"], [("Group", [0, 1])]) == ["A", "B"]
    assert T.super_header_labels(["X", "X", ""], [("Top", [0, 1, 2]), ("Mid", [1])]) == ["Top X", "Top Mid X", ""]


def _dash_table(dash):
    heads = ["C1", "C2", "C3", "C4", "C5", "C6"]
    lines = [_line(0, [(t, r - 20, r)]) for t, r in zip(heads, _RIGHTS)]
    lines += _vals(20, "Alpha", ["1", "2", "3", "4", "5", "6"])
    lines += _vals(40, "Beta", ["1", "1", "1", "1", "1", "1"])
    lines += _vals(72, "Other", [None, None, None, None, dash, dash])   # close above the total
    lines += _vals(80, "Total", ["2", "3", "4", "5", None, None])
    return lines


@pytest.mark.parametrize("dash", ["-", "\u2013", "\u2014"])
def test_dash_row_is_not_merged_into_the_total_row(dash):
    import tables_rebuild as T
    tb = T.rebuild([0, 0, 460, 100], _dash_table(dash))
    labels = [r["label"] for r in tb["rows"]]
    assert labels == ["Alpha", "Beta", "Other", "Total"]
    other = tb["rows"][2]
    assert [c["kinds"] if c else None for c in other["reading_by_x"]][4:] == [["dash_empty"], ["dash_empty"]]
    assert tb["rows"][3]["reading_by_x"][4] is None


def _arith_rows(table):
    import tables_rebuild as T
    out = []
    for label, cells in table:
        row = []
        for t in cells:
            k, v, d = T.classify(t)
            row.append({"raw": t, "kinds": [k], "value": v, "dec": d, "stacked": []})
        out.append({"label": label, "reading_by_x": row})
    return out


def test_nested_subtotals_are_not_double_counted_against_the_grand_total():
    import tables_rebuild as T
    # W; X and Y are summed into "Total X and Y"; grand total = W + (X and Y)
    table = [("w1", ["1", "10"]), ("w2", ["2", "20"]), ("Total W", ["3", "30"]),
             ("x1", ["4", "40"]), ("x2", ["5", "50"]), ("Total X", ["9", "90"]),
             ("y1", ["6", "60"]), ("y2", ["7", "70"]), ("Total Y", ["13", "130"]),
             ("Total X and Y", ["22", "220"]),
             ("Grand total", ["25", "250"])]
    a = T.arithmetic(_arith_rows(table), ["C1", "C2"])
    grand = [c for c in a["checks"] if c["row"] == 10]
    assert grand and all(c["pass"] and c["addend_cells"] == [[9, c["col"]], [2, c["col"]]] for c in grand)
    assert a["status"] == "PASS"


def test_wrong_grand_total_still_fails():
    import tables_rebuild as T
    table = [("a1", ["1", "1"]), ("a2", ["2", "2"]), ("Total A", ["3", "3"]),
             ("b1", ["4", "4"]), ("b2", ["5", "5"]), ("Total B", ["9", "9"]),
             ("Grand total", ["12", "99"])]
    a = T.arithmetic(_arith_rows(table), ["C1", "C2"])
    assert a["status"] == "FAIL"


def test_one_value_column_table_is_read_not_unreadable():
    import tables_rebuild as T
    lines = [_line(0, [("Value", 120, 150)])] + _vals(20, "a", ["1"]) + _vals(40, "b", ["2"]) \
        + _vals(60, "Total", ["3"])
    tb = T.rebuild([0, 0, 460, 100], lines)
    assert [r["label"] for r in tb["rows"]] == ["a", "b", "Total"]
    assert tb["column_header_labels"] == ["Value"] and tb["arithmetic"]["status"] == "PASS"
    assert T.escalation(tb, 0.9)["triggered"] == []


@pytest.mark.parametrize("lines", [
    [],                                                                   # empty region
    [_line(0, [("note", 0, 60)]), _line(20, [("more words", 0, 90)])],    # annotation text only
    _vals(20, "a", ["-", "-"]) + _vals(40, "b", ["-", "-"]),             # dashes only
    _vals(20, "a", ["7"]),                                               # one lone number
])
def test_empty_or_annotation_tables_do_not_crash_and_go_to_stage2(lines):
    import tables_rebuild as T
    tb = T.rebuild([0, 0, 460, 100], lines)
    assert "rows" not in tb and tb["flags"]
    assert T.escalation(tb, 0.9)["triggered"] == ["structure_unreadable"]


def test_sparse_stage2_row_with_empty_cells_is_not_a_mismatch():
    import tables_rebuild as T
    rows = T.grid_reading(T.otsl_grid("<fcel>x<fcel>1<ecel><fcel>3<nl><fcel>y<fcel>1<fcel>2<fcel>3<fcel>4<nl>")[0])
    flags = T.grid_row_check(rows, 3)
    assert [f["label"] for f in flags] == ["y"]        # too many values; the sparse row is fine


def test_stage2_header_rows_give_column_labels():
    import tables_rebuild as T
    g = T.otsl_grid("<ched><ched>GroupA<lcel><ched>GroupB<lcel><nl>"
                    "<ched><ched>Q1<ched>Q2<ched>Q1<ched>Q2<nl>"
                    "<fcel>a<fcel>1<fcel>2<fcel>3<fcel>4<nl>")[0]
    head_n, labels = T.grid_header_labels(T.grid_reading(g))
    assert head_n == 2 and labels == ["GroupA Q1", "GroupA Q2", "GroupB Q1", "GroupB Q2"]
    assert T.grid_header_labels(T.grid_reading([])) == (0, [])
    assert T.grid_header_labels(T.grid_reading([["only", "text"]]))[0] == 0


def _fake_page(tmp_path, tables, words_lines):
    import common as C
    run = tmp_path / "run"
    pd = C.page_dir(run, 1)
    C.atomic_write(pd / "record.json", {"physical_index": 1, "route": "SCANNED", "route_reason": "test",
                                        "status": "stage1_done", "sources": ["ocr"]})
    C.atomic_write(pd / "words.json", {"page": 1, "source": "ocr", "size": [460, 120], "lines": words_lines})
    C.atomic_write(pd / "stage1.json", {"page": 1, "stage1_hash": C.stage1_hash(), "source": "ocr",
                                        "orientation": {"applied_transpose": "none"}, "tables": tables,
                                        "charts": [], "layout_regions": [], "n_ocr_lines": len(words_lines)})
    return run


def test_text_layer_page_analysis_needs_no_image(tmp_path):
    import analyse as A
    run = _fake_page(tmp_path, [], [_line(0, [("hello", 0, 40)])])
    assert A.analyse_page(run, 1)["tables"] == []
    res = A.finalise_page(run, 1)
    assert res["tables"] == [] and res["stage2_missing_tables"] == []


def test_finalise_uses_stage2_header_rows_and_counts_columns(tmp_path):
    import analyse as A
    import common as C
    import tables_rebuild as T
    run = _fake_page(tmp_path, [], _grouped_table())
    tb = T.rebuild([0, 0, 460, 100], _grouped_table())
    entry = {"head_rules": [], "table_id": 0, "box_upright_150": [0, 0, 460, 100], "word_extent_150": None, "layout_score": 0.9,
             "title": None, "unit": T.find_unit([]), "source": "ocr", "rebuild": tb,
             "decision": T.escalation(tb, C.LOW_CONF)}
    pd = C.page_dir(run, 1)
    C.atomic_write(pd / "tables.json", {"page": 1, "analysis_hash": C.analysis_hash(),
                                        "stage1_hash": C.stage1_hash(), "tables": [entry]})
    raw = ("<ched><ched>GroupA<lcel><lcel><ched>GroupB<lcel><lcel><nl>"
           "<ched><ched>Q1<ched>Q2<ched>Total<ched>Q1<ched>Q2<ched>Total<nl>"
           "<fcel>Alpha<fcel>1<fcel>2<fcel>3<fcel>10<fcel>20<fcel>30<nl>"
           "<fcel>Beta<fcel>4<fcel>5<fcel>9<fcel>40<ecel><fcel>90<nl>")
    C.atomic_write(pd / "stage2_t0_attempt0.txt", raw, text=True)
    C.atomic_write(pd / "stage2_t0.json", {"stage2_hash": C.stage2_hash(), "box_upright_150": [0, 0, 460, 100],
                                           "word_extent_150": None, "model": "m", "dpi": 200, "unresolved": False,
                                           "attempts": [{"raw_file": "stage2_t0_attempt0.txt"}], "final_attempt": 0})
    res = A.finalise_page(run, 1)
    s2 = res["tables"][0]["stage2"]
    assert s2["header_rows"] == 2 and s2["column_labels"][2] == "GroupA Total"
    assert s2["columns_match_header"] is True and s2["row_check"] == []
    assert s2["arithmetic"]["status"] == "PASS"


def _audit_run(tmp_path, tables, lines):
    import common as C
    run = tmp_path / "arun"
    C.atomic_write(run / "manifest.json", {"pages_pypdfium2": 1})
    C.atomic_write(C.page_dir(run, 1) / "result.json", {"page": 1, "printed_label": None, "tables": tables})
    C.atomic_write(C.page_dir(run, 1) / "words.json", {"page": 1, "lines": lines})
    return run


def test_audit_reading_with_no_rows_does_not_pass(tmp_path):
    import audit
    unread = {"table_id": 0, "box_upright_150": [0, 0, 10, 10], "stage2": "skipped",
              "stage1": {"rows": None, "arithmetic": None, "values_in_headings": []}}
    rows = _arith_rows([("a", ["1"]), ("b", ["2"])])
    read = {"table_id": 1, "box_upright_150": [0, 0, 10, 10], "stage2": "skipped",
            "stage1": {"rows": [dict(r, row=i) for i, r in enumerate(rows)],
                       "arithmetic": {"status": "NOT_CHECKABLE"}, "values_in_headings": []}}
    _, out = audit.select(_audit_run(tmp_path, [unread, read], []), False)
    assert [e["stage1"]["passes"] for e in out] == [False, True]
    read["stage1"]["values_in_headings"] = ["55-60 (75-80)"]          # the first rows were read as the heading
    _, out = audit.select(_audit_run(tmp_path / "b", [read], []), False)
    assert not out[0]["stage1"]["passes"]


def test_audit_dense_numbers_outside_a_found_table_are_reported(tmp_path):
    import audit
    lines = []
    for k in range(6):                                  # a second, missed table lower on the page
        lines += [_line(300 + 20 * k, [(str(10 + k), 120, 150)]), _line(300 + 20 * k, [(str(20 + k), 200, 230)]),
                  _line(300 + 20 * k, [(str(30 + k), 280, 310)])]
    found = {"table_id": 0, "box_upright_150": [0, 0, 460, 100], "stage2": "skipped",
             "stage1": {"rows": [], "arithmetic": None}}
    d = audit.dense(_audit_run(tmp_path, [found], lines))
    assert len(d) == 1 and d[0]["tables_on_page"] == 1
    inside = [dict(found, box_upright_150=[0, 0, 460, 500])]   # the same numbers inside the table: nothing
    assert audit.dense(_audit_run(tmp_path, inside, lines)) == []


# --- stage 1: orientation guard and skew ---------------------------------------

@pytest.mark.parametrize("label,score,vshare,applied", [
    (0, 0.99, 0.1, 0),
    (90, 0.99, 0.1, 90),       # confident sideways: applied even if pixels disagree
    (90, 0.40, 0.9, 90),       # low score but pixels agree
    (270, 0.40, 0.1, 0),       # low score, pixels disagree: guarded
    (180, 0.99, 0.1, 180),     # confident upside-down on a not-sideways page
    (180, 0.40, 0.1, 0),       # low-score 180: pixels cannot confirm it
    (180, 0.99, 0.9, 0),       # 180 on a page the pixel detector sees as sideways
])
def test_orientation_guard(label, score, vshare, applied):
    import stage1_worker as S
    got, _, guard = S.orientation_decision(label, score, vshare)
    assert got == applied
    assert (guard is None) == (got == label)


def _skewed_lines(deg, h=400, w=600):
    import numpy as np
    ink = np.zeros((h, w), bool)
    t = np.tan(np.radians(deg))
    for y0 in range(30, h - 30, 24):
        for x in range(40, w - 40):
            if (x // 6) % 3:                    # word-like dashes along each text line
                y = int(round(y0 + (x - w / 2) * t))
                ink[y:y + 3, x] = True
    return ink


@pytest.mark.parametrize("deg", [0.0, 1.5, -2.0])
def test_estimate_skew(deg):
    pytest.importorskip("numpy")
    import stage1_worker as S
    assert abs(S.estimate_skew(_skewed_lines(deg)) - deg) <= 0.25


def test_estimate_skew_without_lines_is_zero():
    np = pytest.importorskip("numpy")
    import stage1_worker as S
    assert S.estimate_skew(np.zeros((50, 50), bool)) == 0.0


# --- unified per-page output: TEXT / MIXED pages in the same files as OCR pages ---

def _tl_word(t, x0, y0, x1, y1):
    return {"text": t, "box_pt": [x0, y0, x1, y1]}


def test_text_layer_lines_group_words_by_baseline_and_column_gap():
    import tables_rebuild as T
    words = [_tl_word("one", 10, 10, 30, 20), _tl_word("two", 34, 10, 54, 20),
             _tl_word("far", 200, 10, 220, 20),                       # column gap: new line
             _tl_word("next", 10, 30, 40, 40)]                        # next baseline
    lines = T.text_layer_lines(words, 2.0, first_id=5)
    assert [l["text"] for l in lines] == ["one two", "far", "next"]
    assert [l["id"] for l in lines] == [5, 6, 7] and lines[0]["box"] == [20, 20, 108, 40]
    assert [w["text"] for w in lines[0]["words"]] == ["one", " two"]
    toks = T.line_tokens(dict(lines[0]))
    assert [t["text"] for t in toks] == ["one", "two"]


def test_mixed_page_words_merge_ocr_regions_and_text_layer():
    import stage1_worker as S
    ocr = [{"id": 0, "text": "in image", "score": 0.9, "box": [110, 110, 190, 130], "words": []},
           {"id": 1, "text": "ocr outside", "score": 0.9, "box": [10, 300, 90, 320], "words": []}]
    tl = {"words": [_tl_word("caption", 5, 5, 40, 15), _tl_word("dup", 60, 60, 80, 70)]}
    lines = S.merge_text_layer(ocr, [[100, 100, 200, 200]], tl)   # region in 150-DPI px
    # text printed over the picture stays, too: what the PDF hides never gets into the text layer (page_text)
    assert [(l["text"], l["source"]) for l in lines] == [("caption", "text_layer"), ("in image", "ocr"), ("dup", "text_layer")]
    assert len({l["id"] for l in lines}) == 3
    ocr.append({"id": 2, "text": "dvp", "score": 0.9, "box": [120, 120, 170, 150], "words": []})
    assert "dvp" not in [l["text"] for l in S.merge_text_layer(ocr, [[100, 100, 200, 200]], tl)]      # the same word read from the picture


def test_text_page_gets_words_stage1_and_result(tmp_path):
    pdfium = pytest.importorskip("pypdfium2")
    import analyse as A
    import common as C
    import controller as K
    run = tmp_path / "run"
    C.atomic_write(C.page_dir(run, 1) / "record.json", {"physical_index": 1, "route": "TEXT",
                                                        "route_reason": "t", "status": "done_text_layer"})
    doc = pdfium.PdfDocument(mixed_pdf())
    try:
        K.text_page_stage1(run, 1, "TEXT", doc[0])
    finally:
        doc.close()
    w = C.read_json(C.page_dir(run, 1) / "words.json")
    assert w["source"] == "text_layer" and w["lines"] and "lorem" in w["lines"][0]["text"]
    res = A.finalise_page(run, 1)
    assert res["ocr"]["source"] == "text_layer" and res["ocr"]["n_lines"] == len(w["lines"])
    assert res["tables"] == [] and res["charts"] == [] and res["problems"] == []


def test_what_failed_while_a_page_was_read_is_in_its_result(tmp_path):
    import analyse as A
    import common as C
    s1 = {"source": "ocr", "size_upright_150": [900, 900]}
    C.atomic_write(tmp_path / "letter_shapes.json", {"stage1_hash": C.stage1_hash()})
    C.atomic_write(C.page_dir(tmp_path, 1) / "visual.json", {"found": {}, "failed": None, "unread": []})
    assert A.problems(tmp_path, 1, s1, {"charts": [{"region": 0, "local_read": None}]}) == []
    C.atomic_write(C.page_dir(tmp_path, 1) / "visual.json", {"found": {}, "failed": "ValueError: x", "unread": [[0, 0, 90, 20], [800, 800, 890, 820]]})
    (tmp_path / "letter_shapes.json").unlink()
    got = A.problems(tmp_path, 1, s1, {"charts": [{"region": 3, "local_read": {"checked": None, "check_failed": True}}]})
    assert len(got) == 4 and "failed" in got[0] and got[1] == "print in 2 places is not read (top left, bottom right)"
    assert all("is not read" in g or "could not be checked" in g for g in got)            # the words the page list looks for


# --- local stage-2 chart reads -----------------------------------------------

def test_chart_rows_parse_a_markdown_style_read():
    import stage2_worker as S2
    text = "| Period | Series A | Series B |\n| --- | --- | --- |\n| P1 | 10 | 12 |\n| P2 | 11 | 9 |\nfree text"
    assert S2.chart_rows(text) == [["Period", "Series A", "Series B"], ["P1", "10", "12"], ["P2", "11", "9"]]
    assert S2.chart_rows("") == [] and S2.chart_rows("no table here") == []


def test_chart_regions_are_queued_for_a_local_read_and_reach_the_result(tmp_path):
    import analyse as A
    import common as C
    import controller as K
    import stage2_worker as S2
    charts = [{"region": 0, "label": "chart", "box_upright_150": [0, 0, 100, 80], "crop": "c0.png",
               "status": "chart: not yet read"},
              {"region": 1, "label": "image", "box_upright_150": [0, 90, 100, 180], "crop": "c1.png",
               "status": "chart: not yet read"}]
    run = _fake_page(tmp_path, [], [])
    s1 = C.read_json(C.page_dir(run, 1) / "stage1.json")
    C.atomic_write(C.page_dir(run, 1) / "stage1.json", dict(s1, charts=charts))
    A.analyse_page(run, 1)
    assert K.stage2_jobs(run, [1], False) == [{"page": 1, "chart_region": 0}]     # photos are not read
    assert K.stage2_jobs(run, [1], False, charts=False) == []
    C.atomic_write(S2.chart_read_path(run, 1, 0), {
        "stage2_hash": C.stage2_hash(), "box_upright_150": [0, 0, 100, 80], "model": "m", "prompt": S2.CHART_PROMPT,
        "raw": "| a | 1 |", "rows": [["a", "1"]], "flags": [], "unresolved": False})
    assert K.stage2_jobs(run, [1], False) == []
    res = A.finalise_page(run, 1)
    assert res["charts"][0]["local_read"]["rows"] == [["a", "1"]] and res["charts"][1]["local_read"] is None
    assert res["charts"][0]["status"] == "chart: not yet read"      # the stage-1 status is unchanged


def test_stage2_phantom_leaf_header_cell_is_dropped():
    import tables_rebuild as T
    g = T.otsl_grid("<ched>Item<ched>This year<lcel><lcel><ched>Last year<lcel><nl>"
                    "<ecel><ched>Budget<ched>Actual<ched>Actual<ched>Actual<ecel><nl>"
                    "<fcel>Staff<fcel>10<fcel>12<fcel>9<ecel><ecel><nl>"
                    "<fcel>Rent<fcel>5<fcel>6<fcel>4<ecel><ecel><nl>")[0]
    head_n, labels = T.grid_header_labels(T.grid_reading(g))
    assert head_n == 2 and labels == ["This year Budget", "This year Actual", "Last year Actual", "", ""]


def test_stage2_lower_header_span_stops_at_group_above():
    import tables_rebuild as T
    g = T.otsl_grid("<ched>Item<ched>Plan<lcel><ched>Prior<nl>"
                    "<ecel><ched>Base<ched>Extra<ecel><nl>"
                    "<fcel>Staff<fcel>8<fcel>3<fcel>9<nl>")[0]
    assert T.grid_header_labels(T.grid_reading(g))[1] == ["Plan Base", "Plan Extra", "Prior"]


def test_a_heading_with_text_of_its_own_is_not_the_title_of_the_table_below():
    import analyse as A
    box = [100, 700, 900, 1000]
    regions = [{"label": "paragraph_title", "coordinate": [100, 400, 450, 440], "text": "Whips in office"}, {"label": "text", "coordinate": [100, 450, 450, 650], "text": "Two people"}]
    assert A.title_of([("layout:paragraph_title", "Whips in office")], regions, box) is None
    assert A.title_of([("layout:paragraph_title", "Whips in office")], regions[:1], box) == "Whips in office"
    wide = [regions[0], dict(regions[1], coordinate=[100, 450, 900, 650])]          # text as wide as the table: an introduction
    assert A.title_of([("layout:paragraph_title", "Whips in office")], wide, box) == "Whips in office"
    lead = [("layout:table_title", "The department also pays these:"), ("layout:table_title", "Additional pay (audited)")]
    assert A.title_of(lead, [], box) == "Additional pay (audited)"


def test_a_short_side_label_is_turned_when_it_stands_in_a_column_with_a_long_one():
    pytest.importorskip("PIL")
    import stage1_worker as S
    from types import SimpleNamespace as NS
    from PIL import Image
    ln = lambda t, s, box: {"id": 0, "text": t, "score": s, "box": box, "words": []}
    lines = [ln("Travel by air", 0.99, [60, y, 300, y + 20]) for y in range(20, 380, 40)] + [
        ln("$", 0.6, [10, 100, 34, 200]), ln("m", 0.97, [12, 230, 32, 258]), ln("I", 0.97, [310, 230, 320, 250])]
    def predict(sheet, **_):                 # the long one and the short one, in the order they were laid on the sheet
        return [{"rec_texts": ["Tonnes", "km"], "rec_scores": [0.95, 0.9], "rec_boxes": [[40, 45, 200, 90], [40, 140, 100, 180]]}]
    pipe = NS(paddlex_pipeline=NS(general_ocr_pipeline=NS(predict=predict)))
    S.read_sideways(pipe, Image.new("RGB", (400, 400), "white"), lines)
    assert [l["text"] for l in lines[-3:]] == ["Tonnes", "km", "I"]


def test_small_print_read_badly_is_read_again_at_double_size(monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")
    import stage1_worker as S
    from types import SimpleNamespace
    line = lambda n, text, score, k=1: {"id": n, "text": text, "score": score, "box": [50 * k, (50 + 20 * n) * k, 250 * k, (62 + 20 * n) * k], "words": []}
    pipe = SimpleNamespace(paddlex_pipeline=SimpleNamespace(general_ocr_pipeline=SimpleNamespace(predict=lambda *a, **k: [None])))

    def after(score, words="appropriation account"):
        lines = [line(n, "apprpriatin acount", 0.7) for n in range(6)] + [line(12, "Trust Statement", 0.99)]
        monkeypatch.setattr(S, "lines_from_ocr", lambda _: [
            {"id": n, "text": words, "score": score, "box": [80, 80 + 40 * n, 480, 104 + 40 * n], "words": []} for n in range(6)])
        S.read_small_print(pipe, Image.new("RGB", (400, 400), "white"), lines)
        return [l["text"] for l in lines], lines[-1]["box"]
    texts, box = after(0.95)
    assert texts == ["Trust Statement"] + ["appropriation account"] * 6 and box == [50, 150, 250, 162]
    assert after(0.71)[0][0] == "apprpriatin acount" and after(0.95, "account")[0][0] == "apprpriatin acount"     # no better; text lost


def test_a_title_cut_out_of_a_paragraph_is_the_whole_last_sentence():
    import analyse as A
    ln = lambda text, y: {"text": text, "box": [100, y, 850, y + 18]}
    lines = [ln("Fees rose this year. A summary of the fees that", 600), ln("were paid is as follows:", 625)]
    regions = [{"label": "text", "coordinate": [95, 595, 860, 650], "text": ""}]
    title = [("layout:line_above", "were paid is as follows:")]
    assert A.title_of(title, regions, [100, 700, 900, 1000], lines) == "A summary of the fees that were paid is as follows:"
    side = [{"label": "text", "coordinate": [95, 595, 400, 650], "text": ""}]          # the end of a side column names nothing
    narrow = [dict(l, box=[100, l["box"][1], 390, l["box"][3]]) for l in lines]
    assert A.title_of(title, side, [100, 700, 900, 1000], narrow) is None
