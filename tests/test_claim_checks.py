"""What the claim check judges: foreign marks for a currency, headers given as values, claims with several
numbers, different rows compared as one measure, facts given as "no answer". Made-up data (a hospital, a shipping
firm). Every rule that accepts more has claims of the same shape that must still be refused."""

from __future__ import annotations

import pytest

from test_answering import _ans, _asks, _calc, _chunk, _claim, _op, _pack, _verify
from ticketgate import answering
from ticketgate import verify as V


def _table(rows, columns, unit, title, tid="T1", page=1):
    """One table as stored: the table's chunk, then a chunk per row."""
    meta = {"table_key": tid, "unit_raw": unit, "title": title}
    out = [_chunk(tid, f"{title}\nUnit: {unit}\n" + "\n".join(f"{r}: " + " | ".join(v) for r, v in rows), kind="table",
                  meta=dict(meta), page=page)]
    for i, (label, values) in enumerate(rows):
        cells = [{"column": c, "raw": v} for c, v in zip(columns, values)]
        out.append(_chunk(f"{tid}r{i}", f"Table row: {label}\nUnit: {unit}\n" + "\n".join(f"{c}: {v}" for c, v in zip(columns, values)),
                          kind="table_row", page=page, meta=dict(meta, table_chunk_id=tid, row_index=i, row_label=label, cells=cells)))
    return out


WARD = _table([("Nursing staff", ["1,250", "1,310", "1,400"]), ("Medicines", ["320", "300", "350"]),
               ("Empty beds", ["41", "38", "40"])],
              ["Actual 2030-31", "Actual 2031-32", "Plan 2032-33"], "£m", "Hospital costs")
FLEET = _table([("Current loans", ["(400)", "(350)"]), ("Non-current loans", ["(90)", "(80)"]), ("Total ships", ["900", "870"]),
                ("Ships less loans", ["410", "440"])],
               ["2031 Fleet", "2030 Fleet (Restated)"], "$m", "Shipping balance")


def _run(chunks, claim, answer=None, quote=None, calcs=(), status="supported", more=(), citations=("C1",)):
    questions = [{"qid": "Q1", "message": "M1", "position": 1, "quote": quote or "What is it?",
                  "asks": [{"ask_id": "A1", "ask": quote or "State it", "quote": quote or "What is it?"}]}]
    pack, prompt = _pack(chunks, questions=questions)
    (a,) = _verify(pack, prompt, _ans(answer=answer or claim["text"], citations=list(citations),
                                      asks=_asks(claim, *more, status=status), calculations=list(calcs)))
    return a, a["asks"][0]["claims"][0]


def _nurses(text, value="1,310", column="Actual 2031-32"):
    return _claim("C1", "1,310", text, value, "Nursing staff", column)


# --- 1. a mark or a word where the currency belongs ------------------------------------

@pytest.mark.parametrize("said", ["#1,310m", "?1,310m", "\ufffd1,310m", "\u00bf1,310 million", "\u20a91,310m", "1,310#m", "#1,310",
                                  "AUD 1,310m", "1,310m SEK", "#(1,310)m"])
def test_a_foreign_mark_is_not_the_sources_currency(said):
    a, r = _run(WARD, _nurses("Nursing staff cost 1,310."), f"Nursing staff cost {said} in 2031-32.")
    assert r["verified"] and a["status"] == "partly", a["flags"]
    assert any(f.startswith(V.WRONG_CURRENCY) for f in a["flags"]), a["flags"]
    assert any(V.WRONG_CURRENCY in p for p in answering._actionable_verify_problems(a))      # the repair call is told
    a, r = _run(WARD, _nurses(f"Nursing staff cost {said}."))
    assert not r["verified"]


@pytest.mark.parametrize("text", [
    "Nursing staff cost £1,310m.", "It was ~£1,310m, c. £1,310m.", "It was £1,310m* (see note 3).", "It was £1,310m [1].",
    "Was it £1,310m? Yes.", "Item #5 and No. 5: £1,310m.", "It was **£1,310m**.", "It was -£1,310m or £(1,310)m.",
    "It was \"£1,310m\".", "Why so high? 1,310 is in £m."])
