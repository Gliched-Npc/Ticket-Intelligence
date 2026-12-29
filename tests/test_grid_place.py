"""The second reader's table held against the printed numbers (extraction/grid_place.py)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extraction"))
import audit  # noqa: E402
import grid_place as G  # noqa: E402
import tables_rebuild as T  # noqa: E402


def _line(text, right, y):
    box = [right - 9 * len(text), y - 9, right, y + 9]
    return {"id": 0, "text": text, "box": box, "score": 0.99, "words": [{"text": text, "box": box}]}


def _page(rows, rights, step=40):
    """Printed cells, flush right in their columns; None prints nothing."""
    return [_line(c, x, 100 + step * i) for i, r in enumerate(rows) for c, x in zip(r, rights) if c]


def _place(grid, lines):
    out = G.place(T.grid_reading(grid), lines)
    return out, [[r["label"]] + [c["raw"] if c else "" for c in r["reading_by_x"]] for r in out["rows"]]


RIGHTS = [200, 320, 460, 600, 740]


def test_rows_that_slid_left_over_an_empty_cell_go_back():
    true = [["Item", "Note", "Boats", "Trams", "Total"], ["Oslo", "12.1", "4,100", "2,300", "6,400"], ["Bergen", "12.2", "3,200", "1,100", "4,300"],
            ["Molde", "", "710", "290", "1,000"], ["Narvik", "", "640", "–", "640"]]
    read = true[:3] + [["Molde", "710", "290", "1,000", ""], ["Narvik", "640", "–", "640", ""]]
    out, got = _place(read, _page(true, RIGHTS))
    assert got == true and [m["label"] for m in out["moved"]] == ["Molde", "Narvik"] and not out["wrong"]


def test_a_right_reading_is_left_alone_also_with_unread_dashes_and_numbers_in_names():
    true = [["Item", "2031", "2032", "2033"], ["Between 2 and 3 years", "–", "2", "9"], ["Between 3 and 4 years", "4", "–", "8"], ["Total", "4", "2", "17"]]
    lines = [l for l in _page(true, [400, 520, 640, 760]) if l["text"] != "–"]
    for l in lines:
        l["words"] = [{"text": w, "box": l["box"]} for w in l["text"].split()] if l["text"][0] == "B" else l["words"]
    out, got = _place(true, lines)
    assert got == true and not out["moved"] and not out["wrong"] and not out["filled"]


def test_a_number_the_reader_left_out_is_filled_in_or_the_row_is_marked():
    true = [["Item", "Boats", "Trams", "Total"], ["Oslo", "4,100", "2,300", "6,400"], ["Molde", "710", "290", "1,000"]]
    out, got = _place(true[:2] + [["Molde", "710", "290", ""]], _page(true, RIGHTS))
    assert got == true and out["filled"][0]["value"] == "1,000"
    out, _ = _place([r[:3] for r in true], _page(true, RIGHTS))              # the whole column, heading and all
    assert {w["flag"] for w in out["wrong"]} == {"printed_number_left_out"} and len(out["wrong"]) == 2


def test_a_repeated_heading_the_reader_left_out_comes_back_with_its_column():
    true = [["In £m", "Level 1", "Level 2", "Level 1", "Level 2"], ["Boats", "7,327", "1,316", "6,788", "5,456"], ["Trams", "2,285", "748", "527", "519"]]
    read = [["In £m", "Level 1", "Level 2", "Level 2"], ["Boats", "7,327", "1,316", "6,788"], ["Trams", "2,285", "748", "527"]]
    out, got = _place(read, _page(true, RIGHTS))
    assert got == true and out["added"][0]["heading"] == "Level 1" and not out["wrong"]


def test_two_tables_in_one_region_have_their_own_columns():
    true = [["Item", "", "2031", "2032"], ["Oslo", "", "4,100", "2,300"], ["Molde", "", "710", "290"], ["", "", "", ""],
            ["Pay", "Low", "Middle", "High"], ["Oslo", "11", "22", "33"], ["Molde", "44", "55", "66"]]
    out, got = _place(true, _page(true, RIGHTS))
    assert got == true and not out["moved"] and not out["wrong"]


def test_bracketed_counts_are_values_and_a_unit_is_none():
    kinds = {t: T.classify(t)[0] for t in ("5(3)", "-(1)", "1(-)", "126(13)", "£000", "£0", "397,733(69,726)")}
    assert kinds == {"5(3)": "number_bracketed", "-(1)": "number_bracketed", "1(-)": "number_bracketed", "126(13)": "number_bracketed",
                     "£000": "text", "£0": "text", "397,733(69,726)": "text"}
    assert T.grid_header_labels(T.grid_reading([["Item", "Level 1", "Other"], ["", "-(1)", "5(3)"]]))[0] == 1


def test_values_in_the_column_names_fail_a_reading():
    assert T.values_in_headings(["55–60 (75-80)", "2024-25", "Within 1 year", "31 March 2025", None]) == ["55–60 (75-80)"]
    assert "no value stands in its column names" in audit.RULE


def test_the_line_under_a_heading_gives_its_columns():
    import numpy as np
    import tables_rebuild as T
    from ticketgate import group_heads as H
    gray = np.full((200, 700), 255, np.uint8)
    gray[40:42, 150:390] = 30                    # under "Company", over three columns
    gray[40:42, 440:690] = 30
    gray[70:72, 0:700] = 30                      # as wide as the table: no heading's line
    rules = T.head_rules(gray, [0, 0, 700, 200], 90)
    assert [[r[0], r[2]] for r in rules] == [[150, 390], [440, 690]]
    c = lambda t: {"raw": t, "kinds": ["text"]} if t else None
    head = [[c("Company"), None, None, c("Group"), None, None], [c(x) for x in ("Pipes", "Works", "Offices", "Labs", "Ventures", "Total")]]
    line = [{"text": t, "box": [x, 15, x + 70, 33], "words": [{"text": t, "box": [x, 15, x + 70, 33]}]} for t, x in (("Company", 285), ("Group", 585))]
    ranges = [[160, 200], [240, 290], [330, 380], [450, 500], [550, 590], [640, 685]]
    out, off, said = H.over_columns(head, line, ranges, rules)
    assert H.spread(out)[0] == ["Company"] * 3 + ["Group"] * 3 and not off and not said


def test_a_space_lost_at_the_end_of_a_line_in_a_cell_comes_back():
    ln = lambda t, y, x=0: {"text": t, "box": [x, y, x + 200, y + 20]}
    lines = [ln("Risks faces", 0), ln("increasing costs", 24), ln("over", 48), ln("head", 0, 400), ln("overhead", 72)]
    lines[3]["box"] = [0, 60, 200, 80]
    assert G.unglue([["Risks facesincreasing costs", "overhead", "12"]], lines) == [["Risks faces increasing costs", "overhead", "12"]]


def test_words_glued_inside_a_printed_line_come_apart():
    lines = [{"text": "spend more on defence from 2027.", "box": [0, 0, 100, 20]}, {"text": "funded by a budget", "box": [0, 22, 90, 42]}]
    assert G.unglue([["more ondefence from 2027,funded by a budget"]], lines) == [["more on defence from 2027, funded by a budget"]]


def test_the_mark_of_a_footnote_comes_from_the_page():
    lines = [{"text": t, "box": [0, 40 * i, 90, 40 * i + 20]} for i, t in enumerate(["Rishi Sunak⁵²", "15–20³⁸", "Fees⁶⁹", "Total 7"])]
    assert G.unglue([["Rishi Sunak", "15-2038", "Fees\\(^{69}\\)", "Total 7"]], lines) == [["Rishi Sunak⁵²", "15–20³⁸", "Fees⁶⁹", "Total 7"]]
