"""Bars that the layout model left unmarked are a chart."""
import os, sys

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extraction"))
import missed_charts as M


def page(highs, wide=60):
    img = np.full((700, 900, 3), 255, np.uint8)
    lines = [{"text": "2033", "box": [130, 60, 180, 80]}]
    img[60:80, 100:122] = (30, 80, 120)                                  # the key
    for i, h in enumerate(highs):
        x = 100 + 150 * i
        img[500 - h:500, x:x + wide] = (30, 80, 120)
        lines += [{"text": str(h), "box": [x + 10, 475 - h, x + 50, 495 - h]}, {"text": "Mill", "box": [x + 5, 505, x + 55, 525]}]
    return img, lines


def test_bars_with_their_numbers_names_and_key():
    img, lines = page([300, 180, 90])
    (x0, y0, x1, y1), = M.find(img, lines, [])
    assert x0 <= 102 and y0 <= 62 and x1 >= 455 and y1 >= 525
    assert M.regions(img, lines, [])[0]["label"] == "chart"


def test_no_chart_where_one_is_known_or_the_blocks_are_as_long_or_few():
    assert M.find(*page([300, 180, 90]), [[0, 0, 900, 700]]) == []
    assert M.find(*page([200, 200, 200]), []) == [] == M.find(*page([300, 100]), [])
