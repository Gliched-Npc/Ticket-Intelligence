"""Task 8 step 3: arithmetic, calculation, unit, date, cross-reference and
missing/ambiguous checks, each with an injected case and a clean twin.
Synthetic chunks only; every name and value is made up."""
from ticketgate import quality as Q
from tests.test_quality_facts import chunk

_T = [0]


def table(rows, *, cols=("2031-32", "2030-31"), status=None, title="Gizmo costs", unit="£m", page=6,
          headers_complete=True):
    """A table chunk and its row chunks: rows = [(label, [raw, ...]), ...]."""
    _T[0] += 1
    key = f"tq{_T[0]}"
    t = chunk("table", f"Table: {title}", page=page, meta={
        "table_key": key, "title": title, "unit": unit, "unit_raw": unit,
        "arithmetic": status if status is not None else {"stage1": "PASS"},
        "headers_complete": headers_complete})
    out = [t]
    for i, (label, raws) in enumerate(rows):
        cells = []
        for c, raw in zip(cols, raws):
            v = None
            if raw not in (None, "", "-"):
                v = float(raw.replace(",", "").replace("(", "-").replace(")", "").replace("%", ""))
            kinds = ["number"] if v is not None else (["dash_empty"] if raw == "-" else [])
            cells.append({"column": c, "raw": raw, "value": v, "kinds": kinds})
        out.append(chunk("table_row", f"Table row: {label}", page=page, meta={
            "table_key": key, "row_index": i, "row_label": label, "title": title, "unit": unit,
            "unit_raw": unit, "table_chunk_id": t["chunk_id"], "cells": cells,
            "arithmetic": t["meta"]["arithmetic"]}))
    return out


GOOD = [("Gizmo staff", ["10.0", "9.0"]), ("Gizmo rent", ["5.5", "5.0"]), ("Total gizmo costs", ["15.5", "14.0"])]
BAD = [("Gizmo staff", ["10.0", "9.0"]), ("Gizmo rent", ["5.5", "5.0"]), ("Total gizmo costs", ["16.5", "14.0"])]


def types(chunks, fn):
    return [i["type"] for i in fn(chunks)]


# --- arithmetic ---------------------------------------------------------------

def test_total_that_fails_in_every_reading_is_located():
    out = Q.arithmetic_issues(table(BAD, status={"stage1": "FAIL", "stage2": "FAIL"}))
    assert len(out) == 1
    i = out[0]
    assert i["type"] == "arithmetic" and i["details"]["hint"] == "every reading fails"
    assert "'Total gizmo costs' under '2031-32' is printed as 16.5, but the rows above add up to 15.5" in i["summary"]
    assert i["evidence"][0]["location"]["column"] == "2031-32"


def test_one_reading_failing_says_which():
    out = Q.arithmetic_issues(table(BAD, status={"stage1": "FAIL", "stage2": "PASS"}))
    assert len(out) == 1 and out[0]["details"]["hint"] == "stage1 fails, stage2 passes"


def test_clean_twin_and_trusted_status():
    assert Q.arithmetic_issues(table(GOOD, status={"stage1": "PASS", "stage2": "PASS"})) == []
    # a re-sum that counts a subtotal again is not raised when the stored check passes
    sub = [("Gizmo staff", ["10.0", "9.0"]), ("Net gizmo costs", ["10.0", "9.0"]),
           ("Total gizmo costs", ["10.0", "9.0"])]
    assert Q.arithmetic_issues(table(sub, status={"stage1": "PASS"})) == []


def test_percentage_column_must_reach_100():
    rows = [("Gizmo staff", ["60%"]), ("Gizmo rent", ["30%"]), ("Total", ["100%"])]
    assert types(table(rows, cols=("Share",)), Q.arithmetic_issues) == ["arithmetic"]
    rows[1] = ("Gizmo rent", ["40%"])
    assert Q.arithmetic_issues(table(rows, cols=("Share",))) == []



