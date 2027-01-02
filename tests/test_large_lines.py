"""Large short lines are headings, also where the layout model took them for text."""
from ticketgate import docmodel as D
from ticketgate.adapters import _large_lines


def block(n, text, box, kind=D.KIND_PARAGRAPH, label="text"):
    return D.Block(block_id=str(n), kind=kind, label=label, bbox=[float(v) for v in box], order=n, text=text,
                   text_norm=text, provenance=D.PROV_OCR, words=text.split())


BODY = [{"text": "this is a line of running text", "box": [10, 500, 400, 520]}]


def heads(*blocks):
    return [b.text for b in _large_lines(list(blocks), BODY, [], 1000) if b.kind == D.KIND_HEADING]


def test_a_large_short_line_is_a_heading_and_ordinary_text_is_not():
    assert heads(block(1, "Travel", [10, 100, 100, 130]), block(2, "Trains", [10, 200, 100, 220])) == ["Travel"]


def test_not_a_name_with_its_value_nor_a_line_of_a_large_quotation():
    assert heads(block(1, "Tax covenant", [10, 100, 160, 130]), block(2, "£290m", [200, 100, 260, 130])) == []
    assert heads(block(1, "We now look ahead to", [10, 100, 300, 130]), block(2, "another year of growth", [10, 132, 300, 162])) == []


def test_the_second_line_of_a_heading_joins_it():
    assert heads(block(1, "National Service", [10, 100, 300, 130], D.KIND_HEADING, "paragraph_title"),
                 block(2, "Authority", [10, 132, 120, 162])) == ["National Service\nAuthority"]


def test_a_heading_that_goes_on_in_small_letters_is_the_first_line_of_the_paragraph():
    first = block(1, "The board gives independent,", [10, 100, 300, 120], D.KIND_HEADING, "paragraph_title")
    got = _large_lines([first, block(2, "honest advice\non risk", [10, 122, 300, 164])], BODY, [], 1000)
    assert [(b.kind, b.text) for b in got] == [(D.KIND_PARAGRAPH, "The board gives independent,\nhonest advice\non risk")]


def test_a_wide_title_touching_two_columns_does_not_mix_them():
    from ticketgate.adapters import reading_order
    blocks = [block(0, "title", [10, 10, 900, 97]), block(1, "a1", [10, 100, 440, 300]), block(2, "a2", [10, 340, 440, 700]),
              block(3, "b1", [500, 100, 900, 200]), block(4, "b2", [500, 215, 900, 335]), block(5, "b3", [500, 350, 900, 600])]
    reading_order(blocks, 1000)
    assert [b.text for b in blocks] == ["title", "a1", "a2", "b1", "b2", "b3"]
