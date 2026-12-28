"""Stand-alone check of visual_read on drawn pages (run in .venv-paddle; tests/test_visual_read.py launches it).
  python -I test_visual_read.py"""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import cv2
import numpy as np
import visual_read as V

RED, GOLD, TEAL, NAVY = (180, 32, 36), (255, 214, 110), (130, 200, 178), (18, 44, 64)


class Page:
    def __init__(self):
        self.img, self.lines = np.full((1000, 1200, 3), 255, np.uint8), []

    def box(self, x, y, w, h, text="", fill=(255, 255, 255), edge=(0, 0, 0)):
        cv2.rectangle(self.img, (x, y), (x + w, y + h), fill, -1)
        if edge:
            cv2.rectangle(self.img, (x, y), (x + w, y + h), edge, 2)
        if text:
            self.text(x + w // 2 - 15, y + h // 2 - 8, text)

    def text(self, x, y, text):
        self.lines.append({"text": text, "box": [x, y, x + 30, y + 16]})

    def line(self, *p):
        cv2.line(self.img, p[:2], p[2:], (60, 60, 60), 3)

    def read(self):
        return V.read(self.img, self.lines)


def matrix(key=True):
    p = Page()
    for r, name in enumerate(["Item", "Boats", "Nets", "Boats"]):
        p.box(50, 50 + 50 * r, 150, 50, name)
        for c in range(4):
            fill = {1: GOLD, 2: TEAL, 3: TEAL}[r] if r and c in {1: (0, 1), 2: (1, 2, 3), 3: (3,)}[r] else (255, 255, 255)
            p.box(200 + 80 * c, 50 + 50 * r, 80, 50, "" if r else f"Q{c + 1}", fill)
    if key:
        for i, (f, t) in enumerate([(GOLD, "Asset"), (TEAL, "Debt")]):
            p.box(100 + 300 * i, 400, 50, 30, "", f)
            p.text(165 + 300 * i, 407, t)
    return p


def test_colour_matrix_rows_and_key():
    m = matrix().read()["colour_matrix"]
    assert [(r["row"], r["cells"]) for r in m["rows"]] == [
        (["Boats"], [["Q1", "Asset"], ["Q2", "Asset"]]), (["Nets"], [["Q2", "Debt"], ["Q3", "Debt"], ["Q4", "Debt"]]),
        (["Boats"], [["Q4", "Debt"]])]            # two rows with one name stay two rows


def test_colours_without_a_key_are_not_guessed():
    assert "colour_matrix" not in matrix(key=False).read()


def cell(p, r, c, text, w=1):
    p.box(200 + 80 * c, 50 + 50 * r, 80 * w, 50, text)


def test_text_in_the_table_is_not_a_key():
    p = matrix(key=False)
    cell(p, 1, 2, "paid")
    cell(p, 2, 0, "late")
    assert "colour_matrix" not in p.read()
    p = matrix()                                     # a word beside a cell against the real key: in doubt, nothing
    cell(p, 1, 2, "paid")
    assert "colour_matrix" not in p.read()
    p = matrix()                                     # a number is no meaning: the key still stands
    cell(p, 1, 2, "5")
    m = p.read()["colour_matrix"]
    assert m["rows"][0]["cells"] == [["Q1", "Asset"], ["Q2", "Asset"]] and m["rows"][1]["cells"][1] == ["Q3", "Debt"]


def test_two_keys_with_other_meanings_give_no_reading():
    p = matrix()
    p.box(100, 600, 50, 30, "", GOLD)
    p.text(165, 607, "High risk")
    assert "colour_matrix" not in p.read()


def test_bar_over_three_columns_names_all_three():
    p = matrix()
    p.box(200, 100, 240, 50, "", GOLD)
    assert p.read()["colour_matrix"]["rows"][0]["cells"] == [["Q1", "Asset"], ["Q2", "Asset"], ["Q3", "Asset"]]


def test_a_wider_last_column_is_a_column():
    p = matrix()
    p.box(520, 50, 160, 50, "Later")
    p.box(520, 150, 160, 50, "", TEAL)
    for y in (100, 200):
        p.box(520, y, 160, 50)
    assert p.read()["colour_matrix"]["rows"][1]["cells"][-1] == ["Later", "Debt"]


def test_missing_heading_gives_no_reading():
    p = matrix()
    p.lines = [ln for ln in p.lines if ln["text"] != "Q2"]
    assert "colour_matrix" not in p.read()


def test_event_belongs_to_the_label_above_not_the_nearest():
    p = Page()
    p.line(600, 60, 600, 900)
    for y, m in ((60, "May"), (300, "June"), (600, "July")):
        p.box(540, y, 120, 40, m, RED)
    for x, y, e in ((100, 230, "late May"), (800, 400, "in June"), (100, 760, "in July")):
        p.line(400 if x == 100 else 800, y + 25, 600, y + 25)
        p.box(x, y, 300, 50, e)
    assert [(t["label"], t["events"]) for t in p.read()["timeline"]["labels"]] == [
        ("May", ["late May"]), ("June", ["in June"]), ("July", ["in July"])]


def test_organisation_chart_is_not_a_timeline():
    p = Page()
    p.line(600, 100, 600, 500)
    p.line(300, 300, 900, 300)
    for x, y, t in ((500, 60, "Board"), (200, 400, "Audit"), (500, 400, "Team"), (800, 400, "Risk")):
        p.line(x + 100, 300, x + 100, 420)
        p.box(x, y, 200, 60, t)
    assert "timeline" not in p.read()


def blocks(vals):
    p = Page()
    for (x, y, w, h), f, t in zip([(50, 50, 400, 500), (450, 50, 300, 300), (450, 350, 300, 200)], (RED, NAVY, GOLD), vals):
        p.box(x, y, w, h, t, f, None)
    p.box(50, 900, 60, 40, "Page 9", RED, None)    # a coloured page number is not part of the chart
    return p.read()


def test_block_chart():
    assert [(b["name"], b["value"], b["colour"]) for b in blocks(["AB £59m", "CD £20m", "EF £6m"])["blocks"]["items"]] == [
        ("AB", "£59m", "red"), ("CD", "£20m", "dark blue"), ("EF", "£6m", "yellow")]


def test_coloured_boxes_whose_size_does_not_follow_the_value_are_not_a_chart():
    assert "blocks" not in blocks(["AB £6m", "CD £20m", "EF £59m"])


def test_blocks_that_are_not_plain_amounts_are_left_out():
    for vals in (["AB £59m", "CD £20m", "EF -£6m"], ["AB £59m", "CD £20m", "EF (£6m)"], ["AB 10-15m", "CD 8-9m", "EF 2-3m"],
                 ["Goal 3", "Goal 2", "Goal 1"], ["AB 2019", "CD 2018", "EF 2017"], ["AB £59m", "CD £20m", "EF other"],
                 ["AB £59m", "CD 20%", "EF £6m"], ["AB £59m", "CD £20.5.1", "EF £6m"]):
        assert "blocks" not in blocks(vals), vals


if __name__ == "__main__":
    tests = [f for n, f in list(globals().items()) if n.startswith("test_")]
    for f in tests:
        f()
        print("ok", f.__name__)
