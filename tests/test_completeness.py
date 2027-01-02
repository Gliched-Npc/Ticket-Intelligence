"""A list in an answer against the list the evidence holds (ticketgate/completeness.py): made-up hospital, shipping and
theatre documents. Each claim is real on its own; the set is what is checked. Right answers must stay "answered"."""

from __future__ import annotations

import pytest

from ticketgate import answer as A
from ticketgate import completeness as CP
from ticketgate import docmodel as D
from ticketgate import verify as V
from ticketgate.chunking import diagram_lines


def _chunk(cid, kind, text, meta, page=3):
    return {"chunk_id": cid, "kind": kind, "text": text, "meta": meta, "quality_class": "text_layer", "quality_flags": [],
            "page_physical": page, "page_printed": str(page), "part_id": "p1", "text_sha256": "x" + cid}


def _table(columns, rows, tid="t1", page=3, joined=None):
    base = {"table_key": tid, "title": "Table", "unit": None, "unit_raw": None, "heading_chain": [], "headers_complete": True,
            "arithmetic": {}, **({"joined_chunk_id": joined} if joined else {})}
    out = [_chunk(tid, "table", "Columns: Name | " + " | ".join(columns) + "\nRows:\n" + "\n".join(
        f"{r[0]}: " + " | ".join(r[1:]) for r in rows), dict(base, alternate_differs=0), page)]
    for i, (label, *raws) in enumerate(rows):
        cells = [{"column": c, "raw": raw or None, "kinds": D.parse_number(raw)[0] if raw else ["empty"],
                  "value": D.parse_number(raw)[1] if raw else None} for c, raw in zip(columns, raws)]
        out.append(_chunk(f"{tid}r{i}", "table_row", f"Table row: {label}\n" + "\n".join(f"{c}: {x}" for c, x in zip(columns, raws)),
                          dict(base, row_index=i, row_label=label, table_chunk_id=tid, alternate_row=None, cells=cells), page))
    return out


def _claim(citation="C1", text="", quote="", value="", row="", col=""):
    return {"text": text, "citation": citation, "quote": quote, "value": value, "value_type": "number" if row else "text",
            "row_label": row, "column_header": col, "period": "", "sender": "", "date_as_written": ""}


def _verify(chunks, question, answer, claims, calcs=()):
    thread = [{"id": "M1", "chunk_id": "m1", "message_ref": "r1", "from": "a@example.test", "date_as_written": "Mon, 1 Jan 2031",
               "position": 1, "source": "top", "message_id_header": "<a@example.test>", "text": question, "text_sha256": "xm1"}]
    q = {"qid": "Q1", "message": "M1", "position": 1, "quote": question}
    ch = {c["chunk_id"]: c for c in chunks}
    pack = A.Pack(thread=thread, questions=[q], instructions=[], ranked={"Q1": list(ch)}, chunks=ch)
    prompt = pack.fit(10 ** 9, lambda s: len(s.split()))
    label = {cid: k for k, cid in pack.labels.items()}
    claims = [dict(c, citation=label[c["citation"]] if c["citation"] in label else c["citation"]) for c in claims]
    a = {"qid": "Q1", "status": "answered", "answer": answer, "citations": sorted({c["citation"] for c in claims}),
         "calculations": list(calcs), "instructions_applied": [], "quality_notes": [], "missing_evidence": [], "conflicts": [],
         "asks": [{"ask_id": "A1", "status": "supported", "claims": claims}]}
    (out,) = V.verify_answers({"answers": [a]}, pack, prompt, reduced=set(), fallback=False)
    assert all(r["verified"] for r in out["asks"][0]["claims"]), out["flags"]
    return out, [f for f in out["flags"] if f.startswith(V.FLAG_LIST)]


# --- the parts of a total --------------------------------------------------------------------------------------------------

BEDS = _table(["2031", "2030"], [
    ("Day surgery", "120", "110"), ("Total for outpatient units", "120", "110"),
    ("Cardiology", "44", "40"), ("Children", "30", "31"), ("Maternity", "26", "24"), ("Total for wards", "100", "95"),
    ("Recovery", "9", "8"), ("Total for other units", "9", "8")])
