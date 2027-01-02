"""The title a chart prints itself and the heading right above it."""
from types import SimpleNamespace as N

from ticketgate import chunking as K, docmodel as D


def line(text, x0, y0, x1, y1):
    return {"text": text, "score": 0.99, "box": [x0, y0, x1, y1]}


def chart(*lines):
    return N(kind=D.KIND_CHART, bbox=[100, 200, 500, 500], label="chart", flags=[], chart={"ocr_lines": [line(*q) for q in lines]})


def test_the_title_in_a_chart_and_not_a_name_on_its_axis():
    assert K._own_title(chart(("Staff by band, as at", 110, 210, 300, 230), ("31 March 2025 with trend:", 110, 232, 330, 252), ("40", 200, 300, 220, 320))) \
        == "Staff by band, as at 31 March 2025 with trend:"
    assert K._own_title(chart(("Total Managed", 180, 210, 300, 230), ("104", 320, 215, 350, 235), ("40", 200, 300, 220, 320))) == ""


def test_a_short_line_right_above_a_chart_is_its_heading():
    def text(t, x0, y0, x1, y1, kind=D.KIND_PARAGRAPH):
        return N(kind=kind, bbox=[x0, y0, x1, y1], label="text", flags=[], text=t)
    c = chart()
    assert K._heading_above(N(blocks=[text("Night Shift Staff", 20, 160, 90, 180), c]), c, ["Report", "Day staff"]) == ["Report", "Night Shift Staff"]
    assert K._heading_above(N(blocks=[text("Night Shift Staff", 20, 160, 90, 180), text("a column", 20, 190, 90, 400), c]), c, ["Day staff"]) == ["Day staff"]
    assert K._heading_above(N(blocks=[text("It grew\nin the last year.", 20, 160, 400, 180), c]), c, ["Day staff"]) == ["Day staff"]
