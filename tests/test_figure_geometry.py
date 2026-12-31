"""Task 5e B1: figure text grouped by geometry, proven on synthetic figures.

The figures are generated here (invented values and labels, seeded jitter):
an infographic of value tiles (a tall high-score number over one or two
smaller label lines, in a grid, with a title and a footnote) and a two-sided
timeline with a central month spine. The ground truth is known, so pairing
accuracy is measured: pairs right / pairs expected.
"""

from __future__ import annotations

import random
import re

from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate import figure_geometry as G

WORDS = ["ferry", "cargo", "harbour", "berth", "crew", "fuel", "route", "dock", "deck", "tide",
         "pilot", "quay", "freight", "vessel", "port", "lane", "ticket", "season", "winter", "summer"]


def _line(text, x0, y0, h, score=0.97, cw=0.55):
    return {"text": text, "box": [x0, y0, x0 + cw * h * len(text), y0 + h], "score": score}


def synthetic_infographic(seed: int, rows: int = 2, cols: int = 3):
    rnd = random.Random(seed)
    lines, truth = [], []
    W = 1200.0
    lines.append(_line("Key figures for the season at a glance across all routes", 40, 10, 22))
    tile_w = (W - 80) / cols
    for r in range(rows):
        for c in range(cols):
            x = 40 + c * tile_w + rnd.uniform(0, 30)
            y = 70 + r * 230 + rnd.uniform(-8, 8)
            kind = rnd.randrange(4)
            val = ("{:.1f}%".format(rnd.uniform(1, 99)) if kind == 0 else
                   "£{:,}m".format(rnd.randint(10, 9999)) if kind == 1 else
                   "{:,}".format(rnd.randint(1000, 99999)) if kind == 2 else
                   "{:.1f}bn".format(rnd.uniform(1, 99)))
            vh = rnd.uniform(40, 56)
            lines.append(_line(val, x, y, vh, score=rnd.uniform(0.92, 0.999), cw=0.6))
            n_lab = rnd.choice([1, 2])
            lab_parts = []
            ly = y + vh + rnd.uniform(4, 10)
            for k in range(n_lab):
                words = " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(2, 4)))
                if k == n_lab - 1 and rnd.random() < 0.4:
                    words += f" in {rnd.randint(2030, 2034)}-{rnd.randint(31, 35)}"   # small numbers in a label
                lh = rnd.uniform(15, 19)
                lines.append(_line(words, x + rnd.uniform(-10, 10), ly, lh, score=rnd.uniform(0.7, 0.99)))
                lab_parts.append(words)
                ly += lh + rnd.uniform(2, 6)
            truth.append((val, " ".join(lab_parts)))
    lines.append(_line("Source: synthetic operations data", 40, 70 + rows * 230 + 20, 14))
    rnd.shuffle(lines)                        # OCR order is not reading order
    return lines, truth, [0, 0, W, 70 + rows * 230 + 60]


MONTHS = ["January 2031", "February 2031", "March 2031", "April 2031", "May 2031", "June 2031",
          "July 2031", "August 2031"]


def synthetic_timeline(seed: int, n: int = 6):
    rnd = random.Random(seed)
    lines, truth = [], []
    W = 1000.0
    lines.append(_line("Programme milestones for the new harbour terminal works", 60, 10, 22))
    spacing = 120.0
    for k in range(n):
        cy = 90 + k * spacing
        m = MONTHS[k]
        mh = 18
        mw = 0.55 * mh * len(m)
        lines.append({"text": m, "box": [W / 2 - mw / 2, cy - mh / 2, W / 2 + mw / 2, cy + mh / 2], "score": 0.98})
        sides = ["left", "right"] if rnd.random() < 0.3 else [rnd.choice(["left", "right"])]
        for side in sides:
            nl = rnd.randint(1, 3)
            lh = 16
            box_h = nl * lh + (nl - 1) * 4
            top = cy - box_h / 2 + rnd.uniform(-0.35, 0.35) * spacing / 2
            x = rnd.uniform(40, 120) if side == "left" else W / 2 + rnd.uniform(130, 180)
            parts = []
            for j in range(nl):
                words = " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(2, 4)))
                lines.append(_line(words, x + rnd.uniform(-6, 6), top + j * (lh + 4), lh))
                parts.append(words)
            truth.append((m, " ".join(parts)))
    rnd.shuffle(lines)
    return lines, truth, [0, 0, W, 90 + n * spacing]


def _accuracy(result, truth):
    got = {(g["key"], g["label"]) for g in result["groups"]}
    right = sum(1 for t in truth if t in got)
    return right, len(truth), got


def test_infographic_values_pair_with_the_labels_under_them():
    right = total = 0
    for seed in range(20):
        lines, truth, region = synthetic_infographic(seed)
        res = G.group_lines(lines, region)
        assert res["mode"] == "values"
        r, t, got = _accuracy(res, truth)
        right, total = right + r, total + t
        assert len(res["groups"]) == len(truth), (seed, got, truth)
        assert any("Key figures" in u for u in res["unpaired"]) and any("Source:" in u for u in res["unpaired"])
    print(f"infographic pairing accuracy: {right}/{total}")
    assert right == total


def test_timeline_boxes_pair_with_the_nearest_month_on_the_spine():
    right = total = 0
    for seed in range(20):
        lines, truth, region = synthetic_timeline(seed)
        res = G.group_lines(lines, region)
        assert res["mode"] == "timeline", res
        r, t, got = _accuracy(res, truth)
        right, total = right + r, total + t
    print(f"timeline pairing accuracy: {right}/{total}")
    assert right == total


