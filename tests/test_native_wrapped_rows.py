"""Text-layer tables whose first row label or a column header wraps onto a
second line (unseen HSE pp85 and 95): the short wrapped line must not break
the table, or the rows above it are lost and a correct total looks wrong.
A capitalised sub-heading and a short line of values (an unlabelled
subtotal) still end the run. Totals: a grand total that includes the
subtotal above it adds up; a total with one row above it is not checked.
Made-up names and values."""

from __future__ import annotations

import pytest
from test_native_scaled_text import _scaled_pdf
from ticketgate import adapters as A
from ticketgate import docmodel as D

X = (72, 300, 360, 420)


def _tables(lines):
    doc = A.NativeTextAdapter().build(_scaled_pdf(lines))
    return [b.table for p in doc.pages for b in p.blocks if b.table is not None]


def _reading(lines):
    tables = _tables(lines)
    assert len(tables) == 1
    return tables[0].readings["text_layer"]


def _row(y, *cells):
    return [(x, y, t) for x, t in zip(X, cells) if t]


def test_wrapped_first_label_and_header_stay_in_the_table():
    lines = (_row(700, "Gizmo group", "31 March", "31 March", "31 March") + [(420, 688, "2030")]
             + _row(668, "Inspectors and visiting gizmo", "976", "1 004", "1 018") + [(72, 656, "staff17")]
             + _row(640, "Other staff", "1 607", "1 396", "1 282")
             + _row(624, "Contingent labour", "50", "105", "185")
             + _row(608, "Total staff", "2 633", "2 505", "2 485"))
    r = _reading(lines)
    assert [row.label for row in r.rows] == ["Inspectors and visiting gizmo staff17", "Other staff",
                                            "Contingent labour", "Total staff"]
    assert r.columns[2] == "31 March 2030"
    assert r.arithmetic == "PASS"            # 976 + 1,607 + 50 = 2,633


def test_header_on_two_lines():
    lines = (_row(700, "", "Income", "Costs", "Income") + _row(688, "", "£’000", "£’000", "£’000")
             + _row(668, "Gizmo fees", "100", "90", "80")
             + _row(652, "Widget levy", "20", "15", "10")
             + _row(636, "Total", "120", "105", "90"))
    r = _reading(lines)
    assert r.columns == ["Income £’000", "Costs £’000", "Income £’000"]
    assert [row.label for row in r.rows] == ["Gizmo fees", "Widget levy", "Total"]
    assert r.arithmetic == "PASS"


def test_capitalised_sub_heading_still_splits_the_table():
    # 'Amounts falling due after more than one year' between two blocks of a statement (HSE p127)
    lines = (_row(700, "Gizmo cash", "50", "40", "30") + _row(684, "Widget cash", "7", "6", "5")
             + [(72, 668, "Amounts due later")]
             + _row(652, "Gizmo leases", "100", "90", "80") + _row(636, "Total", "157", "136", "115"))
    assert len(_tables(lines)) == 2


def test_short_line_of_values_is_not_a_wrapped_line():
    # an unlabelled subtotal ('142 526  87 287') ends the run rather than joining the rows around it
    lines = (_row(700, "Gizmo leases", "100", "90", "80") + _row(684, "Widget leases", "7", "6", "5")
             + [(360, 668, "107"), (420, 668, "96")]
             + _row(652, "Other leases", "1", "2", "3") + _row(636, "More leases", "4", "5", "6"))
    assert all(len(r.readings["text_layer"].rows) == 2 for r in _tables(lines))


def _plain(rows):
    return D.Reading(name="t", reader="t", provenance="t", columns=["a"], label_header=None,
                     headers_complete=True, arithmetic="NOT_CHECKABLE",
                     rows=[D.Row(label=l, cells=[D.Cell(raw=str(v), kinds=["number"], value=v)]) for l, v in rows])