def test_percentage_column_with_group_subtotals_counts_each_group_once():
    # a sector table: 'Gizmos' and 'Widgets' are unlabelled subtotals of the rows above them (Montanaro p15)
    cols = ("% of portfolio", "% of index")
    rows = [("Gizmo parts", ["30.0%", "10.0%"]), ("Gizmo services", ["-", "15.0%"]), ("Gizmos", ["30.0%", "25.0%"]),
            ("Widget parts", ["50.0%", "40.0%"]), ("Widget care", ["20.0%", "35.0%"]), ("Widgets", ["70.0%", "75.0%"]),
            ("Total", ["100.0%", "100.0%"])]
    assert Q.arithmetic_issues(table(rows, cols=cols)) == []
    rows[3] = ("Widget parts", ["60.0%", "40.0%"])          # no longer a subtotal in every column: counted
    assert types(table(rows, cols=cols), Q.arithmetic_issues) == ["arithmetic", "arithmetic"]   # both columns

# --- calculations ---------------------------------------------------------------

def test_stated_change_in_one_sentence():
    ok = chunk("paragraph", "Gizmo spending rose from £38.0m to £41.2m in 2031-32, an increase of 8.4%.")
    bad = chunk("paragraph", "Gizmo spending rose from £38.0m to £41.2m in 2031-32, an increase of 12.4%.")
    assert Q.calculation_issues(Q.facts([ok])) == []
    out = Q.calculation_issues(Q.facts([bad]))
    assert len(out) == 1 and out[0]["type"] == "calculation" and "8.42%" in out[0]["summary"]
    assert len(out[0]["evidence"]) == 3


def test_stated_change_against_table_levels():
    rows = table([("Gizmo spending", ["41.2", "38.0"])])
    ok = chunk("paragraph", "Gizmo spending rose by 8% in 2031-32.")
    bad = chunk("paragraph", "Gizmo spending rose by 12% in 2031-32.")
    assert Q.calculation_issues(Q.facts(rows + [ok])) == []
    assert types(Q.facts(rows + [bad]), Q.calculation_issues) == ["calculation"]


def test_change_direction_counts():
    bad = chunk("paragraph", "Gizmo spending fell from £38.0m to £41.2m in 2031-32, a fall of 8.4%.")
    assert types(Q.facts([bad]), Q.calculation_issues) == ["calculation"]


# --- units ----------------------------------------------------------------------

def test_two_currencies_for_one_measure():
    rows = table([("Gizmo spending", ["41.2", "38.0"])], unit="£m")
    bad = chunk("paragraph", "Gizmo spending was $41.2m in 2031-32.")
    ok = chunk("paragraph", "Gizmo spending was £41.2m in 2031-32.")
    assert types(Q.facts(rows + [bad]), Q.unit_issues) == ["unit"]
    assert Q.unit_issues(Q.facts(rows + [ok])) == []


# --- dates ----------------------------------------------------------------------

def test_impossible_dates():
    bad = chunk("paragraph", "The gizmo review closed on 31 April 2031 and reopened on 29 February 2031.")
    ok = chunk("paragraph", "The gizmo review closed on 30 April 2031, 29 February 2032 and on "
                            "the footnote94 March 2031 and 94 March 2031.")
    assert types([bad], Q.date_issues) == ["date", "date"]
    assert Q.date_issues([ok]) == []


# --- references -----------------------------------------------------------------

def notes(n):
    return [chunk("heading", f"Note {i} Gizmo item {i}", page=20 + i) for i in range(1, n + 1)]


def test_reference_without_a_target():
    refs = chunk("paragraph", "Costs are explained in Note 2, see Note 3 and Note 9 for details; Note 1 too.")
    out = Q.reference_issues(notes(3) + [refs])
    assert [(i["type"], i["details"]["target"]) for i in out] == [("broken_reference", "9")]


def test_reference_clean_twin_and_other_documents():
    refs = chunk("paragraph", "See Note 2 and Note 3, and page 12 of the 2031 gizmo review, and Note 1.")
    assert Q.reference_issues(notes(3) + [refs]) == []


def test_numbered_headings_and_table_titles_are_note_targets():
    cs = [chunk("heading", "2. Gizmo receivables"), chunk("heading", "3 Gizmo payables")]
    cs += table(GOOD, title="4. Gizmo costs")
    refs = chunk("paragraph", "See note 2, note 3 and note 4.")
    assert Q.reference_issues(cs + [refs]) == []


def test_reference_kind_not_kept_by_extraction_is_not_checked():
    refs = chunk("paragraph", "See Note 5, Note 6 and Note 7; Note 1 is the only one found.")
    assert Q.reference_issues(notes(1) + [refs]) == []


