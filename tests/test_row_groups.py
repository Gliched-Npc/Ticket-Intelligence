"""A claim that names the group a row belongs to: accepted only when the stored table proves it, by the heading above
the row or by the total below it. Made-up tables (a zoo, a ferry company, a library)."""

from __future__ import annotations

import random

import pytest

from test_answering import _claim
from test_claim_checks import _run, _table
from ticketgate import rowgroup as RG

YEARS = ["2031", "2030"]
ZOO = _table([("Mammals", ["", ""]), ("Otters", ["12", "10"]), ("Lynx", ["4", "5"]), ("Total mammals", ["16", "15"]),
              ("Birds", ["", ""]), ("Cranes", ["30", "28"]), ("Owls", ["7", "-"]), ("Total birds", ["37", "28"]),
              ("Visitors", ["900", "850"])], YEARS, None, "Zoo register")
# no headings: the numbers show which rows a total covers
FERRY = _table([("Passengers", ["8,100", "7,900"]), ("Fuel", ["310", "290"]), ("Crew", ["(45)", "(40)"]),
                ("Total running costs", ["265", "250"]), ("Docking", ["20", "-"]), ("Total port costs", ["20", "-"]),
                ("Paint", ["3", "4"]), ("Hull repairs", ["9", "9"]), ("Total upkeep", ["99", "98"])],
               YEARS, "£m", "Ferry costs")


def _verified(table, row, value, text, column="2031", citation="C1"):
    quote = next(r["meta"]["cells"][0]["raw"] for r in table[1:] if r["meta"]["row_label"] == row)
    claim = _claim(citation, quote, text, value, row, column, value_type="text")
    return _run(table, claim, f"{row}: {quote}")[1]


@pytest.mark.parametrize("row, value, text, ok", [
    ("Otters", "Mammals", "Otters are listed under Mammals.", True),
    ("Lynx", "Total mammals", "Lynx (4) is part of Total mammals.", True),
    ("Owls", "Total birds", "Total birds includes owls.", True),
    # the same shape, wrong
    ("Otters", "Birds", "Otters are listed under Birds.", False),
    ("Otters", "Total birds", "Otters are part of Total birds.", False),
    ("Cranes", "Mammals", "Cranes are listed under Mammals.", False),
    ("Visitors", "Birds", "Visitors are listed under Birds.", False),            # the group ended at its total
    ("Visitors", "Total birds", "Visitors are part of Total birds.", False),
    ("Total birds", "Birds", "Total birds are listed under Birds.", False),      # a total is no member
    ("Otters", "Reptiles", "Otters are listed under Reptiles.", False),
    # the value is right, the statement is not
    ("Otters", "Mammals", "Otters are listed under Birds.", False),
    ("Otters", "Mammals", "Otters and owls are listed under Mammals.", False),
    ("Otters", "Mammals", "Otters are not listed under Mammals.", False),
    ("Otters", "Mammals", "Otters outnumber Mammals.", False),
    ("Otters", "Mammals", "Otters (16) are listed under Mammals.", False),
    ("Otters", "Mammals", "Otters were listed under Mammals in 2030.", False),
    ("Otters", "Total mammals", "Otters includes Total mammals.", False)])
def test_a_group_is_proved_by_its_heading_or_total(row, value, text, ok):
    r = _verified(ZOO, row, value, text)
    assert r["verified"] is ok, (r["problems"], r["notes"])


@pytest.mark.parametrize("row, value, ok", [
    ("Fuel", "Total running costs", True), ("Crew", "Total running costs", True), ("Docking", "Total port costs", True),
    ("Passengers", "Total running costs", False),     # above the total, but the total adds up without it
    ("Fuel", "Total port costs", False),
    ("Paint", "Total upkeep", False)])                # the total is no sum of the rows above it
def test_without_a_heading_the_numbers_must_count_the_row_in(row, value, ok):
    r = _verified(FERRY, row, value, f"{row} is included in {value}.")
    assert r["verified"] is ok, (r["problems"], r["notes"])


def _groups(rows, label):
    table = _table(rows, YEARS[:len(rows[0][1])], None, "Library")[1:]
    return RG.groups_of(next(r for r in table if r["meta"]["row_label"] == label), table)


def test_a_total_that_carries_the_one_before():
    rows = [("Novels", ["40"]), ("Poetry", ["5"]), ("Total fiction", ["45"]), ("Maps", ["6"]), ("Total stock", ["51"])]
    assert _groups(rows, "Maps") == {"total stock", "stock"}
    assert _groups(rows, "Novels") == {"total fiction", "fiction"}


