"""Database-first lookup (ticketgate.facts): when a stored cell answers a
question, and when it must be left to RAG. Generic tables, no document text."""

from __future__ import annotations

import pytest

from ticketgate import facts as F


def _row(cid, label, cells, *, title="Table 1: Operating costs (£000)", quality="agreed", alt=None):
    lines = [f"Table: {title} (t1), page 2", f"Quality: {quality}; reading stage1", "Unit: £000"]
    lines += [f"{c}: {v}" for c, v in cells]
    return cid, {"chunk_id": cid, "kind": "table_row", "quality_class": quality, "page_physical": 2,
                 "text": "\n".join(lines),
                 "meta": {"table_key": cid[:2], "title": title, "unit": "thousands", "unit_raw": "£000",
                          "heading_chain": [], "row_label": label, "alternate_row": alt,
                          "cells": [{"column": c, "raw": v, "value": v, "kinds": []} for c, v in cells]}}


def _q(text):
    return {"qid": "Q1", "quote": text, "asks": [{"ask_id": "A1", "quote": text, "ask": text, "kind": "deliverable"}]}


COSTS = dict([_row("t1r0", "Staff costs", [("2031", "1,200"), ("2030", "1,150")]),
              _row("t1r1", "Total", [("2031", "900"), ("2030", "920")])])


def test_value_question_finds_its_cell():
    h = F.lookup(_q("What were staff costs in 2030?"), COSTS)
    assert h["chunk_id"] == "t1r0" and h["cell"]["raw"] == "1,150" and h["line"] == "2030: 1,150"
    obj = F.answer_obj(_q("What were staff costs in 2030?"), h, "C1")
    claim = obj["asks"][0]["claims"][0]
    assert (claim["row_label"], claim["column_header"], claim["value"], claim["citation"]) == \
        ("Staff costs", "2030", "1,150", "C1")


def test_question_naming_something_the_table_does_not_goes_to_rag():
    # "revenue" is not in the cost table: its Total row is not the answer
    assert F.lookup(_q("What was the total revenue in 2031?"), COSTS) is None


def test_reasoning_or_unclear_period_goes_to_rag():
    assert F.lookup(_q("Explain why staff costs rose in 2031?"), COSTS) is None
    assert F.lookup(_q("How did staff costs change between 2030 and 2031?"), COSTS) is None
    assert F.lookup(_q("What were staff costs?"), COSTS) is None            # two years, none named
    two = _q("What were staff costs in 2031?")
    two["asks"].append({"ask_id": "A2", "quote": "x", "ask": "x", "kind": "deliverable"})
    assert F.lookup(two, COSTS) is None                                    # two things asked


def test_a_lookup_never_gives_one_figure_of_several_asked():
    rows = [("Staff costs", ["1,200", "1,300"]), ("Rent", ["300", "310"]), ("Total", ["900", "950"])]
    t = _tb(rows, ["Actual 2031", "Budget"], title="Total costs: actual against budget, staff costs and rent")
    assert F.lookup(_q("What were staff costs in 2031?"), t)["cell"]["raw"] == "1,200"
    assert F.lookup(_q("What were the actual staff costs in 2031?"), t)["cell"]["raw"] == "1,200"
    for q in ("What were staff costs and rent in 2031?", "What were staff costs and the total in 2031?",   # another row
              "What were the actual and budget staff costs in 2031?"):                                     # another column
        assert F.lookup(_q(q), t) is None, q
    t = _tb([("Spend", [None]), ("Pay", ["5"]), ("Non-pay", ["7"])], ["Q3 spend"])    # an empty heading, its own column
    assert F.lookup(_q("What was non-pay Q3 spend?"), t)["cell"]["raw"] == "7"


def test_disputed_or_conflicting_cells_go_to_rag():
    alt = {"label": "Staff costs", "values": ["1,280", "1,150"], "columns": ["2031", "2030"]}
    disputed = dict([_row("t1r0", "Staff costs", [("2031", "1,200"), ("2030", "1,150")], alt=alt)])
    assert F.lookup(_q("What were staff costs in 2031?"), disputed) is None
    assert F.lookup(_q("What were staff costs in 2030?"), disputed)["cell"]["raw"] == "1,150"
    unresolved = dict([_row("t1r0", "Staff costs", [("2031", "1,200")], quality="unresolved")])
    assert F.lookup(_q("What were staff costs in 2031?"), unresolved) is None
    other = dict(COSTS, **dict([_row("t2r0", "Staff costs", [("2031", "1,300")])]))
    assert F.lookup(_q("What were staff costs in 2031?"), other) is None    # two tables disagree