def test_page_references_use_printed_labels():
    pages = [chunk("paragraph", "Gizmo text.", page=p) for p in range(2, 8)]   # printed 1..6
    refs = chunk("paragraph", "See page 3, page 5 and page 40.", page=2)
    out = Q.reference_issues(pages + [refs])
    assert [i["details"]["target"] for i in out] == ["40"]


# --- missing / ambiguous --------------------------------------------------------

def test_unread_cell_above_an_uncheckable_total():
    rows = [("Gizmo staff", ["10.0", "9.0"]), ("Gizmo rent", [None, "5.0"]), ("Gizmo fees", ["1.0", "2.0"]),
            ("Total gizmo costs", ["15.5", "16.0"])]
    out = Q.missing_issues(table(rows, status={"stage1": "NOT_CHECKABLE"}))
    assert [i["type"] for i in out] == ["missing"]
    assert Q.missing_issues(table(rows, status={"stage1": "PASS"})) == []


def test_repeated_column_name_and_incomplete_headers():
    out = Q.missing_issues(table(GOOD, cols=("2031-32", "2031-32")))
    assert [i["type"] for i in out] == ["ambiguous"]
    out = Q.missing_issues(table(GOOD, headers_complete=False))
    assert [i["type"] for i in out] == ["ambiguous"]
    assert Q.missing_issues(table(GOOD)) == []


def test_empty_chart_reading_is_missing():
    ch = chunk("chart", "Chart", meta={"chart": {}})
    assert types([], lambda c: Q.missing_issues(c, [(ch, {"legible": "no", "values": [], "notes": "blurred"})])) \
        == ["missing"]


# --- all together ---------------------------------------------------------------

def test_validate_clean_twin_gives_nothing_and_counts_by_type():
    clean = table(GOOD) + notes(2) + [chunk("paragraph", "Gizmo spending rose from £38.0m to £41.2m in 2031-32, "
                                                         "an increase of 8.4%. See Note 1 and Note 2.")]
    assert Q.validate(clean)["issues"] == []
    dirty = table(BAD, status={"stage1": "FAIL"}) + notes(2) + [
        chunk("paragraph", "Gizmo spending rose from £38.0m to £41.2m in 2031-32, an increase of 18.4%. "
                           "See Note 1, Note 2 and Note 4. It closed on 31 June 2031.")]
    r = Q.validate(dirty)
    assert r["counts"] == {"arithmetic": 1, "calculation": 1, "date": 1, "broken_reference": 1}


def test_single_reference_kind_checked_when_the_document_keeps_its_targets():
    # one table reference only: checked because Table 1 exists and the figure reference is found
    cs = table(GOOD, title="Table 1: Gizmo costs") + [chunk("paragraph", "Figure 1: Gizmo journeys")]
    bad = chunk("paragraph", "Table 7 gives the breakdown, and Figure 1 shows journeys.")
    ok = chunk("paragraph", "Table 1 gives the breakdown, and Figure 1 shows journeys.")
    assert [i["details"]["target"] for i in Q.reference_issues(cs + [bad])] == ["7"]
    assert Q.reference_issues(cs + [ok]) == []
    # no table titles kept at all: not checked
    assert Q.reference_issues([chunk("paragraph", "Figure 1: Gizmo journeys"), bad]) == []


def test_axis_of_years_read_as_a_table_is_not_ambiguous():
    cs = table([("2031", ["2032", "2033"])], cols=("column 1 header unknown", "column 2 header unknown"),
               title="2.6", unit=None, headers_complete=False)
    assert Q.missing_issues(cs) == []
    cs = table([("Gizmo rent", ["2032", "5.5"]), ("Gizmo staff", ["4.0", "3.5"])], cols=("column 1 header unknown", "2031"),
               headers_complete=False)
    assert [i["type"] for i in Q.missing_issues(cs)] == ["ambiguous"]


