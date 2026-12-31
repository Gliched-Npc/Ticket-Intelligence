"""Lines of one block that stand side by side: columns one after the other, pairs row by row."""
from ticketgate.adapters import lines_in_order


def line(text, x, y, wide=None, high=20):
    words, at = [], x
    for w in text.split():
        words.append({"text": w, "box": [at, y, at + 9 * len(w), y + high]})
        at += 9 * len(w) + 9
    return {"text": text, "box": [x, y, at - 9, y + high], "words": words}


def said(lines):
    return [l["text"] for l in lines_in_order(lines)]


def test_two_lists_side_by_side_are_read_one_after_the_other():
    left = [line(t, 10, 10 + 25 * i) for i, t in enumerate(("Members", "• Chair", "• Head of Audit", "and Risk", "• Clerk"))]
    right = [line(t, 300, 10 + 27 * i) for i, t in enumerate(("Topics", "• Pay", "• Safety", "• Fraud"))]
    want = [l["text"] for l in left + right]
    assert said(right + left) == want
    across = line("• Head of Audit" + " " + "• Pay", 10, 60)              # one line read across both columns
    across["words"][-2]["box"][0::2], across["words"][-1]["box"][0::2] = [300, 309], [318, 345]
    across["box"][2] = 345
    assert said([left[0], left[1], across, left[3], left[4], *right[:1], *right[2:], line("• Staff", 300, 118)]) \
        == ["Members", "• Chair", "• Head of Audit", "and Risk", "• Clerk", "Topics", "• Pay", "• Safety", "• Fraud", "• Staff"]


def test_a_name_and_its_value_stay_together():
    rows = [("Name", "Ann"), ("Date", "3 May"), ("Town", "Leeds")]
    assert said([line(t, 10 + 200 * k, 10 + 40 * i) for i, r in enumerate(rows) for k, t in enumerate(r)]) == [t for r in rows for t in r]


def test_a_narrow_column_of_names_stands_before_the_text_beside_each():
    text = ["loans that are held", "to be sold or", "kept for a year", "rent and wages", "that are not paid"]
    ys = [10, 34, 58, 100, 124]
    got = said([line("At value", 10, 34), line("At cost", 10, 112)] + [line(t, 250, y) for t, y in zip(text, ys)] + [line("and also all others that are long", 250, 148)])
    assert got == ["At value", *text[:3], "At cost", *text[3:], "and also all others that are long"]


def test_the_pieces_of_one_title_line_go_from_left_to_right():
    assert said([line("Commons", 400, 10), line("and", 10, 13), line("the House of", 200, 12)]) == ["and", "the House of", "Commons"]


def test_names_of_two_lines_side_by_side_in_a_picture_stay_whole():
    tiles = [line(t, x, y) for y, r in ((10, ("Tax and", "Financial", "Inter-")), (31, ("Welfare", "Services", "national"))) for x, t in zip((10, 200, 400), r)]
    assert [l["text"] for l in lines_in_order(tiles, tiles=True)] == ["Tax and", "Welfare", "Financial", "Services", "Inter-", "national"]
    assert said(tiles)[:3] == ["Tax and", "Financial", "Inter-"]


def test_the_boxes_of_a_diagram_are_read_one_by_one_row_by_row():
    long = [line(t, 10, 130 + 21 * i) for i, t in enumerate(("Keep the", "harbour safe", "and open", "in all", "weather"))]
    deep = [line(t, 200, 110 + 21 * i) for i, t in enumerate(("Mend", "the nets", "of every", "boat before", "winter", "of 2031"))]
    lines = [line("Figure 3: Port", 10, 10), line("Dock", 10, 70), line("Yard", 200, 70), *long, *deep]
    assert [l["text"] for l in lines_in_order(lines, boxes=True)] == [
        "Figure 3: Port", "Dock", "Yard", *(l["text"] for l in long), *(l["text"] for l in deep)]


def test_a_diagram_whose_boxes_are_already_whole_keeps_its_order():
    lines = [line(t, x, y) for x, n in ((10, "One"), (300, "Two")) for t, y in (
        (f"Stage {n}", 10), ("Goods that are", 80), ("still on time", 101), ("and in the yard", 122), ("or in the dock", 143),
        ("at noon", 164), ("Half of the cost", 230), ("is set aside", 251))]
    usual = [l["text"] for l in lines_in_order(lines, tiles=True)]
    assert usual == [l["text"] for l in lines]                   # stage by stage, not the two names first
    assert [l["text"] for l in lines_in_order(lines, tiles=True, boxes=True)] == usual


def test_a_paragraph_found_twice_is_one_region():
    from ticketgate.adapters import _one_box_per_text
    def region(*box, label="text"):
        return {"label": label, "score": 0.5, "coordinate": list(box)}
    got = _one_box_per_text([region(10, 40, 400, 60), region(10, 10, 410, 100), region(10, 90, 400, 200), region(12, 12, 100, 30, label="paragraph_title")])
    assert [(r["label"], r["coordinate"]) for r in got] == [("text", [10, 90, 400, 200]), ("text", [10, 10, 410, 100]), ("paragraph_title", [12, 12, 100, 30])]


def test_a_line_found_as_text_and_as_a_heading_is_the_heading():
    from ticketgate.adapters import _one_box_per_text
    both = [{"label": k, "score": s, "coordinate": [10, 10, 300, 30]} for k, s in (("text", 0.6), ("paragraph_title", 0.54))]
    labels = lambda text: [r["label"] for r in _one_box_per_text(both, [{"text": text, "box": [12, 12, 290, 28]}])]
    assert labels("Credit risk") == ["paragraph_title"]
    assert labels("It has seven parts:") == ["text", "paragraph_title"]