def test_label_with_and_is_one_name():
    rows = dict([_row("t3r0", "Property, plant and equipment", [("2031", "4,500")], title="Balance sheet")])
    assert F.lookup(_q("What was property, plant and equipment in 2031?"), rows)["cell"]["raw"] == "4,500"


# --- the model names a cell, Python copies it ---------------------------------------------

def _tb(rows, columns, *, key="t1", title="Table 1: Operating costs", unit="£'000", quality="stage1_only", heads=()):
    """{chunk_id: chunk} of one stored table: rows = [(label, [raw, ...])]."""
    out = {}
    for i, (label, raws) in enumerate(rows):
        cid = f"{key}r{i}"
        out[cid] = {"chunk_id": cid, "kind": "table_row", "quality_class": quality, "page_physical": 2,
                    "text": f"Table row: {label}\n" + "\n".join(f"{c}: {r}" for c, r in zip(columns, raws)),
                    "meta": {"table_key": key, "table_chunk_id": key, "row_index": i, "title": title, "unit": None,
                             "unit_raw": unit, "heading_chain": list(heads), "row_label": label, "alternate_row": None,
                             "cells": [{"column": c, "raw": r, "value": None, "kinds": []} for c, r in zip(columns, raws)]}}
    out[key] = {"chunk_id": key, "kind": "table", "quality_class": quality, "page_physical": 2, "text": title,
                "meta": {"table_key": key, "title": title}}
    return out


YEARS = _tb([("Staff costs", ["1,200", "1,150"]), ("Dividends paid", ["(790)", "(810)"])], ["2031", "2030"])


def _pick(q, chunks, row, column, sentence="It was {value}.", table="T1", ids=("t1",)):
    tables = F.candidate_tables(list(ids), chunks)
    return F.hit_from_pick(_q(q), {"qid": "Q1", "table": table, "row": row, "column": column, "sentence": sentence},
                           tables)


def test_a_picked_cell_gives_the_stored_number_and_its_unit():
    hit, why = _pick("How much was paid to shareholders in 2030?", YEARS, "r2", "c2", "The company paid {value} in 2030.")
    assert why is None and hit["chunk_id"] == "t1r1" and hit["cell"]["raw"] == "(810)"
    obj = F.answer_obj(_q("x?"), hit, "C1")
    assert obj["answer"] == "The company paid £(810) thousand in 2030."
    claim = obj["asks"][0]["claims"][0]
    assert (claim["row_label"], claim["column_header"], claim["value"]) == ("Dividends paid", "2030", "(810)")


def test_a_count_from_a_table_in_money_goes_to_rag_and_a_multiple_gets_no_unit():
    t = _tb([("Depots North", ["30"]), ("Salary as a multiple of the median pay", ["4.81"])], ["2031"])
    hit, why = _pick("What was the average number of staff in Depots North in 2031?", t, "r1", "c1")
    assert hit is None and "count" in why
    assert F.lookup(_q("What was the number of staff in Depots North in 2031?"), t) is None
    hit, _ = _pick("What did Depots North cost in 2031?", t, "r1", "c1")
    assert F.answer_obj(_q("x?"), hit, "C1")["answer"] == "It was £30 thousand."
    hit, _ = _pick("What was the salary as a multiple of the median pay in 2031?", t, "r2", "c1")
    assert F.answer_obj(_q("x?"), hit, "C1")["answer"] == "It was 4.81."
    trips = _tb([("Trips made", ["3,922"])], ["2031"], unit="thousands")          # a count can be in thousands
    hit, _ = _pick("What was the number of trips made in 2031?", trips, "r1", "c1")
    assert F.answer_obj(_q("x?"), hit, "C1")["answer"] == "It was 3,922 thousand."


def test_a_number_typed_by_the_model_is_never_used():
    for s in ("The company paid £999 thousand.", "It paid {value}, up from 700.", "{value} and {value}", ""):
        hit, _ = _pick("How much was paid in 2030?", YEARS, "r2", "c2", s)
        assert F.answer_obj(_q("x?"), hit, "C1")["answer"] == 'The report gives £(810) thousand for "Dividends paid" (2030).', s


