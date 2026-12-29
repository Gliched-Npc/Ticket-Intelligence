"""extraction/letter_shapes.py: lines spelled from the outlines of their letters."""
import collections, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extraction"))
import letter_shapes as X

OUTLINE = {ch: ("2" + "0" * (6 + i), tuple(float(v) for k in range(7 + i) for v in ((k * 7 + i) % 5, (k * 3) % 8))) for i, ch in enumerate("0123456789abc")}


def drawn(text, x=0.0, y=0.0):
    """(outlines, line) of a text whose letters are 6 wide and stand 1 apart, a space 5 more."""
    shapes, at = [], x
    for ch in text:
        if ch != " ":
            shapes.append((*OUTLINE[ch], (at, y + 2.5 * (ch in "ac"), at + 6, y + 10)))
        at += 5 if ch == " " else 7
    return shapes, {"id": 0, "text": text, "score": 0.99, "box": [x, y - 2, at, y + 12], "words": []}


def letters():
    pages = [(s, [l]) for s, l in (drawn(t) for t in ["0123 456 789", "abc 111 77", "98 a 210"] * 10)]
    return X._doc_letters(pages)


def reread(text, read, score=0.99):
    shapes, line = drawn(text)
    line.update(text=read, score=score)
    did = X.respell_page([line], shapes, letters())
    return line, did


def test_lost_and_wrong_digits_come_back():
    line, did = reread("a 111 77", "a 11 77")
    assert line["text"] == "a 111 77" and line["first_read"] == "a 11 77" and did["changed"] == 1
    assert [w["text"] for w in line["words"]] == ["a", " ", "111", " ", "77"]
    assert reread("210 117", "210 171")[0]["text"] == "210 117"
    assert reread("c 98", "C 98", 0.6)[0]["text"] == "C 98"                          # the same outline large and small: the reader's word stands
    assert reread("a 98", "A 98", 0.6)[0]["text"] == "a 98"                          # an a is drawn unlike an A


def test_a_line_that_is_not_its_outlines_stays_as_read():
    assert reread("abc 98", "4567 321")[0]["text"] == "4567 321"
    shapes, line = drawn("a 98 77")
    X.respell_page([line], shapes[:-1], letters())                                 # an outline is missing: no digit is dropped, the line is flagged
    assert line["text"] == "a 98 77"
    shapes, line = drawn("a 98 72")
    X.respell_page([line], shapes[:-1], letters())
    assert line["text"] == "a 98 72" and line["score"] == X.IN_DOUBT


def test_outlines_that_are_no_letters_teach_nothing():
    shapes, line = drawn("0123")
    assert X._doc_letters([(shapes[:2], [line])] * 40) is None
    assert X._doc_letters([([], [line])] * 40) is None


def test_letters_in_no_line_become_a_line():
    shapes, line = drawn("abc 98")
    more, _ = drawn("456", y=60.0)
    lines = [line]
    assert X.respell_page(lines, shapes + more, letters(), lambda box: False)["hidden"] == 3 and len(lines) == 1
    assert X.respell_page(lines, shapes + more, letters())["added"] == 3
    assert [l["text"] for l in lines] == ["abc 98", "456"] and lines[1]["id"] == 1


def test_a_number_standing_on_end_is_read_the_way_the_page_goes():
    def upright(text, y):                                                          # read from below upwards
        return [(*OUTLINE[ch], (0, y - 7 * i - 6, 10, y - 7 * i)) for i, ch in enumerate(text)], \
            {"id": y, "text": text, "score": 0.9, "box": [-2, y - 7 * len(text), 12, y], "words": []}
    s1, l1 = upright("012345", 60); s2, l2 = upright("97", 120)
    l2["text"] = "9"
    X.respell_page([l1, l2], s1 + s2, letters())
    assert l1["text"] == "012345" and l2["text"] == "97"


def test_a_point_does_not_become_a_bullet(monkeypatch):
    monkeypatch.setitem(OUTLINE, "•", ("9", tuple(float(k % 4) for k in range(9))))
    monkeypatch.setitem(OUTLINE, ".", OUTLINE["•"])
    taught = X._doc_letters([(s, [l]) for s, l in (drawn(t) for t in ["0123 456 789", "• abc 111", "• 98 a 210"] * 10)])
    shapes, line = drawn("1.3 98")
    X.respell_page([line], shapes, taught)
    assert line["text"] == "1.3 98"


def test_a_small_raised_number_is_the_mark_of_a_footnote():
    shapes, line = drawn("a 98 77")
    small = [(ops, pts, (b[2] + 1 + 4 * i, 0.0, b[2] + 4 + 4 * i, 6.0)) for i, (ops, pts, b) in enumerate([(*OUTLINE["3"], shapes[-1][2]), (*OUTLINE["8"], shapes[-1][2])])]
    line["text"] = "a 98 7738"; line["box"][2] += 12
    X.respell_page([line], shapes + small, letters())
    assert line["text"] == "a 98 77³⁸"


