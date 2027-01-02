"""ticketgate/adapters.py: the numbers of a table reading held against the printed ones."""
from ticketgate import adapters as A
from ticketgate import docmodel as D


def reading(*rows):
    return D.Reading(name="stage2", reader="x", provenance="x", columns=["2025", "2024"], label_header="£m", headers_complete=True, arithmetic="PASS",
                     rows=[D.Row(label=name, cells=[D.Cell(raw=c, kinds=D.parse_number(c)[0] if c else ["missing"], value=D.parse_number(c)[1] if c else None) for c in cells]) for name, *cells in rows])


def printed(*texts, spelled=True):
    return [{"text": t, "score": 0.9, **({"spelled": True} if spelled else {})} for t in texts]


PAGE = ["In £m", "2025", "2024", "Cash69", "41", "(1,047)", "Other", "-", "£0.6"]


def test_numbers_are_held_against_the_print():
    good = reading(("Cash \\(^{69}\\)", "41", "-1,047"), ("Other", "_", "0.6"))
    assert A._against_print(good, printed(*PAGE)) == ({}, {})
    missing, extra = A._against_print(reading(("Cash69", "47", "1,047"), ("Other", "-", "0.6")), printed(*PAGE))
    assert set(missing) == {"41", "-1,047"} and set(extra) == {"47", "1,047"}


def test_without_drawn_letters_nothing_is_said():
    assert A._against_print(reading(("Cash", "41", "2")), printed(*PAGE, spelled=False)) is None


def test_an_underscore_is_a_dash():
    assert D.parse_number("_")[0] == ["dash_empty"]


def test_a_cell_one_reading_left_out_comes_from_the_other():
    shown = reading(("Cash", "41", None), ("", "7", "12"), ("Other", None, None))
    for r in shown.rows:
        r.cells.append(D.Cell(raw="9", kinds=["number"], value=9.0))
    other = reading(("Cash", "41", "(10)"), ("Stock", "7", "12"), ("Rest", "3", "4"))
    for r in other.rows:
        r.cells.append(D.Cell(raw="9", kinds=["number"], value=9.0))
    assert A._fill_empty(shown, other) == ["Cash / 2024: (10)", "Stock"]
    assert [r.label for r in shown.rows] == ["Cash", "Stock", "Other"] and shown.rows[0].cells[1].raw == "(10)" and shown.rows[2].cells[0].raw is None


def test_the_mark_of_a_footnote_is_no_part_of_a_value():
    assert D.parse_number("(1,234)⁵")[1] == -1234 and D.parse_number("£91,346³⁹")[1] == 91346
    assert A._numbers(["15–20³⁸"]) == {"15": 1, "-20": 1, "38": 1}


def test_a_reading_with_the_printed_numbers_stands():
    good, same, bad = (reading(("Cash", "41", "7"), ("Total", "50", "7")) for _ in range(3))
    good.flags.append(A.PRINT_OK); same.rows[0].label = "Cash Total"; bad.flags.append("in this reading, not printed: 47")
    assert A._settled(D.Q_FAILED, {"stage2": good, "stage1": same}, "stage2")[0] == D.Q_AGREED
    bad.rows[0].cells[0].raw = "47"
    assert A._settled(D.Q_UNRESOLVED, {"stage2": good, "stage1": bad}, "stage2")[0] == D.Q_STAGE2_SELECTED
    bad.flags.clear()
    assert A._settled(D.Q_UNRESOLVED, {"stage2": good, "stage1": bad}, "stage2") == (D.Q_UNRESOLVED, None)
    good.flags.clear()
    assert A._settled(D.Q_FAILED, {"stage2": good, "stage1": same}, "stage2") == (D.Q_FAILED, None)


def test_a_reading_that_holds_all_rows_of_the_other_stands():
    whole = reading(("Cash", "41", "7"), ("Loans", "9", "8"), ("Total", "50", "15"))
    part = reading(("Cash and Loans", "9", "8"), ("", "50", "15"))
    whole.flags.append(A.PRINT_OK); part.flags.append(A.PRINT_OK)
    settle = lambda: A._settled(D.Q_UNRESOLVED, {"stage2": whole, "stage1": part}, "stage2")[0]
    assert settle() == D.Q_STAGE2_SELECTED
    part.rows[0].cells[0].value = 41.0                               # another pairing of the same numbers: still open
    assert settle() == D.Q_UNRESOLVED
    part.rows[0].cells[0].value = 9.0
    whole.rows[0].label = ""
    assert settle() == D.Q_UNRESOLVED


def test_names_and_section_titles_come_from_the_reading_that_keeps_them_apart():
    r = reading(("value one Shares Assets: fair", "7", "8"), ("value two Loans", "5", "6"))
    r.label_header = "In m Assets: fair"
    other = reading(("Assets: fair value one", None, None), ("Shares", "7", "8"), ("Assets: fair value two", None, None), ("Loans", "5", "9"))
    assert A._names_from_other(r, other) and r.label_header == "£m"
    assert [(x.label, [c.raw for c in x.cells]) for x in r.rows] == [
        ("Assets: fair value one", [None, None]), ("Shares", ["7", "8"]), ("Assets: fair value two", [None, None]), ("Loans", ["5", "6"])]
    assert not A._names_from_other(reading(("Shares", "7", "8")), reading(("Bonds", "7", "8")))


def test_two_words_run_together_at_a_line_end_are_written_apart():
    r = reading(("Fund forgrowth", "aims andtackling climate change", "7"), ("Online inflow", "information", "8"))
    page = printed("Fund for", "aims and", "growth", "Fund tackling climate change", "infor-", "mation", "Online inflow", "x")
    assert A._words_as_printed(r, page) == ["for growth", "and tackling"]
    assert [r.rows[0].label, r.rows[0].cells[0].raw, r.rows[1].label, r.rows[1].cells[0].raw] == [
        "Fund for growth", "aims and tackling climate change", "Online inflow", "information"]
    assert A._words_as_printed(reading(("andtackling", "7", "8")), printed("elsewhere", "7")) == []         # not printed so: left
    named = reading(("Community in Liquidation", "7", "8"))
    assert A._words_as_printed(named, printed("Community in liquidation")) == ["liquidation"] and named.rows[0].label == "Community in liquidation"
    assert A._words_as_printed(reading(("Community", "7", "8")), printed("community COMMUNITY")) == []
    assert A._words_as_printed(reading(("Community", "7", "8")), printed("community", spelled=False)) == []


def test_the_words_of_a_text_layer_are_the_printed_ones():
    lines = [{"text": t, "score": 1.0, "source": "text_layer"} for t in PAGE]
    good = [reading(("Cash", "41", "2"))]
    assert A._against_print(good[0], lines) is not None
    assert A._against_print(good[0], [*lines, {"text": "Misc 7", "score": 0.5, "source": "ocr"}]) is None      # one line is not sure