def test_the_unit_is_not_written_twice():
    for s in ("It paid £{value} thousand in 2030.", "It paid £(810) thousand in 2030.", "It paid {value}k in 2030.",
              "It paid £{value} £'000 in 2030."):
        hit, _ = _pick("How much was paid in 2030?", YEARS, "r2", "c2", s)
        assert F.answer_obj(_q("x?"), hit, "C1")["answer"] == "It paid £(810) thousand in 2030.", s


def test_the_sentence_keeps_its_spaces_and_drops_a_second_currency_word():
    t = _tb([("Net cost", ["$ 461,551"])], ["2031"], unit="Thousands")
    for said in ("$461,551 thousand dollars", "461,551 thousand dollars", "$ 461,551 thousand"):
        hit, _ = _pick("What was the net cost in 2031?", t, "r1", "c1", f"The net cost in 2031 was {said}.")
        assert F.answer_obj(_q("x?"), hit, "C1")["answer"] == "The net cost in 2031 was $461,551 thousand.", said


def test_a_currency_sign_printed_above_and_below_in_the_column_is_shown():
    def shown(raws, r, labels=("Taxes", "Fees", "Interest", "Total")):
        t = _tb([(label, [raw]) for label, raw in zip(labels, raws)], ["2031"], unit=None)
        hit, _ = _pick("What was it in 2031?", t, f"r{r}", "c1", "It was {value}.")
        return F.answer_obj(_q("x?"), hit, "C1")["answer"]
    column = ["$ 10", "20", "(30)", "$ 60"]
    assert shown(column, 2) == "It was $20." and shown(column, 3) == "It was $(30)."
    assert shown(["$ 10", "20", "30", "60"], 2) == "It was 20."                           # not printed below
    assert shown(["10", "20", "30", "$ 60"], 2) == "It was 20."                           # not printed above
    assert shown(["£", "20", "30", "60"], 2) == "It was £20."                             # a row of signs
    assert shown(["$ 10", "20", "30", "£ 60"], 2) == "It was 20."                         # two currencies
    assert shown(column, 2, ("Taxes", "Number of staff", "Interest", "Total")) == "It was 20."
    assert shown(["$ 10", "20%", "30", "$ 60"], 2) == "It was 20%."


def test_the_cell_is_used_only_when_rag_gives_the_same_number():
    hit, _ = _pick("How much was paid in 2030?", YEARS, "r2", "c2")
    def same(text, status="answered"):
        return F.same_number({"status": status, "answer": text}, hit)
    assert same("In 2030 it paid £810k.") and same("It paid £810,000.") and same("It paid £(810)", "partly")
    assert same("It paid £0.81 million at 31 March 2030.")
    assert not same("It paid £812k.") and not same("It paid £810k and £790k.") and not same("It paid £810 million.")
    assert not same("No figure is given.") and not same("", "abstain")


def test_the_main_number_of_a_clean_rag_answer_is_enough():
    """RAG may add other numbers after the one asked for: the cell is still confirmed by the first."""
    hit, _ = _pick("How much was paid in 2030?", YEARS, "r2", "c2", "The members were paid {value}.")
    def main(text, q="How much was paid in 2030?", **over):
        rag = dict({"status": "answered", "answer": text, "flags": [], "conflicts": [], "approximate_sources": [],
                    "low_confidence_sources": []}, **over)
        return F.same_main_number(q, rag, hit)
    assert main("It paid £810k, made up of £600k and £210k.")
    assert main("For the 65 members it paid £810k.", "How much was paid to the 65 members in 2030?")
    assert main("It paid £810k.", "Was £810k paid in 2030?")                  # the question's own number is the cell's
    assert not main("It paid £600k and £210k, in total £810k.")                # the cell's number is only an extra
    assert not main("For the 65 members it paid £810k.")                       # 65 is not from the question
    assert not main("It paid £810 million, or £810k.") and not main("No figure is given.")
    for over in ({"status": "partly"}, {"status": "abstain"}, {"flags": ["a warning"]}, {"conflicts": [{}]},
                 {"approximate_sources": ["C2"]}, {"low_confidence_sources": [{}]}):
        assert not main("It paid £810k, made up of £600k and £210k.", **over), over


