"""Signs in table rows and short names in tables: each row says by itself what they mean. Made-up tables."""
import pytest

from ticketgate import adapters as A
from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate.embedding import HashEmbedder

LINES = [("Risk", 100), ("Storm", 140), ("damage", 165), ("Theft", 340), ("What the HSS says of storms", 142), ("Locks", 342)]


def _table(labels):
    rows = [D.Row(label=n, cells=[D.Cell(raw=x, kinds=["text"], value=None)]) for n, x in zip(labels, ("What the HSS says of storms", "Locks"))]
    r = D.Reading(name="stage2", reader="made up", columns=["Plan"], label_header="Risk", rows=rows, arithmetic="NOT_CHECKABLE", passes=True,
                  headers_complete=True, provenance=D.PROV_STAGE2)
    return D.TableData(table_key="p0001-t0", title="Harbour risks", unit=None, unit_raw=None, unit_source=None, quality_class=D.Q_AGREED, selected="stage2",
                       primary="stage2", alternate=None, readings={"stage2": r})


def _signed(labels, *signs):
    t = _table(labels)
    lines = [{"text": x, "box": [170 if len(x) < 10 else 500, y, 300 if len(x) < 10 else 900, y + 22]} for x, y in LINES]
    A._signs_on_rows(t, lines, [160.0, 90.0, 1100.0, 600.0],
                     {"table_signs": {"key": 7, "signs": [{"box": [175, y, 235, y + 60], "meaning": m} for y, m in signs]}})
    return t


def _chunks(t):
    def b(n, kind, text, box, table=None):
        return D.Block(block_id=f"b{n}", kind=kind, label="table" if table else "text", bbox=box, order=n, text=text, text_norm=text,
                       provenance=D.PROV_OCR, words=text.split(), table=table)
    page = D.Page(physical=1, printed=None, printed_source=None, route="SCANNED", route_reason=None, coord_space="x", size=[1275, 1650], blocks=[
        b(1, D.KIND_PARAGRAPH, "The Harbour Safety Survey report (HSS) came out in May.", [160, 40, 900, 60]),
        b(2, D.KIND_TABLE, "Storm damage Theft", [160, 90, 1100, 600], t)])
    return C.document_chunks("t", "p", "s", D.Document("k", "s", "a", "v", 1, [page], {}), HashEmbedder())[0]


def test_a_sign_goes_to_the_row_whose_name_stands_above_it():
    chunks = _chunks(_signed(["Storm damage", "Theft"], (200, "Fleet"), (370, "Safety")))
    rows = [c.text for c in chunks if c.kind == C.K_TABLE_ROW]
    assert "The sign in this row means Fleet (key on page 7)" in rows[0] and "means Safety" not in rows[0]
    assert "The sign in this row means Safety (key on page 7)" in rows[1] and "means Fleet" not in rows[1]
    whole = next(c.text for c in chunks if c.kind == C.K_TABLE)
    assert "Theft: Locks | The sign in this row means Safety (key on page 7)" in whole


@pytest.mark.parametrize("labels,sign", [
    (["Storm damage", "Fire"], (200, "Fleet")),         # a row whose name is not found on the page
    (["Storm damage", "Theft"], (91, "Fleet")),         # a sign above the first name: the signs may stand above their names
])
def test_a_sign_of_an_unsure_row_is_given_to_none(labels, sign):
    t = _signed(labels, sign)
    assert not any(f.startswith(D.SIGN) for r in t.readings["stage2"].rows for f in r.flags)
    assert t.flags == ["signs in the table not given to a row: Fleet"]


def test_a_short_name_in_a_row_is_written_out():
    rows = [c.text for c in _chunks(_table(["Storm damage", "Theft"])) if c.kind == C.K_TABLE_ROW]
    assert rows[0].endswith("HSS = Harbour Safety Survey report") and "HSS" not in rows[1]


@pytest.mark.parametrize("text,names", [
    ("The Harbour Safety Survey report (HSS) came out.", {"HSS": "Harbour Safety Survey report"}),
    ("The Harbour Safety Survey (HSS) came out.", {"HSS": "Harbour Safety Survey"}),
    ("They have seen some reports (HSS) before.", {}),                       # the letters fit, but it is no name
])
def test_one_plain_word_may_stand_between_a_name_and_its_short_name(text, names):
    assert C.short_names([text]) == names
