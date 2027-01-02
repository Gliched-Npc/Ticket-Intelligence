"""extraction/tables_rebuild.py: columns from the places of the words."""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extraction"))
import tables_rebuild as T


def line(i, y, *words):
    """One read line of (text, left, right) words with the spaces between them."""
    out = []
    for k, (text, a, b) in enumerate(words):
        out += ([{"text": " ", "box": [words[k - 1][2], y, a, y + 20]}] if k else []) + [{"text": text, "box": [a, y, b, y + 20]}]
    return {"id": i, "text": " ".join(w[0] for w in words), "score": 0.99, "box": [words[0][1], y, words[-1][2], y + 20], "words": out}


def rows(r):
    return [(x["label"], [c and c["raw"] for c in x["reading_by_x"]]) for x in r["rows"]]


def test_a_dash_inside_a_phrase_is_no_empty_cell():
    r = T.rebuild([0, 0, 600, 200], [
        line(0, 10, ("Band", 10, 50)), line(1, 10, ("Left", 300, 340)), line(2, 10, ("Total", 480, 530)),
        line(3, 60, ("£10,000", 10, 80), ("-", 86, 94), ("£25,000", 100, 170)), line(4, 60, ("4", 320, 330)), line(5, 60, ("12", 505, 525)),
        line(6, 100, ("Cash", 10, 50), ("-", 56, 64), ("drawn", 70, 120)), line(7, 100, ("-", 320, 330)), line(8, 100, ("7", 515, 525))])
    assert rows(r) == [("£10,000 - £25,000", ["4", "12"]), ("Cash - drawn", ["-", "7"])]


def test_a_heading_word_between_two_columns_goes_with_the_word_beside_it():
    r = T.rebuild([0, 0, 600, 200], [
        line(0, 10, ("Pension", 280, 345), ("at", 351, 366), ("Real", 381, 414), ("increase", 420, 488)),
        line(1, 60, ("Ann", 10, 50)), line(2, 60, ("10", 320, 340)), line(3, 60, ("22", 450, 470)),
        line(4, 100, ("Bob", 10, 50)), line(5, 100, ("11", 320, 340)), line(6, 100, ("23", 450, 470))])
    assert r["column_header_labels"] == ["Pension at", "Real increase"]


def test_a_cell_that_starts_with_a_smaller_than_sign_keeps_its_text():
    assert T.otsl_grid("<otsl><fcel><£10,000<fcel>5<nl><fcel>a < b<ecel><nl></otsl>") == [[["<£10,000", "5"], ["a < b", ""]]]
    assert T.otsl_grid("<otsl><fcel>one\ntwo<fcel>5<nl></otsl>") == [[["one\ntwo", "5"]]]        # a cell of two lines
    assert T.html_grid("<table><tr><td><5%</td><td>a<br/>b</td></tr></table>") == [["<5%", "a b"]]


def test_the_words_of_a_row_name_stand_line_by_line():
    from tables_rebuild import in_reading_order
    tok = lambda text, x, y, line: {"text": text, "box": [x, y, x + 10 * len(text), y + 16], "line_id": line}
    toks = [tok("Agreement", 60, 10, 1), tok("Settlement", 90, 26, 2), tok("EU", 30, 10, 1), tok("Final", 30, 27, 2), tok("V", 5, 18, 3)]
    assert " ".join(t["text"] for t in in_reading_order(toks)) == "V EU Agreement Final Settlement"


def test_a_section_title_right_under_the_headings_is_no_heading():
    from tables_rebuild import grid_header_labels
    text, value = (lambda t: {"raw": t, "kinds": ["text"]}), {"raw": "7", "kinds": ["number"]}
    row = lambda *cells: {"label": "", "reading_by_x": list(cells)}
    title, line = row(text("Group"), None, None), row(text("Loans"), value, value)
    head = row(None, text("2025"), text("2024"))
    assert grid_header_labels([head, title, line, row(text("Core"), None, None), line]) == (1, ["", "2025", "2024"])
    assert grid_header_labels([head, title, line, line]) == (2, ["Group", "2025", "2024"])


def test_a_name_whose_cells_are_all_drawn_dashes_is_a_row_of_its_own():
    import numpy as np
    gray = np.full((300, 600), 255, np.uint8)
    lines = [line(0, 10, ("Name", 10, 50)), line(1, 10, ("Left", 300, 340)), line(2, 10, ("Total", 480, 530)),
             line(3, 60, ("Cash", 10, 50)), line(4, 60, ("40", 320, 340)), line(5, 60, ("12", 505, 525)),
             line(6, 95, ("Help", 10, 50), ("Limited", 56, 120)), line(7, 113, ("(net)", 10, 50)),
             line(8, 140, ("Homes", 10, 60)), line(9, 140, ("50", 320, 340)), line(10, 140, ("15", 505, 525))]
    assert rows(T.rebuild([0, 0, 600, 300], lines, None, gray))[1] == ("Help Limited", [None, None])
    gray[113:115, 325:335] = gray[113:115, 510:520] = 0              # its dashes, between the two lines of the name
    r = T.rebuild([0, 0, 600, 300], lines, None, gray)
    assert [x["label"] for x in r["rows"]] == ["Cash", "Help Limited (net)", "Homes"]
    assert [c["kinds"] for c in r["rows"][1]["reading_by_x"]] == [["dash_mark"]] * 2


def test_a_line_that_is_only_the_unit_gives_the_table_its_unit():
    def lines(*texts):
        return [{"text": t, "box": [10, 20 * i, 100, 20 * i + 15]} for i, t in enumerate(texts)]
    box, at = [0, 0, 200, 200], lambda *t: T.unit_lines(lines(*t), box)
    assert T.find_unit(at("A loan of £655bn was made", "In £ bn", "Cash paid", "118.8"))["unit"] == "£bn"
    assert T.find_unit(at("£000", "£000", "Rent"))["unit"] == "£000"
    assert at("Rent", "118", "£000", "5") == []                       # the unit of the rows below it only
    assert at("£m", "£000") == [] == at("A loan of £ bn size", "£5m") and T.unit_lines(lines("£m"), [300, 300, 400, 400]) == []
