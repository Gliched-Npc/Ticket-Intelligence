import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "extraction"))
import read_again as R


def line(*words, score=0.95):
    out, x = [], 0
    for w in words:
        out.append({"text": w, "box": [x, 0, x + 10 * len(w), 20]}); x += 10 * len(w)
    return {"text": "".join(words), "score": score, "box": [0, 0, x, 20], "words": out}


def after(l, b, c):
    R.merge(l, b, c)
    assert "".join(w["text"] for w in l["words"]).strip() == l["text"]
    return l["text"]


def test_a_dropped_or_swapped_digit_comes_back_when_both_later_readings_say_so():
    assert after(line("since", " ", "April", " ", "202", "."), "since April 2021.", " since April 2021.") == "since April 2021."
    assert after(line("for", " ", "2o24", "-", "25"), "for 2024-25", "for 2024-25") == "for 2024-25"
    assert after(line("at", " ", "3l", " ", "March"), "at 31 March", "at 31 March") == "at 31 March"
    assert after(line("paid", " ", "234"), "paid 1234", "paid 1234") == "paid 1234"


def test_one_reading_alone_changes_nothing_and_capitals_stay():
    l = line("Act", " ", "1921")
    assert after(l, "Act 1927", "Act 1921") == "Act 1921" and l["score"] == 0.95
    assert after(line("10,000", ",", " ", "over"), "10,0oo. over", "10,0oo. over") == "10,000, over"
    assert after(line("HM", " ", "KPI"), "Hm KPl", "Hm KPl") == "HM KPI"


def test_digits_nobody_confirms_are_in_doubt():
    l = line("paid", " ", "1921")
    assert after(l, "paid 1927", "paid 1927 1") == "paid 1921" and l["score"] == R.IN_DOUBT


def test_a_lost_space_comes_back_but_not_inside_a_number():
    l = line("Powerandcarbon", " ", "1,234")
    assert after(l, "Power and carbon 1, 234", "Power and carbon 1, 234") == "Power and carbon 1,234"
    assert [w["text"] for w in l["words"]] == ["Power", " ", "and", " ", "carbon", " ", "1,234"]
    assert l["words"][2]["box"][0] == 50


def test_read_again_takes_out_specks_but_not_in_a_table():
    import numpy as np
    def rec(cuts):
        return [{"rec_text": "", "rec_score": 0.0} for _ in cuts]
    a, b = line("0", score=0.3), line("8", score=0.3)
    b["box"] = [100, 100, 110, 110]
    lines = [a, b]
    page = np.zeros((300, 300, 3), "uint8")
    R.read_again(rec, page, page, 1, lines, keep=[[90, 90, 120, 120]])
    assert lines == [b]


def test_a_later_reading_never_takes_a_digit_or_a_comma_out_of_a_number():
    for t, other in (("£655bn", "£65bn"), ("7,309m", "7309m"), ("11", "1"), ("-0.7%", "7-0.7%")):
        l = line(t)
        assert after(l, other, other) == t and (l["score"] == R.IN_DOUBT) == (t != "7,309m")


def test_the_shape_decides_between_1_and_7():
    import numpy as np
    page = np.full((20, 40, 3), 255, "uint8")
    page[3:17, 4:6] = 0                                                # a 1
    page[3:5, 14:23] = 0; page[3:17, 18:20] = 0                        # a 7
    l = {"text": "71", "score": 0.99, "box": [0, 0, 40, 20], "words": [{"text": "71", "box": [0, 0, 40, 20]}]}
    assert R._is_seven(page, "71", 0) is False and R._is_seven(page, "71", 1) is True
    assert R.merge(l, "11", "11", [page]) and l["text"] == "11" and l["score"] == 0.99
    l["text"] = l["words"][0]["text"] = "17"
    assert not R.merge(l, "11", "11", [page]) and l["text"] == "17"


def test_letters_in_a_number_are_digits_and_words_are_not():
    for t, want in (("in 2oo9", "in 2009"), ("£l25 billion", "£125 billion"), ("at 3l March", "at 31 March"), ("from l April 2015", "from 1 April 2015"),
                    ("£3o0,0o0", "£300,000"), ("a 2l bottle", "a 2l bottle"), ("Oslo lot IOU l", "Oslo lot IOU l"), ("£89lm", "£891m"), ("CO2 ISO 9001", "CO2 ISO 9001")):
        assert R._numbers(t) == want


