"""Colours, timelines, block charts and diagrams: the reader (own venv), and how its result is stored."""

from __future__ import annotations

import os
import subprocess

import pytest

from test_wave_b_chunking import F, _frozen_run
from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import conservation as V
from ticketgate.embedding import HashEmbedder

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PADDLE = os.path.join(ROOT, "work", ".venv-paddle", "Scripts", "python.exe")

FOUND = {
    "colour_matrix": {"key": [{"colour": "yellow", "meaning": "Asset"}, {"colour": "teal", "meaning": "Debt"}],
                      "rows": [{"row": ["Boats", "106"], "cells": [["2025", "Asset"], ["2026", "Asset"]]},
                               {"row": ["Nets", "(9)"], "cells": [["2026", "Debt"]]}], "bbox": [0, 0, 500, 300]},
    "timeline": {"labels": [{"label": "May", "events": ["Boat sold"]}], "bbox": [100, 400, 600, 900]},
    "blocks": {"items": [{"name": "AB", "value": "£59m", "colour": "red"}], "bbox": [700, 400, 900, 900]}}


@pytest.mark.skipif(not os.path.isfile(PADDLE), reason="OCR venv not installed")
@pytest.mark.parametrize("script", ["test_visual_read.py", "test_shape_values.py", "test_signs.py"])
def test_reader_on_drawn_pages(script):
    r = subprocess.run([PADDLE, "-I", os.path.join(ROOT, "extraction", script)],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr


def _build(tmp_path, visual, stage1_hash="s1"):
    pdf = F._text_pdf_n([[("F1", 10, 72, 700, "x")]], media=(612, 792))

    def ln(t, x, y):
        return {"text": t, "score": 0.99, "box": [x, y, x + 100.0, y + 20.0], "words": [{"text": t, "box": [x, y, x + 100, y + 20]}]}
    lines = [ln("June", 300.0, 420.0), ln("May", 300.0, 700.0), ln("Boat sold", 120.0, 720.0)]
    files = {
        "pages/p001/result.json": {
            "physical_index": 1, "printed_label": None, "printed_label_source": "none", "route": "SCANNED",
            "route_reason": "test", "ocr": {"n_lines": 3, "orientation": None}, "tables": [],
            "charts": [{"region": 0, "label": "image", "box_upright_150": [100, 400, 600, 900], "crop": None,
                        "status": "chart: not yet read"}]},
        "pages/p001/words.json": {"size": [1275, 1650], "lines": lines},
        "pages/p001/stage1.json": {"stage1_hash": "s1", "layout_regions": []}}
    if visual is not None:
        files["pages/p001/visual.json"] = {"page": 1, "stage1_hash": stage1_hash, "found": visual}
    doc = A.FrozenRunAdapter(_frozen_run(tmp_path, pdf, files)).build(pdf)
    chunks, info = C.document_chunks("t", "p", doc.source_sha256, doc, HashEmbedder())
    V.check_chunks(doc, chunks, info["skipped_blocks"])
    chart = next(c for c in chunks if c.kind == C.K_CHART)
    return [c for c in chunks if c.kind == C.K_FIGURE_TEXT], chart


def test_visual_reading_is_stored_as_text(tmp_path):
    got, chart = _build(tmp_path, FOUND)
    assert len({c.chunk_id for c in got}) == len(got) == 4       # 2 matrix rows, timeline, blocks; no nearest-month text
    text = "\n".join(c.text for c in got)
    assert "Row: Boats | 106\nAsset: first 2025, last 2026; coloured columns: 2025, 2026" in text
    assert "yellow = Asset; teal = Debt" in text and "May: Boat sold" in text and "AB: £59m (red block)" in text
    tl = next(c for c in got if c.meta["mode"] == "timeline")
    assert tl.meta["source_chunk_id"] == chart.chunk_id          # one figure, not two sources that disagree
    assert all(("approximate" in c.quality_flags) == (c.meta["mode"] != "blocks") and c.page_physical == 1 for c in got)


def test_an_event_between_two_labels_of_a_strip_is_stored_as_unclear(tmp_path):
    got, _ = _build(tmp_path, {"timeline": {"labels": [{"label": "May", "events": ["Boat sold"]}],
                                            "unclear": [["Nets mended", "between June and July"]], "bbox": [100, 400, 600, 900]}})
    assert [c.text.split("\n")[1:] for c in got if c.meta["mode"] == "timeline"] == [
        ["May: Boat sold"], ['Unclear when "Nets mended" is, its line meets the time line between June and July.']]


def test_every_part_of_a_timeline_says_when_what_and_what_its_signs_mean(tmp_path):
    got, _ = _build(tmp_path, {"timeline": {"sign_key": 4, "bbox": [100, 400, 600, 900], "labels": [
        {"label": "May", "events": ["Boat sold", "Nets: mended"], "signs": [["G1: Fleet", "G2: Crew"], []]},
        {"label": "June", "events": [], "signs": []},
        {"label": "July", "events": ["Crew hired"], "signs": [["G2: Crew", None]]}]}})
    assert [c.text.split("\n")[1:] for c in got if c.meta["mode"] == "timeline"] == [
        ["May: Boat sold", "The signs beside this event mean G1 - Fleet; G2 - Crew (key on page 4).", "May: Nets: mended", "No sign stands beside this event."],
        ["No event is shown for June."],
        ["July: Crew hired", "The signs beside this event mean G2 - Crew (key on page 4).", "A sign beside this event is not in the key."]]
    assert [c.text.split("\n")[1:] for c in got if c.meta["mode"] == "timeline_signs"] == [
        ["Events with the sign G1 - Fleet (key on page 4), 1 of the 3 events.", "May - Boat sold"],
        ["Events with the sign G2 - Crew (key on page 4), 2 of the 3 events.", "May - Boat sold", "July - Crew hired"]]


def test_the_lines_of_a_timeline_name_the_year_of_their_month():
    m = {"sign_key": 4, "labels": [{"label": "June", "events": ["Boat sold"], "signs": [["G1: Fleet"]]}, {"label": "October", "events": [], "signs": []},
                                   {"label": "February", "events": ["Crew hired"], "signs": [["G1: Fleet"]]}]}
    parts, by_sign = C.timeline_parts(m, "The season 2031-32")
    assert [p[0] for p in parts] == [f"{m} is {m} {y}, by the heading and the order of the months." for m, y in (("June", 2031), ("October", 2031), ("February", 2032))]
    assert parts[1][1] == "No event is shown for October 2031." and by_sign[0][1:] == ["June 2031 - Boat sold", "February 2032 - Crew hired"]


@pytest.mark.parametrize("labels,title,years", [
    (["Oct", "December", "February"], "The season 2031-32", ["2031", "2031", "2032"]),
    (["October", "December", "February"], "Our plan 2031\u20132032", ["2031", "2031", "2032"]),
    (["October", "December"], "The season 2031-32", []),                 # no new year between them: which year is not known
    (["October", "February"], "The season 2031", []),
    (["October", "February"], "Seasons 2031-32 and 2032-33", []),
    (["October", "February", "November"], "The season 2031-32", []),     # more than twelve months
    (["Week 1", "Week 2"], "The season 2031-32", []),
    (["October", "February"], "Phone 2031-45", [])])
def test_the_year_of_a_month_comes_from_the_title_only_when_it_is_certain(labels, title, years):
    assert C.month_years(labels, title) == years


def test_labels_by_coloured_area_are_stored_with_their_picture(tmp_path):
    got, chart = _build(tmp_path, {"label_areas": [{"bbox": [100, 400, 600, 900], "areas": [
        {"colour": "red", "labels": ["Wards", "Pharmacy"]}, {"colour": "dark grey", "labels": ["Kitchen", "Laundry"]}]}]})
    c = next(c for c in got if c.meta["mode"] == "label_areas")
    assert c.text.split("\n")[1:] == ['On the red area stand 2: "Wards"; "Pharmacy".', 'On the dark grey area stand 2: "Kitchen"; "Laundry".']
    assert c.meta["source_chunk_id"] == chart.chunk_id


def test_diagram_is_stored_box_by_box_the_fullest_first(tmp_path):
    note = "Note (the box below Board)"
    d = {"links": [["Board", "Fleet", "above", []], ["Board", note, "above", ["the line passes behind Reports"]],
                   ["Audit", note, "above", []], ["Fleet", "Harbour", "arrow", []], ["Audit", "Board", "beside", []]],
         "unclear": [{"where": "upper left of the page", "boxes": ["Nets"], "why": "has an end that reaches no box"}],
         "no_link": ["Ropes"], "areas": {"Reports": [note]}, "bbox": [100, 400, 600, 900]}
    got, chart = _build(tmp_path, {"diagram": d})
    c = next(c for c in got if c.meta["mode"] == "diagram")
    behind, near = "(the line passes behind Reports)", "see the lines next to this one."
    assert c.text.split("\n")[1:] == [
        C.DIAGRAM_NOTE,
        f'"Board" is linked by a line, side by side, with: "Audit". This box also has links to 2 below, {near}',
        f'Directly below "Board": "Fleet"; "{note}" {behind}. 2 boxes in all. This box also has links to 1 side by side, {near}',
        f'Directly above "Fleet": "Board". This box also has links to 1 with an arrow from it, {near}',
        f'"Fleet" leads by an arrow to: "Harbour". This box also has links to 1 above, {near}',
        f'Directly above "{note}": "Board" {behind}; "Audit". 2 boxes in all.',
        f'"Audit" is linked by a line, side by side, with: "Board". This box also has links to 1 below, {near}',
        f'Directly below "Audit": "{note}". This box also has links to 1 side by side, {near}',
        'Unclear on page 1 (printed none), upper left of the page: a line at "Nets" has an end that reaches no box; not read as a link.',
        'No link shown (no line found at the box): "Ropes".',
        f'Under the title "Reports" stand: "{note}".']
    assert c.meta["source_chunk_id"] == chart.chunk_id and "Boat sold" in chart.text      # the words as read stay stored


def _figure_page(texts, visual=None, caption=None):
    """A page that is one figure, with its lines at (text, x, y)."""
    from ticketgate import docmodel as D
    lines = [{"text": t, "score": 0.99, "box": [x, y, x + 10.0 * len(t), y + 20.0]} for t, x, y in texts]
    b = D.Block(block_id="c", kind=D.KIND_CHART, label="image", bbox=[0, 0, 600, 900], order=0, text="\n".join(t for t, *_ in texts),
                text_norm="", provenance=D.PROV_OCR, chart={"status": D.CHART_NOT_READ, "region": 0, "caption": caption, "ocr_lines": lines})
    return D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x",
                  size=[600, 900], blocks=[b], visual=visual), b


