"""Wave A tests for Stage 5 Verification (ticketgate.verify) and Pack (ticketgate.pack).

Covers positive AND strict fail-closed negative cases without dict get-method calls
or document-specific strings.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal

import pytest

from ticketgate import answer as A
from ticketgate import pack as PK
from ticketgate import verify as V


def _chunk(cid, text, *, kind="paragraph", quality="text_layer", meta=None, page=1, part_id="p1"):
    return {"chunk_id": cid, "kind": kind, "text": text, "meta": meta or {}, "quality_class": quality,
            "page_physical": page, "page_printed": str(page), "part_id": part_id, "text_sha256": "x" + cid}


def _pack(chunks, ranked=None, questions=None):
    thread = [{"id": "M1", "chunk_id": "m1", "message_ref": "r1", "from": "a@example.test",
               "date_as_written": "Mon, 1 Jan 2031", "position": 1, "source": "top",
               "message_id_header": "<a@example.test>", "text": "Q1. What is the total?",
               "text_sha256": "xm1"}]
    qs = questions or [{"qid": "Q1", "message": "M1", "position": 1, "quote": "Q1. What is the total?"}]
    ch = {c["chunk_id"]: c for c in chunks}
    pack = A.Pack(thread=thread, questions=qs, instructions=[],
                  ranked=ranked or {q["qid"]: list(ch) for q in qs}, chunks=ch)
    prompt = pack.fit(10 ** 9, lambda s: len(s.split()))
    return pack, prompt


def _ans(**kw):
    a = {"qid": "Q1", "status": "answered", "answer": "", "citations": [], "calculations": [],
         "instructions_applied": [], "quality_notes": [], "missing_evidence": [], "asks": [], "conflicts": []}
    a.update(kw)
    return a


def _claim(citation, quote, text="", value="", row_label="", column_header="", period="", sender="",
           date_as_written="", value_type=None):
    return {"text": text, "citation": citation, "quote": quote, "value": value,
            "value_type": value_type or ("number" if value else "none"), "row_label": row_label,
            "column_header": column_header, "period": period, "sender": sender,
            "date_as_written": date_as_written}


def _op(role, value, chunk="C1", unit=""):
    return {"role": role, "value": value, "chunk": chunk, "unit": unit}


def _calc(operation, *operands, result="", description="calc"):
    return {"description": description, "operation": operation, "operands": list(operands), "result": result}


def _table(rows, title="Costs", unit="£m", cols=("2031-32", "2030-31"), quality="text_layer", page=3,
           heading_chain=None):
    lines = [f"Table: {title}", f"Unit: {unit}", "Columns: row label | " + " | ".join(cols), "Rows:"]
    lines += [f"{lab}: " + " | ".join(v if v else "[empty]" for v in vals) for lab, vals in rows]
    meta = {"table_key": "t1", "title": title, "unit_raw": unit, "heading_chain": heading_chain or []}
    out = [_chunk("t", "\n".join(lines), kind="table", quality=quality, meta=dict(meta), page=page)]
    for i, (lab, vals) in enumerate(rows):
        text = "\n".join([f"Table row: {lab}", f"Table: {title} (t1), page {page}", f"Unit: {unit}"]
                         + [f"{c}: {v if v else '[empty]'}" for c, v in zip(cols, vals)])
        out.append(_chunk(f"r{i}", text, kind="table_row", quality=quality, page=page,
                          meta=dict(meta, row_label=lab, row_index=i, table_chunk_id="t", alternate_row=None,
                                    cells=[{"column": c, "raw": v} for c, v in zip(cols, vals)])))
    return out


# ---------------------------------------------------------------------------
# 1. Calculation asks (check_asks)
# ---------------------------------------------------------------------------

def test_calc_ask_verifies_via_clean_calculations_without_claims():
    q = [{"qid": "Q1", "message": "M1", "position": 1,
          "quote": "Q1. Report 2031 cost and calculate the difference from 2030.",
          "asks": [
              {"ask_id": "A1", "quote": "Report 2031 cost", "ask": "report 2031 cost", "kind": "deliverable"},
              {"ask_id": "A2", "quote": "calculate the difference from 2030",
               "ask": "calculate the difference from 2030", "kind": "deliverable"},
          ]}]
    ch = _table([("Operating cost", ("900", "920"))])
    pack, prompt = _pack(ch, questions=q)
    R0 = {cid: k for k, cid in pack.labels.items()}["r0"]
    c1 = _claim(R0, "2031-32: 900", text="Operating cost in 2031-32 was 900.", value="900",
                row_label="Operating cost", column_header="2031-32", period="2031-32")
    calc = _calc("difference", _op("a", "900", R0, "£m"), _op("b", "920", R0, "£m"), result="-20",
                 description="difference 2031-32 minus 2030-31")
    ans = _ans(answer="Operating cost was £900m, a decrease of £20m.", citations=[R0],
               calculations=[calc],
               asks=[{"ask_id": "A1", "status": "supported", "claims": [c1]},
                     {"ask_id": "A2", "status": "supported", "claims": []}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "answered", out["flags"]
    assert out["asks"][1]["status"] == "supported"
    assert out["asks"][1]["calc_verified"] is True


def test_calc_ask_only_question_does_not_trigger_no_claim_abstain():
    q = [{"qid": "Q1", "message": "M1", "position": 1,
          "quote": "Q1. Calculate the percentage change from 920 to 900.",
          "asks": [{"ask_id": "A1", "quote": "Calculate the percentage change",
                    "ask": "calculate percentage change", "kind": "deliverable"}]}]
    pack, prompt = _pack([_chunk("c1", "Costs were 920 in 2030 and 900 in 2031.")], questions=q)
    calc = _calc("percentage_change", _op("old", "920"), _op("new", "900"), result="-2.17",
                 description="pct change")
    ans = _ans(answer="Costs changed by -2.17%.", citations=["C1"], calculations=[calc],
               asks=[{"ask_id": "A1", "status": "supported", "claims": []}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "answered", out["flags"]
    assert V.FLAG_NO_CLAIM not in out["flags"]


def test_calc_ask_with_derived_value_claim_passes_without_table_cell_quote():
    q = [{"qid": "Q1", "message": "M1", "position": 1,
          "quote": "Q1. Calculate the difference.",
          "asks": [{"ask_id": "A1", "quote": "Calculate the difference", "ask": "calculate difference",
                    "kind": "deliverable"}]}]
    ch = _table([("Operating cost", ("900", "920"))])
    pack, prompt = _pack(ch, questions=q)
    R0 = {cid: k for k, cid in pack.labels.items()}["r0"]
    calc = _calc("difference", _op("a", "900", R0, "£m"), _op("b", "920", R0, "£m"), result="-20",
                 description="diff")
    derived_cl = _claim(R0, "900 - 920 = -20", text="The difference is -20.", value="-20",
                        row_label="Operating cost", column_header="2031-32", period="2031-32")
    ans = _ans(answer="The difference is -20.", citations=[R0], calculations=[calc],
               asks=[{"ask_id": "A1", "status": "supported", "claims": [derived_cl]}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "answered", out["flags"]
    assert out["asks"][0]["claims"][0]["verified"] is True


def test_calc_ask_fails_closed_when_model_result_mismatches_or_operand_missing():
    q = [{"qid": "Q1", "message": "M1", "position": 1,
          "quote": "Q1. Calculate the difference.",
          "asks": [{"ask_id": "A1", "quote": "Calculate the difference", "ask": "calculate difference",
                    "kind": "deliverable"}]}]
    pack, prompt = _pack([_chunk("c1", "Costs 900 and 920.")], questions=q)
    bad_res = _calc("difference", _op("a", "900"), _op("b", "920"), result="-25")
    ans = _ans(answer="Difference is -25.", citations=["C1"], calculations=[bad_res],
               asks=[{"ask_id": "A1", "status": "supported", "claims": []}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "abstain"
    assert out["asks"][0]["status"] == "not_supported"

    # Lookup ask (not calculation) with empty claims must still fail even if a clean calc is present
    q2 = [{"qid": "Q1", "message": "M1", "position": 1,
           "quote": "Q1. Report total costs.",
           "asks": [{"ask_id": "A1", "quote": "Report total costs", "ask": "report total costs",
                     "kind": "deliverable"}]}]
    pack2, prompt2 = _pack([_chunk("c1", "Costs 900 and 920.")], questions=q2)
    good_calc = _calc("sum", _op("item", "900"), _op("item", "920"), result="1,820")
    ans2 = _ans(answer="Total is 1,820.", citations=["C1"], calculations=[good_calc],
                asks=[{"ask_id": "A1", "status": "supported", "claims": []}])
    (out2,) = V.verify_answers({"answers": [ans2]}, pack2, prompt2, reduced=set(), fallback=False)
    assert out2["status"] == "abstain"
    assert any(V.PROBLEM_NO_EVIDENCE in f for f in out2["flags"])


# ---------------------------------------------------------------------------
# 2. Call 1 deliverable-vs-constraint loophole (check_constraint)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("verb", ["Distinguish", "Compare", "Explain", "Identify", "State", "Define", "Summarise"])
def test_ask_with_deliverable_verb_needs_evidence_even_if_tagged_constraint(verb):
    q = [{"qid": "Q1", "message": "M1", "position": 1,
          "quote": f"Q1. Report total costs. {verb} the difference.",
          "asks": [
              {"ask_id": "A1", "quote": "Report total costs", "ask": "report total costs", "kind": "deliverable"},
              {"ask_id": "A2", "quote": f"{verb} the difference", "ask": f"{verb.lower()} difference",
               "kind": "constraint"},
          ]}]
    pack, prompt = _pack([_chunk("c1", "Total costs were 900.")], questions=q)
    c1 = _claim("C1", "Total costs were 900", text="Total costs were 900.", value="900")
    ans = _ans(answer="Total costs were 900.", citations=["C1"],
               asks=[{"ask_id": "A1", "status": "supported", "claims": [c1]},
                     {"ask_id": "A2", "status": "supported", "claims": []}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "partly"
    assert out["asks"][1]["status"] == "not_supported"
    assert out["asks"][1]["kind"] == "deliverable"
    assert any(V.PROBLEM_NO_EVIDENCE in f for f in out["flags"])


def test_constraint_with_claims_is_flagged_and_downgraded():
    q = [{"qid": "Q1", "message": "M1", "position": 1,
          "quote": "Q1. Report costs. Preserve the unit.",
          "asks": [
              {"ask_id": "A1", "quote": "Report costs", "ask": "report costs", "kind": "deliverable"},
              {"ask_id": "A2", "quote": "Preserve the unit", "ask": "preserve unit", "kind": "constraint"},
          ]}]
    pack, prompt = _pack([_chunk("c1", "Total costs were 900.")], questions=q)
    c1 = _claim("C1", "Total costs were 900", text="Total costs were 900.", value="900")
    ans = _ans(answer="Total costs were 900.", citations=["C1"],
               asks=[{"ask_id": "A1", "status": "supported", "claims": [c1]},
                     {"ask_id": "A2", "status": "supported", "claims": [c1]}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "partly"
    assert out["asks"][1]["status"] == "partly"
    assert any("constraint ask has claims" in f for f in out["flags"])


# ---------------------------------------------------------------------------
# 3. unit_scale, compute_spec (signed operands, rounding, Rule 5 scaled eq)
# ---------------------------------------------------------------------------

def test_unit_scale_extensions_and_anchored_regexes():
    assert V.unit_scale("£m") == ("GBP", Decimal(10) ** 6, "£m")
    assert V.unit_scale("£000m") == ("GBP", Decimal(10) ** 9, "£000m")
    assert V.unit_scale("£m²") is None
    assert V.unit_scale("£m2") is None
    assert V.unit_scale("000 tonnes") == ("tonne", Decimal(10) ** 3, "000 tonnes")
    assert V.unit_scale("tonnes") == ("tonne", Decimal(1), "tonnes")
    assert V.unit_scale("million") == ("count", Decimal(10) ** 6, "million")
    assert V.unit_scale("mn") == ("count", Decimal(10) ** 6, "mn")
    assert V.unit_scale("bn") == ("count", Decimal(10) ** 9, "bn")
    assert V.unit_scale("km") == ("km", Decimal(1), "km")
    assert V.unit_scale("MW") == ("watt", Decimal(10) ** 6, "MW")
    assert V.unit_scale("GW") == ("watt", Decimal(10) ** 9, "GW")
    assert V.unit_scale("GWh") == ("wh", Decimal(10) ** 9, "GWh")
    assert V.unit_scale("FTE") == ("fte", Decimal(1), "FTE")
    assert V.unit_scale("JPY bn") == ("JPY", Decimal(10) ** 9, "JPY bn")
    assert V.unit_scale("CHF m") == ("CHF", Decimal(10) ** 6, "CHF m")
    assert V.unit_scale("INR 000") == ("INR", Decimal(10) ** 3, "INR 000")


def test_compute_spec_non_currency_conversions_and_rounding():
    c1 = _chunk("c1", "Output: 2", kind="table_row", meta={"table_key": "t1", "unit_raw": "GW"})
    c2 = _chunk("c2", "Output: 500", kind="table_row", meta={"table_key": "t2", "unit_raw": "MW"})
    rec = V.compute_spec(_calc("sum", _op("item", "2", "C1", "GW"), _op("item", "500", "C2", "MW"),
                               result="2,500"), ["C1", "C2"], {"C1": c1, "C2": c2})
    assert rec["problems"] == [] and rec["python_result"] == "2,500" and rec["matches_model"] is True

    # Both ROUND_HALF_EVEN and ROUND_HALF_UP accepted in matches_model
    ch = {"C1": _chunk("c1", "10 200 11 400")}
    # 9 / 400 * 100 = 2.25 -> HALF_EVEN 2.2, HALF_UP 2.3
    c_even = _calc("ratio", _op("numerator", "9"), _op("denominator", "4"), result="2.2")
    c_up = _calc("ratio", _op("numerator", "9"), _op("denominator", "4"), result="2.3")
    c_bad = _calc("ratio", _op("numerator", "9"), _op("denominator", "4"), result="2.4")
    ch2 = {"C1": _chunk("c1", "9 4")}
    assert V.compute_spec(c_even, ["C1"], ch2)["matches_model"] is True
    assert V.compute_spec(c_up, ["C1"], ch2)["matches_model"] is True
    assert V.compute_spec(c_bad, ["C1"], ch2)["matches_model"] is False


def test_compute_spec_catches_flipped_operand_sign():
    ch = {"C1": _chunk("c1", "Adjustment: (150) and base: 500")}
    bad = V.compute_spec(_calc("sum", _op("item", "150"), _op("item", "500"), result="650"), ["C1"], ch)
    assert any("sign does not match" in p for p in bad["problems"]), bad["problems"]
    good = V.compute_spec(_calc("sum", _op("item", "(150)"), _op("item", "500"), result="350"), ["C1"], ch)
    assert good["problems"] == [] and good["matches_model"] is True


def test_a_sign_written_out_as_less_is_no_problem_only_when_the_report_prints_the_result():
    """A hospital's funds: what is held less what is owed, printed with the owed amount in brackets."""
    text = "Columns: Fund | 2031 | 2030\nHeld: 2,640 | 2,105\nOwed: (1,815) | (1,390)\nNet: 825 | 715\nReserve: (340) | 512\nFee: 31 | (19)"
    ch = {"C1": _chunk("c1", text, kind="table")}

    def signs(op, *ops, result, chunks=ch):
        return [p for p in V.compute_spec(_calc(op, *ops, result=result), ["C1"], chunks)["problems"] if "sign" in p]
    assert signs("difference", _op("a", "2,640"), _op("b", "1,815"), result="825") == []
    assert signs("difference", _op("a", "512"), _op("b", "340"), result="172")                 # a change between two years
    assert signs("difference", _op("a", "31"), _op("b", "19"), result="12")
    assert signs("sum", _op("item", "2,640"), _op("item", "1,815"), result="4,455")
    assert signs("difference", _op("a", "1,815"), _op("b", "1,390"), result="425")             # both lost it
    assert signs("difference", _op("a", "2,640"), _op("b", "1,390"), result="1,250")           # not printed
    assert signs("difference", _op("a", "2,640"), _op("b", "1,815"), result="825",
                 chunks={"C1": _chunk("c1", text)})                                            # no table: as strict as before
    assert signs("percentage_change", _op("old", "1,390"), _op("new", "1,815"), result="30.58") == []
    assert signs("percentage_change", _op("old", "340"), _op("new", "512"), result="50.59")    # one of them lost it
    assert signs("ratio", _op("numerator", "1,815"), _op("denominator", "2,640"), result="0.69")


