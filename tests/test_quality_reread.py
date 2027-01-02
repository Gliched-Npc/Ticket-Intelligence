"""Task 8 step 5: source inconsistency or extraction error. Both spots of an
issue are read again by fake readers (agree / differ / fail), as in
tests/test_reread.py. No model, no GPU, no PDF."""
from ticketgate import quality as Q
from tests.test_quality_checks import table, BAD
from tests.test_quality_conflicts import tile
from tests.test_quality_facts import chunk


def conflict_issue():
    cs = tile("Widget output per head\ngrowth (%)", ["2031-32"], ["0.7%"])
    text = chunk("paragraph", "In 2031-32, widget output per head increased by 0.3%.", page=5, bbox=[10, 10, 90, 40])
    iss = Q.conflicts(Q.facts(cs + [text]))
    assert len(iss) == 1
    return iss


def reader(by_raw=None, fail=None):
    """Returns for each job the text by_raw[stored raw] (default: the stored raw)."""
    calls = []

    def fn(jobs):
        calls.extend(jobs)
        if fail:
            raise RuntimeError(fail)
        return {j["key"]: {"text": (by_raw[j["raw"]] if by_raw and j["raw"] in by_raw else f"... {j['raw']} ...")}
                for j in jobs}
    fn.calls = calls
    return fn


def test_jobs_point_at_both_spots():
    iss = conflict_issue()
    jobs = Q.reread_jobs(iss)
    assert [j["raw"] for j in jobs] == [e["raw"] for e in iss[0]["evidence"]]
    assert all(j["page"] == 5 and j["bbox"] for j in jobs)


def test_both_spots_read_as_stored_is_a_source_inconsistency():
    iss = conflict_issue()
    rec = Q.run_reread(iss, [("a", reader()), ("b", reader())])
    assert iss[0]["class"] == "source_inconsistency" and rec["classes"] == {"source_inconsistency": 1}
    assert [r["outcome"] for r in iss[0]["readings"]] == ["same", "same"]
    assert len(iss[0]["readings"][0]["reads"]) == 2


def test_a_spot_read_as_the_other_value_is_an_extraction_error():
    iss = conflict_issue()
    Q.run_reread(iss, [("a", reader({"0.7%": "0.3%"})), ("b", reader({"0.7%": "0.3 %"}))])
    assert iss[0]["class"] == "extraction_error"
    # both readings are kept: the stored value and what the readers saw
    spot = [r for r in iss[0]["readings"] if r["stored"] == "0.7%"][0]
    assert spot["outcome"] == "differs" and [x["text"] for x in spot["reads"]] == ["0.3%", "0.3 %"]
    assert {e["raw"] for e in iss[0]["evidence"]} == {"0.7%", "0.3%"}      # nothing corrected


def test_a_spot_that_differs_but_not_as_the_other_value_is_uncertain():
    iss = conflict_issue()
    Q.run_reread(iss, [("a", reader({"0.7%": "0.9%"}))])
    assert iss[0]["class"] == "uncertain"


def test_readers_that_disagree_or_fail_leave_it_uncertain():
    iss = conflict_issue()
    Q.run_reread(iss, [("a", reader()), ("b", reader({"0.7%": "0.3%"}))])
    assert iss[0]["class"] == "uncertain"
    iss = conflict_issue()
    rec = Q.run_reread(iss, [("a", reader(fail="no GPU"))])
    assert iss[0]["class"] == "uncertain" and "no GPU" in iss[0]["readings"][0]["reads"][0]["error"]
    assert rec["readers"] == ["a"]


def test_model_read_chart_values_are_always_uncertain():
    ch = chunk("chart", "Chart", page=8, bbox=[1, 1, 50, 50], meta={"chart": {"caption": "Gadget exports"}})
    rd = {"title": "", "values": [{"label": "2031", "value": "52", "unit": "£bn", "how": "printed label"}]}
    text = chunk("paragraph", "Gadget exports were £48bn in 2031.", page=3, bbox=[1, 1, 50, 50])
    iss = Q.conflicts(Q.facts([text], [(ch, rd)]))
    Q.run_reread(iss, [("a", reader())])
    assert iss[0]["class"] == "uncertain" and "model" in iss[0]["class_reason"]


