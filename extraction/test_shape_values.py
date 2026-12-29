"""Stand-alone check of figure_values, shape_text and colour_table on drawn figures (run in .venv-paddle;
tests/test_visual_read.py launches it).  python -I test_shape_values.py"""
import pathlib, random, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import visual_read as V

DARK = [(0, 80, 60), (150, 30, 40), (40, 60, 150), (120, 50, 130), (190, 95, 10)]
LIGHT = [(185, 225, 180), (255, 215, 120), (245, 180, 170)]
BLACK, WHITE = (20, 20, 20), (255, 255, 255)


class Page:
    def __init__(self):
        self.im = Image.new("RGB", (1200, 1100), WHITE)
        self.d, self.lines = ImageDraw.Draw(self.im), []

    def text(self, x, y, t, size=20, ink=BLACK, anchor="mm"):
        f = ImageFont.load_default(size)
        b = self.d.textbbox((x, y), t, font=f, anchor=anchor)
        self.d.text((x, y), t, font=f, fill=ink, anchor=anchor)
        words, at = [], b[0]
        for w in t.split(" "):
            words.append({"text": w, "box": [at, b[1] - 2, at + self.d.textlength(w, font=f), b[3] + 2]})
            at += self.d.textlength(w + " ", font=f)
        self.lines.append({"text": t, "box": [b[0] - 2, b[1] - 2, b[2] + 2, b[3] + 2], "words": words})

    def disc(self, x, y, r, colour, amount, ring=0):
        self.d.ellipse([x - r, y - r, x + r, y + r], fill=None if ring else colour, outline=colour, width=ring or 1)
        self.text(x, y, amount, 22, BLACK if ring else WHITE)

    def read(self, noise=0):
        img = np.array(self.im)
        if noise:
            img = np.clip(img + np.random.default_rng(noise).normal(0, 3, img.shape), 0, 255).astype(np.uint8)
        return V.read(img, self.lines)


def pairs(p, noise=0):
    v = p.read(noise)["values"]
    return {i["value"]: i["name"] for i in v["items"]}, v


NAMES = (["Eye clinic", "Children and", "young people"], ["Ferry", "Dry dock", "repairs"], ["Botany", "Physics", "laboratories"])


def test_names_beside_circles_on_both_sides_and_over_two_lines():
    for seed, (a, b, c) in enumerate(NAMES):
        for ring in (0, 3, 8):
            p, r = Page(), random.Random(seed)
            cs = r.sample(DARK, 3)
            for i, (name, amount) in enumerate((((a,), "£31m"), ((b, c), "£7.5m"), (("Other",), "£120m"))):
                y, side = 160 + 190 * i, 1 if i % 2 else -1
                p.disc(600, y, 70, cs[i], amount, ring)
                for j, t in enumerate(name):
                    p.text(600 + 85 * side, y + 25 * (j - (len(name) - 1) / 2), t, 20, cs[i] if seed else BLACK, "lm" if side > 0 else "rm")
            assert pairs(p, seed)[0] == {"£31m": a, "£7.5m": f"{b} {c}", "£120m": "Other"}, (seed, ring)


def between(inks):
    p = Page()
    for i, (n, a) in enumerate((("Nursery", "214"), ("Primary", "530"), ("College", "87"))):
        p.disc(600, 160 + 180 * i, 70, DARK[i], a)
        p.text(600, 250 + 180 * i, n, 20, inks[i])
    return p


def test_a_name_equally_near_two_amounts_stays_unpaired_and_nothing_is_lost():
    got, v = pairs(between([BLACK] * 3))
    assert not got and {u[0] for u in v["unsure"]} == {"214", "530", "87"}
    assert {t for t, _ in v["loose"]} == {"Nursery", "Primary", "College"}


def test_the_colour_of_a_name_decides_between_two_circles():
    assert pairs(between(DARK))[0] == {"214": "Nursery", "530": "Primary", "87": "College"}
    assert not pairs(between([DARK[4]] * 3))[0]                    # one colour for all names says nothing


