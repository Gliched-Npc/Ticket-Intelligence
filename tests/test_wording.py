"""Right digits in a wrong sentence, and right answers that were refused: made-up figures only."""
import pytest

from ticketgate import answer as A
from ticketgate import quality as Q
from ticketgate import verify as V
from ticketgate import wording as W
from tests.test_quality_checks import table
from tests.test_quality_facts import chunk as qchunk
from tests.test_verify_wave_a import _ans, _chunk, _claim, _pack, _table


def _shown(text, known):
    masked = V.mask_non_quantities(text)[0]
    at = W.worked_out(masked, lambda n: n["num_raw"].replace(",", "") in known)
    return [n["num_raw"] for n in V.numbers_in(masked) if n["value"] is not None and n["start"] in at]


@pytest.mark.parametrize("text, known, want", [
    ("£30m + £41m = £71m", ("30", "41"), ["71"]),
    ("a net £(42)m (£31m owed to us + £(23)m payables + £(50)m provisions)", ("31", "23", "50"), ["42"]),
    ("£(173)m (opening) + £36m (cash) - £34m (loss) = £(171)m", ("173", "36", "34"), ["171"]),
    ("£753m plus £1,505m equals £2.258bn", ("753", "1505"), ["2.258"]),
    ("£340m in 2031 compared to £180m in 2030 (an overall increase of £160m)", ("340", "180"), ["160"]),
    ("It shows £28.9bn and £30.2bn; exactly £28,873m and £30,169m. The differences of about £27m and £31m are rounding.",
     ("28.9", "30.2", "28873", "30169"), ["27", "31"]),
    ("It shows £28.9bn; exactly £28,873m. The difference of £29m is rounding.", ("28.9", "28873"), []),
    ("It shows £28.9bn; exactly £28,873m. Fees were £27m.", ("28.9", "28873"), []),
    ("£30m + £41m = £72m", ("30", "41"), []),                    # the sum is wrong
    ("£30m + £44m = £74m", ("30", "41"), []),                    # 44 is in no source
    ("£30m + £41bn = £71m", ("30", "41"), []),                   # two sizes
    ("£30m + 41 = £71m", ("30", "41"), []),                      # one size is not said
    ("£340m against £180m (an increase of £170m)", ("340", "180"), []),
    ("£30m. Later £41m = £71m", ("30", "41"), []),
])
def test_results_the_text_works_out(text, known, want):
    assert _shown(text, known) == want


@pytest.mark.parametrize("text, wrong, sure", [
    ("Income increased from £90m in 2030 to £70m in 2031.", True, True),
    ("Income fell from £70m to £90m.", True, True),
    ("The reserve increased by £2m from a previously reported negative £3m to a restated negative £5m.", True, False),
    ("The reserve increased from (3,000) to (5,000).", True, False),
    ("Income fell by £3m while the reserve rose from £5m to £2m.", True, True),
    ("Income increased from £70m in 2030 to £90m in 2031.", False, None),
    ("The deficit increased from (3,000) to (5,000).", False, None),
    ("The reserve fell from (3,000) to (5,000).", False, None),
    ("Income increased from £900k to £1.2m.", False, None),
    ("It increased from £70m to an amount not given. £50m was paid.", False, None),
    ("Income rose from a low base of £90m and £70m was spent.", False, None),
])
def test_direction(text, wrong, sure):
    got = W.wrong_direction(text)
    assert bool(got) is wrong and (not wrong or got[0][3] is sure)


def _year_rows():
    return [c for c in _table([("Harbour scheme", ["61", "55"]), ("Mill scheme", ["45", "45"])]) if c["kind"] == "table_row"]


@pytest.mark.parametrize("text, years", [
    ("The scheme stood at £61m in 2030-31.", [2031]),
    ("The scheme stood at £61m in both 2031-32 and 2030-31.", [2031]),
    ("It was £61m in 2031-32 compared to £61m in 2030-31.", [2031]),
    ("The scheme stood at £61m at 31 March 2032 and £55m at 31 March 2031.", []),
    ("It came to £116m in 2031-32 and £100m in 2030-31 (Harbour £61m for both years, Mill £45m for both years).", ["both years"]),
    ("The Harbour scheme: £61m (2030-31: £55m)", []),
    ("It held £61m in 2030-31, after £45m.", []),
    ("It held £61m, and £45m in 2030-31.", []),
    ("In 2030-31 it held £61m and £45m.", [2031]),
    ("The Mill scheme was £45m in 2030-31.", []),
    ("The opening amount for 2031-32 was £55m.", []),
    ("£61m and £55m were the amounts of 2031-32 and 2030-31.", []),          # which is which is not certain here
])
def test_year_of_an_amount(text, years):
    assert [x[1] for x in W.wrong_year(text, _year_rows(), set())] == years