def test_ordinary_marks_are_not_foreign(text):
    a, _ = _run(WARD, _nurses("Nursing staff cost £1,310m."), text)
    assert not any(V.WRONG_CURRENCY in f for f in a["flags"]), a["flags"]


def test_an_item_number_is_not_an_amount():
    rows = _table([("Tugs", ["5"])], ["2031"], "£m", "Fleet costs")
    a, _ = _run(rows, _claim("C1", "5", "Tugs cost £5m.", "5", "Tugs", "2031"), "Tugs (item #5) cost £5m.")
    assert a["status"] == "answered", a["flags"]


def test_a_mark_or_code_the_source_itself_prints_is_followed():
    p = _chunk("p", "The harbour paid SEK 1,310m for cranes.")
    assert _run([p], _claim("C1", p["text"], "It paid SEK 1,310m.", "1,310"))[0]["status"] == "answered"
    a, r = _run([p], _claim("C1", p["text"], "It paid £1,310m.", "1,310"))
    assert not r["verified"]


def test_a_measure_is_not_money():
    a, r = _run(WARD, _nurses("Nursing staff cost 1,310 tonnes."))
    assert not r["verified"]
    power = _table([("Power bought (MWh)", ["1,310"])], ["2031"], "£m", "Hospital costs")
    for text, ok in (("The hospital bought 1,310 MWh.", True), ("It bought $1,310 of power.", False)):
        a, r = _run(power, _claim("C1", "1,310", text, "1,310", "Power bought (MWh)", "2031"))
        assert r["verified"] is ok, r["problems"]


@pytest.mark.parametrize("answer, note", [("It was 1,310 million.", True), ("It was 1,310m.", True), ("It was £1,310 million.", False),
                                          ("In pounds, it was 1,310 million.", False)])
def test_a_sized_amount_without_its_currency_gets_a_note(answer, note):
    a, _ = _run(WARD, _nurses("It was 1,310."), answer)
    assert a["status"] == "answered" and ("Currency in the source" in a["answer"]) is note, a["answer"]


def test_a_chart_value_takes_the_currency_of_its_caption():
    ch = _chunk("c", "Caption: Port income (£bn)\nCranes 9.6 Tugs 2.1", kind="chart", meta={"chart": {"caption": "Port income (£bn)"}})
    claim = _claim("C1", "Cranes 9.6", "Cranes brought in 9.6bn.", "Cranes 9.6", value_type="text")
    assert "9.6bn is in GBP" in _run([ch], claim)[0]["answer"]
    ch["meta"]["chart"]["caption"] = "Ports by size (thousands)"
    assert "GBP" not in _run([ch], claim)[0]["answer"]


def test_a_bare_number_of_a_table_in_plain_pounds_gets_a_note():
    rows = _table([("Tug hire", ["1,310"])], ["2031"], "£", "Port fees")
    claim = _claim("C1", "1,310", "Tug hire was 1,310.", "1,310", "Tug hire", "2031")
    rows[0]["meta"]["unit_raw"] = rows[1]["meta"]["unit_raw"] = "GBP"
    a, _ = _run(rows, claim)
    assert a["status"] == "answered" and "1,310 is in GBP" in a["answer"], a["answer"]


# --- 2. the header, row, period or unit of the cell as the value ------------------------

