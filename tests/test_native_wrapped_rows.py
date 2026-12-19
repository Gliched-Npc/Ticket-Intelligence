"""Text-layer tables whose first row label or a column header wraps onto a
second line (unseen HSE pp85 and 95): the short wrapped line must not break
the table, or the rows above it are lost and a correct total looks wrong.
A capitalised sub-heading and a short line of values (an unlabelled
subtotal) still end the run. Totals: a grand total that includes the
subtotal above it adds up; a total with one row above it is not checked.
Made-up names and values."""

from __future__ import annotations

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