def test_a_full_rag_answer_is_not_cut_to_one_of_the_figures_asked():
    t = _tb([("Cash needed", ["500", "620", "120"])], ["Outturn 2031", "Estimate 2031", "Outturn vs Estimate, saving 2031"])
    def main(q, sentence="The outturn for cash needed was {value}.", column="c1"):
        hit, why = _pick(q, t, "r1", column, sentence)
        assert why is None
        return F.same_main_number(q, {"status": "answered", "answer": f"It was £{hit['cell']['raw']}k, then £620k and £77k.",
                                      "flags": [], "conflicts": [], "approximate_sources": [], "low_confidence_sources": []}, hit)
    assert main("What was the outturn for cash needed in 2031?")
    assert not main("What were the outturn and the Estimate for cash needed in 2031?")
    assert not main("What were the outturn, the Estimate and the saving for cash needed in 2031?",
                    "The saving against Estimate was {value}.", "c3")             # the column's own name holds all three
    assert not main("What was the outturn for cash needed and the tax in 2031?")   # a short word counts too
    for q in ("What was the outturn for cash needed in both halves of 2031?", "What was each outturn for cash needed in 2031?"):
        assert not main(q, "The outturn for cash needed in the halves was {value}.")


def test_the_sentence_adds_no_number_or_scope():
    def said(sentence, q="How much was paid to the 65 members in 2030?", chunks=YEARS):
        hit, _ = _pick(q, chunks, "r2", "c2", sentence)
        return F.clear_sentence(q, hit)
    assert said("The members were paid {value} in 2030.") == "The members were paid £(810) thousand in 2030."
    assert said("The 65 members were paid {value} in 2030.") is None            # not in the cell: the checks refuse it
    assert said("They were paid £810,000 in 2030.") is None                     # the number typed at another size
    assert said("The unconsolidated amount paid was {value}.") is None          # nothing printed says so
    assert said("The consolidated amount paid was {value}.", "What was the consolidated amount paid in 2030?")


def test_a_pick_of_another_year_is_refused():
    assert _pick("What were staff costs in 2030?", YEARS, "r1", "c1")[0] is None
    assert _pick("What were staff costs in 2029?", YEARS, "r1", "c2")[0] is None
    assert _pick("What were staff costs?", YEARS, "r1", "c1")[0] is None                 # two years, none named
    assert _pick("How did staff costs change from 2030 to 2031?", YEARS, "r1", "c1")[0] is None


def test_the_year_may_be_in_the_row_or_the_title_when_the_column_has_none():
    t = _tb([("At 1 April 2030", ["50"]), ("At 31 March 2031", ["60"])], ["Loans"])
    assert _pick("What were loans at 1 April 2030?", t, "r1", "c1")[0]["cell"]["raw"] == "50"
    assert _pick("What were loans at 1 April 2030?", t, "r2", "c1")[0] is None
    one = _tb([("Total", ["60"])], ["Loans"], title="Year to 31 March 2031")
    assert _pick("What were total loans in 2031?", one, "r1", "c1")[0]
    assert _pick("What were total loans in 2030?", one, "r1", "c1")[0] is None
    both = _tb([("Total", ["60"])], ["Loans"], title="Years ended 31 March 2031 and 2030")
    assert _pick("What were total loans in 2030?", both, "r1", "c1")[0] is None          # which of the two is not printed
    none = _tb([("Total", ["60"])], ["Loans"])
    assert _pick("What were total loans in 2030?", none, "r1", "c1")[0] is None


def test_financial_years():
    t = _tb([("Staff costs", ["1,200", "1,150"])], ["2030/31", "2029/30"])
    assert _pick("What were staff costs in 2029/30?", t, "r1", "c2")[0]
    assert _pick("What were staff costs in 2029/30?", t, "r1", "c1")[0] is None          # shares a year, is another period
    ends = _tb([("Staff costs", ["1,200", "1,150"])], ["31 March 2031", "31 March 2030"])
    assert _pick("What were staff costs in 2029-30?", ends, "r1", "c2")[0]
    assert _pick("What were staff costs in 2029-30?", ends, "r1", "c1")[0] is None
    q = _tb([("Staff costs", ["1,200", "1,150"])], ["Q1 2031", "Q2 2031"])
    assert _pick("What were staff costs in Q2 2031?", q, "r1", "c2")[0]
    assert _pick("What were staff costs in Q2 2031?", q, "r1", "c1")[0] is None


def test_no_pick_or_an_unusable_cell_goes_to_rag():
    for row, col, table in (("", "", ""), ("r9", "c1", "T1"), ("r1", "c9", "T1"), ("r1", "c1", "T7"), ("x", "y", "T1")):
        assert _pick("What were staff costs in 2031?", YEARS, row, col, table=table)[0] is None
    t = _tb([("Staff costs", ["-", None, "n/a"])], ["2031", "2031 b", "2031 c"])
    assert all(_pick("What were staff costs in 2031?", t, "r1", c)[0] is None for c in ("c1", "c2", "c3"))
    bad = _tb([("Staff costs", ["5"])], ["2031"], quality="failed")
    assert F.candidate_tables(["t1"], bad) == []