def test_a_low_score_or_short_number_is_not_a_value_and_nothing_pairs_without_values():
    lines = [_line("12.5%", 10, 10, 48, score=0.5), _line("crew hours", 10, 62, 16)]
    res = G.group_lines(lines)
    assert res["groups"] == [] and set(res["unpaired"]) == {"12.5%", "crew hours"}
    lines = [_line("12.5%", 10, 10, 16), _line("crew hours", 10, 30, 16)]     # not taller than its label
    assert G.group_lines(lines)["groups"] == []
    assert G.render(G.group_lines(lines), "page 1", "r1") is None


def test_a_large_gap_or_the_next_value_ends_a_label():
    lines = [_line("40%", 10, 10, 50), _line("fuel saved", 10, 66, 16),
             _line("footnote far below", 10, 300, 16),
             _line("75", 10, 340, 50), _line("new berths", 10, 396, 16)]
    res = G.group_lines(lines, [0, 0, 400, 450])
    assert [(g["key"], g["label"]) for g in res["groups"]] == [("40%", "fuel saved"), ("75", "new berths")]
    assert "footnote far below" in res["unpaired"]


def _chart_doc(lines):
    blk = D.Block(block_id="p0001-c001", kind=D.KIND_CHART, label="image", bbox=[0, 0, 1200, 600],
                  order=0, text="\n".join(l["text"] for l in lines), text_norm="", provenance=D.PROV_OCR,
                  words=[w for l in lines for w in l["text"].split()],
                  chart={"status": D.CHART_NOT_READ, "source_status": "x", "region": "r1", "crop": None,
                         "crop_sha256": None, "caption": None, "ocr_lines": lines})
    page = D.Page(physical=1, printed="1", printed_source=None, route="SCANNED", route_reason=None,
                  coord_space="px150_upright", size=[1275, 1650], blocks=[blk],
                  n_source_words=len(blk.words))
    return D.Document(document_key="k" * 64, source_sha256="k" * 64, adapter="frozen_run",
                      adapter_version="t", n_pages=1, pages=[page], binding={})


class _Emb:
    def count_tokens(self, texts):
        return [len(t.split()) for t in texts]


def test_the_grouped_chunk_is_added_and_the_chart_chunk_is_unchanged():
    lines, truth, _ = synthetic_infographic(3)
    doc = _chart_doc(lines)
    chunks, _ = C.document_chunks("t" * 8, "p" * 8, "s" * 64, doc, _Emb())
    chart = [c for c in chunks if c.kind == C.K_CHART]
    fig = [c for c in chunks if c.kind == C.K_FIGURE_TEXT]
    assert len(chart) == 1 and len(fig) == 1
    assert "ocr_lines" not in chart[0].meta["chart"]
    assert chart[0].meta["chart"]["region"] == "r1"
    assert fig[0].meta["label"] == G.LABEL and fig[0].meta["source_chunk_id"] == chart[0].chunk_id
    assert fig[0].text.startswith("Figure text, geometry-grouped, page 1 (printed 1), region r1")
    for val, lab in truth:
        assert f"{val}: {lab}" in fig[0].text
    # the original chart chunk is the one built without geometry, but for the title that the figure prints itself
    doc2 = _chart_doc(lines)
    del doc2.pages[0].blocks[0].chart["ocr_lines"]
    chunks2, _ = C.document_chunks("t" * 8, "p" * 8, "s" * 64, doc2, _Emb())
    caption = re.compile(r"^Nearby caption: .+ \(printed in the figure\)$", re.M)
    assert len(caption.findall(chart[0].text)) == 1
    assert [c.text for c in chunks2] == [caption.sub("Nearby caption: none found", chart[0].text)] and chunks2[0].chunk_id == chart[0].chunk_id


def test_a_number_is_never_the_name_of_another_number():
    lines = [{"text": t, "box": b, "score": 0.99} for t, b in (("19.4%", [10, 10, 90, 50]), ("12.9%", [12, 55, 80, 75]))]
    assert G.render(G.group_lines(lines, [0, 0, 200, 200]), "page 1", "r1") is None


def test_confirmed_chart_values_are_stored_instead_of_the_grouped_words():
    lines, _, _ = synthetic_infographic(3)
    doc = _chart_doc(lines)
    v = lambda t, sure=True, how="printed": {"text": t, "how": how, "sure": sure}
    doc.pages[0].blocks[0].chart["checked"] = {
        "axis": "x", "series": ["Boats", "Trams"], "how": "printed", "left_over": [],
        "rows": [{"name": "2031", "values": [v("12"), v("9", False)], "beside": ["21"]},
                 {"name": "2032", "values": [v("8", False), v("7", False)], "beside": []},
                 {"name": "2033", "values": [v("5"), v("6", False, "not found")], "beside": []}]}
    chunks, _ = C.document_chunks("t" * 8, "p" * 8, "s" * 64, doc, _Emb())
    chart, = [c for c in chunks if c.kind == C.K_CHART]
    fig, = [c for c in chunks if c.kind == C.K_FIGURE_TEXT]
    assert "chart_not_read" not in chart.quality_flags and fig.meta["source_chunk_id"] == chart.chunk_id
    assert "2031: Boats = 12; Trams = 9 (also printed there: 21)" in fig.text
    assert "2032: Boats = 8; Trams = 7 (not certain which of these is which: Boats, Trams)" in fig.text
    assert "2033: Boats = 5 (a value of Trams could not be found on the page)" in fig.text
