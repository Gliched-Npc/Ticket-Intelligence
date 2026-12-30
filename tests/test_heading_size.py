"""What counts as a heading, and what as the unit of a table. Made-up words and values."""

from __future__ import annotations

from ticketgate import adapters as A
from ticketgate import docmodel as D


def _words(lines):
    """lines: (text, size, top[, bold])."""
    return [A._Seg(text=t, x0=50 + 40 * i, x1=85 + 40 * i, top=top, bottom=top + size, size=size, line=n, bold=bool(bold))
            for n, (text, size, top, *bold) in enumerate(lines) for i, t in enumerate(text.split())]


def test_text_beside_a_table_in_small_print_is_no_heading():
    small = [(" ".join(["Kiln", "10", "20", "30"]), 9.0, 300 + 12 * i) for i in range(20)]
    text = [("The kilns were fired in the spring and", 12.0, 100 + 15 * i) for i in range(4)]
    cells = [{"r0": r, "r1": r + 1, "c0": c, "c1": c + 1, "text": t, "header": False} for r in range(20) for c, t in enumerate(["Kiln", "10", "20", "30"])]
    table = {"bbox": [40, 295, 300, 560], "n_rows": 20, "n_cols": 4, "caption": None, "cells": cells}
    got = A.NativeTextAdapter()._page_blocks(1, _words([("Firing", 13.0, 60), *text, ("Losses", 12.0, 200, True), *small]), [], 600.0, [table], "x")
    assert [b.text for b in got if b.kind == D.KIND_HEADING] == ["Firing", "Losses"]
    assert sum(b.kind == D.KIND_PARAGRAPH for b in got) == 1


def test_an_amount_in_percent_is_no_unit():
    assert D.find_unit(["Cut paper by at least 50% from 2017"]) == (None, None)
    assert D.find_unit(["79 % of provision", "\u00a3'000"])[0] == "\u00a3000"
    assert [D.find_unit([t])[0] for t in ("Change (%)", "2031 %", "2030/31 %", "2030-31 %")] == ["%"] * 4