def test_candidate_tables_come_from_rows_and_tables_in_rank_order():
    two = dict(YEARS, **_tb([("Income", ["9"])], ["2031"], key="t2"))
    tables = F.candidate_tables(["t2r0", "nope", "t1", "t1r1"], two)
    assert [t["key"] for t in tables] == ["t2", "t1"] and [len(t["rows"]) for t in tables] == [1, 2]


def test_the_prompt_shows_the_tables_as_data():
    p = F.pick_prompt([dict(_q("How much was paid in 2030?"), message="M1")], {"Q1": ["T1"]}, F.candidate_tables(["t1"], YEARS))
    assert p.startswith("TASK: pick_cell\n")
    d = F.A.parse_data_block(p)
    assert d["questions"][0]["tables"] == ["T1"] and d["tables"][0]["columns"] == {"c1": "2031", "c2": "2030"}
    assert d["tables"][0]["rows"][1] == {"row": "r2", "label": "Dividends paid", "values": {"c1": "(790)", "c2": "(810)"}}


def test_shown_value_keeps_the_printed_digits():
    def shown(raw, unit, column="2031", label="Staff costs"):
        t = _tb([(label, [raw])], [column], unit=unit)
        return F.shown_value(t["t1r0"], t["t1r0"]["meta"]["cells"][0])
    assert shown("461,551 $", "Thousands") == "$461,551 thousand"
    assert shown("$ 16,216,364", None) == "$16,216,364"
    assert shown("3.4", "£m") == "£3.4 million"
    assert shown("985.5", None) == "985.5"
    assert shown("5.2%", "£'000") == "5.2%"
    assert shown("12", "£'000", label="Number of depots") == "12"


# --- rows found by their own name ---------------------------------------------------------

def test_a_row_is_found_by_its_name_not_by_words_in_column_names():
    wide = _tb([("Opening balance", ["10", "20"]), ("Movement in the year", ["1", "2"])],
               ["Net tax due 2031", "Net tax due 2030"], key="w1")
    plain = _tb([("Tax due", ["5", "6"]), ("Net tax due", ["7", "8"]), ("Net tax due later", ["", ""])],
                ["2031", "2030"], key="t1")
    chunks = {**wide, **plain}
    names = F.row_names(chunks)
    got = [chunks[c]["meta"]["row_label"] for c in F.named_rows(["What was the net tax due in 2031?"], names)]
    assert got == ["Net tax due", "Tax due"]            # best name first; rows without a value are never offered
    assert F.named_rows(["Who signed the letter?"], names) == []
    assert F.named_rows(["What was the net tax due in 2031?"], names, limit=1) == [got_id(chunks, "Net tax due")]


RISKS = _tb([("Price risk", ["Ferry shares", "1.3", "11"]), ("Price risk", ["Harbour loan", "(0.2)", "16"]), ("Tide risk", ["Pier", "2.5", "7"])],
            ["Relates to", "Carrying amount", "Note to the Accounts"], key="r1", title="Risks")


def _named(chunks):
    return {c: {**r, "meta": {**r["meta"], "also_named": [r["meta"]["cells"][0]["raw"]]}} for c, r in chunks.items() if r["kind"] == "table_row"}


def test_the_number_of_a_note_is_no_second_amount():
    risks = _named(RISKS)
    assert F.lookup(_q("What is the carrying amount of the tide risk?"), risks)["cell"]["raw"] == "2.5"
    assert F.lookup(_q("Which note is the tide risk in?"), risks) is None           # the note itself is asked: not an amount


def test_a_row_is_found_by_the_second_column_where_the_first_repeats():
    risks = _named(RISKS)
    h = F.lookup(_q("What is the carrying amount of the ferry shares?"), risks)
    assert h["cell"]["raw"] == "1.3" and 'for "Price risk, Ferry shares"' in F.answer_obj(_q("x"), h, "C1")["answer"]
    assert F.lookup(_q("What is the carrying amount of the harbour loan price risk?"), risks)["cell"]["raw"] == "(0.2)"
    assert F.lookup(_q("What is the carrying amount of the price risk?"), risks) is None                        # two rows, two amounts
    assert [risks[c]["meta"]["also_named"] for c in F.named_rows(["the ferry shares"], F.row_names(risks), limit=1)] == [["Ferry shares"]]


