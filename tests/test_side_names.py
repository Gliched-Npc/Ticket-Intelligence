"""Units printed sideways beside the rows, outer names in the name column, and several tables in one region."""
from ticketgate import side_names as S


def _c(raw):
    return {"raw": raw, "kinds": ["year" if raw[:2] == "20" else "number" if raw[:1].isdigit() else "text"]}


def _row(label, *vals, y=None):
    return {"label": label, "reading_by_x": [_c(v) if v is not None else None for v in vals], **({"y": y} if y is not None else {})}


def _side(text, y0, y1, read=True):
    return {"text": text, "box": [10, y0, 30, y1], **({"sideways": True} if read else {})}


def _names(rows):
    return [{"text": r["label"], "box": [60, r["y"] - 8, 60 + 40 * len(r["label"].split()) + 40, r["y"] + 8]} for r in rows]


def _energy():
    names = ["Electricity", "Gas supply", "District heating", "Total energy use", "Electricity", "Gas supply", "District heating"]
    return [_row(n, "1", "2", y=100 + 30 * i) for i, n in enumerate(names)]


def test_a_total_closes_the_rows_above_it_and_takes_their_unit():
    rows = _energy()
    # the first unit is centred on the three rows without their total
    assert S.sideways(rows, _names(rows) + [_side("mWh", 100, 160), _side("Tonnes", 210, 290)]) == []
    assert [r["label"].split(" (")[-1].rstrip(")") for r in rows] == ["mWh"] * 4 + ["Tonnes"] * 3


def test_a_total_carried_over_from_the_page_before_gets_no_unit():
    rows = [_row("Total energy use", "9", y=100)] + [_row(n, "1", y=130 + 30 * i) for i, n in enumerate(["Electricity", "Gas supply", "Gross total"])]
    S.sideways(rows, _names(rows) + [_side("£'000", 125, 185)])
    assert rows[0]["label"] == "Total energy use" and rows[1]["label"] == "Electricity (£'000)"


def test_a_side_name_that_could_not_be_read_still_holds_its_rows():
    rows = _energy()
    said = S.sideways(rows, _names(rows) + [_side("u", 110, 150, read=False), _side("Tonnes", 210, 290)])
    assert rows[0]["label"] == "Electricity" and rows[4]["label"] == "Electricity (Tonnes)" and "could not be read" in said[0]


def test_a_side_name_that_fits_no_rows_is_said_not_given():
    rows = _energy()
    said = S.sideways(rows, _names(rows) + [_side("Tonnes", 100, 140)])
    assert "not certain" in said[0] and rows[0]["label"] == "Electricity"


def test_sideways_words_that_are_not_beside_the_names_are_left_alone():
    rows = _energy()
    axis = [{"text": "2019-20", "box": [300 + 40 * i, 90, 320 + 40 * i, 150], "sideways": True} for i in range(3)]
    assert S.sideways(rows, _names(rows) + axis) == []
    assert rows[0]["label"] == "Electricity"


def test_a_unit_in_the_name_column_goes_behind_the_name():
    cols, rows = [None, "2023-24", "2024-25"], [_row("m³", "Water consumption", "11", "12"), _row("", "Water per person", "9", "2")]
    assert S.outer_names(cols, None, rows)
    assert cols == ["2023-24", "2024-25"] and [r["label"] for r in rows] == ["Water consumption (m³)", "Water per person (m³)"]


def test_real_row_names_with_a_text_column_stay():
    cols, rows = [None, "2024"], [_row("Chief Executive", "Permanent", "11"), _row("Director", "Fixed term", "9")]
    assert not S.outer_names(cols, None, rows) and rows[0]["label"] == "Chief Executive"


def _region(rows, wrong=()):
    return {"title": "Pay", "unit": {"unit": None, "raw": None, "source": None}, "stage1": {"rows": [], "arithmetic": None},
            "stage2": {"rows": rows, "row_check": list(wrong)}}


def test_tables_with_a_blank_row_and_headings_of_their_own_are_split():
    rows = [_row("", "2024", "2023"), _row("Salary", "10", "9", y=50), _row("", None, None),
            _row("Total pay", "Lower", "Upper"), _row("Ratio", "5.1", "3.2", y=110)]
    parts = S.blank_row_parts(_region(rows), [{"text": "Ratio", "box": [0, 100, 40, 120]}], [0, 0, 300, 130])
    assert [p[0]["stage2"]["rows"][-1]["label"] for p in parts] == ["Salary", "Ratio"]
    assert parts[1][1] and not parts[0][1] and parts[0][0]["stage1"]["rows"] is None


def test_a_blank_row_inside_one_table_does_not_split_it():
    rows = [_row("", "2024", "2023"), _row("Salary", "10", "9", y=50), _row("", None, None), _row("Bonus", "5", "3", y=110)]
    assert len(S.blank_row_parts(_region(rows), [], [0, 0, 300, 130])) == 1


def test_an_outer_name_over_several_rows_holds_until_the_next_and_for_its_total():
    cols = [None, "2025"]
    rows = [_row("Tonnes of carbon", "Gas boilers", "11"), _row("", "Vans", "9"), _row("Total emissions", None, "20"), _row("£ thousand", "Bills", "7")]
    assert S.outer_names(cols, None, rows)
    assert [r["label"] for r in rows] == ["Gas boilers (Tonnes of carbon)", "Vans (Tonnes of carbon)", "Total emissions (Tonnes of carbon)", "Bills (£ thousand)"]


def test_a_side_name_on_two_lines_is_one_name():
    rows = [_row("Paper used", "9", y=100)]
    ream, equiv = _side("ream", 80, 120), _side("equiv.", 78, 122)
    equiv["box"][0], equiv["box"][2] = 31, 50
    assert S.sideways(rows, _names(rows) + [equiv, ream]) == [] and rows[0]["label"] == "Paper used (ream equiv.)"


def test_a_unit_read_upside_down_is_read_as_the_page_prints_it_elsewhere():
    lines = [_side("000.J", 100, 160, read=False), _side("£'000", 300, 360)]
    S.units_again(lines)
    assert lines[0]["text"] == "£'000" and lines[0]["sideways"]
    alone = [_side("000.J", 100, 160, read=False)]
    S.units_again(alone)
    assert alone[0]["text"] == "000.J"


def test_an_outer_name_the_reader_cut_short_is_the_whole_printed_one():
    rows = [_row("A4", "Paper used", "12")]
    a4, ream = _side("A4", 85, 115), _side("ream equiv.", 78, 122)
    ream["box"][0], ream["box"][2] = 31, 50
    assert S.outer_names([None, "2024-25"], None, rows, [a4, ream]) and rows[0]["label"] == "Paper used (A4 ream equiv.)"
