"""One name printed beside several rows of a ruled table. Made-up names."""

from __future__ import annotations

from ticketgate import docling_tables as DT

ROWS = [("Name", "Post"), ("", "Harbour board"), ("Ann Weir", "Kiln trust"), ("", "Tide society"), ("Bo Lund", "Rope guild")]


def _table(rows=ROWS):
    cells = [{"r0": r, "r1": r + 1, "c0": c, "c1": c + 1, "text": t, "header": r == 0,
              "box": [[50, 150][c], 100 + 20 * r + 4, [100, 250][c], 100 + 20 * r + 16]} for r, row in enumerate(rows) for c, t in enumerate(row) if t]
    return {"bbox": [45, 100, 300, 100 + 20 * len(rows)], "n_rows": len(rows), "n_cols": 2, "caption": None, "cells": cells}


def _rules(full, part):
    return [(45, 145, y) for y in full] + [(145, 300, y) for y in (*full, *part)]


def _names(rules, rows=ROWS):
    r = DT.to_reading(DT.whole_names(_table(rows), rules), set(" ".join(t for x in rows for t in x).split()), "x")
    return [(x.label, x.cells[0].raw) if x.cells else x.label for x in r.rows]


def test_every_row_between_two_lines_gets_the_name():
    got = _names(_rules([100, 120, 180, 200], [140, 160]))
    assert got == [("Ann Weir", "Harbour board"), ("Ann Weir", "Kiln trust"), ("Ann Weir", "Tide society"), ("Bo Lund", "Rope guild")]


def test_a_name_cut_over_the_rows_is_one():
    rows = [ROWS[0], ("Ann of", "Harbour board"), ("the Weir", "Kiln trust"), ("Bo Lund", "Rope guild")]
    assert _names(_rules([100, 120, 160, 180], [140]), rows)[:2] == [("Ann of the Weir", "Harbour board"), ("Ann of the Weir", "Kiln trust")]


def test_without_lines_between_the_rows_nothing_changes():
    t = _table()
    for rules in ([], _rules([100, 120, 180, 200], []), _rules([100, 120, 180, 200], [160]), _rules([100, 120, 140, 160, 180, 200], [])):
        assert DT.whole_names(t, rules) is t


def test_a_line_over_a_total_only_is_no_line_between_rows():
    t = _table()
    t["n_cols"] = 3
    t["cells"] += [{"r0": r, "r1": r + 1, "c0": 2, "c1": 3, "text": str(r), "header": False, "box": [320, 104 + 20 * r, 340, 116 + 20 * r]} for r in range(1, 5)]
    t["bbox"][2] = 350
    assert DT.whole_names(t, [(45, 350, y) for y in (100, 120, 180, 200)] + [(310, 350, y) for y in (140, 160)]) is t