PORT = [("Figure 3: Port", 0, 10), ("Leaders", 200, 100), ("Board", 200, 200), ("Work", 200, 400),
        ("Dock", 0, 500), ("Yard", 200, 501), ("Quay", 400, 500)]
PORT_FOUND = {"diagram": {"links": [["Board", "Dock", "above", []]], "unclear": [], "no_link": ["Quay", "Yard"],
                          "areas": {"Work": ["Dock", "Quay", "Yard"], "Leaders": ["Board"]}, "bbox": [0, 100, 600, 520]}}


def test_boxes_and_titled_areas_are_said_in_the_order_of_the_page():
    from ticketgate import docmodel as D
    page, _ = _figure_page(PORT, PORT_FOUND)
    text = C.visual_chunks("t", "p", "s", D.Document("k", "s", "a", "v", 1, [page], {}), page, [])[0].text.split("\n")
    assert text[-4:] == [
        'No link shown (no line found at the box): "Yard"; "Quay".',
        'The titled areas stand one below the other, from the top down: "Leaders"; "Work".',
        'Under the title "Leaders" stand: "Board".', 'Under the title "Work" stand: "Dock"; "Yard"; "Quay".']
    assert PORT_FOUND["diagram"]["no_link"] == ["Quay", "Yard"]                   # the page's own reading is not changed