def got_id(chunks, label):
    return next(c for c, r in chunks.items() if r["kind"] == "table_row" and r["meta"]["row_label"] == label)


def test_group_tables_are_marked_only_beside_others():
    own = _tb([("Net debt", ["90", "80"])], ["2031", "2030"], key="t1", title="Balance sheet")
    group = _tb([("Net debt", ["99", "88"])], ["2031", "2030"], key="t2", title="Group balance sheet")
    q = _q("What was the net debt in 2031?")
    tables = F.candidate_tables(["t1", "t2"], {**own, **group})
    p = F.pick_prompt([q], {"Q1": ["T1", "T2"]}, tables)
    assert [t["scope"] for t in F.A.parse_data_block(p)["tables"]] == ["not marked as group", "group"]
    alone = F.pick_prompt([q], {"Q1": ["T1"]}, tables[1:])
    assert "scope" not in F.A.parse_data_block(alone)["tables"][0]


def test_group_marking_needs_both_versions_and_a_name_not_a_sentence():
    def marked(*titles):
        ch = {}
        for i, t in enumerate(titles):
            ch.update(_tb([("Net debt", ["90"])], ["2031"], key=f"t{i}", title=t))
        return len(F.D.group_tables(ch))
    assert marked("Balance sheet", "Group balance sheet") == 1
    assert marked("Consolidated balance sheet", "Consolidated cash flow", "Segments") == 0       # only one version printed
    note = "The notes are an integral part of the consolidated financial statements."
    assert marked("Balance sheet", "Group balance sheet", note, "Staff by ethnic group", "Group and Company costs") == 1


FERRY = [("31 March 2031 Company", "(1,250)"), ("31 March 2031 Whole group", "(1,475)"), ("31 March 2030 Whole group", "(1,310)")]


@pytest.mark.parametrize("columns, values, disputed", [
    (["31 March 2031 Company", "Whole group", "Whole group"], ["(1,250)", "(1,475)", "(1,310)"], False),   # only the date is left out
    (["31 March 2031 Company", "Whole group", "Whole group"], ["(1,250)", "(1,415)", "(1,310)"], True),    # another number
    (["31 March 2031 Company", "Whole group", "Whole group"], ["(1,250)", "(1,310)", "(1,475)"], True),    # the number of another year
    (["31 March 2031 Company", "31 March 2030", "Whole group"], ["(1,250)", "(1,475)", "(1,310)"], True),  # another year's name
    (["Company", "Whole group"], ["(1,250)", "(1,475)"], True),                                            # a column is missing
    (["31 March 2031 Company", "column 2 header unknown", "x"], ["(1,250)", "(1,475)", "(1,310)"], True),  # no name
    (["31 March 2031 Company", "", "x"], ["(1,250)", "(1,475)", "(1,310)"], True),
    (["31 March 2031 Company", "Whole group", "31 March 2031 Whole group"], ["(1,250)", "(1,475)", "(1,310)"], True),  # its name stands elsewhere
    (["31 March 2031 group"], ["(1,475)"], False),                                                         # fits this column only
    (["31 March 2031 group"], ["(1,310)"], True),
])
def test_a_column_name_cut_short_in_the_other_reading_is_no_dispute(columns, values, disputed):
    _, row = _row("c1", "Total equity", FERRY, alt={"label": "Total equity", "columns": columns, "values": values})
    assert F._alternate_disagrees(row, row["meta"]["cells"][1]) is disputed


@pytest.mark.parametrize("values, cells, flags, disputed", [
    (["[no value read]"] * 2, ["2.59", "2.54"], ["every number checked against the print"], False),
    (["[no value read]"] * 2, ["2.59", "2.54"], [], True),                                            # not checked against the print
    (["[no value read]"] * 2, ["2.59", None], ["every number checked against the print"], True),      # it could stand in the wrong column
    (["[no value read]", "2.45"], ["2.59", "2.54"], ["every number checked against the print"], True)])
def test_a_reading_that_got_nothing_of_a_row_does_not_dispute_it(values, cells, flags, disputed):
    cols = ["31 March 2031", "31 March 2030"]
    _, row = _row("c1", "Average time", list(zip(cols, cells)), alt={"label": "Average time 2.59", "columns": cols, "values": values})
    row["quality_flags"] = flags
    assert F._alternate_disagrees(row, row["meta"]["cells"][0]) is disputed
