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


def test_a_label_without_events_stays_in_the_timeline():
    p = Page()
    p.line(600, 60, 600, 900)
    for y, m in ((60, "May"), (200, "June"), (340, "July"), (480, "August"), (620, "September"), (760, "October")):
        p.box(540, y, 120, 40, m, RED)
    for y, e in ((110, "in May"), (390, "in July"), (670, "in September")):
        p.line(400, y + 25, 600, y + 25)
        p.box(100, y, 300, 50, e)
    assert [(t["label"], t["events"]) for t in p.read()["timeline"]["labels"]] == [
        ("May", ["in May"]), ("June", []), ("July", ["in July"]), ("August", []), ("September", ["in September"]), ("October", [])]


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


def test_small_squares_where_a_line_meets_a_box_are_no_arrowheads():
    p = chart({**TREE, "Post": (500, 480)}, SPLIT + [(580, 450, 580, 480)])          # the last line is 30 px long
    for x, y in [(580, 111), (180, 390), (580, 390), (980, 390), (580, 456)]:
        cv2.rectangle(p.img, (x - 4, y - 4), (x + 4, y + 4), (255, 255, 255), -1)
        cv2.rectangle(p.img, (x - 4, y - 4), (x + 4, y + 4), (60, 60, 60), 1)
    got, d = links(p)
    assert sorted(got) == sorted([("Board", "above", t) for t in ("Audit", "Team", "Risk")] + [("Team", "above", "Post")]) and not d["unclear"]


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