def test_a_box_that_has_the_name_of_a_box_in_another_area_keeps_its_own_place():
    from ticketgate import docmodel as D
    upper, lower = "Yard (the box below Board)", "Yard (the box below Head)"
    d = {"diagram": {**PORT_FOUND["diagram"], "no_link": [], "areas": {"Leaders": ["Board", upper], "Work": [lower, "Dock", "Quay"]}}}
    page, _ = _figure_page([*PORT[:3], ("Yard", 400, 200), *PORT[3:]], d)
    text = C.visual_chunks("t", "p", "s", D.Document("k", "s", "a", "v", 1, [page], {}), page, [])[0].text
    assert f'Under the title "Work" stand: "Dock"; "{lower}"; "Quay".' in text and f'stand: "Board"; "{upper}".' in text


def test_the_short_names_in_a_diagram_are_spelled_out():
    from ticketgate import docmodel as D
    board = "Note to HRB and HB(RC)"
    page, _ = _figure_page([PORT[0], ("Leaders", 200, 100), (board, 200, 200), *PORT[3:]], {"diagram": {
        **PORT_FOUND["diagram"], "links": [[board, "Dock", "above", []]], "areas": {"Work": ["Dock"], "Leaders": [board]}}})
    says = "The Harbour Repair Board (HRB) reports to the Harbour Board Repair-Committee (HB(RC)). The Rowing Club is open."
    other = D.Page(physical=2, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=None, blocks=[
        D.Block(block_id="o", kind=D.KIND_PARAGRAPH, label="text", bbox=None, order=0, text=says, text_norm=says, provenance=D.PROV_OCR)])
    text = C.visual_chunks("t", "p", "s", D.Document("k", "s", "a", "v", 2, [page, other], {}), page, [])[0].text
    assert text.split("\n")[-1] == "Short names: HB(RC) = Harbour Board Repair-Committee; HRB = Harbour Repair Board"