def test_more_strokes_than_characters_mean_something_was_left_out():
    import numpy as np
    page = np.full((20, 40, 3), 255, "uint8")
    for x in (6, 12, 18):
        page[3:17, x:x + 2] = 0
    page[:, 0:2] = 0; page[:, 36:38] = 0; page[18:20] = 0              # lines of the table
    assert R._left_out(page, "11") and not R._left_out(page, "111") and not R._left_out(page, "ll")


def test_a_closer_look_puts_numbers_right_and_leaves_the_words():
    import numpy as np
    page = np.full((20, 60, 3), 255, "uint8")
    for x in (6, 10, 14, 40):                                          # "111" and, apart from it, one more mark
        page[3:17, x:x + 2] = 0
    said = {3: "111", 1: "X"}
    rec = lambda cuts: [{"rec_text": said[len(R._marks(c)[1])], "rec_score": 0.9} for c in cuts]
    l = {"text": "11 X", "score": R.IN_DOUBT, "box": [0, 0, 60, 20], "words": [{"text": "11 X", "box": [0, 0, 60, 20]}]}
    assert R.look_closer(rec, l, page) and l["text"] == "111 X" and l["score"] == 0.95
    said[3] = "11"                                                     # three strokes and only 1s are read: three 1s
    l = {"text": "1 X", "score": R.IN_DOUBT, "box": [0, 0, 60, 20], "words": [{"text": "1 X", "box": [0, 0, 60, 20]}]}
    assert R.look_closer(rec, l, page) and l["text"] == "111 X"
    said[3] = "42"
    assert not R.look_closer(rec, l, page) and l["text"] == "111 X"
    for text, right in (("1", "1111"), ("4", "4")):                     # strokes alone need no reading, and change only 1s
        l = {"text": text, "score": R.IN_DOUBT, "box": [0, 0, 60, 20], "words": [{"text": text, "box": [0, 0, 60, 20]}]}
        assert R.look_closer(lambda cuts: [{"rec_text": "(cid:1)", "rec_score": 0.8} for _ in cuts], l, page) is (text == "1")
        assert l["text"] == right


def test_a_line_read_as_nonsense_is_taken_word_by_word():
    import numpy as np
    page = np.full((20, 60, 3), 255, "uint8")
    page[3:17, 6:9] = page[3:17, 11:18] = page[5:17, 40:47] = 0
    said = {2: "31", 1: "March"}
    l = {"text": "3rc", "score": R.IN_DOUBT, "box": [0, 0, 60, 20], "words": [{"text": "3rc", "box": [0, 0, 60, 20]}]}
    assert R.look_closer(lambda cuts: [{"rec_text": said[len(R._marks(c)[1])], "rec_score": 0.9} for c in cuts], l, page)
    assert l["text"] == "31 March" and l["first_read"] == "3rc"


def test_a_point_a_comma_or_a_minus_nobody_confirms_is_told_by_its_shape_or_in_doubt():
    import numpy as np
    def print_of(text):                                     # digits as blocks, a point on the line, a comma below it
        img, x = np.full((60, 24 * len(text) + 20, 3), 255, "uint8"), 10
        for ch in text:
            sign = {".": (34, 40, 6), ",": (34, 47, 6), "-": (24, 28, 12)}
            top, foot, wide = sign[ch] if ch in sign else (10, 40, 16)
            img[top:foot, x:x + wide] = 0
            x += wide + 6
        return img
    def settled(first, printed, later):
        l = line(first)
        R._settle_signs(l, later, later, print_of(printed))
        assert l["words"][0]["text"] == l["text"]
        return l["text"], l["score"]
    assert settled("1.234", "1,234", "1,234") == ("1,234", 0.95) and settled("12,5", "12.5", "12.5") == ("12.5", 0.95)
    assert settled("1.234", "1.234", "1,234") == ("1.234", R.IN_DOUBT)            # the shape is against both later readings
    assert settled("1,234", "1,234", "1234") == ("1,234", 0.95)                   # a comma they left out
    assert settled("45", "-45", "-45") == ("45", R.IN_DOUBT) and settled("(45)", "(45)", "45") == ("(45)", R.IN_DOUBT)
    assert settled("5\u20137", "5-7", "5-7") == ("5\u20137", 0.95)                    # another kind of dash is the same
