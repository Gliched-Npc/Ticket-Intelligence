"""Stand-alone check of signs on drawn pages (run in .venv-paddle; tests/test_visual_read.py launches it).
  python -I test_signs.py"""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import cv2
import numpy as np
import signs as S

TILE = {"fish": (200, 215, 235), "wheel": (240, 212, 200), "star": (240, 247, 244)}      # the last one is hardly darker than white


def draw(img, x, y, side, kind):
    """The same picture at any size, as a document places it."""
    big = np.full((260, 260, 3), 255, np.uint8)
    paint(big, 0, 0, 259, kind)
    img[y:y + side, x:x + side] = cv2.resize(big, (side, side), interpolation=cv2.INTER_AREA)


def paint(img, x, y, side, kind):
    cv2.rectangle(img, (x, y), (x + side, y + side), TILE[kind], -1)
    c, ink = (x + side // 2, y + side // 2), {"fish": (20, 40, 60), "wheel": (180, 30, 30), "star": (120, 200, 175)}[kind]
    if kind == "fish":
        cv2.ellipse(img, c, (side // 3, side // 6), 0, 0, 360, ink, -1)
    elif kind == "wheel":
        cv2.circle(img, c, side // 3, ink, max(2, side // 12))
    else:
        cv2.line(img, (x + side // 5, y + side // 5), (x + 4 * side // 5, y + 4 * side // 5), ink, max(2, side // 10))
        cv2.line(img, (x + side // 5, y + 4 * side // 5), (x + 4 * side // 5, y + side // 5), ink, max(2, side // 10))


def line(x, y, text, w=120):
    return {"text": text, "box": [x, y, x + w, y + 20]}


def key_page(kinds, names):
    img, layout, lines = np.full((1600, 1200, 3), 255, np.uint8), [], []
    for i, (k, n) in enumerate(zip(kinds, names)):
        y = 200 + 250 * i
        draw(img, 160, y, 130, k)
        layout.append({"label": "image", "coordinate": [158, y - 2, 292, y + 132]})
        if n:
            layout.append({"label": "paragraph_title", "coordinate": [360, y + 20, 500, y + 44]})
            lines.append(line(365, y + 22, n))
    return S.page_key(img, layout, lines)


def event(*kinds, extra=None):
    img = np.full((200, 500, 3), 255, np.uint8)
    cv2.rectangle(img, (50, 50), (450, 150), (0, 0, 0), 2)
    for i, k in enumerate(kinds):
        draw(img, 300 + 50 * i, 95, 42, k)
    if extra:
        extra(img)
    cv2.putText(img, "Boat sold", (70, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    return img, [50, 50, 450, 150], [line(70, 66, "Boat sold")]


KEY = ("fish", "wheel", "star"), ("Catch", "Fleet", "Safety")


def test_signs_take_their_names_from_the_key_from_left_to_right():
    key = key_page(*KEY)
    assert [n for n, _ in key] == ["Catch", "Fleet", "Safety"]
    assert S.event_signs(*event("wheel", "star"), key) == ["Fleet", "Safety"]
    assert S.event_signs(*event("fish"), key) == ["Catch"] and S.event_signs(*event(), key) == []


def test_a_sign_that_is_not_in_the_key_gets_no_meaning():
    key = key_page(("fish", "star"), ("Catch", "Safety"))
    assert S.event_signs(*event("fish", "wheel"), key) == ["Catch", None]
    plain = lambda img: cv2.rectangle(img, (300, 95), (342, 137), TILE["fish"], -1)      # the colour alone is no match
    assert S.event_signs(*event(extra=plain), key) == [None]


def test_two_alike_signs_in_the_key_name_nothing():
    assert S.event_signs(*event("fish"), key_page(("fish", "fish"), ("Catch", "Safety"))) == [None]


def test_what_is_no_key():
    assert key_page(("fish",), ("Catch",)) == []                              # one picture beside a heading
    assert key_page(("fish", "wheel"), ("Catch", None)) == []                 # one of them has no heading
    assert key_page(("fish", "wheel"), ("Catch", "Catch")) == []


def test_signs_in_a_table_are_found_on_cells_of_any_colour():
    key, img = key_page(*KEY), np.full((900, 1200, 3), 255, np.uint8)
    lines = [line(170, 100, "Storm"), line(170, 400, "Theft"), line(170, 650, "Rust")]
    for y, ground in ((90, (225, 168, 150)), (390, (195, 195, 205)), (640, (255, 255, 255))):
        cv2.rectangle(img, (160, y), (1100, y + 240), ground, -1)
    for l in lines:
        cv2.putText(img, l["text"], (170, l["box"][1] + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2)
    draw(img, 175, 140, 84, "wheel")
    draw(img, 178, 440, 62, "fish")
    got = S.table_signs(img, [160, 90, 1100, 880], lines, key)
    assert [s["meaning"] for s in got] == ["Fleet", "Catch"]
    assert all(abs(a - b) <= 12 for s, box in zip(got, ([175, 140, 259, 224], [178, 440, 240, 502])) for a, b in zip(s["box"], box))
    assert S.table_signs(img, [160, 640, 1100, 880], lines, key) == []


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
