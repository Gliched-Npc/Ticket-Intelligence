"""Rows of numbers that the layout model left as loose text are a table."""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extraction"))
import missed_tables as M


def line(text, x0, y, x1):
    return {"text": text, "box": [x0, y, x1, y + 20], "score": 0.99}


ROWS = [("Fees", "294", "312"), ("Paid out", "(354)", "(252)"), ("Change", "(60)", "60")]


def page(rows, step=30):
    out = [line("2025 2024", 480, 100, 700)]
    for i, (n, a, b) in enumerate(rows):
        y = 130 + step * i
        out += [line(n, 10, y, 120), line(a, 540 - 10 * len(a), y, 540), line(b, 700 - 10 * len(b), y, 700)]
    return out


def test_three_rows_in_the_same_columns_with_their_heading():
    assert M.find(page(ROWS), []) == [[6.0, 98.0, 704.0, 212.0]]
    assert M.regions(page(ROWS), [])[0]["label"] == "table"


def test_not_what_is_a_table_already_nor_figures_far_apart_or_too_few():
    assert M.find(page(ROWS), [[0, 90, 720, 220]]) == []
    assert M.find(page(ROWS[:2]), []) == []
    assert M.find(page(ROWS, step=120), []) == []