def test_rule5_explicit_scaled_equivalents_and_negative_omitted_unit():
    ch = _table([("Total spend", ("28,873", "27,000"))], unit="£m")
    pack, prompt = _pack(ch)
    R0 = {cid: k for k, cid in pack.labels.items()}["r0"]
    cl = _claim(R0, "2031-32: 28,873", text="Total spend was 28,873 (£m).", value="28,873",
                row_label="Total spend", column_header="2031-32", period="2031-32")
    # Explicit unit written: £28.9bn -> accepted (rounded scaled equivalent)
    (ok,) = V.verify_answers({"answers": [_ans(answer="Total spend was £28.9bn.", citations=[R0],
                                              asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]}])]},
                             pack, prompt, reduced=set(), fallback=False)
    assert ok["numbers_unsupported"] == [], ok["flags"]
    assert any(r["number"] == "£28.9bn" for r in ok["numbers_rounded"])
    # Missing currency ("28.9bn" instead of "£28.9bn") or missing scale ("£28.9") MUST fail
    for bad_text in ("Total spend was 28.9bn.", "Total spend was £28.9."):
        (bad,) = V.verify_answers({"answers": [_ans(answer=bad_text, citations=[R0],
                                                   asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]}])]},
                                  pack, prompt, reduced=set(), fallback=False)
        assert bad["numbers_unsupported"], (bad_text, bad["flags"])