def test_prose_split_into_columns_is_not_a_table_of_values():
    cs = table([("We", ["1", "1"]), ("several", ["1", "1"])],
               cols=("column 1 header unknown", "column 2 header unknown"), headers_complete=False)
    for r, words in zip(cs[1:], [["engaged", "with"], ["partners", "to"]]):
        for c, w in zip(r["meta"]["cells"], words):
            c.update(raw=w, value=None, kinds=["text"])
    assert Q.missing_issues(cs) == []
    cs = table([("Gizmo rent", ["5.5", "5.0"])], cols=("the", "the"))
    assert [i["type"] for i in Q.missing_issues(cs)] == ["ambiguous"]


def test_subtotals_counted_once_are_not_a_wrong_total():
    def cs(rows):
        return table(rows, cols=("2031", "2030"), status={"text_layer": "FAIL"})
    # 'Income from gizmos' is the subtotal of the two rows above it
    sub = [("UK gizmo income", ["5,880", "4,497"]), ("Overseas gizmo income", ["36", "313"]),
           ("Income from gizmos", ["5,916", "4,810"]), ("Gizmo interest", ["431", "176"]),
           ("Total income", ["6,347", "4,986"])]
    assert Q.arithmetic_issues(cs(sub)) == []
    # a block that starts at the previous total
    run = [("Gizmo staff", ["213", "201"]), ("Gizmo pensions", ["54", "51"]), ("Total", ["267", "252"]),
           ("Less gizmo recoveries", ["(3)", "(3)"]), ("Total net gizmo costs", ["264", "249"])]
    assert Q.arithmetic_issues(cs(run)) == []
    # a real error is still found
    bad = sub[:-1] + [("Total income", ["6,447", "4,986"])]
    assert [i["type"] for i in Q.arithmetic_issues(cs(bad))] == ["arithmetic"]


def test_a_sub_heading_row_above_a_total_is_not_an_unread_cell():
    rows = [("Gizmo rent", ["10", "9"]), ("Adjustments:", [None, None]), ("Gizmo wear", ["5", "4"]),
            ("Total", ["15", "13"])]
    cs = table(rows, status={"text_layer": "NOT_CHECKABLE"})
    assert not [i for i in Q.missing_issues(cs) if "was not read" in i["summary"]]
    rows[2] = ("Gizmo wear", [None, "4"])       # a value row with an unread cell is still reported
    cs = table(rows, status={"text_layer": "NOT_CHECKABLE"})
    assert [i for i in Q.missing_issues(cs) if "was not read" in i["summary"]]


def test_a_page_of_numbers_with_no_table_is_reported_as_not_checked():
    nums = "\n".join(f"Gizmo line {i} {100 + i},{i:03d}" for i in range(45))
    page = [chunk("paragraph", nums, page=9)]
    out = Q.coverage_issues(page)
    assert len(out) == 1 and out[0]["type"] == "missing" and out[0]["class"] == "unchecked"
    assert "not checked" in out[0]["summary"] and out[0]["pages"] == [9]
    # the same numbers on a page that has a table, or a page of prose with a few numbers: nothing
    assert Q.coverage_issues(page + table(GOOD, page=9)) == []
    assert Q.coverage_issues([chunk("paragraph", "Gizmo sales rose by 5% in 2031 to £4.2m.", page=9)]) == []


def test_a_caption_run_into_a_paragraph_is_a_reference_target():
    cs = table(GOOD, title="Table 1: Gizmo costs")
    run_in = chunk("paragraph", "We spent less on gizmos this year Table 2: Gizmo travel by mode")
    refs = chunk("paragraph", "Table 1 gives the costs and Table 2 gives travel.")
    assert Q.reference_issues(cs + [run_in, refs]) == []
    # a sentence naming a table ('in Table 2. These ...') is not a caption
    prose = chunk("paragraph", "Travel is not included in Table 2. These are shown elsewhere.")
    assert {i["details"]["target"] for i in Q.reference_issues(cs + [prose, refs])} == {"2"}


def test_an_unread_cell_is_blank_when_the_others_already_make_the_total():
    rows = [("Gizmo staff", ["17", "9.0"]), ("Gizmo rent", [None, "5.0"]), ("Gizmo fees", ["33", "2.0"]),
            ("Gizmo tax", ["80", "1.0"]), ("Total gizmo costs", ["130", "17.0"])]
    assert Q.missing_issues(table(rows, status={"stage1": "NOT_CHECKABLE"})) == []