def test_values_one_under_the_other_are_lines_of_their_own():
    shapes = [s for y in (0.0, 30.0) for s in drawn("5", y=y)[0]]
    lines = [{"id": 0, "text": "55", "score": 0.9, "box": [-2, -2, 8, 42], "words": [], "sideways": True}]
    X.respell_page(lines, shapes, letters())
    assert [(l["text"], l["id"], "sideways" in l) for l in lines] == [("5", 0, False), ("5", 1, False)]


def test_a_mark_read_where_nothing_is_drawn_goes():
    shapes, line = drawn("abc 98")
    lines = [{"id": 0, "text": "7", "score": 0.3, "box": [90, 60, 100, 72], "words": []}, line,
             {"id": 2, "text": "一", "score": 0.3, "box": [90, 90, 100, 95], "words": []}]
    assert X.respell_page(lines, shapes, letters())["not there"] == 1
    assert [(l["id"], l["text"]) for l in lines] == [(0, "abc 98"), (1, "一")]


def test_a_character_there_is_no_room_for_goes():
    assert reread("987 210", "9987 210")[0]["text"] == "987 210"


def test_a_lone_unsure_letter_is_what_is_drawn():
    assert reread("0", "O", 0.4)[0]["text"] == "0"
    assert reread("0", "O", 0.99)[0]["text"] == "O"


def test_a_line_read_as_nonsense_is_what_is_drawn():
    shapes, line = drawn("abc 98")
    line.update(text="T 5599", score=0.45)
    X.respell_page([line], shapes, letters())
    assert line["text"] == "abc 98" and line["first_read"] == "T 5599"


def test_a_sign_beside_a_word_does_not_stop_its_reading():
    shapes, line = drawn("aabbccc")
    odd = (shapes[0][0] + "9", shapes[0][1], (line["box"][2] + 1, line["box"][1], line["box"][2] + 3, line["box"][3]))
    line.update(text="abbccc", score=0.8)
    X.respell_page([line], shapes + [odd], letters())
    assert line["text"] == "aabbccc"


class Path:
    """A drawn path whose own coordinates are the page's."""
    def get_matrix(self):
        return type("M", (), {"on_point": staticmethod(lambda x, y: (x, y))})

    def get_bounds(self):
        return (0, 0, 100, 40)


def bar(x, y, wide=2, high=10):
    return [x, y, x + wide, y, x + wide, y + high, x, y + high, x, y]


def test_the_strokes_of_two_lines_drawn_in_one_go_are_two_letters():
    assert X._apart("2000020000", bar(90, 30) + bar(0, 10), Path()) == [(0, 5, (90, 30, 92, 40)), (5, 10, (0, 10, 2, 20))]
    assert X._apart("2000020000", bar(0, 10) + bar(4, 10), Path()) == [(0, 10, (0, 0, 100, 40))]      # "ll" of one word stays one


def test_a_stray_letter_at_the_edge_of_a_line_goes_and_one_inside_does_not():
    assert reread("abc 0123 456 789", "7abc 0123 456 789")[0]["text"] == "abc 0123 456 789"
    assert reread("abc 0123 456 789", "abc 0123 c456 789")[0]["text"] == "abc 0123 c456 789"


def test_l_and_i_are_told_apart_by_the_word():
    known = X.Letters()
    known.words.update({"launched": 9, "Iaunched": 1, "All": 5, "Income": 9, "COVID": 9, "NEDs": 5, "NEDS": 1})
    said = {"ElB": "EIB", "(KPl)": "(KPI)", "Iaunched": "launched", "lncome": "Income", "All": "All", "Hill": "Hill", "Il": "Il", "covID": "COVID", "NEDs": "NEDs", "MoD": "MoD"}
    assert {w: known.l_or_i(w) for w in said} == said
    assert [known.l_or_i(w, drawn=True) for w in ("Iaunched", "covID")] == ["Iaunched", "COVID"]


def test_a_word_seen_once_in_an_unsure_line_takes_the_usual_spelling():
    from letter_shapes import usual_spelling
    line = lambda text, **k: {"text": text, "words": [{"text": w, "box": [0, 0, 1, 1]} for w in text.split()], **k}
    lines = [line("AIIB adjustments filling", spelled=True) for _ in range(4)] + [
        line("the AllIB adiustments"), line("one filing"), line("adjustmenls"), line("adiustmentz", spelled=True)]
    assert usual_spelling(lines) == [lines[4]]
    assert lines[4]["text"] == "the AIIB adjustments" and [w["text"] for w in lines[4]["words"]] == ["the", "AIIB", "adjustments"]
    assert lines[4]["first_read"] == "the AllIB adiustments"


def squeezed(text, read, lean=4.0):
    """The same, but the letter b leans over what follows it: every gap after it is that much smaller."""
    def draw(t):
        shapes, line = drawn(t)
        by, out = 0.0, []
        for ch, (o, p, b) in zip(t.replace(" ", ""), shapes):
            out.append((o, p, (b[0] - by, b[1], b[2] - by, b[3])))
            by += lean * (ch == "b")
        return out, line
    known = X._doc_letters([(s, [l]) for s, l in (draw(t) for t in ["0123 456 789", "ab0 1bc 77", "98 a 210", "cb1 2b3", "a0c 1c2c 01", "21 c12 ac31 a3"] * 10)])
    shapes, line = draw(text)
    line.update(text=read)
    X.respell_page([line], shapes, known)
    return line["text"]