def test_jpy_chf_inr_not_masked_as_standards():
    assert [n["raw"] for n in V._quantities("JPY 500, CHF 120, INR 300")] == ["500", "120", "300"]


# ---------------------------------------------------------------------------
# 4. _check_cell & Dash Rule
# ---------------------------------------------------------------------------

def test_duplicate_row_labels_and_footnote_stripping():
    ch = _table([
        ("Total", ("100", "90")),
        ("Total", ("250", "220")),
        ("Grants 72", ("45", "40")),
    ])
    pack, prompt = _pack(ch)
    lab = {cid: k for k, cid in pack.labels.items()}
    T = lab["t"]
    # Second "Total" row (250) found cleanly when citing whole table T
    c_dup = _claim(T, "Total: 250 | 220", text="The second total is 250.", value="250",
                   row_label="Total", column_header="2031-32", period="2031-32")
    # Footnote number stripped in fallback ("Grants" matches "Grants 72")
    c_fn = _claim(lab["r2"], "2031-32: 45", text="Grants were 45.", value="45",
                  row_label="Grants", column_header="2031-32", period="2031-32")
    (out,) = V.verify_answers({"answers": [_ans(answer="The second total is 250 and grants were 45.",
                                               citations=[T, lab["r2"]],
                                               asks=[{"ask_id": "A1", "status": "supported",
                                                      "claims": [c_dup, c_fn]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "answered", out["flags"]


def test_a_claim_that_only_names_a_row_needs_no_value_column():
    pack, prompt = _pack(_table([("Total Budget", ("100", "90")), ("Grants", ("45", "40"))]))
    T = {cid: k for k, cid in pack.labels.items()}["t"]

    def status(**over):
        c = _claim(T, "Total Budget", text="The table includes Total Budget.", value="Total Budget", value_type="text",
                   row_label="Total Budget", column_header="Type of spend", period="2031-32")
        c.update(over)
        (out,) = V.verify_answers({"answers": [_ans(answer="The table has it.", citations=[T], asks=[
            {"ask_id": "A1", "status": "supported", "claims": [c]}])]}, pack, prompt, reduced=set(), fallback=False)
        return out["asks"][0]["claims"][0]["verified"]
    assert status()
    assert not status(text="Total Budget was 100 in the table.")      # a value still needs its cell
    assert not status(row_label="Grants")                             # another row than the one named
    assert not status(value="Budget", row_label="Budget")             # no such row


def test_period_paraphrased_unique_vs_duplicate_column_disambiguation():
    ch = _table([("Spend", ("100", "90"))], title="Annual Review", cols=("2031-32", "2030-31"))
    pack, prompt = _pack(ch)
    R0 = {cid: k for k, cid in pack.labels.items()}["r0"]
    # Paraphrased / multi-year period accepted with note on unique column
    c_ok = _claim(R0, "2031-32: 100", text="Spend was 100.", value="100",
                  row_label="Spend", column_header="2031-32", period="FY 2031-32 and 2030-31")
    (out,) = V.verify_answers({"answers": [_ans(answer="Spend was 100.", citations=[R0],
                                               asks=[{"ask_id": "A1", "status": "supported", "claims": [c_ok]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    assert out["status"] == "answered", out["flags"]
    assert any("accepted across table headers" in n for n in out["asks"][0]["claims"][0]["notes"])

    # Negative: citing the OTHER column's period ("2030-31") for column "2031-32" must fail
    c_wrong_col_p = dict(c_ok, period="2030-31")
    (bad,) = V.verify_answers({"answers": [_ans(answer="Spend was 100.", citations=[R0],
                                               asks=[{"ask_id": "A1", "status": "supported", "claims": [c_wrong_col_p]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    assert bad["status"] == "abstain"

    # Negative: duplicate column headers ("Voted", "Voted") with a period that doesn't uniquely
    # disambiguate, and the value in both cells (a value in one cell identifies it: see test_answering)
    ch_dup = _table([("Spend", ("40", "40"))], title="2024-25 Estimates", cols=("Voted", "Voted"))
    pack2, prompt2 = _pack(ch_dup)
    R0_2 = {cid: k for k, cid in pack2.labels.items()}["r0"]
    c_ambig = _claim(R0_2, "Voted: 40", text="Voted spend was 40.", value="40",
                     row_label="Spend", column_header="Voted", period="2024-25")
    (bad2,) = V.verify_answers({"answers": [_ans(answer="Voted spend was 40.", citations=[R0_2],
                                                asks=[{"ask_id": "A1", "status": "supported", "claims": [c_ambig]}])]},
                               pack2, prompt2, reduced=set(), fallback=False)
    assert bad2["status"] == "abstain"
    assert any("uniquely disambiguate" in f for f in bad2["flags"]), bad2["flags"]


def test_dash_rule_closes_text_value_type_and_colon_bypass():
    ch = _table([("Non-budget expenditure", ("–", "0"))])
    pack, prompt = _pack(ch)
    R0 = {cid: k for k, cid in pack.labels.items()}["r0"]
    # Bypass attempt 1: value_type="text" with value="nil" on a dash cell
    cl_text = _claim(R0, "Table row: Non-budget expenditure", text="Non-budget expenditure was nil.",
                     value="nil", value_type="text", row_label="Non-budget expenditure",
                     column_header="2031-32", period="2031-32")
    (out,) = V.verify_answers({"answers": [_ans(answer="Non-budget expenditure: £0", citations=[R0],
                                               asks=[{"ask_id": "A1", "status": "supported", "claims": [cl_text]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    assert any(V.FLAG_DASH in f for f in out["flags"]), out["flags"]
    assert out["status"] != "answered"
    # Bypass attempt 2: colon in answer text "Non-budget expenditure: £0"
    assert V.dash_violations("Non-budget expenditure: £0", {R0: pack.chunks["r0"]},
                             V._Ctx(pack, A.label_map(pack), set(A.label_map(pack)))) != []
    # Valid non-dash 0 column ("2030-31") explicitly named is NOT falsely flagged
    assert V.dash_violations("Non-budget expenditure in 2030-31 was £0.", {R0: pack.chunks["r0"]},
                             V._Ctx(pack, A.label_map(pack), set(A.label_map(pack)))) == []


# ---------------------------------------------------------------------------
# 5. unreported_conflicts (same-page, non-in_prompt, scale normalization)
# ---------------------------------------------------------------------------

def test_unreported_conflicts_same_page_and_scale_normalization():
    # C1 is in_prompt; c2 is on the same physical page (page 2) but NOT in_prompt
    c1 = _chunk("c1", "Operating profit in 2031-32 was £1,200m.", page=2)
    c2 = _chunk("c2", "Chart caption\nOperating profit in 2031-32: £1.5bn", kind="chart", page=2)
    c3 = _chunk("c3", "Summary: Operating profit in 2031-32 was £1.2bn.", page=2)
    pack, prompt = _pack([c1, c2, c3], ranked={"Q1": ["c1"]})
    cl = _claim("C1", "Operating profit in 2031-32 was £1,200m", text="Operating profit was £1,200m.",
                value="1,200")
    (out,) = V.verify_answers({"answers": [_ans(answer="Operating profit was £1,200m.", citations=["C1"],
                                               asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    hits = [f for f in out["flags"] if V.FLAG_UNREPORTED_CONFLICT in f]
    # £1,200m vs £1.5bn MUST trigger; £1,200m vs £1.2bn MUST NOT trigger (same scaled amount)
    assert len(hits) == 1 and "£1.5bn" in hits[0], hits


# ---------------------------------------------------------------------------
# 6. quote_in, chart unread suppression, and leak guard
# ---------------------------------------------------------------------------

def test_quote_in_space_insensitive_and_chart_tokens():
    assert V.quote_in("Operating costs were 1,200", "Operatingcosts were 1,200")
    assert not V.quote_in("cost 10", "cost100")
    # Noisy OCR line order on chart chunk
    chart_txt = "OCR text found inside the region: 2024\n0.4%\nGrowth"
    assert V.quote_in("Growth 0.4%", chart_txt, allow_tokens=True)
    assert not V.quote_in("Growth 0.5%", chart_txt, allow_tokens=True)
    # OCR-confusable fallback (requires vs reguires)
    assert V.quote_in("the valuation requires estimation", "the valuation reguires estimation")


def test_linked_chart_reading_suppresses_chart_not_read_flag():
    ch_chart = _chunk("ch1", "Chart or image on page 2: not read.", kind="chart", page=2)
    ch_read = _chunk("cr1", "Chart reading (approximate, model-read): Growth 0.4%",
                     kind=V.KIND_CHART_READING, page=2, meta={"source_chunk_id": "ch1"})
    pack, prompt = _pack([ch_chart, ch_read])
    lab = {cid: k for k, cid in pack.labels.items()}
    cl = _claim(lab["cr1"], "Growth 0.4%", text="Growth was 0.4%.", value="0.4%")
    (out,) = V.verify_answers({"answers": [_ans(answer="Growth was 0.4%.", citations=[lab["cr1"]],
                                               asks=[{"ask_id": "A1", "status": "supported", "claims": [cl]}])]},
                              pack, prompt, reduced=set(), fallback=False)
    assert not any("was not read" in f for f in out["flags"]), out["flags"]
    assert any(V.FLAG_APPROX in f for f in out["flags"])


def test_leak_guard_english_select_passes_and_redacts_claims_and_conflicts():
    assert V.leak_check(["We select the total expenditure from Table 2."], []) == []
    assert "database" in V.leak_check(["Run SELECT * FROM tg.chunks."], [])
    # 6-word benign coincidence should pass with 10-word shingles; full 10+ word rule still caught
    assert V.leak_check(["every part of the question is"], []) == []
    assert "prompt text" in V.leak_check([A.RULES_ANSWER.split("\n")[2]], [])

    pack, prompt = _pack([_chunk("c1", "Total cost 1,200.")])
    cl = _claim("C1", "Total cost 1,200", text="Total cost is 1,200.", value="1,200")
    cl_leak_q = dict(cl, quote="Total cost 1,200 SELECT * FROM tg.chunks",
                     value="1,200 tg.llm_calls")
    ans = _ans(answer="Total cost is 1,200.", citations=["C1"],
               instructions_applied=[{"message": "M1", "quote": "SELECT * FROM tg.llm_calls", "scope": "all"}],
               conflicts=[{"measure": "cost", "value_a": "1,200", "citation_a": "C1",
                           "quote_a": "Total cost 1,200 tg.chunks", "value_b": "1,300",
                           "citation_b": "C1", "quote_b": "Total cost 1,300"}],
               asks=[{"ask_id": "A1", "status": "supported", "claims": [cl_leak_q]}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert out["instructions_applied"][0]["quote"] == V.WITHHELD
    assert out["asks"][0]["claims"][0]["claim"]["quote"] == V.WITHHELD
    assert out["asks"][0]["claims"][0]["claim"]["value"] == V.WITHHELD
    assert out["conflicts"][0]["quote_a"] == V.WITHHELD


# ---------------------------------------------------------------------------
# 7. repair_candidates & problems
# ---------------------------------------------------------------------------

def test_repair_candidates_and_problems_exposed_per_qid():
    ch = _table([("Staff costs", ("500", "450")), ("Travel", ("20", "18"))])
    pack, prompt = _pack(ch)
    lab = {cid: k for k, cid in pack.labels.items()}
    R0, R1 = lab["r0"], lab["r1"]
    ok_cl = _claim(R1, "2031-32: 20", text="Travel was 20.", value="20",
                   row_label="Travel", column_header="2031-32", period="2031-32")
    bad_cl = _claim(R0, "2031-32: 500", text="Wrong row cost 500.", value="500",
                    row_label="Other row", column_header="2031-32", period="2031-32")
    ans = _ans(answer="Travel was 20, wrong row cost 500 and extra 999.", citations=[R0, R1],
               asks=[{"ask_id": "A1", "status": "supported", "claims": [ok_cl, bad_cl]}])
    (out,) = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    cats = {rc["category"] for rc in out["repair_candidates"]}
    assert "cell_row_mismatch" in cats
    assert "unsupported_number" in cats
    assert out["problems"]


# ---------------------------------------------------------------------------
# 8. Pack fixes (chart_reading exclusion, ask top_weak, rotation, metadata sync)
# ---------------------------------------------------------------------------

def test_pack_write_excludes_read_charts_includes_ask_top_weak_and_syncs_metadata(tmp_path, monkeypatch):
    ch_chart = _chunk("ch1", "Chart on page 2", kind="chart", page=2,
                      meta={"chart": {"caption": "Fig 1"}})
    ch_unread = _chunk("ch2", "Chart on page 3", kind="chart", page=3,
                       meta={"chart": {"caption": "Fig 2"}})
    ch_read = _chunk("cr1", "Chart reading: Fig 1", kind=V.KIND_CHART_READING, page=2,
                     meta={"source_chunk_id": "ch1"})
    pack, _ = _pack([ch_chart, ch_unread, ch_read])
    monkeypatch.setattr(PK, "render_pages", lambda *a, **k: {})
    result = {
        "pack": pack,
        "answers": [{
            "qid": "Q1", "question": pack.questions[0], "status": "answered", "model_status": "answered",
            "answer": "ok", "answer_model_text": "ok", "calculated": [],
            "citation_details": [{"citation": "C3", "chunk_id": "cr1", "readback": "ok",
                                  "kind": V.KIND_CHART_READING, "page_physical": 2, "page_printed": "2",
                                  "part_id": "p1", "message_ref": None, "table": None, "row": None,
                                  "quality_class": "approximate_model_read", "source_chunk_id": "ch1",
                                  "chart_image": None}],
            "calculations": [], "units": [], "instructions_applied": [],
            "low_confidence_sources": [], "approximate_sources": ["C3"], "quality_notes": [],
            "missing_evidence": [], "numbers_unsupported": [], "numbers_rounded": [],
            "numbers_not_checked": [], "asks": [], "unsupported_asks": [], "conflicts": [], "flags": [],
        }],
        "thread": pack.thread,
        "extraction": {"questions": pack.questions, "instructions": [], "dropped": [], "earlier_questions": []},
        "schema_status": "valid",
        "answer_model": {"provider": "fake", "model": "fake", "fallback": False, "fallback_reasons": [],
                         "replayed": False},
        "calls": [], "readback": {"ok": True},
        "retrieval": {"Q1": {"top_weak": False, "asks": {"A2": {"top_weak": True}}}},
        "prompt_sha256": "abc",
        "chart_reading": {"enabled": True, "events": []},
    }
    meta = {
        "email": {"sha256": "e1"}, "build_id": "b1", "run_id": "run-xyz",
        "parts": [{"part_id": "p1", "filename": "doc.pdf", "message_ref": "r1"}],
        "messages": [{"message_ref": "r1", "header_message_id": "<1>", "header_from": "a@b",
                      "header_date": "1 Jan", "thread_position": 0}],
        "disclosure": {"profile": "fake", "chain": ["fake"], "calls_sent": 1, "calls_replayed": 0,
                       "calls_refused": 0, "calls_failed_attempts": 0, "count_token_requests": 0,
                       "tokens_in": 1, "tokens_out": 1, "tokens_thinking": 0, "bytes_sent": 1,
                       "n_chunk_ids_sent": 1, "cost": 0, "cost_note": "free", "free_tier_note": None},
        "conservation": {}, "stage_seconds": {"answer": 1.2}, "models": {}, "run_record": {},
        "frozen_runs": {}, "extraction_routes": {"p1": {"route": "native"}}, "reproduce": ["cmd"],
    }
    out_dir = str(tmp_path / "run")
    doc = PK.write(out_dir, result, meta, conn=None, user_id="u", ticket_id="t1")
    # ch1 has a chart_reading so it must NOT appear in not_read_regions; ch2 appears
    assert [r["chunk_id"] for r in doc["not_read_regions"]] == ["ch2"]
    # Ask-level top_weak included in limitations
    assert any("Q1.A2" in l for l in doc["limitations"])
    # JSON & Markdown synchronized with run_id, extraction_routes, chart_reading, and stage_seconds["pack"]
    assert doc["run_id"] == "run-xyz" and "pack" in doc["stage_seconds"]
    md = (tmp_path / "run" / "answers.md").read_text(encoding="utf-8")
    js = json.loads((tmp_path / "run" / "answers.json").read_text(encoding="utf-8"))
    assert js["run_id"] == "run-xyz" and js["extraction_routes"] == {"p1": {"route": "native"}}
    assert f"- pack: {js['stage_seconds']['pack']}" in md


def test_render_pdf_pages_fast_and_rotated(tmp_path):
    import pdfbuild
    pdf = pdfbuild.build_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: pdfbuild.PAGES,
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Contents 4 0 R >>",
        4: pdfbuild.CONTENT,
    })
    out = PK.render_pdf_pages(pdf, [1], str(tmp_path), "rot", 72, rotations={1: 90})
    assert 1 in out and os.path.isfile(out[1])
    # Width/height swapped from 200x100 to 100x200 after 90-degree rotation
    raw = open(out[1], "rb").read()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    w = int.from_bytes(raw[16:20], "big")
    h = int.from_bytes(raw[20:24], "big")
    assert (w, h) == (100, 200)


def test_unreported_conflicts_skips_same_chart_figure_text_pair():
    chart_id = "c-chart-1"
    ch_chart = _chunk(chart_id, "1.3% Metric Alpha\n2.4% Metric Beta\n16.3% Metric Gamma",
                      kind="chart", page=7)
    ch_fig = _chunk("c-fig-1", "1.3%: Metric Alpha", kind="figure_text", page=7,
                    meta={"source_chunk_id": chart_id})
    pack, prompt = _pack(
        [ch_fig, ch_chart],
        questions=[{"qid": "Q1", "message": "M1", "position": 1, "quote": "What is Metric Alpha?"}],
    )
    ans = _ans(
        citations=["C1", "C2"],
        answer="Metric Alpha was 1.3%.",
        asks=[{"ask_id": "A1", "status": "supported",
               "claims": [_claim("C1", "1.3%: Metric Alpha", value="1.3%")]}],
    )
    res = V.verify_answers({"answers": [ans]}, pack, prompt, reduced=set(), fallback=False)
    assert not any(f.startswith(V.FLAG_UNREPORTED_CONFLICT) for f in res[0]["flags"])