def test_an_amount_that_also_stands_in_a_sentence_is_not_judged():
    assert W.wrong_year("It was £61m in 2030-31.", _year_rows(), {V.parse_operand("61")}) == []


def _verify(chunks, answer, *claims, status="answered", contradictions=None):
    if contradictions:
        chunks[0]["meta"]["contradictions"] = contradictions
    pack, prompt = _pack(chunks)
    ids = list(dict.fromkeys(c["citation"] for c in claims))
    obj = {"answers": [_ans(answer=answer, status=status, citations=ids, asks=[
        {"ask_id": "A1", "status": "supported", "claims": list(claims)}])]}
    return V.verify_answers(obj, pack, prompt, reduced=set(), fallback=False)[0]


def _one(cols, period, values=("61", "55")):
    chunks = _table([("Harbour scheme", list(values))], cols=cols)
    c = _claim("C2", f"Harbour scheme", "The Harbour scheme was £61m.", "61", "Harbour scheme", cols[0], period)
    a = _verify(chunks, "The Harbour scheme was £61m.", c)
    return a["asks"][0]["claims"][0]["verified"]


def test_a_financial_year_fits_the_month_it_ends_in():
    assert _one(("Exposure £m March 2032", "Exposure £m March 2031"), "2031-32")
    assert _one(("31 March 2032", "31 March 2031"), "2031-32")
    assert not _one(("31 March 2032", "31 March 2031"), "2030-31")
    assert not _one(("31 December 2032", "31 December 2031"), "2031-32")      # December 2032 is in 2032-33
    assert not _one(("30 June 2032", "31 March 2032"), "2031-32")             # two dates of that year: not certain


def test_names_with_a_number_need_no_quote_but_have_to_be_in_the_report():
    src = _chunk("a", "Assets held at Level 3 and Article 142 duties. The pier is worth £80m.")
    ok = _verify([src], "The pier, at Level 3, is worth £80m.",
                 _claim("C1", "The pier is worth £80m", "The pier, held at Level 3, is worth £80m.", "80"))
    assert ok["status"] == "answered"
    bad = _verify([_chunk("a", "The pier is worth £80m.")], "The pier is worth £80m.",
                  _claim("C1", "The pier is worth £80m", "The pier, held at Level 3, is worth £80m.", "80"))
    assert bad["status"] != "answered"


def test_a_number_right_after_an_ellipsis_is_read():
    assert [n["num_raw"] for n in V.numbers_in("(3,730)...142 / Duties ... 7.5 and v1.2.3")][:3] == ["3,730", "142", "7.5"]
    assert V.numbers_in("end.5") == []


def test_a_sentence_kept_as_a_row_name_is_read_as_text():
    sent = "The outstanding loan of the company came to £655bn at 31 March 2032"
    chunks = _table([(sent, [""]), ("Loan", ["70"])], cols=("column 1 header unknown",), unit="£ bn")
    good = _claim("C2", sent, "The loan was £655bn.", "£655bn", sent)
    assert _verify(chunks, "The loan was £655bn.", good)["status"] == "answered"
    # a short row name and its cell still need the column
    cell = _claim("C3", "Loan", "The loan was £70bn.", "70", "Loan")
    assert _verify(chunks, "The loan was £70bn.", cell)["status"] != "answered"


def test_a_currency_written_as_a_web_code_is_read_as_money():
    a = _verify([_chunk("a", "The pier is worth £80m.")], "The pier is worth &pound;80m.",
                _claim("C1", "The pier is worth £80m", "The pier is worth £80m.", "80"))
    assert a["answer"].startswith("The pier is worth £80m.") and a["status"] == "answered"


def test_the_sum_our_own_note_gives_is_no_unknown_number():
    chunks = [_chunk("a", "The pier is worth £80m.")]
    note = ["'Provisions' is printed as (10,544), but the rows above it add up to (10,554)"]
    claim = _claim("C1", "The pier is worth £80m", "The pier is worth £80m.", "80")
    text = "The pier is worth £80m. Provisions are printed as (10,544), but the rows add up to (10,554)."
    assert _verify(chunks, text, claim, contradictions=note)["numbers_unsupported"] == []
    assert _verify([_chunk("a", "The pier is worth £80m.")], text, claim)["numbers_unsupported"]