def test_arithmetic_classes():
    cs = table(BAD, status={"stage1": "FAIL", "stage2": "FAIL"})
    for c in cs:
        c["bbox"] = [1, 1, 99, 99]
    both = Q.arithmetic_issues(cs)
    Q.run_reread(both, [("a", reader())])
    assert both[0]["class"] == "source_inconsistency"
    one = Q.arithmetic_issues(table(BAD, status={"stage1": "FAIL", "stage2": "PASS"}))
    Q.run_reread(one, [("a", reader())])
    single = Q.arithmetic_issues(table(BAD, status={"stage1": "FAIL"}))
    Q.run_reread(single, [("a", reader())])
    assert one[0]["class"] == "extraction_error"
    assert single[0]["class"] == "uncertain"


def test_missing_and_ambiguous_are_not_re_read():
    iss = Q.missing_issues(table(BAD, cols=("2031-32", "2031-32")))
    rec = Q.run_reread(iss, [("a", reader())])
    assert iss[0]["class"] == "unchecked" and rec["n_jobs"] == 0


def test_a_spot_confirmed_by_the_digital_text_is_not_read_again():
    iss = conflict_issue()
    text = lambda jobs: {j["key"]: {"text": j["raw"], "exact": True} for j in jobs}      # noqa: E731
    later = reader()
    Q.run_reread(iss, [("text", text), ("model", later)])
    assert later.calls == [] and iss[0]["class"] == "source_inconsistency"
    iss = conflict_issue()
    ocr = lambda jobs: {j["key"]: {"text": j["raw"]} for j in jobs}      # noqa: E731
    Q.run_reread(iss, [("ocr", ocr), ("model", later)])
    assert len(later.calls) == 2                                         # not the document's own text: still read


def test_own_misprint_is_the_documents_when_every_number_reads_again_and_keeps_its_place():
    from tests.test_quality_checks import KINDS
    iss = Q.arithmetic_issues(table(KINDS, cols=("2031",), status={"stage1": "FAIL"}))
    for c in iss[0]["evidence"]:
        c["location"]["bbox"] = [0, 0, 100, 100]

    def ocr(jobs):
        return {j["key"]: {"text": j["raw"], "box": [n, 0, n + 1, 1]} for n, j in enumerate(jobs)}
    Q.run_reread(iss, [("ocr", ocr)])
    loc = iss[0]["evidence"][0]["location"]
    assert iss[0]["class"] == "source_inconsistency" and loc["value_bbox"] == [0, 0, 1, 1]
    (m,) = Q.marks(iss, loc["document_id"], loc["page_physical"])
    assert len(m["boxes"]) == 3 and Q.marks(iss, loc["document_id"], loc["page_physical"] + 1) == []


def test_a_total_no_column_of_which_adds_up_is_not_shown_as_a_contradiction():
    rows = [("Gizmo staff", ["10.0", "9.0"]), ("Gizmo rent", ["5.5", "5.0"]), ("Total gizmo income", ["916.5", "814.0"])]
    iss = Q.arithmetic_issues(table(rows, status={"stage1": "FAIL", "stage2": "FAIL"}))
    for i in iss:
        i["evidence"][0]["location"]["bbox"] = [0, 0, 100, 100]
    Q.run_reread(iss, [("ocr", reader())])
    assert len(iss) == 2 and {i["class"] for i in iss} == {"uncertain"} and Q.contradictions(iss) == []


def test_a_total_in_a_single_column_is_a_misprint_only_when_one_digit_differs():
    def cls(total):
        rows = [("Gizmo staff", ["1,000"]), ("Gizmo rent", ["2,500"]), ("Total gizmo costs", [total])]
        iss = Q.arithmetic_issues(table(rows, cols=("2031",), status={"stage1": "FAIL", "stage2": "FAIL"}))
        iss[0]["evidence"][0]["location"]["bbox"] = [0, 0, 100, 100]
        Q.run_reread(iss, [("ocr", reader())])
        return iss[0]["class"]
    assert cls("3,700") == "source_inconsistency" and cls("9,120") == "uncertain"


def test_the_place_of_a_value_is_known_only_when_one_line_holds_it():
    from ticketgate.quality_store import _line_box
    lines = [{"text": "Gizmo loans", "box": [0, 0, 40, 10]}, {"text": "13.6", "box": [50, 0, 60, 10]},
             {"text": "Net loans", "box": [0, 20, 40, 30]}, {"text": "13.6", "box": [50, 20, 60, 30]}]
    job = {"bbox": [0, 0, 100, 100], "line": None, "raw": "13.6"}
    assert _line_box(lines, {**job, "label": "Net loans"}) == ([50, 20, 60, 30], True)
    assert _line_box(lines, {**job, "label": None}) == ([50, 0, 60, 10], False)
    assert _line_box(None, {**job, "label": None}) == (None, False)