def test_contents_lines_prose_and_chart_axes_do_not_count_as_unread_tables():
    contents = "\n".join(f"Gizmo section {i} {10 + i}" for i in range(40))
    prose = "\n".join(f"We spent £{i}k on gizmos in 2031 (2030: £{i + 1}k) across our many regional offices." for i in range(40))
    axis = "55 56 58 60 62 64 66 68 70 72 74 76 78 80 82 84 86 88 90 92 94 96 98 00 02 04"
    for text in (contents, prose, axis):
        assert Q.coverage_issues([chunk("paragraph", text, page=9)]) == []
    rows = "\n".join(f"£{70 + i},000-£{74 + i},999 {i + 3}" for i in range(12))
    assert len(Q.coverage_issues([chunk("paragraph", rows, page=9)])) == 1


def _failing(rows, cols=("2031", "2030"), **k):
    return table(rows, cols=cols, status={"text_layer": "FAIL"}, **k)


def test_a_total_under_another_sum_is_not_a_sum_of_the_rows_above():
    rows = [("Gizmo assets", ["1,821", "1,947"]), ("Gizmo debts", ["(906)", "(1,198)"]),
            ("Net gizmo assets", ["915", "749"]), ("Total gizmo revenue", ["1,189", "930"])]
    assert Q.arithmetic_issues(_failing(rows)) == []
    rows[2] = ("Net gizmo assets", ["925", "749"])           # not the sum of the rows above it: nothing is explained
    assert Q.arithmetic_issues(_failing(rows))


def test_one_column_that_disagrees_is_still_reported():
    # both of the document's sections add up except one printed sign
    cols = ("a", "b", "c", "All")
    rows = [("Gizmo loans", ["8", "8", "23", "39"]), ("Gizmo receipts", ["29", "29", "57", "(115)"]),
            ("Total", ["37", "37", "80", "154"])]
    out = Q.arithmetic_issues(_failing(rows, cols=cols))
    assert len(out) == 1 and "'Total' under 'All' is printed as 154, but the rows above add up to -76" in out[0]["summary"]


def test_grand_total_of_sections_with_a_breakdown_between():
    cols = ("2031", "2030", "2029")
    rows = [("Gizmo pay", ["5", "4", "3"]), ("Gizmo rent", ["6", "5", "4"]), ("Total running", ["11", "9", "7"]),
            ("Of which:", [None] * 3), ("Head office", ["7", "3", "2"]), ("Depots", ["4", "6", "5"]),
            ("Gizmo plant", ["20", "10", "8"]), ("Gizmo land", ["1", "2", "3"]), ("Total capital", ["21", "12", "11"]),
            ("Of which:", [None] * 3), ("Head office", ["20", "9", "8"]), ("Depots", ["1", "3", "3"]),
            ("Total budget", ["32", "21", "18"])]
    assert not [i for i in Q.arithmetic_issues(_failing(rows, cols=cols)) if "Total budget" in i["summary"]]
    rows[-1] = ("Total budget", ["32", "26", "18"])
    (i,) = [i for i in Q.arithmetic_issues(_failing(rows, cols=cols)) if "Total budget" in i["summary"]]
    assert "'2030' is printed as 26, but the rows above add up to 21" in i["summary"]


def test_total_is_checked_with_the_page_before():
    first = table([("Gizmo pay", ["50", "40"]), ("Gizmo rent", ["30", "20"])], cols=("2031", "2030"))
    def second(total):
        t = _failing([("Gizmo fuel", ["2", "1"]), ("Gizmo tax", ["3", "4"]), ("Total", [total, "65"])])
        t[0]["meta"]["continuation_of"] = first[0]["meta"]["table_key"]
        return first + t
    assert Q.arithmetic_issues(second("85")) == []
    assert len(Q.arithmetic_issues(second("95"))) >= 1


def test_percentage_column_with_a_value_held_back_is_not_summed():
    rows = [("Gizmo staff", ["60%"]), ("Gizmo rent", [None]), ("Total", ["100%"])]
    cs = table(rows, cols=("Share",))
    cs[2]["meta"]["cells"][0]["kinds"] = ["unverified"]
    assert Q.arithmetic_issues(cs) == []