def test_grand_total_including_the_subtotal_adds_up():
    ok = _plain([("Gizmo", 10.0), ("Widget", 5.0), ("Total", 15.0), ("Other fees", 3.0),
                 ("Total fees and charges", 18.0)])
    assert D.check_total_rows(ok) == "PASS"
    wrong = _plain([("Gizmo", 10.0), ("Widget", 5.0), ("Total", 15.0), ("Other fees", 3.0),
                    ("Total fees and charges", 19.0)])
    assert D.check_total_rows(wrong) == "FAIL"


def test_a_total_with_one_row_above_is_not_checked():
    # 'Salary component' then 'Total pay and benefits': the other components are not in the table
    assert D.check_total_rows(_plain([("Salary component", 25.0), ("Total pay and benefits", 26.0)])) \
        == "NOT_CHECKABLE"
    assert D.check_total_rows(_plain([("Gizmo", 10.0), ("Widget", 5.0), ("Total", 16.0)])) == "FAIL"


def test_a_year_band_above_the_table_names_the_columns_under_it():
    # a band "2030/31  2029/30" over pairs of sub-columns (HSE p95): the years make the names distinct
    xs = (72, 280, 330, 400, 450)
    row = lambda y, *c: [(x, y, t) for x, t in zip(xs, c) if t]
    lines = ([(290, 712, "2030/31"), (410, 712, "2029/30")]
             + row(700, "", "Income", "Costs", "Income", "Costs") + row(688, "", "£’000", "£’000", "£’000", "£’000")
             + row(668, "Gizmo fees", "100", "90", "80", "70")
             + row(652, "Widget levy", "20", "15", "10", "5")
             + row(636, "Total", "120", "105", "90", "75"))
    r = _reading(lines)
    assert r.columns == ["2030/31 Income £’000", "2030/31 Costs £’000", "2029/30 Income £’000", "2029/30 Costs £’000"]
    assert r.arithmetic == "PASS"


def test_pieces_of_a_statement_keep_the_header_above_the_first_piece():
    # "Notes 2030/31 2029/30" / "£'000 £'000" above the first piece; later pieces start at a sub-heading
    # (HSE p104): every piece gets the years; the Notes column is not given a year
    lines = ([(330, 712, "Notes 2030/31 2029/30")] + [(380, 700, "£’000"), (430, 700, "£’000")]
             + [(72, 684, "Gizmo assets")]
             + [(72, 668, "Gizmos"), (340, 668, "6"), (380, 668, "100"), (430, 668, "90")]
             + [(72, 652, "Widgets"), (340, 652, "7"), (380, 652, "20"), (430, 652, "15")]
             + [(72, 636, "Total gizmo assets"), (380, 636, "120"), (430, 636, "105")]
             + [(72, 612, "Widget assets")]
             + [(72, 596, "Sprockets"), (340, 596, "8"), (380, 596, "5"), (430, 596, "4")]
             + [(72, 580, "Cogs"), (340, 580, "9"), (380, 580, "3"), (430, 580, "2")])
    tables = _tables(lines)
    assert len(tables) == 2
    for t in tables:
        cols = t.readings["text_layer"].columns
        assert cols[1:] == ["2030/31 £’000", "2029/30 £’000"], cols
        assert cols[0] is None or "20" not in cols[0], cols
        assert t.unit == "£000"


def test_two_dates_in_one_header_segment_are_two_columns():
    # "31 March 2031 31 March 2030" printed as one run of text over two columns (HSE p85)
    lines = ([(72, 700, "Gizmo group"), (300, 700, "31 March 2031 31 March 2030"), (470, 700, "31 March 2029")]
             + [(72, 668, "Gizmo staff"), (320, 668, "976"), (390, 668, "1 004"), (480, 668, "1 018")]
             + [(72, 652, "Widget staff"), (320, 652, "1 607"), (390, 652, "1 396"), (480, 652, "1 282")]
             + [(72, 636, "Total"), (320, 636, "2 583"), (390, 636, "2 400"), (480, 636, "2 300")])
    r = _reading(lines)
    assert r.columns == ["31 March 2031", "31 March 2030", "31 March 2029"], r.columns