FREIGHT = _table(["Tonnes (m)", "Share %"], [
    ("Containers", "4.1", "41%"), ("Coal", "2.2", "22%"), ("Ore", "1.8", "18%"), ("Dry bulk", "4.0", "40%"),
    ("Returned cargo", "(0.6)", "-6%"), ("Oil", "2.5", "25%"), ("Of which: crude", "2.0", "20%"), ("Gas", "–", "–"),
    ("Total cargo", "10.0", "100%")])


def _parts(chunks, question, total, members, tail="", answer=None, table="t1"):
    rows = {c["meta"]["row_label"]: c for c in chunks if c["kind"] == "table_row"}

    def cl(name):
        x = rows[name]["meta"]["cells"][0]
        cid = rows[name]["meta"]["table_chunk_id"]
        text = next(c for c in chunks if c["chunk_id"] == cid)["text"]
        quote = next(ln for ln in text.splitlines() if ln.startswith(name + ":"))
        return _claim(cid, f"{name} is {x['raw']}", quote, x["raw"], name, x["column"])
    said = ", ".join(f"{m} ({rows[m]['meta']['cells'][0]['raw']})" for m in members)
    return _verify(chunks, question, answer or f"{total} is {rows[total]['meta']['cells'][0]['raw']}. The parts are {said}.{tail}",
                   [cl(n) for n in [total, *members]])


Q_BEDS = "How many beds are there in total for wards in 2031, and which wards make it up?"
Q_CARGO = "What was the total cargo in tonnes, and which kinds make it up?"


@pytest.mark.parametrize("chunks,question,total,members", [
    (BEDS, Q_BEDS, "Total for wards", ["Cardiology", "Children", "Maternity"]),
    (BEDS, "Which unit makes up the total for outpatient units?", "Total for outpatient units", ["Day surgery"]),
    (FREIGHT, Q_CARGO, "Total cargo", ["Containers", "Dry bulk", "Returned cargo", "Oil"]),           # the subtotal
    (FREIGHT, Q_CARGO, "Total cargo", ["Containers", "Coal", "Ore", "Returned cargo", "Oil"]),        # or its parts
    (FREIGHT, Q_CARGO, "Total cargo", ["Containers", "Dry bulk", "Returned cargo", "Oil", "Of which: crude"]),
])
def test_a_whole_list_is_not_flagged(chunks, question, total, members):
    out, hits = _parts(chunks, question, total, members)
    assert not hits and out["status"] == "answered", out["flags"]


@pytest.mark.parametrize("chunks,question,total,members,named", [
    (BEDS, Q_BEDS, "Total for wards", ["Day surgery", "Cardiology", "Maternity"], ["Day surgery", "Children"]),
    (BEDS, Q_BEDS, "Total for wards", ["Cardiology", "Children", "Maternity", "Recovery"], ["Recovery"]),
    (BEDS, Q_BEDS, "Total for wards", ["Cardiology", "Children"], ["Maternity"]),
    (FREIGHT, Q_CARGO, "Total cargo", ["Containers", "Dry bulk", "Oil"], ["Returned cargo"]),
    (FREIGHT, Q_CARGO, "Total cargo", ["Containers", "Coal", "Returned cargo", "Oil"], ["Dry bulk"]),
])
def test_a_wrong_list_of_parts_is_said_and_sent_to_repair(chunks, question, total, members, named):
    out, hits = _parts(chunks, question, total, members)
    assert hits and all(any(f"'{n}'" in h for h in hits) for n in named), out["flags"]
    assert out["status"] == "partly" and out["asks"][0]["status"] == "partly"
    assert [rc["detail"] for rc in out["repair_candidates"] if rc["category"] == "incomplete_list"] == hits
    assert "(only partly)" in out["answer"]


@pytest.mark.parametrize("question,tail", [
    ("How many beds are there in total for wards, and what is the largest ward?", ""),
    ("How many beds are there in total for wards, and which of the wards that make it up have more than 40?", ""),
    ("How many beds are there in total for wards, and how many are in cardiology?", ""),
    (Q_BEDS, " These are the largest ones, among others."),
])
def test_a_question_or_answer_for_some_of_the_parts_is_not_flagged(question, tail):
    out, hits = _parts(BEDS, question, "Total for wards", ["Cardiology"], tail)
    assert not hits and out["status"] == "answered", out["flags"]


