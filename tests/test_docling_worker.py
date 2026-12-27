"""The Docling worker client: every failure is a DoclingError (the caller then uses the old reader)."""

from __future__ import annotations

import os
import sys
import time

import pytest

import make_fixtures as F
from test_native_scaled_text import _scaled_pdf
from ticketgate import docling_tables as DT


def _stub(tmp_path, body: str) -> str:
    p = tmp_path / "worker.py"
    p.write_text(body, encoding="utf-8")
    return str(p)


def test_missing_python_is_an_error():
    with pytest.raises(DT.DoclingError, match="no-such-python"):
        DT.read_tables(b"%PDF", 1, python="no-such-python.exe")


def test_deadline_kills_the_worker(tmp_path):
    mark = tmp_path / "still_alive"
    script = _stub(tmp_path, f"import time\ntime.sleep(4)\nopen({str(mark)!r}, 'w').close()\n")
    with pytest.raises(DT.DoclingError, match="within 1s"):
        DT.read_tables(b"%PDF", 1, python=sys.executable, script=script, timeout_s=1)
    time.sleep(4)
    assert not mark.exists()


def test_worker_crash_is_an_error(tmp_path):
    script = _stub(tmp_path, "import sys\nprint('out of memory', file=sys.stderr)\nsys.exit(3)\n")
    with pytest.raises(DT.DoclingError, match="exit code 3: out of memory"):
        DT.read_tables(b"%PDF", 1, python=sys.executable, script=script)


def test_worker_that_crashes_once_is_tried_again(tmp_path):
    mark = tmp_path / "crashed"
    script = _stub(tmp_path, f"""import os, sys
if not os.path.exists({str(mark)!r}):
    open({str(mark)!r}, 'w').close()
    sys.exit(3)
open(sys.argv[sys.argv.index('--out') + 1], 'w').write('{{"version": "1", "tables": {{}}}}')
""")
    assert DT.read_tables(b"%PDF", 1, python=sys.executable, script=script) == ("docling 1", {})


docling = pytest.mark.skipif(not os.path.isfile(DT.DEFAULT_PYTHON), reason="work/.venv-docling not present")


@docling
@pytest.mark.slow
def test_reads_a_simple_table():
    name, tables = DT.read_tables(F.synthetic_report_pdf(), 3)
    assert name.startswith("docling ") and list(tables) == [2]
    (t,) = tables[2]
    x0, top, x1, bottom = t["bbox"]
    assert 60 < x0 < 80 and 400 < x1 < 450 and 80 < top < 95 and 180 < bottom < 200     # points, top-left origin; the title line is inside
    texts = {c["text"]: c for c in t["cells"]}
    assert texts["2031"]["header"] and not texts["1,200"]["header"]
    assert texts["1,200"]["c0"] == texts["2031"]["c0"] and texts["1,200"]["r0"] == texts["Staff costs"]["r0"]


@docling
@pytest.mark.slow
def test_changed_model_file_stops_the_worker(monkeypatch):
    monkeypatch.setitem(DT.MODEL_FILES, next(iter(DT.MODEL_FILES)), "0" * 64)
    with pytest.raises(DT.DoclingError, match="exit code 4: model file differs"):
        DT.read_tables(F.synthetic_report_pdf(), 3)


@docling
@pytest.mark.slow
def test_reads_chosen_pages_again_with_padding_and_in_parts():
    rows = [(f"Depot {chr(65 + i)}{i}", f"{i + 3},100", f"{i + 2},200") for i in range(24)]
    lines = [(72, 720, "The depots were busy in the year and the staff worked long hours to keep"),
             (72, 706, "the crews and the vans on the road through the whole of the winter season."),
             (72, 650, "Table 9: Depot costs"), (300, 620, "2031"), (420, 620, "2030")]
    lines += [(x, 600 - 16 * i, t) for i, row in enumerate(rows) for x, t in zip((72, 300, 420), row)]
    _, tables = DT.read_tables(_scaled_pdf(lines), 1, again_pages=[1])
    assert [t["view"] for t in tables[1]] == ["padding", "parts"]
    for t in tables[1]:
        at = {c["text"]: c for c in t["cells"]}
        assert all(at[a]["r0"] == at[b]["r0"] == at[c]["r0"] for a, b, c in rows)       # every row on its own, whole
        assert len({at[a]["r0"] for a, _, _ in rows}) == 24
        last = at["Depot X23"]["box"]                                                      # printed at 600 - 16 * 23 of 792
        assert 65 < last[0] < 80 and 545 < last[1] < 565