def test_a_small_word_is_not_the_first_letter_of_a_short_name():
    from ticketgate import docmodel as D
    says = "The Anchor and Rope Club (ARC) and the Office of Ferry Safety Inspection (OFSI) meet; a harbour repair board (HRB) does not."
    page = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=None, blocks=[
        D.Block(block_id="o", kind=D.KIND_PARAGRAPH, label="text", bbox=None, order=0, text=says, text_norm=says, provenance=D.PROV_OCR)])
    assert C.long_names(D.Document("k", "s", "a", "v", 1, [page], {}), "ARC, OFSI, HRB") == [
        "ARC = Anchor and Rope Club", "OFSI = Office of Ferry Safety Inspection", "HRB = harbour repair board"]


def test_the_order_of_areas_side_by_side_is_not_said():
    from ticketgate import docmodel as D
    page, _ = _figure_page([(t, x, 100 if t == "Work" else y) for t, x, y in PORT], PORT_FOUND)
    assert "from the top down" not in C.visual_chunks("t", "p", "s", D.Document("k", "s", "a", "v", 1, [page], {}), page, [])[0].text


def test_a_figure_without_a_caption_beside_it_gives_the_title_it_prints_itself():
    from ticketgate import docmodel as D
    from ticketgate.retrieve import named_figures

    def chart(texts, caption=None):
        page, b = _figure_page(texts, caption=caption)
        return C.chart_chunk("t", "p", "s", D.Document("k", "s", "a", "v", 1, [page], {}), page, b)
    c = chart(PORT)
    assert "\nNearby caption: Figure 3: Port (printed in the figure)\n" in c.text
    as_dict = {"kind": "chart", "text": c.text, "meta": c.meta, "page_physical": 1, "part_id": "p"}
    assert named_figures("What does Figure 3 show?", {c.chunk_id: as_dict}, []) == [c.chunk_id]
    assert "Nearby caption: Port map\n" in chart(PORT, "Port map").text
    assert "Nearby caption: none found\n" in chart([("44", 0, 10), *PORT[1:]]).text


def test_the_meaning_of_box_colours_is_stored_and_older_runs_without_it_still_load():
    d = {"links": [["Ward", "Theatre", "above", []]], "unclear": [], "no_link": [], "areas": {}}
    old = C.diagram_lines(d, "page 1")
    assert C.diagram_lines({**d, "colours": {"Care": ["Ward"], "": ["Theatre"]}}, "page 1") == old + [
        'Boxes in the colour that the key names "Care": "Ward".', 'Boxes in no single colour of the key: "Theatre".']