@pytest.mark.parametrize("value, text, ok", [
    ("Actual 2031-32", "The figure is an actual amount.", True),
    ("Actual", "It is an actual figure, not a plan.", True),
    ("Nursing staff", "The row is nursing staff.", True),
    ("2031-32", "The figure is for 2031-32.", True),
    ("£m", "The unit is £m.", True),
    # the same shape, wrong
    ("Plan 2032-33", "The figure is a plan.", False),                 # another column's header
    ("Medicines", "The row is medicines.", False),                    # another row's name
    ("Actual 2031-32", "The figure is a plan.", False),               # the value is right, the statement is not
    ("Actual 2031-32", "The figure is a planned amount for 2031-32.", False),
    ("Actual 2031-32", "The figure is not an actual amount.", False),
    ("Actual 2031-32", "The actual figure for 2030-31.", False),      # another year
    ("2030-31", "The figure is for 2030-31.", False),
    ("£bn", "The unit is £bn.", False),
    ("£m", "The unit is £bn.", False),
    ("$m", "The unit is $m.", False),
    ("32", "The figure is 32.", False)])                              # digits of the header are no amount
def test_a_value_that_is_the_cells_own_header(value, text, ok):
    claim = _claim("C1", "Actual 2031-32" if "20" in value else "Nursing staff", text, value, "Nursing staff",
                   "Actual 2031-32", value_type="text")
    _, r = _run(WARD, claim, "Nursing staff cost £1,310m.")
    assert r["verified"] is ok, r


def test_a_header_does_not_carry_a_wrong_number():
    claim = _claim("C1", "Actual 2031-32", "The actual figure is £1,400m.", "Actual 2031-32", "Nursing staff", "Actual 2031-32",
                   value_type="text")
    assert not _run(WARD, claim)[1]["verified"]


# --- 3. several numbers in one claim ----------------------------------------------------

TWO_YEARS = [
    ("Nursing staff was £1,250m in 2030-31 and £1,310m in 2031-32.", True),
    ("Nursing staff: for 2030-31 £1,250m and for 2031-32 £1,310m.", True),
    ("In 2030-31 nursing staff was £1,250m and medicines £320m.", True),
    # the same shape, wrong
    ("Nursing staff was £1,310m in 2030-31 and £1,250m in 2031-32.", False),        # years swapped
    ("Nursing staff: for 2030-31 £1,310m and for 2031-32 £1,250m.", False),
    ("In 2030-31 nursing staff was £320m and medicines £1,250m.", False),            # rows swapped
    ("In 2030-31 nursing staff was £1,250m and medicines £300m.", False),            # another year's cell
    ("In 2030-31 nursing staff was £1,250m and cleaning £320m.", False),             # a row that is not there
    ("In 2030-31 nursing staff was £1,250m and medicines $320m.", False),
    ("In 2030-31 nursing staff was £1,250m and medicines £320bn.", False),
    ("In 2030-31 nursing staff was £1,250m and medicines £320m before discounts.", False),
    ("In 2030-31 £1,250m nursing staff and £320m medicines.", False)]                 # which number is whose is open


@pytest.mark.parametrize("text, ok", TWO_YEARS)
def test_each_number_is_the_cell_its_words_name(text, ok):
    _, r = _run(WARD, _claim("C1", "1,250", text, "1,250", "Nursing staff", "Actual 2030-31"))
    assert r["verified"] is ok, (r["problems"], r["notes"])


SHIPS = [_op("item", "900"), _op("item", "(400)"), _op("item", "(90)")]


def _sum(text, operands=SHIPS, result="410", op="sum"):
    claim = _claim("C1", "900", text, "900", "Total ships", "2031 Fleet")
    return _run(FLEET, claim, "Ships less loans are $410m.", "Reconcile the net figure",
                [_calc(op, *operands, result=result)])


@pytest.mark.parametrize("text, ok", [
    ("Total ships of $900m plus current loans of $(400)m and non-current loans of $(90)m equals $410m.", True),
    # the same shape, wrong
    ("Total ships of $900m plus current loans of $(90)m and non-current loans of $(400)m equals $410m.", False),
    ("Total ships of $900m plus current loans of $(400)m equals $410m.", False),                     # an item left out
    ("Total ships of $900m plus current loans of $(400)m and non-current loans of $(90)m equals $(410)m.", False),
    ("Total ships of $900m plus current loans of $(400)m and non-current loans of $(90)m equals £410m.", False),
    ("Total ships of $900m plus current loans of $(400)m and non-current loans of $(90)m equals $410bn.", False),
    ("Total ships of $900m plus current loans of $(400)m and non-current loans of $(80)m equals $410m.", False),
    ("Total ships of $900m minus current loans of $(400)m and non-current loans of $(90)m equals $410m.", False)])
