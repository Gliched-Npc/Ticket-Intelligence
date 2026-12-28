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
    d = p.read()
    assert list(d) == ["values"] and not d["values"]["items"]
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


def test_words_on_a_line_belong_to_that_line():
    p = chart({"Ward": (100, 100), "Theatre": (700, 100), "Clinic": (100, 500), "Home": (700, 500)},
              [(260, 125, 700, 125), (180, 150, 180, 500), (260, 525, 700, 525)])
    word(p, 480, 142, "by porter")                              # under the line
    p.img[505:545, 440:520] = 255                               # words that cut the line in two
    word(p, 480, 525, "fit to go")
    word(p, 480, 700, "far from any line")
    _, d = links(p)
    assert [(a, b, how) for a, b, _, how in d["links"]] == [
        ("Ward", "Theatre", ["the words 'by porter' stand at the line"]), ("Ward", "Clinic", []),
        ("Clinic", "Home", ["the words 'fit to go' stand at the line"])] and not d["unclear"]


def test_words_near_two_lines_belong_to_neither():
    p = chart({"Dock": (100, 100), "Yard": (700, 100), "Rail": (100, 168), "Road": (700, 168)}, [(260, 145, 700, 145), (260, 173, 700, 173)])
    word(p, 480, 159, "weekly")
    assert all(not how for *_, how in p.read()["diagram"]["links"])


def dashed(p, x0, x1, y):
    for x in range(x0, x1, 10):
        cv2.line(p.img, (x, y), (min(x + 5, x1), y), (60, 60, 60), 2)


def styles(second=False):
    p = chart({"Depot": (100, 100), "Port": (600, 100), "Office": (100, 400)}, [(180, 150, 180, 400)])
    dashed(p, 260, 600, 125)
    for y, t in ((700, "Lends staff to"), (740, "Owns")):
        word(p, 270 + 5 * len(t), y, t)
    dashed(p, 200, 255, 700)
    p.line(200, 740, 255, 740)
    if second:                                                  # another dashed line with another meaning
        word(p, 290, 780, "Pays")
        dashed(p, 200, 255, 780)
    return p.read()["diagram"]["links"]


def test_a_key_explains_dashed_and_solid_lines():
    assert [x[3] for x in styles()] == [["dashed line, in the key: Lends staff to"], ["solid line, in the key: Owns"]]
    assert [x[3] for x in styles(second=True)] == [["dashed line"], []]


def word(p, cx, cy, text):
    w = 5 * len(text)
    p.lines.append({"text": text, "box": [cx - w, cy - 10, cx + w, cy + 10]})


def bubbles(items, r=40, key=(), title=None):
    """items: (x, y, colour, [(dx, dy, text)]) with the texts placed from the centre of the disc."""
    p = Page()
    for x, y, c, texts in items:
        cv2.circle(p.img, (x, y), r, c, -1)
        for dx, dy, t in texts:
            word(p, x + dx, y + dy, t)
    for i, (c, t) in enumerate(key):
        cv2.circle(p.img, (60, 800 + 40 * i), 9, c, -1)
        word(p, 80 + 5 * len(t), 800 + 40 * i, t)
    if title:
        word(p, 500, 125, title)
    return p


def pairs(p):
    v = p.read()["values"]
    return [(i["name"], i["value"], i["key"]) for i in v["items"]], v


def test_name_and_value_printed_together_beside_a_bubble():
    at = [(200, 200, RED), (600, 200, NAVY), (200, 500, NAVY), (800, 500, RED)]
    names = [("Knee surgery", "31 (28)"), ("Eye clinic", "12 (15)"), ("Knee surgery", "7 (9)"), ("Births", "44 (40)")]
    got, v = pairs(bubbles([(x, y, c, [(0, 60, n), (0, 80, a)]) for (x, y, c), (n, a) in zip(at, names)],
                           key=[(RED, "Day patients"), (NAVY, "Overnight")], title="Patients (thousands), last year in brackets"))
    assert got == [("Knee surgery", "31 (28)", "Day patients"), ("Eye clinic", "12 (15)", "Overnight"),
                   ("Knee surgery", "7 (9)", "Overnight"), ("Births", "44 (40)", "Day patients")]
    assert v["says"] == ["Patients (thousands), last year in brackets"] and not v["unsure"]