def test_a_box_line_says_that_another_line_there_is_unclear():
    d = {"links": [["Ward", "Theatre", "above", []]], "no_link": [], "areas": {},
         "unclear": [{"where": "upper left of the page", "boxes": ["Ward", "Pharmacy"], "why": "crosses or joins other lines"}]}
    assert C.diagram_lines(d, "page 1")[:2] == [
        'Directly below "Ward": "Theatre". Another line at this box is unclear, see below.', 'Directly above "Theatre": "Ward".']


def test_the_fullest_side_line_comes_first_and_the_lines_of_a_box_stay_together():
    d = {"links": [["Dock", "Hub", "beside", []], ["Hub", "Yard", "beside", []], ["Head", "Hub", "above", []]],
         "unclear": [], "no_link": [], "areas": {}}
    got = C.diagram_lines(d, "page 1")
    assert got[0].split("\n")[1] == ('"Hub" is linked by a line, side by side, with: "Dock"; "Yard". 2 boxes in all. '
                                     "This box also has links to 1 above, see the lines next to this one.")
    assert len(got) == 1                                          # Dock, Yard and Head stand in the lines of Hub
    for ln in "\n".join(got).split("\n"):                          # what completeness.stored_link reads
        box, items = ln.split(": ", 1)
        assert box.count('"') == 2 and items.startswith('"') and items.count('"') % 2 == 0


def _values(items, unsure=()):
    return {"values": {"items": items, "unsure": list(unsure), "says": ["Patients (thousands), last year in brackets"],
                       "bbox": [100, 400, 600, 900]}}


def _bubbles(*more, says=("Ferry assets (£m)", "(2030-31 £9.0m)")):
    v = _values([{"name": n, "value": x, "how": "printed together", "key": k} for n, x, k in (
        ("Boats", "4.0 (5.5)", "Fixed"), ("Piers", "3.0 (0.0)", "Fixed"), ("Cash", "1.0 (3.5)", "Current"),
        ("Ferry assets in 2031-32", "£8.0m; also printed there: (2030-31 £9.0m)", None), *more)])
    v["values"]["says"] = list(says)
    return v["values"]


def test_a_number_in_brackets_gets_the_period_the_figure_gives_it():
    assert C.two_periods(_bubbles()) == [
        "Boats (Fixed): 2031-32 = 4.0, 2030-31 = 5.5 (£m)", "Piers (Fixed): 2031-32 = 3.0, 2030-31 = 0.0 (£m)",
        "Cash (Current): 2031-32 = 1.0, 2030-31 = 3.5 (£m)", "Ferry assets in 2031-32: 2031-32 = £8.0m, 2030-31 = £9.0m",
        "By the colour key of the figure: Fixed, Current.",
        'In this figure the number in brackets is the value of 2030-31, not a minus: it prints "(2030-31 £9.0m)".']


def test_a_bracket_without_a_sure_period_is_left_as_printed():
    assert C.two_periods(_bubbles(says=["Ferry assets (£m)"])) is None                                   # the figure does not say it
    assert C.two_periods(_bubbles(says=["(2030-31 £9.0m)", "(2029-30 £7.0m)"])) is None                  # it says two things
    assert C.two_periods(_bubbles(("Loans", "(2.0)", "Fixed"))) is None                                   # here the bracket is a minus
    assert C.two_periods(dict(_bubbles(), unsure=[["2.0 (1.0)", "upper left of the page"]])) is None


def test_named_values_are_stored_with_what_the_figure_says(tmp_path):
    got, _ = _build(tmp_path, _values([{"name": "Eye clinic", "value": "12 (15)", "how": "printed together", "key": "Overnight"},
                                       {"name": "Births", "value": "44 (40)", "how": "in one shape", "key": None}]))
    says = 'the figure says: "Patients (thousands), last year in brackets"'
    assert "approximate" not in got[0].quality_flags                  # printed, with a sure name
    assert len(got) == 1 and got[0].text.split("\n")[1:] == [        # and no nearest-text pairing beside it
        f"Eye clinic (Overnight, by the colour key): 12 (15) (printed together; {says})", f"Births: 44 (40) (in one shape; {says})"]


def test_values_without_a_sure_name_are_said_with_their_place(tmp_path):
    got, _ = _build(tmp_path, _values([], [["44", "upper left of the page"]]))
    assert "approximate" in got[0].quality_flags
    text = "\n".join(c.text for c in got)
    assert "Value without a sure name, upper left of the page: 44; the figure says:" in text