def test_a_reconciliation_is_one_calculation_python_did(text, ok):
    a, r = _sum(text)
    assert r["verified"] is ok, (r["problems"], r["notes"])
    assert a["asks"][0]["status"] == ("supported" if ok else "not_supported") and (a["status"] == "answered") is ok


def test_a_reconciliation_needs_its_calculation():
    text = "Total ships of $900m plus current loans of $(400)m and non-current loans of $(90)m equals $410m."
    assert not _sum(text, result="420")[1]["verified"]                                                # the model's sum is wrong
    assert not _sum(text, [_op("item", "900"), _op("item", "(400)"), _op("item", "(80)")], "420")[1]["verified"]
    claim = _claim("C1", "900", text, "900", "Total ships", "2031 Fleet")
    assert not _run(FLEET, claim, quote="Reconcile the net figure")[1]["verified"]                    # no calculation given


def test_a_difference_keeps_its_order():
    ops = [_op("a", "1,310"), _op("b", "300")]
    for text, ok in (("Nursing staff of £1,310m less medicines of £300m equals £1,010m.", True),
                     ("Medicines of £300m less nursing staff of £1,310m equals £1,010m.", False),
                     ("Nursing staff of £1,310m plus medicines of £300m equals £1,010m.", False)):
        _, r = _run(WARD, _nurses(text), "It is £1,010m.", "Calculate the difference", [_calc("difference", *ops, result="1,010")])
        assert r["verified"] is ok, (text, r["problems"])


def test_two_rows_of_one_name_prove_nothing():
    rows = _table([("Nursing staff", ["1,310"]), ("Other", ["20"]), ("Other", ["30"])], ["2031"], "£m", "Hospital costs")
    claim = _claim("C1", "1,310", "In 2031 nursing staff was £1,310m and other £20m.", "1,310", "Nursing staff", "2031")
    assert not _run(rows, claim)[1]["verified"]


# --- a conflict needs one measure ---------------------------------------------------------

@pytest.mark.parametrize("label, partly", [("Ship repair costs", True), ("Repair costs", False), ("Expected ship repair costs in port", False)])
@pytest.mark.parametrize("cite", ["C1", "C2"])
def test_only_rows_of_one_name_are_a_confirmed_conflict(label, partly, cite):
    chunks = _table([("Ship repair costs", ["583"])], ["31 March 2031"], "£m", "Repairs") \
        + _table([(label, ["228"])], ["31 March 2031"], "£m", "Repairs", "T2")
    a, r = _run(chunks, _claim(cite, "583", "Ship repair costs were £583m.", "583", "Ship repair costs", "31 March 2031"),
                citations=(cite,))
    assert r["verified"] and (a["status"] == "partly") is partly, a["flags"]


# --- 4. facts given as "no answer" ---------------------------------------------------------

PORT = _chunk("p", "December: the harbour master Ada Quill opened the northern container terminal.", kind="chart")


def _none(answer, asks=None):
    pack, prompt = _pack([PORT])
    (a,) = _verify(pack, prompt, _ans(status="abstain", answer=answer, citations=["C1"],
                                      asks=asks or [{"ask_id": "A1", "status": "not_supported", "claims": []}]))
    return a


def test_facts_without_a_claim_go_to_the_repair_and_are_not_shown():
    a = _none("In December harbour master Ada Quill opened the northern container terminal.")
    assert a["status"] == "abstain" and a["answer"] == "" and "Ada Quill" in a["model_answer_withheld"]
    assert any(V.PROBLEM_FACTS_NO_CLAIM in p for p in answering._actionable_verify_problems(a))
    assert [c["category"] for c in a["repair_candidates"]] == ["missing_claim"]