def test_one_name_twice_without_a_key_is_unsure():
    got, v = pairs(bubbles([(x, 200, RED, [(0, 60, n), (0, 80, a)]) for x, n, a in ((200, "Beds", "31"), (500, "Beds", "12"), (800, "Staff", "7"))]))
    assert not got and [u[0] for u in v["unsure"]] == ["31", "12", "7"]


def test_value_in_the_bubble_and_the_name_outside():
    three = [(200, "Grain", "£4m"), (500, "Coal", "£9m"), (800, "Cars", "£2m")]
    for dy in (-62, 62):
        assert pairs(bubbles([(x, 300, NAVY, [(0, 0, a), (0, dy, n)]) for x, n, a in three]))[0] == [(n, a, None) for _, n, a in three]
    got, v = pairs(bubbles([(x, 300, NAVY, [(0, 0, a), (0, -62 if i else 62, n)]) for i, (x, n, a) in enumerate(three)]))
    assert not got and v["unsure"][0] == ["£4m", "upper left of the page"]         # not the same side for all
    got, _ = pairs(bubbles([(x, 300, NAVY, [(0, 0, a), (0, -62, n), (0, 62, "or " + n)]) for x, n, a in three]))
    assert not got                                              # two names each
    got, _ = pairs(bubbles([(300, 200 + 110 * i, NAVY, [(0, 0, a), (0, 55, n)]) for i, (_, n, a) in enumerate(three)]))
    assert not got                                              # a name halfway between two bubbles
    got, _ = pairs(bubbles([(x, 300, NAVY, [(0, 0, a)] + [(0, 62, n)] * (n != "Cars")) for x, n, a in three]))
    assert not got                                              # one name missing


def test_a_drawn_line_joins_value_and_name():
    p = bubbles([(200, 200, NAVY, [(0, 0, "71%")]), (200, 400, NAVY, [(0, 0, "18%")]), (200, 600, NAVY, [(0, 0, "11%")])])
    for y0, y1, t in ((200, 300, "Bulk"), (400, 500, "Tanker"), (600, 700, "Ferry")):
        p.line(242, y0, 662, y1)
        word(p, 700, y1, t)
    assert pairs(p)[0] == [("Bulk", "71%", None), ("Tanker", "18%", None), ("Ferry", "11%", None)]
    p.line(242, 200, 662, 500)                                  # a second line from one bubble: nothing is sure
    assert not pairs(p)[0]


def test_the_colour_key_names_each_bubble_or_none():
    def fleet(third):
        return bubbles([(200, 300, RED, [(0, 0, "14")]), (500, 300, GOLD, [(0, 0, "30")]), (800, 300, third, [(0, 0, "9")])],
                       key=[(RED, "Tugs"), (GOLD, "Barges"), (TEAL, "Ferries")])
    assert pairs(fleet(TEAL))[0] == [("Tugs", "14", None), ("Barges", "30", None), ("Ferries", "9", None)]
    assert not pairs(fleet(GOLD))[0]


def test_name_and_value_in_one_tile():
    p = Page()
    for i, (n, a) in enumerate((("Nurses", "1,204"), ("Beds", "310"), ("Wards", "22"))):
        p.box(100 + 300 * i, 200, 200, 120, "", GOLD, None)
        word(p, 200 + 300 * i, 235, a)
        word(p, 200 + 300 * i, 275, n)
    assert pairs(p)[0] == [("Nurses", "1,204", None), ("Beds", "310", None), ("Wards", "22", None)]


def test_shapes_that_hold_no_values_of_a_figure():
    p = bubbles([(200 + 300 * i, 300, NAVY, [(0, 0, str(i + 1)), (0, 62, t)]) for i, t in enumerate(("Book", "Load", "Sail"))])
    assert not p.read()                                         # numbered steps
    p = bubbles([(200 + 300 * i, 300, NAVY, [(0, 0, str(2020 + 2 * i)), (0, 62, t)]) for i, t in enumerate(("Founded", "Listed", "Sold"))])
    assert not p.read()                                         # years
    p = Page()                                                  # a shaded table
    for r in range(4):
        word(p, 200, 125 + 50 * r, f"Route {'abcd'[r]}")
        for c in range(3):
            p.box(300 + 120 * c, 100 + 50 * r, 120, 50, f"{r}{c}7", GOLD, (255, 255, 255))
    assert not p.read()


if __name__ == "__main__":
    tests = [f for n, f in list(globals().items()) if n.startswith("test_")]
    for f in tests:
        f()
        print("ok", f.__name__)