def test_values_and_names_without_a_partner_are_both_stored(tmp_path):
    v = _values([{"name": "Ferry", "value": "9.4 weeks", "how": "in one shape", "key": None}], [["44", "upper left of the page"]])
    v["values"]["loose"] = [["Dry dock", "upper left of the page"]]
    text = "\n".join(c.text for c in _build(tmp_path, v)[0])
    assert "Ferry: 9.4 weeks" in text and "upper left of the page: 44" in text
    assert "Words whose value is not certain, upper left of the page: Dry dock" in text


def test_coloured_cells_with_a_text_are_stored_row_by_row(tmp_path):
    t = {"key": [{"colour": "light green", "meaning": "On track"}, {"colour": "light red", "meaning": "Late"}],
         "rows": [{"row": ["Slipway"], "cells": [["Spring", "94%", "On track"], ["Summer", "", "Late"]], "unclear": False},
                  {"row": ["Cranes"], "cells": [["Spring", "-", "Late"], ["Summer", "7%", "no colour"]], "unclear": True}],
         "loose": ["Harbour"], "above": ["2031"], "bbox": [100, 400, 600, 900]}
    got, _ = _build(tmp_path, {"colour_table": t})
    assert len(got) == 2 and "Row: Slipway\nSpring: 94% (On track)\nSummer: no text read (Late)\n" in got[0].text
    assert "Row: Cranes (unclear whether this is the whole name of the row)\nSpring: - (Late)\nSummer: 7% (no colour)" in got[1].text
    assert all("Harbour" in c.text and "2031" in c.text and "light green = On track" in c.text for c in got)


def test_a_word_that_lost_its_first_sign_is_flagged_not_changed():
    from ticketgate import docmodel as D

    def page(n, *texts):
        return D.Page(physical=n, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=None,
                      blocks=[D.Block(block_id=f"{n}.{i}", kind=D.KIND_PARAGRAPH, label="text", bbox=None, order=i, text=t, text_norm=t,
                                      provenance=D.PROV_OCR) for i, t in enumerate(texts)])
    fig = page(1, "arbour Office", "able Office", "Fee: Enil", "Room A100", "end date", "risk team")
    doc = D.Document("k", "s", "a", "v", 2, [fig, page(2, "The Harbour Office and the Harbour Office annex.", "One Table Office.",
                     "Fees were \u00a3nil and \u00a3100.", "Send date and send date; the end is near.", "Brisk teams, brisk teams.")], {})
    assert C.misread([b.text for b in fig.blocks], doc, fig) == [("arbour", "Harbour"), ("Enil", "\u00a3nil")]


def test_a_large_diagram_is_stored_in_parts():
    lines = [f"line {i} " + "x" * 90 for i in range(60)]
    parts = C._parts(lines)
    assert len(parts) == 3 and sum(parts, []) == lines and all(sum(map(len, p)) <= 2800 for p in parts)


def test_runs_without_a_visual_reading_still_load(tmp_path):
    assert not [c for c in _build(tmp_path, None)[0] if c.meta["label"] == "visual reading"]


def test_visual_reading_of_another_run_is_refused(tmp_path):
    with pytest.raises(A.FrozenRunMismatch):
        _build(tmp_path, FOUND, stage1_hash="other")


def test_a_reading_that_only_touches_a_figure_does_not_hide_its_text():
    from ticketgate import docmodel as D
    unsure = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x",
                    size=None, visual=dict(_values([], [["44", "upper left of the page"]])))
    pg = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x",
                size=None, visual={"timeline": {"labels": [], "bbox": [0, 0, 600, 900]}})

    def fig(*box):
        return D.Block(block_id="c", kind=D.KIND_CHART, label="chart", bbox=list(box), order=0, text="", text_norm="",
                       provenance=D.PROV_OCR)
    assert C._read_by_lines(pg, fig(0, 0, 620, 950)) and not C._read_by_lines(pg, fig(599, 899, 900, 1200))
    assert not C._read_by_lines(unsure, fig(100, 400, 600, 900))   # nothing was named: the older pairing stays