@pytest.mark.parametrize("answer", [
    "The documents do not say who opened the northern container terminal.", "This cannot be read from the harbour chart.",
    "The evidence for the harbour terminal is missing.", V.A.OUT_OF_SCOPE_ANSWER, ""])
def test_a_reason_for_no_answer_stays_as_it_is(answer):
    a = _none(answer)
    assert a["status"] == "abstain" and a["answer"] == answer and answering._actionable_verify_problems(a) == []


def test_a_part_of_the_header_that_is_another_columns_whole_header():
    rows = _table([("Total beds", ["41", "9"])], ["Beds in use", "Beds"], None, "Hospital beds")
    for column, ok in (("Beds in use", False), ("Beds", True)):
        claim = _claim("C1", "Beds", "The figure is for beds.", "Beds", "Total beds", column, value_type="text")
        assert _run(rows, claim)[1]["verified"] is ok


# --- a calculation claim that names the columns of its amounts, and no number --------------------------------

def _change(header, text="The change was calculated with the first year as the base.", ops=(("old", "1,250"), ("new", "1,310")),
            result="4.8", value="", row="Nursing staff", more=()):
    claim = _claim("C1", "Nursing staff", text, value, row, header, value_type="number" if value else "none")
    calcs = [_calc("percentage_change", *(_op(r, v, "C1") for r, v in ops), result=result), *more]
    return _run(WARD, claim, "Nursing staff rose by 4.8%, from £1,250m to £1,310m.", "Calculate the percentage change", calcs)


@pytest.mark.parametrize("header", ["Actual 2030-31 / Actual 2031-32", "Actual 2031-32 and Actual 2030-31",
                                    "Actual 2030-31 to Actual 2031-32", "Actual 2030-31; Actual 2031-32"])
def test_a_calculation_may_name_all_its_columns_in_one_field(header):
    a, r = _change(header)
    assert r["verified"] and a["status"] == "answered", a["flags"]


@pytest.mark.parametrize("change", [
    dict(header="Actual 2030-31 / Plan 2032-33"),                       # a column no amount comes from
    dict(header="Actual 2030-31 / Actual 2031-32 / Plan 2032-33"),
    dict(header="Actual 2030-31 / Actual 2029-30"),                     # a column the table does not have
    dict(header="Actual 2030-31 / Actual 2031-32 (audited)"),
    dict(header="Actual"),
    dict(header="Actual 2030-31 / Actual 2031-32", row="Medicines"),    # the amounts stand in another row
    dict(header="Actual 2030-31 / Actual 2031-32", result="9.9"),       # the calculation is wrong
    dict(header="Actual 2030-31 / Actual 2031-32", text="It rose by 9.9%."),
    dict(header="Actual 2030-31 / Actual 2031-32", value="9.9%"),
    dict(header="Actual 2030-31 / Actual 2031-32", more=[_calc("difference", _op("a", "1,310", "C1"), _op("b", "1,250", "C1"), result="70")]),
])
def test_named_columns_must_be_those_of_the_calculation(change):
    a, r = _change(**change)
    assert not r["verified"] and a["status"] != "answered", a["flags"]


def test_named_columns_prove_nothing_without_a_calculation_or_outside_one():
    claim = _claim("C1", "Nursing staff", "Both years were compared.", "", "Nursing staff", "Actual 2030-31 / Actual 2031-32", value_type="none")
    assert not _run(WARD, claim, "They were compared.", "Calculate the percentage change")[1]["verified"]
    ok = [_calc("percentage_change", _op("old", "1,250", "C1"), _op("new", "1,310", "C1"), result="4.8")]
    assert not _run(WARD, claim, "They were compared.", "Name the ward", ok)[1]["verified"]


def test_a_result_accepted_by_its_calculation_with_two_columns_does_not_crash():
    a, r = _change("Actual 2030-31 / Actual 2031-32", text="It rose by 4.8%.", value="4.8%")
    assert r["verified"] and a["status"] == "answered", a["flags"]
