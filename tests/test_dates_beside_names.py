"""Names with a date each that were read as one row are a row each again."""
from ticketgate import adapters as A


def line(text, x, y):
    return {"text": text, "box": [x, y, x + 9 * len(text), y + 20], "words": []}


def row(label, raw):
    return {"label": label, "reading_by_x": [{"raw": raw, "kinds": ["text"], "value": None}]}


LINES = [line("Budget 2024", 10, 0), line("6 November 2024", 500, 1), line("Work of the Office", 10, 30), line("11 December 2024", 495, 30),
         line("for money", 10, 60), line("Source: Committee", 10, 90)]


def test_each_name_gets_its_own_date():
    rows, flags = A._dates_beside_their_names([row("Budget 2024 Work of the Office for money Source: Committee", "6 November 2024 11 December 2024")], LINES)
    assert [(r["label"], r["reading_by_x"][0] and r["reading_by_x"][0]["raw"]) for r in rows] == [
        ("Budget 2024", "6 November 2024"), ("Work of the Office for money", "11 December 2024"), ("Source: Committee", None)]
    assert len(flags) == 1


def test_what_is_not_printed_so_stays():
    for r in (row("Budget 2024 Work of the Office", "6 November 2024 12 December 2024"), row("Budget 2024", "6 November 2024"),
              row("Meeting", "It met on 6 November 2024 and 11 December 2024")):
        assert A._dates_beside_their_names([r], LINES) == ([r], [])