def test_what_ends_a_group_or_leaves_it_open():
    fine = [("Fiction", [""]), ("Novels", ["40"]), ("Poetry", ["5"])]
    assert _groups(fine, "Poetry") == {"fiction"}
    assert _groups([*fine[:2], ("", ["40"]), fine[2]], "Poetry") == set()                       # an unnamed subtotal
    assert _groups([*fine[:2], ("Net loans", ["12"]), fine[2]], "Poetry") == set()              # a result row
    assert _groups([("Novels", ["40"]), ("Maps", [""]), ("Atlases", ["6"]), ("Total maps", ["6"])], "Novels") == set()
    assert _groups([("Novels", ["40"]), ("Poetry", ["5"]), ("Total", ["45"])], "Novels") == set()     # it names no group


def test_an_unread_row_is_no_heading_and_a_missing_row_proves_nothing():
    table = _table([("Fiction", [""]), ("Novels", ["40"]), ("Poetry", ["5"])], ["2031"], None, "Library")[1:]
    assert RG.groups_of(table[2], [table[0], table[2]]) == set()
    table[0]["meta"]["cells"][0].update(raw=None, kinds=["empty"])
    assert RG.groups_of(table[2], table) == {"fiction"}
    table[0]["meta"]["cells"][0]["kinds"] = ["unverified"]
    assert RG.groups_of(table[2], table) == set()


def test_a_repeated_row_name_in_a_cited_table_is_open():
    rows = _table([("Mammals", [""]), ("Other", ["2"]), ("Birds", [""]), ("Other", ["3"])], ["2031"], None, "Zoo register")
    claim = lambda c: _claim(c, "2", "Other is listed under Mammals.", "Mammals", "Other", "2031", value_type="text")
    assert not _run(rows, claim("C1"))[1]["verified"]                           # the whole table: which "Other"?
    assert _run(rows, claim("C3"), citations=("C3",))[1]["verified"]             # the row itself


def random_table(rng):
    """Groups with a heading, a total or both, between rows of no group -> (table rows, the true group of each row)."""
    rows, truth, places = [], {}, rng.choice([0, 0, 1, 2])
    n_cols, step, k = rng.randint(1, 3), 10 ** places, 0
    for g in range(rng.randint(1, 5)):
        total, heading = rng.random() < 0.8, rng.random() < 0.5
        for _ in range(rng.choice([0, 0, 1, 2]) if total and not heading else 0):       # rows of no group
            rows.append((f"Loose row {'abcdefghijklmnop'[k]}", [rng.randint(1, 9000) for _ in range(n_cols)]))
            truth[rows[-1][0]], k = None, k + 1
        name = f"Kind {'vwxyz'[g]}"
        if heading:
            rows.append((name, [None] * n_cols))
        items = [[rng.choice([0, rng.randint(-900, 9000)]) for _ in range(n_cols)] for _ in range(rng.randint(1, 6))]
        for i, v in enumerate(items):
            rows.append((f"Item {'vwxyz'[g]}{'abcdef'[i]}", v))
            truth[rows[-1][0]] = name
        if total:
            rows.append((f"Total {name}", [sum(c) + rng.choice([0, 0, 0, 1, -1]) for c in zip(*items)]))
        elif not heading:
            for i in range(len(items)):
                truth[f"Item {'vwxyz'[g]}{'abcdef'[i]}"] = None
            rows.append(("", [1] * n_cols))
        else:
            rows.append(("Total", [sum(c) for c in zip(*items)]))

    def show(v):
        return "" if v is None else "-" if v == 0 else f"({-v / step:,.{places}f})" if v < 0 else f"{v / step:,.{places}f}"
    return [(label, [show(v) for v in values]) for label, values in rows], truth


def score(seed, n):
    """right, unclear, wrong over every row of n random tables."""
    rng, count = random.Random(seed), {"right": 0, "unclear": 0, "wrong": 0}
    for _ in range(n):
        rows, truth = random_table(rng)
        table = _table(rows, ["2031", "2030", "2029"][:len(rows[0][1])], None, "Register")[1:]
        for r in table:
            label = r["meta"]["row_label"]
            if label not in truth:
                continue
            got = RG.groups_of(r, table)
            true = set() if truth[label] is None else {truth[label].lower(), f"total {truth[label].lower()}"}
            count["wrong" if got - true else "right" if got or not true else "unclear"] += 1
    return count


def test_random_tables_never_give_a_wrong_group():
    count = score(4, 200)
    assert count["wrong"] == 0 and count["right"] > 3 * count["unclear"], count