def test_a_line_of_prose_with_a_year_is_not_a_header():
    assert not A._is_header_line(A._Line([A._Seg("Restated in 2030", 72, 200, 0, 10, 10)], 0, 10, 10))
    assert A._is_header_line(A._Line([A._Seg("Notes 2030/31 2029/30", 300, 480, 0, 10, 10)], 0, 10, 10))
    assert A._notes_only(A._Line([A._Seg("Notes", 300, 330, 0, 10, 10)], 0, 10, 10))


def test_a_note_label_on_its_own_line_inside_the_header():
    # 'Note' printed between the year line and the unit line (Ofgem p95)
    lines = ([(380, 716, "2030-31"), (440, 716, "2029-30")] + [(330, 710, "Note")]
             + [(385, 704, "£000"), (445, 704, "£000")] + [(72, 684, "Gizmo assets:")]
             + [(72, 668, "Gizmos"), (340, 668, "6"), (380, 668, "100"), (430, 668, "90")]
             + [(72, 652, "Widgets"), (340, 652, "7"), (380, 652, "20"), (430, 652, "15")]
             + [(72, 636, "Total"), (380, 636, "120"), (430, 636, "105")])
    r = _reading(lines)
    assert r.columns[1:] == ["2030-31 £000", "2029-30 £000"], r.columns


def test_band_labels_aligned_over_the_first_sub_column_name_their_group():
    # "2030/31" over the first of its two columns, not centred (UKSA p103)
    xs = (72, 280, 380, 480, 580)
    row = lambda y, *c: [(x, y, t) for x, t in zip(xs, c) if t]
    lines = ([(280, 712, "2030/31"), (480, 712, "2029/30")]
             + row(700, "Band", "Headcount", "FTE", "Headcount", "FTE")
             + row(684, "Gizmo band", "70", "69", "65", "65") + row(668, "Widget band", "16", "16", "14", "14")
             + row(652, "Total", "86", "85", "79", "79"))
    r = _reading(lines)
    assert r.columns == ["2030/31 Headcount", "2030/31 FTE", "2029/30 Headcount", "2029/30 FTE"], r.columns


def test_a_label_on_two_lines_with_its_values_between_them_is_one_row():
    # 'Gizmo band 1' / values / '(Deputy gizmo)' on baselines 5 points apart (UKSA p103)
    lines = (_row(700, "Gizmo staff", "10", "20", "30")
             + [(72, 686, "Gizmo band 1")] + _row(681, "", "5", "6", "7") + [(72, 676, "(Deputy gizmo)")]
             + _row(660, "Widget staff", "1", "2", "3")
             + _row(644, "Total", "16", "28", "40"))
    r = _reading(lines)
    assert [row.label for row in r.rows] == ["Gizmo staff", "Gizmo band 1 (Deputy gizmo)", "Widget staff", "Total"]
    assert r.arithmetic == "PASS"


def test_a_sub_heading_ending_in_a_colon_stays_in_the_table():
    # 'Adjustments to gizmo items:' between groups; the total covers both groups (UKSA p116)
    lines = (_row(700, "Total gizmo outturn", "300", "310", "10")
             + [(72, 684, "Adjustments to gizmo items:")]
             + _row(668, "Gizmo wear", "(20)", "(25)", "(5)") + _row(652, "Gizmo repairs", "5", "5", "")
             + [(72, 636, "Adjustments to widget balances:")]
             + _row(620, "Widget stock", "(10)", "", "10") + _row(604, "Widget payables", "8", "", "(8)")
             + _row(588, "Total", "(17)", "(20)", "(3)"))
    tables = _tables(lines)
    assert len(tables) == 1
    r = tables[0].readings["text_layer"]
    assert "Adjustments to widget balances:" in [row.label for row in r.rows]
    assert r.arithmetic == "PASS"


def test_a_total_can_cover_only_the_rows_under_its_sub_heading():
    lines = (_row(700, "Gizmo rent", "100", "90", "80") + _row(684, "Gizmo staff", "50", "40", "30")
             + [(72, 668, "Non-cash items:")]
             + _row(652, "Widget wear", "7", "6", "5") + _row(636, "Widget loss", "3", "2", "1")
             + _row(620, "Total non-cash items", "10", "8", "6"))
    assert _reading(lines).arithmetic == "PASS"


