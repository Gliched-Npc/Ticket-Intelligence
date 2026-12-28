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


def chart(boxes, lines=()):
    """boxes: {name: (x, y)}, each 160 x 50; the name "Team#2" prints as Team."""
    p = Page()
    for q in lines:
        p.line(*q)
    for t, (x, y) in boxes.items():
        p.box(x, y, 160, 50, t.split("#")[0])
    return p


def head(p, x, y, dx, dy):
    """A filled arrowhead with its tip at x, y, pointing along dx, dy."""
    p_ = [(x, y), (x - 14 * dx + 7 * dy, y - 14 * dy + 7 * dx), (x - 14 * dx - 7 * dy, y - 14 * dy - 7 * dx)]
    cv2.fillPoly(p.img, [np.array(p_, np.int32)], (60, 60, 60))


def links(p):
    d = p.read()["diagram"]
    return [(a, k, b) for a, b, k, _ in d["links"]], d


TREE = {"Board": (500, 60), "Audit": (100, 400), "Team": (500, 400), "Risk": (900, 400)}
SPLIT = [(580, 100, 580, 420), (180, 250, 980, 250), (180, 250, 180, 420), (980, 250, 980, 420)]


def test_one_line_that_splits_joins_the_box_above_to_all_below():
    got, d = links(chart(TREE, SPLIT))
    assert got == [("Board", "above", t) for t in ("Audit", "Team", "Risk")] and not d["unclear"] and not d["no_link"]


def test_lines_through_frames_and_behind_a_title():
    p = Page()
    p.box(60, 40, 1000, 200, "", (250, 230, 230), NAVY)
    p.box(60, 400, 1000, 300, "", (250, 230, 230), NAVY)
    p.line(580, 100, 580, 520)
    p.box(480, 350, 200, 50, "Reports", RED, None)              # the title of the lower frame, over the line
    p.box(500, 90, 160, 50, "Board")
    p.box(500, 500, 160, 50, "Note")
    p.box(100, 500, 160, 50, "Spare")
    p.box(1100, 900, 60, 40, "Page 9")
    got, d = links(p)
    assert got == [("Board", "above", "Note")] and d["links"][0][3] == ["the line passes behind Reports"]
    assert d["areas"] == {"Reports": ["Spare", "Note"]} and d["no_link"] == ["Spare"] and not d["unclear"]


def test_arrowheads_give_the_direction():
    p = chart({"Order": (100, 100), "Check": (500, 100), "Ship": (500, 400), "File": (100, 400)},
              [(260, 125, 495, 125), (580, 150, 580, 400), (260, 425, 500, 425)])
    head(p, 497, 125, 1, 0)
    head(p, 580, 154, 0, -1)
    head(p, 264, 425, -1, 0)
    head(p, 496, 425, 1, 0)
    got, d = links(p)
    assert sorted(got) == [("File", "beside", "Ship"), ("Order", "arrow", "Check"), ("Ship", "arrow", "Check")]
    assert next(x[3] for x in d["links"] if x[0] == "File") == ["arrows at both ends"]


def test_side_link_and_two_boxes_of_one_name():
    got, _ = links(chart({"Board": (400, 60), "Panel": (800, 60), "Panel#2": (400, 300)}, [(560, 85, 800, 85), (480, 100, 480, 300)]))
    assert got == [("Board", "beside", "Panel (the box beside Board)"), ("Board", "above", "Panel (the box below Board)")]


def test_crossing_lines_are_unclear():
    got, d = links(chart({"A one": (500, 60), "B two": (500, 400), "C three": (100, 230), "D four": (900, 230), "E five": (500, 600)},
                         [(580, 100, 580, 400), (260, 255, 900, 255), (580, 450, 580, 600)]))
    assert got == [("B two", "above", "E five")]
    assert [sorted(u["boxes"]) for u in d["unclear"]] == [["A one", "B two", "C three", "D four"]]


def test_line_that_ends_nowhere_is_unclear_and_a_box_without_lines_is_said():
    got, d = links(chart(dict(TREE, Lone=(300, 250)), [(580, 100, 580, 420), (180, 200, 180, 420), (980, 400, 980, 445)]))
    assert got == [("Board", "above", "Team")] and d["no_link"] == ["Lone", "Risk"]
    assert [(u["boxes"], u["where"]) for u in d["unclear"]] == [(["Audit"], "upper left of the page")]


def test_things_with_boxes_and_lines_that_are_no_diagram():
    p = Page()                                                    # a table grid
    for r in range(4):
        for c in range(4):
            p.box(100 + 160 * c, 100 + 60 * r, 160, 60, f"Cell {r}{c}")
    assert not p.read()
    p = Page()                                                    # bars over the grid of a chart
    for y in range(100, 601, 100):
        p.line(80, y, 900, y)
    for i, (t, h) in enumerate((("North", 450), ("South", 300), ("East", 380), ("12", 200))):
        p.box(150 + 180 * i, 600 - h, 100, h, t, RED, None)
    assert not p.read()
    p = Page()                                                    # one grid line behind three bars
    p.line(80, 500, 900, 500)
    for i, t in enumerate(("North", "South", "East")):
        p.box(150 + 180 * i, 480, 100, 120, t, RED, None)
    assert not p.read()
    p = Page()                                                    # stacked bars whose parts are joined by lines
    for i in range(3):
        for j in range(2):
            if i:
                p.line(50 + 200 * i, 250 + 200 * j, 100 + 200 * i, 250 + 200 * j)
            p.box(100 + 200 * i, 200 + 200 * j, 150, 100, f"{i}{j}.5%", GOLD, None)
    assert not p.read()
    p = Page()                                                    # framed paragraphs, a rule between them
    p.box(100, 100, 900, 150, "First paragraph")
    p.line(100, 300, 1000, 300)
    p.box(100, 350, 900, 150, "Second paragraph")
    p.box(100, 510, 900, 150, "Third paragraph")
    assert not p.read()


def test_a_name_is_read_by_word_when_ocr_runs_over_two_boxes():
    p = chart({"Board": (400, 60)}, [(480, 100, 480, 200), (300, 200, 660, 200), (300, 200, 300, 300), (660, 200, 660, 300)])
    p.box(220, 300, 160, 50)
    p.box(580, 300, 160, 50)
    p.lines.append({"text": "Fiscal Economic", "box": [260, 315, 700, 335], "words": [
        {"text": "Fiscal", "box": [260, 315, 340, 335]}, {"text": " ", "box": [450, 315, 460, 335]},
        {"text": "Economic", "box": [610, 315, 700, 335]}]})
    assert links(p)[0] == [("Board", "above", "Fiscal"), ("Board", "above", "Economic")]


if __name__ == "__main__":
    tests = [f for n, f in list(globals().items()) if n.startswith("test_")]
    for f in tests:
        f()
        print("ok", f.__name__)