def tiles(texts, wide=False):
    p = Page()
    for i, ts in enumerate(texts):
        x, y, w = 40 + 380 * (i % 3), 100 + 220 * (i // 3), 740 if wide and i == len(texts) - 1 else 350
        p.d.rounded_rectangle([x, y, x + w, y + 190], 12, fill=LIGHT[i % 3])
        for j, (t, size) in enumerate(ts):
            p.text(x + 18, y + 45 + 48 * j, t, size, anchor="lm")
    return p


def test_a_tile_holds_a_value_with_words_a_name_and_an_earlier_year():
    got, v = pairs(tiles([[("9.4 weeks", 36), ("Wait for surgery", 18), ("2024: 10.1 weeks", 16)],
                          [("8.3 out of 10", 36), ("Pupil rating", 18), ("Last year 8.0", 16)],
                          [("Trains on time", 18), ("91%", 36), ("Target 95%", 16)], [("Under 18s seen", 18), ("412", 36)]], wide=True))
    assert got == {"9.4 weeks; also printed there: 2024: 10.1 weeks": "Wait for surgery", "412": "Under 18s seen",
                   "8.3 out of 10; also printed there: Last year 8.0": "Pupil rating", "91%; also printed there: Target 95%": "Trains on time"}
    assert not v["unsure"] and not v["loose"]


def test_a_name_goes_on_with_a_period_in_the_next_line_but_not_with_an_earlier_value():
    p = Page()
    for i, (v, *rest) in enumerate([("31%", "Beds in use in", "May 2031"), ("7", "New wards", "in 2031-32"), ("940", "Births", "2030: 910"),
                                    ("12", "Nurses against", "target (15)")]):
        x = 40 + 280 * i
        p.d.rectangle([x, 200, x + 250, 400], fill=LIGHT[0], outline=DARK[0], width=3)
        p.text(x + 125, 245, v, 40)
        for k, t in enumerate(rest):
            p.text(x + 125, 300 + 24 * k, t, 20)
    assert pairs(p)[0] == {"31%": "Beds in use in May 2031", "7": "New wards in 2031-32", "940; also printed there: 2030: 910": "Births",
                           "12; also printed there: (15)": "Nurses against target"}


def test_amounts_with_last_years_amount_and_no_sure_name_are_all_listed():
    p = Page()
    for x, v in ((200, "905"), (500, "640"), (800, "450")):
        p.d.ellipse([x - 70, 230, x + 70, 370], fill=DARK[0])
        p.text(x, 285, v, 26, WHITE)
        p.text(x, 320, "(610)", 20, WHITE)
    for x, t in ((350, "Otter"), (650, "Heron")):                  # as near to the one as to the other
        p.text(x, 300, t)
    got, v = pairs(p)
    assert not got and len(v["unsure"]) == 3 and {t for t, _ in v["loose"]} == {"Otter", "Heron"}


def test_a_frame_around_the_rings_is_no_tile_and_pale_tiles_are_found():
    p = Page()
    p.d.rectangle([60, 100, 1140, 500], fill=(245, 240, 235), outline=DARK[1], width=3)
    for x, v in ((250, "10%"), (600, "42%"), (950, "8.8%")):
        p.disc(x, 300, 80, DARK[1], v, 12)
    p.text(425, 460, "Crew", 20)
    p.lines[-1]["score"] = 0.9
    p.text(1060, 130, "8", 30)
    p.lines[-1]["score"] = 0.2                                     # an icon read as a number
    v = pairs(p)[1]
    assert not any(i["value"].startswith("8 ") or i["value"] == "8" for i in v["items"]) and len(v["items"]) + len(v["unsure"]) == 3
    p = Page()
    for i, (v, t) in enumerate((("24,870", "Crossings"), ("9.4 weeks", "Longest wait"), ("742", "Crew"))):
        p.d.rounded_rectangle([60 + 370 * i, 200, 390 + 370 * i, 420], 16, fill=(236, 243, 240))
        p.text(80 + 370 * i, 250, v, 40, anchor="lm")
        p.text(80 + 370 * i, 310, t, 20, anchor="lm")
    assert pairs(p, 3)[0] == {"24,870": "Crossings", "9.4 weeks": "Longest wait", "742": "Crew"}


def test_a_tile_with_two_values_of_one_size_is_listed_not_guessed():
    got, v = pairs(tiles([[("310", 30), ("Beds", 18)], [("22", 30), ("Wards", 18)], [("14", 30), ("19", 30), ("Theatres", 18)]]))
    assert got == {"310": "Beds", "22": "Wards"} and [t for t, _ in v["loose"]] == ["14 19 Theatres"]


def test_addresses_and_steps_in_tiles_are_no_values():
    assert "values" not in tiles([[("4 Mill Lane", 20)], [("12 Dock Road", 20)], [("7 High Street", 20)]]).read()
    assert "values" not in tiles([[("1", 36), ("Book", 18)], [("2", 36), ("Load", 18)], [("3", 36), ("Sail", 18)]]).read()


def table(rows, heads, line=WHITE, group=None, key=True, swatch=24):
    """rows: [(name lines, [(text, key colour)])]."""
    p, y = Page(), 200
    for c, h in enumerate(heads):
        p.text(375 + 150 * c, 175, h)
    for r, (name, cells) in enumerate(rows):
        h = 60 if len(name) > 1 else 42
        for j, t in enumerate(name):
            p.text(150, y + h / 2 + 24 * (j - (len(name) - 1) / 2), t, 18, anchor="lm")
        for c, (t, k) in enumerate(cells):
            if k is not None:
                p.d.rectangle([300 + 150 * c, y, 450 + 150 * c, y + h], fill=LIGHT[k], outline=line, width=2)
            p.text(375 + 150 * c, y + h / 2, t, 18)
        if group and r == group[1]:
            p.text(20, y + h, group[0], 18, anchor="lm")
        y += h
    for i, t in enumerate(("On track", "Late", "Stopped") if key else ()):
        p.d.rectangle([60 + 250 * i, y + 60, 60 + swatch + 250 * i, y + 60 + swatch], fill=LIGHT[i])
        p.text(70 + swatch + 250 * i, y + 60 + swatch / 2, t, 18, anchor="lm")
    return p


CELLS = [(["Slipway"], [("94%", 0), ("71%", 1), ("-", 2)]), (["Deep water", "berths"], [("88%", 0), ("90%", 0), ("n/a", 2)]),
         (["Cranes"], [("60%", 1), ("95%", 0), ("97%", 0)]), (["Sheds"], [("12%", None), ("8%", 2), ("99%", 0)])]
MEANS = ["On track", "Late", "Stopped"]


def test_coloured_cells_with_a_text_keep_row_heading_text_and_meaning():
    for line in (WHITE, BLACK, None):                             # None: neighbours of one colour run together
        for swatch in (14, 24):
            m = table(CELLS, ("Spring", "Summer", "Autumn"), line, swatch=swatch).read(3)["colour_table"]
            assert [(r["row"], r["cells"], r["unclear"]) for r in m["rows"]] == [
                ([" ".join(n)], [[h, t, "no colour" if k is None else MEANS[k]] for h, (t, k) in zip(("Spring", "Summer", "Autumn"), cs)], False)
                for n, cs in CELLS], (line, swatch)


def test_a_name_for_several_rows_is_given_to_none_of_them():
    m = table(CELLS, ("Spring", "Summer", "Autumn"), group=("Harbour", 1)).read()["colour_table"]
    assert "Harbour" in m["loose"] and all("Harbour" not in " ".join(r["row"]) for r in m["rows"])


def test_one_heading_twice_is_told_apart_by_its_place():
    m = table(CELLS, ("Plan", "Real", "Plan")).read()["colour_table"]
    assert [c[0] for c in m["rows"][0]["cells"]] == ["Plan (column 1 from the left)", "Real", "Plan (column 3 from the left)"]


def test_a_key_at_the_very_edge_of_the_page_does_not_stop_the_reading():
    p = Page()
    for i, c in enumerate(LIGHT):
        p.d.rectangle([100 + 300 * i, 1078, 122 + 300 * i, 1099], fill=c)
        p.text(135 + 300 * i, 1070, "Wards open", anchor="lm")
        p.text(135 + 300 * i, 1090, "all year", anchor="lm")
    p.read()


def test_no_colour_table_without_a_key_or_headings():
    assert "colour_table" not in table(CELLS, ("Spring", "Summer", "Autumn"), key=False).read()
    assert "colour_table" not in table(CELLS, ()).read()


def two_rings(names):
    p = Page()
    for k, (name, value) in enumerate(names):
        x = 200 + 400 * k
        p.d.ellipse([x - 90, 210, x + 90, 390], fill=(215, 145, 125))
        p.d.pieslice([x - 90, 210, x + 90, 390], -90, -20, fill=(180, 30, 30))
        p.d.ellipse([x - 55, 245, x + 55, 355], fill=WHITE)
        p.text(x, 300, value, 26)
        p.text(x + 98, 320, name, anchor="lm")
        p.text(x, 190, "+1% (2023/24)")
    return p.read()


def test_two_rings_take_the_name_beside_each():
    m = two_rings([("North", "7.9%"), ("South", "16.1%")])["named"]
    assert [[(i["name"], i["value"], i["above"]) for i in g["items"]] for g in m] == [
        [("North", "7.9%", "+1% (2023/24)"), ("South", "16.1%", "+1% (2023/24)")]], m
    assert "named" not in two_rings([("North", "7.9%"), ("12", "16.1%")])          # one has no name: none is given


def test_labels_with_their_value_need_their_names_in_a_key():
    for key in (True, False):
        p = Page()
        for i, (n, v) in enumerate((("Under 30", "37%"), ("30-39", "39%"), ("40+", "24%"))):
            p.text(100, 100 + 60 * i, f"{n}, {v}", anchor="lm")
            if key:
                p.text(600, 100 + 30 * i, n, anchor="lm")
        m = p.read()
        assert ([(i["name"], i["value"]) for i in m["named"][0]["items"]] == [("Under 30", "37%"), ("30-39", "39%"), ("40+", "24%")]) if key else "named" not in m


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