def test_wrong_words_are_said_first_and_lower_the_status():
    chunks = _table([("Income", ["70", "90"])])
    c = _claim("C2", "Income", "Income was £70m in 2031-32.", "70", "Income", "2031-32", "2031-32")
    a = _verify(chunks, "Income increased from £90m in 2030-31 to £70m in 2031-32.", c)
    assert a["status"] == "partly" and a["answer"].startswith("Careful with the wording below")
    a = _verify(chunks, "Income was £70m in 2030-31.", c)
    assert a["status"] == "partly" and "prints it for 2032" in a["answer"]
    a = _verify(chunks, "Income decreased from £90m in 2030-31 to £70m in 2031-32.", c)
    assert a["status"] == "answered" and "Careful" not in a["answer"]


# --- a unit from the same rows elsewhere ---------------------------------------------------------

_COLS = ("Before", "Restated")


def _units(bare, other, unit="£m"):
    a, b = table(bare, cols=_COLS, unit=None, page=9), table(other, cols=_COLS, unit=unit, page=4)
    got = Q.units_from_same_rows({c["chunk_id"]: c for c in a + b})
    return got[a[0]["chunk_id"]]["meta"]


_ROWS = [("Shares", ["1,600", "1,400"]), ("Reserve", ["(300)", "(500)"])]


def test_a_unit_comes_from_the_same_rows_of_another_table():
    m = _units(_ROWS, [("Shares", ["1,400", "9"]), ("Reserve", ["(500)", "8"])])
    assert m["unit_raw"] == "£m" and m["unit_page"] == 4


@pytest.mark.parametrize("other", [
    [("Shares", ["1,400", "9"])],                                        # one row can be chance
    [("Shares", ["1,401", "9"]), ("Reserve", ["(500)", "8"])],
    [("Ships", ["1,400", "9"]), ("Reserve", ["(500)", "8"])],
])
def test_no_unit_without_two_equal_rows(other):
    assert not _units(_ROWS, other)["unit_raw"]


def test_no_unit_when_two_tables_differ_about_it():
    tabs = [table(_ROWS, cols=_COLS, unit=u, page=p) for u, p in ((None, 9), ("£m", 4), ("£000", 5))]
    got = Q.units_from_same_rows({c["chunk_id"]: c for t in tabs for c in t})
    assert not got[tabs[0][0]["chunk_id"]]["meta"]["unit_raw"]


def test_the_model_is_told_where_the_unit_is_from():
    c = _table([("Shares", ["1,600", "1,400"])])[1]
    c["meta"]["unit_page"] = 4
    assert "page 4" in A.chunk_label_text(c)["unit_note"]


# --- the report's own slips ----------------------------------------------------------------------

_RES = ("Previously reported", "Adjustment", "Restated")


def test_an_adjustment_that_does_not_lead_to_the_restated_amount():
    out = Q.restated_issues(table([("Reserve", ["(300)", "200", "(500)"]), ("Shares", ["1,600", "(200)", "1,400"])], cols=_RES))
    assert len(out) == 1 and "'Reserve'" in out[0]["summary"] and "add up to (100)" in out[0]["summary"] and "opposite sign" in out[0]["summary"]
    assert "confirmed" in out[0]["details"]
    alone = Q.restated_issues(table([("Reserve", ["(300)", "200", "(500)"])], cols=_RES))
    assert len(alone) == 1 and "confirmed" not in alone[0]["details"]
    assert Q.restated_issues(table([("Reserve", ["(300)", "(200)", "(500)"])], cols=_RES)) == []
    assert Q.restated_issues(table([("Reserve", ["(300)", "200", "(500)"])], cols=("2031", "Adjustment", "Restated"))) == []


@pytest.mark.parametrize("text, n", [
    ("The fall of £40.3bn was made up of £23.0bn of cash and £17.2m of losses.", 1),
    ("The fall of £40.3bn was made up of £23.0bn of cash and £17.2bn of losses.", 0),
    ("The fall of £40.3bn was made up of £23.0bn of cash and £19.9m of losses.", 0),
    ("Losses were £34.8bn (£40.3bn the year before): £19.3bn (£23.0bn) of interest and £15.5bn (£17.2m) of prices.", 1),
    ("Losses were £34.8bn: £19.3bn of interest and £15.5bn of prices, after £1.2m of fees.", 0),
    ("It paid £5bn, £3bn and £2m.", 0),
])
def test_a_part_printed_in_another_size(text, n):
    assert len(Q.size_issues([qchunk("paragraph", text)])) == n