def test_a_row_named_as_not_part_of_the_total_is_not_flagged():
    _, hits = _parts(BEDS, Q_BEDS, "Total for wards", ["Cardiology", "Children", "Maternity", "Recovery"], answer=(
        "Total for wards is 100: Cardiology (44), Children (30) and Maternity (26). Recovery (9) is not part of it."))
    assert not hits


def test_the_answer_itself_says_what_a_total_comprises():
    _, hits = _parts(BEDS, "How many beds are there in total for wards in 2031?", "Total for wards", ["Cardiology", "Recovery"],
                     answer="Total for wards is 100. It comprises Cardiology (44) and Recovery (9).")
    assert any("'Recovery'" in h for h in hits) and any("'Children'" in h for h in hits)


def test_a_table_joined_over_pages_is_one_table():
    first = _table(["2031"], [("Tugs", "7"), ("Total for harbour craft", "7"), ("Ferries", "12")], "t1", 3, joined="j")
    second = _table(["2031"], [("Tankers", "20"), ("Total for sea-going ships", "32")], "t2", 4, joined="j")
    chunks = first + second
    question = "What is the total for sea-going ships, and which types make it up?"
    assert not _parts(chunks, question, "Total for sea-going ships", ["Ferries", "Tankers"])[1]
    hits = _parts(chunks, question, "Total for sea-going ships", ["Tugs", "Tankers"])[1]
    assert any("'Tugs'" in h for h in hits) and any("'Ferries'" in h for h in hits)


def test_a_total_that_no_rows_add_up_to():
    """Its own rows given in full say nothing wrong; another list cannot be confirmed and says so."""
    t = _table(["2031"], [("Plays", "10"), ("Concerts", "20"), ("Talks", "5"), ("Total events", "99")])
    question = "What is the total of events, and which kinds make it up?"
    assert not _parts(t, question, "Total events", ["Plays", "Concerts", "Talks"])[1]
    out, hits = _parts(t, question, "Total events", ["Plays", "Talks"])
    assert len(hits) == 1 and "could not be confirmed" in hits[0] and out["status"] == "partly"


def test_the_total_may_stand_above_its_parts():
    t = _table(["2031", "2030"], [("Total staff", "60", "50"), ("Nurses", "40", "35"), ("Doctors", "15", "10"), ("Porters", "5", "5")])
    question = "What is the total staff number, and which groups make it up?"
    assert not _parts(t, question, "Total staff", ["Nurses", "Doctors", "Porters"])[1]
    assert "'Porters'" in _parts(t, question, "Total staff", ["Nurses", "Doctors"])[1][0]


# --- rows of one kind, scattered over the table ----------------------------------------------------------------------------

PORT = _table(["2031", "2030"], [
    ("7 / Tug hire / Owing", "60", "50"), ("7 / Tug hire / Reserve", "(200)", "(300)"), ("8 / Crane works / Owing", "20", "25"),
    ("8 / Crane works / Reserve", "(700)", "(600)"), ("9 / Court cases / Owing", "–", "–"), ("9 / Court cases / Reserve", "(80)", "(90)"),
    ("Reserves (Note 4)", "(985)", "(990)")])
Q_KIND = "Do the reserves for 2031 add up to the printed total?"


def _kind(question, rows, answer, calc=False, claimed=None):
    cells = {c["meta"]["row_label"]: c["meta"]["cells"][0]["raw"] for c in PORT[1:]}
    claims = [_claim("t1", f"{r} is {cells[r]}", next(ln for ln in PORT[0]["text"].splitlines() if ln.startswith(r + ":")), cells[r], r, "2031")
              for r in claimed or rows]
    calcs = [{"description": "Sum", "operation": "sum", "operands": [{"role": "item", "value": cells[r], "chunk": "C1", "unit": ""} for r in rows],
              "result": "", "unit": ""}] if calc else []
    return _verify(PORT, question, answer, claims, calcs)


TUG, CRANE, COURT = "7 / Tug hire / Reserve", "8 / Crane works / Reserve", "9 / Court cases / Reserve"


@pytest.mark.parametrize("question,calc", [(Q_KIND, False), ("What is the sum of the reserves for 2031?", True)])
def test_a_row_of_the_same_kind_left_out_of_a_sum_is_said(question, calc):
    out, hits = _kind(question, [TUG, CRANE], "Tug hire (200) and Crane works (700) come to (900).", calc)
    assert len(hits) == 1 and f"'{COURT}' ((80))" in hits[0] and "Owing" not in hits[0], out["flags"]
    assert out["status"] == "partly" and any(rc["category"] == "incomplete_list" for rc in out["repair_candidates"])