def test_rows_after_a_total_of_which_are_its_breakdown():
    rows = [D.Row(label=l, cells=[D.Cell(raw=v, kinds=["number"], value=float(v))]) for l, v in
            [("Gizmo provisions", "5"), ("Widget provisions", "3"), ("Total provisions Of which:", "8"),
             ("Take up", "10"), ("Release", "-2"), ("Total budget", "120")]]
    r = D.Reading(name="t", reader="t", provenance=D.PROV_TEXT_LAYER, columns=["2031"], label_header=None,
                  headers_complete=True, rows=rows, arithmetic="NOT_CHECKABLE")
    assert [(x["row"], x["ok"]) for x in D.total_row_checks(r)] == [(2, True)]


def test_a_cell_with_two_numbers_makes_the_table_not_checkable():
    rows = [D.Row(label="Gizmos", cells=[D.Cell(raw="191,532 189,348", kinds=["text"], value=None)]),
            D.Row(label="Widgets", cells=[D.Cell(raw="5", kinds=["number"], value=5.0)]),
            D.Row(label="Total", cells=[D.Cell(raw="900", kinds=["number"], value=900.0)])]
    r = D.Reading(name="t", reader="t", provenance=D.PROV_TEXT_LAYER, columns=["2031"], label_header=None,
                  headers_complete=True, rows=rows, arithmetic="NOT_CHECKABLE")
    assert D.total_row_checks(r) == [] and D.check_total_rows(r) == "NOT_CHECKABLE"


def test_text_pages_of_an_ocr_routed_document_get_the_text_layer_reader():
    import copy
    lines = (_row(700, "Gizmo staff", "10", "20", "30") + _row(684, "Widget staff", "5", "6", "7")
             + _row(668, "Total", "15", "26", "37"))
    native = A.NativeTextAdapter().build(_scaled_pdf(lines))
    assert any(b.table is not None for b in native.pages[0].blocks)
    frozen = copy.deepcopy(native)
    p = frozen.pages[0]
    p.route, p.coord_space = "TEXT", "px150_upright"
    p.blocks = [b for b in p.blocks if b.table is None]          # the OCR route built no table here
    box = native.pages[0].blocks[0].bbox
    assert A.text_pages_from_layer(frozen, copy.deepcopy(native)) == [1]
    q = frozen.pages[0]
    assert any(b.table is not None for b in q.blocks) and q.route == "TEXT"
    assert all(abs(a - b * 150 / 72) < 1e-6 for a, b in zip(q.blocks[0].bbox, box))   # in the run coordinates
    # a page with anything read by OCR is kept as it was read
    frozen2 = copy.deepcopy(native)
    frozen2.pages[0].route = "MIXED"
    frozen2.pages[0].blocks[0].provenance = D.PROV_OCR
    assert A.text_pages_from_layer(frozen2, copy.deepcopy(native)) == []


def _mixed_page_with_a_table_read_from_its_picture():
    """(the document as the picture reader left it: MIXED, all words from the text layer, one table; the text-layer reader's)"""
    import copy
    lines = (_row(700, "Gizmo staff", "10", "20", "30") + _row(684, "Widget staff", "5", "6", "7")
             + _row(668, "Total", "15", "26", "37"))
    native = A.NativeTextAdapter().build(_scaled_pdf(lines))
    for b in native.pages[0].blocks:
        if b.table is not None:
            r = b.table.readings[b.table.primary]
            r.columns, r.headers_complete = ["North", "South", "East"], True
    frozen = copy.deepcopy(native)
    p = frozen.pages[0]
    p.route = "MIXED"
    for b in p.blocks:
        b.bbox = [v * 150 / 72 for v in b.bbox]
        if b.table is not None:
            b.provenance = D.PROV_STAGE2
            b.table.title = "read from the picture"
    return frozen, native