def test_a_size_slip_can_be_read_again_like_any_other():
    c = qchunk("paragraph", "The fall of £40.3bn was made up of £23.0bn of cash and £17.2m of losses.")
    c.update(bbox=[0, 0, 9, 9], page_physical=3)
    found = Q.size_issues([c])
    done = Q.run_reread(found, [("text", lambda jobs: {j["key"]: {"text": j["raw"], "exact": True} for j in jobs})])
    assert found[0]["class"] == "source_inconsistency" and done["n_jobs"] == 3
    assert all("line" not in e["location"] or isinstance(e["location"]["line"], str) for e in found[0]["evidence"])


# --- right answers our own checks refused ----------------------------------------------------------
def test_a_quote_that_joins_two_sentences():
    src = "The pier is a net asset of £246m.\nIn addition the quay\ncost £118m. It is old."
    assert V.quote_in("The pier is a net asset of £246m.…In addition the quay…cost £118m.", src)
    assert V.quote_in("net asset of £246m....It is old", src)
    assert not V.quote_in("net asset of £246m.…It is new", src)


def _two_years(value, text, row="Harbour scheme", quote="Harbour scheme: 61 | 55"):
    chunks = _table([("Harbour scheme", ["61", "55"]), ("Mill scheme", ["45", "44"])])
    c = _claim("C1", quote, text, value, row, "2031-32 | 2030-31", "2031-32")
    return _verify(chunks, text, c)["asks"][0]["claims"][0]["verified"]


def test_one_claim_may_give_the_values_of_both_years():
    text = "The Harbour scheme was £61m in 2031-32 and £55m in 2030-31."
    assert _two_years("61 | 55", text) and _two_years("61…55", text)
    assert not _two_years("61 | 54", text)                                            # not printed
    assert not _two_years("61 | 55", text, row="Mill scheme", quote="61 | 55")        # another row
    assert not _two_years("61 | 55", "The Harbour scheme was £55m in 2031-32 and £61m in 2030-31.")      # years swapped


def test_another_column_of_the_row_by_its_name():
    chunks = _table([("Reserve", ["(3,728)", "2,162", "(5,890)"])], cols=("Previously reported", "Adjustment", "Restated"))

    def ok(text):
        return _verify(chunks, text, _claim("C2", "(5,890)", text, "(5,890)", "Reserve", "Restated"))["asks"][0]["claims"][0]["verified"]
    assert ok("The row shows previously reported (3,728), adjustment 2,162 and restated (5,890).")
    assert not ok("The row shows adjustment (3,728), previously reported 2,162 and restated (5,890).")


def test_a_quote_of_our_own_note_counts_as_our_finding():
    def claims(notes):
        chunks = _table([("Provisions", ["(10,544)", "(9,530)"])])
        chunks[0]["meta"]["quality_issues"] = notes
        q = "'Provisions' is printed as (10,544), but the rows above it add up to (10,554)"
        a = _verify(chunks, "Provisions are printed as (10,544).", _claim("C1", q, q, "(10,544)…(10,554)", value_type="text"))
        return a["asks"][0]["claims"][0]
    got = claims(["'Provisions' is printed as (10,544), but the rows above it add up to (10,554)"])
    assert got["verified"] and "our own check" in got["notes"][0]
    assert not claims([])["verified"]


def test_the_sign_of_a_result():
    def differs(answer, operation, *ops, unit="£m", result=""):
        chunks = [_chunk("a", "Payables (623). Cost 403 and 220. Income 90 and 70.")]
        pack, prompt = _pack(chunks)
        calc = {"description": "c", "operation": operation, "result": result, "operands": [
            {"role": r, "value": v, "chunk": "C1", "unit": unit} for r, v in ops]}
        got = V.verify_answers({"answers": [_ans(answer=answer, citations=["C1"], calculations=[calc])]}, pack, prompt, reduced=set(), fallback=False)[0]
        return got["calculations"][0]["sign_differs"]
    add = ("sum", ("addend", "403"), ("addend", "220"))
    assert not differs("Payables are £(623)m.", *add)                      # the source prints it in brackets
    assert differs("Together they are £-623m.", "sum", ("addend", "403"), ("addend", "220")) is False
    fall = ("difference", ("a", "70"), ("b", "90"))
    assert differs("The movement is £20m.", *fall)
    assert not differs("The balance is £90m − £20m.", "sum", ("addend", "70"), ("addend", "90"))