@pytest.mark.parametrize("question,rows,answer", [
    (Q_KIND, [TUG, CRANE, COURT], "Tug hire (200), Crane works (700) and Court cases (80) come to (980)."),
    (Q_KIND, [TUG, CRANE], "Tug hire (200), Crane works (700) and Court cases come to (980)."),                 # named without a claim
    (Q_KIND, [TUG, CRANE], "The three reserves of (200), (700) and (80) come to (980)."),                       # its amount is given
    ("What do the reserves for tug hire and crane works add up to?", [TUG, CRANE], "(200) and (700) come to (900)."),
    ("What do the two largest reserves add up to?", [TUG, CRANE], "(200) and (700) come to (900)."),
    ("What do these amounts add up to?", [TUG, CRANE], "(200) and (700) come to (900)."),                       # no kind is asked for
])
def test_a_sum_of_all_or_of_chosen_rows_is_not_flagged(question, rows, answer):
    out, hits = _kind(question, rows, answer, calc=True)
    assert not hits, out["flags"]


def test_rows_given_only_in_the_calculation_count_too():
    out, hits = _kind(Q_KIND, [TUG, CRANE], "No: they come to (900), not (985).", calc=True, claimed=["Reserves (Note 4)"])
    assert len(hits) == 1 and f"'{COURT}' ((80))" in hits[0] and out["status"] == "partly", out["flags"]
    assert not _kind(Q_KIND, [TUG, CRANE, COURT], "No: they come to (980), not (985).", calc=True, claimed=["Reserves (Note 4)"])[1]


def test_an_empty_row_of_the_same_kind_is_not_missed():
    rows = ["7 / Tug hire / Owing", "8 / Crane works / Owing"]
    assert not _kind("What is the sum of all amounts owing for 2031?", rows, "60 and 20 come to 80.", calc=True)[1]


# --- stored lists -----------------------------------------------------------------------------------------------------------

def _figure(mode, lines, cid="f1"):
    return _chunk(cid, "figure_text", "\n".join(lines), {"mode": mode, "heading_chain": [], "note": "", "label": "visual reading"})


SHIP = _figure("diagram", diagram_lines({"links": [
    ["Harbour Master", "Port Office (Night)", "above", []], ["Port Office (Night)", "Pilots", "above", []],
    ["Port Office (Night)", "Crane Crew", "above", []], ["Port Office (Night)", "Customs Desk", "beside", ["dashed line"]],
    ["Safety Panel", "Port Office (Night)", "beside", []]], "unclear": [], "no_link": ["Canteen"], "areas": {}}, "page 3"))


def _line(chunk, start):
    """The stored line that starts so; else the one that holds these words (a link stands in the line of one of its boxes)."""
    lines = chunk["text"].splitlines()
    return next((ln for ln in lines if ln.startswith(start)), None) or next(ln for ln in lines if start in ln)


def _boxes(question, answer, start, value):
    return _verify([SHIP], question, answer, [_claim("f1", answer, _line(SHIP, start), value)])


def test_a_neighbour_left_out_is_said():
    out, hits = _boxes("Which teams are linked beside the Port Office (Night)?", "The Safety Panel is linked beside it.",
                       '"Safety Panel"', "Safety Panel")
    assert len(hits) == 1 and "'Customs Desk'" in hits[0] and out["status"] == "partly"


def test_a_box_below_left_out_is_said():
    _, hits = _boxes("Which teams sit directly under the Port Office (Night)?", "The Pilots sit directly under it.",
                     'Directly below "Port Office', "Pilots")
    assert len(hits) == 1 and "'Crane Crew'" in hits[0]


@pytest.mark.parametrize("question,answer,start,value", [
    ("Which teams are linked beside the Port Office (Night)?", "The Customs Desk and the Safety Panel.", '"Safety Panel"', "Safety Panel"),
    ("Which teams sit directly under the port office?", "Pilots & crane crew.", 'Directly below "Port Office', "Pilots"),
    ("What is directly above the Port Office (Night)?", "The Harbour Master.", '"Harbour Master"', "Harbour Master"),
    ("Which team is linked to the Port Office (Night) by a dashed line?", "The Customs Desk.", '"Customs Desk"', "Customs Desk"),
    ("Is the Safety Panel linked beside the Port Office (Night)?", "Yes, the Safety Panel is linked beside it.", '"Safety Panel"',
     "Safety Panel"),
    ("Which teams sit directly under the Port Office (Night)?", "Among others, the Pilots.", 'Directly below "Port Office', "Pilots"),
])
def test_a_right_answer_about_boxes_is_not_flagged(question, answer, start, value):
    out, hits = _boxes(question, answer, start, value)
    assert not hits and out["status"] == "answered", out["flags"]