def test_a_table_read_from_the_picture_gives_way_to_the_same_print_in_the_text_layer():
    frozen, native = _mixed_page_with_a_table_read_from_its_picture()
    p = frozen.pages[0]
    old = next(b for b in p.blocks if b.table is not None)
    old.table.table_key = "p0001-t0"
    old.table.readings[old.table.primary].rows.pop()               # the picture reader lost a row
    p.blocks.append(D.Block(block_id="h", kind=D.KIND_HEADING, label="table_title", bbox=[0.0, 0.0, 9.0, 9.0], order=0, text="Harbour", text_norm="Harbour",
                            provenance=D.PROV_OCR, words=["Harbour"]))
    p.n_source_words = sum(len(b.words) for b in p.blocks)
    rows = [len(b.table.readings[b.table.primary].rows) for b in native.pages[0].blocks if b.table is not None]
    assert A.text_pages_from_layer(frozen, native) == []           # the page stays as read, with its headings
    (new,) = [b for b in p.blocks if b.table is not None]
    assert [len(new.table.readings[new.table.primary].rows)] == rows and new.provenance == D.PROV_TEXT_LAYER
    assert new.table.title == "read from the picture" and p.blocks[-1].text == "Harbour"
    assert new.bbox == pytest.approx(old.bbox) and p.n_source_words == sum(len(b.words) for b in p.blocks)


def test_a_table_read_from_the_picture_stays_when_the_print_is_not_the_same():
    def more(b): b.text += " 1"                                      # a word seen only in the picture
    def elsewhere(b): b.bbox = [v + 5000 for v in b.bbox]
    def none(b): b.table = None
    first = lambda b: b.table.readings[b.table.primary]
    def value_not_placed(b): first(b).rows[1].cells[0] = D.Cell(raw=None, kinds=["missing"], value=None)
    def no_column_name(b): first(b).columns[0], first(b).headers_complete = None, False
    def row_in_the_names(b): first(b).columns = [f"{n} {c.raw}" for n, c in zip(first(b).columns, first(b).rows.pop(0).cells)]
    def no_row_name(b): first(b).rows[0].label = ""
    for change in (more, elsewhere, none, value_not_placed, no_column_name, row_in_the_names, no_row_name):
        frozen, native = _mixed_page_with_a_table_read_from_its_picture()
        for b in native.pages[0].blocks:
            if b.table is not None:
                change(b)
        A.text_pages_from_layer(frozen, native)
        assert [b.provenance for b in frozen.pages[0].blocks if b.table is not None] == [D.PROV_STAGE2], change.__name__


def test_a_diagram_kept_as_lines_does_not_become_a_table():
    frozen, native = _mixed_page_with_a_table_read_from_its_picture()
    t = next(b.table for b in frozen.pages[0].blocks if b.table is not None)
    t.readings[t.primary].flags.append(D.AS_LINES)
    A.text_pages_from_layer(frozen, native)
    assert [b.provenance for b in frozen.pages[0].blocks if b.table is not None] == [D.PROV_STAGE2]


def test_a_small_raised_digit_after_a_number_is_a_footnote_marker():
    five = ("5", 450.0, 455.0, 509.0, 521.0, 9.0, 0)
    assert A._superscript_digit(("3", 455.2, 458.0, 507.0, 514.0, 6.0, 1), five)       # small, raised: a marker
    assert not A._superscript_digit(("3", 455.2, 460.0, 509.0, 521.0, 9.0, 1), five)   # same size: part of 53
    assert not A._superscript_digit(("3", 455.2, 458.0, 514.0, 521.0, 6.0, 1), five)  # small but on the line


def test_a_percentage_total_under_rows_in_pence_is_not_a_sum():
    r = _plain([("Share price (p)", 120.0), ("Dividend (p)", 10.0), ("Total return for the year (%)", 21.1)])
    assert D.total_row_checks(r) == []
    shares = _plain([("Gizmos (%)", 60.0), ("Widgets (%)", 40.0), ("Total (%)", 100.0)])
    assert [x["ok"] for x in D.total_row_checks(shares)] == [True]