def test_an_arrow_with_a_tip_as_thin_as_its_line_is_an_arrow_at_both_ends():
    p = chart({"Board": (500, 60), "Panel": (500, 300)}, [(580, 112, 580, 298)])
    for y, d in ((112, 1), (298, -1)):                       # 4 px of thin tip, then the head widens to 10 px and stops
        for i, w in enumerate((3, 4, 5, 6, 8, 10)):
            cv2.line(p.img, (580 - w // 2, y + d * (4 + i)), (580 + (w - 1) // 2, y + d * (4 + i)), (0, 0, 0), 1)
    got, d = links(p)
    assert got == [("Board", "above", "Panel")] and d["links"][0][3] == ["arrows at both ends"]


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


def case(low=(120, 120, 120), names=("Wards", "Pharmacy", "Kitchen", "Laundry")):
    """A case with two fields and a ground below it with two more, all in one picture."""
    p = Page()
    p.box(50, 50, 900, 800, fill=(236, 236, 236), edge=None)
    p.box(200, 100, 600, 300, fill=(179, 35, 35), edge=None)
    p.box(200, 500, 600, 200, fill=low, edge=None)
    for (x, y), t in zip(((250, 200), (550, 200), (250, 590), (550, 590)), names):
        p.lines.append({"text": t, "box": [x, y, x + 120, y + 24]})
    p.lines.append({"text": "Support-" if names[0] == "Wards" else "Support", "box": [400, 300, 520, 324]})
    p.lines.append({"text": "ing", "box": [420, 326, 490, 350]})
    return V.read(p.img, p.lines, [[50, 50, 950, 850]]).get("label_areas")


def test_labels_of_a_picture_are_told_by_the_area_they_stand_on():
    assert [a["labels"] for a in case()[0]["areas"]] == [["Wards", "Pharmacy", "Supporting"], ["Kitchen", "Laundry"]]
    assert case()[0]["areas"][0]["colour"] == "red"
    assert not case(low=(236, 236, 236))                         # words beside the case stand on no area of their own
    assert not case(names=("Wards 12", "Pharmacy", "Kitchen", "Laundry"))         # values: a chart, read elsewhere


def hung(lines=(), **over):
    """Two boxes joined by a line, a third whose line comes up to the middle of it."""
    return links(chart({"Chair": (100, 100), "Director": (700, 100), "Board": (400, 400), **over}, [(260, 125, 700, 125), (480, 125, 480, 400), *lines]))


def test_a_box_that_hangs_from_the_line_between_two_boxes():
    got, d = hung()
    assert got == [("Chair", "beside", "Director"), ("Chair", "above", "Board"), ("Director", "above", "Board")] and not d["unclear"]
    assert all("one line joins these two and a third box" in how for *_, how in d["links"])
    got, d = hung([(180, 150, 180, 600), (480, 270, 700, 270)], Depot=(100, 600), Yard=(700, 245))
    assert got == [("Chair", "above", "Depot")] and d["unclear"]        # four boxes on one line: not guessed


def test_a_key_explains_the_colour_of_the_boxes():
    def colours(key):
        p = Page()
        p.line(180, 150, 180, 400)
        for t, x, y, fill in (("Depot", 100, 100, GOLD), ("Port", 100, 400, TEAL), ("Office", 340, 100, (90, 90, 200))):
            p.box(x, y, 160, 50, t, fill, None)
        p.line(260, 125, 340, 125)
        for i, (t, fill) in enumerate(key):
            p.box(700, 700 + 40 * i, 50, 18, fill=fill, edge=None)
            p.lines.append({"text": t, "box": [770, 701 + 40 * i, 900, 717 + 40 * i]})
        d = p.read()["diagram"]
        return d["colours"]
    assert colours([("Harbour", GOLD), ("Assurance", TEAL)]) == {"Harbour": ["Depot"], "Assurance": ["Port"], "": ["Office"]}
    assert colours([]) == {}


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


def print_line(p, y, words, one=True):
    """words: [(middle x, text)] printed on one row, read by OCR as one line, or as one line each."""
    ws = [{"text": t, "box": [x - 5 * len(t), y - 9, x + 5 * len(t), y + 9]} for x, t in words]
    if one:
        p.lines.append({"text": " ".join(t for _, t in words), "box": [ws[0]["box"][0], y - 9, ws[-1]["box"][2], y + 9], "words": ws})
    else:
        p.lines += [dict(w, words=[w]) for w in ws]


def shift(names=("April", "May", "June", "July"), fill=(225, 235, 250), edge=None, one=True):
    """A strip of labels 250 px apart, one box with one OCR line over all of it."""
    p = Page()
    p.box(75, 480, 1050, 40, "", fill, edge)
    print_line(p, 500, [(200 + 250 * i, t) for i, t in enumerate(names)], one)
    return p


def hang(p, x, y, text):
    p.line(x, 520 if y > 500 else 480, x, y)
    p.box(x - 90, y if y > 500 else y - 50, 180, 50)
    word(p, x, y + (25 if y > 500 else -25), text)


def when(p):
    t = p.read()["timeline"]
    return {x["label"]: x["events"] for x in t["labels"]}, t["unclear"]


def test_events_on_one_strip_go_to_the_label_their_line_meets():
    for look in (dict(), dict(fill=NAVY), dict(edge=(0, 0, 0)), dict(one=False)):
        p = shift(**look)
        hang(p, 200, 700, "Nets mended")
        hang(p, 455, 300, "Crew hired")
        hang(p, 825, 700, "Harbour closed")                     # halfway between June and July
        hang(p, 950, 300, "First catch")
        assert when(p) == ({"April": ["Nets mended"], "May": ["Crew hired"], "July": ["First catch"]},
                           [["Harbour closed", "between June and July"]]), look


def test_strip_labels_without_word_places_give_no_date():
    p = shift()
    p.lines[0].pop("words")
    hang(p, 200, 700, "Nets mended")
    got, unclear = when(p)
    assert not got and unclear == [["Nets mended", "on the strip from April to July, the place of the single labels is not known"]]


def test_labels_beside_a_bare_line_and_events_without_a_box():
    p = Page()
    p.line(600, 100, 600, 900)
    for i, t in enumerate(("Week 1", "Week 2", "Week 3", "Week 4")):
        word(p, 650, 200 + 200 * i, t)
    for y, t in ((200, "Seeds sown"), (500, "First shoots"), (800, "Harvest")):
        p.line(300, y, 600, y)
        word(p, 290 - 5 * len(t), y, t)
    assert when(p) == ({"Week 1": ["Seeds sown"], "Week 4": ["Harvest"]}, [["First shoots", "between Week 2 and Week 3"]])


def test_periods_under_a_chart_are_no_timeline():
    p = Page()
    for y in range(200, 701, 100):
        p.line(100, y, 1100, y)
    print_line(p, 720, [(200 + 250 * i, str(2021 + i)) for i in range(4)])
    for (x0, y0), (x1, y1) in zip([(200, 600), (450, 400), (700, 520)], [(450, 400), (700, 520), (950, 250)]):
        p.line(x0, y0, x1, y1)
    word(p, 1020, 240, "Visitors")
    assert not p.read()


def diamond(p, cx, cy, text, w=200, h=110):
    q = np.array([(cx, cy - h // 2), (cx + w // 2, cy), (cx, cy + h // 2), (cx - w // 2, cy)], np.int32)
    cv2.fillPoly(p.img, [q], (255, 255, 255))
    cv2.polylines(p.img, [q], True, (0, 0, 0), 2, cv2.LINE_AA)
    word(p, cx, cy, text)


def arrow(p, *pts):
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        p.line(x0, y0, x1, y1)
    (x0, y0), (x1, y1) = pts[-2:]
    dx, dy = np.sign(x1 - x0), np.sign(y1 - y0)
    head(p, x1, y1, int(dx), int(dy))


def decision():
    p = Page()
    for x, y, t in ((500, 100, "Weigh patient"), (500, 500, "Give dose"), (850, 275, "Call doctor")):
        p.box(x, y, 200, 50)
        word(p, x + 100, y + 25, t)
    diamond(p, 600, 300, "Fever?")
    arrow(p, (600, 152), (600, 243))
    arrow(p, (600, 357), (600, 497))
    arrow(p, (702, 300), (847, 300))
    word(p, 618, 400, "No")
    word(p, 760, 282, "Yes")
    return p


def test_a_decision_with_two_answers():
    d = decision().read()["diagram"]
    assert sorted(d["links"]) == [["Fever?", "Call doctor", "arrow", ["the words 'Yes' stand at the line"]],
                                  ["Fever?", "Give dose", "arrow", ["the words 'No' stand at the line"]],
                                  ["Weigh patient", "Fever?", "arrow", []]] and not d["unclear"]


def test_an_arrow_back_and_lines_that_join_into_one_arrow():
    p = decision()
    arrow(p, (498, 525), (350, 525), (350, 125), (497, 125))    # back to the first step
    got, d = links(p)
    assert ("Give dose", "arrow", "Weigh patient") in got and len(got) == 4 and not d["unclear"]
    p = decision()
    p.line(950, 327, 950, 440)                                  # into the line below the decision
    p.line(950, 440, 602, 440)
    got, d = links(p)
    assert ("Call doctor", "arrow", "Give dose") in got and ("Fever?", "arrow", "Give dose") in got and len(got) == 4
    assert all(how != ["the words 'Yes' stand at the line"] for a, b, _, how in d["links"] if a == "Call doctor")


def test_a_box_whose_outline_is_not_found_is_not_passed_over():
    p = chart({"Dock": (100, 100), "Yard": (900, 100)}, [(260, 125, 500, 125), (700, 125, 900, 125)])
    cv2.ellipse(p.img, (600, 125), (100, 9), 0, 0, 360, (60, 60, 60), 2)          # too flat to be a box
    word(p, 600, 125, "Customs")
    d = p.read()
    assert "diagram" not in d or not any({a, b} == {"Dock", "Yard"} for a, b, *_ in d["diagram"]["links"])


def pieces(p, a, b, on, off, thick=2):
    """A dashed line from a to b, in any direction."""
    a, b = np.array(a, float), np.array(b, float)
    n = np.linalg.norm(b - a)
    for s in np.arange(0, n, on + off):
        q, r = a + (b - a) * s / n, a + (b - a) * min(s + on, n) / n
        cv2.line(p.img, tuple(int(v) for v in q.round()), tuple(int(v) for v in r.round()), (60, 60, 60), thick)


def test_dashed_and_dotted_lines_are_links():
    for on, off in ((12, 10), (16, 12), (1, 8), (22, 14)):
        p = chart({"Ward": (100, 100), "Theatre": (700, 100), "Clinic": (100, 500), "Home": (700, 700)}, [(180, 150, 180, 500)])
        pieces(p, (260, 125), (700, 125), on, off)
        pieces(p, (260, 525), (760, 525), on, off)               # round a corner
        pieces(p, (760, 525), (760, 700), on, off)
        got = {(a, b): how for a, b, _, how in p.read()["diagram"]["links"]}
        assert got == {("Ward", "Theatre"): ["dashed line"], ("Ward", "Clinic"): [], ("Clinic", "Home"): ["dashed line"]}, (on, off)


def test_dot_leaders_and_dashed_rules_are_no_links():
    p = Page()
    for i, t in enumerate(("Boats", "Harbour", "Crew", "Weather")):
        word(p, 150, 200 + 60 * i, t)
        pieces(p, (220, 205 + 60 * i), (950, 205 + 60 * i), 1, 9)
        word(p, 1000, 200 + 60 * i, str(4 + i))
    assert not p.read()
    p = Page()
    for i, t in enumerate(("Boats", "Harbour", "Crew")):
        p.box(200, 100 + 200 * i, 700, 90, t)
        pieces(p, (150, 245 + 200 * i), (950, 245 + 200 * i), 14, 10)
    assert not p.read()


def test_drawn_at_random_nothing_is_wrong():
    """Fixed seed. Unclear is allowed, a link or a date that is not drawn is not."""
    r = np.random.default_rng(7)
    names = ["Dock", "Yard", "Rail", "Ward", "Clinic", "Farm", "Barn", "Mill", "Kiln"]
    right = 0
    for _ in range(12):
        p, drawn = Page(), {}
        ink, thick = tuple(int(v) for v in r.integers(0, 120, 3)), int(r.integers(1, 4))
        fill = tuple(int(v) for v in r.choice([(255, 255, 255), (225, 240, 225), NAVY, GOLD]))
        for i in range(9):
            for j in (i + 1, i + 3):
                if j > 8 or j == i + 1 and j % 3 == 0 or r.random() < 0.5:
                    continue
                a, b = ((180 + 400 * (k % 3), 125 + 300 * (k // 3)) for k in (i, j))
                dash = r.random() < 0.5
                ends = ((a[0] + 82, a[1]), (b[0] - 82, b[1])) if j == i + 1 else ((a[0], a[1] + 27), (b[0], b[1] - 27))
                if dash:
                    pieces(p, *ends, int(r.integers(8, 20)), int(r.integers(8, 14)), thick)
                else:
                    cv2.line(p.img, *ends, ink, thick)
                drawn[names[i], names[j]] = dash
        for i, t in enumerate(names):
            x, y = 100 + 400 * (i % 3), 100 + 300 * (i // 3)
            p.box(x, y, 160, 50, "", fill, ink)
            word(p, x + 80, y + 25, t)
        p.img = np.clip(p.img + r.normal(0, r.choice([0, 4]), p.img.shape), 0, 255).astype(np.uint8)
        d = p.read()
        for a, b, kind, how in d["diagram"]["links"] if "diagram" in d else []:
            assert kind != "arrow" and (a, b) in drawn
            assert how in (["dashed line"] if drawn[a, b] else [], ["not clear whether the line is dashed"])
            right += 1
    assert right >= 40


def test_a_line_of_print_without_words_is_named_and_a_drawing_is_not():
    import unread
    page, lines = np.full((900, 1200), 255, np.uint8), []
    for i, t in enumerate(("The harbour board met nine times", "and agreed the budget of 4,250", "for the coming year")):
        cv2.putText(page, t, (100, 200 + 60 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 30, 2, cv2.LINE_AA)
        lines.append({"text": t, "box": [98, 178 + 60 * i, 100 + 15 * len(t), 208 + 60 * i]})
    for i in range(5):                                                     # rules, a ring and a row of equal dots
        cv2.line(page, (700, 100 + 9 * i), (1100, 100 + 9 * i), 0, 1)
        cv2.circle(page, (720 + 30 * i, 600), 6, 60, -1)
    cv2.circle(page, (900, 400), 60, 0, 3)
    assert unread.areas(page, lines) == []
    [found] = unread.areas(page, [lines[0], lines[2]])
    assert found[0] < 130 and found[2] > 400 and 230 < (found[1] + found[3]) / 2 < 270
    assert unread.areas(page, [lines[0], lines[2]], skip=[[90, 220, 700, 280]]) == []


if __name__ == "__main__":
    tests = [f for n, f in list(globals().items()) if n.startswith("test_")]
    for f in tests:
        f()
        print("ok", f.__name__)