def test_a_box_that_shares_a_word_with_another_is_not_taken_for_it():
    f = _figure("diagram", diagram_lines({"links": [["Port Board", "Safety Report", "above", []], ["Port Board", "Safety Panel", "beside", []],
                                                    ["Port Board", "Dredging", "beside", []]], "unclear": [], "no_link": [], "areas": {}}, "page 3"))
    line = _line(f, "Directly below")
    assert not _verify([f], "Which boxes are under the Port Board?", "The Safety Report.", [_claim("f1", "", line, "Safety Report")])[1]


SEASON = _figure("timeline", ["Timeline on page 3 (read from the lines).", "May: New theatre roof finished.",
                              "May: Youth orchestra toured Denmark.", "June: Box office moved online."])


@pytest.mark.parametrize("question,answer,wrong", [
    ("Which events are shown for May?", "The theatre roof was finished.", True),
    ("Which events are shown for May?", "Finishing the new roof, and the youth orchestra touring Denmark.", False),
    ("Which events are shown for June?", "The box office moving online.", False),
    ("In which month was the theatre roof finished?", "The roof was finished in May.", False),
])
def test_the_events_of_a_timeline(question, answer, wrong):
    line = "June: Box office moved online." if "June" in question else "May: New theatre roof finished."
    out, hits = _verify([SEASON], question, answer, [_claim("f1", answer, line, line.split(": ")[1])])
    assert bool(hits) == wrong and out["status"] == ("partly" if wrong else "answered"), out["flags"]
    assert not wrong or "Denmark" in hits[0]


ROTA = _figure("colour_matrix", ["Row: Ward 4 | Repairs", "Closed: first 2031, last 2034; coloured columns: 2031, 2032, 2033, 2034",
                                 "Colour key: red = Closed; green = Open"])


@pytest.mark.parametrize("question,answer,wrong", [
    ("In which years is the row for repairs coloured as closed?", "In 2031 and 2032.", True),
    ("In which years is the row for repairs coloured as closed?", "From 2031 to 2034.", False),
    ("In which years is the row for repairs coloured as closed?", "In 2031, 2032, 2033 and 2034.", False),
    ("Until which year is the row for repairs coloured?", "Until 2034.", False),
])
def test_the_coloured_columns_of_a_row(question, answer, wrong):
    line = _line(ROTA, "Closed")
    _, hits = _verify([ROTA], question, answer, [_claim("f1", answer, line, "2034" if "2034" in answer else "2031")])
    assert bool(hits) == wrong and (not wrong or "'2033'; '2034'" in hits[0])


BLOCKS = _figure("blocks", ["Block chart on page 3 (read from the colours).", "North clinic: £9m (red block)", "South clinic: £4m (blue block)",
                            "Pharmacy: £2m (red block)"])


@pytest.mark.parametrize("question,wrong", [
    ("List all the units in the chart with their funding.", True),
    ("Which units are shown in red?", False),
    ("How much did the North clinic and the Pharmacy each get?", False),
])
def test_the_blocks_of_a_chart(question, wrong):
    answer = "North clinic got £9m and the Pharmacy £2m."
    _, hits = _verify([BLOCKS], question, answer, [_claim("f1", "North clinic got £9m", "North clinic: £9m (red block)", "£9m")])
    assert bool(hits) == wrong and (not wrong or "'South clinic'" in hits[0])


def test_what_a_question_asks_for():
    for text in ("which projects make it up?", "Identify which committees are linked beside it", "What are the parts?",
                 "What events took place?", "List the items and their amounts"):
        assert CP.asked_for(text) == "set", text
    for text in ("Which project is the largest?", "In which month was it signed?", "what type of item does its colour show?"):
        assert CP.asked_for(text) == "one", text
    assert CP.asked_for("What is directly above the board?") == "open"
