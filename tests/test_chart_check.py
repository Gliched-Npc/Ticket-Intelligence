"""A chart read by the local model counts only as far as the page confirms it (extraction/chart_check.py)."""
import os
import sys

import pytest

np = pytest.importorskip("numpy")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extraction"))
import chart_check as K  # noqa: E402

RED, GREEN = (180, 30, 40), (130, 200, 180)
BOX = [0, 0, 700, 400]
YEARS = ["2031", "2032", "2033", "2034"]


def _line(text, x, y, w=None):
    w = w or 9 * len(text)
    box = [x - w / 2, y - 9, x + w / 2, y + 9]
    return {"id": 0, "text": text, "box": box, "score": 0.99, "words": [{"text": text, "box": box}]}


def _bars(a, b, printed=True):
    """Two bars per year, one pixel per unit above y = 300, grey grid lines, a scale at the left and a legend."""
    img = np.full((400, 700, 3), 255, np.uint8)
    lines = [_line("Boats and trams in 2030 for every year", 350, 12)]
    for v in range(0, 251, 50):
        img[300 - v:302 - v, 60:690] = 170
        lines.append(_line(str(v), 30, 300 - v))
    for i, y in enumerate(YEARS):
        x = 130 + 150 * i
        img[300 - a[i]:300, x - 40:x] = RED
        img[300 - b[i]:300, x + 2:x + 42] = GREEN
        lines.append(_line(y, x, 325))
        if printed:
            lines += [_line(str(a[i]), x - 20, 300 - a[i] - 12), _line(str(b[i]), x + 22, 300 - b[i] - 12)]
    for x, name, c in ((200, "Boats", RED), (400, "Trams", GREEN)):
        img[362:376, x - 45:x - 31] = c
        lines.append(_line(name, x, 370))
    return img, lines


def _read(a, b):
    return [["", "Boats", "Trams"]] + [[y, str(p), str(q)] for y, p, q in zip(YEARS, a, b)]


A, B = [123, 87, 141, 166], [64, 112, 95, 38]


def _texts(got):
    return [[v and v["text"] for v in r["values"]] for r in got["rows"]]


def test_printed_values_are_confirmed_under_their_year_and_colour():
    img, lines = _bars(A, B)
    got = K.check(_read(A, B), BOX, lines, img)
    assert got["how"] == "printed" and [r["name"] for r in got["rows"]] == YEARS
    assert _texts(got) == [[str(a), str(b)] for a, b in zip(A, B)]
    assert all(v["sure"] for r in got["rows"] for v in r["values"])
    assert not got["left_over"] and not any(r["beside"] for r in got["rows"])      # the title's 2030 is no value


@pytest.mark.parametrize("a, b", [
    (B, A),                                       # the two series swapped
    ([87, 123, 166, 141], [112, 64, 38, 95]),     # the right numbers under the wrong years
    ([1, 2, 3, 4], [5, 6, 7, 8]),                 # invented
])
def test_a_reading_the_page_contradicts_is_none(a, b):
    img, lines = _bars(A, B)
    assert K.check(_read(a, b), BOX, lines, img) is None


def test_bars_without_numbers_are_measured_and_a_wrong_estimate_is_none():
    img, lines = _bars(A, B, printed=False)
    got = K.check(_read([125, 85, 140, 165], [65, 110, 95, 40]), BOX, lines, img)
    assert got["how"] == "measured" and _texts(got) == [["about 124", "about 64"], ["about 88", "about 112"], ["about 140", "about 96"], ["about 166", "about 38"]]      # what the page shows, not the guess
    assert K.check(_read([60, 85, 200, 165], [65, 160, 95, 90]), BOX, lines, img) is None


def test_a_chart_without_a_legend_for_its_series_is_none():
    img, lines = _bars(A, B)
    assert K.check(_read(A, B), BOX, [l for l in lines if l["text"] != "Trams"], img) is None


def test_period_names_printed_sideways_are_an_axis():
    import chart_check as K
    names = ["2020-21", "2021-22", "2022-23", "2023-24"]
    lines = [[(n, [100 + 30 * i, 300, 131 + 30 * i, 393])] for i, n in enumerate(names)]
    k, at, step, _ = K._axis(names, lines)
    assert k == 0 and round(step) == 30


def test_bars_in_another_shade_than_the_legend_are_measured_not_taken_as_no_bar():
    import numpy as np
    import chart_check as K
    img = np.full((300, 400, 3), 255, np.uint8)
    at, step = [100, 160, 220, 280], 60
    for x, h in zip(at, (40, 80, 120, 60)):
        img[250 - h:250, x - 15:x + 15] = (157, 157, 157)
    edge = [("0", [10, 244, 30, 256], 0.0), ("200", [10, 44, 30, 56], 200.0)]
    colours = [(180, 30, 30), (208, 208, 208)]
    assert K._shade(img, at, step, colours, 1, edge) == (157, 157, 157)
    assert K._shade(np.full_like(img, 255), at, step, colours, 1, edge) is None


def test_the_colour_of_a_blurred_legend_mark_is_its_body():
    img = np.full((60, 200, 3), 255, np.uint8)
    img[17:43, 37:63] = (228, 245, 244)          # the rim a scan leaves around the mark
    img[20:40, 40:60] = (47, 127, 121)
    assert K._swatch(img, [70, 18, 120, 42]) == ((47, 127, 121), False)


def test_a_key_printed_as_one_row_is_not_taken_for_the_axis():
    """Bars in three parts, the parts named down the side of the reading and in one row under the chart."""
    img, lines = np.full((400, 700, 3), 255, np.uint8), []
    parts = {"Boats": RED, "Trams": GREEN, "Trains": (60, 90, 200)}
    rows = [["", *YEARS]] + [[n] + [str(40 + 7 * i + 3 * j) for i in range(4)] for j, n in enumerate(parts)]
    for i, y in enumerate(YEARS):
        x, foot = 130 + 150 * i, 300
        lines.append(_line(y, x, 325))
        for r, c in zip(rows[1:], parts.values()):
            v = int(r[i + 1])
            img[foot - v:foot, x - 40:x + 40] = c
            lines.append(_line(str(v), x, foot - v / 2))
            foot -= v
    for x, (name, c) in zip((200, 350, 500), parts.items()):
        img[362:376, x - 48:x - 34] = c
        lines.append(_line(name, x, 370))
    got = K.check(rows, BOX, lines, img)
    assert [r["name"] for r in got["rows"]] == YEARS and got["series"] == list(parts)
    assert _texts(got) == [list(r) for r in zip(*(r[1:] for r in rows[1:]))]


def test_bars_are_measured_from_the_lines_not_from_numbers_printed_a_little_above_them():
    img, lines = _bars(A, B, printed=False)
    for l in lines:
        if l["text"].isdigit() and l["box"][2] < 60:
            l["box"][1:] = l["box"][1] - 6, l["box"][2], l["box"][3] - 6       # its word has the same box
    got = K.check(_read([125, 85, 140, 165], [65, 110, 95, 40]), BOX, lines, img)
    assert all(abs(int(v[6:]) - x) <= 2 for row, true in zip(_texts(got), zip(A, B)) for v, x in zip(row, true))