def test_a_space_beside_a_letter_that_leans_over_it_is_kept():
    assert squeezed("0ab c12 98", "0ab c12 98") == "0ab c12 98"        # an f or a j makes the space look too narrow
    assert squeezed("0abc12 98", "0abc12 98") == "0abc12 98"           # and inside a word there is still none
    assert not X.apart_from(")", [{"text": "4.0"}]) and not X.apart_from("s", [{"text": "Re'"}]) and not X.apart_from("⁴", [{"text": "Glen"}])


def test_a_large_quotation_mark_is_no_number_and_an_icon_no_letter():
    mark = lambda n: ("20002000", (0.0, 0.0, 4.0, 0.0, 4.0, 9.0, 0.0, 9.0) + (6.0, 0.0, 10.0, 0.0, 10.0, n, 6.0, n), (100, 0, 130, 30))
    for second, want in ((9.0, '"'), (5.0, "77")):                    # two unlike parts are no quotation mark
        shapes, line = drawn("abc 98")
        big = {"id": 1, "text": "77", "score": 0.94, "box": [98, 0, 132, 32], "words": []}
        X.respell_page([line, big], shapes + [mark(second)], letters())
        assert big["text"] == want
    for points, left in ((X.DRAWING + 1, 1), (30, 2)):
        shapes, line = drawn("abc 98")
        lines = [line, {"id": 1, "text": "X", "score": 0.67, "box": [100, 0, 120, 20], "words": []}]
        X.respell_page(lines, shapes + [("2" + "1" * (points - 1), (0.0, 0.0) * points, (101, 1, 119, 19))], letters())
        assert len(lines) == left


def test_a_title_of_several_lines_takes_the_corrected_lines_and_the_raised_mark():
    now = {"The size at 31 March": "The size at 31 March", "2025.o The table sh0ws": "2025.⁹⁰ The table shows", "x": "y"}
    assert X.as_lines("The size at 31 March 2025.90 The", now) == "The size at 31 March 2025.⁹⁰ The"
    assert X.as_lines("The size at 31 March 2025.o The table sh0ws", now) == "The size at 31 March 2025.⁹⁰ The table shows"
    assert X.as_lines("up 2025.90 now", {**now, "a": "2025.90"}) == "up 2025.90 now"          # the page also has it as a number


def test_a_bar_as_tall_as_the_capitals_is_an_i_and_one_as_tall_as_the_h_is_an_l():
    known = X.Letters()
    def line(text, low=10.4, cap=9.9):
        out = [(OUTLINE["1"][0], OUTLINE["1"][1], (7 * i, 20 - h, 7 * i + 6, 20)) for i, ch in enumerate(text)
               for h in (cap if ch in X.CAPITALS + "I" else low if ch in X.RISING + "l" else 7.5,)]
        known.spell = lambda _, alone=False: [None if ch in "lI" else ch for ch in text]
        return {i: ch for i, ch in known.bars(out, ["l" if ch == "I" else ch for ch in text]).items() if ch in "lI"}
    assert line("lauNchedIn") == {0: "l", 8: "I"}
    assert line("lab", 10, 10) == {} == line("lauNchedIn", 10, 10)                   # drawn alike, or nothing to measure by
    known.rise = 10.4 / 9.9
    assert line("laHIn") == {0: "l", 3: "I"} == line("labIn")


def test_a_letter_drawn_alike_large_and_small_goes_by_its_height():
    known = X.Letters()
    def line(text, said, *highs):
        known.spell = lambda _, alone=False: list(text)
        return known.bars([(*OUTLINE["1"], (7 * i, 20 - h, 7 * i + 6, 20)) for i, h in enumerate(highs)], list(said))
    assert line("NEVo", "NEvo", 10, 10, 10.1, 7.5) == {2: "V", 3: "o"}
    assert line("NEVo", "NEvo", 10, 6, 10.1, 7.5) == {}                               # letters of two sizes: nothing to go by


def test_letters_printed_over_each_other_teach_no_spacing():
    known = X.Letters()
    row = lambda gap: [(*OUTLINE["1"], (0, 0, 6, 10)), (*OUTLINE["2"], (6 + gap, 0, 12 + gap, 10))]
    known.learn_gaps([row(1)] * 12 + [row(-9)] * 30)
    assert max(known.gaps.values()) == 0


def test_a_footnote_mark_beside_a_lone_pound_sign_is_raised():
    known = X.Letters()
    known.spell = lambda shapes, alone=False: ["£", "5", "6"]
    line = {"text": "£56", "score": 0.99, "box": [0, 0, 24, 20]}
    X.respell(line, [(*OUTLINE["1"], (0, 4, 8, 20)), (*OUTLINE["2"], (9, 2, 14, 10)), (*OUTLINE["1"], (15, 2, 20, 10))], known, collections.Counter())
    assert line["text"] == "£⁵⁶"