def test_section_names_and_heading_lines_are_note_targets():
    under = chunk("paragraph", "Gizmos are lent.", meta={"heading_chain": ["11. Gizmo loans"]})
    opens = chunk("paragraph", "15 Gizmo assets and debts\nThe company holds gizmos.")
    listed = chunk("paragraph", "16. Any member may ask\nabout gizmos")
    refs = chunk("paragraph", "See Note 11, Note 15 and Note 16.")
    assert [i["details"]["target"] for i in Q.reference_issues([under, opens, listed, refs])] == ["16"]


def test_a_note_heading_that_starts_with_an_abbreviation_is_a_target():
    under = chunk("paragraph", "Gizmos are lent.", meta={"heading_chain": ["11. Gizmo loans"]})
    abbr = chunk("paragraph", "Terms are agreed.", meta={"heading_chain": ["15. UN Gizmo settlement"]})
    refs = chunk("paragraph", "See Note 11, Note 15 and Note 16.")
    assert [i["details"]["target"] for i in Q.reference_issues([under, abbr, refs])] == ["16"]


def test_a_total_over_unread_values_gets_one_warning_without_a_sum():
    t = table([("Gizmo staff", ["100", "90"]), ("Gizmo rent", ["50", "50"]), ("Total gizmo costs", ["190", "170"])],
              status={"text_layer": "FAIL"})
    t[2]["meta"]["cells"][0].update(value=None, kinds=["unverified"])
    out = Q.arithmetic_issues(t)
    assert len(out) == 1 and "cannot be checked" in out[0]["summary"]


def test_group_and_other_tables_are_not_compared():
    def two(title):
        return table([("Gizmo rent", ["500", "400"])], title="Gizmo costs") + table([("Gizmo rent", ["700", "600"])], title=title)
    assert "conflict" in types(two("Gizmo costs"), lambda c: Q.conflicts(Q.facts(c)))
    assert "conflict" not in types(two("Group gizmo costs"), lambda c: Q.conflicts(Q.facts(c)))


# --- a table's own misprints: across the row, and per kind of row ----------------------------------

ACROSS = ("Used Voted", "Used Other", "Used Total", "Plan Voted", "Plan Other", "Plan Total")


def test_a_total_column_that_is_off_in_one_row_points_at_that_row_not_at_the_total_below():
    rows = [("Gizmos", ["300", "20", "320", "310", "20", "330"]), ("Widgets", ["500", "-", "600", "510", "-", "510"]),
            ("Total items", ["800", "20", "820", "820", "20", "840"])]
    (i,) = Q.arithmetic_issues(table(rows, cols=ACROSS, status={"stage1": "FAIL", "stage2": "FAIL"}))
    assert "'Widgets' under 'Used Total' is printed as 600, but the values in its row add up to 500" in i["summary"]
    assert [e["raw"] for e in i["evidence"]] == ["600", "500"]


def test_a_total_column_that_is_mostly_not_a_sum_is_left_alone():
    rows = [("Gizmos", ["300", "20", "999", "310", "20", "330"]), ("Widgets", ["500", "5", "600", "510", "5", "515"])]
    assert Q.across_checks(Q._reading_of(table(rows, cols=ACROSS)[1:])) == []


KINDS = [("1 / Gizmos / Payables", ["(10)"]), ("1 / Gizmos / Provision", ["(400)"]), ("2 / Widgets / Payables", ["(5)"]),
         ("2 / Widgets / Provision", ["(300)"]), ("Payables (Note 9)", ["(15)"]), ("Provisions (Note 19)", ["(690)"]),
         ("Total", ["(715)"])]


def test_a_sum_per_kind_that_is_off_is_named_and_the_right_total_is_not_blamed():
    (i,) = Q.arithmetic_issues(table(KINDS, cols=("2031",), status={"stage1": "FAIL"}))
    assert "'Provisions (Note 19)' under '2031' is printed as (690), but the 2 'Provision' rows above it add up to (700)" in i["summary"]
    right = [*KINDS[:5], ("Provisions (Note 19)", ["(700)"]), KINDS[6]]
    assert Q.arithmetic_issues(table(right, cols=("2031",), status={"stage1": "FAIL"})) == []
    # the total does not confirm the items: which number is off is not known, so no kind is blamed
    assert Q.kind_checks(Q._reading_of(table([*KINDS[:6], ("Total", ["(705)"])], cols=("2031",))[1:])) == []