@pytest.mark.parametrize("text", [
    "Article 61 of the treaty was £45m in 2030-31.",
    "Articles 45, 61 and 147 were added in 2030-31.",
    "The Harbour scheme, expiring March 2033, is £61m.",
])
def test_a_number_that_is_a_name_or_a_later_date_is_no_year_slip(text):
    assert W.wrong_year(text, _year_rows(), set()) == []


def test_whose_figure_is_not_asked_of_a_table_about_more_than_one_body():
    from ticketgate import told as T

    def owners(rows, cont=None):
        chunks = _table(rows, heading_chain=["Statements", "ABC guarantees"])
        for c in chunks:
            c["meta"]["continuation_of"] = cont
        chunks.append(_chunk("s", "Short names\nABC = Alpha Bridge Company"))
        ch = {c["chunk_id"]: c for c in chunks}
        ask = {"quote": "the guarantees", "claims": [{"verified": True, "claim": _claim("r0", "", "", "61")}]}
        return T.unnamed_owner([ask], "Guarantees were £61m.", "The group's guarantees?", lambda c: ch[c], ch)
    assert owners([("Harbour", ["61", "55"])])
    assert owners([("Harbour", ["61", "55"]), ("Total for ABC", ["45", "45"])]) == []
    assert owners([("Harbour", ["61", "55"])], cont="t0") == []


@pytest.mark.parametrize("question, whole", [
    ("Explain the composition of its net pension assets and the underlying assets.", False),
    ("What are the parts of the assets?", True), ("Explain the Group's assets.", True), ("List total assets.", True),
])
def test_a_short_total_is_meant_only_without_another_word_before_it(question, whole):
    from ticketgate import completeness as CP
    assert CP._means_the_whole("assets", question) is whole


# --- a model that gives up over the extra page text -------------------------------------------------
@pytest.mark.parametrize("gives_up_over_extra, calls, used", [(True, 2, True), (False, 1, None)])
def test_no_answer_with_the_text_beside_tables_is_asked_again_without_it(monkeypatch, gives_up_over_extra, calls, used):
    from tests import test_asked as TA
    from ticketgate import answering
    extra = _chunk("00000000-0000-4000-8000-000000000001", "The pier text beside the table.")
    monkeypatch.setattr(answering, "text_beside", lambda ids, k, chunks: chunks.setdefault(extra["chunk_id"], extra) and [extra["chunk_id"]])
    seen = []

    def respond(purpose, system, prompt, schema):
        import json
        data = A.parse_data_block(prompt)
        has_extra = any("pier text" in json.dumps(e) for e in data["evidence"])
        seen.append(has_extra)
        e = next(e for e in data["evidence"] if "dry dock" in json.dumps(e))
        said = "Vessels in dry dock: 14."
        claims = [_claim(e["id"], "Vessels in dry dock: 14", said, "14")]
        a = _ans(answer=said, citations=[e["id"]], asks=[{"ask_id": k["ask_id"], "status": "supported", "claims": claims} for k in data["questions"][0]["asks"]])
        if has_extra and gives_up_over_extra:
            a = _ans(status="abstain", answer="", missing_evidence=["the scope"])
        return json.dumps({"answers": [dict(a, qid=data["questions"][0]["qid"])]})
    monkeypatch.setattr(A, "fake_responder", respond)
    parts = ["How many vessels were in dry dock", "State the vessels in dry dock"]
    text = "; ".join(parts) + "?"
    res, _ = TA._run([text], [TA._reply(TA._q("Q1", "M1", text, parts))])
    r = res["retrieval"]["Q1"]
    assert seen == [True, False][:calls] and res["answers"][0]["status"] == "answered"
    assert (r["second_look"]["used"] if "second_look" in r else None) is used


def test_the_words_of_the_task_are_not_what_the_text_must_say():
    from ticketgate import told as T

    def ask(n, quote, text):
        return {"ask_id": n, "quote": quote, "ask": quote, "kind": "deliverable", "status": "supported",
                "claims": [{"claim": {"text": text, "value": "", "citation": "C1"}, "verified": True}]}
    asks = [ask("A1", "Compare the pier assets", "Pier assets are £5m."), ask("A2", "Explain the rounding difference.", "Chart graphics simplify minor ledger entries.")]
    assert T.left_out(asks, "Pier assets are £5m. The differences arise because one is rounded.", "") == []
    assert T.left_out(asks, "Pier assets are £5m.", "") == ["A2"]
